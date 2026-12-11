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
import os
import re
from typing import Dict, List, Optional, Sequence, Tuple

from .compiler import audit_project_directory, audit_single_layer_file, write_layer_txt
from .models import (
    AuditReport,
    COORD_DECIMALS,
    DEFAULT_TIME_DECIMALS,
    GlobalConfig,
    POWER_DECIMALS,
    SPEED_DECIMALS,
    ScanVector,
    ZoneType,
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


def _parse_bool_flag(raw: str, default: bool = True) -> bool:
    """将 CSV 中的 1/0/true/false/yes/no 解析为布尔值。"""
    s = raw.strip().lower()
    if s in ("1", "true", "yes", "y", "√"):
        return True
    if s in ("0", "false", "no", "n", ""):
        return False if s else default
    raise ValueError(f"非法布尔开关值 '{raw}'，请使用 1 或 0。")


def export_layer_vectors_csv(
    csv_path: str,
    vectors: Sequence[ScanVector],
    time_decimals: int = DEFAULT_TIME_DECIMALS,
) -> str:
    """将单层 `ScanVector` 序列导出为可编辑轨迹 CSV（Stage 1）。

    参数：
        csv_path: 目标输出 CSV 文件路径（自动创建父目录）。
        vectors: 单层语义扫描向量序列。
        time_decimals: 时间参数列格式化精度（默认 6 位）。

    返回：
        规范化后的导出文件绝对路径。
    """
    abs_path = os.path.abspath(csv_path)
    parent = os.path.dirname(abs_path)
    if parent:
        os.makedirs(parent, exist_ok=True)

    with open(abs_path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(VECTOR_CSV_COLUMNS)
        for idx, vec in enumerate(vectors, start=1):
            vid = vec.vec_id if vec.vec_id > 0 else idx
            order = vec.exec_order if vec.exec_order > 0 else idx
            col6 = (
                f"{vec.speed_or_dwell:.{time_decimals}f}"
                if vec.is_spot
                else f"{vec.speed_or_dwell:.{SPEED_DECIMALS}f}"
            )
            writer.writerow(
                [
                    vid,
                    order,
                    1 if vec.enabled else 0,
                    1 if vec.reverse_dir else 0,
                    vec.zone,
                    1 if vec.is_spot else 0,
                    f"{vec.x1:.{COORD_DECIMALS}f}",
                    f"{vec.y1:.{COORD_DECIMALS}f}",
                    f"{vec.x2:.{COORD_DECIMALS}f}",
                    f"{vec.y2:.{COORD_DECIMALS}f}",
                    f"{vec.length_mm:.4f}",
                    f"{vec.angle_deg:.2f}",
                    f"{vec.power_w:.{POWER_DECIMALS}f}",
                    col6,
                    f"{vec.before_wait_s:.{time_decimals}f}",
                    f"{vec.after_wait_s:.{time_decimals}f}",
                    vec.island_id,
                    vec.round_id,
                ]
            )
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
    with open(csv_path, "r", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames:
            raise ValueError(f"轨迹 CSV '{csv_path}' 为空或缺少表头。")

        required = {
            "exec_order",
            "enabled",
            "reverse_dir",
            "is_spot",
            "x1_mm",
            "y1_mm",
            "x2_mm",
            "y2_mm",
            "power_w",
            "speed_or_dwell",
            "before_wait_s",
            "after_wait_s",
        }
        missing = required - set(reader.fieldnames)
        if missing:
            raise ValueError(f"轨迹 CSV '{csv_path}' 缺少必需列: {sorted(missing)}")

        for row_idx, row in enumerate(reader, start=1):
            enabled = _parse_bool_flag(row["enabled"], default=True)
            if not enabled and not keep_disabled:
                continue

            is_spot = _parse_bool_flag(row["is_spot"], default=False)
            reverse_dir = _parse_bool_flag(row["reverse_dir"], default=False)
            raw_zone = (row.get("zone") or "core").strip().lower()
            zone: ZoneType = raw_zone if raw_zone in _VALID_ZONES else "core"  # type: ignore[assignment]

            vec = ScanVector(
                x1=float(row["x1_mm"]),
                y1=float(row["y1_mm"]),
                x2=float(row["x2_mm"]),
                y2=float(row["y2_mm"]),
                power_w=float(row["power_w"]),
                speed_or_dwell=float(row["speed_or_dwell"]),
                before_wait_s=float(row["before_wait_s"]),
                after_wait_s=float(row["after_wait_s"]),
                is_spot=is_spot,
                zone=zone,
                vec_id=int(float(row.get("vec_id") or row_idx)),
                exec_order=int(float(row["exec_order"])),
                enabled=enabled,
                reverse_dir=reverse_dir,
                island_id=int(float(row.get("island_id") or 0)),
                round_id=int(float(row.get("round_id") or 0)),
            )
            loaded.append(vec if keep_disabled else vec.with_applied_direction())

    loaded.sort(key=lambda v: (v.exec_order, v.vec_id))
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
            if len(parts) < 8:
                raise ValueError(
                    f"机器文件 '{txt_path}' 第 {line_no} 行仅有 {len(parts)} 列，协议要求严格 8 列。"
                )
            x1, y1, x2, y2 = float(parts[0]), float(parts[1]), float(parts[2]), float(parts[3])
            is_spot = (round(x1, 3) == round(x2, 3)) and (round(y1, 3) == round(y2, 3))
            vectors.append(
                ScanVector(
                    x1=x1,
                    y1=y1,
                    x2=x2,
                    y2=y2,
                    power_w=float(parts[4]),
                    speed_or_dwell=float(parts[5]),
                    before_wait_s=float(parts[6]),
                    after_wait_s=float(parts[7]),
                    is_spot=is_spot,
                    zone="core",
                    vec_id=line_no,
                    exec_order=line_no,
                )
            )
    return vectors


def scan_project_metadata(project_dir: str) -> Tuple[GlobalConfig, Dict[int, float], Dict[int, List[int]]]:
    """扫描已编译工程的侧边配置、每零件最小驻留及 `{part_id: [layers]}` 索引表。"""
    abs_proj = os.path.abspath(project_dir)
    laser1_dir = os.path.join(abs_proj, "laser1")
    if not os.path.isdir(laser1_dir):
        raise FileNotFoundError(f"找不到 laser1 子目录: {laser1_dir}")

    gcfg = GlobalConfig()
    min_dwell_by_part: Dict[int, float] = {}
    manifest_path = os.path.join(abs_proj, "manifest.json")
    sidecar = os.path.join(laser1_dir, "VisualOutput", "laser_1_visualization_params.json")
    meta_file = manifest_path if os.path.exists(manifest_path) else sidecar
    if os.path.exists(meta_file):
        with open(meta_file, "r", encoding="utf-8") as f:
            sc = json.load(f)
        gcfg = GlobalConfig(
            base_plate_x_mm=float(sc.get("base_plate_x_mm", 100.0)),
            base_plate_y_mm=float(sc.get("base_plate_y_mm", 100.0)),
            time_decimal_places=int(sc.get("time_decimal_places", DEFAULT_TIME_DECIMALS)),
            empty_layer_policy=sc.get("empty_layer_policy", "placeholder"),
            visualize_max_dpi=int(sc.get("visualize_max_dpi", 300)),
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
    if os.path.basename(parent_dir) == "EditableVectors" and os.path.basename(grand_dir) == "laser1":
        proj_root = os.path.dirname(grand_dir)
        if os.path.exists(os.path.join(proj_root, "layer_setting.txt")):
            m = _CSV_LAYER_RE.match(bname)
            return proj_root, (int(m.group(1)) if m else None), (int(m.group(2)) if m else None)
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
    """智能双模式回写机器 `.txt`、同步 `_vectors.csv` 并执行协议审计。"""
    ordered = sorted([v for v in vectors if v.enabled], key=lambda item: item.exec_order)
    active = [v.with_applied_direction() for v in ordered]
    if standalone_mode:
        write_layer_txt(standalone_txt_path, active, global_cfg=global_cfg, min_spot_dwell_s=0.000050)
        export_layer_vectors_csv(standalone_csv_path, vectors, time_decimals=global_cfg.time_decimal_places)
        return audit_single_layer_file(standalone_txt_path, min_spot_dwell_s=0.000050)

    if not project_dir:
        raise ValueError("尚未加载工程或单层文件。")
    txt_path = os.path.join(project_dir, "laser1", f"laser_1_part_{part_id}_layer_{layer_num}.txt")
    csv_path = os.path.join(project_dir, "laser1", "EditableVectors", f"part_{part_id}_layer_{layer_num}_vectors.csv")
    min_dwell = min_dwell_by_part.get(part_id, 0.000050)
    write_layer_txt(txt_path, active, global_cfg=global_cfg, min_spot_dwell_s=min_dwell)
    if os.path.exists(csv_path):
        export_layer_vectors_csv(csv_path, vectors, time_decimals=global_cfg.time_decimal_places)
    return audit_project_directory(
        project_dir, global_cfg.base_plate_x_mm, global_cfg.base_plate_y_mm,
        min_spot_dwell_s=min_dwell,
        min_spot_dwell_by_part=min_dwell_by_part,
    )
