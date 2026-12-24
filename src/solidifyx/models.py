"""SolidifyX v2.0 核心数据模型、语义扫描向量与湖大 PBF-LB 协议常量定义。

功能职责：
    集中管理 SolidifyX 编译器的全局配置（`GlobalConfig`）、单零件配置（`PartConfig`）、
    语义化扫描向量中间表示（`ScanVector`）、审计结果模型（`AuditReport`）及实机协议常量。

坐标系与物理量纲约定：
    1. `ScanVector` 中的端点坐标 `(x1, y1, x2, y2)` 均为**相对当前零件原点的局部坐标（mm）**；
    2. `PartConfig` 中的 `(cx_mm, cy_mm)` 与 `GlobalConfig` 中的基板尺寸均为**基板全局坐标（mm）**；
    3. 激光功率单位为 `W`，线扫速度单位为 `mm/s`，点熔驻留与等待时间单位为 `s`，层厚单位为 `um`。

协议防呆说明：
    依据《湖大 PBF-LB 机器文件协议说明》，仅第 1~4 列坐标需强制量化至 `0.001 mm`（3 位小数），
    第 6~8 列（点熔驻留时间与等待时间）默认采用高精度 `%.6f`（1 us 分辨率），避免短线等效点熔
    与热弛豫等待在 `%.3f` 下被截断为 `0.000`。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Literal, Optional, Tuple

# ==============================================================================
# 1. 湖大 PBF-LB 实机协议与计算几何全局常量
# ==============================================================================
EPSILON: float = 1e-9
COORD_DECIMALS: int = 3          # 第 1~4 列 XY 坐标量化精度（0.001 mm），用于匹配 PLC if 判等
POWER_DECIMALS: int = 3          # 第 5 列激光功率小数位（W）
SPEED_DECIMALS: int = 3          # 第 6 列线扫速度小数位（mm/s）
DEFAULT_TIME_DECIMALS: int = 6   # 第 6~8 列点熔驻留与等待时间默认小数位（1 us 分辨率）

Z_MERGE_TOLERANCE_MM: float = 1e-4     # 多 CLI 文件全局 Z 高度归并容差（mm）
POLYLINE_CLEAN_EPS_MM: float = 1e-5    # CLI 轮廓清洗时的重复点/退化微边滤除阈值（mm）
SUSPICIOUS_DWELL_MAX_S: float = 10.0   # 单点驻留时间告警阈值，用于拦截“把扫描速度当驻留时间”的误判

# v1.0 实机已验证的 layer_setting.txt 末行键名；若固件升级为 PDF 第一页写法，可在此一键切换
LAYER_SETTING_WAIT_AFTER_KEY: str = "wait_time_after_melt_laser1 (second)"

LINE_MELT_STRATEGIES: Tuple[int, ...] = (1, 4, 5)
SPOT_MELT_STRATEGIES: Tuple[int, ...] = (2, 3)
VALID_MELT_STRATEGIES: Tuple[int, ...] = (1, 2, 3, 4, 5)

# 语义类型别名
GeometrySource = Literal["cli", "rect"]
CoordinateMode = Literal["keep_magics", "override"]
ContourOrder = Literal["before_hatch", "after_hatch"]
EmptyLayerPolicy = Literal["placeholder", "error"]
ZoneType = Literal["contour", "core", "downskin", "upskin", "thinwall", "support"]
ThinwallStrategy = Literal["medial", "spot"]
LineInterlaceMode = Literal["sequential", "halving"]
PureScanMode = Literal["adaptive", "full_spot", "full_line"]


def quantize_coord_mm(value_mm: float, decimals: int = COORD_DECIMALS) -> float:
    """将坐标值按协议精度（默认 0.001 mm）量化，并消除负零 `-0.0` 歧义。

    参数：
        value_mm: 待量化的单轴坐标值（单位：mm，局部或全局坐标）。
        decimals: 小数保留位数，默认 3（对应 0.001 mm）。

    返回：
        量化后的标准浮点数（保证不会返回 `-0.0`）。
    """
    fval = float(value_mm)
    if not math.isfinite(fval):
        raise ValueError(f"坐标值必须为有限数值: {value_mm!r}")
    rounded = round(fval, decimals)
    return 0.0 if rounded == 0.0 else rounded


@dataclass
class ScanVector:
    """单条激光扫描指令（线扫向量或定点点熔）的语义化中间表示。

    功能职责：
        作为路径规划器、两阶段可编辑 CSV（`_vectors.csv`）、GUI 逐向量编辑器与
        湖大机器文件编译器之间的统一数据载体。

    物理量纲与坐标系：
        - `x1, y1, x2, y2`: 零件局部坐标系下的起点与终点坐标（单位：mm）。
        - `power_w`: 激光功率（单位：W，非负）。
        - `speed_or_dwell`: 当 `is_spot=False` 时为扫描速度（mm/s，>0）；
          当 `is_spot=True` 时为单点驻留出光时间（s，>0）。
        - `before_wait_s`, `after_wait_s`: 出光前/后等待时间（单位：s，非负）。

    退化与防呆规则：
        在 `format_protocol_line()` 序列化前，必须先对第 1~4 列执行 0.001 mm 量化，
        再判定线扫向量是否因量化坍缩为起终点重合，从根源避免 PLC 将线扫误判为长时驻留点熔。
    """

    x1: float
    y1: float
    x2: float
    y2: float
    power_w: float
    speed_or_dwell: float
    before_wait_s: float = 0.0
    after_wait_s: float = 0.0
    is_spot: bool = False
    zone: ZoneType = "core"
    vec_id: int = 1
    exec_order: int = 1
    enabled: bool = True
    reverse_dir: bool = False
    island_id: int = 0
    round_id: int = 0

    @property
    def length_mm(self) -> float:
        """返回向量在零件局部平面内的欧氏长度（单位：mm；点熔为 0.0）。"""
        if self.is_spot:
            return 0.0
        return math.hypot(self.x2 - self.x1, self.y2 - self.y1)

    @property
    def angle_deg(self) -> float:
        """返回向量方向角（单位：度，范围 (-180, 180]；点熔返回 0.0）。"""
        if self.is_spot:
            return 0.0
        dx = self.x2 - self.x1
        dy = self.y2 - self.y1
        if abs(dx) <= EPSILON and abs(dy) <= EPSILON:
            return 0.0
        return math.degrees(math.atan2(dy, dx))

    def effective_endpoints(self) -> Tuple[float, float, float, float]:
        """根据 `reverse_dir` 标志返回实际执行时的起终点局部坐标（单位：mm）。"""
        if self.is_spot:
            return (self.x1, self.y1, self.x1, self.y1)
        if self.reverse_dir:
            return (self.x2, self.y2, self.x1, self.y1)
        return (self.x1, self.y1, self.x2, self.y2)

    def quantized_endpoints(self) -> Tuple[float, float, float, float]:
        """按 0.001 mm 协议精度量化有效起终点坐标（单位：mm）。

        若为点熔指令（`is_spot=True`），强制使终点坐标严格等于起点坐标，
        确保倍福 PLC 端 `X_start == X_end and Y_start == Y_end` 判断 100% 命中点熔分支。
        """
        ex1, ey1, ex2, ey2 = self.effective_endpoints()
        rx1 = quantize_coord_mm(ex1, COORD_DECIMALS)
        ry1 = quantize_coord_mm(ey1, COORD_DECIMALS)
        if self.is_spot:
            return (rx1, ry1, rx1, ry1)
        rx2 = quantize_coord_mm(ex2, COORD_DECIMALS)
        ry2 = quantize_coord_mm(ey2, COORD_DECIMALS)
        return (rx1, ry1, rx2, ry2)

    def with_applied_direction(self) -> "ScanVector":
        """返回一个已将 `reverse_dir` 兑现为真实起终点坐标交换的新副本。"""
        ex1, ey1, ex2, ey2 = self.effective_endpoints()
        return ScanVector(
            x1=ex1,
            y1=ey1,
            x2=ex2,
            y2=ey2,
            power_w=self.power_w,
            speed_or_dwell=self.speed_or_dwell,
            before_wait_s=self.before_wait_s,
            after_wait_s=self.after_wait_s,
            is_spot=self.is_spot,
            zone=self.zone,
            vec_id=self.vec_id,
            exec_order=self.exec_order,
            enabled=self.enabled,
            reverse_dir=False,
            island_id=self.island_id,
            round_id=self.round_id,
        )

    def format_protocol_line(
        self,
        time_decimals: int = DEFAULT_TIME_DECIMALS,
        min_spot_dwell_s: float = 0.0,
    ) -> str:
        """按湖大 8 列分列精度协议格式化为单行文本指令。

        参数：
            time_decimals: 第 6~8 列时间字段小数位数（3~6，默认 6）。
            min_spot_dwell_s: 硬件允许的最小点熔驻留时间下限（单位：s）。

        返回：
            空格分隔的 8 列协议字符串。

        异常：
            ValueError: 当参数非法（负功率、非正速度/驻留时间、小于下限）或
                非点熔线扫向量在 0.001 mm 量化后起终点重合时抛出。
        """
        if not (3 <= time_decimals <= 6):
            raise ValueError(f"time_decimals 必须在 [3, 6] 范围内，当前为 {time_decimals}")

        ex1, ey1, ex2, ey2 = self.effective_endpoints()
        if not all(math.isfinite(v) for v in (ex1, ey1, ex2, ey2, self.before_wait_s, self.after_wait_s)):
            raise ValueError(
                f"向量 vec_id={self.vec_id} 存在非有限坐标或等待时间: "
                f"({ex1}, {ey1})->({ex2}, {ey2}), before={self.before_wait_s}, after={self.after_wait_s}"
            )

        rx1, ry1, rx2, ry2 = self.quantized_endpoints()

        # 核心防呆：先量化至 0.001 mm，再检查线扫是否坍缩为单点
        if not self.is_spot and (rx1 == rx2 and ry1 == ry2):
            raise ValueError(
                f"向量 vec_id={self.vec_id} (zone={self.zone}) 在 0.001 mm 量化后"
                f"起终点重合为 ({rx1:.3f}, {ry1:.3f})，PLC 将误判为点熔！"
            )

        if not math.isfinite(self.power_w) or self.power_w < 0.0:
            raise ValueError(f"向量 vec_id={self.vec_id} 功率非法: {self.power_w} W")
        if not math.isfinite(self.speed_or_dwell) or self.speed_or_dwell <= 0.0:
            raise ValueError(
                f"向量 vec_id={self.vec_id} 速度/驻留时间必须 > 0，当前为 {self.speed_or_dwell}"
            )
        if self.before_wait_s < 0.0 or self.after_wait_s < 0.0:
            raise ValueError(
                f"向量 vec_id={self.vec_id} 等待时间不能为负: "
                f"before={self.before_wait_s}, after={self.after_wait_s}"
            )
        if self.is_spot and self.speed_or_dwell < min_spot_dwell_s - EPSILON:
            raise ValueError(
                f"点熔向量 vec_id={self.vec_id} 驻留时间 {self.speed_or_dwell:.6f} s "
                f"低于硬件下限 Min_spot_dwell={min_spot_dwell_s:.6f} s"
            )

        p_val = round(float(self.power_w), POWER_DECIMALS)
        p_val = 0.0 if p_val == 0.0 else p_val

        col6_decimals = time_decimals if self.is_spot else SPEED_DECIMALS
        col6_val = round(float(self.speed_or_dwell), col6_decimals)
        col6_val = 0.0 if col6_val == 0.0 else col6_val
        if col6_val <= 0.0:
            kind_label = "点熔驻留时间" if self.is_spot else "扫描速度"
            raise ValueError(
                f"向量 vec_id={self.vec_id} {kind_label} {self.speed_or_dwell} "
                f"在 {col6_decimals} 位小数量化后变为 {col6_val:.{col6_decimals}f}，禁止写出非正指令！"
            )
        if self.is_spot and col6_val < min_spot_dwell_s - EPSILON:
            raise ValueError(
                f"点熔向量 vec_id={self.vec_id} 量化后驻留时间 {col6_val:.{time_decimals}f} s "
                f"低于硬件下限 Min_spot_dwell={min_spot_dwell_s:.6f} s"
            )

        bw_val = round(float(self.before_wait_s), time_decimals)
        bw_val = 0.0 if bw_val == 0.0 else bw_val
        aw_val = round(float(self.after_wait_s), time_decimals)
        aw_val = 0.0 if aw_val == 0.0 else aw_val

        p_str = f"{p_val:.{POWER_DECIMALS}f}"
        col6_str = f"{col6_val:.{col6_decimals}f}"
        bw_str = f"{bw_val:.{time_decimals}f}"
        aw_str = f"{aw_val:.{time_decimals}f}"

        return (
            f"{rx1:.{COORD_DECIMALS}f} {ry1:.{COORD_DECIMALS}f} "
            f"{rx2:.{COORD_DECIMALS}f} {ry2:.{COORD_DECIMALS}f} "
            f"{p_str} {col6_str} {bw_str} {aw_str}"
        )


@dataclass
class GlobalConfig:
    """全局设备、基板与跨零件共享协议配置（对应 CSV 第 C 列全局字段）。

    物理单位约定：
        - `base_plate_x_mm`, `base_plate_y_mm`: 成形基板 X/Y 边长（单位：mm，原点在基板中心）；
        - `layer_thickness_um`: 逐层铺粉厚度列表（单位：um）；
        - `wait_before_layer_s`, `wait_after_layer_s`: 每层扫描前/后等待时间列表（单位：s）。
    """

    base_plate_x_mm: float = 50.0
    base_plate_y_mm: float = 50.0
    layer_thickness_um: List[float] = field(default_factory=lambda: [30.0])
    wait_before_layer_s: List[float] = field(default_factory=lambda: [0.0])
    wait_after_layer_s: List[float] = field(default_factory=lambda: [5.0])
    time_decimal_places: int = DEFAULT_TIME_DECIMALS
    empty_layer_policy: EmptyLayerPolicy = "placeholder"
    visualize_max_dpi: int = 300


@dataclass
class PartConfig:
    """单个成形零件的几何源、工艺参数、特征分区及导出/可视化配置。

    功能职责：
        同时承载 v1.0 `rect` 模式矩形试样参数与 v2.0 `cli` 模式复杂切片规划参数，
        保证老工艺 CSV 配置表无需改动即可兼容运行。

    坐标系约定：
        - `cx_mm`, `cy_mm`: 零件局部原点在成形基板全局坐标系中的 X/Y 位置（mm）；
          在 `cli` + `keep_magics` 模式下，由编译器自动按全局包围盒中心推算并平移切片坐标。
    """

    part_id: int
    laser_no: int = 1
    geometry_source: GeometrySource = "rect"
    cli_file_path: str = ""
    support_cli_file_path: str = ""
    support_entity_ids: List[int] = field(default_factory=list)
    coordinate_mode: CoordinateMode = "keep_magics"

    # 基板全局位置与起止层（cli 模式下如留空将由全局 Z 网格自动推算）
    cx_mm: float = 0.0
    cy_mm: float = 0.0
    layer_start: int = 1
    layer_end: int = 1

    # v1.0 rect 兼容几何字段（mm）
    sample_size_x_mm: float = 10.0
    sample_size_y_mm: float = 10.0
    melt_strategy: int = 1  # 1=平行线扫, 2=矩形点熔, 3=蜂窝点熔, 4=回形线(外->内), 5=回形线(内->外)
    line_interlace_mode: LineInterlaceMode = "sequential"  # sequential=顺序跳线, halving=对半最大间距插空
    pure_scan_mode: PureScanMode = "adaptive"  # adaptive=自适应混合, full_spot=严格全点熔, full_line=严格全线扫

    # 基础填充参数
    power_hatch_w: float = 100.0
    scan_speed_hatch_mm_s: float = 500.0
    line_offset_hatch_mm: float = 0.1
    line_order_hatch: int = 1
    rotate_angle_deg: float = 0.0
    switch_interlayer_rotate: int = 1
    interlayer_rotate_step_deg: float = 67.0  # cli 模式下默认层间旋转 67 度
    interlayer_offset_x_mm: float = 0.0
    interlayer_offset_y_mm: float = 0.0

    # 点熔工艺参数
    spot_dwell_time_s: List[float] = field(default_factory=lambda: [0.002])
    spot_offset_x_mm: float = 0.05
    spot_offset_y_mm: float = 0.05
    spot_order_x: int = 1
    spot_order_y: int = 1
    wait_before_melt_s: float = 0.0
    wait_after_melt_s: float = 0.0
    wait_after_round_s: float = 0.0

    # 轮廓与剥壳参数（cli 使用 beam_compensation/spacing/overlap；rect 兼容 contour_offset）
    switch_contour: int = 1
    power_contour_w: float = 100.0
    scan_speed_contour_mm_s: float = 500.0
    contour_offset_mm: float = 0.0
    beam_compensation_mm: float = 0.04
    contour_loops: int = 1
    contour_spacing_mm: float = 0.08
    contour_hatch_overlap_mm: float = 0.02
    contour_seam_shift: int = 1
    contour_order: ContourOrder = "before_hatch"

    # 支撑参数（rect 底部 # 网格 + cli 支撑参数）
    switch_support: int = 0
    power_support_w: float = 80.0
    scan_speed_support_mm_s: float = 600.0
    support_mesh_number_x: int = 2
    support_mesh_number_y: int = 2

    # 特征分区参数（Milestone 2 核心消费，Milestone 1 预留配置解析）
    switch_adaptive_zoning: int = 1
    downskin_layers: int = 1
    upskin_layers: int = 1
    overhang_angle_threshold_deg: float = 45.0
    min_skin_width_mm: float = 0.15
    thinwall_threshold_mm: float = 0.25
    zone_overlap_mm: float = 0.02
    downskin_power_w: float = 80.0
    downskin_speed_mm_s: float = 700.0
    downskin_strategy: int = 0          # 0=继承 Melt_strategy, 1..5 同上
    downskin_dwell_s: float = 0.0015
    upskin_power_w: float = 90.0
    upskin_speed_mm_s: float = 600.0
    upskin_strategy: int = 0            # 0=继承 Melt_strategy, 1..5 同上
    upskin_dwell_s: float = 0.0018
    thinwall_power_w: float = 85.0
    thinwall_speed_mm_s: float = 650.0
    thinwall_strategy: ThinwallStrategy = "medial"  # medial=Voronoi中轴线扫, spot=点熔
    thinwall_dwell_s: float = 0.0015
    core_combine_layers: int = 1

    # 分区、TSP 优化与短向量调控参数
    switch_island_partition: int = 0
    island_size_mm: float = 5.0
    island_min_area_ratio: float = 0.15
    switch_monotone_decomp: int = 0
    switch_tsp_sort: int = 0
    switch_upwind_sort: int = 0         # 1=按保护气流向逆风带分层排序
    gas_flow_angle_deg: float = 0.0
    jump_speed_estimate_mm_s: float = 2500.0
    switch_short_vec_control: int = 1   # 1=开启短向量降功、等能量点熔与热弛豫冷却补偿
    short_vec_min_len_mm: float = 0.05
    min_spot_dwell_s: float = 0.000050
    short_vec_crit_len_mm: float = 0.40
    short_vec_min_power_ratio: float = 0.55
    thermal_relax_time_s: float = 0.002

    # 逐向量编辑与跨层规则
    export_editable_vectors: str = "0"
    override_rules_path: str = ""

    # 可视化开关
    switch_create_animation: int = 0
    scan_offset_visualize_mm: float = 0.0
    spot_per_frame_visualize: int = 100
    switch_create_local_view: int = 1
    switch_create_contour_view: int = 0
    switch_create_support_view: int = 0
    switch_create_3d_html: int = 0
    switch_create_zone_view: int = 0
    switch_create_jump_view: int = 0
    switch_create_vector_id_view: int = 0


@dataclass
class AuditReport:
    """湖大 PBF-LB 机器文件输出目录自动协议审计报告。

    属性说明：
        passed: True 表示全部强制协议项与物理约束通过（允许存在非致命 warnings）。
        errors: 阻塞上机打印的协议错误列表。
        warnings: 建议关注但未阻断编译的提示信息列表。
        checked_files: 已校验的层轨迹文件总数。
        total_vectors: 已校验的指令总行数。
        spot_vectors: 定点点熔指令总行数。
        line_vectors: 线性扫描指令总行数。
    """

    passed: bool
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    checked_files: int = 0
    total_vectors: int = 0
    spot_vectors: int = 0
    line_vectors: int = 0
    report_path: Optional[str] = None
