"""跨层批量模板与空间 ROI 规则引擎（GUI / CLI 共用无 UI 依赖核心模块）。

功能职责：
    1. 为科研人员提供“先单层交互/框选精调 -> 一键广播至其它层段或任意空间 ROI 区域”的非破坏性规则层；
    2. 支持两类持久化规则（`.json`）：
       - `RoiOverrideRule`（空间 ROI 框规则）：对 `[layer_start, layer_end]` 层区间内落入
         零件局部坐标矩形 `[xmin_mm, xmax_mm] × [ymin_mm, ymax_mm]` 的轨迹执行功率/速度
         设定、倍率缩放或起止参数变更及反向/禁用；
       - `LayerTemplateRule`（跨层模板广播规则）：将参考层通过 `vec_id` 列表、`zone` 分区名或
         `bbox` 框选捕获的轨迹改动批量广播至目标层区间 `[target_layer_start, target_layer_end]`；
    3. 暴露 `apply_batch_edit_to_vectors` 与 `apply_ruleset_to_project`，供 GUI Tab 2 表格编辑器、
       `pipeline.py` 自动化构建及 `solidifyx apply-rules` 子命令统一调用。

坐标系与安全约定：
    - 全部 ROI 坐标均采用零件局部平面坐标系（单位：mm），与 `EditableVectors` 及 `laser_1_part_i_layer_j.txt` 一致；
    - 本模块严禁引入 `tkinter`，确保纯 CLI / 服务端 / 自动化脚本可独立运行。
"""

from __future__ import annotations

import json
import math
import os
import re
import tempfile
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Literal, Optional, Sequence, Tuple

from shapely.geometry import LineString, Point, box as shapely_box

from .compiler import (
    _write_audit_reports,
    audit_project_directory,
    audit_single_layer_file,
    write_layer_txt,
)
from .io_utils import atomic_write_json, ceil_to_decimals
from .models import (
    AuditReport,
    DEFAULT_TIME_DECIMALS,
    GlobalConfig,
    SUSPICIOUS_DWELL_MAX_S,
    ScanVector,
)
from .vector_io import (
    export_layer_vectors_csv,
    import_machine_txt_to_vectors,
    load_edited_vectors_csv,
    load_project_meta_dict,
    refresh_manifest_layer_summaries,
    summarize_layer_vectors,
)

EditMode = Literal["keep", "set", "scale", "ramp"]
RoiMatchMode = Literal["midpoint", "any_endpoint", "intersects_box"]
TemplateMatchBy = Literal["vec_id", "zone", "bbox"]
LayerParity = Literal["all", "odd", "even"]
VectorKindFilter = Literal["all", "line", "spot"]

_TXT_LAYER_RE = re.compile(r"^laser_1_part_(\d+)_layer_(\d+)\.txt$")


@dataclass
class RoiOverrideRule:
    """空间 ROI 区域参数覆盖规则（作用域为零件局部坐标矩形与闭层区间）。"""

    part_id: int
    layer_start: int
    layer_end: int
    xmin_mm: float
    xmax_mm: float
    ymin_mm: float
    ymax_mm: float
    zones: List[str] = field(default_factory=list)
    match_mode: RoiMatchMode = "midpoint"
    layer_parity: LayerParity = "all"
    vector_kind: VectorKindFilter = "all"
    power_w: Optional[float] = None
    speed_or_dwell: Optional[float] = None
    power_scale: Optional[float] = None
    speed_scale: Optional[float] = None
    before_wait_s: Optional[float] = None
    after_wait_s: Optional[float] = None
    reverse_dir: bool = False
    enabled: Optional[bool] = None
    note: str = ""


@dataclass
class LayerTemplateRule:
    """跨层模板广播规则（将参考层捕获的修改复用到目标层区间）。"""

    part_id: int
    source_layer: int
    target_layer_start: int
    target_layer_end: int
    match_by: TemplateMatchBy = "vec_id"
    match_vec_ids: List[int] = field(default_factory=list)
    match_zone: Optional[str] = None
    # 包围盒坐标固定为 (xmin_mm, ymin_mm, xmax_mm, ymax_mm)
    bbox_mm: Optional[Tuple[float, float, float, float]] = None
    layer_parity: LayerParity = "all"
    vector_kind: VectorKindFilter = "all"
    power_w: Optional[float] = None
    speed_or_dwell: Optional[float] = None
    power_scale: Optional[float] = None
    speed_scale: Optional[float] = None
    before_wait_s: Optional[float] = None
    after_wait_s: Optional[float] = None
    reverse_dir: bool = False
    enabled: Optional[bool] = None
    note: str = ""


@dataclass
class OverrideRuleSet:
    """跨层模板与空间 ROI 规则集合（对应可版本化管理的 `override_rules.json`）。"""

    schema_version: str = "2.0"
    roi_rules: List[RoiOverrideRule] = field(default_factory=list)
    template_rules: List[LayerTemplateRule] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        """序列化为可 JSON 落盘的字典结构。"""
        return {
            "schema_version": self.schema_version,
            "roi_rules": [asdict(r) for r in self.roi_rules],
            "template_rules": [asdict(r) for r in self.template_rules],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "OverrideRuleSet":
        """从 JSON 字典恢复规则集对象。"""
        roi_rules = [RoiOverrideRule(**dict(item)) for item in data.get("roi_rules", [])]
        template_rules: List[LayerTemplateRule] = []
        for item in data.get("template_rules", []):
            d = dict(item)
            if d.get("bbox_mm") is not None:
                b = d["bbox_mm"]
                d["bbox_mm"] = (float(b[0]), float(b[1]), float(b[2]), float(b[3]))
            template_rules.append(LayerTemplateRule(**d))
        return cls(
            schema_version=str(data.get("schema_version", "2.0")),
            roi_rules=roi_rules,
            template_rules=template_rules,
        )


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


def vector_matches_roi(
    vec: ScanVector,
    xmin_mm: float,
    xmax_mm: float,
    ymin_mm: float,
    ymax_mm: float,
    match_mode: RoiMatchMode = "midpoint",
    roi_poly: Optional[Any] = None,
) -> bool:
    """判断单条向量是否命中局部坐标矩形 ROI `[xmin, xmax] × [ymin, ymax]`。"""
    xlo, xhi = min(xmin_mm, xmax_mm), max(xmin_mm, xmax_mm)
    ylo, yhi = min(ymin_mm, ymax_mm), max(ymin_mm, ymax_mm)
    x1, y1, x2, y2 = vec.effective_endpoints()

    if match_mode == "midpoint":
        mx, my = (x1 + x2) / 2.0, (y1 + y2) / 2.0
        return (xlo - 1e-6 <= mx <= xhi + 1e-6) and (ylo - 1e-6 <= my <= yhi + 1e-6)
    if match_mode == "any_endpoint":
        p1_in = (xlo - 1e-6 <= x1 <= xhi + 1e-6) and (ylo - 1e-6 <= y1 <= yhi + 1e-6)
        p2_in = (xlo - 1e-6 <= x2 <= xhi + 1e-6) and (ylo - 1e-6 <= y2 <= yhi + 1e-6)
        return p1_in or p2_in
    poly = roi_poly if roi_poly is not None else shapely_box(xlo, ylo, xhi, yhi)
    if vec.is_spot:
        return poly.covers(Point(x1, y1))
    return poly.intersects(LineString([(x1, y1), (x2, y2)]))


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
    enabled: Optional[bool] = None,
    min_spot_dwell_s: float = 0.000050,
    time_decimals: int = DEFAULT_TIME_DECIMALS,
) -> int:
    """对选中下标集合内的扫描向量执行批量参量改写（支持 set / scale / ramp）。"""
    valid_idx = [idx for idx in selected_indices if 0 <= idx < len(vectors)]
    n_sel = len(valid_idx)
    if n_sel == 0:
        return 0

    if speed_mode in ("set", "ramp") and (
        float(speed_val) > SUSPICIOUS_DWELL_MAX_S
        or (speed_mode == "ramp" and float(speed_end_val) > SUSPICIOUS_DWELL_MAX_S)
    ):
        if any(vectors[idx].is_spot for idx in valid_idx):
            raise ValueError(
                f"选区包含点熔向量，禁止对其绝对写入 > {SUSPICIOUS_DWELL_MAX_S:g} s 的驻留时间。"
            )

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
        if reverse_dir and not vec.is_spot:
            vec.reverse_dir = not vec.reverse_dir
        if enabled is not None:
            vec.enabled = bool(enabled)

        _clamp_vector_params(vec, min_spot_dwell_s=min_spot_dwell_s, time_decimals=time_decimals)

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
    if rule.reverse_dir and not vec.is_spot:
        vec.reverse_dir = not vec.reverse_dir
    if rule.enabled is not None:
        vec.enabled = bool(rule.enabled)
    _clamp_vector_params(vec, min_spot_dwell_s=min_spot_dwell_s, time_decimals=time_decimals)


def _match_parity_and_kind(layer_num: int, parity: str, vec: ScanVector, kind: str) -> bool:
    if parity == "odd" and layer_num % 2 == 0:
        return False
    if parity == "even" and layer_num % 2 == 1:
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
        for vec in vectors:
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
                hits += 1

    for rule in ruleset.roi_rules:
        if rule.part_id != part_id or not (rule.layer_start <= layer_num <= rule.layer_end):
            continue
        zone_set = set(rule.zones)
        roi_poly = shapely_box(min(rule.xmin_mm, rule.xmax_mm), min(rule.ymin_mm, rule.ymax_mm), max(rule.xmin_mm, rule.xmax_mm), max(rule.ymin_mm, rule.ymax_mm)) if rule.match_mode == "intersects_box" else None
        for vec in vectors:
            if zone_set and vec.zone not in zone_set:
                continue
            if not _match_parity_and_kind(layer_num, rule.layer_parity, vec, rule.vector_kind):
                continue
            if vector_matches_roi(vec, rule.xmin_mm, rule.xmax_mm, rule.ymin_mm, rule.ymax_mm, match_mode=rule.match_mode, roi_poly=roi_poly):
                _apply_rule_payload(vec, rule, min_spot_dwell_s, time_decimals=time_decimals)
                hits += 1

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

    sidecar = load_project_meta_dict(abs_proj)
    global_cfg = GlobalConfig(
        base_plate_x_mm=float(sidecar.get("base_plate_x_mm") or 100.0),
        base_plate_y_mm=float(sidecar.get("base_plate_y_mm") or 100.0),
        time_decimal_places=int(sidecar.get("time_decimal_places") or DEFAULT_TIME_DECIMALS),
        empty_layer_policy=sidecar.get("empty_layer_policy") or "placeholder",
        visualize_max_dpi=int(sidecar.get("visualize_max_dpi") or 300),
    )
    parts_meta = sidecar.get("parts", {}) if isinstance(sidecar.get("parts"), dict) else {}
    min_dwell_map: Dict[int, float] = {
        int(k): float(v.get("min_spot_dwell_s", 0.000050))
        for k, v in parts_meta.items()
        if isinstance(v, dict)
    }

    staged: List[Tuple[str, Optional[str], List[ScanVector], List[ScanVector], float, str, int, int]] = []
    warnings: List[str] = []
    stage_errors: List[str] = []
    total_hits = 0
    bp_hx = (global_cfg.base_plate_x_mm / 2.0) if global_cfg.base_plate_x_mm > 0 else None
    bp_hy = (global_cfg.base_plate_y_mm / 2.0) if global_cfg.base_plate_y_mm > 0 else None

    with tempfile.TemporaryDirectory(prefix="sfx_rules_") as tmp_dir:
        for fname in sorted(os.listdir(laser1_dir)):
            m = _TXT_LAYER_RE.match(fname)
            if not m:
                continue
            pid, lyr = int(m.group(1)), int(m.group(2))
            txt_path = os.path.join(laser1_dir, fname)
            csv_path = os.path.join(edit_dir, f"part_{pid}_layer_{lyr}_vectors.csv")
            has_csv = os.path.exists(csv_path)
            if not has_csv:
                non_core_zones = sorted(
                    {z for r in ruleset.roi_rules if r.part_id == pid and r.layer_start <= lyr <= r.layer_end for z in r.zones if z != "core"}
                    | {r.match_zone for r in ruleset.template_rules if r.part_id == pid and r.target_layer_start <= lyr <= r.target_layer_end and r.match_by == "zone" and r.match_zone and r.match_zone != "core"}
                )
                if non_core_zones:
                    warnings.append(f"Part {pid} Layer {lyr} 缺少 '{os.path.basename(csv_path)}'，回退 8 列 .txt 时全为 'core'，{non_core_zones} 可能未命中。")

            vectors = load_edited_vectors_csv(csv_path, keep_disabled=True) if has_csv else import_machine_txt_to_vectors(txt_path)
            if not vectors:
                continue
            min_dwell = min_dwell_map.get(pid, 0.000050)
            hits = apply_ruleset_to_layer(
                vectors, pid, lyr, ruleset, min_spot_dwell_s=min_dwell, time_decimals=global_cfg.time_decimal_places
            )
            if hits <= 0:
                continue
            total_hits += hits
            active_vecs = [v.with_applied_direction() for v in vectors if v.enabled]
            p_meta = parts_meta.get(str(pid), {}) if isinstance(parts_meta.get(str(pid)), dict) else {}
            pure_mode = str(p_meta.get("pure_scan_mode", "adaptive"))
            tmp_txt = os.path.join(tmp_dir, fname)
            write_layer_txt(tmp_txt, active_vecs, global_cfg=global_cfg, min_spot_dwell_s=min_dwell, pure_scan_mode=pure_mode)
            pre_rep = audit_single_layer_file(
                tmp_txt, min_spot_dwell_s=min_dwell, cx_mm=float(p_meta.get("cx_mm", 0.0)),
                cy_mm=float(p_meta.get("cy_mm", 0.0)), bp_hx_mm=bp_hx, bp_hy_mm=bp_hy, pure_scan_mode=pure_mode,
            )
            if not pre_rep.passed:
                stage_errors.extend(pre_rep.errors)
            staged.append((txt_path, csv_path if (has_csv and refresh_csvs) else None, vectors, active_vecs, min_dwell, pure_mode, pid, lyr))

    if stage_errors:
        failed_rep = AuditReport(passed=False, errors=stage_errors, warnings=warnings)
        return {"project_dir": abs_proj, "total_hits": 0, "updated_files": [], "warnings": warnings, "audit_report": failed_rep}

    updated_files, layer_updates = [], []
    for txt_path, csv_path_opt, vectors, active_vecs, min_dwell, pure_mode, pid, lyr in staged:
        write_layer_txt(txt_path, active_vecs, global_cfg=global_cfg, min_spot_dwell_s=min_dwell, pure_scan_mode=pure_mode)
        if csv_path_opt:
            export_layer_vectors_csv(csv_path_opt, vectors, time_decimals=global_cfg.time_decimal_places)
        updated_files.append(txt_path)
        layer_updates.append(summarize_layer_vectors(pid, lyr, vectors, active_vecs))

    refresh_manifest_layer_summaries(abs_proj, layer_updates)
    audit_report = audit_project_directory(
        abs_proj, global_cfg.base_plate_x_mm, global_cfg.base_plate_y_mm,
        min_spot_dwell_by_part=min_dwell_map, write_report=False,
    )
    if warnings:
        audit_report.warnings.extend(warnings)
    vis_dir = os.path.join(laser1_dir, "VisualOutput")
    audit_report.report_path = _write_audit_reports(
        abs_proj, vis_dir, audit_report.passed, audit_report.checked_files, audit_report.total_vectors,
        audit_report.line_vectors, audit_report.spot_vectors, audit_report.errors, audit_report.warnings,
    )
    return {"project_dir": abs_proj, "total_hits": total_hits, "updated_files": updated_files, "warnings": warnings, "audit_report": audit_report}
