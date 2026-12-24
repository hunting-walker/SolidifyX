"""SolidifyX v2.0 参数序列化、工艺预设模板、多件 DoE 网格排布及配置校验模块。

功能职责：
    1. 提供 `TEMPLATE_ROWS` 与 `write_template_csv`（标准模板导出）；
    2. 重导出 `PROCESS_PRESETS`、`DEFAULT_PRESET_KEY`、`LEGACY_PRESET_ALIASES`、`resolve_preset_key`
       与 `apply_preset_to_part`（一键切换自适应线扫 / 薄壁晶格 / 蜂窝点熔 / 隔行跳线 / 回形线 / 基础基线）；
    3. 提供 `serialize_project_csv`：将内存中的 `(GlobalConfig, List[PartConfig])` 序列化为带中文注释的
       标准多列 SolidifyX v2.0 `.csv` 配置文件（UTF-8-BOM 编码），保证 GUI 向导与脚本复现一致性；
    4. 提供 `clone_part_as_doe_grid`：将任意源零件复制为 `rows × cols` 正交排布实验矩阵
       （自动切换 `override` 模式计算居中无干涉中心坐标，并按行/列施加 `ΔPower` / `ΔSpeed` 或 `ΔDwell`）；
    5. 提供 `validate_part_config` 统一校验单零件物理参数边界。
"""

from __future__ import annotations

import copy
import math
import os
from typing import List, Optional, Sequence, Tuple

from .config_validation import validate_global_config, validate_part_config
from .csv_presets import (
    DEFAULT_PRESET_KEY,
    LEGACY_PRESET_ALIASES,
    PROCESS_PRESETS,
    TEMPLATE_ROWS,
    apply_preset_to_part,
    resolve_preset_key,
    write_template_csv,
)
from ..utils.io_utils import atomic_write_csv_rows
from ..models import (
    GlobalConfig,
    LINE_MELT_STRATEGIES,
    PartConfig,
    SPOT_MELT_STRATEGIES,
    SUSPICIOUS_DWELL_MAX_S,
    VALID_MELT_STRATEGIES,
)


def _fmt_float_list(vals: Sequence[float]) -> str:
    """将浮点序列格式化为逗号分隔的紧凑十进制字符串（保留至 12 位有效数字）。"""
    return ", ".join(f"{v:.12g}" for v in vals)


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
        ["Base_plate_size_x", "# 基板 X 尺寸 (mm; 仅在 C 列填写)", f"{global_cfg.base_plate_x_mm:.12g}", *blanks],
        ["Base_plate_size_y", "# 基板 Y 尺寸 (mm; 仅在 C 列填写)", f"{global_cfg.base_plate_y_mm:.12g}", *blanks],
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
        ("Part_coordinate_x", lambda p: f"{p.cx_mm:.12g}"),
        ("Part_coordinate_y", lambda p: f"{p.cy_mm:.12g}"),
        ("Sample_size_x", lambda p: f"{p.sample_size_x_mm:.12g}"),
        ("Sample_size_y", lambda p: f"{p.sample_size_y_mm:.12g}"),
        ("Part_layer_start", lambda p: str(p.layer_start)),
        ("Part_layer_end", lambda p: str(p.layer_end)),
        ("Melt_strategy", lambda p: str(p.melt_strategy)),
        ("Line_interlace_mode", lambda p: p.line_interlace_mode),
        ("Pure_scan_mode", lambda p: p.pure_scan_mode),
        ("Power_hatch", lambda p: f"{p.power_hatch_w:.12g}"),
        ("Scan_speed_hatch", lambda p: f"{p.scan_speed_hatch_mm_s:.12g}"),
        ("Line_offset_hatch", lambda p: f"{p.line_offset_hatch_mm:.12g}"),
        ("Line_order_hatch", lambda p: str(p.line_order_hatch)),
        ("Spot_dwell_time", lambda p: _fmt_float_list(p.spot_dwell_time_s)),
        ("Spot_offset_x", lambda p: f"{p.spot_offset_x_mm:.12g}"),
        ("Spot_offset_y", lambda p: f"{p.spot_offset_y_mm:.12g}"),
        ("Spot_order_x", lambda p: str(p.spot_order_x)),
        ("Spot_order_y", lambda p: str(p.spot_order_y)),
        ("Wait_time_before_melt", lambda p: f"{p.wait_before_melt_s:.12g}"),
        ("Wait_time_after_melt", lambda p: f"{p.wait_after_melt_s:.12g}"),
        ("Wait_time_after_round", lambda p: f"{p.wait_after_round_s:.12g}"),
        ("Rotate_angle", lambda p: f"{p.rotate_angle_deg:.12g}"),
        ("Switch_interlayer_rotate", lambda p: str(p.switch_interlayer_rotate)),
        ("Interlayer_rotate_step", lambda p: f"{p.interlayer_rotate_step_deg:.12g}"),
        ("Interlayer_offset_x", lambda p: f"{p.interlayer_offset_x_mm:.12g}"),
        ("Interlayer_offset_y", lambda p: f"{p.interlayer_offset_y_mm:.12g}"),
        ("Switch_contour", lambda p: str(p.switch_contour)),
        ("Power_contour", lambda p: f"{p.power_contour_w:.12g}"),
        ("Scan_speed_contour", lambda p: f"{p.scan_speed_contour_mm_s:.12g}"),
        ("Contour_offset", lambda p: f"{p.contour_offset_mm:.12g}"),
        ("Beam_compensation", lambda p: f"{p.beam_compensation_mm:.12g}"),
        ("Contour_loops", lambda p: str(p.contour_loops)),
        ("Contour_spacing", lambda p: f"{p.contour_spacing_mm:.12g}"),
        ("Contour_hatch_overlap", lambda p: f"{p.contour_hatch_overlap_mm:.12g}"),
        ("Contour_seam_shift", lambda p: str(p.contour_seam_shift)),
        ("Contour_order", lambda p: p.contour_order),
        ("Switch_support", lambda p: str(p.switch_support)),
        ("Power_support", lambda p: f"{p.power_support_w:.12g}"),
        ("Scan_speed_support", lambda p: f"{p.scan_speed_support_mm_s:.12g}"),
        ("Support_mesh_number_x", lambda p: str(p.support_mesh_number_x)),
        ("Support_mesh_number_y", lambda p: str(p.support_mesh_number_y)),
        ("Switch_adaptive_zoning", lambda p: str(p.switch_adaptive_zoning)),
        ("Downskin_layers", lambda p: str(p.downskin_layers)),
        ("Upskin_layers", lambda p: str(p.upskin_layers)),
        ("Overhang_angle_threshold", lambda p: f"{p.overhang_angle_threshold_deg:.12g}"),
        ("Min_skin_width", lambda p: f"{p.min_skin_width_mm:.12g}"),
        ("Thinwall_threshold", lambda p: f"{p.thinwall_threshold_mm:.12g}"),
        ("Zone_overlap", lambda p: f"{p.zone_overlap_mm:.12g}"),
        ("Downskin_power", lambda p: f"{p.downskin_power_w:.12g}"),
        ("Downskin_speed", lambda p: f"{p.downskin_speed_mm_s:.12g}"),
        ("Downskin_strategy", lambda p: str(p.downskin_strategy)),
        ("Downskin_dwell_time", lambda p: f"{p.downskin_dwell_s:.12g}"),
        ("Upskin_power", lambda p: f"{p.upskin_power_w:.12g}"),
        ("Upskin_speed", lambda p: f"{p.upskin_speed_mm_s:.12g}"),
        ("Upskin_strategy", lambda p: str(p.upskin_strategy)),
        ("Upskin_dwell_time", lambda p: f"{p.upskin_dwell_s:.12g}"),
        ("Thinwall_power", lambda p: f"{p.thinwall_power_w:.12g}"),
        ("Thinwall_speed", lambda p: f"{p.thinwall_speed_mm_s:.12g}"),
        ("Thinwall_strategy", lambda p: p.thinwall_strategy),
        ("Thinwall_dwell_time", lambda p: f"{p.thinwall_dwell_s:.12g}"),
        ("Core_combine_layers", lambda p: str(p.core_combine_layers)),
        ("Switch_island_partition", lambda p: str(p.switch_island_partition)),
        ("Island_size", lambda p: f"{p.island_size_mm:.12g}"),
        ("Island_min_area_ratio", lambda p: f"{p.island_min_area_ratio:.12g}"),
        ("Switch_monotone_decomp", lambda p: str(p.switch_monotone_decomp)),
        ("Switch_tsp_sort", lambda p: str(p.switch_tsp_sort)),
        ("Switch_upwind_sort", lambda p: str(p.switch_upwind_sort)),
        ("Gas_flow_angle", lambda p: f"{p.gas_flow_angle_deg:.12g}"),
        ("Jump_speed_estimate", lambda p: f"{p.jump_speed_estimate_mm_s:.12g}"),
        ("Switch_short_vec_control", lambda p: str(p.switch_short_vec_control)),
        ("Short_vec_min_len", lambda p: f"{p.short_vec_min_len_mm:.12g}"),
        ("Short_vec_crit_len", lambda p: f"{p.short_vec_crit_len_mm:.12g}"),
        ("Short_vec_min_power_ratio", lambda p: f"{p.short_vec_min_power_ratio:.12g}"),
        ("Thermal_relax_time", lambda p: f"{p.thermal_relax_time_s:.12g}"),
        ("Min_spot_dwell", lambda p: f"{p.min_spot_dwell_s:.12g}"),
        ("Export_editable_vectors", lambda p: p.export_editable_vectors),
        ("Override_rules_path", lambda p: p.override_rules_path),
        ("Switch_create_animation", lambda p: str(p.switch_create_animation)),
        ("Scan_offset_visualize", lambda p: f"{p.scan_offset_visualize_mm:.12g}"),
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

    return atomic_write_csv_rows(abs_out, all_rows, encoding="utf-8-sig")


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

    if int(rows) < 1 or int(cols) < 1:
        raise ValueError(f"DoE 矩阵行列数必须 >= 1（当前 rows={rows}, cols={cols}）。")
    r_cnt, c_cnt = int(rows), int(cols)
    if footprint_size_xy_mm is not None:
        w_mm, h_mm = footprint_size_xy_mm
    elif source_part.geometry_source == "rect":
        from ..geometry.layout import build_rect_footprint

        fp = build_rect_footprint(source_part)
        bxmin, bymin, bxmax, bymax = fp.bounds
        w_mm, h_mm = bxmax - bxmin, bymax - bymin
    else:
        w_mm, h_mm = (source_part.sample_size_x_mm, source_part.sample_size_y_mm)
    pitch_x = max(w_mm, 0.5) + max(gap_x_mm, 0.0)
    pitch_y = max(h_mm, 0.5) + max(gap_y_mm, 0.0)

    # 基板坐标按居中阵列公式对称布置；行方向递增功率，列方向递增速度或点熔驻留时间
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
