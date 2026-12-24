"""复杂截面多圈轮廓偏置、串行剥壳净填充域提取与接缝分散模块。

功能职责：
    1. 在 `cli` 模式下执行**串行剥壳**：先依据 `Beam_compensation` 与 `Contour_spacing`
       对原始 CAD 切片截面执行多圈负偏置并生成轮廓向量，再扣除轮廓带宽（保留可控搭接
       `Contour_hatch_overlap`）得到净填充域 `S_infill`，避免轮廓与填充在边界重复重熔；
    2. 支持层间起止点按黄金比例沿周长分散（Seam Dispersal）与顺/逆时针交替，抑制 Z 向缺陷堆叠；
    3. 对轮廓闭合环上的极短倒角微边执行稳健合并，防止 0.001 mm 量化后坍缩为死点；
    4. 提供 100% 兼容 v1.0 的 `rect` 模式 4 边轮廓与底部 `#` 字网格支撑生成器。

坐标系约定：
    所有输入多边形与输出 `ScanVector` 均处于**零件局部坐标系（单位：mm）**。
"""

from __future__ import annotations

import math
from typing import Dict, List, Optional, Sequence, Tuple

from shapely.geometry import LineString, LinearRing, MultiPolygon

from ..geometry.cli_topology import _ensure_multipolygon
from ..models import EPSILON, LINE_MELT_STRATEGIES, PartConfig, ScanVector, quantize_coord_mm

_GOLDEN_RATIO = 0.6180339887498949


def _ring_to_dispersed_points(
    ring: LinearRing,
    layer_num: int,
    loop_idx: int,
    seam_shift: bool,
    reverse_dir: bool,
) -> List[Tuple[float, float]]:
    """将闭合线环离散为旋转起点（接缝分散）与交替走向的有序顶点闭环。

    原理说明：
        若每层轮廓都在同一个角点起停激光，开关光热瞬态会在 Z 轴形成垂直缺陷线；
        采用黄金比例按 `(layer_num, loop_idx)` 沿周长插值新起点，并逐层奇偶翻转走向。
    """
    coords = list(ring.coords)
    if len(coords) < 4:
        return []
    # 去掉末尾重复闭合点，便于循环索引拼接
    verts = [(float(x), float(y)) for x, y in coords[:-1]]
    if reverse_dir:
        verts.reverse()

    if seam_shift and ring.length > EPSILON:
        frac = (layer_num * _GOLDEN_RATIO + loop_idx * 0.2360679775) % 1.0
        target_dist = frac * ring.length
        # 若翻转过方向，同步重建对应方向 LinearRing 以保证沿弧长插值一致
        directed_ring = LinearRing(verts + [verts[0]])
        seam_pt = directed_ring.interpolate(target_dist)
        sx, sy = float(seam_pt.x), float(seam_pt.y)

        # 查找目标弧长落入的边并插入新起点，保持几何形状完全不变
        cum_dist = 0.0
        insert_idx = len(verts) - 1
        for i in range(len(verts)):
            p1 = verts[i]
            p2 = verts[(i + 1) % len(verts)]
            seg_len = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
            if cum_dist + seg_len >= target_dist - 1e-9:
                insert_idx = i
                break
            cum_dist += seg_len

        rotated = [(sx, sy)]
        # 若新起点几乎与下一顶点重合，则跳过重复点直接接续
        p_after = verts[(insert_idx + 1) % len(verts)]
        start_offset = 2 if math.hypot(p_after[0] - sx, p_after[1] - sy) <= 1e-5 else 1
        for step in range(start_offset, len(verts) + 1):
            pt = verts[(insert_idx + step) % len(verts)]
            if math.hypot(pt[0] - rotated[-1][0], pt[1] - rotated[-1][1]) > 1e-5:
                rotated.append(pt)
        verts = rotated

    if len(verts) < 3:
        return []
    verts.append(verts[0])
    return verts


def _merge_safe_pts(
    pts: Sequence[Tuple[float, float]],
    min_seg_len: float,
    closed: bool,
) -> List[Tuple[float, float]]:
    """按最小安全长度与 0.001 mm 量化约束合并过短微边。"""
    if len(pts) < (4 if closed else 2):
        return []
    merged: List[Tuple[float, float]] = [pts[0]]
    body = pts[1:-1] if closed else pts[1:]
    for pt in body:
        px, py = merged[-1]
        if math.hypot(pt[0] - px, pt[1] - py) >= min_seg_len:
            if quantize_coord_mm(px) != quantize_coord_mm(pt[0]) or quantize_coord_mm(py) != quantize_coord_mm(pt[1]):
                merged.append(pt)
    if closed:
        while len(merged) >= 2:
            lx, ly = merged[-1]
            sx, sy = merged[0]
            if math.hypot(sx - lx, sy - ly) >= min_seg_len and (
                quantize_coord_mm(lx) != quantize_coord_mm(sx) or quantize_coord_mm(ly) != quantize_coord_mm(sy)
            ):
                break
            merged.pop()
        return merged if len(merged) >= 3 else []
    if len(merged) == 1:
        lx, ly = merged[0]
        ex, ey = pts[-1]
        if math.hypot(ex - lx, ey - ly) >= min_seg_len and (
            quantize_coord_mm(lx) != quantize_coord_mm(ex) or quantize_coord_mm(ly) != quantize_coord_mm(ey)
        ):
            merged.append((ex, ey))
    elif len(merged) >= 2 and merged[-1] != pts[-1]:
        px, py = merged[-2]
        ex, ey = pts[-1]
        if math.hypot(ex - px, ey - py) >= min_seg_len and (
            quantize_coord_mm(px) != quantize_coord_mm(ex) or quantize_coord_mm(py) != quantize_coord_mm(ey)
        ):
            merged[-1] = (ex, ey)
    return merged if len(merged) >= 2 else []


def _coords_to_contour_vectors(
    pts: Sequence[Tuple[float, float]],
    part_cfg: PartConfig,
    loop_idx: int,
    island_id: int = 0,
    closed: bool = True,
) -> List[ScanVector]:
    """将闭合环或开放轮廓折线点列转为安全的 0.001 mm 轮廓线扫向量。"""
    min_seg_len = max(part_cfg.short_vec_min_len_mm, 0.002)
    merged = _merge_safe_pts(pts, min_seg_len, closed=closed)
    if not merged:
        return []
    n_edges = len(merged) if closed else len(merged) - 1
    vectors: List[ScanVector] = []
    for i in range(n_edges):
        x1, y1 = merged[i]
        x2, y2 = merged[(i + 1) % len(merged)]
        vectors.append(
            ScanVector(
                x1=x1,
                y1=y1,
                x2=x2,
                y2=y2,
                power_w=part_cfg.power_contour_w,
                speed_or_dwell=part_cfg.scan_speed_contour_mm_s,
                before_wait_s=part_cfg.wait_before_melt_s,
                after_wait_s=part_cfg.wait_after_melt_s,
                is_spot=False,
                zone="contour",
                island_id=island_id,
                round_id=loop_idx + 1,
            )
        )
    return vectors


def _collect_linestrings(geom, out: List[LineString]) -> None:
    """递归提取复合几何中的有效 `LineString` 线段（至少 2 个顶点）。"""
    if geom is None or geom.is_empty:
        return
    if isinstance(geom, LineString):
        if len(geom.coords) >= 2:
            out.append(geom)
    elif hasattr(geom, "geoms"):
        for sub in geom.geoms:
            _collect_linestrings(sub, out)


def _clip_ring_outside_thin_excl(
    pts: Sequence[Tuple[float, float]],
    thin_excl: MultiPolygon,
    part_cfg: PartConfig,
    loop_idx: int,
    island_id: int,
) -> List[ScanVector]:
    """裁剪掉落入薄壁排除区（及接根伪边界）的轮廓段，仅保留零件真实外表面轮廓。"""
    if len(pts) < 4:
        return []
    ls = LineString(pts)
    if not ls.intersects(thin_excl):
        return _coords_to_contour_vectors(pts, part_cfg, loop_idx, island_id=island_id, closed=True)
    pieces: List[LineString] = []
    _collect_linestrings(ls.difference(thin_excl), pieces)
    if not pieces:
        return []
    coord_lists = [[(float(x), float(y)) for x, y in p.coords] for p in pieces]
    # 若起点与终点均未落在薄壁区内，合并首尾开放片段以免接缝分散处无故断成两段
    if len(coord_lists) >= 2:
        p0, p1 = coord_lists[0][0], coord_lists[-1][-1]
        if math.hypot(p0[0] - pts[0][0], p0[1] - pts[0][1]) < 1e-5 and math.hypot(p1[0] - pts[-1][0], p1[1] - pts[-1][1]) < 1e-5:
            coord_lists[0] = coord_lists[-1][:-1] + coord_lists[0]
            coord_lists.pop()
    out: List[ScanVector] = []
    for seg_pts in coord_lists:
        out.extend(_coords_to_contour_vectors(seg_pts, part_cfg, loop_idx, island_id=island_id, closed=False))
    return out


def _order_contour_groups(
    groups: List[Tuple[Tuple[float, float], List[ScanVector]]],
    part_cfg: PartConfig,
) -> List[ScanVector]:
    """对多岛轮廓组按逆保护气流分带与最近邻+2-opt排序（不拆散单岛内部轮廓圈序）。"""
    if len(groups) <= 1 or (part_cfg.switch_upwind_sort != 1 and part_cfg.switch_tsp_sort != 1):
        return [v for _, vecs in groups for v in vecs]

    def _tsp_band(sub: List[int], anchor: Optional[Tuple[float, float]]) -> List[int]:
        if len(sub) <= 1 or part_cfg.switch_tsp_sort != 1:
            return sub
        rem = list(sub)
        seq: List[int] = []
        cur = anchor
        while rem:
            if cur is None:
                pick = rem.pop(0)
            else:
                pick = min(
                    rem,
                    key=lambda idx: math.hypot(
                        groups[idx][1][0].x1 - cur[0], groups[idx][1][0].y1 - cur[1]
                    ),
                )
                rem.remove(pick)
            seq.append(pick)
            last_v = groups[pick][1][-1]
            cur = (last_v.x2, last_v.y2)
        return seq

    indices = list(range(len(groups)))
    if part_cfg.switch_upwind_sort == 1:
        rad = math.radians(part_cfg.gas_flow_angle_deg)
        gx, gy = math.cos(rad), math.sin(rad)
        projs = [gx * g[0][0] + gy * g[0][1] for g in groups]
        max_p, min_p = max(projs), min(projs)
        bw = max(part_cfg.island_size_mm, 3.0)
        banded: Dict[int, List[int]] = {}
        for idx, p in enumerate(projs):
            b_idx = int(math.floor((max_p - p) / bw)) if max_p > min_p else 0
            banded.setdefault(b_idx, []).append(idx)
        ordered_idx: List[int] = []
        anchor_xy: Optional[Tuple[float, float]] = None
        for b_idx in sorted(banded.keys()):
            sub_idx = banded[b_idx]
            if part_cfg.switch_tsp_sort == 1:
                sub_idx = _tsp_band(sub_idx, anchor_xy)
            else:
                sub_idx.sort(key=lambda i: -projs[i])
            ordered_idx.extend(sub_idx)
            lv = groups[ordered_idx[-1]][1][-1]
            anchor_xy = (lv.x2, lv.y2)
    else:
        ordered_idx = _tsp_band(indices, None)

    return [v for idx in ordered_idx for v in groups[idx][1]]


def extract_contours_and_infill_domain(
    slice_poly: MultiPolygon,
    part_cfg: PartConfig,
    layer_num: int,
    full_slice_poly: Optional[MultiPolygon] = None,
) -> Tuple[List[ScanVector], MultiPolygon]:
    """在 `cli` 模式下执行串行剥壳：生成多圈轮廓并返回净填充域 `S_infill`。

    参数：
        slice_poly: 主体截面多边形（若已剥离薄壁，则为扣除薄壁后的 `thick_body`）。
        part_cfg: 单零件工艺配置。
        layer_num: 当前全局整数层号。
        full_slice_poly: 可选未剥薄壁前的完整截面；传入后可避免在厚-薄交界处切出内部伪轮廓。
    """
    if slice_poly.is_empty:
        return [], MultiPolygon()

    base_poly = (
        full_slice_poly
        if (full_slice_poly is not None and not full_slice_poly.is_empty)
        else slice_poly
    )
    thin_excl = (
        _ensure_multipolygon(base_poly.difference(slice_poly))
        if (full_slice_poly is not None and base_poly is not slice_poly)
        else MultiPolygon()
    )

    d_layer = layer_num - part_cfg.layer_start
    reverse_dir = (part_cfg.switch_interlayer_rotate == 1) and (d_layer % 2 == 1)
    seam_shift = part_cfg.contour_seam_shift == 1
    island_groups: List[Tuple[Tuple[float, float], List[ScanVector]]] = []

    if part_cfg.switch_contour == 1 and part_cfg.contour_loops > 0:
        for isl_idx, isl_poly in enumerate(base_poly.geoms, start=1):
            isl_mp = MultiPolygon([isl_poly])
            isl_vecs: List[ScanVector] = []
            for loop_idx in range(part_cfg.contour_loops):
                offset_mm = -(
                    part_cfg.beam_compensation_mm + loop_idx * part_cfg.contour_spacing_mm
                )
                ring_domain = (
                    _ensure_multipolygon(
                        isl_mp.buffer(offset_mm, join_style="mitre", mitre_limit=2.5)
                    )
                    if abs(offset_mm) > EPSILON
                    else isl_mp
                )
                if ring_domain.is_empty:
                    break
                for poly in ring_domain.geoms:
                    for ring in [poly.exterior, *list(poly.interiors)]:
                        pts = _ring_to_dispersed_points(
                            ring=ring,
                            layer_num=layer_num,
                            loop_idx=loop_idx,
                            seam_shift=seam_shift,
                            reverse_dir=reverse_dir,
                        )
                        if not thin_excl.is_empty:
                            isl_vecs.extend(
                                _clip_ring_outside_thin_excl(
                                    pts, thin_excl, part_cfg, loop_idx, island_id=isl_idx
                                )
                            )
                        else:
                            isl_vecs.extend(
                                _coords_to_contour_vectors(
                                    pts, part_cfg, loop_idx, island_id=isl_idx, closed=True
                                )
                            )
            if isl_vecs:
                c = isl_poly.centroid
                island_groups.append(((float(c.x), float(c.y)), isl_vecs))

        contour_band_mm = (
            part_cfg.beam_compensation_mm
            + part_cfg.contour_loops * part_cfg.contour_spacing_mm
        )
        net_offset_mm = min(
            -contour_band_mm + part_cfg.contour_hatch_overlap_mm,
            -part_cfg.beam_compensation_mm,
        )
        if net_offset_mm < -EPSILON:
            infill_base = _ensure_multipolygon(
                base_poly.buffer(net_offset_mm, join_style="mitre", mitre_limit=2.5)
            )
        else:
            infill_base = base_poly
    else:
        if part_cfg.beam_compensation_mm > EPSILON:
            comp_poly = _ensure_multipolygon(
                base_poly.buffer(-part_cfg.beam_compensation_mm, join_style="mitre", mitre_limit=2.5)
            )
            infill_base = comp_poly if not comp_poly.is_empty else base_poly
        else:
            infill_base = base_poly

    infill_poly = (
        _ensure_multipolygon(infill_base.intersection(slice_poly))
        if (not thin_excl.is_empty and not infill_base.is_empty)
        else infill_base
    )
    contour_vectors = _order_contour_groups(island_groups, part_cfg)
    return contour_vectors, infill_poly


def _rotate_xy_cw(x: float, y: float, angle_deg: float) -> Tuple[float, float]:
    """按 v1.0 约定顺时针旋转二维坐标（用于保持 rect 模式兼容）。"""
    if abs(angle_deg) <= EPSILON:
        return x, y
    theta = -math.radians(angle_deg)
    c, s = math.cos(theta), math.sin(theta)
    return x * c - y * s, x * s + y * c


def _emit_rect_border(
    part_cfg: PartConfig,
    x_bound: float,
    y_bound: float,
    mode: int,
    rot_deg: float,
) -> List[ScanVector]:
    """生成 4 边矩形外框轮廓向量（v1.0 轮廓与支撑外框共用）。"""
    tl, tr, br, bl = (-x_bound, y_bound), (x_bound, y_bound), (x_bound, -y_bound), (-x_bound, -y_bound)
    patterns = [[tl, tr, br, bl], [tr, tl, bl, br], [br, bl, tl, tr], [bl, br, tr, tl]]
    ordered = patterns[mode % 4]
    vectors: List[ScanVector] = []
    for i in range(4):
        p1 = _rotate_xy_cw(ordered[i][0], ordered[i][1], rot_deg)
        p2 = _rotate_xy_cw(ordered[(i + 1) % 4][0], ordered[(i + 1) % 4][1], rot_deg)
        if quantize_coord_mm(p1[0]) == quantize_coord_mm(p2[0]) and quantize_coord_mm(p1[1]) == quantize_coord_mm(p2[1]):
            continue
        vectors.append(ScanVector(
            x1=p1[0], y1=p1[1], x2=p2[0], y2=p2[1],
            power_w=part_cfg.power_contour_w, speed_or_dwell=part_cfg.scan_speed_contour_mm_s,
            before_wait_s=part_cfg.wait_before_melt_s, after_wait_s=part_cfg.wait_after_melt_s,
            is_spot=False, zone="contour", round_id=1,
        ))
    return vectors


def plan_rect_contour_layer(part_cfg: PartConfig, layer_num: int) -> List[ScanVector]:
    """在 `rect` 模式下生成单层 4 边矩形轮廓（完整继承 v1.0 起点与顺逆时针规则）。"""
    if part_cfg.switch_contour != 1:
        return []
    cx = part_cfg.sample_size_x_mm / 2.0 + part_cfg.contour_offset_mm
    cy = part_cfg.sample_size_y_mm / 2.0 + part_cfg.contour_offset_mm
    if cx <= 0.0 or cy <= 0.0:
        raise ValueError(f"[Part {part_cfg.part_id}] 非法 rect 轮廓尺寸 (cx={cx:.3f}, cy={cy:.3f})。")
    mode = ((layer_num - part_cfg.layer_start) % 4) if part_cfg.switch_interlayer_rotate == 1 else 0
    rot_deg = part_cfg.rotate_angle_deg if part_cfg.melt_strategy in LINE_MELT_STRATEGIES else 0.0
    return _emit_rect_border(part_cfg, cx, cy, mode, rot_deg)


def plan_rect_bottom_support_layer(part_cfg: PartConfig, layer_num: int) -> List[ScanVector]:
    """在 `rect` 模式下为底部 `1 ~ layer_start - 1` 层生成 `#` 字形网格支撑。"""
    if part_cfg.switch_support != 1 or layer_num >= part_cfg.layer_start:
        return []
    x_half, y_half = part_cfg.sample_size_x_mm / 2.0, part_cfg.sample_size_y_mm / 2.0
    connect = part_cfg.switch_contour == 1
    x_bound = x_half + (part_cfg.contour_offset_mm if connect else 0.0)
    y_bound = y_half + (part_cfg.contour_offset_mm if connect else 0.0)
    rot_deg = part_cfg.rotate_angle_deg if part_cfg.melt_strategy in LINE_MELT_STRATEGIES else 0.0

    vectors: List[ScanVector] = []
    if connect:
        mode = ((layer_num - 1) % 4) if part_cfg.switch_interlayer_rotate == 1 else 0
        vectors.extend(_emit_rect_border(part_cfg, x_bound, y_bound, mode, rot_deg))

    def _add_sup(a: Tuple[float, float], b: Tuple[float, float]) -> None:
        p1, p2 = _rotate_xy_cw(a[0], a[1], rot_deg), _rotate_xy_cw(b[0], b[1], rot_deg)
        if quantize_coord_mm(p1[0]) == quantize_coord_mm(p2[0]) and quantize_coord_mm(p1[1]) == quantize_coord_mm(p2[1]):
            return
        vectors.append(ScanVector(
            x1=p1[0], y1=p1[1], x2=p2[0], y2=p2[1],
            power_w=part_cfg.power_support_w, speed_or_dwell=part_cfg.scan_speed_support_mm_s,
            before_wait_s=part_cfg.wait_before_melt_s, after_wait_s=part_cfg.wait_after_melt_s,
            is_spot=False, zone="support",
        ))

    mx, my = part_cfg.support_mesh_number_x, part_cfg.support_mesh_number_y
    if mx > 0:
        dx = 2.0 * x_bound / (mx + 1)
        for i in range(mx):
            x = -x_bound + (i + 1) * dx
            y_a, y_b = (-y_bound, y_bound) if i % 2 == 0 else (y_bound, -y_bound)
            _add_sup((x, y_a), (x, y_b))
    if my > 0:
        dy = 2.0 * y_bound / (my + 1)
        for j in range(my):
            y = -y_bound + (j + 1) * dy
            x_a, x_b = (-x_bound, x_bound) if j % 2 == 0 else (x_bound, -x_bound)
            _add_sup((x_a, y), (x_b, y))
    return vectors
