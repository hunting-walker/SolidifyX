"""SolidifyX v2.0 10 项高/中危缺陷 TDD 最小复现回归测试集。"""

from __future__ import annotations

import csv
import json
import math
import os
import tkinter as tk
from pathlib import Path

import pytest
from PIL import Image
from shapely.geometry import MultiPolygon, Polygon, box

from solidifyx.cli_loader import index_cli_file, reconstruct_multipolygon
from solidifyx.csv_parser import parse_csv_config
from solidifyx.csv_serializer import (
    PROCESS_PRESETS,
    apply_preset_to_part,
    serialize_project_csv,
    validate_part_config,
)
from solidifyx.editor_gui import VectorEditorPanel
from solidifyx.gui import SolidifyXWorkbenchApp
from solidifyx.layout import compute_part_placement, detect_layout_conflicts
from solidifyx.metrics import _clone_csv_with_scheme, evaluate_compiled_project
from solidifyx.models import GlobalConfig, PartConfig, ScanVector
from solidifyx.override_rules import (
    OverrideRuleSet,
    RoiOverrideRule,
    apply_ruleset_to_project,
)
from solidifyx.pipeline import build_project_from_csv
from solidifyx.planner.hatch_spiral import (
    _polyline_to_safe_vectors,
    plan_polygon_spiral_hatch,
)
from solidifyx.planner.optimizer import (
    apply_short_vector_and_thermal_control,
    optimize_scan_path,
)
from solidifyx.visualizer_ext import render_scan_animation


def _write_ascii_cli_layers(path: Path, layers: dict[float, list[list[tuple[float, float]]]]) -> str:
    """写出最小 ASCII CLI 2.0 测试文件。"""
    lines = [
        "$$HEADERSTART",
        "$$ASCII",
        "$$UNITS/1.000000",
        "$$VERSION/200",
        f"$$LAYERS/{len(layers)}",
        "$$HEADEREND",
        "$$GEOMETRYSTART",
    ]
    for z_mm in sorted(layers.keys()):
        lines.append(f"$$LAYER/{z_mm:.6f}")
        for eid, pts in enumerate(layers[z_mm], start=1):
            closed_pts = list(pts)
            if closed_pts[0] != closed_pts[-1]:
                closed_pts.append(closed_pts[0])
            coords = ",".join(f"{x:.6f},{y:.6f}" for x, y in closed_pts)
            lines.append(f"$$POLYLINE/{eid},1,{len(closed_pts)},{coords}")
    lines.append("$$GEOMETRYEND")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="ascii")
    return str(path)


def test_bug1_entity_support_overlap_and_per_layer_support_collision(tmp_path: Path) -> None:
    """Bug #1: 实体与支撑重叠不得抛 TopologyException，且逐层检测须包含独立支撑文件。"""
    # Part 1: 实体仅在层 2 (z=0.06)，支撑在层 1 (z=0.03) 且在 XY 投影上与实体部分重叠
    p1_ent = _write_ascii_cli_layers(
        tmp_path / "p1_ent.cli",
        {0.06: [[(0.0, 0.0), (4.0, 0.0), (4.0, 4.0), (0.0, 4.0)]]},
    )
    p1_sup = _write_ascii_cli_layers(
        tmp_path / "p1_sup.cli",
        {0.03: [[(2.0, 0.0), (6.0, 0.0), (6.0, 4.0), (2.0, 4.0)]]},
    )
    # Part 2: 实体也在层 2 但偏移到 y=[10, 14]，支撑也在层 1 且在 x=[3, 7], y=[0, 4] 与 Part 1 支撑碰撞
    p2_ent = _write_ascii_cli_layers(
        tmp_path / "p2_ent.cli",
        {0.06: [[(0.0, 10.0), (4.0, 10.0), (4.0, 14.0), (0.0, 14.0)]]},
    )
    p2_sup = _write_ascii_cli_layers(
        tmp_path / "p2_sup.cli",
        {0.03: [[(3.0, 0.0), (7.0, 0.0), (7.0, 4.0), (3.0, 4.0)]]},
    )

    p1 = PartConfig(
        part_id=1,
        geometry_source="cli",
        cli_file_path=p1_ent,
        support_cli_file_path=p1_sup,
        coordinate_mode="keep_magics",
        line_offset_hatch_mm=0.5,
    )
    p2 = PartConfig(
        part_id=2,
        geometry_source="cli",
        cli_file_path=p2_ent,
        support_cli_file_path=p2_sup,
        coordinate_mode="keep_magics",
        line_offset_hatch_mm=0.5,
    )
    gcfg = GlobalConfig(base_plate_x_mm=100.0, base_plate_y_mm=100.0, layer_thickness_um=[30.0])
    csv_path = serialize_project_csv(gcfg, [p1, p2], str(tmp_path / "overlap_sup.csv"))

    # 不应抛 TopologyException，且层 1 支撑碰撞必须判为严重碰撞而非 xy_only
    res = build_project_from_csv(csv_path, str(tmp_path / "out"), allow_collision=False)
    assert res["aborted"] is True
    assert res["conflict_report"].has_severe_collision is True

    # 空 global_footprint 边界保护
    empty_pl = compute_part_placement(
        PartConfig(part_id=1, geometry_source="rect", sample_size_x_mm=2.0, sample_size_y_mm=2.0),
        None,
        None,
        1,
        1,
    )
    empty_pl.global_footprint = MultiPolygon()
    rep = detect_layout_conflicts([empty_pl], gcfg)
    assert not rep.has_severe_collision


def test_bug2_post_rounding_zero_rejected_and_global_waits_validated(tmp_path: Path) -> None:
    """Bug #2: 舍入后为 0.000 的速度/驻留必须拦截，且全局等待时间与时间分辨率必须校验。"""
    # 极小线速在 SPEED_DECIMALS=3 下舍入成 0.000
    tiny_line = ScanVector(0.0, 0.0, 1.0, 0.0, power_w=100.0, speed_or_dwell=0.0004, is_spot=False)
    with pytest.raises(ValueError):
        tiny_line.format_protocol_line(time_decimals=6, min_spot_dwell_s=0.000050)

    # time_decimals=3 下 0.0002s 舍入成 0.000
    tiny_spot = ScanVector(0.0, 0.0, 0.0, 0.0, power_w=100.0, speed_or_dwell=0.0002, is_spot=True)
    with pytest.raises(ValueError):
        tiny_spot.format_protocol_line(time_decimals=3, min_spot_dwell_s=0.000050)

    # 负的全局 Wait_time_before_layer / Wait_time_after_layer 必须在 parse_csv_config 抛 ValueError
    neg_wait_csv = tmp_path / "neg_wait.csv"
    with open(neg_wait_csv, "w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerows([
            ["Base_plate_size_x", "# bp", "50"],
            ["Base_plate_size_y", "# bp", "50"],
            ["Wait_time_before_layer", "# wait", "-0.1"],
            ["Parts_No", "# id", "1"],
        ])
    with pytest.raises(ValueError):
        parse_csv_config(str(neg_wait_csv))

    # time_decimals=3 且启用点熔/短线转点熔时，min_spot_dwell_s=0.000050 < 10^-3 必须报错
    low_res_spot_csv = tmp_path / "low_res_spot.csv"
    with open(low_res_spot_csv, "w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerows([
            ["Base_plate_size_x", "# bp", "50"],
            ["Base_plate_size_y", "# bp", "50"],
            ["Time_decimal_places", "# dec", "3"],
            ["Parts_No", "# id", "1"],
            ["Geometry_source", "# src", "rect"],
            ["Melt_strategy", "# spot", "2"],
            ["Min_spot_dwell", "# dwell", "0.000050"],
        ])
    with pytest.raises(ValueError):
        parse_csv_config(str(low_res_spot_csv))

    # 纯线扫 (full_line) 在 time_decimals=3 下保留默认 min_spot_dwell_s=0.000050 应合法通过
    full_line_part = PartConfig(
        part_id=1,
        geometry_source="rect",
        melt_strategy=1,
        pure_scan_mode="full_line",
        min_spot_dwell_s=0.000050,
    )
    out_csv = serialize_project_csv(
        GlobalConfig(time_decimal_places=3),
        [full_line_part],
        str(tmp_path / "full_line_td3.csv"),
    )
    _, parsed_parts = parse_csv_config(out_csv)
    assert len(parsed_parts) == 1


def test_bug3_empty_layer_gif_export(tmp_path: Path) -> None:
    """Bug #3: 空层导出 .gif 动画不得因 Figure.savefig() 崩溃，且生成有效 GIF。"""
    gif_path = tmp_path / "empty_layer.gif"
    out = render_scan_animation([], part_id=1, layer_num=1, out_path=str(gif_path))
    assert os.path.exists(out)
    with Image.open(out) as im:
        assert im.format == "GIF"


def test_bug4_optimizer_locks_multi_round_spot_and_multi_island_spiral() -> None:
    """Bug #4: 多轮点熔必须锁死轮次且不翻转轮末等待；多岛回形线不得跨岛分桶拆散。"""
    spot_cfg = PartConfig(
        part_id=1,
        melt_strategy=2,
        switch_tsp_sort=1,
        switch_upwind_sort=1,
        wait_after_round_s=0.05,
    )
    # 构造 2 轮 × 2 岛点熔，第 1 轮与第 2 轮末点都带有 0.05s 等待
    spot_vecs = [
        ScanVector(0.0, 0.0, 0.0, 0.0, 100.0, 0.002, is_spot=True, zone="core", island_id=1, round_id=1),
        ScanVector(1.0, 0.0, 1.0, 0.0, 100.0, 0.002, is_spot=True, zone="core", island_id=1, round_id=1),
        ScanVector(10.0, 0.0, 10.0, 0.0, 100.0, 0.002, is_spot=True, zone="core", island_id=2, round_id=1),
        ScanVector(11.0, 0.0, 11.0, 0.0, 100.0, 0.002, after_wait_s=0.05, is_spot=True, zone="core", island_id=2, round_id=1),
        ScanVector(0.5, 0.5, 0.5, 0.5, 100.0, 0.002, is_spot=True, zone="core", island_id=1, round_id=2),
        ScanVector(1.5, 0.5, 1.5, 0.5, 100.0, 0.002, is_spot=True, zone="core", island_id=1, round_id=2),
        ScanVector(10.5, 0.5, 10.5, 0.5, 100.0, 0.002, is_spot=True, zone="core", island_id=2, round_id=2),
        ScanVector(11.5, 0.5, 11.5, 0.5, 100.0, 0.002, after_wait_s=0.05, is_spot=True, zone="core", island_id=2, round_id=2),
    ]
    opt_spots = optimize_scan_path(spot_vecs, spot_cfg)
    rounds_seq = [v.round_id for v in opt_spots]
    assert rounds_seq == [1, 1, 1, 1, 2, 2, 2, 2], f"点熔轮次顺序被破坏: {rounds_seq}"
    r1_vecs = [v for v in opt_spots if v.round_id == 1]
    r2_vecs = [v for v in opt_spots if v.round_id == 2]
    assert r1_vecs[-1].after_wait_s >= 0.05 - 1e-9 and all(v.after_wait_s == 0.0 for v in r1_vecs[:-1])
    assert r2_vecs[-1].after_wait_s >= 0.05 - 1e-9 and all(v.after_wait_s == 0.0 for v in r2_vecs[:-1])

    # 多岛回形线：2 个分离正方形岛屿，生成多圈螺旋并经优化器排序
    spiral_cfg = PartConfig(
        part_id=1,
        geometry_source="cli",
        melt_strategy=4,
        line_offset_hatch_mm=0.4,
        switch_contour=0,
        switch_tsp_sort=1,
        switch_upwind_sort=1,
        switch_island_partition=0,
    )
    two_islands = MultiPolygon([box(-6.0, -2.0, -2.0, 2.0), box(2.0, -2.0, 6.0, 2.0)])
    sp_vecs = plan_polygon_spiral_hatch(two_islands, spiral_cfg, layer_num=1, zone="core")
    opt_spiral = optimize_scan_path(sp_vecs, spiral_cfg)
    transitions = sum(1 for a, b in zip(opt_spiral, opt_spiral[1:]) if a.island_id != b.island_id)
    assert transitions <= 1, f"多岛回形线发生跨岛交错空跳，切换次数={transitions}"


def test_bug5_thermal_relax_counts_existing_waits() -> None:
    """Bug #5: 规则 C 热弛豫补偿应计入已有的 curr_v.after_wait_s + next_v.before_wait_s。"""
    cfg = PartConfig(
        part_id=1,
        geometry_source="cli",
        line_offset_hatch_mm=0.2,
        short_vec_min_len_mm=0.05,
        short_vec_crit_len_mm=0.4,
        jump_speed_estimate_mm_s=2500.0,
        thermal_relax_time_s=0.002,
        switch_short_vec_control=1,
    )
    # 情况 1: 已有 after_wait_s=0.0015 + before_wait_s=0.0002 -> dt 已 >= 0.002，不得重复叠加
    v1 = ScanVector(0.0, 0.0, 0.2, 0.0, 100.0, 500.0, after_wait_s=0.0015, zone="core")
    v2 = ScanVector(0.2, 0.2, 0.0, 0.2, 100.0, 500.0, before_wait_s=0.0002, zone="core")
    out1 = apply_short_vector_and_thermal_control([v1, v2], cfg)
    assert math.isclose(out1[0].after_wait_s, 0.0015, abs_tol=1e-9)

    # 情况 2: 已有 after_wait_s=0.0005 不足阈值，应仅补足差值
    # t_exec = 0.2/500 = 0.0004, t_jump = 0.2/2500 = 0.00008, existing = 0.0005 -> total dt = 0.00098
    # 需补足 0.002 - 0.00098 = 0.00102，总 after_wait_s = 0.00152
    v3 = ScanVector(0.0, 0.0, 0.2, 0.0, 100.0, 500.0, after_wait_s=0.0005, zone="core")
    v4 = ScanVector(0.2, 0.2, 0.0, 0.2, 100.0, 500.0, before_wait_s=0.0, zone="core")
    out2 = apply_short_vector_and_thermal_control([v3, v4], cfg)
    assert math.isclose(out2[0].after_wait_s, 0.00152, abs_tol=1e-6)


def test_bug6_spiral_closed_ring_short_last_segment_closes_cleanly() -> None:
    """Bug #6: 回形线闭合环末段过短时应回退倒数第二点并严格闭合到起点，不留缺口。"""
    cfg = PartConfig(part_id=1, short_vec_min_len_mm=0.05)
    pts = [
        (0.0, 0.0),
        (2.0, 0.0),
        (2.0, 2.0),
        (0.0, 2.0),
        (0.0, 0.02),  # 距起点 (0, 0) 仅 0.02 mm < 0.05 mm
        (0.0, 0.0),
    ]
    vecs = _polyline_to_safe_vectors(pts, cfg, zone="core", power_w=100.0, speed_mm_s=500.0, closed_ring=True)
    assert len(vecs) >= 3
    assert (vecs[-1].x2, vecs[-1].y2) == (vecs[0].x1, vecs[0].y1)
    assert all(v.length_mm >= 0.05 for v in vecs)


def test_bug7_all_presets_pairwise_switch_and_missing_csv_fields_roundtrip(tmp_path: Path) -> None:
    """Bug #7: 全部预设两两切换后必须通过校验；CSV 序列化须包含 4 个可视化参数字段。"""
    preset_keys = list(PROCESS_PRESETS.keys())
    for gsrc, cli_p in (("rect", ""), ("cli", "dummy.cli")):
        part = PartConfig(part_id=1, geometry_source=gsrc, cli_file_path=cli_p)
        for src_k in preset_keys:
            apply_preset_to_part(part, src_k)
            validate_part_config(part)
            for dst_k in preset_keys:
                apply_preset_to_part(part, dst_k)
                validate_part_config(part)

    p = PartConfig(
        part_id=1,
        geometry_source="rect",
        scan_offset_visualize_mm=0.15,
        spot_per_frame_visualize=55,
        switch_create_contour_view=1,
        switch_create_support_view=1,
    )
    out_csv = serialize_project_csv(GlobalConfig(), [p], str(tmp_path / "roundtrip_vis_fields.csv"))
    _, parsed = parse_csv_config(out_csv)
    rp = parsed[0]
    assert math.isclose(rp.scan_offset_visualize_mm, 0.15, abs_tol=1e-6)
    assert rp.spot_per_frame_visualize == 55
    assert rp.switch_create_contour_view == 1
    assert rp.switch_create_support_view == 1


def test_bug8_hash_path_not_truncated_and_ablation_clone_multipart(tmp_path: Path) -> None:
    """Bug #8: 含 `#` 与空格的路径不得被截断，且消融克隆需剥离引号并覆写全部有效零件列。"""
    special_dir = tmp_path / "Run#1 Dir"
    cli_file = _write_ascii_cli_layers(
        special_dir / "part#A.cli",
        {0.03: [[(0.0, 0.0), (4.0, 0.0), (4.0, 4.0), (0.0, 4.0)]]},
    )
    rules_file = special_dir / "rules#v1.json"
    rules_file.write_text('{"schema_version":"2.0","roi_rules":[],"template_rules":[]}', encoding="utf-8")

    rel_cli = os.path.relpath(cli_file, tmp_path)
    rel_rules = os.path.relpath(rules_file, tmp_path)

    src_csv = tmp_path / "multipart_hash.csv"
    with open(src_csv, "w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerows([
            ["Base_plate_size_x", "# bp", "100", ""],
            ["Base_plate_size_y", "# bp", "100", ""],
            ["Parts_No", "# id", "1", "2"],
            ["Geometry_source", "# src", "cli", "rect"],
            ["Cli_file_path", "# cli", f'"{rel_cli}"', ""],
            ["Override_rules_path", "# rules", rel_rules, ""],
            ["Coordinate_mode", "# mode", "override", "override"],
            ["Part_coordinate_x", "# cx", "-15", "15"],
            ["Sample_size_x", "# sx", "", "4"],
            ["Sample_size_y", "# sy", "", "4"],
            ["Switch_short_vec_control", "# short", "1", ""],
        ])

    _, parsed = parse_csv_config(str(src_csv))
    assert parsed[0].cli_file_path == os.path.normpath(cli_file)
    assert parsed[0].override_rules_path == os.path.normpath(rules_file)

    cloned_csv = tmp_path / "cloned.csv"
    _clone_csv_with_scheme(str(src_csv), str(cloned_csv), "Baseline")
    _, cloned_parts = parse_csv_config(str(cloned_csv))
    assert cloned_parts[0].cli_file_path == os.path.normpath(cli_file)
    assert cloned_parts[0].switch_short_vec_control == 0
    assert cloned_parts[1].switch_short_vec_control == 0


def test_bug9_partial_vectors_csv_compression_ratio_and_zone_fallback_warning(tmp_path: Path) -> None:
    """Bug #9: 部分导出 _vectors.csv 时不得虚高压缩比，规则回退 .txt 且含非 core zone 须告警。"""
    cli_path = _write_ascii_cli_layers(
        tmp_path / "block4.cli",
        {
            0.03: [[(-4.0, -4.0), (4.0, -4.0), (4.0, 4.0), (-4.0, 4.0)]],
            0.06: [[(-4.0, -4.0), (4.0, -4.0), (4.0, 4.0), (-4.0, 4.0)]],
            0.09: [[(-4.0, -4.0), (4.0, -4.0), (4.0, 4.0), (-4.0, 4.0)]],
            0.12: [[(-4.0, -4.0), (4.0, -4.0), (4.0, 4.0), (-4.0, 4.0)]],
        },
    )
    p = PartConfig(
        part_id=1,
        geometry_source="cli",
        cli_file_path=cli_path,
        switch_adaptive_zoning=0,  # 关闭上/下表面剥离，确保 4 层全都有 core 填充（预期压缩比=1.0）
        core_combine_layers=1,
        export_editable_vectors="1",  # 仅第 1 层导出 _vectors.csv，共 4 层
        line_offset_hatch_mm=0.5,
    )
    csv_path = serialize_project_csv(GlobalConfig(50.0, 50.0), [p], str(tmp_path / "partial.csv"))
    res = build_project_from_csv(csv_path, str(tmp_path / "out"))
    proj_dir = Path(res["project_dir"])

    # 验证有/无 manifest.json 下，core_layer_compression_ratio 均为 1.0（不能误算成 4.0）
    m_with_manifest = evaluate_compiled_project(str(proj_dir), save_outputs=False)
    assert math.isclose(m_with_manifest.core_layer_compression_ratio, 1.0, abs_tol=1e-6)

    manifest_file = proj_dir / "manifest.json"
    if manifest_file.exists():
        manifest_file.unlink()
    m_partial_csv = evaluate_compiled_project(str(proj_dir), save_outputs=False)
    assert math.isclose(m_partial_csv.core_layer_compression_ratio, 1.0, abs_tol=1e-6)

    # 规则包含 downskin，作用于第 2 层（无 _vectors.csv，只能回退读 .txt）时必须记录 warning
    ruleset = OverrideRuleSet(
        roi_rules=[
            RoiOverrideRule(
                part_id=1,
                layer_start=2,
                layer_end=2,
                xmin_mm=-5.0,
                xmax_mm=5.0,
                ymin_mm=-5.0,
                ymax_mm=5.0,
                zones=["downskin"],
                power_w=75.0,
            )
        ]
    )
    rule_res = apply_ruleset_to_project(str(proj_dir), ruleset)
    warnings = rule_res.get("warnings") or rule_res["audit_report"].warnings
    assert len(warnings) >= 1


def test_bug10_make_valid_preserves_holes_and_gui_consistency(tmp_path: Path) -> None:
    """Bug #10: make_valid 保留内孔；GUI 排布预览复用核心函数并支持 rect 支撑层；editor_gui 透传 min_spot_dwell_s。"""
    # 1) 自相交带孔多边形：外环带一个局部自相交结且内部含一个嵌套孔洞
    bowtie_with_hole = [
        (0.0, 0.0),
        (10.0, 0.0),
        (10.0, 10.0),
        (0.0, 10.0),
        (0.0, 2.0),
        (-1.0, 1.0),
        (0.0, 1.0),
        (0.0, 0.0),
    ]
    hole = [(3.0, 3.0), (3.0, 7.0), (7.0, 7.0), (7.0, 3.0), (3.0, 3.0)]
    mp = reconstruct_multipolygon([bowtie_with_hole, hole])
    assert mp.is_valid
    assert mp.area < 90.0  # 若丢失内孔则面积会 >= 100.0

    # 当外环自身向内折叠形成封闭内环洞（self-touching inner loop）时，make_valid 修复后应保留 sub.interiors 孔洞
    donut_self_touch = [
        (0.0, 0.0),
        (10.0, 0.0),
        (10.0, 10.0),
        (0.0, 10.0),
        (0.0, 5.0),
        (4.0, 7.0),
        (7.0, 5.0),
        (4.0, 3.0),
        (0.0, 5.0),
        (0.0, 0.0),
    ]
    mp2 = reconstruct_multipolygon([donut_self_touch])
    assert mp2.is_valid
    assert len(mp2.geoms) == 1 and len(mp2.geoms[0].interiors) == 1
    assert mp2.area < 92.0

    # 2) GUI 排布预览复用共享排布校验：阶梯错层不撞车应报 xy_only，rect 带支撑层起始层为 1
    p1_cli = _write_ascii_cli_layers(
        tmp_path / "step1.cli",
        {0.03: [[(0.0, 0.0), (4.0, 0.0), (4.0, 4.0), (0.0, 4.0)]]},
    )
    p2_cli = _write_ascii_cli_layers(
        tmp_path / "step2.cli",
        {0.06: [[(0.0, 0.0), (4.0, 0.0), (4.0, 4.0), (0.0, 4.0)]]},
    )
    gcfg = GlobalConfig(100.0, 100.0, layer_thickness_um=[30.0])
    parts = [
        PartConfig(part_id=1, geometry_source="cli", cli_file_path=p1_cli, coordinate_mode="keep_magics"),
        PartConfig(part_id=2, geometry_source="cli", cli_file_path=p2_cli, coordinate_mode="keep_magics"),
        PartConfig(part_id=3, geometry_source="rect", coordinate_mode="override", cx_mm=30.0, cy_mm=0.0, sample_size_x_mm=4.0, sample_size_y_mm=4.0, layer_start=3, layer_end=5, switch_support=1),
    ]
    csv_gui = serialize_project_csv(gcfg, parts, str(tmp_path / "gui_layout.csv"))

    root = tk.Tk()
    root.withdraw()
    try:
        app = SolidifyXWorkbenchApp(root)
        _, placements, rep, _ = app._collect_layout_preview(csv_gui)
        assert not rep.has_severe_collision
        assert len(rep.xy_only) == 1
        assert placements[2].layer_start == 1

        # 3) VectorEditorPanel reverse_selected / toggle_selected_enabled 透传 min_spot_dwell_s
        panel = VectorEditorPanel(root)
        panel.min_dwell_by_part = {1: 0.002}
        panel._active_part_id = 1
        panel._active_layer_num = 1
        panel.vectors = [
            ScanVector(0.0, 0.0, 0.0, 0.0, 100.0, 0.0005, is_spot=True, vec_id=1, exec_order=1),
        ]
        panel.selected_indices = [0]
        panel.toggle_selected_enabled()
        assert panel.vectors[0].speed_or_dwell >= 0.002
        panel.vectors[0].speed_or_dwell = 0.0005
        panel.reverse_selected()
        assert panel.vectors[0].speed_or_dwell >= 0.002
    finally:
        root.destroy()
