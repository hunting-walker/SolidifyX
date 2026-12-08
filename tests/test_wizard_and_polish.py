"""SolidifyX v2.0 工程化重构、新建工程向导（Wizard）、独立单文件精调及模块篇幅审计测试。

验证范围：
    1. `inspect_cli_summary` 预检摘要（Entity IDs、Z 高度跨度、推导层厚、XY 尺寸）；
    2. `clone_part_as_doe_grid` 正交矩阵排布与 `serialize_project_csv` 往返解析编译过审计；
    3. `NewProjectWizardDialog` 批量导入 `.cli`（含 `*_support.cli` 自动配对）、DoE 克隆与配置落地至
       `<Output_Root>/<ProjectName>/<ProjectName>_config.csv` 并驱动 Tab 1 预览；
    4. `VectorEditorPanel` 免工程独立单文件 `.txt`/`.csv` 打开、过滤（Type/Len<=）、双击改参模型
       及单层协议审计器；以及修正后的 `laser1/EditableVectors` 分区语义计数保真；
    5. 全包所有 `.py` 文件严格控制在 `<= 480` 行且非 GUI 模块零 `tkinter` 耦合。
"""

from __future__ import annotations

import ast
import os
import tkinter as tk
from pathlib import Path

from solidifyx.cli_loader import build_global_z_grid, index_cli_file, inspect_cli_summary
from solidifyx.csv_parser import parse_csv_config
from solidifyx.csv_serializer import (
    apply_preset_to_part,
    clone_part_as_doe_grid,
    serialize_project_csv,
)
from solidifyx.gui import SolidifyXWorkbenchApp
from solidifyx.metrics import evaluate_compiled_project
from solidifyx.models import GlobalConfig, PartConfig, ScanVector
from solidifyx.pipeline import build_project_from_csv
from solidifyx.vector_io import export_layer_vectors_csv, import_machine_txt_to_vectors


def _write_demo_cli(path: Path, box_size: float = 6.0, thin_wall: bool = False) -> None:
    """生成带 entity_id=1 外框与可选内部窄翼的 2 层测试 CLI。"""
    h = box_size / 2.0
    lines = [
        "$$HEADERSTART", "$$ASCII", "$$UNITS/1.000000", "$$VERSION/200", "$$HEADEREND",
        "$$GEOMETRYSTART",
    ]
    for z in (0.03, 0.06):
        lines.append(f"$$LAYER/{z:.4f}")
        lines.append(f"$$POLYLINE/1,1,5,{-h},{-h},{h},{-h},{h},{h},{-h},{h},{-h},{-h}")
        if thin_wall:
            # 宽度 0.35 mm (< 2 * 0.30 mm) 的外接薄壁悬臂翼
            lines.append(f"$$POLYLINE/7,1,5,{h},-0.17,{h + 3.0},-0.17,{h + 3.0},0.17,{h},0.17,{h},-0.17")
    lines.append("$$GEOMETRYEND")
    path.write_text("\n".join(lines), encoding="ascii")


def _write_support_cli(path: Path) -> None:
    lines = [
        "$$HEADERSTART", "$$ASCII", "$$UNITS/1.000000", "$$VERSION/200", "$$HEADEREND",
        "$$GEOMETRYSTART",
        "$$LAYER/0.0300",
        "$$POLYLINE/1,2,2,-1.0,0.0,1.0,0.0",
        "$$GEOMETRYEND",
    ]
    path.write_text("\n".join(lines), encoding="ascii")


def test_cli_inspector_serializer_and_doe_grid_roundtrip(tmp_path: Path) -> None:
    """测试 CLI 预检摘要、2×2 正交 DoE 矩阵生成及 CSV 序列化往返编译。"""
    cli_path = tmp_path / "thin_bracket.cli"
    _write_demo_cli(cli_path, box_size=8.0, thin_wall=True)

    summary = inspect_cli_summary(str(cli_path))
    assert summary.layer_count == 2
    assert abs(summary.inferred_thickness_um - 30.0) < 0.5
    assert summary.closed_entity_ids == [1, 7]
    assert summary.size_x_mm >= 10.9

    base_part = apply_preset_to_part(
        PartConfig(
            part_id=1, geometry_source="cli", cli_file_path=str(cli_path),
            power_hatch_w=100.0, scan_speed_hatch_mm_s=500.0,
            line_offset_hatch_mm=0.35, export_editable_vectors="all",
            switch_create_local_view=0,
        ),
        "thinwall_lattice",
    )
    grid_parts = clone_part_as_doe_grid(
        base_part, rows=2, cols=2, gap_x_mm=8.0, gap_y_mm=8.0,
        delta_power_row_w=25.0, delta_speed_col=150.0,
        footprint_size_xy_mm=(summary.size_x_mm, summary.size_y_mm),
    )
    assert len(grid_parts) == 4
    assert all(p.coordinate_mode == "override" for p in grid_parts)
    assert grid_parts[0].power_hatch_w == 110.0 and grid_parts[2].power_hatch_w == 135.0
    assert grid_parts[1].scan_speed_hatch_mm_s == 850.0

    cfg_csv = serialize_project_csv(GlobalConfig(base_plate_x_mm=120.0, base_plate_y_mm=120.0), grid_parts, str(tmp_path / "doe.csv"))
    gcfg2, parts2 = parse_csv_config(cfg_csv)
    assert len(parts2) == 4 and parts2[3].power_hatch_w == 135.0

    # 用单件开启 export_editable_vectors="all" 验证 laser1/EditableVectors 分区计数恢复正确
    single_csv = serialize_project_csv(GlobalConfig(80.0, 80.0), [base_part], str(tmp_path / "single.csv"))
    res = build_project_from_csv(single_csv, str(tmp_path / "out"), project_name="ThinProj")
    assert res["audit_report"].passed
    met = evaluate_compiled_project(res["project_dir"], save_outputs=True)
    assert met.contour_vectors > 0
    assert met.thinwall_vectors > 0


def test_new_project_wizard_companion_pairing_and_tab1_sync(tmp_path: Path) -> None:
    """测试新建工程向导自动配对 *_support.cli、DoE 克隆及同步 Tab 1 排布预览。"""
    ent_cli = tmp_path / "impeller.cli"
    sup_cli = tmp_path / "impeller_support.cli"
    _write_demo_cli(ent_cli, box_size=6.0, thin_wall=False)
    _write_support_cli(sup_cli)

    root = tk.Tk()
    root.withdraw()
    try:
        app = SolidifyXWorkbenchApp(root)
        app.var_out_root.set(str(tmp_path / "ws_out"))
        wiz = app.open_new_project_wizard()
        wiz.var_proj_name.set("ImpellerDoE")

        # 同时传入实体与配套支撑 CLI：应只新增 1 个实体零件并自动填充 support_cli_file_path
        added = wiz.add_cli_files([str(ent_cli), str(sup_cli)])
        assert len(added) == 1
        assert os.path.abspath(added[0].support_cli_file_path) == str(sup_cli)

        wiz.clone_selected_doe_grid(rows=1, cols=2, gap_mm=6.0, delta_power_w=0.0, delta_speed=120.0)
        assert len(wiz.parts) == 2

        saved_csv = wiz.save_and_finish()
        expected_csv = tmp_path / "ws_out" / "ImpellerDoE" / "ImpellerDoE_config.csv"
        assert Path(saved_csv) == expected_csv and expected_csv.exists()
        assert Path(app.var_csv_path.get()) == expected_csv
        assert app.var_proj_name.get() == "ImpellerDoE"
    finally:
        root.destroy()


def test_editor_standalone_file_and_filters(tmp_path: Path) -> None:
    """测试 Tab 2 免工程打开独立单文件、Type/Len<= 筛选与单层审计写回。"""
    vecs = [
        ScanVector(x1=0.0, y1=0.0, x2=1.0, y2=0.0, power_w=100.0, speed_or_dwell=500.0, is_spot=False, vec_id=1, exec_order=1),
        ScanVector(x1=0.0, y1=0.5, x2=4.0, y2=0.5, power_w=120.0, speed_or_dwell=600.0, is_spot=False, vec_id=2, exec_order=2),
        ScanVector(x1=2.0, y1=2.0, x2=2.0, y2=2.0, power_w=90.0, speed_or_dwell=0.002, is_spot=True, vec_id=3, exec_order=3),
    ]
    standalone_csv = tmp_path / "loose_part_1_layer_1_vectors.csv"
    export_layer_vectors_csv(str(standalone_csv), vecs)

    root = tk.Tk()
    root.withdraw()
    try:
        app = SolidifyXWorkbenchApp(root, initial_tab=1)
        ed = app.tab_editor
        ed.load_standalone_file(str(standalone_csv))
        assert ed.standalone_mode is True and len(ed.vectors) == 3

        ed.var_type_filter.set("line")
        ed.var_max_len.set("1.5")
        ed._refresh_tree()
        assert ed.visible_indices == [0]

        ed.var_type_filter.set("all")
        ed.var_max_len.set("")
        ed._refresh_tree()
        ed.select_indices([0])
        ed.var_power_mode.set("set")
        ed.var_power_v1.set("165.0")
        ed.apply_current_batch_params()

        rep = ed.save_and_audit_current_layer()
        assert rep.passed and rep.total_vectors == 3
        txt_out = tmp_path / "loose_part_1_layer_1.txt"
        assert txt_out.exists()
        reloaded = import_machine_txt_to_vectors(str(txt_out))
        assert abs(reloaded[0].power_w - 165.0) < 1e-2
    finally:
        root.destroy()


def test_floating_z_layer_thickness_and_hidpi_window_sizing(tmp_path: Path) -> None:
    """验证悬空 Z_min 切片不误算首层层厚，且高分屏下 GUI 窗口自动按屏幕占比展开。"""
    float_cli = tmp_path / "floating_z14.cli"
    lines = ["$$HEADERSTART", "$$ASCII", "$$UNITS/1.000000", "$$VERSION/200", "$$HEADEREND", "$$GEOMETRYSTART"]
    for z in (14.0, 14.125, 14.250):
        lines.append(f"$$LAYER/{z:.4f}")
        lines.append("$$POLYLINE/1,1,5,-2,-2,2,-2,2,2,-2,2,-2,-2")
    lines.append("$$GEOMETRYEND")
    float_cli.write_text("\n".join(lines), encoding="ascii")

    idx = index_cli_file(str(float_cli))
    zg = build_global_z_grid([idx])
    assert zg.layer_thickness_um == [125.0, 125.0, 125.0]
    summary = inspect_cli_summary(str(float_cli))
    assert summary.is_floating_z is True

    # 同步回归真实 Magics 悬空算例（若存在）
    magics_cli = Path(__file__).resolve().parents[2] / "tmp" / "part1_float.cli"
    if magics_cli.exists():
        m_idx = index_cli_file(str(magics_cli))
        m_zg = build_global_z_grid([m_idx])
        assert m_zg.layer_thickness_um[0] == 125.0
        assert inspect_cli_summary(str(magics_cli)).is_floating_z is True

    # 高分屏自适应几何校验（withdraw 状态下按实际申请尺寸与 minsize/target 断言不退回 1280x820）
    root = tk.Tk()
    root.withdraw()
    try:
        SolidifyXWorkbenchApp(root)
        root.update_idletasks()
        target_w, target_h = getattr(root, "_applied_geometry")
        min_w, _ = root.minsize()
        assert target_w >= int(root.winfo_screenwidth() * 0.70)
        assert target_h >= int(root.winfo_screenheight() * 0.70)
        assert target_w > root.winfo_reqwidth() and min_w >= int(root.winfo_screenwidth() * 0.43)
    finally:
        root.destroy()


def test_all_source_modules_within_line_budget_and_tk_isolated() -> None:
    """审计 src/solidifyx 下每个源码文件均 <= 480 行且非 GUI 模块不导入 tkinter。"""
    src_pkg = Path(__file__).resolve().parents[1] / "src" / "solidifyx"
    gui_files = {"gui.py", "editor_gui.py", "editor_dialogs.py", "wizard_gui.py", "gui_widgets.py"}
    oversized = []
    for py_file in sorted(src_pkg.rglob("*.py")):
        lines = py_file.read_text(encoding="utf-8").splitlines()
        if len(lines) > 480:
            oversized.append(f"{py_file.name}: {len(lines)} lines")
        if py_file.name not in gui_files:
            tree = ast.parse("\n".join(lines), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    assert all("tkinter" not in a.name for a in node.names), py_file
                elif isinstance(node, ast.ImportFrom):
                    assert "tkinter" not in (node.module or ""), py_file
    assert not oversized, f"超出 480 行规范限制的模块: {oversized}"
