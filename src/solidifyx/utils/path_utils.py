"""SolidifyX v2.0 共享路径解析、配套支撑自动配对、包围盒合并与众数层厚推导工具。"""

from __future__ import annotations

import math
import os
from collections import Counter
from typing import Literal, Optional, Sequence, Tuple

from ..geometry.cli_loader import inspect_cli_summary
from .io_utils import validate_local_path_safe

# 基板自动推荐的标准尺寸档位（单位：mm）
_PLATE_TIERS_MM: Tuple[float, ...] = (120.0, 150.0, 200.0, 250.0, 300.0, 400.0, 500.0)


def resolve_path_against_csv(raw_path: str, csv_path: str = "") -> str:
    """将可能相对 CSV 所在目录的路径解析为标准化安全绝对路径；空串保持为空。"""
    cleaned = str(raw_path or "").replace('"', "").strip()
    if not cleaned:
        return ""
    if "\0" in cleaned:
        raise ValueError("文件路径包含非法空字节。")
    slash_norm = cleaned.replace("/", "\\")
    if slash_norm.startswith("\\\\"):
        raise ValueError(f"出于本地安全策略，禁止访问 UNC/设备命名空间路径: '{cleaned}'")
    # 盘符相对路径（如 "C:foo.cli"）依赖进程当前盘工作目录，存在歧义，强制拒绝
    has_drive = len(cleaned) >= 2 and cleaned[1] == ":" and cleaned[0].isalpha()
    is_drive_abs = has_drive and len(cleaned) >= 3 and cleaned[2] in ("\\", "/")
    if has_drive and not is_drive_abs:
        raise ValueError(f"不支持盘符相对路径，请使用完整绝对路径或相对 CSV 路径: '{cleaned}'")
    if os.path.isabs(cleaned) or is_drive_abs:
        return validate_local_path_safe(cleaned, allow_empty=False)
    if csv_path and csv_path.strip():
        csv_dir = os.path.dirname(os.path.abspath(csv_path))
        cand = os.path.join(csv_dir, cleaned)
        return validate_local_path_safe(cand, allow_empty=False)
    return validate_local_path_safe(cleaned, allow_empty=False)


def normalize_path_for_csv(
    raw_path: str,
    csv_path: str,
    path_mode: Literal["relative", "absolute"] = "relative",
) -> str:
    """按 `path_mode` 规范化路径：同盘符且向上回溯 `<= 3` 层时写入 `/` 分隔相对路径。"""
    abs_src = resolve_path_against_csv(raw_path, csv_path)
    if not abs_src:
        return ""
    if path_mode == "absolute":
        return abs_src
    csv_dir = os.path.dirname(os.path.abspath(csv_path))
    if os.path.splitdrive(abs_src)[0].lower() != os.path.splitdrive(csv_dir)[0].lower():
        return abs_src
    rel = os.path.relpath(abs_src, csv_dir).replace("\\", "/")
    up_levels = sum(1 for seg in rel.split("/") if seg == "..")
    return rel if up_levels <= 3 else abs_src


def find_suggested_support(abs_cli: str) -> str:
    """按常见 Magics 命名约定自动探测同目录下配套支撑 `*_support.cli`。"""
    abs_norm = os.path.normcase(os.path.abspath(abs_cli))
    folder = os.path.dirname(os.path.abspath(abs_cli))
    stem = os.path.splitext(os.path.basename(abs_cli))[0]
    if stem.lower().endswith("_support"):
        return ""
    candidates = [os.path.join(folder, f"{stem}_support.cli")]
    if stem.lower().endswith("_part"):
        candidates.append(os.path.join(folder, f"{stem[:-5]}_support.cli"))
    if "_" in stem:
        candidates.append(os.path.join(folder, f"{stem.split('_')[0]}_support.cli"))
    for cand in candidates:
        cand_abs = os.path.abspath(cand)
        if os.path.isfile(cand_abs) and os.path.normcase(cand_abs) != abs_norm:
            return cand_abs
    return ""


def compute_combined_cli_footprint(
    cli_path: str,
    support_cli_path: str = "",
) -> Tuple[float, float]:
    """合并实体与可选配套支撑 `.cli` 的 XY 投影包围盒宽高（单位：mm，下限 0.5 mm）。"""
    ent_info = inspect_cli_summary(cli_path)
    xmin, ymin, xmax, ymax = ent_info.xy_bounds_mm
    ent_valid = all(math.isfinite(c) for c in (xmin, ymin, xmax, ymax)) and (
        (xmax - xmin) > 1e-6 or (ymax - ymin) > 1e-6
    )
    sup_clean = (support_cli_path or "").strip()
    if sup_clean and os.path.isfile(sup_clean):
        sup_info = inspect_cli_summary(sup_clean)
        sxmin, symin, sxmax, symax = sup_info.xy_bounds_mm
        sup_valid = (
            sup_info.layer_count > 0
            and all(math.isfinite(c) for c in (sxmin, symin, sxmax, symax))
            and ((sxmax - sxmin) > 1e-6 or (symax - symin) > 1e-6)
        )
        if sup_valid:
            if not ent_valid:
                xmin, ymin, xmax, ymax = sxmin, symin, sxmax, symax
            else:
                xmin, ymin = min(xmin, sxmin), min(ymin, symin)
                xmax, ymax = max(xmax, sxmax), max(ymax, symax)
    return (max(xmax - xmin, 0.5), max(ymax - ymin, 0.5))


def select_mode_thickness_um(
    inferred_thicks: Sequence[float],
    fallback: float = 30.0,
) -> float:
    """按 0.1 um 四舍五入后的众数选取推荐名义层厚；平局取首次出现值。"""
    rounded = [round(float(t), 1) for t in inferred_thicks if math.isfinite(float(t)) and float(t) > 0.0]
    if not rounded:
        return float(fallback)
    counts = Counter(rounded)
    max_freq = max(counts.values())
    for val in rounded:
        if counts[val] == max_freq:
            return float(val)
    return float(fallback)


def match_support_target(support_abs: str, solid_paths: Sequence[str]) -> Optional[str]:
    """根据文件名约定将 `*_support.cli` 匹配至同目录对应的实体 `.cli`。"""
    sup_dir = os.path.normcase(os.path.abspath(os.path.dirname(support_abs)))
    sup_stem = os.path.splitext(os.path.basename(support_abs))[0]
    base = sup_stem[:-8] if sup_stem.lower().endswith("_support") else sup_stem
    base_low = base.lower()

    same_dir = [
        p for p in solid_paths
        if os.path.normcase(os.path.abspath(os.path.dirname(p))) == sup_dir
    ]
    for p in same_dir:
        if os.path.splitext(os.path.basename(p))[0].lower() == base_low:
            return p
    for p in same_dir:
        if os.path.splitext(os.path.basename(p))[0].lower() == f"{base_low}_part":
            return p
    prefix_hits = [
        p for p in same_dir
        if os.path.splitext(os.path.basename(p))[0].lower().startswith(f"{base_low}_")
    ]
    return prefix_hits[0] if len(prefix_hits) == 1 else None


def recommend_plate_xy_mm(bounds_list: Sequence[Tuple[float, float, float, float]]) -> list[float]:
    """根据全部零件（含支撑）包围盒自动推荐满足余量的标准成形基板尺寸（mm）。"""
    finite_bounds = [
        b for b in bounds_list
        if len(b) == 4 and all(math.isfinite(float(c)) for c in b)
    ]
    if not finite_bounds:
        return [100.0, 100.0]
    max_abs_x = max(max(abs(b[0]), abs(b[2])) for b in finite_bounds)
    max_abs_y = max(max(abs(b[1]), abs(b[3])) for b in finite_bounds)
    req_x, req_y = max_abs_x * 2.0, max_abs_y * 2.0
    if req_x <= 100.0 + 1e-6 and req_y <= 100.0 + 1e-6:
        return [100.0, 100.0]

    def _pick_tier(req: float) -> float:
        """为所需跨度加 4mm 工艺余量后向上取最接近的标准基板档位。"""
        need = req + 4.0
        for tier in _PLATE_TIERS_MM:
            if tier >= need:
                return tier
        return float(math.ceil(need / 50.0) * 50.0)

    size = max(_pick_tier(req_x), _pick_tier(req_y))
    return [size, size]
