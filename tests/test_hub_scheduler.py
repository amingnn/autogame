import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from core.common import AgentConfig, Config, IdleConfig
from core.notify import Notifier
from hub.config import HubConfig, HubServerConfig, JobConfig, OnlinePolicyConfig, PcTargetConfig
from hub.network import ProbeResult, TriggerRequest, TriggerResponse, build_magic_packet
from hub.scheduler import CronMatcher, HubScheduler
from hub.server import create_hub_server
from pc.agent import AgentController, create_agent_server


class FakeTransport:
    def __init__(self, *, ready_after: int = 1) -> None:
        self.ready_after = ready_after
        self.check_calls = 0
        self.requests: list[TriggerRequest] = []
        self.cancel_calls = 0

    def check_ready(self) -> bool:
        self.check_calls += 1
        return self.check_calls >= self.ready_after

    def trigger(self, request: TriggerRequest) -> TriggerResponse:
        self.requests.append(request)
        return TriggerResponse(ok=True, status_code=202, message="accepted", session_id="sess-001")

    def cancel(self) -> TriggerResponse:
        self.cancel_calls += 1
        return TriggerResponse(ok=True, status_code=200, message="已发送终止指令")


class RecordingChannel:
    name = "recording"

    def __init__(self) -> None:
        self.alerts: list[tuple[str, str, str]] = []

    def send(
        self,
        title: str,
        content: str,
        *,
        level: str = "info",
        is_code_report: bool = False,
    ) -> bool:
        self.alerts.append((title, content, level))
        return True


class WolAndCronTests(unittest.TestCase):
    def test_build_magic_packet_format(self) -> None:
        pkt = build_magic_packet("AA:BB:CC:DD:EE:FF")
        self.assertEqual(len(pkt), 102)
        self.assertEqual(pkt[:6], b"\xff" * 6)
        self.assertEqual(pkt[6:], bytes.fromhex("AABBCCDDEEFF") * 16)

        pkt_dash = build_magic_packet("aa-bb-cc-dd-ee-ff")
        self.assertEqual(pkt, pkt_dash)

        with self.assertRaises(ValueError):
            build_magic_packet("invalid-mac")

    def test_send_wol_supports_multi_targets_and_tolerates_partial_failure(self) -> None:
        from unittest.mock import patch
        from hub.network import send_wol

        sent_to: list[tuple[str, int]] = []

        class FakeSock:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def setsockopt(self, *args):
                pass

            def sendto(self, _pkt, addr):
                if addr[0] == "10.0.0.255":
                    raise OSError("network unreachable")
                sent_to.append(addr)

        with patch("hub.network.socket.socket", return_value=FakeSock()):
            send_wol(
                "AA:BB:CC:DD:EE:FF",
                broadcast="10.0.0.255, 192.168.1.255, 192.168.1.255",
                port=9,
                count=2,
                interval_seconds=0,
            )

        self.assertEqual(sent_to, [("192.168.1.255", 9), ("192.168.1.255", 9)])

    def test_dockerfile_exposes_8090_and_compose_preserves_host_network(self) -> None:
        import yaml

        repo_root = Path(__file__).resolve().parent.parent
        dockerfile = (repo_root / "Dockerfile.hub").read_text(encoding="utf-8")
        self.assertIn("EXPOSE 8090", dockerfile)

        compose = yaml.safe_load((repo_root / "docker-compose.hub.yml").read_text(encoding="utf-8"))
        svc = compose["services"]["autogame-hub"]
        self.assertEqual(svc["network_mode"], "host")
        self.assertIn("com.centurylinklabs.watchtower.enable=true", svc["labels"])

    def test_cron_matcher_fields_and_weekdays(self) -> None:
        tz = ZoneInfo("Asia/Shanghai")
        # 2026-12-06 is Sunday, 2026-12-07 is Monday
        sunday_0900 = datetime(2026, 12, 6, 9, 0, tzinfo=tz)
        monday_0900 = datetime(2026, 12, 7, 9, 0, tzinfo=tz)
        monday_0915 = datetime(2026, 12, 7, 9, 15, tzinfo=tz)

        self.assertTrue(CronMatcher("0 9 * * *").matches(sunday_0900))
        self.assertFalse(CronMatcher("0 9 * * *").matches(monday_0915))
        self.assertTrue(CronMatcher("*/15 9 * * 1-5").matches(monday_0915))
        self.assertFalse(CronMatcher("*/15 9 * * 1-5").matches(sunday_0900))
        # Sunday supports both 0 and 7
        self.assertTrue(CronMatcher("0 9 * * 0").matches(sunday_0900))
        self.assertTrue(CronMatcher("0 9 * * 7").matches(sunday_0900))
        self.assertFalse(CronMatcher("0 9 * * 0").matches(monday_0900))


class HubSchedulerWorkflowTests(unittest.TestCase):
    def _make_hub_config(self, tmp: str, *, mode: str = "ask") -> HubConfig:
        return HubConfig(
            timezone="Asia/Shanghai",
            state_path=Path(tmp) / "hub_state.json",
            pc=PcTargetConfig(
                name="TestPC",
                mac="AA:BB:CC:DD:EE:FF",
                ip="192.168.1.100",
                wake_timeout_seconds=30,
                wake_poll_seconds=1,
            ),
            server=HubServerConfig(
                enabled=True,
                host="127.0.0.1",
                port=0,
                public_base_url="http://nas.local:8090",
                api_token="hub-secret",
            ),
            online_policy=OnlinePolicyConfig(
                mode=mode,  # type: ignore[arg-type]
                confirm_timeout_minutes=30,
                on_confirm_timeout="skip",
                retry_interval_minutes=30,
                max_retries=2,
            ),
            jobs=[
                JobConfig(name="morning", cron="0 9 * * *", enabled=True, tasks=["maa"]),
            ],
        )

    def test_offline_pc_triggers_wol_waits_ready_and_passes_auto_shutdown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._make_hub_config(tmp)
            wol_calls: list[str] = []
            transport = FakeTransport(ready_after=2)
            channel = RecordingChannel()

            hub = HubScheduler(
                cfg,
                probe_fn=lambda _pc: ProbeResult(online=False, agent_ready=False, method="none"),
                wol_fn=lambda mac, **_kw: wol_calls.append(mac) or b"",
                transport=transport,
                notifier=Notifier([channel]),
                sleep_fn=lambda _s: None,
            )

            result = hub.dispatch_job("morning")

            self.assertEqual(result["status"], "triggered")
            self.assertTrue(result["auto_shutdown"])
            self.assertEqual(wol_calls, ["AA:BB:CC:DD:EE:FF"])
            self.assertEqual(transport.check_calls, 2)
            self.assertEqual(len(transport.requests), 1)
            self.assertTrue(transport.requests[0].auto_shutdown)
            self.assertEqual(transport.requests[0].source, "hub_wol")

    def test_online_pc_ask_mode_sends_interactive_confirm_and_executes_without_shutdown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._make_hub_config(tmp, mode="ask")
            wol_calls: list[str] = []
            transport = FakeTransport()
            channel = RecordingChannel()
            now_dt = datetime(2026, 12, 8, 9, 0, tzinfo=ZoneInfo("Asia/Shanghai"))

            hub = HubScheduler(
                cfg,
                probe_fn=lambda _pc: ProbeResult(
                    online=True,
                    agent_ready=True,
                    method="agent_http",
                    idle_seconds=45.0,
                    busy=False,
                    detail="PC Agent 在线就绪",
                ),
                wol_fn=lambda mac, **_kw: wol_calls.append(mac) or b"",
                transport=transport,
                notifier=Notifier([channel]),
                now_fn=lambda: now_dt,
            )

            res = hub.dispatch_job("morning")

            self.assertEqual(res["status"], "awaiting_confirmation")
            self.assertEqual(wol_calls, [])
            self.assertEqual(transport.requests, [])
            self.assertEqual(len(channel.alerts), 1)
            self.assertIn("/confirm/", channel.alerts[0][1])

            # 启动临时 Hub HTTP 服务测试完整移动端 GET 确认页（只读防预取）+ POST 决策流
            server = create_hub_server(hub, host="127.0.0.1", port=0)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                dec_id = res["decision_id"]
                parsed = urllib.parse.urlparse(res["confirm_url"])
                token = urllib.parse.parse_qs(parsed.query)["token"][0]

                # 1. GET 确认页绝不能误触发执行
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/confirm/{dec_id}?token={token}") as resp:
                    html_text = resp.read().decode("utf-8")
                    self.assertEqual(resp.status, 200)
                    self.assertIn("立即执行（跑完不关机）", html_text)
                    self.assertIn("跳过本次", html_text)
                self.assertEqual(transport.requests, [])

                # 2. POST 选择「立即执行（跑完不关机）」
                form = urllib.parse.urlencode({"token": token, "action": "run_now"}).encode("utf-8")
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/confirm/{dec_id}",
                    data=form,
                    headers={"Accept": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(payload["status"], "ok")

                self.assertEqual(len(transport.requests), 1)
                self.assertFalse(transport.requests[0].auto_shutdown)
                self.assertEqual(transport.requests[0].source, "hub_online_approved")
                self.assertTrue(transport.requests[0].skip_idle_wait)

                # 3. 重复提交同一一次性链接应被幂等拒绝
                req_dup = urllib.request.Request(
                    f"http://127.0.0.1:{port}/confirm/{dec_id}",
                    data=form,
                    headers={"Accept": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req_dup)
                self.assertEqual(ctx.exception.code, 400)
                self.assertEqual(len(transport.requests), 1)
            finally:
                server.shutdown()
                server.server_close()

    def test_online_pc_ask_mode_skip_does_not_trigger_pc(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._make_hub_config(tmp, mode="ask")
            transport = FakeTransport()
            hub = HubScheduler(
                cfg,
                probe_fn=lambda _pc: ProbeResult(online=True, agent_ready=True, method="agent_http"),
                transport=transport,
                notifier=Notifier([]),
            )
            res = hub.dispatch_job("morning")
            ok, msg = hub.resolve_decision(res["decision_id"], "skip", authorized=True)
            self.assertTrue(ok)
            self.assertIn("已跳过", msg)
            self.assertEqual(transport.requests, [])

    def test_online_pc_notify_and_retry_schedules_retry_and_runs_wol_when_offline_later(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._make_hub_config(tmp, mode="notify_and_retry")
            wol_calls: list[str] = []
            transport = FakeTransport(ready_after=1)
            channel = RecordingChannel()
            pc_online = [True]
            clock = [datetime(2026, 12, 8, 9, 0, tzinfo=ZoneInfo("Asia/Shanghai"))]

            hub = HubScheduler(
                cfg,
                probe_fn=lambda _pc: ProbeResult(online=pc_online[0], agent_ready=pc_online[0], method="agent_http"),
                wol_fn=lambda mac, **_kw: wol_calls.append(mac) or b"",
                transport=transport,
                notifier=Notifier([channel]),
                sleep_fn=lambda _s: None,
                now_fn=lambda: clock[0],
            )

            # 09:00 PC 在线 → 排队 30 分钟后重试
            fired = hub.tick(async_dispatch=False)
            self.assertEqual(fired, ["morning"])
            self.assertEqual(wol_calls, [])
            self.assertEqual(len(channel.alerts), 1)

            # 09:30 用户已关机 → 重试命中并走 WOL + auto_shutdown=True
            pc_online[0] = False
            clock[0] = clock[0] + timedelta(minutes=30)
            fired_retry = hub.tick(async_dispatch=False)
            self.assertEqual(fired_retry, ["morning"])
            self.assertEqual(wol_calls, ["AA:BB:CC:DD:EE:FF"])
            self.assertEqual(len(transport.requests), 1)
            self.assertTrue(transport.requests[0].auto_shutdown)

    def test_web_console_pages_and_management_apis(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._make_hub_config(tmp, mode="ask")
            wol_calls: list[str] = []
            transport = FakeTransport()
            hub = HubScheduler(
                cfg,
                probe_fn=lambda _pc: ProbeResult(
                    online=True,
                    agent_ready=True,
                    method="agent_http",
                    idle_seconds=120.0,
                    busy=False,
                    detail="PC Agent 在线就绪",
                ),
                wol_fn=lambda mac, **_kw: wol_calls.append(mac) or b"",
                transport=transport,
                notifier=Notifier([]),
            )
            res = hub.dispatch_job("morning")
            dec_id = res["decision_id"]

            server = create_hub_server(hub, host="127.0.0.1", port=0)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                # 1. 静态控制台页面与资源可访问
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/") as r:
                    self.assertEqual(r.status, 200)
                    self.assertIn("AutoGame 中枢控制台", r.read().decode("utf-8"))
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/assets/style.css") as r:
                    self.assertEqual(r.status, 200)
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/assets/app.js") as r:
                    self.assertEqual(r.status, 200)

                # 2. /api/overview 无 Token 被拒 401
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/api/overview")
                self.assertEqual(ctx.exception.code, 401)

                headers = {
                    "Authorization": "Bearer hub-secret",
                    "Content-Type": "application/json",
                }
                # 3. /api/overview 认证后返回 PC 状态、计划与待确认决策
                req_ov = urllib.request.Request(f"http://127.0.0.1:{port}/api/overview", headers=headers)
                with urllib.request.urlopen(req_ov) as r:
                    ov = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(ov["pc"]["online"])
                    self.assertEqual(len(ov["jobs"]), 1)
                    self.assertEqual(len(ov["pending_decisions"]), 1)

                # 4. 控制台直接发送 WOL 与取消指令
                req_wake = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/wake", data=b"{}", headers=headers, method="POST"
                )
                with urllib.request.urlopen(req_wake) as r:
                    self.assertEqual(r.status, 200)
                self.assertEqual(wol_calls, ["AA:BB:CC:DD:EE:FF"])

                req_cancel = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/cancel", data=b"{}", headers=headers, method="POST"
                )
                with urllib.request.urlopen(req_cancel) as r:
                    self.assertEqual(r.status, 200)
                self.assertEqual(transport.cancel_calls, 1)

                # 5. 控制台直接处理待确认决策（等空闲后执行，且绝不关机）
                req_dec = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/decisions/{dec_id}",
                    data=json.dumps({"action": "run_when_idle"}).encode("utf-8"),
                    headers=headers,
                    method="POST",
                )
                with urllib.request.urlopen(req_dec) as r:
                    self.assertEqual(r.status, 200)
                self.assertEqual(len(transport.requests), 1)
                self.assertFalse(transport.requests[0].auto_shutdown)
                self.assertFalse(transport.requests[0].skip_idle_wait)
            finally:
                server.shutdown()
                server.server_close()

    def test_auto_init_config_bootstraps_example_yaml(self) -> None:
        import os
        from unittest.mock import patch
        from hub.main import _ensure_config_exists

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "data" / "config.yaml"
            with patch.dict(os.environ, {"HUB_AUTO_INIT_CONFIG": "true"}, clear=False):
                _ensure_config_exists(str(target))
            self.assertTrue(target.is_file())
            loaded = HubConfig.load(cfg_path=target)
            self.assertEqual(loaded.server.port, 8090)
            self.assertEqual(loaded.online_policy.mode, "ask")


class PcAgentHttpTests(unittest.TestCase):
    def test_agent_requires_bearer_token_and_enforces_shutdown_source_rule(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = Config(
                root=Path(tmp),
                log_dir=Path(tmp) / "logs",
                idle=IdleConfig(enabled=False),
                agent=AgentConfig(host="127.0.0.1", port=0, api_token="secret-123"),
            )
            controller = AgentController(config)
            server = create_agent_server(controller, host="127.0.0.1", port=0)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                # /health 免鉴权
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health") as resp:
                    self.assertEqual(resp.status, 200)

                # /status 无 Token 被拒 401
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/status")
                self.assertEqual(ctx.exception.code, 401)

                # /status 带正确 Bearer Token 通过
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/status",
                    headers={"Authorization": "Bearer secret-123"},
                )
                with urllib.request.urlopen(req) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(resp.status, 200)
                    self.assertFalse(data["busy"])

                # 校验命令构造：非 hub_wol 来源即使传 auto_shutdown=True 也不会附加 --auto-shutdown
                cmd_online = controller._build_main_command(
                    {"source": "hub_online_approved", "auto_shutdown": True}
                )
                self.assertNotIn("--auto-shutdown", cmd_online)

                cmd_wol = controller._build_main_command(
                    {"source": "hub_wol", "auto_shutdown": True, "tasks": ["maa", "maaend"]}
                )
                self.assertIn("--auto-shutdown", cmd_wol)
                self.assertIn("--tasks", cmd_wol)
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
