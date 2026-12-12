"""SolidifyX v2.0 FastAPI 应用工厂、API 路由及离线静态前端服务启动器。"""

from __future__ import annotations

import mimetypes
import os
import socket
import sys
import threading
import urllib.parse
import webbrowser
from typing import Any, Dict, List, Optional, Tuple

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from ..csv_presets import PROCESS_PRESETS, get_preset_defaults, write_template_csv
from ..version_info import get_app_title, get_display_version, get_resource_root
from .jobs import BuildJobManager, iter_sse_events
from .routes_stage2 import build_stage2_router
from .serializers import (
    list_local_fs,
    load_compact_layers,
    load_project_manifest_light,
    open_project_summary,
    preview_csv_layout,
)


class CsvPathReq(BaseModel):
    csv_path: str


class ProjectDirReq(BaseModel):
    project_dir: str


class ExportTemplateReq(BaseModel):
    out_path: str


class BuildStartReq(BaseModel):
    csv_path: str
    output_root: str = "output"
    project_name: Optional[str] = None
    allow_collision: bool = True
    force_export_all_vectors: bool = True


def _ensure_web_mimetypes() -> None:
    """强制覆盖 Windows 注册表中可能被污染为 text/plain 的静态资源 MIME 类型。"""
    mimetypes.init()
    mimetypes.add_type("text/javascript", ".js")
    mimetypes.add_type("text/javascript", ".mjs")
    mimetypes.add_type("text/css", ".css")
    mimetypes.add_type("image/svg+xml", ".svg")
    mimetypes.add_type("application/json", ".json")


_ensure_web_mimetypes()


class _LocalNoCacheStaticFiles(StaticFiles):
    """本地离线工作台静态资源服务：禁用 304 协商缓存以防浏览器复用旧 MIME/bundle。"""

    def file_response(
        self,
        full_path: Any,
        stat_result: os.stat_result,
        scope: Any,
        status_code: int = 200,
    ) -> FileResponse:
        response = FileResponse(full_path, status_code=status_code, stat_result=stat_result)
        response.headers["Cache-Control"] = "no-store"
        return response


def _resolve_frontend_dist() -> Optional[str]:
    """定位编译后的 Vite 前端静态资源目录（兼容源码树与 PyInstaller 打包）。"""
    cand = os.path.join(get_resource_root(), "frontend", "dist")
    if os.path.isfile(os.path.join(cand, "index.html")):
        return cand
    return None


_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "::ffff:127.0.0.1", "localhost", "testclient"}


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


def _is_allowed_local_origin(origin: str, host_header: str = "") -> bool:
    """仅放行本地回环 Origin，并在提供真实本机 Host 端口时强制校验端口同源。"""
    try:
        parsed = urllib.parse.urlparse(origin.strip())
    except Exception:
        return False
    if parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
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
    """轻量纯 ASGI 同源防护中间件（避免 BaseHTTPMiddleware 对 SSE 流式响应的缓冲影响）。"""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") == "http" and scope.get("method", "").upper() == "POST":
            origin: Optional[str] = None
            host_header = ""
            for k, v in scope.get("headers", []):
                kl = k.lower()
                if kl == b"origin":
                    origin = v.decode("latin-1")
                elif kl == b"host":
                    host_header = v.decode("latin-1")
            if origin is not None and not _is_allowed_local_origin(origin, host_header):
                resp = JSONResponse(
                    status_code=403,
                    content={"detail": f"禁止跨源 POST 请求: {origin}"},
                )
                await resp(scope, receive, send)
                return
        await self.app(scope, receive, send)


def create_app(initial_project_dir: Optional[str] = None) -> FastAPI:
    """构建 SolidifyX v2.0 本地 Web 工作台 FastAPI 实例。"""
    _ensure_web_mimetypes()
    app = FastAPI(title=get_app_title(), version=get_display_version())
    app.state.uvicorn_server = None
    app.add_middleware(_LocalOriginGuardMiddleware)
    job_mgr = BuildJobManager()
    init_proj = os.path.abspath(initial_project_dir) if (initial_project_dir and os.path.isdir(initial_project_dir)) else None

    @app.get("/api/health")
    def api_health() -> Dict[str, Any]:
        return {
            "status": "ok",
            "version": get_display_version(),
            "title": get_app_title(),
            "initial_project_dir": init_proj,
            "cwd": os.path.abspath(os.getcwd()),
        }

    @app.get("/api/fs/list")
    def api_fs_list(path: Optional[str] = Query(default=None)) -> Dict[str, Any]:
        return list_local_fs(path)

    @app.get("/api/presets")
    def api_presets() -> Dict[str, Any]:
        return {
            "presets": [
                {"key": k, "label": v, "defaults": get_preset_defaults(k)}
                for k, v in PROCESS_PRESETS.items()
            ]
        }

    @app.post("/api/template/export")
    def api_export_template(req: ExportTemplateReq) -> Dict[str, Any]:
        try:
            saved = write_template_csv(req.out_path)
            return {"csv_path": saved}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/layout/preview")
    def api_layout_preview(req: CsvPathReq) -> Dict[str, Any]:
        try:
            return preview_csv_layout(req.csv_path)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/build/start")
    def api_build_start(req: BuildStartReq) -> Dict[str, Any]:
        if not os.path.isfile(req.csv_path):
            raise HTTPException(status_code=404, detail=f"未找到配置文件: {req.csv_path}")
        job = job_mgr.start_build(
            csv_path=os.path.abspath(req.csv_path),
            output_root=os.path.abspath(req.output_root or "output"),
            project_name=req.project_name.strip() if req.project_name else None,
            allow_collision=req.allow_collision,
            force_export_all_vectors=req.force_export_all_vectors,
        )
        return {"job_id": job.job_id}

    @app.get("/api/build/stream/{job_id}")
    def api_build_stream(job_id: str, request: Request) -> StreamingResponse:
        job = job_mgr.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"未知编译任务 ID: {job_id}")
        raw_last_id = request.headers.get("last-event-id", "").strip()
        start_cursor = int(raw_last_id) if raw_last_id.isdigit() else 0
        return StreamingResponse(
            iter_sse_events(job, start_cursor=start_cursor),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/project/open")
    def api_project_open(req: ProjectDirReq) -> Dict[str, Any]:
        try:
            return open_project_summary(req.project_dir)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/project/layer")
    def api_project_layer(
        project_dir: str = Query(...),
        part_id: Optional[int] = Query(default=None),
        all_parts: bool = Query(default=False),
        layer_num: int = Query(default=1, ge=1),
        layer_start: Optional[int] = Query(default=None, ge=1),
        layer_end: Optional[int] = Query(default=None, ge=1),
        include_prev: bool = Query(default=False),
        include_disabled: bool = Query(default=False),
        lower_contour_only: bool = Query(default=False),
        active_layer: Optional[int] = Query(default=None, ge=1),
    ) -> Dict[str, Any]:
        try:
            summary = load_project_manifest_light(project_dir)
            parts_meta = summary["manifest"].get("parts", {})
            if all_parts or part_id is None:
                target_parts = sorted(int(k) for k in parts_meta.keys()) or [1]
            else:
                target_parts = [int(part_id)]

            if layer_start is not None and layer_end is not None:
                lo, hi = min(layer_start, layer_end), max(layer_start, layer_end)
                target_layers = list(range(lo, hi + 1))
            else:
                target_layers = [layer_num]
                if include_prev and layer_num > 1:
                    target_layers = [layer_num - 1, layer_num]

            eff_active = active_layer if active_layer is not None else (max(target_layers) if (lower_contour_only and target_layers) else None)
            return load_compact_layers(
                summary["project_dir"],
                target_parts,
                target_layers,
                include_disabled=include_disabled,
                summary=summary,
                lower_contour_only=lower_contour_only,
                active_layer=eff_active,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    app.include_router(build_stage2_router(job_mgr))

    @app.post("/api/shutdown")
    def api_shutdown(request: Request) -> Dict[str, str]:
        client_host = request.client.host if request.client else ""
        if client_host not in _LOOPBACK_HOSTS:
            raise HTTPException(status_code=403, detail="仅限本地环回请求退出工作台服务。")

        def _trigger_exit() -> None:
            srv = getattr(app.state, "uvicorn_server", None)
            if srv is not None:
                srv.should_exit = True

        timer = threading.Timer(0.15, _trigger_exit)
        timer.daemon = True
        timer.start()
        return {"status": "shutting_down"}

    dist_dir = _resolve_frontend_dist()
    if dist_dir is not None:
        assets_dir = os.path.join(dist_dir, "assets")
        if os.path.isdir(assets_dir):
            app.mount("/assets", _LocalNoCacheStaticFiles(directory=assets_dir), name="assets")

        @app.get("/")
        def serve_index() -> FileResponse:
            return FileResponse(
                os.path.join(dist_dir, "index.html"),
                headers={"Cache-Control": "no-store"},
            )
    else:
        @app.get("/")
        def serve_missing_frontend() -> HTMLResponse:
            html = (
                "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
                "<title>SolidifyX 前端尚未构建</title></head>"
                "<body style='font-family:sans-serif;background:#0b0f17;color:#e5edf7;padding:32px'>"
                "<h2>SolidifyX v2.0 前端静态资源未就绪</h2>"
                "<p>未找到 <code>frontend/dist/index.html</code>，请先在仓库根目录运行：</p>"
                "<pre style='background:#162032;padding:12px;border-radius:6px'>pnpm --dir frontend build</pre>"
                "<p>构建完成后刷新此页面即可使用。</p></body></html>"
            )
            return HTMLResponse(content=html, headers={"Cache-Control": "no-store"})

    return app


def _pick_free_port(host: str) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return int(s.getsockname()[1])


def run_web_server(
    host: str = "127.0.0.1",
    port: int = 0,
    open_browser: bool = True,
    initial_project_dir: Optional[str] = None,
) -> None:
    """启动本地 FastAPI + Uvicorn 工作台服务并按需拉起系统浏览器。"""
    bind_port = _pick_free_port(host) if port <= 0 else int(port)
    app = create_app(initial_project_dir=initial_project_dir)
    url = f"http://{host}:{bind_port}/"
    if initial_project_dir:
        q = urllib.parse.urlencode({"project": os.path.abspath(initial_project_dir)})
        url = f"{url}?{q}"

    if open_browser:
        threading.Timer(0.65, lambda: webbrowser.open(url)).start()

    if getattr(sys.stdout, "write", None) is not None:
        print(f"[{get_app_title()}] Web Workbench running at: {url}", flush=True)

    # 禁用 uvicorn 默认 log_config，避免 PyInstaller --windowed 无 stdout/isatty 时崩溃
    cfg = uvicorn.Config(
        app,
        host=host,
        port=bind_port,
        log_config=None,
        access_log=False,
        log_level="warning",
    )
    server = uvicorn.Server(cfg)
    app.state.uvicorn_server = server
    server.run()
