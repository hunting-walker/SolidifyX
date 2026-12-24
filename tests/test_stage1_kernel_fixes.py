"""Stage 1 核心编译内核、几何拓扑、规划器、校验与 CLI 回归测试。"""

from __future__ import annotations

import json
import math
import struct
from pathlib import Path

import pytest
from shapely.geometry import MultiPolygon, box

from solidifyx.engine.audit import audit_project_directory, audit_single_layer_file
from solidifyx.cli import main as cli_main
from solidifyx.geometry.cli_loader import (
    build_global_z_grid,
    index_cli_file,
    map_index_to_global_layers,
    read_cli_slice,
)
from solidifyx.geometry.cli_topology import clean_polyline_points, reconstruct_multipolygon
from solidifyx.engine.compiler import write_layer_txt
from solidifyx.config.config_validation import parse_layer_selection, validate_global_config, validate_part_config
from solidifyx.config.csv_presets import apply_preset_to_part
from solidifyx.utils.io_utils import (
    atomic_write_text,
    ceil_to_decimals,
    validate_local_path_safe,
    validate_project_name,
)
from solidifyx.models import GlobalConfig, PartConfig, ScanVector
from solidifyx.engine.override_rules import (
    LayerTemplateRule,
    OverrideRuleSet,
    apply_batch_edit_to_vectors,
    apply_ruleset_to_layer,
    apply_ruleset_to_project,
)
from solidifyx.planner.adaptive_layer import plan_single_rect_layer
from solidifyx.planner.contour import extract_contours_and_infill_domain
from solidifyx.planner.hatch_line import plan_partitioned_line_hatch, plan_rect_line_hatch
from solidifyx.planner.hatch_spiral import plan_rect_spiral_hatch
from solidifyx.planner.optimizer import optimize_scan_path
from solidifyx.planner.thermal_control import apply_short_vector_and_thermal_control
from solidifyx.config.project_init import inspect_cli_batch
from solidifyx.engine.vector_io import export_layer_vectors_csv, save_and_audit_editor_layer
from solidifyx.version_info import get_display_version, resolve_display_version


def test_io_utils_security_and_ceil() -> None:
    assert ceil_to_decimals(0.00051, 3) == pytest.approx(0.001)
    assert ceil_to_decimals(0.001, 3) == pytest.approx(0.001)

    with pytest.raises(ValueError):
        validate_project_name("../escape")
    with pytest.raises(ValueError):
        validate_project_name("CON")
    assert validate_project_name("my_proj_01") == "my_proj_01"

    with pytest.raises(ValueError):
        validate_local_path_safe(r"\\server\share\evil.cli")
    assert validate_local_path_safe("a/b.cli", required_exts=(".cli",)).endswith("b.cli")


def test_config_validation_rejects_bad_enums_switches_and_dwell() -> None:
    g = GlobalConfig(visualize_max_dpi=30)
    with pytest.raises(ValueError):
        validate_global_config(g)

    p = PartConfig(part_id=1, geometry_source="rect", melt_strategy=1, scan_speed_hatch_mm_s=0.0)
    with pytest.raises(ValueError):
        validate_part_config(p)

    p_bad_switch = PartConfig(part_id=1, geometry_source="rect", switch_contour=2)
    with pytest.raises(ValueError):
        validate_part_config(p_bad_switch)

    p_bad_dwell = PartConfig(part_id=1, geometry_source="rect", melt_strategy=2, spot_dwell_time_s=[25.0])
    with pytest.raises(ValueError):
        validate_part_config(p_bad_dwell)

    with pytest.raises(ValueError):
        parse_layer_selection("1-2-3", 1, 5)


def test_cli_topology_curved_polyline_and_duplicate_z_merge(tmp_path: Path) -> None:
    # Subtle 1 mm radius arc discretized at 0.2 mm chords must keep intermediate points
    arc = [(math.cos(i * 0.15), math.sin(i * 0.15)) for i in range(12)]
    cleaned = clean_polyline_points(arc, eps_mm=0.001)
    assert len(cleaned) > 4

    # Symmetric bowtie / figure-8 self-intersecting rings repaired without crashing
    ring = [(0.0, 0.0), (2.0, 2.0), (2.0, 0.0), (0.0, 2.0), (0.0, 0.0)]
    mp = reconstruct_multipolygon([ring])
    assert isinstance(mp, MultiPolygon)
    assert mp.area > 1.0

    # Duplicate Z layer merging in CLI
    cli_path = tmp_path / "dup_z.cli"
    cli_path.write_text(
        "\n".join(
            [
                "$$HEADERSTART",
                "$$ASCII",
                "$$UNITS/1.000000",
                "$$VERSION/200",
                "$$HEADEREND",
                "$$GEOMETRYSTART",
                "$$LAYER/0.0300",
                "$$POLYLINE/1,1,5,-2,-2,2,-2,2,2,-2,2,-2,-2",
                "$$LAYER/0.0300",
                "$$POLYLINE/2,1,5,3,-1,5,-1,5,1,3,1,3,-1",
                "$$GEOMETRYEND",
            ]
        ),
        encoding="ascii",
    )
    idx = index_cli_file(str(cli_path))
    zgrid = build_global_z_grid([idx])
    spans = map_index_to_global_layers(idx, zgrid)
    assert len(spans) == 1
    slc = read_cli_slice(idx, spans[1], global_layer=1, shift_xy_mm=(0.0, 0.0))
    assert len(slc.solid_poly.geoms) == 2


def test_binary_cli_truncated_rejected(tmp_path: Path) -> None:
    bad_bin = tmp_path / "bad_bin.cli"
    # Header claiming binary + truncated polyline command 130
    header = b"$$HEADERSTART\n$$BINARY\n$$UNITS/1.000000\n$$HEADEREND\n"
    payload = struct.pack("<H", 130) + struct.pack("<iii", 1, 1, 50)  # truncated points
    bad_bin.write_bytes(header + payload)
    with pytest.raises(ValueError):
        index_cli_file(str(bad_bin))


def test_planners_spiral_bounds_line_waits_and_thermal_control() -> None:
    # Non-square rect spiral must stay strictly within [-hx, hx] x [-hy, hy] across all 4 rotations
    cfg = PartConfig(
        part_id=1, geometry_source="rect", melt_strategy=4,
        sample_size_x_mm=10.0, sample_size_y_mm=4.0, line_offset_hatch_mm=0.5,
        switch_contour=0, switch_interlayer_rotate=1,
    )
    for lyr in range(1, 5):
        vecs = plan_rect_spiral_hatch(cfg, lyr)
        assert vecs
        for v in vecs:
            assert -5.001 <= v.x1 <= 5.001 and -5.001 <= v.x2 <= 5.001
            assert -2.001 <= v.y1 <= 2.001 and -2.001 <= v.y2 <= 2.001

    # Rect zero offset rejected
    with pytest.raises(ValueError):
        plan_rect_line_hatch(PartConfig(part_id=1, line_offset_hatch_mm=0.0), 1)

    # Multi-island line hatch adds wait_after_round_s once per round, not once per island
    mp = MultiPolygon([box(-6, -6, 6, 6)])
    p_isl = PartConfig(
        part_id=1, geometry_source="cli", melt_strategy=1, line_offset_hatch_mm=0.5,
        line_order_hatch=2, wait_after_round_s=0.05, wait_after_melt_s=0.0,
        switch_island_partition=1, island_size_mm=6.0,
    )
    isl_vecs = plan_partitioned_line_hatch(mp, p_isl, layer_num=1)
    round_waits = sum(1 for v in isl_vecs if abs(v.after_wait_s - 0.05) < 1e-6)
    assert round_waits == 2  # round 1 & round 2

    # Optimizer does not touch wait_after_melt_s on single-round zone
    sr_vecs = [
        ScanVector(0, 0, 1, 0, 100, 500, after_wait_s=0.02, zone="core", island_id=1, round_id=1),
        ScanVector(3, 3, 4, 3, 100, 500, after_wait_s=0.02, zone="core", island_id=2, round_id=1),
    ]
    opt_cfg = PartConfig(part_id=1, wait_after_melt_s=0.02, wait_after_round_s=0.02, switch_tsp_sort=1)
    opt_out = optimize_scan_path(sr_vecs, opt_cfg)
    assert all(abs(v.after_wait_s - 0.02) < 1e-6 for v in opt_out)

    # Thermal control Rule A preserves round wait tail when micro-segment dropped; Rule C skips spots
    v_keep = ScanVector(0, 0, 2, 0, 100, 500, after_wait_s=0.0, zone="core", round_id=2)
    v_drop = ScanVector(2, 0, 2.002, 0, 100, 500, after_wait_s=0.05, zone="core", round_id=2)
    tc_cfg = PartConfig(part_id=1, pure_scan_mode="full_line", short_vec_min_len_mm=0.05, wait_after_melt_s=0.0, switch_short_vec_control=1)
    tc_out = apply_short_vector_and_thermal_control([v_keep, v_drop], tc_cfg)
    assert len(tc_out) == 1 and tc_out[0].after_wait_s == pytest.approx(0.05)

    # Rect single layer applies thermal control when enabled
    r_res = plan_single_rect_layer(cfg, 1, time_decimals=3)
    assert r_res.vectors

    # Contour positive overlap cannot exceed net inward offset past beam_compensation
    _, infill = extract_contours_and_infill_domain(mp, PartConfig(part_id=1, switch_contour=1, beam_compensation_mm=0.1, contour_loops=1, contour_spacing_mm=0.05, contour_hatch_overlap_mm=0.5), layer_num=1)
    assert infill.bounds[0] >= -6.0 + 0.1 - 1e-6


def test_compiler_audit_and_override_rules_safety(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    laser1 = proj / "laser1"
    laser1.mkdir(parents=True)
    g = GlobalConfig(time_decimal_places=3, empty_layer_policy="placeholder")
    # full_line empty placeholder emits 0 W line (not spot)
    txt_p = laser1 / "laser_1_part_1_layer_1.txt"
    write_layer_txt(str(txt_p), [], g, pure_scan_mode="full_line")
    rep = audit_single_layer_file(str(txt_p), pure_scan_mode="full_line")
    assert rep.passed and rep.line_vectors == 1 and rep.spot_vectors == 0

    # Scientific notation coordinate rejected in audit
    bad_txt = laser1 / "bad.txt"
    atomic_write_text(str(bad_txt), "0.000 0.000 1e-4 0.000 100.000 500.000 0.000000 0.000000\n")
    assert not audit_single_layer_file(str(bad_txt)).passed

    # bbox_mm in (xmin, ymin, xmax, ymax) order
    v_in = ScanVector(1.0, 4.0, 2.0, 4.0, 100.0, 500.0, vec_id=1)
    v_out = ScanVector(4.0, 1.0, 5.0, 1.0, 100.0, 500.0, vec_id=2)
    rs = OverrideRuleSet(
        template_rules=[
            LayerTemplateRule(
                part_id=1, source_layer=1, target_layer_start=1, target_layer_end=1,
                match_by="bbox", bbox_mm=(0.5, 3.5, 2.5, 4.5), power_w=200.0,
            )
        ]
    )
    hits = apply_ruleset_to_layer([v_in, v_out], 1, 1, rs)
    assert hits == 1 and v_in.power_w == 200.0 and v_out.power_w == 100.0

    # Writing > 10s speed to spot raises ValueError
    spot_vec = ScanVector(0.0, 0.0, 0.0, 0.0, 100.0, 0.002, is_spot=True, vec_id=1)
    with pytest.raises(ValueError):
        apply_batch_edit_to_vectors([spot_vec], [0], speed_mode="set", speed_val=600.0)

    # save_and_audit_editor_layer staging blocks OOB overwrite
    atomic_write_text(str(proj / "layer_setting.txt"), "total_layer_number\n1\n\nlayer_thickness (um)\n30\n\nwait_time_before_melt_laser1 (second)\n0\n\nwait_time_after_melt_laser1 (second)\n0\n")
    atomic_write_text(str(laser1 / "laser_1_position.txt"), "part_number\n1\n\npart_position_x (mm)\n0.000\n\npart_position_y (mm)\n0.000\n\nlayer_number_start\n1\n\nlayer_number_end\n1\n")
    (proj / "manifest.json").write_text(json.dumps({"base_plate_x_mm": 20.0, "base_plate_y_mm": 20.0, "parts": {"1": {"cx_mm": 0.0, "cy_mm": 0.0, "min_spot_dwell_s": 0.001, "pure_scan_mode": "adaptive"}}, "layers": []}), encoding="utf-8")
    before = txt_p.read_text(encoding="utf-8")
    oob_vec = ScanVector(0.0, 0.0, 25.0, 0.0, 100.0, 500.0, vec_id=1, exec_order=1)
    fail_rep = save_and_audit_editor_layer(str(proj), False, "", "", [oob_vec], GlobalConfig(base_plate_x_mm=20.0, base_plate_y_mm=20.0), {1: 0.001}, 1, 1)
    assert not fail_rep.passed and txt_p.read_text(encoding="utf-8") == before

    # Valid edit refreshes manifest.json and audit_report.json
    csv_p = laser1 / "EditableVectors" / "part_1_layer_1_vectors.csv"
    ok_vec = ScanVector(0.0, 0.0, 2.0, 0.0, 120.0, 500.0, vec_id=1, exec_order=1)
    export_layer_vectors_csv(str(csv_p), [ok_vec])
    rs_ok = OverrideRuleSet(template_rules=[LayerTemplateRule(part_id=1, source_layer=1, target_layer_start=1, target_layer_end=1, match_by="vec_id", match_vec_ids=[1], power_w=150.0)])
    out_rules = apply_ruleset_to_project(str(proj), rs_ok)
    assert out_rules["audit_report"].passed
    manifest = json.loads((proj / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["layers"][0]["active_vectors"] == 1
    assert audit_project_directory(str(proj), override_min_spot_dwell_s=0.0001).passed


def test_presets_project_init_version_and_cli(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        apply_preset_to_part(PartConfig(part_id=1), "nonexistent_preset")
    p = PartConfig(part_id=1, core_combine_layers=3, switch_interlayer_rotate=0)
    apply_preset_to_part(p, "honeycomb_spot", time_decimal_places=3)
    assert p.core_combine_layers == 1 and p.switch_interlayer_rotate == 1

    # CLI init auto-recommended plate and duplicate support prevention
    s1 = tmp_path / "part1.cli"
    s2 = tmp_path / "part1_other.cli"
    sup = tmp_path / "part1_support.cli"
    cli_txt = "\n".join(["$$HEADERSTART", "$$ASCII", "$$UNITS/1.000000", "$$HEADEREND", "$$GEOMETRYSTART", "$$LAYER/0.030", "$$POLYLINE/1,1,5,-1,-1,1,-1,1,1,-1,1,-1,-1", "$$GEOMETRYEND"])
    for f in (s1, s2, sup):
        f.write_text(cli_txt, encoding="ascii")
    batch = inspect_cli_batch([str(s1), str(s2), str(sup)])
    claimed = [item["support_cli_file_path"] for item in batch["parts"] if item["support_cli_file_path"]]
    assert len(claimed) == 1

    # version_info
    assert get_display_version() == resolve_display_version()
    # CLI non-zero exit on bad args/missing project
    assert cli_main(["audit", str(tmp_path / "missing")]) == 1
