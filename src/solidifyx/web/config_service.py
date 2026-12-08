"""SolidifyX v2.0 Web 端 CSV 双向配置解析、序列化、CLI 预检与 DoE 正交阵列服务。"""

from __future__ import annotations

import os
from dataclasses import asdict, fields
from typing import Any, Dict, List, Sequence, Tuple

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
from .serializers import preview_csv_layout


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
    if field_name in ("layer_thickness_um", "wait_before_layer_s", "wait_after_layer_s", "spot_dwell_time_s"):
        return _parse_float_seq(val, list(default_val))
    if field_name == "support_entity_ids":
        return _parse_int_seq(val, list(default_val))
    if isinstance(default_val, bool):
        return bool(val)
    if isinstance(default_val, int):
        return int(float(val))
    if isinstance(default_val, float):
        return float(val)
    return str(val)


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
) -> Dict[str, Any]:
    """校验、回写标准多列 `.csv` 配置文件，并同步返回最新基板排布与碰撞预览。"""
    if not csv_path.strip():
        raise ValueError("保存 CSV 路径不能为空。")
    if not parts_data:
        raise ValueError("至少需要配置 1 个成形零件。")

    gcfg = dict_to_global_config(global_data)
    validate_global_config(gcfg)
    parts: List[PartConfig] = []
    for idx, pd in enumerate(parts_data, start=1):
        part = dict_to_part_config(pd, part_id=idx)
        validate_part_config(part, time_decimal_places=gcfg.time_decimal_places)
        parts.append(part)

    saved_path = serialize_project_csv(gcfg, parts, csv_path)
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
