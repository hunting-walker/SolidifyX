"""多零件基板自动归中与基于真实多边形的三级碰撞检测模块。

功能职责：
    1. 计算每个零件的局部坐标系平移偏置 `(shift_x_mm, shift_y_mm)` 及最终写入 `laser_1_position.txt`
       的基板全局坐标 `(cx_mm, cy_mm)`：
       - `cli` + `keep_magics`: 自动取实体（含支撑）XY 投影包围盒中心为全局位置，确保多零件天然对齐；
       - `cli` + `override`: 零件局部归中至 `(0, 0)`，并摆放到 CSV 指定的 `(Part_coordinate_x, Part_coordinate_y)`；
       - `rect`: 沿用 v1.0 中心定义与 CSV 坐标；
    2. 基于零件真实 `MultiPolygon` 投影轮廓执行三级基板布局检查：
       - **A 级严重碰撞（collisions）**：XY 真实多边形交集面积 > 0 且存在重叠层；
       - **B 级仅 XY 重叠（xy_only）**：XY 投影交叠但 Z 层区间错开；
       - **C 级超基板（out_of_bounds）**：零件多边形外框超出 `[-Base_plate_x/2, +Base_plate_x/2]`。
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from shapely.affinity import rotate as shapely_rotate
from shapely.affinity import translate as shapely_translate
from shapely.geometry import MultiPolygon, Polygon, box
from shapely.ops import unary_union

from .cli_loader import (
    CliFileIndex,
    CliLayerSpan,
    GlobalZGrid,
    build_global_z_grid,
    index_cli_file,
    map_index_to_global_layers,
)
from .geometry_ops import SlidingSliceWindow, _ensure_multipolygon
from ..models import EPSILON, LINE_MELT_STRATEGIES, GlobalConfig, PartConfig


@dataclass
class PartPlacement:
    """单个零件在基板上的空间定位与全局投影轮廓信息。"""

    part_id: int
    local_shift_xy_mm: Tuple[float, float]
    global_cx_mm: float
    global_cy_mm: float
    layer_start: int
    layer_end: int
    global_footprint: MultiPolygon


@dataclass
class LayoutConflictReport:
    """多零件基板排布三级冲突检测报告。"""

    collisions: List[Tuple[int, int, float]] = field(default_factory=list)
    xy_only: List[Tuple[int, int, float]] = field(default_factory=list)
    out_of_bounds: List[Tuple[int, str]] = field(default_factory=list)

    @property
    def has_severe_collision(self) -> bool:
        """是否存在 XY 与层数同时重叠的 A 级碰撞。"""
        return len(self.collisions) > 0

    def format_summary(self) -> str:
        """生成纯中文基板布局检测报告文本。"""
        lines: List[str] = []
        if self.collisions:
            for p1, p2, area in self.collisions:
                lines.append(f"[严重碰撞] 零件 {p1} 与零件 {p2} 在 XY 平面与层区间同时重叠（面积 {area:.3f} mm²）")
        if self.xy_only:
            for p1, p2, area in self.xy_only:
                lines.append(f"[投影重叠] 零件 {p1} 与零件 {p2} 投影交叠但层区间错开（面积 {area:.3f} mm²）")
        if self.out_of_bounds:
            for pid, reason in self.out_of_bounds:
                lines.append(f"[超出基板] 零件 {pid}：{reason}")
        if not lines:
            return "排布检查通过：所有零件均位于基板安全范围内且无空间干涉。"
        return "\n".join(lines)


def build_rect_footprint(part_cfg: PartConfig) -> MultiPolygon:
    """构建 `rect` 模式零件的局部外轮廓包络多边形（含 contour_offset 与旋转）。"""
    hx = part_cfg.sample_size_x_mm / 2.0
    hy = part_cfg.sample_size_y_mm / 2.0
    if part_cfg.switch_contour == 1 and part_cfg.contour_offset_mm > 0.0:
        hx += part_cfg.contour_offset_mm
        hy += part_cfg.contour_offset_mm
    rect_poly: Polygon = box(-hx, -hy, hx, hy)
    if part_cfg.melt_strategy in LINE_MELT_STRATEGIES and abs(part_cfg.rotate_angle_deg) > EPSILON:
        rect_poly = shapely_rotate(rect_poly, -part_cfg.rotate_angle_deg, origin=(0.0, 0.0))
    return MultiPolygon([rect_poly])


def compute_part_placement(
    part_cfg: PartConfig,
    entity_index: Optional[CliFileIndex],
    support_index: Optional[CliFileIndex],
    layer_start: int,
    layer_end: int,
) -> PartPlacement:
    """计算单个零件的局部原点平移量、全局位置坐标与基板全局投影轮廓。"""
    if part_cfg.geometry_source == "cli":
        if entity_index is None:
            raise ValueError(f"[Part {part_cfg.part_id}] cli 模式缺少实体 CLI 索引。")
        footprint_pieces: List[MultiPolygon] = []
        if not entity_index.xy_footprint.is_empty:
            footprint_pieces.append(entity_index.xy_footprint)
        if support_index is not None and not support_index.xy_footprint.is_empty:
            footprint_pieces.append(support_index.xy_footprint)
        footprint = (
            _ensure_multipolygon(unary_union(footprint_pieces))
            if footprint_pieces
            else MultiPolygon()
        )
        if footprint.is_empty:
            xmin, ymin, xmax, ymax = entity_index.xy_bounds_mm
            if support_index is not None and support_index.xy_bounds_mm != (0.0, 0.0, 0.0, 0.0):
                sxmin, symin, sxmax, symax = support_index.xy_bounds_mm
                if entity_index.xy_bounds_mm == (0.0, 0.0, 0.0, 0.0):
                    xmin, ymin, xmax, ymax = sxmin, symin, sxmax, symax
                else:
                    xmin, ymin = min(xmin, sxmin), min(ymin, symin)
                    xmax, ymax = max(xmax, sxmax), max(ymax, symax)
            if (xmax - xmin) > 1e-6 and (ymax - ymin) > 1e-6:
                footprint = MultiPolygon([box(xmin, ymin, xmax, ymax)])
        else:
            xmin, ymin, xmax, ymax = footprint.bounds

        center_x = (xmin + xmax) / 2.0
        center_y = (ymin + ymax) / 2.0
        if part_cfg.coordinate_mode == "keep_magics":
            global_cx, global_cy = center_x, center_y
        else:
            global_cx, global_cy = part_cfg.cx_mm, part_cfg.cy_mm

        local_footprint = (
            shapely_translate(footprint, xoff=-center_x, yoff=-center_y)
            if not footprint.is_empty
            else MultiPolygon()
        )
        global_footprint = (
            shapely_translate(local_footprint, xoff=global_cx, yoff=global_cy)
            if not local_footprint.is_empty
            else MultiPolygon()
        )
        return PartPlacement(
            part_id=part_cfg.part_id,
            local_shift_xy_mm=(center_x, center_y),
            global_cx_mm=global_cx,
            global_cy_mm=global_cy,
            layer_start=layer_start,
            layer_end=layer_end,
            global_footprint=global_footprint,
        )

    local_fp = build_rect_footprint(part_cfg)
    global_fp = shapely_translate(local_fp, xoff=part_cfg.cx_mm, yoff=part_cfg.cy_mm)
    return PartPlacement(
        part_id=part_cfg.part_id,
        local_shift_xy_mm=(0.0, 0.0),
        global_cx_mm=part_cfg.cx_mm,
        global_cy_mm=part_cfg.cy_mm,
        layer_start=layer_start,
        layer_end=layer_end,
        global_footprint=global_fp,
    )


def _global_layer_poly(
    placement: PartPlacement,
    layer_num: int,
    part_slice_windows: Optional[Dict[int, SlidingSliceWindow]],
    support_slice_windows: Optional[Dict[int, SlidingSliceWindow]] = None,
) -> MultiPolygon:
    """获取零件在第 `layer_num` 层的全局 XY 多边形（`cli` 合并实体+支撑真实截面，`rect` 用包络轮廓）。"""
    has_ent_win = part_slice_windows is not None and placement.part_id in part_slice_windows
    has_sup_win = support_slice_windows is not None and placement.part_id in support_slice_windows
    if has_ent_win or has_sup_win:
        polys: List[MultiPolygon] = []
        if has_ent_win:
            assert part_slice_windows is not None
            win = part_slice_windows[placement.part_id]
            win.advance_to(layer_num, 0, 0)
            for item in (
                win.get_slice(layer_num),
                win.get_support_slice(layer_num),
                win.get_open_support_buffer(layer_num),
            ):
                if not item.is_empty:
                    polys.append(item)
        if has_sup_win:
            assert support_slice_windows is not None
            swin = support_slice_windows[placement.part_id]
            swin.advance_to(layer_num, 0, 0)
            for item in (
                swin.get_slice(layer_num),
                swin.get_open_support_buffer(layer_num),
            ):
                if not item.is_empty:
                    polys.append(item)
        if not polys:
            return MultiPolygon()
        local_poly = _ensure_multipolygon(unary_union(polys))
        if local_poly.is_empty:
            return MultiPolygon()
        return shapely_translate(
            local_poly, xoff=placement.global_cx_mm, yoff=placement.global_cy_mm
        )
    if placement.layer_start <= layer_num <= placement.layer_end:
        return placement.global_footprint
    return MultiPolygon()


def detect_layout_conflicts(
    placements: List[PartPlacement],
    global_cfg: GlobalConfig,
    part_slice_windows: Optional[Dict[int, SlidingSliceWindow]] = None,
    support_slice_windows: Optional[Dict[int, SlidingSliceWindow]] = None,
) -> LayoutConflictReport:
    """执行基于真实 `MultiPolygon` 的多零件基板排布三级冲突检测。

    参数：
        placements: 所有零件的基板定位与 XY 投影包络列表。
        global_cfg: 全局基板配置。
        part_slice_windows: 可选 `{part_id: SlidingSliceWindow}` 实体切片窗口映射。
        support_slice_windows: 可选 `{part_id: SlidingSliceWindow}` 独立支撑切片窗口映射。
    """
    report = LayoutConflictReport()
    bp_hx = global_cfg.base_plate_x_mm / 2.0
    bp_hy = global_cfg.base_plate_y_mm / 2.0

    for p in placements:
        if p.global_footprint.is_empty:
            continue
        xmin, ymin, xmax, ymax = p.global_footprint.bounds
        reasons: List[str] = []
        if xmin < -bp_hx - 1e-4 or xmax > bp_hx + 1e-4:
            reasons.append(f"X 范围 [{xmin:.2f}, {xmax:.2f}] 超出 ±{bp_hx:.2f} mm")
        if ymin < -bp_hy - 1e-4 or ymax > bp_hy + 1e-4:
            reasons.append(f"Y 范围 [{ymin:.2f}, {ymax:.2f}] 超出 ±{bp_hy:.2f} mm")
        if reasons:
            report.out_of_bounds.append((p.part_id, "; ".join(reasons)))

    n = len(placements)
    for i in range(n):
        for j in range(i + 1, n):
            pa, pb = placements[i], placements[j]
            if pa.global_footprint.is_empty or pb.global_footprint.is_empty:
                continue
            inter = pa.global_footprint.intersection(pb.global_footprint)
            area = float(inter.area) if not inter.is_empty else 0.0
            if area <= 1e-6:
                continue
            ov_start = max(pa.layer_start, pb.layer_start)
            ov_end = min(pa.layer_end, pb.layer_end)
            if ov_start > ov_end:
                report.xy_only.append((pa.part_id, pb.part_id, area))
                continue

            has_window_check = (
                part_slice_windows is not None
                and (pa.part_id in part_slice_windows or pb.part_id in part_slice_windows)
            ) or (
                support_slice_windows is not None
                and (pa.part_id in support_slice_windows or pb.part_id in support_slice_windows)
            )
            # 若至少一方提供了 CLI 逐层切片窗口，则进一步校验共享层上的真实几何碰撞
            if has_window_check:
                max_layer_overlap = 0.0
                for lyr in range(ov_start, ov_end + 1):
                    poly_a = _global_layer_poly(pa, lyr, part_slice_windows, support_slice_windows)
                    if poly_a.is_empty:
                        continue
                    poly_b = _global_layer_poly(pb, lyr, part_slice_windows, support_slice_windows)
                    if poly_b.is_empty:
                        continue
                    lyr_inter = poly_a.intersection(poly_b)
                    if not lyr_inter.is_empty and lyr_inter.area > max_layer_overlap:
                        max_layer_overlap = float(lyr_inter.area)
                if max_layer_overlap > 1e-6:
                    report.collisions.append((pa.part_id, pb.part_id, max_layer_overlap))
                else:
                    report.xy_only.append((pa.part_id, pb.part_id, area))
            else:
                report.collisions.append((pa.part_id, pb.part_id, area))

    return report


@dataclass
class PreparedLayout:
    """Pass 1 索引、Z 网格对齐、零件基板定位与碰撞校验的共享结果对象。"""

    entity_indices: Dict[int, CliFileIndex]
    support_indices: Dict[int, CliFileIndex]
    z_grid: Optional[GlobalZGrid]
    entity_layer_maps: Dict[int, Dict[int, CliLayerSpan]]
    support_layer_maps: Dict[int, Dict[int, CliLayerSpan]]
    placements: List[PartPlacement]
    effective_thickness_um: List[float]
    conflict_report: LayoutConflictReport
    floating_z_warning: str = ""


def prepare_project_layout(
    global_cfg: GlobalConfig,
    part_configs: Sequence[PartConfig],
) -> PreparedLayout:
    """统一执行 Pass 1 CLI 索引、Z 网格建立、定位计算与逐层碰撞校验（Pipeline 与 GUI 共用）。"""
    entity_indices: Dict[int, CliFileIndex] = {}
    support_indices: Dict[int, CliFileIndex] = {}
    all_cli_indices: List[CliFileIndex] = []

    # 阶段 1：扫描并索引全部 CLI 实体与独立支撑文件
    for part in part_configs:
        if part.geometry_source == "cli":
            ent_idx = index_cli_file(part.cli_file_path)
            entity_indices[part.part_id] = ent_idx
            all_cli_indices.append(ent_idx)
            if part.support_cli_file_path:
                sup_idx = index_cli_file(part.support_cli_file_path)
                support_indices[part.part_id] = sup_idx
                all_cli_indices.append(sup_idx)

    z_grid: Optional[GlobalZGrid] = None
    entity_layer_maps: Dict[int, Dict[int, CliLayerSpan]] = {}
    support_layer_maps: Dict[int, Dict[int, CliLayerSpan]] = {}

    # 阶段 2：构建全局统一 Z 网格，确保多零件层号严格按物理高度对齐
    if all_cli_indices:
        z_grid = build_global_z_grid(
            all_cli_indices,
            fallback_thickness_um=global_cfg.layer_thickness_um[0],
        )
        for pid, ent_idx in entity_indices.items():
            entity_layer_maps[pid] = map_index_to_global_layers(ent_idx, z_grid)
        for pid, sup_idx in support_indices.items():
            support_layer_maps[pid] = map_index_to_global_layers(sup_idx, z_grid)

    # 阶段 3：计算各零件局部归中偏移、基板全局坐标与联合起止层区间
    placements: List[PartPlacement] = []
    # 阶段 1：扫描并索引全部 CLI 实体与独立支撑文件
    for part in part_configs:
        if part.geometry_source == "cli":
            ent_layers = list(entity_layer_maps[part.part_id].keys())
            sup_layers = list(support_layer_maps.get(part.part_id, {}).keys())
            combined_layers = ent_layers + sup_layers
            if combined_layers:
                l_start = min(combined_layers)
                l_end = max(combined_layers)
            else:
                l_start, l_end = 1, 1
            part.layer_start = l_start
            part.layer_end = l_end
        else:
            l_start = 1 if (part.switch_support == 1 and part.layer_start > 1) else part.layer_start
            l_end = part.layer_end

        placements.append(
            compute_part_placement(
                part_cfg=part,
                entity_index=entity_indices.get(part.part_id),
                support_index=support_indices.get(part.part_id),
                layer_start=l_start,
                layer_end=l_end,
            )
        )

    max_total_layers = max((pl.layer_end for pl in placements), default=0)
    if z_grid is not None:
        eff_thick = list(z_grid.layer_thickness_um)
        while len(eff_thick) < max_total_layers:
            eff_thick.append(global_cfg.layer_thickness_um[-1])
    else:
        eff_thick = list(global_cfg.layer_thickness_um)

    # 阶段 4：构造滑窗切片索引，执行三级碰撞与悬浮 Z（Floating-Z）检查
    entity_windows: Optional[Dict[int, SlidingSliceWindow]] = None
    support_windows: Optional[Dict[int, SlidingSliceWindow]] = None
    if len(placements) > 1:
        part_by_id = {p.part_id: p for p in part_configs}
        entity_windows = {
            pl.part_id: SlidingSliceWindow(
                cli_index=entity_indices[pl.part_id],
                layer_spans=entity_layer_maps[pl.part_id],
                local_shift_xy_mm=pl.local_shift_xy_mm,
                support_entity_ids=tuple(part_by_id[pl.part_id].support_entity_ids),
            )
            for pl in placements
            if pl.part_id in entity_indices
        }
        support_windows = {
            pl.part_id: SlidingSliceWindow(
                cli_index=support_indices[pl.part_id],
                layer_spans=support_layer_maps[pl.part_id],
                local_shift_xy_mm=pl.local_shift_xy_mm,
            )
            for pl in placements
            if pl.part_id in support_indices
        }

    conflict_report = detect_layout_conflicts(
        placements,
        global_cfg,
        part_slice_windows=entity_windows,
        support_slice_windows=support_windows,
    )

    floating_lines: List[str] = []
    first_dz_mm = (
        (z_grid.layer_thickness_um[0] / 1000.0)
        if (z_grid is not None and z_grid.layer_thickness_um)
        else (global_cfg.layer_thickness_um[0] / 1000.0 if global_cfg.layer_thickness_um else 0.03)
    )
    # 阶段 4：检查 CLI 悬空起始 Z 并汇总告警
    for part in part_configs:
        if part.geometry_source != "cli":
            continue
        z_cands: List[float] = []
        if part.part_id in entity_indices and entity_indices[part.part_id].layers:
            z_cands.extend(sp.z_mm for sp in entity_indices[part.part_id].layers)
        if part.part_id in support_indices and support_indices[part.part_id].layers:
            z_cands.extend(sp.z_mm for sp in support_indices[part.part_id].layers)
        if not z_cands:
            continue
        part_z_min = min(z_cands)
        if part_z_min > 0.1 and part_z_min > 1.6 * first_dz_mm:
            floating_lines.append(
                f"Part {part.part_id} Z_min={part_z_min:.3f} mm > Z=0，请确认是否已贴底或导入支撑。"
            )
    floating_warning = (
        ("\n[悬空提醒 Floating-Z] " + "；".join(floating_lines))
        if floating_lines
        else ""
    )

    return PreparedLayout(
        entity_indices=entity_indices,
        support_indices=support_indices,
        z_grid=z_grid,
        entity_layer_maps=entity_layer_maps,
        support_layer_maps=support_layer_maps,
        placements=placements,
        effective_thickness_um=eff_thick,
        conflict_report=conflict_report,
        floating_z_warning=floating_warning,
    )


def _polygon_rings_payload(poly: Any) -> Dict[str, Any]:
    """将 Shapely `Polygon` 的外环与内孔序列化为可 JSON 传输的二维坐标环字典。"""
    ext = [[round(float(x), 4), round(float(y), 4)] for x, y in poly.exterior.coords]
    holes = [
        [[round(float(x), 4), round(float(y), 4)] for x, y in ring.coords]
        for ring in poly.interiors
    ]
    return {"exterior": ext, "holes": holes}


def preview_layout_from_configs(
    gcfg: GlobalConfig,
    parts: Sequence[PartConfig],
    csv_path: str = "",
) -> Dict[str, Any]:
    """基于内存中的 `(GlobalConfig, List[PartConfig])` 调用共享 `prepare_project_layout` 计算排布与碰撞。"""
    prep = prepare_project_layout(gcfg, parts)
    rep = prep.conflict_report

    colliding_pids = {p1 for p1, _, _ in rep.collisions} | {p2 for _, p2, _ in rep.collisions}
    xy_only_pids = {p1 for p1, _, _ in rep.xy_only} | {p2 for _, p2, _ in rep.xy_only}
    oob_pids = {pid for pid, _ in rep.out_of_bounds}

    parts_payload: List[Dict[str, Any]] = []
    for cfg, pl in zip(parts, prep.placements):
        if pl.part_id in colliding_pids:
            status = "collision"
        elif pl.part_id in oob_pids:
            status = "out_of_bounds"
        elif pl.part_id in xy_only_pids:
            status = "xy_only"
        else:
            status = "normal"
        polys = [_polygon_rings_payload(poly) for poly in pl.global_footprint.geoms]
        parts_payload.append({
            "part_id": pl.part_id,
            "geometry_source": cfg.geometry_source,
            "coordinate_mode": cfg.coordinate_mode,
            "melt_strategy": cfg.melt_strategy,
            "cx_mm": round(pl.global_cx_mm, 3),
            "cy_mm": round(pl.global_cy_mm, 3),
            "layer_start": pl.layer_start,
            "layer_end": pl.layer_end,
            "status": status,
            "gas_flow_angle_deg": float(cfg.gas_flow_angle_deg),
            "switch_upwind_sort": int(cfg.switch_upwind_sort),
            "polygons": polys,
        })

    return {
        "csv_path": os.path.abspath(csv_path) if csv_path.strip() else "",
        "base_plate_x_mm": gcfg.base_plate_x_mm,
        "base_plate_y_mm": gcfg.base_plate_y_mm,
        "has_severe_collision": rep.has_severe_collision,
        "summary": rep.format_summary(),
        "floating_z_warning": prep.floating_z_warning.strip(),
        "collisions": [{"part_a": a, "part_b": b, "area_mm2": round(ar, 3)} for a, b, ar in rep.collisions],
        "xy_only": [{"part_a": a, "part_b": b, "area_mm2": round(ar, 3)} for a, b, ar in rep.xy_only],
        "out_of_bounds": [{"part_id": pid, "reason": rsn} for pid, rsn in rep.out_of_bounds],
        "parts": parts_payload,
    }
