# -*- coding: utf-8 -*-
"""FirstBoard 零额外框架依赖的本地 Web 服务。"""

from __future__ import annotations

import json
import mimetypes
import os
import threading
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlsplit

from src.agent import FirstBoardAgent

WEB_ROOT = Path(__file__).resolve().parents[1] / "web"
MAX_JSON_BODY = 32 * 1024


class RequestError(ValueError):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


class FirstBoardSessionStore:
    """内存会话仓库；所有真实任务共享单 worker，串行使用网络客户端与 EDA 引擎。"""

    def __init__(self, output_root: Optional[str] = None, agent_factory=None, max_sessions: int = 64) -> None:
        self.output_root = os.path.abspath(output_root or os.path.join(WEB_ROOT.parent, "output", "web_sessions"))
        self.max_sessions = max_sessions
        self._sessions: Dict[str, FirstBoardAgent] = {}
        self._lock = threading.RLock()
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="firstboard-worker")
        self._agent_factory = agent_factory

    def create(self) -> FirstBoardAgent:
        with self._lock:
            if len(self._sessions) >= self.max_sessions:
                removable = next((sid for sid, agent in self._sessions.items() if not agent.snapshot()["busy"]), None)
                if removable:
                    del self._sessions[removable]
            if self._agent_factory:
                agent = self._agent_factory()
            else:
                # 先构造以获得随机 ID，再将会话输出绑定到自己的私有目录。
                agent = FirstBoardAgent(executor=self.executor)
                agent.output_root = os.path.join(self.output_root, agent.session_id)
            self._sessions[agent.session_id] = agent
            return agent

    def get(self, session_id: str) -> Optional[FirstBoardAgent]:
        with self._lock:
            return self._sessions.get(session_id)

    def count(self) -> int:
        with self._lock:
            return len(self._sessions)

    def close(self) -> None:
        self.executor.shutdown(wait=False, cancel_futures=True)


class FirstBoardHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: Tuple[str, int], store: FirstBoardSessionStore, allowed_hosts) -> None:
        super().__init__(address, FirstBoardRequestHandler)
        self.store = store
        self.allowed_hosts = allowed_hosts

    def server_close(self) -> None:
        self.store.close()
        super().server_close()


class FirstBoardRequestHandler(BaseHTTPRequestHandler):
    server_version = "FirstBoard/1.1"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:
        print(f"[FirstBoard Web] {self.address_string()} - {fmt % args}")

    @property
    def store(self) -> FirstBoardSessionStore:
        return self.server.store  # type: ignore[attr-defined]

    def do_GET(self) -> None:
        try:
            if not self._valid_host():
                self._json_error(403, "HOST_BLOCKED", "Host 校验失败，请使用启动命令输出的本地地址。")
                return
            path = urlsplit(self.path).path
            if path == "/api/health":
                self._send_json(200, {"service": "firstboard-web-agent", "status": "ok", "version": "1.1.0", "sessions": self.store.count(), "worker_count": 1})
                return
            if path.startswith("/api/sessions/"):
                parts = path.strip("/").split("/")
                if len(parts) == 3:
                    agent = self.store.get(parts[2])
                    if not agent:
                        self._json_error(404, "SESSION_NOT_FOUND", "会话不存在或已被清理。")
                        return
                    self._send_json(200, agent.snapshot())
                    return
                if len(parts) == 4 and parts[3] in {"workbench", "bom", "report"}:
                    agent = self.store.get(parts[2])
                    if not agent:
                        self._json_error(404, "SESSION_NOT_FOUND", "会话不存在或已被清理。")
                        return
                    self._send_artifact(agent, parts[3])
                    return
                self._json_error(404, "API_NOT_FOUND", "未知 API。")
                return
            self._send_static(path)
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            self._json_error(500, "INTERNAL_ERROR", f"请求处理失败：{exc}")

    def do_POST(self) -> None:
        try:
            if not self._valid_host() or not self._valid_origin():
                self._json_error(403, "ORIGIN_BLOCKED", "仅接受来自 FirstBoard 本地页面的请求。")
                return
            if self.headers.get("X-FirstBoard-Client") != "web":
                self._json_error(403, "CLIENT_HEADER_REQUIRED", "缺少 FirstBoard 客户端校验头。")
                return
            path = urlsplit(self.path).path
            if path == "/api/sessions":
                self._require_json_content_type()
                self._read_json()
                agent = self.store.create()
                self._send_json(201, agent.snapshot())
                return
            parts = path.strip("/").split("/")
            if len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "messages":
                self._require_json_content_type()
                agent = self.store.get(parts[2])
                if not agent:
                    self._json_error(404, "SESSION_NOT_FOUND", "会话不存在或已被清理。")
                    return
                payload = self._read_json()
                message = payload.get("message")
                if not isinstance(message, str):
                    self._json_error(422, "INVALID_MESSAGE", "message 必须是字符串。")
                    return
                try:
                    snapshot = agent.handle_message(message, background=True)
                except ValueError as exc:
                    self._json_error(422, "INVALID_MESSAGE", str(exc))
                    return
                self._send_json(202, snapshot)
                return
            self._json_error(404, "API_NOT_FOUND", "未知 API。")
        except RequestError as exc:
            self._json_error(exc.status, exc.code, str(exc))
        except ValueError as exc:
            self._json_error(400, "INVALID_JSON", str(exc))
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            self._json_error(500, "INTERNAL_ERROR", f"请求处理失败：{exc}")

    def _valid_host(self) -> bool:
        allowed = self.server.allowed_hosts  # type: ignore[attr-defined]
        if allowed is None:
            return True
        try:
            host = (urlsplit("//" + (self.headers.get("Host") or "")).hostname or "").lower()
        except ValueError:
            return False
        return host in allowed

    def _valid_origin(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True  # CLI / Skill；自定义请求头仍必需，浏览器跨站表单无法伪造。
        try:
            origin_parts = urlsplit(origin)
            host_header = self.headers.get("Host") or ""
            return origin_parts.scheme == "http" and origin_parts.netloc.lower() == host_header.lower()
        except ValueError:
            return False

    def _require_json_content_type(self) -> None:
        if (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower() != "application/json":
            raise ValueError("Content-Type 必须为 application/json。")

    def _read_json(self) -> Dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError as exc:
            raise ValueError("Content-Length 无效。") from exc
        if length <= 0:
            raise ValueError("请求体不能为空。")
        if length > MAX_JSON_BODY:
            raise RequestError(413, "BODY_TOO_LARGE", "JSON 请求体不能超过 32 KiB。")
        raw = self.rfile.read(length)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("JSON 顶层必须是对象。")
        return data

    def _send_static(self, path: str) -> None:
        files = {"/": "index.html", "/index.html": "index.html", "/app.js": "app.js", "/styles.css": "styles.css"}
        if path == "/favicon.ico":
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        name = files.get(path)
        if not name:
            self._json_error(404, "NOT_FOUND", "页面不存在。")
            return
        file_path = WEB_ROOT / name
        content_type = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8"}[file_path.suffix]
        self._send_bytes(200, file_path.read_bytes(), content_type, csp="default-src 'self'; img-src 'self' https: data:; style-src 'self'; script-src 'self'; connect-src 'self'; frame-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'self'")

    def _send_artifact(self, agent: FirstBoardAgent, kind: str) -> None:
        path = agent.artifact_path(kind)
        if not path:
            self._json_error(404, "ARTIFACT_NOT_READY", "该产物尚未生成或不在当前会话产物白名单内。")
            return
        content_type = "text/html; charset=utf-8" if kind == "workbench" else ("text/csv; charset=utf-8" if kind == "bom" else "application/json; charset=utf-8")
        disposition = "inline" if kind == "workbench" else f'attachment; filename="{path.name}"'
        csp = None
        if kind == "workbench":
            # 真实报告允许内联 3D 脚本，但禁止连接会话 API、EDA Bridge 和其他网络接口。
            csp = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: https:; connect-src 'none'; font-src data:; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'"
        body = path.read_bytes()
        if kind == "workbench":
            # 磁盘上的 CLI 工作台保留 Bridge 能力；仅 Web 响应显式禁用初始化探测与执行。
            body = path.read_text(encoding="utf-8").replace(
                '"bridgePortStart":', '"bridgeEnabled": false, "bridgePortStart":', 1
            ).encode("utf-8")
        self._send_bytes(200, body, content_type, content_disposition=disposition, csp=csp)

    def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8")

    def _json_error(self, status: int, code: str, message: str) -> None:
        self._send_json(status, {"error": {"code": code, "message": message}})

    def _send_bytes(self, status: int, body: bytes, content_type: str, content_disposition: Optional[str] = None, csp: Optional[str] = None) -> None:
        self.send_response(status)
        self.close_connection = True
        self.send_header("Connection", "close")
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if content_disposition:
            self.send_header("Content-Disposition", content_disposition)
        if csp:
            self.send_header("Content-Security-Policy", csp)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)


def create_web_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    allow_remote: bool = False,
    store: Optional[FirstBoardSessionStore] = None,
) -> FirstBoardHTTPServer:
    loopback = host in {"127.0.0.1", "localhost", "::1"}
    if not loopback and not allow_remote:
        raise ValueError("非回环监听必须显式设置 allow_remote=True；生产使用还应有独立访问控制。")
    if not 0 <= int(port) <= 65535:
        raise ValueError("端口必须在 0 到 65535 之间。")
    allowed_hosts = {"127.0.0.1", "localhost", "::1"} if loopback else (None if host == "0.0.0.0" else {host.lower()})
    return FirstBoardHTTPServer((host, int(port)), store or FirstBoardSessionStore(), allowed_hosts)


def run_web_server(host: str = "127.0.0.1", port: int = 8765, open_browser: bool = False, allow_remote: bool = False) -> int:
    server = create_web_server(host=host, port=port, allow_remote=allow_remote)
    actual_host, actual_port = server.server_address[:2]
    display_host = "127.0.0.1" if actual_host in {"0.0.0.0", "::"} else actual_host
    url = f"http://{display_host}:{actual_port}"
    print("=" * 68)
    print("FirstBoard 本地 Web 对话 Agent 已启动")
    print(f"打开：{url}")
    print("默认仅本机访问；按 Ctrl+C 停止。Agent 不会自动下单。")
    print("=" * 68, flush=True)
    if open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        print("\nFirstBoard Web 已停止。")
    finally:
        server.server_close()
    return 0
