# -*- coding: utf-8 -*-
"""FirstBoard Agent API v1 客户端离线测试。

常规 HTTP 通过 mock 传输层模拟；跨源重定向用例使用本机回环临时 mock 服务。
不访问外网、不启动真实 FirstBoard 服务。
覆盖：token 请求头与密钥不泄露、轮询等待、202 不等于完成、真实 API 错误码、
跨源重定向拦截、未知字段 422、请求体白名单、网络/超时错误、demo 参数与默认值、
产物下载、OpenAPI 结构。
"""

from __future__ import annotations

import contextlib
import copy
import email.message
import hashlib
import http.server
import importlib.util
import io
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "scripts" / "firstboard_api_client.py"
OPENAPI_PATH = ROOT / "api" / "openapi.json"

_SPEC = importlib.util.spec_from_file_location("firstboard_api_client", MODULE_PATH)
if _SPEC is None or _SPEC.loader is None:
    raise RuntimeError("FirstBoard 客户端模块加载失败")
api = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = api
_SPEC.loader.exec_module(api)


# ---------------------------------------------------------------------------
# mock HTTP 基础设施
# ---------------------------------------------------------------------------


class FakeResponse:
    def __init__(self, status: int, body: bytes = b"", headers: dict[str, str] | None = None) -> None:
        self.status = status
        self._body = body
        self.headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}

    def read(self, amt: int | None = None) -> bytes:
        if amt is None:
            data, self._body = self._body, b""
            return data
        data, self._body = self._body[:amt], self._body[amt:]
        return data

    def getcode(self) -> int:
        return self.status

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *_exc: object) -> bool:
        return False

    def close(self) -> None:
        pass


class ErrorResult:
    """让 FakeServer 抛出带 JSON 错误体的 urllib HTTPError。"""

    def __init__(self, status: int, payload: dict, headers: dict[str, str] | None = None) -> None:
        self.status = status
        self.payload = payload
        self.headers = headers or {}


class FakeServer:
    def __init__(self, handler) -> None:
        self.handler = handler
        self.requests: list[urllib.request.Request] = []

    def __call__(self, request: urllib.request.Request, timeout: float | None = None) -> FakeResponse:
        self.requests.append(request)
        method = request.get_method()
        path = urllib.parse.urlsplit(request.full_url).path
        body = json.loads(request.data.decode("utf-8")) if request.data else None
        result = self.handler(method, path, body)
        if isinstance(result, Exception):
            raise result
        if isinstance(result, ErrorResult):
            raw = json.dumps(result.payload, ensure_ascii=False).encode("utf-8")
            headers = email.message.Message()
            headers["Content-Type"] = "application/json; charset=utf-8"
            for key, value in result.headers.items():
                headers[key] = value
            raise urllib.error.HTTPError(
                request.full_url,
                result.status,
                "mock error",
                headers,
                io.BytesIO(raw),
            )
        status, payload, *extra = result
        headers = dict(extra[0]) if extra else {}
        if isinstance(payload, (dict, list)):
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers.setdefault("Content-Type", "application/json; charset=utf-8")
        elif payload is None:
            raw = b""
        elif isinstance(payload, bytes):
            raw = payload
        else:
            raw = str(payload).encode("utf-8")
        return FakeResponse(status, raw, headers)


def headers_of(request: urllib.request.Request) -> dict[str, str]:
    return {str(key).lower(): str(value) for key, value in request.header_items()}


def body_of(request: urllib.request.Request):
    return json.loads(request.data.decode("utf-8")) if request.data else None


def run_cli(server: FakeServer, argv: list[str], *, env: dict[str, str] | None = None):
    out, err = io.StringIO(), io.StringIO()
    environment = {"FIRSTBOARD_API_TOKEN": ""}
    if env:
        environment.update(env)
    with mock.patch.object(api, "_open_url", side_effect=server):
        with mock.patch.dict(os.environ, environment, clear=False):
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = api.main(argv)
    return code, out.getvalue(), err.getvalue()


def make_snapshot(agent_id: str = "agent-1", **overrides) -> dict:
    snapshot = {
        "session_id": agent_id,
        "agent_id": agent_id,
        "api_version": "v1",
        "state": "idle",
        "busy": False,
        "selection_confirmed": False,
        "candidates": [],
        "config": {
            "signature_text": "FirstBoard @小林",
            "preferred_side": "top",
            "keep_decorative": True,
            "pick_index": 0,
        },
        "report": None,
        "artifacts": None,
        "error": None,
        "created_at": "2026-12-25T00:00:00.000Z",
        "updated_at": "2026-12-25T00:00:00.000Z",
        "allowed_actions": ["discover", "reset", "configure"],
        "control": {
            "discover_url": f"/api/v1/agents/{agent_id}/discoveries",
            "select_url": f"/api/v1/agents/{agent_id}/selection",
            "configure_url": f"/api/v1/agents/{agent_id}/configuration",
            "execute_url": f"/api/v1/agents/{agent_id}/executions",
            "messages_url": f"/api/v1/agents/{agent_id}/messages",
            "status_url": f"/api/v1/agents/{agent_id}",
        },
    }
    snapshot.update(overrides)
    return snapshot


def snapshot_with_artifacts(agent_id: str, **overrides) -> dict:
    snapshot = make_snapshot(agent_id, state="completed", busy=False, selection_confirmed=True)
    snapshot["artifacts"] = {
        "workbench_url": f"/api/v1/agents/{agent_id}/artifacts/workbench",
        "bom_url": f"/api/v1/agents/{agent_id}/artifacts/bom",
        "report_url": f"/api/v1/agents/{agent_id}/artifacts/report",
    }
    snapshot.update(overrides)
    return snapshot


class DemoFlow:
    """可复现 demo 全流程的 mock 服务端状态机。"""

    AGENT_ID = "agent-demo"

    def __init__(self) -> None:
        self.agent_id = self.AGENT_ID
        self.state = "idle"
        self.busy = False
        self.selection_confirmed = False
        self.candidates: list[dict] = []
        self._all_candidates = [
            {"index": 0, "project_uuid": "uuid-0", "name": "HoloCubic 候选零"},
            {"index": 1, "project_uuid": "uuid-1", "name": "HoloCubic 候选一"},
        ]
        self.config = {
            "signature_text": "FirstBoard @小林",
            "preferred_side": "top",
            "keep_decorative": True,
            "pick_index": 0,
        }
        self.artifacts = None
        self.report = None
        self.error = None
        self.discovery_busy_polls = 1
        self.execution_busy_polls = 1
        self._discover_remaining = self.discovery_busy_polls
        self._execute_remaining = self.execution_busy_polls
        self.artifact_bodies = {
            "workbench": b"<html><body>workbench</body></html>",
            "bom": b"Comment,Designator\nR1,10k\n",
            "report": b'{"stage": "done"}\n',
        }
        self.artifact_content_types = {
            "workbench": "text/html; charset=utf-8",
            "bom": "text/csv; charset=utf-8",
            "report": "application/json; charset=utf-8",
        }
        self.flow_requests: list[tuple[str, str, object]] = []

    def snapshot(self) -> dict:
        return {
            "session_id": self.agent_id,
            "agent_id": self.agent_id,
            "api_version": "v1",
            "state": self.state,
            "busy": self.busy,
            "selection_confirmed": self.selection_confirmed,
            "candidates": copy.deepcopy(self.candidates),
            "config": {
                **self.config,
                "selected_number": self.config["pick_index"] + 1,
            },
            "report": copy.deepcopy(self.report),
            "artifacts": copy.deepcopy(self.artifacts),
            "error": self.error,
            "created_at": "2026-12-25T00:00:00.000Z",
            "updated_at": "2026-12-25T00:00:00.000Z",
            "allowed_actions": ["discover", "reset", "configure"],
            "control": {
                "discover_url": f"/api/v1/agents/{self.agent_id}/discoveries",
                "select_url": f"/api/v1/agents/{self.agent_id}/selection",
                "configure_url": f"/api/v1/agents/{self.agent_id}/configuration",
                "execute_url": f"/api/v1/agents/{self.agent_id}/executions",
                "messages_url": f"/api/v1/agents/{self.agent_id}/messages",
                "status_url": f"/api/v1/agents/{self.agent_id}",
            },
        }

    def handle(self, method: str, path: str, body: object):
        self.flow_requests.append((method, path, body))
        prefix = f"/api/v1/agents/{self.agent_id}"

        if method == "POST" and path == "/api/v1/agents":
            return 201, self.snapshot()

        if method == "POST" and path == prefix + "/discoveries":
            self.state = "discovering"
            self.busy = True
            self.candidates = []
            self.selection_confirmed = False
            self.error = None
            self.report = None
            self.artifacts = None
            self._discover_remaining = self.discovery_busy_polls
            return 202, self.snapshot()

        if method == "GET" and path == prefix:
            if self.state == "discovering":
                if self._discover_remaining > 0:
                    self._discover_remaining -= 1
                else:
                    self.state = "awaiting_choice"
                    self.busy = False
                    self.candidates = copy.deepcopy(self._all_candidates)
            elif self.state == "running":
                if self._execute_remaining > 0:
                    self._execute_remaining -= 1
                else:
                    self.state = "completed"
                    self.busy = False
                    self.report = {"stage": "done"}
                    self.artifacts = {
                        "workbench_url": prefix + "/artifacts/workbench",
                        "bom_url": prefix + "/artifacts/bom",
                        "report_url": prefix + "/artifacts/report",
                    }
            return 200, self.snapshot()

        if method == "POST" and path == prefix + "/selection":
            index = body.get("candidate_index") if isinstance(body, dict) else None
            if not isinstance(index, int) or not 0 <= index < len(self.candidates):
                return ErrorResult(
                    422,
                    {
                        "error": {
                            "code": "INVALID_CANDIDATE",
                            "message": "candidate_index 超出范围。",
                        }
                    },
                )
            self.config["pick_index"] = index
            self.selection_confirmed = True
            self.state = "ready"
            self.error = None
            return 200, self.snapshot()

        if method == "PATCH" and path == prefix + "/configuration":
            for key in ("signature_text", "preferred_side", "keep_decorative"):
                if isinstance(body, dict) and key in body:
                    self.config[key] = body[key]
            return 200, self.snapshot()

        if method == "POST" and path == prefix + "/executions":
            self.state = "running"
            self.busy = True
            self.error = None
            self.report = None
            self.artifacts = None
            self._execute_remaining = self.execution_busy_polls
            return 202, self.snapshot()

        if method == "GET" and path.startswith(prefix + "/artifacts/"):
            kind = path.rsplit("/", 1)[-1]
            if kind not in self.artifact_bodies or self.artifacts is None:
                return ErrorResult(
                    404,
                    {
                        "error": {
                            "code": "ARTIFACT_NOT_READY",
                            "message": "产物尚未生成。",
                        }
                    },
                )
            return (
                200,
                self.artifact_bodies[kind],
                {"Content-Type": self.artifact_content_types[kind]},
            )

        return ErrorResult(
            404,
            {"error": {"code": "API_NOT_FOUND", "message": f"{method} {path}"}},
        )


# ---------------------------------------------------------------------------
# 测试
# ---------------------------------------------------------------------------


class TestTokenAndHealth(unittest.TestCase):
    HEALTH = {
        "service": "firstboard-agent-api",
        "api_version": "v1",
        "status": "ok",
        "engine": "rust",
        "authentication": {"required": False, "scheme": "X-FirstBoard-Token"},
        "capabilities": [
            "discover",
            "select",
            "configure",
            "execute",
            "messages",
            "artifacts",
        ],
    }

    def _server(self) -> FakeServer:
        def handler(method, path, _body):
            if method == "GET" and path == "/api/v1/health":
                return 200, self.HEALTH
            return ErrorResult(
                404, {"error": {"code": "API_NOT_FOUND", "message": "no route"}}
            )

        return FakeServer(handler)

    def test_health_uses_token_header_from_flag_after_subcommand(self):
        server = self._server()
        code, out, err = run_cli(
            server,
            ["--base-url", "http://127.0.0.1:8765", "health", "--token", "flag-token"],
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out), self.HEALTH)
        self.assertEqual(err, "")
        self.assertEqual(len(server.requests), 1)
        request = server.requests[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(
            request.full_url, "http://127.0.0.1:8765/api/v1/health"
        )
        headers = headers_of(request)
        self.assertEqual(headers.get("x-firstboard-token"), "flag-token")
        self.assertNotIn("content-type", headers)
        self.assertNotIn("flag-token", out + err)

    def test_env_token_is_default_and_flag_overrides_it(self):
        server = self._server()
        code, out, err = run_cli(
            server, ["health"], env={"FIRSTBOARD_API_TOKEN": "env-token"}
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(
            headers_of(server.requests[0]).get("x-firstboard-token"), "env-token"
        )
        self.assertNotIn("env-token", out + err)

        server2 = self._server()
        code, out, err = run_cli(
            server2,
            ["--token", "flag-token", "health"],
            env={"FIRSTBOARD_API_TOKEN": "env-token"},
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(
            headers_of(server2.requests[0]).get("x-firstboard-token"), "flag-token"
        )
        self.assertNotIn("env-token", out + err)
        self.assertNotIn("flag-token", out + err)

    def test_empty_token_sends_no_token_header(self):
        server = self._server()
        code, out, err = run_cli(server, ["health"], env={"FIRSTBOARD_API_TOKEN": ""})
        self.assertEqual(code, 0, err)
        self.assertNotIn("x-firstboard-token", headers_of(server.requests[0]))
        self.assertNotIn("authorization", headers_of(server.requests[0]))


class TestPolling(unittest.TestCase):
    def test_discover_polls_until_busy_false_and_outputs_final_snapshot(self):
        agent_id = "agent-poll"
        polls = {"get": 0}

        def handler(method, path, body):
            if method == "POST" and path == f"/api/v1/agents/{agent_id}/discoveries":
                return 202, make_snapshot(
                    agent_id, state="discovering", busy=True
                )
            if method == "GET" and path == f"/api/v1/agents/{agent_id}":
                polls["get"] += 1
                if polls["get"] == 1:
                    return 200, make_snapshot(
                        agent_id, state="discovering", busy=True
                    )
                return 200, make_snapshot(
                    agent_id,
                    state="awaiting_choice",
                    busy=False,
                    candidates=[
                        {
                            "index": 0,
                            "project_uuid": "uuid-holo",
                            "name": "HoloCubic",
                        }
                    ],
                )
            return ErrorResult(
                404, {"error": {"code": "API_NOT_FOUND", "message": "no route"}}
            )

        server = FakeServer(handler)
        code, out, err = run_cli(
            server,
            [
                "discover",
                agent_id,
                "--input",
                "HoloCubic 透明小电视",
                "--poll-timeout",
                "5",
                "--poll-interval",
                "0.001",
                "--token",
                "poll-token",
            ],
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(err, "")
        final = json.loads(out)
        self.assertEqual(final["state"], "awaiting_choice")
        self.assertFalse(final["busy"])
        self.assertEqual(final["candidates"][0]["project_uuid"], "uuid-holo")
        self.assertEqual(polls["get"], 2)

        self.assertEqual(server.requests[0].get_method(), "POST")
        self.assertEqual(
            urllib.parse.urlsplit(server.requests[0].full_url).path,
            f"/api/v1/agents/{agent_id}/discoveries",
        )
        self.assertEqual(body_of(server.requests[0]), {"input": "HoloCubic 透明小电视"})
        self.assertEqual(
            headers_of(server.requests[0]).get("x-firstboard-token"), "poll-token"
        )
        self.assertEqual(headers_of(server.requests[0]).get("content-type"), "application/json")
        for request in server.requests[1:]:
            self.assertEqual(request.get_method(), "GET")
            self.assertIsNone(request.data)
            self.assertEqual(
                headers_of(request).get("x-firstboard-token"), "poll-token"
            )

    def test_no_wait_returns_202_without_polling(self):
        agent_id = "agent-nowait"

        def handler(method, path, _body):
            if method == "POST" and path == f"/api/v1/agents/{agent_id}/discoveries":
                return 202, make_snapshot(agent_id, state="discovering", busy=True)
            return ErrorResult(
                404, {"error": {"code": "API_NOT_FOUND", "message": "no route"}}
            )

        server = FakeServer(handler)
        code, out, err = run_cli(
            server, ["discover", agent_id, "--input", "x", "--no-wait"]
        )
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertTrue(payload["accepted"])
        self.assertEqual(payload["status"], 202)
        self.assertTrue(payload["snapshot"]["busy"])
        self.assertEqual(len(server.requests), 1)

    def test_202_is_not_treated_as_completion(self):
        agent_id = "agent-202"

        def handler(method, path, _body):
            if method == "POST" and path == f"/api/v1/agents/{agent_id}/executions":
                # 故意给出「看起来完成」的 202 响应；客户端仍必须轮询。
                return 202, make_snapshot(
                    agent_id,
                    state="completed",
                    busy=False,
                    selection_confirmed=True,
                )
            if method == "GET" and path == f"/api/v1/agents/{agent_id}":
                return 200, make_snapshot(
                    agent_id,
                    state="running",
                    busy=True,
                    selection_confirmed=True,
                )
            return ErrorResult(
                404, {"error": {"code": "API_NOT_FOUND", "message": "no route"}}
            )

        server = FakeServer(handler)
        code, out, err = run_cli(
            server,
            [
                "execute",
                agent_id,
                "--timeout",
                "0.05",
                "--poll-interval",
                "0.005",
            ],
        )
        self.assertEqual(code, 3)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["kind"], "timeout")
        self.assertEqual(payload["error"]["code"], "POLL_TIMEOUT")
        self.assertEqual(payload["error"]["last_state"], "running")
        self.assertTrue(payload["error"]["last_busy"])
        self.assertGreaterEqual(payload["error"]["polls"], 1)
        self.assertGreaterEqual(len(server.requests), 2)
        self.assertEqual(server.requests[0].get_method(), "POST")
        self.assertTrue(all(r.get_method() == "GET" for r in server.requests[1:]))

    def test_poll_timeout_exits_nonzero(self):
        agent_id = "agent-timeout"

        def handler(method, path, _body):
            if method == "POST" and path == f"/api/v1/agents/{agent_id}/discoveries":
                return 202, make_snapshot(agent_id, state="discovering", busy=True)
            if method == "GET" and path == f"/api/v1/agents/{agent_id}":
                return 200, make_snapshot(agent_id, state="discovering", busy=True)
            return ErrorResult(
                404, {"error": {"code": "API_NOT_FOUND", "message": "no route"}}
            )

        server = FakeServer(handler)
        code, out, err = run_cli(
            server,
            [
                "discover",
                agent_id,
                "--input",
                "x",
                "--poll-timeout",
                "0.03",
                "--poll-interval",
                "0.003",
            ],
        )
        self.assertEqual(code, 3)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertEqual(payload["error"]["kind"], "timeout")
        self.assertEqual(payload["error"]["code"], "POLL_TIMEOUT")
        self.assertEqual(payload["error"]["agent_id"], agent_id)
        self.assertFalse(payload["ok"])


class TestDemo(unittest.TestCase):
    def test_demo_full_flow_with_overrides_and_artifacts(self):
        flow = DemoFlow()
        server = FakeServer(flow.handle)
        with tempfile.TemporaryDirectory() as tmp:
            code, out, err = run_cli(
                server,
                [
                    "--base-url",
                    "http://127.0.0.1:8765",
                    "--token",
                    "demo-token",
                    "demo",
                    "--input",
                    "自定义 HoloCubic 透明小电视描述",
                    "--candidate-index",
                    "1",
                    "--signature-text",
                    "My Board",
                    "--preferred-side",
                    "bottom",
                    "--hide-decorative",
                    "--output-dir",
                    tmp,
                    "--poll-interval",
                    "0.001",
                    "--poll-timeout",
                    "5",
                ],
            )
            self.assertEqual(code, 0, err)
            self.assertEqual(err, "")
            evidence = json.loads(out)

            self.assertTrue(evidence["ok"])
            self.assertEqual(evidence["api_version"], "v1")
            self.assertEqual(evidence["agent_id"], DemoFlow.AGENT_ID)
            self.assertEqual(evidence["input"], "自定义 HoloCubic 透明小电视描述")
            self.assertEqual(evidence["candidate_index"], 1)
            self.assertEqual(
                evidence["selected_candidate"]["project_uuid"], "uuid-1"
            )
            self.assertTrue(evidence["selection_confirmed"])
            self.assertEqual(evidence["final"], {"state": "completed", "busy": False, "error": None})
            self.assertEqual(evidence["config"]["signature_text"], "My Board")
            self.assertEqual(evidence["config"]["preferred_side"], "bottom")
            self.assertFalse(evidence["config"]["keep_decorative"])
            self.assertEqual(evidence["config"]["pick_index"], 1)

            steps = {step["step"]: step for step in evidence["steps"]}
            self.assertEqual(steps["create"]["status"], 201)
            self.assertEqual(steps["discover"]["status"], 202)
            self.assertEqual(steps["discover"]["polls"], 2)
            self.assertEqual(steps["discover"]["state"], "awaiting_choice")
            self.assertEqual(steps["discover"]["candidates"], 2)
            self.assertEqual(steps["select"]["status"], 200)
            self.assertEqual(steps["select"]["candidate_index"], 1)
            self.assertTrue(steps["select"]["selection_confirmed"])
            self.assertEqual(steps["configure"]["status"], 200)
            self.assertEqual(
                steps["configure"]["fields"],
                ["keep_decorative", "preferred_side", "signature_text"],
            )
            self.assertEqual(steps["execute"]["status"], 202)
            self.assertEqual(steps["execute"]["polls"], 2)
            self.assertEqual(steps["execute"]["state"], "completed")
            self.assertEqual(
                steps["artifacts"]["statuses"],
                {"workbench": 200, "bom": 200, "report": 200},
            )

            self.assertEqual(set(evidence["artifacts"]), {"workbench", "bom", "report"})
            expected_names = {
                "workbench": "agent-demo_workbench.html",
                "bom": "agent-demo_bom.csv",
                "report": "agent-demo_report.json",
            }
            for kind, body in flow.artifact_bodies.items():
                item = evidence["artifacts"][kind]
                path = Path(item["path"])
                self.assertTrue(path.is_file(), path)
                self.assertEqual(path.parent, Path(tmp).resolve())
                self.assertEqual(path.name, expected_names[kind])
                self.assertEqual(path.read_bytes(), body)
                self.assertEqual(item["bytes"], len(body))
                self.assertEqual(item["sha256"], hashlib.sha256(body).hexdigest())
                self.assertEqual(item["status"], 200)
                self.assertTrue(item["url"].startswith("/api/v1/agents/agent-demo/artifacts/"))

            # 请求顺序与 payload：discover -> select -> configure -> execute
            self.assertEqual(
                [
                    (r.get_method(), urllib.parse.urlsplit(r.full_url).path)
                    for r in server.requests
                ][:7],
                [
                    ("POST", "/api/v1/agents"),
                    ("POST", f"/api/v1/agents/{DemoFlow.AGENT_ID}/discoveries"),
                    ("GET", f"/api/v1/agents/{DemoFlow.AGENT_ID}"),
                    ("GET", f"/api/v1/agents/{DemoFlow.AGENT_ID}"),
                    ("POST", f"/api/v1/agents/{DemoFlow.AGENT_ID}/selection"),
                    ("PATCH", f"/api/v1/agents/{DemoFlow.AGENT_ID}/configuration"),
                    ("POST", f"/api/v1/agents/{DemoFlow.AGENT_ID}/executions"),
                ],
            )
            self.assertEqual(
                body_of(server.requests[1]),
                {"input": "自定义 HoloCubic 透明小电视描述"},
            )
            self.assertEqual(body_of(server.requests[4]), {"candidate_index": 1})
            self.assertEqual(
                body_of(server.requests[5]),
                {
                    "signature_text": "My Board",
                    "preferred_side": "bottom",
                    "keep_decorative": False,
                },
            )
            self.assertEqual(server.requests[5].get_method(), "PATCH")
            self.assertEqual(body_of(server.requests[6]), {})
            for request in server.requests:
                self.assertEqual(
                    headers_of(request).get("x-firstboard-token"), "demo-token"
                )
            self.assertNotIn("demo-token", out + err)

            artifact_requests = [
                request
                for request in server.requests
                if urllib.parse.urlsplit(request.full_url).path.endswith(
                    ("/artifacts/workbench", "/artifacts/bom", "/artifacts/report")
                )
            ]
            self.assertEqual(len(artifact_requests), 3)
            for request in artifact_requests:
                self.assertEqual(request.get_method(), "GET")
                self.assertEqual(headers_of(request).get("accept"), "*/*")

    def test_demo_timeout_reports_partial_steps_and_nonzero_exit(self):
        agent_id = "agent-demo-timeout"

        def handler(method, path, _body):
            if method == "POST" and path == "/api/v1/agents":
                return 201, make_snapshot(agent_id)
            if method == "POST" and path == f"/api/v1/agents/{agent_id}/discoveries":
                return 202, make_snapshot(agent_id, state="discovering", busy=True)
            if method == "GET" and path == f"/api/v1/agents/{agent_id}":
                return 200, make_snapshot(agent_id, state="discovering", busy=True)
            return ErrorResult(
                404, {"error": {"code": "API_NOT_FOUND", "message": "no route"}}
            )

        server = FakeServer(handler)
        with tempfile.TemporaryDirectory() as tmp:
            code, out, err = run_cli(
                server,
                [
                    "demo",
                    "--output-dir",
                    tmp,
                    "--timeout",
                    "0.05",
                    "--poll-interval",
                    "0.005",
                ],
            )
        self.assertEqual(code, 3)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["kind"], "timeout")
        self.assertEqual(payload["error"]["code"], "POLL_TIMEOUT")
        self.assertEqual(payload["agent_id"], agent_id)
        self.assertEqual(
            [step["step"] for step in payload["steps"]], ["create", "discover"]
        )
        self.assertEqual(payload["steps"][1]["status"], 202)
        self.assertTrue(payload["steps"][1]["accepted"])
        self.assertGreaterEqual(payload["error"]["polls"], 1)

    def test_demo_defaults_use_holocubic_description_and_index_zero(self):
        flow = DemoFlow()
        server = FakeServer(flow.handle)
        with tempfile.TemporaryDirectory() as tmp:
            code, out, err = run_cli(
                server,
                [
                    "demo",
                    "--output-dir",
                    tmp,
                    "--poll-interval",
                    "0.001",
                    "--poll-timeout",
                    "5",
                ],
            )
            self.assertEqual(code, 0, err)
            evidence = json.loads(out)
            self.assertTrue(evidence["ok"])
            discover_request = next(
                r
                for r in server.requests
                if r.get_method() == "POST"
                and urllib.parse.urlsplit(r.full_url).path.endswith("/discoveries")
            )
            discover_body = body_of(discover_request)
            self.assertIn("HoloCubic", discover_body["input"])
            self.assertEqual(discover_body["input"], api.DEFAULT_DEMO_INPUT)

            select_request = next(
                r
                for r in server.requests
                if r.get_method() == "POST"
                and urllib.parse.urlsplit(r.full_url).path.endswith("/selection")
            )
            self.assertEqual(body_of(select_request), {"candidate_index": 0})

            configure_request = next(
                r
                for r in server.requests
                if r.get_method() == "PATCH"
            )
            self.assertEqual(
                body_of(configure_request),
                {"signature_text": api.DEFAULT_DEMO_SIGNATURE},
            )
            self.assertEqual(evidence["selected_candidate"]["project_uuid"], "uuid-0")
            self.assertEqual(
                {item["filename"] for item in evidence["artifacts"].values()},
                {
                    "agent-demo_workbench.html",
                    "agent-demo_bom.csv",
                    "agent-demo_report.json",
                },
            )


class TestErrors(unittest.TestCase):
    def test_api_error_code_is_preserved_and_token_is_redacted(self):
        agent_id = "agent-select"

        def handler(method, path, _body):
            if method == "POST" and path == f"/api/v1/agents/{agent_id}/selection":
                return ErrorResult(
                    422,
                    {
                        "error": {
                            "code": "INVALID_CANDIDATE",
                            "message": "candidate_index 超出范围；token=super-secret-token",
                        }
                    },
                )
            return ErrorResult(
                404, {"error": {"code": "API_NOT_FOUND", "message": "no route"}}
            )

        server = FakeServer(handler)
        code, out, err = run_cli(
            server,
            [
                "select",
                agent_id,
                "--candidate-index",
                "9",
                "--token",
                "super-secret-token",
            ],
        )
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["kind"], "api")
        self.assertEqual(payload["error"]["status"], 422)
        self.assertEqual(payload["error"]["code"], "INVALID_CANDIDATE")
        self.assertIn("***", payload["error"]["message"])
        self.assertNotIn("super-secret-token", out + err)
        self.assertEqual(
            headers_of(server.requests[0]).get("x-firstboard-token"),
            "super-secret-token",
        )

    def test_agent_busy_409_is_failure(self):
        agent_id = "agent-busy"

        def handler(method, path, _body):
            if method == "POST" and path == f"/api/v1/agents/{agent_id}/executions":
                return ErrorResult(
                    409,
                    {
                        "error": {
                            "code": "AGENT_BUSY",
                            "message": "Agent 正在执行其他任务。",
                        }
                    },
                )
            return ErrorResult(
                404, {"error": {"code": "API_NOT_FOUND", "message": "no route"}}
            )

        server = FakeServer(handler)
        code, out, err = run_cli(server, ["execute", agent_id])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertEqual(payload["error"]["kind"], "api")
        self.assertEqual(payload["error"]["status"], 409)
        self.assertEqual(payload["error"]["code"], "AGENT_BUSY")

    def test_artifact_not_ready_404_is_failure(self):
        agent_id = "agent-artifact"

        def handler(method, path, _body):
            if method == "GET" and path == f"/api/v1/agents/{agent_id}":
                return 200, snapshot_with_artifacts(agent_id)
            if (
                method == "GET"
                and path == f"/api/v1/agents/{agent_id}/artifacts/workbench"
            ):
                return ErrorResult(
                    404,
                    {
                        "error": {
                            "code": "ARTIFACT_NOT_READY",
                            "message": "产物尚未生成。",
                        }
                    },
                )
            return ErrorResult(
                404, {"error": {"code": "API_NOT_FOUND", "message": "no route"}}
            )

        server = FakeServer(handler)
        with tempfile.TemporaryDirectory() as tmp:
            code, out, err = run_cli(
                server,
                [
                    "artifacts",
                    agent_id,
                    "--kind",
                    "workbench",
                    "--output-dir",
                    tmp,
                ],
            )
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertEqual(payload["error"]["kind"], "api")
        self.assertEqual(payload["error"]["status"], 404)
        self.assertEqual(payload["error"]["code"], "ARTIFACT_NOT_READY")

    def test_agent_error_state_is_failure(self):
        agent_id = "agent-error"

        def handler(method, path, _body):
            if method == "POST" and path == f"/api/v1/agents/{agent_id}/executions":
                return 202, make_snapshot(
                    agent_id, state="running", busy=True, selection_confirmed=True
                )
            if method == "GET" and path == f"/api/v1/agents/{agent_id}":
                return 200, make_snapshot(
                    agent_id,
                    state="error",
                    busy=False,
                    selection_confirmed=True,
                    error="生成失败：测试错误",
                )
            return ErrorResult(
                404, {"error": {"code": "API_NOT_FOUND", "message": "no route"}}
            )

        server = FakeServer(handler)
        code, out, err = run_cli(
            server,
            [
                "execute",
                agent_id,
                "--poll-interval",
                "0.001",
                "--poll-timeout",
                "1",
            ],
        )
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["kind"], "agent")
        self.assertEqual(payload["error"]["code"], "AGENT_ERROR")
        self.assertEqual(payload["error"]["state"], "error")
        self.assertEqual(payload["error"]["agent_id"], agent_id)
        self.assertIn("生成失败", payload["error"]["message"])

    def test_mutation_origin_blocked_403_is_surfaced(self):
        agent_id = "agent-origin"

        def handler(method, path, _body):
            if method == "POST" and path == f"/api/v1/agents/{agent_id}/selection":
                return ErrorResult(
                    403,
                    {
                        "error": {
                            "code": "ORIGIN_BLOCKED",
                            "message": "仅接受同源 mutation 请求。",
                        }
                    },
                )
            return ErrorResult(
                404, {"error": {"code": "API_NOT_FOUND", "message": "no route"}}
            )

        server = FakeServer(handler)
        code, out, err = run_cli(
            server, ["select", agent_id, "--candidate-index", "0"]
        )
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertEqual(payload["error"]["kind"], "api")
        self.assertEqual(payload["error"]["status"], 403)
        self.assertEqual(payload["error"]["code"], "ORIGIN_BLOCKED")

    def test_malformed_base_url_returns_structured_json_error(self):
        server = FakeServer(
            lambda *_args: (_ for _ in ()).throw(AssertionError("no request"))
        )
        code, out, err = run_cli(server, ["--base-url", "http://[::1", "health"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertEqual(payload["ok"], False)
        self.assertEqual(payload["error"]["kind"], "usage")
        self.assertEqual(payload["error"]["code"], "INVALID_ARGUMENTS")
        self.assertIn("--base-url", payload["error"]["message"])
        self.assertNotIn("Traceback", err)
        self.assertEqual(server.requests, [])

    def test_network_and_request_timeout_errors(self):
        def network_handler(_method, _path, _body):
            return urllib.error.URLError(ConnectionRefusedError("connection refused"))

        server = FakeServer(network_handler)
        code, out, err = run_cli(server, ["health", "--token", "hidden-token"])
        self.assertEqual(code, 4)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["kind"], "network")
        self.assertEqual(payload["error"]["code"], "NETWORK_ERROR")
        self.assertNotIn("hidden-token", out + err)

        def timeout_handler(_method, _path, _body):
            return urllib.error.URLError(TimeoutError("timed out"))

        server2 = FakeServer(timeout_handler)
        code, out, err = run_cli(server2, ["health", "--token", "hidden-token"])
        self.assertEqual(code, 3)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertEqual(payload["error"]["kind"], "timeout")
        self.assertEqual(payload["error"]["code"], "REQUEST_TIMEOUT")
        self.assertNotIn("hidden-token", out + err)

    def test_usage_errors_do_not_call_network(self):
        server = FakeServer(lambda *_args: (_ for _ in ()).throw(AssertionError("no request")))
        code, out, err = run_cli(server, ["configure", "agent-1"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertEqual(payload["error"]["kind"], "usage")
        self.assertEqual(payload["error"]["code"], "INVALID_ARGUMENTS")
        self.assertEqual(server.requests, [])

        server2 = FakeServer(lambda *_args: (_ for _ in ()).throw(AssertionError("no request")))
        code, out, err = run_cli(server2, ["select", "agent-1"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertEqual(server2.requests, [])
        self.assertIn("usage:", err)


class TestArtifactsCommand(unittest.TestCase):
    def _handler(self, agent_id: str):
        snapshot = snapshot_with_artifacts(agent_id)
        bodies = {
            "workbench": (b"<html>wb</html>", "text/html; charset=utf-8"),
            "bom": (b"Comment,Designator\n", "text/csv; charset=utf-8"),
            "report": (b'{"ok": true}\n', "application/json; charset=utf-8"),
        }

        def handler(method, path, _body):
            if method == "GET" and path == f"/api/v1/agents/{agent_id}":
                return 200, snapshot
            prefix = f"/api/v1/agents/{agent_id}/artifacts/"
            if method == "GET" and path.startswith(prefix):
                kind = path[len(prefix):]
                if kind in bodies:
                    body, content_type = bodies[kind]
                    headers = {"Content-Type": content_type}
                    if kind == "bom":
                        headers["Content-Disposition"] = (
                            'attachment; filename="../../board_bom.csv"'
                        )
                    return 200, body, headers
            return ErrorResult(
                404, {"error": {"code": "API_NOT_FOUND", "message": "no route"}}
            )

        return handler, bodies

    def test_download_all_three_artifacts_uses_snapshot_urls_and_safe_names(self):
        agent_id = "agent-art"
        handler, bodies = self._handler(agent_id)
        server = FakeServer(handler)
        with tempfile.TemporaryDirectory() as tmp:
            code, out, err = run_cli(
                server, ["artifacts", agent_id, "--output-dir", tmp]
            )
            self.assertEqual(code, 0, err)
            payload = json.loads(out)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["agent_id"], agent_id)
            self.assertEqual(set(payload["artifacts"]), {"workbench", "bom", "report"})
            for kind, (body, _content_type) in bodies.items():
                item = payload["artifacts"][kind]
                self.assertEqual(Path(item["path"]).read_bytes(), body)
                self.assertEqual(item["sha256"], hashlib.sha256(body).hexdigest())
                self.assertTrue(Path(item["path"]).parent.samefile(tmp))
            # 服务端文件名 ../../board_bom.csv 被清洗为单层文件名。
            self.assertEqual(
                Path(payload["artifacts"]["bom"]["path"]).name, "board_bom.csv"
            )
            self.assertEqual(
                Path(payload["artifacts"]["workbench"]["path"]).name,
                "agent-art_workbench.html",
            )
            self.assertEqual(
                Path(payload["artifacts"]["report"]["path"]).name,
                "agent-art_report.json",
            )

        # 单个产物 + 自定义输出路径
        handler2, bodies2 = self._handler(agent_id)
        server2 = FakeServer(handler2)
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "nested" / "custom-report.json"
            code, out, err = run_cli(
                server2,
                [
                    "artifacts",
                    agent_id,
                    "--kind",
                    "report",
                    "--output",
                    str(output),
                ],
            )
            self.assertEqual(code, 0, err)
            self.assertEqual(output.read_bytes(), bodies2["report"][0])
            payload = json.loads(out)
            self.assertEqual(payload["output_dir"], str(output.parent.resolve()))
            self.assertEqual(payload["artifacts"]["report"]["path"], str(output.resolve()))
            # 只下载 report，不触碰另外两个产物。
            artifact_paths = [
                urllib.parse.urlsplit(r.full_url).path
                for r in server2.requests
                if "/artifacts/" in urllib.parse.urlsplit(r.full_url).path
            ]
            self.assertEqual(artifact_paths, [f"/api/v1/agents/{agent_id}/artifacts/report"])


class TestRequestContracts(unittest.TestCase):
    def test_request_bodies_only_contain_contract_fields(self):
        agent_id = "agent-contract"

        def handler(method, path, _body):
            prefix = f"/api/v1/agents/{agent_id}"
            if method == "POST" and path == "/api/v1/agents":
                return 201, make_snapshot(agent_id)
            if method == "POST" and path == prefix + "/discoveries":
                return 202, make_snapshot(agent_id, state="discovering", busy=True)
            if method == "POST" and path == prefix + "/selection":
                return 200, make_snapshot(
                    agent_id, state="ready", selection_confirmed=True
                )
            if method == "PATCH" and path == prefix + "/configuration":
                return 200, make_snapshot(agent_id)
            if method == "POST" and path == prefix + "/executions":
                return 202, make_snapshot(agent_id, state="running", busy=True)
            if method == "POST" and path == prefix + "/messages":
                return 202, make_snapshot(agent_id)
            if method == "POST" and path == prefix + "/reset":
                return 200, make_snapshot(agent_id)
            return ErrorResult(
                404, {"error": {"code": "API_NOT_FOUND", "message": "no route"}}
            )

        server = FakeServer(handler)
        client = api.FirstBoardClient(
            base_url="http://127.0.0.1:8765", token="contract-token"
        )
        with mock.patch.object(api, "_open_url", side_effect=server):
            client.create_agent()
            client.discover(agent_id, "HoloCubic")
            client.select(agent_id, candidate_index=0)
            client.configure(
                agent_id,
                signature_text="My Board",
                preferred_side="bottom",
                keep_decorative=False,
            )
            client.execute(agent_id)
            client.message(agent_id, "状态")
            client.reset(agent_id)

        self.assertEqual(
            [body_of(request) for request in server.requests],
            [
                {},
                {"input": "HoloCubic"},
                {"candidate_index": 0},
                {
                    "signature_text": "My Board",
                    "preferred_side": "bottom",
                    "keep_decorative": False,
                },
                {},
                {"message": "状态"},
                {},
            ],
        )
        self.assertEqual(
            [request.get_method() for request in server.requests],
            ["POST", "POST", "POST", "PATCH", "POST", "POST", "POST"],
        )
        for request in server.requests:
            self.assertEqual(
                headers_of(request).get("x-firstboard-token"), "contract-token"
            )

    def test_unknown_field_422_is_preserved(self):
        agent_id = "agent-unknown"

        def handler(method, path, _body):
            if method == "POST" and path == f"/api/v1/agents/{agent_id}/messages":
                return ErrorResult(
                    422,
                    {
                        "error": {
                            "code": "UNKNOWN_FIELD",
                            "message": "JSON body 含契约外字段。",
                        }
                    },
                )
            return ErrorResult(
                404, {"error": {"code": "API_NOT_FOUND", "message": "no route"}}
            )

        server = FakeServer(handler)
        client = api.FirstBoardClient(base_url="http://127.0.0.1:8765")
        with mock.patch.object(api, "_open_url", side_effect=server):
            with self.assertRaises(api.ApiError) as ctx:
                client.message(agent_id, "状态")
        self.assertEqual(ctx.exception.status, 422)
        self.assertEqual(ctx.exception.code, "UNKNOWN_FIELD")
        self.assertEqual(body_of(server.requests[0]), {"message": "状态"})


class _RedirectorHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def do_GET(self):
        headers = {key.lower(): value for key, value in self.headers.items()}
        self.server.requests.append((self.path, headers))
        self.send_response(302)
        self.send_header("Location", self.server.target_url + "/leak")
        self.send_header("Content-Length", "0")
        self.end_headers()


class _RedirectTargetHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def do_GET(self):
        headers = {key.lower(): value for key, value in self.headers.items()}
        self.server.requests.append((self.path, headers))
        body = b'{"ok": true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class TestCrossOriginRedirect(unittest.TestCase):
    def test_cross_origin_redirect_is_blocked_for_json_and_artifacts(self):
        target = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _RedirectTargetHandler)
        redirector = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), _RedirectorHandler
        )
        target.requests = []
        redirector.requests = []
        redirector.target_url = f"http://127.0.0.1:{target.server_address[1]}"
        threads = [
            threading.Thread(
                target=server.serve_forever,
                kwargs={"poll_interval": 0.05},
                daemon=True,
            )
            for server in (target, redirector)
        ]
        for thread in threads:
            thread.start()
        try:
            base_url = f"http://127.0.0.1:{redirector.server_address[1]}"

            # JSON 端点：health 返回 302，不自动跟随，CLI 输出结构化网络错误。
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = api.main(
                    ["health", "--base-url", base_url, "--token", "redirect-secret"]
                )
            self.assertEqual(code, api.EXIT_NETWORK)
            self.assertEqual(out.getvalue(), "")
            payload = json.loads(err.getvalue())
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["error"]["kind"], "network")
            self.assertEqual(payload["error"]["code"], "REDIRECT_BLOCKED")
            self.assertEqual(payload["error"]["status"], 302)
            self.assertEqual(
                payload["error"]["location"], redirector.target_url + "/leak"
            )
            self.assertNotIn("redirect-secret", out.getvalue() + err.getvalue())

            # artifacts 下载：同一传输层，跨源 302 同样在第二跳前拦截。
            client = api.FirstBoardClient(base_url=base_url, token="redirect-secret")
            snapshot = {
                "artifacts": {
                    "report_url": "/api/v1/agents/agent-1/artifacts/report"
                }
            }
            with self.assertRaises(api.RedirectBlockedError) as ctx:
                client.fetch_artifact("agent-1", "report", snapshot=snapshot)
            self.assertEqual(ctx.exception.kind, "network")
            self.assertEqual(ctx.exception.code, "REDIRECT_BLOCKED")
            self.assertEqual(ctx.exception.status, 302)
            self.assertEqual(ctx.exception.exit_code, api.EXIT_NETWORK)

            # 第二跳目标从未被访问，因此不会收到 X-FirstBoard-Token。
            self.assertEqual(target.requests, [])
            self.assertEqual(len(redirector.requests), 2)
            for _path, headers in redirector.requests:
                self.assertEqual(
                    headers.get("x-firstboard-token"), "redirect-secret"
                )
        finally:
            for server in (redirector, target):
                server.shutdown()
                server.server_close()


class TestOpenAPI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = json.loads(OPENAPI_PATH.read_text(encoding="utf-8"))

    def test_openapi_31_required_routes_and_security(self):
        doc = self.doc
        self.assertEqual(doc["openapi"], "3.1.0")
        paths = doc["paths"]
        expected = {
            "/api/v1/health": {"get"},
            "/api/v1/openapi.json": {"get"},
            "/api/v1/agents": {"post"},
            "/api/v1/agents/{id}": {"get"},
            "/api/v1/agents/{id}/discoveries": {"post"},
            "/api/v1/agents/{id}/selection": {"post"},
            "/api/v1/agents/{id}/configuration": {"patch"},
            "/api/v1/agents/{id}/executions": {"post"},
            "/api/v1/agents/{id}/messages": {"post"},
            "/api/v1/agents/{id}/reset": {"post"},
            "/api/v1/agents/{id}/artifacts/{kind}": {"get"},
        }
        for path, methods in expected.items():
            self.assertIn(path, paths, path)
            for method in methods:
                self.assertIn(method, paths[path], f"{method} {path}")

        schemes = doc["components"]["securitySchemes"]
        self.assertEqual(schemes["FirstBoardToken"]["type"], "apiKey")
        self.assertEqual(schemes["FirstBoardToken"]["in"], "header")
        self.assertEqual(schemes["FirstBoardToken"]["name"], "X-FirstBoard-Token")
        self.assertEqual(schemes["FirstBoardBearer"]["type"], "http")
        self.assertEqual(schemes["FirstBoardBearer"]["scheme"], "bearer")
        security = doc["security"]
        self.assertIn({}, security)
        self.assertIn({"FirstBoardToken": []}, security)
        self.assertIn({"FirstBoardBearer": []}, security)

        responses = doc["components"]["responses"]
        self.assertIn("ForbiddenMutation", responses)
        self.assertIn("ORIGIN_BLOCKED", responses["ForbiddenMutation"]["description"])
        self.assertNotIn("ORIGIN_BLOCKED", responses["Forbidden"]["description"])
        mutation_ops = {
            ("post", "/api/v1/agents"),
            ("post", "/api/v1/agents/{id}/discoveries"),
            ("post", "/api/v1/agents/{id}/selection"),
            ("patch", "/api/v1/agents/{id}/configuration"),
            ("post", "/api/v1/agents/{id}/executions"),
            ("post", "/api/v1/agents/{id}/messages"),
            ("post", "/api/v1/agents/{id}/reset"),
        }
        for method, path in mutation_ops:
            self.assertEqual(
                paths[path][method]["responses"]["403"]["$ref"],
                "#/components/responses/ForbiddenMutation",
            )
        for path in (
            "/api/v1/health",
            "/api/v1/openapi.json",
            "/api/v1/agents/{id}",
            "/api/v1/agents/{id}/artifacts/{kind}",
        ):
            self.assertEqual(
                paths[path]["get"]["responses"]["403"]["$ref"],
                "#/components/responses/Forbidden",
            )
        openapi_responses = paths["/api/v1/openapi.json"]["get"]["responses"]
        self.assertIn("404", openapi_responses)
        self.assertIn("OPENAPI_NOT_FOUND", openapi_responses["404"]["description"])
        self.assertIn("UNKNOWN_FIELD", responses["Unprocessable"]["description"])

        # 异步语义与轮询说明应出现在契约中。
        self.assertIn("异步", doc["info"]["description"])
        self.assertIn("busy=false", doc["info"]["description"])
        self.assertIn("UNKNOWN_FIELD", doc["info"]["description"])

    def test_openapi_components_cover_contract(self):
        doc = self.doc
        schemas = doc["components"]["schemas"]
        snapshot_required = set(schemas["AgentSnapshot"]["required"])
        self.assertTrue(
            {
                "session_id",
                "agent_id",
                "api_version",
                "state",
                "busy",
                "selection_confirmed",
                "candidates",
                "config",
                "report",
                "artifacts",
                "error",
                "created_at",
                "updated_at",
                "allowed_actions",
                "control",
            }.issubset(snapshot_required)
        )
        control_required = set(schemas["AgentControl"]["required"])
        self.assertEqual(
            control_required,
            {
                "discover_url",
                "select_url",
                "configure_url",
                "execute_url",
                "messages_url",
                "status_url",
            },
        )
        health_required = set(schemas["Health"]["required"])
        self.assertTrue(
            {
                "service",
                "api_version",
                "status",
                "engine",
                "authentication",
                "capabilities",
            }.issubset(health_required)
        )
        self.assertEqual(schemas["Error"]["required"], ["error"])
        self.assertEqual(schemas["Error"]["properties"]["error"]["required"], ["code", "message"])
        error_code_description = schemas["Error"]["properties"]["error"]["properties"]["code"]["description"]
        for code in ("UNKNOWN_FIELD", "ORIGIN_BLOCKED", "OPENAPI_NOT_FOUND"):
            self.assertIn(code, error_code_description)

        # JSON body 白名单：additionalProperties=false 且只含契约字段。
        expected_request_properties = {
            "CreateAgentRequest": set(),
            "ExecuteRequest": set(),
            "ResetRequest": set(),
            "DiscoverRequest": {"input"},
            "ConfigurationPatch": {"signature_text", "preferred_side", "keep_decorative"},
            "MessageRequest": {"message"},
        }
        for name, properties in expected_request_properties.items():
            schema = schemas[name]
            self.assertIs(schema["additionalProperties"], False, name)
            self.assertEqual(set(schema.get("properties", {})), properties, name)
            self.assertIn("UNKNOWN_FIELD", schema["description"], name)
        selection = schemas["SelectionRequest"]
        self.assertEqual(len(selection["oneOf"]), 2)
        self.assertEqual(
            [set(branch["properties"]) for branch in selection["oneOf"]],
            [{"project_uuid"}, {"candidate_index"}],
        )
        for branch in selection["oneOf"]:
            self.assertIs(branch["additionalProperties"], False)
        self.assertIn("UNKNOWN_FIELD", selection["description"])

        paths = doc["paths"]
        for path, item in paths.items():
            for method, operation in item.items():
                if isinstance(operation, dict) and "requestBody" in operation:
                    self.assertIn(
                        "422",
                        operation["responses"],
                        f"{method} {path} 缺少未知字段 422 响应",
                    )
        message_example = paths["/api/v1/agents/{id}/messages"]["post"]["requestBody"][
            "content"
        ]["application/json"]["example"]
        self.assertEqual(message_example, {"message": "选第 2 个"})
        self.assertIn("201", paths["/api/v1/agents"]["post"]["responses"])
        self.assertIn("202", paths["/api/v1/agents/{id}/discoveries"]["post"]["responses"])
        self.assertIn("202", paths["/api/v1/agents/{id}/executions"]["post"]["responses"])
        self.assertIn("200", paths["/api/v1/agents/{id}/selection"]["post"]["responses"])
        self.assertIn("200", paths["/api/v1/agents/{id}/configuration"]["patch"]["responses"])
        self.assertIn("202", paths["/api/v1/agents/{id}/messages"]["post"]["responses"])
        self.assertIn("200", paths["/api/v1/agents/{id}/reset"]["post"]["responses"])
        artifact_responses = paths["/api/v1/agents/{id}/artifacts/{kind}"]["get"]["responses"]
        self.assertIn("200", artifact_responses)
        self.assertIn("404", artifact_responses)
        err_codes = artifact_responses["404"]["content"]["application/json"]["schema"]
        self.assertIn("Error", json.dumps(err_codes))

    def test_openapi_refs_resolve(self):
        doc = self.doc
        refs: list[str] = []

        def walk(node):
            if isinstance(node, dict):
                if isinstance(node.get("$ref"), str):
                    refs.append(node["$ref"])
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)

        walk(doc)
        self.assertTrue(refs)
        for ref in refs:
            self.assertTrue(ref.startswith("#/"), ref)
            node = doc
            for part in ref[2:].split("/"):
                part = part.replace("~1", "/").replace("~0", "~")
                self.assertIn(part, node, f"broken $ref {ref}")
                node = node[part]


if __name__ == "__main__":
    unittest.main()
