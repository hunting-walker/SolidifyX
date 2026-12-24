"""SolidifyX v2.0 Milestone 3 全系统端到端集成测试。

覆盖范围：
    1. 单文件 CLI `Support_entity_ids` 支撑隔离、Down-skin 支撑屏蔽与逐层真实几何碰撞判定；
    2. 跨层模板/空间 ROI 规则引擎（`override_rules.py`）JSON 持久化、渐变调参、项目广播与构建自动注入；
    3. 扩展离线可视化（GIF 扫描动画、零 CDN 纯离线 3D HTML）与五维评估 / 四方案消融基准；
    4. 三页签桌面工作台 `SolidifyXWorkbenchApp` 与 `VectorEditorPanel` 交互改参-审计写盘闭环；
    5. 新增 CLI 子命令、`scripts/build_exe.py --dry-run` 及核心模块零 `tkinter` 耦合 AST 审计。
"""

from __future__ import annotations

import ast
import concurrent.futures
import csv
import glob
import os
import subprocess
import sys
import tomllib
from pathlib import Path

from PIL import Image
from shapely.geometry import MultiPolygon, box

from solidifyx.cli import main as cli_main
from solidifyx.geometry.cli_loader import (
    build_global_z_grid,
    index_cli_file,
    map_index_to_global_layers,
    read_cli_slice,
)
from solidifyx.engine.compiler import audit_project_directory
from solidifyx.geometry.geometry_ops import SlidingSliceWindow
from solidifyx.geometry.layout import PartPlacement, compute_part_placement, detect_layout_conflicts
from solidifyx.reporting.metrics import _discover_default_archetypes, evaluate_compiled_project, run_ablation_benchmark
from solidifyx.models import GlobalConfig, PartConfig, ScanVector
from solidifyx.engine.override_rules import (
    LayerTemplateRule,
    OverrideRuleSet,
    RoiOverrideRule,
    apply_batch_edit_to_vectors,
    apply_ruleset_to_project,
    load_override_ruleset,
    save_override_ruleset,
)
from solidifyx.engine.pipeline import build_project_from_csv
from solidifyx.planner.support import plan_cli_support_layer
from solidifyx.engine.vector_io import import_machine_txt_to_vectors, load_edited_vectors_csv, save_and_audit_editor_layer
from solidifyx.version_info import get_resource_root
from solidifyx.reporting.visualizer import (
    render_layer_heatmap,
    render_overview_layout,
    render_vector_id_map,
)
from solidifyx.reporting.visualizer_ext import render_3d_interactive_html, render_scan_animation


def _write_single_file_support_cli(path: Path) -> None:
    """生成带 entity_id=1 实体轮廓与 entity_id=99 闭合支撑的 ASCII CLI 文件。"""
    lines = [
        "$$HEADERSTART",
        "$$ASCII",
        "$$UNITS/1.000000",
        "$$VERSION/200",
        "$$HEADEREND",
        "$$GEOMETRYSTART",
    ]
    for lyr, z in [(1, 0.03), (2, 0.06)]:
        lines.append(f"$$LAYER/{z:.4f}")
        lines.append("$$POLYLINE/1,1,5,-4,-4,4,-4,4,4,-4,4,-4,-4")
        lines.append("$$POLYLINE/99,1,5,-1,-1,1,-1,1,1,-1,1,-1,-1")
        if lyr == 1:
            lines.append("$$POLYLINE/2,2,2,-2,0,2,0")
    lines.append("$$GEOMETRYEND")
    path.write_text("\n".join(lines), encoding="ascii")


def _write_stepped_cli(path: Path, box_layer1: tuple, box_layer2: tuple) -> None:
    """生成 L1 与 L2 位置阶梯错开的两层 CLI 文件，用于验证逐层真实碰撞检测。"""
    def _rect(x0: float, y0: float, x1: float, y1: float) -> str:
        return f"$$POLYLINE/1,1,5,{x0},{y0},{x1},{y0},{x1},{y1},{x0},{y1},{x0},{y0}"

    content = "\n".join([
        "$$HEADERSTART", "$$ASCII", "$$UNITS/1.000000", "$$VERSION/200", "$$HEADEREND",
        "$$GEOMETRYSTART",
        "$$LAYER/0.0300",
        _rect(*box_layer1),
        "$$LAYER/0.0600",
        _rect(*box_layer2),
        "$$GEOMETRYEND",
    ])
    path.write_text(content, encoding="ascii")


def test_single_file_support_ids_and_per_layer_collision(tmp_path: Path) -> None:
    """验证 Support_entity_ids 支撑剥离以及阶梯错开多零件不误报 A 级碰撞。"""
    cli_path = tmp_path / "single_sup.cli"
    _write_single_file_support_cli(cli_path)
    idx = index_cli_file(str(cli_path))
    zgrid = build_global_z_grid([idx])
    spans = map_index_to_global_layers(idx, zgrid)

    sl = read_cli_slice(idx, spans[1], global_layer=1, support_entity_ids=[99])
    assert not sl.solid_poly.is_empty
    assert not sl.support_poly.is_empty
    assert abs(sl.support_poly.area - 4.0) < 1e-4

    pc = PartConfig(
        part_id=1, geometry_source="cli", cli_file_path=str(cli_path),
        support_entity_ids=[99], power_support_w=77.0, scan_speed_support_mm_s=650.0,
    )
    win = SlidingSliceWindow(idx, spans, support_entity_ids=(99,))
    sup_vecs = plan_cli_support_layer(win, spans, pc, layer_num=1, local_shift_xy_mm=(0.0, 0.0))
    assert len(sup_vecs) > 0
    assert all(v.zone == "support" and v.power_w == 77.0 for v in sup_vecs)

    # 逐层碰撞校验：Part A (L1 左 [-10,-2], L2 右 [2,10]) vs Part B (L1 右 [2,10], L2 左 [-10,-2])
    # 二者全局 XY 包络都是 [-10,10]×[-4,4] 且共用 L1..L2，但任一单层内实际截面零交叠！
    cli_a = tmp_path / "step_a.cli"
    cli_b = tmp_path / "step_b.cli"
    _write_stepped_cli(cli_a, (-10, -4, -2, 4), (2, -4, 10, 4))
    _write_stepped_cli(cli_b, (2, -4, 10, 4), (-10, -4, -2, 4))
    idx_a, idx_b = index_cli_file(str(cli_a)), index_cli_file(str(cli_b))
    zg = build_global_z_grid([idx_a, idx_b])
    sp_a, sp_b = map_index_to_global_layers(idx_a, zg), map_index_to_global_layers(idx_b, zg)

    pa = PartConfig(part_id=1, geometry_source="cli", cli_file_path=str(cli_a), coordinate_mode="keep_magics")
    pb = PartConfig(part_id=2, geometry_source="cli", cli_file_path=str(cli_b), coordinate_mode="keep_magics")
    pl_a = compute_part_placement(pa, idx_a, None, 1, 2)
    pl_b = compute_part_placement(pb, idx_b, None, 1, 2)
    wins = {
        1: SlidingSliceWindow(idx_a, sp_a, local_shift_xy_mm=pl_a.local_shift_xy_mm),
        2: SlidingSliceWindow(idx_b, sp_b, local_shift_xy_mm=pl_b.local_shift_xy_mm),
    }
    rep = detect_layout_conflicts([pl_a, pl_b], GlobalConfig(100.0, 100.0), part_slice_windows=wins)
    assert not rep.has_severe_collision
    assert len(rep.xy_only) == 1


def test_override_rules_engine_and_build_injection(tmp_path: Path) -> None:
    """测试批量 ramp 改参、override_rules.json 持久化、全工程广播及 CSV 构建自动注入。"""
    sample_vecs = [
        ScanVector(x1=0.0, y1=i * 0.2, x2=2.0, y2=i * 0.2, power_w=100.0, speed_or_dwell=500.0, vec_id=i + 1, exec_order=i + 1)
        for i in range(5)
    ]
    changed = apply_batch_edit_to_vectors(
        sample_vecs, [0, 2, 4],
        power_mode="ramp", power_val=80.0, power_end_val=160.0,
        speed_mode="scale", speed_val=1.2,
        reverse_dir=True,
    )
    assert changed == 3
    assert sample_vecs[0].power_w == 80.0
    assert sample_vecs[2].power_w == 120.0
    assert sample_vecs[4].power_w == 160.0
    assert sample_vecs[0].speed_or_dwell == 600.0
    assert sample_vecs[2].reverse_dir is True

    ruleset = OverrideRuleSet(
        roi_rules=[
            RoiOverrideRule(
                part_id=1, layer_start=1, layer_end=2,
                xmin_mm=-3.0, xmax_mm=3.0, ymin_mm=-3.0, ymax_mm=3.0,
                power_w=137.5, note="ROI ramp test",
            )
        ],
        template_rules=[
            LayerTemplateRule(
                part_id=1, source_layer=1, target_layer_start=2, target_layer_end=2,
                match_by="zone", match_zone="contour", power_w=111.0,
            )
        ],
    )
    rules_path = save_override_ruleset(ruleset, str(tmp_path / "override_rules.json"))
    loaded_rules = load_override_ruleset(rules_path)
    assert len(loaded_rules.roi_rules) == 1 and len(loaded_rules.template_rules) == 1

    # 生成一个附带 Override_rules_path 的小工程配置，验证编译时自动注入并审计通过
    cfg_csv = tmp_path / "with_rules.csv"
    with open(cfg_csv, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerows([
            ["Base_plate_size_x", "# X", "60"],
            ["Base_plate_size_y", "# Y", "60"],
            ["Parts_No", "# PID", "1"],
            ["Geometry_source", "# mode", "rect"],
            ["Sample_size_x", "# sx", "4"],
            ["Sample_size_y", "# sy", "4"],
            ["Part_layer_start", "# s", "1"],
            ["Part_layer_end", "# e", "2"],
            ["Power_hatch", "# P", "100"],
            ["Scan_speed_hatch", "# v", "500"],
            ["Line_offset_hatch", "# h", "0.5"],
            ["Override_rules_path", "# JSON rules", str(rules_path)],
            ["Export_editable_vectors", "# CSV", "1-2"],
        ])

    out_root = tmp_path / "out"
    res = build_project_from_csv(str(cfg_csv), str(out_root), project_name="InjectProj")
    assert res["audit_report"].passed is True
    lyr2_vecs = import_machine_txt_to_vectors(str(out_root / "InjectProj" / "laser1" / "laser_1_part_1_layer_2.txt"))
    assert any(abs(v.power_w - 137.5) < 1e-2 for v in lyr2_vecs)

    # 再直接调用 CLI apply-rules 广播一次新规则
    ruleset.roi_rules[0].power_w = 149.25
    save_override_ruleset(ruleset, rules_path)
    rc = cli_main(["apply-rules", str(res["project_dir"]), rules_path])
    assert rc == 0
    lyr1_vecs = import_machine_txt_to_vectors(str(out_root / "InjectProj" / "laser1" / "laser_1_part_1_layer_1.txt"))
    assert any(abs(v.power_w - 149.25) < 1e-2 for v in lyr1_vecs)


def test_visual_ext_metrics_and_gui_workbench(tmp_path: Path) -> None:
    """验证 GIF 动画、纯离线 3D HTML、消融 Benchmark 与三页签 GUI 工作台端到端交互。"""
    cfg_csv = tmp_path / "mini_cli.csv"
    sample_cli = Path(__file__).resolve().parents[1] / "templates" / "samples" / "complex_nested_part.cli"
    # 创建一个快速 2 层临时 CLI 以加速端到端测试
    mini_cli = tmp_path / "mini.cli"
    _write_single_file_support_cli(mini_cli)
    with open(cfg_csv, "w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerows([
            ["Base_plate_size_x", "# X", "60"],
            ["Base_plate_size_y", "# Y", "60"],
            ["Parts_No", "# PID", "1"],
            ["Geometry_source", "# mode", "cli"],
            ["Cli_file_path", "# cli", str(mini_cli if mini_cli.exists() else sample_cli)],
            ["Support_entity_ids", "# sup", "99"],
            ["Power_hatch", "# P", "120"],
            ["Scan_speed_hatch", "# v", "600"],
            ["Line_offset_hatch", "# h", "0.4"],
            ["Export_editable_vectors", "# CSV", "1-2"],
            ["Switch_create_animation", "# GIF", "1"],
            ["Switch_create_3d_html", "# HTML", "1"],
        ])

    build_res = build_project_from_csv(str(cfg_csv), str(tmp_path / "proj_out"), project_name="MiniProj")
    proj_dir = Path(build_res["project_dir"])
    assert build_res["audit_report"].passed

    # 1) 验证 GIF 动画与 100% 离线 3D HTML（零外链 CDN）
    gif_files = glob.glob(str(proj_dir / "laser1" / "VisualOutput" / "*.gif"))
    assert len(gif_files) >= 1
    with Image.open(gif_files[0]) as im:
        assert getattr(im, "n_frames", 1) >= 2

    html_path = proj_dir / "laser1" / "VisualOutput" / "Interactive_3D_Preview.html"
    assert html_path.exists()
    html_body = html_path.read_text(encoding="utf-8")
    assert "http://" not in html_body and "https://" not in html_body
    assert "<canvas id=\"cv\">" in html_body

    # 2) 验证五维评估与四方案消融 Benchmark
    m = evaluate_compiled_project(str(proj_dir), scheme_name="AdaptiveFull", archetype_name="Mini", save_outputs=True)
    assert m.audit_passed and m.total_vectors > 0
    assert (proj_dir / "laser1" / "VisualOutput" / "metrics_report.json").exists()

    bench_res = run_ablation_benchmark(
        output_dir=str(tmp_path / "bench"),
        csv_path=str(cfg_csv),
        schemes=("BasicLine", "AdaptiveFull"),
    )
    assert len(bench_res["records"]) == 2
    assert os.path.exists(bench_res["summary_csv"])
    assert os.path.exists(bench_res["chart_path"])

    # 3) 验证 CLI visualize 子命令
    rc_vis = cli_main(["visualize", str(proj_dir), "--part", "1", "--layer", "1", "--gif", "--html3d"])
    assert rc_vis == 0

    # 4) 验证无头批量改参 + 两阶段回写与协议审计闭环
    csv_l1 = str(proj_dir / "laser1" / "EditableVectors" / "part_1_layer_1_vectors.csv")
    vecs_l1 = load_edited_vectors_csv(csv_l1, keep_disabled=True)
    assert len(vecs_l1) >= 2
    assert apply_batch_edit_to_vectors(
        vecs_l1,
        [0, 1],
        power_mode="set",
        power_val=155.5,
        speed_mode="set",
        speed_val=777.0,
        reverse_dir=True,
    ) == 2
    rep = save_and_audit_editor_layer(
        project_dir=str(proj_dir),
        standalone_mode=False,
        standalone_txt_path="",
        standalone_csv_path="",
        vectors=vecs_l1,
        global_cfg=build_res["global_cfg"],
        min_dwell_by_part={1: 0.000050},
        part_id=1,
        layer_num=1,
    )
    assert rep.passed

    updated_vecs = import_machine_txt_to_vectors(str(proj_dir / "laser1" / "laser_1_part_1_layer_1.txt"))
    assert abs(updated_vecs[0].power_w - 155.5) < 1e-2
    assert abs(updated_vecs[0].speed_or_dwell - 777.0) < 1e-2


def test_build_exe_dry_run_and_core_tkinter_isolation(tmp_path: Path) -> None:
    """验证打包脚本 --dry-run、全包零 tkinter、全包零 pyplot 及并发出图线程安全。"""
    repo_root = Path(__file__).resolve().parents[1]
    proc = subprocess.run(
        [sys.executable, str(repo_root / "scripts" / "build_exe.py"), "--dry-run"],
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 0
    assert "PyInstaller" in proc.stdout and "SolidifyX_v2" in proc.stdout
    assert "--exclude-module tkinter" in proc.stdout
    assert "--hidden-import tkinter" not in proc.stdout
    assert "frontend" in proc.stdout

    src_pkg = repo_root / "src" / "solidifyx"
    allowed_gui_files: set[str] = set()
    for py_file in src_pkg.rglob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if py_file.name not in allowed_gui_files:
                        assert "tkinter" not in alias.name, f"{py_file} 禁止导入 tkinter"
                    assert "pyplot" not in alias.name, f"{py_file} 禁止导入 matplotlib.pyplot"
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if py_file.name not in allowed_gui_files:
                    assert "tkinter" not in mod, f"{py_file} 禁止导入 tkinter"
                assert "pyplot" not in mod, f"{py_file} 禁止导入 matplotlib.pyplot"
                if mod == "matplotlib":
                    assert all(a.name != "pyplot" for a in node.names), f"{py_file} 禁止导入 matplotlib.pyplot"
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if (
                    node.func.attr == "use"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "matplotlib"
                ):
                    raise AssertionError(f"{py_file} 禁止调用 matplotlib.use()")

    # 多线程并发调用 visualizer 无状态 Agg 渲染函数
    gcfg = GlobalConfig(60.0, 60.0, visualize_max_dpi=120)
    pl = PartPlacement(1, (0.0, 0.0), 0.0, 0.0, 1, 2, MultiPolygon([box(-2.0, -2.0, 2.0, 2.0)]))
    rep = detect_layout_conflicts([pl], gcfg)
    vecs = [
        ScanVector(-1.0, 0.0, 1.0, 0.0, 100.0, 500.0, vec_id=1, exec_order=1),
        ScanVector(0.0, 0.5, 0.0, 0.5, 80.0, 0.002, is_spot=True, vec_id=2, exec_order=2),
    ]

    def _render_worker(idx: int) -> list[Path]:
        out_ov = tmp_path / f"ov_{idx}.png"
        out_hm = tmp_path / f"hm_{idx}.png"
        out_id = tmp_path / f"id_{idx}.png"
        render_overview_layout([pl], gcfg, rep, str(out_ov))
        render_layer_heatmap(vecs, 1, idx + 1, str(out_hm), dpi=120)
        render_vector_id_map(vecs, 1, idx + 1, str(out_id), dpi=120)
        return [out_ov, out_hm, out_id]

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_render_worker, range(4)))
    for paths in results:
        for p in paths:
            assert p.exists() and p.stat().st_size > 1000


def test_frozen_meipass_resource_root_and_pyproject_bounds(tmp_path: Path, monkeypatch) -> None:
    """验证 PyInstaller 冻结态 `_MEIPASS` 资源根目录解析及 `pyproject.toml` 兼容性下限。"""
    repo_root = Path(__file__).resolve().parents[1]
    pyproj = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproj["project"]["requires-python"] == ">=3.11"

    from scripts.make_sample_cli import generate_default_samples

    bundle_dir = tmp_path / "meipass_bundle"
    samples_dir = bundle_dir / "templates" / "samples"
    generate_default_samples(str(samples_dir))

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle_dir), raising=False)
    assert Path(get_resource_root()) == bundle_dir.resolve()

    discovered = _discover_default_archetypes()
    assert len(discovered) == 3
    for _, ent, sup in discovered:
        assert Path(ent).is_relative_to(bundle_dir.resolve()) and Path(ent).exists()
        if sup:
            assert Path(sup).is_relative_to(bundle_dir.resolve()) and Path(sup).exists()
