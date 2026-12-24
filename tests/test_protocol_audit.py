"""湖大 PBF-LB 机器文件分列精度、点/线防误判与上机前审计器测试。"""

from __future__ import annotations

import csv
import os

import pytest

from solidifyx.engine.compiler import (
    audit_project_directory,
    write_global_and_position_files,
    write_layer_txt,
)
from solidifyx.config.csv_parser import parse_csv_config
from solidifyx.config.csv_serializer import serialize_project_csv
from solidifyx.geometry.layout import PartPlacement
from solidifyx.models import GlobalConfig, PartConfig, ScanVector
from shapely.geometry import MultiPolygon, box


def _setup_minimal_project(tmp_path, empty_policy: str = "placeholder"):
    """创建用于审计单测的最小合法单零件单层工程骨架。"""
    proj_dir = str(tmp_path / "demo_proj")
    g_cfg = GlobalConfig(
        base_plate_x_mm=50.0,
        base_plate_y_mm=50.0,
        layer_thickness_um=[30.0],
        time_decimal_places=6,
        empty_layer_policy=empty_policy,  # type: ignore[arg-type]
    )
    p_cfg = PartConfig(part_id=1, geometry_source="rect", min_spot_dwell_s=0.000050)
    pl = PartPlacement(
        part_id=1,
        local_shift_xy_mm=(0.0, 0.0),
        global_cx_mm=0.0,
        global_cy_mm=0.0,
        layer_start=1,
        layer_end=2,
        global_footprint=MultiPolygon([box(-5.0, -5.0, 5.0, 5.0)]),
    )
    _, laser1_dir = write_global_and_position_files(
        proj_dir, g_cfg, [p_cfg], [pl], effective_thickness_um=[30.0, 30.0]
    )
    return proj_dir, laser1_dir, g_cfg


def test_per_column_precision_preserves_sub_ms_dwell_and_wait() -> None:
    """验证第 1~4 列按 0.001 mm 格式化，而第 6~8 列保留 6 位微秒级小数不抹零。"""
    spot = ScanVector(
        x1=1.2344,
        y1=-2.5006,
        x2=1.2344,
        y2=-2.5006,
        power_w=72.5,
        speed_or_dwell=0.000050,
        before_wait_s=0.0,
        after_wait_s=0.000250,
        is_spot=True,
    )
    row_str = spot.format_protocol_line(time_decimals=6, min_spot_dwell_s=0.000050)
    cols = row_str.split(" ")
    assert cols[:4] == ["1.234", "-2.501", "1.234", "-2.501"]
    assert cols[4] == "72.500"
    assert cols[5] == "0.000050"
    assert cols[7] == "0.000250"


def test_zero_length_collapse_after_quantization_raises() -> None:
    """验证极短非点熔向量在 0.001 mm 量化后起终点重合时被严格拦截，防止 PLC 误判为长驻留点熔。"""
    collapsed_line = ScanVector(
        x1=1.0001,
        y1=2.0001,
        x2=1.0004,
        y2=2.0004,
        power_w=100.0,
        speed_or_dwell=500.0,
        is_spot=False,
    )
    with pytest.raises(ValueError, match="起终点重合"):
        collapsed_line.format_protocol_line()


def test_audit_detects_missing_layer_and_suspicious_dwell(tmp_path) -> None:
    """验证审计器能够拦截：1) 中间层缺文件断层；2) 把扫描速度当成几百秒单点驻留时间。"""
    proj_dir, laser1_dir, g_cfg = _setup_minimal_project(tmp_path)

    # 只写第 1 层且故意塞入一个 500 秒点熔错误，漏写第 2 层
    bad_spot = ScanVector(
        x1=0.0,
        y1=0.0,
        x2=0.0,
        y2=0.0,
        power_w=100.0,
        speed_or_dwell=500.0,
        is_spot=True,
    )
    write_layer_txt(os.path.join(laser1_dir, "laser_1_part_1_layer_1.txt"), [bad_spot], g_cfg)

    report = audit_project_directory(proj_dir)
    assert not report.passed
    joined = "\n".join(report.errors)
    assert "缺少连续层文件" in joined
    assert "疑似线扫向量量化坍缩后误将扫描速度当作驻留时间" in joined


def test_empty_layer_placeholder_vs_error_policy(tmp_path) -> None:
    """验证空层 placeholder 安全占位通过审计，而 error 策略立即阻断。"""
    proj_dir, laser1_dir, g_cfg = _setup_minimal_project(tmp_path, empty_policy="placeholder")
    line_ok = ScanVector(x1=-1.0, y1=0.0, x2=1.0, y2=0.0, power_w=100.0, speed_or_dwell=500.0)
    write_layer_txt(os.path.join(laser1_dir, "laser_1_part_1_layer_1.txt"), [line_ok], g_cfg)
    # 第 2 层传入空列表 -> 触发 placeholder
    write_layer_txt(os.path.join(laser1_dir, "laser_1_part_1_layer_2.txt"), [], g_cfg)

    report = audit_project_directory(proj_dir)
    assert report.passed, f"Unexpected audit errors: {report.errors}"
    assert report.spot_vectors == 1 and report.line_vectors == 1

    # 切换 error 策略后空层应报错
    g_cfg_err = GlobalConfig(empty_layer_policy="error")
    with pytest.raises(ValueError, match="Empty_layer_policy='error'"):
        write_layer_txt(os.path.join(laser1_dir, "laser_1_part_1_layer_2.txt"), [], g_cfg_err)


def test_non_contiguous_part_ids_rejected(tmp_path) -> None:
    """验证跳号或乱序 Parts_No（如 2,5 / 1,3 / 2,1）在解析、序列化与机器写盘层均被严格拦截。"""
    for bad_ids in (["2", "5"], ["1", "3"], ["2", "1"]):
        bad_csv = tmp_path / f"bad_{'_'.join(bad_ids)}.csv"
        with open(bad_csv, "w", encoding="utf-8-sig", newline="") as f:
            csv.writer(f).writerows([
                ["Base_plate_size_x", "# X", "60", ""],
                ["Base_plate_size_y", "# Y", "60", ""],
                ["Parts_No", "# PID", bad_ids[0], bad_ids[1]],
                ["Geometry_source", "# mode", "rect", "rect"],
                ["Sample_size_x", "# sx", "3", "3"],
                ["Sample_size_y", "# sy", "3", "3"],
            ])
        with pytest.raises(ValueError, match="Parts_No"):
            parse_csv_config(str(bad_csv))

    p2 = PartConfig(part_id=2, geometry_source="rect")
    p5 = PartConfig(part_id=5, geometry_source="rect")
    with pytest.raises(ValueError, match="连续递增"):
        serialize_project_csv(GlobalConfig(60.0, 60.0), [p2, p5], str(tmp_path / "bad_ser.csv"))

    pl2 = PartPlacement(
        part_id=2, local_shift_xy_mm=(0.0, 0.0), global_cx_mm=0.0, global_cy_mm=0.0,
        layer_start=1, layer_end=1, global_footprint=MultiPolygon([box(-1.0, -1.0, 1.0, 1.0)]),
    )
    with pytest.raises(ValueError, match="连续递增"):
        write_global_and_position_files(
            str(tmp_path / "bad_comp"), GlobalConfig(60.0, 60.0), [p2], [pl2], [30.0]
        )
