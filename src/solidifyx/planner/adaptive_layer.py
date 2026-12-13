"""单层自适应规划编排模块（串联特征分区、分区填充、薄壁中轴、TSP 优化与热调控）。

功能职责：
    1. `plan_single_cli_layer`: 基于滑动窗口完成 `cli` 模式单层全部几何通道的规划编排：
       支撑读取 -> 串行剥壳特征分类 -> 薄壁中轴/点熔 -> Down/Up-skin/Core 自适应填充
       -> 逆风 TSP 空跳优化 -> 短线等能量/降功/冷却等待调控；
    2. `plan_single_rect_layer`: 统一封装 `rect` 模式单层规划并复用热调控保障；
    3. 保留优化前（`raw_unoptimized_vectors`）与优化后（`vectors`）双份轨迹快照，
       直接供 `Jump_Comparison` 空跳对比图与评价引擎使用。

坐标系约定：
    全部输出 `ScanVector` 均位于零件局部坐标系（单位：mm）。
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from shapely.geometry import MultiPolygon, box

from .contour import plan_rect_bottom_support_layer, plan_rect_contour_layer
from .hatch_line import plan_partitioned_line_hatch, plan_rect_line_hatch
from .hatch_spiral import (
    discretize_vectors_to_spots,
    plan_polygon_spiral_hatch,
    plan_rect_spiral_hatch,
)
from .hatch_spot import plan_polygon_spot_hatch
from .optimizer import apply_short_vector_and_thermal_control, optimize_scan_path
from .support import plan_cli_support_layer
from .thin_wall import plan_thin_wall_zone
from ..cli_loader import CliFileIndex, CliLayerSpan
from ..geometry_ops import LayerZones, SlidingSliceWindow, classify_layer_zones
from ..models import DEFAULT_TIME_DECIMALS, PartConfig, ScanVector, ZoneType


@dataclass
class LayerPlanResult:
    """单层自适应路径规划完整输出结果。"""

    vectors: List[ScanVector]
    raw_unoptimized_vectors: List[ScanVector] = field(default_factory=list)
    thinwall_vectors: List[ScanVector] = field(default_factory=list)
    zones: Optional[LayerZones] = None


def _assign_ids(vectors: List[ScanVector]) -> List[ScanVector]:
    """为单层向量序列统一分配连续 `vec_id` 与 `exec_order`（1..N）。"""
    for idx, v in enumerate(vectors, start=1):
        v.vec_id = idx
        v.exec_order = idx
    return vectors


def _plan_zone_region(
    poly: MultiPolygon,
    part_cfg: PartConfig,
    layer_num: int,
    zone: ZoneType,
    strategy_override: int,
    power_w: float,
    speed_mm_s: float,
    dwell_s: Optional[float],
    time_decimals: int = DEFAULT_TIME_DECIMALS,
) -> List[ScanVector]:
    """根据特征区独立策略（继承或覆盖为线扫/点熔）生成该区域的内部填充轨迹。"""
    if poly.is_empty:
        return []
    strategy = part_cfg.melt_strategy if strategy_override == 0 else strategy_override
    if strategy == 1:
        return plan_partitioned_line_hatch(
            poly,
            part_cfg,
            layer_num=layer_num,
            zone=zone,
            power_w=power_w,
            speed_mm_s=speed_mm_s,
            allow_sub_min_segments=(
                part_cfg.switch_short_vec_control == 1
                and part_cfg.pure_scan_mode != "full_line"
            ),
        )
    if strategy in (4, 5):
        return plan_polygon_spiral_hatch(
            poly,
            part_cfg,
            layer_num=layer_num,
            zone=zone,
            power_w=power_w,
            speed_mm_s=speed_mm_s,
            outward=(strategy == 5),
        )
    return plan_polygon_spot_hatch(
        poly,
        part_cfg,
        layer_num=layer_num,
        zone=zone,
        power_w=power_w,
        dwell_s=dwell_s,
        strategy_override=strategy,
        time_decimals=time_decimals,
    )


def plan_single_cli_layer(
    entity_window: SlidingSliceWindow,
    entity_spans: Dict[int, CliLayerSpan],
    part_cfg: PartConfig,
    layer_num: int,
    effective_thickness_um: Sequence[float],
    local_shift_xy_mm: Tuple[float, float],
    support_index: Optional[CliFileIndex] = None,
    support_spans: Optional[Dict[int, CliLayerSpan]] = None,
    support_window: Optional[SlidingSliceWindow] = None,
    time_decimals: int = DEFAULT_TIME_DECIMALS,
    collect_raw_snapshot: bool = True,
) -> LayerPlanResult:
    """执行 `cli` 模式单层全流程自适应规划。"""
    # 1) 支撑通道（独立支撑文件 + 单文件开放线/Support_entity_ids 闭合支撑）
    support_vecs = plan_cli_support_layer(
        entity_window=entity_window,
        entity_spans=entity_spans,
        part_cfg=part_cfg,
        layer_num=layer_num,
        local_shift_xy_mm=local_shift_xy_mm,
        support_index=support_index,
        support_spans=support_spans,
        support_window=support_window,
    )

    # 2) 串行剥壳 + 滑动窗口层间特征分类
    contour_vecs, zones = classify_layer_zones(
        window=entity_window,
        part_cfg=part_cfg,
        layer_num=layer_num,
        effective_thickness_um=effective_thickness_um,
        support_window=support_window,
    )
    if part_cfg.pure_scan_mode == "full_spot":
        support_vecs = discretize_vectors_to_spots(
            support_vecs, part_cfg, layer_num, time_decimals=time_decimals
        )
        contour_vecs = discretize_vectors_to_spots(
            contour_vecs, part_cfg, layer_num, time_decimals=time_decimals
        )

    # 3) 分特征区生成内部填充与薄壁中轴/补填点
    thinwall_vecs = plan_thin_wall_zone(
        zones.thinwall, part_cfg, layer_num=layer_num, time_decimals=time_decimals
    )
    downskin_vecs = _plan_zone_region(
        zones.downskin,
        part_cfg,
        layer_num=layer_num,
        zone="downskin",
        strategy_override=part_cfg.downskin_strategy,
        power_w=part_cfg.downskin_power_w,
        speed_mm_s=part_cfg.downskin_speed_mm_s,
        dwell_s=part_cfg.downskin_dwell_s,
        time_decimals=time_decimals,
    )
    upskin_vecs = _plan_zone_region(
        zones.upskin,
        part_cfg,
        layer_num=layer_num,
        zone="upskin",
        strategy_override=part_cfg.upskin_strategy,
        power_w=part_cfg.upskin_power_w,
        speed_mm_s=part_cfg.upskin_speed_mm_s,
        dwell_s=part_cfg.upskin_dwell_s,
        time_decimals=time_decimals,
    )
    core_vecs = _plan_zone_region(
        zones.core,
        part_cfg,
        layer_num=layer_num,
        zone="core",
        strategy_override=0,
        power_w=part_cfg.power_hatch_w,
        speed_mm_s=part_cfg.scan_speed_hatch_mm_s,
        dwell_s=None,
        time_decimals=time_decimals,
    )

    # 4) 记录未做 TSP 排序前的内部轨迹快照，然后执行逆风 TSP 优化
    raw_infill = thinwall_vecs + downskin_vecs + upskin_vecs + core_vecs
    opt_infill = optimize_scan_path(raw_infill, part_cfg)

    # 5) 短向量过滤/等能量转点熔/线性降功/热弛豫等待补偿
    regulated_infill = apply_short_vector_and_thermal_control(
        opt_infill, part_cfg, time_decimals=time_decimals
    )

    # 6) 合并支撑、轮廓与内部填充并统一赋 vec_id（按需构建优化前快照，避免全零件批编译额外倍增内存）
    if part_cfg.contour_order == "before_hatch":
        final_vecs = support_vecs + contour_vecs + regulated_infill
    else:
        final_vecs = support_vecs + regulated_infill + contour_vecs

    raw_full: List[ScanVector] = []
    if collect_raw_snapshot:
        raw_regulated = apply_short_vector_and_thermal_control(
            [copy.copy(v) for v in raw_infill], part_cfg, time_decimals=time_decimals
        )
        raw_support = [copy.copy(v) for v in support_vecs]
        raw_contour = [copy.copy(v) for v in contour_vecs]
        if part_cfg.contour_order == "before_hatch":
            raw_full = raw_support + raw_contour + raw_regulated
        else:
            raw_full = raw_support + raw_regulated + raw_contour
        _assign_ids(raw_full)

    _assign_ids(final_vecs)
    return LayerPlanResult(
        vectors=final_vecs,
        raw_unoptimized_vectors=raw_full,
        thinwall_vectors=thinwall_vecs,
        zones=zones,
    )


def plan_single_rect_layer(
    part_cfg: PartConfig,
    layer_num: int,
    time_decimals: int = DEFAULT_TIME_DECIMALS,
    collect_raw_snapshot: bool = True,
) -> LayerPlanResult:
    """执行 `rect` 模式单层规划（完整保持 v1.0 行为并统一经热调控防呆）。"""
    layer_vectors: List[ScanVector] = []
    if layer_num < part_cfg.layer_start:
        sup_vecs = plan_rect_bottom_support_layer(part_cfg, layer_num)
        if part_cfg.pure_scan_mode == "full_spot":
            sup_vecs = discretize_vectors_to_spots(
                sup_vecs, part_cfg, layer_num, time_decimals=time_decimals
            )
        layer_vectors.extend(sup_vecs)
    else:
        contour_vecs = plan_rect_contour_layer(part_cfg, layer_num)
        if part_cfg.pure_scan_mode == "full_spot":
            contour_vecs = discretize_vectors_to_spots(
                contour_vecs, part_cfg, layer_num, time_decimals=time_decimals
            )
        if part_cfg.melt_strategy == 1:
            hatch_vecs = plan_rect_line_hatch(part_cfg, layer_num)
        elif part_cfg.melt_strategy in (4, 5):
            hatch_vecs = plan_rect_spiral_hatch(
                part_cfg, layer_num, outward=(part_cfg.melt_strategy == 5)
            )
        else:
            hx = part_cfg.sample_size_x_mm / 2.0
            hy = part_cfg.sample_size_y_mm / 2.0
            rect_mp = MultiPolygon([box(-hx, -hy, hx, hy)])
            hatch_vecs = plan_polygon_spot_hatch(
                rect_mp,
                part_cfg,
                layer_num=layer_num,
                zone="core",
                time_decimals=time_decimals,
            )
        if part_cfg.contour_order == "before_hatch":
            layer_vectors.extend(contour_vecs)
            layer_vectors.extend(hatch_vecs)
        else:
            layer_vectors.extend(hatch_vecs)
            layer_vectors.extend(contour_vecs)

    raw_snapshot = [copy.copy(v) for v in layer_vectors] if collect_raw_snapshot else []
    regulated = apply_short_vector_and_thermal_control(
        layer_vectors, part_cfg, time_decimals=time_decimals
    )
    if collect_raw_snapshot:
        raw_snapshot = apply_short_vector_and_thermal_control(
            raw_snapshot, part_cfg, time_decimals=time_decimals
        )
        _assign_ids(raw_snapshot)
    _assign_ids(regulated)
    return LayerPlanResult(
        vectors=regulated,
        raw_unoptimized_vectors=raw_snapshot,
    )
