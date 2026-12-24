"""manifest 清单序列化、UTF-8 BOM CSV 兼容、损坏 Binary CLI 拒绝与回编原子回滚测试。"""

from __future__ import annotations

import csv
import json
import math
import struct
from pathlib import Path

import pytest
from shapely.geometry import MultiPolygon, box

from solidifyx.config.csv_parser import parse_csv_config
from solidifyx.config.csv_serializer import serialize_project_csv
from solidifyx.engine.manifest import _expand_to_length, write_project_manifest
from solidifyx.engine.pipeline import (
    compile_project_from_csv,
    export_vectors_from_project,
    recompile_edited_vectors,
)
from solidifyx.geometry.cli_loader import index_cli_file, read_cli_slice
from solidifyx.geometry.layout import LayoutConflictReport, PartPlacement
from solidifyx.models import GlobalConfig, PartConfig


def test_expand_to_length_and_write_project_manifest(tmp_path: Path) -> None:
    """直接覆盖 `_expand_to_length` 边界与 `write_project_manifest` 字段序列化行为。"""
    with pytest.raises(ValueError, match="不能为空"):
        _expand_to_length([], 3)
    assert _expand_to_length([30.0], 3) == [30.0, 30.0, 30.0]
    assert _expand_to_length([20.0, 40.0], 4) == [20.0, 40.0, 40.0, 40.0]
    assert _expand_to_length([10.0, 20.0, 30.0, 40.0], 2) == [10.0, 20.0]

    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "source_config.csv").write_text("dummy", encoding="utf-8")
    exp_csv = proj / "EditableVectors" / "part_1_layer_1_vectors.csv"
    exp_csv.parent.mkdir()
    exp_csv.write_text("vec_id\n", encoding="utf-8")

    gcfg = GlobalConfig(base_plate_x_mm=80.0, base_plate_y_mm=60.0, time_decimal_places=4)
    pcfg = PartConfig(part_id=1, geometry_source="rect", gas_flow_angle_deg=90.0)
    empty_pl = PartPlacement(1, (0.0, 0.0), 1.2346, -2.5, 1, 2, MultiPolygon())
    rep = LayoutConflictReport(
        collisions=[(1, 2, 1.5)],
        xy_only=[(1, 3, 0.5)],
        out_of_bounds=[(2, "exceeds +X")],
    )

    m_path = Path(
        write_project_manifest(
            str(proj),
            gcfg,
            [pcfg],
            [empty_pl],
            effective_thickness_um=[30.0],
            conflict_report=rep,
            layer_summaries=[{"part_id": 1, "layer_num": 1, "total_vectors": 10}],
            exported_vector_csvs=[str(exp_csv)],
        )
    )
    data = json.loads(m_path.read_text(encoding="utf-8"))
    assert data["schema_version"] == "2.0"
    assert data["total_layers"] == 2
    assert data["layer_thickness_um"] == [30.0, 30.0]
    assert data["source_config_csv"] == "source_config.csv"
    assert data["parts"]["1"]["global_bounds_mm"] == [0.0, 0.0, 0.0, 0.0]
    assert data["parts"]["1"]["cx_mm"] == 1.235
    assert data["layout_conflicts"]["has_severe_collision"] is True
    assert len(data["exported_vector_csvs"]) == 1
    assert "EditableVectors" in data["exported_vector_csvs"][0]


def test_utf8_bom_and_crlf_csv_compiles_cleanly(tmp_path: Path) -> None:
    """外部 Excel 保存的 UTF-8 BOM + CRLF 且省略部分可选列的 CSV 须能正常解析并编译通过审计。"""
    base_csv = tmp_path / "base.csv"
    serialize_project_csv(
        GlobalConfig(base_plate_x_mm=60.0, base_plate_y_mm=60.0),
        [PartConfig(part_id=1, geometry_source="rect", sample_size_x_mm=4.0, sample_size_y_mm=4.0, layer_start=1, layer_end=2)],
        str(base_csv),
    )
    # 剔除若干可选新字段并改写为 UTF-8 BOM + CRLF
    kept_lines: list[str] = []
    drop_keys = {"Gas_flow_angle_deg", "Switch_upwind_sort", "Pure_scan_mode"}
    for line in base_csv.read_text(encoding="utf-8-sig").splitlines():
        if any(line.startswith(k + ",") for k in drop_keys):
            continue
        kept_lines.append(line)
    bom_csv = tmp_path / "bom_crlf.csv"
    bom_csv.write_bytes(("\r\n".join(kept_lines) + "\r\n").encode("utf-8-sig"))

    gcfg, parts = parse_csv_config(str(bom_csv))
    assert gcfg.base_plate_x_mm == 60.0
    assert len(parts) == 1

    res = compile_project_from_csv(str(bom_csv), str(tmp_path / "out"), project_name="BomProj")
    assert res["audit_report"].passed is True


def test_corrupted_binary_cli_variants_rejected(tmp_path: Path) -> None:
    """截断文件头、截断折线 float32 载荷以及含 NaN 坐标的 Binary CLI 2.0 均应明确报错。"""
    # 1. 截断头部（缺少 $$HEADEREND）
    bad_hdr = tmp_path / "bad_header.cli"
    bad_hdr.write_bytes(b"$$HEADERSTART\n$$BINARY\n$$UNITS/1.0\n")
    with pytest.raises(ValueError):
        index_cli_file(str(bad_hdr))

    # 2. 合法头 + 截断 CI=130 坐标载荷
    hdr = b"$$HEADERSTART\n$$BINARY\n$$UNITS/1.000000\n$$VERSION/200\n$$LAYERS/1\n$$HEADEREND\n"
    trunc_payload = hdr + struct.pack("<Hf", 127, 0.03) + struct.pack("<Hiii", 130, 1, 1, 5) + struct.pack("<4f", 0.0, 0.0, 1.0, 0.0)
    bad_len = tmp_path / "trunc_payload.cli"
    bad_len.write_bytes(trunc_payload)
    with pytest.raises(ValueError):
        idx = index_cli_file(str(bad_len))
        read_cli_slice(idx, idx.layers[0])

    # 3. 含 NaN 坐标的折线
    nan_coords = [0.0, 0.0, math.nan, 0.0, 1.0, 1.0, 0.0, 1.0, 0.0, 0.0]
    nan_payload = hdr + struct.pack("<Hf", 127, 0.03) + struct.pack("<Hiii", 130, 1, 1, 5) + struct.pack("<10f", *nan_coords)
    bad_nan = tmp_path / "nan_coords.cli"
    bad_nan.write_bytes(nan_payload)
    with pytest.raises(ValueError):
        idx = index_cli_file(str(bad_nan))
        read_cli_slice(idx, idx.layers[0])


def test_recompile_edited_vectors_rollback_leaves_no_dirty_artifacts(tmp_path: Path) -> None:
    """回编注入非法速度 0.0 失败后，原始机器文件、manifest 与 audit_report 必须保持不变且无残留临时文件。"""
    cfg_csv = tmp_path / "cfg.csv"
    serialize_project_csv(
        GlobalConfig(base_plate_x_mm=60.0, base_plate_y_mm=60.0),
        [PartConfig(part_id=1, geometry_source="rect", sample_size_x_mm=4.0, sample_size_y_mm=4.0, layer_start=1, layer_end=2)],
        str(cfg_csv),
    )
    res = compile_project_from_csv(str(cfg_csv), str(tmp_path / "out"), project_name="RollbackProj")
    proj_dir = Path(res["project_dir"])
    exported = export_vectors_from_project(str(proj_dir), part_id=1, layer_spec="1-2")
    assert len(exported) == 2

    txt_l1 = proj_dir / "laser1" / "laser_1_part_1_layer_1.txt"
    manifest_file = proj_dir / "manifest.json"
    audit_file = proj_dir / "audit_report.json"
    orig_txt = txt_l1.read_text(encoding="utf-8")
    orig_manifest = manifest_file.read_text(encoding="utf-8")
    orig_audit = audit_file.read_text(encoding="utf-8")

    # 篡改第 1 层 CSV 的首条轨迹速度为 0.0（非法）
    csv_l1 = Path(exported[0])
    with csv_l1.open("r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
        fieldnames = list(rows[0].keys())
    rows[0]["speed_or_dwell"] = "0.0"
    with csv_l1.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    with pytest.raises(ValueError):
        recompile_edited_vectors(str(proj_dir), csv_paths=[str(csv_l1)], refresh_visuals=False)

    assert txt_l1.read_text(encoding="utf-8") == orig_txt
    assert manifest_file.read_text(encoding="utf-8") == orig_manifest
    assert audit_file.read_text(encoding="utf-8") == orig_audit
    leftover_tmp = [p for p in proj_dir.rglob("*") if p.name.endswith(".tmp")]
    assert leftover_tmp == []
