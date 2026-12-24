"""Web 规则请求 Pydantic 校验边界、用户预设导出接口与 Benchmark SSE 端到端测试。"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from solidifyx.config.csv_serializer import serialize_project_csv
from solidifyx.models import GlobalConfig, PartConfig, SUSPICIOUS_DWELL_MAX_S
from solidifyx.web import create_app
from solidifyx.web.rules_schemas import (
    LayerBatchEditReq,
    LayerTemplateRuleReq,
    RegionStrategyRuleReq,
    RoiOverrideRuleReq,
    RulesApplyReq,
)


def test_layer_batch_edit_req_validation_boundaries() -> None:
    """验证 `LayerBatchEditReq` 拒绝未知字段、非法 vec_id、非有限数与负/零参数。"""
    base = {"project_dir": "/tmp/p", "part_id": 1, "layer_num": 1, "vec_ids": [1, 2]}
    assert LayerBatchEditReq(**base).power_mode == "keep"

    with pytest.raises(ValidationError):
        LayerBatchEditReq(**base, unknown_field=123)
    with pytest.raises(ValidationError):
        LayerBatchEditReq(**{**base, "vec_ids": []})
    with pytest.raises(ValidationError):
        LayerBatchEditReq(**{**base, "vec_ids": [0]})
    with pytest.raises(ValidationError):
        LayerBatchEditReq(**{**base, "power_mode": "set", "power_val": -1.0})
    with pytest.raises(ValidationError):
        LayerBatchEditReq(**{**base, "power_mode": "ramp", "power_val": 100.0, "power_end_val": -5.0})
    with pytest.raises(ValidationError):
        LayerBatchEditReq(**{**base, "speed_mode": "set", "speed_val": 0.0})
    with pytest.raises(ValidationError):
        LayerBatchEditReq(**{**base, "speed_mode": "ramp", "speed_val": 200.0, "speed_end_val": 0.0})
    with pytest.raises(ValidationError):
        LayerBatchEditReq(**{**base, "direction_angle_deg": math.nan})


def test_roi_and_template_rule_req_validation_boundaries() -> None:
    """验证 ROI 与模板规则请求的层区间倒挂、多边形顶点、非法分区与非有限值校验。"""
    roi_base = {
        "part_id": 1,
        "layer_start": 1,
        "layer_end": 3,
        "xmin_mm": -1.0,
        "xmax_mm": 1.0,
        "ymin_mm": -1.0,
        "ymax_mm": 1.0,
    }
    assert RoiOverrideRuleReq(**roi_base).match_mode == "midpoint"

    with pytest.raises(ValidationError):
        RoiOverrideRuleReq(**{**roi_base, "layer_start": 4, "layer_end": 2})
    with pytest.raises(ValidationError):
        RoiOverrideRuleReq(**{**roi_base, "zones": ["invalid_zone"]})
    with pytest.raises(ValidationError):
        RoiOverrideRuleReq(**{**roi_base, "polygon_xy_mm": [(0.0, 0.0), (1.0, 0.0)]})
    with pytest.raises(ValidationError):
        RoiOverrideRuleReq(**{**roi_base, "polygon_xy_mm": [(0.0, 0.0), (1.0, 0.0), (math.inf, 1.0)]})
    with pytest.raises(ValidationError):
        RoiOverrideRuleReq(**{**roi_base, "xmin_mm": math.nan})

    tpl_base = {"part_id": 1, "source_layer": 1, "target_layer_start": 2, "target_layer_end": 4}
    assert LayerTemplateRuleReq(**tpl_base).match_by == "vec_id"

    with pytest.raises(ValidationError):
        LayerTemplateRuleReq(**{**tpl_base, "target_layer_start": 5, "target_layer_end": 2})
    with pytest.raises(ValidationError):
        LayerTemplateRuleReq(**{**tpl_base, "match_vec_ids": [0]})
    with pytest.raises(ValidationError):
        LayerTemplateRuleReq(**{**tpl_base, "match_zone": "bad_zone"})
    with pytest.raises(ValidationError):
        LayerTemplateRuleReq(**{**tpl_base, "bbox_mm": (0.0, 0.0, math.nan, 1.0)})


def test_region_strategy_and_rules_apply_req_validation_boundaries() -> None:
    """验证局部策略仅允许内部填充区、驻留上限与 `RulesApplyReq` 动作校验。"""
    reg_base = {"part_id": 1, "layer_start": 1, "layer_end": 2}
    assert RegionStrategyRuleReq(**reg_base).target_strategy == "keep"

    with pytest.raises(ValidationError):
        RegionStrategyRuleReq(**{**reg_base, "zones": ["contour"]})
    with pytest.raises(ValidationError):
        RegionStrategyRuleReq(**{**reg_base, "zones": ["support"]})
    with pytest.raises(ValidationError):
        RegionStrategyRuleReq(**{**reg_base, "dwell_s": SUSPICIOUS_DWELL_MAX_S + 0.1})
    with pytest.raises(ValidationError):
        RegionStrategyRuleReq(**{**reg_base, "line_offset_mm": 0.001})
    with pytest.raises(ValidationError):
        RegionStrategyRuleReq(**{**reg_base, "layer_start": 3, "layer_end": 1})

    with pytest.raises(ValidationError):
        RulesApplyReq(project_dir="/tmp/p", action="bogus")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        RulesApplyReq(project_dir="/tmp/p", action="clear", extra_flag=True)  # type: ignore[call-arg]


@pytest.mark.web
def test_web_api_user_preset_export_roundtrip_and_404() -> None:
    """覆盖 `GET /api/user/presets/{preset_key}/export` 的内置导出、自定义闭环与 404 分支。"""
    client = TestClient(create_app(), base_url="http://127.0.0.1:8765")

    # 1. 导出内置预设
    r_builtin = client.get("/api/user/presets/adaptive_line/export")
    assert r_builtin.status_code == 200, r_builtin.text
    bundle_builtin = r_builtin.json()
    assert bundle_builtin["preset"]["fields"]["melt_strategy"] in (1, 4, 5)

    # 2. 不存在的预设返回 404
    r_miss = client.get("/api/user/presets/user:nonexistent_slug_xyz/export")
    assert r_miss.status_code == 404

    # 3. 保存 -> 导出 -> 删除 -> 重新导入闭环
    fields = dict(bundle_builtin["preset"]["fields"])
    fields["power_hatch_w"] = 188.0
    r_save = client.post(
        "/api/user/presets",
        json={"label": "ExportLoop", "description": "roundtrip test", "fields": fields},
    )
    assert r_save.status_code == 200, r_save.text
    preset_key = r_save.json()["preset"]["key"]

    r_exp = client.get(f"/api/user/presets/{preset_key}/export")
    assert r_exp.status_code == 200, r_exp.text
    bundle = r_exp.json()
    assert bundle["preset"]["fields"]["power_hatch_w"] == 188.0

    assert client.delete(f"/api/user/presets/{preset_key}").status_code == 200
    r_imp = client.post("/api/user/presets/import", json={"bundle": bundle, "overwrite": False})
    assert r_imp.status_code == 200, r_imp.text
    assert r_imp.json()["preset"]["key"] == preset_key


@pytest.mark.web
def test_web_api_benchmark_start_and_sse_stream_e2e(tmp_path: Path) -> None:
    """验证 `POST /api/benchmark/start` 与 `GET /api/build/stream/{job_id}` 的真实 HTTP SSE 闭环。"""
    cfg_csv = tmp_path / "mini_bench.csv"
    serialize_project_csv(
        GlobalConfig(base_plate_x_mm=60.0, base_plate_y_mm=60.0),
        [PartConfig(part_id=1, geometry_source="rect", sample_size_x_mm=4.0, sample_size_y_mm=4.0, layer_start=1, layer_end=2)],
        str(cfg_csv),
    )
    client = TestClient(create_app(), base_url="http://127.0.0.1:8765")
    r_start = client.post(
        "/api/benchmark/start",
        json={
            "csv_path": str(cfg_csv),
            "output_root": str(tmp_path / "bench_out"),
            "schemes": ["BasicLine", "AdaptiveFull"],
        },
    )
    assert r_start.status_code == 200, r_start.text
    job_id = r_start.json()["job_id"]

    events: list[dict] = []
    with client.stream("GET", f"/api/build/stream/{job_id}") as stream_resp:
        assert stream_resp.status_code == 200
        for line in stream_resp.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))

    ev_types = [e.get("event") for e in events]
    assert "log" in ev_types
    assert "benchmark_done" in ev_types
    done_ev = next(e for e in events if e.get("event") == "benchmark_done")
    records = done_ev["records"]
    assert len(records) == 2
    assert all(r["audit_passed"] is True for r in records)
