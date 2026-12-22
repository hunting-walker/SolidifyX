"""SolidifyX v2.0 用户配置、最近记录与自定义工艺预设 REST 路由。"""

from __future__ import annotations

from typing import Any, Dict, Literal, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from ..user_store import (
    clear_recent_items,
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


class PreferencesPatchReq(BaseModel):
    patch: Dict[str, Any]


class RecentRecordReq(BaseModel):
    kind: Literal["project", "csv"]
    path: str
    name: str = ""


class SavePresetReq(BaseModel):
    label: str
    fields: Dict[str, Any]
    slug: str = ""
    description: str = ""
    base_preset: str = ""
    overwrite: bool = True


class ImportPresetReq(BaseModel):
    bundle: Dict[str, Any]
    overwrite: bool = False


def _user_http_err(exc: Exception) -> HTTPException:
    if isinstance(exc, FileNotFoundError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, FileExistsError):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, PermissionError):
        return HTTPException(status_code=403, detail=str(exc))
    return HTTPException(status_code=400, detail=str(exc))


def build_user_router() -> APIRouter:
    """构建 `~/.solidifyx` 用户状态、偏好、最近记录与自定义预设管理路由。"""
    router = APIRouter()

    @router.get("/api/user/state")
    def api_user_state() -> Dict[str, Any]:
        return {
            "user_home_dir": get_user_home_dir(),
            "logs_dir": get_user_logs_dir(),
            "preferences": load_user_preferences(),
            "recent": load_recent_items(),
        }

    @router.put("/api/user/preferences")
    def api_user_prefs_update(req: PreferencesPatchReq) -> Dict[str, Any]:
        try:
            prefs = update_user_preferences(req.patch)
            return {"preferences": prefs, "saved": True}
        except Exception as exc:
            raise _user_http_err(exc) from exc

    @router.post("/api/user/preferences/reset")
    def api_user_prefs_reset() -> Dict[str, Any]:
        try:
            return {"preferences": reset_user_preferences()}
        except Exception as exc:
            raise _user_http_err(exc) from exc

    @router.post("/api/user/recent")
    def api_user_recent_record(req: RecentRecordReq) -> Dict[str, Any]:
        try:
            rec = (
                record_recent_project(req.path, name=req.name)
                if req.kind == "project"
                else record_recent_csv(req.path, name=req.name)
            )
            return {"recent": rec}
        except Exception as exc:
            raise _user_http_err(exc) from exc

    @router.delete("/api/user/recent")
    def api_user_recent_delete(
        kind: Literal["project", "csv", "all"] = Query(default="all"),
        path: Optional[str] = Query(default=None),
    ) -> Dict[str, Any]:
        try:
            if path and kind in ("project", "csv"):
                rec = remove_recent_item(kind, path)
            else:
                rec = clear_recent_items(kind)
            return {"recent": rec}
        except Exception as exc:
            raise _user_http_err(exc) from exc

    @router.post("/api/user/presets")
    def api_user_preset_save(req: SavePresetReq) -> Dict[str, Any]:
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
        try:
            deleted = delete_user_preset(preset_key)
            return {"deleted": deleted, "presets": list_all_presets()}
        except Exception as exc:
            raise _user_http_err(exc) from exc

    @router.get("/api/user/presets/{preset_key:path}/export")
    def api_user_preset_export(preset_key: str) -> Dict[str, Any]:
        try:
            return export_preset_bundle(preset_key)
        except Exception as exc:
            raise _user_http_err(exc) from exc

    @router.post("/api/user/presets/import")
    def api_user_preset_import(req: ImportPresetReq) -> Dict[str, Any]:
        try:
            preset = import_preset_bundle(req.bundle, overwrite=req.overwrite)
            return {"preset": preset, "presets": list_all_presets()}
        except Exception as exc:
            raise _user_http_err(exc) from exc

    return router
