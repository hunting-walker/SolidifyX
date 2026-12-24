"""SolidifyX v2.0 Web 端 CSV 双向配置解析、序列化、CLI 预检与 DoE 正交阵列服务。"""

from __future__ import annotations

import copy
import math
import os
from dataclasses import asdict, fields
from typing import Any, Dict, List, Literal, Optional, Sequence, Tuple

from ..geometry.cli_loader import inspect_cli_summary
from ..config.csv_parser import parse_csv_config
from ..config.csv_presets import DEFAULT_PRESET_KEY, apply_preset_to_part
from ..config.csv_schema import CSV_KEY_TO_FIELD
from ..config.csv_serializer import (
    clone_part_as_doe_grid,
    serialize_project_csv,
    validate_global_config,
    validate_part_config,
)
from ..utils.io_utils import validate_local_path_safe
from ..geometry.layout import preview_layout_from_configs
from ..models import LINE_MELT_STRATEGIES, GlobalConfig, PartConfig
from ..utils.path_utils import (
    compute_combined_cli_footprint,
    find_suggested_support,
    normalize_path_for_csv,
    resolve_path_against_csv,
)
from ..user.user_store import apply_any_preset_to_part, load_user_preferences
from ..version_info import get_resource_root
from .serializers import preview_csv_layout


def _parse_float_seq(raw: Any, default: List[float]) -> List[float]:
    """将逗号字符串、数字或列表解析为有限浮点数序列（显式拒绝 `bool` 与 NaN/Inf）。"""
    if isinstance(raw, (list, tuple)):
        vals: List[float] = []
        for x in raw:
            if isinstance(x, bool):
                raise ValueError(f"数值序列不接受布尔值: {x!r}")
            if str(x).strip() == "":
                continue
            fv = float(x)
            if not math.isfinite(fv):
                raise ValueError(f"数值序列包含非有限值: {x!r}")
            vals.append(fv)
        return vals or list(default)
    if isinstance(raw, str):
        vals = [float(tok.strip()) for tok in raw.split(",") if tok.strip()]
        if any(not math.isfinite(fv) for fv in vals):
            raise ValueError(f"数值序列包含非有限值: {raw!r}")
        return vals or list(default)
    if not isinstance(raw, bool) and isinstance(raw, (int, float)):
        fv = float(raw)
        if not math.isfinite(fv):
            raise ValueError(f"数值序列包含非有限值: {raw!r}")
        return [fv]
    if isinstance(raw, bool):
        raise ValueError(f"数值序列不接受布尔值: {raw!r}")
    return list(default)


def _parse_int_seq(raw: Any, default: List[int]) -> List[int]:
    """将逗号/分号分隔字符串或列表解析为严格整数序列（拒绝 `bool` 与小数）。"""
    if isinstance(raw, (list, tuple)):
        out: List[int] = []
        for x in raw:
            if isinstance(x, bool):
                raise ValueError(f"整数序列不接受布尔值: {x!r}")
            if str(x).strip() == "":
                continue
            fv = float(x)
            if not math.isfinite(fv) or not fv.is_integer():
                raise ValueError(f"整数序列包含非整数: {x!r}")
            out.append(int(fv))
        return out
    if isinstance(raw, str):
        out = []
        for tok in raw.replace(";", ",").split(","):
            s = tok.strip()
            if not s:
                continue
            fv = float(s)
            if not math.isfinite(fv) or not fv.is_integer():
                raise ValueError(f"整数序列包含非整数: {tok!r}")
            out.append(int(fv))
        return out
    return list(default)


def _coerce_value(val: Any, default_val: Any, field_name: str) -> Any:
    """将前端 JSON 表单值按模型字段默认类型安全转换（支持序列字符串与布尔文本）。"""
    if val is None:
        return default_val
    if field_name in ("layer_thickness_um", "wait_before_layer_s", "wait_after_layer_s", "spot_dwell_time_s"):
        return _parse_float_seq(val, list(default_val))
    if field_name == "support_entity_ids":
        return _parse_int_seq(val, list(default_val))
    if isinstance(default_val, bool):
        if isinstance(val, bool):
            return val
        if isinstance(val, str):
            norm = val.strip().lower()
            if norm in ("true", "1", "yes"):
                return True
            if norm in ("false", "0", "no", ""):
                return False
            raise ValueError(f"字段 '{field_name}' 布尔字符串 '{val}' 无效。")
        return bool(val)
    if isinstance(default_val, int):
        # Python 中 isinstance(True, int) 为 True，须提前拒绝布尔值混入数值字段
        if isinstance(val, bool):
            raise ValueError(f"字段 '{field_name}' 不接受布尔值。")
        fval = float(val)
        if not (abs(fval) < 1e18 and fval.is_integer()):
            raise ValueError(f"字段 '{field_name}' 必须为有限整数，当前为 {val!r}。")
        return int(fval)
    if isinstance(default_val, float):
        if isinstance(val, bool):
            raise ValueError(f"字段 '{field_name}' 不接受布尔值。")
        fv = float(val)
        if not math.isfinite(fv):
            raise ValueError(f"字段 '{field_name}' 必须为有限数值，当前为 {val!r}。")
        return fv
    return str(val)


_EXTRA_ERROR_KEY_TO_FIELD: Dict[str, str] = {
    "Power_": "power_hatch_w",
    "Wait_time_": "wait_before_melt_s",
}


def _infer_error_field(msg: str, scope: str) -> str:
    """从校验错误消息中推断关联的表单字段名，用于前端点击告警自动定位输入框。"""
    # 按键名长度降序匹配，防止短键名（如 Power_）误抢长键名的命中
    for key in sorted(CSV_KEY_TO_FIELD.keys(), key=len, reverse=True):
        if key in msg:
            return CSV_KEY_TO_FIELD[key]
    for key, fld in _EXTRA_ERROR_KEY_TO_FIELD.items():
        if key in msg:
            return fld
    if scope == "part":
        if "起止层" in msg:
            return "layer_start"
        if "轮廓内缩" in msg:
            return "contour_offset_mm"
        if "Down/Up-skin" in msg or "Thin-wall" in msg:
            return "downskin_power_w"
    return "base_plate_x_mm" if scope == "global" else "melt_strategy"


def dict_to_global_config(data: Dict[str, Any]) -> GlobalConfig:
    """将前端表单字典安全转换为 `GlobalConfig`。"""
    base = GlobalConfig()
    kwargs: Dict[str, Any] = {}
    for f in fields(GlobalConfig):
        default_val = getattr(base, f.name)
        kwargs[f.name] = _coerce_value(data[f.name], default_val, f.name) if f.name in data else default_val
    return GlobalConfig(**kwargs)


def dict_to_part_config(data: Dict[str, Any], part_id: int) -> PartConfig:
    """将前端零件表单字典安全转换为 `PartConfig`。"""
    base = PartConfig(part_id=part_id)
    kwargs: Dict[str, Any] = {"part_id": int(part_id)}
    for f in fields(PartConfig):
        if f.name == "part_id":
            continue
        default_val = getattr(base, f.name)
        kwargs[f.name] = _coerce_value(data[f.name], default_val, f.name) if f.name in data else default_val
    return PartConfig(**kwargs)


def get_default_config_payload() -> Dict[str, Any]:
    """构建可直接保存/预览的默认起步工艺配置（默认采用 `DEFAULT_PRESET_KEY` 与内置示例件）。"""
    gcfg = GlobalConfig(base_plate_x_mm=100.0, base_plate_y_mm=100.0)
    sample_cli = os.path.join(get_resource_root(), "templates", "samples", "complex_nested_part.cli")
    p1 = PartConfig(
        part_id=1,
        geometry_source="cli" if os.path.isfile(sample_cli) else "rect",
        cli_file_path=os.path.abspath(sample_cli) if os.path.isfile(sample_cli) else "",
        coordinate_mode="keep_magics" if os.path.isfile(sample_cli) else "override",
        sample_size_x_mm=6.0,
        sample_size_y_mm=6.0,
        layer_start=1,
        layer_end=5,
        export_editable_vectors="all",
    )
    apply_preset_to_part(p1, DEFAULT_PRESET_KEY)
    p1.export_editable_vectors = "all"
    default_out = load_user_preferences().get("default_output_dir") or "output"
    return {
        "csv_path": os.path.abspath(os.path.join(default_out, "custom_project_config.csv")),
        "global_config": asdict(gcfg),
        "parts": [asdict(p1)],
    }


def load_csv_config_payload(csv_path: str) -> Dict[str, Any]:
    """读取已有 `.csv` 配置表并返回结构化全局与多零件 JSON 数据。"""
    safe_csv = validate_local_path_safe(csv_path, required_exts=(".csv",))
    if not os.path.isfile(safe_csv):
        raise FileNotFoundError(f"未找到配置文件: {csv_path}")
    gcfg, parts = parse_csv_config(safe_csv)
    return {
        "csv_path": os.path.abspath(safe_csv),
        "global_config": asdict(gcfg),
        "parts": [asdict(p) for p in parts],
    }


def save_csv_config_payload(
    csv_path: str,
    global_data: Dict[str, Any],
    parts_data: Sequence[Dict[str, Any]],
    path_mode: Literal["relative", "absolute"] = "relative",
) -> Dict[str, Any]:
    """校验、回写标准多列 `.csv` 配置文件（可选相对路径规范化），并返回最新排布预览。"""
    safe_csv = validate_local_path_safe(csv_path, required_exts=(".csv",))
    if not parts_data:
        raise ValueError("至少需要配置 1 个成形零件。")

    abs_csv = os.path.abspath(safe_csv)
    gcfg = dict_to_global_config(global_data)
    validate_global_config(gcfg)
    # 双份配置：parts 使用绝对路径供内存排布预览，disk_parts 按 path_mode 规范化后写入 CSV
    parts: List[PartConfig] = []
    disk_parts: List[PartConfig] = []
    for idx, pd in enumerate(parts_data, start=1):
        part = dict_to_part_config(pd, part_id=idx)
        part.cli_file_path = validate_local_path_safe(resolve_path_against_csv(part.cli_file_path, abs_csv), required_exts=(".cli",), allow_empty=True)
        part.support_cli_file_path = validate_local_path_safe(resolve_path_against_csv(part.support_cli_file_path, abs_csv), required_exts=(".cli",), allow_empty=True)
        part.override_rules_path = validate_local_path_safe(resolve_path_against_csv(part.override_rules_path, abs_csv), required_exts=(".json",), allow_empty=True)
        validate_part_config(part, time_decimal_places=gcfg.time_decimal_places)
        parts.append(part)

        disk_p = copy.deepcopy(part)
        disk_p.cli_file_path = normalize_path_for_csv(part.cli_file_path, abs_csv, path_mode=path_mode)
        disk_p.support_cli_file_path = normalize_path_for_csv(part.support_cli_file_path, abs_csv, path_mode=path_mode)
        disk_p.override_rules_path = normalize_path_for_csv(part.override_rules_path, abs_csv, path_mode=path_mode)
        disk_parts.append(disk_p)

    saved_path = serialize_project_csv(gcfg, disk_parts, abs_csv)
    layout_preview = None
    layout_error = ""
    try:
        layout_preview = preview_csv_layout(saved_path)
    except Exception as exc:
        layout_error = str(exc)

    return {
        "csv_path": saved_path,
        "global_config": asdict(gcfg),
        "parts": [asdict(p) for p in parts],
        "layout_preview": layout_preview,
        "layout_error": layout_error,
    }


def preview_config_layout_payload(
    global_data: Dict[str, Any],
    parts_data: Sequence[Dict[str, Any]],
    csv_path: str = "",
    skip_layout: bool = False,
) -> Dict[str, Any]:
    """不落盘纯内存执行配置校验与可选基板排布预览，校验失败时返回结构化 `errors`。"""
    errors: List[Dict[str, Any]] = []
    gcfg: Optional[GlobalConfig] = None
    try:
        gcfg = dict_to_global_config(global_data)
        validate_global_config(gcfg)
    except Exception as exc:
        msg = str(exc)
        errors.append({
            "scope": "global",
            "part_id": None,
            "field": _infer_error_field(msg, "global"),
            "message": msg,
        })

    if not parts_data:
        errors.append({
            "scope": "part",
            "part_id": 1,
            "field": "part_id",
            "message": "至少需要配置 1 个成形零件。",
        })

    td = gcfg.time_decimal_places if gcfg is not None else 6
    valid_parts: List[PartConfig] = []
    for idx, pd in enumerate(parts_data, start=1):
        try:
            part = dict_to_part_config(pd, part_id=idx)
            if csv_path.strip():
                safe_csv = validate_local_path_safe(csv_path, required_exts=(".csv",), allow_empty=True)
                part.cli_file_path = validate_local_path_safe(resolve_path_against_csv(part.cli_file_path, safe_csv), required_exts=(".cli",), allow_empty=True)
                part.support_cli_file_path = validate_local_path_safe(resolve_path_against_csv(part.support_cli_file_path, safe_csv), required_exts=(".cli",), allow_empty=True)
                part.override_rules_path = validate_local_path_safe(resolve_path_against_csv(part.override_rules_path, safe_csv), required_exts=(".json",), allow_empty=True)
            else:
                part.cli_file_path = validate_local_path_safe(part.cli_file_path, required_exts=(".cli",), allow_empty=True)
                part.support_cli_file_path = validate_local_path_safe(part.support_cli_file_path, required_exts=(".cli",), allow_empty=True)
                part.override_rules_path = validate_local_path_safe(part.override_rules_path, required_exts=(".json",), allow_empty=True)
            validate_part_config(part, time_decimal_places=td)
            valid_parts.append(part)
        except Exception as exc:
            msg = str(exc)
            errors.append({
                "scope": "part",
                "part_id": idx,
                "field": _infer_error_field(msg, "part"),
                "message": msg,
            })

    if errors or gcfg is None:
        return {
            "valid": False,
            "errors": errors,
            "layout_preview": None,
            "layout_error": "",
            "layout_skipped": skip_layout,
        }

    if skip_layout:
        return {
            "valid": True,
            "errors": [],
            "layout_preview": None,
            "layout_error": "",
            "layout_skipped": True,
        }

    try:
        layout_preview = preview_layout_from_configs(gcfg, valid_parts, csv_path=csv_path)
        return {
            "valid": True,
            "errors": [],
            "layout_preview": layout_preview,
            "layout_error": "",
            "layout_skipped": False,
        }
    except Exception as exc:
        return {
            "valid": True,
            "errors": [],
            "layout_preview": None,
            "layout_error": str(exc),
            "layout_skipped": False,
        }


def apply_preset_payload(
    part_data: Dict[str, Any],
    preset_key: str,
    time_decimal_places: Optional[int] = None,
) -> Dict[str, Any]:
    """为单个零件表单应用内置或自定义工艺预设并返回更新后的字段对象。"""
    pid = max(1, int(float(part_data.get("part_id", 1))))
    part = dict_to_part_config(part_data, part_id=pid)
    apply_any_preset_to_part(part, preset_key, time_decimal_places=time_decimal_places)
    return {"part": asdict(part)}


def inspect_cli_payload(cli_path: str, csv_path: str = "") -> Dict[str, Any]:
    """预检 Magics `.cli` 摘要（支持相对 CSV 路径解析）并自动识别配套支撑 `*_support.cli`。"""
    raw_cli = (cli_path or "").strip()
    if raw_cli.startswith(("\\\\", "//")):
        raise ValueError(f"禁止访问网络 UNC 路径: {cli_path}")
    safe_csv = validate_local_path_safe(csv_path, allow_empty=True)
    resolved = validate_local_path_safe(
        resolve_path_against_csv(raw_cli, safe_csv),
        required_exts=(".cli",),
    )
    if not resolved or not os.path.isfile(resolved):
        raise FileNotFoundError(f"未找到 CLI 文件: {cli_path}")
    summary = inspect_cli_summary(resolved)
    abs_cli = os.path.abspath(summary.file_path)
    return {
        **asdict(summary),
        "is_floating_z": summary.is_floating_z,
        "suggested_support_cli": find_suggested_support(abs_cli),
    }


def generate_doe_grid_payload(
    part_data: Dict[str, Any],
    rows: int,
    cols: int,
    gap_x_mm: float,
    gap_y_mm: float,
    delta_power_row_w: float,
    delta_speed_col: Optional[float] = None,
    start_part_id: int = 1,
    csv_path: str = "",
) -> Dict[str, Any]:
    """基于源零件生成居中无干涉的 `rows × cols` 正交工艺试验矩阵（含支撑外扩包围盒）。"""
    pid0 = max(1, int(start_part_id))
    src = dict_to_part_config(part_data, part_id=pid0)
    eff_cli = validate_local_path_safe(resolve_path_against_csv(src.cli_file_path, csv_path), required_exts=(".cli",), allow_empty=True)
    eff_sup = validate_local_path_safe(resolve_path_against_csv(src.support_cli_file_path, csv_path), required_exts=(".cli",), allow_empty=True)
    fp_xy: Tuple[float, float]
    if src.geometry_source == "cli" and eff_cli and os.path.isfile(eff_cli):
        fp_xy = compute_combined_cli_footprint(eff_cli, eff_sup)
    else:
        fp_xy = (max(src.sample_size_x_mm, 0.5), max(src.sample_size_y_mm, 0.5))

    default_col_step = 100.0 if src.melt_strategy in LINE_MELT_STRATEGIES else 0.0005
    eff_col_step = default_col_step if delta_speed_col is None else float(delta_speed_col)

    cloned = clone_part_as_doe_grid(
        source_part=src,
        rows=rows,
        cols=cols,
        gap_x_mm=gap_x_mm,
        gap_y_mm=gap_y_mm,
        delta_power_row_w=delta_power_row_w,
        delta_speed_col=eff_col_step,
        start_part_id=pid0,
        footprint_size_xy_mm=fp_xy,
    )
    return {"parts": [asdict(p) for p in cloned]}
