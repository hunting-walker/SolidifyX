"""Y-单调连通分解、批量旋转扫描线裁切与细长子域主轴自适应单元测试。"""

from __future__ import annotations

import math

from shapely.affinity import rotate as shapely_rotate
from shapely.geometry import GeometryCollection, LineString, MultiLineString, MultiPolygon, Point, Polygon, box
from shapely.ops import unary_union

from solidifyx.models import PartConfig
from solidifyx.planner.monotone_decomp import (
    _decompose_rows_to_monotone_patches,
    _obb_major_axis_deg,
    decompose_connected_monotone_patches,
    extract_line_pieces,
    orient_elongated_subdomains,
    slice_rotated_polygon_rows,
)


def test_extract_line_pieces_filters_tiny_and_sorts() -> None:
    """验证空几何过滤、微米级退化线段剔除以及按左端点升序排序。"""
    assert extract_line_pieces(None) == []
    assert extract_line_pieces(GeometryCollection()) == []
    assert extract_line_pieces(Point(1.0, 2.0)) == []

    # 包含极短退化段 (5e-8 mm <= 1e-7) 与两条乱序有效段
    geom = MultiLineString([
        [(5.0, 0.0), (8.0, 0.0)],
        [(0.0, 0.0), (5e-8, 0.0)],
        [(2.5, 0.0), (1.0, 0.0)],
    ])
    pieces = extract_line_pieces(geom)
    assert pieces == [(1.0, 2.5), (5.0, 8.0)]


def test_slice_rotated_polygon_rows_bounds_and_invalid_step() -> None:
    """验证非法步长/越界偏置返回空列表，正常矩形按行返回精确区间。"""
    mp = MultiPolygon([box(-2.0, -1.0, 2.0, 1.0)])
    assert slice_rotated_polygon_rows(mp, -1.0, 1.0, -3.0, 3.0, step_mm=0.0) == []
    assert slice_rotated_polygon_rows(mp, -1.0, 1.0, -3.0, 3.0, step_mm=0.5, y_offset_mm=5.0) == []

    rows = slice_rotated_polygon_rows(mp, -1.0, 1.0, -3.0, 3.0, step_mm=0.5, y_offset_mm=0.25)
    assert len(rows) == 4
    for idx, (row_idx, y_curr, segs) in enumerate(rows):
        assert row_idx == idx
        assert math.isclose(y_curr, -0.75 + idx * 0.5, abs_tol=1e-9)
        assert len(segs) == 1
        assert math.isclose(segs[0][0], -2.0, abs_tol=1e-6)
        assert math.isclose(segs[0][1], 2.0, abs_tol=1e-6)


def test_decompose_connected_monotone_patches_u_notch_and_hole() -> None:
    """验证凸矩形保持 1 块、U 形凹槽拆为 3 块、带孔截面绕孔分块不跨空腔。"""
    # 1. 凸矩形 -> 1 个单调块
    rect = MultiPolygon([box(0.0, 0.0, 4.0, 2.0)])
    rect_rows = slice_rotated_polygon_rows(rect, 0.0, 2.0, -0.5, 4.5, step_mm=0.5, y_offset_mm=0.25)
    assert len(decompose_connected_monotone_patches(rect_rows, step_mm=0.5, rot_poly=rect)) == 1

    # 2. U 形凹槽 -> 底部 1 块 + 左右两臂各 1 块 = 3 块
    u_poly = Polygon([(0, 0), (6, 0), (6, 4), (4, 4), (4, 2), (2, 2), (2, 4), (0, 4)])
    u_mp = MultiPolygon([u_poly])
    u_rows = slice_rotated_polygon_rows(u_mp, 0.0, 4.0, -0.5, 6.5, step_mm=0.5, y_offset_mm=0.25)
    u_patches = decompose_connected_monotone_patches(u_rows, step_mm=0.5, rot_poly=u_mp)
    assert len(u_patches) == 3

    # 兼容包装函数保持等价块数
    compat_rows = [(y, segs) for _, y, segs in u_rows]
    compat_patches = _decompose_rows_to_monotone_patches(compat_rows, jump_mm=0.5, offset_mm=0.5)
    assert len(compat_patches) == 3

    # 3. 带中心方孔的正方形 -> 上下左右共 4 块
    holed = MultiPolygon([box(0, 0, 6, 6).difference(box(2, 2, 4, 4))])
    h_rows = slice_rotated_polygon_rows(holed, 0.0, 6.0, -0.5, 6.5, step_mm=0.5, y_offset_mm=0.25)
    h_patches = decompose_connected_monotone_patches(h_rows, step_mm=0.5, rot_poly=holed)
    assert len(h_patches) == 4


def test_decompose_rejects_cross_cavity_narrow_slit_with_2d_check() -> None:
    """验证存在横向窄缝的两个独立条带在开启 2D 连通性校验后不会被错误合并。"""
    # 两块上下分离仅 0.01 mm 的矩形，小于 1D X 投影容差但物理上不连通
    bottom = box(0.0, 0.0, 4.0, 1.0)
    top = box(0.0, 1.01, 4.0, 2.01)
    mp = MultiPolygon([bottom, top])
    rows = [
        (0, 0.8, [(0.0, 4.0)]),
        (1, 1.2, [(0.0, 4.0)]),
    ]
    # 无 rot_poly 时 1D 重叠会误合并为 1 块
    assert len(decompose_connected_monotone_patches(rows, step_mm=0.4, rot_poly=None)) == 1
    # 传入 rot_poly 后 2D 连通性检查拦截跨缝合并，拆成 2 块
    assert len(decompose_connected_monotone_patches(rows, step_mm=0.4, rot_poly=mp)) == 2


def test_orient_elongated_subdomains_rib_curve_and_switches() -> None:
    """验证开关关闭直通、45° 细长直肋 OBB 主轴对齐、曲壁分格切向与普通方块保持默认角。"""
    rib_45 = shapely_rotate(box(-4.0, -0.25, 4.0, 0.25), 45.0, origin=(0.0, 0.0))
    square = box(10.0, 10.0, 16.0, 16.0)
    mp = MultiPolygon([rib_45, square])

    cfg_off = PartConfig(part_id=1, switch_adaptive_zoning=0, switch_monotone_decomp=1)
    assert orient_elongated_subdomains(mp, cfg_off, default_angle_deg=17.0) == [(mp, 17.0)]

    cfg_on = PartConfig(
        part_id=1,
        switch_adaptive_zoning=1,
        switch_monotone_decomp=1,
        short_vec_crit_len_mm=0.4,
        thinwall_threshold_mm=0.35,
    )
    domains = orient_elongated_subdomains(mp, cfg_on, default_angle_deg=17.0)
    assert len(domains) == 2
    std_mp, std_ang = domains[0]
    rib_mp, rib_ang = domains[1]
    assert math.isclose(std_ang, 17.0, abs_tol=1e-6)
    assert math.isclose(std_mp.area, square.area, rel_tol=1e-6)
    assert math.isclose(rib_mp.area, rib_45.area, rel_tol=1e-6)
    # 45° 或 -135° 同向对齐
    ang_mod = abs(((rib_ang - 45.0) + 90.0) % 180.0 - 90.0)
    assert ang_mod < 1.0

    # 验证窄长 L 形曲壁触发局部网格切向细分并保持总面积守恒
    l_outer = Polygon([(0, 0), (14, 0), (14, 0.3), (0.3, 0.3), (0.3, 14), (0, 14)])
    l_mp = MultiPolygon([l_outer])
    l_domains = orient_elongated_subdomains(l_mp, cfg_on, default_angle_deg=0.0)
    assert len(l_domains) >= 2
    total_area = sum(d.area for d, _ in l_domains)
    assert math.isclose(total_area, l_outer.area, rel_tol=1e-5)

    # 边界兜底：空多边形与极端零面积输入
    assert _obb_major_axis_deg(Polygon()) == (0.0, 0.0, 0.0)
    assert orient_elongated_subdomains(MultiPolygon(), cfg_on, default_angle_deg=33.0) == [(MultiPolygon(), 33.0)]
