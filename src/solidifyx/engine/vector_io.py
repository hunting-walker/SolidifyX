"""两阶段可编辑轨迹表（`_vectors.csv`）导出、回编解析与机器 TXT 逆向反解模块。

功能职责：
    1. **Stage 1（导出可编辑轨迹表）**：将规划好的单层 `ScanVector` 序列导出为 UTF-8-BOM
       编码的 `EditableVectors/part_{i}_layer_{j}_vectors.csv`（Excel 直接打开无中文乱码），
       包含语义编号、启用开关、方向翻转、工艺参数及只读几何参考列；
    2. **Stage 2（安全回编读取）**：解析科研人员修改后的 `_vectors.csv`，剔除 `enabled=0` 行、
       按 `exec_order` 重排执行序，并对 `reverse_dir=1` 的线扫向量执行精确起终点交换；
    3. **既有 TXT 逆向反解**：将已生成的 8 列机器 `.txt` 反解为 `ScanVector` 列表，
       供直接转为 `_vectors.csv` 或在 GUI 中精调。

安全边界说明：
    仅开放修改工艺 4 列（`power_w`, `speed_or_dwell`, `before_wait_s`, `after_wait_s`）与
    执行控制 3 列（`enabled`, `reverse_dir`, `exec_order`）；几何起终点仅允许通过 `reverse_dir` 对调。
"""

from __future__ import annotations

import csv
import json
import math
import os
import re
import tempfile
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .compiler import audit_project_directory, audit_single_layer_file, write_layer_txt
from ..utils.io_utils import atomic_write_csv_rows, atomic_write_json
from ..utils.tx_utils import FileRollbackGuard
from ..models import (
    AuditReport,
    COORD_DECIMALS,
    DEFAULT_TIME_DECIMALS,
    GlobalConfig,
    POWER_DECIMALS,
    SPEED_DECIMALS,
    ScanVector,
    ZoneType,
    quantize_coord_mm,
)

_TXT_LAYER_RE = re.compile(r"^laser_1_part_(\d+)_layer_(\d+)\.txt$")
_CSV_LAYER_RE = re.compile(r"^part_(\d+)_layer_(\d+)_vectors\.csv$")

VECTOR_CSV_COLUMNS: List[str] = [
    "vec_id",
    "exec_order",
    "enabled",
    "reverse_dir",
    "zone",
    "is_spot",
    "x1_mm",
    "y1_mm",
    "x2_mm",
    "y2_mm",
    "length_mm",
    "angle_deg",
    "power_w",
    "speed_or_dwell",
    "before_wait_s",
    "after_wait_s",
    "island_id",
    "round_id",
]

_VALID_ZONES = {"contour", "core", "downskin", "upskin", "thinwall", "support"}


# === 数值清洗与工程元数据汇总 ===


def _parse_bool_flag(raw: str, default: bool = True) -> bool:
    """将 CSV 中的 1/0/true/false/yes/no 解析为布尔值。"""
    s = raw.strip().lower()
    if s in ("1", "true", "yes", "y", "√"):
        return True
    if s in ("0", "false", "no", "n", ""):
        return False if s else default
    raise ValueError(f"非法布尔开关值 '{raw}'，请使用 1 或 0。")


def _clean_coord(val: float, field_name: str = "coord") -> float:
    """校验有限性、按 0.001 mm 量化并消除 `-0.0` 符号噪声。"""
    fval = float(val)
    if not math.isfinite(fval):
        raise ValueError(f"非法非有限浮点值 {field_name}={val!r}")
    q = quantize_coord_mm(fval)
    return 0.0 if abs(q) < 5e-4 else q


def _check_finite(val: float, field_name: str) -> float:
    """校验浮点参数为有限数值（拒绝 NaN / Inf），失败时抛出带字段名的 `ValueError`。"""
    fval = float(val)
    if not math.isfinite(fval):
        raise ValueError(f"非法非有限浮点值 {field_name}={val!r}")
    return fval


def summarize_layer_vectors(
    part_id: int,
    layer_num: int,
    layer_vectors: Sequence[ScanVector],
    active_txt_vectors: Sequence[ScanVector],
) -> Dict[str, Any]:
    """统计单层向量条数、分区分布与局部坐标包围盒，供写入或增量刷新 `manifest.json`。"""
    zone_counts: Dict[str, int] = {}
    spot_count = 0
    for v in active_txt_vectors:
        zone_counts[v.zone] = zone_counts.get(v.zone, 0) + 1
        if v.is_spot:
            spot_count += 1
    if active_txt_vectors:
        xs = [c for v in active_txt_vectors for c in (v.x1, v.x2)]
        ys = [c for v in active_txt_vectors for c in (v.y1, v.y2)]
        bbox = [round(min(xs), 3), round(min(ys), 3), round(max(xs), 3), round(max(ys), 3)]
    else:
        bbox = [0.0, 0.0, 0.0, 0.0]
    return {
        "part_id": part_id,
        "layer_num": layer_num,
        "total_vectors": len(layer_vectors),
        "active_vectors": len(active_txt_vectors),
        "line_vectors": len(active_txt_vectors) - spot_count,
        "spot_vectors": spot_count,
        "zone_counts": zone_counts,
        "local_bounds_mm": bbox,
    }


def load_project_meta_dict(project_dir: str) -> Dict[str, Any]:
    """读取工程根目录 `manifest.json`。"""
    abs_proj = os.path.abspath(project_dir)
    manifest_path = os.path.join(abs_proj, "manifest.json")
    if not os.path.exists(manifest_path):
        return {}
    with open(manifest_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data if isinstance(data, dict) else {}


def refresh_manifest_layer_summaries(
    project_dir: str,
    updates: Sequence[Dict[str, Any]],
    exported_vector_csvs: Optional[Sequence[str]] = None,
) -> None:
    """原子更新 `manifest.json` 中受 Stage 2 修改影响的单层汇总条目（保留原有 `zone_counts` 并合并导出 CSV 列表）。"""
    if not updates and not exported_vector_csvs:
        return
    manifest_path = os.path.join(os.path.abspath(project_dir), "manifest.json")
    if not os.path.exists(manifest_path):
        return
    with open(manifest_path, "r", encoding="utf-8") as f:
        manifest = json.load(f)
    if not isinstance(manifest, dict):
        return
    by_key: Dict[Tuple[int, int], Dict[str, Any]] = {}
    for item in manifest.get("layers", []):
        if isinstance(item, dict) and "part_id" in item and "layer_num" in item:
            by_key[(int(item["part_id"]), int(item["layer_num"]))] = item
    for upd in updates:
        key = (int(upd["part_id"]), int(upd["layer_num"]))
        prev = by_key.get(key)
        # 若本次回编仅源自纯 8 列 .txt（缺失语义 CSV），保留旧 manifest 的 zone_counts 以免分区统计退化为全 core
        if prev and upd.get("_preserve_zone_counts_if_fallback") and prev.get("zone_counts"):
            merged = dict(upd)
            merged.pop("_preserve_zone_counts_if_fallback", None)
            merged["zone_counts"] = dict(prev["zone_counts"])
            by_key[key] = merged
        else:
            cleaned = dict(upd)
            cleaned.pop("_preserve_zone_counts_if_fallback", None)
            by_key[key] = cleaned
    manifest["layers"] = [by_key[k] for k in sorted(by_key.keys())]
    # 按大小写不敏感路径合并去重，并统一以相对工程根目录路径持久化
    if exported_vector_csvs:
        abs_proj = os.path.abspath(project_dir)
        existing_abs = [
            os.path.abspath(p) if os.path.isabs(p) else os.path.abspath(os.path.join(abs_proj, p))
            for p in manifest.get("exported_vector_csvs", []) if isinstance(p, str) and p.strip()
        ]
        seen = {os.path.normcase(p) for p in existing_abs}
        for cp in exported_vector_csvs:
            ap = os.path.abspath(cp) if os.path.isabs(cp) else os.path.abspath(os.path.join(abs_proj, cp))
            if os.path.normcase(ap) not in seen:
                seen.add(os.path.normcase(ap))
                existing_abs.append(ap)
        manifest["exported_vector_csvs"] = sorted(os.path.relpath(p, abs_proj) for p in existing_abs)
    atomic_write_json(manifest_path, manifest)


# === 可编辑 CSV 导出/回编与机器 TXT 反解 ===


def _clean_float(val: float, decimals: int, field_name: str) -> str:
    """按定点小数位格式化非坐标数值并消除 `-0.000` 负零输出。"""
    fv = _check_finite(val, field_name)
    if abs(fv) <= 0.5 * (10.0 ** (-decimals)):
        fv = 0.0
    out = f"{fv:.{decimals}f}"
    return out[1:] if out.startswith("-") and all(c in "0." for c in out[1:]) else out


def export_layer_vectors_csv(
    csv_path: str,
    vectors: Sequence[ScanVector],
    time_decimals: int = DEFAULT_TIME_DECIMALS,
    *,
    atomic: bool = True,
) -> str:
    """将单层 `ScanVector` 序列原子导出为可编辑轨迹 CSV（Stage 1）。"""
    abs_path = os.path.abspath(csv_path)
    rows: List[List[Any]] = [VECTOR_CSV_COLUMNS]
    for idx, vec in enumerate(vectors, start=1):
        vid = vec.vec_id if vec.vec_id > 0 else idx
        order = vec.exec_order if vec.exec_order > 0 else idx
        col6 = _clean_float(vec.speed_or_dwell, time_decimals if vec.is_spot else SPEED_DECIMALS, "speed_or_dwell")
        rows.append([
            vid, order, 1 if vec.enabled else 0, 1 if vec.reverse_dir else 0,
            vec.zone, 1 if vec.is_spot else 0,
            f"{_clean_coord(vec.x1, 'x1'):.{COORD_DECIMALS}f}",
            f"{_clean_coord(vec.y1, 'y1'):.{COORD_DECIMALS}f}",
            f"{_clean_coord(vec.x2, 'x2'):.{COORD_DECIMALS}f}",
            f"{_clean_coord(vec.y2, 'y2'):.{COORD_DECIMALS}f}",
            _clean_float(vec.length_mm, 4, "length_mm"),
            _clean_float(vec.angle_deg, 2, "angle_deg"),
            _clean_float(vec.power_w, POWER_DECIMALS, "power_w"), col6,
            _clean_float(vec.before_wait_s, time_decimals, "before_wait_s"),
            _clean_float(vec.after_wait_s, time_decimals, "after_wait_s"),
            vec.island_id, vec.round_id,
        ])
    if atomic:
        return atomic_write_csv_rows(abs_path, rows)
    parent = os.path.dirname(abs_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    try:
        with open(abs_path, "w", encoding="utf-8-sig", newline="") as f:
            csv.writer(f).writerows(rows)
    except Exception:
        try:
            if os.path.exists(abs_path):
                os.remove(abs_path)
        except OSError:
            pass
        raise
    return abs_path


def load_edited_vectors_csv(
    csv_path: str,
    keep_disabled: bool = False,
) -> List[ScanVector]:
    """读取用户修改后的 `_vectors.csv`，执行启用过滤、排序与方向兑现（Stage 2）。

    参数：
        csv_path: 已编辑的 `_vectors.csv` 文件路径。
        keep_disabled: 为 `True` 时保留 `enabled=0` 行与原始 `reverse_dir` 标志（供 GUI/规则引擎无损编辑）。

    返回：
        按 `exec_order` 排好序的 `ScanVector` 列表。
    """
    if not os.path.exists(csv_path):
        raise FileNotFoundError(f"找不到可编辑轨迹 CSV: {csv_path}")

    loaded: List[ScanVector] = []
    sort_keys: List[Tuple[float, int, ScanVector]] = []
    with open(csv_path, "r", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames:
            raise ValueError(f"轨迹 CSV '{csv_path}' 为空或缺少表头。")

        required = {
            "exec_order", "enabled", "reverse_dir", "is_spot",
            "x1_mm", "y1_mm", "x2_mm", "y2_mm",
            "power_w", "speed_or_dwell", "before_wait_s", "after_wait_s",
        }
        missing = required - set(reader.fieldnames)
        if missing:
            raise ValueError(f"轨迹 CSV '{csv_path}' 缺少必需列: {sorted(missing)}")

        for row_idx, row in enumerate(reader, start=1):
            if any(row.get(col) is None for col in required):
                raise ValueError(f"轨迹 CSV '{csv_path}' 第 {row_idx} 行存在缺失列。")
            enabled = _parse_bool_flag(row["enabled"], default=True)
            if not enabled and not keep_disabled:
                continue

            is_spot = _parse_bool_flag(row["is_spot"], default=False)
            reverse_dir = _parse_bool_flag(row["reverse_dir"], default=False)
            raw_zone = (row.get("zone") or "core").strip().lower()
            zone: ZoneType = raw_zone if raw_zone in _VALID_ZONES else "core"  # type: ignore[assignment]

            raw_order = _check_finite(float(row["exec_order"]), "exec_order")
            vid = int(float(row.get("vec_id") or row_idx))
            vec = ScanVector(
                x1=_clean_coord(float(row["x1_mm"]), "x1_mm"),
                y1=_clean_coord(float(row["y1_mm"]), "y1_mm"),
                x2=_clean_coord(float(row["x2_mm"]), "x2_mm"),
                y2=_clean_coord(float(row["y2_mm"]), "y2_mm"),
                power_w=_check_finite(float(row["power_w"]), "power_w"),
                speed_or_dwell=_check_finite(float(row["speed_or_dwell"]), "speed_or_dwell"),
                before_wait_s=_check_finite(float(row["before_wait_s"]), "before_wait_s"),
                after_wait_s=_check_finite(float(row["after_wait_s"]), "after_wait_s"),
                is_spot=is_spot,
                zone=zone,
                vec_id=vid,
                exec_order=int(round(raw_order)),
                enabled=enabled,
                reverse_dir=reverse_dir,
                island_id=int(float(row.get("island_id") or 0)),
                round_id=int(float(row.get("round_id") or 0)),
            )
            # keep_disabled=True 保留原始 reverse_dir 供交互编辑无损往返；回编编译态直接对调端点
            sort_keys.append((raw_order, vid, vec if keep_disabled else vec.with_applied_direction()))

    sort_keys.sort(key=lambda item: (item[0], item[1]))
    loaded = [item[2] for item in sort_keys]
    for seq_idx, vec in enumerate(loaded, start=1):
        vec.exec_order = seq_idx
    return loaded


def import_machine_txt_to_vectors(txt_path: str) -> List[ScanVector]:
    """将已生成的湖大 8 列机器 `.txt` 逆向反解为 `ScanVector` 列表。

    说明：
        依据协议第 1~4 列在 0.001 mm 精度下的起终点是否重合自动判定 `is_spot`。
    """
    if not os.path.exists(txt_path):
        raise FileNotFoundError(f"找不到机器轨迹文件: {txt_path}")

    vectors: List[ScanVector] = []
    with open(txt_path, "r", encoding="utf-8") as f:
        for line_no, raw_line in enumerate(f, start=1):
            s = raw_line.strip()
            if not s:
                continue
            parts = s.split()
            if len(parts) != 8:
                raise ValueError(
                    f"机器文件 '{txt_path}' 第 {line_no} 行有 {len(parts)} 列，协议要求严格 8 列。"
                )
            x1 = _clean_coord(float(parts[0]), "x1")
            y1 = _clean_coord(float(parts[1]), "y1")
            x2 = _clean_coord(float(parts[2]), "x2")
            y2 = _clean_coord(float(parts[3]), "y2")
            is_spot = (round(x1, 3) == round(x2, 3)) and (round(y1, 3) == round(y2, 3))
            vectors.append(ScanVector(
                x1=x1, y1=y1, x2=x2, y2=y2,
                power_w=_check_finite(float(parts[4]), "power_w"),
                speed_or_dwell=_check_finite(float(parts[5]), "speed_or_dwell"),
                before_wait_s=_check_finite(float(parts[6]), "before_wait_s"),
                after_wait_s=_check_finite(float(parts[7]), "after_wait_s"),
                is_spot=is_spot, zone="core", vec_id=line_no, exec_order=line_no,
            ))
    return vectors


# === 工程元数据扫描与暂存预审计写回 ===


def scan_project_metadata(project_dir: str) -> Tuple[GlobalConfig, Dict[int, float], Dict[int, List[int]]]:
    """扫描已编译工程的侧边配置、每零件最小驻留及 `{part_id: [layers]}` 索引表。"""
    abs_proj = os.path.abspath(project_dir)
    laser1_dir = os.path.join(abs_proj, "laser1")
    if not os.path.isdir(laser1_dir):
        raise FileNotFoundError(f"找不到 laser1 子目录: {laser1_dir}")

    gcfg = GlobalConfig()
    min_dwell_by_part: Dict[int, float] = {}
    sc = load_project_meta_dict(abs_proj)
    if sc:
        gcfg = GlobalConfig(
            base_plate_x_mm=float(sc["base_plate_x_mm"] if sc.get("base_plate_x_mm") is not None else 100.0),
            base_plate_y_mm=float(sc["base_plate_y_mm"] if sc.get("base_plate_y_mm") is not None else 100.0),
            time_decimal_places=int(sc["time_decimal_places"] if sc.get("time_decimal_places") is not None else DEFAULT_TIME_DECIMALS),
            empty_layer_policy=sc["empty_layer_policy"] if sc.get("empty_layer_policy") is not None else "placeholder",
            visualize_max_dpi=int(sc["visualize_max_dpi"] if sc.get("visualize_max_dpi") is not None else 300),
        )
        min_dwell_by_part = {
            int(k): float(v.get("min_spot_dwell_s", 0.000050))
            for k, v in sc.get("parts", {}).items()
            if isinstance(v, dict)
        }

    layers_by_part: Dict[int, List[int]] = {}
    for fname in sorted(os.listdir(laser1_dir)):
        m = _TXT_LAYER_RE.match(fname)
        if m:
            layers_by_part.setdefault(int(m.group(1)), []).append(int(m.group(2)))
    for pid in layers_by_part:
        layers_by_part[pid].sort()
    return gcfg, min_dwell_by_part, layers_by_part


def detect_project_context_from_file(abs_p: str) -> Optional[Tuple[str, Optional[int], Optional[int]]]:
    """检测独立文件路径是否隶属某个标准工程目录，若是则返回 `(proj_root, pid, lyr)`。"""
    bname = os.path.basename(abs_p)
    parent_dir = os.path.dirname(abs_p)
    grand_dir = os.path.dirname(parent_dir)
    if os.path.basename(parent_dir) == "EditableVectors" and os.path.exists(os.path.join(grand_dir, "layer_setting.txt")):
        m = _CSV_LAYER_RE.match(bname)
        return grand_dir, (int(m.group(1)) if m else None), (int(m.group(2)) if m else None)
    elif os.path.basename(parent_dir) == "laser1" and os.path.exists(os.path.join(grand_dir, "layer_setting.txt")):
        m = _TXT_LAYER_RE.match(bname)
        return grand_dir, (int(m.group(1)) if m else None), (int(m.group(2)) if m else None)
    return None


def save_and_audit_editor_layer(
    project_dir: str,
    standalone_mode: bool,
    standalone_txt_path: str,
    standalone_csv_path: str,
    vectors: Sequence[ScanVector],
    global_cfg: GlobalConfig,
    min_dwell_by_part: Dict[int, float],
    part_id: int,
    layer_num: int,
) -> AuditReport:
    """智能双模式回写机器 `.txt`、同步 `_vectors.csv` 并执行暂存预审计保护（未过审绝不覆盖原文件）。"""
    ordered = sorted([v for v in vectors if v.enabled], key=lambda item: (item.exec_order, item.vec_id))
    active = [v.with_applied_direction() for v in ordered]
    if standalone_mode:
        # 两阶段安全写回：先在临时目录预审单层协议，全部通过后再由 FileRollbackGuard 事务性覆写原文件
        with tempfile.TemporaryDirectory(prefix="sfx_stage_") as tmp_dir:
            tmp_txt = os.path.join(tmp_dir, os.path.basename(standalone_txt_path) or "layer.txt")
            write_layer_txt(tmp_txt, active, global_cfg=global_cfg, min_spot_dwell_s=0.000050)
            pre_rep = audit_single_layer_file(tmp_txt, min_spot_dwell_s=0.000050)
            if not pre_rep.passed:
                return pre_rep
        with FileRollbackGuard("standalone_edit") as guard:
            guard.backup(standalone_txt_path)
            if standalone_csv_path:
                guard.backup(standalone_csv_path)
            write_layer_txt(standalone_txt_path, active, global_cfg=global_cfg, min_spot_dwell_s=0.000050)
            if standalone_csv_path:
                export_layer_vectors_csv(standalone_csv_path, vectors, time_decimals=global_cfg.time_decimal_places)
            rep = audit_single_layer_file(standalone_txt_path, min_spot_dwell_s=0.000050)
            if rep.passed:
                guard.commit()
            return rep

    if not project_dir:
        raise ValueError("尚未加载工程或单层文件。")
    txt_path = os.path.join(project_dir, "laser1", f"laser_1_part_{part_id}_layer_{layer_num}.txt")
    csv_path = os.path.join(project_dir, "EditableVectors", f"part_{part_id}_layer_{layer_num}_vectors.csv")
    min_dwell = min_dwell_by_part.get(part_id, 0.000050)

    meta = load_project_meta_dict(project_dir)
    p_meta = meta.get("parts", {}).get(str(part_id), {}) if isinstance(meta.get("parts"), dict) else {}
    cx_mm = float(p_meta.get("cx_mm", 0.0))
    cy_mm = float(p_meta.get("cy_mm", 0.0))
    pure_mode = str(p_meta.get("pure_scan_mode", "adaptive"))
    bp_hx = (float(global_cfg.base_plate_x_mm) / 2.0) if global_cfg.base_plate_x_mm > 0 else None
    bp_hy = (float(global_cfg.base_plate_y_mm) / 2.0) if global_cfg.base_plate_y_mm > 0 else None

    # 两阶段安全写回：先在临时目录预审单层协议，全部通过后再由 FileRollbackGuard 事务性覆写原文件
    with tempfile.TemporaryDirectory(prefix="sfx_stage_") as tmp_dir:
        tmp_txt = os.path.join(tmp_dir, os.path.basename(txt_path))
        write_layer_txt(
            tmp_txt,
            active,
            global_cfg=global_cfg,
            min_spot_dwell_s=min_dwell,
            pure_scan_mode=pure_mode,
        )
        pre_rep = audit_single_layer_file(
            tmp_txt,
            min_spot_dwell_s=min_dwell,
            cx_mm=cx_mm,
            cy_mm=cy_mm,
            bp_hx_mm=bp_hx,
            bp_hy_mm=bp_hy,
            pure_scan_mode=pure_mode,
        )
        if not pre_rep.passed:
            return pre_rep

    abs_proj = os.path.abspath(project_dir)
    audit_paths = [
        os.path.join(abs_proj, "manifest.json"),
        os.path.join(abs_proj, "audit_report.json"),
    ]
    with FileRollbackGuard("project_edit") as guard:
        guard.backup(txt_path)
        if os.path.exists(csv_path):
            guard.backup(csv_path)
        for ap in audit_paths:
            if os.path.exists(ap):
                guard.backup(ap)
        write_layer_txt(
            txt_path, active, global_cfg=global_cfg,
            min_spot_dwell_s=min_dwell, pure_scan_mode=pure_mode,
        )
        if os.path.exists(csv_path):
            export_layer_vectors_csv(csv_path, vectors, time_decimals=global_cfg.time_decimal_places)
        refresh_manifest_layer_summaries(
            project_dir,
            [summarize_layer_vectors(part_id, layer_num, vectors, active)],
        )
        rep = audit_project_directory(
            project_dir, global_cfg.base_plate_x_mm, global_cfg.base_plate_y_mm,
            min_spot_dwell_s=min_dwell, min_spot_dwell_by_part=min_dwell_by_part,
        )
        if rep.passed:
            guard.commit()
        return rep
