# SolidifyX v2.0 工程不变量与架构红线 (`INVARIANTS.md`)

本文件固化 **湖大 PBF-LB 机器文件编译内核** 的硬性协议约束、计算几何红线、共享字段语义契约及内核/外围解耦边界。任何重构或新增工艺特性均不得破坏以下不变量。

---

## 1. 湖大 8 列机器文件协议与数值精度红线

1. **目录与层区间完备性**：
   - 工程根目录包含 `layer_setting.txt`、`manifest.json`、`audit_report.json`；`laser1/` 仅包含纯机台 `.txt` 文件（`laser_1_position.txt` 与逐层 `laser_1_part_{i}_layer_{j}.txt`），`EditableVectors/` 与按需生成的 `VisualOutput/` 均位于工程根目录；
   - `laser1/laser_1_position.txt` 中零件编号 `part_id` 严格从 `1` 起连续递增，且 `max(layer_number_end) == total_layer_number`；
   - 每个零件 `[layer_number_start, layer_number_end]` 闭区间内每一整数层必须生成连续 `laser_1_part_{i}_layer_{j}.txt`（`cli` 须覆盖实体+支撑联合起止层；`rect` 开启底部支撑时 `layer_start = 1`）。
2. **先量化、后校验、再输出（严禁写出 `0.000` / 假点熔）**：
   - 第 1~4 列局部坐标 `(X1, Y1, X2, Y2)` 强制量化至 `0.001 mm`（消除 `-0.0`）；
   - `is_spot=False` 的线扫指令在量化后不得出现 `rx1 == rx2 and ry1 == ry2`，防止倍福 PLC 误判为定点点熔；
   - 第 5 列功率 `>= 0`（`%.3f`）；第 6 列线扫速度（`%.3f`）或点熔驻留时间（`%.{time_decimal_places}f`，`3 <= time_decimal_places <= 6`）在**舍入之后**仍必须严格 `> 0`，且点熔须满足 `col6_rounded >= min_spot_dwell_s`；
   - 当配置允许产出点熔向量（非 `full_line` 且含点熔策略、薄壁点熔或短线转点熔）时，`min_spot_dwell_s >= 10 ** (-time_decimal_places)`；全局 `wait_before_layer_s` 与 `wait_after_layer_s` 均必须 `>= 0`。
3. **全局基板边界**：
   - 所有轨迹坐标还原到全局 `(cx_mm, cy_mm)` 后不得超出 `[-base_plate_x_mm/2, +base_plate_x_mm/2] × [-base_plate_y_mm/2, +base_plate_y_mm/2]`。

---

## 2. Shapely 计算几何与坐标系红线

1. **禁止裸 `MultiPolygon` 拼接**：
   - 严禁使用 `MultiPolygon(list(a.geoms) + list(b.geoms))` 拼接可能接触、共边或重叠的多边形集合；
   - 一律先通过 `shapely.ops.unary_union([...])` 再经 `_ensure_multipolygon(...)` 规范化，并确保任意中间几何与 `PartPlacement.global_footprint` 满足 `.is_valid == True`。
2. **空几何与自相交修复保护**：
   - 所有包围盒读取（`.bounds`）前必须判空（`if geom.is_empty`）；
   - `make_valid` 修复自相交多边形后必须同时保留有效外环与 `sub.interiors` 内孔，交由奇偶深度树统一重建。
3. **局部 vs 全局坐标系隔离**：
   - `ScanVector` 与 `EditableVectors/*.csv`、`laser_1_part_{i}_layer_{j}.txt` 一律采用**零件局部坐标（mm）**；
   - `PartPlacement.(global_cx_mm, global_cy_mm)` 与 `laser_1_position.txt` 采用**基板全局坐标（mm）**。

---

## 3. 共享字段单一语义契约与配置校验

1. **`round_id` 语义隔离**：
   - `round_id > 0` 仅表示隔行线扫或跳点阵的“热扩散冷却子轮次”（`optimize_scan_path` 按 `(zone, island_id, round_id)` 建块并锁死同 `zone` 内轮次先后，严禁 4-State DP 翻转多轮点熔或携带 `wait_after_round_s` 的点熔块内点序）；
   - **禁止语义过载**：回形线（`melt_strategy in (4, 5)`）不得使用 `round_id` 编码圈号，在优化器中按 `(zone, island_id)` 聚合成单个锁序块，严禁跨岛按圈拆散。
2. **`pure_scan_mode` 纯度约束**：
   - `full_spot` 产物必须保证 `line_vectors == 0`；`full_line` 产物必须保证 `spot_vectors == 0`；
   - `apply_preset_to_part` 切换任意预设时必须显式重置 `pure_scan_mode` 及互斥策略字段，确保任意预设两两互切均能通过 `validate_part_config`。
3. **路径解析与热补偿规则**：
   - CSV 路径类键（`Cli_file_path`, `Support_cli_file_path`, `Override_rules_path`）不得按 `#` 截断行内注释；
   - 规则 C 热弛豫等待计算 `dt` 必须计入已有的 `curr_v.after_wait_s + next_v.before_wait_s`，仅在总间隔不足 `thermal_relax_time_s` 时补足差值。

---

## 4. 内核/外围解耦与 Single Source of Truth 边界

1. **纯编译内核零渲染/零 GUI 依赖**：
   - 核心编译链路（`compile_project_from_csv`、`solidifyx build` 默认模式）严禁在顶层或编译路径中导入 `tkinter`、`matplotlib` 或 `visualizer*`；
   - 所有 `src/solidifyx/**/*.py` 模块严禁导入 `tkinter`，全包严禁使用 `matplotlib.pyplot` 与 `matplotlib.use()`，单文件篇幅维持在 `<= 600` 行。
2. **只读契约输出**：
   - 编译内核仅输出机器文件、`manifest.json`、`audit_report.json` 与按需 `EditableVectors/*.csv`；离线可视化（`solidifyx visualize`、`--with-visuals`）与本地 Web 工作台（`web/`、`frontend/`）基于工程目录与 `manifest.json` 消费只读产物，修改操作仅通过受控回编与 `engine/audit.py` 重审计写回。
3. **排布与安全边界 Single Source of Truth**：
   - `engine/pipeline.py` 与 `web/`（经由 `web/config_service.py` / `web/serializers.py` 调用 `preview_layout_from_configs`）必须共同调用 `geometry/layout.py` 中的 `prepare_project_layout(...)` 完成 CLI 索引、全局 Z 网格对齐、实体+支撑联合层区间计算及逐层碰撞检测，严禁在前端或 Web 层重复实现几何排布逻辑；
   - 配置校验与路径解析统一收敛至 `config/config_validation.py`、`utils/path_utils.py` 与 `utils/io_utils.py`，本地 Web 服务通过 `web/security.py` 强制回环来源校验（防 DNS 重绑定）、请求体上限与工程级并发写锁。
