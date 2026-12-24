"""支撑结构规划模块（统一承载双文件配套支撑、单文件 ID 支撑与 Rect 底部网格支撑）。

功能职责：
    1. `open_polylines_to_support_vectors`: 将 CLI 内的开放支撑折线（direction=2）与支撑 hatch
       线段转换为合规 `ScanVector` 序列，统一附带 `zone="support"` 标签；
    2. `plan_cli_support_layer`: 统一调度 `cli` 模式下的三类支撑几何通道：
       - 独立配套支撑文件 `Support_cli_file_path` 中的开放线、hatch 与闭合支撑域；
       - 单文件 CLI 实体文件中混含的开放折线 / hatch；
       - 单文件 CLI 通过 `Support_entity_ids` 分流出的闭合支撑多边形 `support_poly`；
    3. Re-export `plan_rect_bottom_support_layer`: 兼容 v1.0 `rect` 模式 `Switch_support=1` 底部网格支撑。

坐标系约定：
    所有输出坐标均位于零件局部坐标系（单位：mm），经后续编译器平移至基板全局坐标。
"""

from __future__ import annotations

import math
from typing import Dict, List, Optional, Sequence, Tuple

from .contour import plan_rect_bottom_support_layer
from .hatch_line import plan_partitioned_line_hatch
from ..geometry.cli_loader import CliFileIndex, CliLayerSpan, read_cli_slice
from ..geometry.geometry_ops import SlidingSliceWindow
from ..models import PartConfig, ScanVector, quantize_coord_mm


def _merge_polyline_points(
    pl: Sequence[Tuple[float, float]],
    min_len: float,
) -> List[Tuple[float, float]]:
    """合并连续开放支撑折线中短于 `min_len` 的离散微弦，保留弧段端点与宏观几何。"""
    if len(pl) < 2:
        return []
    merged: List[Tuple[float, float]] = [pl[0]]
    for pt in pl[1:]:
        lx, ly = merged[-1]
        if math.hypot(pt[0] - lx, pt[1] - ly) >= min_len:
            rx1, ry1 = quantize_coord_mm(lx), quantize_coord_mm(ly)
            rx2, ry2 = quantize_coord_mm(pt[0]), quantize_coord_mm(pt[1])
            if rx1 != rx2 or ry1 != ry2:
                merged.append(pt)
    if len(merged) == 1:
        sx, sy = merged[0]
        ex, ey = pl[-1]
        if math.hypot(ex - sx, ey - sy) >= min_len and (
            quantize_coord_mm(sx) != quantize_coord_mm(ex)
            or quantize_coord_mm(sy) != quantize_coord_mm(ey)
        ):
            merged.append((ex, ey))
    elif len(merged) >= 2 and merged[-1] != pl[-1]:
        px, py = merged[-2]
        ex, ey = pl[-1]
        if math.hypot(ex - px, ey - py) >= min_len and (
            quantize_coord_mm(px) != quantize_coord_mm(ex)
            or quantize_coord_mm(py) != quantize_coord_mm(ey)
        ):
            merged[-1] = (ex, ey)
    return merged


def open_polylines_to_support_vectors(
    polylines: Sequence[Sequence[Tuple[float, float]]],
    hatches: Sequence[Tuple[float, float, float, float]],
    part_cfg: PartConfig,
) -> List[ScanVector]:
    """将 CLI 内的开放支撑折线（dir=2）与支撑填充线转为标准 `ScanVector` 序列。

    参数：
        polylines: 连续开放折线点列表（局部 mm 坐标）。
        hatches: 四元组 `(x1, y1, x2, y2)` 离散支撑线段列表。
        part_cfg: 零件工艺配置（读取支撑功率、扫描速度及最小矢量长度）。

    返回：
        满足 `0.001 mm` 量化非零长约束的 `zone="support"` 向量列表。
    """
    out: List[ScanVector] = []
    min_len = max(part_cfg.short_vec_min_len_mm, 0.0015)

    for pl in polylines:
        merged_pl = _merge_polyline_points(pl, min_len)
        for i in range(len(merged_pl) - 1):
            x1, y1 = merged_pl[i]
            x2, y2 = merged_pl[i + 1]
            out.append(
                ScanVector(
                    x1=x1,
                    y1=y1,
                    x2=x2,
                    y2=y2,
                    power_w=part_cfg.power_support_w,
                    speed_or_dwell=part_cfg.scan_speed_support_mm_s,
                    before_wait_s=part_cfg.wait_before_melt_s,
                    after_wait_s=part_cfg.wait_after_melt_s,
                    is_spot=False,
                    zone="support",
                )
            )

    for x1, y1, x2, y2 in hatches:
        if math.hypot(x2 - x1, y2 - y1) < min_len:
            continue
        if quantize_coord_mm(x1) == quantize_coord_mm(x2) and quantize_coord_mm(y1) == quantize_coord_mm(y2):
            continue
        out.append(
            ScanVector(
                x1=x1,
                y1=y1,
                x2=x2,
                y2=y2,
                power_w=part_cfg.power_support_w,
                speed_or_dwell=part_cfg.scan_speed_support_mm_s,
                before_wait_s=part_cfg.wait_before_melt_s,
                after_wait_s=part_cfg.wait_after_melt_s,
                is_spot=False,
                zone="support",
            )
        )
    return out


def plan_cli_support_layer(
    entity_window: SlidingSliceWindow,
    entity_spans: Dict[int, CliLayerSpan],
    part_cfg: PartConfig,
    layer_num: int,
    local_shift_xy_mm: Tuple[float, float],
    support_index: Optional[CliFileIndex] = None,
    support_spans: Optional[Dict[int, CliLayerSpan]] = None,
    support_window: Optional[SlidingSliceWindow] = None,
) -> List[ScanVector]:
    """规划 `cli` 模式单层的全部支撑通道轨迹（双文件独立支撑 + 单文件混含支撑）。

    设计说明：
        1. 若配置了 `Support_cli_file_path`，优先加载配套支撑文件中对应全球层的开放线、hatch 与实体域；
        2. 无论是否配置独立支撑文件，都会检查实体 CLI 同层是否含开放折线（direction=2）或
           匹配 `Support_entity_ids` 的闭合支撑环，统一剥离至支撑扫描通道。
    """
    support_vecs: List[ScanVector] = []

    if support_spans is not None and layer_num in support_spans:
        sup_slice = (
            support_window.get_raw_slice(layer_num)
            if support_window is not None
            else None
        )
        if sup_slice is None and support_index is not None:
            sup_slice = read_cli_slice(
                support_index,
                support_spans[layer_num],
                global_layer=layer_num,
                shift_xy_mm=local_shift_xy_mm,
            )
        if sup_slice is not None:
            support_vecs.extend(
                open_polylines_to_support_vectors(
                    sup_slice.open_polylines, sup_slice.hatch_segments, part_cfg
                )
            )
            if not sup_slice.solid_poly.is_empty:
                support_vecs.extend(
                    plan_partitioned_line_hatch(
                        sup_slice.solid_poly,
                        part_cfg,
                        layer_num=layer_num,
                        zone="support",
                        power_w=part_cfg.power_support_w,
                        speed_mm_s=part_cfg.scan_speed_support_mm_s,
                    )
                )

    if layer_num in entity_spans:
        ent_raw = entity_window.get_raw_slice(layer_num)
        if ent_raw is None:
            ent_raw = read_cli_slice(
                entity_window.cli_index,
                entity_spans[layer_num],
                global_layer=layer_num,
                shift_xy_mm=local_shift_xy_mm,
                support_entity_ids=part_cfg.support_entity_ids or None,
            )
        if ent_raw.open_polylines or ent_raw.hatch_segments:
            support_vecs.extend(
                open_polylines_to_support_vectors(
                    ent_raw.open_polylines, ent_raw.hatch_segments, part_cfg
                )
            )
        if not ent_raw.support_poly.is_empty:
            support_vecs.extend(
                plan_partitioned_line_hatch(
                    ent_raw.support_poly,
                    part_cfg,
                    layer_num=layer_num,
                    zone="support",
                    power_w=part_cfg.power_support_w,
                    speed_mm_s=part_cfg.scan_speed_support_mm_s,
                )
            )

    return support_vecs


__all__ = [
    "open_polylines_to_support_vectors",
    "plan_cli_support_layer",
    "plan_rect_bottom_support_layer",
]
