"""SolidifyX v2.0 Web 安全防护中间件（Host/Origin DNS 重绑定拦截、请求体大小限制与工程文件锁）。"""

from __future__ import annotations

import os
import threading
import urllib.parse
from typing import Any, Dict, Optional, Tuple

from fastapi.responses import JSONResponse

_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "::ffff:127.0.0.1", "localhost"}
_MUTATING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _extract_host_port(host_header: str) -> Tuple[str, Optional[int]]:
    """解析 HTTP Host 头中的主机名与可选端口（兼容 IPv6 `[::1]:port`）。"""
    raw = host_header.strip()
    if not raw:
        return "", None
    if raw.startswith("["):
        end = raw.find("]")
        if end != -1:
            host = raw[1:end].lower()
            rest = raw[end + 1 :]
            if rest.startswith(":") and rest[1:].isdigit():
                return host, int(rest[1:])
            return host, None
    if ":" in raw and raw.count(":") == 1:
        host, port_s = raw.split(":", 1)
        if port_s.isdigit():
            return host.lower(), int(port_s)
    return raw.lower(), None


def _is_allowed_local_host(host_header: str, client_host: str = "") -> bool:
    """校验 HTTP Host 头是否指向本地环回地址（防 DNS Rebinding 攻击）。"""
    req_host, _ = _extract_host_port(host_header)
    if req_host in _LOOPBACK_HOSTS:
        return True
    if client_host == "testclient" and req_host == "testserver":
        return True
    return False


def _is_allowed_local_origin(
    origin: str,
    host_header: str = "",
    client_host: str = "",
) -> bool:
    """仅放行本地环回 Origin，并在提供真实本机 Host 端口时强制校验端口同源。"""
    try:
        parsed = urllib.parse.urlparse(origin.strip())
    except Exception:
        return False
    allowed_origins = {"127.0.0.1", "localhost", "::1"}
    if client_host == "testclient":
        allowed_origins.add("testserver")
    if parsed.scheme != "http" or parsed.hostname not in allowed_origins:
        return False
    if parsed.username or parsed.password or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return False
    req_host, req_port = _extract_host_port(host_header)
    if req_host in ("127.0.0.1", "localhost", "::1") and req_port is not None:
        dev_port = os.environ.get("SOLIDIFYX_DEV_ORIGIN_PORT", "").strip()
        if dev_port.isdigit() and parsed.port == int(dev_port):
            return True
        if parsed.port != req_port:
            return False
    return True


class _LocalOriginGuardMiddleware:
    """纯 ASGI 本地环回 Host + 变更操作同源 Origin 防护中间件。"""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") == "http":
            method = scope.get("method", "").upper()
            origin: Optional[str] = None
            host_header = ""
            client_info = scope.get("client")
            client_host = str(client_info[0]) if isinstance(client_info, (tuple, list)) and client_info else ""
            for k, v in scope.get("headers", []):
                kl = k.lower()
                if kl == b"origin":
                    origin = v.decode("latin-1")
                elif kl == b"host":
                    host_header = v.decode("latin-1")
            if not _is_allowed_local_host(host_header, client_host):
                resp = JSONResponse(
                    status_code=403,
                    content={"detail": f"禁止通过非本地 Host 访问工作台: {host_header}"},
                )
                await resp(scope, receive, send)
                return
            if method in _MUTATING_METHODS and origin is not None and not _is_allowed_local_origin(
                origin, host_header, client_host
            ):
                resp = JSONResponse(
                    status_code=403,
                    content={"detail": f"禁止跨源 {method} 请求: {origin}"},
                )
                await resp(scope, receive, send)
                return
        await self.app(scope, receive, send)


class _BodyTooLargeError(Exception):
    pass


class MaxBodySizeMiddleware:
    """纯 ASGI 请求体上限限制中间件（支持 Content-Length 预检与分块流式累加限制）。"""

    def __init__(self, app: Any, max_bytes: int = 10 * 1024 * 1024) -> None:
        self.app = app
        self.max_bytes = max(1024, int(max_bytes))

    async def __call__(self, scope: Dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        for k, v in scope.get("headers", []):
            if k.lower() == b"content-length":
                try:
                    if int(v.decode("latin-1").strip()) > self.max_bytes:
                        resp = JSONResponse(
                            status_code=413,
                            content={"detail": f"请求体超过允许上限 ({self.max_bytes} bytes)"},
                        )
                        await resp(scope, receive, send)
                        return
                except ValueError:
                    pass

        total = 0
        response_started = False

        async def bounded_receive() -> Dict[str, Any]:
            nonlocal total
            msg = await receive()
            if msg.get("type") == "http.request":
                total += len(msg.get("body", b"") or b"")
                if total > self.max_bytes:
                    raise _BodyTooLargeError()
            return msg

        async def tracking_send(msg: Dict[str, Any]) -> None:
            nonlocal response_started
            if msg.get("type") == "http.response.start":
                response_started = True
            await send(msg)

        try:
            await self.app(scope, bounded_receive, tracking_send)
        except _BodyTooLargeError:
            if not response_started:
                resp = JSONResponse(
                    status_code=413,
                    content={"detail": f"请求体超过允许上限 ({self.max_bytes} bytes)"},
                )
                await resp(scope, receive, send)


class ProjectLockManager:
    """按工程/目标文件规范路径维护的可重入线程锁表，隔离并发读写写盘冲突。"""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._locks: Dict[str, threading.RLock] = {}

    def lock_for(self, path_or_dir: str) -> threading.RLock:
        key = os.path.normcase(os.path.abspath(path_or_dir or "."))
        with self._guard:
            lk = self._locks.get(key)
            if lk is None:
                lk = threading.RLock()
                self._locks[key] = lk
            return lk
