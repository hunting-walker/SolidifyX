"""SolidifyX v2.0 工程只读元数据清单 (`manifest.json`) 序列化模块。"""

from __future__ import annotations

import os
from typing import Any, Dict, Optional, Sequence

from ..utils.io_utils import atomic_write_json
from ..geometry.layout import LayoutConflictReport, PartPlacement
from ..models import GlobalConfig, PartConfig, quantize_coord_mm


def _expand_to_length(values: Sequence[float], length: int) -> list[float]:
    """将标量或列表展开至指定层数长度。"""
    vals = [float(v) for v in values]
    if not vals:
        raise ValueError("层序参数列表不能为空。")
    target = max(int(length), 1)
    if len(vals) == 1:
        return vals * target
    if len(vals) < target:
        return vals + [vals[-1]] * (target - len(vals))
    return vals[:target]


def write_project_manifest(
    project_dir: str,
    global_cfg: GlobalConfig,
    part_configs: Sequence[PartConfig],
    placements: Sequence[PartPlacement],
    effective_thickness_um: Sequence[float],
    conflict_report: LayoutConflictReport,
    layer_summaries: Optional[Sequence[Dict[str, Any]]] = None,
    exported_vector_csvs: Optional[Sequence[str]] = None,
) -> str:
    """在工程根目录写出纯粹的只读元数据清单 `manifest.json`（供可视化器、Web 检查器与指标评估消费）。"""
    total_layers = max((p.layer_end for p in placements), default=0)
    manifest: Dict[str, Any] = {
        "schema_version": "2.0",
        "base_plate_x_mm": global_cfg.base_plate_x_mm,
        "base_plate_y_mm": global_cfg.base_plate_y_mm,
        "time_decimal_places": global_cfg.time_decimal_places,
        "empty_layer_policy": global_cfg.empty_layer_policy,
        "visualize_max_dpi": global_cfg.visualize_max_dpi,
        "total_layers": total_layers,
        "layer_thickness_um": _expand_to_length(effective_thickness_um, max(total_layers, 1)),
        "layout_conflicts": {
            "has_severe_collision": conflict_report.has_severe_collision,
            "collisions": [
                {"part_a": p1, "part_b": p2, "overlap_area_mm2": round(area, 4)}
                for p1, p2, area in conflict_report.collisions
            ],
            "xy_only": [
                {"part_a": p1, "part_b": p2, "overlap_area_mm2": round(area, 4)}
                for p1, p2, area in conflict_report.xy_only
            ],
            "out_of_bounds": [
                {"part_id": pid, "reason": reason}
                for pid, reason in conflict_report.out_of_bounds
            ],
        },
        "parts": {
            str(pl.part_id): {
                "part_id": pl.part_id,
                "cx_mm": round(quantize_coord_mm(pl.global_cx_mm), 3),
                "cy_mm": round(quantize_coord_mm(pl.global_cy_mm), 3),
                "local_shift_xy_mm": [
                    round(pl.local_shift_xy_mm[0], 4),
                    round(pl.local_shift_xy_mm[1], 4),
                ],
                "layer_start": pl.layer_start,
                "layer_end": pl.layer_end,
                "geometry_source": cfg.geometry_source,
                "pure_scan_mode": cfg.pure_scan_mode,
                "min_spot_dwell_s": cfg.min_spot_dwell_s,
                "gas_flow_angle_deg": float(cfg.gas_flow_angle_deg),
                "switch_upwind_sort": int(cfg.switch_upwind_sort),
                "global_bounds_mm": (
                    [round(c, 4) for c in pl.global_footprint.bounds]
                    if not pl.global_footprint.is_empty
                    else [0.0, 0.0, 0.0, 0.0]
                ),
            }
            for cfg, pl in zip(part_configs, placements)
        },
        "layers": list(layer_summaries or []),
        "exported_vector_csvs": [
            os.path.relpath(p, project_dir) for p in (exported_vector_csvs or [])
        ],
    }
    if os.path.isfile(os.path.join(project_dir, "source_config.csv")):
        manifest["source_config_csv"] = "source_config.csv"
    manifest_path = os.path.join(project_dir, "manifest.json")
    return atomic_write_json(manifest_path, manifest)
