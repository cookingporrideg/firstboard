# -*- coding: utf-8 -*-
"""FirstBoard Web API、本地边界与静态资源测试（不访问外网）。"""

from __future__ import annotations

import http.client
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.agent import FirstBoardAgent
from src.web_server import FirstBoardSessionStore, create_web_server
from tests.test_agent import discovery, fake_pipeline


class TestFirstBoardWeb(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()

        def factory():
            return FirstBoardAgent(output_root=cls.tmp.name, discover_fn=discovery, pipeline_fn=fake_pipeline)

        cls.store = FirstBoardSessionStore(output_root=cls.tmp.name, agent_factory=factory)
        cls.server = create_web_server(port=0, store=cls.store)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=3)
        cls.tmp.cleanup()

    def request(self, method: str, path: str, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        payload = body
        default_headers = {}
        if isinstance(body, (dict, list)):
            payload = json.dumps(body).encode("utf-8")
            default_headers["Content-Type"] = "application/json"
        default_headers.update(headers or {})
        conn.request(method, path, body=payload, headers=default_headers)
        response = conn.getresponse()
        raw = response.read()
        response_headers = dict(response.getheaders())
        conn.close()
        content_type = response_headers.get("Content-Type", "")
        parsed = json.loads(raw.decode("utf-8")) if "application/json" in content_type and raw else raw
        return response.status, parsed, response_headers

    def test_01_health_static_and_csp(self) -> None:
        status, health, _ = self.request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(health["service"], "firstboard-web-agent")
        self.assertEqual(health["worker_count"], 1)
        self.assertEqual(health["version"], "1.2.0")
        status, html, headers = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"FirstBoard", html)
        self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
        status, _, _ = self.request("GET", "/../firstboard.py")
        self.assertEqual(status, 404)

    def test_02_session_and_message_contract(self) -> None:
        status, _, _ = self.request("POST", "/api/sessions", {})
        self.assertEqual(status, 403, "缺少自定义客户端头的跨站简单请求必须被拒绝")
        headers = {"X-FirstBoard-Client": "web"}
        status, session, _ = self.request("POST", "/api/sessions", {}, headers)
        self.assertEqual(status, 201)
        sid = session["session_id"]
        status, snap, _ = self.request("POST", f"/api/sessions/{sid}/messages", {"message": "状态"}, headers)
        self.assertEqual(status, 202)
        self.assertEqual(snap["messages"][-1]["role"], "assistant")
        status, fetched, _ = self.request("GET", f"/api/sessions/{sid}")
        self.assertEqual(status, 200)
        self.assertEqual(fetched["session_id"], sid)
        status, _, _ = self.request("GET", f"/api/sessions/{sid}/workbench")
        self.assertEqual(status, 404)

    def test_03_origin_host_and_body_limits(self) -> None:
        headers = {"X-FirstBoard-Client": "web", "Origin": "https://evil.example"}
        status, _, _ = self.request("POST", "/api/sessions", {}, headers)
        self.assertEqual(status, 403)
        status, _, _ = self.request("GET", "/api/health", headers={"Host": "evil.example"})
        self.assertEqual(status, 403)
        status, error, _ = self.request("POST", "/api/sessions", "x" * (33 * 1024), {"X-FirstBoard-Client": "web", "Content-Type": "application/json"})
        self.assertEqual(status, 413)
        self.assertEqual(error["error"]["code"], "BODY_TOO_LARGE")

    def test_04_api_multiturn_and_sandbox_artifact(self) -> None:
        headers = {"X-FirstBoard-Client": "web"}
        status, session, _ = self.request("POST", "/api/sessions", {}, headers)
        self.assertEqual(status, 201)
        sid = session["session_id"]
        status, snap, _ = self.request("POST", f"/api/sessions/{sid}/messages", {"message": "透明小电视"}, headers)
        self.assertEqual(status, 202)
        deadline = time.monotonic() + 5
        while snap["busy"] and time.monotonic() < deadline:
            time.sleep(0.03)
            _, snap, _ = self.request("GET", f"/api/sessions/{sid}")
        self.assertEqual(snap["state"], "awaiting_choice")
        self.request("POST", f"/api/sessions/{sid}/messages", {"message": "选第1个"}, headers)
        _, snap, _ = self.request("POST", f"/api/sessions/{sid}/messages", {"message": "开始生成"}, headers)
        deadline = time.monotonic() + 5
        while snap["busy"] and time.monotonic() < deadline:
            time.sleep(0.03)
            _, snap, _ = self.request("GET", f"/api/sessions/{sid}")
        self.assertEqual(snap["state"], "completed")
        status, html, headers_out = self.request("GET", f"/api/sessions/{sid}/workbench")
        self.assertEqual(status, 200)
        self.assertIn(b'"bridgeEnabled": false', html)
        self.assertIn("connect-src 'none'", headers_out["Content-Security-Policy"])
        status, csv_body, _ = self.request("GET", f"/api/sessions/{sid}/bom")
        self.assertEqual(status, 200)
        self.assertIn(b"Designator", csv_body)
    def test_05_polling_does_not_rebuild_stable_ui(self) -> None:
        source = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn("if (!force && renderKey === lastRenderKey) return;", source)
        self.assertIn("messages.slice(existingRows.length)", source)
        self.assertIn("loadedWorkbenchKey !== reportKey", source)
        self.assertNotIn("frame.dataset.updated", source, "普通消息时间戳不应触发 3D iframe 重载")
        self.assertIn("nextKey === candidatesRenderKey", source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
