"""SolidifyX v2.0 全局与单零件配置物理边界校验、枚举约束及层区间表达式解析模块。"""

from __future__ import annotations

import math
from typing import Optional, Set, Tuple

from ..models import (
    GlobalConfig,
    LINE_MELT_STRATEGIES,
    PartConfig,
    SPEED_DECIMALS,
    SPOT_MELT_STRATEGIES,
    SUSPICIOUS_DWELL_MAX_S,
    VALID_MELT_STRATEGIES,
)

# 需校验非 NaN/Inf 的零件浮点字段清单（属性名, CSV 列名）
_FINITE_PART_FLOAT_FIELDS: Tuple[Tuple[str, str], ...] = (
    ("cx_mm", "Part_coordinate_x"),
    ("cy_mm", "Part_coordinate_y"),
    ("sample_size_x_mm", "Sample_size_x"),
    ("sample_size_y_mm", "Sample_size_y"),
    ("power_hatch_w", "Power_hatch"),
    ("scan_speed_hatch_mm_s", "Scan_speed_hatch"),
    ("line_offset_hatch_mm", "Line_offset_hatch"),
    ("rotate_angle_deg", "Rotate_angle"),
    ("interlayer_rotate_step_deg", "Interlayer_rotate_step"),
    ("interlayer_offset_x_mm", "Interlayer_offset_x"),
    ("interlayer_offset_y_mm", "Interlayer_offset_y"),
    ("spot_offset_x_mm", "Spot_offset_x"),
    ("spot_offset_y_mm", "Spot_offset_y"),
    ("wait_before_melt_s", "Wait_time_before_melt"),
    ("wait_after_melt_s", "Wait_time_after_melt"),
    ("wait_after_round_s", "Wait_time_after_round"),
    ("power_contour_w", "Power_contour"),
    ("scan_speed_contour_mm_s", "Scan_speed_contour"),
    ("contour_offset_mm", "Contour_offset"),
    ("beam_compensation_mm", "Beam_compensation"),
    ("contour_spacing_mm", "Contour_spacing"),
    ("contour_hatch_overlap_mm", "Contour_hatch_overlap"),
    ("power_support_w", "Power_support"),
    ("scan_speed_support_mm_s", "Scan_speed_support"),
    ("overhang_angle_threshold_deg", "Overhang_angle_threshold"),
    ("min_skin_width_mm", "Min_skin_width"),
    ("thinwall_threshold_mm", "Thinwall_threshold"),
    ("zone_overlap_mm", "Zone_overlap"),
    ("downskin_power_w", "Downskin_power"),
    ("downskin_speed_mm_s", "Downskin_speed"),
    ("downskin_dwell_s", "Downskin_dwell_time"),
    ("upskin_power_w", "Upskin_power"),
    ("upskin_speed_mm_s", "Upskin_speed"),
    ("upskin_dwell_s", "Upskin_dwell_time"),
    ("thinwall_power_w", "Thinwall_power"),
    ("thinwall_speed_mm_s", "Thinwall_speed"),
    ("thinwall_dwell_s", "Thinwall_dwell_time"),
    ("island_size_mm", "Island_size"),
    ("island_min_area_ratio", "Island_min_area_ratio"),
    ("gas_flow_angle_deg", "Gas_flow_angle"),
    ("jump_speed_estimate_mm_s", "Jump_speed_estimate"),
    ("short_vec_min_len_mm", "Short_vec_min_len"),
    ("min_spot_dwell_s", "Min_spot_dwell"),
    ("short_vec_crit_len_mm", "Short_vec_crit_len"),
    ("short_vec_min_power_ratio", "Short_vec_min_power_ratio"),
    ("thermal_relax_time_s", "Thermal_relax_time"),
    ("scan_offset_visualize_mm", "Scan_offset_visualize"),
)

_SWITCH_FIELDS: Tuple[Tuple[str, str], ...] = (
    ("switch_interlayer_rotate", "Switch_interlayer_rotate"),
    ("switch_contour", "Switch_contour"),
    ("contour_seam_shift", "Contour_seam_shift"),
    ("switch_support", "Switch_support"),
    ("switch_adaptive_zoning", "Switch_adaptive_zoning"),
    ("switch_island_partition", "Switch_island_partition"),
    ("switch_monotone_decomp", "Switch_monotone_decomp"),
    ("switch_tsp_sort", "Switch_tsp_sort"),
    ("switch_upwind_sort", "Switch_upwind_sort"),
    ("switch_short_vec_control", "Switch_short_vec_control"),
    ("switch_create_animation", "Switch_create_animation"),
    ("switch_create_local_view", "Switch_create_local spatial view"),
    ("switch_create_contour_view", "Switch_create_contour_view"),
    ("switch_create_support_view", "Switch_create_support_view"),
    ("switch_create_3d_html", "Switch_create_3d_html"),
    ("switch_create_zone_view", "Switch_create_zone_view"),
    ("switch_create_jump_view", "Switch_create_jump_view"),
    ("switch_create_vector_id_view", "Switch_create_vector_id_view"),
)

_MIN_LINE_SPEED_MM_S = 10.0 ** (-SPEED_DECIMALS)


def _require_finite(pid: int, csv_key: str, val: float) -> None:
    """要求零件浮点字段为非布尔有限数值（拦截 NaN / Inf）。"""
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
        raise ValueError(f"[Part {pid}] {csv_key}={val} 必须为有限数值（不可为 NaN/Inf）。")


def _require_strict_int(
    scope: str,
    csv_key: str,
    val: object,
    lo: Optional[int] = None,
    hi: Optional[int] = None,
) -> int:
    """严格校验整数字段（拒绝布尔值、非整数浮点）及可选闭区间 `[lo, hi]`。"""
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)) or not float(val).is_integer():
        raise ValueError(f"{scope}{csv_key}={val!r} 必须为严格整数。")
    iv = int(val)
    if (lo is not None and iv < lo) or (hi is not None and iv > hi):
        raise ValueError(f"{scope}{csv_key}={iv} 超出允许范围 [{lo}, {hi}]。")
    return iv


def parse_layer_selection(spec: str, start_layer: int, end_layer: int) -> Set[int]:
    """解析可编辑轨迹 CSV 导出层区间表达式（支持 `'0'` / `'all'` / `'1-5,10,20'`）。"""
    cleaned = str(spec).replace('"', "").strip().lower()
    if cleaned in ("", "0", "none", "false"):
        return set()
    if cleaned in ("all", "*"):
        return set(range(start_layer, end_layer + 1))

    selected: Set[int] = set()
    for token in cleaned.split(","):
        tok = token.strip()
        if not tok:
            continue
        if "-" in tok:
            bounds = tok.split("-", 1)
            try:
                f_lo = float(bounds[0].strip())
                f_hi = float(bounds[1].strip())
            except ValueError as exc:
                raise ValueError(f"无效的层区间表达式 '{tok}'。") from exc
            if not (math.isfinite(f_lo) and math.isfinite(f_hi) and f_lo.is_integer() and f_hi.is_integer()):
                raise ValueError(f"无效的层区间表达式 '{tok}'：起止层必须为有限整数。")
            lo, hi = int(f_lo), int(f_hi)
            if hi < lo:
                lo, hi = hi, lo
            for lyr in range(max(lo, start_layer), min(hi, end_layer) + 1):
                selected.add(lyr)
        else:
            try:
                f_lyr = float(tok)
            except ValueError as exc:
                raise ValueError(f"无效的层号 '{tok}'。") from exc
            if not (math.isfinite(f_lyr) and f_lyr.is_integer()):
                raise ValueError(f"无效的层号 '{tok}'：层号必须为有限整数。")
            lyr = int(f_lyr)
            if start_layer <= lyr <= end_layer:
                selected.add(lyr)
    return selected


def validate_global_config(global_cfg: GlobalConfig) -> None:
    """校验全局设备、基板与层间等待参数边界。"""
    def _chk_gf(key: str, val: object) -> float:
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
            raise ValueError(f"{key}={val!r} 必须为有限数值。")
        return float(val)

    if _chk_gf("Base_plate_size_x", global_cfg.base_plate_x_mm) <= 0.0:
        raise ValueError("Base_plate_size_x 必须为大于 0 的有限数值。")
    if _chk_gf("Base_plate_size_y", global_cfg.base_plate_y_mm) <= 0.0:
        raise ValueError("Base_plate_size_y 必须为大于 0 的有限数值。")
    if not global_cfg.layer_thickness_um or any(_chk_gf("Layer_thickness", t) < 1.0 for t in global_cfg.layer_thickness_um):
        raise ValueError("Layer_thickness 所有值必须为 >= 1.0 um 的有限数值。")
    if not global_cfg.wait_before_layer_s or any(_chk_gf("Wait_time_before_layer", w) < 0.0 for w in global_cfg.wait_before_layer_s):
        raise ValueError("Wait_time_before_layer 不能为空且所有值必须 >= 0。")
    if not global_cfg.wait_after_layer_s or any(_chk_gf("Wait_time_after_layer", w) < 0.0 for w in global_cfg.wait_after_layer_s):
        raise ValueError("Wait_time_after_layer 不能为空且所有值必须 >= 0。")
    _require_strict_int("", "Time_decimal_places", global_cfg.time_decimal_places, lo=3, hi=6)
    if global_cfg.empty_layer_policy not in ("placeholder", "error"):
        raise ValueError(
            f"Empty_layer_policy='{global_cfg.empty_layer_policy}' 无效，仅支持 'placeholder' 或 'error'。"
        )
    _require_strict_int("", "Visualize_max_dpi", global_cfg.visualize_max_dpi, lo=72, hi=1200)


def _validate_enum_and_switches(part: PartConfig) -> None:
    """校验所有枚举字符串取值与 0/1 开关字段合法性。"""
    pid = part.part_id
    if part.geometry_source not in ("cli", "rect"):
        raise ValueError(f"[Part {pid}] Geometry_source='{part.geometry_source}' 无效，仅支持 'cli' 或 'rect'。")
    if part.coordinate_mode not in ("keep_magics", "override"):
        raise ValueError(f"[Part {pid}] Coordinate_mode='{part.coordinate_mode}' 无效，仅支持 'keep_magics' 或 'override'。")
    if part.line_interlace_mode not in ("sequential", "halving"):
        raise ValueError(f"[Part {pid}] Line_interlace_mode='{part.line_interlace_mode}' 无效，仅支持 'sequential' 或 'halving'。")
    if part.pure_scan_mode not in ("adaptive", "full_spot", "full_line"):
        raise ValueError(f"[Part {pid}] Pure_scan_mode='{part.pure_scan_mode}' 无效，仅支持 'adaptive' / 'full_spot' / 'full_line'。")
    if part.contour_order not in ("before_hatch", "after_hatch"):
        raise ValueError(f"[Part {pid}] Contour_order='{part.contour_order}' 无效，仅支持 'before_hatch' 或 'after_hatch'。")
    if part.thinwall_strategy not in ("medial", "spot"):
        raise ValueError(f"[Part {pid}] Thinwall_strategy='{part.thinwall_strategy}' 无效，仅支持 'medial' 或 'spot'。")
    for attr_name, csv_key in _SWITCH_FIELDS:
        val = getattr(part, attr_name)
        if isinstance(val, bool) or val not in (0, 1):
            raise ValueError(f"[Part {pid}] {csv_key}={val} 无效，开关字段仅支持 0 或 1。")


def validate_part_config(
    part: PartConfig,
    time_decimal_places: Optional[int] = None,
) -> None:
    """校验单个零件参数的物理合法性，发现错误时直接抛出描述性异常。"""
    pid = part.part_id
    sc = f"[Part {pid}] "
    _require_strict_int(sc, "Parts_No", pid, lo=1)
    _require_strict_int(sc, "Laser_No", part.laser_no, lo=1, hi=4)
    _require_strict_int(sc, "Melt_strategy", part.melt_strategy, lo=1, hi=5)
    _require_strict_int(sc, "Line_order_hatch", part.line_order_hatch, lo=1, hi=200)
    _require_strict_int(sc, "Spot_order_x", part.spot_order_x, lo=1, hi=200)
    _require_strict_int(sc, "Spot_order_y", part.spot_order_y, lo=1, hi=200)
    _require_strict_int(sc, "Contour_loops", part.contour_loops, lo=0, hi=1000)
    _require_strict_int(sc, "Downskin_layers", part.downskin_layers, lo=0, hi=200)
    _require_strict_int(sc, "Upskin_layers", part.upskin_layers, lo=0, hi=200)
    _require_strict_int(sc, "Core_combine_layers", part.core_combine_layers, lo=1, hi=50)
    _require_strict_int(sc, "Spot_per_frame_visualize", part.spot_per_frame_visualize, lo=1, hi=100000)
    _require_strict_int(sc, "Support_mesh_number_x", part.support_mesh_number_x, lo=0, hi=500)
    _require_strict_int(sc, "Support_mesh_number_y", part.support_mesh_number_y, lo=0, hi=500)
    _require_strict_int(sc, "Downskin_strategy", part.downskin_strategy, lo=0, hi=5)
    _require_strict_int(sc, "Upskin_strategy", part.upskin_strategy, lo=0, hi=5)
    _require_strict_int(sc, "Part_layer_start", part.layer_start, lo=1)
    _require_strict_int(sc, "Part_layer_end", part.layer_end, lo=1)
    _validate_enum_and_switches(part)

    for attr_name, csv_key in _FINITE_PART_FLOAT_FIELDS:
        _require_finite(pid, csv_key, getattr(part, attr_name))
    if not part.spot_dwell_time_s:
        raise ValueError(f"[Part {pid}] Spot_dwell_time 不能为空。")
    for d in part.spot_dwell_time_s:
        _require_finite(pid, "Spot_dwell_time", d)
    if part.melt_strategy not in VALID_MELT_STRATEGIES:
        raise ValueError(f"[Part {pid}] Melt_strategy={part.melt_strategy} 无效，仅支持 1/2/3/4/5。")

    if part.power_hatch_w < 0.0 or part.power_contour_w < 0.0 or part.power_support_w < 0.0:
        raise ValueError(f"[Part {pid}] 激光功率（Power_*）不能为负数。")
    if part.wait_before_melt_s < 0.0 or part.wait_after_melt_s < 0.0 or part.wait_after_round_s < 0.0:
        raise ValueError(f"[Part {pid}] 等待时间（Wait_time_*）不能为负数。")
    if part.min_spot_dwell_s < 1e-6 - 1e-12 or part.min_spot_dwell_s > SUSPICIOUS_DWELL_MAX_S:
        raise ValueError(f"[Part {pid}] Min_spot_dwell={part.min_spot_dwell_s:g} s 超出允许范围 [1e-6, {SUSPICIOUS_DWELL_MAX_S:g}] s。")

    if part.short_vec_min_len_mm < 0.0:
        raise ValueError(f"[Part {pid}] Short_vec_min_len 不能为负。")
    if part.short_vec_crit_len_mm < part.short_vec_min_len_mm:
        raise ValueError(f"[Part {pid}] Short_vec_crit_len 必须 >= Short_vec_min_len。")
    if not (0.0 < part.short_vec_min_power_ratio <= 1.0):
        raise ValueError(f"[Part {pid}] Short_vec_min_power_ratio 必须在 (0, 1] 范围内。")
    if part.thermal_relax_time_s < 0.0:
        raise ValueError(f"[Part {pid}] Thermal_relax_time 不能为负。")
    if part.jump_speed_estimate_mm_s <= 0.0:
        raise ValueError(f"[Part {pid}] Jump_speed_estimate 必须 > 0。")
    if part.downskin_strategy not in (0, *VALID_MELT_STRATEGIES) or part.upskin_strategy not in (0, *VALID_MELT_STRATEGIES):
        raise ValueError(f"[Part {pid}] Downskin_strategy / Upskin_strategy 仅支持 0..5。")
    if part.downskin_layers < 0 or part.upskin_layers < 0:
        raise ValueError(f"[Part {pid}] Downskin_layers / Upskin_layers 不能为负。")
    if not (0.0 <= part.overhang_angle_threshold_deg <= 89.9):
        raise ValueError(f"[Part {pid}] Overhang_angle_threshold={part.overhang_angle_threshold_deg} 必须在 [0, 89.9] deg 范围内。")
    if part.min_skin_width_mm < 0.0:
        raise ValueError(f"[Part {pid}] Min_skin_width 不能为负。")
    if part.thinwall_threshold_mm < 0.01:
        raise ValueError(f"[Part {pid}] Thinwall_threshold={part.thinwall_threshold_mm} 必须 >= 0.01 mm。")
    if part.zone_overlap_mm < 0.0:
        raise ValueError(f"[Part {pid}] Zone_overlap 不能为负。")
    if part.island_size_mm < 0.2:
        raise ValueError(f"[Part {pid}] Island_size={part.island_size_mm} 必须 >= 0.2 mm。")
    if not (0.0 <= part.island_min_area_ratio <= 1.0):
        raise ValueError(f"[Part {pid}] Island_min_area_ratio={part.island_min_area_ratio} 必须在 [0, 1] 范围内。")
    if part.scan_offset_visualize_mm < 0.0:
        raise ValueError(f"[Part {pid}] Scan_offset_visualize 不能为负。")
    if int(part.spot_per_frame_visualize) < 1:
        raise ValueError(f"[Part {pid}] Spot_per_frame_visualize 必须 >= 1。")
    if part.core_combine_layers < 1:
        raise ValueError(f"[Part {pid}] Core_combine_layers 必须 >= 1。")
    if (
        part.downskin_power_w < 0.0 or part.upskin_power_w < 0.0 or part.thinwall_power_w < 0.0
        or part.downskin_speed_mm_s <= 0.0 or part.upskin_speed_mm_s <= 0.0 or part.thinwall_speed_mm_s <= 0.0
        or part.downskin_dwell_s <= 0.0 or part.upskin_dwell_s <= 0.0 or part.thinwall_dwell_s <= 0.0
    ):
        raise ValueError(f"[Part {pid}] 特征分区（Down/Up-skin、Thin-wall）功率非负且速度/驻留必须 > 0。")
    if any(_require_strict_int(sc, "Support_entity_ids", eid, lo=0) < 0 for eid in part.support_entity_ids):
        raise ValueError(f"[Part {pid}] Support_entity_ids 中不能包含负数 ID。")
    if part.beam_compensation_mm < 0.0 or part.contour_spacing_mm <= 0.0:
        raise ValueError(f"[Part {pid}] Beam_compensation 必须 >= 0 且 Contour_spacing 必须 > 0。")
    if part.line_offset_hatch_mm <= 0.0 or part.spot_offset_x_mm <= 0.0 or part.spot_offset_y_mm <= 0.0:
        raise ValueError(f"[Part {pid}] Line/Spot 间距必须 > 0。")
    if part.scan_speed_hatch_mm_s <= 0.0 or part.scan_speed_contour_mm_s <= 0.0:
        raise ValueError(f"[Part {pid}] Scan_speed_hatch / Scan_speed_contour 必须 > 0。")

    parse_layer_selection(part.export_editable_vectors, 1, 1)

    if part.geometry_source == "cli":
        if not part.cli_file_path:
            raise ValueError(f"[Part {pid}] Geometry_source='cli' 时必须提供 Cli_file_path。")
        if part.beam_compensation_mm < 0.0 or part.contour_spacing_mm <= 0.0:
            raise ValueError(f"[Part {pid}] Beam_compensation 必须 >= 0 且 Contour_spacing 必须 > 0。")
        if part.contour_loops < 0:
            raise ValueError(f"[Part {pid}] Contour_loops 不能为负数。")
    else:
        if part.sample_size_x_mm <= 0.0 or part.sample_size_y_mm <= 0.0:
            raise ValueError(f"[Part {pid}] rect 模式下 Sample_size_x/y 必须 > 0。")
        if part.layer_start < 1 or part.layer_end < part.layer_start:
            raise ValueError(f"[Part {pid}] 起止层无效: start={part.layer_start}, end={part.layer_end}。")
        if part.switch_contour == 1:
            half_x = part.sample_size_x_mm / 2.0 + part.contour_offset_mm
            half_y = part.sample_size_y_mm / 2.0 + part.contour_offset_mm
            if half_x <= 0.0 or half_y <= 0.0:
                raise ValueError(f"[Part {pid}] rect 轮廓内缩过大导致尺寸非正。")
        if part.switch_support == 1 and (part.support_mesh_number_x < 1 or part.support_mesh_number_y < 1):
            raise ValueError(f"[Part {pid}] 开启支撑时 Support_mesh_number_x/y 必须 >= 1。")

    # 汇总当前零件实际可能激活的熔融策略集合（含自适应分区覆写），用于后续交叉约束校验
    eff_strategies = {part.melt_strategy}
    zoning_on = part.geometry_source == "cli" and part.switch_adaptive_zoning == 1
    if zoning_on:
        for s in (part.downskin_strategy, part.upskin_strategy):
            if s != 0:
                eff_strategies.add(s)
        if part.thinwall_strategy == "spot":
            eff_strategies.add(3 if part.melt_strategy == 3 else 2)

    if part.pure_scan_mode == "full_spot":
        if part.melt_strategy not in SPOT_MELT_STRATEGIES or any(s in LINE_MELT_STRATEGIES for s in eff_strategies):
            raise ValueError(f"[Part {pid}] Pure_scan_mode='full_spot' 仅允许点熔策略(2/3)及点熔分区。")
    elif part.pure_scan_mode == "full_line":
        if part.melt_strategy not in LINE_MELT_STRATEGIES or any(s in SPOT_MELT_STRATEGIES for s in eff_strategies):
            raise ValueError(f"[Part {pid}] Pure_scan_mode='full_line' 仅允许线扫/回形策略(1/4/5)及中轴分区。")

    has_support = (part.switch_support == 1) or (
        part.geometry_source == "cli"
        and (bool(part.support_cli_file_path.strip()) or len(part.support_entity_ids) > 0)
    )
    if any(s in LINE_MELT_STRATEGIES for s in eff_strategies) or has_support:
        if part.line_offset_hatch_mm < 0.005 or part.line_order_hatch < 1:
            raise ValueError(f"[Part {pid}] Line/支撑模式下 Line_offset_hatch >= 0.005 mm 且 Line_order_hatch >= 1。")
    if any(s in LINE_MELT_STRATEGIES for s in eff_strategies):
        if round(part.scan_speed_hatch_mm_s, SPEED_DECIMALS) <= 0.0:
            raise ValueError(f"[Part {pid}] Scan_speed_hatch 必须 >= {_MIN_LINE_SPEED_MM_S:g} mm/s。")
    if part.switch_contour == 1 and round(part.scan_speed_contour_mm_s, SPEED_DECIMALS) <= 0.0:
        raise ValueError(f"[Part {pid}] 开启轮廓时 Scan_speed_contour 必须 >= {_MIN_LINE_SPEED_MM_S:g} mm/s。")
    if round(part.scan_speed_support_mm_s, SPEED_DECIMALS) <= 0.0:
        raise ValueError(f"[Part {pid}] Scan_speed_support 必须 >= {_MIN_LINE_SPEED_MM_S:g} mm/s。")
    if zoning_on:
        eff_down = part.melt_strategy if part.downskin_strategy == 0 else part.downskin_strategy
        eff_up = part.melt_strategy if part.upskin_strategy == 0 else part.upskin_strategy
        if eff_down in LINE_MELT_STRATEGIES and round(part.downskin_speed_mm_s, SPEED_DECIMALS) <= 0.0:
            raise ValueError(f"[Part {pid}] Downskin_speed 必须 >= {_MIN_LINE_SPEED_MM_S:g} mm/s。")
        if eff_up in LINE_MELT_STRATEGIES and round(part.upskin_speed_mm_s, SPEED_DECIMALS) <= 0.0:
            raise ValueError(f"[Part {pid}] Upskin_speed 必须 >= {_MIN_LINE_SPEED_MM_S:g} mm/s。")
        if part.thinwall_strategy == "medial" and round(part.thinwall_speed_mm_s, SPEED_DECIMALS) <= 0.0:
            raise ValueError(f"[Part {pid}] Thinwall_speed 必须 >= {_MIN_LINE_SPEED_MM_S:g} mm/s。")

    if any(s in SPOT_MELT_STRATEGIES for s in eff_strategies):
        if part.spot_offset_x_mm < 0.005 or part.spot_order_x < 1:
            raise ValueError(f"[Part {pid}] Spot 模式下 Spot_offset_x >= 0.005 mm 且 Spot_order_x >= 1。")
        if 2 in eff_strategies and (part.spot_offset_y_mm < 0.005 or part.spot_order_y < 1):
            raise ValueError(f"[Part {pid}] Spot-Rect 模式下 Spot_offset_y >= 0.005 mm 且 Spot_order_y >= 1。")
        if 3 in eff_strategies:
            hx_off = float(part.interlayer_offset_x_mm)
            if not hx_off.is_integer() or int(hx_off) not in (0, 1, 2):
                raise ValueError(f"[Part {pid}] Hex 点熔模式下 Interlayer_offset_x 必须为 0/1/2 (AAA/ABAB/ABCABC)，当前为 {hx_off}。")
        if any(d <= 0.0 or d > SUSPICIOUS_DWELL_MAX_S for d in part.spot_dwell_time_s):
            raise ValueError(f"[Part {pid}] Spot_dwell_time 所有值必须在 (0, {SUSPICIOUS_DWELL_MAX_S:g}] s 范围内。")

    if time_decimal_places is not None:
        _require_strict_int("", "Time_decimal_places", time_decimal_places, lo=3, hi=6)

    min_time_res = (10.0 ** (-int(time_decimal_places))) if time_decimal_places is not None else 1e-6
    td_eff = int(time_decimal_places) if time_decimal_places is not None else 6
    may_emit_spots = (
        part.pure_scan_mode != "full_line"
        and (
            any(s in SPOT_MELT_STRATEGIES for s in eff_strategies)
            or part.pure_scan_mode == "full_spot"
            or part.switch_short_vec_control == 1
            or (zoning_on and part.thinwall_strategy in ("spot", "medial"))
        )
    )
    if time_decimal_places is not None and may_emit_spots and part.min_spot_dwell_s < min_time_res - 1e-12:
        raise ValueError(
            f"[Part {pid}] Min_spot_dwell={part.min_spot_dwell_s:g} s 低于时间精度下限 "
            f"10^(-{time_decimal_places})={min_time_res:g} s，将在写出协议时被截断为 0。"
        )
    dwell_floor = max(part.min_spot_dwell_s, min_time_res) - 1e-12

    def _bad_dwell(d: float) -> bool:
        """判断驻留时间是否低于硬件/量化下限、超异常上限，或舍入后退化为 0。"""
        return d < dwell_floor or d > SUSPICIOUS_DWELL_MAX_S or round(d, td_eff) <= 0.0 or round(d, td_eff) < part.min_spot_dwell_s - 1e-9

    if any(s in SPOT_MELT_STRATEGIES for s in eff_strategies) and any(_bad_dwell(d) for d in part.spot_dwell_time_s):
        raise ValueError(f"[Part {pid}] Spot_dwell_time 存在低于硬件最小驻留/时间精度下限或舍入为 0 的驻留值。")
    if zoning_on and part.pure_scan_mode != "full_line":
        eff_down = part.melt_strategy if part.downskin_strategy == 0 else part.downskin_strategy
        eff_up = part.melt_strategy if part.upskin_strategy == 0 else part.upskin_strategy
        if eff_down in SPOT_MELT_STRATEGIES and _bad_dwell(part.downskin_dwell_s):
            raise ValueError(f"[Part {pid}] Downskin_dwell_time={part.downskin_dwell_s:g} s 超出合法驻留范围或舍入后非法。")
        if eff_up in SPOT_MELT_STRATEGIES and _bad_dwell(part.upskin_dwell_s):
            raise ValueError(f"[Part {pid}] Upskin_dwell_time={part.upskin_dwell_s:g} s 超出合法驻留范围或舍入后非法。")
        thinwall_spot_active = (part.thinwall_strategy in ("spot", "medial")) or (part.melt_strategy in SPOT_MELT_STRATEGIES)
        if thinwall_spot_active and _bad_dwell(part.thinwall_dwell_s):
            raise ValueError(f"[Part {pid}] Thinwall_dwell_time={part.thinwall_dwell_s:g} s 超出合法驻留范围或舍入后非法。")
