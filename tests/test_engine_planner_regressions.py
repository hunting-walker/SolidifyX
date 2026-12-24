"""SolidifyX v2.0 全面代码审查修复回归测试集（纯无头 / 无 socket，全部可在沙箱直跑）。"""

from __future__ import annotations

import json
import math
import os
import threading
import time
from pathlib import Path

import pytest
from shapely.geometry import MultiPolygon, Polygon, box

from solidifyx.engine.audit import audit_project_directory, audit_single_layer_file
from solidifyx.geometry.cli_topology import parse_ascii_layer_payload, parse_header_bytes, reconstruct_multipolygon
from solidifyx.engine.compiler import _format_wait_csv
from solidifyx.config.config_validation import validate_global_config, validate_part_config
from solidifyx.config.csv_presets import PROCESS_PRESETS, apply_preset_to_part
from solidifyx.config.csv_serializer import serialize_project_csv
from solidifyx.geometry.geometry_ops import SlidingSliceWindow, classify_layer_zones
from solidifyx.utils.io_utils import validate_local_path_safe, validate_project_name
from solidifyx.reporting.metrics import evaluate_compiled_project
from solidifyx.models import GlobalConfig, PartConfig, ScanVector
from solidifyx.engine.override_rules import (
    OverrideRuleSet,
    RegionStrategyRule,
    RoiOverrideRule,
    apply_ruleset_to_project,
    save_override_ruleset,
)
from solidifyx.utils.path_utils import resolve_path_against_csv
from solidifyx.engine.pipeline import (
    compile_project_from_csv,
    export_vectors_from_project,
    recompile_edited_vectors,
)
from solidifyx.planner.hatch_spiral import discretize_vectors_to_spots, plan_rect_spiral_hatch
from solidifyx.planner.optimizer import optimize_scan_path
from solidifyx.planner.region_replan import plan_region_override_vectors
from solidifyx.planner.thin_wall import plan_thin_wall_zone
from solidifyx.engine.project_replan import replan_project_layers
from solidifyx.engine.vector_io import export_layer_vectors_csv, import_machine_txt_to_vectors
from solidifyx.web.edit_service import _collect_region_layers
from solidifyx.web.security import ProjectLockManager, _extract_host_port, _is_allowed_local_origin


def _write_cli(path: Path, layers: dict[float, list[tuple[int, int, list[tuple[float, float]]]]]) -> str:
    lines = [
        "$$HEADERSTART", "$$ASCII", "$$UNITS/1.000000", "$$VERSION/200",
        f"$$LAYERS/{len(layers)}", "$$HEADEREND", "$$GEOMETRYSTART",
    ]
    for z_mm in sorted(layers):
        lines.append(f"$$LAYER/{z_mm:.6f}")
        for pid, d, pts in layers[z_mm]:
            coords = ",".join(f"{x:.6f},{y:.6f}" for x, y in pts)
            lines.append(f"$$POLYLINE/{pid},{d},{len(pts)},{coords}")
    lines.append("$$GEOMETRYEND")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="ascii")
    return str(path)


def test_path_and_name_security_hardening() -> None:
    bad_paths = [
        r"/\evil\share\a.cli",
        r"\/evil\share\a.cli",
        r"\\?\C:\a.cli",
        r"C:\tmp\CON.foo.csv",
        r"C:\tmp\NUL\a.csv",
    ]
    if os.name == "nt":
        bad_paths.append(r"C:\tmp\a.txt:ads.csv")
    for bp in bad_paths:
        with pytest.raises(ValueError):
            validate_local_path_safe(bp)
        with pytest.raises(ValueError):
            resolve_path_against_csv(bp, r"C:\tmp\cfg.csv")
    with pytest.raises(ValueError):
        validate_project_name("CON.foo")


def test_config_presets_compiler_and_audit_hardening(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        validate_global_config(GlobalConfig(layer_thickness_um=[0.4]))

    with pytest.raises(ValueError):
        validate_part_config(
            PartConfig(
                part_id=1,
                geometry_source="cli",
                cli_file_path="a.cli",
                melt_strategy=3,
                switch_adaptive_zoning=1,
                thinwall_strategy="medial",
                thinwall_dwell_s=500.0,
            )
        )

    for key in PROCESS_PRESETS:
        p = apply_preset_to_part(
            PartConfig(part_id=1, geometry_source="cli", cli_file_path="a.cli"),
            key,
            time_decimal_places=3,
        )
        validate_part_config(p, time_decimal_places=3)

    assert _format_wait_csv([0.00005], 1, decimals=6) == "0.00005"

    bad_neg_zero = tmp_path / "neg_zero.txt"
    bad_neg_zero.write_text("-0.000 0.000 1.000 0.000 100.000 500.000 0.000000 0.000000\n", encoding="utf-8")
    assert not audit_single_layer_file(str(bad_neg_zero)).passed

    bad_sci = tmp_path / "sci.txt"
    bad_sci.write_text("0.000 0.000 0.000 0.000 100.000 1e-5 0.000000 0.000000\n", encoding="utf-8")
    assert not audit_single_layer_file(str(bad_sci)).passed

    bad_zero_pwr_spot = tmp_path / "zero_pwr_spot.txt"
    bad_zero_pwr_spot.write_text("0.000 0.000 0.000 0.000 0.000 0.002000 0.000000 0.000000\n", encoding="utf-8")
    assert not audit_single_layer_file(str(bad_zero_pwr_spot), pure_scan_mode="full_line").passed

    # Compile minimal project then test corrupt manifest.json & orphan layer detection
    p_rect = PartConfig(part_id=1, geometry_source="rect", sample_size_x_mm=4.0, sample_size_y_mm=4.0, layer_start=1, layer_end=1)
    csv_p = serialize_project_csv(GlobalConfig(40.0, 40.0), [p_rect], str(tmp_path / "ok.csv"))
    proj_dir = Path(compile_project_from_csv(csv_p, str(tmp_path / "out"), project_name="OkProj")["project_dir"])
    assert audit_project_directory(str(proj_dir), write_report=False).passed

    orphan = proj_dir / "laser1" / "laser_1_part_1_layer_99.txt"
    orphan.write_text("0.000 0.000 1.000 0.000 100.000 500.000 0.000000 0.000000\n", encoding="utf-8")
    assert not audit_project_directory(str(proj_dir), write_report=False).passed
    orphan.unlink()

    (proj_dir / "manifest.json").write_text("{broken json", encoding="utf-8")
    assert not audit_project_directory(str(proj_dir), write_report=False).passed


def test_cli_topology_and_supported_first_entity_downskin() -> None:
    with pytest.raises(ValueError):
        parse_header_bytes(b"$$HEADERSTART\n$$ASCII\n$$UNITS/nan\n$$HEADEREND\n")
    with pytest.raises(ValueError):
        parse_ascii_layer_payload("$$POLYLINE/1,1,4,0,0,1,0\n", 1.0)

    outer = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0), (0.0, 0.0)]
    hole = [(2.0, 2.0), (8.0, 2.0), (8.0, 8.0), (2.0, 8.0), (2.0, 2.0)]
    mp_dup = reconstruct_multipolygon([outer, outer, hole])
    assert math.isclose(mp_dup.area, 64.0, abs_tol=1e-3)

    near_outer = [(0.0, 0.0), (9.9998, 0.0), (9.9998, 9.9998), (0.0, 9.9998), (0.0, 0.0)]
    mp_near = reconstruct_multipolygon([outer, near_outer])
    assert math.isclose(mp_near.area, 100.0, abs_tol=0.05)

    class _MemWin:
        def __init__(self, slices: dict[int, MultiPolygon]) -> None:
            self._slices = slices
            self.layer_spans = {k: True for k in slices}

        def advance_to(self, *args) -> None:
            return None

        def get_slice(self, lyr: int) -> MultiPolygon:
            return self._slices.get(lyr, MultiPolygon())

        def get_support_slice(self, lyr: int) -> MultiPolygon:
            return MultiPolygon()

        def get_open_support_buffer(self, lyr: int) -> MultiPolygon:
            return MultiPolygon()

    ent_win = _MemWin({2: MultiPolygon([box(-5.0, -5.0, 5.0, 5.0)])})
    sup_win = _MemWin({1: MultiPolygon([box(-1.0, -1.0, 1.0, 1.0)])})
    cfg = PartConfig(
        part_id=1, geometry_source="cli", switch_adaptive_zoning=1,
        downskin_layers=1, upskin_layers=0, overhang_angle_threshold_deg=45.0,
        min_skin_width_mm=0.15, line_offset_hatch_mm=0.3,
    )
    _, zones = classify_layer_zones(ent_win, cfg, layer_num=2, effective_thickness_um=[30.0, 30.0], support_window=sup_win)
    assert not zones.downskin.is_empty and zones.downskin.area > 50.0


def test_planner_replan_optimizer_thinwall_spiral_and_metrics(tmp_path: Path) -> None:
    # 1) full_spot + thinwall ROI target_strategy="keep" => 0 line vectors
    spot_cfg = PartConfig(
        part_id=1, geometry_source="cli", melt_strategy=3, pure_scan_mode="full_spot",
        thinwall_strategy="medial", spot_offset_x_mm=0.25, spot_offset_y_mm=0.25,
        spot_dwell_time_s=[0.002], min_spot_dwell_s=0.00005,
    )
    tw_rule = RegionStrategyRule(part_id=1, layer_start=1, layer_end=1, target_strategy="keep", zones=["thinwall"])
    tw_vecs = plan_region_override_vectors(
        MultiPolygon([box(-1.0, -0.15, 1.0, 0.15)]), spot_cfg, tw_rule, 0, layer_num=1, zone="thinwall"
    )
    assert tw_vecs and all(v.is_spot for v in tw_vecs)

    # 2) region_replan spiral_in on downskin locks sequence (no reversal)
    ds_cfg = PartConfig(
        part_id=1, geometry_source="cli", melt_strategy=1, line_offset_hatch_mm=0.3,
        switch_contour=0, switch_tsp_sort=1, switch_upwind_sort=1,
    )
    sp_rule = RegionStrategyRule(part_id=1, layer_start=1, layer_end=1, target_strategy="spiral_in", zones=["downskin"])
    ds_vecs = plan_region_override_vectors(
        MultiPolygon([box(-3.0, -3.0, 3.0, 3.0)]), ds_cfg, sp_rule, 0, layer_num=1, zone="downskin"
    )
    assert ds_vecs
    assert math.hypot(ds_vecs[0].x1, ds_vecs[0].y1) > math.hypot(ds_vecs[-1].x2, ds_vecs[-1].y2)

    # 3) switch_upwind_sort=0 keeps Round 1 before Round 2
    mr_cfg = PartConfig(part_id=1, melt_strategy=1, switch_upwind_sort=0, switch_tsp_sort=1, wait_after_round_s=0.01)
    mr_vecs = [
        ScanVector(0.0, 0.0, 1.0, 0.0, 100.0, 500.0, zone="core", island_id=1, round_id=1),
        ScanVector(0.0, 1.0, 1.0, 1.0, 100.0, 500.0, after_wait_s=0.01, zone="core", island_id=1, round_id=2),
    ]
    opt_mr = optimize_scan_path(mr_vecs, mr_cfg)
    assert [v.round_id for v in opt_mr] == [1, 2]

    # 4) Compact Y-junction thin wall not pruned to empty
    y_poly = MultiPolygon([
        Polygon([
            (-0.12, -0.45), (0.12, -0.45), (0.12, -0.05),
            (0.45, 0.30), (0.28, 0.45), (0.0, 0.12),
            (-0.28, 0.45), (-0.45, 0.30), (-0.12, -0.05),
        ])
    ])
    y_cfg = PartConfig(
        part_id=1, geometry_source="cli", pure_scan_mode="full_line",
        thinwall_threshold_mm=0.25, beam_compensation_mm=0.02, short_vec_min_len_mm=0.02,
    )
    assert len(plan_thin_wall_zone(y_poly, y_cfg, layer_num=1)) > 0

    # 5) Even-width rect spiral has no consecutive anti-parallel backtracking
    r_cfg = PartConfig(
        part_id=1, geometry_source="rect", sample_size_x_mm=4.0, sample_size_y_mm=4.0,
        line_offset_hatch_mm=0.4, switch_contour=0, switch_interlayer_rotate=0,
    )
    r_vecs = plan_rect_spiral_hatch(r_cfg, layer_num=1)
    for a, b in zip(r_vecs, r_vecs[1:]):
        if a.length_mm > 1e-6 and b.length_mm > 1e-6:
            dot = ((a.x2 - a.x1) * (b.x2 - b.x1) + (a.y2 - a.y1) * (b.y2 - b.y1)) / (a.length_mm * b.length_mm)
            assert dot > -0.99

    # 6) discretize_vectors_to_spots preserves per-vector wait only on last sample
    src_line = ScanVector(0.0, 0.0, 2.0, 0.0, 100.0, 500.0, before_wait_s=0.01, after_wait_s=0.05, zone="support")
    sp_cfg = PartConfig(part_id=1, spot_offset_x_mm=0.5, spot_order_x=1, wait_before_melt_s=0.0, wait_after_melt_s=0.0)
    spots = discretize_vectors_to_spots([src_line], sp_cfg, layer_num=1)
    assert len(spots) >= 4
    assert spots[0].before_wait_s == 0.01 and all(s.before_wait_s == 0.0 for s in spots[1:])
    assert spots[-1].after_wait_s == 0.05 and all(s.after_wait_s == 0.0 for s in spots[:-1])

    # 7) metrics dt_eff does not double-count prev.after_wait_s
    # Two anti-parallel 0.2mm lines @ 500 mm/s (melt=0.0004s), gap=0.1mm @ 2500mm/s (jump=0.00004s), prev.after_wait=0.001s
    # True dt_eff = 0.00144s < 0.002s (risk=1); double-counted would be 0.00244s >= 0.002s (risk=0)!
    m_proj = tmp_path / "metrics_proj"
    (m_proj / "laser1").mkdir(parents=True)
    (m_proj / "layer_setting.txt").write_text(
        "total_layer_number\n1\n\nlayer_thickness (um)\n30\n\n"
        "wait_time_before_melt_laser1 (second)\n0\n\n"
        "wait_time_after_melt_laser1 (second)\n0\n",
        encoding="utf-8",
    )
    (m_proj / "laser1" / "laser_1_position.txt").write_text(
        "part_number\n1\n\npart_position_x (mm)\n0\n\npart_position_y (mm)\n0\n\n"
        "layer_number_start\n1\n\nlayer_number_end\n1\n",
        encoding="utf-8",
    )
    (m_proj / "laser1" / "laser_1_part_1_layer_1.txt").write_text(
        "0.000 0.000 0.200 0.000 100.000 500.000 0.000000 0.001000\n"
        "0.200 0.100 0.000 0.100 100.000 500.000 0.000000 0.000000\n",
        encoding="utf-8",
    )
    m = evaluate_compiled_project(str(m_proj), thermal_relax_time_s=0.002, save_outputs=False)
    assert m.short_turn_risk_count == 1


def test_transactions_immutable_snapshot_rules_persist_and_brackets(tmp_path: Path) -> None:
    bracket_root = tmp_path / "out_[1]"
    cli_path = _write_cli(
        tmp_path / "box_[1].cli",
        {
            0.03: [(1, 1, [(-4.0, -4.0), (4.0, -4.0), (4.0, 4.0), (-4.0, 4.0), (-4.0, -4.0)])],
            0.06: [(1, 1, [(-4.0, -4.0), (4.0, -4.0), (4.0, 4.0), (-4.0, 4.0), (-4.0, -4.0)])],
        },
    )
    ext_rules_path = tmp_path / "ext_rules.json"
    ext_rules = OverrideRuleSet(
        roi_rules=[RoiOverrideRule(part_id=1, layer_start=1, layer_end=1, xmin_mm=-5.0, xmax_mm=5.0, ymin_mm=-5.0, ymax_mm=5.0, power_w=111.0)]
    )
    save_override_ruleset(ext_rules, str(ext_rules_path))

    p = PartConfig(
        part_id=1, geometry_source="cli", cli_file_path=cli_path,
        melt_strategy=1, pure_scan_mode="full_line", line_offset_hatch_mm=0.5,
        spot_offset_x_mm=0.5, spot_offset_y_mm=0.5, spot_dwell_time_s=[0.002],
        override_rules_path=str(ext_rules_path), export_editable_vectors="all",
    )
    cfg_csv = serialize_project_csv(GlobalConfig(40.0, 40.0), [p], str(tmp_path / "proj.csv"))
    res = compile_project_from_csv(cfg_csv, str(bracket_root), project_name="P_[1]")
    proj_dir = Path(res["project_dir"])
    assert res["audit_report"].passed
    assert (proj_dir / "override_rules.json").is_file()

    # Bracket path export & recompile bad CSV leaves live .txt untouched
    exported = export_vectors_from_project(str(proj_dir), generate_visuals=False)
    assert len(exported) == 2
    l1_txt = proj_dir / "laser1" / "laser_1_part_1_layer_1.txt"
    l1_before = l1_txt.read_text(encoding="utf-8")
    bad_csv = proj_dir / "laser1" / "EditableVectors" / "part_1_layer_1_vectors.csv"
    bad_vecs = [ScanVector(0.0, 0.0, 0.0, 0.0, 100.0, 0.002, is_spot=True, vec_id=1, exec_order=1)]
    export_layer_vectors_csv(str(bad_csv), bad_vecs)
    bad_res = recompile_edited_vectors(str(proj_dir), csv_paths=[str(bad_csv)], refresh_visuals=False)
    assert not bad_res["audit_report"].passed
    assert l1_txt.read_text(encoding="utf-8") == l1_before

    # source_config.csv stays immutable after promotion & restores pure_scan_mode on empty rule replan
    snap_path = proj_dir / "source_config.csv"
    snap_before = snap_path.read_bytes()
    l2_txt = proj_dir / "laser1" / "laser_1_part_1_layer_2.txt"
    l2_orig = l2_txt.read_text(encoding="utf-8")
    promote_rs = OverrideRuleSet(
        region_strategy_rules=[
            RegionStrategyRule(part_id=1, layer_start=2, layer_end=2, xmin_mm=-2.0, xmax_mm=2.0, ymin_mm=-2.0, ymax_mm=2.0, target_strategy="spot_hex", dwell_s=0.002)
        ]
    )
    rep_res = replan_project_layers(str(proj_dir), promote_rs)
    assert rep_res["audit_report"].passed and 1 in rep_res["promoted_parts"]
    assert snap_path.read_bytes() == snap_before

    # Phase 2 failure rolls back Phase 1
    l2_before_tx = l2_txt.read_text(encoding="utf-8")
    tx_fail_rs = OverrideRuleSet(
        region_strategy_rules=[
            RegionStrategyRule(part_id=1, layer_start=2, layer_end=2, xmin_mm=-1.0, xmax_mm=1.0, ymin_mm=-1.0, ymax_mm=1.0, target_strategy="line", power_w=123.0)
        ],
        roi_rules=[
            RoiOverrideRule(part_id=1, layer_start=1, layer_end=1, xmin_mm=99.0, xmax_mm=100.0, ymin_mm=99.0, ymax_mm=100.0, power_w=100.0)
        ],
    )
    # Trigger Phase 2 stage error via out-of-bounds vector on layer 1 (direct mock via bad power/dwell or OOB)
    l1_csv = proj_dir / "laser1" / "EditableVectors" / "part_1_layer_1_vectors.csv"
    export_layer_vectors_csv(str(l1_csv), [ScanVector(0.0, 0.0, 1.0, 0.0, 100.0, 500.0, vec_id=1, exec_order=1)])
    tx_fail_rs.roi_rules = [
        RoiOverrideRule(part_id=1, layer_start=1, layer_end=1, xmin_mm=-5.0, xmax_mm=5.0, ymin_mm=-5.0, ymax_mm=5.0, speed_or_dwell=0.0001)
    ]
    # Use a spot vector inside l1_csv to trigger out-of-range dwell (>10s) or restore failure
    export_layer_vectors_csv(str(l1_csv), [ScanVector(0.0, 0.0, 0.0, 0.0, 100.0, 0.002, is_spot=True, vec_id=1, exec_order=1)])
    tx_fail_rs.roi_rules[0].speed_or_dwell = 20.0
    with pytest.raises(ValueError):
        apply_ruleset_to_project(str(proj_dir), tx_fail_rs)
    assert l2_txt.read_text(encoding="utf-8") == l2_before_tx

    # Removing region rule restores full_line in manifest.json and exact original layer 2 txt
    restore_res = replan_project_layers(str(proj_dir), OverrideRuleSet(), target_layers_by_part={1: [2]})
    assert restore_res["audit_report"].passed
    manifest = json.loads((proj_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["parts"]["1"]["pure_scan_mode"] == "full_line"
    assert l2_txt.read_text(encoding="utf-8") == l2_orig


def test_web_security_locks_and_layer_clip_unit(tmp_path: Path) -> None:
    assert _extract_host_port("[::1]junk") == ("", None)
    assert _is_allowed_local_origin("http://127.0.0.1:99999", "127.0.0.1:8000") is False
    assert _is_allowed_local_origin("http://[::ffff:127.0.0.1]:80", "127.0.0.1", "127.0.0.1") is True

    fake_proj = tmp_path / "proj"
    fake_proj.mkdir()
    (fake_proj / "manifest.json").write_text(
        json.dumps({"parts": {"1": {"layer_start": 1, "layer_end": 5}}}),
        encoding="utf-8",
    )
    huge_rule = RegionStrategyRule(part_id=1, layer_start=1, layer_end=1_000_000)
    assert _collect_region_layers([huge_rule], str(fake_proj)) == {1: [1, 2, 3, 4, 5]}

    locks = ProjectLockManager()
    l1 = locks.lock_for(str(fake_proj))
    l2 = locks.lock_for(str(fake_proj / "."))
    assert l1 is l2

    entered = threading.Event()
    release = threading.Event()

    def _holder() -> None:
        with locks.acquire_for(str(fake_proj), timeout=1.0):
            entered.set()
            release.wait(timeout=2.0)

    t = threading.Thread(target=_holder)
    t.start()
    assert entered.wait(timeout=1.0)
    try:
        with pytest.raises(TimeoutError):
            with locks.acquire_for(str(fake_proj), timeout=0.05):
                pass
    finally:
        release.set()
        t.join(timeout=2.0)


def test_source_line_limit_invariant() -> None:
    src_root = Path(__file__).resolve().parent.parent / "src" / "solidifyx"
    over = [
        (str(p), len(p.read_text(encoding="utf-8").splitlines()))
        for p in src_root.rglob("*.py")
        if len(p.read_text(encoding="utf-8").splitlines()) > 600
    ]
    assert not over, f"Files over 600 lines: {over}"
