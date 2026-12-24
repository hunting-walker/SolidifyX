"""SolidifyX v2.0 `~/.solidifyx` 用户配置、最近记录、日志与自定义工艺预设回归测试。"""

from __future__ import annotations

import ast
import json
import logging
import os
from dataclasses import asdict
from pathlib import Path

import pytest

from solidifyx.cli import main as cli_main
from solidifyx.config.csv_presets import PRESET_EXCLUDED_FIELDS, apply_preset_to_part
from solidifyx.models import PartConfig
from solidifyx.engine.pipeline import compile_project_from_csv
from solidifyx.user.user_store import (
    MAX_RECENT_ITEMS,
    apply_any_preset_to_part,
    clear_recent_items,
    configure_user_logging,
    default_user_preferences,
    delete_user_preset,
    export_preset_bundle,
    get_user_home_dir,
    import_preset_bundle,
    list_all_presets,
    list_user_presets,
    load_recent_items,
    load_user_preferences,
    load_user_preset,
    record_recent_csv,
    record_recent_project,
    remove_recent_item,
    reset_user_preferences,
    save_user_preset,
    slugify_preset_name,
    update_user_preferences,
)
from solidifyx.web.config_service import apply_preset_payload, get_default_config_payload
from solidifyx.web.routes_user import (
    ImportPresetReq,
    PreferencesPatchReq,
    RecentRecordReq,
    SavePresetReq,
    build_user_router,
)
from solidifyx.web.serializers import list_local_fs


def _write_min_cli(path: Path) -> str:
    lines = [
        "$$HEADERSTART",
        "$$ASCII",
        "$$UNITS/1.000000",
        "$$VERSION/200",
        "$$LAYERS/2",
        "$$HEADEREND",
        "$$GEOMETRYSTART",
        "$$LAYER/0.030000",
        "$$POLYLINE/1,1,5,-3.0,-3.0,3.0,-3.0,3.0,3.0,-3.0,3.0,-3.0,-3.0",
        "$$LAYER/0.060000",
        "$$POLYLINE/1,1,5,-3.0,-3.0,3.0,-3.0,3.0,3.0,-3.0,3.0,-3.0,-3.0",
        "$$GEOMETRYEND",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="ascii")
    return str(path)


def test_iron_rule1_compiler_kernel_zero_user_store_dependency() -> None:
    """铁律 1：纯编译内核与规划/校验/初始化模块严禁导入 user/user_store/user_presets 或读取 SOLIDIFYX_HOME/.solidifyx。"""
    src_root = Path(__file__).resolve().parents[1] / "src" / "solidifyx"
    allowed_files = {"cli.py"}

    for py_file in src_root.rglob("*.py"):
        rel = py_file.relative_to(src_root)
        if rel.parts[0] in {"web", "user"} or (len(rel.parts) == 1 and rel.name in allowed_files):
            continue
        text = py_file.read_text(encoding="utf-8")
        tree = ast.parse(text, filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert "user_store" not in alias.name and "user_presets" not in alias.name, rel
                    assert alias.name != "solidifyx.user" and not alias.name.startswith("solidifyx.user."), rel
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                assert "user_store" not in mod and "user_presets" not in mod, rel
                assert mod != "user" and not mod.startswith("user."), rel
                assert mod != "solidifyx.user" and not mod.startswith("solidifyx.user."), rel
        assert "SOLIDIFYX_HOME" not in text, f"{rel} 不得读取 SOLIDIFYX_HOME"
        assert ".solidifyx" not in text, f"{rel} 不得引用 .solidifyx"


def test_iron_rule2_solidifyx_home_override_and_security(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """铁律 2：支持 SOLIDIFYX_HOME 覆盖、未设置时回落 ~/.solidifyx，并拦截 UNC/ADS。"""
    custom_home = tmp_path / "portable_home"
    monkeypatch.setenv("SOLIDIFYX_HOME", str(custom_home))
    assert get_user_home_dir() == str(custom_home.resolve())
    assert not custom_home.exists()

    monkeypatch.delenv("SOLIDIFYX_HOME", raising=False)
    fake_user = tmp_path / "fake_user"
    monkeypatch.setattr(os.path, "expanduser", lambda p: str(fake_user) if p == "~" else p)
    assert get_user_home_dir() == str((fake_user / ".solidifyx").resolve())

    monkeypatch.setenv("SOLIDIFYX_HOME", r"\\evil-server\share\solidifyx")
    with pytest.raises(ValueError):
        get_user_home_dir()

    monkeypatch.setenv("SOLIDIFYX_HOME", str(tmp_path / "cfg:ads"))
    with pytest.raises(ValueError):
        get_user_home_dir()


def test_iron_rule3_corrupt_and_unwritable_graceful_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """铁律 3：损坏 JSON 或目录不可写时静默降级默认值，不阻断启动与列表读取。"""
    home = tmp_path / "corrupt_home"
    presets_dir = home / "presets"
    presets_dir.mkdir(parents=True)
    monkeypatch.setenv("SOLIDIFYX_HOME", str(home))

    (home / "preferences.json").write_text("{not-json", encoding="utf-8")
    assert load_user_preferences() == default_user_preferences()

    (home / "preferences.json").write_text("[]", encoding="utf-8")
    assert load_user_preferences() == default_user_preferences()

    (home / "recent.json").write_text("corrupt", encoding="utf-8")
    assert load_recent_items() == {"projects": [], "csvs": []}

    (presets_dir / "bad.json").write_text("{bad", encoding="utf-8")
    (presets_dir / "illegal.json").write_text(
        json.dumps({"label": "非法功率", "fields": {"power_hatch_w": -50}}),
        encoding="utf-8",
    )
    assert list_user_presets() == []

    # 用普通文件占据 SOLIDIFYX_HOME 模拟不可写路径
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("block", encoding="utf-8")
    monkeypatch.setenv("SOLIDIFYX_HOME", str(blocker))
    assert load_user_preferences() == default_user_preferences()
    assert load_recent_items() == {"projects": [], "csvs": []}
    assert list_user_presets() == []
    assert configure_user_logging("INFO") is None


def test_step1_preferences_recent_logging_bookmarks_and_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """验证 Step 1：偏好深合并/校验/重置、最近记录去重/上限/存在性、轮转日志无重复挂载、书签及路由处理器。"""
    home = tmp_path / "u_home"
    out_dir = tmp_path / "my_outputs"
    out_dir.mkdir()
    monkeypatch.setenv("SOLIDIFYX_HOME", str(home))

    saved = update_user_preferences({
        "default_output_dir": str(out_dir),
        "path_mode": "absolute",
        "viewport": {"z_scale": 20, "show_jumps": True},
        "server": {"default_port": 9001, "log_level": "INFO"},
    })
    assert saved["default_output_dir"] == str(out_dir.resolve())
    assert saved["viewport"]["z_scale"] == 20
    assert saved["viewport"]["color_mode"] == "zone"
    assert saved["server"]["default_port"] == 9001

    assert get_default_config_payload()["csv_path"].startswith(str(out_dir.resolve()))
    fs_res = list_local_fs(str(tmp_path))
    assert any(b["label"] == "默认输出目录" and b["path"] == str(out_dir.resolve()) for b in fs_res["bookmarks"])

    with pytest.raises(ValueError):
        update_user_preferences({"sidebar_width": 9999})
    with pytest.raises(ValueError):
        update_user_preferences({"viewport": {"lower_opacity": True}})  # type: ignore[dict-item]
    with pytest.raises(ValueError):
        update_user_preferences({"server": {"default_port": 80}})

    reset = reset_user_preferences()
    assert reset == default_user_preferences()

    # 最近记录：去重、上限 12、exists 标注、移除/清空
    existing_csv = tmp_path / "keep.csv"
    existing_csv.write_text("", encoding="utf-8")
    for i in range(MAX_RECENT_ITEMS + 3):
        record_recent_csv(str(tmp_path / f"c_{i}.csv"))
    record_recent_csv(str(existing_csv))
    record_recent_csv(str(existing_csv))
    rec = load_recent_items()
    assert len(rec["csvs"]) == MAX_RECENT_ITEMS
    assert rec["csvs"][0]["path"] == str(existing_csv.resolve())
    assert rec["csvs"][0]["exists"] is True
    assert rec["csvs"][1]["exists"] is False

    proj_dir = tmp_path / "proj_a"
    proj_dir.mkdir()
    record_recent_project(str(proj_dir), name="DemoA")
    assert load_recent_items()["projects"][0]["exists"] is True
    remove_recent_item("project", str(proj_dir))
    assert load_recent_items()["projects"] == []
    clear_recent_items("csv")
    assert load_recent_items()["csvs"] == []

    # 轮转日志：不重复挂载 handler
    pkg_logger = logging.getLogger("solidifyx")
    try:
        log_p1 = configure_user_logging("INFO")
        log_p2 = configure_user_logging("DEBUG")
        assert log_p1 is not None and log_p1 == log_p2
        user_handlers = [h for h in pkg_logger.handlers if getattr(h, "_solidifyx_user_log", False)]
        assert len(user_handlers) == 1
        assert user_handlers[0].level == logging.DEBUG
    finally:
        # 清理 handler，避免影响其他临时目录清理
        for h in [h for h in pkg_logger.handlers if getattr(h, "_solidifyx_user_log", False)]:
            pkg_logger.removeHandler(h)
            h.close()

    # 直接测试 routes_user 处理器逻辑
    router = build_user_router()
    routes = {(r.path, tuple(sorted(r.methods))): r.endpoint for r in router.routes if hasattr(r, "methods")}
    state_res = routes[("/api/user/state", ("GET",))]()
    assert state_res["user_home_dir"] == str(home.resolve())
    upd_res = routes[("/api/user/preferences", ("PUT",))](PreferencesPatchReq(patch={"sidebar_width": 410}))
    assert upd_res["preferences"]["sidebar_width"] == 410
    rec_res = routes[("/api/user/recent", ("POST",))](RecentRecordReq(kind="csv", path=str(existing_csv)))
    assert rec_res["recent"]["csvs"][0]["exists"] is True
    routes[("/api/user/presets", ("POST",))](SavePresetReq(label="RouteTest", fields={"power_hatch_w": 150}))
    imp_res = routes[("/api/user/presets/import", ("POST",))](
        ImportPresetReq(bundle={"preset": {"slug": "imp_demo", "label": "ImpDemo", "fields": {"power_hatch_w": 135}}})
    )
    assert any(p["key"] == "user:imp_demo" for p in imp_res["presets"])


def test_step2_user_presets_crud_slug_isolation_and_reproducible_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 Step 2：中文 slug 去重防撞、排除字段保留、互斥重置、精度对齐、导入导出及删预设后 CSV 仍可独立复现编译。"""
    home = tmp_path / "preset_home"
    monkeypatch.setenv("SOLIDIFYX_HOME", str(home))

    # 中文名称不碰撞，内置/保留名称拒绝
    s1 = slugify_preset_name("Ti6Al4V 薄壁")
    s2 = slugify_preset_name("Ti6Al4V 厚壁")
    assert s1 != s2
    with pytest.raises(ValueError):
        slugify_preset_name("built", explicit_slug="adaptive_line")
    with pytest.raises(ValueError):
        slugify_preset_name("resv", explicit_slug="CON")

    # 保存自定义线扫预设（带实例级排除字段，须被剥离）
    base_part = PartConfig(
        part_id=9,
        geometry_source="cli",
        cli_file_path="/should/not/be/saved.cli",
        cx_mm=42.0,
        power_hatch_w=145.0,
        scan_speed_hatch_mm_s=720.0,
        line_offset_hatch_mm=0.12,
        melt_strategy=1,
    )
    saved = save_user_preset(
        label="Ti6Al4V 薄壁",
        part_data=asdict(base_part),
        description="实验室常用参数",
        base_preset="adaptive_line",
        overwrite=False,
    )
    assert saved["builtin"] is False
    assert all(k not in saved["fields"] for k in PRESET_EXCLUDED_FIELDS)
    with pytest.raises(FileExistsError):
        save_user_preset(label="Ti6Al4V 薄壁", part_data={"power_hatch_w": 150.0}, overwrite=False)

    # 非法预设拒绝保存与导入
    with pytest.raises(ValueError):
        save_user_preset(label="BadPreset", part_data={"power_hatch_w": -10.0})
    with pytest.raises(ValueError):
        import_preset_bundle({"preset": {"slug": "bad_imp", "label": "Bad", "fields": {"melt_strategy": 99}}})

    # 从 honeycomb_spot 切换至自定义线扫预设：重置旧策略残留 + 保留实例级路径/坐标 + 时间小数位对齐
    spot_part = apply_preset_to_part(
        PartConfig(part_id=3, geometry_source="cli", cli_file_path="my_real.cli", cx_mm=12.5, cy_mm=-3.5),
        "honeycomb_spot",
    )
    spot_part.spot_dwell_time_s = [0.001234]
    applied = apply_any_preset_to_part(spot_part, saved["key"], time_decimal_places=3)
    assert applied.cli_file_path == "my_real.cli"
    assert applied.cx_mm == 12.5 and applied.cy_mm == -3.5
    assert applied.melt_strategy == 1 and applied.pure_scan_mode == "adaptive"
    assert applied.power_hatch_w == 145.0 and applied.scan_speed_hatch_mm_s == 720.0
    assert applied.min_spot_dwell_s >= 0.001

    # Web config_service 同样支持 user:* 预设
    svc_res = apply_preset_payload(asdict(spot_part), saved["key"], time_decimal_places=6)
    assert svc_res["part"]["power_hatch_w"] == 145.0

    # 导出/导入便携预设包 & 内置预设导出
    builtin_bundle = export_preset_bundle("adaptive_line")
    assert builtin_bundle["solidifyx_preset_bundle"] == "1"
    user_bundle = export_preset_bundle(saved["key"])
    assert user_bundle["preset"]["slug"] == saved["slug"]
    with pytest.raises(FileExistsError):
        import_preset_bundle(user_bundle, overwrite=False)
    reimported = import_preset_bundle(user_bundle, overwrite=True)
    assert reimported["key"] == saved["key"]

    # CLI init --preset user:... 将参数完整展开进 CSV；删除用户预设后仍可 100% 独立编译过审
    cli_file = _write_min_cli(tmp_path / "demo_part.cli")
    out_csv = tmp_path / "init_proj_config.csv"
    rc = cli_main(["init", cli_file, "-o", str(out_csv), "--preset", saved["key"], "--plate", "40,40"])
    assert rc == 0 and out_csv.is_file()

    deleted_key = delete_user_preset(saved["key"])
    assert deleted_key == saved["key"]
    assert all(p["key"] != saved["key"] for p in list_all_presets())
    with pytest.raises(FileNotFoundError):
        load_user_preset(saved["key"])
    with pytest.raises(ValueError):
        delete_user_preset("adaptive_line")

    build_res = compile_project_from_csv(str(out_csv), output_root=str(tmp_path / "out"), project_name="ReproBuild")
    assert build_res["audit_report"].passed is True


@pytest.mark.web
def test_web_user_store_and_presets_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Web 端到端验证 /api/user/* 与 /api/presets 集成。"""
    from fastapi.testclient import TestClient
    from solidifyx.web import create_app

    home = tmp_path / "web_user_home"
    monkeypatch.setenv("SOLIDIFYX_HOME", str(home))
    client = TestClient(create_app())

    h = client.get("/api/health")
    assert h.status_code == 200 and h.json()["user_home_dir"] == str(home.resolve())

    st = client.get("/api/user/state")
    assert st.status_code == 200 and st.json()["preferences"]["viewport"]["z_scale"] == 12

    put_res = client.put("/api/user/preferences", json={"patch": {"viewport": {"z_scale": 18}}})
    assert put_res.status_code == 200 and put_res.json()["preferences"]["viewport"]["z_scale"] == 18

    save_res = client.post(
        "/api/user/presets",
        json={"label": "WebCustom", "fields": {"power_hatch_w": 160, "scan_speed_hatch_mm_s": 800}},
    )
    assert save_res.status_code == 200
    pkey = save_res.json()["preset"]["key"]
    assert any(p["key"] == pkey for p in client.get("/api/presets").json()["presets"])

    exp_res = client.get(f"/api/user/presets/{pkey}/export")
    assert exp_res.status_code == 200
    conflict = client.post("/api/user/presets/import", json={"bundle": exp_res.json(), "overwrite": False})
    assert conflict.status_code == 409

    del_res = client.delete(f"/api/user/presets/{pkey}")
    assert del_res.status_code == 200
    assert all(p["key"] != pkey for p in client.get("/api/presets").json()["presets"])
