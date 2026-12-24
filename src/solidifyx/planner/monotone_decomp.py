"""二维真连通单调区域分解、批量扫描线裁切与细长/曲壁局部主轴自适应模块。

功能职责：
    1. `slice_rotated_polygon_rows`: 向量化批量生成旋转坐标系下的扫描线与截面交集区间；
    2. `decompose_connected_monotone_patches`: 基于 1D X 投影重叠 + 2D 多边形内部桥接连通性校验，
       准确拆分 U/C 形凹槽、孔洞及微米级横向裂隙，避免跨空腔连扫或大跨度隔行碎块化；
    3. `orient_elongated_subdomains`: 对窄长直肋与窄壁弯道按局部最小外接矩形（OBB）主轴自适应
       调整扫描角，使激光优先沿长轴顺壁铺设长扫描线。
"""

from __future__ import annotations

import math
from typing import Dict, List, Optional, Set, Tuple

import numpy as np
from shapely import intersection as shapely_intersection
from shapely import prepare as shapely_prepare
from shapely.geometry import LineString, MultiLineString, MultiPolygon, Polygon, box
from shapely.ops import unary_union

from ..models import EPSILON, PartConfig
from .contour import _ensure_multipolygon


def extract_line_pieces(geom) -> List[Tuple[float, float]]:
    """从 Shapely 相交结果中抽取按左端点升序排列的水平区间 `[(x_lo, x_hi), ...]`。"""
    if geom is None or geom.is_empty:
        return []
    pieces: List[Tuple[float, float]] = []

    def _collect(g) -> None:
        """递归展开复合几何中的 `LineString`，仅保留长度大于 `1e-7 mm` 的水平区间。"""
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


def slice_rotated_polygon_rows(
    rot_poly: MultiPolygon,
    ymin: float,
    ymax: float,
    x_lo: float,
    x_hi: float,
    step_mm: float,
    y_offset_mm: float = 0.0,
) -> List[Tuple[int, float, List[Tuple[float, float]]]]:
    """批量裁切旋转多边形并按行号升序返回 `[(row_idx, y_curr, [(x0, x1), ...]), ...]`。"""
    y_start = ymin + y_offset_mm
    if y_start > ymax + EPSILON or step_mm <= 0.0:
        return []
    n_steps = int(math.floor((ymax + EPSILON - y_start) / step_mm)) + 1
    y_vals = [y_start + i * step_mm for i in range(max(n_steps, 0))]
    if not y_vals:
        return []
    lines = np.asarray([LineString([(x_lo, y), (x_hi, y)]) for y in y_vals], dtype=object)
    shapely_prepare(rot_poly)
    clipped_arr = shapely_intersection(rot_poly, lines)
    return [
        (row_idx, y_curr, extract_line_pieces(clipped))
        for row_idx, (y_curr, clipped) in enumerate(zip(y_vals, clipped_arr))
    ]


def _segments_2d_connected(
    poly_conn: MultiPolygon,
    y_prev: float,
    px0: float,
    px1: float,
    y_curr: float,
    cx0: float,
    cx1: float,
) -> bool:
    """校验相邻两行区间之间在多边形内部是否真实二维连通（拦截横向窄缝跨腔合并）。"""
    ov_lo = max(px0, cx0)
    ov_hi = min(px1, cx1)
    if ov_hi >= ov_lo:
        w = ov_hi - ov_lo
        xs = (
            [ov_lo + 0.5 * w]
            if w <= 1e-4
            else [ov_lo + 0.5 * w, ov_lo + 0.15 * w, ov_lo + 0.85 * w]
        )
        return any(poly_conn.covers(LineString([(x, y_prev), (x, y_curr)])) for x in xs)
    p_near = min(max(0.5 * (cx0 + cx1), px0), px1)
    c_near = min(max(0.5 * (px0 + px1), cx0), cx1)
    return bool(poly_conn.covers(LineString([(p_near, y_prev), (c_near, y_curr)])))


def decompose_connected_monotone_patches(
    rows_data: List[Tuple[int, float, List[Tuple[float, float]]]],
    step_mm: float,
    rot_poly: Optional[MultiPolygon] = None,
) -> List[List[Tuple[int, float, float, float]]]:
    """依据相邻扫描线 1 对 1 重叠与可选二维真实连通性切分单调子区域。"""
    finished: List[List[Tuple[int, float, float, float]]] = []
    # active: [(x_lo, x_hi, y_prev, [(row_idx, y, x_lo, x_hi), ...])]
    active: List[Tuple[float, float, float, List[Tuple[int, float, float, float]]]] = []
    tol = min(max(step_mm * 0.65, 0.005), max(step_mm * 1.2, 0.05))
    poly_conn = None
    if rot_poly is not None and not rot_poly.is_empty:
        poly_conn = rot_poly.buffer(1e-4)
        shapely_prepare(poly_conn)

    for row_idx, y_curr, intervals in rows_data:
        if not intervals:
            for _, _, _, segs in active:
                finished.append(segs)
            active = []
            continue

        if not active:
            active = [(x0, x1, y_curr, [(row_idx, y_curr, x0, x1)]) for x0, x1 in intervals]
            continue

        adj_prev: Dict[int, List[int]] = {i: [] for i in range(len(active))}
        adj_curr: Dict[int, List[int]] = {j: [] for j in range(len(intervals))}
        for i, (px0, px1, y_prev, _) in enumerate(active):
            for j, (cx0, cx1) in enumerate(intervals):
                if min(px1, cx1) - max(px0, cx0) > -tol:
                    if poly_conn is not None and not _segments_2d_connected(
                        poly_conn, y_prev, px0, px1, y_curr, cx0, cx1
                    ):
                        continue
                    adj_prev[i].append(j)
                    adj_curr[j].append(i)

        next_active: List[Tuple[float, float, float, List[Tuple[int, float, float, float]]]] = []
        matched_curr: Set[int] = set()
        for i, (_, _, _, segs) in enumerate(active):
            nbrs = adj_prev[i]
            if len(nbrs) == 1 and len(adj_curr[nbrs[0]]) == 1:
                j = nbrs[0]
                cx0, cx1 = intervals[j]
                segs.append((row_idx, y_curr, cx0, cx1))
                next_active.append((cx0, cx1, y_curr, segs))
                matched_curr.add(j)
            else:
                finished.append(segs)

        for j, (cx0, cx1) in enumerate(intervals):
            if j not in matched_curr:
                next_active.append((cx0, cx1, y_curr, [(row_idx, y_curr, cx0, cx1)]))
        active = next_active

    for _, _, _, segs in active:
        finished.append(segs)
    return finished


def _decompose_rows_to_monotone_patches(
    rows_intervals: List[Tuple[float, List[Tuple[float, float]]]],
    jump_mm: float,
    offset_mm: float | None = None,
) -> List[List[Tuple[float, float, float]]]:
    """向后兼容签名包装：按一维行序列提取单调块 `[(y, x0, x1), ...]`。"""
    base_step = offset_mm if (offset_mm is not None and offset_mm > 0.0) else jump_mm
    indexed = [(idx, y_val, segs) for idx, (y_val, segs) in enumerate(rows_intervals)]
    patches = decompose_connected_monotone_patches(indexed, step_mm=base_step, rot_poly=None)
    return [[(y_val, x0, x1) for _, y_val, x0, x1 in p] for p in patches]


def _obb_major_axis_deg(poly: Polygon) -> Tuple[float, float, float]:
    """返回多边形最小外接矩形的 `(L_maj, W_min, theta_major_deg)`。"""
    obb = poly.minimum_rotated_rectangle
    if not isinstance(obb, Polygon) or obb.is_empty:
        return (0.0, 0.0, 0.0)
    coords = list(obb.exterior.coords)
    if len(coords) < 4:
        return (0.0, 0.0, 0.0)
    p0, p1, p2 = coords[0], coords[1], coords[2]
    e1 = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
    e2 = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
    if e1 >= e2:
        return (e1, e2, math.degrees(math.atan2(p1[1] - p0[1], p1[0] - p0[0])))
    return (e2, e1, math.degrees(math.atan2(p2[1] - p1[1], p2[0] - p1[0])))


def orient_elongated_subdomains(
    infill_poly: MultiPolygon,
    part_cfg: PartConfig,
    default_angle_deg: float,
) -> List[Tuple[MultiPolygon, float]]:
    """识别细长直肋与曲壁窄道并赋予局部 OBB 切向扫描角，其余主体保持默认层间旋转角。"""
    if (
        infill_poly.is_empty
        or part_cfg.switch_adaptive_zoning != 1
        or part_cfg.switch_monotone_decomp != 1
    ):
        return [(infill_poly, default_angle_deg)]

    w_limit = max(3.5 * part_cfg.short_vec_crit_len_mm, 4.0 * part_cfg.thinwall_threshold_mm)
    curve_w_limit = 1.2 * max(part_cfg.short_vec_crit_len_mm, 0.40)

    out: List[Tuple[MultiPolygon, float]] = []
    standard_polys: List[Polygon] = []

    for comp in infill_poly.geoms:
        if comp.area <= 1e-6:
            continue
        l_maj, w_min, theta_deg = _obb_major_axis_deg(comp)
        if w_min > 1e-6 and w_min <= w_limit and l_maj >= 3.0 * w_min and comp.area >= 0.42 * l_maj * w_min:
            out.append((MultiPolygon([comp]), theta_deg))
            continue

        w_est = 2.0 * comp.area / max(comp.length, 1e-6)
        if (
            w_est <= curve_w_limit
            and comp.length >= 12.0 * max(w_est, 0.05)
            and comp.area < 0.42 * max(l_maj * w_min, 1e-6)
        ):
            cell_sz = max(4.5 * w_est, 2.5)
            xmin, ymin, xmax, ymax = comp.bounds
            nx = max(1, int(math.ceil((xmax - xmin) / cell_sz)))
            ny = max(1, int(math.ceil((ymax - ymin) / cell_sz)))
            if nx * ny <= 400:
                cells_ok = False
                for r in range(ny):
                    y0 = ymin + r * cell_sz
                    for c in range(nx):
                        x0 = xmin + c * cell_sz
                        inter = _ensure_multipolygon(comp.intersection(box(x0, y0, x0 + cell_sz, y0 + cell_sz)))
                        for sub in inter.geoms:
                            sl, sw, s_ang = _obb_major_axis_deg(sub)
                            eff_ang = s_ang if (sw > 1e-6 and sl >= 1.5 * sw) else default_angle_deg
                            out.append((MultiPolygon([sub]), eff_ang))
                            cells_ok = True
                if cells_ok:
                    continue

        standard_polys.append(comp)

    if standard_polys:
        std_mp = _ensure_multipolygon(unary_union(standard_polys))
        if not std_mp.is_empty:
            out.insert(0, (std_mp, default_angle_deg))

    return out if out else [(infill_poly, default_angle_deg)]
