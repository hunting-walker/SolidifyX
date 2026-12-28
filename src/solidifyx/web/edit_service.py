"""SolidifyX v2.0 Web 端逐向量批量精调、跨层 ROI/模板/区域策略重规划与五维指标评测服务。"""

from __future__ import annotations

import copy
import os
from dataclasses import asdict
from typing import Any, Dict, List, Optional, Sequence

from .layer_cache import invalidate_layer_cache
from ..utils.io_utils import validate_local_path_safe
from ..reporting.metrics import evaluate_compiled_project
from ..models import AuditReport
from ..engine.override_rules import (
    DirectionMode,
    EditMode,
    LayerTemplateRule,
    OverrideRuleSet,
    RegionStrategyRule,
    RoiOverrideRule,
    apply_batch_edit_to_vectors,
    apply_ruleset_to_project,
    build_roi_multipolygon,
    layer_matches_parity,
    load_override_ruleset,
    normalize_polygon_points,
    save_override_ruleset,
)
from ..engine.project_replan import check_project_replan_capability, replan_project_layers
from ..engine.vector_io import (
    export_layer_vectors_csv,
    import_machine_txt_to_vectors,
    load_edited_vectors_csv,
    refresh_manifest_layer_summaries,
    save_and_audit_editor_layer,
    scan_project_metadata,
)


def _audit_to_dict(rep: AuditReport) -> Dict[str, Any]:
    """将审计报告 dataclass 序列化为前端响应字典（复制列表防止意外共享修改）。"""
    return {
        "passed": rep.passed,
        "checked_files": rep.checked_files,
        "total_vectors": rep.total_vectors,
        "line_vectors": rep.line_vectors,
        "spot_vectors": rep.spot_vectors,
        "errors": list(rep.errors),
        "warnings": list(rep.warnings),
    }


def batch_edit_layer_vectors(
    project_dir: str,
    part_id: int,
    layer_num: int,
    vec_ids: Sequence[int],
    *,
    power_mode: EditMode = "keep",
    power_val: float = 0.0,
    power_end_val: float = 0.0,
    speed_mode: EditMode = "keep",
    speed_val: float = 0.0,
    speed_end_val: float = 0.0,
    before_wait_s: Optional[float] = None,
    after_wait_s: Optional[float] = None,
    direction_mode: DirectionMode = "keep",
    direction_angle_deg: float = 0.0,
    reverse_order: bool = False,
    enabled: Optional[bool] = None,
) -> Dict[str, Any]:
    """批量修改指定 `(part_id, layer_num)` 的选中向量，按需物化 CSV 并重编审计。"""
    abs_proj = os.path.abspath(validate_local_path_safe(project_dir))
    gcfg, min_dwell_by_part, _ = scan_project_metadata(abs_proj)
    txt_path = os.path.join(abs_proj, "laser1", f"laser_1_part_{part_id}_layer_{layer_num}.txt")
    csv_path = os.path.join(
        abs_proj, "EditableVectors", f"part_{part_id}_layer_{layer_num}_vectors.csv"
    )
    had_csv = os.path.isfile(csv_path)
    if not had_csv and not os.path.isfile(txt_path):
        raise FileNotFoundError(f"未找到 Part {part_id} Layer {layer_num} 轨迹文件。")

    vectors = (
        load_edited_vectors_csv(csv_path, keep_disabled=True)
        if had_csv
        else import_machine_txt_to_vectors(txt_path)
    )
    target_ids = {int(vid) for vid in vec_ids}
    selected_indices = [idx for idx, vec in enumerate(vectors) if vec.vec_id in target_ids]
    if not selected_indices:
        raise ValueError(f"未在 Part {part_id} Layer {layer_num} 中匹配到任何选中 vec_id。")

    min_dwell = min_dwell_by_part.get(part_id, 0.000050)
    edited_count = apply_batch_edit_to_vectors(
        vectors,
        selected_indices,
        power_mode=power_mode,
        power_val=power_val,
        power_end_val=power_end_val,
        speed_mode=speed_mode,
        speed_val=speed_val,
        speed_end_val=speed_end_val,
        before_wait_s=before_wait_s,
        after_wait_s=after_wait_s,
        direction_mode=direction_mode,
        direction_angle_deg=direction_angle_deg,
        reverse_order=reverse_order,
        enabled=enabled,
        min_spot_dwell_s=min_dwell,
        time_decimals=gcfg.time_decimal_places,
    )
    rep = save_and_audit_editor_layer(
        project_dir=abs_proj,
        standalone_mode=False,
        standalone_txt_path="",
        standalone_csv_path="",
        vectors=vectors,
        global_cfg=gcfg,
        min_dwell_by_part=min_dwell_by_part,
        part_id=part_id,
        layer_num=layer_num,
    )
    # 仅在预审计通过后才首次物化 CSV，并同步登记至 manifest.json 供后续摘要读取
    if not had_csv and rep.passed:
        export_layer_vectors_csv(
            csv_path,
            vectors,
            time_decimals=gcfg.time_decimal_places,
        )
        refresh_manifest_layer_summaries(abs_proj, [], exported_vector_csvs=[csv_path])
    if rep.passed:
        invalidate_layer_cache(abs_proj)
    return {
        "edited_count": edited_count if rep.passed else 0,
        "applied": bool(rep.passed),
        "csv_path": csv_path,
        "audit_report": _audit_to_dict(rep),
    }


def get_project_rules_payload(project_dir: str) -> Dict[str, Any]:
    """读取工程目录下的 `override_rules.json` 规则历史。"""
    abs_proj = os.path.abspath(validate_local_path_safe(project_dir))
    if not os.path.isdir(abs_proj):
        raise FileNotFoundError(f"工程目录不存在: {abs_proj}")
    rules_path = os.path.join(abs_proj, "override_rules.json")
    exists = os.path.isfile(rules_path)
    ruleset = load_override_ruleset(rules_path) if exists else OverrideRuleSet()
    return {
        "rules_path": rules_path,
        "exists": exists,
        "ruleset": ruleset.to_dict(),
    }


def _sync_bounds_from_polygon(d: Dict[str, Any]) -> Dict[str, Any]:
    """规范化多边形顶点并同步外接矩形边界，同时提前验证 ROI 几何合法性。"""
    poly = normalize_polygon_points(d.get("polygon_xy_mm"))
    d["polygon_xy_mm"] = poly
    if poly is not None:
        xs = [p[0] for p in poly]
        ys = [p[1] for p in poly]
        d["xmin_mm"] = min(xs)
        d["xmax_mm"] = max(xs)
        d["ymin_mm"] = min(ys)
        d["ymax_mm"] = max(ys)
    build_roi_multipolygon(
        float(d.get("xmin_mm", 0.0)),
        float(d.get("xmax_mm", 0.0)),
        float(d.get("ymin_mm", 0.0)),
        float(d.get("ymax_mm", 0.0)),
        poly,
    )
    return d


def _collect_region_layers(
    rules: Sequence[RegionStrategyRule],
    project_dir: Optional[str] = None,
) -> Dict[int, List[int]]:
    """按零件真实层区间与奇偶过滤汇总区域规则涉及的目标层号（防巨型层范围 OOM）。"""
    bounds_by_part: Dict[int, tuple[int, int]] = {}
    if project_dir:
        try:
            from ..engine.vector_io import load_project_meta_dict

            meta = load_project_meta_dict(project_dir)
            for k, v in (meta.get("parts") or {}).items():
                if isinstance(v, dict):
                    bounds_by_part[int(k)] = (int(v.get("layer_start", 1)), int(v.get("layer_end", 1_000_000)))
        except Exception:
            pass
    by_part: Dict[int, set[int]] = {}
    for r in rules:
        lo, hi = int(r.layer_start), int(r.layer_end)
        if r.part_id in bounds_by_part:
            p_lo, p_hi = bounds_by_part[r.part_id]
            lo, hi = max(lo, p_lo), min(hi, p_hi)
        if lo > hi or (hi - lo) > 200_000:
            continue
        lyrs = [
            lyr
            for lyr in range(lo, hi + 1)
            if layer_matches_parity(lyr, r.layer_parity)
        ]
        if lyrs:
            by_part.setdefault(r.part_id, set()).update(lyrs)
    return {pid: sorted(s) for pid, s in by_part.items()}


def apply_project_rule_payload(
    project_dir: str,
    action: str,
    roi_rule: Optional[Dict[str, Any]] = None,
    template_rule: Optional[Dict[str, Any]] = None,
    region_strategy_rule: Optional[Dict[str, Any]] = None,
    remove_kind: Optional[str] = None,
    remove_index: Optional[int] = None,
    restore_layers: bool = False,
) -> Dict[str, Any]:
    """追加/移除/清空 ROI、跨层模板与区域策略重规划规则，执行增量重编审计并持久化。"""
    abs_proj = os.path.abspath(validate_local_path_safe(project_dir))
    if not os.path.isdir(os.path.join(abs_proj, "laser1")):
        raise FileNotFoundError(f"无效的 SolidifyX 工程目录: {abs_proj}")

    rules_path = os.path.join(abs_proj, "override_rules.json")
    persisted = load_override_ruleset(rules_path) if os.path.isfile(rules_path) else OverrideRuleSet()

    if action == "clear":
        old_regions = list(persisted.region_strategy_rules)
        empty_set = OverrideRuleSet()
        if restore_layers and old_regions:
            ok, reason = check_project_replan_capability(abs_proj)
            if not ok:
                raise ValueError(reason)
            res = replan_project_layers(
                abs_proj,
                empty_set,
                target_layers_by_part=_collect_region_layers(old_regions, abs_proj),
                refresh_csvs=True,
            )
            if res["audit_report"].passed:
                save_override_ruleset(empty_set, rules_path)
                invalidate_layer_cache(abs_proj)
            return {
                "project_dir": res["project_dir"],
                "rules_path": rules_path,
                "ruleset": (empty_set if res["audit_report"].passed else persisted).to_dict(),
                "total_hits": res["total_hits"],
                "applied": bool(res["audit_report"].passed),
                "updated_files": res["updated_files"],
                "warnings": res["warnings"],
                "promoted_parts": res.get("promoted_parts", []),
                "audit_report": _audit_to_dict(res["audit_report"]),
            }
        save_override_ruleset(empty_set, rules_path)
        return {
            "rules_path": rules_path,
            "ruleset": empty_set.to_dict(),
            "total_hits": 0,
            "updated_files": [],
            "warnings": [],
            "promoted_parts": [],
        }

    if action == "remove_rule":
        if remove_kind not in ("roi", "template", "region_strategy") or remove_index is None:
            raise ValueError("remove_rule 需要提供合法的 remove_kind 与 remove_index。")
        idx = int(remove_index)
        candidate = copy.deepcopy(persisted)
        if remove_kind == "region_strategy":
            if not (0 <= idx < len(candidate.region_strategy_rules)):
                raise ValueError(f"region_strategy 规则索引越界: {idx}")
            removed = candidate.region_strategy_rules.pop(idx)
            ok, reason = check_project_replan_capability(abs_proj)
            if not ok:
                raise ValueError(reason)
            res = replan_project_layers(
                abs_proj,
                candidate,
                target_layers_by_part=_collect_region_layers([removed], abs_proj),
                refresh_csvs=True,
            )
            if res["audit_report"].passed:
                save_override_ruleset(candidate, rules_path)
                invalidate_layer_cache(abs_proj)
            return {
                "project_dir": res["project_dir"],
                "rules_path": rules_path,
                "ruleset": (candidate if res["audit_report"].passed else persisted).to_dict(),
                "total_hits": res["total_hits"],
                "applied": bool(res["audit_report"].passed),
                "updated_files": res["updated_files"],
                "warnings": res["warnings"],
                "promoted_parts": res.get("promoted_parts", []),
                "audit_report": _audit_to_dict(res["audit_report"]),
            }
        if remove_kind == "roi":
            if not (0 <= idx < len(candidate.roi_rules)):
                raise ValueError(f"roi 规则索引越界: {idx}")
            candidate.roi_rules.pop(idx)
        else:
            if not (0 <= idx < len(candidate.template_rules)):
                raise ValueError(f"template 规则索引越界: {idx}")
            candidate.template_rules.pop(idx)
        save_override_ruleset(candidate, rules_path)
        return {
            "rules_path": rules_path,
            "ruleset": candidate.to_dict(),
            "total_hits": 0,
            "updated_files": [],
            "warnings": ["已从规则记录移除；该类规则不会自动回滚磁盘上已改写的层文件。"],
            "promoted_parts": [],
        }

    if action == "add_region_strategy":
        if not region_strategy_rule:
            raise ValueError("缺少 region_strategy_rule 参数。")
        # 先校验工程是否具备重规划所需的几何快照，避免无效几何校验或无谓解析
        ok, reason = check_project_replan_capability(abs_proj)
        if not ok:
            raise ValueError(reason)
        d = _sync_bounds_from_polygon(dict(region_strategy_rule))
        new_reg = RegionStrategyRule(**d)
        new_reg.effective_zones()
        candidate = copy.deepcopy(persisted)
        candidate.region_strategy_rules.append(new_reg)
        res = replan_project_layers(
            abs_proj,
            candidate,
            target_layers_by_part=_collect_region_layers([new_reg], abs_proj),
            refresh_csvs=True,
        )
        if res["audit_report"].passed:
            save_override_ruleset(candidate, rules_path)
            invalidate_layer_cache(abs_proj)
        return {
            "project_dir": res["project_dir"],
            "total_hits": res["total_hits"],
            "applied": bool(res["audit_report"].passed),
            "updated_files": res["updated_files"],
            "warnings": res["warnings"],
            "promoted_parts": res.get("promoted_parts", []),
            "audit_report": _audit_to_dict(res["audit_report"]),
            "rules_path": rules_path,
            "ruleset": (candidate if res["audit_report"].passed else persisted).to_dict(),
        }

    delta_set: OverrideRuleSet
    new_roi: Optional[RoiOverrideRule] = None
    new_tpl: Optional[LayerTemplateRule] = None
    if action == "add_roi":
        if not roi_rule:
            raise ValueError("缺少 roi_rule 参数。")
        d = _sync_bounds_from_polygon(dict(roi_rule))
        new_roi = RoiOverrideRule(**d)
        delta_set = OverrideRuleSet(roi_rules=[new_roi])
    elif action == "add_template":
        if not template_rule:
            raise ValueError("缺少 template_rule 参数。")
        d = dict(template_rule)
        if d.get("bbox_mm") is not None:
            b = d["bbox_mm"]
            d["bbox_mm"] = (float(b[0]), float(b[1]), float(b[2]), float(b[3]))
        new_tpl = LayerTemplateRule(**d)
        delta_set = OverrideRuleSet(template_rules=[new_tpl])
    else:
        raise ValueError(
            f"不支持的规则操作 '{action}'，仅支持 add_roi / add_template / add_region_strategy / remove_rule / clear。"
        )

    # 仅在预审计通过后才把新增规则追加并持久化至 override_rules.json
    res = apply_ruleset_to_project(abs_proj, delta_set, refresh_csvs=True)
    if res["audit_report"].passed:
        if new_roi is not None:
            persisted.roi_rules.append(new_roi)
        if new_tpl is not None:
            persisted.template_rules.append(new_tpl)
        save_override_ruleset(persisted, rules_path)
        invalidate_layer_cache(abs_proj)
    return {
        "project_dir": res["project_dir"],
        "total_hits": res["total_hits"],
        "applied": bool(res["audit_report"].passed),
        "updated_files": res["updated_files"],
        "warnings": res["warnings"],
        "promoted_parts": res.get("promoted_parts", []),
        "audit_report": _audit_to_dict(res["audit_report"]),
        "rules_path": rules_path,
        "ruleset": persisted.to_dict(),
    }


def evaluate_project_metrics_payload(project_dir: str) -> Dict[str, Any]:
    """对已编译工程运行五维定量评估并保存 JSON/CSV 报告。"""
    abs_proj = os.path.abspath(validate_local_path_safe(project_dir))
    if not os.path.isdir(os.path.join(abs_proj, "laser1")):
        raise FileNotFoundError(f"无效的 SolidifyX 工程目录: {abs_proj}")
    m = evaluate_compiled_project(
        project_dir=abs_proj,
        scheme_name="Current",
        archetype_name=os.path.basename(abs_proj),
        save_outputs=True,
    )
    return {"metrics": asdict(m)}
