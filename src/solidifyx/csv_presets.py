"""SolidifyX v2.0 工艺预设模板、标准 CSV 模板行与预设切换辅助模块。"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from .io_utils import atomic_write_csv_rows, ceil_to_decimals
from .models import SPOT_MELT_STRATEGIES, PartConfig

PROCESS_PRESETS: Dict[str, str] = {
    "scheme_b": "标准自适应线扫（推荐）",
    "thinwall_lattice": "薄壁 / 晶格精细扫描",
    "spot_research": "蜂窝点熔模式（纯点熔）",
    "interlaced_line": "多轮隔行跳线扫描",
    "spiral_inward": "回形线扫描（由外向内）",
    "baseline": "基础平行线扫（无优化）",
}

TEMPLATE_ROWS: List[List[str]] = [
    ["Base_plate_size_x", "# 基板 X 尺寸 (mm; 仅在 C 列填写)", "100", ""],
    ["Base_plate_size_y", "# 基板 Y 尺寸 (mm; 仅在 C 列填写)", "100", ""],
    ["Layer_thickness", "# 名义层厚 (um; CLI 模式优先由图层 Z 差推导)", "30", ""],
    ["Wait_time_before_layer", "# 每层前等待时间 (s; C 列全局)", "0", ""],
    ["Wait_time_after_layer", "# 每层后等待时间 (s; C 列全局)", "5", ""],
    ["Time_decimal_places", "# 第 6~8 列时间精度小数位 (3~6, 默认 6)", "6", ""],
    ["Empty_layer_policy", "# 空层保护策略: placeholder | error", "placeholder", ""],
    ["Visualize_max_dpi", "# 离线可视化最大 DPI (C 列全局)", "300", ""],
    ["Parts_No", "# 零件编号 (每列一个零件)", "1", "2"],
    ["Laser_No", "# 激光器编号 (单激光固定 1)", "1", "1"],
    ["Geometry_source", "# 几何源: cli (复杂截面主模式) | rect (v1.0矩形模式)", "cli", "rect"],
    ["Cli_file_path", "# 实体 Magics .cli 文件路径 (相对或绝对)", "samples/complex_nested_part.cli", ""],
    ["Support_cli_file_path", "# 可选配套支撑 .cli 文件路径", "", ""],
    ["Support_entity_ids", "# 单文件CLI中属于支撑的Entity ID列表(逗号分隔,可选)", "", ""],
    ["Coordinate_mode", "# 坐标映射: keep_magics | override", "keep_magics", "override"],
    ["Part_coordinate_x", "# 基板全局 X 坐标 (mm; override/rect 使用)", "0", "25"],
    ["Part_coordinate_y", "# 基板全局 Y 坐标 (mm; override/rect 使用)", "0", "0"],
    ["Sample_size_x", "# rect 模式试样 X 尺寸 (mm)", "", "4"],
    ["Sample_size_y", "# rect 模式试样 Y 尺寸 (mm)", "", "4"],
    ["Part_layer_start", "# rect 起始层 (cli 模式由 Z 网格自动决定)", "1", "1"],
    ["Part_layer_end", "# rect 终止层 (cli 模式由 Z 网格自动决定)", "5", "5"],
    ["Melt_strategy", "# 熔融策略: 1=线扫 | 2=矩形点熔 | 3=蜂窝点熔 | 4=回形线(外->内) | 5=回形线(内->外)", "1", "3"],
    ["Line_interlace_mode", "# 隔行线扫轮次序: sequential | halving (对半最大间距)", "sequential", ""],
    ["Pure_scan_mode", "# 纯度约束: adaptive | full_spot | full_line", "adaptive", "adaptive"],
    ["Power_hatch", "# 填充激光功率 (W)", "120", "100"],
    ["Scan_speed_hatch", "# 填充线扫速度 (mm/s; Melt_strategy in {1,4,5})", "600", ""],
    ["Line_offset_hatch", "# 扫描线间距 (mm)", "0.25", ""],
    ["Line_order_hatch", "# 跳线子轮次 (>=1)", "2", ""],
    ["Spot_dwell_time", "# 单点驻留出光时间 (s; Melt_strategy in {2,3})", "", "0.002"],
    ["Spot_offset_x", "# 相邻点 X 间距 (mm)", "", "0.25"],
    ["Spot_offset_y", "# 相邻点 Y 间距 (mm; Hex 模式忽略)", "", "0.25"],
    ["Spot_order_x", "# X 向跳点步数 (>=1)", "", "2"],
    ["Spot_order_y", "# Y 向跳点步数 (Hex 模式忽略)", "", "2"],
    ["Wait_time_before_melt", "# 每条向量出光前等待 (s)", "0", "0"],
    ["Wait_time_after_melt", "# 每条向量出光后等待 (s)", "0", "0"],
    ["Wait_time_after_round", "# 多轮点熔或跳线线扫每轮末额外冷却等待 (s)", "0", "0.05"],
    ["Rotate_angle", "# 首层基准旋转角 (deg)", "0", "0"],
    ["Switch_interlayer_rotate", "# 是否开启层间旋转 (1=是, 0=否)", "1", "1"],
    ["Interlayer_rotate_step", "# cli 模式层间旋转步长 (deg; 默认 67)", "67", "60"],
    ["Interlayer_offset_x", "# 层间错位 X (mm; Hex 模式填 0/1/2 对应 AAA/ABAB/ABCABC)", "0", "1"],
    ["Interlayer_offset_y", "# 层间错位 Y (mm)", "0", "0"],
    ["Switch_contour", "# 是否开启轮廓扫描 (1/0)", "1", "1"],
    ["Power_contour", "# 轮廓激光功率 (W)", "110", "100"],
    ["Scan_speed_contour", "# 轮廓扫描速度 (mm/s)", "500", "500"],
    ["Contour_offset", "# rect 模式轮廓偏置 (mm)", "0", "0"],
    ["Beam_compensation", "# cli 模式首圈光斑半宽内缩 (mm)", "0.04", ""],
    ["Contour_loops", "# cli 模式轮廓圈数", "1", "1"],
    ["Contour_spacing", "# cli 模式多圈轮廓间距 (mm)", "0.08", ""],
    ["Contour_hatch_overlap", "# cli 轮廓与净填充域搭接量 (mm)", "0.02", ""],
    ["Contour_seam_shift", "# cli 轮廓逐层接缝起止点分散 (1/0)", "1", "0"],
    ["Contour_order", "# 轮廓相对填充执行序: before_hatch | after_hatch", "before_hatch", "before_hatch"],
    ["Switch_support", "# rect 底部支撑开关 (1/0)", "0", "0"],
    ["Power_support", "# 支撑功率 (W)", "80", "80"],
    ["Scan_speed_support", "# 支撑速度 (mm/s)", "600", "600"],
    ["Support_mesh_number_x", "# rect # 网格 X 线数", "2", "2"],
    ["Support_mesh_number_y", "# rect # 网格 Y 线数", "2", "2"],
    ["Switch_adaptive_zoning", "# 是否启用特征自适应分区 (1/0)", "1", "0"],
    ["Downskin_layers", "# 下表面回溯层数", "1", "1"],
    ["Upskin_layers", "# 上表面前瞻层数", "1", "1"],
    ["Overhang_angle_threshold", "# 临界自支撑悬垂角 (deg; 陡于此角不判悬垂)", "45", "45"],
    ["Min_skin_width", "# 最小上下表皮有效宽度 (mm; 滤除假悬垂细条)", "0.15", "0.15"],
    ["Thinwall_threshold", "# 薄壁判定半宽阈值 w_thin (mm)", "0.25", "0.25"],
    ["Zone_overlap", "# 相邻特征区间搭接宽度 (mm)", "0.02", "0.02"],
    ["Downskin_power", "# 下表面激光功率 (W)", "80", ""],
    ["Downskin_speed", "# 下表面扫描速度 (mm/s)", "700", ""],
    ["Downskin_strategy", "# 下表面策略: 0=继承 | 1=线扫 | 2=矩形点 | 3=蜂窝点 | 4=向心回形 | 5=离心回形", "0", ""],
    ["Downskin_dwell_time", "# 下表面点熔驻留时间 (s)", "0.0015", ""],
    ["Upskin_power", "# 上表面激光功率 (W)", "90", ""],
    ["Upskin_speed", "# 上表面扫描速度 (mm/s)", "600", ""],
    ["Upskin_strategy", "# 上表面策略: 0=继承 | 1=线扫 | 2=矩形点 | 3=蜂窝点 | 4=向心回形 | 5=离心回形", "0", ""],
    ["Upskin_dwell_time", "# 上表面点熔驻留时间 (s)", "0.0018", ""],
    ["Thinwall_power", "# 薄壁激光功率 (W)", "85", ""],
    ["Thinwall_speed", "# 薄壁中轴扫描速度 (mm/s)", "650", ""],
    ["Thinwall_strategy", "# 薄壁策略: medial (Voronoi中轴) | spot (点熔)", "medial", ""],
    ["Thinwall_dwell_time", "# 薄壁点熔补填驻留时间 (s)", "0.0015", ""],
    ["Core_combine_layers", "# Core 隔层合并系数 (1=不合并; 2=每2层合并)", "1", "1"],
    ["Switch_island_partition", "# 棋盘格岛屿分区开关 (1/0)", "0", "0"],
    ["Island_size", "# 棋盘格岛尺寸 (mm)", "5.0", "5.0"],
    ["Island_min_area_ratio", "# 碎块合并阈值 (占岛面积比例)", "0.15", "0.15"],
    ["Switch_monotone_decomp", "# 凹区/多孔单调连通分解开关 (1/0)", "1", "0"],
    ["Switch_tsp_sort", "# 区域间最近邻+2-opt TSP 空跳优化开关 (1/0)", "1", "0"],
    ["Switch_upwind_sort", "# 逆保护气流向带分层排序开关 (1/0)", "1", "0"],
    ["Gas_flow_angle", "# 保护气流向角 (deg)", "0", "0"],
    ["Jump_speed_estimate", "# 振镜空跳估算速度 (mm/s)", "2500", "2500"],
    ["Switch_short_vec_control", "# 短向量降功/等能量点熔/冷却补偿开关 (1/0)", "1", "0"],
    ["Short_vec_min_len", "# 最短有效线扫长度 L_min (mm)", "0.05", "0.05"],
    ["Short_vec_crit_len", "# 短向量功率衰减临界长度 L_crit (mm)", "0.40", "0.40"],
    ["Short_vec_min_power_ratio", "# 短向量功率下限比 alpha_min", "0.55", "0.55"],
    ["Thermal_relax_time", "# 局部回转热弛豫时间阈值 (s)", "0.002", "0.002"],
    ["Min_spot_dwell", "# 硬件最小点熔驻留时间下限 (s)", "0.000050", "0.000050"],
    ["Export_editable_vectors", "# 导出可编辑轨迹 CSV: 0 | all | 如 '1-3'", "1-2", "1"],
    ["Override_rules_path", "# 可选跨层规则 override_rules.json 路径 (支持相对路径)", "", ""],
    ["Switch_create_animation", "# 生成单层扫描动画 GIF (1/0)", "0", "0"],
    ["Scan_offset_visualize", "# 动画/视图绘制间距参考 (mm)", "0", "0"],
    ["Spot_per_frame_visualize", "# 点熔每帧绘制点数", "100", "100"],
    ["Switch_create_contour_view", "# 生成轮廓检查视图开关 (1/0)", "0", "0"],
    ["Switch_create_support_view", "# 生成支撑检查视图开关 (1/0)", "0", "0"],
    ["Switch_create_3d_html", "# 生成纯离线 3D 交互 HTML (1/0)", "0", "0"],
    ["Switch_create_zone_view", "# 生成特征分区检查图 (1/0)", "1", "0"],
    ["Switch_create_jump_view", "# 生成空跳优化前后对比图 (1/0)", "1", "0"],
    ["Switch_create_vector_id_view", "# 生成 #vec_id 与方向箭头编号图 (1/0)", "1", "1"],
    ["Switch_create_local spatial view", "# 生成单层功率/速度着色热力图 (1/0)", "1", "1"],
]


def write_template_csv(out_path: str) -> str:
    """将标准 SolidifyX v2.0 参数配置模板写入指定路径（UTF-8-BOM 编码）。"""
    return atomic_write_csv_rows(os.path.abspath(out_path), TEMPLATE_ROWS)


_PRESET_RESET_FIELDS = (
    "melt_strategy",
    "line_interlace_mode",
    "pure_scan_mode",
    "power_hatch_w",
    "scan_speed_hatch_mm_s",
    "line_offset_hatch_mm",
    "line_order_hatch",
    "spot_dwell_time_s",
    "spot_offset_x_mm",
    "spot_offset_y_mm",
    "spot_order_x",
    "spot_order_y",
    "wait_after_round_s",
    "switch_interlayer_rotate",
    "interlayer_rotate_step_deg",
    "interlayer_offset_x_mm",
    "interlayer_offset_y_mm",
    "beam_compensation_mm",
    "switch_adaptive_zoning",
    "thinwall_threshold_mm",
    "thinwall_power_w",
    "thinwall_speed_mm_s",
    "thinwall_strategy",
    "downskin_strategy",
    "upskin_strategy",
    "core_combine_layers",
    "switch_island_partition",
    "switch_monotone_decomp",
    "switch_tsp_sort",
    "switch_upwind_sort",
    "switch_short_vec_control",
    "switch_create_zone_view",
    "switch_create_jump_view",
)


def apply_preset_to_part(
    part: PartConfig,
    preset_key: str,
    time_decimal_places: Optional[int] = None,
) -> PartConfig:
    """将标准科研工艺预设模板应用到单个 `PartConfig`（全量重置互斥工艺字段，杜绝切换残留）。"""
    if preset_key not in PROCESS_PRESETS:
        raise ValueError(f"未知工艺预设 '{preset_key}'，可选值: {sorted(PROCESS_PRESETS)}")
    fresh = PartConfig(part_id=part.part_id, geometry_source=part.geometry_source)
    for fname in _PRESET_RESET_FIELDS:
        val = getattr(fresh, fname)
        setattr(part, fname, list(val) if isinstance(val, list) else val)

    if preset_key == "scheme_b":
        part.melt_strategy = 1
        part.switch_adaptive_zoning = 1
        part.switch_island_partition = 0
        part.switch_monotone_decomp = 1
        part.switch_tsp_sort = 1
        part.switch_upwind_sort = 1
        part.switch_short_vec_control = 1
        part.switch_create_zone_view = 1
        part.switch_create_jump_view = 1
    elif preset_key == "thinwall_lattice":
        part.melt_strategy = 1
        part.power_hatch_w = 110.0
        part.scan_speed_hatch_mm_s = 700.0
        part.line_offset_hatch_mm = 0.08
        part.beam_compensation_mm = 0.03
        part.thinwall_threshold_mm = 0.30
        part.thinwall_power_w = 85.0
        part.thinwall_speed_mm_s = 650.0
        part.thinwall_strategy = "medial"
        part.switch_adaptive_zoning = 1
        part.switch_monotone_decomp = 1
        part.switch_tsp_sort = 1
        part.switch_upwind_sort = 1
        part.switch_short_vec_control = 1
    elif preset_key == "spot_research":
        part.melt_strategy = 3
        part.pure_scan_mode = "full_spot"
        part.thinwall_strategy = "spot"
        part.spot_offset_x_mm = 0.15
        part.spot_offset_y_mm = 0.15
        part.spot_order_x = 2
        part.spot_order_y = 2
        part.spot_dwell_time_s = [0.002]
        part.interlayer_rotate_step_deg = 60.0
        part.interlayer_offset_x_mm = 1.0
        part.wait_after_round_s = 0.02
        part.switch_adaptive_zoning = 0
        part.switch_short_vec_control = 1
    elif preset_key == "interlaced_line":
        part.melt_strategy, part.line_order_hatch = 1, 8
        part.line_interlace_mode, part.wait_after_round_s = "halving", 0.02
        part.pure_scan_mode, part.switch_adaptive_zoning = "full_line", 1
        part.switch_monotone_decomp = part.switch_tsp_sort = part.switch_upwind_sort = 1
        part.switch_short_vec_control = 1
    elif preset_key == "spiral_inward":
        part.melt_strategy, part.pure_scan_mode = 4, "full_line"
        part.switch_adaptive_zoning = part.switch_short_vec_control = 1
        part.switch_monotone_decomp = part.switch_tsp_sort = part.switch_upwind_sort = 1
    elif preset_key == "baseline":
        part.melt_strategy = 1
        part.switch_adaptive_zoning = 0
        part.switch_island_partition = 0
        part.switch_monotone_decomp = 0
        part.switch_tsp_sort = 0
        part.switch_upwind_sort = 0
        part.switch_short_vec_control = 0
    if time_decimal_places is not None:
        td = max(0, int(time_decimal_places))
        min_d = max(part.min_spot_dwell_s, 10.0 ** (-td))
        part.spot_dwell_time_s = [
            ceil_to_decimals(max(float(d), min_d), td) for d in part.spot_dwell_time_s
        ]
    return part


def get_preset_defaults(preset_key: str) -> Dict[str, Any]:
    """导出指定工艺预设的权威默认参数摘要（供 Web 向导消除前后端漂移）。"""
    p = apply_preset_to_part(PartConfig(part_id=1, geometry_source="cli"), preset_key)
    return {
        "melt_strategy": p.melt_strategy,
        "line_interlace_mode": p.line_interlace_mode,
        "pure_scan_mode": p.pure_scan_mode,
        "power_hatch_w": p.power_hatch_w,
        "scan_speed_hatch_mm_s": p.scan_speed_hatch_mm_s,
        "line_offset_hatch_mm": p.line_offset_hatch_mm,
        "line_order_hatch": p.line_order_hatch,
        "spot_dwell_time_s": list(p.spot_dwell_time_s),
        "spot_offset_x_mm": p.spot_offset_x_mm,
        "spot_offset_y_mm": p.spot_offset_y_mm,
        "spot_order_x": p.spot_order_x,
        "spot_order_y": p.spot_order_y,
        "wait_after_round_s": p.wait_after_round_s,
        "interlayer_rotate_step_deg": p.interlayer_rotate_step_deg,
        "interlayer_offset_x_mm": p.interlayer_offset_x_mm,
        "beam_compensation_mm": p.beam_compensation_mm,
        "thinwall_threshold_mm": p.thinwall_threshold_mm,
        "thinwall_strategy": p.thinwall_strategy,
        "is_spot": p.melt_strategy in SPOT_MELT_STRATEGIES,
        "switch_contour": p.switch_contour,
        "switch_adaptive_zoning": p.switch_adaptive_zoning,
        "switch_monotone_decomp": p.switch_monotone_decomp,
        "switch_tsp_sort": p.switch_tsp_sort,
        "switch_upwind_sort": p.switch_upwind_sort,
        "switch_short_vec_control": p.switch_short_vec_control,
    }
