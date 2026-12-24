"""方案 A + 多点折线 ROI（方向/执行序增强、转点熔/转线扫/改角度、增量重编与还原）测试。"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from shapely.geometry import Point, Polygon

from solidifyx.config.csv_serializer import serialize_project_csv
from solidifyx.models import GlobalConfig, PartConfig, ScanVector
from solidifyx.engine.override_rules import (
    OverrideRuleSet,
    RegionStrategyRule,
    RoiOverrideRule,
    apply_batch_edit_to_vectors,
    apply_ruleset_to_layer,
    build_roi_multipolygon,
    normalize_polygon_points,
)
from solidifyx.engine.pipeline import compile_project_from_csv
from solidifyx.engine.project_replan import check_project_replan_capability, replan_project_layers
from solidifyx.engine.vector_io import import_machine_txt_to_vectors
from solidifyx.web.app import create_app


def _write_holed_cli(path: Path) -> str:
    """生成 2 层带中心内孔的 12x12 mm CLI 2.0 算例。"""
    lines = [
        "$$HEADERSTART",
        "$$ASCII",
        "$$UNITS/1.000000",
        "$$VERSION/200",
        "$$LAYERS/2",
        "$$HEADEREND",
        "$$GEOMETRYSTART",
        "$$LAYER/0.030000",
        "$$POLYLINE/1,1,5,-6.0,-6.0,6.0,-6.0,6.0,6.0,-6.0,6.0,-6.0,-6.0",
        "$$POLYLINE/2,0,5,-1.5,-1.5,-1.5,1.5,1.5,1.5,1.5,-1.5,-1.5,-1.5",
        "$$LAYER/0.060000",
        "$$POLYLINE/1,1,5,-6.0,-6.0,6.0,-6.0,6.0,6.0,-6.0,6.0,-6.0,-6.0",
        "$$POLYLINE/2,0,5,-1.5,-1.5,-1.5,1.5,1.5,1.5,1.5,-1.5,-1.5,-1.5",
        "$$GEOMETRYEND",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="ascii")
    return str(path)


def test_direction_modes_and_reverse_order() -> None:
    vecs = [
        ScanVector(0.0, 0.0, 2.0, 0.0, 100.0, 500.0, vec_id=1, exec_order=1),
        ScanVector(0.0, 1.0, 2.0, 1.0, 100.0, 500.0, vec_id=2, exec_order=2),
        ScanVector(2.0, 2.0, 0.0, 2.0, 100.0, 500.0, vec_id=3, exec_order=3),
    ]
    # align_angle -> 180°（全部朝 -X 方向）
    apply_batch_edit_to_vectors(vecs, [0, 1, 2], direction_mode="align_angle", direction_angle_deg=180.0)
    for v in vecs:
        x1, _, x2, _ = v.effective_endpoints()
        assert x2 < x1

    # serpentine -> 相邻线扫方向点积严格 < 0
    apply_batch_edit_to_vectors(vecs, [0, 1, 2], direction_mode="serpentine")
    dirs = [(v.effective_endpoints()[2] - v.effective_endpoints()[0], v.effective_endpoints()[3] - v.effective_endpoints()[1]) for v in vecs]
    assert dirs[0][0] * dirs[1][0] + dirs[0][1] * dirs[1][1] < 0
    assert dirs[1][0] * dirs[2][0] + dirs[1][1] * dirs[2][1] < 0

    # reverse_order -> vec_id 执行顺序倒置为 [3, 2, 1]
    apply_batch_edit_to_vectors(vecs, [0, 1, 2], reverse_order=True)
    assert [v.vec_id for v in vecs] == [3, 2, 1]
    assert [v.exec_order for v in vecs] == [1, 2, 3]


def test_polygon_roi_normalization_and_self_intersection() -> None:
    # 过滤重复闭合末点
    pts = normalize_polygon_points([[0, 0], [3, 0], [3, 3], [0, 3], [0, 0]])
    assert pts is not None and len(pts) == 4

    # 非法少于 3 点
    with pytest.raises(ValueError):
        normalize_polygon_points([[0, 0], [1, 1]])

    # bowtie 自相交折线经 make_valid 修复后仍合法且非空
    bowtie = [(0.0, 0.0), (4.0, 4.0), (4.0, 0.0), (0.0, 4.0)]
    mp = build_roi_multipolygon(0, 0, 0, 0, polygon_xy_mm=bowtie)
    assert mp.is_valid and not mp.is_empty and mp.area > 1.0

    # 非凸 L 形多边形 ROI 参数覆盖匹配
    l_poly = [(0.0, 0.0), (5.0, 0.0), (5.0, 2.0), (2.0, 2.0), (2.0, 5.0), (0.0, 5.0)]
    vecs = [
        ScanVector(1.0, 1.0, 1.5, 1.0, 100.0, 500.0, vec_id=1, exec_order=1),  # inside L
        ScanVector(3.5, 3.5, 4.0, 3.5, 100.0, 500.0, vec_id=2, exec_order=2),  # outside notch
    ]
    rs = OverrideRuleSet(
        roi_rules=[
            RoiOverrideRule(
                part_id=1, layer_start=1, layer_end=1,
                xmin_mm=0, xmax_mm=5, ymin_mm=0, ymax_mm=5,
                polygon_xy_mm=l_poly, power_w=177.0,
            )
        ]
    )
    hits = apply_ruleset_to_layer(vecs, 1, 1, rs)
    assert hits == 1
    assert vecs[0].power_w == 177.0
    assert vecs[1].power_w == 100.0


def test_cli_polygon_roi_to_spot_and_angle_and_full_line_promotion(tmp_path: Path) -> None:
    cli_path = _write_holed_cli(tmp_path / "holed.cli")
    gcfg = GlobalConfig(base_plate_x_mm=60.0, base_plate_y_mm=60.0)
    p1 = PartConfig(
        part_id=1,
        geometry_source="cli",
        cli_file_path=cli_path,
        melt_strategy=1,
        pure_scan_mode="full_line",
        switch_short_vec_control=0,
        switch_adaptive_zoning=0,
        switch_interlayer_rotate=0,
        rotate_angle_deg=0.0,
        line_offset_hatch_mm=0.45,
        spot_offset_x_mm=0.5,
        spot_offset_y_mm=0.5,
        spot_dwell_time_s=[0.002],
        min_spot_dwell_s=0.000050,
        export_editable_vectors="all",
    )
    cfg_csv = serialize_project_csv(gcfg, [p1], str(tmp_path / "holed.csv"))
    res = compile_project_from_csv(cfg_csv, str(tmp_path / "out"), project_name="HoledProj")
    proj_dir = res["project_dir"]
    assert res["audit_report"].passed
    ok, _ = check_project_replan_capability(proj_dir)
    assert ok

    # L 形多点折线覆盖右下象限（包含局部转蜂窝点熔）+ full_line 自动升格 adaptive
    l_poly = [(1.8, -5.5), (5.5, -5.5), (5.5, -1.8), (1.8, -1.8)]
    rs = OverrideRuleSet(
        region_strategy_rules=[
            RegionStrategyRule(
                part_id=1,
                layer_start=2,
                layer_end=2,
                polygon_xy_mm=l_poly,
                target_strategy="spot_hex",
                power_w=95.0,
                dwell_s=0.002,
            )
        ]
    )
    replan_res = replan_project_layers(proj_dir, rs)
    assert replan_res["audit_report"].passed, replan_res["audit_report"].errors
    assert 1 in replan_res["promoted_parts"]

    l1_vecs = import_machine_txt_to_vectors(os.path.join(proj_dir, "laser1", "laser_1_part_1_layer_1.txt"))
    l2_vecs = import_machine_txt_to_vectors(os.path.join(proj_dir, "laser1", "laser_1_part_1_layer_2.txt"))
    assert sum(1 for v in l1_vecs if v.is_spot) == 0  # 第 1 层未受影响
    spots_l2 = [v for v in l2_vecs if v.is_spot]
    lines_l2 = [v for v in l2_vecs if not v.is_spot]
    assert len(spots_l2) > 0 and len(lines_l2) > 0

    hole = Polygon([(-1.5, -1.5), (1.5, -1.5), (1.5, 1.5), (-1.5, 1.5)])
    roi_poly = Polygon(l_poly).buffer(0.05)
    for sp in spots_l2:
        pt = Point(sp.x1, sp.y1)
        assert not hole.contains(pt)
        assert roi_poly.covers(pt)

    # 验证同一工程再加一条 45° 绝对角度 + 统一单向线扫规则到第 1 层
    angle_poly = [(-5.5, 2.0), (-2.0, 2.0), (-2.0, 5.5), (-5.5, 5.5)]
    rs.region_strategy_rules.append(
        RegionStrategyRule(
            part_id=1,
            layer_start=1,
            layer_end=1,
            polygon_xy_mm=angle_poly,
            target_strategy="line",
            angle_mode="absolute",
            angle_deg=45.0,
            direction_mode="align_angle",
            direction_angle_deg=45.0,
            power_w=133.0,
        )
    )
    replan_l1 = replan_project_layers(proj_dir, rs, target_layers_by_part={1: [1]})
    assert replan_l1["audit_report"].passed, replan_l1["audit_report"].errors
    l1_after = import_machine_txt_to_vectors(os.path.join(proj_dir, "laser1", "laser_1_part_1_layer_1.txt"))
    ang_vecs = [v for v in l1_after if not v.is_spot and abs(v.power_w - 133.0) < 0.01]
    assert len(ang_vecs) > 0
    for v in ang_vecs:
        ang = math.degrees(math.atan2(v.y2 - v.y1, v.x2 - v.x1))
        assert abs(ang - 45.0) < 0.6, f"Expected ~45 deg, got {ang}"


def test_rect_mode_polygon_roi_replan_to_spot_and_delta_angle(tmp_path: Path) -> None:
    p = PartConfig(
        part_id=1,
        geometry_source="rect",
        coordinate_mode="override",
        sample_size_x_mm=10.0,
        sample_size_y_mm=10.0,
        layer_start=1,
        layer_end=1,
        melt_strategy=1,
        pure_scan_mode="adaptive",
        switch_interlayer_rotate=0,
        rotate_angle_deg=0.0,
        line_offset_hatch_mm=0.5,
        spot_offset_x_mm=0.5,
        spot_offset_y_mm=0.5,
        spot_dwell_time_s=[0.002],
        min_spot_dwell_s=0.000050,
    )
    cfg_csv = serialize_project_csv(GlobalConfig(40.0, 40.0), [p], str(tmp_path / "rect.csv"))
    res = compile_project_from_csv(cfg_csv, str(tmp_path / "out"), project_name="RectProj")
    proj_dir = res["project_dir"]
    assert res["audit_report"].passed

    # delta +90°（rect 默认 block 0 是 90°，+90° 后为 0°/180° 水平线）+ 右上角转矩形点熔
    rs = OverrideRuleSet(
        region_strategy_rules=[
            RegionStrategyRule(
                part_id=1,
                layer_start=1,
                layer_end=1,
                polygon_xy_mm=[(-4.0, -4.0), (-0.5, -4.0), (-0.5, -0.5), (-4.0, -0.5)],
                target_strategy="line",
                angle_mode="delta",
                angle_deg=90.0,
                power_w=145.0,
            ),
            RegionStrategyRule(
                part_id=1,
                layer_start=1,
                layer_end=1,
                polygon_xy_mm=[(0.5, 0.5), (4.0, 0.5), (4.0, 4.0), (0.5, 4.0)],
                target_strategy="spot_rect",
                power_w=88.0,
                dwell_s=0.002,
            ),
        ]
    )
    rep_res = replan_project_layers(proj_dir, rs)
    assert rep_res["audit_report"].passed, rep_res["audit_report"].errors
    vecs = import_machine_txt_to_vectors(os.path.join(proj_dir, "laser1", "laser_1_part_1_layer_1.txt"))
    assert any(v.is_spot and abs(v.power_w - 88.0) < 0.01 for v in vecs)
    rot_lines = [v for v in vecs if not v.is_spot and abs(v.power_w - 145.0) < 0.01]
    assert len(rot_lines) > 0
    for v in rot_lines:
        assert abs(v.y2 - v.y1) < 0.02  # 水平扫描线


@pytest.mark.web
def test_web_api_region_replan_incremental_remove_and_validation(tmp_path: Path) -> None:
    cli_path = _write_holed_cli(tmp_path / "api_part.cli")
    p1 = PartConfig(
        part_id=1,
        geometry_source="cli",
        cli_file_path=cli_path,
        melt_strategy=1,
        pure_scan_mode="adaptive",
        line_offset_hatch_mm=0.5,
        spot_offset_x_mm=0.5,
        spot_offset_y_mm=0.5,
        min_spot_dwell_s=0.000050,
        export_editable_vectors="all",
    )
    cfg_csv = serialize_project_csv(GlobalConfig(60.0, 60.0), [p1], str(tmp_path / "api.csv"))
    app = create_app()
    client = TestClient(app)

    start_res = client.post(
        "/api/build/start",
        json={"csv_path": cfg_csv, "output_root": str(tmp_path / "out"), "project_name": "ApiReplan", "force_export_all_vectors": True},
    )
    assert start_res.status_code == 200
    job_id = start_res.json()["job_id"]
    events = []
    with client.stream("GET", f"/api/build/stream/{job_id}") as stream:
        for line in stream.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    proj_dir = [e for e in events if e.get("event") == "done"][0]["project_dir"]

    opened = client.post("/api/project/open", json={"project_dir": proj_dir}).json()
    assert opened["supports_region_replan"] is True

    l1_txt = Path(proj_dir) / "laser1" / "laser_1_part_1_layer_1.txt"
    l2_txt = Path(proj_dir) / "laser1" / "laser_1_part_1_layer_2.txt"
    l1_mtime_before = l1_txt.stat().st_mtime_ns
    l1_text_before = l1_txt.read_text(encoding="utf-8")
    l2_text_orig = l2_txt.read_text(encoding="utf-8")
    time.sleep(0.02)

    # 非法 2 点折线应被 422 拦截
    bad_poly = client.post(
        "/api/project/rules/apply",
        json={
            "project_dir": proj_dir,
            "action": "add_region_strategy",
            "region_strategy_rule": {
                "part_id": 1, "layer_start": 2, "layer_end": 2,
                "polygon_xy_mm": [[0.0, 0.0], [1.0, 1.0]],
                "target_strategy": "spot_hex",
            },
        },
    )
    assert bad_poly.status_code == 422

    # 仅重规划 Layer 2 右上多边形 -> Layer 1 文件不应被触碰
    add_res = client.post(
        "/api/project/rules/apply",
        json={
            "project_dir": proj_dir,
            "action": "add_region_strategy",
            "region_strategy_rule": {
                "part_id": 1,
                "layer_start": 2,
                "layer_end": 2,
                "polygon_xy_mm": [[2.0, 2.0], [5.5, 2.0], [5.5, 5.5], [2.0, 5.5]],
                "zones": ["core", "downskin", "upskin"],
                "target_strategy": "spot_hex",
                "dwell_s": 0.002,
                "note": "api poly spot",
            },
        },
    )
    assert add_res.status_code == 200, add_res.text
    add_data = add_res.json()
    assert add_data["audit_report"]["passed"] is True
    assert l1_txt.stat().st_mtime_ns == l1_mtime_before
    assert l1_txt.read_text(encoding="utf-8") == l1_text_before
    assert any(v.is_spot for v in import_machine_txt_to_vectors(str(l2_txt)))

    # 多点折线 add_roi 方向/顺序覆盖
    roi_res = client.post(
        "/api/project/rules/apply",
        json={
            "project_dir": proj_dir,
            "action": "add_roi",
            "roi_rule": {
                "part_id": 1,
                "layer_start": 1,
                "layer_end": 1,
                "xmin_mm": -5.0, "xmax_mm": 5.0, "ymin_mm": -5.0, "ymax_mm": 5.0,
                "polygon_xy_mm": [[-5.0, -5.0], [0.0, -5.0], [0.0, 0.0], [-5.0, 0.0]],
                "direction_mode": "align_angle",
                "direction_angle_deg": 0.0,
                "reverse_order": True,
            },
        },
    )
    assert roi_res.status_code == 200 and roi_res.json()["audit_report"]["passed"] is True

    # 删除 region_strategy 规则 -> 自动增量还原 Layer 2 为原始轨迹
    rm_res = client.post(
        "/api/project/rules/apply",
        json={
            "project_dir": proj_dir,
            "action": "remove_rule",
            "remove_kind": "region_strategy",
            "remove_index": 0,
        },
    )
    assert rm_res.status_code == 200, rm_res.text
    assert rm_res.json()["audit_report"]["passed"] is True
    assert len(rm_res.json()["ruleset"]["region_strategy_rules"]) == 0
    assert l2_txt.read_text(encoding="utf-8") == l2_text_orig


def test_new_modules_zero_gui_and_line_limit() -> None:
    script = (
        "import sys; "
        "sys.modules['tkinter'] = None; "
        "sys.modules['matplotlib'] = None; "
        "import solidifyx.engine.region_rules, solidifyx.planner.region_replan, solidifyx.engine.project_replan; "
        "print('OK')"
    )
    proc = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr

    src_root = Path(__file__).resolve().parent.parent / "src" / "solidifyx"
    for py_file in src_root.rglob("*.py"):
        line_cnt = len(py_file.read_text(encoding="utf-8").splitlines())
        assert line_cnt <= 600, f"{py_file} has {line_cnt} lines (> 600)"
