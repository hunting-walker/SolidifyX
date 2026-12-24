"""SolidifyX v2.0 Web 安全防护中间件（Host/Origin DNS 重绑定拦截、请求体大小限制与工程文件锁）。"""

from __future__ import annotations

import logging
import os
import threading
import time
import urllib.parse
from contextlib import contextmanager
from typing import Any, Dict, Generator, Optional, Sequence, Tuple

from fastapi import HTTPException
from fastapi.responses import JSONResponse

_logger = logging.getLogger(__name__)
# 仅信任本地环回地址；testclient/testserver 仅在 FastAPI TestClient 环境下放行
_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "::ffff:127.0.0.1", "localhost"}
_MUTATING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
# 敏感无体操作须显式携带 application/json，利用浏览器 CORS 预检阻止简单表单 CSRF
_JSON_REQUIRED_PATHS = {"/api/shutdown", "/api/user/preferences/reset"}
# 离线工作台 HTML 的严格内容安全策略：仅允许同源脚本与内联样式，禁止外链和 iframe 嵌入
_HTML_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; connect-src 'self'; worker-src 'self' blob:; "
    "font-src 'self' data:; object-src 'none'; frame-ancestors 'none'; base-uri 'self'"
)


def to_http_exception(exc: Exception) -> HTTPException:
    """将业务/IO 异常统一映射为安全的 HTTP 状态码响应（隐藏未知内部异常堆栈）。"""
    if isinstance(exc, FileNotFoundError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, FileExistsError):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, PermissionError):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, TimeoutError):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, ValueError):
        return HTTPException(status_code=400, detail=str(exc))
    _logger.exception("Unhandled Web API error")
    return HTTPException(status_code=500, detail="内部服务错误，请查看服务端日志。")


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
        if rest.startswith(":") and 1 <= len(rest[1:]) <= 5 and rest[1:].isascii() and rest[1:].isdigit():
            port = int(rest[1:])
            return (host, port) if 1 <= port <= 65535 else ("", None)
        return "", None
    if ":" in raw and raw.count(":") == 1:
        host, port_s = raw.split(":", 1)
        if 1 <= len(port_s) <= 5 and port_s.isascii() and port_s.isdigit():
            port = int(port_s)
            return (host.lower(), port) if 1 <= port <= 65535 else ("", None)
        return "", None
    return raw.lower(), None


def _is_allowed_local_host(host_header: str, client_host: str = "") -> bool:
    """校验 HTTP Host 头是否指向本地环回地址（防 DNS Rebinding 攻击）。"""
    req_host, _ = _extract_host_port(host_header)
    if not req_host:
        return False
    # 显式开启 SOLIDIFYX_ALLOW_REMOTE=1 时允许局域网/反代访问
    if os.environ.get("SOLIDIFYX_ALLOW_REMOTE", "").strip() == "1":
        return True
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
    """纯 ASGI 安全中间件：执行来源/Host 校验、CSRF 防护并注入安全响应头与 CSP。"""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") == "http":
            method = scope.get("method", "").upper()
            path = str(scope.get("path", "") or "")
            origin: Optional[str] = None
            referer: Optional[str] = None
            host_header = ""
            sec_fetch_site = ""
            content_type = ""
            host_count = 0
            origin_count = 0
            sfs_count = 0
            client_info = scope.get("client")
            client_host = str(client_info[0]).lower() if isinstance(client_info, (tuple, list)) and client_info else ""
            allow_remote = os.environ.get("SOLIDIFYX_ALLOW_REMOTE", "").strip() == "1"
            if client_host and not allow_remote and client_host not in (_LOOPBACK_HOSTS | {"testclient"}):
                await JSONResponse(status_code=403, content={"detail": f"禁止来自非本地地址的访问: {client_host}"})(scope, receive, send)
                return
            for k, v in scope.get("headers", []):
                kl = k.lower()
                if kl == b"origin":
                    origin_count += 1
                    origin = v.decode("latin-1")
                elif kl == b"referer":
                    referer = v.decode("latin-1")
                elif kl == b"host":
                    host_count += 1
                    host_header = v.decode("latin-1")
                elif kl == b"sec-fetch-site":
                    sfs_count += 1
                    sec_fetch_site = v.decode("latin-1").strip().lower()
                elif kl == b"content-type":
                    content_type = v.decode("latin-1").strip().lower()
            # 拒绝重复的安全敏感头，防止 HTTP 请求走私或中间件与下游解析不一致
            if host_count > 1 or origin_count > 1 or sfs_count > 1:
                await JSONResponse(status_code=403, content={"detail": "检测到重复的 Host/Origin/Sec-Fetch-Site 请求头，已拒绝。"})(scope, receive, send)
                return
            if not _is_allowed_local_host(host_header, client_host):
                await JSONResponse(status_code=403, content={"detail": f"禁止通过非本地 Host 访问工作台: {host_header}"})(scope, receive, send)
                return
            # 跨站浏览器请求禁止访问任何 /api/* 接口或执行状态变更操作
            if sec_fetch_site == "cross-site" and (path.startswith("/api/") or method in _MUTATING_METHODS):
                await JSONResponse(status_code=403, content={"detail": f"禁止跨站 {method} 请求 (Sec-Fetch-Site=cross-site)。"})(scope, receive, send)
                return
            if method in _MUTATING_METHODS:
                # 变更请求依次校验 Origin、Referer，并对缺少 Origin 的同站请求与敏感接口做 CSRF 拦截
                if origin is not None:
                    if not _is_allowed_local_origin(origin, host_header, client_host):
                        await JSONResponse(status_code=403, content={"detail": f"禁止跨源 {method} 请求: {origin}"})(scope, receive, send)
                        return
                elif referer is not None:
                    rp = urllib.parse.urlparse(referer.strip())
                    ref_origin = f"{rp.scheme}://{rp.netloc}" if rp.scheme and rp.netloc else referer
                    if not _is_allowed_local_origin(ref_origin, host_header, client_host):
                        await JSONResponse(status_code=403, content={"detail": f"禁止跨源 Referer {method} 请求: {ref_origin}"})(scope, receive, send)
                        return
                elif sec_fetch_site == "same-site":
                    await JSONResponse(status_code=403, content={"detail": f"禁止缺少 Origin 的同站 {method} 请求 (Sec-Fetch-Site=same-site)。"})(scope, receive, send)
                    return
                if path in _JSON_REQUIRED_PATHS and (origin is not None or sfs_count > 0):
                    if not content_type.startswith("application/json"):
                        await JSONResponse(status_code=415, content={"detail": "敏感操作请求须使用 application/json。"})(scope, receive, send)
                        return

            async def send_with_headers(msg: Dict[str, Any]) -> None:
                if msg.get("type") == "http.response.start":
                    raw_hdrs = list(msg.get("headers") or [])
                    existing = {hk.lower() for hk, _ in raw_hdrs}
                    ctype = ""
                    for hk, hv in raw_hdrs:
                        if hk.lower() == b"content-type":
                            ctype = hv.decode("latin-1").lower()
                            break
                    for hk, hv in (
                        (b"x-content-type-options", b"nosniff"),
                        (b"x-frame-options", b"DENY"),
                        (b"referrer-policy", b"no-referrer"),
                        (b"cross-origin-resource-policy", b"same-origin"),
                    ):
                        if hk not in existing:
                            raw_hdrs.append((hk, hv))
                    if "text/html" in ctype and b"content-security-policy" not in existing:
                        raw_hdrs.append((b"content-security-policy", _HTML_CSP.encode("ascii")))
                    msg = {**msg, "headers": raw_hdrs}
                await send(msg)

            await self.app(scope, receive, send_with_headers)
            return
        await self.app(scope, receive, send)


class _BodyTooLargeError(Exception):
    """内部哨兵异常：流式读取 chunked 请求体超出上限时用于中断下游消费。"""


class MaxBodySizeMiddleware:
    """纯 ASGI 请求体上限限制中间件（支持 Content-Length 预检与分块流式累加限制）。"""

    def __init__(self, app: Any, max_bytes: int = 10 * 1024 * 1024) -> None:
        self.app = app
        self.max_bytes = max(1024, int(max_bytes))

    async def __call__(self, scope: Dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        # 1) 快速路径：带 Content-Length 头的请求直接预检拦截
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

        # 2) 流式路径：逐块累加字节数；body_exceeded 抑制下游 400，确保稳定返回 413
        total = 0
        response_started = False
        body_exceeded = False

        async def bounded_receive() -> Dict[str, Any]:
            nonlocal total, body_exceeded
            msg = await receive()
            if msg.get("type") == "http.request":
                total += len(msg.get("body", b"") or b"")
                if total > self.max_bytes:
                    body_exceeded = True
                    raise _BodyTooLargeError()
            return msg

        async def tracking_send(msg: Dict[str, Any]) -> None:
            nonlocal response_started
            if body_exceeded and not response_started:
                return
            if msg.get("type") == "http.response.start":
                response_started = True
            await send(msg)

        try:
            await self.app(scope, bounded_receive, tracking_send)
        except _BodyTooLargeError:
            pass
        if body_exceeded and not response_started:
            resp = JSONResponse(
                status_code=413,
                content={"detail": f"请求体超过允许上限 ({self.max_bytes} bytes)"},
            )
            await resp(scope, receive, send)


class _TrackedRLock:
    """记录持有深度的可重入锁包装器，避免锁表淘汰误删同线程/跨线程在用锁。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._state_lock = threading.Lock()
        self.depth = 0

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        ok = self._lock.acquire(blocking=blocking, timeout=timeout)
        if ok:
            with self._state_lock:
                self.depth += 1
        return ok

    def release(self) -> None:
        with self._state_lock:
            self.depth = max(0, self.depth - 1)
        self._lock.release()

    def __enter__(self) -> "_TrackedRLock":
        self.acquire()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.release()


class _LockEntry:
    """锁表条目：`pin` 统计正在等待或持有该锁的上下文数，防止淘汰误删。"""

    __slots__ = ("lock", "pin")

    def __init__(self) -> None:
        self.lock = _TrackedRLock()
        self.pin = 0


class ProjectLockManager:
    """按工程/目标文件规范路径维护的引用计数可重入线程锁表。"""

    def __init__(self, max_entries: int = 512) -> None:
        self._guard = threading.Lock()
        self._locks: Dict[str, _LockEntry] = {}
        self._max_entries = max(32, int(max_entries))

    def _norm_key(self, path_or_dir: str) -> str:
        """归一化大小写与符号链接，确保同一物理目录/文件映射到同一把锁。"""
        return os.path.normcase(os.path.realpath(os.path.abspath(path_or_dir or ".")))

    def _prune_idle_locked(self, keep_key: str) -> None:
        """仅淘汰 `pin == 0` 且 `depth == 0` 的完全空闲锁，避免破坏并发互斥。"""
        if len(self._locks) < self._max_entries:
            return
        for k in list(self._locks.keys()):
            if k == keep_key:
                continue
            entry = self._locks[k]
            if entry.pin == 0 and entry.lock.depth == 0:
                del self._locks[k]
            if len(self._locks) < self._max_entries:
                break

    def _get_entry_locked(self, key: str) -> _LockEntry:
        entry = self._locks.get(key)
        if entry is None:
            self._prune_idle_locked(key)
            entry = _LockEntry()
            self._locks[key] = entry
        return entry

    def lock_for(self, path_or_dir: str) -> _TrackedRLock:
        key = self._norm_key(path_or_dir)
        with self._guard:
            return self._get_entry_locked(key).lock

    @contextmanager
    def acquire_for(self, path_or_dir: str, timeout: float = 2.0) -> Generator[None, None, None]:
        """带引用计数保护的单路径加锁上下文，超时抛出 `TimeoutError`。"""
        key = self._norm_key(path_or_dir)
        with self._guard:
            entry = self._get_entry_locked(key)
            entry.pin += 1
        acquired = False
        try:
            acquired = entry.lock.acquire(timeout=max(0.05, float(timeout)))
            if not acquired:
                raise TimeoutError("目标工程正在被另一项任务读写，请稍后重试。")
            yield
        finally:
            if acquired:
                entry.lock.release()
            with self._guard:
                entry.pin = max(0, entry.pin - 1)

    @contextmanager
    def acquire_many(
        self,
        paths_or_dirs: Sequence[str],
        timeout: Optional[float] = None,
    ) -> Generator[None, None, None]:
        """按规范键字典序依次获取多把锁（防止 AB-BA 死锁），退出时逆序释放。"""
        keys = sorted({self._norm_key(p) for p in paths_or_dirs if p})
        entries: list[_LockEntry] = []
        with self._guard:
            for key in keys:
                entry = self._get_entry_locked(key)
                entry.pin += 1
                entries.append(entry)
        acquired: list[_LockEntry] = []
        deadline = (time.monotonic() + max(0.05, float(timeout))) if timeout is not None else None
        try:
            for entry in entries:
                if deadline is None:
                    ok = entry.lock.acquire()
                else:
                    rem = max(0.01, deadline - time.monotonic())
                    ok = entry.lock.acquire(timeout=rem)
                if not ok:
                    raise TimeoutError("目标工程正在被另一项任务读写，请稍后重试。")
                acquired.append(entry)
            yield
        finally:
            for entry in reversed(acquired):
                entry.lock.release()
            with self._guard:
                for entry in entries:
                    entry.pin = max(0, entry.pin - 1)
