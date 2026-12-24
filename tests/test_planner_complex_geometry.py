"""复杂截面自适应规划六大核心改进专项验收测试集。"""

from __future__ import annotations

import math
import time
from pathlib import Path

from shapely.geometry import LineString, MultiPolygon, Polygon, box
from shapely.ops import unary_union

from solidifyx.config.csv_presets import apply_preset_to_part
from solidifyx.config.csv_serializer import serialize_project_csv
from solidifyx.geometry.geometry_ops import SlidingSliceWindow, classify_layer_zones
from solidifyx.models import GlobalConfig, PartConfig, ScanVector
from solidifyx.engine.pipeline import compile_project_from_csv
from solidifyx.planner.contour import extract_contours_and_infill_domain
from solidifyx.planner.hatch_line import plan_polygon_line_hatch
from solidifyx.planner.hatch_spiral import plan_polygon_spiral_hatch
from solidifyx.planner.optimizer import compute_total_jump_distance_mm, optimize_scan_path
from solidifyx.planner.thermal_control import apply_short_vector_and_thermal_control
from solidifyx.planner.thin_wall import plan_thin_wall_zone


class _MemWindow:
    """内存多边形层切片窗口测试桩（兼容 SlidingSliceWindow 接口）。"""

    def __init__(self, slices: dict[int, MultiPolygon]) -> None:
        self._slices = slices
        self.layer_spans = {k: True for k in slices}

    def advance_to(self, *args) -> None:
        return None

    def get_slice(self, layer_num: int) -> MultiPolygon:
        return self._slices.get(layer_num, MultiPolygon())

    def get_support_slice(self, layer_num: int) -> MultiPolygon:
        return MultiPolygon()

    def get_open_support_buffer(self, layer_num: int) -> MultiPolygon:
        return MultiPolygon()


def test_medium_thinwall_multipass_coverage_and_no_internal_rib_contour_cut() -> None:
    """1) 中等偏薄壁厚多圈自适应覆盖率 >90%，且厚-薄交界处轮廓绝不横切内部肋根。"""
    cfg_tw = apply_preset_to_part(PartConfig(part_id=1, geometry_source="cli"), "thinwall_lattice")
    cfg_tw.pure_scan_mode = "full_line"
    wall = MultiPolygon([Polygon([(0.0, -0.25), (5.0, -0.25), (5.0, 0.25), (0.0, 0.25)])])
    vecs = plan_thin_wall_zone(wall, cfg_tw, layer_num=1)
    assert vecs and all(not v.is_spot for v in vecs)
    covered = unary_union([LineString([(v.x1, v.y1), (v.x2, v.y2)]).buffer(0.05) for v in vecs])
    cov_ratio = wall.intersection(covered).area / wall.area
    assert cov_ratio > 0.90, f"中等薄壁覆盖率不足: {cov_ratio:.3f}"

    # 厚块 (0..10 x 0..10) + 0.40mm 窄肋 (10..15 x 4.8..5.2)
    block_rib = MultiPolygon([
        Polygon([(0.0, 0.0), (10.0, 0.0), (10.0, 4.8), (15.0, 4.8), (15.0, 5.2), (10.0, 5.2), (10.0, 10.0), (0.0, 10.0)])
    ])
    cfg_b = apply_preset_to_part(PartConfig(part_id=1, geometry_source="cli"), "adaptive_line")
    c_vecs, zones = classify_layer_zones(_MemWindow({1: block_rib}), cfg_b, 1, [30.0])
    assert not zones.thinwall.is_empty
    internal_cuts = [
        v for v in c_vecs
        if abs(v.x1 - 9.96) < 0.08 and abs(v.x2 - 9.96) < 0.08
        and min(v.y1, v.y2) < 4.95 and max(v.y1, v.y2) > 5.05
    ]
    assert not internal_cuts, f"厚-薄内部肋根出现伪轮廓横切: {internal_cuts}"


def test_continuous_inclined_overhang_30_25_20_deg_downskin_and_contour_cap() -> None:
    """2) 默认 Downskin_layers=1 下稳定检出 30°/25°/20° 连续斜悬垂，75°陡壁零误判且悬垂轮廓降载。"""
    for angle_deg in (30.0, 25.0, 20.0):
        dx = 0.030 / math.tan(math.radians(angle_deg))
        slices = {}
        for k in range(1, 21):
            # 左侧为 75° 自支撑陡壁，右侧为 angle_deg 连续斜悬垂
            x_left = -5.0 - (k - 1) * 0.008
            x_right = 5.0 + (k - 1) * dx
            slices[k] = MultiPolygon([box(x_left, 0.0, x_right, 5.0)])
        cfg = apply_preset_to_part(PartConfig(part_id=1, geometry_source="cli", layer_start=1, layer_end=20), "adaptive_line")
        cfg.downskin_layers = 1
        cfg.power_contour_w = 120.0
        cfg.scan_speed_contour_mm_s = 500.0
        cfg.downskin_power_w = 70.0
        cfg.downskin_speed_mm_s = 700.0
        c_vecs, zones = classify_layer_zones(_MemWindow(slices), cfg, layer_num=16, effective_thickness_um=[30.0] * 20)
        assert zones.downskin.area > 0.5, f"{angle_deg}° 连续悬垂 Down-skin 面积过小: {zones.downskin.area}"
        assert zones.downskin.bounds[0] > 0.0, f"{angle_deg}° 误将左侧 75° 陡壁判为 Down-skin"
        right_contours = [v for v in c_vecs if 0.5 * (v.x1 + v.x2) > 5.0]
        left_contours = [v for v in c_vecs if 0.5 * (v.x1 + v.x2) < -4.5]
        assert right_contours and all(v.power_w < 90.0 for v in right_contours)
        assert left_contours and all(abs(v.power_w - 120.0) < 1e-6 for v in left_contours)


def test_porous_lattice_quadratic_tsp_speed_and_jump_reduction() -> None:
    """3) 7×7 与 10×10 多孔板单层单调分解 + TSP 耗时 < 0.5s 且空跳显著下降。"""
    for grid_n in (7, 10):
        plate = box(-15.0, -15.0, 15.0, 15.0)
        step = 26.0 / grid_n
        holes = [
            box(-13.0 + c * step + 0.2, -13.0 + r * step + 0.2, -13.0 + (c + 1) * step - 0.5, -13.0 + (r + 1) * step - 0.5)
            for r in range(grid_n) for c in range(grid_n)
        ]
        porous = MultiPolygon([plate.difference(unary_union(holes))])
        cfg = apply_preset_to_part(PartConfig(part_id=1, geometry_source="cli"), "adaptive_line")
        cfg.island_size_mm = 30.0
        h_vecs = plan_polygon_line_hatch(porous, cfg, layer_num=1)
        raw_jump = compute_total_jump_distance_mm(h_vecs)
        t0 = time.perf_counter()
        opt_vecs = optimize_scan_path(h_vecs, cfg)
        elapsed = time.perf_counter() - t0
        opt_jump = compute_total_jump_distance_mm(opt_vecs)
        assert elapsed < 0.5, f"{grid_n}x{grid_n} 多孔 TSP 耗时过高: {elapsed:.3f}s"
        assert opt_jump < raw_jump


def test_dumbbell_spiral_pocket_tree_dfs_eliminates_ping_pong_jumps(tmp_path: Path) -> None:
    """4) 哑铃形缩颈截面回形线采用口袋树 DFS，跨颈乒乓跳 <= 2 且过审计。"""
    dumbbell_pts = [
        (-6.0, -2.0), (-1.0, -2.0), (-1.0, -0.5), (1.0, -0.5), (1.0, -2.0), (6.0, -2.0),
        (6.0, 2.0), (1.0, 2.0), (1.0, 0.5), (-1.0, 0.5), (-1.0, 2.0), (-6.0, 2.0), (-6.0, -2.0),
    ]
    dumbbell = MultiPolygon([Polygon(dumbbell_pts)])
    for strat in (4, 5):
        cfg = apply_preset_to_part(PartConfig(part_id=1, geometry_source="cli"), "spiral_inward")
        cfg.melt_strategy = strat
        cfg.line_offset_hatch_mm = 0.25
        cfg.switch_contour = 0
        sp_vecs = plan_polygon_spiral_hatch(dumbbell, cfg, layer_num=1, outward=(strat == 5))
        assert sp_vecs and all(v.round_id == 1 for v in sp_vecs)
        cross_jumps = sum(
            1
            for a, b in zip(sp_vecs, sp_vecs[1:])
            if math.hypot(b.x1 - a.x2, b.y1 - a.y2) > 0.5
            and ((a.x2 < -1.0 and b.x1 > 1.0) or (a.x2 > 1.0 and b.x1 < -1.0))
        )
        assert cross_jumps <= 1, f"strat={strat} 仍存在跨口袋乒乓空跳: {cross_jumps}"

    cli_p = tmp_path / "dumbbell.cli"
    coords = ",".join(f"{x:.4f},{y:.4f}" for x, y in dumbbell_pts)
    cli_p.write_text(
        "$$HEADERSTART\n$$ASCII\n$$UNITS/1.000000\n$$VERSION/200\n$$HEADEREND\n$$GEOMETRYSTART\n"
        f"$$LAYER/0.030000\n$$POLYLINE/1,1,{len(dumbbell_pts)},{coords}\n$$GEOMETRYEND\n",
        encoding="ascii",
    )
    p = apply_preset_to_part(PartConfig(part_id=1, geometry_source="cli", cli_file_path=str(cli_p)), "spiral_inward")
    csv_p = serialize_project_csv(GlobalConfig(60.0, 60.0), [p], str(tmp_path / "db.csv"))
    res = compile_project_from_csv(csv_p, str(tmp_path / "out"), project_name="Dumbbell")
    assert res["audit_report"].passed and res["audit_report"].spot_vectors == 0


def test_elongated_slanted_fin_local_obb_alignment_and_2d_monotone_slit_split() -> None:
    """5) 32°窄长筋板局部 OBB 主轴顺壁扫描、多轮斜肋保连续，且横向微缝不被跨腔合并。"""
    # 5a) 32° 斜置 0.70mm x 8.0mm 窄长筋板
    ang = math.radians(32.0)
    ca, sa = math.cos(ang), math.sin(ang)
    fin = Polygon([
        (x * ca - y * sa, x * sa + y * ca)
        for x, y in [(-4.0, -0.35), (4.0, -0.35), (4.0, 0.35), (-4.0, 0.35)]
    ])
    cfg_obb = apply_preset_to_part(PartConfig(part_id=1, geometry_source="cli"), "adaptive_line")
    cfg_obb.line_offset_hatch_mm = 0.12
    fin_vecs = plan_polygon_line_hatch(MultiPolygon([fin]), cfg_obb, layer_num=1)
    lengths = sorted(v.length_mm for v in fin_vecs)
    assert lengths[len(lengths) // 2] > 3.0, f"未沿长轴铺设长扫描线: median={lengths[len(lengths)//2]:.2f}"

    # 5b) Line_order_hatch=8 扫 45° 斜肋不退化为单线碎块
    ang45 = math.radians(45.0)
    c45, s45 = math.cos(ang45), math.sin(ang45)
    rib45 = Polygon([
        (x * c45 - y * s45, x * s45 + y * c45)
        for x, y in [(-5.0, -0.8), (5.0, -0.8), (5.0, 0.8), (-5.0, 0.8)]
    ])
    cfg_inter = apply_preset_to_part(PartConfig(part_id=1, geometry_source="cli"), "interlaced_line")
    cfg_inter.switch_adaptive_zoning = 0  # 强制关闭 OBB，专门验证 45° 斜穿网格下的细步长单调连贯性
    cfg_inter.line_offset_hatch_mm = 0.12
    cfg_inter.line_order_hatch = 8
    inter_vecs = plan_polygon_line_hatch(MultiPolygon([rib45]), cfg_inter, layer_num=1)
    assert len({v.island_id for v in inter_vecs}) <= 2

    # 5c) 10x10mm 方板中间被 0.06mm 横向窄缝完全切开（远窄于 0.35mm 线距），必须拆成上下两个独立块
    top_half = box(-5.0, 0.03, 5.0, 5.0)
    bot_half = box(-5.0, -5.0, 5.0, -0.03)
    slit_mp = MultiPolygon([top_half, bot_half])
    cfg_slit = apply_preset_to_part(PartConfig(part_id=1, geometry_source="cli"), "adaptive_line")
    cfg_slit.switch_adaptive_zoning = 0
    cfg_slit.line_offset_hatch_mm = 0.35
    slit_vecs = plan_polygon_line_hatch(slit_mp, cfg_slit, layer_num=1)
    assert len({v.island_id for v in slit_vecs}) >= 2


def test_multi_island_contour_ordering_global_upwind_rounds_and_2d_thermal_relax() -> None:
    """6) 多岛轮廓逆风TSP降空跳、多轮跨区统一逆风与二维非紧邻热弛豫补偿生效。"""
    # 6a) 3x3 多岛轮廓逆风+TSP 应优于未排序轮廓
    islands = MultiPolygon([
        box(cx - 1.2, cy - 1.2, cx + 1.2, cy + 1.2)
        for cy in (-10.0, 0.0, 10.0)
        for cx in (-10.0, 0.0, 10.0)
    ])
    cfg_raw = PartConfig(part_id=1, geometry_source="cli", switch_upwind_sort=0, switch_tsp_sort=0)
    cfg_opt = PartConfig(part_id=1, geometry_source="cli", switch_upwind_sort=1, switch_tsp_sort=1, gas_flow_angle_deg=0.0)
    raw_c, _ = extract_contours_and_infill_domain(islands, cfg_raw, layer_num=1)
    opt_c, _ = extract_contours_and_infill_domain(islands, cfg_opt, layer_num=1)
    assert compute_total_jump_distance_mm(opt_c) < compute_total_jump_distance_mm(raw_c)

    # 6b) 多轮隔行下跨 zone 统一全局轮次逆风推进且轮末 wait_after_round_s 不丢失
    cfg_r = apply_preset_to_part(PartConfig(part_id=1, geometry_source="cli"), "adaptive_line")
    cfg_r.line_order_hatch = 2
    cfg_r.wait_after_round_s = 0.04
    cfg_r.gas_flow_angle_deg = 0.0
    mixed_vecs = [
        ScanVector(10.0, 0.0, 10.0, 2.0, 80.0, 600.0, zone="downskin", island_id=1, round_id=1),
        ScanVector(-10.0, 0.0, -10.0, 2.0, 80.0, 600.0, after_wait_s=0.04, zone="downskin", island_id=2, round_id=1),
        ScanVector(10.0, 0.1, 10.0, 2.1, 80.0, 600.0, zone="downskin", island_id=1, round_id=2),
        ScanVector(-10.0, 0.1, -10.0, 2.1, 80.0, 600.0, after_wait_s=0.04, zone="downskin", island_id=2, round_id=2),
        ScanVector(9.0, 0.0, 9.0, 2.0, 120.0, 600.0, zone="core", island_id=1, round_id=1),
        ScanVector(-9.0, 0.0, -9.0, 2.0, 120.0, 600.0, after_wait_s=0.04, zone="core", island_id=2, round_id=1),
        ScanVector(9.0, 0.1, 9.0, 2.1, 120.0, 600.0, zone="core", island_id=1, round_id=2),
        ScanVector(-9.0, 0.1, -9.0, 2.1, 120.0, 600.0, after_wait_s=0.04, zone="core", island_id=2, round_id=2),
    ]
    opt_r = optimize_scan_path(mixed_vecs, cfg_r)
    r1_xs = [0.5 * (v.x1 + v.x2) for v in opt_r if v.round_id == 1]
    assert r1_xs == [10.0, 9.0, -10.0, -9.0] or r1_xs[0] > r1_xs[-1]
    assert sum(1 for v in opt_r if v.after_wait_s >= 0.04 - 1e-9) == 4

    # 6c) 同向平行短向量 & 非紧邻二维空间重访触发热弛豫补偿
    cfg_t = PartConfig(
        part_id=1, geometry_source="cli", line_offset_hatch_mm=0.2,
        short_vec_min_len_mm=0.05, short_vec_crit_len_mm=0.5,
        jump_speed_estimate_mm_s=2500.0, thermal_relax_time_s=0.002,
        switch_short_vec_control=1,
    )
    co_dir = [
        ScanVector(0.0, 0.0, 0.25, 0.0, 100.0, 500.0, zone="core"),
        ScanVector(0.0, 0.20, 0.25, 0.20, 100.0, 500.0, zone="core"),
    ]
    out_co = apply_short_vector_and_thermal_control(co_dir, cfg_t)
    assert out_co[0].after_wait_s > 0.001

    revisit = [
        ScanVector(0.0, 0.0, 0.20, 0.0, 100.0, 500.0, zone="core"),
        ScanVector(0.6, 0.0, 0.80, 0.0, 100.0, 500.0, zone="core"),
        ScanVector(0.0, 0.15, 0.20, 0.15, 100.0, 500.0, zone="core"),
    ]
    out_rev = apply_short_vector_and_thermal_control(revisit, cfg_t)
    assert out_rev[1].after_wait_s > 0.0004
