"""任意多边形自适应线扫规划器（棋盘格碎块合并 + 凹区单调连通分解 + rect 兼容模式）。

功能职责：
    1. `partition_into_merged_islands`: 将复杂截面切分为错缝棋盘格岛屿（邻岛正交 90° 扫描），
       并自动将面积低于 `Island_min_area_ratio * Island_size²` 的边界小碎块合并至**共享边界最长的
       相邻岛屿**，彻底消除碎片短线岛；
    2. `plan_polygon_line_hatch`: 面向任意凹多边形与带孔洞 `MultiPolygon`，在指定旋转扫描角下
       生成带 `Line_order_hatch` 跳线子轮次的平行扫描线；当开启 `Switch_monotone_decomp` 时，
       依据相邻扫描线 X 投影重叠的 1 对 1 连通性自动切分为**单调子区域（Monotone Sub-regions）**，
       使激光连续扫完 U/C 形凹槽或孔洞单侧翼后再跳转，避免跨空腔来回折返；
    3. `plan_rect_line_hatch`: 向下兼容 v1.0 矩形块 4 向旋转与 `Interlayer_offset` 逻辑。

坐标系约定：
    全部线段坐标均为零件局部坐标（mm）。
"""

from __future__ import annotations

import math
from typing import Dict, List, Set, Tuple

import numpy as np
from shapely.affinity import rotate as shapely_rotate
from shapely.geometry import LineString, MultiLineString, MultiPolygon, Polygon, box
from shapely.ops import unary_union
from shapely.validation import make_valid

from ..models import EPSILON, PartConfig, ScanVector, ZoneType, quantize_coord_mm
from .contour import _ensure_multipolygon
from .hatch_spiral import build_interlace_pass_order


def partition_into_merged_islands(
    poly: MultiPolygon,
    part_cfg: PartConfig,
    d_layer: int,
) -> List[Tuple[int, int, MultiPolygon]]:
    """将截面按自适应棋盘格切分，并将过小边界碎块合并至共享边最长的邻岛。

    参数：
        poly: 待填充截面 `MultiPolygon`（零件局部坐标，mm）。
        part_cfg: 单零件工艺配置。
        d_layer: 相对起始层的层偏移序号（用于错缝平移棋盘格，防止垂直叠缝）。

    返回：
        `[(island_id, parity_90deg, island_multipolygon), ...]` 列表。
    """
    if poly.is_empty:
        return []

    island_size = max(part_cfg.island_size_mm, 0.5)
    xmin, ymin, xmax, ymax = poly.bounds
    shift_x = (d_layer * 0.37 * island_size) % island_size
    shift_y = (d_layer * 0.61 * island_size) % island_size

    x_start = xmin - shift_x
    y_start = ymin - shift_y
    n_cols = max(1, int(math.ceil((xmax - x_start) / island_size)))
    n_rows = max(1, int(math.ceil((ymax - y_start) / island_size)))

    # 1) 切分初始棋盘格单元（将同一格内的连通/非连通部分拆为独立连通片，便于独立并入邻岛）
    fragments: List[List] = []  # [frag_id, parity, MultiPolygon]
    frag_seq = 1
    for r in range(n_rows):
        y0 = y_start + r * island_size
        y1 = y0 + island_size
        for c in range(n_cols):
            x0 = x_start + c * island_size
            x1 = x0 + island_size
            cell = box(x0, y0, x1, y1)
            inter = _ensure_multipolygon(poly.intersection(cell))
            if inter.is_empty:
                continue
            parity = (r + c) % 2
            for sub in inter.geoms:
                fragments.append([frag_seq, parity, MultiPolygon([sub])])
                frag_seq += 1

    if len(fragments) <= 1:
        return [(f[0], f[1], f[2]) for f in fragments]

    # 2) 小碎块迭代合并：每次取面积最小的碎块，并入共享边最长的相邻岛屿
    min_area = part_cfg.island_min_area_ratio * (island_size ** 2)
    unmergeable: Set[int] = set()

    while len(fragments) > 1:
        small_candidates = [
            (idx, f[2].area)
            for idx, f in enumerate(fragments)
            if f[2].area < min_area and f[0] not in unmergeable
        ]
        if not small_candidates:
            break

        small_idx, _ = min(small_candidates, key=lambda item: item[1])
        small_id, _, small_geom = fragments[small_idx]
        small_boundary = small_geom.boundary

        best_neighbor_idx = -1
        best_shared_len = 0.0
        for j, (_, _, cand_geom) in enumerate(fragments):
            if j == small_idx:
                continue
            # 快速包围盒粗筛，加速大规模网格判断
            b1, b2 = small_geom.bounds, cand_geom.bounds
            if b1[2] < b2[0] - 1e-3 or b2[2] < b1[0] - 1e-3 or b1[3] < b2[1] - 1e-3 or b2[3] < b1[1] - 1e-3:
                continue
            shared_len = float(small_boundary.intersection(cand_geom.boundary).length)
            if shared_len > best_shared_len:
                best_shared_len = shared_len
                best_neighbor_idx = j

        if best_neighbor_idx < 0 or best_shared_len <= 1e-4:
            # 属于被空腔完全隔开的孤立小岛，标记后停止继续尝试合并
            unmergeable.add(small_id)
            continue

        fragments[best_neighbor_idx][2] = _ensure_multipolygon(
            unary_union([fragments[best_neighbor_idx][2], small_geom])
        )
        fragments.pop(small_idx)

    return [(idx + 1, frag[1], frag[2]) for idx, frag in enumerate(fragments)]


def _extract_line_pieces(geom) -> List[Tuple[float, float]]:
    """从 Shapely 相交结果中抽取按左端点升序排列的水平区间 `[(x_lo, x_hi), ...]`。"""
    if geom is None or geom.is_empty:
        return []
    pieces: List[Tuple[float, float]] = []

    def _collect(g) -> None:
        if isinstance(g, LineString):
            coords = list(g.coords)
            if len(coords) >= 2:
                x_a, x_b = float(coords[0][0]), float(coords[-1][0])
                if abs(x_b - x_a) > 1e-7:
                    pieces.append((min(x_a, x_b), max(x_a, x_b)))
        elif isinstance(g, MultiLineString) or hasattr(g, "geoms"):
            for sub in g.geoms:
                _collect(sub)

    _collect(geom)
    pieces.sort(key=lambda seg: seg[0])
    return pieces


def _decompose_rows_to_monotone_patches(
    rows_intervals: List[Tuple[float, List[Tuple[float, float]]]],
    jump_mm: float,
    offset_mm: float | None = None,
) -> List[List[Tuple[float, float, float]]]:
    """根据相邻扫描线 X 投影的 1 对 1 连通性，将多行区间切分为单调子区域。

    原理说明：
        在被 U 形凹槽或内部孔洞打断的位置，单臂会分叉为两个平行翼或两翼重新汇合。
        只有当前行某个区间与上一行某个活跃单调块满足唯一（1 对 1）重叠接续时才延长该单调块，
        一旦出现分叉或汇合立即收口并发起新单调块，确保每个单调块可无跨孔连续蛇形扫完。
    """
    finished: List[List[Tuple[float, float, float]]] = []
    # active: [(x_lo, x_hi, [(y, x_lo, x_hi), ...])]
    active: List[Tuple[float, float, List[Tuple[float, float, float]]]] = []
    base_step = offset_mm if (offset_mm is not None and offset_mm > 0.0) else jump_mm
    tol = min(max(base_step * 0.5, 0.005), 0.05)

    for y_curr, intervals in rows_intervals:
        if not intervals:
            for _, _, segs in active:
                finished.append(segs)
            active = []
            continue

        if not active:
            active = [(x0, x1, [(y_curr, x0, x1)]) for x0, x1 in intervals]
            continue

        # 计算上一行活跃块与当前行区间的重叠二分图边
        adj_prev: Dict[int, List[int]] = {i: [] for i in range(len(active))}
        adj_curr: Dict[int, List[int]] = {j: [] for j in range(len(intervals))}
        for i, (px0, px1, _) in enumerate(active):
            for j, (cx0, cx1) in enumerate(intervals):
                if min(px1, cx1) - max(px0, cx0) > -tol:
                    adj_prev[i].append(j)
                    adj_curr[j].append(i)

        next_active: List[Tuple[float, float, List[Tuple[float, float, float]]]] = []
        matched_curr: Set[int] = set()

        for i, (_, _, segs) in enumerate(active):
            nbrs = adj_prev[i]
            if len(nbrs) == 1 and len(adj_curr[nbrs[0]]) == 1:
                j = nbrs[0]
                cx0, cx1 = intervals[j]
                segs.append((y_curr, cx0, cx1))
                next_active.append((cx0, cx1, segs))
                matched_curr.add(j)
            else:
                finished.append(segs)

        for j, (cx0, cx1) in enumerate(intervals):
            if j not in matched_curr:
                next_active.append((cx0, cx1, [(y_curr, cx0, cx1)]))

        active = next_active

    for _, _, segs in active:
        finished.append(segs)
    return finished


def plan_polygon_line_hatch(
    infill_poly: MultiPolygon,
    part_cfg: PartConfig,
    layer_num: int,
    zone: ZoneType = "core",
    power_w: float | None = None,
    speed_mm_s: float | None = None,
    extra_angle_deg: float = 0.0,
    base_island_id: int = 0,
    allow_sub_min_segments: bool = False,
    emit_round_wait: bool = True,
) -> List[ScanVector]:
    """对任意复杂多边形 `infill_poly` 生成带跳线子轮次的平行线扫（可选单调分解）。"""
    if infill_poly.is_empty:
        return []

    p_val = part_cfg.power_hatch_w if power_w is None else power_w
    v_val = part_cfg.scan_speed_hatch_mm_s if speed_mm_s is None else speed_mm_s
    offset = part_cfg.line_offset_hatch_mm
    if offset <= 0.0:
        raise ValueError(f"Line_offset_hatch must be > 0, got {offset}")
    order = max(int(part_cfg.line_order_hatch), 1)
    jump = order * offset

    d_layer = layer_num - part_cfg.layer_start
    angle_deg = (
        part_cfg.rotate_angle_deg
        + extra_angle_deg
        + (d_layer * part_cfg.interlayer_rotate_step_deg if part_cfg.switch_interlayer_rotate == 1 else 0.0)
    )

    rot_poly = (
        shapely_rotate(infill_poly, -angle_deg, origin=(0.0, 0.0))
        if abs(angle_deg) > EPSILON
        else infill_poly
    )
    xmin, ymin, xmax, ymax = rot_poly.bounds
    pad = offset * 2.0 + 1.0
    x_lo, x_hi = xmin - pad, xmax + pad

    rad_back = math.radians(angle_deg)
    cos_a, sin_a = math.cos(rad_back), math.sin(rad_back)

    def _rot_back(x: float, y: float) -> Tuple[float, float]:
        if abs(angle_deg) <= EPSILON:
            return x, y
        return (x * cos_a - y * sin_a, x * sin_a + y * cos_a)

    # 开启短向量调控时允许短至 0.003 mm 的尖角残线留给 optimizer 决定转点熔还是滤除
    min_len = 0.003 if allow_sub_min_segments else max(part_cfg.short_vec_min_len_mm, 0.0015)
    vectors: List[ScanVector] = []
    use_flip = (order % 2) != 0
    monotone_seq = 0

    pass_seq = build_interlace_pass_order(order, part_cfg.line_interlace_mode)
    for round_num, pass_idx in enumerate(pass_seq, start=1):
        round_start_idx = len(vectors)
        y_start = ymin + pass_idx * offset
        step_idx = 0
        rows_intervals: List[Tuple[float, List[Tuple[float, float]]]] = []
        while y_start + step_idx * jump <= ymax + EPSILON:
            y_curr = y_start + step_idx * jump
            clipped = rot_poly.intersection(LineString([(x_lo, y_curr), (x_hi, y_curr)]))
            rows_intervals.append((y_curr, _extract_line_pieces(clipped)))
            step_idx += 1

        if part_cfg.switch_monotone_decomp == 1:
            patches = _decompose_rows_to_monotone_patches(rows_intervals, jump_mm=jump, offset_mm=offset)
            for patch_segs in patches:
                monotone_seq += 1
                isl_id = base_island_id * 1_000_000 + monotone_seq if base_island_id > 0 else monotone_seq
                for r_i, (y_curr, sx0, sx1) in enumerate(patch_segs):
                    p_a, p_b = ((sx1, y_curr), (sx0, y_curr)) if (r_i % 2 == 1) else ((sx0, y_curr), (sx1, y_curr))
                    gx1, gy1 = _rot_back(*p_a)
                    gx2, gy2 = _rot_back(*p_b)
                    if math.hypot(gx2 - gx1, gy2 - gy1) < min_len or (quantize_coord_mm(gx1) == quantize_coord_mm(gx2) and quantize_coord_mm(gy1) == quantize_coord_mm(gy2)):
                        continue
                    vectors.append(ScanVector(x1=gx1, y1=gy1, x2=gx2, y2=gy2, power_w=p_val, speed_or_dwell=v_val, before_wait_s=part_cfg.wait_before_melt_s, after_wait_s=part_cfg.wait_after_melt_s, is_spot=False, zone=zone, island_id=isl_id, round_id=round_num))
        else:
            for r_i, (y_curr, pieces) in enumerate(rows_intervals):
                if not pieces:
                    continue
                flip = ((pass_idx + r_i) % 2 == 1) if use_flip else (pass_idx % 2 == 1)
                ordered_segs = [((sx1, y_curr), (sx0, y_curr)) for sx0, sx1 in reversed(pieces)] if flip else [
                    ((sx0, y_curr), (sx1, y_curr)) for sx0, sx1 in pieces
                ]
                for p_a, p_b in ordered_segs:
                    gx1, gy1 = _rot_back(*p_a)
                    gx2, gy2 = _rot_back(*p_b)
                    if math.hypot(gx2 - gx1, gy2 - gy1) < min_len:
                        continue
                    if quantize_coord_mm(gx1) == quantize_coord_mm(gx2) and quantize_coord_mm(gy1) == quantize_coord_mm(gy2):
                        continue
                    vectors.append(
                        ScanVector(
                            x1=gx1, y1=gy1, x2=gx2, y2=gy2,
                            power_w=p_val, speed_or_dwell=v_val,
                            before_wait_s=part_cfg.wait_before_melt_s,
                            after_wait_s=part_cfg.wait_after_melt_s,
                            is_spot=False, zone=zone,
                            island_id=base_island_id, round_id=round_num,
                        )
                    )
        if emit_round_wait and order > 1 and part_cfg.wait_after_round_s > 0.0 and len(vectors) > round_start_idx:
            vectors[-1].after_wait_s += part_cfg.wait_after_round_s

    return vectors


def plan_partitioned_line_hatch(
    infill_poly: MultiPolygon,
    part_cfg: PartConfig,
    layer_num: int,
    zone: ZoneType = "core",
    power_w: float | None = None,
    speed_mm_s: float | None = None,
    allow_sub_min_segments: bool = False,
) -> List[ScanVector]:
    """根据 `Switch_island_partition` 开关决定直接扫描或棋盘格碎块合并后分岛线扫。"""
    if infill_poly.is_empty:
        return []
    if part_cfg.switch_island_partition != 1:
        return plan_polygon_line_hatch(
            infill_poly,
            part_cfg,
            layer_num=layer_num,
            zone=zone,
            power_w=power_w,
            speed_mm_s=speed_mm_s,
            allow_sub_min_segments=allow_sub_min_segments,
        )

    d_layer = layer_num - part_cfg.layer_start
    islands = partition_into_merged_islands(infill_poly, part_cfg, d_layer=d_layer)
    emit_per_island_wait = len(islands) <= 1
    vectors: List[ScanVector] = []
    for isl_id, parity, isl_poly in islands:
        vectors.extend(
            plan_polygon_line_hatch(
                isl_poly,
                part_cfg,
                layer_num=layer_num,
                zone=zone,
                power_w=power_w,
                speed_mm_s=speed_mm_s,
                extra_angle_deg=90.0 * parity,
                base_island_id=isl_id,
                allow_sub_min_segments=allow_sub_min_segments,
                emit_round_wait=emit_per_island_wait,
            )
        )
    if len(islands) > 1 and part_cfg.line_order_hatch > 1 and part_cfg.wait_after_round_s > 0.0 and vectors:
        last_idx_by_round: Dict[int, int] = {}
        for idx, vec in enumerate(vectors):
            last_idx_by_round[vec.round_id] = idx
        for idx in last_idx_by_round.values():
            vectors[idx].after_wait_s += part_cfg.wait_after_round_s
    return vectors


def plan_rect_line_hatch(part_cfg: PartConfig, layer_num: int) -> List[ScanVector]:
    """在 `rect` 模式下生成单层线扫轨迹（严格保留 v1.0 4-Block 旋转与跳线行为）。"""
    x_half = part_cfg.sample_size_x_mm / 2.0
    y_half = part_cfg.sample_size_y_mm / 2.0
    offset = part_cfg.line_offset_hatch_mm
    if offset <= 0.0:
        raise ValueError(f"Line_offset_hatch must be > 0, got {offset}")
    order = max(int(part_cfg.line_order_hatch), 1)
    jump = order * offset
    use_flip = (order % 2) != 0

    d_layer = layer_num - part_cfg.layer_start
    block_idx = (d_layer % 4) if part_cfg.switch_interlayer_rotate == 1 else 0

    pass_seq = build_interlace_pass_order(order, part_cfg.line_interlace_mode)
    raw_segs: List[List[float]] = []
    if block_idx == 0:
        for r_num, i in enumerate(pass_seq, start=1):
            x_i = -x_half + i * offset
            step = 0
            while x_i + step * jump <= x_half + EPSILON:
                x_val = x_i + step * jump
                sign = -1 if ((i + step) % 2 if use_flip else i % 2) else 1
                raw_segs.append([x_val, sign * (-y_half), x_val, -sign * (-y_half), float(r_num)])
                step += 1
    elif block_idx == 1:
        for r_num, i in enumerate(pass_seq, start=1):
            y_i = y_half - i * offset
            step = 0
            while y_i - step * jump >= -y_half - EPSILON:
                y_val = y_i - step * jump
                sign = -1 if ((i + step) % 2 if use_flip else i % 2) else 1
                raw_segs.append([sign * (-x_half), y_val, -sign * (-x_half), y_val, float(r_num)])
                step += 1
    elif block_idx == 2:
        for r_num, i in enumerate(pass_seq, start=1):
            x_i = x_half - i * offset
            step = 0
            while x_i - step * jump >= -x_half - EPSILON:
                x_val = x_i - step * jump
                sign = -1 if ((i + step) % 2 if use_flip else i % 2) else 1
                raw_segs.append([x_val, sign * y_half, x_val, -sign * y_half, float(r_num)])
                step += 1
    else:
        for r_num, i in enumerate(pass_seq, start=1):
            y_i = -y_half + i * offset
            step = 0
            while y_i + step * jump <= y_half + EPSILON:
                y_val = y_i + step * jump
                sign = -1 if ((i + step) % 2 if use_flip else i % 2) else 1
                raw_segs.append([sign * x_half, y_val, -sign * x_half, y_val, float(r_num)])
                step += 1

    if not raw_segs:
        return []

    arr = np.asarray(raw_segs, dtype=np.float64)
    sx, sy = part_cfg.interlayer_offset_x_mm, part_cfg.interlayer_offset_y_mm
    if part_cfg.switch_interlayer_rotate == 1 and block_idx == 2 and abs(sx) > EPSILON:
        arr[:, [0, 2]] -= sx
    elif part_cfg.switch_interlayer_rotate == 1 and block_idx == 3 and abs(sy) > EPSILON:
        arr[:, [1, 3]] += sy
    elif part_cfg.switch_interlayer_rotate != 1 and d_layer % 2 == 1 and abs(sx) > EPSILON:
        arr[:, [0, 2]] += sx
    if arr.size:
        m = (arr[:, 0] >= -x_half - EPSILON) & (arr[:, 0] <= x_half + EPSILON) & (arr[:, 2] >= -x_half - EPSILON) & (arr[:, 2] <= x_half + EPSILON)
        m &= (arr[:, 1] >= -y_half - EPSILON) & (arr[:, 1] <= y_half + EPSILON) & (arr[:, 3] >= -y_half - EPSILON) & (arr[:, 3] <= y_half + EPSILON)
        arr = arr[m]

    if arr.size and abs(part_cfg.rotate_angle_deg) > EPSILON:
        theta = -math.radians(part_cfg.rotate_angle_deg)
        c, s = math.cos(theta), math.sin(theta)
        rot = np.array([[c, -s], [s, c]], dtype=np.float64)
        arr[:, :4] = (arr[:, :4].reshape(-1, 2) @ rot.T).reshape(-1, 4)

    vectors: List[ScanVector] = []
    for row in arr:
        x1, y1, x2, y2, r_id = float(row[0]), float(row[1]), float(row[2]), float(row[3]), int(row[4])
        if quantize_coord_mm(x1) == quantize_coord_mm(x2) and quantize_coord_mm(y1) == quantize_coord_mm(y2):
            continue
        vectors.append(
            ScanVector(
                x1=x1, y1=y1, x2=x2, y2=y2,
                power_w=part_cfg.power_hatch_w,
                speed_or_dwell=part_cfg.scan_speed_hatch_mm_s,
                before_wait_s=part_cfg.wait_before_melt_s,
                after_wait_s=part_cfg.wait_after_melt_s,
                is_spot=False, zone="core", round_id=r_id,
            )
        )
    if order > 1 and part_cfg.wait_after_round_s > 0.0 and vectors:
        for idx, vec in enumerate(vectors):
            if idx == len(vectors) - 1 or vectors[idx + 1].round_id != vec.round_id:
                vec.after_wait_s += part_cfg.wait_after_round_s
    return vectors
