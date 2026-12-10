"""SolidifyX v2.0 Web 端 CSV 双向配置解析、序列化、CLI 预检与 DoE 正交阵列服务。"""

from __future__ import annotations

import copy
import os
from dataclasses import asdict, fields
from typing import Any, Dict, List, Literal, Optional, Sequence, Tuple

from ..cli_loader import inspect_cli_summary
from ..csv_parser import parse_csv_config
from ..csv_presets import PROCESS_PRESETS, apply_preset_to_part
from ..csv_serializer import (
    clone_part_as_doe_grid,
    serialize_project_csv,
    validate_global_config,
    validate_part_config,
)
from ..models import GlobalConfig, PartConfig
from ..version_info import get_resource_root
from .serializers import preview_csv_layout, preview_layout_from_configs


def _parse_float_seq(raw: Any, default: List[float]) -> List[float]:
    if isinstance(raw, (list, tuple)):
        vals = [float(x) for x in raw if str(x).strip() != ""]
        return vals or list(default)
    if isinstance(raw, str):
        vals = [float(tok.strip()) for tok in raw.split(",") if tok.strip()]
        return vals or list(default)
    if isinstance(raw, (int, float)):
        return [float(raw)]
    return list(default)


def _parse_int_seq(raw: Any, default: List[int]) -> List[int]:
    if isinstance(raw, (list, tuple)):
        return [int(float(x)) for x in raw if str(x).strip() != ""]
    if isinstance(raw, str):
        return [int(float(tok.strip())) for tok in raw.replace(";", ",").split(",") if tok.strip()]
    return list(default)


def _coerce_value(val: Any, default_val: Any, field_name: str) -> Any:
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
        return int(float(val))
    if isinstance(default_val, float):
        return float(val)
    return str(val)


def resolve_path_against_csv(raw_path: str, csv_path: str = "") -> str:
    """将可能相对 CSV 所在目录的路径解析为标准化绝对路径；空串保持为空。"""
    cleaned = raw_path.replace('"', "").strip()
    if not cleaned:
        return ""
    if os.path.isabs(cleaned):
        return os.path.normpath(cleaned)
    if csv_path.strip():
        csv_dir = os.path.dirname(os.path.abspath(csv_path))
        cand = os.path.normpath(os.path.join(csv_dir, cleaned))
        if os.path.exists(cand) or not os.path.exists(cleaned):
            return cand
    return os.path.abspath(cleaned)


def normalize_path_for_csv(
    raw_path: str,
    csv_path: str,
    path_mode: Literal["relative", "absolute"] = "relative",
) -> str:
    """按 `path_mode` 规范化路径：同盘符且向上回溯 `<= 3` 层时写入 `/` 分隔相对路径。"""
    abs_src = resolve_path_against_csv(raw_path, csv_path)
    if not abs_src:
        return ""
    if path_mode == "absolute":
        return abs_src
    csv_dir = os.path.dirname(os.path.abspath(csv_path))
    if os.path.splitdrive(abs_src)[0].lower() != os.path.splitdrive(csv_dir)[0].lower():
        return abs_src
    rel = os.path.relpath(abs_src, csv_dir).replace("\\", "/")
    up_levels = sum(1 for seg in rel.split("/") if seg == "..")
    return rel if up_levels <= 3 else abs_src


_GLOBAL_KEY_TO_FIELD: Dict[str, str] = {
    "Base_plate_size_x": "base_plate_x_mm",
    "Base_plate_size_y": "base_plate_y_mm",
    "Layer_thickness": "layer_thickness_um",
    "Wait_time_before_layer": "wait_before_layer_s",
    "Wait_time_after_layer": "wait_after_layer_s",
    "Time_decimal_places": "time_decimal_places",
    "Empty_layer_policy": "empty_layer_policy",
    "Visualize_max_dpi": "visualize_max_dpi",
}
_PART_KEY_TO_FIELD: Dict[str, str] = {
    "Parts_No": "part_id",
    "Melt_strategy": "melt_strategy",
    "Power_hatch": "power_hatch_w",
    "Power_contour": "power_contour_w",
    "Power_support": "power_support_w",
    "Power_": "power_hatch_w",
    "Wait_time_before_melt": "wait_before_melt_s",
    "Wait_time_after_melt": "wait_after_melt_s",
    "Wait_time_after_round": "wait_after_round_s",
    "Wait_time_": "wait_before_melt_s",
    "Min_spot_dwell": "min_spot_dwell_s",
    "Short_vec_min_len": "short_vec_min_len_mm",
    "Short_vec_crit_len": "short_vec_crit_len_mm",
    "Short_vec_min_power_ratio": "short_vec_min_power_ratio",
    "Jump_speed_estimate": "jump_speed_estimate_mm_s",
    "Downskin_strategy": "downskin_strategy",
    "Upskin_strategy": "upskin_strategy",
    "Core_combine_layers": "core_combine_layers",
    "Support_entity_ids": "support_entity_ids",
    "Cli_file_path": "cli_file_path",
    "Beam_compensation": "beam_compensation_mm",
    "Contour_spacing": "contour_spacing_mm",
    "Contour_loops": "contour_loops",
    "Contour_offset": "contour_offset_mm",
    "Sample_size_x": "sample_size_x_mm",
    "Sample_size_y": "sample_size_y_mm",
    "Part_layer_start": "layer_start",
    "Part_layer_end": "layer_end",
    "Pure_scan_mode": "pure_scan_mode",
    "Line_offset_hatch": "line_offset_hatch_mm",
    "Line_order_hatch": "line_order_hatch",
    "Scan_speed_hatch": "scan_speed_hatch_mm_s",
    "Spot_offset_x": "spot_offset_x_mm",
    "Spot_offset_y": "spot_offset_y_mm",
    "Spot_order_x": "spot_order_x",
    "Spot_order_y": "spot_order_y",
    "Spot_dwell_time": "spot_dwell_time_s",
    "Scan_speed_contour": "scan_speed_contour_mm_s",
    "Scan_speed_support": "scan_speed_support_mm_s",
}


def _infer_error_field(msg: str, scope: str) -> str:
    """从校验错误消息中推断关联的表单字段名。"""
    key_map = _GLOBAL_KEY_TO_FIELD if scope == "global" else _PART_KEY_TO_FIELD
    for key, fld in key_map.items():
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
    """构建可直接保存/预览的空白起步工艺配置（带 1 个 Scheme B 默认 CLI 零件）。"""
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
    apply_preset_to_part(p1, "scheme_b")
    p1.export_editable_vectors = "all"
    return {
        "csv_path": os.path.abspath(os.path.join("output", "custom_project_config.csv")),
        "global_config": asdict(gcfg),
        "parts": [asdict(p1)],
    }


def load_csv_config_payload(csv_path: str) -> Dict[str, Any]:
    """读取已有 `.csv` 配置表并返回结构化全局与多零件 JSON 数据。"""
    if not os.path.isfile(csv_path):
        raise FileNotFoundError(f"未找到配置文件: {csv_path}")
    gcfg, parts = parse_csv_config(csv_path)
    return {
        "csv_path": os.path.abspath(csv_path),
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
    if not csv_path.strip():
        raise ValueError("保存 CSV 路径不能为空。")
    if not parts_data:
        raise ValueError("至少需要配置 1 个成形零件。")

    abs_csv = os.path.abspath(csv_path)
    gcfg = dict_to_global_config(global_data)
    validate_global_config(gcfg)
    parts: List[PartConfig] = []
    disk_parts: List[PartConfig] = []
    for idx, pd in enumerate(parts_data, start=1):
        part = dict_to_part_config(pd, part_id=idx)
        part.cli_file_path = resolve_path_against_csv(part.cli_file_path, abs_csv)
        part.support_cli_file_path = resolve_path_against_csv(part.support_cli_file_path, abs_csv)
        part.override_rules_path = resolve_path_against_csv(part.override_rules_path, abs_csv)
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
) -> Dict[str, Any]:
    """不落盘纯内存执行配置校验与基板排布预览，校验失败时返回结构化 `errors`。"""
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
                part.cli_file_path = resolve_path_against_csv(part.cli_file_path, csv_path)
                part.support_cli_file_path = resolve_path_against_csv(part.support_cli_file_path, csv_path)
                part.override_rules_path = resolve_path_against_csv(part.override_rules_path, csv_path)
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
        }

    try:
        layout_preview = preview_layout_from_configs(gcfg, valid_parts, csv_path=csv_path)
        return {
            "valid": True,
            "errors": [],
            "layout_preview": layout_preview,
            "layout_error": "",
        }
    except Exception as exc:
        return {
            "valid": True,
            "errors": [],
            "layout_preview": None,
            "layout_error": str(exc),
        }


def apply_preset_payload(part_data: Dict[str, Any], preset_key: str) -> Dict[str, Any]:
    """为单个零件表单套用指定工艺预设并返回更新后的字段对象。"""
    if preset_key not in PROCESS_PRESETS:
        raise ValueError(f"未知预设 '{preset_key}'，可用 presets: {sorted(PROCESS_PRESETS.keys())}")
    pid = max(1, int(float(part_data.get("part_id", 1))))
    part = dict_to_part_config(part_data, part_id=pid)
    apply_preset_to_part(part, preset_key)
    return {"part": asdict(part)}


def inspect_cli_payload(cli_path: str) -> Dict[str, Any]:
    """预检 Magics `.cli` 摘要并自动识别同目录配套支撑 `*_support.cli`。"""
    if not os.path.isfile(cli_path):
        raise FileNotFoundError(f"未找到 CLI 文件: {cli_path}")
    summary = inspect_cli_summary(cli_path)
    abs_cli = os.path.abspath(summary.file_path)
    folder = os.path.dirname(abs_cli)
    stem = os.path.splitext(os.path.basename(abs_cli))[0]

    suggested_support = ""
    if not stem.lower().endswith("_support"):
        candidates = [os.path.join(folder, f"{stem}_support.cli")]
        if stem.lower().endswith("_part"):
            candidates.append(os.path.join(folder, f"{stem[:-5]}_support.cli"))
        if "_" in stem:
            candidates.append(os.path.join(folder, f"{stem.split('_')[0]}_support.cli"))
        for cand in candidates:
            if os.path.isfile(cand) and os.path.abspath(cand) != abs_cli:
                suggested_support = os.path.abspath(cand)
                break

    return {
        **asdict(summary),
        "is_floating_z": summary.is_floating_z,
        "suggested_support_cli": suggested_support,
    }


def generate_doe_grid_payload(
    part_data: Dict[str, Any],
    rows: int,
    cols: int,
    gap_x_mm: float,
    gap_y_mm: float,
    delta_power_row_w: float,
    delta_speed_col: float,
    start_part_id: int = 1,
) -> Dict[str, Any]:
    """基于源零件生成居中无干涉的 `rows × cols` 正交工艺试验矩阵。"""
    pid0 = max(1, int(start_part_id))
    src = dict_to_part_config(part_data, part_id=pid0)
    fp_xy: Tuple[float, float]
    if src.geometry_source == "cli" and src.cli_file_path and os.path.isfile(src.cli_file_path):
        s = inspect_cli_summary(src.cli_file_path)
        fp_xy = (max(s.size_x_mm, 0.5), max(s.size_y_mm, 0.5))
    else:
        fp_xy = (max(src.sample_size_x_mm, 0.5), max(src.sample_size_y_mm, 0.5))

    cloned = clone_part_as_doe_grid(
        source_part=src,
        rows=rows,
        cols=cols,
        gap_x_mm=gap_x_mm,
        gap_y_mm=gap_y_mm,
        delta_power_row_w=delta_power_row_w,
        delta_speed_col=delta_speed_col,
        start_part_id=pid0,
        footprint_size_xy_mm=fp_xy,
    )
    return {"parts": [asdict(p) for p in cloned]}
