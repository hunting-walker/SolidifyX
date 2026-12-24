"""SolidifyX v2.0 用户配置、最近记录与自定义工艺预设 REST 路由。"""

from __future__ import annotations

from typing import Any, Dict, Literal, Optional

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from ..utils.io_utils import validate_local_path_safe
from ..user.user_store import (
    clear_recent_items,
    configure_user_logging,
    delete_user_preset,
    export_preset_bundle,
    get_user_home_dir,
    get_user_logs_dir,
    import_preset_bundle,
    list_all_presets,
    load_recent_items,
    load_user_preferences,
    record_recent_csv,
    record_recent_project,
    remove_recent_item,
    reset_user_preferences,
    save_user_preset,
    update_user_preferences,
)
from .security import to_http_exception as _user_http_err


class PreferencesPatchReq(BaseModel):
    """工作台偏好局部更新请求（仅覆盖提供的字段）。"""

    patch: Dict[str, Any]


class RecentRecordReq(BaseModel):
    """最近打开工程或 CSV 的记录请求。"""

    kind: Literal["project", "csv"]
    path: str
    name: str = Field(default="", max_length=120)


class SavePresetReq(BaseModel):
    """保存用户自定义工艺预设请求。"""

    label: str
    fields: Dict[str, Any]
    slug: str = ""
    description: str = ""
    base_preset: str = ""
    overwrite: bool = True


class ImportPresetReq(BaseModel):
    """导入 `.solidifyx-preset.json` 预设包请求。"""

    bundle: Dict[str, Any]
    overwrite: bool = False


def build_user_router() -> APIRouter:
    """构建 `~/.solidifyx` 用户状态、偏好、最近记录与自定义预设管理路由。"""
    router = APIRouter()

    @router.get("/api/user/state")
    def api_user_state() -> Dict[str, Any]:
        """返回用户配置目录、日志目录、当前偏好与最近打开记录。"""
        return {
            "user_home_dir": get_user_home_dir(),
            "logs_dir": get_user_logs_dir(),
            "preferences": load_user_preferences(),
            "recent": load_recent_items(),
        }

    @router.put("/api/user/preferences")
    def api_user_prefs_update(req: PreferencesPatchReq) -> Dict[str, Any]:
        """合并更新偏好并立即热生效用户轮转日志级别。"""
        try:
            prefs = update_user_preferences(req.patch)
            configure_user_logging(prefs["server"]["log_level"])
            return {"preferences": prefs, "saved": True}
        except Exception as exc:
            raise _user_http_err(exc) from exc

    @router.post("/api/user/preferences/reset")
    def api_user_prefs_reset() -> Dict[str, Any]:
        """恢复默认偏好并同步重置用户日志级别（由中间件强制 JSON CSRF 校验）。"""
        try:
            prefs = reset_user_preferences()
            configure_user_logging(prefs["server"]["log_level"])
            return {"preferences": prefs}
        except Exception as exc:
            raise _user_http_err(exc) from exc

    @router.post("/api/user/recent")
    def api_user_recent_record(req: RecentRecordReq) -> Dict[str, Any]:
        """校验本地路径安全性后将工程或 CSV 置顶写入最近记录。"""
        try:
            safe_p = validate_local_path_safe(req.path)
            rec = (
                record_recent_project(safe_p, name=req.name)
                if req.kind == "project"
                else record_recent_csv(safe_p, name=req.name)
            )
            return {"recent": rec}
        except Exception as exc:
            raise _user_http_err(exc) from exc

    @router.delete("/api/user/recent")
    def api_user_recent_delete(
        kind: Literal["project", "csv", "all"] = Query(default="all"),
        path: Optional[str] = Query(default=None),
    ) -> Dict[str, Any]:
        """删除单条最近记录或按类别清空全部最近记录。"""
        try:
            if path and kind in ("project", "csv"):
                safe_p = validate_local_path_safe(path)
                rec = remove_recent_item(kind, safe_p)
            else:
                rec = clear_recent_items(kind)
            return {"recent": rec}
        except Exception as exc:
            raise _user_http_err(exc) from exc

    @router.post("/api/user/presets")
    def api_user_preset_save(req: SavePresetReq) -> Dict[str, Any]:
        """保存自定义工艺预设并返回刷新后的内置+自定义预设全集。"""
        try:
            preset = save_user_preset(
                label=req.label,
                part_data=req.fields,
                slug=req.slug,
                description=req.description,
                base_preset=req.base_preset,
                overwrite=req.overwrite,
            )
            return {"preset": preset, "presets": list_all_presets()}
        except Exception as exc:
            raise _user_http_err(exc) from exc

    @router.delete("/api/user/presets/{preset_key:path}")
    def api_user_preset_delete(preset_key: str) -> Dict[str, Any]:
        """删除指定自定义工艺预设并返回更新后的预设列表。"""
        try:
            deleted = delete_user_preset(preset_key)
            return {"deleted": deleted, "presets": list_all_presets()}
        except Exception as exc:
            raise _user_http_err(exc) from exc

    @router.get("/api/user/presets/{preset_key:path}/export")
    def api_user_preset_export(preset_key: str) -> Dict[str, Any]:
        """将内置或自定义预设导出为可分享的 JSON 预设包。"""
        try:
            return export_preset_bundle(preset_key)
        except Exception as exc:
            raise _user_http_err(exc) from exc

    @router.post("/api/user/presets/import")
    def api_user_preset_import(req: ImportPresetReq) -> Dict[str, Any]:
        """导入外部预设包；同名且 `overwrite=False` 时返回 HTTP 409。"""
        try:
            preset = import_preset_bundle(req.bundle, overwrite=req.overwrite)
            return {"preset": preset, "presets": list_all_presets()}
        except Exception as exc:
            raise _user_http_err(exc) from exc

    return router
