"""SolidifyX v2.0 批量 `.cli` 预检、新建工程向导（Web + CLI init）与 Schema 完备性测试。"""

from __future__ import annotations

import csv
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from solidifyx.cli import main as cli_main
from solidifyx.config.csv_parser import parse_csv_config
from solidifyx.engine.pipeline import compile_project_from_csv
from solidifyx.web import create_app


def _write_rect_cli(
    path: Path,
    xmin: float,
    ymin: float,
    xmax: float,
    ymax: float,
    z_list: tuple[float, ...] = (0.03, 0.06),
) -> Path:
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
        lines.append(
            f"$$POLYLINE/1,1,5,{xmin},{ymin},{xmax},{ymin},{xmax},{ymax},{xmin},{ymax},{xmin},{ymin}"
        )
    lines.append("$$GEOMETRYEND")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="ascii")
    return path


@pytest.mark.web
def test_p1_cli_batch_inspect_and_init_from_cli_modes(tmp_path: Path) -> None:
    """P1 验收：批量 .cli 预检自动配对支撑、keep_magics/auto_grid/doe_grid 新建工程与便携拷贝编译。"""
    src_dir = tmp_path / "slices"
    p_a = _write_rect_cli(src_dir / "partA.cli", -4.0, -4.0, 4.0, 4.0, (0.03, 0.06))
    _write_rect_cli(src_dir / "partA_support.cli", -3.0, -3.0, 3.0, 3.0, (0.03,))
    p_b = _write_rect_cli(src_dir / "partB.cli", -3.5, -3.5, 3.5, 3.5, (5.0, 5.06))

    app = create_app()
    client = TestClient(app)

    # 1) 目录扫描与自动配对：partA + partA_support 归并为 1 件，partB 悬空告警
    insp = client.post(
        "/api/cli/inspect-batch",
        json={"cli_paths": [str(p_a), str(src_dir / "partA_support.cli"), str(p_b)]},
    )
    assert insp.status_code == 200
    insp_d = insp.json()
    assert len(insp_d["parts"]) == 2
    part_a_item = next(p for p in insp_d["parts"] if p["name"] == "partA.cli")
    assert os.path.abspath(part_a_item["support_cli_file_path"]) == os.path.abspath(str(src_dir / "partA_support.cli"))
    assert len(insp_d["floating_parts"]) == 1 and insp_d["floating_parts"][0]["name"] == "partB.cli"
    assert insp_d["thickness_mismatch_warning"] != ""

    dir_insp = client.post("/api/cli/inspect-batch", json={"directory": str(src_dir)})
    assert dir_insp.status_code == 200 and len(dir_insp.json()["parts"]) == 2

    # 2a) keep_magics 模式（使用同一 Z 网格的零件演示）
    km_cli = _write_rect_cli(tmp_path / "km" / "km1.cli", -3.0, -3.0, 3.0, 3.0, (0.03, 0.06))
    r_km = client.post(
        "/api/project/init-from-cli",
        json={
            "project_name": "KmProj",
            "save_dir": str(tmp_path / "proj_km"),
            "parts_specs": [{"cli_file_path": str(km_cli)}],
            "layout_mode": "keep_magics",
            "preset_key": "adaptive_line",
            "plate_xy_mm": [60.0, 60.0],
            "quick_overrides": {"line_offset_hatch_mm": 0.45},
        },
    )
    assert r_km.status_code == 200
    km_csv = r_km.json()["csv_path"]
    assert compile_project_from_csv(km_csv, str(tmp_path / "out_km"))["audit_report"].passed is True

    # 2b) auto_grid 模式（两件原本重叠在原点，排布后无碰撞）+ copy_cli_into_project=True 便携验证
    ag_a = _write_rect_cli(tmp_path / "ag_src" / "partA.cli", -4.0, -4.0, 4.0, 4.0, (0.03, 0.06))
    ag_a_sup = _write_rect_cli(tmp_path / "ag_src" / "partA_support.cli", -3.0, -3.0, 3.0, 3.0, (0.03,))
    ag_b = _write_rect_cli(tmp_path / "ag_src" / "partB.cli", -3.5, -3.5, 3.5, 3.5, (0.03, 0.06))
    proj_ag_dir = tmp_path / "proj_ag"
    r_ag = client.post(
        "/api/project/init-from-cli",
        json={
            "project_name": "AgPortable",
            "save_dir": str(proj_ag_dir),
            "parts_specs": [
                {"cli_file_path": str(ag_a), "support_cli_file_path": str(ag_a_sup)},
                {"cli_file_path": str(ag_b)},
            ],
            "layout_mode": "auto_grid",
            "preset_key": "adaptive_line",
            "plate_xy_mm": [80.0, 80.0],
            "quick_overrides": {"line_offset_hatch_mm": 0.45},
            "copy_cli_into_project": True,
        },
    )
    assert r_ag.status_code == 200
    ag_d = r_ag.json()
    assert ag_d["layout_preview"]["has_severe_collision"] is False
    ag_csv = Path(ag_d["csv_path"])
    assert (proj_ag_dir / "AgPortable_slices" / "partA.cli").is_file()
    with open(ag_csv, "r", encoding="utf-8-sig") as f:
        rows = {row[0]: row[2:] for row in csv.reader(f) if len(row) >= 3}
    assert rows["Cli_file_path"][0].startswith("AgPortable_slices/")
    assert not os.path.isabs(rows["Cli_file_path"][0])

    # 删除原始 CLI 后工程仍可自包含编译过审计
    ag_a.unlink()
    ag_a_sup.unlink()
    ag_b.unlink()
    assert compile_project_from_csv(str(ag_csv), str(tmp_path / "out_ag"))["audit_report"].passed is True

    # 2c) doe_grid 模式
    r_doe = client.post(
        "/api/project/init-from-cli",
        json={
            "project_name": "DoeProj",
            "save_dir": str(tmp_path / "proj_doe"),
            "parts_specs": [{"cli_file_path": str(km_cli)}],
            "layout_mode": "doe_grid",
            "doe_params": {"rows": 2, "cols": 2, "gap_x_mm": 4.0, "gap_y_mm": 4.0, "delta_power_row_w": 15.0, "delta_speed_col": 80.0},
            "preset_key": "adaptive_line",
            "plate_xy_mm": [80.0, 80.0],
            "quick_overrides": {"line_offset_hatch_mm": 0.45},
        },
    )
    assert r_doe.status_code == 200
    doe_d = r_doe.json()
    assert len(doe_d["parts"]) == 4
    assert doe_d["layout_preview"]["has_severe_collision"] is False
    assert compile_project_from_csv(doe_d["csv_path"], str(tmp_path / "out_doe"))["audit_report"].passed is True


def test_p1_cli_init_subcommand_end_to_end(tmp_path: Path) -> None:
    """P1 验收：`solidifyx init` 命令行子命令端到端生成 CSV 并可编译通过审计。"""
    c1 = _write_rect_cli(tmp_path / "raw" / "c1.cli", -3.0, -3.0, 3.0, 3.0, (0.03, 0.06))
    c2 = _write_rect_cli(tmp_path / "raw" / "c2.cli", -3.0, -3.0, 3.0, 3.0, (0.03, 0.06))
    out_csv = tmp_path / "cli_out" / "my_proj_config.csv"

    rc = cli_main([
        "init",
        str(c1),
        str(c2),
        "-o",
        str(out_csv),
        "--preset",
        "adaptive_line",
        "--layout",
        "auto_grid",
        "--plate",
        "80,80",
        "--copy-cli",
    ])
    assert rc == 0
    assert out_csv.is_file()
    _, parts = parse_csv_config(str(out_csv))
    assert len(parts) == 2
    for p in parts:
        p.line_offset_hatch_mm = 0.45
    assert compile_project_from_csv(str(out_csv), str(tmp_path / "cli_build"))["audit_report"].passed is True


@pytest.mark.web
def test_p2_csv_schema_completeness_and_api_endpoint(tmp_path: Path) -> None:
    """P2 验收：csv_schema.py 全部 csv_key 与 csv_serializer.py 写出键集合严格 1:1 相等，且覆盖全部模型字段。"""
    from dataclasses import fields
    from solidifyx.config.csv_schema import GLOBAL_SCHEMA, PART_SCHEMA, get_config_schema
    from solidifyx.config.csv_serializer import serialize_project_csv
    from solidifyx.models import GlobalConfig, PartConfig

    tmp_csv = tmp_path / "schema_probe.csv"
    serialize_project_csv(GlobalConfig(), [PartConfig(part_id=1)], str(tmp_csv))
    with open(tmp_csv, "r", encoding="utf-8-sig") as f:
        csv_keys = [row[0] for row in csv.reader(f) if row]

    sch = get_config_schema()
    schema_items = sch["global_fields"] + sch["part_fields"]
    schema_keys = [item["csv_key"] for item in schema_items]

    assert len(csv_keys) == len(schema_keys)
    assert set(csv_keys) == set(schema_keys)
    assert len(GLOBAL_SCHEMA) == len(fields(GlobalConfig))
    assert len(PART_SCHEMA) == len(fields(PartConfig))
    assert {item["field"] for item in GLOBAL_SCHEMA} == {f.name for f in fields(GlobalConfig)}
    assert {item["field"] for item in PART_SCHEMA} == {f.name for f in fields(PartConfig)}
    assert len(sch["groups"]) == 6

    app = create_app()
    client = TestClient(app)
    res = client.get("/api/config/schema")
    assert res.status_code == 200
    body = res.json()
    assert body["total_count"] == len(csv_keys)
    assert len(body["groups"]) == 6
