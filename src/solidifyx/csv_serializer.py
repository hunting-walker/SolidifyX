"""SolidifyX v2.0 参数序列化、工艺预设模板、多件 DoE 网格排布及配置校验模块。

功能职责：
    1. 提供 `TEMPLATE_ROWS` 与 `write_template_csv`（标准模板导出）；
    2. 提供 `PROCESS_PRESETS` 与 `apply_preset_to_part`（一键应用 Scheme B / 薄壁晶格 / 点熔机理 / 基线预设）；
    3. 提供 `serialize_project_csv`：将内存中的 `(GlobalConfig, List[PartConfig])` 序列化为带中文注释的
       标准多列 SolidifyX v2.0 `.csv` 配置文件（UTF-8-BOM 编码），保证 GUI 向导与脚本复现一致性；
    4. 提供 `clone_part_as_doe_grid`：将任意源零件复制为 `rows × cols` 正交排布实验矩阵
       （自动切换 `override` 模式计算居中无干涉中心坐标，并按行/列施加 `ΔPower` / `ΔSpeed` 或 `ΔDwell`）；
    5. 提供 `validate_part_config` 统一校验单零件物理参数边界。
"""

from __future__ import annotations

import copy
import csv
import math
import os
from typing import Dict, List, Optional, Sequence, Tuple

from .csv_presets import (
    PROCESS_PRESETS,
    TEMPLATE_ROWS,
    apply_preset_to_part,
    write_template_csv,
)
from .models import (
    GlobalConfig,
    LINE_MELT_STRATEGIES,
    PartConfig,
    SPOT_MELT_STRATEGIES,
    SUSPICIOUS_DWELL_MAX_S,
    VALID_MELT_STRATEGIES,
)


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


def _require_finite(pid: int, csv_key: str, val: float) -> None:
    if not isinstance(val, (int, float)) or not math.isfinite(float(val)):
        raise ValueError(f"[Part {pid}] {csv_key}={val} 必须为有限数值（不可为 NaN/Inf）。")


def validate_global_config(global_cfg: GlobalConfig) -> None:
    """校验全局设备、基板与层间等待参数边界。"""
    if not math.isfinite(global_cfg.base_plate_x_mm) or global_cfg.base_plate_x_mm <= 0.0:
        raise ValueError("Base_plate_size_x 必须为大于 0 的有限数值。")
    if not math.isfinite(global_cfg.base_plate_y_mm) or global_cfg.base_plate_y_mm <= 0.0:
        raise ValueError("Base_plate_size_y 必须为大于 0 的有限数值。")
    if not global_cfg.layer_thickness_um or any(
        not math.isfinite(t) or t <= 0.0 for t in global_cfg.layer_thickness_um
    ):
        raise ValueError("Layer_thickness 所有值必须大于 0 um。")
    if any(not math.isfinite(w) or w < 0.0 for w in global_cfg.wait_before_layer_s):
        raise ValueError("Wait_time_before_layer 所有值必须 >= 0。")
    if any(not math.isfinite(w) or w < 0.0 for w in global_cfg.wait_after_layer_s):
        raise ValueError("Wait_time_after_layer 所有值必须 >= 0。")
    if not (3 <= int(global_cfg.time_decimal_places) <= 6):
        raise ValueError(f"Time_decimal_places={global_cfg.time_decimal_places} 无效，必须在 3~6 之间。")
    if int(global_cfg.visualize_max_dpi) < 72:
        raise ValueError("Visualize_max_dpi 必须 >= 72。")


def validate_part_config(
    part: PartConfig,
    time_decimal_places: Optional[int] = None,
) -> None:
    """校验单个零件参数的物理合法性，发现错误时直接抛出描述性异常。"""
    pid = part.part_id
    if pid < 1:
        raise ValueError(f"[Part {pid}] Parts_No 必须为 >= 1 的正整数。")
    if not (1 <= int(part.laser_no) <= 4):
        raise ValueError(f"[Part {pid}] Laser_No={part.laser_no} 无效，必须在 1~4 之间。")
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

    if part.min_spot_dwell_s <= 0.0:
        raise ValueError(f"[Part {pid}] Min_spot_dwell 必须 > 0（当前为 {part.min_spot_dwell_s}）。")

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

    if any(eid < 0 for eid in part.support_entity_ids):
        raise ValueError(f"[Part {pid}] Support_entity_ids 中不能包含负数 ID。")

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

    eff_strategies = {part.melt_strategy}
    if part.geometry_source == "cli" and part.switch_adaptive_zoning == 1:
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

    if any(s in LINE_MELT_STRATEGIES for s in eff_strategies):
        if part.line_offset_hatch_mm <= 0.0 or part.line_order_hatch < 1:
            raise ValueError(f"[Part {pid}] Line 模式下 Line_offset_hatch > 0 且 Line_order_hatch >= 1。")
        if part.scan_speed_hatch_mm_s <= 0.0:
            raise ValueError(f"[Part {pid}] Scan_speed_hatch 必须 > 0。")
    if any(s in SPOT_MELT_STRATEGIES for s in eff_strategies):
        if part.spot_offset_x_mm <= 0.0 or part.spot_order_x < 1:
            raise ValueError(f"[Part {pid}] Spot 模式下 Spot_offset_x > 0 且 Spot_order_x >= 1。")
        if 2 in eff_strategies and (part.spot_offset_y_mm <= 0.0 or part.spot_order_y < 1):
            raise ValueError(f"[Part {pid}] Spot-Rect 模式下 Spot_offset_y > 0 且 Spot_order_y >= 1。")
        if any(d <= 0.0 for d in part.spot_dwell_time_s):
            raise ValueError(f"[Part {pid}] Spot_dwell_time 所有值必须 > 0。")

    if part.switch_contour == 1 and part.scan_speed_contour_mm_s <= 0.0:
        raise ValueError(f"[Part {pid}] 开启轮廓时 Scan_speed_contour 必须 > 0。")
    has_support = (part.switch_support == 1) or (
        part.geometry_source == "cli"
        and (bool(part.support_cli_file_path.strip()) or len(part.support_entity_ids) > 0)
    )
    if has_support and part.scan_speed_support_mm_s <= 0.0:
        raise ValueError(f"[Part {pid}] 存在支撑扫描时 Scan_speed_support 必须 > 0。")

    if time_decimal_places is not None:
        if not (3 <= int(time_decimal_places) <= 6):
            raise ValueError(f"Time_decimal_places={time_decimal_places} 无效，必须在 3~6 之间。")
        min_time_res = 10.0 ** (-int(time_decimal_places))
        may_emit_spots = (
            part.pure_scan_mode != "full_line"
            and (
                any(s in SPOT_MELT_STRATEGIES for s in eff_strategies)
                or part.pure_scan_mode == "full_spot"
                or part.switch_short_vec_control == 1
                or (part.geometry_source == "cli" and part.switch_adaptive_zoning == 1 and part.thinwall_strategy == "spot")
            )
        )
        if may_emit_spots and part.min_spot_dwell_s < min_time_res - 1e-12:
            raise ValueError(
                f"[Part {pid}] Min_spot_dwell={part.min_spot_dwell_s:g} s 低于时间精度下限 "
                f"10^(-{time_decimal_places})={min_time_res:g} s，将在写出协议时被截断为 0。"
            )
        if any(s in SPOT_MELT_STRATEGIES for s in eff_strategies) and any(
            d < min_time_res - 1e-12 for d in part.spot_dwell_time_s
        ):
            raise ValueError(
                f"[Part {pid}] Spot_dwell_time 存在低于时间精度下限 {min_time_res:g} s 的驻留值。"
            )


def _fmt_float_list(vals: Sequence[float]) -> str:
    return ", ".join(f"{v:g}" for v in vals)


def serialize_project_csv(
    global_cfg: GlobalConfig,
    parts: Sequence[PartConfig],
    out_csv_path: str,
) -> str:
    """将 `(GlobalConfig, List[PartConfig])` 序列化为标准带注释 SolidifyX v2.0 CSV 文件。"""
    if not parts:
        raise ValueError("无法序列化空零件列表，请至少配置 1 个零件。")
    expected_ids = list(range(1, len(parts) + 1))
    actual_ids = [p.part_id for p in parts]
    if actual_ids != expected_ids:
        raise ValueError(
            f"零件编号列表 {actual_ids} 不符合协议要求：必须从 1 起连续递增 {expected_ids}。"
        )
    validate_global_config(global_cfg)
    for part in parts:
        validate_part_config(part, time_decimal_places=global_cfg.time_decimal_places)

    abs_out = os.path.abspath(out_csv_path)
    os.makedirs(os.path.dirname(abs_out), exist_ok=True)
    n_parts = len(parts)
    blanks = [""] * max(0, n_parts - 1)

    global_rows = [
        ["Base_plate_size_x", "# 基板 X 尺寸 (mm; 仅在 C 列填写)", f"{global_cfg.base_plate_x_mm:g}", *blanks],
        ["Base_plate_size_y", "# 基板 Y 尺寸 (mm; 仅在 C 列填写)", f"{global_cfg.base_plate_y_mm:g}", *blanks],
        ["Layer_thickness", "# 名义层厚 (um; CLI 模式优先由图层 Z 差推导)", _fmt_float_list(global_cfg.layer_thickness_um), *blanks],
        ["Wait_time_before_layer", "# 每层前等待时间 (s; C 列全局)", _fmt_float_list(global_cfg.wait_before_layer_s), *blanks],
        ["Wait_time_after_layer", "# 每层后等待时间 (s; C 列全局)", _fmt_float_list(global_cfg.wait_after_layer_s), *blanks],
        ["Time_decimal_places", "# 第 6~8 列时间精度小数位 (3~6, 默认 6)", str(global_cfg.time_decimal_places), *blanks],
        ["Empty_layer_policy", "# 空层保护策略: placeholder | error", global_cfg.empty_layer_policy, *blanks],
        ["Visualize_max_dpi", "# 离线可视化最大 DPI (C 列全局)", str(global_cfg.visualize_max_dpi), *blanks],
    ]

    comment_map = {row[0]: row[1] for row in TEMPLATE_ROWS}
    part_rows_spec = [
        ("Parts_No", lambda p: str(p.part_id)),
        ("Laser_No", lambda p: str(p.laser_no)),
        ("Geometry_source", lambda p: p.geometry_source),
        ("Cli_file_path", lambda p: p.cli_file_path),
        ("Support_cli_file_path", lambda p: p.support_cli_file_path),
        ("Support_entity_ids", lambda p: ",".join(str(x) for x in p.support_entity_ids)),
        ("Coordinate_mode", lambda p: p.coordinate_mode),
        ("Part_coordinate_x", lambda p: f"{p.cx_mm:g}"),
        ("Part_coordinate_y", lambda p: f"{p.cy_mm:g}"),
        ("Sample_size_x", lambda p: f"{p.sample_size_x_mm:g}"),
        ("Sample_size_y", lambda p: f"{p.sample_size_y_mm:g}"),
        ("Part_layer_start", lambda p: str(p.layer_start)),
        ("Part_layer_end", lambda p: str(p.layer_end)),
        ("Melt_strategy", lambda p: str(p.melt_strategy)),
        ("Line_interlace_mode", lambda p: p.line_interlace_mode),
        ("Pure_scan_mode", lambda p: p.pure_scan_mode),
        ("Power_hatch", lambda p: f"{p.power_hatch_w:g}"),
        ("Scan_speed_hatch", lambda p: f"{p.scan_speed_hatch_mm_s:g}"),
        ("Line_offset_hatch", lambda p: f"{p.line_offset_hatch_mm:g}"),
        ("Line_order_hatch", lambda p: str(p.line_order_hatch)),
        ("Spot_dwell_time", lambda p: _fmt_float_list(p.spot_dwell_time_s)),
        ("Spot_offset_x", lambda p: f"{p.spot_offset_x_mm:g}"),
        ("Spot_offset_y", lambda p: f"{p.spot_offset_y_mm:g}"),
        ("Spot_order_x", lambda p: str(p.spot_order_x)),
        ("Spot_order_y", lambda p: str(p.spot_order_y)),
        ("Wait_time_before_melt", lambda p: f"{p.wait_before_melt_s:g}"),
        ("Wait_time_after_melt", lambda p: f"{p.wait_after_melt_s:g}"),
        ("Wait_time_after_round", lambda p: f"{p.wait_after_round_s:g}"),
        ("Rotate_angle", lambda p: f"{p.rotate_angle_deg:g}"),
        ("Switch_interlayer_rotate", lambda p: str(p.switch_interlayer_rotate)),
        ("Interlayer_rotate_step", lambda p: f"{p.interlayer_rotate_step_deg:g}"),
        ("Interlayer_offset_x", lambda p: f"{p.interlayer_offset_x_mm:g}"),
        ("Interlayer_offset_y", lambda p: f"{p.interlayer_offset_y_mm:g}"),
        ("Switch_contour", lambda p: str(p.switch_contour)),
        ("Power_contour", lambda p: f"{p.power_contour_w:g}"),
        ("Scan_speed_contour", lambda p: f"{p.scan_speed_contour_mm_s:g}"),
        ("Contour_offset", lambda p: f"{p.contour_offset_mm:g}"),
        ("Beam_compensation", lambda p: f"{p.beam_compensation_mm:g}"),
        ("Contour_loops", lambda p: str(p.contour_loops)),
        ("Contour_spacing", lambda p: f"{p.contour_spacing_mm:g}"),
        ("Contour_hatch_overlap", lambda p: f"{p.contour_hatch_overlap_mm:g}"),
        ("Contour_seam_shift", lambda p: str(p.contour_seam_shift)),
        ("Contour_order", lambda p: p.contour_order),
        ("Switch_support", lambda p: str(p.switch_support)),
        ("Power_support", lambda p: f"{p.power_support_w:g}"),
        ("Scan_speed_support", lambda p: f"{p.scan_speed_support_mm_s:g}"),
        ("Support_mesh_number_x", lambda p: str(p.support_mesh_number_x)),
        ("Support_mesh_number_y", lambda p: str(p.support_mesh_number_y)),
        ("Switch_adaptive_zoning", lambda p: str(p.switch_adaptive_zoning)),
        ("Downskin_layers", lambda p: str(p.downskin_layers)),
        ("Upskin_layers", lambda p: str(p.upskin_layers)),
        ("Overhang_angle_threshold", lambda p: f"{p.overhang_angle_threshold_deg:g}"),
        ("Min_skin_width", lambda p: f"{p.min_skin_width_mm:g}"),
        ("Thinwall_threshold", lambda p: f"{p.thinwall_threshold_mm:g}"),
        ("Zone_overlap", lambda p: f"{p.zone_overlap_mm:g}"),
        ("Downskin_power", lambda p: f"{p.downskin_power_w:g}"),
        ("Downskin_speed", lambda p: f"{p.downskin_speed_mm_s:g}"),
        ("Downskin_strategy", lambda p: str(p.downskin_strategy)),
        ("Downskin_dwell_time", lambda p: f"{p.downskin_dwell_s:g}"),
        ("Upskin_power", lambda p: f"{p.upskin_power_w:g}"),
        ("Upskin_speed", lambda p: f"{p.upskin_speed_mm_s:g}"),
        ("Upskin_strategy", lambda p: str(p.upskin_strategy)),
        ("Upskin_dwell_time", lambda p: f"{p.upskin_dwell_s:g}"),
        ("Thinwall_power", lambda p: f"{p.thinwall_power_w:g}"),
        ("Thinwall_speed", lambda p: f"{p.thinwall_speed_mm_s:g}"),
        ("Thinwall_strategy", lambda p: p.thinwall_strategy),
        ("Thinwall_dwell_time", lambda p: f"{p.thinwall_dwell_s:g}"),
        ("Core_combine_layers", lambda p: str(p.core_combine_layers)),
        ("Switch_island_partition", lambda p: str(p.switch_island_partition)),
        ("Island_size", lambda p: f"{p.island_size_mm:g}"),
        ("Island_min_area_ratio", lambda p: f"{p.island_min_area_ratio:g}"),
        ("Switch_monotone_decomp", lambda p: str(p.switch_monotone_decomp)),
        ("Switch_tsp_sort", lambda p: str(p.switch_tsp_sort)),
        ("Switch_upwind_sort", lambda p: str(p.switch_upwind_sort)),
        ("Gas_flow_angle", lambda p: f"{p.gas_flow_angle_deg:g}"),
        ("Jump_speed_estimate", lambda p: f"{p.jump_speed_estimate_mm_s:g}"),
        ("Switch_short_vec_control", lambda p: str(p.switch_short_vec_control)),
        ("Short_vec_min_len", lambda p: f"{p.short_vec_min_len_mm:g}"),
        ("Short_vec_crit_len", lambda p: f"{p.short_vec_crit_len_mm:g}"),
        ("Short_vec_min_power_ratio", lambda p: f"{p.short_vec_min_power_ratio:g}"),
        ("Thermal_relax_time", lambda p: f"{p.thermal_relax_time_s:g}"),
        ("Min_spot_dwell", lambda p: f"{p.min_spot_dwell_s:.6f}"),
        ("Export_editable_vectors", lambda p: p.export_editable_vectors),
        ("Override_rules_path", lambda p: p.override_rules_path),
        ("Switch_create_animation", lambda p: str(p.switch_create_animation)),
        ("Scan_offset_visualize", lambda p: f"{p.scan_offset_visualize_mm:g}"),
        ("Spot_per_frame_visualize", lambda p: str(p.spot_per_frame_visualize)),
        ("Switch_create_contour_view", lambda p: str(p.switch_create_contour_view)),
        ("Switch_create_support_view", lambda p: str(p.switch_create_support_view)),
        ("Switch_create_3d_html", lambda p: str(p.switch_create_3d_html)),
        ("Switch_create_zone_view", lambda p: str(p.switch_create_zone_view)),
        ("Switch_create_jump_view", lambda p: str(p.switch_create_jump_view)),
        ("Switch_create_vector_id_view", lambda p: str(p.switch_create_vector_id_view)),
        ("Switch_create_local spatial view", lambda p: str(p.switch_create_local_view)),
    ]

    all_rows = list(global_rows)
    for key, getter in part_rows_spec:
        all_rows.append([key, comment_map.get(key, f"# {key}"), *[getter(p) for p in parts]])

    with open(abs_out, "w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerows(all_rows)
    return abs_out


def clone_part_as_doe_grid(
    source_part: PartConfig,
    rows: int,
    cols: int,
    gap_x_mm: float = 5.0,
    gap_y_mm: float = 5.0,
    delta_power_row_w: float = 0.0,
    delta_speed_col: float = 0.0,
    start_part_id: int = 1,
    footprint_size_xy_mm: Optional[Tuple[float, float]] = None,
) -> List[PartConfig]:
    """将源零件按 `rows × cols` 居中阵列克隆并生成正交工艺试验（DoE）矩阵。"""
    for lbl, val in (
        ("gap_x_mm", gap_x_mm),
        ("gap_y_mm", gap_y_mm),
        ("delta_power_row_w", delta_power_row_w),
        ("delta_speed_col", delta_speed_col),
    ):
        if not math.isfinite(float(val)):
            raise ValueError(f"DoE 参数 {lbl}={val} 必须为有限数值。")

    is_line = source_part.melt_strategy in LINE_MELT_STRATEGIES
    if not is_line and abs(float(delta_speed_col)) > 1.0:
        raise ValueError(
            f"点熔模式（Melt_strategy={source_part.melt_strategy}）DoE 列步长单位为秒 (s)，"
            f"当前 ΔDwell={delta_speed_col:g} s 超出安全范围（建议 0.0002~0.002 s），已拦截以防误加百秒驻留。"
        )

    r_cnt, c_cnt = max(1, int(rows)), max(1, int(cols))
    w_mm, h_mm = footprint_size_xy_mm or (source_part.sample_size_x_mm, source_part.sample_size_y_mm)
    pitch_x = max(w_mm, 0.5) + max(gap_x_mm, 0.0)
    pitch_y = max(h_mm, 0.5) + max(gap_y_mm, 0.0)

    out: List[PartConfig] = []
    next_id = start_part_id
    for r in range(r_cnt):
        for c in range(c_cnt):
            p = copy.deepcopy(source_part)
            p.part_id = next_id
            next_id += 1
            p.coordinate_mode = "override"
            p.cx_mm = round((c - (c_cnt - 1) / 2.0) * pitch_x, 3)
            p.cy_mm = round(((r_cnt - 1) / 2.0 - r) * pitch_y, 3)
            p.power_hatch_w = max(0.0, round(p.power_hatch_w + r * delta_power_row_w, 3))
            if is_line:
                p.scan_speed_hatch_mm_s = max(1.0, round(p.scan_speed_hatch_mm_s + c * delta_speed_col, 3))
            else:
                dwells = [
                    max(p.min_spot_dwell_s, round(d + c * delta_speed_col, 6)) for d in p.spot_dwell_time_s
                ]
                if any(d > SUSPICIOUS_DWELL_MAX_S for d in dwells):
                    raise ValueError(
                        f"点熔 DoE 生成驻留时间 {dwells} s 超过安全阈值 {SUSPICIOUS_DWELL_MAX_S} s，请检查步长单位是否为秒 (s)。"
                    )
                p.spot_dwell_time_s = dwells
            out.append(p)
    return out
