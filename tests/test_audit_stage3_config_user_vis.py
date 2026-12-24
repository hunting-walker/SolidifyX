"""Stage 3 审计修复回归测试：配置边界校验、预设重置、用户存储锁、CLI、Benchmark 与孔洞绕向。"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest
from matplotlib.path import Path as MplPath
from shapely.geometry import Polygon

from solidifyx.reporting.benchmark_runner import _clone_csv_with_scheme
from solidifyx.cli import main as cli_main
from solidifyx.config.config_validation import validate_global_config, validate_part_config
from solidifyx.config.csv_presets import align_part_dwell_decimals, apply_preset_to_part
from solidifyx.reporting.metrics import evaluate_compiled_project
from solidifyx.models import GlobalConfig, PartConfig
from solidifyx.config.project_init import _apply_quick_overrides, sanitize_project_stem
from solidifyx.user.user_presets import save_user_preset, slugify_preset_name
from solidifyx.user.user_store import configure_user_logging, load_recent_items, load_user_preferences, remove_recent_item
from solidifyx.reporting.visualizer import _polygon_to_path_patch
from solidifyx.reporting.visualizer_ext import render_3d_interactive_html


def test_config_validation_strict_ints_hex_and_thinwall_spots() -> None:
    with pytest.raises(ValueError):
        validate_global_config(GlobalConfig(base_plate_x_mm=True))  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        validate_part_config(PartConfig(part_id=1, line_order_hatch=True))  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        validate_part_config(PartConfig(part_id=1, line_order_hatch=500))
    with pytest.raises(ValueError):
        validate_part_config(PartConfig(part_id=1, melt_strategy=1, line_offset_hatch_mm=0.001))
    with pytest.raises(ValueError):
        validate_part_config(PartConfig(part_id=1, melt_strategy=3, interlayer_offset_x_mm=1.5))
    with pytest.raises(ValueError):
        validate_part_config(
            PartConfig(
                part_id=1, geometry_source="cli", cli_file_path="a.cli",
                switch_adaptive_zoning=1, thinwall_strategy="medial",
                pure_scan_mode="adaptive", thinwall_dwell_s=0.0001,
            ),
            time_decimal_places=3,
        )


def test_preset_full_reset_and_align_bounds() -> None:
    p = PartConfig(part_id=1, geometry_source="cli", cli_file_path="keep.cli", power_contour_w=222.0, switch_support=1)
    apply_preset_to_part(p, "adaptive_line")
    assert p.cli_file_path == "keep.cli"
    assert p.power_contour_w == pytest.approx(100.0)
    assert p.switch_support == 0
    with pytest.raises(ValueError):
        align_part_dwell_decimals(p, 2)


def test_user_presets_and_store_security(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "u_home"
    monkeypatch.setenv("SOLIDIFYX_HOME", str(home))
    assert slugify_preset_name("P+1") != slugify_preset_name("P-1")
    with pytest.raises(ValueError):
        save_user_preset(label="Bad", part_data={"spot_dwell_time_s": [True]})

    home.mkdir(parents=True, exist_ok=True)
    (home / "preferences.json").write_text('{"sidebar_width": NaN}', encoding="utf-8")
    assert load_user_preferences()["sidebar_width"] == 356

    (home / "recent.json").write_text(
        json.dumps({"projects": [{"path": r"\\evil\share\p", "name": "x"}], "csvs": []}),
        encoding="utf-8",
    )
    assert load_recent_items()["projects"] == []
    with pytest.raises(ValueError):
        remove_recent_item("project", r"\\evil\share\p")

    import logging
    log_p = configure_user_logging("WARNING")
    try:
        assert log_p is not None
    finally:
        pkg_logger = logging.getLogger("solidifyx")
        for h in list(pkg_logger.handlers):
            if getattr(h, "_solidifyx_user_log", False):
                pkg_logger.removeHandler(h)
                h.close()


def test_visualizer_hole_winding_is_ccw_outer_cw_hole() -> None:
    # Intentionally CW outer and CCW hole (reversed from matplotlib convention)
    outer_cw = [(0.0, 0.0), (0.0, 10.0), (10.0, 10.0), (10.0, 0.0)]
    hole_ccw = [(2.0, 2.0), (8.0, 2.0), (8.0, 8.0), (2.0, 8.0)]
    poly = Polygon(outer_cw, holes=[hole_ccw])
    patch = _polygon_to_path_patch(poly, facecolor="blue", edgecolor="black", alpha=0.5, linewidth=1.0)
    verts = patch.get_path().vertices
    codes = patch.get_path().codes
    starts = np.where(codes == MplPath.MOVETO)[0]
    ends = np.append(starts[1:], len(verts))

    def signed_area(pts: np.ndarray) -> float:
        x, y = pts[:, 0], pts[:, 1]
        return 0.5 * float(np.sum(x[:-1] * y[1:] - x[1:] * y[:-1]))

    assert signed_area(verts[starts[0]:ends[0]]) > 0.0
    assert signed_area(verts[starts[1]:ends[1]]) < 0.0


def test_cli_project_init_benchmark_and_metrics(tmp_path: Path) -> None:
    assert sanitize_project_stem("CON\x01").startswith("_")
    p = PartConfig(part_id=1, export_editable_vectors="all")
    _apply_quick_overrides(p, {"export_editable_vectors": ""})
    assert p.export_editable_vectors == "0"

    assert cli_main(["audit", str(tmp_path), "--min-dwell", "-1"]) == 1
    assert cli_main(["web", "--port", "99999"]) == 1

    # gb18030 CSV + inline comment reconciliation
    cli_f = tmp_path / "dummy.cli"
    cli_f.write_text("", encoding="utf-8")
    src_csv = tmp_path / "gbk.csv"
    src_csv.write_text(
        "Parts_No,c,1\n"
        "Geometry_source,c,cli\n"
        f"Cli_file_path,c,{cli_f.name}\n"
        "Pure_scan_mode,c,full_line # comment\n"
        "Thinwall_strategy,c,spot\n",
        encoding="gb18030",
    )
    out_csv = tmp_path / "cloned.csv"
    _clone_csv_with_scheme(str(src_csv), str(out_csv), "AdaptiveFull")
    assert "medial" in out_csv.read_text(encoding="utf-8-sig")

    # Metrics excludes zero-power placeholder & HTML handles corrupt manifest
    proj = tmp_path / "proj"
    laser1 = proj / "laser1"
    laser1.mkdir(parents=True)
    (proj / "manifest.json").write_text("{corrupt", encoding="utf-8")
    (proj / "layer_setting.txt").write_text(
        "total_layer_number\n1\nlayer_thickness (um)\n30\n"
        "wait_time_before_melt_laser1 (second)\n0\n"
        "wait_time_after_melt_laser1 (second)\n0\n",
        encoding="utf-8",
    )
    (laser1 / "laser_1_position.txt").write_text(
        "part_number\n1\npart_position_x (mm)\n0\npart_position_y (mm)\n0\n"
        "layer_number_start\n1\nlayer_number_end\n1\n",
        encoding="utf-8",
    )
    (laser1 / "laser_1_part_1_layer_1.txt").write_text(
        "0.000 0.000 0.001 0.000 0.000 1.000 0.000000 0.000000\n",
        encoding="utf-8",
    )
    m = evaluate_compiled_project(str(proj), save_outputs=False)
    assert m.sub_threshold_short_count == 0
    assert math.isfinite(m.energy_cv_pct)
    html_p = Path(render_3d_interactive_html(str(proj)))
    assert html_p.is_file()
