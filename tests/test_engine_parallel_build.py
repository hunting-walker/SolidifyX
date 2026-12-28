"""Pass 2 分块多进程并行编译与单进程确定性一致性测试。"""

from __future__ import annotations

from concurrent.futures import Future
import json
import os
from pathlib import Path

import pytest

from solidifyx.config.csv_serializer import serialize_project_csv
from solidifyx.engine import parallel_build as pb_mod
from solidifyx.engine.override_rules import (
    LayerTemplateRule,
    OverrideRuleSet,
    RegionStrategyRule,
    RoiOverrideRule,
    load_override_ruleset,
    save_override_ruleset,
)
from solidifyx.engine.parallel_build import estimate_pass2_work_units, resolve_effective_workers
from solidifyx.engine.pipeline import compile_project_from_csv
from solidifyx.models import GlobalConfig, PartConfig, ScanVector
from solidifyx.planner.optimizer import optimize_scan_path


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

    # Windows auto mode avoids spawn overhead on light builds and scales smoothly on dense builds
    assert resolve_effective_workers(None, total_layer_tasks=60, generate_visuals=False, estimated_work_units=30_000.0, is_windows=True) == 1
    assert resolve_effective_workers(None, total_layer_tasks=60, generate_visuals=False, is_windows=True) == 1
    assert resolve_effective_workers(None, total_layer_tasks=120, generate_visuals=False, estimated_work_units=130_000.0, is_windows=True) == min(os.cpu_count() or 1, 4)
    assert resolve_effective_workers(None, total_layer_tasks=240, generate_visuals=False, estimated_work_units=240_000.0, is_windows=True) == min(os.cpu_count() or 1, 6)
    assert resolve_effective_workers(None, total_layer_tasks=240, generate_visuals=False, estimated_work_units=400_000.0, is_windows=True) == min(os.cpu_count() or 1, 8)
    assert resolve_effective_workers(None, total_layer_tasks=20, generate_visuals=False, estimated_work_units=400_000.0, is_windows=True) <= 5

    # POSIX auto mode uses lower threshold
    assert resolve_effective_workers(None, total_layer_tasks=30, generate_visuals=False, estimated_work_units=30_000.0, is_windows=False) >= min(os.cpu_count() or 1, 2)
    assert resolve_effective_workers(None, total_layer_tasks=30, generate_visuals=False, is_windows=False) >= min(os.cpu_count() or 1, 2)

    # Workload estimator scales monotonically with layers & inversely with hatch spacing, and handles spot/empty footprints
    from types import SimpleNamespace
    from shapely.geometry import box

    pl_small = SimpleNamespace(layer_start=1, layer_end=10, global_footprint=box(0, 0, 10, 10))
    pl_big = SimpleNamespace(layer_start=1, layer_end=40, global_footprint=box(0, 0, 10, 10))
    pl_empty = SimpleNamespace(layer_start=1, layer_end=5, global_footprint=box(0, 0, 0, 0))
    p_coarse = PartConfig(part_id=1, line_offset_hatch_mm=0.22)
    p_fine = PartConfig(part_id=1, line_offset_hatch_mm=0.10)
    p_spot = PartConfig(part_id=1, pure_scan_mode="full_spot", spot_offset_x_mm=0.1, spot_offset_y_mm=0.1)

    w_small = estimate_pass2_work_units([p_coarse], [pl_small])
    w_big = estimate_pass2_work_units([p_coarse], [pl_big])
    w_fine = estimate_pass2_work_units([p_fine], [pl_big])
    w_spot = estimate_pass2_work_units([p_spot], [pl_small])
    w_empty = estimate_pass2_work_units([p_coarse], [pl_empty])
    assert 0 < w_small < w_big < w_fine
    assert w_spot > w_small
    assert w_empty == 250.0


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


def _write_10_layer_cli(path: Path, x_off: float = 0.0, y_off: float = 0.0, half_w: float = 3.0) -> str:
    lines = [
        "$$HEADERSTART",
        "$$ASCII",
        "$$UNITS/1.000000",
        "$$VERSION/200",
        "$$LAYERS/10",
        "$$HEADEREND",
        "$$GEOMETRYSTART",
    ]
    for lyr in range(1, 11):
        z_mm = round(lyr * 0.030, 6)
        x0, x1 = x_off - half_w, x_off + half_w
        y0, y1 = y_off - 2.0, y_off + 2.0
        lines.append(f"$$LAYER/{z_mm:.6f}")
        lines.append(f"$$POLYLINE/1,1,5,{x0},{y0},{x1},{y0},{x1},{y1},{x0},{y1},{x0},{y0}")
    lines.append("$$GEOMETRYEND")
    path.write_text("\n".join(lines) + "\n", encoding="ascii")
    return str(path)


def test_legacy_override_rules_reverse_dir_migration(tmp_path: Path) -> None:
    rules_file = tmp_path / "override_rules.json"
    rules_file.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "roi_rules": [
                    {
                        "part_id": 1,
                        "layer_start": 1,
                        "layer_end": 5,
                        "xmin_mm": -1.0,
                        "xmax_mm": 1.0,
                        "ymin_mm": -1.0,
                        "ymax_mm": 1.0,
                        "direction_mode": "keep",
                        "reverse_dir": True,
                    }
                ],
                "template_rules": [
                    {
                        "part_id": 1,
                        "source_layer": 1,
                        "target_layer_start": 2,
                        "target_layer_end": 4,
                        "direction_mode": "keep",
                        "reverse_dir": False,
                    }
                ],
                "region_strategy_rules": [],
            }
        ),
        encoding="utf-8",
    )
    loaded = load_override_ruleset(str(rules_file))
    assert len(loaded.roi_rules) == 1
    assert loaded.roi_rules[0].direction_mode == "reverse"
    assert len(loaded.template_rules) == 1
    assert loaded.template_rules[0].direction_mode == "keep"

    bad_file = tmp_path / "bad_rules.json"
    bad_file.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "roi_rules": [
                    {
                        "part_id": 1,
                        "layer_start": 1,
                        "layer_end": 2,
                        "xmin_mm": 0.0,
                        "xmax_mm": 1.0,
                        "ymin_mm": 0.0,
                        "ymax_mm": 1.0,
                        "unknown_legacy_field": 123,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="ROI 规则字段非法"):
        load_override_ruleset(str(bad_file))


def test_parallel_worker_runtime_error_not_swallowed_and_pool_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cfg_csv = serialize_project_csv(
        GlobalConfig(base_plate_x_mm=60.0, base_plate_y_mm=60.0),
        [
            PartConfig(
                part_id=1,
                geometry_source="rect",
                sample_size_x_mm=4.0,
                sample_size_y_mm=4.0,
                layer_start=1,
                layer_end=10,
                line_offset_hatch_mm=0.8,
            )
        ],
        str(tmp_path / "cfg_fb.csv"),
    )

    real_pool = pb_mod.ProcessPoolExecutor

    def _deny_pool(*args, **kwargs):
        raise PermissionError("sandbox forbids CreateProcess")

    monkeypatch.setattr(pb_mod, "ProcessPoolExecutor", _deny_pool)
    fb_res = compile_project_from_csv(cfg_csv, str(tmp_path / "out_fb"), project_name="FB", max_workers=2)
    assert fb_res["audit_report"].passed is True

    monkeypatch.setattr(pb_mod, "ProcessPoolExecutor", real_pool)

    # Simulate a runtime OSError raised by a worker future AFTER pool submission.
    # It must NOT be swallowed by the startup fallback handler or reset progress.
    progress_seen: list[int] = []

    class _FakeFailingPool:
        def __init__(self, max_workers: int):
            self.shutdown_calls: list[tuple[bool, bool]] = []

        def submit(self, fn, task):
            fut: Future = Future()
            if task.layer_nums[0] == 1:
                fut.set_result(pb_mod._execute_layer_chunk(task))
            else:
                fut.set_exception(OSError("simulated disk full"))
            return fut

        def shutdown(self, wait: bool = True, *, cancel_futures: bool = False):
            self.shutdown_calls.append((wait, cancel_futures))

    fake_pool_holder: list[_FakeFailingPool] = []

    def _make_fake_pool(max_workers: int):
        inst = _FakeFailingPool(max_workers)
        fake_pool_holder.append(inst)
        return inst

    monkeypatch.setattr(pb_mod, "ProcessPoolExecutor", _make_fake_pool)
    with pytest.raises(OSError, match="simulated disk full"):
        compile_project_from_csv(
            cfg_csv,
            str(tmp_path / "out_err"),
            project_name="Err",
            max_workers=2,
            on_progress=lambda ev: progress_seen.append(int(ev["done_layers"])) if ev.get("event") == "layer" else None,
        )
    assert fake_pool_holder and fake_pool_holder[0].shutdown_calls == [(True, True)]


def test_parallel_multipart_support_core_combine_and_progress(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cli_path = _write_10_layer_cli(tmp_path / "part1.cli", x_off=0.0, y_off=0.0, half_w=3.0)
    sup_path = _write_10_layer_cli(tmp_path / "part1_sup.cli", x_off=0.0, y_off=0.0, half_w=1.2)
    rules_path = save_override_ruleset(
        OverrideRuleSet(
            region_strategy_rules=[
                RegionStrategyRule(
                    part_id=1,
                    layer_start=2,
                    layer_end=6,
                    xmin_mm=-2.0,
                    xmax_mm=2.0,
                    ymin_mm=-1.0,
                    ymax_mm=1.0,
                    target_strategy="line",
                    angle_mode="absolute",
                    angle_deg=45.0,
                    note="parallel region",
                )
            ],
            template_rules=[
                LayerTemplateRule(
                    part_id=2,
                    source_layer=1,
                    target_layer_start=2,
                    target_layer_end=5,
                    match_by="zone",
                    match_zone="core",
                    power_w=155.0,
                )
            ],
        ),
        str(tmp_path / "mp_rules.json"),
    )
    cfg_csv = serialize_project_csv(
        GlobalConfig(base_plate_x_mm=80.0, base_plate_y_mm=80.0),
        [
            PartConfig(
                part_id=1,
                geometry_source="cli",
                cli_file_path=cli_path,
                support_cli_file_path=sup_path,
                cx_mm=-15.0,
                cy_mm=0.0,
                line_offset_hatch_mm=0.6,
                core_combine_layers=2,
                switch_adaptive_zoning=1,
                export_editable_vectors="1,4,10",
                override_rules_path=rules_path,
            ),
            PartConfig(
                part_id=2,
                geometry_source="rect",
                sample_size_x_mm=5.0,
                sample_size_y_mm=5.0,
                layer_start=1,
                layer_end=10,
                cx_mm=15.0,
                cy_mm=0.0,
                line_offset_hatch_mm=0.6,
                export_editable_vectors="1,5,10",
                override_rules_path=rules_path,
            ),
        ],
        str(tmp_path / "mp_cfg.csv"),
    )

    real_pool = pb_mod.ProcessPoolExecutor
    pool_invocations = 0

    def _spy_pool(*args, **kwargs):
        nonlocal pool_invocations
        pool_invocations += 1
        return real_pool(*args, **kwargs)

    monkeypatch.setattr(pb_mod, "ProcessPoolExecutor", _spy_pool)
    done_seq: list[int] = []

    serial_res = compile_project_from_csv(cfg_csv, str(tmp_path / "mp_s"), project_name="MP", max_workers=1)
    par_res = compile_project_from_csv(
        cfg_csv,
        str(tmp_path / "mp_p"),
        project_name="MP",
        max_workers=2,
        on_progress=lambda ev: done_seq.append(int(ev["done_layers"])) if ev.get("event") == "layer" else None,
    )
    assert serial_res["audit_report"].passed is True
    assert par_res["audit_report"].passed is True
    assert pool_invocations == 1
    assert done_seq == list(range(1, 21))

    s_dir = Path(serial_res["project_dir"])
    p_dir = Path(par_res["project_dir"])
    s_laser = sorted(f.name for f in (s_dir / "laser1").iterdir())
    p_laser = sorted(f.name for f in (p_dir / "laser1").iterdir())
    assert s_laser == p_laser
    for fname in s_laser:
        assert (s_dir / "laser1" / fname).read_bytes() == (p_dir / "laser1" / fname).read_bytes()
    assert json.loads((s_dir / "manifest.json").read_text(encoding="utf-8")) == json.loads(
        (p_dir / "manifest.json").read_text(encoding="utf-8")
    )


def test_rebuild_cleans_legacy_laser1_subdirs_and_stale_audit(tmp_path: Path) -> None:
    cfg_csv = serialize_project_csv(
        GlobalConfig(base_plate_x_mm=40.0, base_plate_y_mm=40.0),
        [
            PartConfig(
                part_id=1,
                geometry_source="rect",
                sample_size_x_mm=3.0,
                sample_size_y_mm=3.0,
                layer_start=1,
                layer_end=2,
                line_offset_hatch_mm=1.0,
            )
        ],
        str(tmp_path / "clean_cfg.csv"),
    )
    out_root = tmp_path / "out"
    proj = out_root / "Clean"
    (proj / "laser1" / "EditableVectors").mkdir(parents=True)
    (proj / "laser1" / "VisualOutput").mkdir(parents=True)
    (proj / "laser1" / "EditableVectors" / "old.csv").write_text("stale", encoding="utf-8")
    (proj / "laser1" / "VisualOutput" / "old.png").write_bytes(b"stale")
    (proj / "audit_report.json").write_text('{"passed": true, "stale": true}', encoding="utf-8")

    res = compile_project_from_csv(cfg_csv, str(out_root), project_name="Clean", max_workers=1)
    assert res["audit_report"].passed is True
    assert not (proj / "laser1" / "EditableVectors").exists()
    assert not (proj / "laser1" / "VisualOutput").exists()
    assert all(p.is_file() and p.suffix == ".txt" for p in (proj / "laser1").iterdir())
    audit_data = json.loads((proj / "audit_report.json").read_text(encoding="utf-8"))
    assert "stale" not in audit_data


def test_optimizer_round_wait_dedup_with_locked_blocks() -> None:
    # Two rounds of two islands each with upwind reordering; last island of round 1 starts with wait_after_round_s.
    # force_lock_sequence=True produces aliased [s0, s0, s0, s0] states inside _ScanBlock.
    w = 0.015
    vecs = [
        ScanVector(x1=0.0, y1=0.0, x2=2.0, y2=0.0, power_w=100.0, speed_or_dwell=500.0, zone="core", island_id=1, round_id=1),
        ScanVector(x1=2.0, y1=0.5, x2=0.0, y2=0.5, power_w=100.0, speed_or_dwell=500.0, zone="core", island_id=1, round_id=1),
        ScanVector(x1=20.0, y1=0.0, x2=22.0, y2=0.0, power_w=100.0, speed_or_dwell=500.0, zone="core", island_id=2, round_id=1),
        ScanVector(x1=22.0, y1=0.5, x2=20.0, y2=0.5, power_w=100.0, speed_or_dwell=500.0, zone="core", island_id=2, round_id=1, after_wait_s=w),
        ScanVector(x1=0.0, y1=0.25, x2=2.0, y2=0.25, power_w=100.0, speed_or_dwell=500.0, zone="core", island_id=1, round_id=2),
        ScanVector(x1=20.0, y1=0.25, x2=22.0, y2=0.25, power_w=100.0, speed_or_dwell=500.0, zone="core", island_id=2, round_id=2),
    ]
    pcfg = PartConfig(
        part_id=1,
        switch_tsp_sort=1,
        switch_upwind_sort=1,
        gas_flow_angle_deg=0.0,
        island_size_mm=5.0,
        wait_after_round_s=w,
        wait_after_melt_s=0.0,
    )
    out = optimize_scan_path(vecs, pcfg, force_lock_sequence=True)
    # Upwind puts island 2 (x=21) before island 1 (x=1), so round 1 wait must transfer to island 1's last vector (exactly once).
    r1 = [v for v in out if v.round_id == 1]
    assert r1[0].island_id == 2
    assert r1[-1].island_id == 1
    r1_waits = [round(v.after_wait_s, 6) for v in r1]
    assert sum(1 for val in r1_waits if abs(val - w) < 1e-6) == 1
    assert abs(r1_waits[-1] - w) < 1e-6
