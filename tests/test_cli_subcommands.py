"""CLI 子命令闭环测试：template、build、audit、compile-vectors 与 benchmark。"""

from __future__ import annotations

import csv
import json
import shutil
from pathlib import Path

from solidifyx.cli import main as cli_main
from solidifyx.config.csv_serializer import serialize_project_csv
from solidifyx.engine.vector_io import import_machine_txt_to_vectors
from solidifyx.models import GlobalConfig, PartConfig


def test_cli_template_and_build_roundtrip(tmp_path: Path) -> None:
    """`template` 导出的标准配置 CSV 在配套样例目录存在时应可直接被 `build` 编译并通过协议审计。"""
    tpl_csv = tmp_path / "starter.csv"
    out_dir = tmp_path / "out"
    assert cli_main(["template", str(tpl_csv)]) == 0
    assert tpl_csv.is_file()

    # 复制 templates/samples 供默认模板内相对路径 `samples/*.cli` 解析
    repo_samples = Path(__file__).resolve().parents[1] / "templates" / "samples"
    shutil.copytree(repo_samples, tmp_path / "samples")

    rc = cli_main(["build", str(tpl_csv), "-o", str(out_dir), "-n", "TplProj"])
    assert rc == 0
    proj_dir = out_dir / "TplProj"
    rep = json.loads((proj_dir / "audit_report.json").read_text(encoding="utf-8"))
    assert rep["passed"] is True


def test_cli_audit_pass_and_tampered_fail(tmp_path: Path) -> None:
    """`audit` 对合法工程返回 0；篡改一层速度为 0.000 后应返回 1。"""
    cfg_csv = tmp_path / "cfg.csv"
    serialize_project_csv(
        GlobalConfig(base_plate_x_mm=60.0, base_plate_y_mm=60.0),
        [PartConfig(part_id=1, geometry_source="rect", sample_size_x_mm=4.0, sample_size_y_mm=4.0, layer_start=1, layer_end=2)],
        str(cfg_csv),
    )
    out_dir = tmp_path / "out"
    assert cli_main(["build", str(cfg_csv), "-o", str(out_dir), "-n", "AuditProj"]) == 0
    proj_dir = out_dir / "AuditProj"
    assert cli_main(["audit", str(proj_dir)]) == 0

    # 篡改第 1 层第 1 行速度为 0.000
    txt_l1 = proj_dir / "laser1" / "laser_1_part_1_layer_1.txt"
    lines = txt_l1.read_text(encoding="utf-8").splitlines()
    cols = lines[0].split()
    cols[5] = "0.000"
    lines[0] = " ".join(cols)
    txt_l1.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert cli_main(["audit", str(proj_dir)]) == 1


def test_cli_compile_vectors_success_and_invalid_reject(tmp_path: Path) -> None:
    """`compile-vectors` 正常回编应更新机器文件并过审计；非法速度 0.0 应返回 1 且保持原文件不变。"""
    cfg_csv = tmp_path / "cfg.csv"
    serialize_project_csv(
        GlobalConfig(base_plate_x_mm=60.0, base_plate_y_mm=60.0),
        [PartConfig(part_id=1, geometry_source="rect", sample_size_x_mm=4.0, sample_size_y_mm=4.0, layer_start=1, layer_end=2)],
        str(cfg_csv),
    )
    out_dir = tmp_path / "out"
    assert cli_main(["build", str(cfg_csv), "-o", str(out_dir), "-n", "VecProj"]) == 0
    proj_dir = out_dir / "VecProj"
    assert cli_main(["export-vectors", str(proj_dir), "--part", "1", "--layers", "1"]) == 0

    vec_csv = proj_dir / "laser1" / "EditableVectors" / "part_1_layer_1_vectors.csv"
    with vec_csv.open("r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
        fieldnames = list(rows[0].keys())
    rows[0]["power_w"] = "177.5"
    with vec_csv.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(rows)

    assert cli_main(["compile-vectors", str(proj_dir), "--no-vis"]) == 0
    txt_l1 = proj_dir / "laser1" / "laser_1_part_1_layer_1.txt"
    vecs = import_machine_txt_to_vectors(str(txt_l1))
    assert vecs[0].power_w == 177.5

    # 写入非法速度 0.0，确认 CLI 返回非 0 且原机器文件未被污染
    good_snapshot = txt_l1.read_text(encoding="utf-8")
    rows[0]["speed_or_dwell"] = "0.0"
    with vec_csv.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(rows)

    assert cli_main(["compile-vectors", str(proj_dir), "--no-vis"]) == 1
    assert txt_l1.read_text(encoding="utf-8") == good_snapshot


def test_cli_benchmark_subcommand_end_to_end(tmp_path: Path) -> None:
    """`benchmark` 子命令使用微型 2 层 CSV 端到端产出汇总 CSV、JSON 报告与对比图。"""
    cfg_csv = tmp_path / "mini.csv"
    serialize_project_csv(
        GlobalConfig(base_plate_x_mm=60.0, base_plate_y_mm=60.0),
        [PartConfig(part_id=1, geometry_source="rect", sample_size_x_mm=4.0, sample_size_y_mm=4.0, layer_start=1, layer_end=2)],
        str(cfg_csv),
    )
    bench_out = tmp_path / "bench_out"
    rc = cli_main(["benchmark", "--csv", str(cfg_csv), "-o", str(bench_out)])
    assert rc == 0
    assert (bench_out / "benchmark_summary.csv").is_file()
    assert (bench_out / "benchmark_report.json").is_file()
    png_files = list(bench_out.glob("*.png"))
    assert len(png_files) >= 1
