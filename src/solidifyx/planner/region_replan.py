"""空间 ROI 区域策略重规划规划器（转点熔 / 转线扫 / 调线扫角度 / 控方向）。

功能职责：
    1. 在编译期与增量重编期将矩形或多点折线 ROI 精确布尔切割至各内部填充域
       （默认 `core / downskin / upskin`，可选 `thinwall`，保护外轮廓与支撑）；
    2. 对框内子域独立调用 `plan_partitioned_line_hatch` / `plan_polygon_spot_hatch` /
       `plan_polygon_spiral_hatch` 重新生成轨迹，彻底避免纯 `.txt` 改几何导致的越界或穿孔；
    3. 当异类模式 ROI 与 `pure_scan_mode` 冲突时执行安全升格提示（`-> adaptive`）。

坐标系与安全约定：
    - 全部多边形与输出 `ScanVector` 均位于**零件局部坐标系（单位：mm）**；
    - 边界搭接强制与原始 `zone_poly` 求交，严禁越出零件轮廓或侵入内孔。
"""

from __future__ import annotations

import copy
from typing import List, Optional, Sequence, Tuple

from shapely.geometry import MultiPolygon

from ..geometry.cli_topology import _ensure_multipolygon
from ..utils.io_utils import ceil_to_decimals
from ..models import (
    DEFAULT_TIME_DECIMALS,
    EPSILON,
    LINE_MELT_STRATEGIES,
    PartConfig,
    SUSPICIOUS_DWELL_MAX_S,
    ScanVector,
    ZoneType,
)
from ..engine.region_rules import (
    RegionStrategyRule,
    STRATEGY_TARGET_TO_INT,
    apply_direction_and_order,
    build_roi_multipolygon,
    layer_matches_parity,
)
from .hatch_line import plan_partitioned_line_hatch
from .hatch_spiral import plan_polygon_spiral_hatch
from .hatch_spot import plan_polygon_spot_hatch
from .optimizer import optimize_scan_path

_SPOT_TARGETS = {"spot_rect", "spot_hex"}
_LINE_TARGETS = {"line", "spiral_in", "spiral_out"}


def filter_active_region_rules(
    part_id: int,
    layer_num: int,
    rules: Sequence[RegionStrategyRule],
) -> List[Tuple[int, RegionStrategyRule]]:
    """筛选匹配 `(part_id, layer_num, layer_parity)` 的区域策略规则及其原始索引。"""
    active: List[Tuple[int, RegionStrategyRule]] = []
    for idx, rule in enumerate(rules):
        if rule.part_id != part_id:
            continue
        if not (rule.layer_start <= layer_num <= rule.layer_end):
            continue
        if not layer_matches_parity(layer_num, rule.layer_parity):
            continue
        active.append((idx, rule))
    return active


def check_pure_scan_promotion(
    part_cfg: PartConfig,
    rules: Sequence[RegionStrategyRule],
    time_decimals: int = DEFAULT_TIME_DECIMALS,
    layer_range: Optional[Tuple[int, int]] = None,
) -> Tuple[PartConfig, bool, Optional[str]]:
    """检查 ROI 策略规则是否要求将 `full_line` / `full_spot` 零件升格为混合模式 `adaptive`。"""
    part_rules = []
    for r in rules:
        if r.part_id != part_cfg.part_id:
            continue
        if layer_range is not None:
            if r.layer_end < layer_range[0] or r.layer_start > layer_range[1]:
                continue
        part_rules.append(r)
    if not part_rules:
        return part_cfg, False, None

    mode = part_cfg.pure_scan_mode
    conflict = False
    reason = ""
    if mode == "full_line" and any(r.target_strategy in _SPOT_TARGETS for r in part_rules):
        conflict = True
        reason = "full_line 零件添加了局部转点熔 ROI 规则"
    elif mode == "full_spot" and any(r.target_strategy in _LINE_TARGETS for r in part_rules):
        conflict = True
        reason = "full_spot 零件添加了局部转线扫/回形线 ROI 规则"

    if not conflict:
        return part_cfg, False, None

    promoted = copy.copy(part_cfg)
    promoted.pure_scan_mode = "adaptive"
    min_res = 10.0 ** (-max(0, int(time_decimals)))
    promoted.min_spot_dwell_s = max(float(part_cfg.min_spot_dwell_s), min_res)
    msg = (
        f"Part {part_cfg.part_id}：{reason}，"
        "已自动切换为混合模式 (adaptive) 以满足湖大协议审计要求。"
    )
    return promoted, True, msg


def split_zone_by_region_rules(
    zone_poly: MultiPolygon,
    zone: ZoneType,
    active_rules: Sequence[Tuple[int, RegionStrategyRule]],
    default_overlap_mm: float = 0.0,
) -> Tuple[MultiPolygon, List[Tuple[int, RegionStrategyRule, MultiPolygon]]]:
    """按后规则覆盖先规则顺序，将 `zone_poly` 拆分为框外剩余域与命中规则子域列表。"""
    if zone_poly.is_empty or not active_rules:
        return zone_poly, []

    matched_rules = [
        (r_idx, rule) for r_idx, rule in active_rules if zone in rule.effective_zones()
    ]
    if not matched_rules:
        return zone_poly, []

    remaining = zone_poly
    reversed_slices: List[Tuple[int, RegionStrategyRule, MultiPolygon]] = []
    for r_idx, rule in reversed(matched_rules):
        if remaining.is_empty:
            break
        roi_mp = build_roi_multipolygon(
            rule.xmin_mm,
            rule.xmax_mm,
            rule.ymin_mm,
            rule.ymax_mm,
            rule.polygon_xy_mm,
        )
        inside_raw = _ensure_multipolygon(remaining.intersection(roi_mp))
        if inside_raw.is_empty:
            continue
        ov = (
            max(0.0, float(default_overlap_mm))
            if rule.overlap_mm is None
            else max(0.0, float(rule.overlap_mm))
        )
        if ov > EPSILON:
            allowed_dom = remaining.union(inside_raw)
            inside_plan = _ensure_multipolygon(
                inside_raw.buffer(ov, join_style="mitre", mitre_limit=2.0).intersection(allowed_dom)
            )
        else:
            inside_plan = inside_raw
        if not inside_plan.is_empty:
            reversed_slices.append((r_idx, rule, inside_plan))
        remaining = _ensure_multipolygon(remaining.difference(inside_raw))

    reversed_slices.reverse()
    return remaining, reversed_slices


def _resolve_zone_defaults(
    part_cfg: PartConfig,
    zone: ZoneType,
) -> Tuple[int, float, float, Optional[float]]:
    """提取指定特征分区未覆盖时的默认 `(strategy, power_w, speed_mm_s, dwell_s)`。"""
    if zone == "downskin":
        strat = part_cfg.melt_strategy if part_cfg.downskin_strategy == 0 else part_cfg.downskin_strategy
        return strat, part_cfg.downskin_power_w, part_cfg.downskin_speed_mm_s, part_cfg.downskin_dwell_s
    if zone == "upskin":
        strat = part_cfg.melt_strategy if part_cfg.upskin_strategy == 0 else part_cfg.upskin_strategy
        return strat, part_cfg.upskin_power_w, part_cfg.upskin_speed_mm_s, part_cfg.upskin_dwell_s
    if zone == "thinwall":
        if (
            part_cfg.thinwall_strategy == "spot"
            or part_cfg.melt_strategy in (2, 3)
            or part_cfg.pure_scan_mode == "full_spot"
        ):
            strat = part_cfg.melt_strategy if part_cfg.melt_strategy in (2, 3) else 2
        else:
            strat = 1
        return strat, part_cfg.thinwall_power_w, part_cfg.thinwall_speed_mm_s, part_cfg.thinwall_dwell_s
    return part_cfg.melt_strategy, part_cfg.power_hatch_w, part_cfg.scan_speed_hatch_mm_s, None


def compute_rect_base_angle_deg(part_cfg: PartConfig, layer_num: int) -> float:
    """计算 `rect` 模式当前层的等效线扫角度（与 `plan_rect_line_hatch` 几何约定一致）。"""
    d_layer = layer_num - part_cfg.layer_start
    if part_cfg.melt_strategy in LINE_MELT_STRATEGIES:
        block_idx = (d_layer % 4) if part_cfg.switch_interlayer_rotate == 1 else 0
        raw_ang = 90.0 if block_idx in (0, 2) else 0.0
        return raw_ang - part_cfg.rotate_angle_deg
    return part_cfg.rotate_angle_deg + (
        d_layer * part_cfg.interlayer_rotate_step_deg
        if part_cfg.switch_interlayer_rotate == 1
        else 0.0
    )


def _compute_base_angle_deg(part_cfg: PartConfig, layer_num: int, is_rect_mode: bool) -> float:
    """计算当前层基准线扫角度（兼容 `rect` 4 层块角与 `cli` 层间等步长旋转）。"""
    if is_rect_mode:
        return compute_rect_base_angle_deg(part_cfg, layer_num)
    d_layer = layer_num - part_cfg.layer_start
    return part_cfg.rotate_angle_deg + (
        d_layer * part_cfg.interlayer_rotate_step_deg
        if part_cfg.switch_interlayer_rotate == 1
        else 0.0
    )


def plan_region_override_vectors(
    sub_poly: MultiPolygon,
    part_cfg: PartConfig,
    rule: RegionStrategyRule,
    rule_idx: int,
    layer_num: int,
    zone: ZoneType,
    *,
    is_rect_mode: bool = False,
    time_decimals: int = DEFAULT_TIME_DECIMALS,
) -> List[ScanVector]:
    """针对单个 ROI 策略覆盖子域重生成轨迹并执行方向/顺序控制。"""
    if sub_poly.is_empty:
        return []

    def_strat, def_power, def_speed, def_dwell = _resolve_zone_defaults(part_cfg, zone)
    eff_strat = (
        def_strat
        if rule.target_strategy == "keep"
        else STRATEGY_TARGET_TO_INT[rule.target_strategy]
    )

    eff_cfg = copy.copy(part_cfg)
    eff_cfg.melt_strategy = eff_strat
    eff_cfg.downskin_strategy = 0
    eff_cfg.upskin_strategy = 0
    eff_cfg.thinwall_strategy = "spot" if eff_strat in (2, 3) else "medial"
    if rule.line_offset_mm is not None:
        eff_cfg.line_offset_hatch_mm = max(float(rule.line_offset_mm), 0.005)
    elif eff_strat in (1, 4, 5):
        eff_cfg.line_offset_hatch_mm = max(float(eff_cfg.line_offset_hatch_mm), 0.005)
    if rule.spot_offset_x_mm is not None:
        eff_cfg.spot_offset_x_mm = max(float(rule.spot_offset_x_mm), 0.005)
    elif eff_strat in (2, 3):
        eff_cfg.spot_offset_x_mm = max(float(eff_cfg.spot_offset_x_mm), 0.005)
    if rule.spot_offset_y_mm is not None:
        eff_cfg.spot_offset_y_mm = max(float(rule.spot_offset_y_mm), 0.005)
    elif eff_strat in (2, 3):
        eff_cfg.spot_offset_y_mm = max(float(eff_cfg.spot_offset_y_mm), 0.005)
    if rule.before_wait_s is not None:
        eff_cfg.wait_before_melt_s = max(0.0, float(rule.before_wait_s))
    if rule.after_wait_s is not None:
        eff_cfg.wait_after_melt_s = max(0.0, float(rule.after_wait_s))

    eff_power = def_power if rule.power_w is None else max(0.0, float(rule.power_w))
    eff_speed = def_speed if rule.speed_mm_s is None else max(0.001, float(rule.speed_mm_s))

    td = max(0, int(time_decimals))
    min_dwell = ceil_to_decimals(max(float(eff_cfg.min_spot_dwell_s), 10.0 ** (-td), 1e-6), td)
    if rule.dwell_s is not None:
        eff_dwell: Optional[float] = ceil_to_decimals(max(float(rule.dwell_s), min_dwell), td)
    elif def_dwell is not None:
        eff_dwell = ceil_to_decimals(max(float(def_dwell), min_dwell), td)
    else:
        eff_dwell = None
    if eff_strat in (2, 3) and eff_dwell is not None and eff_dwell > SUSPICIOUS_DWELL_MAX_S:
        raise ValueError(f"区域重规划点熔驻留时间 {eff_dwell:g} s 超出安全上限 {SUSPICIOUS_DWELL_MAX_S:g} s。")

    use_thinwall_medial = (
        zone == "thinwall"
        and rule.target_strategy == "keep"
        and part_cfg.thinwall_strategy == "medial"
        and part_cfg.pure_scan_mode != "full_spot"
        and part_cfg.melt_strategy not in (2, 3)
    )
    if eff_strat == 1 and not use_thinwall_medial:
        base_ang = _compute_base_angle_deg(part_cfg, layer_num, is_rect_mode=is_rect_mode)
        if rule.angle_mode in ("absolute", "delta"):
            eff_cfg.rotate_angle_deg = (
                float(rule.angle_deg) if rule.angle_mode == "absolute" else base_ang + float(rule.angle_deg)
            )
            eff_cfg.switch_interlayer_rotate = 0
            eff_cfg.switch_island_partition = 0
            eff_cfg.switch_adaptive_zoning = 0
        elif is_rect_mode:
            eff_cfg.rotate_angle_deg = base_ang
            eff_cfg.switch_interlayer_rotate = 0

    if use_thinwall_medial:
        from .thin_wall import plan_thin_wall_zone

        tw_cfg = copy.copy(eff_cfg)
        tw_cfg.thinwall_power_w = eff_power
        tw_cfg.thinwall_speed_mm_s = eff_speed
        if eff_dwell is not None:
            tw_cfg.thinwall_dwell_s = eff_dwell
        vecs = plan_thin_wall_zone(sub_poly, tw_cfg, layer_num=layer_num, time_decimals=td)
    elif eff_strat == 1:
        vecs = plan_partitioned_line_hatch(
            sub_poly,
            eff_cfg,
            layer_num=layer_num,
            zone=zone,
            power_w=eff_power,
            speed_mm_s=eff_speed,
            allow_sub_min_segments=(
                eff_cfg.switch_short_vec_control == 1
                and eff_cfg.pure_scan_mode != "full_line"
            ),
        )
    elif eff_strat in (4, 5):
        vecs = plan_polygon_spiral_hatch(
            sub_poly,
            eff_cfg,
            layer_num=layer_num,
            zone=zone,
            power_w=eff_power,
            speed_mm_s=eff_speed,
            outward=(eff_strat == 5),
        )
    else:
        vecs = plan_polygon_spot_hatch(
            sub_poly,
            eff_cfg,
            layer_num=layer_num,
            zone=zone,
            power_w=eff_power,
            dwell_s=eff_dwell,
            strategy_override=eff_strat,
            time_decimals=td,
        )

    if not vecs:
        return []

    base_isl = 100_000 + (rule_idx + 1) * 100_000
    id_map: dict[int, int] = {}
    for v in vecs:
        mapped = id_map.setdefault(v.island_id, len(id_map) + 1)
        v.island_id = base_isl + mapped

    if rule.direction_mode != "keep" or rule.reverse_order:
        for seq_idx, v in enumerate(vecs, start=1):
            v.vec_id = seq_idx
            v.exec_order = seq_idx
        apply_direction_and_order(
            vecs,
            list(range(len(vecs))),
            direction_mode=rule.direction_mode,
            direction_angle_deg=rule.direction_angle_deg,
            reverse_order=rule.reverse_order,
        )
        vecs = [v.with_applied_direction() for v in vecs]
    else:
        vecs = optimize_scan_path(vecs, eff_cfg, force_lock_sequence=(eff_strat in (4, 5)))

    return vecs
