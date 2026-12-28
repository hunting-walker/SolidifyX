"""Web 端单层轨迹 mtime/ino/size-aware LRU 缓存、高速 CSV/TXT 解析与紧凑二进制帧编码器。"""

from __future__ import annotations

from collections import OrderedDict
import csv
import json
import math
import os
import struct
import threading
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from ..engine.vector_io import _VALID_ZONES, _clean_coord, _parse_bool_flag

ZONE_CODES: Dict[str, int] = {
    "contour": 0,
    "core": 1,
    "downskin": 2,
    "upskin": 3,
    "thinwall": 4,
    "support": 5,
}
CODE_TO_ZONE: List[str] = ["contour", "core", "downskin", "upskin", "thinwall", "support"]

_REQUIRED_CSV_COLS = (
    "exec_order", "enabled", "reverse_dir", "is_spot",
    "x1_mm", "y1_mm", "x2_mm", "y2_mm",
    "power_w", "speed_or_dwell", "before_wait_s", "after_wait_s",
)

MAX_CACHED_LAYER_ENTRIES = 512
MAX_CACHED_LAYER_BYTES = 256 * 1024 * 1024
_INT32_MIN = -(1 << 31)
_INT32_MAX = (1 << 31) - 1
_BINARY_MAGIC = b"SFX1"

_EMPTY_F64 = np.empty(0, dtype=np.float64)
_EMPTY_F64.flags.writeable = False
_EMPTY_I32 = np.empty(0, dtype=np.int32)
_EMPTY_I32.flags.writeable = False
_EMPTY_U8 = np.empty(0, dtype=np.uint8)
_EMPTY_U8.flags.writeable = False

_CacheKey = Tuple[str, int, int, int, bool, bool]
_CACHE_LOCK = threading.Lock()
_LAYER_CACHE: "OrderedDict[_CacheKey, Dict[str, Any]]" = OrderedDict()
_CACHE_BYTES = 0


def invalidate_layer_cache(project_dir: Optional[str] = None) -> None:
    """按工程目录（或全量）失效单层轨迹 LRU 缓存。"""
    global _CACHE_BYTES
    with _CACHE_LOCK:
        if project_dir is None:
            _LAYER_CACHE.clear()
            _CACHE_BYTES = 0
            return
        prefix = os.path.normcase(os.path.abspath(project_dir)).rstrip("\\/") + os.sep
        stale_keys = [k for k in _LAYER_CACHE if k[0].startswith(prefix)]
        for k in stale_keys:
            ent = _LAYER_CACHE.pop(k)
            _CACHE_BYTES -= int(ent.get("nbytes", 0))
        if _CACHE_BYTES < 0:
            _CACHE_BYTES = 0


def clear_layer_cache() -> None:
    """清空单层轨迹 LRU 缓存（供测试或显式刷新调用）。"""
    invalidate_layer_cache(None)


def _check_i32(val: int, name: str) -> int:
    ival = int(val)
    if ival < _INT32_MIN or ival > _INT32_MAX:
        raise ValueError(f"整数字段 '{name}'={ival} 超出 signed int32 范围 [{_INT32_MIN}, {_INT32_MAX}]。")
    return ival


def _empty_packed(source: str) -> Dict[str, Any]:
    return {
        "source": source,
        "count": 0,
        "nbytes": 0,
        "coords": _EMPTY_F64,
        "params": _EMPTY_F64,
        "meta": _EMPTY_I32,
        "flags": _EMPTY_U8,
        "zone_counts": [0] * len(CODE_TO_ZONE),
        "line_vectors": 0,
        "spot_vectors": 0,
        "disabled_vectors": 0,
        "jump_mm": 0.0,
        "p_min": float("inf"),
        "p_max": float("-inf"),
        "spd_min": float("inf"),
        "spd_max": float("-inf"),
        "dw_min": float("inf"),
        "dw_max": float("-inf"),
    }


def _pack_records(records: Sequence[Tuple[Any, ...]], source: str) -> Dict[str, Any]:
    """将排序后的单层记录元组打包为只读紧凑 NumPy 数组与统计汇总。"""
    n = len(records)
    if n == 0:
        return _empty_packed(source)

    coords = np.empty(n * 4, dtype=np.float64)
    params = np.empty(n * 4, dtype=np.float64)
    meta = np.empty(n * 6, dtype=np.int32)
    flags = np.empty(n, dtype=np.uint8)

    zone_counts = [0] * len(CODE_TO_ZONE)
    total_lines = total_spots = total_disabled = 0
    jump_mm = 0.0
    has_prev_active = False
    prev_ex = prev_ey = 0.0
    p_min = spd_min = dw_min = float("inf")
    p_max = spd_max = dw_max = float("-inf")

    for idx, rec in enumerate(records):
        seq_idx = idx + 1
        vid, x1, y1, x2, y2, pw, sd, bw, aw, z_code, is_spot, island_id, round_id, enabled, rev_dir = rec
        # 点熔指令端点始终折叠为 (x1, y1, x1, y1)，且不置位 reverse_dir bit1
        if is_spot:
            ex1 = ex2 = x1
            ey1 = ey2 = y1
            eff_rev = False
        elif rev_dir:
            ex1, ey1, ex2, ey2 = x2, y2, x1, y1
            eff_rev = True
        else:
            ex1, ey1, ex2, ey2 = x1, y1, x2, y2
            eff_rev = False

        c_off = idx * 4
        coords[c_off] = round(ex1, 4)
        coords[c_off + 1] = round(ey1, 4)
        coords[c_off + 2] = round(ex2, 4)
        coords[c_off + 3] = round(ey2, 4)

        params[c_off] = round(pw, 3)
        params[c_off + 1] = round(sd, 6)
        params[c_off + 2] = round(bw, 6)
        params[c_off + 3] = round(aw, 6)

        m_off = idx * 6
        meta[m_off] = _check_i32(vid, "vec_id")
        meta[m_off + 1] = _check_i32(seq_idx, "exec_order")
        meta[m_off + 2] = z_code
        meta[m_off + 3] = 1 if is_spot else 0
        meta[m_off + 4] = _check_i32(island_id, "island_id")
        meta[m_off + 5] = _check_i32(round_id, "round_id")

        flags[idx] = (1 if enabled else 0) | (2 if eff_rev else 0)

        if not enabled:
            total_disabled += 1
            continue

        if has_prev_active:
            jump_mm += math.hypot(ex1 - prev_ex, ey1 - prev_ey)
        prev_ex, prev_ey = ex2, ey2
        has_prev_active = True

        zone_counts[z_code] += 1
        if pw < p_min:
            p_min = pw
        if pw > p_max:
            p_max = pw
        if is_spot:
            total_spots += 1
            if sd < dw_min:
                dw_min = sd
            if sd > dw_max:
                dw_max = sd
        else:
            total_lines += 1
            if sd < spd_min:
                spd_min = sd
            if sd > spd_max:
                spd_max = sd

    coords.flags.writeable = False
    params.flags.writeable = False
    meta.flags.writeable = False
    flags.flags.writeable = False
    nbytes = coords.nbytes + params.nbytes + meta.nbytes + flags.nbytes

    return {
        "source": source,
        "count": n,
        "nbytes": nbytes,
        "coords": coords,
        "params": params,
        "meta": meta,
        "flags": flags,
        "zone_counts": zone_counts,
        "line_vectors": total_lines,
        "spot_vectors": total_spots,
        "disabled_vectors": total_disabled,
        "jump_mm": jump_mm,
        "p_min": p_min,
        "p_max": p_max,
        "spd_min": spd_min,
        "spd_max": spd_max,
        "dw_min": dw_min,
        "dw_max": dw_max,
    }


def _check_finite_num(val: float, name: str) -> float:
    if not math.isfinite(val):
        raise ValueError(f"字段 '{name}' 包含非有限数值: {val!r}")
    return val


def _load_csv_packed(csv_path: str, include_disabled: bool, contour_only: bool) -> Tuple[Dict[str, Any], os.stat_result]:
    """使用 `csv.reader` 下标索引快速解析 `_vectors.csv`（跳过空行，并返回读取句柄 `fstat`）。"""
    sort_items: List[Tuple[float, int, Tuple[Any, ...]]] = []
    with open(csv_path, "r", encoding="utf-8-sig", newline="") as f:
        fst = os.fstat(f.fileno())
        reader = csv.reader(f)
        header = next(reader, None)
        if not header:
            raise ValueError(f"轨迹 CSV '{csv_path}' 为空或缺少表头。")
        col_idx = {name: i for i, name in enumerate(header)}
        missing = [c for c in _REQUIRED_CSV_COLS if c not in col_idx]
        if missing:
            raise ValueError(f"轨迹 CSV '{csv_path}' 缺少必需列: {sorted(missing)}")

        i_ord = col_idx["exec_order"]
        i_en = col_idx["enabled"]
        i_rev = col_idx["reverse_dir"]
        i_spot = col_idx["is_spot"]
        i_x1, i_y1, i_x2, i_y2 = col_idx["x1_mm"], col_idx["y1_mm"], col_idx["x2_mm"], col_idx["y2_mm"]
        i_pw, i_sd = col_idx["power_w"], col_idx["speed_or_dwell"]
        i_bw, i_aw = col_idx["before_wait_s"], col_idx["after_wait_s"]
        i_vid = col_idx.get("vec_id")
        i_zone = col_idx.get("zone")
        i_isl = col_idx.get("island_id")
        i_rnd = col_idx.get("round_id")
        max_req_idx = max(col_idx[c] for c in _REQUIRED_CSV_COLS)

        data_row_no = 0
        for row in reader:
            if not row:
                continue
            data_row_no += 1
            if len(row) <= max_req_idx:
                raise ValueError(f"轨迹 CSV '{csv_path}' 第 {data_row_no} 行存在缺失列。")
            enabled = _parse_bool_flag(row[i_en], default=True)
            if not enabled and not include_disabled:
                continue
            raw_zone = (row[i_zone].strip().lower() if (i_zone is not None and i_zone < len(row) and row[i_zone]) else "core")
            zone = raw_zone if raw_zone in _VALID_ZONES else "core"
            if contour_only and zone not in ("contour", "support"):
                continue

            is_spot = _parse_bool_flag(row[i_spot], default=False)
            rev_dir = _parse_bool_flag(row[i_rev], default=False)
            raw_order = _check_finite_num(float(row[i_ord]), "exec_order")
            vid = int(float(row[i_vid])) if (i_vid is not None and i_vid < len(row) and row[i_vid]) else data_row_no
            isl = int(float(row[i_isl])) if (i_isl is not None and i_isl < len(row) and row[i_isl]) else 0
            rnd = int(float(row[i_rnd])) if (i_rnd is not None and i_rnd < len(row) and row[i_rnd]) else 0
            rec = (
                _check_i32(vid, "vec_id"),
                _clean_coord(float(row[i_x1]), "x1_mm"),
                _clean_coord(float(row[i_y1]), "y1_mm"),
                _clean_coord(float(row[i_x2]), "x2_mm"),
                _clean_coord(float(row[i_y2]), "y2_mm"),
                _check_finite_num(float(row[i_pw]), "power_w"),
                _check_finite_num(float(row[i_sd]), "speed_or_dwell"),
                _check_finite_num(float(row[i_bw]), "before_wait_s"),
                _check_finite_num(float(row[i_aw]), "after_wait_s"),
                ZONE_CODES.get(zone, 1),
                is_spot,
                _check_i32(isl, "island_id"),
                _check_i32(rnd, "round_id"),
                enabled,
                rev_dir,
            )
            sort_items.append((raw_order, vid, rec))

    sort_items.sort(key=lambda item: (item[0], item[1]))
    return _pack_records([it[2] for it in sort_items], "csv"), fst


def _load_txt_packed(txt_path: str) -> Tuple[Dict[str, Any], os.stat_result]:
    """快速解析 8 列机器 `.txt` 文件并打包（`source='txt'`），返回读取句柄 `fstat`。"""
    records: List[Tuple[Any, ...]] = []
    with open(txt_path, "r", encoding="utf-8") as f:
        fst = os.fstat(f.fileno())
        for line_no, raw_line in enumerate(f, start=1):
            s = raw_line.strip()
            if not s:
                continue
            parts = s.split()
            if len(parts) != 8:
                raise ValueError(f"机器文件 '{txt_path}' 第 {line_no} 行有 {len(parts)} 列，协议要求严格 8 列。")
            x1 = _clean_coord(float(parts[0]), "x1")
            y1 = _clean_coord(float(parts[1]), "y1")
            x2 = _clean_coord(float(parts[2]), "x2")
            y2 = _clean_coord(float(parts[3]), "y2")
            is_spot = (round(x1, 3) == round(x2, 3)) and (round(y1, 3) == round(y2, 3))
            records.append((
                line_no, x1, y1, x2, y2,
                _check_finite_num(float(parts[4]), "power_w"),
                _check_finite_num(float(parts[5]), "speed_or_dwell"),
                _check_finite_num(float(parts[6]), "before_wait_s"),
                _check_finite_num(float(parts[7]), "after_wait_s"),
                1, is_spot, 0, 0, True, False,
            ))
    return _pack_records(records, "txt"), fst


def read_layer_packed_cached(
    project_dir: str,
    part_id: int,
    layer_num: int,
    *,
    include_disabled: bool = False,
    contour_only: bool = False,
) -> Dict[str, Any]:
    """按 `(norm_path, st_ino, mtime_ns, size, include_disabled, contour_only)` 缓存读取单层轨迹。"""
    global _CACHE_BYTES
    csv_path = os.path.join(project_dir, "EditableVectors", f"part_{part_id}_layer_{layer_num}_vectors.csv")
    if os.path.isfile(csv_path):
        target_path, is_csv = csv_path, True
    else:
        txt_path = os.path.join(project_dir, "laser1", f"laser_1_part_{part_id}_layer_{layer_num}.txt")
        if not os.path.isfile(txt_path):
            return _empty_packed("missing")
        target_path, is_csv = txt_path, False

    norm_path = os.path.normcase(os.path.abspath(target_path))
    st = os.stat(target_path)
    eff_inc = include_disabled if is_csv else False
    eff_contour = contour_only if is_csv else False
    cache_key: _CacheKey = (norm_path, st.st_ino, st.st_mtime_ns, st.st_size, eff_inc, eff_contour)
    with _CACHE_LOCK:
        hit = _LAYER_CACHE.get(cache_key)
        if hit is not None:
            _LAYER_CACHE.move_to_end(cache_key)
            return hit

    packed, fst = _load_csv_packed(target_path, eff_inc, eff_contour) if is_csv else _load_txt_packed(target_path)
    real_key: _CacheKey = (norm_path, fst.st_ino, fst.st_mtime_ns, fst.st_size, eff_inc, eff_contour)
    with _CACHE_LOCK:
        prev = _LAYER_CACHE.pop(real_key, None)
        if prev is not None:
            _CACHE_BYTES -= int(prev.get("nbytes", 0))
        _LAYER_CACHE[real_key] = packed
        _LAYER_CACHE.move_to_end(real_key)
        _CACHE_BYTES += int(packed.get("nbytes", 0))
        while len(_LAYER_CACHE) > MAX_CACHED_LAYER_ENTRIES or (
            len(_LAYER_CACHE) > 1 and _CACHE_BYTES > MAX_CACHED_LAYER_BYTES
        ):
            _, evicted = _LAYER_CACHE.popitem(last=False)
            _CACHE_BYTES -= int(evicted.get("nbytes", 0))
        if _CACHE_BYTES < 0:
            _CACHE_BYTES = 0
    return packed


def _encode_meta_i32_bytes(meta_raw: Any) -> bytes:
    if isinstance(meta_raw, np.ndarray):
        return meta_raw.astype("<i4", copy=False).tobytes()
    for val in meta_raw:
        _check_i32(val, "meta")
    return np.asarray(meta_raw, dtype="<i4").tobytes()


def encode_compact_layers_binary(payload: Dict[str, Any]) -> bytes:
    """将 `load_compact_layers` 载荷编码为 4 字节对齐的小端 `SFX1` 二进制帧。"""
    raw_slices = payload.get("slices", [])
    header_obj = {
        "project_dir": payload["project_dir"],
        "zone_labels": payload["zone_labels"],
        "stats": payload["stats"],
        "slices": [
            {
                "part_id": int(sl["part_id"]),
                "layer_num": int(sl["layer_num"]),
                "z_mm": float(sl["z_mm"]),
                "cx_mm": float(sl["cx_mm"]),
                "cy_mm": float(sl["cy_mm"]),
                "source": str(sl["source"]),
                "count": int(sl["count"]),
            }
            for sl in raw_slices
        ],
    }
    header_bytes = json.dumps(
        header_obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    pad_hdr = (-len(header_bytes)) % 4
    chunks: List[bytes] = [
        _BINARY_MAGIC,
        struct.pack("<I", len(header_bytes)),
        header_bytes,
    ]
    if pad_hdr:
        chunks.append(b"\x00" * pad_hdr)

    for sl in raw_slices:
        cnt = int(sl["count"])
        coords_raw = sl["coords"]
        params_raw = sl["params"]
        chunks.append(
            coords_raw.astype("<f4", copy=False).tobytes()
            if isinstance(coords_raw, np.ndarray)
            else np.asarray(coords_raw, dtype="<f4").tobytes()
        )
        chunks.append(
            params_raw.astype("<f4", copy=False).tobytes()
            if isinstance(params_raw, np.ndarray)
            else np.asarray(params_raw, dtype="<f4").tobytes()
        )
        chunks.append(_encode_meta_i32_bytes(sl["meta"]))
        flags_raw = sl.get("flags")
        if flags_raw is None:
            flags_bytes = np.ones(cnt, dtype=np.uint8).tobytes()
        elif isinstance(flags_raw, np.ndarray):
            flags_bytes = flags_raw.astype(np.uint8, copy=False).tobytes()
        else:
            flags_bytes = np.asarray(flags_raw, dtype=np.uint8).tobytes()
        chunks.append(flags_bytes)
        pad_f = (-cnt) % 4
        if pad_f:
            chunks.append(b"\x00" * pad_f)

    return b"".join(chunks)
