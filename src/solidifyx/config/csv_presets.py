"""SolidifyX v2.0 工艺预设模板、标准 CSV 模板行与预设切换辅助模块。

设计约定：
    - `PROCESS_PRESETS` 的规范 Key 以工艺物理行为命名（如 `adaptive_line`、`honeycomb_spot`），
      避免出现难以理解的实验代号（如 `scheme_b` / `baseline`）；
    - 为兼容历史脚本、CLI 命令与旧测试用例，保留 `LEGACY_PRESET_ALIASES` 并在
      `resolve_preset_key()` 中统一归一化；
    - 切换预设时必须先按 `_PRESET_RESET_FIELDS` 全量重置互斥字段，防止从点熔切回线扫
      （或从纯点熔切回自适应）时残留旧参数导致校验冲突。
"""

from __future__ import annotations

from dataclasses import fields
import os
from typing import Any, Dict, FrozenSet, List, Optional

from ..utils.io_utils import atomic_write_csv_rows, ceil_to_decimals
from ..models import SPOT_MELT_STRATEGIES, PartConfig

# 默认推荐预设（供 CLI、Web API、配置服务与前端向导共同引用）
DEFAULT_PRESET_KEY = "adaptive_line"

# 规范工艺预设：Key -> 面向用户的中文展示名
PROCESS_PRESETS: Dict[str, str] = {
    "adaptive_line": "标准自适应线扫（推荐）",
    "thinwall_lattice": "薄壁 / 晶格精细扫描",
    "honeycomb_spot": "蜂窝点熔模式（纯点熔）",
    "interlaced_line": "多轮隔行跳线扫描",
    "spiral_inward": "回形线扫描（由外向内）",
    "basic_line": "基础平行线扫（无优化）",
}

# 旧版预设 Key 别名映射（仅用于向后兼容解析，不再向前端暴露）
LEGACY_PRESET_ALIASES: Dict[str, str] = {
    "scheme_b": "adaptive_line",
    "spot_research": "honeycomb_spot",
    "baseline": "basic_line",
}


def resolve_preset_key(preset_key: str) -> str:
    """将预设 Key（含历史别名）规范化为 `PROCESS_PRESETS` 中的标准 Key。"""
    raw = str(preset_key or "").strip()
    canonical = LEGACY_PRESET_ALIASES.get(raw, raw)
    if canonical not in PROCESS_PRESETS:
        raise ValueError(f"未知工艺预设 '{preset_key}'，可选值: {sorted(PROCESS_PRESETS)}")
    return canonical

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


# 预设切换前需要强制恢复默认值的字段集合：
# 仅重置与扫描策略/分区/优化强相关的互斥字段，保留几何路径、基板坐标与导出配置。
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
    "thinwall_dwell_s",
    "downskin_strategy",
    "downskin_dwell_s",
    "upskin_strategy",
    "upskin_dwell_s",
    "min_spot_dwell_s",
    "core_combine_layers",
    "switch_island_partition",
    "switch_monotone_decomp",
    "switch_tsp_sort",
    "switch_upwind_sort",
    "switch_short_vec_control",
    "switch_create_zone_view",
    "switch_create_jump_view",
)

# 自定义预设不保存/不覆盖的实例级字段（几何源、切片路径、基板坐标、层范围与导出控制）
PRESET_EXCLUDED_FIELDS: FrozenSet[str] = frozenset({
    "part_id",
    "geometry_source",
    "cli_file_path",
    "support_cli_file_path",
    "support_entity_ids",
    "coordinate_mode",
    "cx_mm",
    "cy_mm",
    "layer_start",
    "layer_end",
    "sample_size_x_mm",
    "sample_size_y_mm",
    "override_rules_path",
    "export_editable_vectors",
})


def align_part_dwell_decimals(part: PartConfig, time_decimal_places: Optional[int]) -> None:
    """按时间字段小数位对驻留阈值与各区点熔驻留时间执行向上量化保底。"""
    if time_decimal_places is None:
        return
    if isinstance(time_decimal_places, bool) or not isinstance(time_decimal_places, int) or not (3 <= time_decimal_places <= 6):
        raise ValueError(f"Time_decimal_places={time_decimal_places!r} 无效，必须为 3~6 的整数。")
    td = time_decimal_places
    part.min_spot_dwell_s = ceil_to_decimals(max(part.min_spot_dwell_s, 10.0 ** (-td)), td)
    min_d = part.min_spot_dwell_s
    part.spot_dwell_time_s = [
        ceil_to_decimals(max(float(d), min_d), td) for d in part.spot_dwell_time_s
    ]
    part.downskin_dwell_s = ceil_to_decimals(max(float(part.downskin_dwell_s), min_d), td)
    part.upskin_dwell_s = ceil_to_decimals(max(float(part.upskin_dwell_s), min_d), td)
    part.thinwall_dwell_s = ceil_to_decimals(max(float(part.thinwall_dwell_s), min_d), td)


def apply_preset_fields_to_part(
    part: PartConfig,
    preset_fields: Dict[str, Any],
    time_decimal_places: Optional[int] = None,
) -> PartConfig:
    """将自定义预设字段字典应用到 `PartConfig`（先重置所有非排除字段以杜绝旧策略残留）。"""
    fresh = PartConfig(part_id=part.part_id, geometry_source=part.geometry_source)
    allowed_fields = {f.name for f in fields(PartConfig) if f.name not in PRESET_EXCLUDED_FIELDS}
    for fname in allowed_fields:
        default_val = getattr(fresh, fname)
        setattr(part, fname, list(default_val) if isinstance(default_val, list) else default_val)
    for fname, val in preset_fields.items():
        if fname in allowed_fields:
            setattr(part, fname, list(val) if isinstance(val, list) else val)
    align_part_dwell_decimals(part, time_decimal_places)
    return part


def apply_preset_to_part(
    part: PartConfig,
    preset_key: str,
    time_decimal_places: Optional[int] = None,
) -> PartConfig:
    """将标准工艺预设应用到单个 `PartConfig`（先重置互斥字段，杜绝切换残留）。

    参数：
        part: 待修改的零件配置对象（原地更新并返回）。
        preset_key: 规范预设 Key，或 `LEGACY_PRESET_ALIASES` 中的历史别名。
        time_decimal_places: 可选时间精度小数位；传入时会对驻留时间向上量化保底，
            防止四舍五入后变成 0 或低于硬件最小驻留阈值。
    """
    canonical_key = resolve_preset_key(preset_key)
    fresh = PartConfig(part_id=part.part_id, geometry_source=part.geometry_source)
    reset_names = {f.name for f in fields(PartConfig) if f.name not in PRESET_EXCLUDED_FIELDS}
    for fname in reset_names:
        val = getattr(fresh, fname)
        setattr(part, fname, list(val) if isinstance(val, list) else val)

    if canonical_key == "adaptive_line":
        # 标准自适应线扫：开启特征分区 + 单调防跨孔 + TSP 空跳优化 + 逆风排序 + 短线热控
        part.melt_strategy = 1
        part.switch_adaptive_zoning = 1
        part.switch_island_partition = 0
        part.switch_monotone_decomp = 1
        part.switch_tsp_sort = 1
        part.switch_upwind_sort = 1
        part.switch_short_vec_control = 1
        part.switch_create_zone_view = 1
        part.switch_create_jump_view = 1
    elif canonical_key == "thinwall_lattice":
        # 薄壁与晶格：收紧光斑补偿与线距，抬高薄壁判定阈值并启用 Voronoi 中轴线扫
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
    elif canonical_key == "honeycomb_spot":
        # 蜂窝六角纯点熔：锁定 full_spot 纯度，关闭分区以保持规则点阵，60° 旋转配合 ABAB 错位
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
    elif canonical_key == "interlaced_line":
        # 多轮隔行跳线：8 轮对半最大间距插空并强制纯线扫，缓解大跨度区域连续热堆积
        part.melt_strategy, part.line_order_hatch = 1, 8
        part.line_interlace_mode, part.wait_after_round_s = "halving", 0.02
        part.pure_scan_mode, part.switch_adaptive_zoning = "full_line", 1
        part.switch_monotone_decomp = part.switch_tsp_sort = part.switch_upwind_sort = 1
        part.switch_short_vec_control = 1
    elif canonical_key == "spiral_inward":
        # 回形线由外向内：连续环形填充并锁定纯线扫，减少边界频繁起停折返
        part.melt_strategy, part.pure_scan_mode = 4, "full_line"
        part.switch_adaptive_zoning = part.switch_short_vec_control = 1
        part.switch_monotone_decomp = part.switch_tsp_sort = part.switch_upwind_sort = 1
    elif canonical_key == "basic_line":
        # 基础对照基线：关闭所有自适应分区、路径优化与热控开关
        part.melt_strategy = 1
        part.switch_adaptive_zoning = 0
        part.switch_island_partition = 0
        part.switch_monotone_decomp = 0
        part.switch_tsp_sort = 0
        part.switch_upwind_sort = 0
        part.switch_short_vec_control = 0
    align_part_dwell_decimals(part, time_decimal_places)
    return part


def summarize_part_preset_defaults(p: PartConfig) -> Dict[str, Any]:
    """从已应用预设的 `PartConfig` 提取前端向导与列表所需的权威默认参数摘要。"""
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


def get_preset_defaults(preset_key: str) -> Dict[str, Any]:
    """导出指定工艺预设的权威默认参数摘要（供 Web 向导消除前后端漂移）。"""
    p = apply_preset_to_part(PartConfig(part_id=1, geometry_source="cli"), preset_key)
    return summarize_part_preset_defaults(p)
