#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FirstBoard Agent 控制 API v1 的独立客户端（纯 Python 标准库）。

默认连接 http://127.0.0.1:8765。鉴权 token 通过 ``--token`` 或环境变量
``FIRSTBOARD_API_TOKEN`` 提供，仅放入请求头，不在任何输出中打印。

约定：
- 成功结果以 JSON 写入 stdout；失败以结构化 JSON 写入 stderr，并返回非零退出码。
- 退出码：0 成功；1 API/Agent/协议/IO 错误；2 用法错误；3 超时；4 网络错误。
- 异步操作返回 202 只代表「已受理」。discover/execute/demo 会轮询
  GET /api/v1/agents/{id}，直到 busy=false（执行还要求 state 进入终态）。
- 只依赖 Python 标准库 urllib。
"""

import argparse
import hashlib
import http.client
import json
import math
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

DEFAULT_BASE_URL = "http://127.0.0.1:8765"
DEFAULT_TIMEOUT = 30.0
DEFAULT_POLL_TIMEOUT = 600.0
DEFAULT_POLL_INTERVAL = 1.0

DEFAULT_DEMO_INPUT = "HoloCubic 透明小电视：透明小方块里有个太空人转圈显示天气"
DEFAULT_DEMO_SIGNATURE = "Holo @FirstBoard"
DEFAULT_DEMO_OUTPUT_DIR = "firstboard_demo_artifacts"
DEFAULT_DEMO_CANDIDATE_INDEX = 0

API_VERSION = "v1"
TOKEN_ENV = "FIRSTBOARD_API_TOKEN"
TOKEN_HEADER = "X-FirstBoard-Token"
MAX_JSON_BYTES = 32 * 1024
ARTIFACT_KINDS = ("workbench", "bom", "report")
ARTIFACT_EXTENSIONS = {"workbench": ".html", "bom": ".csv", "report": ".json"}
FINAL_STATES = ("completed", "error")

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_TIMEOUT = 3
EXIT_NETWORK = 4

_UNSET = object()


# ---------------------------------------------------------------------------
# 异常：统一转换为结构化错误
# ---------------------------------------------------------------------------


class ClientFailure(Exception):
    """可被 CLI 序列化为 ``{"error": {...}}`` 的客户端错误。"""

    kind = "error"
    code = "CLIENT_ERROR"
    exit_code = EXIT_ERROR

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status: int | None = None,
        method: str | None = None,
        path: str | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        self.status = status
        self.method = method
        self.path = path
        self.extra = dict(extra or {})

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"kind": self.kind, "code": self.code, "message": self.message}
        if self.status is not None:
            data["status"] = self.status
        if self.method:
            data["method"] = self.method
        if self.path:
            data["path"] = self.path
        data.update(self.extra)
        return data


class ApiError(ClientFailure):
    """服务端返回的非 2xx 响应，保留真实 HTTP 状态与错误码。"""

    kind = "api"

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        method: str | None = None,
        path: str | None = None,
    ) -> None:
        super().__init__(message, code=code, status=status, method=method, path=path)


class TransportError(ClientFailure):
    """网络层错误；请求超时与一般网络错误使用不同退出码。"""

    def __init__(
        self,
        transport_kind: str,
        message: str,
        *,
        method: str | None = None,
        path: str | None = None,
        timed_out: bool = False,
    ) -> None:
        super().__init__(
            message,
            code="REQUEST_TIMEOUT" if timed_out else "NETWORK_ERROR",
            method=method,
            path=path,
        )
        self.kind = "timeout" if timed_out else "network"
        self.exit_code = EXIT_TIMEOUT if timed_out else EXIT_NETWORK


class RedirectBlockedError(ClientFailure):
    """客户端拦截到 3xx 重定向，未向 Location 发起第二跳。"""

    kind = "network"
    exit_code = EXIT_NETWORK

    def __init__(
        self,
        status: int,
        location: str,
        *,
        method: str | None = None,
        path: str | None = None,
    ) -> None:
        super().__init__(
            f"{method} {path} 返回 HTTP {status} 重定向，已停止跟随；Location 目标不会收到凭据。",
            code="REDIRECT_BLOCKED",
            status=status,
            method=method,
            path=path,
            extra={"location": location},
        )


class WaitTimeoutError(ClientFailure):
    """轮询预算耗尽。"""

    kind = "timeout"
    code = "POLL_TIMEOUT"
    exit_code = EXIT_TIMEOUT

    def __init__(
        self,
        message: str,
        *,
        agent_id: str,
        polls: int,
        elapsed: float,
        last_snapshot: Mapping[str, Any] | None = None,
        method: str | None = None,
        path: str | None = None,
    ) -> None:
        extra: dict[str, Any] = {
            "agent_id": agent_id,
            "polls": polls,
            "elapsed_seconds": round(elapsed, 3),
        }
        if isinstance(last_snapshot, Mapping):
            extra["last_state"] = last_snapshot.get("state")
            extra["last_busy"] = last_snapshot.get("busy")
            if last_snapshot.get("error") is not None:
                extra["last_error"] = last_snapshot.get("error")
        super().__init__(message, method=method, path=path, extra=extra)


class AgentStateError(ClientFailure):
    """Agent 最终状态为 error，或发现/执行结果不符合成功条件。"""

    kind = "agent"

    def __init__(
        self,
        code: str,
        message: str,
        *,
        agent_id: str | None = None,
        state: str | None = None,
        snapshot_error: str | None = None,
    ) -> None:
        extra: dict[str, Any] = {}
        if agent_id:
            extra["agent_id"] = agent_id
        if state is not None:
            extra["state"] = state
        if snapshot_error is not None:
            extra["agent_error"] = snapshot_error
        super().__init__(message, code=code, extra=extra)


class ProtocolError(ClientFailure):
    """响应不符合 v1 契约（状态码、JSON、字段类型等）。"""

    kind = "protocol"

    def __init__(
        self,
        message: str,
        *,
        method: str | None = None,
        path: str | None = None,
        status: int | None = None,
    ) -> None:
        super().__init__(
            message,
            code="INVALID_RESPONSE",
            status=status,
            method=method,
            path=path,
        )


class UsageError(ClientFailure):
    kind = "usage"
    exit_code = EXIT_USAGE

    def __init__(self, message: str) -> None:
        super().__init__(message, code="INVALID_ARGUMENTS")


class IoErrorFailure(ClientFailure):
    kind = "io"

    def __init__(self, message: str) -> None:
        super().__init__(message, code="IO_ERROR")


class CommandError(Exception):
    """为 demo 失败附加 agent_id 与已执行步骤证据。"""

    def __init__(
        self,
        cause: ClientFailure,
        *,
        agent_id: str | None = None,
        steps: Sequence[Mapping[str, Any]] | None = None,
    ) -> None:
        super().__init__(str(cause))
        self.cause = cause
        self.agent_id = agent_id
        self.steps = list(steps) if steps is not None else None


@dataclass
class ArtifactDownload:
    kind: str
    url: str
    status: int
    headers: Mapping[str, str]
    body: bytes


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------


def _redact(text: str, secret: str) -> str:
    if not secret:
        return text
    return text.replace(secret, "***")


def _same_origin(left: str, right: str) -> bool:
    try:
        a = urllib.parse.urlsplit(left)
        b = urllib.parse.urlsplit(right)
    except ValueError:
        return False
    return (a.scheme.lower(), a.netloc.lower()) == (b.scheme.lower(), b.netloc.lower())


class _RedirectBlocked(Exception):
    """由禁止重定向的 handler 抛出，交由 _request 转为结构化错误。"""

    def __init__(self, status: int, location: str) -> None:
        super().__init__(f"HTTP {status} redirect to {location}")
        self.status = status
        self.location = location


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """显式拦截 301/302/303/307/308，任何 Location 都不会被访问。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if fp is not None:
            try:
                fp.close()
            except Exception:
                pass
        raise _RedirectBlocked(int(code), str(newurl))


def _open_url(request: urllib.request.Request, timeout: float):
    """使用禁止自动重定向的 opener 发送请求。"""

    opener = urllib.request.build_opener(_NoRedirectHandler())
    return opener.open(request, timeout=timeout)


def _parse_error_body(raw: bytes, status: int) -> tuple[str, str]:
    """解析 ``{"error":{"code","message"}}``；解析失败时退化为 HTTP_<status>。"""

    text = raw.decode("utf-8", "replace").strip()
    if text:
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict):
            error = payload.get("error")
            if isinstance(error, dict):
                code = error.get("code") if isinstance(error.get("code"), str) else f"HTTP_{status}"
                message = error.get("message") if isinstance(error.get("message"), str) else text[:2000]
                return code, message
    return f"HTTP_{status}", text[:2000] if text else f"HTTP {status}"


def _expect_object(data: Any, context: str) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ProtocolError(f"{context} 的响应顶层不是 JSON 对象。")
    return data


def _accepted_object(data: Any, context: str) -> dict[str, Any] | None:
    """202 响应允许为空；非空时必须是 JSON 对象。"""

    if data is None:
        return None
    if isinstance(data, dict):
        return data
    raise ProtocolError(f"{context} 的 202 响应不是 JSON 对象。")


def normalize_base_url(value: str) -> str:
    if not isinstance(value, str):
        raise UsageError("--base-url 必须是字符串。")
    value = value.strip()
    if not value:
        raise UsageError("--base-url 必须是非空地址。")
    try:
        parsed = urllib.parse.urlsplit(value)
    except ValueError as exc:
        raise UsageError(f"--base-url 解析失败：{exc}") from exc
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise UsageError("--base-url 必须是 http:// 或 https:// 开头的绝对地址。")
    if parsed.query or parsed.fragment:
        raise UsageError("--base-url 不支持查询参数或片段。")
    return value.rstrip("/")


def agent_id_from_snapshot(snapshot: Any) -> str:
    """从 snapshot 中取 agent_id；若同时存在 session_id 则校验两者一致。"""

    if not isinstance(snapshot, dict):
        raise ProtocolError("快照顶层不是 JSON 对象。")
    agent_id = snapshot.get("agent_id")
    session_id = snapshot.get("session_id")
    chosen = agent_id if isinstance(agent_id, str) and agent_id else session_id
    if not isinstance(chosen, str) or not chosen:
        raise ProtocolError("快照缺少 agent_id / session_id。")
    if isinstance(agent_id, str) and isinstance(session_id, str) and agent_id != session_id:
        raise ProtocolError(
            f"快照 agent_id 与 session_id 不一致：{agent_id!r} != {session_id!r}。"
        )
    return chosen


def _filename_from_content_disposition(value: str) -> str:
    if not value:
        return ""
    match = re.search(r"filename\*\s*=\s*(?:UTF-8''|utf-8'')([^;]+)", value, re.IGNORECASE)
    if match:
        try:
            return urllib.parse.unquote(match.group(1).strip().strip('"'))
        except Exception:
            pass
    match = re.search(r'filename\s*=\s*"([^"]*)"', value, re.IGNORECASE)
    if match:
        return match.group(1)
    match = re.search(r"filename\s*=\s*([^;]+)", value, re.IGNORECASE)
    if match:
        return match.group(1).strip().strip('"')
    return ""


def _safe_filename(name: str) -> str:
    name = str(name or "").replace("\\", "/").split("/")[-1].strip().strip('"').strip()
    name = re.sub(r"[\x00-\x1f\x7f]", "_", name)
    if not name or name in (".", ".."):
        return ""
    return name


def artifact_filename(download: ArtifactDownload, agent_id: str) -> str:
    """优先使用服务端 Content-Disposition 的文件名，否则用 agent_id_kind.ext。"""

    from_header = _safe_filename(
        _filename_from_content_disposition(str(download.headers.get("content-disposition", "")))
    )
    if from_header:
        return from_header
    agent_part = _safe_filename(agent_id) or "agent"
    extension = ARTIFACT_EXTENSIONS.get(download.kind, ".bin")
    return f"{agent_part}_{download.kind}{extension}"


def save_artifact(
    download: ArtifactDownload,
    *,
    agent_id: str,
    dest_dir: str | os.PathLike[str] | None = None,
    output_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """把已下载的产物写入磁盘，并返回路径/大小/SHA-256 证据。"""

    try:
        if output_path is not None:
            path = Path(output_path).expanduser()
        else:
            if dest_dir is None:
                raise UsageError("save_artifact 需要 dest_dir 或 output_path。")
            directory = Path(dest_dir).expanduser()
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / artifact_filename(download, agent_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(download.body)
        resolved = path.resolve()
    except UsageError:
        raise
    except OSError as exc:
        raise IoErrorFailure(f"写入产物失败：{exc}") from exc
    return {
        "kind": download.kind,
        "status": download.status,
        "url": download.url,
        "path": str(resolved),
        "filename": resolved.name,
        "bytes": len(download.body),
        "sha256": hashlib.sha256(download.body).hexdigest(),
        "content_type": download.headers.get("content-type"),
    }


def _candidate_summary(snapshot: Any, index: int) -> dict[str, Any]:
    candidates = snapshot.get("candidates") if isinstance(snapshot, dict) else None
    if isinstance(candidates, list) and isinstance(index, int) and 0 <= index < len(candidates):
        candidate = candidates[index]
        if isinstance(candidate, dict):
            return {
                "index": index,
                "project_uuid": candidate.get("project_uuid"),
                "name": candidate.get("name"),
            }
    return {"index": index}


# ---------------------------------------------------------------------------
# 客户端
# ---------------------------------------------------------------------------


class FirstBoardClient:
    """FirstBoard Agent 控制 API v1 的最小标准库客户端。"""

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        token: str | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        *,
        poll_timeout: float = DEFAULT_POLL_TIMEOUT,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
    ) -> None:
        self.base_url = normalize_base_url(base_url)
        self.token = token or ""
        self._set_number("timeout", timeout, allow_zero=False)
        self._set_number("poll_timeout", poll_timeout, allow_zero=True)
        self._set_number("poll_interval", poll_interval, allow_zero=False)

    def _set_number(self, name: str, value: float, *, allow_zero: bool) -> None:
        try:
            number = float(value)
        except (TypeError, ValueError) as exc:
            raise UsageError(f"{name} 必须是数字。") from exc
        if not math.isfinite(number) or number < 0 or (not allow_zero and number == 0):
            qualifier = "非负" if allow_zero else "正"
            raise UsageError(f"{name} 必须是{qualifier}有限数。")
        setattr(self, name, number)

    def _redact(self, text: str) -> str:
        return _redact(text, self.token)

    def _url(self, path: str) -> str:
        try:
            if path.startswith(("http://", "https://")):
                return path
            return urllib.parse.urljoin(self.base_url + "/", path.lstrip("/"))
        except ValueError as exc:
            raise ProtocolError(f"请求 URL 解析失败：{exc}", path=path) from exc

    # -- 路径 ---------------------------------------------------------------

    def agent_path(self, agent_id: str, suffix: str = "") -> str:
        if not isinstance(agent_id, str) or not agent_id:
            raise UsageError("agent_id 必须是非空字符串。")
        path = f"/api/v1/agents/{urllib.parse.quote(agent_id, safe='')}"
        return path if not suffix else f"{path}/{suffix.lstrip('/')}"

    # -- 传输 ---------------------------------------------------------------

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = _UNSET,
        accept: str = "application/json",
    ) -> tuple[int, dict[str, str], bytes]:
        url = self._url(path)
        headers: dict[str, str] = {
            "Accept": accept,
            "User-Agent": "firstboard-api-client/1.0",
        }
        data: bytes | None = None
        if json_body is not _UNSET:
            try:
                data = json.dumps(
                    json_body, ensure_ascii=False, separators=(",", ":")
                ).encode("utf-8")
            except (TypeError, ValueError) as exc:
                raise UsageError(f"请求 JSON 序列化失败：{exc}") from exc
            if len(data) > MAX_JSON_BYTES:
                raise UsageError(
                    f"请求 JSON 为 {len(data)} 字节，超过 {MAX_JSON_BYTES} 字节上限。"
                )
            headers["Content-Type"] = "application/json"
        # 只为同源请求附带 token，避免快照中的异常 URL 把密钥带到别的主机。
        if self.token and _same_origin(url, self.base_url):
            headers[TOKEN_HEADER] = self.token

        try:
            request = urllib.request.Request(
                url, data=data, headers=headers, method=method.upper()
            )
            with _open_url(request, self.timeout) as response:
                status = getattr(response, "status", None)
                if status is None:
                    status = response.getcode()
                response_headers = {
                    str(key).lower(): str(value)
                    for key, value in response.headers.items()
                }
                body = response.read()
                return int(status), response_headers, body
        except _RedirectBlocked as exc:
            raise RedirectBlockedError(
                int(exc.status),
                self._redact(str(exc.location)),
                method=method,
                path=path,
            ) from exc
        except urllib.error.HTTPError as exc:
            raw = b""
            try:
                raw = exc.read()
            except Exception:
                raw = b""
            finally:
                # 显式关闭错误响应，避免未关闭的响应体产生 ResourceWarning 干扰 stderr。
                try:
                    exc.close()
                except Exception:
                    pass
            code, message = _parse_error_body(raw, int(exc.code))
            raise ApiError(
                int(exc.code), code, self._redact(message), method=method, path=path
            ) from exc
        except urllib.error.URLError as exc:
            reason = exc.reason
            timed_out = isinstance(reason, (TimeoutError, socket.timeout)) or (
                isinstance(reason, str) and "timed out" in reason.lower()
            )
            raise TransportError(
                "timeout" if timed_out else "network",
                self._redact(f"{method} {path} 请求失败：{reason}"),
                method=method,
                path=path,
                timed_out=timed_out,
            ) from exc
        except (TimeoutError, socket.timeout) as exc:
            raise TransportError(
                "timeout",
                self._redact(f"{method} {path} 请求超时：{exc}"),
                method=method,
                path=path,
                timed_out=True,
            ) from exc
        except http.client.HTTPException as exc:
            raise TransportError(
                "network",
                self._redact(f"{method} {path} 响应异常：{exc}"),
                method=method,
                path=path,
            ) from exc
        except OSError as exc:
            raise TransportError(
                "network",
                self._redact(f"{method} {path} 网络错误：{exc}"),
                method=method,
                path=path,
            ) from exc
        except ValueError as exc:
            raise UsageError(
                self._redact(f"{method} {path} 请求构造失败：{exc}")
            ) from exc

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        body: Any = _UNSET,
        expected_status: int | None = None,
        allow_empty: bool = False,
    ) -> tuple[int, Any]:
        status, _headers, raw = self._request(method, path, json_body=body)
        if expected_status is not None and status != expected_status:
            raise ProtocolError(
                f"{method} {path} 返回 HTTP {status}，期望 {expected_status}。",
                method=method,
                path=path,
                status=status,
            )
        if not raw:
            if allow_empty:
                return status, None
            raise ProtocolError(
                f"{method} {path} 返回空响应，期望 JSON。",
                method=method,
                path=path,
                status=status,
            )
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProtocolError(
                f"{method} {path} 返回的 JSON 解析失败：{exc}",
                method=method,
                path=path,
                status=status,
            ) from exc
        return status, parsed

    # -- 同步/异步端点 ------------------------------------------------------

    def health(self) -> tuple[int, dict[str, Any]]:
        status, data = self._request_json("GET", "/api/v1/health", expected_status=200)
        return status, _expect_object(data, "GET /api/v1/health")

    def create_agent(self) -> tuple[int, dict[str, Any]]:
        status, data = self._request_json(
            "POST", "/api/v1/agents", body={}, expected_status=201
        )
        snapshot = _expect_object(data, "POST /api/v1/agents")
        agent_id_from_snapshot(snapshot)
        return status, snapshot

    def get_agent(self, agent_id: str) -> tuple[int, dict[str, Any]]:
        status, data = self._request_json(
            "GET", self.agent_path(agent_id), expected_status=200
        )
        return status, _expect_object(data, "GET agent")

    def discover(
        self, agent_id: str, input_text: str
    ) -> tuple[int, dict[str, Any] | None]:
        status, data = self._request_json(
            "POST",
            self.agent_path(agent_id, "discoveries"),
            body={"input": input_text},
            expected_status=202,
            allow_empty=True,
        )
        return status, _accepted_object(data, "POST discoveries")

    def select(
        self,
        agent_id: str,
        *,
        project_uuid: str | None = None,
        candidate_index: int | None = None,
    ) -> tuple[int, dict[str, Any]]:
        if (project_uuid is None) == (candidate_index is None):
            raise UsageError("project_uuid 与 candidate_index 必须且只能提供一个。")
        if project_uuid is not None:
            body: dict[str, Any] = {"project_uuid": project_uuid}
        else:
            body = {"candidate_index": candidate_index}
        status, data = self._request_json(
            "POST",
            self.agent_path(agent_id, "selection"),
            body=body,
            expected_status=200,
        )
        return status, _expect_object(data, "POST selection")

    def configure(
        self,
        agent_id: str,
        *,
        signature_text: str | None = None,
        preferred_side: str | None = None,
        keep_decorative: bool | None = None,
    ) -> tuple[int, dict[str, Any]]:
        patch: dict[str, Any] = {}
        if signature_text is not None:
            patch["signature_text"] = signature_text
        if preferred_side is not None:
            patch["preferred_side"] = preferred_side
        if keep_decorative is not None:
            patch["keep_decorative"] = keep_decorative
        if not patch:
            raise UsageError(
                "configuration 至少提供一个字段：signature_text、preferred_side 或 keep_decorative。"
            )
        status, data = self._request_json(
            "PATCH",
            self.agent_path(agent_id, "configuration"),
            body=patch,
            expected_status=200,
        )
        return status, _expect_object(data, "PATCH configuration")

    def execute(self, agent_id: str) -> tuple[int, dict[str, Any] | None]:
        status, data = self._request_json(
            "POST",
            self.agent_path(agent_id, "executions"),
            body={},
            expected_status=202,
            allow_empty=True,
        )
        return status, _accepted_object(data, "POST executions")

    def message(self, agent_id: str, message: str) -> tuple[int, dict[str, Any] | None]:
        status, data = self._request_json(
            "POST",
            self.agent_path(agent_id, "messages"),
            body={"message": message},
            expected_status=202,
            allow_empty=True,
        )
        return status, _accepted_object(data, "POST messages")

    def reset(self, agent_id: str) -> tuple[int, dict[str, Any]]:
        status, data = self._request_json(
            "POST",
            self.agent_path(agent_id, "reset"),
            body={},
            expected_status=200,
        )
        return status, _expect_object(data, "POST reset")

    # -- 轮询 ---------------------------------------------------------------

    def _wait_for(
        self,
        agent_id: str,
        *,
        terminal: bool,
        poll_timeout: float | None = None,
        poll_interval: float | None = None,
    ) -> tuple[dict[str, Any], int]:
        timeout = self.poll_timeout if poll_timeout is None else float(poll_timeout)
        interval = self.poll_interval if poll_interval is None else float(poll_interval)
        if not math.isfinite(timeout) or timeout < 0:
            raise UsageError("poll_timeout 必须是非负有限数。")
        if not math.isfinite(interval) or interval <= 0:
            raise UsageError("poll_interval 必须是正有限数。")

        path = self.agent_path(agent_id)
        start = time.monotonic()
        deadline = start + timeout
        polls = 0
        last: dict[str, Any] = {}
        while True:
            _status, snapshot = self.get_agent(agent_id)
            polls += 1
            last = snapshot
            busy = snapshot.get("busy")
            state = snapshot.get("state")
            if not isinstance(busy, bool):
                raise ProtocolError(
                    f"GET {path} 的快照缺少布尔字段 busy。", method="GET", path=path
                )
            if terminal:
                if not isinstance(state, str):
                    raise ProtocolError(
                        f"GET {path} 的快照缺少字符串字段 state。",
                        method="GET",
                        path=path,
                    )
                if busy is False and state in FINAL_STATES:
                    return snapshot, polls
            elif busy is False:
                return snapshot, polls

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                elapsed = time.monotonic() - start
                what = "终态" if terminal else "空闲"
                safe_last = dict(last)
                if isinstance(safe_last.get("error"), str):
                    safe_last["error"] = self._redact(safe_last["error"])
                raise WaitTimeoutError(
                    f"等待 Agent {agent_id} 进入{what}超时：已轮询 {polls} 次，耗时 {elapsed:.3f}s。",
                    agent_id=agent_id,
                    polls=polls,
                    elapsed=elapsed,
                    last_snapshot=safe_last,
                    method="GET",
                    path=path,
                )
            time.sleep(min(interval, remaining))

    def wait_for_discovery(
        self,
        agent_id: str,
        *,
        poll_timeout: float | None = None,
        poll_interval: float | None = None,
    ) -> tuple[dict[str, Any], int]:
        snapshot, polls = self._wait_for(
            agent_id,
            terminal=False,
            poll_timeout=poll_timeout,
            poll_interval=poll_interval,
        )
        state = snapshot.get("state")
        if state == "error":
            error = self._redact(str(snapshot.get("error") or "发现阶段失败。"))
            raise AgentStateError(
                "AGENT_ERROR",
                f"发现失败：{error}",
                agent_id=agent_id,
                state=state,
                snapshot_error=error,
            )
        candidates = snapshot.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            raise AgentStateError(
                "NO_CANDIDATES",
                "发现完成但没有候选方案，请补充输入后重试。",
                agent_id=agent_id,
                state=state if isinstance(state, str) else None,
            )
        return snapshot, polls

    def wait_for_execution(
        self,
        agent_id: str,
        *,
        poll_timeout: float | None = None,
        poll_interval: float | None = None,
    ) -> tuple[dict[str, Any], int]:
        snapshot, polls = self._wait_for(
            agent_id,
            terminal=True,
            poll_timeout=poll_timeout,
            poll_interval=poll_interval,
        )
        state = snapshot.get("state")
        if state == "error":
            error = self._redact(str(snapshot.get("error") or "执行阶段失败。"))
            raise AgentStateError(
                "AGENT_ERROR",
                f"执行失败：{error}",
                agent_id=agent_id,
                state=state,
                snapshot_error=error,
            )
        if state != "completed":
            raise AgentStateError(
                "UNEXPECTED_STATE",
                f"执行结束于非预期状态：{state!r}。",
                agent_id=agent_id,
                state=state if isinstance(state, str) else None,
            )
        return snapshot, polls

    # -- 产物 ---------------------------------------------------------------

    def artifact_url(
        self, agent_id: str, kind: str, *, snapshot: Mapping[str, Any] | None = None
    ) -> str:
        if kind not in ARTIFACT_KINDS:
            raise UsageError(f"kind 仅允许：{', '.join(ARTIFACT_KINDS)}。")
        if isinstance(snapshot, Mapping):
            artifacts = snapshot.get("artifacts")
            if isinstance(artifacts, Mapping):
                for key in (f"{kind}_url", kind):
                    value = artifacts.get(key)
                    url: str | None = None
                    if isinstance(value, str):
                        url = value
                    elif isinstance(value, Mapping) and isinstance(value.get("url"), str):
                        url = value["url"]
                    if url and url.strip():
                        url = url.strip()
                        if url.startswith(("http://", "https://")) and not _same_origin(
                            url, self.base_url
                        ):
                            raise ProtocolError(
                                "artifact URL 与 base_url 不同源。",
                                method="GET",
                                path=url,
                            )
                        return url
        return self.agent_path(agent_id, f"artifacts/{kind}")

    def fetch_artifact(
        self,
        agent_id: str,
        kind: str,
        *,
        snapshot: Mapping[str, Any] | None = None,
    ) -> ArtifactDownload:
        url = self.artifact_url(agent_id, kind, snapshot=snapshot)
        status, headers, body = self._request("GET", url, accept="*/*")
        if status != 200:
            raise ProtocolError(
                f"GET {url} 返回 HTTP {status}，期望 200。",
                method="GET",
                path=url,
                status=status,
            )
        return ArtifactDownload(
            kind=kind, url=url, status=status, headers=headers, body=body
        )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _add_global_options(parser: argparse.ArgumentParser, *, suppress: bool = False) -> None:
    def default(value: Any) -> Any:
        return argparse.SUPPRESS if suppress else value

    parser.add_argument(
        "--base-url",
        default=default(DEFAULT_BASE_URL),
        metavar="URL",
        help="Agent API 根地址（默认 http://127.0.0.1:8765）。",
    )
    parser.add_argument(
        "--token",
        default=default(None),
        metavar="TOKEN",
        help="X-FirstBoard-Token；省略时读取环境变量 FIRSTBOARD_API_TOKEN。",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=default(None),
        metavar="SECONDS",
        help="单次 HTTP 请求超时秒数（默认 30）；显式指定且未给 --poll-timeout 时，异步等待预算也采用它。",
    )
    parser.add_argument(
        "--poll-timeout",
        type=float,
        default=default(None),
        metavar="SECONDS",
        help="异步等待的总超时秒数（默认 600；若显式指定了 --timeout 则默认跟随 --timeout）。",
    )
    parser.add_argument(
        "--poll-interval",
        type=float,
        default=default(DEFAULT_POLL_INTERVAL),
        metavar="SECONDS",
        help="轮询间隔秒数（默认 1）。",
    )


def _subparser(
    sub: argparse._SubParsersAction, name: str, help_text: str, description: str
) -> argparse.ArgumentParser:
    parser = sub.add_parser(name, help=help_text, description=description)
    _add_global_options(parser, suppress=True)
    return parser


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="firstboard_api_client.py",
        description=(
            "FirstBoard Agent 控制 API v1 独立客户端（纯标准库）。"
            "成功输出 JSON 到 stdout，失败输出结构化 JSON 到 stderr。"
        ),
    )
    _add_global_options(parser, suppress=False)
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    p = _subparser(sub, "health", "健康检查", "GET /api/v1/health。")
    p.set_defaults(handler=cmd_health)

    p = _subparser(sub, "create", "创建 Agent 会话", "POST /api/v1/agents，返回 201 快照。")
    p.set_defaults(handler=cmd_create)

    p = _subparser(
        sub,
        "discover",
        "提交发现任务并等待候选",
        "POST /api/v1/agents/{id}/discoveries；默认轮询到 busy=false 并输出最终快照。",
    )
    p.add_argument("agent_id", metavar="AGENT_ID")
    p.add_argument("--input", required=True, metavar="TEXT", help="视频链接、文章链接或硬件外观描述。")
    p.add_argument("--no-wait", action="store_true", help="只输出 202 受理快照，不轮询。")
    p.set_defaults(handler=cmd_discover)

    p = _subparser(
        sub,
        "select",
        "从当前候选中选择",
        "POST /api/v1/agents/{id}/selection；project_uuid 与 candidate_index 二选一，后者 0 起。",
    )
    p.add_argument("agent_id", metavar="AGENT_ID")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--project-uuid", metavar="UUID", help="按当前候选的 project_uuid 选择。")
    group.add_argument("--candidate-index", metavar="N", type=int, help="按 0 起候选索引选择。")
    p.set_defaults(handler=cmd_select)

    p = _subparser(
        sub,
        "configure",
        "修改签名/丝印配置",
        "PATCH /api/v1/agents/{id}/configuration；至少提供一个字段，保持 pick_index 不变。",
    )
    p.add_argument("agent_id", metavar="AGENT_ID")
    p.add_argument("--signature-text", metavar="TEXT", help="签名文字，1..48 个字符。")
    p.add_argument("--preferred-side", choices=("top", "bottom"), help="优先落签面。")
    group = p.add_mutually_exclusive_group()
    group.add_argument(
        "--keep-decorative",
        dest="keep_decorative",
        action="store_const",
        const=True,
        default=argparse.SUPPRESS,
        help="保留纯装饰丝印。",
    )
    group.add_argument(
        "--hide-decorative",
        dest="keep_decorative",
        action="store_const",
        const=False,
        default=argparse.SUPPRESS,
        help="隐藏纯装饰丝印。",
    )
    p.set_defaults(handler=cmd_configure)

    p = _subparser(
        sub,
        "execute",
        "启动执行并等待完成",
        "POST /api/v1/agents/{id}/executions；默认轮询到 state=completed 或 error。",
    )
    p.add_argument("agent_id", metavar="AGENT_ID")
    p.add_argument("--no-wait", action="store_true", help="只输出 202 受理快照，不轮询。")
    p.set_defaults(handler=cmd_execute)

    p = _subparser(sub, "status", "查看 Agent 快照", "GET /api/v1/agents/{id}。")
    p.add_argument("agent_id", metavar="AGENT_ID")
    p.set_defaults(handler=cmd_status)

    p = _subparser(
        sub,
        "artifacts",
        "下载工作台/BOM/报告",
        "GET /api/v1/agents/{id}/artifacts/{kind}；默认下载全部三种产物。",
    )
    p.add_argument("agent_id", metavar="AGENT_ID")
    p.add_argument("--kind", choices=ARTIFACT_KINDS, help="只下载一种产物；省略则下载全部三种。")
    p.add_argument("--output-dir", metavar="DIR", help="输出目录（默认当前目录）。")
    p.add_argument("--output", metavar="FILE", help="单种产物的输出文件路径；需与 --kind 一起使用。")
    p.set_defaults(handler=cmd_artifacts)

    p = _subparser(
        sub,
        "reset",
        "重置会话上下文",
        "POST /api/v1/agents/{id}/reset；重置发现/选择/配置/报告并保留会话。",
    )
    p.add_argument("agent_id", metavar="AGENT_ID")
    p.set_defaults(handler=cmd_reset)

    p = _subparser(
        sub,
        "demo",
        "端到端演示并输出 JSON 证据",
        "create→discover→等待候选→select→configure signature→execute→等待完成→下载 3 个产物。",
    )
    p.add_argument(
        "--input",
        default=DEFAULT_DEMO_INPUT,
        metavar="TEXT",
        help="发现输入；默认使用 HoloCubic 描述。",
    )
    p.add_argument(
        "--output-dir",
        default=DEFAULT_DEMO_OUTPUT_DIR,
        metavar="DIR",
        help="3 个产物的输出目录（默认 firstboard_demo_artifacts）。",
    )
    p.add_argument(
        "--candidate-index",
        type=int,
        default=DEFAULT_DEMO_CANDIDATE_INDEX,
        metavar="N",
        help="选择第几个候选（0 起，默认 0）。",
    )
    p.add_argument(
        "--signature-text",
        default=DEFAULT_DEMO_SIGNATURE,
        metavar="TEXT",
        help="写入配置的签名文字。",
    )
    p.add_argument("--preferred-side", choices=("top", "bottom"), help="可选：优先落签面。")
    group = p.add_mutually_exclusive_group()
    group.add_argument(
        "--keep-decorative",
        dest="keep_decorative",
        action="store_const",
        const=True,
        default=argparse.SUPPRESS,
        help="可选：保留装饰丝印。",
    )
    group.add_argument(
        "--hide-decorative",
        dest="keep_decorative",
        action="store_const",
        const=False,
        default=argparse.SUPPRESS,
        help="可选：隐藏装饰丝印。",
    )
    p.set_defaults(handler=cmd_demo)

    return parser


def _print_json(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def _emit_failure(
    exc: ClientFailure,
    *,
    agent_id: str | None = None,
    steps: Sequence[Mapping[str, Any]] | None = None,
) -> None:
    payload: dict[str, Any] = {"ok": False, "error": exc.to_dict()}
    if agent_id:
        payload["agent_id"] = agent_id
    if steps is not None:
        payload["steps"] = list(steps)
    print(json.dumps(payload, ensure_ascii=False, indent=2), file=sys.stderr)


def _client_from_args(args: argparse.Namespace) -> FirstBoardClient:
    token = args.token
    if token is None:
        token = os.environ.get(TOKEN_ENV, "")
    explicit_timeout = args.timeout
    explicit_poll_timeout = args.poll_timeout
    timeout = DEFAULT_TIMEOUT if explicit_timeout is None else explicit_timeout
    if explicit_poll_timeout is not None:
        poll_timeout = explicit_poll_timeout
    elif explicit_timeout is not None:
        # 只给 --timeout 时，同时收紧异步等待预算，避免轮询无限拖住命令行。
        poll_timeout = explicit_timeout
    else:
        poll_timeout = DEFAULT_POLL_TIMEOUT
    return FirstBoardClient(
        base_url=args.base_url,
        token=token,
        timeout=timeout,
        poll_timeout=poll_timeout,
        poll_interval=args.poll_interval,
    )


def cmd_health(client: FirstBoardClient, _args: argparse.Namespace) -> int:
    _status, data = client.health()
    _print_json(data)
    return EXIT_OK


def cmd_create(client: FirstBoardClient, _args: argparse.Namespace) -> int:
    _status, snapshot = client.create_agent()
    _print_json(snapshot)
    return EXIT_OK


def cmd_status(client: FirstBoardClient, args: argparse.Namespace) -> int:
    _status, snapshot = client.get_agent(args.agent_id)
    _print_json(snapshot)
    return EXIT_OK


def cmd_discover(client: FirstBoardClient, args: argparse.Namespace) -> int:
    status, accepted = client.discover(args.agent_id, args.input)
    if args.no_wait:
        _print_json(
            {
                "accepted": True,
                "status": status,
                "agent_id": args.agent_id,
                "snapshot": accepted,
            }
        )
        return EXIT_OK
    final, _polls = client.wait_for_discovery(
        args.agent_id, poll_timeout=args.poll_timeout, poll_interval=args.poll_interval
    )
    _print_json(final)
    return EXIT_OK


def cmd_select(client: FirstBoardClient, args: argparse.Namespace) -> int:
    _status, snapshot = client.select(
        args.agent_id,
        project_uuid=args.project_uuid,
        candidate_index=args.candidate_index,
    )
    _print_json(snapshot)
    return EXIT_OK


def cmd_configure(client: FirstBoardClient, args: argparse.Namespace) -> int:
    signature_text = args.signature_text
    preferred_side = args.preferred_side
    keep_decorative = getattr(args, "keep_decorative", None)
    if signature_text is None and preferred_side is None and keep_decorative is None:
        raise UsageError(
            "configure 至少提供 --signature-text、--preferred-side、"
            "--keep-decorative/--hide-decorative 之一。"
        )
    _status, snapshot = client.configure(
        args.agent_id,
        signature_text=signature_text,
        preferred_side=preferred_side,
        keep_decorative=keep_decorative,
    )
    _print_json(snapshot)
    return EXIT_OK


def cmd_execute(client: FirstBoardClient, args: argparse.Namespace) -> int:
    status, accepted = client.execute(args.agent_id)
    if args.no_wait:
        _print_json(
            {
                "accepted": True,
                "status": status,
                "agent_id": args.agent_id,
                "snapshot": accepted,
            }
        )
        return EXIT_OK
    final, _polls = client.wait_for_execution(
        args.agent_id, poll_timeout=args.poll_timeout, poll_interval=args.poll_interval
    )
    _print_json(final)
    return EXIT_OK


def cmd_artifacts(client: FirstBoardClient, args: argparse.Namespace) -> int:
    if args.output is not None and args.kind is None:
        raise UsageError("--output 必须与 --kind 一起使用。")
    if args.output is not None and args.output_dir is not None:
        raise UsageError("--output 与 --output-dir 只能提供一个。")

    _status, snapshot = client.get_agent(args.agent_id)
    kinds = (args.kind,) if args.kind else ARTIFACT_KINDS
    dest_dir = Path(args.output_dir if args.output_dir is not None else ".").expanduser()
    if args.output is None:
        try:
            dest_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise IoErrorFailure(f"创建输出目录失败：{exc}") from exc

    evidence: dict[str, Any] = {}
    for kind in kinds:
        download = client.fetch_artifact(args.agent_id, kind, snapshot=snapshot)
        output_path = args.output if args.kind else None
        evidence[kind] = save_artifact(
            download,
            agent_id=args.agent_id,
            dest_dir=dest_dir,
            output_path=output_path,
        )

    resolved_dir = (
        Path(args.output).expanduser().resolve().parent
        if args.output is not None
        else dest_dir.resolve()
    )
    _print_json(
        {
            "ok": True,
            "agent_id": args.agent_id,
            "output_dir": str(resolved_dir),
            "artifacts": evidence,
        }
    )
    return EXIT_OK


def cmd_reset(client: FirstBoardClient, args: argparse.Namespace) -> int:
    _status, snapshot = client.reset(args.agent_id)
    _print_json(snapshot)
    return EXIT_OK


def cmd_demo(client: FirstBoardClient, args: argparse.Namespace) -> int:
    steps: list[dict[str, Any]] = []
    agent_id: str | None = None
    output_dir = Path(args.output_dir).expanduser()

    try:
        # 1) create
        create_status, created = client.create_agent()
        agent_id = agent_id_from_snapshot(created)
        steps.append(
            {
                "step": "create",
                "method": "POST",
                "path": "/api/v1/agents",
                "status": create_status,
                "agent_id": agent_id,
            }
        )

        # 2) discover（202 只代表受理，必须轮询到 busy=false）
        discover_status, _accepted = client.discover(agent_id, args.input)
        discover_step: dict[str, Any] = {
            "step": "discover",
            "method": "POST",
            "path": client.agent_path(agent_id, "discoveries"),
            "status": discover_status,
            "accepted": discover_status == 202,
            "async": True,
        }
        steps.append(discover_step)
        discovered, discover_polls = client.wait_for_discovery(
            agent_id, poll_timeout=args.poll_timeout, poll_interval=args.poll_interval
        )
        discover_step.update(
            {
                "completed_via": "poll",
                "polls": discover_polls,
                "state": discovered.get("state"),
                "candidates": len(discovered.get("candidates") or []),
            }
        )

        # 3) select（0 起候选索引）
        select_status, selected = client.select(
            agent_id, candidate_index=args.candidate_index
        )
        if selected.get("selection_confirmed") is not True:
            raise ProtocolError(
                "selection 响应未返回 selection_confirmed=true。",
                method="POST",
                path=client.agent_path(agent_id, "selection"),
                status=select_status,
            )
        selected_candidate = _candidate_summary(selected, args.candidate_index)
        steps.append(
            {
                "step": "select",
                "method": "POST",
                "path": client.agent_path(agent_id, "selection"),
                "status": select_status,
                "candidate_index": args.candidate_index,
                "project_uuid": selected_candidate.get("project_uuid"),
                "selection_confirmed": True,
            }
        )

        # 4) configure signature（可选 side / decorative）
        patch: dict[str, Any] = {"signature_text": args.signature_text}
        if args.preferred_side is not None:
            patch["preferred_side"] = args.preferred_side
        keep_decorative = getattr(args, "keep_decorative", None)
        if keep_decorative is not None:
            patch["keep_decorative"] = keep_decorative
        configure_status, configured = client.configure(agent_id, **patch)
        before_pick = (selected.get("config") or {}).get("pick_index")
        after_pick = (configured.get("config") or {}).get("pick_index")
        if before_pick is not None and after_pick is not None and before_pick != after_pick:
            raise ProtocolError(
                "configuration 改变了 pick_index。",
                method="PATCH",
                path=client.agent_path(agent_id, "configuration"),
                status=configure_status,
            )
        steps.append(
            {
                "step": "configure",
                "method": "PATCH",
                "path": client.agent_path(agent_id, "configuration"),
                "status": configure_status,
                "fields": sorted(patch),
                "config": configured.get("config"),
            }
        )

        # 5) execute（202 只代表受理，轮询到 completed 或 error）
        execute_status, _accepted = client.execute(agent_id)
        execute_step: dict[str, Any] = {
            "step": "execute",
            "method": "POST",
            "path": client.agent_path(agent_id, "executions"),
            "status": execute_status,
            "accepted": execute_status == 202,
            "async": True,
        }
        steps.append(execute_step)
        final, execute_polls = client.wait_for_execution(
            agent_id, poll_timeout=args.poll_timeout, poll_interval=args.poll_interval
        )
        execute_step.update(
            {
                "completed_via": "poll",
                "polls": execute_polls,
                "state": final.get("state"),
                "busy": final.get("busy"),
            }
        )

        # 6) artifacts
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise IoErrorFailure(f"创建输出目录失败：{exc}") from exc
        artifacts_evidence: dict[str, Any] = {}
        paths: list[str] = []
        statuses: dict[str, int] = {}
        for kind in ARTIFACT_KINDS:
            download = client.fetch_artifact(agent_id, kind, snapshot=final)
            artifacts_evidence[kind] = save_artifact(
                download, agent_id=agent_id, dest_dir=output_dir
            )
            paths.append(download.url)
            statuses[kind] = download.status
        steps.append(
            {
                "step": "artifacts",
                "method": "GET",
                "paths": paths,
                "statuses": statuses,
            }
        )

        evidence = {
            "ok": True,
            "api_version": API_VERSION,
            "base_url": client.base_url,
            "agent_id": agent_id,
            "session_id": final.get("session_id") or agent_id,
            "input": args.input,
            "candidate_index": args.candidate_index,
            "selected_candidate": _candidate_summary(final, args.candidate_index),
            "selection_confirmed": final.get("selection_confirmed"),
            "config": final.get("config"),
            "final": {
                "state": final.get("state"),
                "busy": final.get("busy"),
                "error": final.get("error"),
            },
            "artifacts": artifacts_evidence,
            "output_dir": str(output_dir.resolve()),
            "steps": steps,
        }
        _print_json(evidence)
        return EXIT_OK
    except ClientFailure as exc:
        raise CommandError(exc, agent_id=agent_id, steps=steps) from exc


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # --help / argparse 用法错误
        code = exc.code
        return int(code) if isinstance(code, int) else EXIT_USAGE
    try:
        client = _client_from_args(args)
        return int(args.handler(client, args))
    except CommandError as exc:
        _emit_failure(exc.cause, agent_id=exc.agent_id, steps=exc.steps)
        return exc.cause.exit_code
    except ClientFailure as exc:
        _emit_failure(exc)
        return exc.exit_code
    except KeyboardInterrupt:
        _emit_failure(ClientFailure("操作已中断。", code="INTERRUPTED"))
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
