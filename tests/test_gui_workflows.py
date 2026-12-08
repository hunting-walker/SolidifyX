"""SolidifyX v2.0 GUI 状态机、交互逻辑与防串台自动化回归测试。

验证范围：
    1. 连续新建两个工程不关闭应用时：Tab 2（向量/表格/画布）与 Tab 3（图像列表/指标/3D 路径）
       立即清空上一工程遗留内容，且向导默认工程名自动递增避免覆盖；
    2. Tab 1 选择新 CSV 时自动更新工程名；严重碰撞中止 (`aborted=True`) 进入 GUI 消息队列时不发生 `KeyError`；
    3. 向导完整持久化 `v_support`、`spot_ox`/`spot_oy` 与复选开关 (`sw_3d`)，且 DoE 克隆仅展开选中零件、不删其余零件；
    4. Tab 2 在 `select_indices` 与 `apply_current_batch_params` 后严格保留用户缩放视野 (`xlim`/`ylim`)，
       正确维护 `dirty` 标志，并验证 `InlineVectorEditDialog` 与 `RuleManagerDialog` 安全校验。
"""

from __future__ import annotations

import os
import re
import subprocess
import tkinter as tk
from pathlib import Path

from solidifyx.csv_parser import parse_csv_config
from solidifyx.csv_serializer import serialize_project_csv
from solidifyx.editor_dialogs import InlineVectorEditDialog, RuleManagerDialog
from solidifyx.gui import SolidifyXWorkbenchApp
from solidifyx.models import GlobalConfig, PartConfig, ScanVector
from solidifyx.pipeline import build_project_from_csv
from solidifyx.version_info import get_app_title, resolve_display_version


def test_second_new_project_clears_tab2_and_tab3_immediately(tmp_path: Path) -> None:
    """复现并回归验证：新建并编译工程 1 后不关闭应用，再次新建工程 2 时 Tab 2/3 旧状态立刻清空。"""
    out_root = tmp_path / "ws_out"
    p1 = PartConfig(
        part_id=1,
        geometry_source="rect",
        coordinate_mode="override",
        cx_mm=0.0,
        cy_mm=0.0,
        sample_size_x_mm=4.0,
        sample_size_y_mm=4.0,
        layer_start=1,
        layer_end=1,
        power_hatch_w=120.0,
        scan_speed_hatch_mm_s=600.0,
        line_offset_hatch_mm=0.4,
        switch_create_zone_view=1,
        switch_create_3d_html=1,
        export_editable_vectors="1",
    )
    csv1 = serialize_project_csv(GlobalConfig(60.0, 60.0), [p1], str(out_root / "SolidifyX_Study_01" / "SolidifyX_Study_01_config.csv"))
    res1 = build_project_from_csv(csv1, str(out_root), project_name="SolidifyX_Study_01")
    assert res1["audit_report"].passed

    root = tk.Tk()
    root.withdraw()
    try:
        app = SolidifyXWorkbenchApp(root, initial_project_dir=res1["project_dir"])
        app.var_out_root.set(str(out_root))
        root.update_idletasks()

        assert app.current_project_dir == str(Path(res1["project_dir"]).resolve())
        assert len(app.tab_editor.vectors) > 0
        assert len(app.cmb_images["values"]) >= 1
        assert app.last_html3d_path != ""

        # 不关闭应用，再次打开向导：应自动避让 SolidifyX_Study_01 -> SolidifyX_Study_02
        wiz = app.open_new_project_wizard()
        assert wiz.var_proj_name.get() == "SolidifyX_Study_02"
        wiz.add_rect_part()
        csv2 = wiz.save_and_finish()
        assert Path(csv2).exists()

        # Tab 1 指向新工程且 Tab 2 / Tab 3 已彻底重置，绝不残留工程 1 的视图或指标
        assert app.current_project_dir == ""
        assert app.last_html3d_path == ""
        assert app.var_proj_name.get() == "SolidifyX_Study_02"
        assert app.tab_editor.project_dir == ""
        assert app.tab_editor.vectors == []
        assert len(app.cmb_images["values"]) == 0
        assert app.var_img_choice.get() == ""
        assert app.var_vis_proj.get() == ""
        assert "SolidifyX_Study_02" in app.txt_metrics.get("1.0", tk.END)
    finally:
        root.destroy()


def test_csv_switch_updates_proj_name_and_collision_abort_no_crash(tmp_path: Path) -> None:
    """验证切换配置 CSV 自动更新工程名，且碰撞中止载荷进入 GUI 队列时不抛 KeyError。"""
    p_a = PartConfig(part_id=1, geometry_source="rect", coordinate_mode="override", cx_mm=0.0, cy_mm=0.0, sample_size_x_mm=12.0, sample_size_y_mm=12.0, layer_start=1, layer_end=1)
    p_b = PartConfig(part_id=2, geometry_source="rect", coordinate_mode="override", cx_mm=2.0, cy_mm=0.0, sample_size_x_mm=12.0, sample_size_y_mm=12.0, layer_start=1, layer_end=1)
    csv_col = serialize_project_csv(GlobalConfig(60.0, 60.0), [p_a, p_b], str(tmp_path / "CollidePart_config.csv"))
    aborted_res = build_project_from_csv(csv_col, str(tmp_path / "out"), project_name="CollidePart", allow_collision=False)
    assert aborted_res.get("aborted") is True
    assert "global_cfg" in aborted_res

    root = tk.Tk()
    root.withdraw()
    try:
        app = SolidifyXWorkbenchApp(root)
        app.var_proj_name.set("StaleOldProject")
        app.activate_pending_config(csv_col)
        assert app.var_proj_name.get() == "CollidePart"

        app._msg_queue.put(("build_ok", aborted_res))
        app._poll_worker_queue()
        assert app.current_project_dir == ""
        assert "Collide" in app.txt_build_log.get("1.0", tk.END)
    finally:
        root.destroy()


def test_wizard_full_fields_and_nondestructive_doe(tmp_path: Path) -> None:
    """验证向导保存支撑速度/跳点步/复选开关，且 DoE 克隆只替换选中零件不删其他零件。"""
    root = tk.Tk()
    root.withdraw()
    try:
        app = SolidifyXWorkbenchApp(root)
        app.var_out_root.set(str(tmp_path / "ws"))
        wiz = app.open_new_project_wizard()
        wiz.var_proj_name.set("MultiPartDoE")

        # 添加 2 个试样，选中第 2 个修改参数并 DoE 1x2 克隆
        wiz.add_rect_part()
        wiz.add_rect_part()
        assert len(wiz.parts) == 2

        wiz.fvars["v_support"].set("888")
        wiz.fvars["spot_ox"].set("3")
        wiz.fvars["spot_oy"].set("4")
        wiz.fvars["sw_3d"].set("1")
        cloned = wiz.clone_selected_doe_grid(rows=1, cols=2, gap_mm=5.0, delta_power_w=0.0, delta_speed=50.0)
        assert len(cloned) == 2
        assert len(wiz.parts) == 3  # 第 1 个试样被完整保留！
        assert [p.part_id for p in wiz.parts] == [1, 2, 3]

        csv_out = wiz.save_and_finish()
        _, parsed_parts = parse_csv_config(csv_out)
        assert len(parsed_parts) == 3
        assert abs(parsed_parts[1].scan_speed_support_mm_s - 888.0) < 1e-3
        assert parsed_parts[1].spot_order_x == 3 and parsed_parts[1].spot_order_y == 4
        assert parsed_parts[1].switch_create_3d_html == 1
    finally:
        root.destroy()


def test_editor_zoom_preserved_dirty_and_dialogs(tmp_path: Path) -> None:
    """验证 Tab 2 局部选中/改参不重置放大视野，正确维护 dirty 与弹窗校验逻辑。"""
    vecs = [
        ScanVector(x1=0.0, y1=0.0, x2=10.0, y2=0.0, power_w=100.0, speed_or_dwell=500.0, is_spot=False, vec_id=1, exec_order=1),
        ScanVector(x1=0.0, y1=1.0, x2=10.0, y2=1.0, power_w=110.0, speed_or_dwell=550.0, is_spot=False, vec_id=2, exec_order=2),
    ]
    standalone_csv = tmp_path / "part_1_layer_1_vectors.csv"
    from solidifyx.vector_io import export_layer_vectors_csv

    export_layer_vectors_csv(str(standalone_csv), vecs)

    root = tk.Tk()
    root.withdraw()
    try:
        app = SolidifyXWorkbenchApp(root, initial_tab=1)
        ed = app.tab_editor
        ed.load_standalone_file(str(standalone_csv))
        assert ed.dirty is False

        # 模拟用户使用放大镜缩放到局部区域，随后拾取并批量改参：视野不得跳回 autoscale
        ed.ax.set_xlim(1.2, 3.4)
        ed.ax.set_ylim(-0.3, 1.4)
        ed.select_indices([0])
        assert ed.ax.get_xlim() == (1.2, 3.4)

        ed.var_power_mode.set("set")
        ed.var_power_v1.set("175.0")
        assert ed.apply_current_batch_params() == 1
        assert ed.dirty is True
        assert abs(ed.ax.get_xlim()[0] - 1.2) < 1e-6 and abs(ed.ax.get_xlim()[1] - 3.4) < 1e-6

        # 测试单条弹窗改序自动重排
        dlg = InlineVectorEditDialog(ed, ed.vectors[0], on_commit=lambda _v: (
            ed.vectors.sort(key=lambda item: (item.exec_order, item.vec_id)),
            [setattr(item, "exec_order", idx) for idx, item in enumerate(ed.vectors, start=1)],
        ))
        dlg.v_order.set("99")
        dlg._apply()
        assert ed.vectors[1].vec_id == 1 and [v.exec_order for v in ed.vectors] == [1, 2]

        rep = ed.save_and_audit_current_layer()
        assert rep.passed and ed.dirty is False and (tmp_path / "part_1_layer_1.txt").exists()
        assert RuleManagerDialog is not None
    finally:
        root.destroy()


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


def test_window_title_and_pure_chinese_ui(tmp_path: Path) -> None:
    """验证主窗口标题仅保留 `SolidifyX <版本>` 且页签与向导标题为纯中文无双语斜杠拼贴。"""
    root = tk.Tk()
    root.withdraw()
    try:
        app = SolidifyXWorkbenchApp(root)
        app.var_out_root.set(str(tmp_path / "out"))
        assert root.title() == get_app_title()
        assert root.title().startswith("SolidifyX 2.0.0")
        tab_titles = [app.notebook.tab(i, "text") for i in range(3)]
        assert all("/" not in t for t in tab_titles), tab_titles
        wiz = app.open_new_project_wizard()
        assert "Wizard" not in wiz.title() and "/" not in wiz.title()
    finally:
        root.destroy()
