"""Stage 4 审计修复回归测试：锁引用计数、SSE 防死锁、分块 413、CSRF/安全头与 Schema 边界。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient

from solidifyx.web import create_app
from solidifyx.web.jobs import BuildJob, MAX_SSE_WAITERS_PER_JOB, iter_sse_events_async
from solidifyx.web.security import MaxBodySizeMiddleware, ProjectLockManager, _extract_host_port


def test_project_lock_manager_refcount_no_self_eviction() -> None:
    mgr = ProjectLockManager(max_entries=32)
    with mgr.acquire_for("proj_keep"):
        for i in range(60):
            with mgr.acquire_for(f"proj_{i}"):
                pass
        key = mgr._norm_key("proj_keep")
        assert key in mgr._locks
        assert mgr._locks[key].pin == 1
        assert mgr._locks[key].lock.depth == 1
    assert mgr._locks[mgr._norm_key("proj_keep")].pin == 0

    with mgr.acquire_many(["b_dir", "a_dir", "a_dir"]):
        assert mgr._locks[mgr._norm_key("a_dir")].lock.depth == 1
        assert mgr._locks[mgr._norm_key("b_dir")].lock.depth == 1


@pytest.mark.web
def test_sse_waiter_limit_does_not_deadlock() -> None:
    async def _run() -> None:
        loop = asyncio.get_running_loop()
        job = BuildJob(
            job_id="sse_cap",
            csv_path="a.csv",
            output_root="out",
            project_name="p",
            allow_collision=True,
            force_export_all_vectors=False,
        )
        for _ in range(MAX_SSE_WAITERS_PER_JOB):
            job._async_waiters.append((loop, asyncio.Event()))

        gen = iter_sse_events_async(job)
        first = await asyncio.wait_for(gen.__anext__(), timeout=2.0)
        assert "上限" in first
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(gen.__anext__(), timeout=2.0)
        # Lock must NOT be held after generator returns
        assert job._cond.acquire(blocking=False)
        job._cond.release()

    asyncio.run(_run())


@pytest.mark.web
def test_chunked_body_exceeding_limit_returns_413() -> None:
    async def dummy_app(scope: Dict[str, Any], receive: Any, send: Any) -> None:
        try:
            while True:
                msg = await receive()
                if not msg.get("more_body", False):
                    break
        except Exception:
            await send({"type": "http.response.start", "status": 400, "headers": []})
            await send({"type": "http.response.body", "body": b"bad"})
            return
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    mw = MaxBodySizeMiddleware(dummy_app, max_bytes=1024)
    chunks = [b"a" * 600, b"b" * 600]
    sent: List[Dict[str, Any]] = []

    async def fake_receive() -> Dict[str, Any]:
        if chunks:
            b = chunks.pop(0)
            return {"type": "http.request", "body": b, "more_body": bool(chunks)}
        return {"type": "http.request", "body": b"", "more_body": False}

    async def fake_send(msg: Dict[str, Any]) -> None:
        sent.append(msg)

    asyncio.run(mw({"type": "http", "headers": []}, fake_receive, fake_send))
    starts = [m for m in sent if m.get("type") == "http.response.start"]
    assert len(starts) == 1
    assert starts[0]["status"] == 413


@pytest.mark.web
def test_web_security_csrf_headers_unc_and_schema(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "sec_home"
    monkeypatch.setenv("SOLIDIFYX_HOME", str(home))
    assert _extract_host_port("127.0.0.1:999999") == ("", None)

    client = TestClient(create_app())
    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    assert r_health.headers.get("x-content-type-options") == "nosniff"
    assert r_health.headers.get("x-frame-options") == "DENY"
    assert r_health.headers.get("referrer-policy") == "no-referrer"
    assert r_health.headers.get("cross-origin-resource-policy") == "same-origin"

    r_root = client.get("/")
    assert r_root.status_code == 200
    assert "content-security-policy" in {k.lower() for k in r_root.headers.keys()}

    # Cross-site GET blocked on /api/*
    assert client.get("/api/health", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    # Duplicate Sec-Fetch-Site blocked
    assert client.get("/api/health", headers=[("Sec-Fetch-Site", "same-origin"), ("Sec-Fetch-Site", "same-origin")]).status_code == 403
    # Cross-origin Referer blocked on mutating request without Origin
    assert client.post("/api/user/preferences/reset", headers={"Referer": "http://evil.example/x"}).status_code == 403
    # same-site without Origin blocked on mutating request
    assert client.post("/api/user/preferences/reset", headers={"Sec-Fetch-Site": "same-site"}).status_code == 403
    # Browser-initiated sensitive POST without application/json blocked with 415
    assert client.post("/api/user/preferences/reset", headers={"Sec-Fetch-Site": "same-origin", "Content-Type": "text/plain"}, content="x").status_code == 415
    # Disabled CDN docs
    assert client.get("/docs").status_code == 404
    assert client.get("/redoc").status_code == 404

    # UNC rejected on /api/user/recent
    assert client.post("/api/user/recent", json={"kind": "project", "path": r"\\evil\share\p"}).status_code == 400
    assert client.delete("/api/user/recent", params={"kind": "project", "path": r"\\evil\share\p"}).status_code == 400

    # Strict extra="forbid" & XOR layer_start/layer_end
    assert client.post("/api/project/layer/edit", json={"project_dir": str(tmp_path), "part_id": 1, "layer_num": 1, "vec_ids": [1], "unknown": 1}).status_code == 422
    assert client.get("/api/project/layer", params={"project_dir": str(tmp_path), "layer_start": 1}).status_code == 400
    assert client.post("/api/benchmark/start", json={"schemes": ["BasicLine"] * 9}).status_code == 422
