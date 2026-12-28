"""SolidifyX v2.0 FastAPI Web 工作台接口、SSE 流式编译、零抽稀分层轨迹与版本解析测试。"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from solidifyx.config.csv_serializer import serialize_project_csv
from solidifyx.models import GlobalConfig, PartConfig
from solidifyx.engine.vector_io import import_machine_txt_to_vectors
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


@pytest.mark.web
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
    dist_index = Path(__file__).resolve().parents[1] / "frontend" / "dist" / "index.html"
    if dist_index.is_file():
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
    else:
        assert "frontend/dist/index.html" in root_html.text
        assert "pnpm --dir frontend build" in root_html.text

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
    assert done_evt["generated_plots_count"] == 0
    assert any(e.get("event") == "layer" for e in sse_events)

    proj_dir = done_evt["project_dir"]
    assert not (Path(proj_dir) / "VisualOutput").exists()
    assert not any(p.is_dir() for p in (Path(proj_dir) / "laser1").iterdir())

    # 3b) 显式开启 generate_visuals=True 时在工程根目录 VisualOutput/ 生成离线检查图，laser1/ 仍保持纯机台文件
    vis_start_res = client.post(
        "/api/build/start",
        json={
            "csv_path": cfg_csv,
            "output_root": str(out_root),
            "project_name": "WebDemoVis",
            "allow_collision": True,
            "force_export_all_vectors": False,
            "generate_visuals": True,
        },
    )
    assert vis_start_res.status_code == 200
    vis_job_id = vis_start_res.json()["job_id"]
    vis_events: list[dict] = []
    with client.stream("GET", f"/api/build/stream/{vis_job_id}") as stream:
        assert stream.status_code == 200
        for line in stream.iter_lines():
            if line.startswith("data: "):
                vis_events.append(json.loads(line[6:]))
    vis_done = [e for e in vis_events if e.get("event") == "done"][0]
    assert vis_done["aborted"] is False
    assert vis_done["audit_report"]["passed"] is True
    assert vis_done["generated_plots_count"] >= 1
    vis_proj_dir = Path(vis_done["project_dir"])
    assert (vis_proj_dir / "VisualOutput" / "Overview_Part_Layout.png").is_file()
    assert not any(p.is_dir() for p in (vis_proj_dir / "laser1").iterdir())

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

    # 6) SFX1 二进制传输帧与 JSON 一致，且修改 CSV 后 mtime-LRU 自动失效返回新值
    import struct
    import numpy as np
    bin_res = client.get(
        "/api/project/layer",
        params={"project_dir": proj_dir, "part_id": 1, "layer_num": 2, "include_prev": True, "format": "bin"},
    )
    assert bin_res.status_code == 200
    assert bin_res.headers.get("content-type", "").startswith("application/octet-stream")
    raw_bin = bin_res.content
    assert raw_bin[:4] == b"SFX1"
    hdr_len = struct.unpack_from("<I", raw_bin, 4)[0]
    hdr = json.loads(raw_bin[8 : 8 + hdr_len].decode("utf-8"))
    assert hdr["stats"] == l2_data["stats"]
    assert len(hdr["slices"]) == len(l2_data["slices"])
    off = 8 + hdr_len + (-(8 + hdr_len) % 4)
    for meta_sl, json_sl in zip(hdr["slices"], l2_data["slices"]):
        cnt = meta_sl["count"]
        coords = np.frombuffer(raw_bin, dtype="<f4", count=cnt * 4, offset=off).tolist()
        off += cnt * 16
        params_arr = np.frombuffer(raw_bin, dtype="<f4", count=cnt * 4, offset=off).tolist()
        off += cnt * 16
        meta_arr = np.frombuffer(raw_bin, dtype="<i4", count=cnt * 6, offset=off).tolist()
        off += cnt * 24
        flags_arr = np.frombuffer(raw_bin, dtype=np.uint8, count=cnt, offset=off).tolist()
        off += cnt + ((-cnt) % 4)
        assert np.allclose(coords, json_sl["coords"], atol=1e-4)
        assert np.allclose(params_arr, json_sl["params"], atol=1e-4)
        assert meta_arr == json_sl["meta"]
        assert flags_arr == json_sl["flags"]
    assert off == len(raw_bin)
    assert client.get("/api/project/layer", params={"project_dir": proj_dir, "part_id": 1, "layer_num": 1, "format": "xml"}).status_code == 400

    # 修改 Layer 1 CSV 功率并更新 mtime/size，验证 LRU 自动失效
    csv1 = Path(proj_dir) / "EditableVectors" / "part_1_layer_1_vectors.csv"
    txt_csv1 = csv1.read_text(encoding="utf-8-sig")
    rows_csv1 = txt_csv1.splitlines()
    hdr_cols = rows_csv1[0].split(",")
    pw_idx = hdr_cols.index("power_w")
    row1_cols = rows_csv1[1].split(",")
    row1_cols[pw_idx] = "234.500"
    rows_csv1[1] = ",".join(row1_cols)
    csv1.write_text("\n".join(rows_csv1) + "\n", encoding="utf-8-sig")
    l1_after = client.get("/api/project/layer", params={"project_dir": proj_dir, "part_id": 1, "layer_num": 1}).json()
    assert abs(l1_after["slices"][0]["params"][0] - 234.5) < 1e-3

    # 7) 验证空行容忍、reverse_dir、is_spot 端点折叠及 flags bit1、include_disabled、lower_contour_only、int32 溢出保护与规则迁移
    en_idx = hdr_cols.index("enabled")
    rev_idx = hdr_cols.index("reverse_dir")
    sp_idx = hdr_cols.index("is_spot")
    vid_idx = hdr_cols.index("vec_id")
    x1_idx, y1_idx, x2_idx, y2_idx = (hdr_cols.index(c) for c in ("x1_mm", "y1_mm", "x2_mm", "y2_mm"))
    # row 1: line vector with reverse_dir=1; row 2 (if present or cloned): disabled; append spot with mismatched x2,y2 and reverse_dir=1
    row_line = rows_csv1[1].split(",")
    row_line[en_idx] = "1"
    row_line[rev_idx] = "1"
    row_line[sp_idx] = "0"
    row_dis = list(row_line)
    row_dis[vid_idx] = "99001"
    row_dis[en_idx] = "0"
    row_dis[rev_idx] = "0"
    row_spot = list(row_line)
    row_spot[vid_idx] = "99002"
    row_spot[en_idx] = "1"
    row_spot[sp_idx] = "1"
    row_spot[rev_idx] = "1"
    row_spot[x1_idx], row_spot[y1_idx] = "1.250", "2.500"
    row_spot[x2_idx], row_spot[y2_idx] = "9.999", "8.888"
    csv_edge_rows = [rows_csv1[0], "", ",".join(row_line), "", ",".join(row_dis), ",".join(row_spot), ""]
    csv1.write_text("\n".join(csv_edge_rows) + "\n", encoding="utf-8-sig")

    from solidifyx.web.layer_cache import invalidate_layer_cache
    invalidate_layer_cache(proj_dir)

    j_edge = client.get(
        "/api/project/layer",
        params={"project_dir": proj_dir, "all_parts": True, "layer_start": 1, "layer_end": 2, "include_disabled": True, "lower_contour_only": True, "active_layer": 2},
    )
    assert j_edge.status_code == 200
    b_edge = client.get(
        "/api/project/layer",
        params={"project_dir": proj_dir, "all_parts": True, "layer_start": 1, "layer_end": 2, "include_disabled": True, "lower_contour_only": True, "active_layer": 2, "format": "bin"},
    )
    assert b_edge.status_code == 200
    j_l1 = client.get(
        "/api/project/layer",
        params={"project_dir": proj_dir, "part_id": 1, "layer_num": 1, "include_disabled": True},
    )
    assert j_l1.status_code == 200
    sl1 = j_l1.json()["slices"][0]
    assert j_l1.json()["stats"]["disabled_vectors"] == 1
    meta1 = sl1["meta"]
    coords1 = sl1["coords"]
    flags1 = sl1["flags"]
    vids1 = [meta1[i * 6] for i in range(sl1["count"])]
    assert 99001 in vids1 and 99002 in vids1
    # Check disabled flag & spot endpoint collapse + reverse_dir cleared on spot
    dis_i = vids1.index(99001)
    assert (flags1[dis_i] & 1) == 0
    sp_i = vids1.index(99002)
    assert coords1[sp_i * 4 : sp_i * 4 + 4] == [1.25, 2.5, 1.25, 2.5]
    assert (flags1[sp_i] & 2) == 0
    line_i = next(i for i, vid in enumerate(vids1) if vid not in (99001, 99002))
    assert (flags1[line_i] & 2) == 2

    # 超出 signed int32 范围的 vec_id 返回 400（而非 500 OverflowError）
    row_ovf = list(row_line)
    row_ovf[vid_idx] = "3000000000"
    csv1.write_text("\n".join([rows_csv1[0], ",".join(row_ovf)]) + "\n", encoding="utf-8-sig")
    invalidate_layer_cache(proj_dir)
    ovf_res = client.get("/api/project/layer", params={"project_dir": proj_dir, "part_id": 1, "layer_num": 1, "format": "bin"})
    assert ovf_res.status_code == 400

    # 历史 override_rules.json（含旧字段 reverse_dir=true）通过 Web API 自动迁移
    legacy_rules = Path(proj_dir) / "override_rules.json"
    legacy_rules.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "roi_rules": [
                    {
                        "part_id": 1,
                        "layer_start": 1,
                        "layer_end": 1,
                        "xmin_mm": -1.0,
                        "xmax_mm": 1.0,
                        "ymin_mm": -1.0,
                        "ymax_mm": 1.0,
                        "direction_mode": "keep",
                        "reverse_dir": True,
                    }
                ],
                "template_rules": [],
                "region_strategy_rules": [],
            }
        ),
        encoding="utf-8",
    )
    rules_res = client.get("/api/project/rules", params={"project_dir": proj_dir})
    assert rules_res.status_code == 200
    assert rules_res.json()["ruleset"]["roi_rules"][0]["direction_mode"] == "reverse"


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


@pytest.mark.web
def test_web_api_config_crud_cli_inspect_presets_and_doe(tmp_path: Path) -> None:
    """验证 Stage 2：默认配置、CLI 预检与自动配对支撑、预设切换、DoE 阵列及 CSV 双向保存重读。"""
    app = create_app()
    client = TestClient(app)

    def_res = client.get("/api/config/default")
    assert def_res.status_code == 200
    def_data = def_res.json()
    assert len(def_data["parts"]) == 1

    ent_cli = Path(_write_demo_cli(tmp_path / "demo_part.cli"))
    _write_demo_cli(tmp_path / "demo_support.cli")
    insp = client.post("/api/cli/inspect", json={"cli_path": str(ent_cli)})
    assert insp.status_code == 200
    insp_data = insp.json()
    assert insp_data["layer_count"] == 2
    assert os.path.abspath(insp_data["suggested_support_cli"]) == os.path.abspath(str(tmp_path / "demo_support.cli"))

    part0 = dict(def_data["parts"][0])
    part0.update({
        "geometry_source": "rect",
        "cli_file_path": "",
        "support_cli_file_path": "",
        "sample_size_x_mm": 4.0,
        "sample_size_y_mm": 4.0,
        "layer_start": 1,
        "layer_end": 3,
    })
    preset_res = client.post("/api/config/apply-preset", json={"part": part0, "preset_key": "honeycomb_spot"})
    assert preset_res.status_code == 200
    part_spot = preset_res.json()["part"]
    assert part_spot["melt_strategy"] == 3 and part_spot["thinwall_strategy"] == "spot"

    doe_res = client.post(
        "/api/config/doe-grid",
        json={
            "part": part_spot,
            "rows": 2,
            "cols": 2,
            "gap_x_mm": 5.0,
            "gap_y_mm": 5.0,
            "delta_power_row_w": 15.0,
            "delta_speed_col": 0.0005,
            "start_part_id": 1,
        },
    )
    assert doe_res.status_code == 200
    doe_parts = doe_res.json()["parts"]
    assert len(doe_parts) == 4

    out_csv = tmp_path / "stage2_doe.csv"
    save_res = client.post(
        "/api/config/save",
        json={"csv_path": str(out_csv), "global_config": def_data["global_config"], "parts": doe_parts},
    )
    assert save_res.status_code == 200
    save_data = save_res.json()
    assert out_csv.exists()
    assert save_data["layout_preview"] is not None
    assert save_data["layout_preview"]["has_severe_collision"] is False
    assert len(save_data["layout_preview"]["parts"]) == 4

    load_res = client.post("/api/config/load", json={"csv_path": str(out_csv)})
    assert load_res.status_code == 200
    assert len(load_res.json()["parts"]) == 4


@pytest.mark.web
def test_web_api_layer_vector_edit_roi_rules_metrics_and_benchmark(tmp_path: Path) -> None:
    """验证 Stage 2：TXT 自动物化 CSV、逐向量改参启禁、跨层 ROI 增量规则、五维评估与 SSE 消融对比。"""
    app = create_app()
    client = TestClient(app)

    cli_path = _write_demo_cli(tmp_path / "edit_part.cli")
    p1 = PartConfig(
        part_id=1,
        geometry_source="cli",
        cli_file_path=cli_path,
        coordinate_mode="keep_magics",
        line_offset_hatch_mm=0.45,
        export_editable_vectors="1",
    )
    cfg_csv = serialize_project_csv(GlobalConfig(60.0, 60.0), [p1], str(tmp_path / "edit_cfg.csv"))

    start_res = client.post(
        "/api/build/start",
        json={"csv_path": cfg_csv, "output_root": str(tmp_path / "out"), "project_name": "Stage2Demo", "force_export_all_vectors": False},
    )
    assert start_res.status_code == 200
    job_id = start_res.json()["job_id"]
    events: list[dict] = []
    with client.stream("GET", f"/api/build/stream/{job_id}") as stream:
        for line in stream.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    proj_dir = [e for e in events if e.get("event") == "done"][0]["project_dir"]

    # Layer 2 初始无 CSV，编辑后应自动物化 CSV 并正确保留 disabled 标记
    csv_l2 = Path(proj_dir) / "EditableVectors" / "part_1_layer_2_vectors.csv"
    assert not csv_l2.exists()

    edit1 = client.post(
        "/api/project/layer/edit",
        json={"project_dir": proj_dir, "part_id": 1, "layer_num": 2, "vec_ids": [1, 2], "power_mode": "set", "power_val": 135.0},
    )
    assert edit1.status_code == 200 and edit1.json()["edited_count"] == 2
    assert edit1.json()["audit_report"]["passed"] is True
    assert csv_l2.exists()

    disable_res = client.post(
        "/api/project/layer/edit",
        json={"project_dir": proj_dir, "part_id": 1, "layer_num": 2, "vec_ids": [1], "enabled": False},
    )
    assert disable_res.status_code == 200 and disable_res.json()["audit_report"]["passed"] is True

    active_l2 = client.get("/api/project/layer", params={"project_dir": proj_dir, "part_id": 1, "layer_num": 2}).json()
    with_dis_l2 = client.get(
        "/api/project/layer",
        params={"project_dir": proj_dir, "part_id": 1, "layer_num": 2, "include_disabled": True},
    ).json()
    assert with_dis_l2["slices"][0]["count"] == active_l2["slices"][0]["count"] + 1
    assert with_dis_l2["stats"]["disabled_vectors"] == 1

    # 跨层 ROI 规则追加与 override_rules.json 查询
    roi_res = client.post(
        "/api/project/rules/apply",
        json={
            "project_dir": proj_dir,
            "action": "add_roi",
            "roi_rule": {
                "part_id": 1,
                "layer_start": 1,
                "layer_end": 2,
                "xmin_mm": -10.0,
                "xmax_mm": 10.0,
                "ymin_mm": -10.0,
                "ymax_mm": 10.0,
                "zones": [],
                "match_mode": "midpoint",
                "layer_parity": "all",
                "vector_kind": "all",
                "power_w": 118.0,
                "speed_or_dwell": None,
                "power_scale": None,
                "speed_scale": None,
                "before_wait_s": None,
                "after_wait_s": None,
                "direction_mode": "keep",
                "enabled": None,
                "note": "stage2 test roi",
            },
        },
    )
    assert roi_res.status_code == 200
    roi_data = roi_res.json()
    assert roi_data["total_hits"] > 0 and roi_data["audit_report"]["passed"] is True

    rules_get = client.get("/api/project/rules", params={"project_dir": proj_dir})
    assert rules_get.status_code == 200
    assert len(rules_get.json()["ruleset"]["roi_rules"]) == 1

    # 五维评测与 SSE 消融对比
    met_res = client.post("/api/metrics/evaluate", json={"project_dir": proj_dir})
    assert met_res.status_code == 200
    assert met_res.json()["metrics"]["audit_passed"] is True
    assert met_res.json()["metrics"]["total_vectors"] > 0

    bench_start = client.post(
        "/api/benchmark/start",
        json={"output_dir": str(tmp_path / "bench_out"), "csv_path": cfg_csv, "schemes": ["BasicLine", "AdaptiveFull"]},
    )
    assert bench_start.status_code == 200
    b_job = bench_start.json()["job_id"]
    b_events: list[dict] = []
    with client.stream("GET", f"/api/build/stream/{b_job}") as stream:
        for line in stream.iter_lines():
            if line.startswith("data: "):
                b_events.append(json.loads(line[6:]))
    done_b = [e for e in b_events if e.get("event") == "benchmark_done"]
    assert len(done_b) == 1 and len(done_b[0]["records"]) == 2
    assert all(r["audit_passed"] for r in done_b[0]["records"])


@pytest.mark.web
def test_web_api_lower_contour_only_origin_guard_shutdown_and_job_eviction(
    tmp_path: Path, monkeypatch
) -> None:
    """回归验证：lower_contour_only 下层过滤、跨源 POST 403 防护、/api/shutdown、缺失前端提示与任务淘汰。"""
    from solidifyx.web import app as web_app_mod
    from solidifyx.web.jobs import BuildJob, BuildJobManager

    app = create_app()
    client = TestClient(app)

    # 1) 跨源 POST 防护：外部 Origin 拒绝 403，本地环回 Origin 放行 200
    tpl_csv = tmp_path / "origin_tpl.csv"
    bad1 = client.post(
        "/api/template/export",
        json={"out_path": str(tpl_csv)},
        headers={"Origin": "https://evil.example"},
    )
    assert bad1.status_code == 403
    bad2 = client.post(
        "/api/template/export",
        json={"out_path": str(tpl_csv)},
        headers={"Origin": "http://localhost.evil.example"},
    )
    assert bad2.status_code == 403
    ok_local = client.post(
        "/api/template/export",
        json={"out_path": str(tpl_csv)},
        headers={"Origin": "http://127.0.0.1:5173"},
    )
    assert ok_local.status_code == 200 and tpl_csv.exists()

    # 2) lower_contour_only=true&active_layer=2 时下层仅返回 contour/support，顶层保留全量
    cli_path = _write_demo_cli(tmp_path / "lco_part.cli")
    p1 = PartConfig(
        part_id=1,
        geometry_source="cli",
        cli_file_path=cli_path,
        coordinate_mode="keep_magics",
        line_offset_hatch_mm=0.45,
        export_editable_vectors="all",
    )
    cfg_csv = serialize_project_csv(GlobalConfig(60.0, 60.0), [p1], str(tmp_path / "lco_cfg.csv"))
    start_res = client.post(
        "/api/build/start",
        json={"csv_path": cfg_csv, "output_root": str(tmp_path / "lco_out"), "project_name": "LcoDemo", "force_export_all_vectors": True},
    )
    assert start_res.status_code == 200
    job_id = start_res.json()["job_id"]
    events: list[dict] = []
    with client.stream("GET", f"/api/build/stream/{job_id}") as stream:
        for line in stream.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    proj_dir = [e for e in events if e.get("event") == "done"][0]["project_dir"]

    full_res = client.get(
        "/api/project/layer",
        params={"project_dir": proj_dir, "part_id": 1, "layer_start": 1, "layer_end": 2},
    ).json()
    lco_res = client.get(
        "/api/project/layer",
        params={
            "project_dir": proj_dir,
            "part_id": 1,
            "layer_start": 1,
            "layer_end": 2,
            "lower_contour_only": True,
            "active_layer": 2,
        },
    ).json()

    zlabels = lco_res["zone_labels"]
    full_l1 = next(s for s in full_res["slices"] if s["layer_num"] == 1)
    lco_l1 = next(s for s in lco_res["slices"] if s["layer_num"] == 1)
    l1_zones = {zlabels[lco_l1["meta"][i * 6 + 2]] for i in range(lco_l1["count"])}
    assert 0 < lco_l1["count"] < full_l1["count"]
    assert l1_zones.issubset({"contour", "support"})

    full_l2 = next(s for s in full_res["slices"] if s["layer_num"] == 2)
    lco_l2 = next(s for s in lco_res["slices"] if s["layer_num"] == 2)
    assert lco_l2["count"] == full_l2["count"]

    # 3) /api/shutdown 仅限环回并触发 uvicorn_server.should_exit = True
    class _DummyServer:
        should_exit = False

    dummy_srv = _DummyServer()
    app.state.uvicorn_server = dummy_srv
    shut = client.post("/api/shutdown")
    assert shut.status_code == 200 and shut.json()["status"] == "shutting_down"
    import time
    deadline = time.time() + 2.0
    while not dummy_srv.should_exit and time.time() < deadline:
        time.sleep(0.02)
    assert dummy_srv.should_exit is True

    # 4) 缺失 frontend/dist 时 GET / 返回中文构建指引页
    monkeypatch.setattr(web_app_mod, "_resolve_frontend_dist", lambda: None)
    missing_app = create_app()
    missing_client = TestClient(missing_app)
    idx_resp = missing_client.get("/")
    assert idx_resp.status_code == 200
    assert "pnpm --dir frontend build" in idx_resp.text

    # 5) BuildJobManager 超过上限（20 个已完成任务）时自动淘汰最旧已完成任务，保留未完成任务
    mgr = BuildJobManager(max_completed_jobs=20)
    active_job = BuildJob(
        job_id="active_keep",
        csv_path="",
        output_root="",
        project_name=None,
        allow_collision=True,
        force_export_all_vectors=False,
    )
    mgr._jobs[active_job.job_id] = active_job
    for idx in range(25):
        jb = BuildJob(
            job_id=f"done_{idx}",
            csv_path="",
            output_root="",
            project_name=None,
            allow_collision=True,
            force_export_all_vectors=False,
        )
        mgr._jobs[jb.job_id] = jb
        jb.finish()
        mgr._on_job_finished(jb.job_id)

    assert mgr.get("active_keep") is not None
    for idx in range(5):
        assert mgr.get(f"done_{idx}") is None
    for idx in range(5, 25):
        assert mgr.get(f"done_{idx}") is not None


@pytest.mark.web
def test_web_api_preview_layout_bool_coerce_and_relative_path_save(tmp_path: Path) -> None:
    """P0 验收：_coerce_value bool 解析、无落盘内存排布预览（含碰撞与非法参数 200）、相对路径保存。"""
    import csv as _csv
    import pytest
    from solidifyx.config.csv_parser import parse_csv_config
    from solidifyx.engine.pipeline import compile_project_from_csv
    from solidifyx.web.config_service import _coerce_value

    # 1) _coerce_value bool 字符串解析修复
    assert _coerce_value("true", False, "flag") is True
    assert _coerce_value("1", False, "flag") is True
    assert _coerce_value("yes", False, "flag") is True
    assert _coerce_value("false", True, "flag") is False
    assert _coerce_value("0", True, "flag") is False
    assert _coerce_value("no", True, "flag") is False
    assert _coerce_value("", True, "flag") is False
    with pytest.raises(ValueError):
        _coerce_value("maybe", False, "flag")

    app = create_app()
    client = TestClient(app)

    sub_dir = tmp_path / "parts"
    sub_dir.mkdir(parents=True, exist_ok=True)
    cli_path = _write_demo_cli(sub_dir / "p0_demo.cli")
    csv_target = tmp_path / "p0_cfg.csv"
    assert not csv_target.exists()

    def_data = client.get("/api/config/default").json()
    gcfg = dict(def_data["global_config"])
    gcfg["base_plate_x_mm"] = 80.0
    gcfg["base_plate_y_mm"] = 80.0
    base_part = dict(def_data["parts"][0])
    base_part.update({
        "geometry_source": "cli",
        "cli_file_path": "parts/p0_demo.cli",
        "coordinate_mode": "override",
        "cx_mm": -15.0,
        "cy_mm": 0.0,
        "line_offset_hatch_mm": 0.45,
    })

    # 2a) 正常双件排布预览（不写盘）
    p2_ok = dict(base_part)
    p2_ok.update({"part_id": 2, "cx_mm": 15.0, "cy_mm": 0.0})
    r_ok = client.post(
        "/api/config/preview-layout",
        json={"csv_path": str(csv_target), "global_config": gcfg, "parts": [base_part, p2_ok]},
    )
    assert r_ok.status_code == 200
    d_ok = r_ok.json()
    assert d_ok["valid"] is True
    assert d_ok["errors"] == []
    assert d_ok["layout_preview"] is not None
    assert d_ok["layout_preview"]["has_severe_collision"] is False
    assert len(d_ok["layout_preview"]["parts"]) == 2
    assert d_ok["layout_preview"]["parts"][0]["coordinate_mode"] == "override"
    assert not csv_target.exists()

    # 2b) 两件重叠返回 has_severe_collision=True
    p2_hit = dict(base_part)
    p2_hit.update({"part_id": 2, "cx_mm": -14.0, "cy_mm": 0.0})
    r_hit = client.post(
        "/api/config/preview-layout",
        json={"csv_path": str(csv_target), "global_config": gcfg, "parts": [base_part, p2_hit]},
    )
    assert r_hit.status_code == 200
    d_hit = r_hit.json()
    assert d_hit["valid"] is True
    assert d_hit["layout_preview"]["has_severe_collision"] is True
    assert not csv_target.exists()

    # 2c) 非法参数（time_decimal_places=3 且 min_spot_dwell_s < 1e-3）返回 HTTP 200 + valid=False + errors
    g_bad = dict(gcfg)
    g_bad["time_decimal_places"] = 3
    p_bad = dict(base_part)
    p_bad["min_spot_dwell_s"] = 0.00005
    r_bad = client.post(
        "/api/config/preview-layout",
        json={"csv_path": str(csv_target), "global_config": g_bad, "parts": [p_bad]},
    )
    assert r_bad.status_code == 200
    d_bad = r_bad.json()
    assert d_bad["valid"] is False
    assert len(d_bad["errors"]) >= 1
    assert any(err["field"] == "min_spot_dwell_s" and err["part_id"] == 1 for err in d_bad["errors"])
    assert not csv_target.exists()

    # 3) 相对路径保存：写入磁盘的 Cli_file_path 为相对路径，且可重新 parse 与编译过审计
    p_abs = dict(base_part)
    p_abs["cli_file_path"] = cli_path
    save_res = client.post(
        "/api/config/save",
        json={"csv_path": str(csv_target), "global_config": gcfg, "parts": [p_abs]},
    )
    assert save_res.status_code == 200
    assert csv_target.exists()

    with open(csv_target, "r", encoding="utf-8-sig") as f:
        rows = {row[0]: row[2:] for row in _csv.reader(f) if len(row) >= 3}
    saved_cli_cell = rows["Cli_file_path"][0]
    assert saved_cli_cell == "parts/p0_demo.cli"
    assert not os.path.isabs(saved_cli_cell)

    _, parsed_parts = parse_csv_config(str(csv_target))
    assert os.path.abspath(parsed_parts[0].cli_file_path) == os.path.abspath(cli_path)
    comp = compile_project_from_csv(str(csv_target), str(tmp_path / "p0_out"), project_name="P0Proj")
    assert comp["audit_report"].passed is True
