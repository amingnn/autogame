import json
import os
import tempfile
import threading
import unittest
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from core.env import expand_env_vars, load_dotenv, parse_dotenv_text
from core.notify import Notifier, NotifyConfig, ServerChanChannel, WebhookChannel


class EnvLoaderTests(unittest.TestCase):
    def test_parse_dotenv_and_expand_with_defaults(self) -> None:
        parsed = parse_dotenv_text(
            """
            # comment line
            FOO=bar # trailing comment
            export QUOTED="hello world"
            SINGLE='abc'
            EMPTY=
            """
        )
        self.assertEqual(parsed["FOO"], "bar")
        self.assertEqual(parsed["QUOTED"], "hello world")
        self.assertEqual(parsed["SINGLE"], "abc")
        self.assertEqual(parsed["EMPTY"], "")

        expanded = expand_env_vars(
            {
                "a": "${FOO}",
                "b": "${MISSING:-fallback}",
                "c": "${EMPTY:-default_for_empty}",
                "d": "${MISSING_NO_DEFAULT}",
                "nested": ["prefix-${SINGLE}"],
            },
            env=parsed,
        )
        self.assertEqual(expanded["a"], "bar")
        self.assertEqual(expanded["b"], "fallback")
        self.assertEqual(expanded["c"], "default_for_empty")
        self.assertEqual(expanded["d"], "")
        self.assertEqual(expanded["nested"], ["prefix-abc"])

    def test_load_dotenv_does_not_override_existing_env_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text("AUTOGAME_TEST_KEY=from_file\n", encoding="utf-8")

            with patch.dict(os.environ, {"AUTOGAME_TEST_KEY": "from_docker"}, clear=False):
                load_dotenv(env_file, override=False)
                self.assertEqual(os.environ["AUTOGAME_TEST_KEY"], "from_docker")

                load_dotenv(env_file, override=True)
                self.assertEqual(os.environ["AUTOGAME_TEST_KEY"], "from_file")


class NotifierTests(unittest.TestCase):
    def test_webhook_channel_posts_rendered_template(self) -> None:
        received: list[dict] = []

        class CaptureHandler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                pass

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                received.append({"headers": dict(self.headers), "body": body})
                self.send_response(HTTPStatus.OK)
                self.end_headers()
                self.wfile.write(b"ok")

        server = ThreadingHTTPServer(("127.0.0.1", 0), CaptureHandler)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            cfg = NotifyConfig(
                webhook_url=f"http://127.0.0.1:{port}/hook",
                webhook_headers={"X-Token": "abc"},
                webhook_payload_template={
                    "msg_type": "text",
                    "title": "{title}",
                    "text": "[{level}] {content}",
                },
            )
            notifier = Notifier.from_config(cfg)
            ok = notifier.send_alert("测试告警", "点此确认: http://nas/confirm/1", level="warning")

            self.assertTrue(ok)
            self.assertEqual(len(received), 1)
            self.assertEqual(received[0]["headers"]["X-Token"], "abc")
            self.assertEqual(received[0]["body"]["title"], "测试告警")
            self.assertIn("http://nas/confirm/1", received[0]["body"]["text"])
        finally:
            server.shutdown()
            server.server_close()

    def test_server_chan_wraps_report_but_preserves_markdown_in_alert(self) -> None:
        sent_bodies: list[str] = []

        class FakeServerChan(ServerChanChannel):
            def send(self, title: str, content: str, *, level: str = "info", is_code_report: bool = False) -> bool:
                sent_bodies.append(content)
                return True

        notifier = Notifier([FakeServerChan("dummy-key")])
        notifier.send_report(["[12:00:00] MAA 完成"])
        notifier.send_alert("确认", "[点击打开](http://nas:8090/confirm/abc)")

        self.assertTrue(sent_bodies[0].startswith("```\n"))
        self.assertFalse(sent_bodies[1].startswith("```\n"))
        self.assertIn("[点击打开](http://nas:8090/confirm/abc)", sent_bodies[1])


if __name__ == "__main__":
    unittest.main()
