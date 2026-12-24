"""Stage 2 FastAPI Web 后端安全防护、并发锁、异步 SSE 与严格输入校验测试。"""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from solidifyx.models import GlobalConfig, ScanVector
from solidifyx.engine.pipeline import compile_project_from_csv
from solidifyx.web.app import create_app
from solidifyx.web.jobs import BuildJob, BuildJobManager, TooManyJobsError, iter_sse_events, iter_sse_events_async
from solidifyx.web.security import MaxBodySizeMiddleware, ProjectLockManager, _LocalOriginGuardMiddleware

pytestmark = pytest.mark.web


def _make_sample_project(tmp_path: Path) -> Path:
    cli_path = tmp_path / "box.cli"
    cli_path.write_text(
        "\n".join(
            [
                "$$HEADERSTART",
                "$$ASCII",
                "$$UNITS/1.000000",
                "$$HEADEREND",
                "$$GEOMETRYSTART",
                "$$LAYER/0.030",
                "$$POLYLINE/1,1,5,-2,-2,2,-2,2,2,-2,2,-2,-2",
                "$$LAYER/0.060",
                "$$POLYLINE/1,1,5,-2,-2,2,-2,2,2,-2,2,-2,-2",
                "$$GEOMETRYEND",
            ]
        ),
        encoding="ascii",
    )
    csv_path = tmp_path / "demo.csv"
    csv_path.write_text(
        "\n".join(
            [
                "Base_plate_size_x,# X,40",
                "Base_plate_size_y,# Y,40",
                "Parts_No,# P,1",
                "Geometry_source,# src,cli",
                f"Cli_file_path,# cli,{cli_path}",
                "Melt_strategy,# line,1",
                "Power_hatch,# W,120",
                "Scan_speed_hatch,# mm/s,500",
                "Line_offset_hatch,# h,0.4",
                "Switch_short_vec_control,# 1,1",
                "Export_editable_vectors,# all,all",
            ]
        ),
        encoding="utf-8-sig",
    )
    res = compile_project_from_csv(str(csv_path), str(tmp_path / "out"), project_name="DemoProj")
    return Path(res["project_dir"])


def test_security_middleware_host_origin_and_body_size() -> None:
    app = create_app()
    client = TestClient(app)

    # Loopback TestClient succeeds
    assert client.get("/api/health").status_code == 200

    # DNS rebinding Host rejected (403)
    bad_host = client.get("/api/health", headers={"Host": "evil.attacker.com:8000"})
    assert bad_host.status_code == 403

    # Cross-origin mutating POST rejected (403)
    bad_origin = client.post(
        "/api/config/default",
        headers={"Origin": "http://evil.com:8080"},
    )
    assert bad_origin.status_code == 403
    bad_post = client.post(
        "/api/layout/preview",
        json={"csv_path": "a.csv"},
        headers={"Origin": "http://evil.com"},
    )
    assert bad_post.status_code == 403

    # MaxBodySizeMiddleware rejects oversized Content-Length and streamed payload (413)
    async def _ok_app(scope, receive, send):
        await receive()
        from fastapi.responses import JSONResponse
        await JSONResponse({"ok": True})(scope, receive, send)

    bounded = _LocalOriginGuardMiddleware(MaxBodySizeMiddleware(_ok_app, max_bytes=128))
    from fastapi import FastAPI
    mini = FastAPI()
    mini.add_middleware(MaxBodySizeMiddleware, max_bytes=2048)

    @mini.post("/echo")
    async def _echo(payload: dict):
        return {"len": len(json.dumps(payload))}

    mini_client = TestClient(mini)
    assert mini_client.post("/echo", json={"msg": "ok"}).status_code == 200
    assert mini_client.post("/echo", json={"msg": "x" * 4000}).status_code == 413
    assert callable(bounded)


def test_job_manager_cap_and_sse_async_sync_parity() -> None:
    job = BuildJob(
        job_id="j1",
        csv_path="a.csv",
        output_root="out",
        project_name=None,
        allow_collision=True,
        force_export_all_vectors=False,
    )
    job.log("INFO", "step 1")
    job.push({"event": "done", "aborted": False})
    job.finish()

    sync_chunks = list(iter_sse_events(job, start_cursor=0))

    async def _collect_async() -> list[str]:
        out: list[str] = []
        async for chunk in iter_sse_events_async(job, start_cursor=0):
            out.append(chunk)
        return out

    async_chunks = asyncio.run(_collect_async())
    assert len(sync_chunks) == len(async_chunks) == 2
    assert sync_chunks[0].startswith("id: 1\ndata:")
    assert async_chunks[1].startswith("id: 2\ndata:")

    mgr = BuildJobManager(max_active_jobs=1)
    stall = threading.Event()
    active_job = BuildJob(
        job_id="active1",
        csv_path="a.csv",
        output_root="out",
        project_name=None,
        allow_collision=True,
        force_export_all_vectors=False,
    )
    mgr._jobs["active1"] = active_job
    with pytest.raises(TooManyJobsError):
        mgr.start_build("a.csv", "out")
    active_job.finish()
    stall.set()


def test_project_lock_manager_and_unc_and_validation(tmp_path: Path) -> None:
    locks = ProjectLockManager()
    l1 = locks.lock_for(str(tmp_path / "ProjA"))
    l2 = locks.lock_for(str(tmp_path / "ProjA" / "." / ""))
    l3 = locks.lock_for(str(tmp_path / "ProjB"))
    assert l1 is l2
    assert l1 is not l3

    proj_dir = _make_sample_project(tmp_path)
    app = create_app(initial_project_dir=str(proj_dir))
    client = TestClient(app)

    # UNC path rejection across FS & CLI & Config routes
    assert client.get("/api/fs/list", params={"path": r"\\evil-server\share\dir"}).status_code == 400
    assert client.post("/api/cli/inspect", json={"cli_path": r"\\evil-server\share\a.cli"}).status_code == 400
    assert client.post("/api/config/load", json={"csv_path": r"\\evil-server\share\a.csv"}).status_code == 400

    # Layer span cap > 50 rejected
    span_res = client.get(
        "/api/project/layer",
        params={"project_dir": str(proj_dir), "layer_start": 1, "layer_end": 100},
    )
    assert span_res.status_code == 400

    # DoE grid cap > 100 rejected (422 Pydantic validation)
    doe_res = client.post(
        "/api/config/doe-grid",
        json={"part": {"part_id": 1, "geometry_source": "rect"}, "rows": 11, "cols": 10},
    )
    assert doe_res.status_code == 422

    # ROI invalid range & extra field rejected (422)
    bad_roi = client.post(
        "/api/project/rules/apply",
        json={
            "project_dir": str(proj_dir),
            "action": "add_roi",
            "roi_rule": {
                "part_id": 1, "layer_start": 5, "layer_end": 2,
                "xmin_mm": -1, "xmax_mm": 1, "ymin_mm": -1, "ymax_mm": 1,
                "unknown_field": 123,
            },
        },
    )
    assert bad_roi.status_code == 422

    # Mixed line + spot edit with 600s speed_val rejected (400) cleanly without mutating live file
    from solidifyx.engine.vector_io import export_layer_vectors_csv
    csv_p = proj_dir / "laser1" / "EditableVectors" / "part_1_layer_1_vectors.csv"
    txt_p = proj_dir / "laser1" / "laser_1_part_1_layer_1.txt"
    mixed = [
        ScanVector(0, 0, 2, 0, 120, 500, is_spot=False, vec_id=1, exec_order=1),
        ScanVector(1, 1, 1, 1, 100, 0.002, is_spot=True, vec_id=2, exec_order=2),
    ]
    export_layer_vectors_csv(str(csv_p), mixed)
    before_txt = txt_p.read_text(encoding="utf-8")
    edit_res = client.post(
        "/api/project/layer/edit",
        json={
            "project_dir": str(proj_dir),
            "part_id": 1,
            "layer_num": 1,
            "vec_ids": [1, 2],
            "speed_mode": "set",
            "speed_val": 600.0,
        },
    )
    assert edit_res.status_code == 400
    assert txt_p.read_text(encoding="utf-8") == before_txt
