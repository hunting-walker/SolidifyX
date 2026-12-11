"""SolidifyX v2.0 共享基板排布预览序列化模块（核心向导与 Web 服务共用，零 Web 依赖）。"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Sequence

from .layout import prepare_project_layout
from .models import GlobalConfig, PartConfig


def _polygon_rings_payload(poly: Any) -> Dict[str, Any]:
    """将 Shapely `Polygon` 的外环与内孔序列化为可 JSON 传输的二维坐标环字典。"""
    ext = [[round(float(x), 4), round(float(y), 4)] for x, y in poly.exterior.coords]
    holes = [
        [[round(float(x), 4), round(float(y), 4)] for x, y in ring.coords]
        for ring in poly.interiors
    ]
    return {"exterior": ext, "holes": holes}


def preview_layout_from_configs(
    gcfg: GlobalConfig,
    parts: Sequence[PartConfig],
    csv_path: str = "",
) -> Dict[str, Any]:
    """基于内存中的 `(GlobalConfig, List[PartConfig])` 调用共享 `prepare_project_layout` 计算排布与碰撞。"""
    prep = prepare_project_layout(gcfg, parts)
    rep = prep.conflict_report

    colliding_pids = {p1 for p1, _, _ in rep.collisions} | {p2 for _, p2, _ in rep.collisions}
    xy_only_pids = {p1 for p1, _, _ in rep.xy_only} | {p2 for _, p2, _ in rep.xy_only}
    oob_pids = {pid for pid, _ in rep.out_of_bounds}

    parts_payload: List[Dict[str, Any]] = []
    for cfg, pl in zip(parts, prep.placements):
        if pl.part_id in colliding_pids:
            status = "collision"
        elif pl.part_id in oob_pids:
            status = "out_of_bounds"
        elif pl.part_id in xy_only_pids:
            status = "xy_only"
        else:
            status = "normal"
        polys = [_polygon_rings_payload(poly) for poly in pl.global_footprint.geoms]
        parts_payload.append({
            "part_id": pl.part_id,
            "geometry_source": cfg.geometry_source,
            "coordinate_mode": cfg.coordinate_mode,
            "melt_strategy": cfg.melt_strategy,
            "cx_mm": round(pl.global_cx_mm, 3),
            "cy_mm": round(pl.global_cy_mm, 3),
            "layer_start": pl.layer_start,
            "layer_end": pl.layer_end,
            "status": status,
            "gas_flow_angle_deg": float(cfg.gas_flow_angle_deg),
            "switch_upwind_sort": int(cfg.switch_upwind_sort),
            "polygons": polys,
        })

    return {
        "csv_path": os.path.abspath(csv_path) if csv_path.strip() else "",
        "base_plate_x_mm": gcfg.base_plate_x_mm,
        "base_plate_y_mm": gcfg.base_plate_y_mm,
        "has_severe_collision": rep.has_severe_collision,
        "summary": rep.format_summary(),
        "floating_z_warning": prep.floating_z_warning.strip(),
        "collisions": [{"part_a": a, "part_b": b, "area_mm2": round(ar, 3)} for a, b, ar in rep.collisions],
        "xy_only": [{"part_a": a, "part_b": b, "area_mm2": round(ar, 3)} for a, b, ar in rep.xy_only],
        "out_of_bounds": [{"part_id": pid, "reason": rsn} for pid, rsn in rep.out_of_bounds],
        "parts": parts_payload,
    }
