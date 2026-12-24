"""湖大 PBF-LB 机器文件协议独立审计器（`audit_single_layer_file` / `audit_project_directory`）。"""

from __future__ import annotations

import json
import math
import os
import re
from typing import Dict, List, Optional, Sequence

from ..utils.io_utils import atomic_write_json
from ..models import (
    AuditReport,
    LAYER_SETTING_WAIT_AFTER_KEY,
    SUSPICIOUS_DWELL_MAX_S,
)

_LAYER_FILE_RE = re.compile(r"^laser_1_part_(\d+)_layer_(\d+)\.txt$")


def _parse_kv_blocks(txt_path: str) -> Dict[str, str]:
    """解析 `layer_setting.txt` 与 `laser_1_position.txt` 中的“键名行\\n值行”文本块。"""
    with open(txt_path, "r", encoding="utf-8") as f:
        lines = [ln.strip() for ln in f.read().splitlines() if ln.strip()]
    out: Dict[str, str] = {}
    for i in range(0, len(lines) - 1, 2):
        out[lines[i]] = lines[i + 1]
    return out


_FIXED_DECIMAL_RE = re.compile(r"^-?\d+(?:\.\d+)?$")


def _has_at_most_decimals(token: str, max_decimals: int) -> bool:
    """检查数值字符串是否为定点十进制且小数位数不超过协议指定精度（拒绝负零与科学计数法）。"""
    if not token or not token.isascii() or not _FIXED_DECIMAL_RE.match(token):
        return False
    if token.startswith("-"):
        stripped = token[1:]
        if stripped and all(ch in "0." for ch in stripped):
            return False
    if "." not in token:
        return True
    frac = token.split(".", 1)[1]
    return len(frac) <= max_decimals


def _parse_strict_int(token: str) -> int:
    """严格解析 ASCII 十进制整数（拒绝小数、科学计数法及空白外字符）。"""
    s = str(token).strip()
    if not s or not s.isascii() or not re.fullmatch(r"[+-]?\d+", s):
        raise ValueError(f"非严格十进制整数: '{token}'")
    return int(s)


def _write_audit_reports(
    project_dir: str,
    vis_dir: str,
    passed: bool,
    checked_files: int,
    total_vectors: int,
    line_vectors: int,
    spot_vectors: int,
    errors: Sequence[str],
    warnings: Sequence[str],
) -> str:
    """原子写出工程根目录（及已存在 `VisualOutput/`）的 `audit_report.json`。"""
    payload = {
        "passed": passed,
        "checked_files": checked_files,
        "total_vectors": total_vectors,
        "line_vectors": line_vectors,
        "spot_vectors": spot_vectors,
        "errors": list(errors),
        "warnings": list(warnings),
    }
    report_path = os.path.join(project_dir, "audit_report.json")
    atomic_write_json(report_path, payload)
    if os.path.isdir(vis_dir):
        atomic_write_json(os.path.join(vis_dir, "audit_report.json"), payload)
    return report_path


def audit_single_layer_file(
    txt_path: str,
    min_spot_dwell_s: float = 0.000050,
    cx_mm: float = 0.0,
    cy_mm: float = 0.0,
    bp_hx_mm: Optional[float] = None,
    bp_hy_mm: Optional[float] = None,
    pure_scan_mode: Optional[str] = None,
    time_decimal_places: int = 6,
) -> AuditReport:
    """对单层 8 列机器 `.txt` 指令文件执行全项协议规范审计（独立单文件与全目录通用）。"""
    t_dec = int(time_decimal_places) if isinstance(time_decimal_places, int) and not isinstance(time_decimal_places, bool) and 3 <= time_decimal_places <= 6 else 6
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
                errors.append(f"{fname}:{line_no} 第 {c_idx + 1} 列坐标 '{toks[c_idx]}' 非定点或超过 0.001 mm 精度/含负零。")
        if not _has_at_most_decimals(toks[4], 3):
            errors.append(f"{fname}:{line_no} 第 5 列功率 '{toks[4]}' 非定点、含负零或超过 3 位小数。")
        for c_idx in (6, 7):
            if not _has_at_most_decimals(toks[c_idx], t_dec):
                errors.append(f"{fname}:{line_no} 第 {c_idx + 1} 列等待 '{toks[c_idx]}' 非定点、含负零或超过 {t_dec} 位小数。")

        x1, y1, x2, y2, pwr, col6, bw, aw = vals
        if pwr < 0.0 or col6 <= 0.0 or bw < 0.0 or aw < 0.0:
            errors.append(f"{fname}:{line_no} 第 5~8 列出现非法非正或负物理量。")

        is_spot = (round(x1, 3) == round(x2, 3)) and (round(y1, 3) == round(y2, 3))
        total_vectors += 1
        if is_spot:
            spot_vectors += 1
            if not _has_at_most_decimals(toks[5], t_dec):
                errors.append(f"{fname}:{line_no} 第 6 列驻留 '{toks[5]}' 非定点、含负零或超过 {t_dec} 位小数。")
            if pure_scan_mode == "full_line":
                errors.append(f"{fname}:{line_no} 处于 full_line 模式却存在点熔指令！")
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
            if not _has_at_most_decimals(toks[5], 3):
                errors.append(f"{fname}:{line_no} 第 6 列速度 '{toks[5]}' 非定点、含负零或超过 3 位小数。")
            if pure_scan_mode == "full_spot":
                errors.append(f"{fname}:{line_no} 处于 full_spot 模式却存在线扫指令！")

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
    override_min_spot_dwell_s: Optional[float] = None,
) -> AuditReport:
    """对已生成的湖大机器文件工程目录执行全套上机前协议审计。

    参数：
        project_dir: 工程根目录（内含 `layer_setting.txt` 与 `laser1/`）。
        base_plate_x_mm: 可选基板 X 尺寸（mm）；若为空则尝试从可视化 sidecar 读取。
        base_plate_y_mm: 可选基板 Y 尺寸（mm）。
        min_spot_dwell_s: 最小点熔驻留时间下限（s）。
        write_report: 是否把审计结果写入 `audit_report.json`。
        override_min_spot_dwell_s: 显式覆盖所有零件的点熔最小驻留时间下限（s）。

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

    def _finish_early() -> AuditReport:
        rep_path = (
            _write_audit_reports(project_dir, vis_dir, False, 0, 0, 0, 0, errors, warnings)
            if write_report and os.path.isdir(project_dir)
            else None
        )
        return AuditReport(passed=False, errors=errors, warnings=warnings, report_path=rep_path)

    if not os.path.exists(ls_path):
        errors.append("缺少根目录 layer_setting.txt。")
        return _finish_early()
    if not os.path.exists(pos_path):
        errors.append("缺少 laser1/laser_1_position.txt。")
        return _finish_early()

    sidecar: Dict = {}
    meta_cand = manifest_path if os.path.exists(manifest_path) else sidecar_path
    if os.path.exists(meta_cand):
        try:
            with open(meta_cand, "r", encoding="utf-8") as f:
                sidecar = json.load(f)
            if not isinstance(sidecar, dict):
                raise ValueError("元数据 JSON 根节点不是对象")
        except Exception as exc:
            errors.append(f"工程元数据文件 '{os.path.basename(meta_cand)}' 损坏或无法解析: {exc}")
            sidecar = {}
    if base_plate_x_mm is None:
        base_plate_x_mm = sidecar.get("base_plate_x_mm")
    if base_plate_y_mm is None:
        base_plate_y_mm = sidecar.get("base_plate_y_mm")

    time_dec = 6
    raw_td = sidecar.get("time_decimal_places")
    if raw_td is not None:
        if isinstance(raw_td, bool) or not isinstance(raw_td, (int, float)) or not math.isfinite(float(raw_td)) or int(raw_td) != float(raw_td) or not (3 <= int(raw_td) <= 6):
            errors.append(f"元数据 time_decimal_places='{raw_td}' 非法（必须为 3~6 的整数）。")
        else:
            time_dec = int(raw_td)

    if override_min_spot_dwell_s is not None:
        try:
            ov_dwell = float(override_min_spot_dwell_s)
            if not math.isfinite(ov_dwell) or ov_dwell < 0.0:
                raise ValueError("must be finite and >= 0")
        except (TypeError, ValueError):
            errors.append(f"override_min_spot_dwell_s 非法: {override_min_spot_dwell_s!r}")
            override_min_spot_dwell_s = None

    ls_kv = _parse_kv_blocks(ls_path)
    pos_kv = _parse_kv_blocks(pos_path)

    try:
        total_layers = _parse_strict_int(ls_kv["total_layer_number"])
    except Exception:
        errors.append("layer_setting.txt 中 total_layer_number 缺失或非严格整数。")
        total_layers = 0

    thickness_tokens = [t.strip() for t in ls_kv.get("layer_thickness (um)", "").split(",") if t.strip()]
    if total_layers <= 0 or len(thickness_tokens) != total_layers:
        errors.append(
            f"layer_thickness (um) 长度 ({len(thickness_tokens)}) 与 total_layer_number ({total_layers}) 不一致。"
        )
    else:
        for t_tok in thickness_tokens:
            try:
                if not math.isfinite(float(t_tok)) or float(t_tok) <= 0.0:
                    errors.append(f"layer_thickness (um) 含非法非正层厚 '{t_tok}'。")
                    break
            except ValueError:
                errors.append(f"layer_thickness (um) 含非数值层厚 '{t_tok}'。")
                break

    for wait_key in ("wait_time_before_melt_laser1 (second)", LAYER_SETTING_WAIT_AFTER_KEY):
        wait_tokens = [t.strip() for t in ls_kv.get(wait_key, "").split(",") if t.strip()]
        if total_layers > 0 and len(wait_tokens) != total_layers:
            errors.append(
                f"layer_setting.txt 中 '{wait_key}' 长度 ({len(wait_tokens)}) 与 total_layer_number ({total_layers}) 不一致。"
            )
        else:
            for w_tok in wait_tokens:
                try:
                    w_val = float(w_tok)
                    if not math.isfinite(w_val) or w_val < 0.0:
                        errors.append(f"layer_setting.txt '{wait_key}' 含非法负值或非有限值 '{w_tok}'。")
                        break
                except ValueError:
                    errors.append(f"layer_setting.txt '{wait_key}' 含非数字 '{w_tok}'。")
                    break

    try:
        part_num = _parse_strict_int(pos_kv["part_number"])
        px_list = [float(x.strip()) for x in pos_kv["part_position_x (mm)"].split(",") if x.strip()]
        py_list = [float(x.strip()) for x in pos_kv["part_position_y (mm)"].split(",") if x.strip()]
        ls_list = [_parse_strict_int(x) for x in pos_kv["layer_number_start"].split(",") if x.strip()]
        le_list = [_parse_strict_int(x) for x in pos_kv["layer_number_end"].split(",") if x.strip()]
    except Exception as exc:
        errors.append(f"laser_1_position.txt 解析失败: {exc}")
        return _finish_early()
    if part_num < 1:
        errors.append(f"laser_1_position.txt 中 part_number={part_num} 必须 >= 1。")
    if not all(math.isfinite(v) for v in px_list + py_list):
        errors.append("laser_1_position.txt 中零件坐标包含 NaN 或 Inf。")
        return _finish_early()

    if not (len(px_list) == len(py_list) == len(ls_list) == len(le_list) == part_num):
        errors.append("laser_1_position.txt 中各零件属性列表长度与 part_number 不一致。")

    if le_list and max(le_list) != total_layers:
        errors.append(
            f"laser_1_position.txt 最大结束层 ({max(le_list)}) 不等于 total_layer_number ({total_layers})。"
        )

    checked_files = total_vectors = spot_vectors = line_vectors = 0

    bp_hx: Optional[float] = None
    bp_hy: Optional[float] = None
    if base_plate_x_mm is not None and base_plate_y_mm is not None:
        try:
            bpx = float(base_plate_x_mm)
            bpy = float(base_plate_y_mm)
            if not math.isfinite(bpx) or not math.isfinite(bpy) or bpx <= 0.0 or bpy <= 0.0:
                raise ValueError("must be finite and > 0")
            bp_hx = bpx / 2.0
            bp_hy = bpy / 2.0
        except (TypeError, ValueError):
            errors.append(
                f"基板尺寸非法: ({base_plate_x_mm}, {base_plate_y_mm}) mm 必须均为有限正数。"
            )

    raw_parts_meta = sidecar.get("parts", {})
    if raw_parts_meta is None:
        part_meta_map: Dict = {}
    elif not isinstance(raw_parts_meta, dict):
        errors.append("元数据 parts 字段必须为对象字典。")
        part_meta_map = {}
    else:
        part_meta_map = raw_parts_meta
    part_count = min(part_num, len(px_list), len(py_list), len(ls_list), len(le_list))
    for idx in range(part_count):
        pid = idx + 1
        cx, cy = px_list[idx], py_list[idx]
        l_start, l_end = ls_list[idx], le_list[idx]
        raw_pm = part_meta_map.get(str(pid), {})
        if not isinstance(raw_pm, dict):
            errors.append(f"元数据 parts['{pid}'] 必须为对象字典。")
            p_meta: Dict = {}
        else:
            p_meta = raw_pm
        raw_part_dwell = (
            override_min_spot_dwell_s
            if override_min_spot_dwell_s is not None
            else (min_spot_dwell_by_part or {}).get(pid, p_meta.get("min_spot_dwell_s", min_spot_dwell_s))
        )
        try:
            part_min_dwell = float(raw_part_dwell)
            if not math.isfinite(part_min_dwell) or part_min_dwell < 0.0:
                raise ValueError("invalid dwell")
        except (TypeError, ValueError):
            errors.append(f"Part {pid} min_spot_dwell_s 非法: {raw_part_dwell!r}，已回退默认校验阈值。")
            part_min_dwell = float(min_spot_dwell_s)
        part_pure_mode = p_meta.get("pure_scan_mode")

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
                fpath,
                min_spot_dwell_s=part_min_dwell,
                cx_mm=cx,
                cy_mm=cy,
                bp_hx_mm=bp_hx,
                bp_hy_mm=bp_hy,
                pure_scan_mode=part_pure_mode,
                time_decimal_places=time_dec,
            )
            checked_files += layer_rep.checked_files
            total_vectors += layer_rep.total_vectors
            spot_vectors += layer_rep.spot_vectors
            line_vectors += layer_rep.line_vectors
            errors.extend(layer_rep.errors)
            warnings.extend(layer_rep.warnings)

    # 反向排查 laser1/ 下超出有效零件/层闭区间的孤儿轨迹文件，防止误上机读取旧层
    expected_layer_files = {
        f"laser_1_part_{idx + 1}_layer_{lyr}.txt"
        for idx in range(part_count)
        if ls_list[idx] >= 1 and le_list[idx] >= ls_list[idx]
        for lyr in range(ls_list[idx], le_list[idx] + 1)
    }
    if os.path.isdir(laser1_dir):
        for entry in sorted(os.listdir(laser1_dir)):
            if _LAYER_FILE_RE.match(entry) and entry not in expected_layer_files:
                errors.append(f"发现超出有效零件/层区间的孤儿轨迹文件 '{entry}'。")

    passed = len(errors) == 0
    report_path = (
        _write_audit_reports(
            project_dir,
            vis_dir,
            passed,
            checked_files,
            total_vectors,
            line_vectors,
            spot_vectors,
            errors,
            warnings,
        )
        if write_report
        else None
    )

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


__all__ = [
    "_LAYER_FILE_RE",
    "_has_at_most_decimals",
    "_parse_kv_blocks",
    "_write_audit_reports",
    "audit_project_directory",
    "audit_single_layer_file",
]
