"""SolidifyX v2.0 端到端编译流水线与两阶段轨迹回编调度模块。

功能职责：
    1. `build_project_from_csv`: 编排 Pass 1（CLI 字节索引 + 全局 Z 网格 + 布局碰撞检测）
       与 Pass 2（逐层流式生成轮廓/填充/支撑、按需导出 `_vectors.csv`、写入 8 列机器 TXT
       及执行上机前 `audit` 协议审计）；
    2. `export_vectors_from_project`: 将既有 `laser1/*.txt` 逆向导出为可编辑 `_vectors.csv` 与编号图；
    3. `recompile_edited_vectors`: 将科研人员修改后的 `_vectors.csv` 回编为机器 `.txt` 并重新通过 `audit`。
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .compiler import (
    audit_project_directory,
    audit_single_layer_file,
    write_global_and_position_files,
    write_layer_txt,
    write_project_manifest,
)
from ..config.csv_parser import parse_csv_config, parse_layer_selection, write_template_csv
from ..geometry.geometry_ops import SlidingSliceWindow
from ..utils.io_utils import validate_project_name
from ..utils.tx_utils import FileRollbackGuard
from ..geometry.layout import prepare_project_layout
from ..models import GlobalConfig, ScanVector
from .override_rules import OverrideRuleSet, apply_ruleset_to_layer, load_override_ruleset, save_override_ruleset
from .parallel_build import build_and_run_parallel_pass2, resolve_effective_workers
from ..planner.adaptive_layer import plan_single_cli_layer, plan_single_rect_layer
from ..planner.region_replan import check_pure_scan_promotion
from .project_replan import save_project_source_snapshot
from .vector_io import (
    export_layer_vectors_csv,
    import_machine_txt_to_vectors,
    load_edited_vectors_csv,
    refresh_manifest_layer_summaries,
    summarize_layer_vectors,
)

_VECTOR_CSV_RE = re.compile(r"^part_(\d+)_layer_(\d+)_vectors\.csv$")
_LAYER_TXT_RE = re.compile(r"^laser_1_part_(\d+)_layer_(\d+)\.txt$")


def compile_project_from_csv(
    csv_path: str,
    output_root: str,
    project_name: Optional[str] = None,
    allow_collision: bool = True,
    on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
    force_export_all_vectors: bool = False,
    max_workers: Optional[int] = None,
) -> Dict[str, Any]:
    """纯无头编译内核入口：零 `matplotlib` / 零 `visualizer` 导入完成端到端编译与审计。"""
    return build_project_from_csv(
        csv_path=csv_path, output_root=output_root, project_name=project_name,
        allow_collision=allow_collision, generate_visuals=False, on_progress=on_progress,
        force_export_all_vectors=force_export_all_vectors, max_workers=max_workers,
    )


def build_project_from_csv(
    csv_path: str,
    output_root: str,
    project_name: Optional[str] = None,
    allow_collision: bool = True,
    generate_visuals: bool = True,
    on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
    force_export_all_vectors: bool = False,
    max_workers: Optional[int] = None,
) -> Dict[str, Any]:
    """根据 CSV 配置执行端到端编译、布局检测、按需导出与协议审计。

    参数：
        csv_path: SolidifyX v2.0（或 v1.0 兼容）参数 CSV 文件路径。
        output_root: 输出工程根目录。
        project_name: 可选自定义输出子目录名（默认为 CSV 文件主名）。
        allow_collision: 当检测到 A 级严重碰撞时是否允许继续生成（False 时中止）。
        generate_visuals: 是否生成离线 `VisualOutput` 检查图与交互 HTML（为 False 时零渲染导入）。

    返回：
        包含 `project_dir`, `laser1_dir`, `manifest_path`, `audit_report`, `conflict_report`,
        `placements`, `exported_vector_csvs` 的结果字典。
    """
    global_cfg, part_configs = parse_csv_config(csv_path)
    proj_name = validate_project_name(project_name if project_name is not None else os.path.splitext(os.path.basename(csv_path))[0])
    abs_root = os.path.abspath(output_root)
    project_dir = os.path.abspath(os.path.join(abs_root, proj_name))
    if os.path.commonpath([abs_root, project_dir]) != abs_root:
        raise ValueError(f"工程输出目录 '{project_dir}' 超出输出根目录 '{abs_root}'。")
    laser1_dir = os.path.join(project_dir, "laser1")
    vis_dir = os.path.join(project_dir, "VisualOutput")
    edit_dir = os.path.join(project_dir, "EditableVectors")
    os.makedirs(laser1_dir, exist_ok=True)

    t_start = time.perf_counter()
    # --------------------------------------------------------------------------
    # Pass 1: 复用共享排布内核（CLI 索引 + 全局 Z 网格 + 布局定位 + 逐层碰撞校验）
    # --------------------------------------------------------------------------
    prepared = prepare_project_layout(global_cfg, part_configs)
    entity_indices = prepared.entity_indices
    support_indices = prepared.support_indices
    entity_layer_maps = prepared.entity_layer_maps
    support_layer_maps = prepared.support_layer_maps
    placements = prepared.placements
    eff_thick = prepared.effective_thickness_um
    conflict_report = prepared.conflict_report

    if on_progress is not None:
        on_progress(
            {
                "event": "layout",
                "has_severe_collision": conflict_report.has_severe_collision,
                "summary": conflict_report.format_summary(),
                "floating_z_warning": prepared.floating_z_warning,
                "elapsed_s": round(time.perf_counter() - t_start, 3),
            }
        )

    generated_plots: List[str] = []
    overview_path = ""
    if generate_visuals:
        from ..reporting.visualizer import render_overview_layout
        os.makedirs(vis_dir, exist_ok=True)
        overview_path = os.path.join(vis_dir, "Overview_Part_Layout.png")
        render_overview_layout(placements, global_cfg, conflict_report, overview_path)
        generated_plots.append(overview_path)

    if conflict_report.has_severe_collision and not allow_collision:
        return {
            "aborted": True,
            "project_dir": project_dir,
            "laser1_dir": laser1_dir,
            "global_cfg": global_cfg,
            "conflict_report": conflict_report,
            "placements": placements,
            "overview_path": overview_path,
        }

    # 按零件收集覆盖规则；多零件共用同一规则 JSON 时通过 seen_rule_paths 去重，避免工程级持久化重复叠加
    rulesets_by_pid: Dict[int, Optional[OverrideRuleSet]] = {}
    eff_part_configs: List[Any] = []
    merged_region_rules: List[Any] = []
    merged_roi_rules: List[Any] = []
    merged_tpl_rules: List[Any] = []
    seen_rule_paths: set[str] = set()
    for p in part_configs:
        if p.override_rules_path:
            rs_loaded = load_override_ruleset(p.override_rules_path)
            rulesets_by_pid[p.part_id] = rs_loaded
            p_eff, _, _ = check_pure_scan_promotion(p, rs_loaded.region_strategy_rules, time_decimals=global_cfg.time_decimal_places)
            eff_part_configs.append(p_eff)
            rk = os.path.normcase(os.path.abspath(p.override_rules_path))
            if rk not in seen_rule_paths:
                seen_rule_paths.add(rk)
                merged_region_rules.extend(rs_loaded.region_strategy_rules)
                merged_roi_rules.extend(rs_loaded.roi_rules)
                merged_tpl_rules.extend(rs_loaded.template_rules)
        else:
            rulesets_by_pid[p.part_id] = None
            eff_part_configs.append(p)

    write_global_and_position_files(
        project_dir=project_dir,
        global_cfg=global_cfg,
        part_configs=eff_part_configs,
        placements=placements,
        effective_thickness_um=eff_thick,
    )
    # 始终保留未升格的原始配置快照，确保删除 region_strategy 规则后可无损还原 pure_scan_mode
    save_project_source_snapshot(project_dir, global_cfg, part_configs)
    proj_rules_path = os.path.join(project_dir, "override_rules.json")
    if merged_region_rules or merged_roi_rules or merged_tpl_rules:
        save_override_ruleset(
            OverrideRuleSet(
                roi_rules=merged_roi_rules,
                template_rules=merged_tpl_rules,
                region_strategy_rules=merged_region_rules,
            ),
            proj_rules_path,
        )
    elif os.path.exists(proj_rules_path):
        os.remove(proj_rules_path)
    # 清理同名输出目录下可能残留的旧层轨迹、旧导出 CSV 与旧离线可视化文件（保留刚生成的排布总览图）
    if os.path.isdir(laser1_dir):
        for name in os.listdir(laser1_dir):
            if _LAYER_TXT_RE.match(name):
                os.remove(os.path.join(laser1_dir, name))
    if os.path.isdir(edit_dir):
        for name in os.listdir(edit_dir):
            if _VECTOR_CSV_RE.match(name):
                os.remove(os.path.join(edit_dir, name))
    if os.path.isdir(vis_dir):
        keep = os.path.basename(overview_path) if overview_path else ""
        for name in os.listdir(vis_dir):
            if name != keep and name.lower().endswith((".png", ".gif", ".html")):
                os.remove(os.path.join(vis_dir, name))

    # --------------------------------------------------------------------------
    # Pass 2: 滑动/单层流式编译、写盘、按需导出可编辑 CSV 与（可选）渲染工程图
    # --------------------------------------------------------------------------
    exported_vector_csvs: List[str] = []
    layer_summaries: List[Dict[str, Any]] = []
    total_layer_tasks = sum(pl.layer_end - pl.layer_start + 1 for pl in placements)
    done_layer_tasks = 0
    eff_workers = resolve_effective_workers(max_workers, total_layer_tasks, generate_visuals)
    if eff_workers >= 2:
        cb = None if on_progress is None else (
            lambda pid, lyr, done, total, vecs: on_progress({
                "event": "layer", "part_id": pid, "layer_num": lyr,
                "done_layers": done, "total_layers": total, "vectors": vecs,
                "elapsed_s": round(time.perf_counter() - t_start, 3),
            })
        )
        layer_summaries, exported_vector_csvs = build_and_run_parallel_pass2(
            eff_part_configs=eff_part_configs, placements=placements, global_cfg=global_cfg,
            eff_thick=eff_thick, entity_indices=entity_indices, support_indices=support_indices,
            entity_layer_maps=entity_layer_maps, support_layer_maps=support_layer_maps,
            rulesets_by_pid=rulesets_by_pid, laser1_dir=laser1_dir, edit_dir=edit_dir,
            force_export_all_vectors=force_export_all_vectors, max_workers=eff_workers,
            total_layer_tasks=total_layer_tasks, on_layer_done=cb,
        )
    for part, placement in ([] if eff_workers >= 2 else zip(eff_part_configs, placements)):
        pid = part.part_id
        export_layers = (
            set(range(placement.layer_start, placement.layer_end + 1))
            if force_export_all_vectors
            else parse_layer_selection(part.export_editable_vectors, placement.layer_start, placement.layer_end)
        )
        rep_layers = {
            placement.layer_start,
            (placement.layer_start + placement.layer_end) // 2,
            placement.layer_end,
        }
        plot_layers = (export_layers | rep_layers) if generate_visuals else set()

        override_ruleset: Optional[OverrideRuleSet] = rulesets_by_pid.get(pid)

        entity_window = (
            SlidingSliceWindow(
                cli_index=entity_indices[pid],
                layer_spans=entity_layer_maps[pid],
                local_shift_xy_mm=placement.local_shift_xy_mm,
                support_entity_ids=tuple(part.support_entity_ids),
            )
            if part.geometry_source == "cli"
            else None
        )
        support_window = (
            SlidingSliceWindow(
                cli_index=support_indices[pid],
                layer_spans=support_layer_maps[pid],
                local_shift_xy_mm=placement.local_shift_xy_mm,
            )
            if (part.geometry_source == "cli" and pid in support_indices)
            else None
        )

        part_region_rules = override_ruleset.region_strategy_rules if override_ruleset is not None else ()
        for layer_num in range(placement.layer_start, placement.layer_end + 1):
            # 仅在需要输出空跳对比图的关键层才保存优化前轨迹快照，节省大件内存
            need_raw = generate_visuals and layer_num in plot_layers and part.switch_create_jump_view == 1
            if part.geometry_source == "cli":
                assert entity_window is not None
                plan_res = plan_single_cli_layer(
                    entity_window=entity_window,
                    entity_spans=entity_layer_maps[pid],
                    part_cfg=part,
                    layer_num=layer_num,
                    effective_thickness_um=eff_thick,
                    local_shift_xy_mm=placement.local_shift_xy_mm,
                    support_index=support_indices.get(pid),
                    support_spans=support_layer_maps.get(pid),
                    support_window=support_window,
                    time_decimals=global_cfg.time_decimal_places,
                    collect_raw_snapshot=need_raw,
                    region_rules=part_region_rules,
                )
            else:
                plan_res = plan_single_rect_layer(
                    part,
                    layer_num,
                    time_decimals=global_cfg.time_decimal_places,
                    collect_raw_snapshot=need_raw,
                    region_rules=part_region_rules,
                )

            layer_vectors = plan_res.vectors
            if override_ruleset is not None:
                apply_ruleset_to_layer(
                    layer_vectors,
                    part_id=pid,
                    layer_num=layer_num,
                    ruleset=override_ruleset,
                    min_spot_dwell_s=part.min_spot_dwell_s,
                    time_decimals=global_cfg.time_decimal_places,
                )

            ordered_vecs = sorted(
                [v for v in layer_vectors if v.enabled],
                key=lambda item: (item.exec_order, item.vec_id),
            )
            active_txt_vectors = [v.with_applied_direction() for v in ordered_vecs]
            txt_path = os.path.join(laser1_dir, f"laser_1_part_{pid}_layer_{layer_num}.txt")
            write_layer_txt(
                txt_path,
                active_txt_vectors,
                global_cfg=global_cfg,
                min_spot_dwell_s=part.min_spot_dwell_s,
                pure_scan_mode=part.pure_scan_mode,
                atomic=False,
            )
            summary_item = summarize_layer_vectors(pid, layer_num, layer_vectors, active_txt_vectors)
            layer_summaries.append(summary_item)
            done_layer_tasks += 1
            if on_progress is not None:
                on_progress({
                    "event": "layer",
                    "part_id": pid,
                    "layer_num": layer_num,
                    "done_layers": done_layer_tasks,
                    "total_layers": total_layer_tasks,
                    "vectors": summary_item["active_vectors"],
                    "elapsed_s": round(time.perf_counter() - t_start, 3),
                })

            if layer_num in export_layers:
                vec_csv = os.path.join(edit_dir, f"part_{pid}_layer_{layer_num}_vectors.csv")
                export_layer_vectors_csv(
                    vec_csv,
                    layer_vectors,
                    time_decimals=global_cfg.time_decimal_places,
                    atomic=False,
                )
                exported_vector_csvs.append(vec_csv)

            if generate_visuals and layer_num in plot_layers:
                _render_layer_visuals(
                    part=part,
                    layer_num=layer_num,
                    layer_start=placement.layer_start,
                    export_layers=export_layers,
                    layer_vectors=layer_vectors,
                    active_txt_vectors=active_txt_vectors,
                    plan_res=plan_res,
                    vis_dir=vis_dir,
                    dpi=global_cfg.visualize_max_dpi,
                    generated_plots=generated_plots,
                )

    if generate_visuals and any(p.switch_create_3d_html == 1 for p in part_configs):
        from ..reporting.visualizer_ext import render_3d_interactive_html

        html_path = os.path.join(vis_dir, "Interactive_3D_Preview.html")
        generated_plots.append(render_3d_interactive_html(project_dir, out_path=html_path))

    manifest_path = write_project_manifest(
        project_dir=project_dir,
        global_cfg=global_cfg,
        part_configs=eff_part_configs,
        placements=placements,
        effective_thickness_um=eff_thick,
        conflict_report=conflict_report,
        layer_summaries=layer_summaries,
        exported_vector_csvs=exported_vector_csvs,
    )
    audit_report = audit_project_directory(
        project_dir=project_dir,
        base_plate_x_mm=global_cfg.base_plate_x_mm,
        base_plate_y_mm=global_cfg.base_plate_y_mm,
        min_spot_dwell_by_part={p.part_id: p.min_spot_dwell_s for p in eff_part_configs},
    )
    if on_progress is not None:
        on_progress({
            "event": "audit",
            "passed": audit_report.passed,
            "checked_files": audit_report.checked_files,
            "total_vectors": audit_report.total_vectors,
            "errors": audit_report.errors,
            "elapsed_s": round(time.perf_counter() - t_start, 3),
        })

    return {
        "aborted": False,
        "project_dir": project_dir,
        "laser1_dir": laser1_dir,
        "manifest_path": manifest_path,
        "global_cfg": global_cfg,
        "audit_report": audit_report,
        "conflict_report": conflict_report,
        "placements": placements,
        "exported_vector_csvs": exported_vector_csvs,
        "generated_plots": generated_plots,
    }


def _render_layer_visuals(
    part: Any,
    layer_num: int,
    layer_start: int,
    export_layers: Sequence[int] | set,
    layer_vectors: Sequence[ScanVector],
    active_txt_vectors: Sequence[ScanVector],
    plan_res: Any,
    vis_dir: str,
    dpi: int,
    generated_plots: List[str],
) -> None:
    """按零件可视化开关惰性导入渲染器并输出单层检查图与扫描动画。"""
    from ..reporting.visualizer import (
        render_jump_comparison,
        render_layer_heatmap,
        render_scan_animation,
        render_vector_id_map,
        render_zone_partition,
    )

    pid = part.part_id
    if part.switch_create_local_view == 1:
        generated_plots.append(
            render_layer_heatmap(
                layer_vectors, pid, layer_num,
                os.path.join(vis_dir, f"Power_Speed_Heatmap_Part_{pid}_Layer_{layer_num}.png"), dpi=dpi,
            )
        )
    if part.switch_create_zone_view == 1 and plan_res.zones is not None:
        generated_plots.append(
            render_zone_partition(
                plan_res.zones, plan_res.thinwall_vectors, pid, layer_num,
                os.path.join(vis_dir, f"Zone_Partition_Part_{pid}_Layer_{layer_num}.png"), dpi=dpi,
            )
        )
    if part.switch_create_jump_view == 1:
        generated_plots.append(
            render_jump_comparison(
                plan_res.raw_unoptimized_vectors, layer_vectors, pid, layer_num,
                os.path.join(vis_dir, f"Jump_Comparison_Part_{pid}_Layer_{layer_num}.png"), dpi=dpi,
            )
        )
    if part.switch_create_vector_id_view == 1 and (layer_num in export_layers or layer_num == layer_start):
        generated_plots.append(
            render_vector_id_map(
                layer_vectors, pid, layer_num,
                os.path.join(vis_dir, f"Vector_ID_Map_Part_{pid}_Layer_{layer_num}.png"), dpi=dpi,
            )
        )
    if part.switch_create_animation == 1 and (layer_num in export_layers or layer_num == layer_start):
        generated_plots.append(
            render_scan_animation(
                active_txt_vectors, pid, layer_num,
                os.path.join(vis_dir, f"Scan_Animation_Part_{pid}_Layer_{layer_num}.gif"), dpi=min(dpi, 150),
            )
        )


def _load_global_cfg_from_project(project_dir: str) -> Tuple[GlobalConfig, Dict[str, Any]]:
    """从工程根目录 `manifest.json` 恢复 GlobalConfig 与各零件审计参数。"""
    manifest_path = os.path.join(project_dir, "manifest.json")
    sidecar: Dict[str, Any] = {}
    if os.path.exists(manifest_path):
        with open(manifest_path, "r", encoding="utf-8") as f:
            sidecar = json.load(f)
    global_cfg = GlobalConfig(
        base_plate_x_mm=float(sidecar.get("base_plate_x_mm", 100.0)),
        base_plate_y_mm=float(sidecar.get("base_plate_y_mm", 100.0)),
        time_decimal_places=int(sidecar.get("time_decimal_places", 6)),
        empty_layer_policy=sidecar.get("empty_layer_policy", "placeholder"),
        visualize_max_dpi=int(sidecar.get("visualize_max_dpi", 300)),
    )
    return global_cfg, sidecar


def export_vectors_from_project(
    project_dir: str, part_id: Optional[int] = None, layer_spec: str = "all", generate_visuals: bool = True,
) -> List[str]:
    """将既有工程目录中的 8 列机器 `.txt` 逆向导出为可编辑 `_vectors.csv`（可选导出编号图）。"""
    laser1_dir = os.path.join(project_dir, "laser1")
    edit_dir, vis_dir = os.path.join(project_dir, "EditableVectors"), os.path.join(project_dir, "VisualOutput")
    global_cfg, _ = _load_global_cfg_from_project(project_dir)
    selected_layers = None if layer_spec == "all" else parse_layer_selection(layer_spec, 1, 999999)
    render_vec_map = None
    if generate_visuals:
        from ..reporting.visualizer import render_vector_id_map as render_vec_map
    exported: List[str] = []
    layer_files = (
        sorted(os.path.join(laser1_dir, name) for name in os.listdir(laser1_dir) if _LAYER_TXT_RE.match(name))
        if os.path.isdir(laser1_dir)
        else []
    )
    for fpath in layer_files:
        m = _LAYER_TXT_RE.match(os.path.basename(fpath))
        if not m:
            continue
        pid, lyr = int(m.group(1)), int(m.group(2))
        if (part_id is not None and pid != part_id) or (selected_layers is not None and lyr not in selected_layers):
            continue
        vecs = import_machine_txt_to_vectors(fpath)
        out_csv = os.path.join(edit_dir, f"part_{pid}_layer_{lyr}_vectors.csv")
        export_layer_vectors_csv(out_csv, vecs, time_decimals=global_cfg.time_decimal_places)
        if render_vec_map is not None:
            render_vec_map(vecs, part_id=pid, layer_num=lyr, out_path=os.path.join(vis_dir, f"Vector_ID_Map_Part_{pid}_Layer_{lyr}.png"), dpi=global_cfg.visualize_max_dpi)
        exported.append(out_csv)
    return exported


def recompile_edited_vectors(
    project_dir: str, csv_paths: Optional[Sequence[str]] = None, refresh_visuals: bool = True,
) -> Dict[str, Any]:
    """Stage 2：读取人工/脚本编辑后的 `_vectors.csv` 回编为机器 `.txt` 并强制过审计。"""
    laser1_dir = os.path.join(project_dir, "laser1")
    edit_dir, vis_dir = os.path.join(project_dir, "EditableVectors"), os.path.join(project_dir, "VisualOutput")
    global_cfg, sidecar = _load_global_cfg_from_project(project_dir)
    parts_meta = sidecar.get("parts", {})
    targets = (
        sorted(os.path.join(edit_dir, name) for name in os.listdir(edit_dir) if _VECTOR_CSV_RE.match(name))
        if (csv_paths is None and os.path.isdir(edit_dir))
        else ([] if csv_paths is None else list(csv_paths))
    )
    if not targets:
        raise FileNotFoundError(f"在 '{edit_dir}' 中未找到任何可回编的 *_vectors.csv 文件。")
    render_hm = render_vm = None
    if refresh_visuals:
        from ..reporting.visualizer import render_layer_heatmap as render_hm, render_vector_id_map as render_vm
    recompiled_files: List[str] = []
    layer_updates: List[Dict[str, Any]] = []
    min_dwell_map: Dict[int, float] = {
        int(k): float(v.get("min_spot_dwell_s", 0.000050))
        for k, v in parts_meta.items()
        if isinstance(v, dict)
    }
    bp_hx = (global_cfg.base_plate_x_mm / 2.0) if global_cfg.base_plate_x_mm > 0 else None
    bp_hy = (global_cfg.base_plate_y_mm / 2.0) if global_cfg.base_plate_y_mm > 0 else None
    # 阶段 1：先在临时目录写出全部目标层并执行单层预审计，任一失败绝不触碰原工程目录
    staged: List[Tuple[int, int, str, List[ScanVector], List[ScanVector], float, str]] = []
    with tempfile.TemporaryDirectory(prefix="sfx_recomp_") as tmp_dir:
        for csv_file in targets:
            m = _VECTOR_CSV_RE.match(os.path.basename(csv_file))
            if not m:
                raise ValueError(f"文件名 '{csv_file}' 不符合 'part_{{i}}_layer_{{j}}_vectors.csv' 规范。")
            pid, lyr = int(m.group(1)), int(m.group(2))
            p_meta = parts_meta.get(str(pid), {}) if isinstance(parts_meta.get(str(pid)), dict) else {}
            if parts_meta and str(pid) not in parts_meta:
                raise ValueError(f"零件编号 Part {pid} 不在工程元数据中。")
            if p_meta:
                ls_m, le_m = int(p_meta.get("layer_start", 1)), int(p_meta.get("layer_end", lyr))
                if not (ls_m <= lyr <= le_m):
                    raise ValueError(f"Part {pid} 层号 {lyr} 超出工程层区间 [{ls_m}, {le_m}]。")
            min_dwell = float(p_meta.get("min_spot_dwell_s", 0.000050))
            pure_mode = str(p_meta.get("pure_scan_mode", "adaptive"))
            raw_vectors = load_edited_vectors_csv(csv_file, keep_disabled=True)
            edited_vecs = [v.with_applied_direction() for v in raw_vectors if v.enabled]
            tmp_txt = os.path.join(tmp_dir, f"laser_1_part_{pid}_layer_{lyr}.txt")
            write_layer_txt(tmp_txt, edited_vecs, global_cfg=global_cfg, min_spot_dwell_s=min_dwell, pure_scan_mode=pure_mode)
            pre_rep = audit_single_layer_file(
                tmp_txt, min_spot_dwell_s=min_dwell,
                cx_mm=float(p_meta.get("cx_mm", 0.0)), cy_mm=float(p_meta.get("cy_mm", 0.0)),
                bp_hx_mm=bp_hx, bp_hy_mm=bp_hy, pure_scan_mode=pure_mode,
            )
            if not pre_rep.passed:
                return {"project_dir": project_dir, "recompiled_files": [], "audit_report": pre_rep}
            staged.append((pid, lyr, os.path.join(laser1_dir, f"laser_1_part_{pid}_layer_{lyr}.txt"), raw_vectors, edited_vecs, min_dwell, pure_mode))
    # 阶段 2：在 FileRollbackGuard 事务保护下批量写回并执行全目录协议审计；通过后才刷新可视化图
    abs_proj = os.path.abspath(project_dir)
    guard_meta = [os.path.join(abs_proj, "manifest.json"), os.path.join(abs_proj, "audit_report.json")]
    with FileRollbackGuard("recompile_csv") as guard:
        for _, _, out_txt, _, _, _, _ in staged:
            guard.backup(out_txt)
        for mp in guard_meta:
            if os.path.exists(mp):
                guard.backup(mp)
        for pid, lyr, out_txt, raw_vectors, edited_vecs, min_dwell, pure_mode in staged:
            write_layer_txt(out_txt, edited_vecs, global_cfg=global_cfg, min_spot_dwell_s=min_dwell, pure_scan_mode=pure_mode)
            recompiled_files.append(out_txt)
            layer_updates.append(summarize_layer_vectors(pid, lyr, raw_vectors, edited_vecs))
        refresh_manifest_layer_summaries(project_dir, layer_updates)
        audit_report = audit_project_directory(project_dir, global_cfg.base_plate_x_mm, global_cfg.base_plate_y_mm, min_spot_dwell_by_part=min_dwell_map or None)
        if not audit_report.passed:
            return {"project_dir": project_dir, "recompiled_files": [], "audit_report": audit_report}
        guard.commit()
    if render_hm is not None and render_vm is not None:
        for pid, lyr, _, _, edited_vecs, _, _ in staged:
            render_hm(edited_vecs, pid, lyr, os.path.join(vis_dir, f"Power_Speed_Heatmap_Part_{pid}_Layer_{lyr}.png"), dpi=global_cfg.visualize_max_dpi)
            render_vm(edited_vecs, pid, lyr, os.path.join(vis_dir, f"Vector_ID_Map_Part_{pid}_Layer_{lyr}.png"), dpi=global_cfg.visualize_max_dpi)
    return {"project_dir": project_dir, "recompiled_files": recompiled_files, "audit_report": audit_report}


def export_starter_template(out_path: str) -> str:
    """导出标准 SolidifyX v2.0 参数配置模板 CSV。"""
    return write_template_csv(out_path)
