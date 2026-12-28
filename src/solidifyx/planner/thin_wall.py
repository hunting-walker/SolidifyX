"""薄壁与尖角特征区域专用填充规划器（Voronoi 中轴提取 + 毛刺剪枝 + 尖角点熔补填）。

功能职责：
    1. 对 `Thin-wall` 狭窄壁面与锐角区域放弃易引发高频短线折返的横向平行填充，改为：
       - 对薄壁边界执行等距加密采样；
       - 基于 `scipy.spatial.Voronoi` 提取内部脊线，生成近似中轴线（Medial Axis）；
       - 执行**迭代毛刺剪枝（Spur Pruning）**：依据分叉点到边界的内切圆半径 `r(u)` 与末梢长度比，
         剪除指向离散折角顶点的短毛刺分叉，仅保留沿壁贯通的连续主干道；
       - 对中轴未能覆盖到的极窄锐角末端，自动生成自适应定点点熔补填（`is_spot=True`）；
    2. 当配置 `Thinwall_strategy = "spot"` 或整体采用点熔模式时，直接调用多边形点阵裁剪与代表点补填。

坐标系约定：
    输入 `thin_poly` 与输出 `ScanVector` 均处于**零件局部坐标系（单位：mm）**。
"""

from __future__ import annotations

import math
from typing import Dict, List, Sequence, Set, Tuple

import numpy as np
from scipy.spatial import QhullError, Voronoi
from shapely import contains_xy, get_coordinates, line_interpolate_point
from shapely.geometry import LineString, MultiPolygon, Point, Polygon
from shapely.ops import unary_union

from ..geometry.cli_topology import _ensure_multipolygon
from ..utils.io_utils import ceil_to_decimals
from ..models import DEFAULT_TIME_DECIMALS, EPSILON, PartConfig, ScanVector, quantize_coord_mm
from .hatch_spot import plan_polygon_spot_hatch


def _sample_ring_equidistant(ring, step_mm: float, min_pts: int = 16) -> List[Tuple[float, float]]:
    """沿闭合线环按等距步长 `step_mm` 向量化加密采样边界顶点，提升 Voronoi 脊线稳定性。"""
    length = float(ring.length)
    if length <= EPSILON:
        return []
    n_pts = min(max(min_pts, int(math.ceil(length / max(step_mm, 0.005)))), 4000)
    dists = np.linspace(0.0, length, num=n_pts, endpoint=False)
    coords = get_coordinates(line_interpolate_point(ring, dists))
    return [(float(x), float(y)) for x, y in coords]


def _extract_voronoi_graph(
    poly: Polygon,
    delta_s: float,
) -> Tuple[np.ndarray, Dict[int, Set[int]]]:
    """从单个薄壁 Polygon 内部构造 Voronoi 脊线邻接图 `(vertices, adj)`。"""
    pts: List[Tuple[float, float]] = _sample_ring_equidistant(poly.exterior, delta_s, min_pts=24)
    for hole in poly.interiors:
        pts.extend(_sample_ring_equidistant(hole, delta_s, min_pts=12))

    if len(pts) < 4:
        return np.empty((0, 2), dtype=np.float64), {}

    pts_arr = np.asarray(pts, dtype=np.float64)
    try:
        vor = Voronoi(pts_arr, qhull_options="QJ")
    except (QhullError, ValueError):
        return np.empty((0, 2), dtype=np.float64), {}

    inner_mask_poly = poly.buffer(-1e-4)
    if inner_mask_poly.is_empty:
        inner_mask_poly = poly

    verts = vor.vertices
    if verts.size == 0:
        return np.empty((0, 2), dtype=np.float64), {}

    # 向量化判定所有 Voronoi 顶点是否严格位于多边形内部
    inside_v = contains_xy(inner_mask_poly, verts[:, 0], verts[:, 1])

    adj: Dict[int, Set[int]] = {}
    candidate_mids_x: List[float] = []
    candidate_mids_y: List[float] = []
    candidate_edges: List[Tuple[int, int]] = []

    for u, v in vor.ridge_vertices:
        if u < 0 or v < 0 or u == v:
            continue
        if not (inside_v[u] and inside_v[v]):
            continue
        candidate_edges.append((u, v))
        candidate_mids_x.append(0.5 * (verts[u, 0] + verts[v, 0]))
        candidate_mids_y.append(0.5 * (verts[u, 1] + verts[v, 1]))

    if not candidate_edges:
        return verts, {}

    mid_inside = contains_xy(
        inner_mask_poly,
        np.asarray(candidate_mids_x, dtype=np.float64),
        np.asarray(candidate_mids_y, dtype=np.float64),
    )
    for idx, (u, v) in enumerate(candidate_edges):
        if mid_inside[idx]:
            adj.setdefault(u, set()).add(v)
            adj.setdefault(v, set()).add(u)

    return verts, adj


def _prune_voronoi_spurs(
    poly: Polygon,
    verts: np.ndarray,
    adj: Dict[int, Set[int]],
    delta_s: float,
    w_thin_mm: float,
) -> Dict[int, Set[int]]:
    """迭代剪除指向多边形折角顶点的短毛刺分叉（Spur Pruning）。

    原理说明：
        仅剪除从度=1 叶节点出发、终止于度>=3 分叉节点且链路长度小于
        `max(1.6 * r_inscribed, 2.5 * delta_s, 1.1 * w_thin)` 的末梢短枝；
        独立的无分叉主干折线（两端均度=1）绝对保留，确保薄壁单道连通不被误删。
    """
    if not adj:
        return adj

    boundary = poly.boundary
    clearance: Dict[int, float] = {}

    def _radius(vid: int) -> float:
        """缓存计算 Voronoi 顶点 `vid` 到多边形边界的最大内切圆半径。"""
        if vid not in clearance:
            clearance[vid] = float(boundary.distance(Point(float(verts[vid, 0]), float(verts[vid, 1]))))
        return clearance[vid]

    changed = True
    while changed:
        changed = False
        # 若整张图已不存在度 >= 3 的分叉节点，则剪枝彻底完成
        if not any(len(nbrs) >= 3 for nbrs in adj.values()):
            break

        leaves = [u for u, nbrs in adj.items() if len(nbrs) == 1]
        prune_candidates: List[Tuple[float, int, List[int]]] = []
        for leaf in leaves:
            if leaf not in adj or len(adj[leaf]) != 1:
                continue
            chain = [leaf]
            prev_node = leaf
            curr_node = next(iter(adj[leaf]))
            chain_len = float(np.linalg.norm(verts[curr_node] - verts[prev_node]))

            while curr_node in adj and len(adj[curr_node]) == 2:
                chain.append(curr_node)
                n0, n1 = tuple(adj[curr_node])
                nxt = n1 if n0 == prev_node else n0
                chain_len += float(np.linalg.norm(verts[nxt] - verts[curr_node]))
                prev_node, curr_node = curr_node, nxt

            if curr_node in adj and len(adj[curr_node]) >= 3:
                thresh = max(1.6 * _radius(curr_node), 2.5 * delta_s, 1.1 * w_thin_mm)
                if chain_len < thresh:
                    prune_candidates.append((chain_len, curr_node, chain))

        prune_candidates.sort(key=lambda item: item[0])
        for _, hub, chain in prune_candidates:
            # 贪心按最短优先删除，删除前重查枢纽度数 >= 3，避免把紧凑 Y/T 型薄壁全部剪空
            if hub not in adj or len(adj[hub]) < 3:
                continue
            if any(rm_v not in adj for rm_v in chain):
                continue
            for rm_v in chain:
                for nbr in list(adj.get(rm_v, ())):
                    adj[nbr].discard(rm_v)
                adj.pop(rm_v, None)
            changed = True

    # 清理零度孤立点
    for vid in [v for v, nbrs in adj.items() if not nbrs]:
        adj.pop(vid, None)
    return adj


def _extract_ordered_chains(
    verts: np.ndarray, adj: Dict[int, Set[int]]
) -> List[Tuple[List[Tuple[float, float]], bool, bool]]:
    """从剪枝后的脊线邻接图中提取有序连续扫描折线及两端是否为度=1 叶节点标记。"""
    if not adj:
        return []
    visited_edges: Set[Tuple[int, int]] = set()
    chains: List[Tuple[List[Tuple[float, float]], bool, bool]] = []

    def _edge_key(a: int, b: int) -> Tuple[int, int]:
        """无向图边规范键（小端在前）。"""
        return (a, b) if a < b else (b, a)

    def _trace_chain(start: int, nxt: int) -> List[int]:
        visited_edges.add(_edge_key(start, nxt))
        path = [start, nxt]
        prev, curr = start, nxt
        while len(adj.get(curr, ())) == 2:
            n0, n1 = tuple(adj[curr])
            cand = n1 if n0 == prev else n0
            ek = _edge_key(curr, cand)
            if ek in visited_edges:
                break
            visited_edges.add(ek)
            path.append(cand)
            prev, curr = curr, cand
            if curr == start:
                break
        return path

    endpoints = sorted(u for u, nbrs in adj.items() if len(nbrs) != 2)
    for u in endpoints:
        for nxt in sorted(adj.get(u, ())):
            if _edge_key(u, nxt) not in visited_edges:
                idx_path = _trace_chain(u, nxt)
                s_leaf = len(adj.get(idx_path[0], ())) == 1
                e_leaf = len(adj.get(idx_path[-1], ())) == 1
                chains.append(([(float(verts[i, 0]), float(verts[i, 1])) for i in idx_path], s_leaf, e_leaf))

    for u in sorted(adj.keys()):
        for nxt in sorted(adj.get(u, ())):
            if _edge_key(u, nxt) not in visited_edges:
                idx_path = _trace_chain(u, nxt)
                chains.append(([(float(verts[i, 0]), float(verts[i, 1])) for i in idx_path], False, False))
    return chains


def _extend_leaf_chains(
    poly: Polygon,
    chains: List[Tuple[List[Tuple[float, float]], bool, bool]],
    d_first: float,
) -> List[List[Tuple[float, float]]]:
    """仅对度=1 自由叶端沿切向适度延展至安全补偿边界内，避免 T/Y 分叉枢纽穿壁。"""
    inner_safe = poly.buffer(-max(d_first, 0.015), join_style="mitre", mitre_limit=2.2)
    if inner_safe.is_empty:
        return [ch for ch, _, _ in chains]
    boundary = poly.boundary
    out: List[List[Tuple[float, float]]] = []
    for ch, s_leaf, e_leaf in chains:
        if len(ch) < 2 or (not s_leaf and not e_leaf) or math.hypot(ch[0][0] - ch[-1][0], ch[0][1] - ch[-1][1]) <= EPSILON:
            out.append(ch)
            continue
        pts = list(ch)
        for is_leaf, end_idx, nbr_idx in ((s_leaf, 0, 1), (e_leaf, -1, -2)):
            if not is_leaf:
                continue
            px, py = pts[end_idx]
            nx, ny = pts[nbr_idx]
            dx, dy = px - nx, py - ny
            seg_l = math.hypot(dx, dy)
            if seg_l <= EPSILON:
                continue
            ext = 0.65 * float(boundary.distance(Point(px, py)))
            if ext <= 0.01:
                continue
            ux, uy = dx / seg_l, dy / seg_l
            for frac in (1.0, 0.5):
                cand = (px + ext * frac * ux, py + ext * frac * uy)
                if inner_safe.covers(LineString([(px, py), cand])):
                    pts[end_idx] = cand
                    break
        out.append(pts)
    return out


def _chain_to_safe_vectors(
    coords: Sequence[Tuple[float, float]],
    part_cfg: PartConfig,
    island_id: int,
    closed_ring: bool = False,
) -> List[ScanVector]:
    """对简化后的中轴折线合并过短微段并转换为安全 `ScanVector`。"""
    if len(coords) < 2:
        return []
    ls = LineString(coords).simplify(0.008, preserve_topology=False)
    simp = [(float(x), float(y)) for x, y in ls.coords]
    if len(simp) < 2:
        return []

    is_closed = closed_ring or (
        len(simp) >= 3
        and math.hypot(simp[0][0] - simp[-1][0], simp[0][1] - simp[-1][1]) <= EPSILON
    )
    min_len = max(part_cfg.short_vec_min_len_mm, 0.002)
    merged: List[Tuple[float, float]] = [simp[0]]
    body = simp[1:-1] if is_closed else simp[1:]
    for pt in body:
        lx, ly = merged[-1]
        if math.hypot(pt[0] - lx, pt[1] - ly) >= min_len:
            rx1, ry1 = quantize_coord_mm(lx), quantize_coord_mm(ly)
            rx2, ry2 = quantize_coord_mm(pt[0]), quantize_coord_mm(pt[1])
            if rx1 != rx2 or ry1 != ry2:
                merged.append(pt)

    if is_closed:
        while len(merged) >= 2:
            lx, ly = merged[-1]
            sx, sy = merged[0]
            if math.hypot(sx - lx, sy - ly) >= min_len and (
                quantize_coord_mm(lx) != quantize_coord_mm(sx)
                or quantize_coord_mm(ly) != quantize_coord_mm(sy)
            ):
                break
            merged.pop()
        if len(merged) < 3:
            return []
        merged.append(merged[0])
    elif len(merged) == 1:
        sx, sy = merged[0]
        ex, ey = simp[-1]
        if math.hypot(ex - sx, ey - sy) >= min_len and (
            quantize_coord_mm(sx) != quantize_coord_mm(ex)
            or quantize_coord_mm(sy) != quantize_coord_mm(ey)
        ):
            merged.append((ex, ey))
    elif len(merged) >= 2 and merged[-1] != simp[-1]:
        px, py = merged[-2]
        ex, ey = simp[-1]
        if math.hypot(ex - px, ey - py) >= min_len and (
            quantize_coord_mm(px) != quantize_coord_mm(ex)
            or quantize_coord_mm(py) != quantize_coord_mm(ey)
        ):
            merged[-1] = (ex, ey)

    vectors: List[ScanVector] = []
    for i in range(len(merged) - 1):
        x1, y1 = merged[i]
        x2, y2 = merged[i + 1]
        vectors.append(
            ScanVector(
                x1=x1, y1=y1, x2=x2, y2=y2,
                power_w=part_cfg.thinwall_power_w,
                speed_or_dwell=part_cfg.thinwall_speed_mm_s,
                before_wait_s=part_cfg.wait_before_melt_s,
                after_wait_s=part_cfg.wait_after_melt_s,
                is_spot=False,
                zone="thinwall",
                island_id=island_id,
            )
        )
    return vectors


def _medial_vectors_for_poly(
    poly: Polygon,
    part_cfg: PartConfig,
    delta_s: float,
    d_first: float,
    comp_idx: int,
) -> List[ScanVector]:
    """提取单个薄壁多边形的剪枝中轴线扫向量。"""
    verts, adj = _extract_voronoi_graph(poly, delta_s=delta_s)
    pruned_adj = _prune_voronoi_spurs(
        poly, verts, adj, delta_s=delta_s, w_thin_mm=part_cfg.thinwall_threshold_mm
    )
    chains = _extend_leaf_chains(poly, _extract_ordered_chains(verts, pruned_adj), d_first)
    out: List[ScanVector] = []
    for ch in chains:
        out.extend(_chain_to_safe_vectors(ch, part_cfg, island_id=comp_idx))
    return out


def plan_thin_wall_zone(
    thin_poly: MultiPolygon,
    part_cfg: PartConfig,
    layer_num: int,
    time_decimals: int = DEFAULT_TIME_DECIMALS,
) -> List[ScanVector]:
    """为 `Thin-wall` 薄壁与尖角区生成自适应扫描路径（窄壁中轴单道 + 中等壁厚多圈骨架 + 点阵补填）。"""
    if thin_poly.is_empty:
        return []

    min_allowed = max(part_cfg.min_spot_dwell_s, 10.0 ** (-max(0, time_decimals)))
    safe_dwell = ceil_to_decimals(max(part_cfg.thinwall_dwell_s, min_allowed), time_decimals)

    if part_cfg.thinwall_strategy == "spot" or part_cfg.melt_strategy in (2, 3):
        out_spots: List[ScanVector] = []
        for idx, poly in enumerate(thin_poly.geoms, start=1):
            comp_spots = plan_polygon_spot_hatch(
                MultiPolygon([poly]), part_cfg, layer_num=layer_num, zone="thinwall",
                power_w=part_cfg.thinwall_power_w, dwell_s=safe_dwell, time_decimals=time_decimals,
            )
            if comp_spots:
                for sv in comp_spots:
                    sv.island_id = idx
                    if len(thin_poly.geoms) > 1 and sv.after_wait_s > part_cfg.wait_after_melt_s:
                        sv.after_wait_s = part_cfg.wait_after_melt_s
                out_spots.extend(comp_spots)
            else:
                rp = poly.representative_point()
                out_spots.append(ScanVector(x1=float(rp.x), y1=float(rp.y), x2=float(rp.x), y2=float(rp.y), power_w=part_cfg.thinwall_power_w, speed_or_dwell=safe_dwell, before_wait_s=part_cfg.wait_before_melt_s, after_wait_s=part_cfg.wait_after_melt_s, is_spot=True, zone="thinwall", island_id=idx))
        if len(thin_poly.geoms) > 1 and part_cfg.wait_after_round_s > 0.0 and out_spots:
            out_spots[-1].after_wait_s += part_cfg.wait_after_round_s
        return out_spots

    d_first = max(part_cfg.beam_compensation_mm, 0.02)
    tw_pitch = min(max(part_cfg.line_offset_hatch_mm, 0.04), max(2.2 * d_first, 0.08))
    delta_s = min(0.04, max(0.015, 0.3 * part_cfg.thinwall_threshold_mm), max(0.005, 0.45 * part_cfg.thinwall_threshold_mm))
    cover_r = max(d_first * 1.8, tw_pitch * 0.75)
    tip_min_area = max(1e-4, 0.5 * math.pi * (max(part_cfg.beam_compensation_mm, 0.02) ** 2))
    spot_cell = max(part_cfg.spot_offset_x_mm, 0.05) * max(part_cfg.spot_offset_y_mm, 0.05)

    all_vectors: List[ScanVector] = []
    for comp_idx, poly in enumerate(thin_poly.geoms, start=1):
        poly_lines: List[ScanVector] = []
        probe = poly.buffer(-(d_first + 1.15 * tw_pitch), join_style="mitre", mitre_limit=2.2)
        if probe.is_empty:
            poly_lines.extend(_medial_vectors_for_poly(poly, part_cfg, delta_s, d_first, comp_idx))
        else:
            # 中等偏薄壁或宽底楔块：逐圈多道偏置环 + 夹断窄枝/中心核 Voronoi 中轴收口
            cur = _ensure_multipolygon(poly.buffer(-d_first, join_style="mitre", mitre_limit=2.2))
            bxmin, bymin, bxmax, bymax = poly.bounds
            max_steps = min(256, max(32, int(math.ceil(max(bxmax - bxmin, bymax - bymin) / max(tw_pitch, 0.02))) + 4))
            for _ in range(max_steps):
                if cur.is_empty:
                    break
                if cur.buffer(-0.45 * tw_pitch, join_style="mitre", mitre_limit=2.2).is_empty:
                    for sub in cur.geoms:
                        poly_lines.extend(_medial_vectors_for_poly(sub, part_cfg, delta_s, 0.01, comp_idx))
                    break
                for sub in cur.geoms:
                    for ring in [sub.exterior, *list(sub.interiors)]:
                        coords = [(float(x), float(y)) for x, y in ring.coords]
                        poly_lines.extend(_chain_to_safe_vectors(coords, part_cfg, island_id=comp_idx, closed_ring=True))
                nxt = _ensure_multipolygon(cur.buffer(-tw_pitch, join_style="mitre", mitre_limit=2.2))
                if nxt.is_empty:
                    core_rem = _ensure_multipolygon(cur.buffer(-0.65 * tw_pitch, join_style="mitre", mitre_limit=2.2))
                    for sub in core_rem.geoms:
                        poly_lines.extend(_medial_vectors_for_poly(sub, part_cfg, delta_s, 0.01, comp_idx))
                    break
                pinched = _ensure_multipolygon(cur.difference(nxt.buffer(tw_pitch * 1.05, join_style="mitre", mitre_limit=2.2)))
                for sub in pinched.geoms:
                    if sub.area >= 1e-4:
                        poly_lines.extend(_medial_vectors_for_poly(sub, part_cfg, delta_s, 0.01, comp_idx))
                cur = nxt

        all_vectors.extend(poly_lines)
        if part_cfg.pure_scan_mode == "full_line":
            continue

        if poly_lines:
            medial_union = unary_union([LineString([(v.x1, v.y1), (v.x2, v.y2)]) for v in poly_lines])
            uncovered = poly.difference(medial_union.buffer(cover_r))
        else:
            uncovered = poly

        if uncovered.is_empty:
            continue

        tip_mp = _ensure_multipolygon(uncovered, min_area=1e-9)
        for tip in tip_mp.geoms:
            min_req = tip_min_area if poly_lines else 1e-4
            if tip.area < min_req:
                continue
            if tip.area > 2.5 * spot_cell:
                patch_spots = plan_polygon_spot_hatch(
                    MultiPolygon([tip]), part_cfg, layer_num=layer_num, zone="thinwall",
                    power_w=part_cfg.thinwall_power_w, dwell_s=safe_dwell, time_decimals=time_decimals,
                )
                if patch_spots:
                    for sv in patch_spots:
                        sv.island_id = comp_idx
                    all_vectors.extend(patch_spots)
                    continue
            rp = tip.representative_point()
            all_vectors.append(
                ScanVector(
                    x1=float(rp.x), y1=float(rp.y), x2=float(rp.x), y2=float(rp.y),
                    power_w=part_cfg.thinwall_power_w, speed_or_dwell=safe_dwell,
                    before_wait_s=part_cfg.wait_before_melt_s, after_wait_s=part_cfg.wait_after_melt_s,
                    is_spot=True, zone="thinwall", island_id=comp_idx,
                )
            )

    return all_vectors
