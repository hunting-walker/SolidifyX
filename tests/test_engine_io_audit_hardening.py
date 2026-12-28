"""编译内核 I/O 与协议审计加固测试：模板 CSV、拓扑去重、协议审计、原子事务与路径安全。"""

from __future__ import annotations

import json
import math
import os
import struct
from pathlib import Path
from unittest import mock

import pytest

from solidifyx.engine.audit import _has_at_most_decimals, audit_project_directory, audit_single_layer_file
from solidifyx.geometry.cli_topology import parse_binary_layer_payload, parse_header_bytes, reconstruct_multipolygon
from solidifyx.config.csv_parser import parse_csv_config
from solidifyx.utils.io_utils import atomic_write_json, validate_project_name
from solidifyx.models import quantize_coord_mm
from solidifyx.utils.path_utils import resolve_path_against_csv, select_mode_thickness_um
from solidifyx.engine.pipeline import compile_project_from_csv
from solidifyx.utils.tx_utils import FileRollbackGuard
from solidifyx.engine.vector_io import _clean_float, load_edited_vectors_csv, refresh_manifest_layer_summaries


def test_template_csv_parses_cleanly() -> None:
    tpl = Path(__file__).resolve().parents[1] / "templates" / "SolidifyX_v2.0_Template.csv"
    _, parts = parse_csv_config(str(tpl))
    assert len(parts) == 2
    assert parts[0].scan_speed_hatch_mm_s == pytest.approx(600.0)
    assert parts[1].spot_dwell_time_s == [pytest.approx(0.002)]


def test_reconstruct_multipolygon_dedups_smaller_duplicate_hole() -> None:
    outer = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]
    hole = [(2.0, 2.0), (8.0, 2.0), (8.0, 8.0), (2.0, 8.0)]
    mp = reconstruct_multipolygon([outer, hole, hole])
    assert mp.area == pytest.approx(64.0, abs=1e-4)
    assert len(mp.geoms) == 1
    assert len(mp.geoms[0].interiors) == 1


def test_parse_header_bytes_case_insensitive_and_whitespace() -> None:
    raw = b"$$HEADERSTART\r\n$$BINARY\r\n$$UNITS/1.0\r\n$$headerend \t\r\n\x7f\x00"
    is_bin, units, off = parse_header_bytes(raw)
    assert is_bin is True
    assert units == pytest.approx(1.0)
    assert raw[off:] == b"\x7f\x00"


def test_parse_binary_layer_payload_rejects_post_scale_inf() -> None:
    payload = struct.pack("<Hiii2f", 130, 1, 1, 1, 1e30, 0.0)
    with pytest.raises(ValueError, match="NaN|Inf"):
        parse_binary_layer_payload(payload, units_mm=1e300)


def test_quantize_coord_mm_rejects_non_finite() -> None:
    for bad in (math.nan, math.inf, -math.inf):
        with pytest.raises(ValueError):
            quantize_coord_mm(bad)


def test_audit_decimal_regex_strict() -> None:
    assert _has_at_most_decimals("0.000", 3)
    assert _has_at_most_decimals("-1.234", 3)
    assert not _has_at_most_decimals("+1.0", 3)
    assert not _has_at_most_decimals("1_000.0", 3)
    assert not _has_at_most_decimals("-0.000", 3)
    assert not _has_at_most_decimals("1e-3", 3)
    assert not _has_at_most_decimals("١.٢", 3)


def test_audit_time_decimals_and_malformed_metadata(tmp_path: Path) -> None:
    txt = tmp_path / "laser_1_part_1_layer_1.txt"
    txt.write_text("0.000 0.000 0.000 0.000 100.000 0.001234 0.0000 0.0000\n", encoding="utf-8")
    assert audit_single_layer_file(str(txt), time_decimal_places=6).passed
    assert not audit_single_layer_file(str(txt), time_decimal_places=4).passed

    proj = tmp_path / "proj"
    laser1 = proj / "laser1"
    laser1.mkdir(parents=True)
    (proj / "layer_setting.txt").write_text(
        "total_layer_number\n1\nlayer_thickness (um)\n30\n"
        "wait_time_before_melt_laser1 (second)\n0\n"
        "wait_time_after_melt_laser1 (second)\n0\n",
        encoding="utf-8",
    )
    (laser1 / "laser_1_position.txt").write_text(
        "part_number\n1\npart_position_x (mm)\nnan\npart_position_y (mm)\n0\n"
        "layer_number_start\n1\nlayer_number_end\n1\n",
        encoding="utf-8",
    )
    (proj / "manifest.json").write_text(
        json.dumps({"parts": ["not-a-dict"], "time_decimal_places": 9}),
        encoding="utf-8",
    )
    rep = audit_project_directory(str(proj), override_min_spot_dwell_s=math.nan, write_report=False)
    assert not rep.passed
    assert any("NaN" in e or "Inf" in e for e in rep.errors)


def test_rollback_guard_continues_on_error_and_preserves_original_exc(tmp_path: Path) -> None:
    f1 = tmp_path / "a.txt"
    f2 = tmp_path / "b.txt"
    f3 = tmp_path / "new.txt"
    f1.write_text("orig1", encoding="utf-8")
    f2.write_text("orig2", encoding="utf-8")

    real_replace = os.replace
    calls = {"n": 0}

    def flaky_replace(src: str, dst: str) -> None:
        calls["n"] += 1
        if Path(dst) == f2:
            raise OSError("simulated restore failure")
        real_replace(src, dst)

    with mock.patch("solidifyx.utils.tx_utils.os.replace", side_effect=flaky_replace):
        with pytest.raises(RuntimeError, match="original boom"):
            with FileRollbackGuard("test") as g:
                g.backup(str(f1))
                g.backup(str(f2))
                g.backup(str(f3))
                f1.write_text("mod1", encoding="utf-8")
                f2.write_text("mod2", encoding="utf-8")
                f3.write_text("created", encoding="utf-8")
                raise RuntimeError("original boom")

    assert f1.read_text(encoding="utf-8") == "orig1"
    assert not f3.exists()


def test_io_and_path_utils_hardening(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        atomic_write_json(str(tmp_path / "bad.json"), {"x": math.nan})
    with pytest.raises(ValueError):
        validate_project_name("proj\x7fname")

    csv_path = tmp_path / "cfg.csv"
    csv_path.write_text("", encoding="utf-8")
    for bad in ("C:foo.cli", r"\\server\share\a.cli", "//server/share/a.cli", "a\x00b.cli"):
        with pytest.raises(ValueError):
            resolve_path_against_csv(bad, str(csv_path))

    resolved = resolve_path_against_csv("sub/part.cli", str(csv_path))
    assert Path(resolved) == (tmp_path / "sub" / "part.cli").resolve()
    assert select_mode_thickness_um([math.nan, math.inf, 30.0, 30.0, 40.0]) == pytest.approx(30.0)


def test_vector_io_manifest_relative_dedup_and_clean_float(tmp_path: Path) -> None:
    assert _clean_float(-0.00049, 3, "x") == "0.000"
    proj = tmp_path / "p"
    proj.mkdir()
    ev = proj / "EditableVectors"
    ev.mkdir(parents=True)
    csv_f = ev / "part_1_layer_1_vectors.csv"
    csv_f.write_text("exec_order,enabled,reverse_dir,is_spot,x1_mm,y1_mm,x2_mm,y2_mm,power_w,speed_or_dwell,before_wait_s,after_wait_s\n1,1,0\n", encoding="utf-8")
    with pytest.raises(ValueError, match="缺失列"):
        load_edited_vectors_csv(str(csv_f))

    from solidifyx.engine.vector_io import detect_project_context_from_file
    (proj / "layer_setting.txt").write_text("total_layer_number\n1\n", encoding="utf-8")
    assert detect_project_context_from_file(str(csv_f)) == (str(proj), 1, 1)

    mpath = proj / "manifest.json"
    rel = os.path.join("EditableVectors", "part_1_layer_1_vectors.csv")
    mpath.write_text(json.dumps({"layers": [], "exported_vector_csvs": [rel]}), encoding="utf-8")
    refresh_manifest_layer_summaries(str(proj), [], exported_vector_csvs=[str(csv_f)])
    data = json.loads(mpath.read_text(encoding="utf-8"))
    assert data["exported_vector_csvs"] == [rel]


def test_pipeline_clears_stale_override_rules(tmp_path: Path) -> None:
    csv_cfg = tmp_path / "job.csv"
    csv_cfg.write_text(
        "Base_plate_size_x,x,50\n"
        "Base_plate_size_y,y,50\n"
        "Layer_thickness,t,30\n"
        "Parts_No,p,1\n"
        "Geometry_source,g,rect\n"
        "Sample_size_x,sx,2\n"
        "Sample_size_y,sy,2\n"
        "Part_layer_start,ls,1\n"
        "Part_layer_end,le,1\n"
        "Melt_strategy,ms,1\n"
        "Power_hatch,pw,100\n"
        "Scan_speed_hatch,sp,500\n"
        "Line_offset_hatch,lo,0.2\n"
        "Switch_contour,sc,0\n",
        encoding="utf-8",
    )
    out_root = tmp_path / "out"
    stale_rules = out_root / "job" / "override_rules.json"
    stale_rules.parent.mkdir(parents=True, exist_ok=True)
    stale_rules.write_text("{}", encoding="utf-8")
    res = compile_project_from_csv(str(csv_cfg), str(out_root), project_name="job")
    assert res["audit_report"].passed
    assert not stale_rules.exists()
