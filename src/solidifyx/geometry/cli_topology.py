"""Magics CLI 2.0 头部与单层指令解码、几何清洗及奇偶深度嵌套拓扑重建模块。

功能职责：
    1. 解析 CLI 2.0 文件头（`$$BINARY` / `$$ASCII`、`$$UNITS`、`$$HEADEREND`）；
    2. 解码 ASCII 与 Binary 小端单层几何流（`$$POLYLINE`、`$$HATCHES`），并按 `dir=2` 及可选
       `support_entity_ids` 拆分实体闭合环、单文件闭合支撑环、开放折线与填充线段；
    3. `clean_polyline_points`: 清洗多段线中的连续重复点、微米级噪声微边及共线冗余中间点；
    4. `reconstruct_multipolygon`: 利用**面积降序 + 点包含祖先深度奇偶性**重建任意多层嵌套截面多边形。

坐标系约定：
    所有输入输出坐标均以毫米（mm）表示，可根据 `shift_xy_mm` 平移至零件局部坐标系。
"""

from __future__ import annotations

import math
import re
import struct
from typing import Dict, List, Optional, Sequence, Set, Tuple

from shapely import STRtree
from shapely.geometry import LineString, MultiPolygon, Polygon
from shapely.ops import unary_union
from shapely.validation import make_valid

from ..models import POLYLINE_CLEAN_EPS_MM

# Binary CLI 2.0 命令字常量（小端 uint16）
BIN_CMD_LAYER_LONG = 127    # float32 z
BIN_CMD_LAYER_SHORT = 128   # uint16 z
BIN_CMD_POLY_SHORT = 129    # uint16 id, dir, n, coords...
BIN_CMD_POLY_LONG = 130     # int32 id, dir, n, float32 coords...
BIN_CMD_HATCH_SHORT = 131   # uint16 id, n, coords...
BIN_CMD_HATCH_LONG = 132    # int32 id, n, float32 coords...


def parse_header_bytes(raw_bytes: bytes) -> Tuple[bool, float, int]:
    """解析 CLI 文件头部（ASCII 与 Binary 共用），返回 `(is_binary, units_mm, geom_start_offset)`。"""
    end_marker = b"$$HEADEREND"
    match = re.search(rb"\$\$HEADEREND", raw_bytes, flags=re.IGNORECASE)
    if match is None:
        raise ValueError("非法 CLI 文件：缺少 $$HEADEREND 标记。")
    idx = match.start()

    header_text = raw_bytes[:idx].decode("ascii", errors="ignore")
    is_binary = False
    units_mm = 1.0

    for raw_line in header_text.splitlines():
        line = raw_line.strip()
        upper = line.upper()
        if upper.startswith("$$BINARY"):
            is_binary = True
        elif upper.startswith("$$ASCII"):
            is_binary = False
        elif upper.startswith("$$UNITS/"):
            val_str = line.split("/", 1)[1].strip()
            try:
                units_mm = float(val_str)
            except ValueError as exc:
                raise ValueError(f"CLI $$UNITS 值非法: '{val_str}'") from exc
            if not math.isfinite(units_mm) or units_mm <= 0.0:
                raise ValueError(f"CLI $$UNITS 必须为大于 0 的有限数值（当前为 {units_mm}）。")

    # 跳过 $$HEADEREND 紧随的空白与换行符，确保二进制流指针准确对齐首条 CI 记录
    geom_start = idx + len(end_marker)
    while geom_start < len(raw_bytes) and raw_bytes[geom_start : geom_start + 1] in (b" ", b"\t", b"\r", b"\n"):
        geom_start += 1

    return is_binary, units_mm, geom_start


def _route_polyline(
    poly_id: int,
    direction: int,
    pts: List[Tuple[float, float]],
    closed_rings: List[List[Tuple[float, float]]],
    open_polylines: List[List[Tuple[float, float]]],
    support_entity_ids: Optional[Set[int]],
    out_support_rings: Optional[List[List[Tuple[float, float]]]],
    out_closed_ids: Optional[Set[int]],
) -> None:
    """按 direction 与支撑 Entity ID 规则将单条多段线分流至对应几何通道。"""
    if not pts:
        return
    if direction == 2:
        open_polylines.append(pts)
        return
    if out_closed_ids is not None:
        out_closed_ids.add(poly_id)
    if support_entity_ids and poly_id in support_entity_ids and out_support_rings is not None:
        out_support_rings.append(pts)
    else:
        closed_rings.append(pts)


def _parse_strict_cli_int(tok: str, label: str) -> int:
    """将 ASCII CLI 指令中的整数 token 严格解析为有限整数，拒绝小数与 NaN/Inf。"""
    try:
        fv = float(tok)
    except ValueError as exc:
        raise ValueError(f"ASCII CLI {label} 非法整数: '{tok}'") from exc
    if not math.isfinite(fv) or not fv.is_integer():
        raise ValueError(f"ASCII CLI {label} 必须为有限整数: '{tok}'")
    return int(fv)


def parse_ascii_layer_payload(
    text: str,
    units_mm: float,
    shift_xy_mm: Tuple[float, float] = (0.0, 0.0),
    support_entity_ids: Optional[Set[int]] = None,
    out_support_rings: Optional[List[List[Tuple[float, float]]]] = None,
    out_closed_ids: Optional[Set[int]] = None,
) -> Tuple[List[List[Tuple[float, float]]], List[List[Tuple[float, float]]], List[Tuple[float, float, float, float]]]:
    """解析 ASCII CLI 单层文本体，拆分闭合实体环、单文件支撑环、开放折线与内部填充线。"""
    sx, sy = shift_xy_mm
    closed_rings: List[List[Tuple[float, float]]] = []
    open_polylines: List[List[Tuple[float, float]]] = []
    hatch_segments: List[Tuple[float, float, float, float]] = []

    merged_lines: List[str] = []
    for raw_line in text.splitlines():
        s = raw_line.strip()
        if not s or s.startswith("//"):
            continue
        if s.startswith("$$"):
            merged_lines.append(s)
        elif merged_lines:
            merged_lines[-1] = merged_lines[-1] + " " + s

    for line in merged_lines:
        upper = line.upper()
        if upper.startswith("$$POLYLINE/"):
            nums = [tok.strip() for tok in line.split("/", 1)[1].split(",") if tok.strip()]
            if len(nums) < 5:
                continue
            poly_id = _parse_strict_cli_int(nums[0], "$$POLYLINE poly_id")
            direction = _parse_strict_cli_int(nums[1], "$$POLYLINE direction")
            n_pts = _parse_strict_cli_int(nums[2], "$$POLYLINE n_pts")
            if n_pts < 0 or len(nums) < 3 + 2 * n_pts:
                raise ValueError(f"ASCII CLI $$POLYLINE 顶点数/坐标长度非法: n_pts={n_pts}, tokens={len(nums)}")
            coord_vals = [float(v) * units_mm for v in nums[3 : 3 + 2 * n_pts]]
            if not all(math.isfinite(v) for v in coord_vals):
                raise ValueError("ASCII CLI $$POLYLINE 包含 NaN 或 Inf 坐标。")
            pts = [
                (coord_vals[k] - sx, coord_vals[k + 1] - sy)
                for k in range(0, len(coord_vals) - 1, 2)
            ]
            _route_polyline(
                poly_id, direction, pts, closed_rings, open_polylines,
                support_entity_ids, out_support_rings, out_closed_ids,
            )
        elif upper.startswith("$$HATCHES/"):
            nums = [tok.strip() for tok in line.split("/", 1)[1].split(",") if tok.strip()]
            if len(nums) < 6:
                continue
            n_hatches = _parse_strict_cli_int(nums[1], "$$HATCHES n_hatches")
            if n_hatches < 0 or len(nums) < 2 + 4 * n_hatches:
                raise ValueError(f"ASCII CLI $$HATCHES 线段数/坐标长度非法: n_hatches={n_hatches}, tokens={len(nums)}")
            coord_vals = [float(v) * units_mm for v in nums[2 : 2 + 4 * n_hatches]]
            if not all(math.isfinite(v) for v in coord_vals):
                raise ValueError("ASCII CLI $$HATCHES 包含 NaN 或 Inf 坐标。")
            for k in range(0, len(coord_vals) - 3, 4):
                hatch_segments.append(
                    (
                        coord_vals[k] - sx,
                        coord_vals[k + 1] - sy,
                        coord_vals[k + 2] - sx,
                        coord_vals[k + 3] - sy,
                    )
                )
    return closed_rings, open_polylines, hatch_segments


def parse_binary_layer_payload(
    payload: bytes,
    units_mm: float,
    shift_xy_mm: Tuple[float, float] = (0.0, 0.0),
    support_entity_ids: Optional[Set[int]] = None,
    out_support_rings: Optional[List[List[Tuple[float, float]]]] = None,
    out_closed_ids: Optional[Set[int]] = None,
) -> Tuple[List[List[Tuple[float, float]]], List[List[Tuple[float, float]]], List[Tuple[float, float, float, float]]]:
    """解析 Binary CLI 2.0 单层二进制切片体（小端字节序）。"""
    sx, sy = shift_xy_mm
    closed_rings: List[List[Tuple[float, float]]] = []
    open_polylines: List[List[Tuple[float, float]]] = []
    hatch_segments: List[Tuple[float, float, float, float]] = []

    pos = 0
    total = len(payload)
    while pos + 2 <= total:
        (ci,) = struct.unpack_from("<H", payload, pos)
        pos += 2
        if ci == BIN_CMD_LAYER_LONG:
            if pos + 4 > total:
                raise ValueError("Binary CLI LAYER_LONG 记录截断。")
            pos += 4
        elif ci == BIN_CMD_LAYER_SHORT:
            if pos + 2 > total:
                raise ValueError("Binary CLI LAYER_SHORT 记录截断。")
            pos += 2
        elif ci in (BIN_CMD_POLY_SHORT, BIN_CMD_POLY_LONG):
            fmt_hdr = "<HHH" if ci == BIN_CMD_POLY_SHORT else "<iii"
            hdr_size = 6 if ci == BIN_CMD_POLY_SHORT else 12
            val_fmt = "H" if ci == BIN_CMD_POLY_SHORT else "f"
            val_size = 2 if ci == BIN_CMD_POLY_SHORT else 4
            if pos + hdr_size > total:
                raise ValueError("Binary CLI POLYLINE 头截断。")
            poly_id, direction, n_pts = struct.unpack_from(fmt_hdr, payload, pos)
            pos += hdr_size
            if n_pts < 0 or pos + 2 * n_pts * val_size > total:
                raise ValueError(f"Binary CLI POLYLINE 顶点数/长度非法: n_pts={n_pts}。")
            coords = struct.unpack_from(f"<{2 * n_pts}{val_fmt}", payload, pos)
            pos += 2 * n_pts * val_size
            scaled = [float(c) * units_mm for c in coords]
            if not all(math.isfinite(v) for v in scaled):
                raise ValueError("Binary CLI POLYLINE 包含 NaN 或 Inf 坐标。")
            pts = [
                (scaled[k] - sx, scaled[k + 1] - sy)
                for k in range(0, 2 * n_pts, 2)
            ]
            _route_polyline(
                int(poly_id), int(direction), pts, closed_rings, open_polylines,
                support_entity_ids, out_support_rings, out_closed_ids,
            )
        elif ci in (BIN_CMD_HATCH_SHORT, BIN_CMD_HATCH_LONG):
            fmt_hdr = "<HH" if ci == BIN_CMD_HATCH_SHORT else "<ii"
            hdr_size = 4 if ci == BIN_CMD_HATCH_SHORT else 8
            val_fmt = "H" if ci == BIN_CMD_HATCH_SHORT else "f"
            val_size = 2 if ci == BIN_CMD_HATCH_SHORT else 4
            if pos + hdr_size > total:
                raise ValueError("Binary CLI HATCHES 头截断。")
            _, n_hatches = struct.unpack_from(fmt_hdr, payload, pos)
            pos += hdr_size
            if n_hatches < 0 or pos + 4 * n_hatches * val_size > total:
                raise ValueError(f"Binary CLI HATCHES 线段数/长度非法: n_hatches={n_hatches}。")
            coords = struct.unpack_from(f"<{4 * n_hatches}{val_fmt}", payload, pos)
            pos += 4 * n_hatches * val_size
            scaled = [float(c) * units_mm for c in coords]
            if not all(math.isfinite(v) for v in scaled):
                raise ValueError("Binary CLI HATCHES 包含 NaN 或 Inf 坐标。")
            for k in range(0, 4 * n_hatches, 4):
                hatch_segments.append(
                    (
                        scaled[k] - sx,
                        scaled[k + 1] - sy,
                        scaled[k + 2] - sx,
                        scaled[k + 3] - sy,
                    )
                )
        else:
            raise ValueError(f"Binary CLI 遇到未知命令字 CI={ci}（偏移 {pos - 2}）。")

    return closed_rings, open_polylines, hatch_segments


def clean_polyline_points(
    pts: Sequence[Tuple[float, float]],
    eps_mm: float = POLYLINE_CLEAN_EPS_MM,
) -> List[Tuple[float, float]]:
    """清洗多段线中的连续重复点、低于阈值微边及共线冗余中间点。"""
    if len(pts) < 2:
        return list(pts)

    dedup: List[Tuple[float, float]] = [pts[0]]
    for px, py in pts[1:]:
        lx, ly = dedup[-1]
        if math.hypot(px - lx, py - ly) > eps_mm:
            dedup.append((px, py))

    # 若首尾闭合重合，移除末点以便统一按环形处理
    if len(dedup) >= 2 and math.hypot(dedup[-1][0] - dedup[0][0], dedup[-1][1] - dedup[0][1]) <= eps_mm:
        dedup.pop()

    if len(dedup) < 3:
        return dedup

    simp = LineString(dedup + [dedup[0]]).simplify(eps_mm, preserve_topology=True)
    coords = list(simp.coords)
    if len(coords) >= 4:
        return [(float(x), float(y)) for x, y in coords[:-1]]
    return dedup


def _collect_valid_polygons(geom, min_area: float, out: List[Polygon]) -> None:
    """递归提取 Shapely 复合几何中面积大于 `min_area` 的有效 `Polygon`。"""
    if geom is None or geom.is_empty:
        return
    if isinstance(geom, Polygon):
        if geom.area > min_area:
            out.append(geom)
    elif hasattr(geom, "geoms"):
        for sub in geom.geoms:
            _collect_valid_polygons(sub, min_area, out)


def _ensure_multipolygon(geom, min_area: float = 1e-9) -> MultiPolygon:
    """将任意 Shapely 几何体规整为仅包含有效、无重叠/共边冲突面域的 MultiPolygon。"""
    if geom is None or geom.is_empty:
        return MultiPolygon()
    if not geom.is_valid:
        geom = make_valid(geom)
    if geom.is_empty:
        return MultiPolygon()
    if isinstance(geom, Polygon):
        return MultiPolygon([geom]) if geom.area > min_area else MultiPolygon()
    if isinstance(geom, MultiPolygon):
        polys = [p for p in geom.geoms if p.area > min_area]
        return MultiPolygon(polys) if polys else MultiPolygon()
    polys: List[Polygon] = []
    _collect_valid_polygons(geom, min_area, polys)
    if not polys:
        return MultiPolygon()
    if len(polys) == 1:
        return MultiPolygon(polys)
    merged = unary_union(polys)
    if not merged.is_valid:
        merged = make_valid(merged)
    final_polys: List[Polygon] = []
    _collect_valid_polygons(merged, min_area, final_polys)
    return MultiPolygon(final_polys) if final_polys else MultiPolygon()


def reconstruct_multipolygon(rings: Sequence[Sequence[Tuple[float, float]]]) -> MultiPolygon:
    """基于奇偶深度包含树（Containment Tree）重建任意多层嵌套截面多边形。"""
    valid_rings: List[Tuple[float, List[Tuple[float, float]], Polygon]] = []
    for raw_ring in rings:
        cleaned = clean_polyline_points(raw_ring)
        if len(cleaned) < 3:
            continue
        poly = Polygon(cleaned)
        if not poly.is_valid:
            repaired = make_valid(poly)
            for sub in _ensure_multipolygon(repaired, min_area=1e-8).geoms:
                ext_coords = list(sub.exterior.coords)[:-1]
                if len(ext_coords) >= 3 and sub.area > 1e-8:
                    ext_poly = Polygon(ext_coords)
                    valid_rings.append((ext_poly.area, ext_coords, ext_poly))
                for interior in sub.interiors:
                    int_coords = list(interior.coords)[:-1]
                    if len(int_coords) >= 3:
                        int_poly = Polygon(int_coords)
                        if int_poly.area > 1e-8:
                            valid_rings.append((int_poly.area, int_coords, int_poly))
        elif poly.area > 1e-8:
            valid_rings.append((float(poly.area), cleaned, poly))

    if not valid_rings:
        return MultiPolygon()

    valid_rings.sort(key=lambda item: item[0], reverse=True)
    # 剔除完全重合或近重合的重复环，防止奇偶嵌套深度把实体误翻成孔洞
    dedup_rings: List[Tuple[float, List[Tuple[float, float]], Polygon]] = []
    for cand in valid_rings:
        ca, _, cp = cand
        cb = cp.bounds
        is_dup = False
        for ka, _, kp in reversed(dedup_rings):
            if ca < 0.999 * ka:
                break
            kb = kp.bounds
            if (
                abs(cb[0] - kb[0]) > 1e-2 or abs(cb[1] - kb[1]) > 1e-2
                or abs(cb[2] - kb[2]) > 1e-2 or abs(cb[3] - kb[3]) > 1e-2
            ):
                continue
            inter = kp.intersection(cp)
            if not inter.is_empty and inter.area >= 0.999 * max(ca, ka):
                is_dup = True
                break
        if not is_dup:
            dedup_rings.append(cand)
    valid_rings = dedup_rings

    # 构建面积降序的空间索引（>=20 个环时启用 STRtree 加速），统计每个环的真包含祖先深度
    # 偶数深度为外轮廓（实心域），奇数深度为内孔（挖空域）
    n = len(valid_rings)
    depths: List[int] = [0] * n
    parents: List[Optional[int]] = [None] * n

    ring_polys = [item[2] for item in valid_rings]
    tree = STRtree(ring_polys) if n >= 20 else None
    for i in range(n):
        poly_i = ring_polys[i]
        bi = poly_i.bounds
        cand_indices = (
            sorted(int(j) for j in tree.query(poly_i) if int(j) < i)
            if tree is not None
            else range(i)
        )
        ancestors: List[int] = []
        for j in cand_indices:
            pj = ring_polys[j]
            bj = pj.bounds
            if bi[0] < bj[0] - 1e-6 or bi[1] < bj[1] - 1e-6 or bi[2] > bj[2] + 1e-6 or bi[3] > bj[3] + 1e-6:
                continue
            if pj.covers(poly_i):
                ancestors.append(j)
            else:
                inter = pj.intersection(poly_i)
                if not inter.is_empty and inter.area >= 0.999 * poly_i.area:
                    ancestors.append(j)
        depths[i] = len(ancestors)
        if ancestors:
            parents[i] = ancestors[-1]

    holes_by_shell: Dict[int, List[List[Tuple[float, float]]]] = {
        i: [] for i in range(n) if depths[i] % 2 == 0
    }
    for i in range(n):
        if depths[i] % 2 == 1 and parents[i] is not None and parents[i] in holes_by_shell:
            holes_by_shell[parents[i]].append(valid_rings[i][1])

    polygons: List[Polygon] = []
    for shell_idx, hole_list in holes_by_shell.items():
        poly = Polygon(valid_rings[shell_idx][1], holes=hole_list)
        if not poly.is_valid:
            polygons.extend(_ensure_multipolygon(make_valid(poly)).geoms)
        elif poly.area > 1e-8:
            polygons.append(poly)

    if not polygons:
        return MultiPolygon()
    if len(polygons) == 1:
        return MultiPolygon(polygons)
    return _ensure_multipolygon(unary_union(polygons))
