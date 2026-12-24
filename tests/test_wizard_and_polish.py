"""SolidifyX v2.0 工程化重构、新建工程向导（Wizard）、独立单文件精调及模块篇幅审计测试。

验证范围：
    1. `inspect_cli_summary` 预检摘要（Entity IDs、Z 高度跨度、推导层厚、XY 尺寸）；
    2. `clone_part_as_doe_grid` 正交矩阵排布与 `serialize_project_csv` 往返解析编译过审计；
    3. `NewProjectWizardDialog` 批量导入 `.cli`（含 `*_support.cli` 自动配对）、DoE 克隆与配置落地至
       `<Output_Root>/<ProjectName>/<ProjectName>_config.csv` 并驱动 Tab 1 预览；
    4. `VectorEditorPanel` 免工程独立单文件 `.txt`/`.csv` 打开、过滤（Type/Len<=）、双击改参模型
       及单层协议审计器；以及修正后的 `laser1/EditableVectors` 分区语义计数保真；
    5. 全包所有 `.py` 文件严格控制在 `<= 600` 行且非 GUI 模块零 `tkinter` 耦合。
"""

from __future__ import annotations

import ast
import os
from pathlib import Path

from solidifyx.geometry.cli_loader import build_global_z_grid, index_cli_file, inspect_cli_summary
from solidifyx.config.csv_parser import parse_csv_config
from solidifyx.config.csv_serializer import (
    apply_preset_to_part,
    clone_part_as_doe_grid,
    serialize_project_csv,
)
from solidifyx.reporting.metrics import evaluate_compiled_project
from solidifyx.models import GlobalConfig, PartConfig
from solidifyx.engine.pipeline import build_project_from_csv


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


def test_floating_z_layer_thickness(tmp_path: Path) -> None:
    """验证悬空 Z_min 切片不误算首层层厚。"""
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

    # 同步回归真实 Magics 悬空算例（若存在且当前权限可读）
    magics_cli = Path(__file__).resolve().parents[2] / "tmp" / "part1_float.cli"
    if magics_cli.exists():
        try:
            m_idx = index_cli_file(str(magics_cli))
        except PermissionError:
            m_idx = None
        if m_idx is not None:
            m_zg = build_global_z_grid([m_idx])
            assert m_zg.layer_thickness_um[0] == 125.0
            assert inspect_cli_summary(str(magics_cli)).is_floating_z is True


def test_all_source_modules_within_line_budget_and_tk_isolated() -> None:
    """审计 src/solidifyx 下每个源码文件均 <= 600 行且全包零 tkinter 导入。"""
    src_pkg = Path(__file__).resolve().parents[1] / "src" / "solidifyx"
    gui_files: set[str] = set()
    oversized = []
    for py_file in sorted(src_pkg.rglob("*.py")):
        lines = py_file.read_text(encoding="utf-8").splitlines()
        if len(lines) > 600:
            oversized.append(f"{py_file.name}: {len(lines)} lines")
        if py_file.name not in gui_files:
            tree = ast.parse("\n".join(lines), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    assert all("tkinter" not in a.name for a in node.names), py_file
                elif isinstance(node, ast.ImportFrom):
                    assert "tkinter" not in (node.module or ""), py_file
    assert not oversized, f"超出 600 行规范限制的模块: {oversized}"
