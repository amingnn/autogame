"""检查手机端 PWA（wol/static/）静态资源完整性、DOM 契约、安全性与样式结构。"""

from __future__ import annotations

import json
import re
import unittest
from html.parser import HTMLParser
from pathlib import Path


STATIC_DIR = Path(__file__).resolve().parent.parent / "wol" / "static"


class _HtmlInspector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: list[str] = []
        self.scripts: list[str] = []
        self.stylesheets: list[str] = []
        self.nav_tabs: list[str] = []
        self.tab_panels: list[str] = []
        self.inline_event_attrs: list[tuple[str, str]] = []
        self.tip_badges: list[dict[str, str | None]] = []
        self.title_chunks: list[str] = []
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        if tag == "title":
            self._in_title = True

        elem_id = attr_map.get("id")
        if elem_id:
            self.ids.append(elem_id)

        for key, _ in attrs:
            if key.lower().startswith("on"):
                self.inline_event_attrs.append((tag, key))

        if tag == "script" and attr_map.get("src"):
            self.scripts.append(str(attr_map["src"]))
        if tag == "link" and attr_map.get("rel") == "stylesheet" and attr_map.get("href"):
            self.stylesheets.append(str(attr_map["href"]))

        classes = set((attr_map.get("class") or "").split())
        if "tip-badge" in classes:
            self.tip_badges.append({"tag": tag, **attr_map})
        if "nav-item" in classes and attr_map.get("data-tab"):
            self.nav_tabs.append(str(attr_map["data-tab"]))
        if "tab-panel" in classes and elem_id:
            self.tab_panels.append(elem_id)

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_chunks.append(data)


class MobilePwaStaticTest(unittest.TestCase):
    """验证 wol/static/ 升级后的 PWA 资源完整性与无冲突契约。"""

    def test_required_static_files_exist(self) -> None:
        required = [
            "index.html",
            "app.js",
            "hub_utils.js",
            "app.css",
            "manifest.json",
            "favicon.ico",
            "icon.png",
            "icon-180.png",
            "icon-192.png",
            "icon-512.png",
        ]
        for filename in required:
            self.assertTrue((STATIC_DIR / filename).is_file(), f"缺少静态资源: {filename}")

    def test_manifest_upgraded_to_hub(self) -> None:
        manifest = json.loads((STATIC_DIR / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest.get("name"), "游伴")
        self.assertEqual(manifest.get("short_name"), "游伴")
        self.assertNotIn("AutoGame", manifest.get("name", ""))
        self.assertEqual(manifest.get("display"), "standalone")
        icons = manifest.get("icons") or []
        self.assertGreaterEqual(len(icons), 2)
        for icon in icons:
            icon_file = STATIC_DIR / str(icon["src"]).lstrip("/")
            self.assertTrue(icon_file.is_file(), f"manifest 图标不存在: {icon['src']}")

    def test_index_html_structure_and_no_legacy_conflicts(self) -> None:
        html_text = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        inspector = _HtmlInspector()
        inspector.feed(html_text)

        self.assertEqual("".join(inspector.title_chunks).strip(), "游伴")
        self.assertNotIn("AutoGame 游伴中枢", html_text)
        self.assertEqual(len(inspector.ids), len(set(inspector.ids)), "index.html 存在重复 ID")
        self.assertEqual(inspector.inline_event_attrs, [], f"禁止内联事件属性: {inspector.inline_event_attrs}")
        self.assertEqual(inspector.scripts, ["hub_utils.js", "app.js"])
        self.assertIn("app.css", inspector.stylesheets)

        expected_tabs = ["tabControl", "tabLogs", "tabConfig", "tabUpdates"]
        self.assertEqual(inspector.nav_tabs, expected_tabs)
        self.assertEqual(inspector.tab_panels, expected_tabs)

        # 唤醒与设备记录已从 Tab 4（更新）迁入 Tab 2（日志）
        logs_start = html_text.index('id="tabLogs"')
        config_start = html_text.index('id="tabConfig"')
        updates_start = html_text.index('id="tabUpdates"')
        self.assertIn('id="historyList"', html_text[logs_start:config_start])
        self.assertNotIn('id="historyList"', html_text[updates_start:])
        self.assertNotIn('id="wolHistoryDetails"', html_text)

        legacy_conflict_ids = {"tabHome", "tabHistory", "navHome", "navHistory", "wakeNowBtn", "configForm"}
        found_legacy = legacy_conflict_ids.intersection(inspector.ids)
        self.assertEqual(found_legacy, set(), f"检测到遗留冲突 ID: {found_legacy}")

    def test_app_js_dom_ids_apis_controls_and_xss_guard(self) -> None:
        html_text = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        inspector = _HtmlInspector()
        inspector.feed(html_text)
        html_ids = set(inspector.ids)

        app_js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
        referenced_ids = set(re.findall(r'\$\("([A-Za-z0-9_-]+)"\)', app_js))
        referenced_ids.update(re.findall(r'getElementById\("([A-Za-z0-9_-]+)"\)', app_js))
        missing_ids = sorted(referenced_ids - html_ids)
        self.assertEqual(missing_ids, [], f"app.js 引用了 index.html 中不存在的 ID: {missing_ids}")

        required_endpoints = [
            "/api/health",
            "/api/dashboard",
            "/api/wake",
            "/api/wake-and-run",
            "/api/control",
            "/api/probe",
            "/api/logs",
            "/api/screenshot",
            "/api/shadow",
            "/api/shadow/autogame",
            "/api/shadow/script",
            "/api/shadow/pending",
            "/api/config",
            "/api/updates",
            "/api/updates/check",
            "/api/updates/ack",
        ]
        for endpoint in required_endpoints:
            self.assertIn(endpoint, app_js, f"app.js 缺少中枢接口调用: {endpoint}")

        required_controls = [
            "switch",
            "number",
            "text",
            "select",
            "checkbox",
            "stage_list",
            "plan_list",
            "room_list",
            "readonly",
        ]
        for control in required_controls:
            self.assertIn(f'"{control}"', app_js, f"app.js 缺少脚本配置控件渲染: {control}")

        self.assertIn("X-WOL-Token", app_js)
        self.assertIn("createSerialPoller", app_js)
        self.assertIn("U.escapeHtml", app_js)
        self.assertIn("U.buildAutogameTasksPatch", app_js)
        self.assertIn("U.taskAllowsCustomDailyLimit", app_js)
        self.assertIn("U.taskAllowsFailureTimeout", app_js)
        self.assertIn("U.parseNotifyLogEntries", app_js)
        self.assertIn("U.formatActivityCandidateLabel", app_js)
        self.assertIn("server_chan_enabled", app_js)
        self.assertIn("probe_interval_seconds", app_js)
        self.assertIn("tipPopover", html_ids)
        self.assertIn("tipPopover", app_js)
        self.assertIn("scheduleLeadField", html_ids)
        self.assertIn("scheduleActionField", html_ids)
        self.assertIn("syncScheduleModeFields", app_js)
        self.assertNotIn("cfgShutdownVerify", html_ids)
        self.assertNotIn("cfgShutdownVerify", app_js)
        self.assertNotIn("shutdown_verify_seconds", app_js)
        self.assertIn('id="cfgProbeInterval" type="number" inputmode="numeric" min="0" max="3600"', html_text)
        self.assertGreaterEqual(len(inspector.tip_badges), 5)
        for badge in inspector.tip_badges:
            self.assertEqual(badge.get("tag"), "button", f"tip-badge 必须为 button 以支持点击气泡: {badge}")
            self.assertTrue(badge.get("data-tip"), f"tip-badge 缺少 data-tip: {badge}")
            self.assertNotIn("title", badge, f"tip-badge 不应保留原生 title: {badge}")
        self.assertNotIn("onclick=", app_js.lower())
        self.assertNotIn("eval(", app_js)

        hub_js = (STATIC_DIR / "hub_utils.js").read_text(encoding="utf-8")
        self.assertIn('"hot_update"', hub_js)
        self.assertIn("pipe4Match", hub_js)
        self.assertIn("skyland_sign", hub_js)
        self.assertIn("parseNotifyLogEntries", hub_js)
        self.assertNotIn('{ key: "maaend"', hub_js)
        exports_match = re.search(r"const exportsMap = \{(.*?)\};", hub_js, re.S)
        self.assertIsNotNone(exports_match, "hub_utils.js 缺少 exportsMap 导出表")
        exported = set(re.findall(r"\b([A-Za-z_][A-Za-z0-9_]*)\b", exports_match.group(1)))
        used = set(re.findall(r"\bU\.([A-Za-z_][A-Za-z0-9_]*)\b", app_js))
        self.assertEqual(sorted(used - exported), [], "app.js 调用了 hub_utils.js 未导出的符号")

    def test_js_files_lexically_balanced(self) -> None:
        js_paths = [
            STATIC_DIR / "hub_utils.js",
            STATIC_DIR / "app.js",
            Path(__file__).resolve().parent / "test_mobile_pwa.js",
        ]
        for js_path in js_paths:
            src = js_path.read_text(encoding="utf-8")
            stack: list[tuple[str, int]] = []
            i = 0
            n = len(src)
            line = 1
            in_str: str | None = None
            in_comment: str | None = None
            prev_sig = ""
            while i < n:
                ch = src[i]
                nxt = src[i + 1] if i + 1 < n else ""
                if ch == "\n":
                    line += 1
                    if in_comment == "line":
                        in_comment = None
                    i += 1
                    continue
                if in_comment == "line":
                    i += 1
                    continue
                if in_comment == "block":
                    if ch == "*" and nxt == "/":
                        in_comment = None
                        i += 2
                    else:
                        i += 1
                    continue
                if in_str:
                    if ch == "\\":
                        i += 2
                        continue
                    if in_str == "`" and ch == "$" and nxt == "{":
                        stack.append(("`${", line))
                        in_str = None
                        i += 2
                        continue
                    if ch == in_str:
                        in_str = None
                        prev_sig = "STR"
                    i += 1
                    continue
                if ch == "/" and nxt == "/":
                    in_comment = "line"
                    i += 2
                    continue
                if ch == "/" and nxt == "*":
                    in_comment = "block"
                    i += 2
                    continue
                if ch == "/" and prev_sig in ("", "(", "[", "{", ",", ";", "=", ":", "!", "?", "&", "|"):
                    i += 1
                    in_class = False
                    while i < n:
                        rc = src[i]
                        if rc == "\\":
                            i += 2
                            continue
                        if rc == "[":
                            in_class = True
                        elif rc == "]":
                            in_class = False
                        elif rc == "/" and not in_class:
                            i += 1
                            while i < n and src[i].isalpha():
                                i += 1
                            prev_sig = "REGEX"
                            break
                        i += 1
                    continue
                if ch in ('"', "'", "`"):
                    in_str = ch
                    i += 1
                    continue
                if ch in "([{":
                    stack.append((ch, line))
                    prev_sig = ch
                elif ch in ")]}":
                    self.assertTrue(stack, f"{js_path.name}:{line} 多余闭合符 {ch}")
                    top, top_line = stack.pop()
                    if top == "`${":
                        self.assertEqual(ch, "}", f"{js_path.name}:{line} 模板插值未闭合 (始于 {top_line})")
                        in_str = "`"
                    else:
                        self.assertEqual({"(": ")", "[": "]", "{": "}"}[top], ch, f"{js_path.name}:{line} 括号不匹配")
                    prev_sig = ch
                elif not ch.isspace():
                    prev_sig = ch
                i += 1
            self.assertIsNone(in_str, f"{js_path.name} 存在未闭合字符串")
            self.assertIsNone(in_comment, f"{js_path.name} 存在未闭合注释")
            self.assertEqual(stack, [], f"{js_path.name} 存在未闭合括号: {stack}")

    def test_hub_http_server_serves_all_pwa_assets(self) -> None:
        import tempfile
        import threading
        from urllib.request import urlopen

        from wol.http_api import create_http_server
        from wol.service import WolService
        from wol.store import WolStateStore

        with tempfile.TemporaryDirectory() as tmp:
            store = WolStateStore(Path(tmp) / "wol-config.json", defaults={"server_chan_enabled": False})
            service = WolService(store)
            server = create_http_server(service, host="127.0.0.1", port=0)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                for url_path, expected_mime in [
                    ("/", "text/html"),
                    ("/hub_utils.js", "javascript"),
                    ("/app.js", "javascript"),
                    ("/app.css", "text/css"),
                    ("/manifest.json", "application/json"),
                    ("/icon-192.png", "image/png"),
                ]:
                    with urlopen(f"http://127.0.0.1:{port}{url_path}", timeout=5) as resp:
                        self.assertEqual(resp.status, 200, f"{url_path} 返回非 200")
                        ctype = resp.headers.get("Content-Type", "")
                        self.assertIn(expected_mime, ctype, f"{url_path} Content-Type 异常: {ctype}")
                        body = resp.read()
                        self.assertGreater(len(body), 0, f"{url_path} 内容为空")
            finally:
                server.shutdown()
                server.server_close()

    def test_app_css_responsive_and_balanced(self) -> None:
        css_text = (STATIC_DIR / "app.css").read_text(encoding="utf-8")
        self.assertEqual(css_text.count("{"), css_text.count("}"), "app.css 花括号不配对")
        self.assertIn("prefers-color-scheme: dark", css_text)
        self.assertIn("env(safe-area-inset-top)", css_text)
        self.assertIn("env(safe-area-inset-bottom)", css_text)
        self.assertIn("grid-template-columns: repeat(4, 1fr)", css_text)

    def test_print_pwa_inventory_preview(self) -> None:
        """打印 PWA 静态资产与导航契约核验预览。"""
        manifest = json.loads((STATIC_DIR / "manifest.json").read_text(encoding="utf-8"))
        html_text = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        inspector = _HtmlInspector()
        inspector.feed(html_text)
        print(
            "\n[Mobile PWA 静态核验预览]\n"
            f"- 应用名称: {manifest['name']} ({manifest['display']})\n"
            f"- 主导航标签 ({len(inspector.nav_tabs)}): {', '.join(inspector.nav_tabs)}\n"
            f"- 脚本顺序: {' -> '.join(inspector.scripts)}\n"
            f"- 唯一 DOM ID 数量: {len(inspector.ids)} (零重复/零内联事件)\n"
        )
        self.assertEqual(len(inspector.nav_tabs), 4)


if __name__ == "__main__":
    unittest.main()
