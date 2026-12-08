"""大跨度对半隔行线扫、回形线策略（外→内/内→外）与严格全点熔/全线扫单元测试。"""

from __future__ import annotations

import math
import os
import sys
import tkinter as tk
from pathlib import Path

import pytest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from scripts.make_sample_cli import build_archetype1_planar_topology, write_ascii_cli
from solidifyx.cli_loader import build_global_z_grid, index_cli_file, map_index_to_global_layers
from solidifyx.csv_parser import parse_csv_config
from solidifyx.csv_serializer import serialize_project_csv, validate_part_config
from solidifyx.geometry_ops import SlidingSliceWindow
from solidifyx.gui import SolidifyXWorkbenchApp
from solidifyx.gui_widgets import INTERLACE_KEY_TO_CN, MELT_OPTIONS, PURE_KEY_TO_CN
from solidifyx.models import GlobalConfig, PartConfig
from solidifyx.pipeline import build_project_from_csv
from solidifyx.planner.adaptive_layer import plan_single_cli_layer, plan_single_rect_layer
from solidifyx.planner.hatch_spiral import build_interlace_pass_order
from solidifyx.planner.optimizer import compute_total_jump_distance_mm


def _write_holed_cli(path: Path, half: float = 4.0, with_support: bool = False) -> None:
    lines = [
        "$$HEADERSTART", "$$ASCII", "$$UNITS/1.000000", "$$VERSION/200", "$$HEADEREND",
        "$$GEOMETRYSTART",
    ]
    for z in (0.030, 0.060):
        lines.append(f"$$LAYER/{z:.4f}")
        lines.append(f"$$POLYLINE/1,1,5,{-half},{-half},{half},{-half},{half},{half},{-half},{half},{-half},{-half}")
        lines.append("$$POLYLINE/2,0,5,-1.0,-1.0,-1.0,1.0,1.0,1.0,1.0,-1.0,-1.0,-1.0")
        if with_support:
            lines.append("$$POLYLINE/99,2,2,-2.5,0.0,2.5,0.0")
    lines.append("$$GEOMETRYEND")
    path.write_text("\n".join(lines), encoding="ascii")


def test_halving_interlace_wait_and_tsp_round_preservation(tmp_path: Path) -> None:
    """验证对半插空轮次序、线扫轮间冷却等待及 TSP 跨轮次保序/行序不倒转。"""
    assert build_interlace_pass_order(8, "halving") == [0, 4, 2, 6, 1, 5, 3, 7]
    assert build_interlace_pass_order(8, "sequential") == list(range(8))
    ord5 = build_interlace_pass_order(5, "halving")
    assert sorted(ord5) == [0, 1, 2, 3, 4] and ord5[0] == 0 and ord5[1] in (2, 3)

    # 1) CLI 模式下大跨度 8 轮对半插空 + TSP + 轮间冷却等待
    cli_path = tmp_path / "interlace.cli"
    _write_holed_cli(cli_path, half=4.5)
    idx = index_cli_file(str(cli_path))
    zg = build_global_z_grid([idx], fallback_thickness_um=30.0)
    sp = map_index_to_global_layers(idx, zg)
    win = SlidingSliceWindow(idx, sp)

    cfg = PartConfig(
        part_id=1, geometry_source="cli", cli_file_path=str(cli_path),
        layer_start=1, layer_end=2, melt_strategy=1,
        line_offset_hatch_mm=0.15, line_order_hatch=8, line_interlace_mode="halving",
        wait_after_round_s=0.025, switch_contour=0, switch_adaptive_zoning=0,
        switch_monotone_decomp=1, switch_tsp_sort=1, switch_upwind_sort=1,
        switch_interlayer_rotate=0, switch_short_vec_control=0,
    )
    res = plan_single_cli_layer(win, sp, cfg, layer_num=1, effective_thickness_um=zg.layer_thickness_um, local_shift_xy_mm=(0.0, 0.0))
    core_vecs = [v for v in res.vectors if v.zone == "core"]
    round_seq = [v.round_id for v in core_vecs]
    assert round_seq == sorted(round_seq), "TSP 不得跨 round_id 打乱隔行轮次"
    assert set(round_seq) == set(range(1, 9))

    # 第 2 轮起始线相对第 1 轮最小 Y 跨越 4 个线距（0.60 mm），且每块内部行序严格递增不倒转
    by_round: dict[int, list] = {}
    for v in core_vecs:
        by_round.setdefault(v.round_id, []).append(v)
    assert abs(min(v.y1 for v in by_round[2]) - min(v.y1 for v in by_round[1]) - 4 * 0.15) < 0.02
    for rid in range(1, 9):
        assert by_round[rid][-1].after_wait_s >= 0.025 - 1e-9
        ys_by_isl: dict[int, list[float]] = {}
        for v in by_round[rid]:
            ys_by_isl.setdefault(v.island_id, []).append(v.y1)
        for ys in ys_by_isl.values():
            assert ys == sorted(ys), "多轮隔行块内行推进方向不得被 TSP 倒转"

    # 2) Rect 模式大跨度对半跳线端到端编译过审计
    p_rect = PartConfig(
        part_id=1, geometry_source="rect", coordinate_mode="override",
        sample_size_x_mm=4.0, sample_size_y_mm=4.0, layer_start=1, layer_end=2,
        melt_strategy=1, line_offset_hatch_mm=0.20, line_order_hatch=4,
        line_interlace_mode="halving", wait_after_round_s=0.02,
    )
    rect_res = plan_single_rect_layer(p_rect, layer_num=1)
    rect_core = [v for v in rect_res.vectors if v.zone == "core"]
    assert [v.round_id for v in rect_core] == sorted(v.round_id for v in rect_core)
    assert any(v.after_wait_s >= 0.02 - 1e-9 for v in rect_core)
    csv_rect = serialize_project_csv(GlobalConfig(60.0, 60.0), [p_rect], str(tmp_path / "rect_halv.csv"))
    assert build_project_from_csv(csv_rect, str(tmp_path / "out_rect"), project_name="RectHalv")["audit_report"].passed


def test_rect_and_cli_spiral_outward_inward_strategies(tmp_path: Path) -> None:
    """验证回形线策略 4（外→内）与 5（内→外）的几何连通性、行数控制与审计通过。"""
    for strat in (4, 5):
        p = PartConfig(
            part_id=1, geometry_source="rect", coordinate_mode="override",
            sample_size_x_mm=4.0, sample_size_y_mm=4.0, layer_start=1, layer_end=2,
            melt_strategy=strat, line_offset_hatch_mm=0.4, switch_contour=1,
            pure_scan_mode="full_line",
        )
        plan = plan_single_rect_layer(p, layer_num=1)
        core = [v for v in plan.vectors if v.zone == "core"]
        assert 8 <= len(core) <= 30, f"矩形回形线应保持极少行数，实测 {len(core)}"
        assert compute_total_jump_distance_mm(core) < 1e-3
        r_start = math.hypot(core[0].x1, core[0].y1)
        r_end = math.hypot(core[-1].x2, core[-1].y2)
        if strat == 4:
            assert r_start > r_end + 0.5
        else:
            assert r_end > r_start + 0.5

        csv_p = serialize_project_csv(GlobalConfig(60.0, 60.0), [p], str(tmp_path / f"spiral_rect_{strat}.csv"))
        b_res = build_project_from_csv(csv_p, str(tmp_path / f"out_s_{strat}"), project_name=f"SpiralR{strat}")
        assert b_res["audit_report"].passed and b_res["audit_report"].spot_vectors == 0

    # CLI 复杂截面（带圆孔/方孔）回形线 + 开启 TSP 仍严禁反转外→内方向
    cli_path = tmp_path / "spiral.cli"
    _write_holed_cli(cli_path, half=5.0)
    idx = index_cli_file(str(cli_path))
    zg = build_global_z_grid([idx], fallback_thickness_um=30.0)
    sp = map_index_to_global_layers(idx, zg)
    win = SlidingSliceWindow(idx, sp)

    for strat in (4, 5):
        p_cli = PartConfig(
            part_id=1, geometry_source="cli", cli_file_path=str(cli_path),
            layer_start=1, layer_end=2, melt_strategy=strat,
            line_offset_hatch_mm=0.45, switch_contour=1, switch_adaptive_zoning=1,
            switch_tsp_sort=1, pure_scan_mode="full_line",
        )
        layer_plan = plan_single_cli_layer(win, sp, p_cli, layer_num=1, effective_thickness_um=zg.layer_thickness_um, local_shift_xy_mm=(0.0, 0.0))
        core_rounds = [v.round_id for v in layer_plan.vectors if v.zone == "core"]
        assert len(core_rounds) >= 6
        if strat == 4:
            assert core_rounds == sorted(core_rounds)
        else:
            assert core_rounds == sorted(core_rounds, reverse=True)

        csv_c = serialize_project_csv(GlobalConfig(60.0, 60.0), [p_cli], str(tmp_path / f"spiral_cli_{strat}.csv"))
        c_res = build_project_from_csv(csv_c, str(tmp_path / f"out_c_{strat}"), project_name=f"SpiralC{strat}")
        assert c_res["audit_report"].passed and c_res["audit_report"].spot_vectors == 0


def test_pure_spot_and_pure_line_modes_and_validation(tmp_path: Path) -> None:
    """验证严格全点熔（line==0 + 无轮廓补偿）、严格全线扫（spot==0）与冲突参数拦截。"""
    # 1) CLI 严格全点熔（含轮廓与支撑离散）
    cli_sup = tmp_path / "pure_spot.cli"
    _write_holed_cli(cli_sup, half=4.0, with_support=True)
    p_spot_cli = PartConfig(
        part_id=1, geometry_source="cli", cli_file_path=str(cli_sup),
        support_entity_ids=[99], melt_strategy=3, pure_scan_mode="full_spot",
        spot_offset_x_mm=0.25, spot_offset_y_mm=0.25, spot_order_x=2, spot_order_y=2,
        wait_after_round_s=0.01, switch_contour=1, switch_adaptive_zoning=1,
        thinwall_strategy="spot",
    )
    csv_sc = serialize_project_csv(GlobalConfig(60.0, 60.0), [p_spot_cli], str(tmp_path / "spot_cli.csv"))
    res_sc = build_project_from_csv(csv_sc, str(tmp_path / "out_sc"), project_name="PureSpotCli")
    rep_sc = res_sc["audit_report"]
    assert rep_sc.passed and rep_sc.line_vectors == 0 and rep_sc.spot_vectors > 0

    # 2) Rect 严格全点熔（含底部支撑 + 轮廓离散）
    p_spot_rect = PartConfig(
        part_id=1, geometry_source="rect", coordinate_mode="override",
        sample_size_x_mm=3.0, sample_size_y_mm=3.0, layer_start=2, layer_end=3,
        melt_strategy=2, pure_scan_mode="full_spot",
        spot_offset_x_mm=0.25, spot_offset_y_mm=0.25, spot_order_x=2, spot_order_y=2,
        switch_contour=1, switch_support=1,
    )
    csv_sr = serialize_project_csv(GlobalConfig(60.0, 60.0), [p_spot_rect], str(tmp_path / "spot_rect.csv"))
    res_sr = build_project_from_csv(csv_sr, str(tmp_path / "out_sr"), project_name="PureSpotRect")
    rep_sr = res_sr["audit_report"]
    assert rep_sr.passed and rep_sr.line_vectors == 0 and rep_sr.spot_vectors > 0

    # 3) 无轮廓（switch_contour=0）时保留 -Beam_compensation 内缩保护
    cli_sq = tmp_path / "sq_nocomp.cli"
    _write_holed_cli(cli_sq, half=2.0)
    idx_sq = index_cli_file(str(cli_sq))
    zg_sq = build_global_z_grid([idx_sq], fallback_thickness_um=30.0)
    sp_sq = map_index_to_global_layers(idx_sq, zg_sq)
    win_sq = SlidingSliceWindow(idx_sq, sp_sq)
    p_nocon = PartConfig(
        part_id=1, geometry_source="cli", cli_file_path=str(cli_sq),
        layer_start=1, layer_end=2, melt_strategy=2, pure_scan_mode="full_spot",
        switch_contour=0, beam_compensation_mm=0.25, switch_adaptive_zoning=0,
        spot_offset_x_mm=0.15, spot_offset_y_mm=0.15,
    )
    plan_nocon = plan_single_cli_layer(win_sq, sp_sq, p_nocon, layer_num=1, effective_thickness_um=zg_sq.layer_thickness_um, local_shift_xy_mm=(0.0, 0.0))
    assert len(plan_nocon.vectors) > 10
    assert all(abs(v.x1) <= 1.75 + 1e-4 and abs(v.y1) <= 1.75 + 1e-4 for v in plan_nocon.vectors)

    # 4) CLI 严格全线扫（含 24° 锐角薄壁构型）确保 spot_vectors == 0
    arch1 = write_ascii_cli(str(tmp_path / "arch1.cli"), build_archetype1_planar_topology())
    p_line = PartConfig(
        part_id=1, geometry_source="cli", cli_file_path=arch1,
        melt_strategy=1, pure_scan_mode="full_line", line_offset_hatch_mm=0.30,
        switch_adaptive_zoning=1, thinwall_strategy="medial",
        switch_monotone_decomp=1, switch_tsp_sort=1, switch_short_vec_control=1,
    )
    csv_fl = serialize_project_csv(GlobalConfig(80.0, 80.0), [p_line], str(tmp_path / "full_line.csv"))
    res_fl = build_project_from_csv(csv_fl, str(tmp_path / "out_fl"), project_name="PureLineCli")
    rep_fl = res_fl["audit_report"]
    assert rep_fl.passed and rep_fl.spot_vectors == 0 and rep_fl.line_vectors > 0

    # 5) 矛盾参数组合校验拦截
    bad_cases = [
        PartConfig(part_id=1, geometry_source="rect", melt_strategy=1, pure_scan_mode="full_spot"),
        PartConfig(part_id=1, geometry_source="rect", melt_strategy=3, pure_scan_mode="full_line"),
        PartConfig(part_id=1, geometry_source="cli", cli_file_path=arch1, melt_strategy=1, downskin_strategy=2, pure_scan_mode="full_line"),
        PartConfig(part_id=1, geometry_source="cli", cli_file_path=arch1, melt_strategy=2, downskin_strategy=4, pure_scan_mode="full_spot"),
    ]
    for bad in bad_cases:
        with pytest.raises(ValueError, match="Pure_scan_mode"):
            validate_part_config(bad)


def test_wizard_persists_new_strategies_interlace_and_pure_mode(tmp_path: Path) -> None:
    """验证 GUI 向导纯中文无斜杠文案以及新策略、对半插空与纯度约束往返持久化。"""
    assert all("/" not in text for text in MELT_OPTIONS)
    assert all("/" not in text for text in INTERLACE_KEY_TO_CN.values())
    assert all("/" not in text for text in PURE_KEY_TO_CN.values())

    root = tk.Tk()
    root.withdraw()
    try:
        app = SolidifyXWorkbenchApp(root)
        app.var_out_root.set(str(tmp_path / "ws"))
        wiz = app.open_new_project_wizard()
        wiz.var_proj_name.set("SpiralWizard")
        wiz.add_rect_part()

        wiz.fvars["melt_strategy"].set("4 - 回形线(外→内)")
        wiz.fvars["interlace_mode"].set("对半插空")
        wiz.fvars["pure_mode"].set("严格全线扫")
        wiz.fvars["wait_round"].set("0.03")

        csv_out = wiz.save_and_finish()
        _, parts = parse_csv_config(csv_out)
        assert len(parts) == 1
        p = parts[0]
        assert p.melt_strategy == 4
        assert p.line_interlace_mode == "halving"
        assert p.pure_scan_mode == "full_line"
        assert abs(p.wait_after_round_s - 0.03) < 1e-6
    finally:
        root.destroy()
