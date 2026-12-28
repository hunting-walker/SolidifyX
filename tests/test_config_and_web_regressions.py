"""SolidifyX v2.0 代码审查修复回归测试集（覆盖参数校验、原子建工程、模板对齐、多件审计与 Web 安全边界）。"""

from __future__ import annotations

import csv
import json
import math
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from solidifyx.cli import main as cli_main
from solidifyx.engine.compiler import audit_project_directory
from solidifyx.config.csv_parser import parse_csv_config
from solidifyx.reporting.benchmark_runner import resolve_scheme_name
from solidifyx.config.csv_presets import PROCESS_PRESETS, TEMPLATE_ROWS, apply_preset_to_part, resolve_preset_key
from solidifyx.config.csv_schema import get_config_schema
from solidifyx.config.csv_serializer import (
    clone_part_as_doe_grid,
    serialize_project_csv,
    validate_part_config,
)
from solidifyx.models import GlobalConfig, PartConfig
from solidifyx.engine.override_rules import OverrideRuleSet, apply_ruleset_to_project
from solidifyx.engine.pipeline import compile_project_from_csv
from solidifyx.config.project_init import create_project_from_cli_specs, inspect_cli_batch
from solidifyx.web import create_app


def _write_cli(
    path: Path,
    bounds: tuple[float, float, float, float] = (-3.0, -3.0, 3.0, 3.0),
    z_list: tuple[float, ...] = (0.03, 0.06),
    extra_eids: tuple[int, ...] = (),
) -> Path:
    x0, y0, x1, y1 = bounds
    lines = [
        "$$HEADERSTART",
        "$$ASCII",
        "$$UNITS/1.000000",
        "$$VERSION/200",
        f"$$LAYERS/{len(z_list)}",
        "$$HEADEREND",
        "$$GEOMETRYSTART",
    ]
    for z in z_list:
        lines.append(f"$$LAYER/{z:.6f}")
        lines.append(f"$$POLYLINE/1,1,5,{x0},{y0},{x1},{y0},{x1},{y1},{x0},{y1},{x0},{y0}")
        for eid in extra_eids:
            lines.append(f"$$POLYLINE/{eid},1,5,-1,-1,1,-1,1,1,-1,1,-1,-1")
    lines.append("$$GEOMETRYEND")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="ascii")
    return path


def test_part_validation_finite_support_speed_and_schema_bounds() -> None:
    """校验 NaN/Inf 拦截、CLI 支撑速度校验及 Schema 上下界约束。"""
    with pytest.raises(ValueError, match="Power_hatch"):
        validate_part_config(PartConfig(part_id=1, power_hatch_w=float("nan")))
    with pytest.raises(ValueError, match="Scan_speed_hatch"):
        validate_part_config(PartConfig(part_id=1, scan_speed_hatch_mm_s=float("inf")))
    with pytest.raises(ValueError, match="Spot_dwell_time"):
        validate_part_config(PartConfig(part_id=1, melt_strategy=3, spot_dwell_time_s=[float("nan")]))

    # CLI 带支撑但 switch_support=0 时仍必须校验支撑扫描速度
    with pytest.raises(ValueError, match="Scan_speed_support"):
        validate_part_config(
            PartConfig(
                part_id=1,
                geometry_source="cli",
                cli_file_path="dummy.cli",
                support_cli_file_path="sup.cli",
                switch_support=0,
                scan_speed_support_mm_s=0.0,
            )
        )
    with pytest.raises(ValueError, match="Scan_speed_support"):
        validate_part_config(
            PartConfig(
                part_id=1,
                geometry_source="cli",
                cli_file_path="dummy.cli",
                support_entity_ids=[99],
                switch_support=0,
                scan_speed_support_mm_s=-5.0,
            )
        )

    bad_cases = [
        {"laser_no": 0},
        {"thermal_relax_time_s": -0.001},
        {"overhang_angle_threshold_deg": 95.0},
        {"thinwall_threshold_mm": 0.005},
        {"island_size_mm": 0.1},
        {"island_min_area_ratio": 1.5},
        {"min_skin_width_mm": -0.1},
        {"zone_overlap_mm": -0.01},
        {"downskin_layers": -1},
        {"upskin_layers": -1},
    ]
    for kwargs in bad_cases:
        with pytest.raises(ValueError):
            validate_part_config(PartConfig(part_id=1, **kwargs))


def test_spot_doe_safety_and_atomic_project_init(tmp_path: Path) -> None:
    """校验点熔 DoE 大步长阻断、默认 0.0005 s、众数层厚一致与原子化零残留建工程。"""
    spot_part = apply_preset_to_part(PartConfig(part_id=1, geometry_source="rect"), "honeycomb_spot")
    with pytest.raises(ValueError, match="ΔDwell"):
        clone_part_as_doe_grid(spot_part, rows=2, cols=2, delta_speed_col=100.0)

    c1 = _write_cli(tmp_path / "src" / "p1.cli", z_list=(0.03, 0.06))
    c2 = _write_cli(tmp_path / "src" / "p2.cli", z_list=(0.05, 0.10))
    c3 = _write_cli(tmp_path / "src" / "p3.cli", z_list=(0.05, 0.10))

    batch = inspect_cli_batch([str(c1), str(c2), str(c3)])
    assert batch["recommended_layer_thickness_um"] == 50.0

    # create_project_from_cli_specs 默认在 honeycomb_spot 下对 doe_grid 使用 0.0005 s 且层厚取众数 50 um
    res = create_project_from_cli_specs(
        project_name="SpotDoeSafe",
        save_dir=str(tmp_path / "proj_spot"),
        parts_specs=[{"cli_file_path": str(c2)}],
        layout_mode="doe_grid",
        doe_params={"rows": 2, "cols": 2, "delta_power_row_w": 10.0},
        preset_key="honeycomb_spot",
        plate_xy_mm=(80.0, 80.0),
    )
    assert res["global_config"]["layer_thickness_um"] == [50.0]
    assert all(p["spot_dwell_time_s"][0] < 0.01 for p in res["parts"])

    # 校验阶段失败（如第二个零件路径缺失）不得在 *_slices/ 留下第一个零件的拷贝
    fail_dir = tmp_path / "proj_fail"
    with pytest.raises(FileNotFoundError):
        create_project_from_cli_specs(
            project_name="AtomicFail",
            save_dir=str(fail_dir),
            parts_specs=[
                {"cli_file_path": str(c1)},
                {"cli_file_path": str(tmp_path / "missing.cli")},
            ],
            copy_cli_into_project=True,
        )
    assert not (fail_dir / "AtomicFail_slices").exists()


def test_presets_path_independence_and_template_98_keys_alignment() -> None:
    """校验任意预设 A->B 切换无旧键残留，且 TEMPLATE_ROWS 与磁盘模板均严格覆盖 98 个 Schema 键。"""
    keys = list(PROCESS_PRESETS.keys())
    for dst in keys:
        fresh = apply_preset_to_part(PartConfig(part_id=1, geometry_source="cli", cli_file_path="x.cli"), dst)
        for src in keys:
            chained = PartConfig(part_id=1, geometry_source="cli", cli_file_path="x.cli")
            apply_preset_to_part(chained, src)
            apply_preset_to_part(chained, dst)
            assert chained == fresh, f"{src} -> {dst} 与 fresh -> {dst} 不一致"

    schema = get_config_schema()
    schema_keys = {item["csv_key"] for item in schema["global_fields"] + schema["part_fields"]}
    assert len(schema_keys) == 98

    tpl_rows_keys = {row[0] for row in TEMPLATE_ROWS}
    assert tpl_rows_keys == schema_keys

    disk_tpl = Path(__file__).resolve().parents[1] / "templates" / "SolidifyX_v2.0_Template.csv"
    with open(disk_tpl, "r", encoding="utf-8-sig") as f:
        disk_keys = {row[0] for row in csv.reader(f) if row and not row[0].startswith("#")}
    assert disk_keys == schema_keys


def test_multipart_audit_threshold_and_manifest_gas_flow(tmp_path: Path) -> None:
    """校验多零件独立 min_spot_dwell_s 审计底线不被拉低，且 manifest 含保护气流元数据。"""
    c1 = _write_cli(tmp_path / "m1.cli", (-2.0, -2.0, 2.0, 2.0), (0.03,))
    p1 = PartConfig(
        part_id=1,
        geometry_source="cli",
        cli_file_path=str(c1),
        coordinate_mode="override",
        cx_mm=-10.0,
        cy_mm=0.0,
        melt_strategy=3,
        pure_scan_mode="full_spot",
        spot_offset_x_mm=0.5,
        spot_offset_y_mm=0.5,
        spot_dwell_time_s=[0.002],
        min_spot_dwell_s=0.001,
        gas_flow_angle_deg=35.0,
        switch_upwind_sort=1,
    )
    p2 = PartConfig(
        part_id=2,
        geometry_source="cli",
        cli_file_path=str(c1),
        coordinate_mode="override",
        cx_mm=10.0,
        cy_mm=0.0,
        melt_strategy=3,
        pure_scan_mode="full_spot",
        spot_offset_x_mm=0.5,
        spot_offset_y_mm=0.5,
        spot_dwell_time_s=[0.002],
        min_spot_dwell_s=0.0001,
    )
    cfg_csv = serialize_project_csv(GlobalConfig(60.0, 60.0), [p1, p2], str(tmp_path / "mp.csv"))
    res = compile_project_from_csv(cfg_csv, str(tmp_path / "out"), project_name="MpAudit")
    assert res["audit_report"].passed is True

    manifest = json.loads((Path(res["project_dir"]) / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["parts"]["1"]["gas_flow_angle_deg"] == 35.0
    assert manifest["parts"]["1"]["switch_upwind_sort"] == 1

    # 将 Part 1 驻留压到 0.0005 (< Part 1 的 0.001，但 > Part 2 的 0.0001)
    # 即使传入 min_spot_dwell_by_part，也必须判 FAIL，不得被 Part 2 拉低底线
    txt1 = Path(res["project_dir"]) / "laser1" / "laser_1_part_1_layer_1.txt"
    txt1.write_text("0.000 0.000 0.000 0.000 100.000 0.000500 0.000000 0.000000\n", encoding="utf-8")
    rep = audit_project_directory(
        res["project_dir"],
        min_spot_dwell_by_part={1: 0.001, 2: 0.0001},
        write_report=False,
    )
    assert rep.passed is False
    assert any("0.001000" in err for err in rep.errors)

    # apply_ruleset_to_project 不得因 Part 2 降低 Part 1 的 min_spot_dwell_s
    rule_res = apply_ruleset_to_project(res["project_dir"], OverrideRuleSet())
    assert rule_res["audit_report"].passed is False


@pytest.mark.web
def test_web_api_origin_fs_txt_cutaway_relative_cli_doe_and_preview_init(tmp_path: Path) -> None:
    """校验 IPv6 ::1 与跨端口 Origin 防护、FS 坏符号链接、纯 TXT 剖切、相对路径 CLI、支撑 DoE 与 preview-init。"""
    app = create_app()
    client = TestClient(app)

    # 1) Origin: ::1 放行，同机跨端口 Host!=Origin 拦截 403
    tpl = tmp_path / "o.csv"
    assert client.post(
        "/api/template/export",
        json={"out_path": str(tpl)},
        headers={"Origin": "http://[::1]:8000", "Host": "[::1]:8000"},
    ).status_code == 200
    assert client.post(
        "/api/template/export",
        json={"out_path": str(tpl)},
        headers={"Origin": "http://127.0.0.1:9999", "Host": "127.0.0.1:8000"},
    ).status_code == 403

    # 2) FS 浏览返回 truncated / total_entries，遇到失效符号链接不 500
    fs_dir = tmp_path / "fs_test"
    fs_dir.mkdir()
    (fs_dir / "ok.csv").write_text("a,b,c\n", encoding="utf-8")
    broken_link = fs_dir / "broken.csv"
    try:
        os.symlink(str(fs_dir / "nonexistent_target.csv"), str(broken_link))
    except (OSError, NotImplementedError):
        pass
    fs_res = client.get("/api/fs/list", params={"path": str(fs_dir)})
    assert fs_res.status_code == 200
    fs_data = fs_res.json()
    assert fs_data["truncated"] is False
    assert fs_data["total_entries"] >= 1

    # 3) GET /api/presets 携带 defaults
    presets = client.get("/api/presets").json()["presets"]
    thin_p = next(x for x in presets if x["key"] == "thinwall_lattice")
    assert thin_p["defaults"]["beam_compensation_mm"] == 0.03
    assert thin_p["defaults"]["thinwall_threshold_mm"] == 0.3

    # 4) 纯 .txt 老工程（无 EditableVectors/*.csv）在 lower_contour_only=true 时不隐藏底层
    cli_path = _write_cli(tmp_path / "sub" / "part.cli", (-3.0, -3.0, 3.0, 3.0), (0.03, 0.06))
    sup_path = _write_cli(tmp_path / "sub" / "part_support.cli", (-6.0, -3.0, 6.0, 3.0), (0.03,))
    cfg_csv = tmp_path / "proj.csv"
    p = PartConfig(
        part_id=1,
        geometry_source="cli",
        cli_file_path=str(cli_path),
        support_cli_file_path=str(sup_path),
        coordinate_mode="override",
        line_offset_hatch_mm=0.5,
        export_editable_vectors="0",
    )
    serialize_project_csv(GlobalConfig(80.0, 80.0), [p], str(cfg_csv))
    comp = compile_project_from_csv(str(cfg_csv), str(tmp_path / "out"), project_name="TxtOnly")
    lco_res = client.get(
        "/api/project/layer",
        params={
            "project_dir": comp["project_dir"],
            "part_id": 1,
            "layer_start": 1,
            "layer_end": 2,
            "lower_contour_only": True,
            "active_layer": 2,
        },
    ).json()
    assert len(lco_res["slices"]) == 2
    assert lco_res["slices"][0]["source"] == "txt" and lco_res["slices"][0]["count"] > 0

    # 5) 相对路径 CLI inspect、带支撑包围盒 DoE 阵列、skip_layout=True 快速校验与 preview-init
    insp_rel = client.post("/api/cli/inspect", json={"cli_path": "sub/part.cli", "csv_path": str(cfg_csv)})
    assert insp_rel.status_code == 200 and insp_rel.json()["layer_count"] == 2

    def_cfg = client.get("/api/config/default").json()
    p_rel = dict(def_cfg["parts"][0])
    p_rel.update({
        "cli_file_path": "sub/part.cli",
        "support_cli_file_path": "sub/part_support.cli",
        "melt_strategy": 1,
    })
    doe_res = client.post(
        "/api/config/doe-grid",
        json={
            "part": p_rel,
            "rows": 1,
            "cols": 2,
            "gap_x_mm": 2.0,
            "gap_y_mm": 2.0,
            "delta_power_row_w": 10.0,
            "csv_path": str(cfg_csv),
        },
    )
    assert doe_res.status_code == 200
    doe_parts = doe_res.json()["parts"]
    # 支撑宽 12mm + gap 2mm => 中心距 14mm => cx = -7, +7
    assert math.isclose(doe_parts[1]["cx_mm"] - doe_parts[0]["cx_mm"], 14.0, abs_tol=0.05)

    skip_res = client.post(
        "/api/config/preview-layout",
        json={"csv_path": str(cfg_csv), "global_config": def_cfg["global_config"], "parts": [p_rel], "skip_layout": True},
    )
    assert skip_res.status_code == 200
    assert skip_res.json()["valid"] is True and skip_res.json()["layout_skipped"] is True
    assert skip_res.json()["layout_preview"] is None

    prev_init = client.post(
        "/api/project/preview-init",
        json={
            "parts_specs": [{"cli_file_path": str(cli_path), "support_cli_file_path": str(sup_path)}],
            "layout_mode": "doe_grid",
            "doe_params": {"rows": 1, "cols": 2, "gap_x_mm": 2.0, "gap_y_mm": 2.0, "delta_power_row_w": 10.0},
            "preset_key": "honeycomb_spot",
            "plate_xy_mm": [80.0, 80.0],
        },
    )
    assert prev_init.status_code == 200
    pi_data = prev_init.json()
    assert len(pi_data["parts"]) == 2
    assert pi_data["parts"][0]["spot_dwell_time_s"][0] == 0.002
    assert pi_data["layout_preview"]["has_severe_collision"] is False

    # CLI init --preset honeycomb_spot --doe 不传第4项默认 0.0005 s
    cli_out_csv = tmp_path / "cli_spot_doe.csv"
    rc = cli_main([
        "init", str(cli_path), "-o", str(cli_out_csv),
        "--preset", "honeycomb_spot", "--layout", "doe_grid", "--doe", "2,2,10", "--plate", "80,80",
    ])
    assert rc == 0
    _, cli_parts = parse_csv_config(str(cli_out_csv))
    assert len(cli_parts) == 4 and cli_parts[1].spot_dwell_time_s[0] == 0.0025


@pytest.mark.web
def test_fs_warning_preset_is_spot_and_sse_last_event_id(tmp_path: Path) -> None:
    """验证 /api/fs/list 不存在路径告警、/api/presets is_spot 字段与 SSE Last-Event-ID 断点续传。"""
    from solidifyx.web.jobs import BuildJob, iter_sse_events

    app = create_app()
    client = TestClient(app)

    # 1) /api/fs/list 正常目录 warning 为空；不存在目录回退到可用父目录并返回 warning
    ok_dir = tmp_path / "existing_dir"
    ok_dir.mkdir()
    ok_res = client.get("/api/fs/list", params={"path": str(ok_dir)}).json()
    assert ok_res["warning"] == ""
    assert os.path.abspath(ok_res["current_path"]) == os.path.abspath(str(ok_dir))

    missing_child = ok_dir / "nonexistent_subdir"
    miss_res = client.get("/api/fs/list", params={"path": str(missing_child)})
    assert miss_res.status_code == 200
    miss_data = miss_res.json()
    assert miss_data["warning"] != ""
    assert os.path.abspath(miss_data["current_path"]) == os.path.abspath(str(ok_dir))

    # 2) /api/presets 携带 authoritative is_spot 标记
    presets = {p["key"]: p["defaults"] for p in client.get("/api/presets").json()["presets"]}
    assert presets["honeycomb_spot"]["is_spot"] is True
    assert presets["adaptive_line"]["is_spot"] is False
    assert presets["spiral_inward"]["is_spot"] is False
    # 规范预设与策略 Key 正常解析，旧版开发期别名一律拒绝
    assert resolve_preset_key("adaptive_line") == "adaptive_line"
    assert resolve_preset_key("honeycomb_spot") == "honeycomb_spot"
    assert resolve_preset_key("basic_line") == "basic_line"
    assert apply_preset_to_part(PartConfig(part_id=1, geometry_source="cli"), "adaptive_line").switch_adaptive_zoning == 1
    assert resolve_scheme_name("BasicLine") == "BasicLine"
    assert resolve_scheme_name("AdaptiveFull") == "AdaptiveFull"
    for bad_preset in ("scheme_b", "spot_research", "baseline"):
        with pytest.raises(ValueError):
            resolve_preset_key(bad_preset)
    for bad_scheme in ("Baseline", "Scheme_A", "Scheme_B", "Scheme_B_HullCore"):
        with pytest.raises(ValueError):
            resolve_scheme_name(bad_scheme)

    # 3) SSE 事件流输出 id: 且按 Last-Event-ID 跳过已接收事件
    job = BuildJob(
        job_id="sse_resume_test",
        csv_path="dummy.csv",
        output_root=str(tmp_path),
        project_name=None,
        allow_collision=True,
        force_export_all_vectors=False,
    )
    job.log("INFO", "ev1")
    job.log("INFO", "ev2")
    job.log("INFO", "ev3")
    job.finish()

    chunks_all = list(iter_sse_events(job))
    assert len(chunks_all) == 3
    assert chunks_all[0].startswith("id: 1\n")
    assert chunks_all[2].startswith("id: 3\n")

    chunks_resumed = list(iter_sse_events(job, start_cursor=2))
    assert len(chunks_resumed) == 1
    assert chunks_resumed[0].startswith("id: 3\n")
    assert '"ev3"' in chunks_resumed[0]
