"""工程源配置快照（`source_config.csv`）与增量层区域重规划执行模块。

功能职责：
    1. `save_project_source_snapshot`: 在编译期将 `(GlobalConfig, PartConfig[])` 落盘为
       工程根目录 `source_config.csv`（剥离 `override_rules_path` 以避免与工程级
       `override_rules.json` 双重叠加），为后续交互式局部转点熔/转线扫/改角度提供源真值；
    2. `check_project_replan_capability`: 探测既有工程是否具备完整的增量重规划条件；
    3. `replan_project_layers`: 仅重编受影响的 `(part_id, layer_num)` 闭区间层，复用
       `layout.prepare_project_layout` 单一真源，先在临时目录暂存并逐层预审计通过后，
       再原子写回磁盘并同步更新 `manifest.json`、`source_config.csv` 与 `audit_report.json`。

安全约束：
    - 严禁导入 `tkinter` 或 `matplotlib`；
    - 任意预审计失败绝不覆盖磁盘上任何既有轨迹文件。
"""

from __future__ import annotations

import copy
import json
import os
import tempfile
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from .compiler import (
    _write_audit_reports,
    audit_project_directory,
    audit_single_layer_file,
    write_layer_txt,
)
from ..config.csv_parser import parse_csv_config
from ..config.csv_serializer import serialize_project_csv
from ..geometry.geometry_ops import SlidingSliceWindow
from ..utils.io_utils import atomic_write_json
from ..utils.tx_utils import FileRollbackGuard
from ..geometry.layout import prepare_project_layout
from ..models import AuditReport, GlobalConfig, PartConfig, ScanVector
from .override_rules import apply_ruleset_to_layer
from ..planner.adaptive_layer import plan_single_cli_layer, plan_single_rect_layer
from ..planner.region_replan import check_pure_scan_promotion
from .region_rules import OverrideRuleSet, layer_matches_parity
from .vector_io import (
    export_layer_vectors_csv,
    refresh_manifest_layer_summaries,
    summarize_layer_vectors,
)

SOURCE_CONFIG_FILENAME = "source_config.csv"


def save_project_source_snapshot(
    project_dir: str,
    global_cfg: GlobalConfig,
    part_configs: Sequence[PartConfig],
) -> str:
    """将当前编译所用的全局与零件配置保存为工程根目录 `source_config.csv` 快照。"""
    snap_parts: List[PartConfig] = []
    for p in part_configs:
        cp = copy.deepcopy(p)
        cp.override_rules_path = ""
        snap_parts.append(cp)
    out_csv = os.path.join(os.path.abspath(project_dir), SOURCE_CONFIG_FILENAME)
    return serialize_project_csv(global_cfg, snap_parts, out_csv)


def check_project_replan_capability(project_dir: str) -> Tuple[bool, str]:
    """检查工程目录是否满足区域策略增量重规划所需的源快照与切片依赖。"""
    abs_proj = os.path.abspath(project_dir)
    snap_csv = os.path.join(abs_proj, SOURCE_CONFIG_FILENAME)
    if not os.path.isfile(snap_csv):
        return (
            False,
            "当前工程缺少源配置快照 source_config.csv（请使用新版 SolidifyX 重新编译工程后启用区域重规划）。",
        )
    try:
        _, parts = parse_csv_config(snap_csv)
    except Exception as exc:
        return False, f"源配置快照 source_config.csv 解析失败: {exc}"

    for p in parts:
        if p.geometry_source == "cli":
            if not p.cli_file_path or not os.path.isfile(p.cli_file_path):
                return (
                    False,
                    f"Part {p.part_id} 的源切片文件不存在或已移动: {p.cli_file_path}",
                )
            if p.support_cli_file_path and not os.path.isfile(p.support_cli_file_path):
                return (
                    False,
                    f"Part {p.part_id} 的支撑切片文件不存在或已移动: {p.support_cli_file_path}",
                )
    return True, ""


def _persist_promoted_parts_meta(
    abs_proj: str,
    part_configs: Sequence[PartConfig],
    promoted_ids: Sequence[int],
    guard: Optional[FileRollbackGuard] = None,
) -> None:
    """将当前生效的 `pure_scan_mode` 同步写入 manifest 与 sidecar（保持 `source_config.csv` 不可变）。"""
    part_map = {p.part_id: p for p in part_configs}
    id_set = set(promoted_ids)

    for meta_path in (
        os.path.join(abs_proj, "manifest.json"),
        os.path.join(abs_proj, "laser1", "VisualOutput", "laser_1_visualization_params.json"),
    ):
        if not os.path.isfile(meta_path):
            continue
        with open(meta_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not isinstance(data.get("parts"), dict):
            continue
        changed = False
        for pid, p_cfg in part_map.items():
            p_entry = data["parts"].get(str(pid))
            if isinstance(p_entry, dict):
                want_mode = p_cfg.pure_scan_mode
                want_dwell = p_cfg.min_spot_dwell_s
                if p_entry.get("pure_scan_mode") != want_mode or p_entry.get("min_spot_dwell_s") != want_dwell:
                    p_entry["pure_scan_mode"] = want_mode
                    p_entry["min_spot_dwell_s"] = want_dwell
                    changed = True
        if data.get("promoted_parts") != sorted(id_set):
            data["promoted_parts"] = sorted(id_set)
            changed = True
        if changed:
            if guard is not None:
                guard.backup(meta_path)
            atomic_write_json(meta_path, data)


def compute_rule_target_layers(
    part_id: int,
    layer_start: int,
    layer_end: int,
    layer_parity: str,
    valid_lo: int,
    valid_hi: int,
) -> List[int]:
    """计算单条规则在合法层区间内实际覆盖的整数层号列表。"""
    lo = max(int(layer_start), int(valid_lo))
    hi = min(int(layer_end), int(valid_hi))
    if lo > hi:
        return []
    return [lyr for lyr in range(lo, hi + 1) if layer_matches_parity(lyr, layer_parity)]


def replan_project_layers(
    project_dir: str,
    ruleset: OverrideRuleSet,
    target_layers_by_part: Optional[Dict[int, Sequence[int]]] = None,
    refresh_csvs: bool = True,
    tx_guard: Optional[FileRollbackGuard] = None,
) -> Dict[str, Any]:
    """对工程内指定层（缺省为区域策略规则覆盖层）执行增量重规划、暂存预审计与原子写回。"""
    abs_proj = os.path.abspath(project_dir)
    ok, reason = check_project_replan_capability(abs_proj)
    if not ok:
        raise ValueError(reason)

    snap_csv = os.path.join(abs_proj, SOURCE_CONFIG_FILENAME)
    global_cfg, orig_parts = parse_csv_config(snap_csv)
    prepared = prepare_project_layout(global_cfg, orig_parts)
    placements_by_id = {pl.part_id: pl for pl in prepared.placements}
    eff_thick = prepared.effective_thickness_um

    laser1_dir = os.path.join(abs_proj, "laser1")
    edit_dir = os.path.join(laser1_dir, "EditableVectors")
    bp_hx = (global_cfg.base_plate_x_mm / 2.0) if global_cfg.base_plate_x_mm > 0 else None
    bp_hy = (global_cfg.base_plate_y_mm / 2.0) if global_cfg.base_plate_y_mm > 0 else None

    # 1) 计算纯扫模式（full_spot/full_line）是否因跨模式区域策略而需晋升为 adaptive
    eff_parts: List[PartConfig] = []
    promoted_parts: List[int] = []
    warnings: List[str] = []
    for p in orig_parts:
        pl = placements_by_id.get(p.part_id)
        lrange = (pl.layer_start, pl.layer_end) if pl is not None else None
        ep, promoted, msg = check_pure_scan_promotion(
            p, ruleset.region_strategy_rules,
            time_decimals=global_cfg.time_decimal_places, layer_range=lrange,
        )
        eff_parts.append(ep)
        if promoted:
            promoted_parts.append(p.part_id)
            if msg:
                warnings.append(msg)

    # 2) 解析受影响的目标层集合：优先采用调用方指定层，否则仅重编区域规则命中的层
    targets: Dict[int, List[int]] = {}
    if target_layers_by_part is not None:
        for pid, lyrs in target_layers_by_part.items():
            pl = placements_by_id.get(int(pid))
            if pl is None:
                continue
            clipped = sorted({int(x) for x in lyrs if pl.layer_start <= int(x) <= pl.layer_end})
            if clipped:
                targets[int(pid)] = clipped
    else:
        for rule in ruleset.region_strategy_rules:
            pl = placements_by_id.get(rule.part_id)
            if pl is None:
                continue
            hit_lyrs = compute_rule_target_layers(
                rule.part_id,
                rule.layer_start,
                rule.layer_end,
                rule.layer_parity,
                pl.layer_start,
                pl.layer_end,
            )
            if hit_lyrs:
                targets.setdefault(rule.part_id, [])
                targets[rule.part_id].extend(hit_lyrs)
        for pid in list(targets.keys()):
            targets[pid] = sorted(set(targets[pid]))

    if not targets:
        owns_meta_guard = tx_guard is None
        meta_guard = FileRollbackGuard("replan_meta") if owns_meta_guard else tx_guard
        try:
            _persist_promoted_parts_meta(abs_proj, eff_parts, promoted_parts, guard=meta_guard)
            rep = audit_project_directory(
                abs_proj, global_cfg.base_plate_x_mm, global_cfg.base_plate_y_mm,
                min_spot_dwell_by_part={p.part_id: p.min_spot_dwell_s for p in eff_parts},
                write_report=False,
            )
            if owns_meta_guard:
                if rep.passed:
                    meta_guard.commit()
                else:
                    meta_guard.rollback()
        except Exception:
            if owns_meta_guard:
                meta_guard.rollback()
            raise
        return {
            "project_dir": abs_proj, "replanned_layers": {}, "replanned_keys": set(),
            "updated_files": [], "total_hits": 0, "warnings": warnings,
            "promoted_parts": promoted_parts if rep.passed else [], "audit_report": rep,
        }

    # 3) 在临时目录暂存重编结果并逐层预审计；任一失败均不触碰原工程磁盘文件
    staged: List[Tuple[str, Optional[str], List[ScanVector], List[ScanVector], float, str, int, int]] = []
    stage_errors: List[str] = []
    replanned_keys: Set[Tuple[int, int]] = set()
    total_hits = 0
    has_post_rules = bool(ruleset.roi_rules or ruleset.template_rules)

    with tempfile.TemporaryDirectory(prefix="sfx_replan_") as tmp_dir:
        for part in eff_parts:
            pid = part.part_id
            lyrs = targets.get(pid, [])
            if not lyrs:
                continue
            pl = placements_by_id[pid]
            entity_window = (
                SlidingSliceWindow(
                    cli_index=prepared.entity_indices[pid],
                    layer_spans=prepared.entity_layer_maps[pid],
                    local_shift_xy_mm=pl.local_shift_xy_mm,
                    support_entity_ids=tuple(part.support_entity_ids),
                )
                if part.geometry_source == "cli"
                else None
            )
            support_window = (
                SlidingSliceWindow(
                    cli_index=prepared.support_indices[pid],
                    layer_spans=prepared.support_layer_maps[pid],
                    local_shift_xy_mm=pl.local_shift_xy_mm,
                )
                if (part.geometry_source == "cli" and pid in prepared.support_indices)
                else None
            )

            for lyr in lyrs:
                if part.geometry_source == "cli":
                    assert entity_window is not None
                    plan_res = plan_single_cli_layer(
                        entity_window=entity_window,
                        entity_spans=prepared.entity_layer_maps[pid],
                        part_cfg=part,
                        layer_num=lyr,
                        effective_thickness_um=eff_thick,
                        local_shift_xy_mm=pl.local_shift_xy_mm,
                        support_index=prepared.support_indices.get(pid),
                        support_spans=prepared.support_layer_maps.get(pid),
                        support_window=support_window,
                        time_decimals=global_cfg.time_decimal_places,
                        collect_raw_snapshot=False,
                        region_rules=ruleset.region_strategy_rules,
                    )
                else:
                    plan_res = plan_single_rect_layer(
                        part,
                        lyr,
                        time_decimals=global_cfg.time_decimal_places,
                        collect_raw_snapshot=False,
                        region_rules=ruleset.region_strategy_rules,
                    )

                layer_vecs = plan_res.vectors
                if has_post_rules:
                    apply_ruleset_to_layer(
                        layer_vecs,
                        part_id=pid,
                        layer_num=lyr,
                        ruleset=ruleset,
                        min_spot_dwell_s=part.min_spot_dwell_s,
                        time_decimals=global_cfg.time_decimal_places,
                    )
                ordered = sorted(
                    [v for v in layer_vecs if v.enabled],
                    key=lambda item: (item.exec_order, item.vec_id),
                )
                active_vecs = [v.with_applied_direction() for v in ordered]
                fname = f"laser_1_part_{pid}_layer_{lyr}.txt"
                txt_path = os.path.join(laser1_dir, fname)
                csv_path = os.path.join(edit_dir, f"part_{pid}_layer_{lyr}_vectors.csv")
                tmp_txt = os.path.join(tmp_dir, fname)
                write_layer_txt(
                    tmp_txt,
                    active_vecs,
                    global_cfg=global_cfg,
                    min_spot_dwell_s=part.min_spot_dwell_s,
                    pure_scan_mode=part.pure_scan_mode,
                )
                pre_rep = audit_single_layer_file(
                    tmp_txt,
                    min_spot_dwell_s=part.min_spot_dwell_s,
                    cx_mm=float(pl.global_cx_mm),
                    cy_mm=float(pl.global_cy_mm),
                    bp_hx_mm=bp_hx,
                    bp_hy_mm=bp_hy,
                    pure_scan_mode=part.pure_scan_mode,
                )
                if not pre_rep.passed:
                    stage_errors.extend(pre_rep.errors)
                write_csv = refresh_csvs or os.path.isfile(csv_path)
                staged.append(
                    (
                        txt_path,
                        csv_path if write_csv else None,
                        layer_vecs,
                        active_vecs,
                        part.min_spot_dwell_s,
                        part.pure_scan_mode,
                        pid,
                        lyr,
                    )
                )
                replanned_keys.add((pid, lyr))
                total_hits += len(active_vecs)

    if stage_errors:
        failed_rep = AuditReport(passed=False, errors=stage_errors, warnings=warnings)
        return {
            "project_dir": abs_proj,
            "replanned_layers": {},
            "replanned_keys": set(),
            "updated_files": [],
            "total_hits": 0,
            "warnings": warnings,
            "promoted_parts": [],
            "audit_report": failed_rep,
        }

    # 4) 全部预审计通过后进入回滚事务，原子写回层文件、CSV、manifest 与审计报告
    owns_guard = tx_guard is None
    guard = FileRollbackGuard("replan") if owns_guard else tx_guard
    try:
        _persist_promoted_parts_meta(abs_proj, eff_parts, promoted_parts, guard=guard)
        updated_files: List[str] = []
        exported_csvs: List[str] = []
        layer_updates: List[Dict[str, Any]] = []
        for txt_path, csv_path_opt, layer_vecs, active_vecs, min_dwell, pure_mode, pid, lyr in staged:
            guard.backup(txt_path)
            write_layer_txt(
                txt_path, active_vecs, global_cfg=global_cfg,
                min_spot_dwell_s=min_dwell, pure_scan_mode=pure_mode,
            )
            if csv_path_opt:
                guard.backup(csv_path_opt)
                export_layer_vectors_csv(
                    csv_path_opt, layer_vecs, time_decimals=global_cfg.time_decimal_places
                )
                exported_csvs.append(csv_path_opt)
            updated_files.append(txt_path)
            layer_updates.append(summarize_layer_vectors(pid, lyr, layer_vecs, active_vecs))

        guard.backup(os.path.join(abs_proj, "manifest.json"))
        refresh_manifest_layer_summaries(abs_proj, layer_updates, exported_vector_csvs=exported_csvs or None)
        audit_report = audit_project_directory(
            abs_proj, global_cfg.base_plate_x_mm, global_cfg.base_plate_y_mm,
            min_spot_dwell_by_part={p.part_id: p.min_spot_dwell_s for p in eff_parts},
            write_report=False,
        )
        if warnings:
            audit_report.warnings.extend(warnings)
        vis_dir = os.path.join(laser1_dir, "VisualOutput")
        for rp in (os.path.join(abs_proj, "audit_report.json"), os.path.join(vis_dir, "audit_report.json")):
            guard.backup(rp)
        audit_report.report_path = _write_audit_reports(
            abs_proj, vis_dir, audit_report.passed, audit_report.checked_files, audit_report.total_vectors,
            audit_report.line_vectors, audit_report.spot_vectors, audit_report.errors, audit_report.warnings,
        )
        if owns_guard:
            if audit_report.passed:
                guard.commit()
            else:
                guard.rollback()
                return {
                    "project_dir": abs_proj, "replanned_layers": {}, "replanned_keys": set(),
                    "updated_files": [], "total_hits": 0, "warnings": warnings,
                    "promoted_parts": [], "audit_report": audit_report,
                }
    except Exception:
        if owns_guard:
            guard.rollback()
        raise
    return {
        "project_dir": abs_proj,
        "replanned_layers": targets,
        "replanned_keys": replanned_keys,
        "updated_files": updated_files,
        "total_hits": total_hits,
        "warnings": warnings,
        "promoted_parts": promoted_parts,
        "audit_report": audit_report,
    }
