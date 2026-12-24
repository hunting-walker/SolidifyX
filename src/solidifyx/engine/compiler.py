"""湖大 PBF-LB 机器文件协议编译器（流式写盘）与上机前自动协议审计器（`audit`）入口。"""

from __future__ import annotations

import os
from typing import List, Sequence, Tuple

from .audit import (
    _LAYER_FILE_RE,
    _has_at_most_decimals,
    _parse_kv_blocks,
    _write_audit_reports,
    audit_project_directory,
    audit_single_layer_file,
)
from ..utils.io_utils import atomic_write_json, atomic_write_text, ceil_to_decimals
from ..geometry.layout import PartPlacement
from .manifest import write_project_manifest
from ..models import (
    GlobalConfig,
    LAYER_SETTING_WAIT_AFTER_KEY,
    PartConfig,
    ScanVector,
    quantize_coord_mm,
)


def _expand_to_length(values: Sequence[float], length: int) -> List[float]:
    """将标量或等长列表展开至 `total_layer_number` 长度。"""
    vals = [float(v) for v in values]
    if not vals:
        raise ValueError("层序参数列表不能为空。")
    target = max(int(length), 1)
    if len(vals) == 1:
        return vals * target
    if len(vals) < target:
        return vals + [vals[-1]] * (target - len(vals))
    return vals[:target]


def _format_int_csv(values: Sequence[float], length: int) -> str:
    """格式化整型逗号分隔序列（用于 `layer_thickness (um)` 等字段）。"""
    return ", ".join(str(int(round(v))) for v in _expand_to_length(values, length))


def _format_wait_csv(values: Sequence[float], length: int, decimals: int = 6) -> str:
    """格式化层间等待时间逗号分隔序列（定点十进制，严禁科学计数法）。"""
    dec = max(0, int(decimals))
    out: List[str] = []
    for v in _expand_to_length(values, length):
        if abs(v) < 10.0 ** (-(dec + 1)):
            out.append("0")
        elif abs(v - round(v)) < 1e-9:
            out.append(str(int(round(v))))
        else:
            s = f"{v:.{dec}f}".rstrip("0").rstrip(".")
            out.append("0" if s in ("", "-0") else s)
    return ", ".join(out)


def write_global_and_position_files(
    project_dir: str,
    global_cfg: GlobalConfig,
    part_configs: Sequence[PartConfig],
    placements: Sequence[PartPlacement],
    effective_thickness_um: Sequence[float],
) -> Tuple[str, str]:
    """写出 `layer_setting.txt`、`laser_1_position.txt` 及可视化侧边 JSON。

    返回：
        `(project_dir, laser1_dir)`。
    """
    if not placements:
        raise ValueError("placements 不能为空，无法写出全局与位置设置文件。")

    laser1_dir = os.path.join(project_dir, "laser1")
    vis_dir = os.path.join(laser1_dir, "VisualOutput")
    os.makedirs(laser1_dir, exist_ok=True)
    os.makedirs(vis_dir, exist_ok=True)

    expected_ids = list(range(1, len(placements) + 1))
    actual_ids = [p.part_id for p in placements]
    if actual_ids != expected_ids:
        raise ValueError(
            f"placements part_id 序列 {actual_ids} 不符合协议要求：必须从 1 起连续递增 {expected_ids}。"
        )

    total_layers = max((p.layer_end for p in placements), default=0)

    td = int(global_cfg.time_decimal_places)
    ls_entries = [
        ("switch_laser1 (0->off, 1->on)", "1"),
        ("switch_laser2 (0->off, 1->on)", "0"),
        ("total_layer_number", str(total_layers)),
        ("layer_thickness (um)", _format_int_csv(effective_thickness_um, total_layers)),
        (
            "wait_time_before_melt_laser1 (second)",
            _format_wait_csv(global_cfg.wait_before_layer_s, total_layers, td),
        ),
        ("wait_time_before_melt_laser2 (second)", "0"),
        (
            LAYER_SETTING_WAIT_AFTER_KEY,
            _format_wait_csv(global_cfg.wait_after_layer_s, total_layers, td),
        ),
    ]
    atomic_write_text(
        os.path.join(project_dir, "layer_setting.txt"),
        "\n\n".join(f"{k}\n{v}" for k, v in ls_entries),
    )

    pos_entries = [
        ("part_number", str(len(placements))),
        (
            "part_position_x (mm)",
            ", ".join(f"{quantize_coord_mm(p.global_cx_mm):.3f}" for p in placements),
        ),
        (
            "part_position_y (mm)",
            ", ".join(f"{quantize_coord_mm(p.global_cy_mm):.3f}" for p in placements),
        ),
        ("layer_number_start", ", ".join(str(p.layer_start) for p in placements)),
        ("layer_number_end", ", ".join(str(p.layer_end) for p in placements)),
    ]
    atomic_write_text(
        os.path.join(laser1_dir, "laser_1_position.txt"),
        "\n\n".join(f"{k}\n{v}" for k, v in pos_entries),
    )

    sidecar = {
        "base_plate_x_mm": global_cfg.base_plate_x_mm,
        "base_plate_y_mm": global_cfg.base_plate_y_mm,
        "time_decimal_places": global_cfg.time_decimal_places,
        "empty_layer_policy": global_cfg.empty_layer_policy,
        "visualize_max_dpi": global_cfg.visualize_max_dpi,
        "parts": {
            str(pl.part_id): {
                "part_id": pl.part_id,
                "cx_mm": round(quantize_coord_mm(pl.global_cx_mm), 3),
                "cy_mm": round(quantize_coord_mm(pl.global_cy_mm), 3),
                "layer_start": pl.layer_start,
                "layer_end": pl.layer_end,
                "geometry_source": cfg.geometry_source,
                "pure_scan_mode": cfg.pure_scan_mode,
                "min_spot_dwell_s": cfg.min_spot_dwell_s,
            }
            for cfg, pl in zip(part_configs, placements)
        },
    }
    atomic_write_json(os.path.join(vis_dir, "laser_1_visualization_params.json"), sidecar)

    return project_dir, laser1_dir


def write_layer_txt(
    fpath: str,
    vectors: Sequence[ScanVector],
    global_cfg: GlobalConfig,
    min_spot_dwell_s: float = 0.000050,
    pure_scan_mode: str = "adaptive",
) -> int:
    """将单层 `ScanVector` 序列按分列协议精度写出至 `.txt` 文件。"""
    active_vecs = [v for v in vectors if v.enabled]
    if not active_vecs:
        if global_cfg.empty_layer_policy == "error":
            raise ValueError(f"文件 '{fpath}' 无任何有效指令且 Empty_layer_policy='error'。")
        # 空层安全占位：full_line 写入 0W 微线扫以保纯度，其余模式写入 0W 最小驻留点熔
        if pure_scan_mode == "full_line":
            active_vecs = [
                ScanVector(
                    x1=0.0,
                    y1=0.0,
                    x2=0.001,
                    y2=0.0,
                    power_w=0.0,
                    speed_or_dwell=100.0,
                    before_wait_s=0.0,
                    after_wait_s=0.0,
                    is_spot=False,
                    zone="core",
                    vec_id=1,
                    exec_order=1,
                )
            ]
        else:
            safe_dwell = ceil_to_decimals(
                max(min_spot_dwell_s, 10.0 ** (-global_cfg.time_decimal_places)),
                global_cfg.time_decimal_places,
            )
            active_vecs = [
                ScanVector(
                    x1=0.0,
                    y1=0.0,
                    x2=0.0,
                    y2=0.0,
                    power_w=0.0,
                    speed_or_dwell=safe_dwell,
                    before_wait_s=0.0,
                    after_wait_s=0.0,
                    is_spot=True,
                    zone="core",
                    vec_id=1,
                    exec_order=1,
                )
            ]

    lines = [
        vec.format_protocol_line(
            time_decimals=global_cfg.time_decimal_places,
            min_spot_dwell_s=min_spot_dwell_s,
        )
        for vec in active_vecs
    ]
    atomic_write_text(fpath, "\n".join(lines) + "\n")
    return len(lines)


__all__ = [
    "_LAYER_FILE_RE",
    "_has_at_most_decimals",
    "_parse_kv_blocks",
    "_write_audit_reports",
    "audit_project_directory",
    "audit_single_layer_file",
    "write_global_and_position_files",
    "write_layer_txt",
    "write_project_manifest",
]
