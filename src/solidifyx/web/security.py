"""SolidifyX v2.0 Web 安全防护中间件（Host/Origin DNS 重绑定拦截、请求体大小限制与工程文件锁）。"""

from __future__ import annotations

import os
import threading
import urllib.parse
from contextlib import contextmanager
from typing import Any, Dict, Generator, Optional, Tuple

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
        if end == -1:
            return "", None
        host = raw[1:end].lower()
        rest = raw[end + 1 :]
        if not rest:
            return host, None
        if rest.startswith(":") and rest[1:].isascii() and rest[1:].isdigit():
            port = int(rest[1:])
            return (host, port) if 1 <= port <= 65535 else ("", None)
        return "", None
    if ":" in raw and raw.count(":") == 1:
        host, port_s = raw.split(":", 1)
        if port_s.isascii() and port_s.isdigit():
            port = int(port_s)
            return (host.lower(), port) if 1 <= port <= 65535 else ("", None)
        return "", None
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
        origin_port = parsed.port
    except ValueError:
        return False
    except Exception:
        return False
    allowed_origins = set(_LOOPBACK_HOSTS)
    if client_host == "testclient":
        allowed_origins.add("testserver")
    if parsed.scheme != "http" or (parsed.hostname or "").lower() not in allowed_origins:
        return False
    if parsed.username or parsed.password or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return False
    req_host, req_port = _extract_host_port(host_header)
    if req_host in _LOOPBACK_HOSTS:
        dev_port = os.environ.get("SOLIDIFYX_DEV_ORIGIN_PORT", "").strip()
        eff_origin_port = origin_port if origin_port is not None else 80
        eff_req_port = req_port if req_port is not None else 80
        if dev_port.isascii() and dev_port.isdigit() and eff_origin_port == int(dev_port):
            return True
        if eff_origin_port != eff_req_port:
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
            sec_fetch_site = ""
            host_count = 0
            origin_count = 0
            client_info = scope.get("client")
            client_host = str(client_info[0]).lower() if isinstance(client_info, (tuple, list)) and client_info else ""
            allow_remote = os.environ.get("SOLIDIFYX_ALLOW_REMOTE", "").strip() == "1"
            if client_host and not allow_remote and client_host not in (_LOOPBACK_HOSTS | {"testclient"}):
                resp = JSONResponse(
                    status_code=403,
                    content={"detail": f"禁止来自非本地地址的访问: {client_host}"},
                )
                await resp(scope, receive, send)
                return
            for k, v in scope.get("headers", []):
                kl = k.lower()
                if kl == b"origin":
                    origin_count += 1
                    origin = v.decode("latin-1")
                elif kl == b"host":
                    host_count += 1
                    host_header = v.decode("latin-1")
                elif kl == b"sec-fetch-site":
                    sec_fetch_site = v.decode("latin-1").strip().lower()
            if host_count > 1 or origin_count > 1:
                resp = JSONResponse(
                    status_code=403,
                    content={"detail": "检测到重复的 Host/Origin 请求头，已拒绝。"},
                )
                await resp(scope, receive, send)
                return
            if not _is_allowed_local_host(host_header, client_host):
                resp = JSONResponse(
                    status_code=403,
                    content={"detail": f"禁止通过非本地 Host 访问工作台: {host_header}"},
                )
                await resp(scope, receive, send)
                return
            if method in _MUTATING_METHODS and sec_fetch_site == "cross-site":
                resp = JSONResponse(
                    status_code=403,
                    content={"detail": f"禁止跨站 {method} 请求 (Sec-Fetch-Site=cross-site)。"},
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
    """按工程/目标文件规范路径维护的可重入线程锁表（带超时获取与闲置条目清理）。"""

    def __init__(self, max_entries: int = 512) -> None:
        self._guard = threading.Lock()
        self._locks: Dict[str, threading.RLock] = {}
        self._max_entries = max(32, int(max_entries))

    def _norm_key(self, path_or_dir: str) -> str:
        return os.path.normcase(os.path.realpath(os.path.abspath(path_or_dir or ".")))

    def _prune_idle_locked(self, keep_key: str) -> None:
        if len(self._locks) < self._max_entries:
            return
        for k in list(self._locks.keys()):
            if k == keep_key:
                continue
            lk = self._locks[k]
            if lk.acquire(blocking=False):
                try:
                    del self._locks[k]
                finally:
                    lk.release()
            if len(self._locks) < self._max_entries:
                break

    def lock_for(self, path_or_dir: str) -> threading.RLock:
        key = self._norm_key(path_or_dir)
        with self._guard:
            lk = self._locks.get(key)
            if lk is None:
                self._prune_idle_locked(key)
                lk = threading.RLock()
                self._locks[key] = lk
            return lk

    @contextmanager
    def acquire_for(self, path_or_dir: str, timeout: float = 2.0) -> Generator[None, None, None]:
        lk = self.lock_for(path_or_dir)
        if not lk.acquire(timeout=max(0.05, float(timeout))):
            raise TimeoutError("目标工程正在被另一项任务读写，请稍后重试。")
        try:
            yield
        finally:
            lk.release()
