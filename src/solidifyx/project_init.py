"""SolidifyX v2.0 `.cli` 批量预检、实体/支撑自动配对、防碰撞自动排布与新建工程共享服务。"""

from __future__ import annotations

import copy
import math
import os
import re
import shutil
from collections import Counter
from dataclasses import asdict
from typing import Any, Dict, List, Literal, Optional, Sequence, Tuple

from .cli_loader import inspect_cli_summary
from .csv_presets import PROCESS_PRESETS, apply_preset_to_part
from .csv_serializer import (
    clone_part_as_doe_grid,
    serialize_project_csv,
    validate_global_config,
    validate_part_config,
)
from .models import LINE_MELT_STRATEGIES, GlobalConfig, PartConfig

_PLATE_TIERS_MM: Tuple[float, ...] = (120.0, 150.0, 200.0, 250.0, 300.0, 400.0, 500.0)


def _normalize_path_for_csv(
    raw_path: str,
    csv_path: str,
    path_mode: Literal["relative", "absolute"] = "relative",
) -> str:
    cleaned = raw_path.replace('"', "").strip()
    if not cleaned:
        return ""
    abs_src = os.path.abspath(cleaned)
    if path_mode == "absolute":
        return abs_src
    csv_dir = os.path.dirname(os.path.abspath(csv_path))
    if os.path.splitdrive(abs_src)[0].lower() != os.path.splitdrive(csv_dir)[0].lower():
        return abs_src
    rel = os.path.relpath(abs_src, csv_dir).replace("\\", "/")
    up_levels = sum(1 for seg in rel.split("/") if seg == "..")
    return rel if up_levels <= 3 else abs_src


def _find_suggested_support(abs_cli: str) -> str:
    folder = os.path.dirname(abs_cli)
    stem = os.path.splitext(os.path.basename(abs_cli))[0]
    if stem.lower().endswith("_support"):
        return ""
    candidates = [os.path.join(folder, f"{stem}_support.cli")]
    if stem.lower().endswith("_part"):
        candidates.append(os.path.join(folder, f"{stem[:-5]}_support.cli"))
    if "_" in stem:
        candidates.append(os.path.join(folder, f"{stem.split('_')[0]}_support.cli"))
    for cand in candidates:
        if os.path.isfile(cand) and os.path.abspath(cand) != abs_cli:
            return os.path.abspath(cand)
    return ""


def _inspect_single_cli_dict(cli_path: str) -> Dict[str, Any]:
    if not os.path.isfile(cli_path):
        raise FileNotFoundError(f"未找到 CLI 文件: {cli_path}")
    summary = inspect_cli_summary(cli_path)
    abs_cli = os.path.abspath(summary.file_path)
    return {
        **asdict(summary),
        "is_floating_z": summary.is_floating_z,
        "suggested_support_cli": _find_suggested_support(abs_cli),
    }


def _match_support_target(support_abs: str, solid_paths: Sequence[str]) -> Optional[str]:
    sup_dir = os.path.dirname(support_abs)
    sup_stem = os.path.splitext(os.path.basename(support_abs))[0]
    base = sup_stem[:-8] if sup_stem.lower().endswith("_support") else sup_stem
    base_low = base.lower()

    same_dir = [p for p in solid_paths if os.path.dirname(p).lower() == sup_dir.lower()]
    for p in same_dir:
        s_low = os.path.splitext(os.path.basename(p))[0].lower()
        if s_low == base_low:
            return p
    for p in same_dir:
        s_low = os.path.splitext(os.path.basename(p))[0].lower()
        if s_low == f"{base_low}_part":
            return p
    prefix_hits = [
        p for p in same_dir
        if os.path.splitext(os.path.basename(p))[0].lower().startswith(f"{base_low}_")
    ]
    if len(prefix_hits) == 1:
        return prefix_hits[0]
    return None


def _recommend_plate_xy_mm(bounds_list: Sequence[Tuple[float, float, float, float]]) -> List[float]:
    if not bounds_list:
        return [100.0, 100.0]
    max_abs_x = max(max(abs(b[0]), abs(b[2])) for b in bounds_list)
    max_abs_y = max(max(abs(b[1]), abs(b[3])) for b in bounds_list)
    req_x = max_abs_x * 2.0
    req_y = max_abs_y * 2.0
    if req_x <= 100.0 + 1e-6 and req_y <= 100.0 + 1e-6:
        return [100.0, 100.0]

    def _pick_tier(req: float) -> float:
        need = req + 4.0
        for tier in _PLATE_TIERS_MM:
            if tier >= need:
                return tier
        return float(math.ceil(need / 50.0) * 50.0)

    size = max(_pick_tier(req_x), _pick_tier(req_y))
    return [size, size]


def inspect_cli_batch(
    cli_paths: Sequence[str] = (),
    directory: Optional[str] = None,
) -> Dict[str, Any]:
    """批量预检 `.cli`（或扫描目录），自动配对实体与支撑并输出工程级体检汇总。"""
    collected: List[str] = []
    seen_norm: set[str] = set()

    for raw in cli_paths:
        if not raw or not str(raw).strip():
            continue
        ap = os.path.abspath(raw)
        if not os.path.isfile(ap):
            raise FileNotFoundError(f"未找到 CLI 文件: {raw}")
        norm = os.path.normcase(ap)
        if norm not in seen_norm:
            seen_norm.add(norm)
            collected.append(ap)

    if directory and directory.strip():
        dir_abs = os.path.abspath(directory)
        if not os.path.isdir(dir_abs):
            raise FileNotFoundError(f"未找到扫描目录: {directory}")
        dir_clis = sorted(
            (
                os.path.join(dir_abs, fn)
                for fn in os.listdir(dir_abs)
                if fn.lower().endswith(".cli") and os.path.isfile(os.path.join(dir_abs, fn))
            ),
            key=lambda p: os.path.basename(p).lower(),
        )
        for ap in dir_clis:
            norm = os.path.normcase(ap)
            if norm not in seen_norm:
                seen_norm.add(norm)
                collected.append(ap)

    if not collected:
        raise ValueError("未提供或扫描到任何 .cli 切片文件。")

    solid_paths = [p for p in collected if not os.path.splitext(os.path.basename(p))[0].lower().endswith("_support")]
    support_paths = [p for p in collected if os.path.splitext(os.path.basename(p))[0].lower().endswith("_support")]

    paired_supports: Dict[str, str] = {}
    orphan_supports: List[str] = []
    for sp in support_paths:
        target = _match_support_target(sp, solid_paths)
        if target is not None and target not in paired_supports:
            paired_supports[target] = sp
        else:
            orphan_supports.append(sp)

    # 若全部文件均被命名为 *_support.cli 且无对应实体，仍按独立文件展示避免丢失
    draft_paths = solid_paths + ([p for p in orphan_supports] if not solid_paths else [])

    parts: List[Dict[str, Any]] = []
    bounds_all: List[Tuple[float, float, float, float]] = []
    thickness_vals: List[float] = []
    floating_parts: List[Dict[str, Any]] = []

    for idx, p in enumerate(draft_paths, start=1):
        info = _inspect_single_cli_dict(p)
        sup_path = paired_supports.get(p, "")
        if not sup_path and info["suggested_support_cli"]:
            sup_norm = os.path.normcase(os.path.abspath(info["suggested_support_cli"]))
            if sup_norm in seen_norm or not directory:
                sup_path = info["suggested_support_cli"]

        sup_summary = _inspect_single_cli_dict(sup_path) if sup_path and os.path.isfile(sup_path) else None
        bounds_all.append(tuple(info["xy_bounds_mm"]))
        if sup_summary is not None:
            bounds_all.append(tuple(sup_summary["xy_bounds_mm"]))

        thick_rounded = round(float(info["inferred_thickness_um"]), 1)
        thickness_vals.append(thick_rounded)

        item = {
            **info,
            "part_id": idx,
            "name": os.path.basename(p),
            "cli_file_path": info["file_path"],
            "support_cli_file_path": sup_path,
            "support_entity_ids": [],
        }
        parts.append(item)
        if info["is_floating_z"] and not sup_path:
            floating_parts.append({
                "part_id": idx,
                "name": item["name"],
                "z_min_mm": info["z_min_mm"],
                "cli_file_path": item["cli_file_path"],
            })

    if thickness_vals:
        counts = Counter(thickness_vals)
        max_freq = max(counts.values())
        top_candidates = [t for t in thickness_vals if counts[t] == max_freq]
        rec_thickness = float(top_candidates[0])
    else:
        rec_thickness = 30.0

    thick_warn = ""
    if len(set(thickness_vals)) > 1 and (max(thickness_vals) - min(thickness_vals)) > 0.5:
        detail = ", ".join(f"{pt['name']}: {pt['inferred_thickness_um']} um" for pt in parts)
        thick_warn = f"检测到多零件推导层厚不一致（{detail}），建议统一确认名义层厚。"

    return {
        "parts": parts,
        "unmatched_supports": orphan_supports if solid_paths else [],
        "recommended_layer_thickness_um": rec_thickness,
        "thickness_mismatch_warning": thick_warn,
        "floating_parts": floating_parts,
        "recommended_plate_xy_mm": _recommend_plate_xy_mm(bounds_all),
    }


def auto_arrange_parts_grid(
    parts: Sequence[PartConfig],
    footprints_xy: Sequence[Tuple[float, float]],
    gap_x_mm: float = 5.0,
    gap_y_mm: float = 5.0,
) -> List[PartConfig]:
    """将多个零件切换为 `override` 并按真实包围盒宽高做居中无碰撞行列排布。"""
    n = len(parts)
    if n == 0:
        return []
    cols = max(1, math.ceil(math.sqrt(n)))
    rows = max(1, math.ceil(n / cols))
    gx = max(0.0, float(gap_x_mm))
    gy = max(0.0, float(gap_y_mm))

    dims = [
        (max(float(w), 0.5), max(float(h), 0.5))
        for w, h in footprints_xy
    ]
    while len(dims) < n:
        dims.append((10.0, 10.0))

    col_w = [0.5] * cols
    row_h = [0.5] * rows
    for idx in range(n):
        r, c = divmod(idx, cols)
        w, h = dims[idx]
        col_w[c] = max(col_w[c], w)
        row_h[r] = max(row_h[r], h)

    total_w = sum(col_w) + gx * max(0, cols - 1)
    total_h = sum(row_h) + gy * max(0, rows - 1)

    col_cx: List[float] = []
    cur_x = -total_w / 2.0
    for c in range(cols):
        col_cx.append(cur_x + col_w[c] / 2.0)
        cur_x += col_w[c] + gx

    row_cy: List[float] = []
    cur_y = total_h / 2.0
    for r in range(rows):
        row_cy.append(cur_y - row_h[r] / 2.0)
        cur_y -= row_h[r] + gy

    arranged: List[PartConfig] = []
    for idx, src in enumerate(parts):
        r, c = divmod(idx, cols)
        p = copy.deepcopy(src)
        p.part_id = idx + 1
        p.coordinate_mode = "override"
        p.cx_mm = round(col_cx[c], 3)
        p.cy_mm = round(row_cy[r], 3)
        arranged.append(p)
    return arranged


def _copy_cli_unique(src_path: str, slices_dir: str, copied_map: Dict[str, str]) -> str:
    abs_src = os.path.abspath(src_path)
    key = os.path.normcase(abs_src)
    if key in copied_map:
        return copied_map[key]
    if not os.path.isfile(abs_src):
        raise FileNotFoundError(f"未找到待复制 CLI 文件: {src_path}")

    os.makedirs(slices_dir, exist_ok=True)
    base_name = os.path.basename(abs_src)
    stem, ext = os.path.splitext(base_name)
    dest = os.path.join(slices_dir, base_name)
    suffix = 2
    while os.path.exists(dest):
        dest = os.path.join(slices_dir, f"{stem}_{suffix}{ext}")
        suffix += 1
    shutil.copy2(abs_src, dest)
    copied_map[key] = dest
    return dest


def _apply_quick_overrides(part: PartConfig, overrides: Dict[str, Any]) -> None:
    if not overrides:
        return
    if overrides.get("power_hatch_w") is not None:
        part.power_hatch_w = float(overrides["power_hatch_w"])
    if overrides.get("scan_speed_hatch_mm_s") is not None:
        part.scan_speed_hatch_mm_s = float(overrides["scan_speed_hatch_mm_s"])
    if overrides.get("spot_dwell_time_s") is not None:
        raw_dw = overrides["spot_dwell_time_s"]
        if isinstance(raw_dw, (list, tuple)):
            part.spot_dwell_time_s = [float(x) for x in raw_dw] or list(part.spot_dwell_time_s)
        elif isinstance(raw_dw, str):
            part.spot_dwell_time_s = [float(s.strip()) for s in raw_dw.split(",") if s.strip()] or list(part.spot_dwell_time_s)
        else:
            part.spot_dwell_time_s = [float(raw_dw)]
    if overrides.get("line_offset_hatch_mm") is not None:
        h = float(overrides["line_offset_hatch_mm"])
        part.line_offset_hatch_mm = h
        if part.melt_strategy not in LINE_MELT_STRATEGIES:
            part.spot_offset_x_mm = part.spot_offset_y_mm = h
    if overrides.get("spot_offset_x_mm") is not None:
        part.spot_offset_x_mm = float(overrides["spot_offset_x_mm"])
    if overrides.get("spot_offset_y_mm") is not None:
        part.spot_offset_y_mm = float(overrides["spot_offset_y_mm"])
    if overrides.get("switch_contour") is not None:
        part.switch_contour = 1 if int(float(overrides["switch_contour"])) else 0
    if overrides.get("switch_adaptive_zoning") is not None:
        part.switch_adaptive_zoning = 1 if int(float(overrides["switch_adaptive_zoning"])) else 0
    if overrides.get("export_editable_vectors") is not None:
        part.export_editable_vectors = str(overrides["export_editable_vectors"]).strip() or "all"


def create_project_from_cli_specs(
    project_name: str,
    save_dir: str,
    parts_specs: Sequence[Dict[str, Any]],
    layout_mode: Literal["keep_magics", "auto_grid", "doe_grid"] = "keep_magics",
    doe_params: Optional[Dict[str, Any]] = None,
    preset_key: str = "scheme_b",
    plate_xy_mm: Tuple[float, float] = (100.0, 100.0),
    layer_thickness_um: Optional[float] = None,
    quick_overrides: Optional[Dict[str, Any]] = None,
    copy_cli_into_project: bool = False,
    path_mode: Literal["relative", "absolute"] = "relative",
    gap_x_mm: float = 5.0,
    gap_y_mm: float = 5.0,
    out_csv_path: Optional[str] = None,
) -> Dict[str, Any]:
    """从 `.cli` 规格列表创建工程配置 CSV（支持智能配对、自动排布/DoE 与便携拷贝）。"""
    if not parts_specs:
        raise ValueError("parts_specs 不能为空，至少需要 1 个 .cli 零件。")
    if preset_key not in PROCESS_PRESETS:
        raise ValueError(f"未知工艺预设 '{preset_key}'，可选: {sorted(PROCESS_PRESETS.keys())}")
    if layout_mode == "doe_grid" and len(parts_specs) != 1:
        raise ValueError("doe_grid 阵列模式仅支持基于单个实体零件生成。")

    safe_name = re.sub(r'[\\/:*?"<>|]+', "_", (project_name or "").strip()).strip("._ ") or "solidifyx_project"
    target_csv = (
        os.path.abspath(out_csv_path)
        if (out_csv_path and out_csv_path.strip())
        else os.path.abspath(os.path.join(save_dir or "output", f"{safe_name}_config.csv"))
    )
    csv_dir = os.path.dirname(target_csv)
    os.makedirs(csv_dir, exist_ok=True)
    slices_dir = os.path.join(csv_dir, f"{safe_name}_slices")

    copied_map: Dict[str, str] = {}
    built_parts: List[PartConfig] = []
    footprints_xy: List[Tuple[float, float]] = []
    inferred_thicks: List[float] = []

    for idx, spec in enumerate(parts_specs, start=1):
        raw_cli = str(spec.get("cli_file_path", "")).strip()
        if not raw_cli or not os.path.isfile(raw_cli):
            raise FileNotFoundError(f"零件 {idx} 找不到 CLI 文件: {raw_cli}")
        raw_sup = str(spec.get("support_cli_file_path", "") or "").strip()
        if raw_sup and not os.path.isfile(raw_sup):
            raise FileNotFoundError(f"零件 {idx} 找不到支撑 CLI 文件: {raw_sup}")

        sup_ids_raw = spec.get("support_entity_ids", []) or []
        sup_ids = [int(x) for x in sup_ids_raw]

        ent_info = inspect_cli_summary(raw_cli)
        inferred_thicks.append(float(ent_info.inferred_thickness_um))
        xmin, ymin, xmax, ymax = ent_info.xy_bounds_mm
        if raw_sup:
            sup_info = inspect_cli_summary(raw_sup)
            sxmin, symin, sxmax, symax = sup_info.xy_bounds_mm
            xmin, ymin = min(xmin, sxmin), min(ymin, symin)
            xmax, ymax = max(xmax, sxmax), max(ymax, symax)
        footprints_xy.append((max(xmax - xmin, 0.5), max(ymax - ymin, 0.5)))

        eff_cli = _copy_cli_unique(raw_cli, slices_dir, copied_map) if copy_cli_into_project else os.path.abspath(raw_cli)
        eff_sup = (
            _copy_cli_unique(raw_sup, slices_dir, copied_map)
            if (raw_sup and copy_cli_into_project)
            else (os.path.abspath(raw_sup) if raw_sup else "")
        )

        p = PartConfig(
            part_id=idx,
            geometry_source="cli",
            cli_file_path=eff_cli,
            support_cli_file_path=eff_sup,
            support_entity_ids=sup_ids,
            coordinate_mode="keep_magics",
            export_editable_vectors="all",
        )
        apply_preset_to_part(p, preset_key)
        p.export_editable_vectors = "all"
        if quick_overrides:
            _apply_quick_overrides(p, quick_overrides)
        built_parts.append(p)

    eff_thick = float(layer_thickness_um) if (layer_thickness_um and layer_thickness_um > 0) else (inferred_thicks[0] if inferred_thicks else 30.0)
    gcfg = GlobalConfig(
        base_plate_x_mm=float(plate_xy_mm[0]),
        base_plate_y_mm=float(plate_xy_mm[1]),
        layer_thickness_um=[eff_thick],
    )
    validate_global_config(gcfg)

    if layout_mode == "auto_grid":
        final_parts = auto_arrange_parts_grid(built_parts, footprints_xy, gap_x_mm=gap_x_mm, gap_y_mm=gap_y_mm)
    elif layout_mode == "doe_grid":
        dp = doe_params or {}
        final_parts = clone_part_as_doe_grid(
            source_part=built_parts[0],
            rows=int(dp.get("rows", 2)),
            cols=int(dp.get("cols", 2)),
            gap_x_mm=float(dp.get("gap_x_mm", gap_x_mm)),
            gap_y_mm=float(dp.get("gap_y_mm", gap_y_mm)),
            delta_power_row_w=float(dp.get("delta_power_row_w", 15.0)),
            delta_speed_col=float(dp.get("delta_speed_col", 100.0)),
            start_part_id=1,
            footprint_size_xy_mm=footprints_xy[0],
        )
    else:
        final_parts = built_parts

    eff_path_mode: Literal["relative", "absolute"] = "relative" if copy_cli_into_project else path_mode
    disk_parts: List[PartConfig] = []
    for p in final_parts:
        validate_part_config(p, time_decimal_places=gcfg.time_decimal_places)
        dp_copy = copy.deepcopy(p)
        dp_copy.cli_file_path = _normalize_path_for_csv(p.cli_file_path, target_csv, path_mode=eff_path_mode)
        dp_copy.support_cli_file_path = _normalize_path_for_csv(p.support_cli_file_path, target_csv, path_mode=eff_path_mode)
        dp_copy.override_rules_path = _normalize_path_for_csv(p.override_rules_path, target_csv, path_mode=eff_path_mode)
        disk_parts.append(dp_copy)

    saved_csv = serialize_project_csv(gcfg, disk_parts, target_csv)
    from .web.serializers import preview_layout_from_configs

    layout_preview = preview_layout_from_configs(gcfg, final_parts, csv_path=saved_csv)
    return {
        "csv_path": saved_csv,
        "project_name": safe_name,
        "slices_dir": slices_dir if (copy_cli_into_project and copied_map) else "",
        "global_config": asdict(gcfg),
        "parts": [asdict(p) for p in final_parts],
        "layout_preview": layout_preview,
    }
