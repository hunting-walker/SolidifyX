"""SolidifyX v2.0 FastAPI Web 工作台接口、SSE 流式编译、零抽稀分层轨迹与版本解析测试。"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from solidifyx.csv_serializer import serialize_project_csv
from solidifyx.models import GlobalConfig, PartConfig
from solidifyx.vector_io import import_machine_txt_to_vectors
from solidifyx.version_info import resolve_display_version
from solidifyx.web import create_app


def _write_demo_cli(path: Path) -> str:
    lines = [
        "$$HEADERSTART",
        "$$ASCII",
        "$$UNITS/1.000000",
        "$$VERSION/200",
        "$$LAYERS/2",
        "$$HEADEREND",
        "$$GEOMETRYSTART",
        "$$LAYER/0.030000",
        "$$POLYLINE/1,1,5,-4.0,-4.0,4.0,-4.0,4.0,4.0,-4.0,4.0,-4.0,-4.0",
        "$$POLYLINE/2,0,5,-1.2,-1.2,-1.2,1.2,1.2,1.2,1.2,-1.2,-1.2,-1.2",
        "$$LAYER/0.060000",
        "$$POLYLINE/1,1,5,-4.6,-4.0,4.6,-4.0,4.6,4.0,-4.6,4.0,-4.6,-4.0",
        "$$POLYLINE/2,0,5,-1.2,-1.2,-1.2,1.2,1.2,1.2,1.2,-1.2,-1.2,-1.2",
        "$$GEOMETRYEND",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="ascii")
    return str(path)


def test_web_api_end_to_end_sse_build_open_and_layer_fallback(tmp_path: Path) -> None:
    """全面验证 Web API：健康检查、文件浏览、排布预览、SSE 编译、工程打开、CSV/TXT 零抽稀读取及离线静态资源。"""
    app = create_app()
    client = TestClient(app)

    # 1) 健康检查、预设列表、模板导出、目录浏览与离线首页
    h = client.get("/api/health")
    assert h.status_code == 200 and h.json()["status"] == "ok"

    presets = client.get("/api/presets")
    assert presets.status_code == 200 and len(presets.json()["presets"]) >= 5

    tpl_csv = tmp_path / "tpl.csv"
    exp_res = client.post("/api/template/export", json={"out_path": str(tpl_csv)})
    assert exp_res.status_code == 200 and tpl_csv.exists()

    fs_res = client.get("/api/fs/list", params={"path": str(tmp_path)})
    assert fs_res.status_code == 200
    assert any(e["name"] == "tpl.csv" for e in fs_res.json()["entries"])

    root_html = client.get("/")
    assert root_html.status_code == 200
    assert "http://" not in root_html.text and "https://" not in root_html.text
    js_match = re.search(r'src="(/assets/[^"]+\.js)"', root_html.text)
    assert js_match is not None
    js_res = client.get(js_match.group(1))
    assert js_res.status_code == 200
    assert "javascript" in js_res.headers.get("content-type", "").lower()
    assert js_res.headers.get("cache-control") == "no-store"
    etag = js_res.headers.get("etag", '"dummy"')
    js_reval = client.get(js_match.group(1), headers={"If-None-Match": etag})
    assert js_reval.status_code == 200
    assert "javascript" in js_reval.headers.get("content-type", "").lower()

    # 2) 排布预览接口
    cli_path = _write_demo_cli(tmp_path / "web_part.cli")
    p1 = PartConfig(
        part_id=1,
        geometry_source="cli",
        cli_file_path=cli_path,
        coordinate_mode="keep_magics",
        line_offset_hatch_mm=0.45,
        export_editable_vectors="1",
    )
    cfg_csv = serialize_project_csv(GlobalConfig(60.0, 60.0), [p1], str(tmp_path / "web_cfg.csv"))

    prev = client.post("/api/layout/preview", json={"csv_path": cfg_csv})
    assert prev.status_code == 200
    prev_data = prev.json()
    assert prev_data["has_severe_collision"] is False
    assert len(prev_data["parts"]) == 1
    assert len(prev_data["parts"][0]["polygons"][0]["holes"]) == 1

    # 3) SSE 流式编译并校验 audit_report.passed == True
    out_root = tmp_path / "web_out"
    start_res = client.post(
        "/api/build/start",
        json={
            "csv_path": cfg_csv,
            "output_root": str(out_root),
            "project_name": "WebDemo",
            "allow_collision": True,
            "force_export_all_vectors": False,
        },
    )
    assert start_res.status_code == 200
    job_id = start_res.json()["job_id"]

    sse_events: list[dict] = []
    with client.stream("GET", f"/api/build/stream/{job_id}") as stream:
        assert stream.status_code == 200
        for line in stream.iter_lines():
            if line.startswith("data: "):
                sse_events.append(json.loads(line[6:]))

    done_evts = [e for e in sse_events if e.get("event") == "done"]
    assert len(done_evts) == 1
    done_evt = done_evts[0]
    assert done_evt["aborted"] is False
    assert done_evt["audit_report"]["passed"] is True
    assert any(e.get("event") == "layer" for e in sse_events)

    proj_dir = done_evt["project_dir"]

    # 4) 打开工程接口
    opened = client.post("/api/project/open", json={"project_dir": proj_dir})
    assert opened.status_code == 200
    open_data = opened.json()
    assert open_data["manifest"]["total_layers"] == 2
    assert open_data["audit_report"]["passed"] is True

    # 5) 分层轨迹读取：Layer 1 走 CSV 保留语义分区，Layer 2 自动回退 TXT 且零抽稀
    l1 = client.get(
        "/api/project/layer",
        params={"project_dir": proj_dir, "part_id": 1, "layer_num": 1},
    )
    assert l1.status_code == 200
    l1_data = l1.json()
    assert l1_data["slices"][0]["source"] == "csv"
    txt1_cnt = len(import_machine_txt_to_vectors(os.path.join(proj_dir, "laser1", "laser_1_part_1_layer_1.txt")))
    assert l1_data["slices"][0]["count"] >= txt1_cnt

    l2 = client.get(
        "/api/project/layer",
        params={"project_dir": proj_dir, "part_id": 1, "layer_num": 2, "include_prev": True},
    )
    assert l2.status_code == 200
    l2_data = l2.json()
    assert len(l2_data["slices"]) == 2
    assert l2_data["slices"][1]["source"] == "txt"
    txt2_cnt = len(import_machine_txt_to_vectors(os.path.join(proj_dir, "laser1", "laser_1_part_1_layer_2.txt")))
    assert l2_data["slices"][1]["count"] == txt2_cnt


def test_version_info_release_hash_and_dirty_matrix(tmp_path: Path) -> None:
    """验证版本号解析：未提交 dirty、非 release 附带短 hash+dirty、精确 tag 为纯版本号。"""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "pyproject.toml").write_text('[project]\nname = "solidifyx"\nversion = "2.0.0"\n', encoding="utf-8")

    def _git(*args: str) -> str:
        res = subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True, check=True)
        return res.stdout.strip()

    _git("init")
    _git("config", "user.name", "Tester")
    _git("config", "user.email", "tester@example.com")
    assert resolve_display_version(repo_dir=str(repo)) == "2.0.0+dirty"

    _git("add", "pyproject.toml")
    _git("commit", "-m", "init")
    v_commit = resolve_display_version(repo_dir=str(repo))
    assert re.match(r"^2\.0\.0\+g[0-9a-f]{7}$", v_commit), v_commit

    (repo / "pyproject.toml").write_text('[project]\nname = "solidifyx"\nversion = "2.0.0"\n# edit\n', encoding="utf-8")
    v_dirty = resolve_display_version(repo_dir=str(repo))
    assert re.match(r"^2\.0\.0\+g[0-9a-f]{7}\.dirty$", v_dirty), v_dirty

    _git("add", "pyproject.toml")
    _git("commit", "-m", "release prep")
    _git("tag", "v2.0.0")
    assert resolve_display_version(repo_dir=str(repo)) == "2.0.0"

    (repo / "extra.txt").write_text("untracked", encoding="utf-8")
    assert resolve_display_version(repo_dir=str(repo)) == "2.0.0+dirty"
