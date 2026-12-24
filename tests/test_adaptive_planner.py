"""Milestone 2 自适应规划器单测（薄壁 Voronoi 中轴、棋盘格合并、单调分解 TSP、短线热调控与三算例 Scheme B 闭环）。"""

from __future__ import annotations

import csv
import math
import os
import sys

import numpy as np
from shapely.geometry import MultiPolygon, Polygon

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from scripts.make_sample_cli import generate_default_samples
from solidifyx.geometry.cli_loader import build_global_z_grid, index_cli_file, map_index_to_global_layers
from solidifyx.geometry.geometry_ops import SlidingSliceWindow
from solidifyx.models import PartConfig, ScanVector
from solidifyx.engine.pipeline import build_project_from_csv
from solidifyx.planner.adaptive_layer import plan_single_cli_layer
from solidifyx.planner.hatch_line import partition_into_merged_islands, plan_partitioned_line_hatch
from solidifyx.planner.optimizer import (
    apply_short_vector_and_thermal_control,
    compute_total_jump_distance_mm,
    optimize_scan_path,
)
from solidifyx.planner.thin_wall import plan_thin_wall_zone


def test_voronoi_thin_wall_medial_and_spot_backfill() -> None:
    """验证薄壁与尖角能提取出无毛刺干扰的中轴扫描线与安全定点补填。"""
    rib = Polygon([(0.0, -0.14), (4.0, -0.14), (4.0, 0.14), (0.0, 0.14)])
    wedge = Polygon([(0.0, 2.0), (5.0, 2.5), (0.0, 3.0)])
    thin_mp = MultiPolygon([rib, wedge])

    cfg = PartConfig(
        part_id=1,
        geometry_source="cli",
        thinwall_threshold_mm=0.25,
        thinwall_power_w=85.0,
        thinwall_speed_mm_s=650.0,
    )
    vecs = plan_thin_wall_zone(thin_mp, cfg, layer_num=1)
    line_vecs = [v for v in vecs if not v.is_spot]
    assert len(line_vecs) >= 2
    for v in vecs:
        row_str = v.format_protocol_line(time_decimals=6, min_spot_dwell_s=cfg.min_spot_dwell_s)
        assert len(row_str.split(" ")) == 8


def test_checkerboard_island_fragment_merging() -> None:
    """验证棋盘格划分后，小于 `Island_min_area_ratio * Island_size²` 的邻接边界碎块被自动合并。"""
    # 构造 10.6 x 10.6 mm 矩形（故意多出 0.6 mm 窄边缘诱发边界碎块）
    poly = MultiPolygon([Polygon([(0.0, 0.0), (10.6, 0.0), (10.6, 10.6), (0.0, 10.6)])])
    cfg = PartConfig(
        part_id=1,
        geometry_source="cli",
        switch_island_partition=1,
        island_size_mm=5.0,
        island_min_area_ratio=0.20,  # 阈值 5.0 mm²
    )
    islands = partition_into_merged_islands(poly, cfg, d_layer=0)
    assert len(islands) >= 2
    assert all(isl_mp.area >= 5.0 for _, _, isl_mp in islands)


def test_monotone_and_upwind_tsp_reduces_jump_distance(tmp_path) -> None:
    """验证在 3x3 多孤岛阵列件上，单调分解 + 逆风 TSP 相比朴素线扫可大幅削减空跳距离（>30%）。"""
    samples = generate_default_samples(str(tmp_path / "samples"))
    idx = index_cli_file(samples["archetype3"])
    z_grid = build_global_z_grid([idx], fallback_thickness_um=30.0)
    spans = map_index_to_global_layers(idx, z_grid)
    window = SlidingSliceWindow(cli_index=idx, layer_spans=spans)
    poly = window.get_slice(1)

    cfg_base = PartConfig(
        part_id=1,
        geometry_source="cli",
        line_offset_hatch_mm=0.35,
        line_order_hatch=1,
        switch_monotone_decomp=0,
        switch_tsp_sort=0,
        switch_upwind_sort=0,
    )
    raw_vecs = plan_partitioned_line_hatch(poly, cfg_base, layer_num=1)
    raw_jump = compute_total_jump_distance_mm(raw_vecs)

    cfg_opt = PartConfig(
        part_id=1,
        geometry_source="cli",
        line_offset_hatch_mm=0.35,
        line_order_hatch=1,
        switch_monotone_decomp=1,
        switch_tsp_sort=1,
        switch_upwind_sort=1,
        gas_flow_angle_deg=0.0,
    )
    mono_vecs = plan_partitioned_line_hatch(poly, cfg_opt, layer_num=1)
    opt_vecs = optimize_scan_path(mono_vecs, cfg_opt)
    opt_jump = compute_total_jump_distance_mm(opt_vecs)

    assert opt_jump < raw_jump * 0.70, f"空跳降幅不足: raw={raw_jump:.2f}, opt={opt_jump:.2f}"


def test_short_vector_spot_conversion_attenuation_and_wait() -> None:
    """验证短线调控三大规则：孤立短线等能量转点熔、短线功率衰减与回转热弛豫等待补偿。"""
    cfg = PartConfig(
        part_id=1,
        geometry_source="cli",
        line_offset_hatch_mm=0.20,
        short_vec_min_len_mm=0.05,
        short_vec_crit_len_mm=0.40,
        short_vec_min_power_ratio=0.50,
        min_spot_dwell_s=0.000050,
        jump_speed_estimate_mm_s=2500.0,
        thermal_relax_time_s=0.002,
        switch_short_vec_control=1,
    )
    vecs = [
        # 1) 孤立 0.02 mm 极短向量（距主扫描区 > 5 mm），应等能量转为点熔
        ScanVector(x1=10.0, y1=10.0, x2=10.02, y2=10.0, power_w=100.0, speed_or_dwell=500.0, zone="core"),
        # 2) 短扫描线 0.225 mm（位于 [0.05, 0.40] 中点），功率应衰减至 ~75 W；紧邻回转应获得 after_wait > 0
        ScanVector(x1=0.0, y1=0.0, x2=0.225, y2=0.0, power_w=100.0, speed_or_dwell=500.0, zone="core"),
        ScanVector(x1=0.225, y1=0.20, x2=0.0, y2=0.20, power_w=100.0, speed_or_dwell=500.0, zone="core"),
    ]
    out = apply_short_vector_and_thermal_control(vecs, cfg)
    assert len(out) == 3
    # 验证规则 A：等能量守恒点熔
    assert out[0].is_spot is True
    orig_energy = 100.0 * (0.02 / 500.0)
    spot_energy = out[0].power_w * out[0].speed_or_dwell
    assert abs(spot_energy - orig_energy) < 1e-6
    assert out[0].speed_or_dwell >= cfg.min_spot_dwell_s

    # 验证规则 B：中点短线降功 (~75 W)
    assert 70.0 < out[1].power_w < 80.0

    # 验证规则 C：第 2 条短线紧接第 3 条快速回转（dt ≈ 0.225/500 + 0.2/2500 = 0.00053 s < 0.002 s），必追加冷却等待
    assert out[1].after_wait_s > 0.001


def test_end_to_end_adaptive_full_all_three_archetypes(tmp_path) -> None:
    """在三大标准复杂构件算例上跑通完整 Scheme B，验证 100% 审计通过与全套可视化图生成。"""
    samples_dir = tmp_path / "samples"
    samples = generate_default_samples(str(samples_dir))

    cases = [
        ("arch1", samples["archetype1"], ""),
        ("arch2", samples["archetype2"], samples["archetype2_support"]),
        ("arch3", samples["archetype3"], ""),
    ]

    for name, cli_path, sup_path in cases:
        csv_path = tmp_path / f"{name}.csv"
        rows = [
            ["Base_plate_size_x", "# plate x", "80"],
            ["Base_plate_size_y", "# plate y", "80"],
            ["Layer_thickness", "# um", "30"],
            ["Wait_time_before_layer", "# s", "0"],
            ["Wait_time_after_layer", "# s", "5"],
            ["Time_decimal_places", "# 6", "6"],
            ["Empty_layer_policy", "# placeholder", "placeholder"],
            ["Parts_No", "# id", "1"],
            ["Geometry_source", "# cli", "cli"],
            ["Cli_file_path", "# cli", cli_path],
            ["Support_cli_file_path", "# sup", sup_path],
            ["Coordinate_mode", "# keep", "keep_magics"],
            ["Melt_strategy", "# line", "1"],
            ["Power_hatch", "# W", "120"],
            ["Scan_speed_hatch", "# mm/s", "600"],
            ["Line_offset_hatch", "# mm", "0.35"],
            ["Line_order_hatch", "# order", "1"],
            ["Switch_adaptive_zoning", "# 1", "1"],
            ["Downskin_layers", "# 1", "1"],
            ["Upskin_layers", "# 1", "1"],
            ["Overhang_angle_threshold", "# deg", "45"],
            ["Min_skin_width", "# mm", "0.15"],
            ["Thinwall_threshold", "# mm", "0.25"],
            ["Switch_monotone_decomp", "# 1", "1"],
            ["Switch_tsp_sort", "# 1", "1"],
            ["Switch_upwind_sort", "# 1", "1"],
            ["Switch_short_vec_control", "# 1", "1"],
            ["Switch_create_zone_view", "# 1", "1"],
            ["Switch_create_jump_view", "# 1", "1"],
            ["Switch_create_local spatial view", "# 1", "1"],
            ["Export_editable_vectors", "# all", "all"],
        ]
        with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
            csv.writer(f).writerows(rows)

        res = build_project_from_csv(str(csv_path), str(tmp_path / "out"))
        assert not res["aborted"]
        assert res["audit_report"].passed, f"{name} 审计失败: {res['audit_report'].errors}"

        vis_dir = os.path.join(res["laser1_dir"], "VisualOutput")
        mid_layer = 3
        for prefix in ("Zone_Partition", "Jump_Comparison", "Power_Speed_Heatmap"):
            img_path = os.path.join(vis_dir, f"{prefix}_Part_1_Layer_{mid_layer}.png")
            assert os.path.exists(img_path) and os.path.getsize(img_path) > 1000, f"缺少 {img_path}"


def _write_two_zone_cli(path, l1_box, l2_box, l3_box, with_support_id: bool = False) -> None:
    def _rect(eid: int, x0: float, y0: float, x1: float, y1: float) -> str:
        return f"$$POLYLINE/{eid},1,5,{x0},{y0},{x1},{y0},{x1},{y1},{x0},{y1},{x0},{y0}"

    lines = [
        "$$HEADERSTART", "$$ASCII", "$$UNITS/1.000000", "$$VERSION/200", "$$HEADEREND",
        "$$GEOMETRYSTART",
        "$$LAYER/0.0300", _rect(1, *l1_box),
        "$$LAYER/0.0600", _rect(1, *l2_box),
    ]
    if with_support_id:
        lines.append("$$POLYLINE/99,2,2,-2.0,0.0,2.0,0.0")
    lines.extend(["$$LAYER/0.0900", _rect(1, *l3_box), "$$GEOMETRYEND"])
    with open(path, "w", encoding="ascii") as f:
        f.write("\n".join(lines))


def test_zone_spot_strategy_override_hex_and_rect(tmp_path) -> None:
    """验证 Downskin_strategy / Upskin_strategy 在 2=矩形点熔 与 3=蜂窝点熔 间独立覆盖生效。"""
    # Case A: 主策略=1(线扫), Downskin_strategy=3(蜂窝点熔): y 相邻间距应为 spot_offset_x * sqrt(3)/2 ≈ 0.1732 mm
    cli_down = tmp_path / "down_override.cli"
    _write_two_zone_cli(cli_down, (-5.0, -5.0, 0.0, 5.0), (-5.0, -5.0, 6.0, 5.0), (-5.0, -5.0, 6.0, 5.0))
    idx_a = index_cli_file(str(cli_down))
    zg_a = build_global_z_grid([idx_a], fallback_thickness_um=30.0)
    sp_a = map_index_to_global_layers(idx_a, zg_a)
    win_a = SlidingSliceWindow(idx_a, sp_a)
    cfg_a = PartConfig(
        part_id=1, geometry_source="cli", cli_file_path=str(cli_down),
        layer_start=1, layer_end=3,
        melt_strategy=1, downskin_strategy=3, downskin_layers=1, upskin_layers=1,
        spot_offset_x_mm=0.20, spot_offset_y_mm=0.33, spot_order_x=1, spot_order_y=1,
        switch_interlayer_rotate=0, switch_adaptive_zoning=1,
        min_skin_width_mm=0.15, thinwall_threshold_mm=0.20, line_offset_hatch_mm=0.30,
    )
    res_a = plan_single_cli_layer(win_a, sp_a, cfg_a, layer_num=2, effective_thickness_um=zg_a.layer_thickness_um, local_shift_xy_mm=(0.0, 0.0))
    down_spots = [v for v in res_a.vectors if v.zone == "downskin" and v.is_spot]
    core_lines = [v for v in res_a.vectors if v.zone == "core" and not v.is_spot]
    assert len(down_spots) > 10 and len(core_lines) > 5
    ys_a = np.unique(np.round([v.y1 for v in down_spots], 4))
    dy_a = float(np.median(np.diff(ys_a)))
    assert abs(dy_a - 0.20 * math.sqrt(3.0) / 2.0) < 1e-3, f"期望蜂窝行距 ≈0.1732，实测 {dy_a}"

    # Case B: 主策略=3(蜂窝点熔), Upskin_strategy=2(矩形点熔): Upskin 行距应为 0.33 mm，Core 保持蜂窝 ≈0.1732 mm
    cli_up = tmp_path / "up_override.cli"
    _write_two_zone_cli(cli_up, (-5.0, -5.0, 6.0, 5.0), (-5.0, -5.0, 6.0, 5.0), (-5.0, -5.0, 0.0, 5.0))
    idx_b = index_cli_file(str(cli_up))
    zg_b = build_global_z_grid([idx_b], fallback_thickness_um=30.0)
    sp_b = map_index_to_global_layers(idx_b, zg_b)
    win_b = SlidingSliceWindow(idx_b, sp_b)
    cfg_b = PartConfig(
        part_id=1, geometry_source="cli", cli_file_path=str(cli_up),
        layer_start=1, layer_end=3,
        melt_strategy=3, upskin_strategy=2, downskin_layers=1, upskin_layers=1,
        spot_offset_x_mm=0.20, spot_offset_y_mm=0.33, spot_order_x=1, spot_order_y=1,
        switch_interlayer_rotate=0, switch_adaptive_zoning=1,
        min_skin_width_mm=0.15, thinwall_threshold_mm=0.20,
    )
    res_b = plan_single_cli_layer(win_b, sp_b, cfg_b, layer_num=2, effective_thickness_um=zg_b.layer_thickness_um, local_shift_xy_mm=(0.0, 0.0))
    up_spots = [v for v in res_b.vectors if v.zone == "upskin" and v.is_spot]
    core_spots = [v for v in res_b.vectors if v.zone == "core" and v.is_spot]
    assert len(up_spots) > 10 and len(core_spots) > 10
    dy_up = float(np.median(np.diff(np.unique(np.round([v.y1 for v in up_spots], 4)))))
    dy_core = float(np.median(np.diff(np.unique(np.round([v.y1 for v in core_spots], 4)))))
    assert abs(dy_up - 0.33) < 1e-3, f"期望矩形点熔行距 0.33，实测 {dy_up}"
    assert abs(dy_core - 0.20 * math.sqrt(3.0) / 2.0) < 1e-3, f"期望核心蜂窝行距 ≈0.1732，实测 {dy_core}"


def test_after_hatch_raw_and_final_vectors_do_not_share_instances(tmp_path) -> None:
    """验证 contour_order='after_hatch' 时优化前后轨迹零共享引用，vec_id/exec_order 各自严格 1..N。"""
    cli_path = tmp_path / "after_hatch.cli"
    _write_two_zone_cli(
        cli_path,
        (-5.0, -5.0, 5.0, 5.0),
        (-5.0, -5.0, 5.0, 5.0),
        (-5.0, -5.0, 5.0, 5.0),
        with_support_id=True,
    )
    idx = index_cli_file(str(cli_path))
    zg = build_global_z_grid([idx], fallback_thickness_um=30.0)
    sp = map_index_to_global_layers(idx, zg)
    win = SlidingSliceWindow(idx, sp, support_entity_ids=(99,))
    cfg = PartConfig(
        part_id=1, geometry_source="cli", cli_file_path=str(cli_path),
        layer_start=1, layer_end=3,
        support_entity_ids=[99], contour_order="after_hatch",
        switch_contour=1, switch_tsp_sort=1, switch_monotone_decomp=1,
        line_offset_hatch_mm=0.35,
    )
    res = plan_single_cli_layer(win, sp, cfg, layer_num=2, effective_thickness_um=zg.layer_thickness_um, local_shift_xy_mm=(0.0, 0.0))
    assert any(v.zone == "support" for v in res.vectors)
    assert any(v.zone == "contour" for v in res.vectors)
    assert {id(v) for v in res.vectors}.isdisjoint({id(v) for v in res.raw_unoptimized_vectors})
    assert [v.vec_id for v in res.vectors] == list(range(1, len(res.vectors) + 1))
    assert [v.exec_order for v in res.vectors] == list(range(1, len(res.vectors) + 1))
    assert [v.vec_id for v in res.raw_unoptimized_vectors] == list(range(1, len(res.raw_unoptimized_vectors) + 1))
    assert [v.exec_order for v in res.raw_unoptimized_vectors] == list(range(1, len(res.raw_unoptimized_vectors) + 1))
