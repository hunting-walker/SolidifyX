"""SolidifyX v2.0 `.cli` 批量预检、实体/支撑自动配对、防碰撞自动排布与新建工程共享服务。"""

from __future__ import annotations

import copy
import math
import os
import re
import shutil
from dataclasses import asdict
from typing import Any, Dict, List, Literal, Optional, Sequence, Tuple

from ..geometry.cli_loader import inspect_cli_summary
from .csv_presets import DEFAULT_PRESET_KEY, apply_preset_fields_to_part, apply_preset_to_part, resolve_preset_key
from .csv_serializer import (
    clone_part_as_doe_grid,
    serialize_project_csv,
    validate_global_config,
    validate_part_config,
)
from ..utils.io_utils import validate_local_path_safe
from ..geometry.layout import preview_layout_from_configs
from ..models import LINE_MELT_STRATEGIES, GlobalConfig, PartConfig
from ..utils.path_utils import (
    find_suggested_support,
    match_support_target,
    normalize_path_for_csv,
    recommend_plate_xy_mm,
    select_mode_thickness_um,
)


_RESERVED_STEMS = frozenset({"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)})


def sanitize_project_stem(project_name: str) -> str:
    cleaned = re.sub(r'[\x00-\x1f\x7f\\/:*?"<>|]+', "_", (project_name or "").strip()).strip("._ ") or "solidifyx_project"
    return f"_{cleaned}" if cleaned.split(".", 1)[0].upper() in _RESERVED_STEMS else cleaned


def _inspect_single_cli_dict(cli_path: str) -> Dict[str, Any]:
    if not os.path.isfile(cli_path):
        raise FileNotFoundError(f"未找到 CLI 文件: {cli_path}")
    summary = inspect_cli_summary(cli_path)
    abs_cli = os.path.abspath(summary.file_path)
    return {
        **asdict(summary),
        "is_floating_z": summary.is_floating_z,
        "suggested_support_cli": find_suggested_support(abs_cli),
    }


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
        target = match_support_target(sp, solid_paths)
        if target is not None and target not in paired_supports:
            paired_supports[target] = sp
        else:
            orphan_supports.append(sp)

    draft_paths = solid_paths + ([p for p in orphan_supports] if not solid_paths else [])
    claimed_supports: set[str] = {
        os.path.normcase(os.path.abspath(sp)) for sp in paired_supports.values()
    }
    parts: List[Dict[str, Any]] = []
    bounds_all: List[Tuple[float, float, float, float]] = []
    thickness_vals: List[float] = []
    floating_parts: List[Dict[str, Any]] = []

    for idx, p in enumerate(draft_paths, start=1):
        info = _inspect_single_cli_dict(p)
        sup_path = paired_supports.get(p, "")
        if not sup_path and info["suggested_support_cli"]:
            sup_norm = os.path.normcase(os.path.abspath(info["suggested_support_cli"]))
            if sup_norm not in claimed_supports and (sup_norm in seen_norm or not directory):
                sup_path = info["suggested_support_cli"]
                claimed_supports.add(sup_norm)

        sup_summary = _inspect_single_cli_dict(sup_path) if sup_path and os.path.isfile(sup_path) else None
        bounds_all.append(tuple(info["xy_bounds_mm"]))
        if sup_summary is not None:
            bounds_all.append(tuple(sup_summary["xy_bounds_mm"]))

        thickness_vals.append(round(float(info["inferred_thickness_um"]), 1))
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

    rec_thickness = select_mode_thickness_um(thickness_vals)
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
        "recommended_plate_xy_mm": recommend_plate_xy_mm(bounds_all),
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

    dims = [(max(float(w), 0.5), max(float(h), 0.5)) for w, h in footprints_xy]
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


def _copy_cli_unique(
    src_path: str,
    slices_dir: str,
    copied_map: Dict[str, str],
    created_files: List[str],
) -> str:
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
    created_files.append(dest)
    copied_map[key] = dest
    return dest


def _apply_quick_overrides(part: PartConfig, overrides: Dict[str, Any]) -> None:
    if not overrides:
        return
    for key, attr in (("power_hatch_w", "power_hatch_w"), ("scan_speed_hatch_mm_s", "scan_speed_hatch_mm_s"), ("spot_offset_x_mm", "spot_offset_x_mm"), ("spot_offset_y_mm", "spot_offset_y_mm")):
        if overrides.get(key) is not None:
            v = float(overrides[key])
            if not math.isfinite(v):
                raise ValueError(f"{key} 必须为有限数值。")
            setattr(part, attr, v)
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
        if not math.isfinite(h):
            raise ValueError("line_offset_hatch_mm 必须为有限数值。")
        part.line_offset_hatch_mm = h
        if part.melt_strategy not in LINE_MELT_STRATEGIES:
            part.spot_offset_x_mm = part.spot_offset_y_mm = h
    if overrides.get("switch_contour") is not None:
        part.switch_contour = 1 if int(float(overrides["switch_contour"])) else 0
    if overrides.get("switch_adaptive_zoning") is not None:
        part.switch_adaptive_zoning = 1 if int(float(overrides["switch_adaptive_zoning"])) else 0
    if overrides.get("export_editable_vectors") is not None:
        part.export_editable_vectors = str(overrides["export_editable_vectors"]).strip() or "0"


def build_project_draft_from_cli_specs(
    parts_specs: Sequence[Dict[str, Any]],
    layout_mode: Literal["keep_magics", "auto_grid", "doe_grid"] = "keep_magics",
    doe_params: Optional[Dict[str, Any]] = None,
    preset_key: str = DEFAULT_PRESET_KEY,
    plate_xy_mm: Tuple[float, float] = (100.0, 100.0),
    layer_thickness_um: Optional[float] = None,
    quick_overrides: Optional[Dict[str, Any]] = None,
    gap_x_mm: float = 5.0,
    gap_y_mm: float = 5.0,
    custom_preset_fields: Optional[Dict[str, Any]] = None,
) -> Tuple[GlobalConfig, List[PartConfig]]:
    """纯内存校验 `.cli` 规格列表、合并支撑包围盒并构建排布后的 `(GlobalConfig, List[PartConfig])`。"""
    if not parts_specs:
        raise ValueError("parts_specs 不能为空，至少需要 1 个 .cli 零件。")
    if custom_preset_fields is None:
        preset_key = resolve_preset_key(preset_key)
    if layout_mode == "doe_grid" and len(parts_specs) != 1:
        raise ValueError("doe_grid 阵列模式仅支持基于单个实体零件生成。")

    built_parts: List[PartConfig] = []
    footprints_xy: List[Tuple[float, float]] = []
    inferred_thicks: List[float] = []

    for idx, spec in enumerate(parts_specs, start=1):
        raw_cli = validate_local_path_safe(str(spec.get("cli_file_path", "")).strip(), required_exts=(".cli",))
        if not os.path.isfile(raw_cli):
            raise FileNotFoundError(f"零件 {idx} 找不到 CLI 文件: {raw_cli}")
        raw_sup = validate_local_path_safe(str(spec.get("support_cli_file_path", "") or "").strip(), required_exts=(".cli",), allow_empty=True)
        if raw_sup and not os.path.isfile(raw_sup):
            raise FileNotFoundError(f"零件 {idx} 找不到支撑 CLI 文件: {raw_sup}")
        sup_ids = [int(x) for x in (spec.get("support_entity_ids", []) or [])]
        raw_bounds = spec.get("xy_bounds_mm")
        has_valid_bounds = raw_bounds and len(raw_bounds) == 4 and all(math.isfinite(float(c)) for c in raw_bounds)
        raw_thk = spec.get("inferred_thickness_um")
        if has_valid_bounds and raw_thk is not None and math.isfinite(float(raw_thk)) and float(raw_thk) > 0.0 and not raw_sup:
            b = tuple(float(c) for c in raw_bounds)
            inferred_thicks.append(float(raw_thk))
            footprints_xy.append((max(b[2] - b[0], 0.5), max(b[3] - b[1], 0.5)))
        else:
            ent_info = inspect_cli_summary(raw_cli)
            inferred_thicks.append(float(ent_info.inferred_thickness_um))
            b = ent_info.xy_bounds_mm
            if raw_sup:
                sup_info = inspect_cli_summary(raw_sup)
                if sup_info.layer_count > 0:
                    sb = sup_info.xy_bounds_mm
                    b = (min(b[0], sb[0]), min(b[1], sb[1]), max(b[2], sb[2]), max(b[3], sb[3]))
            footprints_xy.append((max(b[2] - b[0], 0.5), max(b[3] - b[1], 0.5)))

        p = PartConfig(
            part_id=idx,
            geometry_source="cli",
            cli_file_path=os.path.abspath(raw_cli),
            support_cli_file_path=os.path.abspath(raw_sup) if raw_sup else "",
            support_entity_ids=sup_ids,
            coordinate_mode="keep_magics",
            export_editable_vectors="all",
        )
        if custom_preset_fields is not None:
            apply_preset_fields_to_part(p, custom_preset_fields)
        else:
            apply_preset_to_part(p, preset_key)
        p.export_editable_vectors = "all"
        if quick_overrides:
            _apply_quick_overrides(p, quick_overrides)
        built_parts.append(p)

    if layer_thickness_um is not None:
        eff_thick = float(layer_thickness_um)
        if not math.isfinite(eff_thick) or eff_thick <= 0.0:
            raise ValueError(f"Layer_thickness={layer_thickness_um!r} 必须为正数 (> 0 um)。")
    else:
        eff_thick = select_mode_thickness_um(inferred_thicks)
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
        src = built_parts[0]
        def_step = 100.0 if src.melt_strategy in LINE_MELT_STRATEGIES else 0.0005
        final_parts = clone_part_as_doe_grid(
            source_part=src, rows=int(dp.get("rows", 2)), cols=int(dp.get("cols", 2)),
            gap_x_mm=float(dp.get("gap_x_mm", gap_x_mm)), gap_y_mm=float(dp.get("gap_y_mm", gap_y_mm)),
            delta_power_row_w=float(dp.get("delta_power_row_w", 15.0)),
            delta_speed_col=def_step if dp.get("delta_speed_col") is None else float(dp["delta_speed_col"]),
            start_part_id=1, footprint_size_xy_mm=footprints_xy[0],
        )
    else:
        final_parts = built_parts

    for p in final_parts:
        validate_part_config(p, time_decimal_places=gcfg.time_decimal_places)
    return gcfg, final_parts


def preview_project_from_cli_specs(
    parts_specs: Sequence[Dict[str, Any]],
    layout_mode: Literal["keep_magics", "auto_grid", "doe_grid"] = "keep_magics",
    doe_params: Optional[Dict[str, Any]] = None,
    preset_key: str = DEFAULT_PRESET_KEY,
    plate_xy_mm: Tuple[float, float] = (100.0, 100.0),
    layer_thickness_um: Optional[float] = None,
    quick_overrides: Optional[Dict[str, Any]] = None,
    gap_x_mm: float = 5.0,
    gap_y_mm: float = 5.0,
    custom_preset_fields: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """纯内存无写盘计算向导步骤 2 所需的排布预览与校验结果。"""
    gcfg, final_parts = build_project_draft_from_cli_specs(
        parts_specs=parts_specs, layout_mode=layout_mode, doe_params=doe_params,
        preset_key=preset_key, plate_xy_mm=plate_xy_mm, layer_thickness_um=layer_thickness_um,
        quick_overrides=quick_overrides, gap_x_mm=gap_x_mm, gap_y_mm=gap_y_mm,
        custom_preset_fields=custom_preset_fields,
    )
    return {
        "global_config": asdict(gcfg),
        "parts": [asdict(p) for p in final_parts],
        "layout_preview": preview_layout_from_configs(gcfg, final_parts),
    }


def create_project_from_cli_specs(
    project_name: str,
    save_dir: str,
    parts_specs: Sequence[Dict[str, Any]],
    layout_mode: Literal["keep_magics", "auto_grid", "doe_grid"] = "keep_magics",
    doe_params: Optional[Dict[str, Any]] = None,
    preset_key: str = DEFAULT_PRESET_KEY,
    plate_xy_mm: Tuple[float, float] = (100.0, 100.0),
    layer_thickness_um: Optional[float] = None,
    quick_overrides: Optional[Dict[str, Any]] = None,
    copy_cli_into_project: bool = False,
    path_mode: Literal["relative", "absolute"] = "relative",
    gap_x_mm: float = 5.0,
    gap_y_mm: float = 5.0,
    out_csv_path: Optional[str] = None,
    custom_preset_fields: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """从 `.cli` 规格列表原子化创建工程配置 CSV（先全量校验再拷贝写盘，失败零残留）。"""
    gcfg, final_parts = build_project_draft_from_cli_specs(
        parts_specs=parts_specs, layout_mode=layout_mode, doe_params=doe_params,
        preset_key=preset_key, plate_xy_mm=plate_xy_mm, layer_thickness_um=layer_thickness_um,
        quick_overrides=quick_overrides, gap_x_mm=gap_x_mm, gap_y_mm=gap_y_mm,
        custom_preset_fields=custom_preset_fields,
    )
    safe_name = sanitize_project_stem(project_name)
    target_csv = (
        os.path.abspath(out_csv_path) if (out_csv_path and out_csv_path.strip())
        else os.path.abspath(os.path.join(save_dir or "output", f"{safe_name}_config.csv"))
    )
    slices_dir = os.path.join(os.path.dirname(target_csv), f"{safe_name}_slices")
    eff_path_mode: Literal["relative", "absolute"] = "relative" if copy_cli_into_project else path_mode
    copied_map: Dict[str, str] = {}
    created_files: List[str] = []
    disk_parts: List[PartConfig] = []
    existed_csv = os.path.exists(target_csv)
    layout_preview = preview_layout_from_configs(gcfg, final_parts)
    try:
        for p in final_parts:
            if copy_cli_into_project:
                p.cli_file_path = _copy_cli_unique(p.cli_file_path, slices_dir, copied_map, created_files)
                if p.support_cli_file_path:
                    p.support_cli_file_path = _copy_cli_unique(p.support_cli_file_path, slices_dir, copied_map, created_files)
            dp_copy = copy.deepcopy(p)
            dp_copy.cli_file_path = normalize_path_for_csv(p.cli_file_path, target_csv, path_mode=eff_path_mode)
            dp_copy.support_cli_file_path = normalize_path_for_csv(p.support_cli_file_path, target_csv, path_mode=eff_path_mode)
            dp_copy.override_rules_path = normalize_path_for_csv(p.override_rules_path, target_csv, path_mode=eff_path_mode)
            disk_parts.append(dp_copy)
        saved_csv = serialize_project_csv(gcfg, disk_parts, target_csv)
    except Exception:
        for fp in ([target_csv] if not existed_csv else []) + created_files:
            if os.path.isfile(fp):
                try:
                    os.remove(fp)
                except OSError:
                    pass
        if os.path.isdir(slices_dir):
            try:
                if not os.listdir(slices_dir):
                    os.rmdir(slices_dir)
            except OSError:
                pass
        raise

    return {
        "csv_path": saved_csv,
        "project_name": safe_name,
        "slices_dir": slices_dir if (copy_cli_into_project and copied_map) else "",
        "global_config": asdict(gcfg),
        "parts": [asdict(p) for p in final_parts],
        "layout_preview": layout_preview,
    }
