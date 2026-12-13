"""SolidifyX v2.0 Web 端逐向量批量精调、跨层 ROI/模板规则广播与五维指标评测服务。"""

from __future__ import annotations

import os
from dataclasses import asdict
from typing import Any, Dict, List, Optional, Sequence

from ..io_utils import validate_local_path_safe
from ..metrics import evaluate_compiled_project
from ..models import AuditReport
from ..override_rules import (
    EditMode,
    LayerTemplateRule,
    OverrideRuleSet,
    RoiOverrideRule,
    apply_batch_edit_to_vectors,
    apply_ruleset_to_project,
    load_override_ruleset,
    save_override_ruleset,
)
from ..vector_io import (
    export_layer_vectors_csv,
    import_machine_txt_to_vectors,
    load_edited_vectors_csv,
    save_and_audit_editor_layer,
    scan_project_metadata,
)


def _audit_to_dict(rep: AuditReport) -> Dict[str, Any]:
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
    reverse_dir: bool = False,
    enabled: Optional[bool] = None,
) -> Dict[str, Any]:
    """批量修改指定 `(part_id, layer_num)` 的选中向量，按需物化 CSV 并重编审计。"""
    abs_proj = os.path.abspath(validate_local_path_safe(project_dir))
    gcfg, min_dwell_by_part, _ = scan_project_metadata(abs_proj)
    txt_path = os.path.join(abs_proj, "laser1", f"laser_1_part_{part_id}_layer_{layer_num}.txt")
    csv_path = os.path.join(
        abs_proj, "laser1", "EditableVectors", f"part_{part_id}_layer_{layer_num}_vectors.csv"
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
        reverse_dir=reverse_dir,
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
    if not had_csv and rep.passed:
        export_layer_vectors_csv(
            csv_path,
            vectors,
            time_decimals=gcfg.time_decimal_places,
        )
    return {
        "edited_count": edited_count,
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


def apply_project_rule_payload(
    project_dir: str,
    action: str,
    roi_rule: Optional[Dict[str, Any]] = None,
    template_rule: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """追加单条 ROI/跨层模板规则、对既有工程执行增量广播重审计并保存记录。"""
    abs_proj = os.path.abspath(validate_local_path_safe(project_dir))
    if not os.path.isdir(os.path.join(abs_proj, "laser1")):
        raise FileNotFoundError(f"无效的 SolidifyX 工程目录: {abs_proj}")

    rules_path = os.path.join(abs_proj, "override_rules.json")
    persisted = load_override_ruleset(rules_path) if os.path.isfile(rules_path) else OverrideRuleSet()

    if action == "clear":
        persisted = OverrideRuleSet()
        save_override_ruleset(persisted, rules_path)
        return {
            "rules_path": rules_path,
            "ruleset": persisted.to_dict(),
            "total_hits": 0,
            "updated_files": [],
            "warnings": [],
        }

    delta_set: OverrideRuleSet
    new_roi: Optional[RoiOverrideRule] = None
    new_tpl: Optional[LayerTemplateRule] = None
    if action == "add_roi":
        if not roi_rule:
            raise ValueError("缺少 roi_rule 参数。")
        new_roi = RoiOverrideRule(**dict(roi_rule))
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
        raise ValueError(f"不支持的规则操作 '{action}'，仅支持 add_roi / add_template / clear。")

    res = apply_ruleset_to_project(abs_proj, delta_set, refresh_csvs=True)
    if res["audit_report"].passed:
        if new_roi is not None:
            persisted.roi_rules.append(new_roi)
        if new_tpl is not None:
            persisted.template_rules.append(new_tpl)
        save_override_ruleset(persisted, rules_path)
    return {
        "project_dir": res["project_dir"],
        "total_hits": res["total_hits"],
        "updated_files": res["updated_files"],
        "warnings": res["warnings"],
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
