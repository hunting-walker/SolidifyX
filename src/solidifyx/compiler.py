"""湖大 PBF-LB 机器文件协议编译器（流式写盘）与上机前自动协议审计器（`audit`）。

功能职责：
    1. 写出根目录 `layer_setting.txt`、`laser1/laser_1_position.txt` 及辅助 `VisualOutput` 元数据；
    2. 执行单层 8 列轨迹文件 `laser_1_part_{i}_layer_{j}.txt` 的分列精度序列化（坐标 `%.3f`、
       功率 `%.3f`、线速 `%.3f`、点熔驻留与等待时间默认 `%.6f`）与空层安全占位保护；
    3. 提供独立上机前自动审计器 `audit_project_directory()`，逐项核查：
       - 全局总层数、层厚列表长度、`position.txt` 最大终止层三者一致性；
       - 每个零件 `[layer_number_start, layer_number_end]` 闭区间内层文件连续完备无缺失；
       - 全量 8 列数值有限非负、坐标严格 3 位小数、零点/线判别歧义、`spot_dwell >= Min_spot_dwell > 0`；
       - 还原到基板全局坐标 `(cx, cy)` 后所有轨迹均不越出成形基板边界。
"""

from __future__ import annotations

import json
import math
import os
import re
from typing import Dict, List, Optional, Sequence, Tuple

from .layout import PartPlacement
from .manifest import write_project_manifest
from .models import (
    AuditReport,
    DEFAULT_TIME_DECIMALS,
    GlobalConfig,
    LAYER_SETTING_WAIT_AFTER_KEY,
    PartConfig,
    SUSPICIOUS_DWELL_MAX_S,
    ScanVector,
)

_LAYER_FILE_RE = re.compile(r"^laser_1_part_(\d+)_layer_(\d+)\.txt$")


def _expand_to_length(values: Sequence[float], length: int) -> List[float]:
    """将标量或等长列表展开至 `total_layer_number` 长度。"""
    vals = [float(v) for v in values]
    target = max(int(length), 1)
    if len(vals) == 1:
        return vals * target
    if len(vals) < target:
        return vals + [vals[-1]] * (target - len(vals))
    return vals[:target]


def _format_int_csv(values: Sequence[float], length: int) -> str:
    """格式化整型逗号分隔序列（用于 `layer_thickness (um)` 等字段）。"""
    return ", ".join(str(int(round(v))) for v in _expand_to_length(values, length))


def _format_wait_csv(values: Sequence[float], length: int) -> str:
    """格式化层间等待时间逗号分隔序列（兼容整数与小数秒）。"""
    out: List[str] = []
    for v in _expand_to_length(values, length):
        if abs(v - round(v)) < 1e-9:
            out.append(str(int(round(v))))
        else:
            out.append(f"{v:g}")
    return ", ".join(out)


def write_global_and_position_files(
    project_dir: str,
    global_cfg: GlobalConfig,
    part_configs: Sequence[PartConfig],
    placements: Sequence[PartPlacement],
    effective_thickness_um: Sequence[float],
) -> Tuple[str, str]:
    """写出 `layer_setting.txt`、`laser_1_position.txt` 及可视化侧边 JSON。

    返回：
        `(project_dir, laser1_dir)`。
    """
    laser1_dir = os.path.join(project_dir, "laser1")
    vis_dir = os.path.join(laser1_dir, "VisualOutput")
    os.makedirs(laser1_dir, exist_ok=True)
    os.makedirs(vis_dir, exist_ok=True)

    expected_ids = list(range(1, len(placements) + 1))
    actual_ids = [p.part_id for p in placements]
    if actual_ids != expected_ids:
        raise ValueError(
            f"placements part_id 序列 {actual_ids} 不符合协议要求：必须从 1 起连续递增 {expected_ids}。"
        )

    total_layers = max((p.layer_end for p in placements), default=0)

    ls_entries = [
        ("switch_laser1 (0->off, 1->on)", "1"),
        ("switch_laser2 (0->off, 1->on)", "0"),
        ("total_layer_number", str(total_layers)),
        ("layer_thickness (um)", _format_int_csv(effective_thickness_um, total_layers)),
        (
            "wait_time_before_melt_laser1 (second)",
            _format_wait_csv(global_cfg.wait_before_layer_s, total_layers),
        ),
        ("wait_time_before_melt_laser2 (second)", "0"),
        (
            LAYER_SETTING_WAIT_AFTER_KEY,
            _format_wait_csv(global_cfg.wait_after_layer_s, total_layers),
        ),
    ]
    with open(os.path.join(project_dir, "layer_setting.txt"), "w", encoding="utf-8") as f:
        f.write("\n\n".join(f"{k}\n{v}" for k, v in ls_entries))

    pos_entries = [
        ("part_number", str(len(placements))),
        ("part_position_x (mm)", ", ".join(f"{p.global_cx_mm:.3f}" for p in placements)),
        ("part_position_y (mm)", ", ".join(f"{p.global_cy_mm:.3f}" for p in placements)),
        ("layer_number_start", ", ".join(str(p.layer_start) for p in placements)),
        ("layer_number_end", ", ".join(str(p.layer_end) for p in placements)),
    ]
    with open(os.path.join(laser1_dir, "laser_1_position.txt"), "w", encoding="utf-8") as f:
        f.write("\n\n".join(f"{k}\n{v}" for k, v in pos_entries))

    sidecar = {
        "base_plate_x_mm": global_cfg.base_plate_x_mm,
        "base_plate_y_mm": global_cfg.base_plate_y_mm,
        "time_decimal_places": global_cfg.time_decimal_places,
        "empty_layer_policy": global_cfg.empty_layer_policy,
        "visualize_max_dpi": global_cfg.visualize_max_dpi,
        "parts": {
            str(pl.part_id): {
                "part_id": pl.part_id,
                "cx_mm": round(pl.global_cx_mm, 3),
                "cy_mm": round(pl.global_cy_mm, 3),
                "layer_start": pl.layer_start,
                "layer_end": pl.layer_end,
                "geometry_source": cfg.geometry_source,
                "min_spot_dwell_s": cfg.min_spot_dwell_s,
            }
            for cfg, pl in zip(part_configs, placements)
        },
    }
    with open(os.path.join(vis_dir, "laser_1_visualization_params.json"), "w", encoding="utf-8") as f:
        json.dump(sidecar, f, indent=2, ensure_ascii=False)

    return project_dir, laser1_dir


def write_layer_txt(
    fpath: str,
    vectors: Sequence[ScanVector],
    global_cfg: GlobalConfig,
    min_spot_dwell_s: float = 0.000050,
) -> int:
    """将单层 `ScanVector` 序列按分列协议精度写出至 `.txt` 文件。

    空层保护：
        若本层有效向量为空：
        - 当 `empty_layer_policy == "placeholder"` 时，写入一条零功率安全点熔占位指令，
          避免倍福 PLC 因文件缺失或空文件报错；
        - 当 `empty_layer_policy == "error"` 时直接抛出 `ValueError`。

    返回：
        实际写入的指令行数。
    """
    active_vecs = [v for v in vectors if v.enabled]
    if not active_vecs:
        if global_cfg.empty_layer_policy == "error":
            raise ValueError(f"文件 '{fpath}' 无任何有效指令且 Empty_layer_policy='error'。")
        safe_dwell = max(min_spot_dwell_s, 10.0 ** (-global_cfg.time_decimal_places))
        active_vecs = [
            ScanVector(
                x1=0.0,
                y1=0.0,
                x2=0.0,
                y2=0.0,
                power_w=0.0,
                speed_or_dwell=safe_dwell,
                before_wait_s=0.0,
                after_wait_s=0.0,
                is_spot=True,
                zone="core",
                vec_id=1,
                exec_order=1,
            )
        ]

    lines = [
        vec.format_protocol_line(
            time_decimals=global_cfg.time_decimal_places,
            min_spot_dwell_s=min_spot_dwell_s,
        )
        for vec in active_vecs
    ]
    os.makedirs(os.path.dirname(os.path.abspath(fpath)), exist_ok=True)
    with open(fpath, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return len(lines)


def _parse_kv_blocks(txt_path: str) -> Dict[str, str]:
    """解析 `layer_setting.txt` 与 `laser_1_position.txt` 中的“键名行\\n值行”文本块。"""
    with open(txt_path, "r", encoding="utf-8") as f:
        lines = [ln.strip() for ln in f.read().splitlines() if ln.strip()]
    out: Dict[str, str] = {}
    for i in range(0, len(lines) - 1, 2):
        out[lines[i]] = lines[i + 1]
    return out


def _has_at_most_decimals(token: str, max_decimals: int) -> bool:
    """检查数值字符串的小数位数是否不超过协议指定精度（如坐标列精确至 0.001）。"""
    if "." not in token:
        return True
    frac = token.split(".", 1)[1]
    return len(frac) <= max_decimals


def audit_single_layer_file(
    txt_path: str,
    min_spot_dwell_s: float = 0.000050,
    cx_mm: float = 0.0,
    cy_mm: float = 0.0,
    bp_hx_mm: Optional[float] = None,
    bp_hy_mm: Optional[float] = None,
) -> AuditReport:
    """对单层 8 列机器 `.txt` 指令文件执行全项协议规范审计（独立单文件与全目录通用）。"""
    errors: List[str] = []
    warnings: List[str] = []
    fname = os.path.basename(txt_path)
    if not os.path.exists(txt_path):
        errors.append(f"缺少轨迹文件 '{fname}'。")
        return AuditReport(passed=False, errors=errors, warnings=warnings)

    with open(txt_path, "r", encoding="utf-8") as f:
        raw_lines = [ln.strip() for ln in f if ln.strip()]
    if not raw_lines:
        errors.append(f"'{fname}' 内容为空（无有效指令或安全占位行）。")
        return AuditReport(passed=False, errors=errors, warnings=warnings, checked_files=1)

    total_vectors = spot_vectors = line_vectors = 0
    for line_no, line in enumerate(raw_lines, start=1):
        toks = line.split()
        if len(toks) != 8:
            errors.append(f"{fname}:{line_no} 列数为 {len(toks)}，协议要求严格 8 列。")
            continue
        try:
            vals = [float(t) for t in toks]
        except ValueError:
            errors.append(f"{fname}:{line_no} 存在非数字字符。")
            continue
        if not all(math.isfinite(v) for v in vals):
            errors.append(f"{fname}:{line_no} 存在 NaN 或 Inf。")
            continue
        for c_idx in range(4):
            if not _has_at_most_decimals(toks[c_idx], 3):
                errors.append(f"{fname}:{line_no} 第 {c_idx + 1} 列坐标 '{toks[c_idx]}' 超过 0.001 mm 精度。")

        x1, y1, x2, y2, pwr, col6, bw, aw = vals
        if pwr < 0.0 or col6 <= 0.0 or bw < 0.0 or aw < 0.0:
            errors.append(f"{fname}:{line_no} 第 5~8 列出现非法非正或负物理量。")

        is_spot = (round(x1, 3) == round(x2, 3)) and (round(y1, 3) == round(y2, 3))
        total_vectors += 1
        if is_spot:
            spot_vectors += 1
            if col6 < min_spot_dwell_s - 1e-9:
                errors.append(
                    f"{fname}:{line_no} 点熔驻留时间 {col6:.6f} s 低于下限 {min_spot_dwell_s:.6f} s（或被截断为 0）。"
                )
            if pwr > 0.0 and col6 > SUSPICIOUS_DWELL_MAX_S:
                errors.append(
                    f"{fname}:{line_no} 点熔驻留时间高达 {col6:.3f} s（功率 {pwr:.1f} W），"
                    "疑似线扫向量量化坍缩后误将扫描速度当作驻留时间！"
                )
        else:
            line_vectors += 1

        if bp_hx_mm is not None and bp_hy_mm is not None:
            if (
                abs(x1 + cx_mm) > bp_hx_mm + 1e-3
                or abs(x2 + cx_mm) > bp_hx_mm + 1e-3
                or abs(y1 + cy_mm) > bp_hy_mm + 1e-3
                or abs(y2 + cy_mm) > bp_hy_mm + 1e-3
            ):
                errors.append(f"{fname}:{line_no} 全局坐标超出基板 ±({bp_hx_mm:.2f}, {bp_hy_mm:.2f}) mm 范围。")

    return AuditReport(
        passed=len(errors) == 0,
        errors=errors,
        warnings=warnings,
        checked_files=1,
        total_vectors=total_vectors,
        spot_vectors=spot_vectors,
        line_vectors=line_vectors,
    )


def audit_project_directory(
    project_dir: str,
    base_plate_x_mm: Optional[float] = None,
    base_plate_y_mm: Optional[float] = None,
    min_spot_dwell_s: float = 0.000050,
    write_report: bool = True,
    min_spot_dwell_by_part: Optional[Dict[int, float]] = None,
) -> AuditReport:
    """对已生成的湖大机器文件工程目录执行全套上机前协议审计。

    参数：
        project_dir: 工程根目录（内含 `layer_setting.txt` 与 `laser1/`）。
        base_plate_x_mm: 可选基板 X 尺寸（mm）；若为空则尝试从可视化 sidecar 读取。
        base_plate_y_mm: 可选基板 Y 尺寸（mm）。
        min_spot_dwell_s: 最小点熔驻留时间下限（s）。
        write_report: 是否把审计结果写入 `laser1/VisualOutput/audit_report.json`。

    返回：
        `AuditReport` 对象，包含通过状态、错误清单、警告清单与指令统计。
    """
    errors: List[str] = []
    warnings: List[str] = []

    manifest_path = os.path.join(project_dir, "manifest.json")
    ls_path = os.path.join(project_dir, "layer_setting.txt")
    laser1_dir = os.path.join(project_dir, "laser1")
    pos_path = os.path.join(laser1_dir, "laser_1_position.txt")
    vis_dir = os.path.join(laser1_dir, "VisualOutput")
    sidecar_path = os.path.join(vis_dir, "laser_1_visualization_params.json")

    if not os.path.exists(ls_path):
        errors.append("缺少根目录 layer_setting.txt。")
        return AuditReport(passed=False, errors=errors, warnings=warnings)
    if not os.path.exists(pos_path):
        errors.append("缺少 laser1/laser_1_position.txt。")
        return AuditReport(passed=False, errors=errors, warnings=warnings)

    # 优先读取根目录 manifest.json，缺失时回退兼容 VisualOutput sidecar
    sidecar: Dict = {}
    meta_cand = manifest_path if os.path.exists(manifest_path) else sidecar_path
    if os.path.exists(meta_cand):
        try:
            with open(meta_cand, "r", encoding="utf-8") as f:
                sidecar = json.load(f)
        except Exception:
            sidecar = {}
    if base_plate_x_mm is None:
        base_plate_x_mm = sidecar.get("base_plate_x_mm")
    if base_plate_y_mm is None:
        base_plate_y_mm = sidecar.get("base_plate_y_mm")

    ls_kv = _parse_kv_blocks(ls_path)
    pos_kv = _parse_kv_blocks(pos_path)

    try:
        total_layers = int(float(ls_kv["total_layer_number"]))
    except Exception:
        errors.append("layer_setting.txt 中 total_layer_number 缺失或非整数。")
        total_layers = 0

    thickness_tokens = [t.strip() for t in ls_kv.get("layer_thickness (um)", "").split(",") if t.strip()]
    if total_layers <= 0 or len(thickness_tokens) != total_layers:
        errors.append(
            f"layer_thickness (um) 长度 ({len(thickness_tokens)}) 与 total_layer_number ({total_layers}) 不一致。"
        )

    try:
        part_num = int(float(pos_kv["part_number"]))
        px_list = [float(x.strip()) for x in pos_kv["part_position_x (mm)"].split(",") if x.strip()]
        py_list = [float(x.strip()) for x in pos_kv["part_position_y (mm)"].split(",") if x.strip()]
        ls_list = [int(float(x.strip())) for x in pos_kv["layer_number_start"].split(",") if x.strip()]
        le_list = [int(float(x.strip())) for x in pos_kv["layer_number_end"].split(",") if x.strip()]
    except Exception as exc:
        errors.append(f"laser_1_position.txt 解析失败: {exc}")
        return AuditReport(passed=False, errors=errors, warnings=warnings)

    if not (len(px_list) == len(py_list) == len(ls_list) == len(le_list) == part_num):
        errors.append("laser_1_position.txt 中各零件属性列表长度与 part_number 不一致。")

    if le_list and max(le_list) != total_layers:
        errors.append(
            f"laser_1_position.txt 最大结束层 ({max(le_list)}) 不等于 total_layer_number ({total_layers})。"
        )

    checked_files = 0
    total_vectors = 0
    spot_vectors = 0
    line_vectors = 0

    bp_hx = float(base_plate_x_mm) / 2.0 if base_plate_x_mm else None
    bp_hy = float(base_plate_y_mm) / 2.0 if base_plate_y_mm else None

    part_meta_map = sidecar.get("parts", {})
    for idx in range(min(part_num, len(ls_list))):
        pid = idx + 1
        cx, cy = px_list[idx], py_list[idx]
        l_start, l_end = ls_list[idx], le_list[idx]
        part_min_dwell = float(
            (min_spot_dwell_by_part or {}).get(
                pid,
                part_meta_map.get(str(pid), {}).get("min_spot_dwell_s", min_spot_dwell_s),
            )
        )

        if l_start < 1 or l_end < l_start:
            errors.append(f"Part {pid} 层区间非法: [{l_start}, {l_end}]。")
            continue

        for lyr in range(l_start, l_end + 1):
            fname = f"laser_1_part_{pid}_layer_{lyr}.txt"
            fpath = os.path.join(laser1_dir, fname)
            if not os.path.exists(fpath):
                errors.append(f"缺少连续层文件 '{fname}'（会触发设备读盘断层报错）。")
                continue
            layer_rep = audit_single_layer_file(
                fpath, min_spot_dwell_s=part_min_dwell, cx_mm=cx, cy_mm=cy, bp_hx_mm=bp_hx, bp_hy_mm=bp_hy
            )
            checked_files += layer_rep.checked_files
            total_vectors += layer_rep.total_vectors
            spot_vectors += layer_rep.spot_vectors
            line_vectors += layer_rep.line_vectors
            errors.extend(layer_rep.errors)
            warnings.extend(layer_rep.warnings)

    passed = len(errors) == 0
    report_path: Optional[str] = None
    if write_report:
        payload = {
            "passed": passed,
            "checked_files": checked_files,
            "total_vectors": total_vectors,
            "line_vectors": line_vectors,
            "spot_vectors": spot_vectors,
            "errors": errors,
            "warnings": warnings,
        }
        report_path = os.path.join(project_dir, "audit_report.json")
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
        if os.path.isdir(vis_dir):
            with open(os.path.join(vis_dir, "audit_report.json"), "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2, ensure_ascii=False)

    return AuditReport(
        passed=passed,
        errors=errors,
        warnings=warnings,
        checked_files=checked_files,
        total_vectors=total_vectors,
        spot_vectors=spot_vectors,
        line_vectors=line_vectors,
        report_path=report_path,
    )
