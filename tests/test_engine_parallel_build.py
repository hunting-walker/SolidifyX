"""Pass 2 分块多进程并行编译与单进程确定性一致性测试。"""

from __future__ import annotations

import json
import os
from pathlib import Path

from solidifyx.config.csv_serializer import serialize_project_csv
from solidifyx.engine.override_rules import OverrideRuleSet, RoiOverrideRule, save_override_ruleset
from solidifyx.engine.parallel_build import resolve_effective_workers
from solidifyx.engine.pipeline import compile_project_from_csv
from solidifyx.models import GlobalConfig, PartConfig


def _write_28_layer_cli(path: Path) -> str:
    """构造 28 层带内孔与中间悬垂外扩的 ASCII CLI 2.0 测试件。"""
    lines = [
        "$$HEADERSTART",
        "$$ASCII",
        "$$UNITS/1.000000",
        "$$VERSION/200",
        "$$LAYERS/28",
        "$$HEADEREND",
        "$$GEOMETRYSTART",
    ]
    for lyr in range(1, 29):
        z_mm = round(lyr * 0.030, 6)
        x_hi = 4.6 if lyr >= 15 else 4.0
        lines.append(f"$$LAYER/{z_mm:.6f}")
        lines.append(f"$$POLYLINE/1,1,5,-4.0,-2.0,{x_hi},-2.0,{x_hi},2.0,-4.0,2.0,-4.0,-2.0")
        lines.append("$$POLYLINE/2,0,5,-1.2,-0.8,-1.2,0.8,1.2,0.8,1.2,-0.8,-1.2,-0.8")
    lines.append("$$GEOMETRYEND")
    path.write_text("\n".join(lines) + "\n", encoding="ascii")
    return str(path)


def test_resolve_effective_workers_thresholds() -> None:
    assert resolve_effective_workers(None, total_layer_tasks=10, generate_visuals=False) == 1
    assert resolve_effective_workers(None, total_layer_tasks=30, generate_visuals=True) == 1
    assert resolve_effective_workers(1, total_layer_tasks=30, generate_visuals=False) == 1
    assert resolve_effective_workers(2, total_layer_tasks=10, generate_visuals=False) == 2
    assert resolve_effective_workers(8, total_layer_tasks=4, generate_visuals=False) == 4


def test_parallel_pass2_matches_serial_byte_for_byte(tmp_path: Path) -> None:
    cli_path = _write_28_layer_cli(tmp_path / "tall_holed.cli")
    rules_path = save_override_ruleset(
        OverrideRuleSet(
            roi_rules=[
                RoiOverrideRule(
                    part_id=1, layer_start=10, layer_end=18,
                    xmin_mm=-3.0, xmax_mm=3.0, ymin_mm=-1.5, ymax_mm=1.5,
                    power_w=133.5, note="parallel roi",
                )
            ]
        ),
        str(tmp_path / "rules.json"),
    )
    cfg_csv = serialize_project_csv(
        GlobalConfig(base_plate_x_mm=60.0, base_plate_y_mm=60.0),
        [
            PartConfig(
                part_id=1,
                geometry_source="cli",
                cli_file_path=cli_path,
                coordinate_mode="keep_magics",
                line_offset_hatch_mm=0.45,
                switch_adaptive_zoning=1,
                switch_monotone_decomp=1,
                switch_tsp_sort=1,
                switch_upwind_sort=1,
                export_editable_vectors="1,14,28",
                override_rules_path=rules_path,
            )
        ],
        str(tmp_path / "tall_cfg.csv"),
    )

    serial_res = compile_project_from_csv(cfg_csv, str(tmp_path / "out_s"), project_name="Tall", max_workers=1)
    par_res = compile_project_from_csv(cfg_csv, str(tmp_path / "out_p"), project_name="Tall", max_workers=2)
    assert serial_res["audit_report"].passed is True
    assert par_res["audit_report"].passed is True

    s_dir = Path(serial_res["project_dir"])
    p_dir = Path(par_res["project_dir"])

    s_laser_files = sorted(f.name for f in (s_dir / "laser1").iterdir())
    p_laser_files = sorted(f.name for f in (p_dir / "laser1").iterdir())
    assert s_laser_files == p_laser_files
    assert not any((p_dir / "laser1" / n).is_dir() for n in p_laser_files)
    for fname in s_laser_files:
        assert (s_dir / "laser1" / fname).read_bytes() == (p_dir / "laser1" / fname).read_bytes(), f"Mismatch: {fname}"

    s_csvs = sorted(f.name for f in (s_dir / "EditableVectors").iterdir())
    p_csvs = sorted(f.name for f in (p_dir / "EditableVectors").iterdir())
    assert s_csvs == p_csvs == [
        "part_1_layer_14_vectors.csv",
        "part_1_layer_1_vectors.csv",
        "part_1_layer_28_vectors.csv",
    ]
    for fname in s_csvs:
        assert (s_dir / "EditableVectors" / fname).read_bytes() == (p_dir / "EditableVectors" / fname).read_bytes()

    s_manifest = json.loads((s_dir / "manifest.json").read_text(encoding="utf-8"))
    p_manifest = json.loads((p_dir / "manifest.json").read_text(encoding="utf-8"))
    assert s_manifest == p_manifest

    s_audit = json.loads((s_dir / "audit_report.json").read_text(encoding="utf-8"))
    p_audit = json.loads((p_dir / "audit_report.json").read_text(encoding="utf-8"))
    assert s_audit == p_audit
