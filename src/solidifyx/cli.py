"""SolidifyX v2.0 命令行接口（CLI）入口模块（空参数或 `web` 子命令自动启动本地 Web 工作台）。

支持子命令：
    - 无参数 / `web`: 启动 FastAPI + Three.js 本地 Web 工作台（默认浏览器打开）；
    - `gui` / `edit <project_dir>`: 向后兼容别名，直接拉起本地 Web 工作台；
    - `build`: 从配置 CSV 编译生成湖大 PBF-LB 机器文件并自动运行 `audit` 审计；
    - `export-vectors`: 从已有工程导出一批可编辑轨迹表 `_vectors.csv` 及编号图；
    - `compile-vectors`: 将编辑后的 `_vectors.csv` 安全回编至机器 `.txt` 并审计；
    - `apply-rules`: 将跨层模板/空间 ROI `override_rules.json` 离线广播至既有工程；
    - `visualize`: 为既有工程生成离线静态热力图/编号图、扫描动画 GIF 及静态 3D HTML；
    - `benchmark`: 运行多策略（BasicLine / IslandPartition / AdaptiveFull / AdaptiveCoreMerge）对比基准；
    - `audit`: 独立执行上机前湖大协议审计；
    - `template`: 导出标准配置 CSV 模板。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from typing import List, Optional


def _out(msg: str, err: bool = False) -> None:
    """安全输出文本到 stdout/stderr，兼容无控制台窗口（PyInstaller windowed）环境。"""
    stream = sys.stderr if err else sys.stdout
    if getattr(stream, "write", None) is None:
        stream = sys.stdout if err else None
    if stream is not None and getattr(stream, "write", None) is not None:
        print(msg, file=stream, flush=err)

from .engine.compiler import audit_project_directory
from .config.csv_presets import DEFAULT_PRESET_KEY
from .reporting.metrics import evaluate_compiled_project, run_ablation_benchmark
from .engine.override_rules import apply_ruleset_to_project, load_override_ruleset
from .engine.pipeline import (
    build_project_from_csv,
    compile_project_from_csv,
    export_starter_template,
    export_vectors_from_project,
    recompile_edited_vectors,
)
from .config.project_init import create_project_from_cli_specs, inspect_cli_batch
from .engine.vector_io import import_machine_txt_to_vectors
from .version_info import get_app_title


def _build_parser() -> argparse.ArgumentParser:
    """构建命令行参数解析器。"""
    parser = argparse.ArgumentParser(
        prog="solidifyx",
        description=f"{get_app_title()} — 面向复杂截面的粉末床激光熔融路径规划与逐轨迹编译器",
    )
    parser.add_argument("-V", "--version", action="version", version=get_app_title())
    sub = parser.add_subparsers(dest="command", required=True)

    p_web = sub.add_parser("web", help="启动 SolidifyX v2.0 本地 Web 2D/3D 工作台")
    p_web.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    p_web.add_argument("--port", type=int, default=None, help="监听端口（缺省读取用户偏好或自动分配空闲端口）")
    p_web.add_argument("--no-browser", action="store_true", help="启动服务时不自动弹出系统浏览器")
    p_web.add_argument("--project", default=None, help="启动时自动加载的工程根目录")

    p_gui = sub.add_parser("gui", help="兼容别名：启动本地 Web 工作台")
    p_gui.add_argument("--project", default=None, help="启动时自动加载的工程根目录")

    p_edit = sub.add_parser("edit", help="兼容别名：启动本地 Web 工作台并加载指定工程")
    p_edit.add_argument("project_dir", help="工程根目录路径")

    p_build = sub.add_parser("build", help="从配置 CSV 编译生成湖大机器文件并执行协议审计")
    p_build.add_argument("csv_path", help="SolidifyX 配置 CSV 路径")
    p_build.add_argument("-o", "--output", default="output", help="输出根目录（默认 ./output）")
    p_build.add_argument("-n", "--name", default=None, help="可选自定义工程输出目录名")
    p_build.add_argument(
        "--strict-layout",
        action="store_true",
        help="检测到 A 级严重碰撞时立即中止，不继续输出机器文件",
    )
    p_build.add_argument(
        "--with-visuals",
        action="store_true",
        help="编译同时生成离线静态检查图与交互 HTML（默认仅纯编译+审计，零渲染开销）",
    )

    p_exp = sub.add_parser("export-vectors", help="从已有工程导出可编辑 _vectors.csv")
    p_exp.add_argument("project_dir", help="工程根目录路径")
    p_exp.add_argument("--part", type=int, default=None, help="指定零件编号（缺省全部）")
    p_exp.add_argument("--layers", default="all", help="导出层范围（如 '1-5,10' 或 'all'）")

    p_comp = sub.add_parser("compile-vectors", help="将编辑后的 _vectors.csv 回编为机器 TXT")
    p_comp.add_argument("project_dir", help="工程根目录路径")
    p_comp.add_argument("csv_files", nargs="*", help="可选指定回编 CSV 路径（缺省扫描 EditableVectors/）")
    p_comp.add_argument("--no-vis", action="store_true", help="回编后跳过刷新热力图与编号图")

    p_rules = sub.add_parser("apply-rules", help="应用跨层模板/空间 ROI 规则 JSON 并重审计工程")
    p_rules.add_argument("project_dir", help="工程根目录路径")
    p_rules.add_argument("rules_json", help="override_rules.json 路径")

    p_vis = sub.add_parser("visualize", help="离线生成热力图、编号图、扫描 GIF 动画与 3D HTML")
    p_vis.add_argument("project_dir", help="工程根目录路径")
    p_vis.add_argument("--part", type=int, default=1, help="目标零件编号（默认 1）")
    p_vis.add_argument("--layer", type=int, default=1, help="目标层号（默认 1）")
    p_vis.add_argument("--gif", action="store_true", help="导出单层扫描动画 GIF")
    p_vis.add_argument("--html3d", action="store_true", help="导出纯离线 3D 交互 HTML")

    p_bench = sub.add_parser("benchmark", help="运行多策略对比基准与五维量化评估")
    p_bench.add_argument("-o", "--output", default="benchmark_output", help="Benchmark 输出目录")
    p_bench.add_argument("--csv", default=None, help="可选自定义对比 CSV（缺省使用三类代表构型）")

    p_audit = sub.add_parser("audit", help="对既有机器文件工程目录执行协议合规审计")
    p_audit.add_argument("project_dir", help="工程根目录路径")
    p_audit.add_argument("--min-dwell", type=float, default=None, help="覆盖最小点熔驻留下限 (s)")

    p_tpl = sub.add_parser("template", help="导出标准 SolidifyX v2.0 配置 CSV 模板")
    p_tpl.add_argument("out_path", help="模板 CSV 输出路径")

    p_init = sub.add_parser("init", help="从 .cli 切片文件（或目录）新建工程配置 CSV")
    p_init.add_argument("inputs", nargs="+", help="一个或多个 .cli 文件路径，或单个包含 .cli 的目录")
    p_init.add_argument("-o", "--output", default="output/new_project_config.csv", help="输出配置 CSV 路径")
    p_init.add_argument("--name", default=None, help="工程名称（默认取输出 CSV 名称）")
    p_init.add_argument("--preset", default=DEFAULT_PRESET_KEY, help=f"工艺预设名（默认 {DEFAULT_PRESET_KEY}，兼容旧别名）")
    p_init.add_argument("--layout", choices=["keep_magics", "auto_grid", "doe_grid"], default=None, help="排布方式（传入 --doe 时默认 doe_grid）")
    p_init.add_argument("--plate", default=None, help="基板尺寸 W,H（mm，默认自动按包围盒推荐）")
    p_init.add_argument("--thickness", type=float, default=None, help="名义层厚（um，默认由 CLI 推导）")
    p_init.add_argument("--gap", type=float, default=5.0, help="自动排布/DoE 零件间距（mm）")
    p_init.add_argument("--doe", default=None, help="DoE 参数 rows,cols,deltaP,deltaV（如 2,2,15,100）")
    p_init.add_argument("--copy-cli", action="store_true", help="复制 .cli 到工程子目录（便携模式）")
    p_init.add_argument("--path-mode", choices=["relative", "absolute"], default="relative", help="CSV 路径写入格式")

    return parser


def _handle_init(args: argparse.Namespace) -> int:
    """执行 `solidifyx init` 从 `.cli` 批量预检并创建工程 CSV。"""
    cli_files = [p for p in args.inputs if not os.path.isdir(p)]
    dirs = [p for p in args.inputs if os.path.isdir(p)]
    if len(dirs) > 1 or (dirs and cli_files):
        raise ValueError("init 输入支持多个 .cli 文件或单个扫描目录，不可混传多个目录。")
    batch = inspect_cli_batch(cli_paths=cli_files, directory=dirs[0] if dirs else None)
    eff_layout = args.layout if args.layout is not None else ("doe_grid" if args.doe else "auto_grid")
    if args.plate is None:
        rec_plate = batch["recommended_plate_xy_mm"]
        px, py = float(rec_plate[0]), float(rec_plate[1])
    else:
        plate_toks = [float(s.strip()) for s in str(args.plate).split(",") if s.strip()]
        px = plate_toks[0] if len(plate_toks) >= 1 else 100.0
        py = plate_toks[1] if len(plate_toks) >= 2 else px

    from .models import SPOT_MELT_STRATEGIES, PartConfig
    from .user.user_store import apply_any_preset_to_part, resolve_preset_for_init

    eff_preset, custom_fields = resolve_preset_for_init(args.preset)
    doe_params = None
    if args.doe:
        dtoks = [float(s.strip()) for s in str(args.doe).split(",") if s.strip()]
        if not all(math.isfinite(x) for x in dtoks):
            raise ValueError("--doe 参数必须为有限数值。")
        rows_v = int(dtoks[0]) if len(dtoks) >= 1 else 2
        cols_v = int(dtoks[1]) if len(dtoks) >= 2 else 2
        if rows_v < 1 or cols_v < 1:
            raise ValueError("--doe 行列数必须 >= 1。")
        # 根据预设（含 user:* 自定义预设）决定 DoE 第四项缺省步长（点熔按驻留秒数，线扫按速度 mm/s）
        probe_part = apply_any_preset_to_part(PartConfig(part_id=1, geometry_source="cli"), args.preset)
        is_spot = probe_part.melt_strategy in SPOT_MELT_STRATEGIES
        default_col = 0.0005 if is_spot else 100.0
        doe_params = {
            "rows": rows_v,
            "cols": cols_v,
            "delta_power_row_w": float(dtoks[2]) if len(dtoks) >= 3 else 15.0,
            "delta_speed_col": float(dtoks[3]) if len(dtoks) >= 4 else default_col,
        }
    if not math.isfinite(float(args.gap)) or float(args.gap) < 0.0:
        raise ValueError(f"--gap={args.gap} 必须为非负有限数值。")

    out_csv = os.path.abspath(args.output)
    stem = os.path.splitext(os.path.basename(out_csv))[0]
    proj_name = args.name or (stem[:-7] if stem.endswith("_config") else stem)
    res = create_project_from_cli_specs(
        project_name=proj_name,
        save_dir=os.path.dirname(out_csv),
        parts_specs=batch["parts"],
        layout_mode=eff_layout,
        doe_params=doe_params,
        preset_key=eff_preset,
        plate_xy_mm=(px, py),
        layer_thickness_um=(
            args.thickness
            if args.thickness is not None
            else batch["recommended_layer_thickness_um"]
        ),
        copy_cli_into_project=bool(args.copy_cli),
        path_mode=args.path_mode,
        gap_x_mm=float(args.gap),
        gap_y_mm=float(args.gap),
        out_csv_path=out_csv,
        custom_preset_fields=custom_fields,
    )
    if batch["thickness_mismatch_warning"]:
        _out(f"[WARN] {batch['thickness_mismatch_warning']}")
    if batch["floating_parts"]:
        _out(f"[WARN] 存在 {len(batch['floating_parts'])} 件悬空起始 Z 且未配对支撑的零件。")
    _out(f"[Init Done] CSV={res['csv_path']} | Parts={len(res['parts'])} | {res['layout_preview']['summary']}")
    return 0


def _handle_visualize(args: argparse.Namespace) -> int:
    """执行离线工程图、GIF 动画与 3D HTML 生成子命令（惰性加载可视化器）。"""
    from .reporting.visualizer import render_layer_heatmap, render_vector_id_map
    from .reporting.visualizer_ext import render_3d_interactive_html, render_scan_animation

    proj = os.path.abspath(args.project_dir)
    vis_dir = os.path.join(proj, "laser1", "VisualOutput")
    dpi = 220
    manifest_path = os.path.join(proj, "manifest.json")
    if os.path.isfile(manifest_path):
        try:
            with open(manifest_path, "r", encoding="utf-8") as f:
                dpi = int(json.load(f).get("visualize_max_dpi") or 220)
        except Exception:
            pass

    txt_path = os.path.join(proj, "laser1", f"laser_1_part_{args.part}_layer_{args.layer}.txt")
    if os.path.exists(txt_path):
        vecs = import_machine_txt_to_vectors(txt_path)
        hm = render_layer_heatmap(
            vecs, args.part, args.layer,
            os.path.join(vis_dir, f"Power_Speed_Heatmap_Part_{args.part}_Layer_{args.layer}.png"),
            dpi=dpi,
        )
        vm = render_vector_id_map(
            vecs, args.part, args.layer,
            os.path.join(vis_dir, f"Vector_ID_Map_Part_{args.part}_Layer_{args.layer}.png"),
            dpi=dpi,
        )
        print(f"Visual plots written: {hm}, {vm}")
        if args.gif:
            gif = render_scan_animation(
                vecs, args.part, args.layer,
                os.path.join(vis_dir, f"Scan_Animation_Part_{args.part}_Layer_{args.layer}.gif"),
                dpi=min(dpi, 150),
            )
            print(f"Animation written: {gif}")
    elif not args.html3d or args.gif:
        _out(f"[ERROR] 找不到目标层机器文件: {txt_path}", err=True)
        return 1

    if args.html3d:
        h3d = render_3d_interactive_html(proj)
        print(f"Interactive 3D HTML written: {h3d}")

    evaluate_compiled_project(proj, save_outputs=True)
    return 0


def _configure_stdio_utf8() -> None:
    """尽量将标准输入输出流切换为 UTF-8，避免 Windows GBK 终端中文日志乱码。"""
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if reconf is not None:
            try:
                reconf(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main(argv: Optional[List[str]] = None) -> int:
    """CLI 与本地 Web 工作台统一主入口函数，返回进程退出码（0 表示成功）。"""
    _configure_stdio_utf8()
    eff_argv = sys.argv[1:] if argv is None else list(argv)
    if not eff_argv:
        try:
            from .web import run_web_server

            run_web_server()
            return 0
        except (ValueError, FileNotFoundError, OSError) as exc:
            _out(f"[ERROR] {exc}", err=True)
            return 1

    parser = _build_parser()
    args = parser.parse_args(eff_argv)
    try:
        return _dispatch_command(args)
    except (ValueError, FileNotFoundError, OSError) as exc:
        _out(f"[ERROR] {exc}", err=True)
        return 1


def _dispatch_command(args: argparse.Namespace) -> int:
    """按解析后的子命令名分发至对应内核流程或本地 Web 启动器。"""

    if args.command == "web":
        if args.port is not None and (args.port < 0 or args.port > 65535):
            raise ValueError(f"--port={args.port} 必须在 0 或 1~65535 之间。")
        from .web import run_web_server

        host_norm = str(args.host).strip().lower()
        if host_norm not in ("127.0.0.1", "localhost", "::1"):
            _out(
                f"[SECURITY WARNING] 正在非本地环回地址 ({args.host}) 上启动 Web 工作台，"
                "本地文件浏览、配置读写与编译接口将暴露到外部网络！",
                err=True,
            )
        run_web_server(
            host=args.host,
            port=args.port,
            open_browser=False if args.no_browser else None,
            initial_project_dir=args.project,
        )
        return 0

    if args.command == "gui":
        from .web import run_web_server

        run_web_server(initial_project_dir=args.project)
        return 0

    if args.command == "edit":
        from .web import run_web_server

        run_web_server(initial_project_dir=args.project_dir)
        return 0

    if args.command == "build":
        runner = build_project_from_csv if args.with_visuals else compile_project_from_csv
        res = runner(
            csv_path=args.csv_path,
            output_root=args.output,
            project_name=args.name,
            allow_collision=not args.strict_layout,
        )
        print(res["conflict_report"].format_summary())
        if res.get("aborted"):
            extra_vis = f"布局图: {res['overview_path']}" if res.get("overview_path") else "已跳过可视化渲染"
            print(f"[Aborted] 检测到零件碰撞，已停止编译。{extra_vis}")
            return 2
        rep = res["audit_report"]
        print(
            f"[Build Done] {res['project_dir']} | Files={rep.checked_files}, "
            f"Vectors={rep.total_vectors} (Lines={rep.line_vectors}, Spots={rep.spot_vectors})"
        )
        if not rep.passed:
            for err in rep.errors:
                print(f"  [AUDIT ERROR] {err}")
            return 1
        print("[Audit PASS] 100% 符合湖大 PBF-LB 机器文件协议。")
        return 0

    if args.command == "export-vectors":
        files = export_vectors_from_project(
            project_dir=args.project_dir,
            part_id=args.part,
            layer_spec=args.layers,
        )
        print(f"Exported {len(files)} editable vector CSV(s).")
        return 0

    if args.command == "compile-vectors":
        res = recompile_edited_vectors(
            project_dir=args.project_dir,
            csv_paths=args.csv_files or None,
            refresh_visuals=not args.no_vis,
        )
        rep = res["audit_report"]
        print(f"Recompiled {len(res['recompiled_files'])} layer file(s).")
        if not rep.passed:
            for err in rep.errors:
                print(f"  [AUDIT ERROR] {err}")
            return 1
        print("[Audit PASS] 回编文件已通过协议审计。")
        return 0

    if args.command == "apply-rules":
        ruleset = load_override_ruleset(args.rules_json)
        res = apply_ruleset_to_project(args.project_dir, ruleset)
        rep = res["audit_report"]
        print(f"Applied rules: {res['total_hits']} hits across {len(res['updated_files'])} file(s).")
        for warn in res.get("warnings", []):
            print(f"  [WARN] {warn}")
        if not rep.passed:
            for err in rep.errors:
                print(f"  [AUDIT ERROR] {err}")
            return 1
        return 0

    if args.command == "visualize":
        return _handle_visualize(args)

    if args.command == "benchmark":
        res = run_ablation_benchmark(output_dir=args.output, csv_path=args.csv)
        print(f"Benchmark complete ({len(res['records'])} runs). Summary: {res['summary_csv']}")
        print(f"Comparison chart: {res['chart_path']}")
        failed = [r for r in res["records"] if not r.get("audit_passed")]
        if failed:
            for rec in failed:
                print(f"  [BENCHMARK AUDIT FAIL] {rec.get('archetype')}/{rec.get('scheme')}: errors={rec.get('audit_error_count')}")
            return 1
        return 0

    if args.command == "audit":
        if args.min_dwell is not None and (not math.isfinite(args.min_dwell) or args.min_dwell < 0.0):
            raise ValueError(f"--min-dwell={args.min_dwell} 必须为非负有限数值。")
        rep = audit_project_directory(
            project_dir=args.project_dir,
            override_min_spot_dwell_s=args.min_dwell,
        )
        print(
            f"Audit Result: {'PASS' if rep.passed else 'FAIL'} | "
            f"Files={rep.checked_files}, Vectors={rep.total_vectors}"
        )
        for err in rep.errors:
            print(f"  [ERROR] {err}")
        return 0 if rep.passed else 1

    if args.command == "template":
        saved = export_starter_template(args.out_path)
        print(f"Template written to: {saved}")
        return 0

    if args.command == "init":
        return _handle_init(args)

    return 1


if __name__ == "__main__":
    sys.exit(main())
