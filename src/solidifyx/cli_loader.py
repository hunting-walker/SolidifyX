"""Magics CLI 2.0 双格式读取器、双 Pass 流式索引、全局 Z 对齐与奇偶嵌套拓扑重建。

功能职责：
    1. 自动识别并解析 **ASCII CLI 2.0** 与 **Binary CLI 2.0**（小端二进制流），按 `$$UNITS` 统一换算为毫米（mm）；
    2. 执行 **Pass 1 轻量扫描**：仅记录每层的字节偏移与全局 Z 高度，同时流式累加轻量 2D XY 投影轮廓供布局干涉检测；
    3. 构建 **全局 Z 轴统一网格（GlobalZGrid）**：汇总实体与支撑 `.cli` 层高（容差 `1e-4 mm`），推算逐层名义层厚（um）；
    4. 执行 **Pass 2 按需切片加载**：按字节偏移精确读取单层截面，清洗退化微边并通过**奇偶深度包含树**重建任意嵌套（岛中孔、孔中岛）的规范化 `shapely.MultiPolygon`。

坐标系约定：
    - 读取阶段原始坐标为切片文件坐标系（mm）；可通过 `shift_xy_mm` 参数就地平移至零件局部坐标系（原点居中）。
"""

from __future__ import annotations

import hashlib
import math
import os
import struct
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Set, Tuple

from shapely.geometry import LineString, MultiPolygon, Polygon
from shapely.ops import unary_union

from .cli_topology import (
    BIN_CMD_HATCH_LONG,
    BIN_CMD_HATCH_SHORT,
    BIN_CMD_LAYER_LONG,
    BIN_CMD_LAYER_SHORT,
    BIN_CMD_POLY_LONG,
    BIN_CMD_POLY_SHORT,
    _ensure_multipolygon,
    clean_polyline_points,
    parse_ascii_layer_payload,
    parse_binary_layer_payload,
    parse_header_bytes,
    reconstruct_multipolygon,
)
from .models import Z_MERGE_TOLERANCE_MM

_BIN_CMD_LAYER_LONG = BIN_CMD_LAYER_LONG
_BIN_CMD_LAYER_SHORT = BIN_CMD_LAYER_SHORT
_BIN_CMD_POLY_SHORT = BIN_CMD_POLY_SHORT
_BIN_CMD_POLY_LONG = BIN_CMD_POLY_LONG
_BIN_CMD_HATCH_SHORT = BIN_CMD_HATCH_SHORT
_BIN_CMD_HATCH_LONG = BIN_CMD_HATCH_LONG
_parse_header_bytes = parse_header_bytes
_parse_ascii_layer_payload = parse_ascii_layer_payload
_parse_binary_layer_payload = parse_binary_layer_payload


@dataclass
class CliLayerSpan:
    """单个 CLI 文件内某一层的字节定位索引。"""

    z_mm: float
    start_offset: int
    end_offset: int
    extra_byte_ranges: Tuple[Tuple[int, int], ...] = ()


@dataclass
class CliFileIndex:
    """Pass 1 扫描产出的轻量 CLI 文件索引与 XY 投影轮廓（不常驻全件几何）。"""

    file_path: str
    is_binary: bool
    units_mm: float
    layers: List[CliLayerSpan] = field(default_factory=list)
    xy_bounds_mm: Tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    xy_footprint: MultiPolygon = field(default_factory=MultiPolygon)

    @property
    def center_xy_mm(self) -> Tuple[float, float]:
        """返回文件自身全局包围盒中心 `(cx, cy)`（mm）。"""
        xmin, ymin, xmax, ymax = self.xy_bounds_mm
        return ((xmin + xmax) / 2.0, (ymin + ymax) / 2.0)


@dataclass
class GlobalZGrid:
    """跨文件（实体 + 支撑 + 多零件）对齐后的全局统一 Z 网格映射表。"""

    layer_z_mm: Dict[int, float]
    layer_thickness_um: List[float]
    total_layers: int

    def match_global_layer(self, z_mm: float, tol_mm: float = Z_MERGE_TOLERANCE_MM) -> int:
        """将给定 Z 高度（mm）匹配至全局整数层号 `1..total_layers`。"""
        best_layer = -1
        best_dist = float("inf")
        for lyr, gz in self.layer_z_mm.items():
            dist = abs(z_mm - gz)
            if dist <= tol_mm and dist < best_dist:
                best_dist = dist
                best_layer = lyr
        if best_layer < 0:
            raise ValueError(f"Z 高度 {z_mm:.6f} mm 无法匹配全局 Z 网格（容差 {tol_mm} mm）。")
        return best_layer


@dataclass
class SliceGeometry:
    """Pass 2 按需读取的单个全局层平面几何切片结果（零件局部或原始坐标）。"""

    global_layer: int
    z_mm: float
    solid_poly: MultiPolygon
    open_polylines: List[List[Tuple[float, float]]] = field(default_factory=list)
    hatch_segments: List[Tuple[float, float, float, float]] = field(default_factory=list)
    support_poly: MultiPolygon = field(default_factory=MultiPolygon)


# Pass 1 索引扫描、全局 Z 网格对齐与 Pass 2 按需加载公开 API
# ==============================================================================
def index_cli_file(file_path: str) -> CliFileIndex:
    """Pass 1 轻量扫描 CLI 文件：建立层字节偏移索引并采集 2D XY 投影轮廓。

    参数：
        file_path: Magics 导出的 `.cli`（ASCII 或 Binary）文件路径。

    返回：
        `CliFileIndex` 索引对象（仅保存层偏移、全局包围盒与投影并集，不常驻逐层切片）。
    """
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"找不到 CLI 文件: {file_path}")

    with open(file_path, "rb") as f:
        raw_bytes = f.read()

    is_binary, units_mm, geom_start = _parse_header_bytes(raw_bytes)
    spans: List[CliLayerSpan] = []

    if not is_binary:
        # 逐行字节扫描 $$LAYER/ 与 $$GEOMETRYEND 偏移位置
        pos = geom_start
        total_len = len(raw_bytes)
        curr_z: Optional[float] = None
        curr_start: int = geom_start
        while pos < total_len:
            nl = raw_bytes.find(b"\n", pos)
            line_end = total_len if nl < 0 else nl + 1
            line_text = raw_bytes[pos:line_end].decode("ascii", errors="ignore").strip()
            upper = line_text.upper()
            if upper.startswith("$$LAYER/"):
                if curr_z is not None:
                    spans.append(CliLayerSpan(z_mm=curr_z, start_offset=curr_start, end_offset=pos))
                curr_z = float(line_text.split("/", 1)[1].strip()) * units_mm
                if not math.isfinite(curr_z):
                    raise ValueError(f"ASCII CLI $$LAYER Z 高度非有限数值: '{line_text}'")
                curr_start = line_end
            elif upper.startswith("$$GEOMETRYEND"):
                if curr_z is not None:
                    spans.append(CliLayerSpan(z_mm=curr_z, start_offset=curr_start, end_offset=pos))
                    curr_z = None
                break
            pos = line_end
        if curr_z is not None:
            spans.append(CliLayerSpan(z_mm=curr_z, start_offset=curr_start, end_offset=total_len))
    else:
        # Binary 流轻量扫过 CI，仅记录层头偏移并跳过坐标载荷
        pos = geom_start
        total_len = len(raw_bytes)
        curr_z = None
        curr_start = geom_start
        while pos + 2 <= total_len:
            cmd_pos = pos
            (ci,) = struct.unpack_from("<H", raw_bytes, pos)
            pos += 2
            if ci == _BIN_CMD_LAYER_LONG:
                if pos + 4 > total_len:
                    raise ValueError("Binary CLI LAYER_LONG 记录截断。")
                (z_raw,) = struct.unpack_from("<f", raw_bytes, pos)
                pos += 4
                if curr_z is not None:
                    spans.append(CliLayerSpan(z_mm=curr_z, start_offset=curr_start, end_offset=cmd_pos))
                curr_z = float(z_raw) * units_mm
                if not math.isfinite(curr_z):
                    raise ValueError("Binary CLI LAYER_LONG Z 高度为 NaN/Inf。")
                curr_start = pos
            elif ci == _BIN_CMD_LAYER_SHORT:
                if pos + 2 > total_len:
                    raise ValueError("Binary CLI LAYER_SHORT 记录截断。")
                (z_raw,) = struct.unpack_from("<H", raw_bytes, pos)
                pos += 2
                if curr_z is not None:
                    spans.append(CliLayerSpan(z_mm=curr_z, start_offset=curr_start, end_offset=cmd_pos))
                curr_z = float(z_raw) * units_mm
                curr_start = pos
            elif ci == _BIN_CMD_POLY_SHORT:
                if pos + 6 > total_len:
                    raise ValueError("Binary CLI POLY_SHORT 头截断。")
                _, _, n_pts = struct.unpack_from("<HHH", raw_bytes, pos)
                if pos + 6 + 4 * n_pts > total_len:
                    raise ValueError("Binary CLI POLY_SHORT 数据越界。")
                pos += 6 + 4 * n_pts
            elif ci == _BIN_CMD_POLY_LONG:
                if pos + 12 > total_len:
                    raise ValueError("Binary CLI POLY_LONG 头截断。")
                _, _, n_pts = struct.unpack_from("<iii", raw_bytes, pos)
                if n_pts < 0 or pos + 12 + 8 * n_pts > total_len:
                    raise ValueError(f"Binary CLI POLY_LONG 顶点数/长度非法: n_pts={n_pts}。")
                pos += 12 + 8 * n_pts
            elif ci == _BIN_CMD_HATCH_SHORT:
                if pos + 4 > total_len:
                    raise ValueError("Binary CLI HATCH_SHORT 头截断。")
                _, n_h = struct.unpack_from("<HH", raw_bytes, pos)
                if pos + 4 + 8 * n_h > total_len:
                    raise ValueError("Binary CLI HATCH_SHORT 数据越界。")
                pos += 4 + 8 * n_h
            elif ci == _BIN_CMD_HATCH_LONG:
                if pos + 8 > total_len:
                    raise ValueError("Binary CLI HATCH_LONG 头截断。")
                _, n_h = struct.unpack_from("<ii", raw_bytes, pos)
                if n_h < 0 or pos + 8 + 16 * n_h > total_len:
                    raise ValueError(f"Binary CLI HATCH_LONG 线段数/长度非法: n_h={n_h}。")
                pos += 8 + 16 * n_h
            else:
                raise ValueError(f"Binary CLI 索引扫描遇到未知命令字 CI={ci}。")
        if curr_z is not None:
            spans.append(CliLayerSpan(z_mm=curr_z, start_offset=curr_start, end_offset=total_len))

    if not spans:
        raise ValueError(f"CLI 文件 '{file_path}' 中未解析到任何 $$LAYER 层数据。")

    # 边扫边合并轻量 2D XY 投影轮廓，确保仅在内存中维持当前层与累积投影并集
    footprint_polys: List[Polygon] = []
    xmin, ymin = float("inf"), float("inf")
    xmax, ymax = float("-inf"), float("-inf")
    seen_chunks: Set[bytes] = set()

    for sp in spans:
        chunk = raw_bytes[sp.start_offset : sp.end_offset]
        chunk_sig = hashlib.blake2b(chunk, digest_size=16).digest()
        if chunk_sig in seen_chunks:
            continue
        seen_chunks.add(chunk_sig)
        if is_binary:
            closed, open_pl, hatches = _parse_binary_layer_payload(chunk, units_mm)
        else:
            closed, open_pl, hatches = _parse_ascii_layer_payload(
                chunk.decode("ascii", errors="ignore"), units_mm
            )
        for ring in closed + open_pl:
            for x, y in ring:
                xmin = min(xmin, x)
                ymin = min(ymin, y)
                xmax = max(xmax, x)
                ymax = max(ymax, y)
        for x1, y1, x2, y2 in hatches:
            xmin = min(xmin, x1, x2)
            ymin = min(ymin, y1, y2)
            xmax = max(xmax, x1, x2)
            ymax = max(ymax, y1, y2)

        layer_mp = reconstruct_multipolygon(closed)
        if not layer_mp.is_empty:
            footprint_polys.extend(layer_mp.geoms)
        open_geoms = [LineString(pl).buffer(0.04) for pl in open_pl if len(pl) >= 2] + [
            LineString([(x1, y1), (x2, y2)]).buffer(0.04) for x1, y1, x2, y2 in hatches
        ]
        if open_geoms:
            footprint_polys.extend(_ensure_multipolygon(unary_union(open_geoms)).geoms)
        if len(footprint_polys) >= 32:
            footprint_polys = list(_ensure_multipolygon(unary_union(footprint_polys)).geoms)

    if not math.isfinite(xmin):
        bounds = (0.0, 0.0, 0.0, 0.0)
    else:
        bounds = (xmin, ymin, xmax, ymax)

    xy_footprint = _ensure_multipolygon(unary_union(footprint_polys)) if footprint_polys else MultiPolygon()
    return CliFileIndex(
        file_path=os.path.abspath(file_path),
        is_binary=is_binary,
        units_mm=units_mm,
        layers=spans,
        xy_bounds_mm=bounds,
        xy_footprint=xy_footprint,
    )


def build_global_z_grid(
    indices: Sequence[CliFileIndex],
    fallback_thickness_um: float = 30.0,
) -> GlobalZGrid:
    """汇总全部实体与支撑 CLI 索引的 Z 高度，建立全局统一整数层表 `1..N`。

    原理说明：
        多零件混排或实体/支撑分文件导出时，不能依赖各自文件内的切片序号，
        必须按物理 Z 高度归并（容差 `1e-4 mm`），再推导每层名义层厚（um）。
    """
    all_z = sorted(sp.z_mm for idx in indices for sp in idx.layers)
    if not all_z:
        raise ValueError("无法构建全局 Z 网格：所有 CLI 文件均无有效层。")

    unique_z: List[float] = [all_z[0]]
    for z in all_z[1:]:
        if abs(z - unique_z[-1]) > Z_MERGE_TOLERANCE_MM:
            unique_z.append(z)

    layer_z_mm = {i + 1: z for i, z in enumerate(unique_z)}
    thicknesses_um: List[float] = []
    if len(unique_z) == 1:
        # 单层切片无法通过差分求层厚，回退使用 CSV 配置值
        thicknesses_um.append(float(fallback_thickness_um))
    else:
        first_dz_um = (unique_z[1] - unique_z[0]) * 1000.0
        z0_um = unique_z[0] * 1000.0
        # 兼容首层导出为 z=0、z=1*h，以及零件在 Magics 中悬空切片 (z_min >> first_dz) 三种情形
        layer1_thick = z0_um if (1.0 < z0_um <= 1.6 * first_dz_um) else first_dz_um
        thicknesses_um.append(max(round(layer1_thick, 3), 1.0))
        for k in range(1, len(unique_z)):
            dz_um = (unique_z[k] - unique_z[k - 1]) * 1000.0
            thicknesses_um.append(max(round(dz_um, 3), 1.0))

    return GlobalZGrid(layer_z_mm=layer_z_mm, layer_thickness_um=thicknesses_um, total_layers=len(unique_z))


def map_index_to_global_layers(cli_index: CliFileIndex, z_grid: GlobalZGrid) -> Dict[int, CliLayerSpan]:
    """将单个 CLI 文件的局部切片映射至全局整数层号字典 `{global_layer: CliLayerSpan}`。"""
    mapping: Dict[int, CliLayerSpan] = {}
    for span in cli_index.layers:
        g_layer = z_grid.match_global_layer(span.z_mm)
        if g_layer in mapping:
            prev = mapping[g_layer]
            mapping[g_layer] = CliLayerSpan(
                z_mm=prev.z_mm,
                start_offset=prev.start_offset,
                end_offset=prev.end_offset,
                extra_byte_ranges=prev.extra_byte_ranges + ((span.start_offset, span.end_offset),),
            )
        else:
            mapping[g_layer] = span
    return mapping


def read_cli_slice(
    cli_index: CliFileIndex,
    span: CliLayerSpan,
    global_layer: int,
    shift_xy_mm: Tuple[float, float] = (0.0, 0.0),
    support_entity_ids: Optional[Sequence[int]] = None,
) -> SliceGeometry:
    """Pass 2 按字节偏移精确加载单层截面，并完成清洗与奇偶嵌套拓扑重建。

    参数：
        cli_index: Pass 1 扫描得到的 CLI 文件索引。
        span: 目标层对应的字节偏移区间。
        global_layer: 目标全局整数层号。
        shift_xy_mm: 平移原点偏移 `(cx, cy)`（mm），输出坐标自动减去该中心转为零件局部坐标。
        support_entity_ids: 可选单文件 CLI 支撑 Entity/Poly ID 集合，命中者分流至 `support_poly`。

    返回：
        包含规范化 `MultiPolygon` 实体截面、`support_poly` 支撑截面及开放支撑轨迹的 `SliceGeometry`。
    """
    sup_id_set: Optional[Set[int]] = set(support_entity_ids) if support_entity_ids else None
    closed: List[List[Tuple[float, float]]] = []
    open_pl: List[List[Tuple[float, float]]] = []
    hatches: List[Tuple[float, float, float, float]] = []
    support_closed: List[List[Tuple[float, float]]] = []

    byte_ranges = [(span.start_offset, span.end_offset), *span.extra_byte_ranges]
    with open(cli_index.file_path, "rb") as f:
        for s_off, e_off in byte_ranges:
            f.seek(s_off)
            chunk = f.read(e_off - s_off)
            if cli_index.is_binary:
                c_part, o_part, h_part = _parse_binary_layer_payload(
                    chunk, cli_index.units_mm, shift_xy_mm=shift_xy_mm,
                    support_entity_ids=sup_id_set, out_support_rings=support_closed,
                )
            else:
                c_part, o_part, h_part = _parse_ascii_layer_payload(
                    chunk.decode("ascii", errors="ignore"), cli_index.units_mm, shift_xy_mm=shift_xy_mm,
                    support_entity_ids=sup_id_set, out_support_rings=support_closed,
                )
            closed.extend(c_part)
            open_pl.extend(o_part)
            hatches.extend(h_part)

    solid_poly = reconstruct_multipolygon(closed)
    support_poly = reconstruct_multipolygon(support_closed) if support_closed else MultiPolygon()
    return SliceGeometry(
        global_layer=global_layer,
        z_mm=span.z_mm,
        solid_poly=solid_poly,
        open_polylines=open_pl,
        hatch_segments=hatches,
        support_poly=support_poly,
    )


@dataclass
class CliInspectionSummary:
    """CLI 文件向导预检摘要（用于 GUI 导入向导即时展示尺寸、层数与支撑 Entity ID）。"""

    file_path: str
    is_binary: bool
    units_mm: float
    layer_count: int
    z_min_mm: float
    z_max_mm: float
    inferred_thickness_um: float
    xy_bounds_mm: Tuple[float, float, float, float]
    size_x_mm: float
    size_y_mm: float
    closed_entity_ids: List[int]
    has_open_polylines: bool
    has_hatches: bool

    @property
    def is_floating_z(self) -> bool:
        """首层是否显著悬空于基板 Z=0 之上（通常提示漏导底部支撑或未贴底）。"""
        return self.layer_count > 0 and (self.z_min_mm * 1000.0) > max(
            1.6 * self.inferred_thickness_um, 100.0
        )


def inspect_cli_summary(
    file_path: str,
    fallback_thickness_um: float = 30.0,
) -> CliInspectionSummary:
    """预检 Magics `.cli` 切片文件摘要：Z 范围、推导层厚、XY 尺寸及封闭实体 ID 列表。

    用途：
        供“新建工程 / 导入 .cli 向导”在导入瞬间提示构件包络尺寸与内部 `Entity IDs`，
        方便科研人员确认是否混含单文件闭合支撑 `Support_entity_ids`。
    """
    idx = index_cli_file(file_path)
    z_vals = [sp.z_mm for sp in idx.layers]
    z_min = min(z_vals) if z_vals else 0.0
    z_max = max(z_vals) if z_vals else 0.0

    # 计算相邻唯一层高差值之中位数作为代表层厚（um）
    uniq_z = sorted(set(round(z, 5) for z in z_vals))
    if len(uniq_z) >= 2:
        diffs_um = sorted(round((uniq_z[k] - uniq_z[k - 1]) * 1000.0, 2) for k in range(1, len(uniq_z)) if uniq_z[k] > uniq_z[k - 1])
        thick_um = diffs_um[len(diffs_um) // 2] if diffs_um else float(fallback_thickness_um)
    else:
        thick_um = float(fallback_thickness_um)

    closed_ids: Set[int] = set()
    has_open = False
    has_hatch = False

    with open(idx.file_path, "rb") as f:
        for sp in idx.layers:
            f.seek(sp.start_offset)
            chunk = f.read(sp.end_offset - sp.start_offset)
            if idx.is_binary:
                _, open_pl, hatches = parse_binary_layer_payload(
                    chunk, idx.units_mm, out_closed_ids=closed_ids
                )
            else:
                _, open_pl, hatches = parse_ascii_layer_payload(
                    chunk.decode("ascii", errors="ignore"), idx.units_mm, out_closed_ids=closed_ids
                )
            if open_pl:
                has_open = True
            if hatches:
                has_hatch = True

    xmin, ymin, xmax, ymax = idx.xy_bounds_mm
    return CliInspectionSummary(
        file_path=idx.file_path,
        is_binary=idx.is_binary,
        units_mm=idx.units_mm,
        layer_count=len(idx.layers),
        z_min_mm=round(z_min, 4),
        z_max_mm=round(z_max, 4),
        inferred_thickness_um=round(thick_um, 2),
        xy_bounds_mm=idx.xy_bounds_mm,
        size_x_mm=round(max(0.0, xmax - xmin), 3),
        size_y_mm=round(max(0.0, ymax - ymin), 3),
        closed_entity_ids=sorted(closed_ids),
        has_open_polylines=has_open,
        has_hatches=has_hatch,
    )
