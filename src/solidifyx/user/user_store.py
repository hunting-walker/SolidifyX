"""SolidifyX v2.0 用户级配置、最近工程记录与轮转日志存储 (`~/.solidifyx`)。

设计铁律：
    1. 编译内核（`pipeline`/`compiler`/`audit`/`planner`/`csv_*`/`project_init`）严禁导入本模块；
    2. 支持 `SOLIDIFYX_HOME` 环境变量覆盖默认 `Path.home() / ".solidifyx"`，并经安全路径校验；
    3. 任何 JSON 损坏或目录不可写场景均静默降级至默认值，绝不阻塞启动、编译或列表读取。
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import logging
import math
import os
import threading
from logging.handlers import RotatingFileHandler
from typing import Any, Dict, List, Literal, Optional, Tuple

from ..utils.io_utils import atomic_write_json, validate_local_path_safe
from .user_presets import (
    MAX_PRESET_JSON_BYTES,
    USER_PRESET_PREFIX,
    apply_any_preset_to_part,
    delete_user_preset,
    export_preset_bundle,
    import_preset_bundle,
    list_all_presets,
    list_user_presets,
    load_user_preset,
    resolve_preset_for_init,
    save_user_preset,
    slugify_preset_name,
)

MAX_RECENT_ITEMS = 12
_VIEW_MODES = ("2d", "3d")
_STACK_MODES = ("cutaway3d", "single", "range")
_COLOR_MODES = ("zone", "power", "speed", "order")
_PATH_MODES = ("relative", "absolute")
_LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
# 进程内可重入锁：串行化偏好、最近记录、预设与轮转日志文件的读写替换
_STORE_LOCK = threading.RLock()
_logger = logging.getLogger(__name__)

__all__ = [
    "MAX_PRESET_JSON_BYTES",
    "MAX_RECENT_ITEMS",
    "USER_PRESET_PREFIX",
    "apply_any_preset_to_part",
    "clear_recent_items",
    "configure_user_logging",
    "default_user_preferences",
    "delete_user_preset",
    "export_preset_bundle",
    "get_user_home_dir",
    "get_user_logs_dir",
    "get_user_presets_dir",
    "import_preset_bundle",
    "list_all_presets",
    "list_user_presets",
    "load_recent_items",
    "load_user_preferences",
    "load_user_preset",
    "record_recent_csv",
    "record_recent_project",
    "remove_recent_item",
    "reset_user_preferences",
    "resolve_preset_for_init",
    "sanitize_preferences",
    "save_user_preset",
    "slugify_preset_name",
    "update_user_preferences",
]


def _utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _norm_key(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def get_user_home_dir() -> str:
    """解析用户配置根目录（优先读取 `SOLIDIFYX_HOME`，否则 `~/.solidifyx`），读取阶段不建目录。"""
    raw = os.environ.get("SOLIDIFYX_HOME", "").strip()
    if raw:
        return os.path.abspath(validate_local_path_safe(os.path.expanduser(raw)))
    return os.path.abspath(os.path.join(os.path.expanduser("~"), ".solidifyx"))


def get_user_logs_dir() -> str:
    return os.path.join(get_user_home_dir(), "logs")


def get_user_presets_dir() -> str:
    return os.path.join(get_user_home_dir(), "presets")


def default_user_preferences() -> Dict[str, Any]:
    """返回工作台偏好设置（输出路径、视口状态、服务参数）的默认快照。"""
    return {
        "schema_version": "1",
        "default_output_dir": "",
        "last_browse_dir": "",
        "path_mode": "relative",
        "allow_collision": True,
        "export_all_semantics": True,
        "sidebar_width": 356,
        "viewport": {
            "view_mode": "3d",
            "stack_mode": "cutaway3d",
            "color_mode": "zone",
            "z_scale": 12,
            "ghost_prev": True,
            "lower_opacity": 0.2,
            "lower_contour_only": True,
            "show_spots": True,
            "show_jumps": False,
            "show_arrows": True,
            "show_chamber_envelope": True,
        },
        "server": {
            "default_port": 0,
            "open_browser": True,
            "log_level": "WARNING",
        },
    }


def _check_enum(val: Any, allowed: Tuple[str, ...], default: str, name: str, strict: bool) -> str:
    if isinstance(val, str) and val in allowed:
        return val
    if strict:
        raise ValueError(f"偏好项 '{name}' 取值非法: {val!r}，可选 {allowed}")
    return default


def _check_bool(val: Any, default: bool, name: str, strict: bool) -> bool:
    if isinstance(val, bool):
        return val
    if strict:
        raise ValueError(f"偏好项 '{name}' 必须为布尔值，当前为 {val!r}")
    return default


def _check_int(val: Any, lo: int, hi: int, default: int, name: str, strict: bool) -> int:
    if not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(val) and float(val).is_integer():
        iv = int(val)
        if lo <= iv <= hi:
            return iv
    if strict:
        raise ValueError(f"偏好项 '{name}' 必须为 [{lo}, {hi}] 整数，当前为 {val!r}")
    return default


def _check_float(val: Any, lo: float, hi: float, default: float, name: str, strict: bool) -> float:
    if not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(val):
        fv = float(val)
        if lo <= fv <= hi:
            return round(fv, 4)
    if strict:
        raise ValueError(f"偏好项 '{name}' 必须为 [{lo}, {hi}] 数值，当前为 {val!r}")
    return default


def _check_path(val: Any, default: str, name: str, strict: bool) -> str:
    if val is None or val == "":
        return ""
    if isinstance(val, str):
        stripped = val.strip()
        if not stripped:
            return ""
        try:
            return os.path.abspath(validate_local_path_safe(stripped))
        except ValueError:
            if strict:
                raise
            return default
    if strict:
        raise ValueError(f"偏好项 '{name}' 必须为路径字符串。")
    return default


def sanitize_preferences(raw: Any, strict: bool = False) -> Dict[str, Any]:
    """校验并规范化用户偏好字典；`strict=False` 时逐字段容错回退默认值。"""
    base = default_user_preferences()
    if not isinstance(raw, dict):
        if strict:
            raise ValueError("偏好配置必须为 JSON 对象。")
        return base

    out = copy.deepcopy(base)
    for k in ("default_output_dir", "last_browse_dir"):
        if k in raw:
            out[k] = _check_path(raw[k], base[k], k, strict)
    if "path_mode" in raw:
        out["path_mode"] = _check_enum(raw["path_mode"], _PATH_MODES, base["path_mode"], "path_mode", strict)
    if "allow_collision" in raw:
        out["allow_collision"] = _check_bool(raw["allow_collision"], base["allow_collision"], "allow_collision", strict)
    if "export_all_semantics" in raw:
        out["export_all_semantics"] = _check_bool(
            raw["export_all_semantics"], base["export_all_semantics"], "export_all_semantics", strict
        )
    if "sidebar_width" in raw:
        out["sidebar_width"] = _check_int(raw["sidebar_width"], 280, 520, base["sidebar_width"], "sidebar_width", strict)

    vp_raw = raw.get("viewport")
    if isinstance(vp_raw, dict):
        vp_d, vp = base["viewport"], out["viewport"]
        if "view_mode" in vp_raw:
            vp["view_mode"] = _check_enum(vp_raw["view_mode"], _VIEW_MODES, vp_d["view_mode"], "viewport.view_mode", strict)
        if "stack_mode" in vp_raw:
            vp["stack_mode"] = _check_enum(vp_raw["stack_mode"], _STACK_MODES, vp_d["stack_mode"], "viewport.stack_mode", strict)
        if "color_mode" in vp_raw:
            vp["color_mode"] = _check_enum(vp_raw["color_mode"], _COLOR_MODES, vp_d["color_mode"], "viewport.color_mode", strict)
        if "z_scale" in vp_raw:
            vp["z_scale"] = _check_int(vp_raw["z_scale"], 1, 40, vp_d["z_scale"], "viewport.z_scale", strict)
        if "lower_opacity" in vp_raw:
            vp["lower_opacity"] = _check_float(vp_raw["lower_opacity"], 0.0, 1.0, vp_d["lower_opacity"], "viewport.lower_opacity", strict)
        for bk in ("ghost_prev", "lower_contour_only", "show_spots", "show_jumps", "show_arrows", "show_chamber_envelope"):
            if bk in vp_raw:
                vp[bk] = _check_bool(vp_raw[bk], vp_d[bk], f"viewport.{bk}", strict)
    elif vp_raw is not None and strict:
        raise ValueError("偏好项 'viewport' 必须为 JSON 对象。")

    sv_raw = raw.get("server")
    if isinstance(sv_raw, dict):
        sv_d, sv = base["server"], out["server"]
        if "default_port" in sv_raw:
            p_raw = sv_raw["default_port"]
            if not isinstance(p_raw, bool) and isinstance(p_raw, (int, float)) and math.isfinite(p_raw) and float(p_raw).is_integer():
                pv = int(p_raw)
                if pv == 0 or (1024 <= pv <= 65535):
                    sv["default_port"] = pv
                elif strict:
                    raise ValueError(f"server.default_port 必须为 0 或 [1024, 65535]，当前为 {p_raw!r}")
            elif strict:
                raise ValueError(f"server.default_port 必须为整数，当前为 {p_raw!r}")
        if "open_browser" in sv_raw:
            sv["open_browser"] = _check_bool(sv_raw["open_browser"], sv_d["open_browser"], "server.open_browser", strict)
        if "log_level" in sv_raw:
            lv = sv_raw["log_level"].upper() if isinstance(sv_raw["log_level"], str) else sv_raw["log_level"]
            sv["log_level"] = _check_enum(lv, _LOG_LEVELS, sv_d["log_level"], "server.log_level", strict)
    elif sv_raw is not None and strict:
        raise ValueError("偏好项 'server' 必须为 JSON 对象。")
    return out


_MAX_USER_JSON_BYTES = 512 * 1024


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"用户配置 JSON 包含非法非有限常量: {token}")


def _read_json_safe(path: str) -> Optional[Any]:
    """带大小上限与 NaN/Inf 拒绝的安全 JSON 读取，失败时记录告警并返回 `None`。"""
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "rb") as f:
            raw_bytes = f.read(_MAX_USER_JSON_BYTES + 1)
        if len(raw_bytes) > _MAX_USER_JSON_BYTES:
            _logger.warning("用户配置文件超过大小上限 (%s): %d bytes", path, len(raw_bytes))
            return None
        return json.loads(raw_bytes.decode("utf-8"), parse_constant=_reject_json_constant)
    except (OSError, ValueError, TypeError) as exc:
        _logger.warning("读取用户配置文件失败 (%s): %s", path, exc)
        return None


def _prefs_file() -> str:
    return os.path.join(get_user_home_dir(), "preferences.json")


def _recent_file() -> str:
    return os.path.join(get_user_home_dir(), "recent.json")


def load_user_preferences() -> Dict[str, Any]:
    with _STORE_LOCK:
        try:
            raw = _read_json_safe(_prefs_file())
            return default_user_preferences() if raw is None else sanitize_preferences(raw, strict=False)
        except Exception as exc:
            _logger.warning("解析用户偏好失败，回退默认值: %s", exc)
            return default_user_preferences()


def update_user_preferences(patch: Dict[str, Any]) -> Dict[str, Any]:
    """对 `viewport`/`server` 做单层浅合并后严格校验，并原子化写入 `preferences.json`。"""
    if not isinstance(patch, dict):
        raise ValueError("偏好更新请求体必须为 JSON 对象。")
    with _STORE_LOCK:
        cur = load_user_preferences()
        merged = copy.deepcopy(cur)
        for k, v in patch.items():
            if k in ("viewport", "server") and isinstance(v, dict) and isinstance(merged.get(k), dict):
                merged[k] = {**merged[k], **v}
            else:
                merged[k] = v
        validated = sanitize_preferences(merged, strict=True)
        atomic_write_json(_prefs_file(), validated)
        return validated


def reset_user_preferences() -> Dict[str, Any]:
    with _STORE_LOCK:
        defaults = default_user_preferences()
        atomic_write_json(_prefs_file(), defaults)
        return defaults


def _empty_recent() -> Dict[str, List[Dict[str, Any]]]:
    return {"projects": [], "csvs": []}


def _load_recent_raw() -> Dict[str, List[Dict[str, Any]]]:
    try:
        raw = _read_json_safe(_recent_file())
    except Exception:
        return _empty_recent()
    if not isinstance(raw, dict):
        return _empty_recent()
    out = _empty_recent()
    for bucket in ("projects", "csvs"):
        items = raw.get(bucket)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                continue
            p = item["path"].strip()
            if not p:
                continue
            try:
                safe_p = validate_local_path_safe(p)
            except ValueError:
                continue
            out[bucket].append({
                "path": safe_p,
                "name": str(item.get("name") or os.path.basename(safe_p.rstrip("\\/")) or safe_p)[:120],
                "opened_at": str(item.get("opened_at") or ""),
            })
            if len(out[bucket]) >= MAX_RECENT_ITEMS:
                break
    return out


def _annotate_recent(state: Dict[str, List[Dict[str, Any]]]) -> Dict[str, List[Dict[str, Any]]]:
    return {
        "projects": [{**it, "exists": os.path.isdir(it["path"])} for it in state["projects"]],
        "csvs": [{**it, "exists": os.path.isfile(it["path"])} for it in state["csvs"]],
    }


def load_recent_items() -> Dict[str, List[Dict[str, Any]]]:
    with _STORE_LOCK:
        return _annotate_recent(_load_recent_raw())


def _record_recent(bucket: Literal["projects", "csvs"], target_path: str, name: str = "") -> Dict[str, List[Dict[str, Any]]]:
    """按归一化路径去重并置顶插入最近记录，超过 `MAX_RECENT_ITEMS` 时截断尾部。"""
    with _STORE_LOCK:
        cur = _load_recent_raw()
        try:
            abs_p = os.path.abspath(validate_local_path_safe(target_path))
            key = _norm_key(abs_p)
            entry = {"path": abs_p, "name": (name.strip() or os.path.basename(abs_p.rstrip("\\/")) or abs_p)[:120], "opened_at": _utc_now_iso()}
            cur[bucket] = [entry, *[it for it in cur[bucket] if _norm_key(it["path"]) != key]][:MAX_RECENT_ITEMS]
            atomic_write_json(_recent_file(), cur)
        except Exception as exc:
            _logger.warning("写入最近记录失败 (%s): %s", bucket, exc)
        return _annotate_recent(cur)


def record_recent_project(project_dir: str, name: str = "") -> Dict[str, List[Dict[str, Any]]]:
    return _record_recent("projects", project_dir, name=name)


def record_recent_csv(csv_path: str, name: str = "") -> Dict[str, List[Dict[str, Any]]]:
    return _record_recent("csvs", csv_path, name=name)


def remove_recent_item(kind: Literal["project", "csv"], path: str) -> Dict[str, List[Dict[str, Any]]]:
    bucket: Literal["projects", "csvs"] = "projects" if kind == "project" else "csvs"
    safe_p = validate_local_path_safe(path)
    with _STORE_LOCK:
        cur = _load_recent_raw()
        try:
            key = _norm_key(safe_p)
            cur[bucket] = [it for it in cur[bucket] if _norm_key(it["path"]) != key]
            atomic_write_json(_recent_file(), cur)
        except Exception as exc:
            _logger.warning("移除最近记录失败: %s", exc)
        return _annotate_recent(cur)


def clear_recent_items(kind: Literal["project", "csv", "all"] = "all") -> Dict[str, List[Dict[str, Any]]]:
    with _STORE_LOCK:
        cur = _load_recent_raw()
        if kind in ("project", "all"):
            cur["projects"] = []
        if kind in ("csv", "all"):
            cur["csvs"] = []
        try:
            atomic_write_json(_recent_file(), cur)
        except Exception as exc:
            _logger.warning("清空最近记录失败: %s", exc)
        return _annotate_recent(cur)


def configure_user_logging(log_level: Optional[str] = None) -> Optional[str]:
    """为 `solidifyx` 日志器挂载轮转文件日志（`logs/solidifyx_web.log`），不可写时静默降级。"""
    with _STORE_LOCK:
        try:
            lv_name = str(log_level or load_user_preferences()["server"]["log_level"]).upper()
            if lv_name not in _LOG_LEVELS:
                lv_name = "WARNING"
            lv = getattr(logging, lv_name, logging.WARNING)
            logs_dir = get_user_logs_dir()
            os.makedirs(logs_dir, exist_ok=True)
            log_path = os.path.abspath(os.path.join(logs_dir, "solidifyx_web.log"))
            if os.path.islink(log_path):
                _logger.warning("拒绝写入符号链接日志文件: %s", log_path)
                return None
            pkg_logger = logging.getLogger("solidifyx")
            pkg_logger.setLevel(lv)
            # 通过私有标记复用同一轮转日志 handler，避免热改级别或重载时重复挂载
            for h in list(pkg_logger.handlers):
                if getattr(h, "_solidifyx_user_log", False):
                    if os.path.normcase(getattr(h, "baseFilename", "")) == os.path.normcase(log_path):
                        h.setLevel(lv)
                        return log_path
                    pkg_logger.removeHandler(h)
                    h.close()
            handler = RotatingFileHandler(log_path, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
            handler.setLevel(lv)
            handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
            handler._solidifyx_user_log = True  # type: ignore[attr-defined]
            pkg_logger.addHandler(handler)
            return log_path
        except Exception as exc:
            _logger.warning("挂载用户日志目录失败，已跳过文件日志: %s", exc)
            return None
