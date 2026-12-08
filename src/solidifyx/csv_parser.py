"""SolidifyX v2.0 配置参数表（CSV）解析、合法性校验与模板生成器。

功能职责：
    1. 解析沿用 v1.0 列式多零件布局的 CSV 参数表（第 1 列键名、第 2 列说明、第 3 列起为各零件参数）；
    2. 向下 100% 兼容 `Ref/SolidifyX_v1.0/SolidifyX_v1.0.csv`（缺省 `Geometry_source` 自动回落为 `"rect"`）；
    3. 支持将相对路径的 `Cli_file_path` / `Support_cli_file_path` 自动相对于 CSV 所在目录解析为绝对路径；
    4. 提供 `parse_layer_selection` 解析科研中间层导出范围（如 `"0"` / `"all"` / `"1-5,10,20"`）。

物理量纲与坐标系约定：
    - 基板尺寸与零件中心坐标 `(cx_mm, cy_mm)` 均为基板全局坐标（mm）；
    - 层厚为微米（um），速度为 `mm/s`，功率为 `W`，时间类字段为秒（s）。
"""

from __future__ import annotations

import csv
import math
import os
from typing import Dict, List, Optional, Set, Tuple

from .csv_serializer import (
    TEMPLATE_ROWS,
    serialize_project_csv,
    validate_global_config,
    validate_part_config,
    write_template_csv,
)
from .models import (
    ContourOrder, CoordinateMode, DEFAULT_TIME_DECIMALS, EmptyLayerPolicy,
    GeometrySource, GlobalConfig, LineInterlaceMode, PartConfig, PureScanMode,
    ThinwallStrategy,
)


def _is_finite(value: float) -> bool:
    """判断输入是否可转为有限浮点数（排除 NaN 与 Inf）。"""
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


_PATH_KEYS = {"Cli_file_path", "Support_cli_file_path", "Override_rules_path"}


def _strip_comment(cell: str) -> str:
    """剥离单元格内 `#` 之后的行内注释文本。"""
    return cell.split("#", 1)[0].strip()


def _get_val(raw_data: Dict[str, List[str]], key: str, idx: int, default: str = "") -> str:
    """安全读取指定键与零件列索引的字符串值，空单元格返回默认值。"""
    if key in raw_data and idx < len(raw_data[key]):
        val = raw_data[key][idx].strip()
        return val if val else str(default)
    return str(default)


def _get_float(raw_data: Dict[str, List[str]], key: str, idx: int, default: float) -> float:
    """读取并校验单个浮点配置项，非法数字抛出清晰中文错误信息。"""
    raw = _get_val(raw_data, key, idx, str(default))
    try:
        val = float(raw)
    except ValueError as exc:
        raise ValueError(f"参数 '{key}' 值 '{raw}' 不是合法浮点数。") from exc
    if not math.isfinite(val):
        raise ValueError(f"参数 '{key}' 值 '{raw}' 必须为有限数值。")
    return val


def _get_int(raw_data: Dict[str, List[str]], key: str, idx: int, default: int) -> int:
    """读取并校验整数配置项（兼容 Excel 导出的 `'1.0'` 形式）。"""
    raw = _get_val(raw_data, key, idx, str(default))
    try:
        fval = float(raw)
    except ValueError as exc:
        raise ValueError(f"参数 '{key}' 值 '{raw}' 不是合法整数。") from exc
    if not math.isfinite(fval) or abs(fval - round(fval)) > 1e-6:
        raise ValueError(f"参数 '{key}' 值 '{raw}' 必须为整数。")
    return int(round(fval))


def _parse_float_list(
    raw_data: Dict[str, List[str]], key: str, idx: int, default_val: float
) -> List[float]:
    """解析逗号分隔的逐层变参数列表（如层厚、层间等待、逐层点熔驻留时间）。"""
    if key not in raw_data or idx >= len(raw_data[key]):
        return [float(default_val)]
    raw_str = raw_data[key][idx].replace('"', "").strip()
    if not raw_str:
        return [float(default_val)]
    tokens = [tok.strip() for tok in raw_str.split(",") if tok.strip()]
    if not tokens:
        return [float(default_val)]
    out: List[float] = []
    for tok in tokens:
        try:
            val = float(tok)
        except ValueError as exc:
            raise ValueError(f"参数 '{key}' 列表中包含非法数字 '{tok}'。") from exc
        if not math.isfinite(val):
            raise ValueError(f"参数 '{key}' 列表中包含非有限数值 '{tok}'。")
        out.append(val)
    return out


def _parse_int_list(raw_data: Dict[str, List[str]], key: str, idx: int) -> List[int]:
    """解析逗号或分号分隔的整数 ID 列表（如单文件 CLI 的 Support_entity_ids）。"""
    if key not in raw_data or idx >= len(raw_data[key]):
        return []
    raw_str = raw_data[key][idx].replace('"', "").replace(";", ",").strip()
    if not raw_str:
        return []
    tokens = [tok.strip() for tok in raw_str.split(",") if tok.strip()]
    out: List[int] = []
    for tok in tokens:
        try:
            fval = float(tok)
            if not math.isfinite(fval) or not fval.is_integer():
                raise ValueError(f"非整数 ID '{tok}'")
            out.append(int(fval))
        except ValueError as exc:
            raise ValueError(f"参数 '{key}' 列表中包含非法整数 '{tok}'。") from exc
    return out


def _resolve_optional_path(raw_path: str, base_dir: str) -> str:
    """将 CSV 中的相对路径按 CSV 所在目录解析为绝对路径；空字符串保持为空。"""
    cleaned = raw_path.replace('"', "").strip()
    if not cleaned:
        return ""
    if os.path.isabs(cleaned):
        return os.path.normpath(cleaned)
    return os.path.normpath(os.path.join(base_dir, cleaned))


def _normalize_geometry_source(raw: str, part_id: int) -> GeometrySource:
    """标准化零件几何源模式（仅允许 `cli` 或 `rect`）。"""
    s = raw.strip().lower()
    if s in ("cli", "magics"):
        return "cli"
    if s in ("rect", "rectangle", ""):
        return "rect"
    raise ValueError(
        f"[Part {part_id}] Geometry_source='{raw}' 无效，仅支持 'cli' 或 'rect'。"
    )


def _normalize_coord_mode(raw: str, part_id: int) -> CoordinateMode:
    """标准化基板坐标系映射方式。"""
    s = raw.strip().lower()
    if s in ("keep_magics", "keep", "magics", ""):
        return "keep_magics"
    if s in ("override", "csv", "manual"):
        return "override"
    raise ValueError(
        f"[Part {part_id}] Coordinate_mode='{raw}' 无效，仅支持 'keep_magics' 或 'override'。"
    )


def _normalize_contour_order(raw: str, part_id: int) -> ContourOrder:
    """标准化轮廓与内部填充的执行顺序。"""
    s = raw.strip().lower()
    if s in ("before_hatch", "before", ""):
        return "before_hatch"
    if s in ("after_hatch", "after"):
        return "after_hatch"
    raise ValueError(
        f"[Part {part_id}] Contour_order='{raw}' 无效，仅支持 'before_hatch' 或 'after_hatch'。"
    )


def _normalize_empty_policy(raw: str) -> EmptyLayerPolicy:
    """标准化空层防呆策略。"""
    s = raw.strip().lower()
    if s in ("placeholder", "safe", ""):
        return "placeholder"
    if s in ("error", "strict", "fail"):
        return "error"
    raise ValueError(
        f"Empty_layer_policy='{raw}' 无效，仅支持 'placeholder' 或 'error'。"
    )


def _normalize_thinwall_strategy(raw: str, part_id: int) -> ThinwallStrategy:
    """标准化薄壁填充策略（`medial` 中轴扫描或 `spot` 点熔）。"""
    s = raw.strip().lower()
    if s in ("medial", "line", "axis", ""):
        return "medial"
    if s in ("spot", "point"):
        return "spot"
    raise ValueError(f"[Part {part_id}] Thinwall_strategy='{raw}' 无效，仅支持 'medial' 或 'spot'。")


def _normalize_interlace_mode(raw: str, part_id: int) -> LineInterlaceMode:
    """标准化隔行线扫轮次排布方式（`sequential` 顺序或 `halving` 对半插空）。"""
    s = raw.strip().lower()
    if s in ("sequential", "seq", ""):
        return "sequential"
    if s in ("halving", "bit_reversal", "max_gap"):
        return "halving"
    raise ValueError(f"[Part {part_id}] Line_interlace_mode='{raw}' 无效，仅支持 'sequential' 或 'halving'。")


def _normalize_pure_scan_mode(raw: str, part_id: int) -> PureScanMode:
    """标准化扫描纯度约束（`adaptive` / `full_spot` / `full_line`）。"""
    s = raw.strip().lower()
    if s in ("adaptive", "mixed", ""):
        return "adaptive"
    if s in ("full_spot", "spot_only"):
        return "full_spot"
    if s in ("full_line", "line_only"):
        return "full_line"
    raise ValueError(f"[Part {part_id}] Pure_scan_mode='{raw}' 无效，仅支持 'adaptive' / 'full_spot' / 'full_line'。")


def parse_layer_selection(spec: str, start_layer: int, end_layer: int) -> Set[int]:
    """解析可编辑轨迹 CSV 导出层区间表达式。

    支持语法：
        - `"0"` / `""` / `"none"`: 不导出任何层；
        - `"all"`: 导出 `[start_layer, end_layer]` 全部层；
        - `"1-5,10,20"`: 导出指定单层或闭区间并集（自动裁剪至有效层范围）。

    参数：
        spec: CSV 中 `Export_editable_vectors` 的配置字符串。
        start_layer: 零件有效起始层号（含支撑）。
        end_layer: 零件有效终止层号。

    返回：
        需要导出 `_vectors.csv` 的全局整数层号集合。
    """
    cleaned = spec.replace('"', "").strip().lower()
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
                lo = int(float(bounds[0].strip()))
                hi = int(float(bounds[1].strip()))
            except ValueError as exc:
                raise ValueError(f"无效的层区间表达式 '{tok}'。") from exc
            if hi < lo:
                lo, hi = hi, lo
            for lyr in range(max(lo, start_layer), min(hi, end_layer) + 1):
                selected.add(lyr)
        else:
            try:
                lyr = int(float(tok))
            except ValueError as exc:
                raise ValueError(f"无效的层号 '{tok}'。") from exc
            if start_layer <= lyr <= end_layer:
                selected.add(lyr)
    return selected


def _validate_part_config(part: PartConfig, time_decimal_places: Optional[int] = None) -> None:
    """兼容转发至 `csv_serializer.validate_part_config`。"""
    validate_part_config(part, time_decimal_places=time_decimal_places)


def parse_csv_config(csv_path: str) -> Tuple[GlobalConfig, List[PartConfig]]:
    """解析 SolidifyX v2.0（及 v1.0 兼容）参数 CSV 文件。

    参数：
        csv_path: CSV 配置文件路径（支持 UTF-8 / UTF-8-BOM 编码）。

    返回：
        `(GlobalConfig, List[PartConfig])` 二元组；相对路径形式的 CLI 文件路径已解析为绝对路径。

    异常：
        FileNotFoundError: 找不到目标 CSV 文件时抛出。
        ValueError: 缺少必要键或参数超出物理/协议允许范围时抛出。
    """
    if not os.path.exists(csv_path):
        raise FileNotFoundError(f"未找到 CSV 配置文件: {csv_path}")

    csv_dir = os.path.dirname(os.path.abspath(csv_path))
    raw_data: Dict[str, List[str]] = {}

    with open(csv_path, "r", encoding="utf-8-sig", errors="ignore") as f:
        reader = csv.reader(f)
        for row in reader:
            if len(row) < 2:
                continue
            key = row[0].strip()
            if not key or key.startswith("#"):
                continue
            if key in _PATH_KEYS:
                raw_data[key] = [cell.strip() for cell in row[2:]]
            else:
                raw_data[key] = [_strip_comment(cell) for cell in row[2:]]

    if "Parts_No" not in raw_data:
        raise ValueError("CSV 缺少必需行 'Parts_No'。")

    valid_cols = [i for i, val in enumerate(raw_data["Parts_No"]) if val.strip()]
    if not valid_cols:
        raise ValueError("CSV 行 'Parts_No' 中未配置任何有效零件列。")

    time_decimals = _get_int(raw_data, "Time_decimal_places", 0, DEFAULT_TIME_DECIMALS)
    if not (3 <= time_decimals <= 6):
        raise ValueError(f"Time_decimal_places={time_decimals} 无效，必须在 3~6 之间。")

    global_cfg = GlobalConfig(
        base_plate_x_mm=_get_float(raw_data, "Base_plate_size_x", 0, 50.0),
        base_plate_y_mm=_get_float(raw_data, "Base_plate_size_y", 0, 50.0),
        layer_thickness_um=_parse_float_list(raw_data, "Layer_thickness", 0, 30.0),
        wait_before_layer_s=_parse_float_list(raw_data, "Wait_time_before_layer", 0, 0.0),
        wait_after_layer_s=_parse_float_list(raw_data, "Wait_time_after_layer", 0, 5.0),
        time_decimal_places=time_decimals,
        empty_layer_policy=_normalize_empty_policy(
            _get_val(raw_data, "Empty_layer_policy", 0, "placeholder")
        ),
        visualize_max_dpi=_get_int(raw_data, "Visualize_max_dpi", 0, 300),
    )

    validate_global_config(global_cfg)

    parts: List[PartConfig] = []
    seen_ids: Set[int] = set()
    for real_idx, col_idx in enumerate(valid_cols):
        pid = _get_int(raw_data, "Parts_No", col_idx, real_idx + 1)
        if pid in seen_ids:
            raise ValueError(f"存在重复零件编号 Parts_No={pid}，请确保每列编号唯一。")
        if pid != real_idx + 1:
            raise ValueError(
                f"零件编号 Parts_No={pid} 不连续或未从 1 开始："
                f"湖大机器协议 laser_1_position.txt 要求 Parts_No 按列从 1 起严格连续递增 (期望 {real_idx + 1})。"
            )
        seen_ids.add(pid)

        geom_src = _normalize_geometry_source(
            _get_val(raw_data, "Geometry_source", col_idx, "rect"), pid
        )
        default_rot_step = 67.0 if geom_src == "cli" else 90.0

        part = PartConfig(
            part_id=pid,
            laser_no=_get_int(raw_data, "Laser_No", col_idx, 1),
            geometry_source=geom_src,
            cli_file_path=_resolve_optional_path(_get_val(raw_data, "Cli_file_path", col_idx, ""), csv_dir),
            support_cli_file_path=_resolve_optional_path(_get_val(raw_data, "Support_cli_file_path", col_idx, ""), csv_dir),
            support_entity_ids=_parse_int_list(raw_data, "Support_entity_ids", col_idx),
            coordinate_mode=_normalize_coord_mode(_get_val(raw_data, "Coordinate_mode", col_idx, "keep_magics"), pid),
            cx_mm=_get_float(raw_data, "Part_coordinate_x", col_idx, 0.0),
            cy_mm=_get_float(raw_data, "Part_coordinate_y", col_idx, 0.0),
            layer_start=_get_int(raw_data, "Part_layer_start", col_idx, 1),
            layer_end=_get_int(raw_data, "Part_layer_end", col_idx, 1),
            sample_size_x_mm=_get_float(raw_data, "Sample_size_x", col_idx, 10.0),
            sample_size_y_mm=_get_float(raw_data, "Sample_size_y", col_idx, 10.0),
            melt_strategy=_get_int(raw_data, "Melt_strategy", col_idx, 1),
            line_interlace_mode=_normalize_interlace_mode(_get_val(raw_data, "Line_interlace_mode", col_idx, "sequential"), pid),
            pure_scan_mode=_normalize_pure_scan_mode(_get_val(raw_data, "Pure_scan_mode", col_idx, "adaptive"), pid),
            power_hatch_w=_get_float(raw_data, "Power_hatch", col_idx, 100.0),
            scan_speed_hatch_mm_s=_get_float(raw_data, "Scan_speed_hatch", col_idx, 500.0),
            line_offset_hatch_mm=_get_float(raw_data, "Line_offset_hatch", col_idx, 0.1),
            line_order_hatch=_get_int(raw_data, "Line_order_hatch", col_idx, 1),
            rotate_angle_deg=_get_float(raw_data, "Rotate_angle", col_idx, 0.0),
            switch_interlayer_rotate=_get_int(raw_data, "Switch_interlayer_rotate", col_idx, 1),
            interlayer_rotate_step_deg=_get_float(raw_data, "Interlayer_rotate_step", col_idx, default_rot_step),
            interlayer_offset_x_mm=_get_float(raw_data, "Interlayer_offset_x", col_idx, 0.0),
            interlayer_offset_y_mm=_get_float(raw_data, "Interlayer_offset_y", col_idx, 0.0),
            spot_dwell_time_s=_parse_float_list(raw_data, "Spot_dwell_time", col_idx, 0.002),
            spot_offset_x_mm=_get_float(raw_data, "Spot_offset_x", col_idx, 0.05),
            spot_offset_y_mm=_get_float(raw_data, "Spot_offset_y", col_idx, 0.05),
            spot_order_x=_get_int(raw_data, "Spot_order_x", col_idx, 1),
            spot_order_y=_get_int(raw_data, "Spot_order_y", col_idx, 1),
            wait_before_melt_s=_get_float(raw_data, "Wait_time_before_melt", col_idx, 0.0),
            wait_after_melt_s=_get_float(raw_data, "Wait_time_after_melt", col_idx, 0.0),
            wait_after_round_s=_get_float(raw_data, "Wait_time_after_round", col_idx, 0.0),
            switch_contour=_get_int(raw_data, "Switch_contour", col_idx, 1),
            power_contour_w=_get_float(raw_data, "Power_contour", col_idx, 100.0),
            scan_speed_contour_mm_s=_get_float(raw_data, "Scan_speed_contour", col_idx, 500.0),
            contour_offset_mm=_get_float(raw_data, "Contour_offset", col_idx, 0.0),
            beam_compensation_mm=_get_float(raw_data, "Beam_compensation", col_idx, 0.04),
            contour_loops=_get_int(raw_data, "Contour_loops", col_idx, 1),
            contour_spacing_mm=_get_float(raw_data, "Contour_spacing", col_idx, 0.08),
            contour_hatch_overlap_mm=_get_float(raw_data, "Contour_hatch_overlap", col_idx, 0.02),
            contour_seam_shift=_get_int(raw_data, "Contour_seam_shift", col_idx, 1),
            contour_order=_normalize_contour_order(_get_val(raw_data, "Contour_order", col_idx, "before_hatch"), pid),
            switch_support=_get_int(raw_data, "Switch_support", col_idx, 0),
            power_support_w=_get_float(raw_data, "Power_support", col_idx, 80.0),
            scan_speed_support_mm_s=_get_float(raw_data, "Scan_speed_support", col_idx, 600.0),
            support_mesh_number_x=_get_int(raw_data, "Support_mesh_number_x", col_idx, 2),
            support_mesh_number_y=_get_int(raw_data, "Support_mesh_number_y", col_idx, 2),
            switch_adaptive_zoning=_get_int(raw_data, "Switch_adaptive_zoning", col_idx, 1),
            downskin_layers=_get_int(raw_data, "Downskin_layers", col_idx, 1),
            upskin_layers=_get_int(raw_data, "Upskin_layers", col_idx, 1),
            overhang_angle_threshold_deg=_get_float(raw_data, "Overhang_angle_threshold", col_idx, 45.0),
            min_skin_width_mm=_get_float(raw_data, "Min_skin_width", col_idx, 0.15),
            thinwall_threshold_mm=_get_float(raw_data, "Thinwall_threshold", col_idx, 0.25),
            zone_overlap_mm=_get_float(raw_data, "Zone_overlap", col_idx, 0.02),
            downskin_power_w=_get_float(raw_data, "Downskin_power", col_idx, 80.0),
            downskin_speed_mm_s=_get_float(raw_data, "Downskin_speed", col_idx, 700.0),
            downskin_strategy=_get_int(raw_data, "Downskin_strategy", col_idx, 0),
            downskin_dwell_s=_get_float(raw_data, "Downskin_dwell_time", col_idx, 0.0015),
            upskin_power_w=_get_float(raw_data, "Upskin_power", col_idx, 90.0),
            upskin_speed_mm_s=_get_float(raw_data, "Upskin_speed", col_idx, 600.0),
            upskin_strategy=_get_int(raw_data, "Upskin_strategy", col_idx, 0),
            upskin_dwell_s=_get_float(raw_data, "Upskin_dwell_time", col_idx, 0.0018),
            thinwall_power_w=_get_float(raw_data, "Thinwall_power", col_idx, 85.0),
            thinwall_speed_mm_s=_get_float(raw_data, "Thinwall_speed", col_idx, 650.0),
            thinwall_strategy=_normalize_thinwall_strategy(_get_val(raw_data, "Thinwall_strategy", col_idx, "medial"), pid),
            thinwall_dwell_s=_get_float(raw_data, "Thinwall_dwell_time", col_idx, 0.0015),
            core_combine_layers=_get_int(raw_data, "Core_combine_layers", col_idx, 1),
            switch_island_partition=_get_int(raw_data, "Switch_island_partition", col_idx, 0),
            island_size_mm=_get_float(raw_data, "Island_size", col_idx, 5.0),
            island_min_area_ratio=_get_float(raw_data, "Island_min_area_ratio", col_idx, 0.15),
            switch_monotone_decomp=_get_int(raw_data, "Switch_monotone_decomp", col_idx, 0),
            switch_tsp_sort=_get_int(raw_data, "Switch_tsp_sort", col_idx, 0),
            switch_upwind_sort=_get_int(raw_data, "Switch_upwind_sort", col_idx, 0),
            gas_flow_angle_deg=_get_float(raw_data, "Gas_flow_angle", col_idx, 0.0),
            jump_speed_estimate_mm_s=_get_float(raw_data, "Jump_speed_estimate", col_idx, 2500.0),
            switch_short_vec_control=_get_int(raw_data, "Switch_short_vec_control", col_idx, 1),
            short_vec_min_len_mm=_get_float(raw_data, "Short_vec_min_len", col_idx, 0.05),
            min_spot_dwell_s=_get_float(raw_data, "Min_spot_dwell", col_idx, 0.000050),
            short_vec_crit_len_mm=_get_float(raw_data, "Short_vec_crit_len", col_idx, 0.40),
            short_vec_min_power_ratio=_get_float(raw_data, "Short_vec_min_power_ratio", col_idx, 0.55),
            thermal_relax_time_s=_get_float(raw_data, "Thermal_relax_time", col_idx, 0.002),
            export_editable_vectors=_get_val(raw_data, "Export_editable_vectors", col_idx, "0"),
            override_rules_path=_resolve_optional_path(_get_val(raw_data, "Override_rules_path", col_idx, ""), csv_dir),
            switch_create_animation=_get_int(raw_data, "Switch_create_animation", col_idx, 0),
            scan_offset_visualize_mm=_get_float(raw_data, "Scan_offset_visualize", col_idx, 0.0),
            spot_per_frame_visualize=_get_int(raw_data, "Spot_per_frame_visualize", col_idx, 100),
            switch_create_local_view=_get_int(raw_data, "Switch_create_local spatial view", col_idx, 1),
            switch_create_contour_view=_get_int(raw_data, "Switch_create_contour_view", col_idx, 0),
            switch_create_support_view=_get_int(raw_data, "Switch_create_support_view", col_idx, 0),
            switch_create_3d_html=_get_int(raw_data, "Switch_create_3d_html", col_idx, 0),
            switch_create_zone_view=_get_int(raw_data, "Switch_create_zone_view", col_idx, 0),
            switch_create_jump_view=_get_int(raw_data, "Switch_create_jump_view", col_idx, 0),
            switch_create_vector_id_view=_get_int(raw_data, "Switch_create_vector_id_view", col_idx, 0),
        )
        _validate_part_config(part, time_decimal_places=global_cfg.time_decimal_places)
        parts.append(part)

    return global_cfg, parts


__all__ = [
    "TEMPLATE_ROWS",
    "parse_csv_config",
    "parse_layer_selection",
    "serialize_project_csv",
    "write_template_csv",
]
