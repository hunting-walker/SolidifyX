"""SolidifyX v2.0 FastAPI 应用工厂、API 路由及离线静态前端服务启动器。"""

from __future__ import annotations

import logging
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
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from ..config.csv_presets import write_template_csv
from ..utils.io_utils import validate_local_path_safe, validate_project_name
from ..user.user_store import (
    configure_user_logging,
    get_user_home_dir,
    list_all_presets,
    load_user_preferences,
    record_recent_project,
)
from ..version_info import get_app_title, get_display_version, get_resource_root
from .jobs import BuildJobManager, TooManyJobsError, iter_sse_events_async
from .layer_cache import encode_compact_layers_binary
from .routes_stage2 import build_stage2_router
from .routes_user import build_user_router
from .security import (
    MaxBodySizeMiddleware,
    ProjectLockManager,
    _LOOPBACK_HOSTS,
    _LocalOriginGuardMiddleware,
    _is_allowed_local_origin,
    to_http_exception as _to_http_exception,
)
from .serializers import (
    list_local_fs,
    load_compact_layers,
    load_project_manifest_light,
    open_project_summary,
    preview_csv_layout,
)

# 单次分层查询允许的最大层跨度与切片总数上限（零件数 × 层数），防止大件请求打爆内存
MAX_LAYER_QUERY_SPAN = 50
MAX_LAYER_SLICE_BUDGET = 200
_logger = logging.getLogger(__name__)


class CsvPathReq(BaseModel):
    """仅包含配置 CSV 路径的通用请求模型。"""

    csv_path: str


class ProjectDirReq(BaseModel):
    """已编译工程目录路径请求模型。"""

    project_dir: str


class ExportTemplateReq(BaseModel):
    """导出标准配置模板 CSV 的目标路径请求模型。"""

    out_path: str


class BuildStartReq(BaseModel):
    """启动异步编译任务的参数请求模型。"""

    csv_path: str
    output_root: str = "output"
    project_name: Optional[str] = None
    allow_collision: bool = True
    force_export_all_vectors: bool = True
    generate_visuals: bool = False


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


def create_app(initial_project_dir: Optional[str] = None) -> FastAPI:
    """构建 SolidifyX v2.0 本地 Web 工作台 FastAPI 实例。"""
    _ensure_web_mimetypes()
    cached_version = get_display_version()
    cached_title = get_app_title()
    # 离线本地工作台关闭 Swagger/ReDoc（避免引入外部 CDN 依赖或暴露多余接口面）
    app = FastAPI(title=cached_title, version=cached_version, docs_url=None, redoc_url=None)
    app.state.uvicorn_server = None
    shutdown_event = threading.Event()
    app.state.shutdown_event = shutdown_event
    app.add_middleware(MaxBodySizeMiddleware, max_bytes=10 * 1024 * 1024)
    app.add_middleware(_LocalOriginGuardMiddleware)
    project_locks = ProjectLockManager()
    app.state.project_locks = project_locks
    job_mgr = BuildJobManager(project_locks=project_locks)
    init_proj = os.path.abspath(initial_project_dir) if (initial_project_dir and os.path.isdir(initial_project_dir)) else None
    res_root = get_resource_root()
    samples_dir = os.path.join(res_root, "templates", "samples")
    default_tpl_csv = os.path.join(res_root, "templates", "SolidifyX_v2.0_Template.csv")
    if not os.path.isfile(default_tpl_csv):
        alt_csv = os.path.join(res_root, "templates", "SolidifyX_v2_template.csv")
        default_tpl_csv = alt_csv if os.path.isfile(alt_csv) else ""

    @app.get("/api/health")
    def api_health() -> Dict[str, Any]:
        return {
            "status": "ok",
            "version": cached_version,
            "title": cached_title,
            "initial_project_dir": init_proj,
            "cwd": os.path.abspath(os.getcwd()),
            "default_template_csv": os.path.abspath(default_tpl_csv) if default_tpl_csv else "",
            "samples_dir": os.path.abspath(samples_dir) if os.path.isdir(samples_dir) else "",
            "user_home_dir": get_user_home_dir(),
        }

    @app.get("/api/fs/list")
    def api_fs_list(path: Optional[str] = Query(default=None)) -> Dict[str, Any]:
        try:
            return list_local_fs(path)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/presets")
    def api_presets() -> Dict[str, Any]:
        return {"presets": list_all_presets()}

    @app.post("/api/template/export")
    def api_export_template(req: ExportTemplateReq) -> Dict[str, Any]:
        try:
            safe_out = validate_local_path_safe(req.out_path, required_exts=(".csv",))
            with project_locks.acquire_for(safe_out):
                saved = write_template_csv(safe_out)
            return {"csv_path": saved}
        except Exception as exc:
            raise _to_http_exception(exc) from exc

    @app.post("/api/layout/preview")
    def api_layout_preview(req: CsvPathReq) -> Dict[str, Any]:
        try:
            safe_csv = validate_local_path_safe(req.csv_path, required_exts=(".csv",))
            with project_locks.acquire_for(safe_csv):
                return preview_csv_layout(safe_csv)
        except Exception as exc:
            raise _to_http_exception(exc) from exc

    @app.post("/api/build/start")
    def api_build_start(req: BuildStartReq) -> Dict[str, Any]:
        try:
            safe_csv = validate_local_path_safe(req.csv_path, required_exts=(".csv",))
            safe_root = validate_local_path_safe(req.output_root or "output")
            if req.project_name and req.project_name.strip():
                safe_proj = validate_project_name(req.project_name)
            else:
                validate_project_name(os.path.splitext(os.path.basename(safe_csv))[0])
                safe_proj = None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not os.path.isfile(safe_csv):
            raise HTTPException(status_code=404, detail=f"未找到配置文件: {req.csv_path}")
        try:
            job = job_mgr.start_build(
                csv_path=safe_csv,
                output_root=safe_root,
                project_name=safe_proj,
                allow_collision=req.allow_collision,
                force_export_all_vectors=req.force_export_all_vectors,
                generate_visuals=req.generate_visuals,
            )
            return {"job_id": job.job_id}
        except TooManyJobsError as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc

    @app.get("/api/build/stream/{job_id}")
    async def api_build_stream(job_id: str, request: Request) -> StreamingResponse:
        """以 SSE 流推送后台编译/评测事件，支持通过 `Last-Event-ID` 断点续传。"""
        job = job_mgr.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"未知编译任务 ID: {job_id}")
        raw_last_id = request.headers.get("last-event-id", "").strip()
        # 限制 ID 长度至 12 位纯 ASCII 数字，防止超大整数解析或异常输入
        start_cursor = int(raw_last_id) if (1 <= len(raw_last_id) <= 12 and raw_last_id.isascii() and raw_last_id.isdigit()) else 0
        return StreamingResponse(
            iter_sse_events_async(job, start_cursor=start_cursor, shutdown_event=shutdown_event),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/project/open")
    def api_project_open(req: ProjectDirReq) -> Dict[str, Any]:
        try:
            safe_dir = validate_local_path_safe(req.project_dir)
            with project_locks.acquire_for(safe_dir):
                res = open_project_summary(safe_dir)
            record_recent_project(res["project_dir"], name=res.get("project_name", ""))
            return res
        except Exception as exc:
            raise _to_http_exception(exc) from exc

    @app.get("/api/project/layer")
    def api_project_layer(
        project_dir: str = Query(...),
        part_id: Optional[int] = Query(default=None, ge=1),
        all_parts: bool = Query(default=False),
        layer_num: int = Query(default=1, ge=1),
        layer_start: Optional[int] = Query(default=None, ge=1),
        layer_end: Optional[int] = Query(default=None, ge=1),
        include_prev: bool = Query(default=False),
        include_disabled: bool = Query(default=False),
        lower_contour_only: bool = Query(default=False),
        active_layer: Optional[int] = Query(default=None, ge=1),
        format: str = Query(default="json"),
    ) -> Any:
        try:
            fmt = (format or "json").strip().lower()
            if fmt not in ("json", "bin"):
                raise ValueError(f"不支持的 format 参数 '{format}'，仅允许 'json' 或 'bin'。")
            if (layer_start is None) != (layer_end is None):
                raise ValueError("layer_start 与 layer_end 必须同时提供或同时省略。")
            safe_dir = validate_local_path_safe(project_dir)
            with project_locks.acquire_for(safe_dir, timeout=2.0):
                summary = load_project_manifest_light(safe_dir)
                parts_meta = summary["manifest"].get("parts", {})
                if all_parts or part_id is None:
                    target_parts = sorted(int(k) for k in parts_meta.keys()) or [1]
                else:
                    target_parts = [int(part_id)]

                if layer_start is not None and layer_end is not None:
                    lo, hi = min(layer_start, layer_end), max(layer_start, layer_end)
                    if (hi - lo + 1) > MAX_LAYER_QUERY_SPAN:
                        raise ValueError(
                            f"单次请求层区间 [{lo}, {hi}] 跨度 ({hi - lo + 1}) 超过上限 {MAX_LAYER_QUERY_SPAN} 层。"
                        )
                    target_layers = list(range(lo, hi + 1))
                else:
                    target_layers = [layer_num]
                    if include_prev and layer_num > 1:
                        target_layers = [layer_num - 1, layer_num]

                eff_active = active_layer if active_layer is not None else (max(target_layers) if (lower_contour_only and target_layers) else None)
                if len(target_parts) * len(target_layers) > MAX_LAYER_SLICE_BUDGET:
                    raise ValueError(
                        f"单次请求切片总数 {len(target_parts)}x{len(target_layers)} 超过上限 {MAX_LAYER_SLICE_BUDGET}。"
                    )
                payload = load_compact_layers(
                    summary["project_dir"],
                    target_parts,
                    target_layers,
                    include_disabled=include_disabled,
                    summary=summary,
                    lower_contour_only=lower_contour_only,
                    active_layer=eff_active,
                    raw_arrays=(fmt == "bin"),
                )
                if fmt == "bin":
                    return Response(
                        content=encode_compact_layers_binary(payload),
                        media_type="application/octet-stream",
                    )
                return payload
        except Exception as exc:
            raise _to_http_exception(exc) from exc

    app.include_router(build_stage2_router(job_mgr, project_locks=project_locks))
    app.include_router(build_user_router())

    @app.post("/api/shutdown")
    def api_shutdown(request: Request) -> Dict[str, str]:
        """仅限环回地址触发的优雅退出入口：先唤醒所有 SSE 订阅者再通知 Uvicorn 退出。"""
        client_host = (request.client.host if request.client else "").lower()
        if client_host not in (_LOOPBACK_HOSTS | {"testclient"}):
            raise HTTPException(status_code=403, detail="仅限本地环回请求退出工作台服务。")

        def _trigger_exit() -> None:
            shutdown_event.set()
            job_mgr.wake_all_sse()
            srv = getattr(app.state, "uvicorn_server", None)
            if srv is not None:
                srv.should_exit = True

        # 延时 150ms 让 HTTP 响应先正常 flush 回浏览器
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
    """向操作系统申请指定地址上的临时空闲 TCP 端口。"""
    infos = socket.getaddrinfo(host, 0, type=socket.SOCK_STREAM)
    family, socktype, proto, _, sockaddr = infos[0]
    with socket.socket(family, socktype, proto) as s:
        s.bind(sockaddr[:2])
        return int(s.getsockname()[1])


def _probe_port_available(host: str, port: int) -> bool:
    """探测偏好端口当前是否可绑定，被占用时由启动器平滑回退至随机空闲端口。"""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        family, socktype, proto, _, sockaddr = infos[0]
        with socket.socket(family, socktype, proto) as s:
            s.bind(sockaddr[:2])
        return True
    except OSError:
        return False


def run_web_server(
    host: str = "127.0.0.1",
    port: Optional[int] = None,
    open_browser: Optional[bool] = None,
    initial_project_dir: Optional[str] = None,
) -> None:
    """启动本地 FastAPI + Uvicorn 工作台服务并按需拉起系统浏览器。"""
    prefs = load_user_preferences()
    srv_prefs = prefs.get("server", {})
    configure_user_logging(srv_prefs.get("log_level"))
    pref_port = int(srv_prefs.get("default_port", 0) or 0)
    eff_port = int(port) if port is not None else pref_port
    if eff_port <= 0:
        bind_port = _pick_free_port(host)
    elif port is None and not _probe_port_available(host, eff_port):
        _logger.warning("偏好端口 %d 已被占用，自动切换至空闲端口。", eff_port)
        bind_port = _pick_free_port(host)
    else:
        bind_port = eff_port
    eff_open_browser = bool(srv_prefs.get("open_browser", True)) if open_browser is None else bool(open_browser)
    app = create_app(initial_project_dir=initial_project_dir)
    host_disp = f"[{host}]" if (":" in host and not host.startswith("[")) else host
    url = f"http://{host_disp}:{bind_port}/"
    if initial_project_dir:
        q = urllib.parse.urlencode({"project": os.path.abspath(initial_project_dir)})
        url = f"{url}?{q}"

    if eff_open_browser:
        b_timer = threading.Timer(0.65, lambda: webbrowser.open(url))
        b_timer.daemon = True
        b_timer.start()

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
        timeout_graceful_shutdown=3,
    )
    server = uvicorn.Server(cfg)
    app.state.uvicorn_server = server
    server.run()
