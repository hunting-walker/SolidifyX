"""大跨度对半跳线序、轮廓/支撑点熔离散与回形线（外→内/内→外）规划模块。

功能职责：
    1. `build_interlace_pass_order`: 为大跨度隔行线扫生成顺序跳线或对半最大间距插空轮次序；
    2. `discretize_vectors_to_spots`: 在严格全点熔模式（`pure_scan_mode="full_spot"`）下，
       将闭合轮廓与支撑线段按 `Spot_offset_x` 等弧长去重离散为定点点熔指令；
    3. `plan_rect_spiral_hatch`: 为 `rect` 模式生成连续无空跳的四边“回”字螺旋扫描路径；
    4. `plan_polygon_spiral_hatch`: 为 `cli` 模式复杂多边形生成斜接抽稀同心回形路径（外→内/内→外），
       并在最内圈无法继续偏置时自动衔接中轴线扫填平中心残脊。

坐标系约定：
    全部输出 `ScanVector` 均位于零件局部坐标系（单位：mm）。
"""

from __future__ import annotations

import copy
import math
from typing import Dict, List, Optional, Sequence, Set, Tuple

from shapely.geometry import LinearRing, MultiPolygon, Point, Polygon

from ..cli_topology import _ensure_multipolygon
from ..io_utils import ceil_to_decimals
from ..models import (
    DEFAULT_TIME_DECIMALS,
    EPSILON,
    PartConfig,
    ScanVector,
    ZoneType,
    quantize_coord_mm,
)

_GOLDEN_RATIO = 0.6180339887498949


def build_interlace_pass_order(order: int, mode: str = "sequential") -> List[int]:
    """生成大跨度隔行线扫的子轮次执行索引序列（0..order-1）。

    原理说明：
        当 `mode == "halving"` 时，基于圆周最大最小间距贪心准则挑选下一轮次，
        使新熔道始终落在已扫描相邻两道之间的最大未熔区间正中（如 `order=8` 生成
        `[0, 4, 2, 6, 1, 5, 3, 7]`），最大化热扩散对称性。
    """
    n = max(int(order), 1)
    if mode != "halving" or n <= 2:
        return list(range(n))

    def _circ_dist(a: int, b: int) -> int:
        d = abs(a - b)
        return min(d, n - d)

    chosen: List[int] = [0]
    remaining: List[int] = list(range(1, n))
    while remaining:
        prev = chosen[-1]
        pick = max(
            remaining,
            key=lambda cand: (
                min(_circ_dist(cand, c) for c in chosen),
                _circ_dist(cand, prev),
                -cand,
            ),
        )
        chosen.append(pick)
        remaining.remove(pick)
    return chosen


def discretize_vectors_to_spots(
    vectors: Sequence[ScanVector],
    part_cfg: PartConfig,
    layer_num: int,
    time_decimals: int = DEFAULT_TIME_DECIMALS,
) -> List[ScanVector]:
    """将轮廓或支撑线段按 `Spot_offset_x` 等弧长去重离散为纯点熔指令序列。"""
    if not vectors:
        return []

    pitch = max(part_cfg.spot_offset_x_mm, 0.01)
    dedup_r = 0.35 * pitch
    dedup_r2 = dedup_r * dedup_r
    d_layer = layer_num - part_cfg.layer_start
    d_list = part_cfg.spot_dwell_time_s
    dwell_val = ceil_to_decimals(
        max(d_list[min(max(d_layer, 0), len(d_list) - 1)], part_cfg.min_spot_dwell_s, 10.0 ** (-time_decimals)),
        time_decimals,
    )
    o_x = max(int(part_cfg.spot_order_x), 1)

    zone_order: List[ZoneType] = []
    by_zone: Dict[ZoneType, List[ScanVector]] = {}
    preserved_spots: List[ScanVector] = []

    for v in vectors:
        if not v.enabled:
            continue
        if v.is_spot:
            preserved_spots.append(copy.copy(v))
            continue
        if v.zone not in by_zone:
            by_zone[v.zone] = []
            zone_order.append(v.zone)
        by_zone[v.zone].append(v)

    out: List[ScanVector] = []
    for zone in zone_order:
        grid: Dict[Tuple[int, int], List[Tuple[float, float]]] = {}
        sampled: List[Tuple[float, float, float, float, float]] = []

        def _try_push(px: float, py: float, pwr: float, bw: float, aw: float) -> None:
            qx = quantize_coord_mm(px)
            qy = quantize_coord_mm(py)
            gx = int(math.floor(qx / dedup_r))
            gy = int(math.floor(qy / dedup_r))
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for ex, ey in grid.get((gx + dx, gy + dy), ()):
                        if (qx - ex) * (qx - ex) + (qy - ey) * (qy - ey) < dedup_r2:
                            return
            grid.setdefault((gx, gy), []).append((qx, qy))
            sampled.append((px, py, pwr, bw, aw))

        prev_end: Optional[Tuple[float, float]] = None
        next_sample_dist = 0.0
        for v in by_zone[zone]:
            x1, y1, x2, y2 = v.effective_endpoints()
            seg_len = math.hypot(x2 - x1, y2 - y1)
            if prev_end is None or math.hypot(x1 - prev_end[0], y1 - prev_end[1]) > 1e-4:
                next_sample_dist = 0.0
            if seg_len <= EPSILON:
                _try_push(x1, y1, v.power_w, v.before_wait_s, v.after_wait_s)
                prev_end = (x2, y2)
                continue
            s_dist = next_sample_dist
            seg_pts: List[Tuple[float, float]] = []
            while s_dist <= seg_len + 1e-9:
                t = min(1.0, max(0.0, s_dist / seg_len))
                seg_pts.append((x1 + (x2 - x1) * t, y1 + (y2 - y1) * t))
                s_dist += pitch
            n_sp = len(seg_pts)
            for s_i, (spx, spy) in enumerate(seg_pts):
                bw_i = v.before_wait_s if s_i == 0 else part_cfg.wait_before_melt_s
                aw_i = v.after_wait_s if s_i == n_sp - 1 else part_cfg.wait_after_melt_s
                _try_push(spx, spy, v.power_w, bw_i, aw_i)
            next_sample_dist = s_dist - seg_len
            prev_end = (x2, y2)

        for r_idx in range(o_x):
            chunk = sampled[r_idx::o_x]
            if not chunk:
                continue
            n_chunk = len(chunk)
            for idx, (px, py, pwr, bw, aw) in enumerate(chunk):
                extra = (
                    part_cfg.wait_after_round_s
                    if (idx == n_chunk - 1 and part_cfg.wait_after_round_s > 0.0)
                    else 0.0
                )
                out.append(
                    ScanVector(
                        x1=px,
                        y1=py,
                        x2=px,
                        y2=py,
                        power_w=pwr,
                        speed_or_dwell=dwell_val,
                        before_wait_s=bw,
                        after_wait_s=aw + extra,
                        is_spot=True,
                        zone=zone,
                        round_id=r_idx + 1,
                    )
                )

    out.extend(preserved_spots)
    return out


def _polyline_to_safe_vectors(
    pts: Sequence[Tuple[float, float]],
    part_cfg: PartConfig,
    zone: ZoneType,
    power_w: float,
    speed_mm_s: float,
    island_id: int = 0,
    round_id: int = 1,
    closed_ring: bool = False,
) -> List[ScanVector]:
    """将连续折线点列按 0.001 mm 量化安全门限转换为线扫 `ScanVector` 序列。"""
    if len(pts) < (4 if closed_ring else 2):
        return []
    min_len = max(part_cfg.short_vec_min_len_mm, 0.002)
    merged: List[Tuple[float, float]] = [pts[0]]

    body = pts[1:-1] if closed_ring else pts[1:]
    for pt in body:
        lx, ly = merged[-1]
        if math.hypot(pt[0] - lx, pt[1] - ly) < min_len:
            continue
        if quantize_coord_mm(lx) == quantize_coord_mm(pt[0]) and quantize_coord_mm(ly) == quantize_coord_mm(pt[1]):
            continue
        merged.append(pt)

    if closed_ring:
        # 参照 contour.py 收口逻辑：若末段过短或量化重合，回退弹出倒数点确保严格闭合到起点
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
    elif len(merged) < 2:
        return []

    vectors: List[ScanVector] = []
    for i in range(len(merged) - 1):
        x1, y1 = merged[i]
        x2, y2 = merged[i + 1]
        vectors.append(
            ScanVector(
                x1=x1,
                y1=y1,
                x2=x2,
                y2=y2,
                power_w=power_w,
                speed_or_dwell=speed_mm_s,
                before_wait_s=part_cfg.wait_before_melt_s,
                after_wait_s=part_cfg.wait_after_melt_s,
                is_spot=False,
                zone=zone,
                island_id=island_id,
                round_id=round_id,
            )
        )
    return vectors


def plan_rect_spiral_hatch(
    part_cfg: PartConfig,
    layer_num: int,
    outward: bool = False,
) -> List[ScanVector]:
    """为 `rect` 模式生成连续无空跳的四边“回”字螺旋线扫路径（外→内或内→外）。"""
    h = max(part_cfg.line_offset_hatch_mm, 0.01)
    hx = part_cfg.sample_size_x_mm / 2.0
    hy = part_cfg.sample_size_y_mm / 2.0
    if part_cfg.switch_contour == 1 and abs(part_cfg.contour_offset_mm) < 0.5 * h and hx > h and hy > h:
        hx -= h
        hy -= h

    left, right, bottom, top = -hx, hx, -hy, hy
    pts: List[Tuple[float, float]] = [(left, top)]
    while right - left >= -EPSILON and top - bottom >= -EPSILON:
        pts.append((right, top))
        if top - bottom < h - EPSILON:
            break
        pts.append((right, bottom))
        if right - left < h - EPSILON:
            break
        pts.append((left, bottom))
        top -= h
        if top < bottom - EPSILON:
            break
        pts.append((left, top))
        left += h
        right -= h
        bottom += h

    if right - left > 1.2 * h and top - bottom > 0.5 * h:
        mid_y = 0.5 * (top + bottom)
        if abs(pts[-1][1] - mid_y) > 0.25 * h:
            pts.append((pts[-1][0], mid_y))
        target_x = right if abs(pts[-1][0] - left) < abs(pts[-1][0] - right) else left
        if len(pts) < 2 or abs(pts[-2][1] - mid_y) > 0.1 * h or (target_x - pts[-1][0]) * (pts[-1][0] - pts[-2][0]) >= -EPSILON:
            pts.append((target_x, mid_y))

    d_layer = layer_num - part_cfg.layer_start
    mode = (d_layer % 4) if part_cfg.switch_interlayer_rotate == 1 else 0
    if mode == 1:
        pts = [(-x, y) for x, y in pts]
    elif mode == 2:
        pts = [(-x, -y) for x, y in pts]
    elif mode == 3:
        pts = [(x, -y) for x, y in pts]

    rot_deg = part_cfg.rotate_angle_deg
    if abs(rot_deg) > EPSILON:
        theta = -math.radians(rot_deg)
        c, s = math.cos(theta), math.sin(theta)
        pts = [(x * c - y * s, x * s + y * c) for x, y in pts]

    if outward:
        pts.reverse()
    return _polyline_to_safe_vectors(
        pts, part_cfg, zone="core", power_w=part_cfg.power_hatch_w, speed_mm_s=part_cfg.scan_speed_hatch_mm_s
    )


def _rotate_ring_coords(
    ring: LinearRing,
    simp_tol: float,
    anchor_xy: Optional[Tuple[float, float]],
    layer_num: int,
    ring_idx: int,
) -> List[Tuple[float, float]]:
    """对单条闭合环执行可控抽稀，并按最近锚点或层间黄金比例分散起止点。"""
    coords = list(ring.simplify(simp_tol, preserve_topology=False).coords)
    if len(coords) < 4:
        coords = list(ring.coords)
    if len(coords) < 4:
        return []
    verts = [(float(x), float(y)) for x, y in coords[:-1]]
    if anchor_xy is not None:
        ax, ay = anchor_xy
        start_idx = min(range(len(verts)), key=lambda i: (verts[i][0] - ax) ** 2 + (verts[i][1] - ay) ** 2)
    else:
        frac = (layer_num * _GOLDEN_RATIO + ring_idx * 0.2360679775) % 1.0
        start_idx = int(frac * len(verts)) % len(verts)
    rotated = verts[start_idx:] + verts[:start_idx]
    rotated.append(rotated[0])
    return rotated


def _reverse_vectors(vecs: Sequence[ScanVector]) -> List[ScanVector]:
    """按相反顺序并翻转起止方向返回扫描矢量副本。"""
    return [
        ScanVector(
            x1=v.x2, y1=v.y2, x2=v.x1, y2=v.y1,
            power_w=v.power_w, speed_or_dwell=v.speed_or_dwell,
            before_wait_s=v.before_wait_s, after_wait_s=v.after_wait_s,
            is_spot=v.is_spot, zone=v.zone, island_id=v.island_id, round_id=v.round_id,
        )
        for v in reversed(vecs)
    ]


def _orient_spine_chains(spine_vecs: List[ScanVector], anchor_xy: Optional[Tuple[float, float]]) -> List[ScanVector]:
    """将中轴折线按连通段拆分，基于锚点做最近端起扫与段序重排，减少跨颈空跳。"""
    if not spine_vecs or anchor_xy is None:
        return spine_vecs
    chains: List[List[ScanVector]] = [[spine_vecs[0]]]
    for sv in spine_vecs[1:]:
        prev = chains[-1][-1]
        if math.hypot(sv.x1 - prev.x2, sv.y1 - prev.y2) <= 0.05:
            chains[-1].append(sv)
        else:
            chains.append([sv])
    ordered: List[ScanVector] = []
    cur, remaining = anchor_xy, list(chains)
    while remaining:
        best_i, best_rev, best_d2 = 0, False, float("inf")
        for i, ch in enumerate(remaining):
            d_s = (ch[0].x1 - cur[0]) ** 2 + (ch[0].y1 - cur[1]) ** 2
            d_e = (ch[-1].x2 - cur[0]) ** 2 + (ch[-1].y2 - cur[1]) ** 2
            if d_s < best_d2:
                best_i, best_rev, best_d2 = i, False, d_s
            if d_e < best_d2:
                best_i, best_rev, best_d2 = i, True, d_e
        chosen = _reverse_vectors(remaining.pop(best_i)) if best_rev else remaining.pop(best_i)
        ordered.extend(chosen)
        cur = (chosen[-1].x2, chosen[-1].y2)
    return ordered


def plan_polygon_spiral_hatch(
    infill_poly: MultiPolygon,
    part_cfg: PartConfig,
    layer_num: int,
    zone: ZoneType = "core",
    power_w: float | None = None,
    speed_mm_s: float | None = None,
    outward: bool = False,
) -> List[ScanVector]:
    """为 `cli` 模式任意复杂多边形生成斜接抽稀同心“回”形路径（外→内或内→外）。"""
    if infill_poly.is_empty:
        return []

    from .hatch_line import partition_into_merged_islands
    from .thin_wall import plan_thin_wall_zone

    p_val = part_cfg.power_hatch_w if power_w is None else power_w
    v_val = part_cfg.scan_speed_hatch_mm_s if speed_mm_s is None else speed_mm_s
    h = max(part_cfg.line_offset_hatch_mm, 0.01)
    simp_tol = min(max(0.08 * h, 0.005), 0.02)
    d_layer = layer_num - part_cfg.layer_start

    if part_cfg.switch_island_partition == 1:
        domains = [
            (isl_id, isl_mp)
            for isl_id, _, isl_mp in partition_into_merged_islands(infill_poly, part_cfg, d_layer=d_layer)
        ]
    else:
        domains = [(idx, MultiPolygon([poly])) for idx, poly in enumerate(infill_poly.geoms, start=1)]

    thin_cfg = copy.copy(part_cfg)
    thin_cfg.melt_strategy = 1
    thin_cfg.thinwall_strategy = "medial"
    thin_cfg.thinwall_threshold_mm = max(h, 0.05)
    thin_cfg.thinwall_power_w = p_val
    thin_cfg.thinwall_speed_mm_s = v_val
    thin_cfg.pure_scan_mode = "full_line"

    all_vectors: List[ScanVector] = []
    for isl_id, dom in domains:
        cur = dom

        dom_vecs: List[ScanVector] = []
        anchor_xy: Optional[Tuple[float, float]] = None
        bxmin, bymin, bxmax, bymax = dom.bounds
        max_steps = max(2000, int(math.ceil(math.hypot(bxmax - bxmin, bymax - bymin) / h)) + 10)
        # 基于偏置口袋树（Offset Pocket Tree）执行深度优先清袋，消除缩颈分裂后的跨腔乒乓空跳
        stack: List[Tuple[Polygon, int]] = [(p, 0) for p in reversed(list(cur.geoms))]
        while stack:
            poly, step = stack.pop()
            rings: List[LinearRing] = [poly.exterior]
            if poly.interiors:
                holes = list(poly.interiors)
                if anchor_xy is not None and len(holes) > 1:
                    ap = Point(anchor_xy)
                    holes.sort(key=lambda r: float(r.distance(ap)))
                rings.extend(holes)

            for ring in rings:
                pts = _rotate_ring_coords(ring, simp_tol, anchor_xy, layer_num, step)
                ring_vecs = _polyline_to_safe_vectors(
                    pts,
                    part_cfg,
                    zone=zone,
                    power_w=p_val,
                    speed_mm_s=v_val,
                    island_id=isl_id,
                    round_id=1,
                    closed_ring=True,
                )
                if ring_vecs:
                    dom_vecs.extend(ring_vecs)
                    anchor_xy = (ring_vecs[-1].x2, ring_vecs[-1].y2)

            poly_mp = MultiPolygon([poly])
            nxt = _ensure_multipolygon(poly_mp.buffer(-h, join_style="mitre", mitre_limit=2.5))
            if nxt.is_empty:
                spine_area = _ensure_multipolygon(poly_mp.buffer(-0.45 * h))
            else:
                spine_area = _ensure_multipolygon(poly_mp.buffer(-0.45 * h).difference(nxt.buffer(h)))
            if not spine_area.is_empty:
                spine_vecs = _orient_spine_chains(
                    plan_thin_wall_zone(spine_area, thin_cfg, layer_num=layer_num),
                    anchor_xy,
                )
                for sv in spine_vecs:
                    sv.zone = zone
                    sv.island_id = isl_id
                    sv.round_id = 1
                    dom_vecs.append(sv)
                    anchor_xy = (sv.x2, sv.y2)

            if nxt.is_empty or step + 1 >= max_steps:
                continue

            children = list(nxt.geoms)
            if len(children) > 1 and anchor_xy is not None:
                ap = Point(anchor_xy)
                children.sort(key=lambda c: float(c.distance(ap)))
            for child in reversed(children):
                stack.append((child, step + 1))

        if outward and dom_vecs:
            dom_vecs = _reverse_vectors(dom_vecs)
        all_vectors.extend(dom_vecs)

    return all_vectors
