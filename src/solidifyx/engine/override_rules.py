"""跨层批量模板与空间 ROI 规则引擎（GUI / CLI 共用无 UI 依赖核心模块）。

功能职责：
    1. 为科研人员提供“先单层交互/框选精调 -> 一键广播至其它层段或任意矩形/多点折线 ROI 区域”
       的非破坏性规则层；
    2. 统一承载三类持久化规则（`.json`）：
       - `RoiOverrideRule`（空间 ROI 参数/方向覆盖规则，支持矩形与多点折线多边形）；
       - `LayerTemplateRule`（跨层模板广播规则）；
       - `RegionStrategyRule`（编译期与增量重编区域策略重规划规则：转点熔/转线扫/调角度）；
    3. 暴露 `apply_batch_edit_to_vectors`、`apply_ruleset_to_layer` 与 `apply_ruleset_to_project`，
       供 Web API、CLI 与 `pipeline.py` 统一调用。

坐标系与安全约定：
    - 全部 ROI 坐标均采用零件局部平面坐标系（单位：mm），与 `EditableVectors` 及机器文件一致；
    - 本模块严禁引入 `tkinter` 或 `matplotlib`。
"""

from __future__ import annotations

import json
import math
import os
import re
import tempfile
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from .compiler import (
    _write_audit_reports,
    audit_project_directory,
    audit_single_layer_file,
    write_layer_txt,
)
from ..utils.io_utils import atomic_write_json, ceil_to_decimals
from ..utils.tx_utils import FileRollbackGuard
from ..models import (
    AuditReport,
    DEFAULT_TIME_DECIMALS,
    GlobalConfig,
    SUSPICIOUS_DWELL_MAX_S,
    ScanVector,
)
from .region_rules import (
    ALLOWED_REGION_ZONES,
    AngleMode,
    DEFAULT_REGION_ZONES,
    DirectionMode,
    EditMode,
    LayerParity,
    LayerTemplateRule,
    OverrideRuleSet,
    RegionStrategyRule,
    RegionStrategyTarget,
    RoiMatchMode,
    RoiOverrideRule,
    STRATEGY_TARGET_TO_INT,
    TemplateMatchBy,
    VectorKindFilter,
    apply_direction_and_order,
    build_roi_multipolygon,
    layer_matches_parity,
    normalize_polygon_points,
    prepare_roi_geometry,
    resolve_effective_direction_mode,
    vector_matches_roi,
)
from .vector_io import (
    export_layer_vectors_csv,
    import_machine_txt_to_vectors,
    load_edited_vectors_csv,
    load_project_meta_dict,
    refresh_manifest_layer_summaries,
    summarize_layer_vectors,
)

_TXT_LAYER_RE = re.compile(r"^laser_1_part_(\d+)_layer_(\d+)\.txt$")


def save_override_ruleset(ruleset: OverrideRuleSet, json_path: str) -> str:
    """将覆盖规则集原子写入 UTF-8 JSON 文件并返回规范化绝对路径。"""
    return atomic_write_json(os.path.abspath(json_path), ruleset.to_dict())


def load_override_ruleset(json_path: str) -> OverrideRuleSet:
    """从 JSON 文件加载并校验覆盖规则集。"""
    if not os.path.exists(json_path):
        raise FileNotFoundError(f"覆盖规则文件不存在: {json_path}")
    with open(json_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError(f"非法规则文件格式（根节点必须为 JSON 对象）: {json_path}")
    return OverrideRuleSet.from_dict(data)


def _clamp_vector_params(
    vec: ScanVector,
    min_spot_dwell_s: float,
    time_decimals: int = DEFAULT_TIME_DECIMALS,
) -> None:
    """确保交互或规则改写后的向量仍满足湖大协议物理下限。"""
    if not math.isfinite(vec.power_w) or vec.power_w < 0.0:
        vec.power_w = 0.0
    if vec.is_spot:
        td = max(0, int(time_decimals))
        floor_dwell = ceil_to_decimals(max(min_spot_dwell_s, 10.0 ** (-td), 1e-6), td)
        if not math.isfinite(vec.speed_or_dwell) or vec.speed_or_dwell < floor_dwell:
            vec.speed_or_dwell = floor_dwell
    else:
        if not math.isfinite(vec.speed_or_dwell) or vec.speed_or_dwell <= 0.0:
            vec.speed_or_dwell = 1.0
        elif vec.speed_or_dwell < 0.001:
            vec.speed_or_dwell = 0.001
    if not math.isfinite(vec.before_wait_s) or vec.before_wait_s < 0.0:
        vec.before_wait_s = 0.0
    if not math.isfinite(vec.after_wait_s) or vec.after_wait_s < 0.0:
        vec.after_wait_s = 0.0


def apply_batch_edit_to_vectors(
    vectors: Sequence[ScanVector],
    selected_indices: Sequence[int],
    *,
    power_mode: EditMode = "keep",
    power_val: float = 0.0,
    power_end_val: float = 0.0,
    speed_mode: EditMode = "keep",
    speed_val: float = 0.0,
    speed_end_val: float = 0.0,
    before_wait_s: Optional[float] = None,
    after_wait_s: Optional[float] = None,
    reverse_dir: bool = False,
    direction_mode: DirectionMode = "keep",
    direction_angle_deg: float = 0.0,
    reverse_order: bool = False,
    enabled: Optional[bool] = None,
    min_spot_dwell_s: float = 0.000050,
    time_decimals: int = DEFAULT_TIME_DECIMALS,
) -> int:
    """对选中下标集合内的扫描向量执行批量参量、方向与执行序改写。"""
    valid_idx = [idx for idx in dict.fromkeys(selected_indices) if 0 <= idx < len(vectors)]
    n_sel = len(valid_idx)
    if n_sel == 0:
        return 0

    for nm, val in (("power_val", power_val), ("power_end_val", power_end_val), ("speed_val", speed_val), ("speed_end_val", speed_end_val), ("direction_angle_deg", direction_angle_deg)):
        if not math.isfinite(float(val)):
            raise ValueError(f"批量编辑参数 {nm}={val!r} 必须为有限数值。")
    for nm, opt_val in (("before_wait_s", before_wait_s), ("after_wait_s", after_wait_s)):
        if opt_val is not None and (not math.isfinite(float(opt_val)) or float(opt_val) < 0.0):
            raise ValueError(f"批量编辑等待时间 {nm}={opt_val!r} 必须为非负有限数值。")
    if power_mode == "scale" and float(power_val) < 0.0:
        raise ValueError("power_scale 不能为负数。")
    if speed_mode == "scale" and float(speed_val) <= 0.0:
        raise ValueError("speed_scale 必须大于 0。")
    td = max(0, int(time_decimals))
    floor_dwell = ceil_to_decimals(max(min_spot_dwell_s, 10.0 ** (-td), 1e-6), td)
    for rank, idx in enumerate(valid_idx):
        vec = vectors[idx]
        if not vec.is_spot:
            continue
        t = 0.0 if n_sel <= 1 else float(rank) / float(n_sel - 1)
        cand_d = float(speed_val) if speed_mode == "set" else (float(vec.speed_or_dwell) * float(speed_val) if speed_mode == "scale" else (float(speed_val) + t * (float(speed_end_val) - float(speed_val)) if speed_mode == "ramp" else vec.speed_or_dwell))
        if not math.isfinite(cand_d) or max(cand_d, floor_dwell) > SUSPICIOUS_DWELL_MAX_S:
            raise ValueError(f"选区包含点熔向量，修改后驻留时间 ({cand_d:g} s) 超出安全上限 {SUSPICIOUS_DWELL_MAX_S:g} s。")

    for rank, idx in enumerate(valid_idx):
        vec = vectors[idx]
        t = 0.0 if n_sel <= 1 else float(rank) / float(n_sel - 1)

        if power_mode == "set":
            vec.power_w = float(power_val)
        elif power_mode == "scale":
            vec.power_w = float(vec.power_w) * float(power_val)
        elif power_mode == "ramp":
            vec.power_w = float(power_val) + t * (float(power_end_val) - float(power_val))

        if speed_mode == "set":
            vec.speed_or_dwell = float(speed_val)
        elif speed_mode == "scale":
            vec.speed_or_dwell = float(vec.speed_or_dwell) * float(speed_val)
        elif speed_mode == "ramp":
            vec.speed_or_dwell = float(speed_val) + t * (float(speed_end_val) - float(speed_val))

        if before_wait_s is not None:
            vec.before_wait_s = float(before_wait_s)
        if after_wait_s is not None:
            vec.after_wait_s = float(after_wait_s)
        if enabled is not None:
            vec.enabled = bool(enabled)

        _clamp_vector_params(vec, min_spot_dwell_s=min_spot_dwell_s, time_decimals=time_decimals)

    apply_direction_and_order(
        vectors,
        valid_idx,
        direction_mode=direction_mode,
        direction_angle_deg=direction_angle_deg,
        reverse_dir=reverse_dir,
        reverse_order=reverse_order,
    )
    return n_sel


def _apply_rule_payload(
    vec: ScanVector,
    rule: Any,
    min_spot_dwell_s: float,
    time_decimals: int = DEFAULT_TIME_DECIMALS,
) -> None:
    """将模板或 ROI 规则的参数载荷应用到单条向量并执行协议边界裁剪。"""
    if vec.is_spot and rule.speed_or_dwell is not None and float(rule.speed_or_dwell) > SUSPICIOUS_DWELL_MAX_S:
        raise ValueError(
            f"规则试图向点熔向量写入 > {SUSPICIOUS_DWELL_MAX_S:g} s 的绝对驻留时间 ({rule.speed_or_dwell})。"
        )
    if vec.is_spot and rule.speed_or_dwell is None and rule.speed_scale is not None:
        scaled_d = float(vec.speed_or_dwell) * float(rule.speed_scale)
        if not math.isfinite(scaled_d) or scaled_d > SUSPICIOUS_DWELL_MAX_S:
            raise ValueError(
                f"规则缩放点熔驻留时间后超限 ({scaled_d:g} s > {SUSPICIOUS_DWELL_MAX_S:g} s)。"
            )
    if rule.power_scale is not None:
        vec.power_w = float(vec.power_w) * float(rule.power_scale)
    if rule.power_w is not None:
        vec.power_w = float(rule.power_w)
    if rule.speed_scale is not None:
        vec.speed_or_dwell = float(vec.speed_or_dwell) * float(rule.speed_scale)
    if rule.speed_or_dwell is not None:
        vec.speed_or_dwell = float(rule.speed_or_dwell)
    if rule.before_wait_s is not None:
        vec.before_wait_s = float(rule.before_wait_s)
    if rule.after_wait_s is not None:
        vec.after_wait_s = float(rule.after_wait_s)
    if rule.enabled is not None:
        vec.enabled = bool(rule.enabled)
    _clamp_vector_params(vec, min_spot_dwell_s=min_spot_dwell_s, time_decimals=time_decimals)


def _match_parity_and_kind(layer_num: int, parity: str, vec: ScanVector, kind: str) -> bool:
    """检查目标层奇偶性与向量类型（`all` / `line` / `spot`）是否满足规则过滤条件。"""
    if not layer_matches_parity(layer_num, parity):
        return False
    if kind == "line" and vec.is_spot:
        return False
    if kind == "spot" and not vec.is_spot:
        return False
    return True


def apply_ruleset_to_layer(
    vectors: Sequence[ScanVector],
    part_id: int,
    layer_num: int,
    ruleset: OverrideRuleSet,
    min_spot_dwell_s: float = 0.000050,
    time_decimals: int = DEFAULT_TIME_DECIMALS,
) -> int:
    """将 `OverrideRuleSet` 中匹配 `(part_id, layer_num)` 的模板与 ROI 规则就地应用于单层轨迹。"""
    hits = 0
    for rule in ruleset.template_rules:
        if rule.part_id != part_id or not (rule.target_layer_start <= layer_num <= rule.target_layer_end):
            continue
        id_set = set(rule.match_vec_ids)
        bbox = rule.bbox_mm
        matched_idx: List[int] = []
        for idx, vec in enumerate(vectors):
            if not _match_parity_and_kind(layer_num, rule.layer_parity, vec, rule.vector_kind):
                continue
            matched = (
                (rule.match_by == "vec_id" and vec.vec_id in id_set)
                or (rule.match_by == "zone" and rule.match_zone is not None and vec.zone == rule.match_zone)
                or (
                    rule.match_by == "bbox"
                    and bbox is not None
                    and vector_matches_roi(vec, bbox[0], bbox[2], bbox[1], bbox[3], match_mode="midpoint")
                )
            )
            if matched:
                _apply_rule_payload(vec, rule, min_spot_dwell_s, time_decimals=time_decimals)
                matched_idx.append(idx)
        if matched_idx:
            apply_direction_and_order(
                vectors,
                matched_idx,
                direction_mode=rule.direction_mode,
                direction_angle_deg=rule.direction_angle_deg,
                reverse_dir=rule.reverse_dir,
                reverse_order=rule.reverse_order,
            )
            hits += len(matched_idx)

    for rule in ruleset.roi_rules:
        if rule.part_id != part_id or not (rule.layer_start <= layer_num <= rule.layer_end):
            continue
        zone_set = set(rule.zones)
        need_poly = rule.polygon_xy_mm is not None or rule.match_mode == "intersects_box"
        roi_poly = (
            prepare_roi_geometry(rule.xmin_mm, rule.xmax_mm, rule.ymin_mm, rule.ymax_mm, rule.polygon_xy_mm)
            if need_poly
            else None
        )
        matched_idx = []
        for idx, vec in enumerate(vectors):
            if zone_set and vec.zone not in zone_set:
                continue
            if not _match_parity_and_kind(layer_num, rule.layer_parity, vec, rule.vector_kind):
                continue
            if vector_matches_roi(
                vec, rule.xmin_mm, rule.xmax_mm, rule.ymin_mm, rule.ymax_mm,
                match_mode=rule.match_mode, roi_poly=roi_poly,
                polygon_xy_mm=rule.polygon_xy_mm, prebuffered=bool(roi_poly is not None),
            ):
                _apply_rule_payload(vec, rule, min_spot_dwell_s, time_decimals=time_decimals)
                matched_idx.append(idx)
        if matched_idx:
            apply_direction_and_order(
                vectors,
                matched_idx,
                direction_mode=rule.direction_mode,
                direction_angle_deg=rule.direction_angle_deg,
                reverse_dir=rule.reverse_dir,
                reverse_order=rule.reverse_order,
            )
            hits += len(matched_idx)

    return hits


def apply_ruleset_to_project(
    project_dir: str,
    ruleset: OverrideRuleSet,
    refresh_csvs: bool = True,
) -> Dict[str, Any]:
    """将覆盖规则集离线广播至既有工程目录的全部匹配层文件，并执行暂存预审计与合规审计。"""
    abs_proj = os.path.abspath(project_dir)
    laser1_dir = os.path.join(abs_proj, "laser1")
    edit_dir = os.path.join(laser1_dir, "EditableVectors")
    if not os.path.isdir(edit_dir) and os.path.isdir(os.path.join(abs_proj, "EditableVectors")):
        edit_dir = os.path.join(abs_proj, "EditableVectors")

    replanned_keys: Set[Tuple[int, int]] = set()
    updated_files: List[str] = []
    warnings: List[str] = []
    total_hits = 0
    promoted_parts: List[int] = []

    # 统一在回滚事务内执行区域重规划 + 参数覆盖：任一步预审计失败则整体零残留回滚
    with FileRollbackGuard("apply_rules") as guard:
        if ruleset.region_strategy_rules:
            from .project_replan import replan_project_layers

            replan_res = replan_project_layers(abs_proj, ruleset, refresh_csvs=refresh_csvs, tx_guard=guard)
            if not replan_res["audit_report"].passed:
                return replan_res
            replanned_keys = set(replan_res.get("replanned_keys", set()))
            updated_files.extend(replan_res.get("updated_files", []))
            warnings.extend(replan_res.get("warnings", []))
            total_hits += int(replan_res.get("total_hits", 0))
            promoted_parts.extend(replan_res.get("promoted_parts", []))
            if not ruleset.roi_rules and not ruleset.template_rules:
                guard.commit()
                return replan_res

        sidecar = load_project_meta_dict(abs_proj)
        global_cfg = GlobalConfig(
            base_plate_x_mm=float(sidecar.get("base_plate_x_mm") if sidecar.get("base_plate_x_mm") is not None else 100.0),
            base_plate_y_mm=float(sidecar.get("base_plate_y_mm") if sidecar.get("base_plate_y_mm") is not None else 100.0),
            time_decimal_places=int(sidecar.get("time_decimal_places") if sidecar.get("time_decimal_places") is not None else DEFAULT_TIME_DECIMALS),
            empty_layer_policy=sidecar.get("empty_layer_policy") or "placeholder",
            visualize_max_dpi=int(sidecar.get("visualize_max_dpi") if sidecar.get("visualize_max_dpi") is not None else 300),
        )
        parts_meta = sidecar.get("parts", {}) if isinstance(sidecar.get("parts"), dict) else {}
        min_dwell_map: Dict[int, float] = {int(k): float(v.get("min_spot_dwell_s", 0.000050)) for k, v in parts_meta.items() if isinstance(v, dict)}
        staged: List[Tuple[str, Optional[str], List[ScanVector], List[ScanVector], float, str, int, int, bool]] = []
        stage_errors: List[str] = []
        bp_hx = (global_cfg.base_plate_x_mm / 2.0) if global_cfg.base_plate_x_mm > 0 else None
        bp_hy = (global_cfg.base_plate_y_mm / 2.0) if global_cfg.base_plate_y_mm > 0 else None

        with tempfile.TemporaryDirectory(prefix="sfx_rules_") as tmp_dir:
            for fname in sorted(os.listdir(laser1_dir)):
                m = _TXT_LAYER_RE.match(fname)
                if not m:
                    continue
                pid, lyr = int(m.group(1)), int(m.group(2))
                if (pid, lyr) in replanned_keys:
                    continue
                txt_path = os.path.join(laser1_dir, fname)
                csv_path = os.path.join(edit_dir, f"part_{pid}_layer_{lyr}_vectors.csv")
                has_csv = os.path.exists(csv_path)
                if not has_csv:
                    non_core = sorted(
                        {z for r in ruleset.roi_rules if r.part_id == pid and r.layer_start <= lyr <= r.layer_end for z in r.zones if z != "core"}
                        | {r.match_zone for r in ruleset.template_rules if r.part_id == pid and r.target_layer_start <= lyr <= r.target_layer_end and r.match_by == "zone" and r.match_zone and r.match_zone != "core"}
                    )
                    if non_core:
                        warnings.append(f"Part {pid} Layer {lyr} 缺少 '{os.path.basename(csv_path)}'，回退 .txt 时全为 'core'，{non_core} 可能未命中。")
                vectors = load_edited_vectors_csv(csv_path, keep_disabled=True) if has_csv else import_machine_txt_to_vectors(txt_path)
                if not vectors:
                    continue
                min_dwell = min_dwell_map.get(pid, 0.000050)
                hits = apply_ruleset_to_layer(vectors, pid, lyr, ruleset, min_spot_dwell_s=min_dwell, time_decimals=global_cfg.time_decimal_places)
                if hits <= 0:
                    continue
                total_hits += hits
                active_vecs = [v.with_applied_direction() for v in sorted([v for v in vectors if v.enabled], key=lambda item: (item.exec_order, item.vec_id))]
                p_meta = parts_meta.get(str(pid), {}) if isinstance(parts_meta.get(str(pid)), dict) else {}
                pure_mode = str(p_meta.get("pure_scan_mode", "adaptive"))
                tmp_txt = os.path.join(tmp_dir, fname)
                write_layer_txt(tmp_txt, active_vecs, global_cfg=global_cfg, min_spot_dwell_s=min_dwell, pure_scan_mode=pure_mode)
                pre_rep = audit_single_layer_file(tmp_txt, min_spot_dwell_s=min_dwell, cx_mm=float(p_meta.get("cx_mm", 0.0)), cy_mm=float(p_meta.get("cy_mm", 0.0)), bp_hx_mm=bp_hx, bp_hy_mm=bp_hy, pure_scan_mode=pure_mode)
                if not pre_rep.passed:
                    stage_errors.extend(pre_rep.errors)
                staged.append((txt_path, csv_path if has_csv else None, vectors, active_vecs, min_dwell, pure_mode, pid, lyr, (not has_csv) and all(v.enabled for v in vectors)))

        if stage_errors:
            failed_rep = AuditReport(passed=False, errors=stage_errors, warnings=warnings)
            return {"project_dir": abs_proj, "total_hits": 0, "updated_files": [], "warnings": warnings, "promoted_parts": [], "audit_report": failed_rep}

        manifest_path = os.path.join(abs_proj, "manifest.json")
        guard.backup(manifest_path)
        layer_updates = []
        for txt_path, csv_path_opt, vectors, active_vecs, min_dwell, pure_mode, pid, lyr, is_fb in staged:
            guard.backup(txt_path)
            write_layer_txt(txt_path, active_vecs, global_cfg=global_cfg, min_spot_dwell_s=min_dwell, pure_scan_mode=pure_mode)
            if csv_path_opt:
                guard.backup(csv_path_opt)
                export_layer_vectors_csv(csv_path_opt, vectors, time_decimals=global_cfg.time_decimal_places)
            updated_files.append(txt_path)
            s_item = summarize_layer_vectors(pid, lyr, vectors, active_vecs)
            if is_fb:
                s_item["_preserve_zone_counts_if_fallback"] = True
            layer_updates.append(s_item)

        refresh_manifest_layer_summaries(abs_proj, layer_updates)
        audit_report = audit_project_directory(abs_proj, global_cfg.base_plate_x_mm, global_cfg.base_plate_y_mm, min_spot_dwell_by_part=min_dwell_map, write_report=False)
        if warnings:
            audit_report.warnings.extend(warnings)
        vis_dir = os.path.join(laser1_dir, "VisualOutput")
        for rp in (os.path.join(abs_proj, "audit_report.json"), os.path.join(vis_dir, "audit_report.json")):
            guard.backup(rp)
        audit_report.report_path = _write_audit_reports(abs_proj, vis_dir, audit_report.passed, audit_report.checked_files, audit_report.total_vectors, audit_report.line_vectors, audit_report.spot_vectors, audit_report.errors, audit_report.warnings)
        if audit_report.passed:
            guard.commit()
        else:
            return {"project_dir": abs_proj, "total_hits": 0, "updated_files": [], "warnings": warnings, "promoted_parts": [], "audit_report": audit_report}
    return {"project_dir": abs_proj, "total_hits": total_hits, "updated_files": updated_files, "warnings": warnings, "promoted_parts": promoted_parts, "audit_report": audit_report}


__all__ = [
    "ALLOWED_REGION_ZONES", "AngleMode", "DEFAULT_REGION_ZONES", "DirectionMode", "EditMode",
    "LayerParity", "LayerTemplateRule", "OverrideRuleSet", "RegionStrategyRule", "RegionStrategyTarget",
    "RoiMatchMode", "RoiOverrideRule", "STRATEGY_TARGET_TO_INT", "TemplateMatchBy", "VectorKindFilter",
    "apply_batch_edit_to_vectors", "apply_direction_and_order", "apply_ruleset_to_layer",
    "apply_ruleset_to_project", "build_roi_multipolygon", "layer_matches_parity", "load_override_ruleset",
    "normalize_polygon_points", "resolve_effective_direction_mode", "save_override_ruleset", "vector_matches_roi",
]
