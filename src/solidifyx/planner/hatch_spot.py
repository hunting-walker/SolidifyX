"""任意多边形矩形/蜂窝定点点熔裁剪规划器（继承 v1.0 跳点子轮次与堆垛工艺）。

功能职责：
    1. 完整继承 v1.0 的 **Spot-Rectangle（策略 2）** 与 **Spot-Hexagonal（策略 3）** 点阵生成逻辑：
       - `Spot_order_x/y` 微步跳点子轮次；
       - 蜂窝点阵 `60°` 层间旋转与 `AAA (0) / ABAB (1) / ABCABC (2)` 堆垛平移；
       - 每轮子 pass 末尾点自动叠加 `Wait_time_after_round` 额外冷却等待时间。
    2. 通过 `shapely.contains_xy` 向量化批量裁切至任意复杂凹多边形/带孔 `MultiPolygon` 内部。

坐标系约定：
    全部点位坐标为零件局部坐标（单位：mm），生成 `ScanVector(..., is_spot=True)`。
"""

from __future__ import annotations

import math
from typing import List, Tuple

import numpy as np
from shapely import contains_xy
from shapely.geometry import MultiPolygon

from ..utils.io_utils import ceil_to_decimals
from ..models import DEFAULT_TIME_DECIMALS, EPSILON, PartConfig, ScanVector, ZoneType


def _snake_grid_rows(x_sorted: np.ndarray, y_sorted: np.ndarray) -> np.ndarray:
    """行扫蛇形排序：按 Y 逐行推进，奇数行翻转 X 扫描方向以减少空跳。"""
    nx, ny = x_sorted.size, y_sorted.size
    if nx == 0 or ny == 0:
        return np.empty((0, 2), dtype=np.float64)
    x_grid = np.broadcast_to(x_sorted, (ny, nx)).copy()
    x_grid[1::2] = x_grid[1::2, ::-1]
    y_grid = np.broadcast_to(y_sorted[:, None], (ny, nx))
    return np.column_stack((x_grid.ravel(), y_grid.ravel()))


def _snake_grid_cols(x_sorted: np.ndarray, y_sorted: np.ndarray) -> np.ndarray:
    """列扫蛇形排序：按 X 逐列推进，奇数列翻转 Y 扫描方向。"""
    nx, ny = x_sorted.size, y_sorted.size
    if nx == 0 or ny == 0:
        return np.empty((0, 2), dtype=np.float64)
    y_grid = np.broadcast_to(y_sorted, (nx, ny)).copy()
    y_grid[1::2] = y_grid[1::2, ::-1]
    x_grid = np.broadcast_to(x_sorted[:, None], (nx, ny))
    return np.column_stack((x_grid.ravel(), y_grid.ravel()))


def _generate_rect_spot_rounds(
    bounds: Tuple[float, float, float, float],
    part_cfg: PartConfig,
    d_layer: int,
) -> List[np.ndarray]:
    """按 v1.0 Rect 点阵微步子轮次在包围盒内生成分轮候选点集。"""
    xmin, ymin, xmax, ymax = bounds
    o_x = max(int(part_cfg.spot_order_x), 1)
    o_y = max(int(part_cfg.spot_order_y), 1)
    micro_x = max(float(part_cfg.spot_offset_x_mm), 0.005)
    micro_y = max(float(part_cfg.spot_offset_y_mm), 0.005)
    macro_x = micro_x * o_x
    macro_y = micro_y * o_y

    mode = (d_layer % 4) if part_cfg.switch_interlayer_rotate == 1 else 0
    shift_x = part_cfg.interlayer_offset_x_mm if d_layer % 2 == 1 else 0.0
    shift_y = part_cfg.interlayer_offset_y_mm if d_layer % 2 == 1 else 0.0

    pad_x = macro_x + abs(shift_x)
    pad_y = macro_y + abs(shift_y)
    n_min = int(math.floor((xmin - pad_x) / macro_x)) - 1
    n_max = int(math.ceil((xmax + pad_x) / macro_x)) + 1
    m_min = int(math.floor((ymin - pad_y) / macro_y)) - 1
    m_max = int(math.ceil((ymax + pad_y) / macro_y)) + 1

    x_base = np.arange(n_min, n_max + 1, dtype=np.float64) * macro_x
    y_base = np.arange(m_min, m_max + 1, dtype=np.float64) * macro_y

    x_micro = [i * micro_x for i in range(o_x)]
    y_micro = [j * micro_y for j in range(o_y)]

    tasks: List[Tuple[float, float]] = []
    if mode == 0:
        tasks = [(ox, oy) for oy in y_micro for ox in x_micro]
    elif mode == 1:
        tasks = [(ox, oy) for ox in reversed(x_micro) for oy in y_micro]
    elif mode == 2:
        tasks = [(ox, oy) for oy in reversed(y_micro) for ox in reversed(x_micro)]
    else:
        tasks = [(ox, oy) for ox in x_micro for oy in reversed(y_micro)]

    rounds: List[np.ndarray] = []
    for ox, oy in tasks:
        xs = x_base + (shift_x + ox)
        ys = y_base + (shift_y + oy)
        xs = xs[(xs >= xmin - EPSILON) & (xs <= xmax + EPSILON)]
        ys = ys[(ys >= ymin - EPSILON) & (ys <= ymax + EPSILON)]
        if xs.size == 0 or ys.size == 0:
            continue
        if mode == 0:
            chunk = _snake_grid_rows(np.sort(xs), np.sort(ys))
        elif mode == 1:
            chunk = _snake_grid_cols(np.sort(xs)[::-1].copy(), np.sort(ys))
        elif mode == 2:
            chunk = _snake_grid_rows(np.sort(xs)[::-1].copy(), np.sort(ys)[::-1].copy())
        else:
            chunk = _snake_grid_cols(np.sort(xs), np.sort(ys)[::-1].copy())
        if chunk.size:
            rounds.append(chunk)
    return rounds


def _generate_hex_spot_rounds(
    bounds: Tuple[float, float, float, float],
    part_cfg: PartConfig,
    d_layer: int,
) -> List[np.ndarray]:
    """按 v1.0 Hex 蜂窝微步子轮次（60° 旋转 + AAA/ABAB/ABCABC 堆垛）生成分轮候选点集。"""
    xmin, ymin, xmax, ymax = bounds
    o_x = max(int(part_cfg.spot_order_x), 1)
    v_x = max(float(part_cfg.spot_offset_x_mm), 0.005)
    v_y = v_x * (math.sqrt(3.0) / 2.0)
    u_x = v_x * o_x
    u_y = u_x * (math.sqrt(3.0) / 2.0)

    n_min = int(math.floor((xmin - u_x) / u_x)) - 2
    n_max = int(math.ceil((xmax + u_x) / u_x)) + 2
    m_min = int(math.floor((ymin - u_y) / u_y)) - 2
    m_max = int(math.ceil((ymax + u_y) / u_y)) + 2

    r_arr = np.arange(m_min, m_max + 1, dtype=np.float64)
    c_arr = np.arange(n_min, n_max + 1, dtype=np.float64)
    r_grid, c_grid = np.meshgrid(r_arr, c_arr, indexing="ij")
    r_int = r_grid.astype(np.int64)
    macro_x_flat = (c_grid * u_x + np.where(r_int % 2 != 0, u_x / 2.0, 0.0)).ravel()
    macro_y_flat = (r_grid * u_y).ravel()

    base_tasks = [(i * v_x + j * (v_x / 2.0), j * v_y) for j in range(o_x) for i in range(o_x)]

    rot_angles = [0.0, 60.0, 120.0, 180.0, 240.0, 300.0]
    angle = rot_angles[d_layer % 6] if part_cfg.switch_interlayer_rotate == 1 else 0.0
    rad = math.radians(angle)
    scan_dx, scan_dy = math.cos(rad), math.sin(rad)
    step_dx, step_dy = -math.sin(rad), math.cos(rad)

    # 堆垛偏移：0=AAA, 1=ABAB, 2=ABCABC
    stacking_mode = int(round(part_cfg.interlayer_offset_x_mm))
    shift_x, shift_y = 0.0, 0.0
    if stacking_mode == 1 and d_layer % 2 == 1:
        shift_x, shift_y = v_x / 2.0, v_y / 3.0
    elif stacking_mode == 2:
        rem = d_layer % 3
        if rem == 1:
            shift_x, shift_y = v_x / 2.0, v_y / 3.0
        elif rem == 2:
            shift_x, shift_y = 0.0, 2.0 * v_y / 3.0

    # 按横向步进投影分组蛇形排序微步子任务
    tasks_proj = [
        (ox, oy, round(ox * step_dx + oy * step_dy, 5), round(ox * scan_dx + oy * scan_dy, 5))
        for ox, oy in base_tasks
    ]
    tasks_proj.sort(key=lambda t: t[2])
    task_rows: List[List[Tuple[float, float, float, float]]] = []
    for item in tasks_proj:
        if not task_rows or abs(item[2] - task_rows[-1][0][2]) >= 1e-4:
            task_rows.append([item])
        else:
            task_rows[-1].append(item)

    sorted_tasks: List[Tuple[float, float]] = []
    for r_idx, row in enumerate(task_rows):
        row.sort(key=lambda t: t[3] if r_idx % 2 == 0 else -t[3])
        sorted_tasks.extend((t[0], t[1]) for t in row)

    rounds: List[np.ndarray] = []
    for ox, oy in sorted_tasks:
        px = macro_x_flat + (shift_x + ox)
        py = macro_y_flat + (shift_y + oy)
        mask = (px >= xmin - EPSILON) & (px <= xmax + EPSILON) & (py >= ymin - EPSILON) & (py <= ymax + EPSILON)
        px, py = px[mask], py[mask]
        if px.size == 0:
            continue

        l_proj = np.round(px * scan_dx + py * scan_dy, 5)
        s_proj = np.round(px * step_dx + py * step_dy, 5)
        order = np.argsort(s_proj, kind="stable")
        s_s, l_s, px_s, py_s = s_proj[order], l_proj[order], px[order], py[order]

        row_chunks: List[np.ndarray] = []
        n_pts = s_s.size
        row_start = 0
        row_idx = 0
        while row_start < n_pts:
            g_s = s_s[row_start]
            row_end = row_start + 1
            while row_end < n_pts and abs(s_s[row_end] - g_s) < 1e-4:
                row_end += 1
            l_row = l_s[row_start:row_end]
            inner = np.argsort(l_row, kind="stable") if row_idx % 2 == 0 else np.argsort(-l_row, kind="stable")
            row_chunks.append(np.column_stack((px_s[row_start:row_end][inner], py_s[row_start:row_end][inner])))
            row_idx += 1
            row_start = row_end

        if row_chunks:
            rounds.append(np.vstack(row_chunks))
    return rounds


def plan_polygon_spot_hatch(
    infill_poly: MultiPolygon,
    part_cfg: PartConfig,
    layer_num: int,
    zone: ZoneType = "core",
    power_w: float | None = None,
    dwell_s: float | None = None,
    strategy_override: int | None = None,
    time_decimals: int = DEFAULT_TIME_DECIMALS,
) -> List[ScanVector]:
    """将 Rect / Hex 跳点子轮次阵列表批量向量化裁剪至任意多边形内部。

    参数：
        infill_poly: 目标填充域 `MultiPolygon`（零件局部坐标，单位：mm）。
        part_cfg: 单零件工艺配置。
        layer_num: 当前全局整数层号。
        zone: 所属特征工艺域标识。
        power_w: 可选覆盖功率（W）。
        dwell_s: 可选覆盖单点驻留时间（s）。
        strategy_override: 可选覆盖点熔策略（2=矩形点熔，3=蜂窝点熔；None 或 0 继承 `part_cfg.melt_strategy`）。

    返回：
        按子轮次时序排列的 `ScanVector(is_spot=True)` 列表。
    """
    if infill_poly.is_empty:
        return []

    d_layer = layer_num - part_cfg.layer_start
    p_val = part_cfg.power_hatch_w if power_w is None else power_w
    if dwell_s is None:
        d_list = part_cfg.spot_dwell_time_s
        dwell_val = d_list[min(max(d_layer, 0), len(d_list) - 1)]
    else:
        dwell_val = dwell_s
    min_allowed = max(part_cfg.min_spot_dwell_s, 10.0 ** (-max(0, time_decimals)))
    dwell_val = ceil_to_decimals(max(dwell_val, min_allowed), time_decimals)

    eff_strategy = (
        part_cfg.melt_strategy
        if strategy_override in (None, 0)
        else strategy_override
    )
    if eff_strategy not in (2, 3):
        eff_strategy = 2

    bounds = infill_poly.bounds
    if eff_strategy == 3:
        candidate_rounds = _generate_hex_spot_rounds(bounds, part_cfg, d_layer)
    else:
        candidate_rounds = _generate_rect_spot_rounds(bounds, part_cfg, d_layer)

    # 微小外扩 1e-7 mm，使精确落在边界上的点阵点（与 v1.0 一致）不被 Shapely 严格内点判定漏掉
    mask_poly = infill_poly.buffer(1e-7)
    vectors: List[ScanVector] = []

    for round_idx, pts in enumerate(candidate_rounds):
        inside = contains_xy(mask_poly, pts[:, 0], pts[:, 1])
        valid_pts = pts[inside]
        if valid_pts.size == 0:
            continue

        n_valid = int(valid_pts.shape[0])
        for pt_idx, (px, py) in enumerate(valid_pts):
            extra_wait = (
                part_cfg.wait_after_round_s
                if (pt_idx == n_valid - 1 and part_cfg.wait_after_round_s > 0.0)
                else 0.0
            )
            vectors.append(
                ScanVector(
                    x1=float(px),
                    y1=float(py),
                    x2=float(px),
                    y2=float(py),
                    power_w=p_val,
                    speed_or_dwell=dwell_val,
                    before_wait_s=part_cfg.wait_before_melt_s,
                    after_wait_s=part_cfg.wait_after_melt_s + extra_wait,
                    is_spot=True,
                    zone=zone,
                    round_id=round_idx + 1,
                )
            )
    return vectors
