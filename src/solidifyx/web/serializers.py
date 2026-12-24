"""SolidifyX v2.0 Web 端本地文件浏览、排布几何序列化与零抽稀分层轨迹读取模块。"""

from __future__ import annotations

import ctypes
import json
import math
import os
import re
import string
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..engine.compiler import _parse_kv_blocks, audit_project_directory
from ..config.csv_parser import parse_csv_config
from ..utils.io_utils import validate_local_path_safe
from ..geometry.layout import preview_layout_from_configs
from ..models import GlobalConfig, PartConfig, ScanVector
from ..planner.optimizer import compute_total_jump_distance_mm
from ..engine.project_replan import check_project_replan_capability
from ..user.user_store import load_user_preferences
from ..engine.vector_io import import_machine_txt_to_vectors, load_edited_vectors_csv
from ..version_info import get_resource_root

# 轨迹分区名称与前端 Compact TypedArray 整型编码的双向映射（须与前端 types.ts 一致）
_TXT_LAYER_RE = re.compile(r"^laser_1_part_(\d+)_layer_(\d+)\.txt$")
ZONE_CODES: Dict[str, int] = {
    "contour": 0,
    "core": 1,
    "downskin": 2,
    "upskin": 3,
    "thinwall": 4,
    "support": 5,
}
CODE_TO_ZONE: List[str] = ["contour", "core", "downskin", "upskin", "thinwall", "support"]


def _is_compiled_project_dir(path: str) -> bool:
    """判断目录是否具备最小已编译工程结构（`layer_setting.txt` 与 `laser1/`）。"""
    return os.path.isfile(os.path.join(path, "layer_setting.txt")) and os.path.isdir(
        os.path.join(path, "laser1")
    )


def _list_windows_drives() -> List[str]:
    """通过 Win32 `GetLogicalDrives` 枚举可用盘符，失败时回退逐字母探测。"""
    try:
        bitmask = ctypes.windll.kernel32.GetLogicalDrives()
        if bitmask:
            return [f"{letter}:\\" for i, letter in enumerate(string.ascii_uppercase) if bitmask & (1 << i)]
    except Exception:
        pass
    return [f"{letter}:\\" for letter in string.ascii_uppercase if os.path.exists(f"{letter}:\\")]


def list_local_fs(target_path: Optional[str] = None) -> Dict[str, Any]:
    """安全浏览本地文件系统目录，返回目录项、`.csv`/`.cli` 文件与已编译工程标识。"""
    cwd = os.path.abspath(os.getcwd())
    res_root = os.path.abspath(get_resource_root())
    bookmarks: List[Dict[str, str]] = [
        {"label": "当前工作目录", "path": cwd},
        {"label": "内置模板与算例", "path": os.path.join(res_root, "templates")},
    ]
    out_cand = os.path.join(cwd, "output")
    if os.path.isdir(out_cand):
        bookmarks.append({"label": "输出工程目录 (output)", "path": out_cand})
    seen_bm = {os.path.normcase(os.path.abspath(b["path"])) for b in bookmarks}
    user_prefs = load_user_preferences()
    for lbl, key in (("默认输出目录", "default_output_dir"), ("上次浏览目录", "last_browse_dir")):
        p_cand = str(user_prefs.get(key) or "").strip()
        if p_cand and os.path.isdir(p_cand):
            norm_c = os.path.normcase(os.path.abspath(p_cand))
            if norm_c not in seen_bm:
                bookmarks.append({"label": lbl, "path": os.path.abspath(p_cand)})
                seen_bm.add(norm_c)

    if os.name == "nt":
        for root_drv in _list_windows_drives():
            bookmarks.append({"label": f"{root_drv[0]}: 盘", "path": root_drv})

    warning = ""
    if target_path and target_path.strip():
        safe_target = validate_local_path_safe(target_path, allow_empty=True)
        abs_target = os.path.abspath(safe_target)
        if os.path.exists(abs_target):
            cur = abs_target
        else:
            cand_parent = os.path.dirname(abs_target)
            cur = cand_parent if os.path.isdir(cand_parent) else cwd
            warning = f"路径不存在，已回退至可用目录: {target_path}"
    else:
        cur = cwd
    if os.path.isfile(cur):
        cur = os.path.dirname(cur)

    parent = os.path.dirname(cur)
    entries: List[Dict[str, Any]] = []
    total_kept = 0
    try:
        with os.scandir(cur) as it:
            raw_items = [e for e in it if not e.name.startswith(".")]
            raw_items.sort(key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()))
            for entry in raw_items:
                is_dir = entry.is_dir(follow_symlinks=False)
                if not is_dir and os.path.splitext(entry.name)[1].lower() not in (".csv", ".cli", ".json", ".txt"):
                    continue
                total_kept += 1
                if len(entries) >= 300:
                    continue
                full_p = os.path.abspath(entry.path)
                if is_dir:
                    entries.append({"name": entry.name, "path": full_p, "kind": "dir", "is_project": _is_compiled_project_dir(full_p)})
                else:
                    # 禁用符号链接跟随读取文件大小，避免悬空/网络链接引发异常或探测泄露
                    try:
                        size_bytes = entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        size_bytes = 0
                    entries.append({
                        "name": entry.name, "path": full_p, "kind": "file",
                        "ext": os.path.splitext(entry.name)[1].lower(), "size_bytes": size_bytes,
                    })
    except (PermissionError, OSError) as exc:
        warning = warning or f"目录读取受限: {exc}"

    return {
        "current_path": cur,
        "parent_path": parent if parent != cur else None,
        "is_current_project": _is_compiled_project_dir(cur),
        "warning": warning,
        "bookmarks": bookmarks,
        "entries": entries,
        "truncated": total_kept > 300,
        "total_entries": total_kept,
    }


def preview_csv_layout(csv_path: str) -> Dict[str, Any]:
    """读取 CSV 配置并转发至 `preview_layout_from_configs` 序列化基板尺寸、轮廓与碰撞状态。"""
    safe_csv = validate_local_path_safe(csv_path, required_exts=(".csv",))
    if not os.path.isfile(safe_csv):
        raise FileNotFoundError(f"未找到配置文件: {csv_path}")
    gcfg, parts = parse_csv_config(safe_csv)
    return preview_layout_from_configs(gcfg, parts, csv_path=safe_csv)


def _recover_manifest_fallback(project_dir: str) -> Dict[str, Any]:
    """兼容打开无 `manifest.json` 的旧版已编译工程目录。"""
    ls_kv = _parse_kv_blocks(os.path.join(project_dir, "layer_setting.txt"))
    pos_kv = _parse_kv_blocks(os.path.join(project_dir, "laser1", "laser_1_position.txt"))
    thicks = [float(t.strip()) for t in ls_kv.get("layer_thickness (um)", "30").split(",") if t.strip()]
    xs = [float(t.strip()) for t in pos_kv.get("part_position_x (mm)", "0").split(",") if t.strip()]
    ys = [float(t.strip()) for t in pos_kv.get("part_position_y (mm)", "0").split(",") if t.strip()]
    lss = [int(float(t.strip())) for t in pos_kv.get("layer_number_start", "1").split(",") if t.strip()]
    les = [int(float(t.strip())) for t in pos_kv.get("layer_number_end", "1").split(",") if t.strip()]
    parts: Dict[str, Any] = {}
    for idx, (x, y, ls, le) in enumerate(zip(xs, ys, lss, les), start=1):
        parts[str(idx)] = {
            "part_id": idx,
            "cx_mm": x,
            "cy_mm": y,
            "layer_start": ls,
            "layer_end": le,
            "geometry_source": "cli",
            "min_spot_dwell_s": 0.000050,
            "global_bounds_mm": [0.0, 0.0, 0.0, 0.0],
        }
    return {
        "schema_version": "2.0-recovered",
        "base_plate_x_mm": 100.0,
        "base_plate_y_mm": 100.0,
        "time_decimal_places": 6,
        "total_layers": max(les, default=1),
        "layer_thickness_um": thicks or [30.0],
        "parts": parts,
        "layers": [],
    }


def load_project_manifest_light(project_dir: str) -> Dict[str, Any]:
    """轻量读取工程 `manifest.json` 与物理层 Z 映射，不执行 `laser1/` 全量目录扫描。"""
    abs_proj = os.path.abspath(validate_local_path_safe(project_dir))
    if not _is_compiled_project_dir(abs_proj):
        raise FileNotFoundError(f"目录 '{abs_proj}' 不是有效的 SolidifyX 工程目录（缺少 layer_setting.txt 或 laser1/）。")

    manifest_path = os.path.join(abs_proj, "manifest.json")
    if os.path.isfile(manifest_path):
        with open(manifest_path, "r", encoding="utf-8") as f:
            manifest = json.load(f)
        if not isinstance(manifest, dict):
            raise ValueError("工程 manifest.json 根节点必须为 JSON 对象。")
    else:
        manifest = _recover_manifest_fallback(abs_proj)

    thicks = manifest.get("layer_thickness_um", []) or [30.0]
    total_layers = int(manifest.get("total_layers", len(thicks)))
    # 防御损坏或手工篡改的超大 total_layers 导致下方层号映射循环耗尽内存
    if not (1 <= total_layers <= 200_000):
        raise ValueError(f"工程 total_layers={total_layers} 超出合法范围 [1, 200000]。")
    layer_z_mm: Dict[str, float] = {}
    cum_z = 0.0
    for lyr in range(1, max(total_layers, 1) + 1):
        dz_um = float(thicks[min(lyr - 1, len(thicks) - 1)])
        cum_z += dz_um / 1000.0
        layer_z_mm[str(lyr)] = round(cum_z, 4)

    return {
        "project_dir": abs_proj,
        "manifest": manifest,
        "layer_z_mm": layer_z_mm,
    }


def open_project_summary(project_dir: str) -> Dict[str, Any]:
    """打开已编译工程目录并返回 `manifest`、物理层 Z 映射与最新 `audit_report`。"""
    light = load_project_manifest_light(project_dir)
    abs_proj = light["project_dir"]
    manifest = light["manifest"]
    layer_z_mm = light["layer_z_mm"]

    audit_path = os.path.join(abs_proj, "audit_report.json")
    audit: Optional[Dict[str, Any]] = None
    if os.path.isfile(audit_path):
        try:
            with open(audit_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                audit = loaded
        except (OSError, json.JSONDecodeError):
            audit = None
    if audit is None:
        rep = audit_project_directory(
            abs_proj,
            base_plate_x_mm=float(manifest.get("base_plate_x_mm", 100.0)),
            base_plate_y_mm=float(manifest.get("base_plate_y_mm", 100.0)),
            write_report=False,
        )
        audit = {
            "passed": rep.passed,
            "checked_files": rep.checked_files,
            "total_vectors": rep.total_vectors,
            "line_vectors": rep.line_vectors,
            "spot_vectors": rep.spot_vectors,
            "errors": rep.errors,
            "warnings": rep.warnings,
        }

    laser1_dir = os.path.join(abs_proj, "laser1")
    edit_dir = os.path.join(laser1_dir, "EditableVectors")
    available_layers_by_part: Dict[str, List[int]] = {}
    editable_csv_layers: Dict[str, List[int]] = {}
    for fname in sorted(os.listdir(laser1_dir)):
        m = _TXT_LAYER_RE.match(fname)
        if not m:
            continue
        pid, lyr = m.group(1), int(m.group(2))
        available_layers_by_part.setdefault(pid, []).append(lyr)
        if os.path.isfile(os.path.join(edit_dir, f"part_{pid}_layer_{lyr}_vectors.csv")):
            editable_csv_layers.setdefault(pid, []).append(lyr)
    for pid_k in available_layers_by_part:
        available_layers_by_part[pid_k].sort()
    for pid_k in editable_csv_layers:
        editable_csv_layers[pid_k].sort()

    supports_replan, replan_reason = check_project_replan_capability(abs_proj)
    return {
        "project_dir": abs_proj,
        "project_name": os.path.basename(abs_proj),
        "manifest": manifest,
        "audit_report": audit,
        "layer_z_mm": layer_z_mm,
        "available_layers_by_part": available_layers_by_part,
        "editable_csv_layers": editable_csv_layers,
        "supports_region_replan": supports_replan,
        "replan_unavailable_reason": replan_reason,
    }


def _read_single_layer_vectors(
    project_dir: str,
    part_id: int,
    layer_num: int,
    include_disabled: bool = False,
) -> Tuple[List[ScanVector], str]:
    """优先读取 `_vectors.csv` 保留完整分区与拓扑标签；缺失时无损回退读取 `.txt`。"""
    laser1_dir = os.path.join(project_dir, "laser1")
    csv_path = os.path.join(laser1_dir, "EditableVectors", f"part_{part_id}_layer_{layer_num}_vectors.csv")
    if os.path.isfile(csv_path):
        return load_edited_vectors_csv(csv_path, keep_disabled=include_disabled), "csv"
    txt_path = os.path.join(laser1_dir, f"laser_1_part_{part_id}_layer_{layer_num}.txt")
    if not os.path.isfile(txt_path):
        return [], "missing"
    return import_machine_txt_to_vectors(txt_path), "txt"


def load_compact_layers(
    project_dir: str,
    part_ids: Sequence[int],
    layers: Sequence[int],
    include_disabled: bool = False,
    summary: Optional[Dict[str, Any]] = None,
    lower_contour_only: bool = False,
    active_layer: Optional[int] = None,
) -> Dict[str, Any]:
    """读取并序列化零抽稀紧凑分层轨迹包（TypedArray 友好，保留完整几何与工艺参数）。"""
    proj_meta = summary if summary is not None else load_project_manifest_light(project_dir)
    manifest = proj_meta["manifest"]
    parts_meta = manifest.get("parts", {})
    layer_z_map = proj_meta["layer_z_mm"]
    eff_active = active_layer if active_layer is not None else (max(layers) if (lower_contour_only and layers) else None)

    slices: List[Dict[str, Any]] = []
    zone_counts: Dict[str, int] = {z: 0 for z in CODE_TO_ZONE}
    total_lines = 0
    total_spots = 0
    total_disabled = 0
    total_jump_mm = 0.0
    p_min, p_max = float("inf"), float("-inf")
    spd_min, spd_max = float("inf"), float("-inf")
    dw_min, dw_max = float("inf"), float("-inf")

    for pid in part_ids:
        pmeta = parts_meta.get(str(pid), {})
        cx = float(pmeta.get("cx_mm", 0.0))
        cy = float(pmeta.get("cy_mm", 0.0))
        for lyr in layers:
            vecs, source = _read_single_layer_vectors(
                proj_meta["project_dir"], pid, lyr, include_disabled=include_disabled
            )
            if lower_contour_only and eff_active is not None and lyr != eff_active and source == "csv":
                vecs = [v for v in vecs if v.zone in ("contour", "support")]
            if not vecs:
                continue
            z_mm = float(layer_z_map.get(str(lyr), round(lyr * 0.030, 4)))
            coords: List[float] = []
            params: List[float] = []
            meta: List[int] = []
            flags: List[int] = []

            for v in vecs:
                x1, y1, x2, y2 = v.effective_endpoints()
                coords.extend([round(x1, 4), round(y1, 4), round(x2, 4), round(y2, 4)])
                params.extend([
                    round(float(v.power_w), 3),
                    round(float(v.speed_or_dwell), 6),
                    round(float(v.before_wait_s), 6),
                    round(float(v.after_wait_s), 6),
                ])
                z_code = ZONE_CODES.get(v.zone, 1)
                meta.extend([
                    int(v.vec_id),
                    int(v.exec_order),
                    z_code,
                    1 if v.is_spot else 0,
                    int(v.island_id),
                    int(v.round_id),
                ])
                flags.append((1 if v.enabled else 0) | (2 if v.reverse_dir else 0))

                if not v.enabled:
                    total_disabled += 1
                    continue

                zone_counts[CODE_TO_ZONE[z_code]] += 1
                p_min = min(p_min, v.power_w)
                p_max = max(p_max, v.power_w)
                if v.is_spot:
                    total_spots += 1
                    dw_min = min(dw_min, v.speed_or_dwell)
                    dw_max = max(dw_max, v.speed_or_dwell)
                else:
                    total_lines += 1
                    spd_min = min(spd_min, v.speed_or_dwell)
                    spd_max = max(spd_max, v.speed_or_dwell)

            total_jump_mm += compute_total_jump_distance_mm([v for v in vecs if v.enabled])
            slices.append({
                "part_id": pid,
                "layer_num": lyr,
                "z_mm": z_mm,
                "cx_mm": cx,
                "cy_mm": cy,
                "source": source,
                "count": len(vecs),
                "coords": coords,
                "params": params,
                "meta": meta,
                "flags": flags,
            })

    return {
        "project_dir": proj_meta["project_dir"],
        "zone_labels": CODE_TO_ZONE,
        "slices": slices,
        "stats": {
            "total_vectors": total_lines + total_spots,
            "line_vectors": total_lines,
            "spot_vectors": total_spots,
            "disabled_vectors": total_disabled,
            "total_jump_mm": round(total_jump_mm, 3),
            "zone_counts": zone_counts,
            "power_range": [0.0 if not math.isfinite(p_min) else round(p_min, 3), 0.0 if not math.isfinite(p_max) else round(p_max, 3)],
            "speed_range": [0.0 if not math.isfinite(spd_min) else round(spd_min, 3), 0.0 if not math.isfinite(spd_max) else round(spd_max, 3)],
            "dwell_range": [0.0 if not math.isfinite(dw_min) else round(dw_min, 6), 0.0 if not math.isfinite(dw_max) else round(dw_max, 6)],
        },
    }
