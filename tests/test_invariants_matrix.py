"""SolidifyX v2.0 跨模块开关组合矩阵不变量测试与零渲染/零 GUI 硬隔离验收。"""

from __future__ import annotations

import itertools
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from solidifyx.geometry.cli_loader import build_global_z_grid, index_cli_file, map_index_to_global_layers
from solidifyx.config.csv_serializer import PROCESS_PRESETS, apply_preset_to_part, serialize_project_csv, validate_part_config
from solidifyx.geometry.geometry_ops import SlidingSliceWindow, classify_layer_zones
from solidifyx.geometry.layout import prepare_project_layout
from solidifyx.models import GlobalConfig, PartConfig, ScanVector
from solidifyx.engine.pipeline import compile_project_from_csv
from solidifyx.planner.adaptive_layer import plan_single_cli_layer
from solidifyx.planner.hatch_spiral import plan_polygon_spiral_hatch
from solidifyx.planner.optimizer import optimize_scan_path
from shapely.geometry import MultiPolygon, box


def _write_compact_cli(path: Path) -> str:
    """生成带双岛、内孔与第 2 层悬垂外扩的紧凑 2 层 ASCII CLI 2.0 算例（快速矩阵验证）。"""
    lines = [
        "$$HEADERSTART",
        "$$ASCII",
        "$$UNITS/1.000000",
        "$$VERSION/200",
        "$$LAYERS/2",
        "$$HEADEREND",
        "$$GEOMETRYSTART",
        "$$LAYER/0.030000",
        # 左岛（含方孔）
        "$$POLYLINE/1,1,5,-5.0,-2.0,-1.0,-2.0,-1.0,2.0,-5.0,2.0,-5.0,-2.0",
        "$$POLYLINE/2,0,5,-3.6,-0.7,-3.6,0.7,-2.4,0.7,-2.4,-0.7,-3.6,-0.7",
        # 右岛
        "$$POLYLINE/3,1,5,1.0,-2.0,5.0,-2.0,5.0,2.0,1.0,2.0,1.0,-2.0",
        "$$LAYER/0.060000",
        # 第 2 层左岛向 -X 外扩悬垂 0.6 mm
        "$$POLYLINE/1,1,5,-5.6,-2.0,-1.0,-2.0,-1.0,2.0,-5.6,2.0,-5.6,-2.0",
        "$$POLYLINE/2,0,5,-3.6,-0.7,-3.6,0.7,-2.4,0.7,-2.4,-0.7,-3.6,-0.7",
        "$$POLYLINE/3,1,5,1.0,-2.0,5.0,-2.0,5.0,2.0,1.0,2.0,1.0,-2.0",
        "$$GEOMETRYEND",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="ascii")
    return str(path)


def _write_overlapping_entity_and_support_cli(path: Path, is_support: bool = False) -> str:
    """生成实体与支撑 XY 部分接触/重叠的 CLI 算例。"""
    lines = [
        "$$HEADERSTART",
        "$$ASCII",
        "$$UNITS/1.000000",
        "$$VERSION/200",
        "$$LAYERS/1",
        "$$HEADEREND",
        "$$GEOMETRYSTART",
    ]
    if is_support:
        lines.append("$$LAYER/0.030000")
        lines.append("$$POLYLINE/1,1,5,-1.0,-1.5,3.0,-1.5,3.0,1.5,-1.0,1.5,-1.0,-1.5")
    else:
        lines.append("$$LAYER/0.060000")
        lines.append("$$POLYLINE/1,1,5,-2.5,-1.5,1.5,-1.5,1.5,1.5,-2.5,1.5,-2.5,-1.5")
    lines.append("$$GEOMETRYEND")
    path.write_text("\n".join(lines) + "\n", encoding="ascii")
    return str(path)


def _legal_pure_modes(strategy: int) -> tuple[str, ...]:
    if strategy in (2, 3):
        return ("adaptive", "full_spot")
    return ("adaptive", "full_line")


def test_cross_module_switch_matrix_invariants(tmp_path: Path) -> None:
    """覆盖 (cli/rect) × (melt_strategy 1..5) × (合法 pure_scan_mode) × (开关组合) × (time_decimals=3,6) 矩阵。"""
    compact_cli = _write_compact_cli(tmp_path / "compact_matrix.cli")

    # 1) 核心线性/回形/点熔策略覆盖 16 种布尔优化开关组合（TSP/逆风/分岛/单调分解）内存级规划几何合法性
    idx = index_cli_file(compact_cli)
    zg = build_global_z_grid([idx], fallback_thickness_um=30.0)
    spans = map_index_to_global_layers(idx, zg)

    for strat in (1, 3, 4):
        for sw_tsp, sw_upwind, sw_island, sw_mono in itertools.product((0, 1), repeat=4):
            win = SlidingSliceWindow(idx, spans, local_shift_xy_mm=(0.0, 0.0))
            cfg = PartConfig(
                part_id=1,
                geometry_source="cli",
                cli_file_path=compact_cli,
                layer_start=1,
                layer_end=2,
                melt_strategy=strat,
                line_offset_hatch_mm=0.45,
                spot_offset_x_mm=0.45,
                spot_offset_y_mm=0.45,
                spot_dwell_time_s=[0.002],
                min_spot_dwell_s=0.001,
                island_size_mm=2.5,
                switch_tsp_sort=sw_tsp,
                switch_upwind_sort=sw_upwind,
                switch_island_partition=sw_island,
                switch_monotone_decomp=sw_mono,
                pure_scan_mode="full_spot" if strat in (2, 3) else "adaptive",
            )
            _, zones = classify_layer_zones(win, cfg, layer_num=2, effective_thickness_um=zg.layer_thickness_um)
            for poly in (
                zones.raw_solid,
                zones.contour_domain,
                zones.infill_domain,
                zones.thinwall,
                zones.downskin,
                zones.upskin,
                zones.core,
            ):
                assert poly.is_valid
            plan = plan_single_cli_layer(
                win,
                spans,
                cfg,
                layer_num=2,
                effective_thickness_um=zg.layer_thickness_um,
                local_shift_xy_mm=(0.0, 0.0),
                time_decimals=6,
            )
            assert len(plan.vectors) > 0

    # 2) 端到端无头编译 + 协议审计正交矩阵（含两类几何源 × 5 策略 × 合法纯度 × 代表开关 × 2 精度）
    switch_profiles = [
        (0, 0, 0, 0),
        (1, 1, 0, 1),
        (1, 0, 1, 0),
        (1, 1, 1, 1),
    ]
    out_root = tmp_path / "matrix_out"
    case_idx = 0
    for geom_src in ("cli", "rect"):
        for strat in (1, 2, 3, 4, 5):
            for pure_mode in _legal_pure_modes(strat):
                for td in (3, 6):
                    sw_tsp, sw_upwind, sw_island, sw_mono = switch_profiles[case_idx % len(switch_profiles)]
                    case_idx += 1
                    min_dwell = 0.001 if td == 3 else 0.000050
                    gcfg = GlobalConfig(base_plate_x_mm=60.0, base_plate_y_mm=60.0, time_decimal_places=td)
                    p = PartConfig(
                        part_id=1,
                        geometry_source=geom_src,
                        cli_file_path=compact_cli if geom_src == "cli" else "",
                        coordinate_mode="keep_magics" if geom_src == "cli" else "override",
                        sample_size_x_mm=3.2,
                        sample_size_y_mm=3.2,
                        layer_start=1,
                        layer_end=2,
                        melt_strategy=strat,
                        pure_scan_mode=pure_mode,
                        line_offset_hatch_mm=0.45,
                        line_order_hatch=2 if strat == 1 else 1,
                        spot_offset_x_mm=0.45,
                        spot_offset_y_mm=0.45,
                        spot_order_x=2,
                        spot_order_y=2,
                        spot_dwell_time_s=[0.002],
                        min_spot_dwell_s=min_dwell,
                        wait_after_round_s=0.01,
                        island_size_mm=2.5,
                        switch_tsp_sort=sw_tsp,
                        switch_upwind_sort=sw_upwind,
                        switch_island_partition=sw_island,
                        switch_monotone_decomp=sw_mono,
                        thinwall_strategy="spot" if pure_mode == "full_spot" else "medial",
                        switch_short_vec_control=0 if pure_mode == "full_line" else 1,
                    )
                    cfg_csv = serialize_project_csv(gcfg, [p], str(tmp_path / f"cfg_{case_idx}.csv"))
                    res = compile_project_from_csv(cfg_csv, str(out_root), project_name=f"m_{case_idx}")
                    rep = res["audit_report"]
                    assert rep.passed, f"case {case_idx} ({geom_src}, s={strat}, {pure_mode}, td={td}) failed: {rep.errors}"
                    assert all(pl.global_footprint.is_valid for pl in res["placements"])
                    if pure_mode == "full_spot":
                        assert rep.line_vectors == 0
                    elif pure_mode == "full_line":
                        assert rep.spot_vectors == 0


def test_extreme_edge_cases_and_presets_matrix(tmp_path: Path) -> None:
    """覆盖实体支撑重叠、空层策略、含 #/空格路径、预设全切换及多轮点熔/回形线不变量。"""
    # 1) 实体与支撑重叠 CLI
    ent_ov = _write_overlapping_entity_and_support_cli(tmp_path / "ov_ent.cli", is_support=False)
    sup_ov = _write_overlapping_entity_and_support_cli(tmp_path / "ov_sup.cli", is_support=True)
    p_ov = PartConfig(
        part_id=1,
        geometry_source="cli",
        cli_file_path=ent_ov,
        support_cli_file_path=sup_ov,
        coordinate_mode="keep_magics",
        line_offset_hatch_mm=0.4,
    )
    gcfg_ov = GlobalConfig(base_plate_x_mm=40.0, base_plate_y_mm=40.0)
    prep = prepare_project_layout(gcfg_ov, [p_ov])
    assert all(pl.global_footprint.is_valid for pl in prep.placements)
    csv_ov = serialize_project_csv(gcfg_ov, [p_ov], str(tmp_path / "ov.csv"))
    assert compile_project_from_csv(csv_ov, str(tmp_path / "out_ov"))["audit_report"].passed

    # 2) 空层 placeholder vs error（通过写入 0 闭合环但有效边界的 CLI 层测试空层策略）
    empty_cli = tmp_path / "empty_mid.cli"
    empty_cli.write_text(
        "$$HEADERSTART\n$$ASCII\n$$UNITS/1.000000\n$$VERSION/200\n$$HEADEREND\n$$GEOMETRYSTART\n"
        "$$LAYER/0.030000\n$$POLYLINE/1,1,5,-2.0,-2.0,2.0,-2.0,2.0,2.0,-2.0,2.0,-2.0,-2.0\n"
        "$$LAYER/0.060000\n"
        "$$LAYER/0.090000\n$$POLYLINE/1,1,5,-2.0,-2.0,2.0,-2.0,2.0,2.0,-2.0,2.0,-2.0,-2.0\n"
        "$$GEOMETRYEND\n",
        encoding="ascii",
    )
    p_emp = PartConfig(part_id=1, geometry_source="cli", cli_file_path=str(empty_cli), line_offset_hatch_mm=0.4)
    csv_ph = serialize_project_csv(GlobalConfig(40.0, 40.0, empty_layer_policy="placeholder"), [p_emp], str(tmp_path / "ph.csv"))
    assert compile_project_from_csv(csv_ph, str(tmp_path / "out_ph"))["audit_report"].passed
    csv_err = serialize_project_csv(GlobalConfig(40.0, 40.0, empty_layer_policy="error"), [p_emp], str(tmp_path / "err.csv"))
    with pytest.raises(ValueError):
        compile_project_from_csv(csv_err, str(tmp_path / "out_err"))

    # 3) 含 # 与空格目录路径端到端编译
    special_dir = tmp_path / "Case #2 With Space"
    cli_special = _write_compact_cli(special_dir / "model #1.cli")
    p_sp = PartConfig(part_id=1, geometry_source="cli", cli_file_path=cli_special, line_offset_hatch_mm=0.45)
    csv_sp = serialize_project_csv(GlobalConfig(60.0, 60.0), [p_sp], str(special_dir / "cfg #1.csv"))
    res_sp = compile_project_from_csv(csv_sp, str(special_dir / "out #1"))
    assert res_sp["audit_report"].passed

    # 4) 全部预设两两互切合法性
    keys = list(PROCESS_PRESETS.keys())
    part = PartConfig(part_id=1, geometry_source="cli", cli_file_path=cli_special)
    for k1 in keys:
        for k2 in keys:
            apply_preset_to_part(part, k1)
            validate_part_config(part, time_decimal_places=6)
            apply_preset_to_part(part, k2)
            validate_part_config(part, time_decimal_places=6)

    # 5) 多轮点熔等待保持在轮次末点 & 多岛回形线不跨岛交错
    spot_cfg = PartConfig(part_id=1, melt_strategy=3, switch_tsp_sort=1, switch_upwind_sort=1, wait_after_round_s=0.03)
    spots = [
        ScanVector(0.0, 0.0, 0.0, 0.0, 90.0, 0.002, is_spot=True, zone="core", island_id=1, round_id=1),
        ScanVector(5.0, 0.0, 5.0, 0.0, 90.0, 0.002, after_wait_s=0.03, is_spot=True, zone="core", island_id=2, round_id=1),
        ScanVector(0.2, 0.2, 0.2, 0.2, 90.0, 0.002, is_spot=True, zone="core", island_id=1, round_id=2),
        ScanVector(5.2, 0.2, 5.2, 0.2, 90.0, 0.002, after_wait_s=0.03, is_spot=True, zone="core", island_id=2, round_id=2),
    ]
    opt_s = optimize_scan_path(spots, spot_cfg)
    assert [v.round_id for v in opt_s] == [1, 1, 2, 2]
    assert opt_s[1].after_wait_s >= 0.03 - 1e-9 and opt_s[3].after_wait_s >= 0.03 - 1e-9

    sp_cfg = PartConfig(part_id=1, geometry_source="cli", melt_strategy=4, line_offset_hatch_mm=0.4, switch_contour=0, switch_tsp_sort=1, switch_upwind_sort=1)
    mp_two = MultiPolygon([box(-5.0, -1.5, -2.0, 1.5), box(2.0, -1.5, 5.0, 1.5)])
    opt_sp = optimize_scan_path(plan_polygon_spiral_hatch(mp_two, sp_cfg, layer_num=1), sp_cfg)
    assert sum(1 for a, b in zip(opt_sp, opt_sp[1:]) if a.island_id != b.island_id) <= 1


def test_pure_compile_kernel_zero_tkinter_zero_matplotlib_isolation(tmp_path: Path) -> None:
    """在子进程中封死 tkinter 与 matplotlib，验证纯编译核心与 `solidifyx build` 100% 端到端通过。"""
    cli_path = _write_compact_cli(tmp_path / "iso_part.cli")
    cfg_csv = serialize_project_csv(
        GlobalConfig(base_plate_x_mm=60.0, base_plate_y_mm=60.0),
        [
            PartConfig(
                part_id=1,
                geometry_source="cli",
                cli_file_path=cli_path,
                line_offset_hatch_mm=0.45,
                export_editable_vectors="1",
                switch_create_local_view=1,
                switch_create_zone_view=1,
                switch_create_3d_html=1,
            )
        ],
        str(tmp_path / "iso_cfg.csv"),
    )
    out_dir = tmp_path / "iso_out"

    script = (
        "import json, os, sys; "
        "sys.modules['tkinter'] = None; "
        "sys.modules['matplotlib'] = None; "
        "from solidifyx.cli import main; "
        f"rc = main(['build', {str(cfg_csv)!r}, '-o', {str(out_dir)!r}, '-n', 'IsoProj']); "
        "assert rc == 0, f'cli build failed: {rc}'; "
        "assert 'matplotlib' not in sys.modules or sys.modules['matplotlib'] is None; "
        "assert 'tkinter' not in sys.modules or sys.modules['tkinter'] is None; "
        f"proj = os.path.join({str(out_dir)!r}, 'IsoProj'); "
        "assert os.path.isfile(os.path.join(proj, 'manifest.json')); "
        "rep = json.load(open(os.path.join(proj, 'audit_report.json'), encoding='utf-8')); "
        "assert rep['passed'] is True"
    )
    proc = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"Isolation failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    proj_iso = out_dir / "IsoProj"
    assert not (proj_iso / "VisualOutput").exists()
    assert not (proj_iso / "laser1" / "VisualOutput").exists()
    assert not any(p.is_dir() for p in (proj_iso / "laser1").iterdir())
    manifest = json.loads((proj_iso / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["total_layers"] == 2 and len(manifest["layers"]) == 2
