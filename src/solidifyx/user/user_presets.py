"""SolidifyX v2.0 用户自定义工艺预设管理 (`~/.solidifyx/presets/*.json`)。

设计铁律：
    1. 编译内核（`pipeline`/`compiler`/`audit`/`planner`/`csv_*`/`project_init`）严禁导入本模块；
    2. 保存、加载与导入均执行严格字段类型转换与 `validate_part_config` 物理边界校验；
    3. 扫描目录时遇到损坏或非法预设文件仅记告警跳过，绝不阻塞列表读取。
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
from dataclasses import fields
from typing import Any, Dict, List, Optional, Tuple

from ..config.config_validation import validate_part_config
from ..config.csv_presets import (
    DEFAULT_PRESET_KEY,
    LEGACY_PRESET_ALIASES,
    PRESET_EXCLUDED_FIELDS,
    PROCESS_PRESETS,
    apply_preset_fields_to_part,
    apply_preset_to_part,
    get_preset_defaults,
    resolve_preset_key,
    summarize_part_preset_defaults,
)
from ..utils.io_utils import atomic_write_json
from ..models import PartConfig

USER_PRESET_PREFIX = "user:"
MAX_PRESET_JSON_BYTES = 65536
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
_RESERVED_STEMS = frozenset(
    {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}
)
_PART_FIELD_DEFAULTS: Dict[str, Any] = {
    f.name: getattr(PartConfig(part_id=1, geometry_source="cli"), f.name)
    for f in fields(PartConfig)
    if f.name not in PRESET_EXCLUDED_FIELDS
}
_logger = logging.getLogger(__name__)


def _reject_json_constant(token: str) -> Any:
    """拒绝 JSON 中的 `NaN`/`Infinity`/`-Infinity` 非标准常量。"""
    raise ValueError(f"预设 JSON 包含非法非有限常量: {token}")


def slugify_preset_name(label: str, explicit_slug: str = "") -> str:
    """将展示名或显式标识规范化为安全的自定义预设 slug，避开内置名与 Windows 保留名。"""
    if not isinstance(label, str) or not isinstance(explicit_slug, str):
        raise ValueError("预设名称与标识必须为字符串。")
    raw_explicit = explicit_slug.strip()
    if raw_explicit:
        s = raw_explicit[len(USER_PRESET_PREFIX):] if raw_explicit.lower().startswith(USER_PRESET_PREFIX) else raw_explicit
        s = s.strip().lower()
        if not _SLUG_RE.match(s):
            raise ValueError(f"预设标识 '{explicit_slug}' 非法，仅允许 1~48 位小写字母、数字、下划线或连字符，且须以字母/数字开头。")
    else:
        clean_label = label.strip()
        if not clean_label:
            raise ValueError("预设名称不能为空。")
        ascii_part = re.sub(r"[^a-z0-9]+", "_", clean_label.lower()).strip("_")
        has_non_ascii = any(ord(ch) > 127 for ch in clean_label)
        has_special = any(not ch.isalnum() and ch not in " -_" for ch in clean_label)
        if not ascii_part:
            s = f"preset_{hashlib.sha1(clean_label.encode('utf-8')).hexdigest()[:6]}"
        elif has_non_ascii or has_special or len(ascii_part) > 48:
            h = hashlib.sha1(clean_label.encode("utf-8")).hexdigest()[:6]
            s = f"{ascii_part[:41].rstrip('_')}_{h}"
        else:
            s = ascii_part
    if s.upper() in _RESERVED_STEMS:
        raise ValueError(f"预设标识 '{s}' 为系统保留名称。")
    if s in PROCESS_PRESETS or s in LEGACY_PRESET_ALIASES:
        raise ValueError(f"预设标识 '{s}' 与内置工艺预设冲突。")
    return s


def _coerce_preset_field(fname: str, val: Any, default_val: Any) -> Any:
    """按 `PartConfig` 默认类型严格转换预设字段，防止布尔值混入数值或非有限浮点落盘。"""
    if fname == "spot_dwell_time_s":
        if isinstance(val, (list, tuple)):
            vals = []
            for x in val:
                if x is None or isinstance(x, bool):
                    raise ValueError("spot_dwell_time_s 列表不允许包含布尔值或空值。")
                vals.append(float(x))
        elif isinstance(val, str):
            vals = [float(tok.strip()) for tok in val.split(",") if tok.strip()]
        elif not isinstance(val, bool) and isinstance(val, (int, float)):
            vals = [float(val)]
        else:
            raise ValueError("spot_dwell_time_s 必须为正数或列表。")
        if not vals or any(not math.isfinite(x) for x in vals):
            raise ValueError("spot_dwell_time_s 包含非法数值。")
        return vals
    if isinstance(default_val, int):
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val) or not float(val).is_integer():
            raise ValueError(f"预设字段 '{fname}' 必须为整数，当前为 {val!r}")
        return int(val)
    if isinstance(default_val, float):
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
            raise ValueError(f"预设字段 '{fname}' 必须为有限数值，当前为 {val!r}")
        return float(val)
    return str(val)


def _coerce_and_validate_preset_fields(raw_fields: Dict[str, Any]) -> Dict[str, Any]:
    """仅保留允许的工艺字段，并构造临时零件执行 `validate_part_config` 全量边界校验。"""
    if not isinstance(raw_fields, dict):
        raise ValueError("预设 fields 必须为 JSON 对象。")
    coerced: Dict[str, Any] = {}
    for fname, default_val in _PART_FIELD_DEFAULTS.items():
        if fname in raw_fields and raw_fields[fname] is not None:
            coerced[fname] = _coerce_preset_field(fname, raw_fields[fname], default_val)
    test_part = PartConfig(part_id=1, geometry_source="cli", cli_file_path="__preset_validation__.cli")
    apply_preset_fields_to_part(test_part, coerced)
    validate_part_config(test_part, time_decimal_places=6)
    return coerced


def _preset_path(slug: str) -> str:
    from .user_store import get_user_presets_dir

    return os.path.join(get_user_presets_dir(), f"{slug}.json")


def _extract_user_slug(key_or_slug: str) -> str:
    raw = (key_or_slug or "").strip()
    if raw in PROCESS_PRESETS or raw in LEGACY_PRESET_ALIASES:
        raise ValueError(f"内置预设 '{raw}' 不可修改或删除。")
    slug = raw[len(USER_PRESET_PREFIX):] if raw.lower().startswith(USER_PRESET_PREFIX) else raw
    slug = slug.strip().lower()
    if not _SLUG_RE.match(slug) or slug.upper() in _RESERVED_STEMS:
        raise ValueError(f"无效的自定义预设标识: '{key_or_slug}'")
    return slug


def _format_user_preset_entry(data: Dict[str, Any]) -> Dict[str, Any]:
    p = PartConfig(part_id=1, geometry_source="cli")
    apply_preset_fields_to_part(p, data["fields"])
    return {
        "key": data["key"],
        "slug": data["slug"],
        "label": data["label"],
        "description": data.get("description", ""),
        "base_preset": data.get("base_preset", ""),
        "updated_at": data.get("updated_at", ""),
        "builtin": False,
        "defaults": summarize_part_preset_defaults(p),
        "fields": dict(data["fields"]),
    }


def save_user_preset(
    label: str,
    part_data: Dict[str, Any],
    slug: str = "",
    description: str = "",
    base_preset: str = "",
    overwrite: bool = True,
) -> Dict[str, Any]:
    """校验并原子化保存自定义工艺预设至用户 presets 目录。"""
    from .user_store import _STORE_LOCK, _utc_now_iso

    if not isinstance(label, str) or not isinstance(slug, str) or not isinstance(description, str):
        raise ValueError("预设 label / slug / description 必须为字符串。")
    clean_label = label.strip()
    if not (1 <= len(clean_label) <= 80):
        raise ValueError("预设名称长度须在 1~80 个字符之间。")
    clean_desc = description.strip()
    if len(clean_desc) > 300:
        raise ValueError("预设备注长度不得超过 300 个字符。")
    eff_slug = slugify_preset_name(clean_label, explicit_slug=slug)
    validated_fields = _coerce_and_validate_preset_fields(part_data)
    payload = {
        "schema_version": "1",
        "key": f"{USER_PRESET_PREFIX}{eff_slug}",
        "slug": eff_slug,
        "label": clean_label,
        "description": clean_desc,
        "base_preset": (base_preset or "").strip(),
        "updated_at": _utc_now_iso(),
        "fields": validated_fields,
    }
    with _STORE_LOCK:
        target = _preset_path(eff_slug)
        if not overwrite and os.path.exists(target):
            raise FileExistsError(f"自定义预设 '{eff_slug}' 已存在。")
        atomic_write_json(target, payload)
    return _format_user_preset_entry(payload)


def load_user_preset(key_or_slug: str) -> Dict[str, Any]:
    """读取并复验单个自定义预设（执行 `commonpath` 越界与文件大小上限检查）。"""
    from .user_store import _STORE_LOCK, get_user_presets_dir

    slug = _extract_user_slug(key_or_slug)
    with _STORE_LOCK:
        pdir = os.path.realpath(get_user_presets_dir())
        path = _preset_path(slug)
        if not os.path.isfile(path):
            raise FileNotFoundError(f"未找到自定义预设: '{key_or_slug}'")
        real_path = os.path.realpath(path)
        if os.path.commonpath([pdir, real_path]) != pdir:
            raise ValueError(f"拒绝读取 presets 目录外的预设路径: '{key_or_slug}'")
        with open(real_path, "rb") as f:
            raw_bytes = f.read(MAX_PRESET_JSON_BYTES + 1)
        if len(raw_bytes) > MAX_PRESET_JSON_BYTES:
            raise ValueError(f"预设文件超过大小上限 ({MAX_PRESET_JSON_BYTES} bytes): {path}")
        raw = json.loads(raw_bytes.decode("utf-8"), parse_constant=_reject_json_constant)
    if not isinstance(raw, dict) or not isinstance(raw.get("fields"), dict):
        raise ValueError(f"自定义预设文件格式损坏: {path}")
    validated_fields = _coerce_and_validate_preset_fields(raw["fields"])
    return _format_user_preset_entry({
        "key": f"{USER_PRESET_PREFIX}{slug}",
        "slug": slug,
        "label": str(raw.get("label") or slug).strip()[:80],
        "description": str(raw.get("description") or "").strip()[:300],
        "base_preset": str(raw.get("base_preset") or "").strip(),
        "updated_at": str(raw.get("updated_at") or ""),
        "fields": validated_fields,
    })


def delete_user_preset(key_or_slug: str) -> str:
    """删除指定自定义工艺预设文件（内置预设不可删除）。"""
    from .user_store import _STORE_LOCK

    slug = _extract_user_slug(key_or_slug)
    with _STORE_LOCK:
        path = _preset_path(slug)
        if not os.path.isfile(path):
            raise FileNotFoundError(f"未找到自定义预设: '{key_or_slug}'")
        os.remove(path)
    return f"{USER_PRESET_PREFIX}{slug}"


def list_user_presets() -> List[Dict[str, Any]]:
    """扫描并返回全部有效自定义预设，损坏文件仅记录告警后跳过。"""
    from .user_store import _STORE_LOCK, get_user_presets_dir

    with _STORE_LOCK:
        try:
            pdir = get_user_presets_dir()
            if not os.path.isdir(pdir):
                return []
            names = sorted(n for n in os.listdir(pdir) if n.lower().endswith(".json"))
        except Exception as exc:
            _logger.warning("扫描用户预设目录失败: %s", exc)
            return []
        out: List[Dict[str, Any]] = []
        for name in names:
            slug = os.path.splitext(name)[0]
            try:
                out.append(load_user_preset(slug))
            except Exception as exc:
                _logger.warning("跳过损坏或非法的自定义预设 '%s': %s", name, exc)
        return out


def list_all_presets() -> List[Dict[str, Any]]:
    """合并返回内置预设（在前）与用户自定义预设（在后）的统一列表。"""
    items: List[Dict[str, Any]] = [
        {"key": k, "label": v, "builtin": True, "defaults": get_preset_defaults(k)}
        for k, v in PROCESS_PRESETS.items()
    ]
    items.extend(list_user_presets())
    return items


def apply_any_preset_to_part(part: PartConfig, preset_key: str, time_decimal_places: Optional[int] = None) -> PartConfig:
    """统一按 `user:` 前缀分发套用自定义预设或内置预设。"""
    raw = (preset_key or "").strip()
    if raw.lower().startswith(USER_PRESET_PREFIX):
        preset = load_user_preset(raw)
        return apply_preset_fields_to_part(part, preset["fields"], time_decimal_places=time_decimal_places)
    return apply_preset_to_part(part, raw, time_decimal_places=time_decimal_places)


def resolve_preset_for_init(preset_key: str) -> Tuple[str, Optional[Dict[str, Any]]]:
    """为工程初始化向导解析预设：自定义预设返回默认基准键及覆盖字段字典。"""
    raw = (preset_key or "").strip()
    if raw.lower().startswith(USER_PRESET_PREFIX):
        preset = load_user_preset(raw)
        return DEFAULT_PRESET_KEY, dict(preset["fields"])
    return resolve_preset_key(raw), None


def export_preset_bundle(preset_key: str) -> Dict[str, Any]:
    """将内置或自定义预设封装为可迁移分享的 `solidifyx_preset_bundle` 字典。"""
    raw = (preset_key or "").strip()
    if raw.lower().startswith(USER_PRESET_PREFIX):
        pr = load_user_preset(raw)
        return {
            "solidifyx_preset_bundle": "1",
            "preset": {k: pr[k] for k in ("slug", "label", "description", "base_preset", "fields")},
        }
    ckey = resolve_preset_key(raw)
    p = apply_preset_to_part(PartConfig(part_id=1, geometry_source="cli"), ckey)
    p_fields = {fname: getattr(p, fname) for fname in _PART_FIELD_DEFAULTS}
    return {
        "solidifyx_preset_bundle": "1",
        "preset": {
            "slug": f"{ckey}_custom",
            "label": f"{PROCESS_PRESETS[ckey]} (副本)",
            "description": f"由内置预设 {ckey} 导出",
            "base_preset": ckey,
            "fields": p_fields,
        },
    }


def import_preset_bundle(bundle: Dict[str, Any], overwrite: bool = False) -> Dict[str, Any]:
    """校验体积与结构后导入外部预设包，复用 `save_user_preset` 完成严格落地。"""
    if not isinstance(bundle, dict):
        raise ValueError("导入预设文件必须为 JSON 对象。")
    if len(json.dumps(bundle, ensure_ascii=False).encode("utf-8")) > MAX_PRESET_JSON_BYTES:
        raise ValueError(f"导入预设数据超过大小上限 ({MAX_PRESET_JSON_BYTES} bytes)。")
    inner = bundle["preset"] if isinstance(bundle.get("preset"), dict) else bundle
    raw_fields = inner.get("fields")
    if not isinstance(raw_fields, dict):
        raise ValueError("导入预设缺少有效的 'fields' 对象。")
    return save_user_preset(
        label=str(inner.get("label") or inner.get("slug") or "导入预设"),
        part_data=raw_fields,
        slug=str(inner.get("slug") or ""),
        description=str(inner.get("description") or ""),
        base_preset=str(inner.get("base_preset") or ""),
        overwrite=overwrite,
    )
