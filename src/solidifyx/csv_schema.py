"""SolidifyX v2.0 全量 CSV 配置参数 Schema 元数据（6 分组、类型、范围与显隐规则）。

架构定位：
    本模块是后端配置校验与前端动态表单（侧边配置器、多零件对比表）的单一真源（Single Source of Truth）：
    - `GLOBAL_SCHEMA` 与 `PART_SCHEMA` 的 `csv_key` 集合与 `csv_serializer.py` 输出严格 1:1 对应；
    - `field` 集合与 `models.py` 中 `GlobalConfig` / `PartConfig` 数据类字段严格 1:1 对应；
    - `visible_when` 仅控制前端表单的按需折叠显隐，不影响后端解析或校验。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

GROUPS: List[Dict[str, str]] = [
    {"key": "geometry", "label": "1. 几何与定位", "description": "几何来源、切片/支撑路径、坐标定位与矩形试样层范围"},
    {"key": "melt", "label": "2. 扫描与熔融参数", "description": "熔融策略、线点混合限制、线扫/点熔参数、层间旋转与等待"},
    {"key": "contour_support", "label": "3. 轮廓与支撑", "description": "轮廓补偿/圈数/搭接/接缝/顺序及矩形底部支撑参数"},
    {"key": "zoning", "label": "4. 特征分区自适应", "description": "上下表面、薄壁与核心区识别阈值、各区工艺及隔层合并"},
    {"key": "optimization", "label": "5. 路径优化与热控", "description": "棋盘格分岛、单调拆区、空跳优化、逆风排序与短线热控"},
    {"key": "io_visual", "label": "6. 导出与离线出图", "description": "可编辑轨迹导出层、规则文件、离线检查图与动画开关"},
]


def _f(
    field: str,
    csv_key: str,
    label: str,
    group: str,
    unit: str = "",
    ftype: str = "float",
    min_v: Optional[float] = None,
    max_v: Optional[float] = None,
    options: Optional[List[Dict[str, Any]]] = None,
    description: str = "",
    visible_when: Optional[Dict[str, List[Any]]] = None,
) -> Dict[str, Any]:
    """构造单个配置字段的 Schema 描述字典。"""
    return {
        "field": field,
        "csv_key": csv_key,
        "label": label,
        "group": group,
        "unit": unit,
        "type": ftype,
        "min": min_v,
        "max": max_v,
        "options": options,
        "description": description or label,
        "visible_when": visible_when,
    }


# 枚举下拉项构造函数：value 为持久化/校验用的内部值，label 为面向用户的展示名
def _opt(val: Any, label: str) -> Dict[str, Any]:
    return {"value": val, "label": label}


GLOBAL_SCHEMA: List[Dict[str, Any]] = [
    _f("base_plate_x_mm", "Base_plate_size_x", "基板 X 尺寸", "geometry", "mm", "float", 1.0, None, None, "成形基板 X 方向总长度 (mm; 原点在基板中心)"),
    _f("base_plate_y_mm", "Base_plate_size_y", "基板 Y 尺寸", "geometry", "mm", "float", 1.0, None, None, "成形基板 Y 方向总宽度 (mm; 原点在基板中心)"),
    _f("layer_thickness_um", "Layer_thickness", "名义铺粉层厚", "geometry", "um", "float_list", 1.0, None, None, "名义层厚列表 (um; CLI 模式优先由图层 Z 差推导)"),
    _f("wait_before_layer_s", "Wait_time_before_layer", "层前等待时间", "melt", "s", "float_list", 0.0, None, None, "每层扫描前等待时间列表 (s; 全局)"),
    _f("wait_after_layer_s", "Wait_time_after_layer", "层后等待时间", "melt", "s", "float_list", 0.0, None, None, "每层扫描后等待时间列表 (s; 全局)"),
    _f("time_decimal_places", "Time_decimal_places", "时间字段小数位", "io_visual", "", "int", 3, 6, None, "第 6~8 列时间精度小数位数 (3~6, 默认 6)"),
    _f("empty_layer_policy", "Empty_layer_policy", "空层处理策略", "geometry", "", "enum", None, None, [_opt("placeholder", "安全占位跳过"), _opt("error", "严格报错中止")], "遇到空切片层时的处理策略"),
    _f("visualize_max_dpi", "Visualize_max_dpi", "离线出图最大 DPI", "io_visual", "dpi", "int", 72, 1200, None, "离线静态可视化图像最大 DPI (>= 72)"),
]

# 主熔融策略与分区覆盖策略下拉选项（0 表示继承主 Melt_strategy）
_STRAT_OPTS = [_opt(1, "平行 / 隔行线扫 (1)"), _opt(2, "矩形网格点熔 (2)"), _opt(3, "蜂窝六角点熔 (3)"), _opt(4, "回形线 · 由外向内 (4)"), _opt(5, "回形线 · 由内向外 (5)")]
_ZONE_STRAT_OPTS = [_opt(0, "跟随主熔融策略 (0)"), _opt(1, "平行线扫 (1)"), _opt(2, "矩形点熔 (2)"), _opt(3, "蜂窝点熔 (3)"), _opt(4, "回形线 · 由外向内 (4)"), _opt(5, "回形线 · 由内向外 (5)")]
# 前端字段按需显隐规则：字典内所有键均为“AND”条件，列表内为“OR”取值
_V_CLI = {"geometry_source": ["cli"]}
_V_RECT = {"geometry_source": ["rect"]}
_V_LINE = {"melt_strategy": [1, 4, 5]}
_V_SPOT = {"melt_strategy": [2, 3]}
_V_CONT = {"switch_contour": [1]}
_V_CONT_CLI = {"geometry_source": ["cli"], "switch_contour": [1]}
_V_SUP = {"geometry_source": ["rect"], "switch_support": [1]}
_V_ZONE = {"geometry_source": ["cli"], "switch_adaptive_zoning": [1]}

PART_SCHEMA: List[Dict[str, Any]] = [
    # 1. geometry (13)
    _f("part_id", "Parts_No", "零件编号", "geometry", "", "int", 1, None, None, "零件序号 (必须从 1 起连续递增)"),
    _f("laser_no", "Laser_No", "激光器编号", "geometry", "", "int", 1, 4, None, "激光器编号 (单激光固定 1)"),
    _f("geometry_source", "Geometry_source", "几何来源", "geometry", "", "enum", None, None, [_opt("cli", "CLI 切片模型"), _opt("rect", "内置矩形试样")], "零件几何来源: cli 或 rect"),
    _f("cli_file_path", "Cli_file_path", "实体切片路径 (.cli)", "geometry", "", "path", None, None, None, "实体 Magics .cli 文件路径 (支持相对 CSV 路径)", _V_CLI),
    _f("support_cli_file_path", "Support_cli_file_path", "支撑切片路径 (.cli)", "geometry", "", "path", None, None, None, "可选独立支撑 .cli 文件路径", _V_CLI),
    _f("support_entity_ids", "Support_entity_ids", "支撑实体 ID", "geometry", "", "int_list", 0, None, None, "单文件 CLI 中属于支撑的 Entity ID 列表", _V_CLI),
    _f("coordinate_mode", "Coordinate_mode", "定位方式", "geometry", "", "enum", None, None, [_opt("keep_magics", "保持原始切片坐标"), _opt("override", "自定义基板坐标")], "基板坐标映射方式"),
    _f("cx_mm", "Part_coordinate_x", "基板中心 X", "geometry", "mm", "float", None, None, None, "零件局部原点在基板上的全局 X 坐标 (mm)"),
    _f("cy_mm", "Part_coordinate_y", "基板中心 Y", "geometry", "mm", "float", None, None, None, "零件局部原点在基板上的全局 Y 坐标 (mm)"),
    _f("sample_size_x_mm", "Sample_size_x", "矩形宽 X", "geometry", "mm", "float", 0.05, None, None, "rect 模式试样 X 尺寸 (mm)", _V_RECT),
    _f("sample_size_y_mm", "Sample_size_y", "矩形长 Y", "geometry", "mm", "float", 0.05, None, None, "rect 模式试样 Y 尺寸 (mm)", _V_RECT),
    _f("layer_start", "Part_layer_start", "起始层号", "geometry", "", "int", 1, None, None, "零件起始层 (cli 模式由 Z 网格自动决定)", _V_RECT),
    _f("layer_end", "Part_layer_end", "终止层号", "geometry", "", "int", 1, None, None, "零件终止层 (cli 模式由 Z 网格自动决定)", _V_RECT),

    # 2. melt (20)
    _f("melt_strategy", "Melt_strategy", "熔融策略", "melt", "", "enum", 1, 5, _STRAT_OPTS, "主填充熔融策略 (1~5)"),
    _f("line_interlace_mode", "Line_interlace_mode", "隔行跳线顺序", "melt", "", "enum", None, None, [_opt("sequential", "顺序隔行"), _opt("halving", "对半最大间距")], "隔行跳线子轮次执行顺序", {"melt_strategy": [1]}),
    _f("pure_scan_mode", "Pure_scan_mode", "线 / 点混合限制", "melt", "", "enum", None, None, [_opt("adaptive", "允许线点混合（自适应）"), _opt("full_spot", "仅允许点熔"), _opt("full_line", "仅允许线扫")], "纯点熔/纯线扫物理约束模式"),
    _f("power_hatch_w", "Power_hatch", "填充激光功率", "melt", "W", "float", 0.0, None, None, "核心填充激光功率 (W)"),
    _f("scan_speed_hatch_mm_s", "Scan_speed_hatch", "填充线扫速度", "melt", "mm/s", "float", 0.001, None, None, "填充线扫速度 (mm/s)", _V_LINE),
    _f("line_offset_hatch_mm", "Line_offset_hatch", "扫描线间距", "melt", "mm", "float", 0.001, None, None, "相邻扫描线/回形环间距 (mm)", _V_LINE),
    _f("line_order_hatch", "Line_order_hatch", "隔行跳线轮数", "melt", "", "int", 1, None, None, "隔行跳线轮次数 (>= 1)", {"melt_strategy": [1]}),
    _f("spot_dwell_time_s", "Spot_dwell_time", "点熔驻留时间", "melt", "s", "float_list", 0.000001, None, None, "单点驻留出光时间 (s; 支持逗号分隔逐层列表)", _V_SPOT),
    _f("spot_offset_x_mm", "Spot_offset_x", "点距 X", "melt", "mm", "float", 0.001, None, None, "相邻点熔 X 方向间距 (mm)", _V_SPOT),
    _f("spot_offset_y_mm", "Spot_offset_y", "点距 Y", "melt", "mm", "float", 0.001, None, None, "相邻点熔 Y 方向间距 (mm; Hex 模式忽略)", _V_SPOT),
    _f("spot_order_x", "Spot_order_x", "X 向跳点步数", "melt", "", "int", 1, None, None, "X 方向跳点隔行步数 (>= 1)", _V_SPOT),
    _f("spot_order_y", "Spot_order_y", "Y 向跳点步数", "melt", "", "int", 1, None, None, "Y 方向跳点隔行步数 (Hex 模式忽略)", _V_SPOT),
    _f("wait_before_melt_s", "Wait_time_before_melt", "出光前等待", "melt", "s", "float", 0.0, None, None, "每条向量出光前默认等待时间 (s)"),
    _f("wait_after_melt_s", "Wait_time_after_melt", "出光后等待", "melt", "s", "float", 0.0, None, None, "每条向量出光后默认等待时间 (s)"),
    _f("wait_after_round_s", "Wait_time_after_round", "轮次末冷却等待", "melt", "s", "float", 0.0, None, None, "隔行线扫或点熔每轮次末点额外冷却等待 (s)"),
    _f("rotate_angle_deg", "Rotate_angle", "首层基准旋转角", "melt", "deg", "float", None, None, None, "第 1 层基准扫描方向角 (deg)"),
    _f("switch_interlayer_rotate", "Switch_interlayer_rotate", "开启层间旋转", "melt", "", "switch", 0, 1, None, "是否开启层间旋转 (1=是, 0=否)"),
    _f("interlayer_rotate_step_deg", "Interlayer_rotate_step", "层间旋转步长", "melt", "deg", "float", None, None, None, "相邻层扫描方向递增角度 (deg)", {"switch_interlayer_rotate": [1]}),
    _f("interlayer_offset_x_mm", "Interlayer_offset_x", "层间错位 X", "melt", "mm", "float", None, None, None, "层间错位 X (mm; Hex 模式 0/1/2 对应 AAA/ABAB/ABCABC)"),
    _f("interlayer_offset_y_mm", "Interlayer_offset_y", "层间错位 Y", "melt", "mm", "float", None, None, None, "层间错位 Y 偏移 (mm)"),

    # 3. contour_support (15)
    _f("switch_contour", "Switch_contour", "开启轮廓扫描", "contour_support", "", "switch", 0, 1, None, "是否开启外/内轮廓扫描 (1/0)"),
    _f("power_contour_w", "Power_contour", "轮廓激光功率", "contour_support", "W", "float", 0.0, None, None, "轮廓扫描激光功率 (W)", _V_CONT),
    _f("scan_speed_contour_mm_s", "Scan_speed_contour", "轮廓扫描速度", "contour_support", "mm/s", "float", 0.001, None, None, "轮廓线扫速度 (mm/s)", _V_CONT),
    _f("contour_offset_mm", "Contour_offset", "轮廓偏置", "contour_support", "mm", "float", None, None, None, "rect 模式外轮廓尺寸偏置 (mm)", {"geometry_source": ["rect"], "switch_contour": [1]}),
    _f("beam_compensation_mm", "Beam_compensation", "光斑半宽补偿", "contour_support", "mm", "float", 0.0, None, None, "cli 首圈光斑半宽内缩量 (mm)", _V_CLI),
    _f("contour_loops", "Contour_loops", "轮廓扫描圈数", "contour_support", "", "int", 0, None, None, "cli 剥壳轮廓总圈数", _V_CONT_CLI),
    _f("contour_spacing_mm", "Contour_spacing", "多圈轮廓间距", "contour_support", "mm", "float", 0.001, None, None, "多圈轮廓之间的向内间距 (mm)", _V_CONT_CLI),
    _f("contour_hatch_overlap_mm", "Contour_hatch_overlap", "轮廓填充搭接量", "contour_support", "mm", "float", None, None, None, "轮廓边界与净填充域的重叠搭接量 (mm)", _V_CONT_CLI),
    _f("contour_seam_shift", "Contour_seam_shift", "接缝逐层错位", "contour_support", "", "switch", 0, 1, None, "是否逐层轮换闭合轮廓起终点接缝 (1/0)", _V_CONT_CLI),
    _f("contour_order", "Contour_order", "轮廓扫描顺序", "contour_support", "", "enum", None, None, [_opt("before_hatch", "先扫轮廓，后扫填充"), _opt("after_hatch", "先扫填充，后扫轮廓")], "轮廓与内部填充执行顺序", _V_CONT),
    _f("switch_support", "Switch_support", "开启底部网格支撑", "contour_support", "", "switch", 0, 1, None, "rect 模式底部 # 网格支撑开关 (1/0)", _V_RECT),
    _f("power_support_w", "Power_support", "支撑激光功率", "contour_support", "W", "float", 0.0, None, None, "支撑扫描激光功率 (W)"),
    _f("scan_speed_support_mm_s", "Scan_speed_support", "支撑扫描速度", "contour_support", "mm/s", "float", 0.001, None, None, "支撑线扫速度 (mm/s)"),
    _f("support_mesh_number_x", "Support_mesh_number_x", "支撑网格 X 线数", "contour_support", "", "int", 1, None, None, "rect 模式底部 # 网格 X 方向筋条数", _V_SUP),
    _f("support_mesh_number_y", "Support_mesh_number_y", "支撑网格 Y 线数", "contour_support", "", "int", 1, None, None, "rect 模式底部 # 网格 Y 方向筋条数", _V_SUP),

    # 4. zoning (20)
    _f("switch_adaptive_zoning", "Switch_adaptive_zoning", "启用特征分区自适应", "zoning", "", "switch", 0, 1, None, "是否启用上下表面/薄壁/Core 特征自适应分区 (1/0)", _V_CLI),
    _f("downskin_layers", "Downskin_layers", "下表面回溯层数", "zoning", "层", "int", 0, None, None, "向下对比回溯判断悬垂的层数", _V_ZONE),
    _f("upskin_layers", "Upskin_layers", "上表面前瞻层数", "zoning", "层", "int", 0, None, None, "向上对比前瞻判断暴露顶面的层数", _V_ZONE),
    _f("overhang_angle_threshold_deg", "Overhang_angle_threshold", "临界悬垂角", "zoning", "deg", "float", 0.0, 89.9, None, "临界自支撑悬垂角 (deg; 陡于此角不判悬垂)", _V_ZONE),
    _f("min_skin_width_mm", "Min_skin_width", "上下表面最小宽度", "zoning", "mm", "float", 0.0, None, None, "滤除微小假悬垂细条的最小宽度 (mm)", _V_ZONE),
    _f("thinwall_threshold_mm", "Thinwall_threshold", "薄壁半宽阈值", "zoning", "mm", "float", 0.01, None, None, "薄壁半宽阈值 w_thin (mm)", _V_ZONE),
    _f("zone_overlap_mm", "Zone_overlap", "相邻分区搭接宽度", "zoning", "mm", "float", 0.0, None, None, "相邻特征分区边界重叠搭接宽度 (mm)", _V_ZONE),
    _f("downskin_power_w", "Downskin_power", "下表面激光功率", "zoning", "W", "float", 0.0, None, None, "下表面激光功率 (W)", _V_ZONE),
    _f("downskin_speed_mm_s", "Downskin_speed", "下表面扫描速度", "zoning", "mm/s", "float", 0.001, None, None, "下表面线扫速度 (mm/s)", _V_ZONE),
    _f("downskin_strategy", "Downskin_strategy", "下表面熔融策略", "zoning", "", "enum", 0, 5, _ZONE_STRAT_OPTS, "下表面策略 (0=继承 Melt_strategy)", _V_ZONE),
    _f("downskin_dwell_s", "Downskin_dwell_time", "下表面点熔驻留时间", "zoning", "s", "float", 0.000001, None, None, "下表面采用点熔时的驻留时间 (s)", _V_ZONE),
    _f("upskin_power_w", "Upskin_power", "上表面激光功率", "zoning", "W", "float", 0.0, None, None, "上表面激光功率 (W)", _V_ZONE),
    _f("upskin_speed_mm_s", "Upskin_speed", "上表面扫描速度", "zoning", "mm/s", "float", 0.001, None, None, "上表面线扫速度 (mm/s)", _V_ZONE),
    _f("upskin_strategy", "Upskin_strategy", "上表面熔融策略", "zoning", "", "enum", 0, 5, _ZONE_STRAT_OPTS, "上表面策略 (0=继承 Melt_strategy)", _V_ZONE),
    _f("upskin_dwell_s", "Upskin_dwell_time", "上表面点熔驻留时间", "zoning", "s", "float", 0.000001, None, None, "上表面采用点熔时的驻留时间 (s)", _V_ZONE),
    _f("thinwall_power_w", "Thinwall_power", "薄壁激光功率", "zoning", "W", "float", 0.0, None, None, "薄壁区激光功率 (W)", _V_ZONE),
    _f("thinwall_speed_mm_s", "Thinwall_speed", "薄壁扫描速度", "zoning", "mm/s", "float", 0.001, None, None, "薄壁 Voronoi 中轴扫描速度 (mm/s)", _V_ZONE),
    _f("thinwall_strategy", "Thinwall_strategy", "薄壁填充方式", "zoning", "", "enum", None, None, [_opt("medial", "中轴线扫描 (Voronoi)"), _opt("spot", "定点点熔填充")], "薄壁特征区扫描方式", _V_ZONE),
    _f("thinwall_dwell_s", "Thinwall_dwell_time", "薄壁点熔驻留时间", "zoning", "s", "float", 0.000001, None, None, "薄壁采用 spot 策略时的驻留时间 (s)", _V_ZONE),
    _f("core_combine_layers", "Core_combine_layers", "核心区隔层合并", "zoning", "层", "int", 1, None, None, "Core 内部核区隔层合并倍率 (1=不合并; 2=每2层合并)", _V_ZONE),

    # 5. optimization (14)
    _f("switch_island_partition", "Switch_island_partition", "棋盘格岛屿分区", "optimization", "", "switch", 0, 1, None, "是否开启棋盘格分岛扫描 (1/0)"),
    _f("island_size_mm", "Island_size", "棋盘格岛尺寸", "optimization", "mm", "float", 0.2, None, None, "棋盘格分岛边长 (mm)", {"switch_island_partition": [1]}),
    _f("island_min_area_ratio", "Island_min_area_ratio", "小岛合并面积比", "optimization", "", "float", 0.0, 1.0, None, "小于此占岛面积比例的碎块自动并入邻岛", {"switch_island_partition": [1]}),
    _f("switch_monotone_decomp", "Switch_monotone_decomp", "单调连通分区（防跨孔）", "optimization", "", "switch", 0, 1, None, "凹区/多孔扫描线按连通区间单调拆岛减少跨孔空跳 (1/0)"),
    _f("switch_tsp_sort", "Switch_tsp_sort", "空跳路径优化 (TSP)", "optimization", "", "switch", 0, 1, None, "区域间最近邻 + 2-opt TSP 空跳排序开关 (1/0)"),
    _f("switch_upwind_sort", "Switch_upwind_sort", "逆风向分区排序", "optimization", "", "switch", 0, 1, None, "逆保护气流方向分层带排序开关 (1/0)"),
    _f("gas_flow_angle_deg", "Gas_flow_angle", "保护气流流向角", "optimization", "deg", "float", None, None, None, "保护气从进气到排气口的方向角 (deg)", {"switch_upwind_sort": [1]}),
    _f("jump_speed_estimate_mm_s", "Jump_speed_estimate", "空跳估算速度", "optimization", "mm/s", "float", 1.0, None, None, "用于五维评测与能耗估算的振镜空跳速度 (mm/s)"),
    _f("switch_short_vec_control", "Switch_short_vec_control", "短线降功与热控", "optimization", "", "switch", 0, 1, None, "开启短向量降功、等能量点熔转化与热弛豫等待补偿 (1/0)"),
    _f("short_vec_min_len_mm", "Short_vec_min_len", "最短线扫长度", "optimization", "mm", "float", 0.0, None, None, "低于此长度且允许点熔时自动转为等能量点熔 (mm)", {"switch_short_vec_control": [1]}),
    _f("short_vec_crit_len_mm", "Short_vec_crit_len", "降功临界长度", "optimization", "mm", "float", 0.0, None, None, "低于此长度按比例衰减激光功率防止过烧 (mm)", {"switch_short_vec_control": [1]}),
    _f("short_vec_min_power_ratio", "Short_vec_min_power_ratio", "短线最低功率比", "optimization", "", "float", 0.01, 1.0, None, "短向量功率线性衰减最低保持比例 alpha_min in (0, 1]", {"switch_short_vec_control": [1]}),
    _f("thermal_relax_time_s", "Thermal_relax_time", "回转冷却间隔", "optimization", "s", "float", 0.0, None, None, "锐角短向量回转时不足该间隔自动补足冷却等待 (s)", {"switch_short_vec_control": [1]}),
    _f("min_spot_dwell_s", "Min_spot_dwell", "最小点熔驻留时间", "optimization", "s", "float", 0.000001, None, None, "硬件允许的最小单点出光时间 (s; 须 >= 10^-Time_decimal_places)"),

    # 6. io_visual (12)
    _f("export_editable_vectors", "Export_editable_vectors", "导出可编辑轨迹层", "io_visual", "", "str", None, None, None, "导出 _vectors.csv 的层范围: 0 | all | 如 '1-5,10'"),
    _f("override_rules_path", "Override_rules_path", "跨层规则文件", "io_visual", "", "path", None, None, None, "可选 override_rules.json 路径 (支持相对路径)"),
    _f("switch_create_animation", "Switch_create_animation", "生成扫描动画 GIF", "io_visual", "", "switch", 0, 1, None, "离线 visualize 是否生成单层扫描动画 GIF (1/0)"),
    _f("scan_offset_visualize_mm", "Scan_offset_visualize", "出图参考线距", "io_visual", "mm", "float", 0.0, None, None, "离线动画/视图绘制间距参考 (mm)"),
    _f("spot_per_frame_visualize", "Spot_per_frame_visualize", "动画每帧点数", "io_visual", "点", "int", 1, None, None, "离线 GIF 动画点熔每帧绘制点数"),
    _f("switch_create_contour_view", "Switch_create_contour_view", "生成轮廓检查图", "io_visual", "", "switch", 0, 1, None, "离线输出轮廓与搭接检查图 (1/0)"),
    _f("switch_create_support_view", "Switch_create_support_view", "生成支撑检查图", "io_visual", "", "switch", 0, 1, None, "离线输出支撑结构检查图 (1/0)"),
    _f("switch_create_3d_html", "Switch_create_3d_html", "生成离线 3D HTML", "io_visual", "", "switch", 0, 1, None, "离线生成交互式 3D HTML 文件 (1/0)"),
    _f("switch_create_zone_view", "Switch_create_zone_view", "生成特征分区图", "io_visual", "", "switch", 0, 1, None, "离线输出特征分区检查图 (1/0)"),
    _f("switch_create_jump_view", "Switch_create_jump_view", "生成空跳对比图", "io_visual", "", "switch", 0, 1, None, "离线输出空跳优化前后对比图 (1/0)"),
    _f("switch_create_vector_id_view", "Switch_create_vector_id_view", "生成轨迹编号图", "io_visual", "", "switch", 0, 1, None, "离线输出带 #vec_id 与方向箭头的检查图 (1/0)"),
    _f("switch_create_local_view", "Switch_create_local spatial view", "生成单层热力图", "io_visual", "", "switch", 0, 1, None, "离线输出单层功率/速度着色热力图 (1/0)"),
]

CSV_KEY_TO_FIELD: Dict[str, str] = {
    item["csv_key"]: item["field"]
    for item in (*GLOBAL_SCHEMA, *PART_SCHEMA)
}


def get_config_schema() -> Dict[str, Any]:
    """导出完整 CSV 参数 Schema 元数据（6 分组、GlobalConfig 8 项 + PartConfig 94 项）。"""
    return {
        "groups": GROUPS,
        "global_fields": GLOBAL_SCHEMA,
        "part_fields": PART_SCHEMA,
        "total_count": len(GLOBAL_SCHEMA) + len(PART_SCHEMA),
    }
