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
from typing import List, Sequence, Tuple

import numpy as np
from shapely.geometry import LinearRing, MultiPolygon, Polygon
from shapely.ops import unary_union
from shapely.validation import make_valid

from ..models import EPSILON, LINE_MELT_STRATEGIES, PartConfig, ScanVector, quantize_coord_mm

_GOLDEN_RATIO = 0.6180339887498949


def _ensure_multipolygon(geom) -> MultiPolygon:
    """将任意 Shapely 几何体规整化为有效 Polygon 构成的 MultiPolygon。"""
    if geom is None or geom.is_empty:
        return MultiPolygon()
    if not geom.is_valid:
        geom = make_valid(geom)
    if geom.is_empty:
        return MultiPolygon()
    if isinstance(geom, Polygon):
        return MultiPolygon([geom]) if geom.area > 1e-9 else MultiPolygon()
    if isinstance(geom, MultiPolygon):
        polys = [p for p in geom.geoms if p.area > 1e-9]
        return MultiPolygon(polys) if polys else MultiPolygon()
    polys: List[Polygon] = []
    for sub in getattr(geom, "geoms", []):
        if isinstance(sub, Polygon) and sub.area > 1e-9:
            polys.append(sub)
        elif isinstance(sub, MultiPolygon):
            polys.extend(p for p in sub.geoms if p.area > 1e-9)
    return MultiPolygon(polys) if polys else MultiPolygon()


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
        insert_idx = 0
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


def _ring_points_to_vectors(
    closed_pts: Sequence[Tuple[float, float]],
    part_cfg: PartConfig,
    loop_idx: int,
) -> List[ScanVector]:
    """将闭合环顶点列表转为安全的 0.001 mm 轮廓线扫向量（自动合并过短微边）。"""
    if len(closed_pts) < 4:
        return []
    min_seg_len = max(part_cfg.short_vec_min_len_mm, 0.002)

    # 先按最小安全长度合并微小倒角碎边，确保封闭环不因直接丢弃而出现缺口
    merged: List[Tuple[float, float]] = [closed_pts[0]]
    for pt in closed_pts[1:-1]:
        px, py = merged[-1]
        if math.hypot(pt[0] - px, pt[1] - py) >= min_seg_len:
            rx1, ry1 = quantize_coord_mm(px), quantize_coord_mm(py)
            rx2, ry2 = quantize_coord_mm(pt[0]), quantize_coord_mm(pt[1])
            if rx1 != rx2 or ry1 != ry2:
                merged.append(pt)

    # 确保末点闭合回起点且最后一条边同样不坍缩
    while len(merged) >= 2:
        lx, ly = merged[-1]
        sx, sy = merged[0]
        rx1, ry1 = quantize_coord_mm(lx), quantize_coord_mm(ly)
        rx2, ry2 = quantize_coord_mm(sx), quantize_coord_mm(sy)
        if math.hypot(sx - lx, sy - ly) >= min_seg_len and (rx1 != rx2 or ry1 != ry2):
            break
        merged.pop()

    if len(merged) < 3:
        return []

    vectors: List[ScanVector] = []
    for i in range(len(merged)):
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
                round_id=loop_idx + 1,
            )
        )
    return vectors


def extract_contours_and_infill_domain(
    slice_poly: MultiPolygon,
    part_cfg: PartConfig,
    layer_num: int,
) -> Tuple[List[ScanVector], MultiPolygon]:
    """在 `cli` 模式下执行串行剥壳：生成多圈轮廓并返回净填充域 `S_infill`。

    参数：
        slice_poly: 当前层零件局部坐标下的实体截面多边形（MultiPolygon）。
        part_cfg: 单零件工艺配置。
        layer_num: 当前全局整数层号。

    返回：
        `(contour_vectors, infill_poly)`:
            - `contour_vectors`: 本层全部外环与内孔的多圈轮廓扫描向量；
            - `infill_poly`: 扣除轮廓带宽并留出搭接量后的净填充域（mm²）。
    """
    if slice_poly.is_empty:
        return [], MultiPolygon()

    contour_vectors: List[ScanVector] = []
    d_layer = layer_num - part_cfg.layer_start
    reverse_dir = (part_cfg.switch_interlayer_rotate == 1) and (d_layer % 2 == 1)
    seam_shift = part_cfg.contour_seam_shift == 1

    if part_cfg.switch_contour == 1 and part_cfg.contour_loops > 0:
        for loop_idx in range(part_cfg.contour_loops):
            offset_mm = -(
                part_cfg.beam_compensation_mm + loop_idx * part_cfg.contour_spacing_mm
            )
            ring_domain = (
                _ensure_multipolygon(
                    slice_poly.buffer(offset_mm, join_style="mitre", mitre_limit=2.5)
                )
                if abs(offset_mm) > EPSILON
                else slice_poly
            )
            # 若偏置过深导致薄壁区域完全消失，优雅终止更内圈生成而不抛出几何异常
            if ring_domain.is_empty:
                break

            for poly in ring_domain.geoms:
                rings = [poly.exterior, *list(poly.interiors)]
                for ring in rings:
                    pts = _ring_to_dispersed_points(
                        ring=ring,
                        layer_num=layer_num,
                        loop_idx=loop_idx,
                        seam_shift=seam_shift,
                        reverse_dir=reverse_dir,
                    )
                    contour_vectors.extend(_ring_points_to_vectors(pts, part_cfg, loop_idx))

        # 从最内圈轮廓向内推算净填充域，避免填充线覆盖轮廓或溢出表面
        contour_band_mm = (
            part_cfg.beam_compensation_mm
            + max(part_cfg.contour_loops - 1, 0) * part_cfg.contour_spacing_mm
        )
        net_offset_mm = -contour_band_mm + part_cfg.contour_hatch_overlap_mm
        if net_offset_mm < -EPSILON:
            infill_poly = _ensure_multipolygon(
                slice_poly.buffer(net_offset_mm, join_style="mitre", mitre_limit=2.5)
            )
        elif net_offset_mm > EPSILON:
            infill_poly = _ensure_multipolygon(
                slice_poly.buffer(net_offset_mm, join_style="mitre", mitre_limit=2.5)
            )
        else:
            infill_poly = slice_poly
    else:
        # 无轮廓时仍保留光斑半宽内缩补偿，防止全点熔或无轮廓线扫外尺寸外涨
        if part_cfg.beam_compensation_mm > EPSILON:
            comp_poly = _ensure_multipolygon(
                slice_poly.buffer(-part_cfg.beam_compensation_mm, join_style="mitre", mitre_limit=2.5)
            )
            infill_poly = comp_poly if not comp_poly.is_empty else slice_poly
        else:
            infill_poly = slice_poly

    return contour_vectors, infill_poly


def _rotate_xy_cw(x: float, y: float, angle_deg: float) -> Tuple[float, float]:
    """按 v1.0 约定顺时针旋转二维坐标（用于保持 rect 模式兼容）。"""
    if abs(angle_deg) <= EPSILON:
        return x, y
    theta = -math.radians(angle_deg)
    c, s = math.cos(theta), math.sin(theta)
    return x * c - y * s, x * s + y * c


def plan_rect_contour_layer(part_cfg: PartConfig, layer_num: int) -> List[ScanVector]:
    """在 `rect` 模式下生成单层 4 边矩形轮廓（完整继承 v1.0 起点与顺逆时针规则）。"""
    if part_cfg.switch_contour != 1:
        return []

    cx = part_cfg.sample_size_x_mm / 2.0 + part_cfg.contour_offset_mm
    cy = part_cfg.sample_size_y_mm / 2.0 + part_cfg.contour_offset_mm
    if cx <= 0.0 or cy <= 0.0:
        raise ValueError(
            f"[Part {part_cfg.part_id}] 非法 rect 轮廓尺寸 (cx={cx:.3f}, cy={cy:.3f})。"
        )

    tl, tr, br, bl = (-cx, cy), (cx, cy), (cx, -cy), (-cx, -cy)
    patterns = [
        [tl, tr, br, bl],
        [tr, tl, bl, br],
        [br, bl, tl, tr],
        [bl, br, tr, tl],
    ]
    d_layer = layer_num - part_cfg.layer_start
    mode = d_layer % 4 if part_cfg.switch_interlayer_rotate == 1 else 0
    ordered = patterns[mode]
    rot_deg = part_cfg.rotate_angle_deg if part_cfg.melt_strategy in LINE_MELT_STRATEGIES else 0.0

    vectors: List[ScanVector] = []
    for i in range(4):
        p1 = _rotate_xy_cw(ordered[i][0], ordered[i][1], rot_deg)
        p2 = _rotate_xy_cw(ordered[(i + 1) % 4][0], ordered[(i + 1) % 4][1], rot_deg)
        vectors.append(
            ScanVector(
                x1=p1[0],
                y1=p1[1],
                x2=p2[0],
                y2=p2[1],
                power_w=part_cfg.power_contour_w,
                speed_or_dwell=part_cfg.scan_speed_contour_mm_s,
                before_wait_s=part_cfg.wait_before_melt_s,
                after_wait_s=part_cfg.wait_after_melt_s,
                is_spot=False,
                zone="contour",
                round_id=1,
            )
        )
    return vectors


def plan_rect_bottom_support_layer(part_cfg: PartConfig, layer_num: int) -> List[ScanVector]:
    """在 `rect` 模式下为底部 `1 ~ layer_start - 1` 层生成 `#` 字形网格支撑。"""
    if part_cfg.switch_support != 1 or layer_num >= part_cfg.layer_start:
        return []

    x_half = part_cfg.sample_size_x_mm / 2.0
    y_half = part_cfg.sample_size_y_mm / 2.0
    connect = part_cfg.switch_contour == 1
    x_bound = x_half + (part_cfg.contour_offset_mm if connect else 0.0)
    y_bound = y_half + (part_cfg.contour_offset_mm if connect else 0.0)
    rot_deg = part_cfg.rotate_angle_deg if part_cfg.melt_strategy in LINE_MELT_STRATEGIES else 0.0

    vectors: List[ScanVector] = []

    # 1) 若开启轮廓，先走支撑外框轮廓（复刻 v1.0 支撑衔接语义）
    if connect:
        tl, tr, br, bl = (-x_bound, y_bound), (x_bound, y_bound), (x_bound, -y_bound), (-x_bound, -y_bound)
        patterns = [[tl, tr, br, bl], [tr, tl, bl, br], [br, bl, tl, tr], [bl, br, tr, tl]]
        ordered = patterns[(layer_num - 1) % 4 if part_cfg.switch_interlayer_rotate == 1 else 0]
        for i in range(4):
            p1 = _rotate_xy_cw(ordered[i][0], ordered[i][1], rot_deg)
            p2 = _rotate_xy_cw(ordered[(i + 1) % 4][0], ordered[(i + 1) % 4][1], rot_deg)
            vectors.append(
                ScanVector(
                    x1=p1[0],
                    y1=p1[1],
                    x2=p2[0],
                    y2=p2[1],
                    power_w=part_cfg.power_contour_w,
                    speed_or_dwell=part_cfg.scan_speed_contour_mm_s,
                    before_wait_s=part_cfg.wait_before_melt_s,
                    after_wait_s=part_cfg.wait_after_melt_s,
                    is_spot=False,
                    zone="contour",
                    round_id=1,
                )
            )

    # 2) # 形内部网格支撑线
    mx, my = part_cfg.support_mesh_number_x, part_cfg.support_mesh_number_y
    if mx > 0:
        dx = 2.0 * x_bound / (mx + 1)
        for i in range(mx):
            x = -x_bound + (i + 1) * dx
            y_a, y_b = (-y_bound, y_bound) if i % 2 == 0 else (y_bound, -y_bound)
            p1 = _rotate_xy_cw(x, y_a, rot_deg)
            p2 = _rotate_xy_cw(x, y_b, rot_deg)
            vectors.append(
                ScanVector(
                    x1=p1[0],
                    y1=p1[1],
                    x2=p2[0],
                    y2=p2[1],
                    power_w=part_cfg.power_support_w,
                    speed_or_dwell=part_cfg.scan_speed_support_mm_s,
                    before_wait_s=part_cfg.wait_before_melt_s,
                    after_wait_s=part_cfg.wait_after_melt_s,
                    is_spot=False,
                    zone="support",
                )
            )
    if my > 0:
        dy = 2.0 * y_bound / (my + 1)
        for j in range(my):
            y = -y_bound + (j + 1) * dy
            x_a, x_b = (-x_bound, x_bound) if j % 2 == 0 else (x_bound, -x_bound)
            p1 = _rotate_xy_cw(x_a, y, rot_deg)
            p2 = _rotate_xy_cw(x_b, y, rot_deg)
            vectors.append(
                ScanVector(
                    x1=p1[0],
                    y1=p1[1],
                    x2=p2[0],
                    y2=p2[1],
                    power_w=part_cfg.power_support_w,
                    speed_or_dwell=part_cfg.scan_speed_support_mm_s,
                    before_wait_s=part_cfg.wait_before_melt_s,
                    after_wait_s=part_cfg.wait_after_melt_s,
                    is_spot=False,
                    zone="support",
                )
            )

    return vectors
