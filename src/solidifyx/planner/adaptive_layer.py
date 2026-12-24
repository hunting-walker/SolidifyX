"""单层自适应规划编排模块（串联特征分区、区域重规划、分区填充、薄壁中轴、TSP 优化与热调控）。

功能职责：
    1. `plan_single_cli_layer`: 基于滑动窗口完成 `cli` 模式单层全部几何通道的规划编排：
       支撑读取 -> 串行剥壳特征分类 -> 可选空间 ROI 布尔切割与局部重规划 -> 薄壁中轴/点熔
       -> Down/Up-skin/Core 自适应填充 -> 逆风 TSP 空跳优化 -> 短线等能量/降功/冷却等待调控；
    2. `plan_single_rect_layer`: 统一封装 `rect` 模式单层规划并支持矩形/多边形 ROI 重规划；
    3. 保留优化前（`raw_unoptimized_vectors`）与优化后（`vectors`）双份轨迹快照，
       直接供 `Jump_Comparison` 空跳对比图与评价引擎使用。

坐标系约定：
    全部输出 `ScanVector` 均位于零件局部坐标系（单位：mm）。
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from shapely.affinity import rotate as shapely_rotate
from shapely.geometry import MultiPolygon, box

from .contour import _ensure_multipolygon, plan_rect_bottom_support_layer, plan_rect_contour_layer
from .hatch_line import plan_partitioned_line_hatch, plan_polygon_line_hatch, plan_rect_line_hatch
from .hatch_spiral import (
    discretize_vectors_to_spots,
    plan_polygon_spiral_hatch,
    plan_rect_spiral_hatch,
)
from .hatch_spot import plan_polygon_spot_hatch
from .optimizer import apply_short_vector_and_thermal_control, optimize_scan_path
from .region_replan import (
    check_pure_scan_promotion,
    compute_rect_base_angle_deg,
    filter_active_region_rules,
    plan_region_override_vectors,
    split_zone_by_region_rules,
)
from .support import plan_cli_support_layer
from .thin_wall import plan_thin_wall_zone
from ..geometry.cli_loader import CliFileIndex, CliLayerSpan
from ..geometry.geometry_ops import LayerZones, SlidingSliceWindow, classify_layer_zones
from ..models import (
    DEFAULT_TIME_DECIMALS,
    EPSILON,
    LINE_MELT_STRATEGIES,
    PartConfig,
    ScanVector,
    ZoneType,
)
from ..engine.region_rules import RegionStrategyRule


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


def _plan_rect_base_domain(
    rem_poly: MultiPolygon,
    part_cfg: PartConfig,
    layer_num: int,
    time_decimals: int,
) -> List[ScanVector]:
    """在 `rect` 模式下针对扣除 ROI 后的剩余矩形/多孔域按原策略填充。"""
    if rem_poly.is_empty:
        return []
    if part_cfg.melt_strategy == 1:
        eff_cfg = copy.copy(part_cfg)
        eff_cfg.rotate_angle_deg = compute_rect_base_angle_deg(part_cfg, layer_num)
        eff_cfg.switch_interlayer_rotate = 0
        eff_cfg.switch_island_partition = 0
        eff_cfg.switch_adaptive_zoning = 0
        return plan_polygon_line_hatch(
            rem_poly,
            eff_cfg,
            layer_num=layer_num,
            zone="core",
            power_w=part_cfg.power_hatch_w,
            speed_mm_s=part_cfg.scan_speed_hatch_mm_s,
            allow_sub_min_segments=(
                part_cfg.switch_short_vec_control == 1
                and part_cfg.pure_scan_mode != "full_line"
            ),
        )
    if part_cfg.melt_strategy in (4, 5):
        return plan_polygon_spiral_hatch(
            rem_poly,
            part_cfg,
            layer_num=layer_num,
            zone="core",
            power_w=part_cfg.power_hatch_w,
            speed_mm_s=part_cfg.scan_speed_hatch_mm_s,
            outward=(part_cfg.melt_strategy == 5),
        )
    return plan_polygon_spot_hatch(
        rem_poly,
        part_cfg,
        layer_num=layer_num,
        zone="core",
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
    region_rules: Sequence[RegionStrategyRule] = (),
) -> LayerPlanResult:
    """执行 `cli` 模式单层全流程自适应规划（可选叠加空间 ROI 区域策略重规划）。"""
    eff_cfg, _, _ = (
        check_pure_scan_promotion(part_cfg, region_rules, time_decimals=time_decimals, layer_range=(layer_num, layer_num))
        if region_rules
        else (part_cfg, False, None)
    )
    active_rules = (
        filter_active_region_rules(eff_cfg.part_id, layer_num, region_rules)
        if region_rules
        else []
    )

    # 1) 支撑通道（独立支撑文件 + 单文件开放线/Support_entity_ids 闭合支撑）
    support_vecs = plan_cli_support_layer(
        entity_window=entity_window,
        entity_spans=entity_spans,
        part_cfg=eff_cfg,
        layer_num=layer_num,
        local_shift_xy_mm=local_shift_xy_mm,
        support_index=support_index,
        support_spans=support_spans,
        support_window=support_window,
    )

    # 2) 串行剥壳 + 滑动窗口层间特征分类
    contour_vecs, zones = classify_layer_zones(
        window=entity_window,
        part_cfg=eff_cfg,
        layer_num=layer_num,
        effective_thickness_um=effective_thickness_um,
        support_window=support_window,
    )
    if eff_cfg.pure_scan_mode == "full_spot":
        support_vecs = discretize_vectors_to_spots(
            support_vecs, eff_cfg, layer_num, time_decimals=time_decimals
        )
        contour_vecs = discretize_vectors_to_spots(
            contour_vecs, eff_cfg, layer_num, time_decimals=time_decimals
        )

    # 3) 按需执行空间 ROI 布尔切割（默认仅作用于内部填充区，保护轮廓与支撑）
    thin_dom, down_dom, up_dom, core_dom = zones.thinwall, zones.downskin, zones.upskin, zones.core
    roi_infill: List[ScanVector] = []
    if active_rules:
        ov_default = eff_cfg.zone_overlap_mm
        thin_dom, thin_slices = split_zone_by_region_rules(thin_dom, "thinwall", active_rules, ov_default)
        down_dom, down_slices = split_zone_by_region_rules(down_dom, "downskin", active_rules, ov_default)
        up_dom, up_slices = split_zone_by_region_rules(up_dom, "upskin", active_rules, ov_default)
        core_dom, core_slices = split_zone_by_region_rules(core_dom, "core", active_rules, ov_default)
        for z_name, z_slices in (
            ("thinwall", thin_slices),
            ("downskin", down_slices),
            ("upskin", up_slices),
            ("core", core_slices),
        ):
            for r_idx, rule, sub_poly in z_slices:
                roi_infill.extend(
                    plan_region_override_vectors(
                        sub_poly,
                        eff_cfg,
                        rule,
                        r_idx,
                        layer_num=layer_num,
                        zone=z_name,  # type: ignore[arg-type]
                        is_rect_mode=False,
                        time_decimals=time_decimals,
                    )
                )

    # 4) 分特征区生成剩余内部填充与薄壁中轴/补填点
    thinwall_vecs = plan_thin_wall_zone(
        thin_dom, eff_cfg, layer_num=layer_num, time_decimals=time_decimals
    )
    downskin_vecs = _plan_zone_region(
        down_dom,
        eff_cfg,
        layer_num=layer_num,
        zone="downskin",
        strategy_override=eff_cfg.downskin_strategy,
        power_w=eff_cfg.downskin_power_w,
        speed_mm_s=eff_cfg.downskin_speed_mm_s,
        dwell_s=eff_cfg.downskin_dwell_s,
        time_decimals=time_decimals,
    )
    upskin_vecs = _plan_zone_region(
        up_dom,
        eff_cfg,
        layer_num=layer_num,
        zone="upskin",
        strategy_override=eff_cfg.upskin_strategy,
        power_w=eff_cfg.upskin_power_w,
        speed_mm_s=eff_cfg.upskin_speed_mm_s,
        dwell_s=eff_cfg.upskin_dwell_s,
        time_decimals=time_decimals,
    )
    core_vecs = _plan_zone_region(
        core_dom,
        eff_cfg,
        layer_num=layer_num,
        zone="core",
        strategy_override=0,
        power_w=eff_cfg.power_hatch_w,
        speed_mm_s=eff_cfg.scan_speed_hatch_mm_s,
        dwell_s=None,
        time_decimals=time_decimals,
    )

    # 5) 框外部分执行逆风 TSP 优化，再合并框内已定序轨迹并统一执行短向量/热调控
    raw_base_infill = thinwall_vecs + downskin_vecs + upskin_vecs + core_vecs
    opt_base_infill = optimize_scan_path(raw_base_infill, eff_cfg)
    opt_infill = opt_base_infill + roi_infill

    regulated_infill = apply_short_vector_and_thermal_control(
        opt_infill, eff_cfg, time_decimals=time_decimals
    )

    # 6) 合并支撑、轮廓与内部填充并统一赋 vec_id
    if eff_cfg.contour_order == "before_hatch":
        final_vecs = support_vecs + contour_vecs + regulated_infill
    else:
        final_vecs = support_vecs + regulated_infill + contour_vecs

    raw_full: List[ScanVector] = []
    if collect_raw_snapshot:
        raw_combined = raw_base_infill + roi_infill
        raw_regulated = apply_short_vector_and_thermal_control(
            [copy.copy(v) for v in raw_combined], eff_cfg, time_decimals=time_decimals
        )
        raw_support = [copy.copy(v) for v in support_vecs]
        raw_contour = [copy.copy(v) for v in contour_vecs]
        if eff_cfg.contour_order == "before_hatch":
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
    region_rules: Sequence[RegionStrategyRule] = (),
) -> LayerPlanResult:
    """执行 `rect` 模式单层规划（完整保持 v1.0 行为并可选叠加空间 ROI 重规划）。"""
    eff_cfg, _, _ = (
        check_pure_scan_promotion(part_cfg, region_rules, time_decimals=time_decimals, layer_range=(layer_num, layer_num))
        if region_rules
        else (part_cfg, False, None)
    )
    active_rules = (
        filter_active_region_rules(eff_cfg.part_id, layer_num, region_rules)
        if (region_rules and layer_num >= eff_cfg.layer_start)
        else []
    )

    layer_vectors: List[ScanVector] = []
    if layer_num < eff_cfg.layer_start:
        sup_vecs = plan_rect_bottom_support_layer(eff_cfg, layer_num)
        if eff_cfg.pure_scan_mode == "full_spot":
            sup_vecs = discretize_vectors_to_spots(
                sup_vecs, eff_cfg, layer_num, time_decimals=time_decimals
            )
        layer_vectors.extend(sup_vecs)
    else:
        contour_vecs = plan_rect_contour_layer(eff_cfg, layer_num)
        if eff_cfg.pure_scan_mode == "full_spot":
            contour_vecs = discretize_vectors_to_spots(
                contour_vecs, eff_cfg, layer_num, time_decimals=time_decimals
            )

        hx = eff_cfg.sample_size_x_mm / 2.0
        hy = eff_cfg.sample_size_y_mm / 2.0
        rect_geom = box(-hx, -hy, hx, hy)
        if eff_cfg.melt_strategy in LINE_MELT_STRATEGIES and abs(eff_cfg.rotate_angle_deg) > EPSILON:
            rect_geom = shapely_rotate(rect_geom, -eff_cfg.rotate_angle_deg, origin=(0.0, 0.0))
        rect_mp = _ensure_multipolygon(rect_geom, min_area=0.0)

        rem_core, roi_slices = split_zone_by_region_rules(
            rect_mp, "core", active_rules, eff_cfg.zone_overlap_mm
        )
        if roi_slices:
            hatch_vecs = _plan_rect_base_domain(rem_core, eff_cfg, layer_num, time_decimals)
            for r_idx, rule, sub_poly in roi_slices:
                hatch_vecs.extend(
                    plan_region_override_vectors(
                        sub_poly,
                        eff_cfg,
                        rule,
                        r_idx,
                        layer_num=layer_num,
                        zone="core",
                        is_rect_mode=True,
                        time_decimals=time_decimals,
                    )
                )
        elif eff_cfg.melt_strategy == 1:
            hatch_vecs = plan_rect_line_hatch(eff_cfg, layer_num)
        elif eff_cfg.melt_strategy in (4, 5):
            hatch_vecs = plan_rect_spiral_hatch(
                eff_cfg, layer_num, outward=(eff_cfg.melt_strategy == 5)
            )
        else:
            hatch_vecs = plan_polygon_spot_hatch(
                rect_mp,
                eff_cfg,
                layer_num=layer_num,
                zone="core",
                time_decimals=time_decimals,
            )

        if eff_cfg.contour_order == "before_hatch":
            layer_vectors.extend(contour_vecs)
            layer_vectors.extend(hatch_vecs)
        else:
            layer_vectors.extend(hatch_vecs)
            layer_vectors.extend(contour_vecs)

    raw_snapshot = [copy.copy(v) for v in layer_vectors] if collect_raw_snapshot else []
    regulated = apply_short_vector_and_thermal_control(
        layer_vectors, eff_cfg, time_decimals=time_decimals
    )
    if collect_raw_snapshot:
        raw_snapshot = apply_short_vector_and_thermal_control(
            raw_snapshot, eff_cfg, time_decimals=time_decimals
        )
        _assign_ids(raw_snapshot)
    _assign_ids(regulated)
    return LayerPlanResult(
        vectors=regulated,
        raw_unoptimized_vectors=raw_snapshot,
    )
