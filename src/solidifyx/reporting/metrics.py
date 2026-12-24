"""五维定量指标评估与跨构型消融实验（Benchmark）引擎模块。

功能职责：
    1. 对任意已编译完成的 HNU 机器工程目录，按 Section 8.3 五个维度自动定量审计并打分：
       - **维度 1 成形效率**：累计空跳距离 `total_jump_mm`、空跳占比 `jump_ratio_pct`、预估成型总耗时 `estimated_process_time_s`；
       - **维度 2 薄壁与微特征保真**：薄壁轨迹条数、低于阈值 `short_vec_min_len` 碎线比例；
       - **维度 3 能量平稳与热安全性**：线能量密度 `E_l = P/v` 离散系数 CV、热弛豫待时补偿次数与高频回转热点风险数；
       - **维度 4 工程强健性**：全目录机器协议 `audit` 通过状态与错误条数；
       - **维度 5 算法规模与资源开销**：端到端编译耗时（s）与 `tracemalloc` 峰值内存（MB）；
    2. 提供 `run_ablation_benchmark`，在内置标准测试件（`PlanarTopology` / `OverhangBracket` /
       `MultiIslandLattice`，或用户指定 CSV）上自动对比 `BasicLine`（基础平行线扫）、
       `IslandPartition`（棋盘格分区）、`AdaptiveFull`（全自适应优化）及
       `AdaptiveCoreMerge`（全自适应 + 核心区隔层合并）。

安全约定：
    纯无头计算模块，严禁引入 `tkinter` 或阻塞式 GUI 弹窗；可直接嵌入 GUI 后台线程或 CLI 运行。
"""

from __future__ import annotations

import json
import math
import os
import re
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Tuple

from ..engine.compiler import audit_project_directory
from ..utils.io_utils import atomic_write_csv_rows, atomic_write_json
from ..models import AuditReport, ScanVector
from ..planner.optimizer import compute_total_jump_distance_mm
from ..engine.vector_io import import_machine_txt_to_vectors, load_edited_vectors_csv

_TXT_LAYER_RE = re.compile(r"^laser_1_part_(\d+)_layer_(\d+)\.txt$")


@dataclass
class SchemeMetrics:
    """单个测试件在单一规划策略下的五维量化评估结果。"""

    archetype: str
    scheme: str
    part_count: int
    total_layers: int
    total_vectors: int
    line_vectors: int
    spot_vectors: int
    # 维度 1：成形效率
    total_scan_len_mm: float
    total_jump_mm: float
    jump_ratio_pct: float
    estimated_process_time_s: float
    # 维度 2：特征分区与短线保真
    contour_vectors: int
    downskin_vectors: int
    thinwall_vectors: int
    core_layer_compression_ratio: float
    sub_threshold_short_count: int
    sub_threshold_short_ratio_pct: float
    # 维度 3：能量稳定性与热安全性
    energy_cv_pct: float
    thermal_wait_comp_count: int
    short_turn_risk_count: int
    # 维度 4：协议合规校验
    audit_passed: bool
    audit_error_count: int
    # 维度 5：编译性能与资源开销
    wall_time_s: float
    peak_memory_mb: float
    layer_sec_avg: float


def _estimate_vector_exec_time_s(vec: ScanVector) -> float:
    """计算单条扫描指令的理论出光与前后等待总耗时（s）。"""
    melt_s = (
        vec.speed_or_dwell
        if vec.is_spot
        else (vec.length_mm / max(vec.speed_or_dwell, 1e-6))
    )
    return melt_s + vec.before_wait_s + vec.after_wait_s


def evaluate_compiled_project(
    project_dir: str,
    scheme_name: str = "Current",
    archetype_name: str = "Custom",
    wall_time_s: float = 0.0,
    peak_memory_mb: float = 0.0,
    short_vec_min_len_mm: float = 0.05,
    thermal_relax_time_s: float = 0.002,
    jump_speed_estimate_mm_s: float = 2500.0,
    save_outputs: bool = True,
) -> SchemeMetrics:
    """对既定 HNU 机器文件工程目录执行全量五维定量指标统计。

    参数：
        project_dir: 工程根目录（包含 `layer_setting.txt` 与 `laser1/`）。
        scheme_name: 当前策略名称标签（如 `AdaptiveFull`）。
        archetype_name: 测试几何构型标签。
        wall_time_s / peak_memory_mb: 外层计时与内存峰值数据（直接评价既有工程时可为 0）。
        save_outputs: 为 `True` 时在 `VisualOutput/` 下写出 `metrics_report.json` 与 `.csv`。
    """
    abs_proj = os.path.abspath(project_dir)
    laser1_dir = os.path.join(abs_proj, "laser1")
    edit_dir = os.path.join(laser1_dir, "EditableVectors")
    vis_dir = os.path.join(laser1_dir, "VisualOutput")
    manifest_path = os.path.join(abs_proj, "manifest.json")
    sidecar_path = os.path.join(vis_dir, "laser_1_visualization_params.json")

    bp_x, bp_y, min_dwell = 100.0, 100.0, 0.000050
    manifest_data: Dict[str, Any] = {}
    for cand in (manifest_path, sidecar_path):
        if os.path.exists(cand):
            try:
                with open(cand, "r", encoding="utf-8") as f:
                    sc = json.load(f)
                if not isinstance(sc, dict):
                    continue
                if cand == manifest_path:
                    manifest_data = sc
                bp_x = float(sc.get("base_plate_x_mm", 100.0))
                bp_y = float(sc.get("base_plate_y_mm", 100.0))
                dwells = [
                    float(v.get("min_spot_dwell_s", 0.000050))
                    for v in (sc.get("parts") or {}).values()
                    if isinstance(v, dict)
                ]
                if dwells:
                    min_dwell = min(dwells)
                break
            except Exception:
                continue

    manifest_layer_zones: Dict[Tuple[int, int], Dict[str, int]] = {}
    for entry in manifest_data.get("layers", []):
        if isinstance(entry, dict) and "part_id" in entry and "layer_num" in entry:
            zc = entry.get("zone_counts")
            if isinstance(zc, dict):
                manifest_layer_zones[(int(entry["part_id"]), int(entry["layer_num"]))] = {
                    str(k): int(v) for k, v in zc.items()
                }

    audit_rep: AuditReport = audit_project_directory(
        project_dir=abs_proj,
        base_plate_x_mm=bp_x,
        base_plate_y_mm=bp_y,
        min_spot_dwell_s=min_dwell,
        write_report=False,
    )

    layer_files: List[Tuple[int, int, str]] = []
    if os.path.isdir(laser1_dir):
        for fname in sorted(os.listdir(laser1_dir)):
            m = _TXT_LAYER_RE.match(fname)
            if m:
                layer_files.append((int(m.group(1)), int(m.group(2)), os.path.join(laser1_dir, fname)))

    part_ids = {pid for pid, _, _ in layer_files}
    layer_nums = {lyr for _, lyr, _ in layer_files}

    total_vecs = 0
    line_vecs = 0
    spot_vecs = 0
    total_scan_mm = 0.0
    total_jump_mm = 0.0
    total_time_s = 0.0
    contour_cnt = 0
    downskin_cnt = 0
    thinwall_cnt = 0
    core_layers_seen = set()
    semantic_layers_seen = set()
    short_sub_cnt = 0
    wait_comp_cnt = 0
    risk_cnt = 0
    line_energies: List[float] = []

    for pid, lyr, txt_path in layer_files:
        vecs = import_machine_txt_to_vectors(txt_path)
        if not vecs:
            continue

        # 优先从 EditableVectors 读取语义分区；若缺少 CSV 则回退到 manifest.json 逐层分区汇总
        csv_path = os.path.join(edit_dir, f"part_{pid}_layer_{lyr}_vectors.csv")
        if os.path.exists(csv_path):
            semantic_layers_seen.add((pid, lyr))
            sem_vecs = load_edited_vectors_csv(csv_path, keep_disabled=False)
            for sv in sem_vecs:
                if sv.zone == "contour":
                    contour_cnt += 1
                elif sv.zone == "downskin":
                    downskin_cnt += 1
                elif sv.zone == "thinwall":
                    thinwall_cnt += 1
                elif sv.zone == "core":
                    core_layers_seen.add((pid, lyr))
        elif (pid, lyr) in manifest_layer_zones:
            semantic_layers_seen.add((pid, lyr))
            zc = manifest_layer_zones[(pid, lyr)]
            contour_cnt += zc.get("contour", 0)
            downskin_cnt += zc.get("downskin", 0)
            thinwall_cnt += zc.get("thinwall", 0)
            if zc.get("core", 0) > 0:
                core_layers_seen.add((pid, lyr))

        total_vecs += len(vecs)
        jump_layer_mm = compute_total_jump_distance_mm(vecs)
        total_jump_mm += jump_layer_mm
        total_time_s += jump_layer_mm / max(jump_speed_estimate_mm_s, 1.0)

        for idx, v in enumerate(vecs):
            total_time_s += _estimate_vector_exec_time_s(v)
            if v.before_wait_s > 1e-7 or v.after_wait_s > 1e-7:
                wait_comp_cnt += 1
            if v.is_spot:
                spot_vecs += 1
            else:
                line_vecs += 1
                L = v.length_mm
                total_scan_mm += L
                is_empty_placeholder = v.power_w == 0.0 and L <= 0.002
                if is_empty_placeholder:
                    continue
                if L < short_vec_min_len_mm - 1e-6:
                    short_sub_cnt += 1
                line_energies.append(v.power_w / max(v.speed_or_dwell, 1e-6))

                # 维度 3：近距反向折返（间隔 < 0.25mm 且夹角 > 90°）若等效间隔低于热弛豫阈值则记为热点风险
                if idx > 0 and not vecs[idx - 1].is_spot:
                    prev = vecs[idx - 1]
                    _, _, px2, py2 = prev.effective_endpoints()
                    sx, sy, _, _ = v.effective_endpoints()
                    turn_gap = math.hypot(sx - px2, sy - py2)
                    dot = (v.x2 - v.x1) * (prev.x2 - prev.x1) + (v.y2 - v.y1) * (prev.y2 - prev.y1)
                    if turn_gap < 0.25 and dot < 0.0:
                        prev_melt_s = (
                            prev.speed_or_dwell
                            if prev.is_spot
                            else (prev.length_mm / max(prev.speed_or_dwell, 1e-6))
                        )
                        dt_eff = (
                            prev_melt_s
                            + turn_gap / max(jump_speed_estimate_mm_s, 1.0)
                            + max(prev.after_wait_s, 0.0)
                            + max(v.before_wait_s, 0.0)
                        )
                        if dt_eff < thermal_relax_time_s - 1e-7:
                            risk_cnt += 1

    denom_path = total_scan_mm + total_jump_mm
    jump_ratio = (total_jump_mm / denom_path * 100.0) if denom_path > 1e-6 else 0.0
    short_ratio = (short_sub_cnt / line_vecs * 100.0) if line_vecs > 0 else 0.0

    energy_cv = 0.0
    if len(line_energies) > 1:
        mean_e = sum(line_energies) / len(line_energies)
        if mean_e > 1e-9:
            var_e = sum((e - mean_e) ** 2 for e in line_energies) / len(line_energies)
            energy_cv = (math.sqrt(var_e) / mean_e) * 100.0

    n_layers = max(len(layer_nums), 1)
    comp_ratio = (
        round(len(semantic_layers_seen) / max(len(core_layers_seen), 1), 2)
        if (semantic_layers_seen and core_layers_seen)
        else 1.0
    )
    metrics = SchemeMetrics(
        archetype=archetype_name,
        scheme=scheme_name,
        part_count=len(part_ids),
        total_layers=len(layer_nums),
        total_vectors=total_vecs,
        line_vectors=line_vecs,
        spot_vectors=spot_vecs,
        total_scan_len_mm=round(total_scan_mm, 3),
        total_jump_mm=round(total_jump_mm, 3),
        jump_ratio_pct=round(jump_ratio, 2),
        estimated_process_time_s=round(total_time_s, 3),
        contour_vectors=contour_cnt,
        downskin_vectors=downskin_cnt,
        thinwall_vectors=thinwall_cnt,
        core_layer_compression_ratio=comp_ratio,
        sub_threshold_short_count=short_sub_cnt,
        sub_threshold_short_ratio_pct=round(short_ratio, 2),
        energy_cv_pct=round(energy_cv, 2),
        thermal_wait_comp_count=wait_comp_cnt,
        short_turn_risk_count=risk_cnt,
        audit_passed=audit_rep.passed,
        audit_error_count=len(audit_rep.errors),
        wall_time_s=round(wall_time_s, 4),
        peak_memory_mb=round(peak_memory_mb, 3),
        layer_sec_avg=round(wall_time_s / n_layers, 5),
    )

    if save_outputs:
        os.makedirs(vis_dir, exist_ok=True)
        m_dict = asdict(metrics)
        atomic_write_json(os.path.join(vis_dir, "metrics_report.json"), m_dict)
        cols = list(m_dict.keys())
        atomic_write_csv_rows(
            os.path.join(vis_dir, "metrics_report.csv"),
            [cols, [m_dict[c] for c in cols]],
        )

    return metrics


from .benchmark_runner import (  # noqa: E402
    _clone_csv_with_scheme,
    _discover_default_archetypes,
    _write_benchmark_csv,
    run_ablation_benchmark,
)

__all__ = [
    "SchemeMetrics",
    "_clone_csv_with_scheme",
    "_discover_default_archetypes",
    "_write_benchmark_csv",
    "evaluate_compiled_project",
    "run_ablation_benchmark",
]
