"""Milestone 1 端到端闭环（CLI 复杂嵌套 + Rect 模式 + v1.0 兼容）与两阶段可编辑 CSV 往返测试。"""

from __future__ import annotations

import csv
import os
import sys

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from scripts.make_sample_cli import generate_default_samples
from solidifyx.cli import main as cli_main
from solidifyx.config.csv_parser import parse_csv_config, write_template_csv
from solidifyx.config.csv_serializer import serialize_project_csv
from solidifyx.models import GlobalConfig, PartConfig
from solidifyx.engine.pipeline import (
    build_project_from_csv,
    export_vectors_from_project,
    recompile_edited_vectors,
)
from solidifyx.engine.vector_io import import_machine_txt_to_vectors


def test_v1_csv_backward_compatibility(tmp_path) -> None:
    """验证能够直接无报错解析往届 SolidifyX_v1.0 格式配置表（缺省 Geometry_source 回落为 rect）。"""
    v1_csv = tmp_path / "SolidifyX_v1.0_legacy.csv"
    rows = [
        ["Base_plate_size_x", "# v1 plate x", "50"],
        ["Base_plate_size_y", "# v1 plate y", "50"],
        ["Layer_thickness", "# um", "30"],
        ["Wait_time_before_layer", "# s", "0"],
        ["Wait_time_after_layer", "# s", "2"],
        ["Parts_No", "# part ids", "1", "2"],
        ["Laser_No", "# laser", "1", "1"],
        ["Part_coordinate_x", "# cx", "-10", "10"],
        ["Part_coordinate_y", "# cy", "0", "0"],
        ["Sample_size_x", "# sx", "4", "4"],
        ["Sample_size_y", "# sy", "4", "4"],
        ["Part_layer_start", "# start", "1", "1"],
        ["Part_layer_end", "# end", "2", "2"],
        ["Melt_strategy", "# 1/2/3", "1", "2"],
        ["Power_hatch", "# W", "100", "90"],
        ["Scan_speed_hatch", "# mm/s", "500", "500"],
        ["Spot_dwell_time", "# s", "0.002", "0.002"],
    ]
    with open(v1_csv, "w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerows(rows)

    global_cfg, parts = parse_csv_config(str(v1_csv))
    assert global_cfg.base_plate_x_mm == 50.0
    assert len(parts) == 2
    assert all(p.geometry_source == "rect" for p in parts)


def test_end_to_end_cli_and_rect_build_plus_two_stage_vector_edit(tmp_path) -> None:
    """验证完整 Milestone 1 闭环：
    1) 生成合成复杂 CLI 与配套标准配置 CSV；
    2) 编译 Part 1 (CLI 复杂嵌套线扫) + Part 2 (Rect 蜂窝点熔) 并 100% 通过 audit；
    3) 对导出的 Stage-1 `_vectors.csv` 实施功率修改、微秒级等待添加、方向翻转、禁用剔除与重排；
    4) 执行 Stage-2 回编并验证机器 TXT 内容与审计结果、PNG 视图同步更新。
    """
    sample_dir = tmp_path / "samples"
    generate_default_samples(str(sample_dir))

    cfg_csv = tmp_path / "demo_project.csv"
    write_template_csv(str(cfg_csv))

    out_root = tmp_path / "out"
    res = build_project_from_csv(str(cfg_csv), str(out_root))
    assert not res["aborted"]
    assert res["audit_report"].passed, f"Audit errors: {res['audit_report'].errors}"
    assert res["audit_report"].checked_files == 10  # 2 parts × 5 layers
    assert len(res["exported_vector_csvs"]) == 3     # Part 1 layers 1-2 + Part 2 layer 1

    # 验证关键工程检查图均已生成
    vis_dir = os.path.join(res["laser1_dir"], "VisualOutput")
    assert os.path.exists(os.path.join(vis_dir, "Overview_Part_Layout.png"))
    assert os.path.exists(os.path.join(vis_dir, "Vector_ID_Map_Part_1_Layer_1.png"))
    assert os.path.exists(os.path.join(vis_dir, "Power_Speed_Heatmap_Part_1_Layer_1.png"))

    # ------------------------------------------------------------------
    # Stage-2 模拟研究生修改 Part 1 Layer 1 的 _vectors.csv：
    #   - 第 1 行：禁用跳过 (enabled=0)
    #   - 第 2 行：翻转扫描方向 (reverse_dir=1)、功率改 188 W、后等待 0.000350 s，并排到 exec_order=9999
    # ------------------------------------------------------------------
    p1_l1_csv = os.path.join(res["laser1_dir"], "EditableVectors", "part_1_layer_1_vectors.csv")
    with open(p1_l1_csv, "r", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
        fieldnames = list(rows[0].keys())

    orig_count = len(rows)
    assert orig_count >= 4

    rows[0]["enabled"] = "0"
    orig_row2_x1 = float(rows[1]["x1_mm"])
    orig_row2_y1 = float(rows[1]["y1_mm"])
    orig_row2_x2 = float(rows[1]["x2_mm"])
    orig_row2_y2 = float(rows[1]["y2_mm"])
    rows[1]["reverse_dir"] = "1"
    rows[1]["power_w"] = "188.0"
    rows[1]["after_wait_s"] = "0.000350"
    rows[1]["exec_order"] = "9999"

    with open(p1_l1_csv, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    re_res = recompile_edited_vectors(res["project_dir"], csv_paths=[p1_l1_csv])
    assert re_res["audit_report"].passed, f"Recompile audit errors: {re_res['audit_report'].errors}"

    # 校验机器 TXT 已精准兑现剔除、顺序重排、方向对调与微秒级等待
    p1_l1_txt = os.path.join(res["laser1_dir"], "laser_1_part_1_layer_1.txt")
    reloaded = import_machine_txt_to_vectors(p1_l1_txt)
    assert len(reloaded) == orig_count - 1
    last_vec = reloaded[-1]
    assert abs(last_vec.x1 - orig_row2_x2) < 1e-3
    assert abs(last_vec.y1 - orig_row2_y2) < 1e-3
    assert abs(last_vec.x2 - orig_row2_x1) < 1e-3
    assert abs(last_vec.y2 - orig_row2_y1) < 1e-3
    assert abs(last_vec.power_w - 188.0) < 1e-3
    assert abs(last_vec.after_wait_s - 0.000350) < 1e-6


def test_export_vectors_from_project_and_cli_subcommand(tmp_path) -> None:
    """验证 export_vectors_from_project 与 `solidifyx export-vectors` 不再抛出 NameError 且支持过滤。"""
    p1 = PartConfig(
        part_id=1, geometry_source="rect", coordinate_mode="override",
        cx_mm=-10.0, cy_mm=0.0, sample_size_x_mm=3.0, sample_size_y_mm=3.0,
        layer_start=1, layer_end=3, line_offset_hatch_mm=0.5,
        export_editable_vectors="0", switch_create_local_view=0,
    )
    p2 = PartConfig(
        part_id=2, geometry_source="rect", coordinate_mode="override",
        cx_mm=10.0, cy_mm=0.0, sample_size_x_mm=3.0, sample_size_y_mm=3.0,
        layer_start=1, layer_end=3, line_offset_hatch_mm=0.5,
        export_editable_vectors="0", switch_create_local_view=0,
    )
    cfg_csv = serialize_project_csv(
        GlobalConfig(base_plate_x_mm=60.0, base_plate_y_mm=60.0),
        [p1, p2],
        str(tmp_path / "exp_proj.csv"),
    )
    res = build_project_from_csv(cfg_csv, str(tmp_path / "out"), project_name="ExpProj")
    assert res["audit_report"].passed
    assert res["exported_vector_csvs"] == []

    exported = export_vectors_from_project(res["project_dir"], part_id=2, layer_spec="1,3")
    assert len(exported) == 2
    assert all(os.path.exists(p) for p in exported)
    assert os.path.basename(exported[0]) == "part_2_layer_1_vectors.csv"
    assert os.path.basename(exported[1]) == "part_2_layer_3_vectors.csv"
    vis_dir = os.path.join(res["laser1_dir"], "VisualOutput")
    assert os.path.exists(os.path.join(vis_dir, "Vector_ID_Map_Part_2_Layer_1.png"))
    assert os.path.exists(os.path.join(vis_dir, "Vector_ID_Map_Part_2_Layer_3.png"))

    rc = cli_main(["export-vectors", res["project_dir"], "--part", "1", "--layers", "2"])
    assert rc == 0
    assert os.path.exists(os.path.join(res["laser1_dir"], "EditableVectors", "part_1_layer_2_vectors.csv"))
