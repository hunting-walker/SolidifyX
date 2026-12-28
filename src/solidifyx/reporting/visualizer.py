"""SolidifyX v2.0 离线 2D 工程检查视图渲染模块（线程安全无状态 Agg）。

功能职责：
    基于 `matplotlib` 面向对象无状态 `Figure` + `FigureCanvasAgg`（严禁使用有状态的
    `matplotlib.pyplot` 或 `tkinter`）生成核心工程核验图：
        1. `Overview_Part_Layout.png`: 多零件真实复杂轮廓基板排布总览与三级碰撞标注；
        2. `Power_Speed_Heatmap_Part_{i}_Layer_{j}.png`: 按功率/时间着色校验单层轨迹分布；
        3. `Zone_Partition_Part_{i}_Layer_{j}.png`: 展示 Core / Down-skin / Up-skin / Thin-wall 分区；
        4. `Jump_Comparison_Part_{i}_Layer_{j}.png`: 优化前后非出光空跳轨迹对比；
        5. `Vector_ID_Map_Part_{i}_Layer_{j}.png`: 标注 `#vec_id` 与扫描方向箭头，配合 `_vectors.csv` 定位单条指令。
"""

from __future__ import annotations

import os
from typing import Sequence

import matplotlib as mpl
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.cm import ScalarMappable
from matplotlib.collections import LineCollection
from matplotlib.colors import Normalize
from matplotlib.figure import Figure
from matplotlib.patches import PathPatch, Rectangle
from matplotlib.path import Path as MplPath
import numpy as np
from shapely.geometry.polygon import orient

from .visualizer_ext import _MPL_RENDER_LOCK
from ..geometry.geometry_ops import LayerZones
from ..geometry.layout import LayoutConflictReport, PartPlacement
from ..models import GlobalConfig, ScanVector
from ..planner.optimizer import compute_total_jump_distance_mm

_FONT_FAMILIES = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]


def _configure_fonts() -> None:
    """配置跨平台中文/英文兼容字体，防止负号或中文标题乱码（持锁以保障 matplotlib>=3.7 线程安全）。"""
    with _MPL_RENDER_LOCK:
        if list(mpl.rcParams.get("font.sans-serif", [])) != _FONT_FAMILIES:
            mpl.rcParams["font.sans-serif"] = list(_FONT_FAMILIES)
        if mpl.rcParams.get("axes.unicode_minus", True) is not False:
            mpl.rcParams["axes.unicode_minus"] = False


_configure_fonts()


def _polygon_to_path_patch(poly, *, facecolor, edgecolor, alpha: float, linewidth: float, label=None) -> PathPatch:
    """将含任意内孔的 Shapely Polygon 转为 Matplotlib 复合 PathPatch（避免白底挖孔擦除内嵌区域）。"""
    poly = orient(poly, sign=1.0)
    verts = []
    codes = []
    for ring in (poly.exterior, *poly.interiors):
        coords = np.asarray(ring.coords, dtype=np.float64)
        if coords.shape[0] < 3:
            continue
        ring_codes = np.full(coords.shape[0], MplPath.LINETO, dtype=np.uint8)
        ring_codes[0] = MplPath.MOVETO
        ring_codes[-1] = MplPath.CLOSEPOLY
        verts.append(coords)
        codes.append(ring_codes)
    if not verts:
        return PathPatch(MplPath([(0.0, 0.0)]), visible=False)
    path = MplPath(np.vstack(verts), np.concatenate(codes))
    return PathPatch(path, facecolor=facecolor, edgecolor=edgecolor, alpha=alpha, linewidth=linewidth, label=label)


def _create_agg_figure(figsize: tuple[float, float], dpi: int) -> Figure:
    """创建绑定无状态 `FigureCanvasAgg` 的离线渲染画布对象。"""
    _configure_fonts()
    fig = Figure(figsize=figsize, dpi=dpi)
    FigureCanvasAgg(fig)
    return fig


def render_overview_layout(
    placements: Sequence[PartPlacement],
    global_cfg: GlobalConfig,
    conflict_report: LayoutConflictReport,
    out_path: str,
) -> str:
    """渲染基板多零件真实复杂轮廓排布总览图 `Overview_Part_Layout.png`。"""
    with _MPL_RENDER_LOCK:
        return _render_overview_layout_locked(placements, global_cfg, conflict_report, out_path)


def _render_overview_layout_locked(
    placements: Sequence[PartPlacement],
    global_cfg: GlobalConfig,
    conflict_report: LayoutConflictReport,
    out_path: str,
) -> str:
    fig_dpi = min(global_cfg.visualize_max_dpi, 220)
    fig = _create_agg_figure((7.5, 7.5), dpi=fig_dpi)
    try:
        ax = fig.add_subplot(111)
        bp_hx, bp_hy = global_cfg.base_plate_x_mm / 2.0, global_cfg.base_plate_y_mm / 2.0
        ax.add_patch(Rectangle(
            (-bp_hx, -bp_hy), global_cfg.base_plate_x_mm, global_cfg.base_plate_y_mm,
            fill=False, edgecolor="#2c3e50", linewidth=2.0, linestyle="--", label="Base Plate",
        ))
        severe_ids = {p for pair in conflict_report.collisions for p in pair[:2]}
        oob_ids = {pid for pid, _ in conflict_report.out_of_bounds}
        cmap = mpl.colormaps["tab10"]
        for idx, pl in enumerate(placements):
            color = cmap(idx % 10)
            edge = "#d62728" if pl.part_id in severe_ids else ("#ff7f0e" if pl.part_id in oob_ids else color)
            for poly in pl.global_footprint.geoms:
                ax.add_patch(_polygon_to_path_patch(poly, facecolor=color, edgecolor=edge, alpha=0.25, linewidth=1.6))
            ax.plot(pl.global_cx_mm, pl.global_cy_mm, "k+", markersize=7)
            ax.text(
                pl.global_cx_mm, pl.global_cy_mm, f"P{pl.part_id}\nL{pl.layer_start}-{pl.layer_end}",
                fontsize=8.5, ha="center", va="center",
                bbox={"boxstyle": "round,pad=0.2", "facecolor": "white", "alpha": 0.78},
            )
        pad = max(global_cfg.base_plate_x_mm, global_cfg.base_plate_y_mm) * 0.08
        ax.set_xlim(-bp_hx - pad, bp_hx + pad)
        ax.set_ylim(-bp_hy - pad, bp_hy + pad)
        ax.set_aspect("equal", adjustable="box")
        ax.grid(True, linestyle=":", alpha=0.4)
        ax.set_xlabel("Global X (mm)")
        ax.set_ylabel("Global Y (mm)")
        status_str = "CONFLICT DETECTED" if conflict_report.has_severe_collision else "Layout OK"
        ax.set_title(f"Build Plate Layout Overview ({status_str})")
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        fig.tight_layout()
        fig.savefig(out_path, dpi=fig_dpi)
        return out_path
    finally:
        fig.clear()


def render_layer_heatmap(
    vectors: Sequence[ScanVector],
    part_id: int,
    layer_num: int,
    out_path: str,
    dpi: int = 220,
) -> str:
    """渲染单层激光功率着色轨迹图 `Power_Speed_Heatmap_Part_{i}_Layer_{j}.png`。"""
    with _MPL_RENDER_LOCK:
        return _render_layer_heatmap_locked(vectors, part_id, layer_num, out_path, dpi=dpi)


def _render_layer_heatmap_locked(
    vectors: Sequence[ScanVector],
    part_id: int,
    layer_num: int,
    out_path: str,
    dpi: int = 220,
) -> str:
    fig_dpi = min(dpi, 260)
    fig = _create_agg_figure((7.2, 6.4), dpi=fig_dpi)
    try:
        ax = fig.add_subplot(111)
        line_vecs = [v for v in vectors if v.enabled and not v.is_spot]
        spot_vecs = [v for v in vectors if v.enabled and v.is_spot]
        all_powers = [v.power_w for v in line_vecs + spot_vecs] or [0.0]
        vmin, vmax = min(all_powers), max(all_powers)
        if abs(vmax - vmin) < 1e-6:
            vmin, vmax = max(0.0, vmin - 5.0), vmax + 5.0
        norm = Normalize(vmin=vmin, vmax=vmax)
        cmap = mpl.colormaps["plasma"]
        if line_vecs:
            segs = np.asarray([[[v.x1, v.y1], [v.x2, v.y2]] for v in line_vecs], dtype=np.float64)
            pvals = np.asarray([v.power_w for v in line_vecs], dtype=np.float64)
            lc = LineCollection(segs, cmap=cmap, norm=norm, linewidths=1.35)
            lc.set_array(pvals)
            ax.add_collection(lc)
        if spot_vecs:
            sx = np.asarray([v.x1 for v in spot_vecs], dtype=np.float64)
            sy = np.asarray([v.y1 for v in spot_vecs], dtype=np.float64)
            sp = np.asarray([v.power_w for v in spot_vecs], dtype=np.float64)
            ax.scatter(sx, sy, c=sp, cmap=cmap, norm=norm, s=16, edgecolors="none", zorder=3)
        sm = ScalarMappable(cmap=cmap, norm=norm)
        sm.set_array([])
        fig.colorbar(sm, ax=ax, label="Laser Power (W)")
        ax.autoscale()
        ax.set_aspect("equal", adjustable="box")
        ax.grid(True, linestyle=":", alpha=0.35)
        ax.set_xlabel("Local X (mm)")
        ax.set_ylabel("Local Y (mm)")
        ax.set_title(f"Part {part_id} Layer {layer_num} | Lines={len(line_vecs)}, Spots={len(spot_vecs)}")
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        fig.tight_layout()
        fig.savefig(out_path, dpi=fig_dpi)
        return out_path
    finally:
        fig.clear()


def render_zone_partition(
    zones: LayerZones,
    thinwall_vecs: Sequence[ScanVector],
    part_id: int,
    layer_num: int,
    out_path: str,
    dpi: int = 220,
) -> str:
    """渲染单层特征分区检查图 `Zone_Partition_Part_{i}_Layer_{j}.png`。

    展示 Core / Down-skin / Up-skin / Thin-wall 多边形分区分布及薄壁中轴/补填点熔路径。
    """
    with _MPL_RENDER_LOCK:
        return _render_zone_partition_locked(zones, thinwall_vecs, part_id, layer_num, out_path, dpi=dpi)


def _render_zone_partition_locked(
    zones: LayerZones,
    thinwall_vecs: Sequence[ScanVector],
    part_id: int,
    layer_num: int,
    out_path: str,
    dpi: int = 220,
) -> str:
    fig_dpi = min(dpi, 260)
    fig = _create_agg_figure((7.6, 6.8), dpi=fig_dpi)
    try:
        ax = fig.add_subplot(111)
        zone_styles = [
            ("Core", zones.core, "#4c9be8", "#1b4f72", 0.35),
            ("Up-skin", zones.upskin, "#9b59b6", "#512e5f", 0.55),
            ("Down-skin", zones.downskin, "#f39c12", "#9c640c", 0.65),
            ("Thin-wall", zones.thinwall, "#e74c3c", "#78281f", 0.72),
        ]
        for label, mp, fc, ec, alpha in zone_styles:
            if mp.is_empty:
                continue
            first = True
            for poly in mp.geoms:
                lbl = f"{label} ({mp.area:.2f} mm²)" if first else None
                ax.add_patch(_polygon_to_path_patch(poly, facecolor=fc, edgecolor=ec, alpha=alpha, linewidth=0.9, label=lbl))
                first = False

        for poly in zones.raw_solid.geoms:
            xs, ys = poly.exterior.xy
            ax.plot(xs, ys, color="#111111", linewidth=1.1, linestyle="-")
            for hole in poly.interiors:
                hx, hy = hole.xy
                ax.plot(hx, hy, color="#111111", linewidth=0.9, linestyle="-")

        medial_segs = []
        spot_pts = []
        for v in thinwall_vecs:
            if v.is_spot:
                spot_pts.append((v.x1, v.y1))
            else:
                medial_segs.append([(v.x1, v.y1), (v.x2, v.y2)])
        if medial_segs:
            ax.add_collection(LineCollection(medial_segs, colors="#7d0a0a", linewidths=1.5, label="Thin-wall Medial", zorder=4))
        if spot_pts:
            ax.scatter([p[0] for p in spot_pts], [p[1] for p in spot_pts], color="#900c3f", s=16, zorder=5)

        ax.autoscale()
        ax.set_aspect("equal", adjustable="box")
        ax.grid(True, linestyle=":", alpha=0.35)
        ax.set_xlabel("Local X (mm)")
        ax.set_ylabel("Local Y (mm)")
        ax.set_title(f"Adaptive Zone Partition | Part {part_id} Layer {layer_num}")
        handles, _ = ax.get_legend_handles_labels()
        if handles:
            ax.legend(loc="best", fontsize=8.0, framealpha=0.88)
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        fig.tight_layout()
        fig.savefig(out_path, dpi=fig_dpi)
        return out_path
    finally:
        fig.clear()


def render_jump_comparison(
    raw_vecs: Sequence[ScanVector],
    opt_vecs: Sequence[ScanVector],
    part_id: int,
    layer_num: int,
    out_path: str,
    dpi: int = 220,
) -> str:
    """渲染优化前后非出光空跳轨迹对比图 `Jump_Comparison_Part_{i}_Layer_{j}.png`。"""
    with _MPL_RENDER_LOCK:
        return _render_jump_comparison_locked(raw_vecs, opt_vecs, part_id, layer_num, out_path, dpi=dpi)


def _render_jump_comparison_locked(
    raw_vecs: Sequence[ScanVector],
    opt_vecs: Sequence[ScanVector],
    part_id: int,
    layer_num: int,
    out_path: str,
    dpi: int = 220,
) -> str:
    fig_dpi = min(dpi, 240)
    fig = _create_agg_figure((13.2, 6.2), dpi=fig_dpi)
    try:
        axes = [fig.add_subplot(1, 2, 1), fig.add_subplot(1, 2, 2)]
        raw_jump = compute_total_jump_distance_mm(raw_vecs)
        opt_jump = compute_total_jump_distance_mm(opt_vecs)
        red_pct = ((raw_jump - opt_jump) / raw_jump * 100.0) if raw_jump > 1e-6 else 0.0
        delta_tag = f"-{red_pct:.1f}%" if red_pct >= 0.0 else f"+{abs(red_pct):.1f}%"
        panels = [
            (axes[0], raw_vecs, f"Before Optimization | Jump = {raw_jump:.2f} mm"),
            (axes[1], opt_vecs, f"After Monotone+TSP | Jump = {opt_jump:.2f} mm ({delta_tag})"),
        ]
        for ax, vecs, title in panels:
            active = [v for v in vecs if v.enabled]
            if active:
                line_segs, spot_x, spot_y, jump_segs = [], [], [], []
                for v in active:
                    ex1, ey1, ex2, ey2 = v.effective_endpoints()
                    if v.is_spot:
                        spot_x.append(ex1)
                        spot_y.append(ey1)
                    else:
                        line_segs.append([(ex1, ey1), (ex2, ey2)])
                _, _, prev_ex, prev_ey = active[0].effective_endpoints()
                for v in active[1:]:
                    sx, sy, ex, ey = v.effective_endpoints()
                    if abs(sx - prev_ex) > 1e-3 or abs(sy - prev_ey) > 1e-3:
                        jump_segs.append([(prev_ex, prev_ey), (sx, sy)])
                    prev_ex, prev_ey = ex, ey
                if line_segs:
                    ax.add_collection(LineCollection(line_segs, colors="#1f77b4", linewidths=1.0, alpha=0.9))
                if spot_x:
                    ax.scatter(spot_x, spot_y, color="#1f77b4", s=8, zorder=3)
                if jump_segs:
                    ax.add_collection(LineCollection(jump_segs, colors="#e74c3c", linestyles="--", linewidths=0.75, alpha=0.58))
            ax.autoscale()
            ax.set_aspect("equal", adjustable="box")
            ax.grid(True, linestyle=":", alpha=0.35)
            ax.set_xlabel("Local X (mm)")
            ax.set_ylabel("Local Y (mm)")
            ax.set_title(title)
        fig.suptitle(f"Non-Firing Jump Optimization | Part {part_id} Layer {layer_num}", fontsize=12)
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        fig.tight_layout()
        fig.savefig(out_path, dpi=fig_dpi)
        return out_path
    finally:
        fig.clear()


def render_vector_id_map(
    vectors: Sequence[ScanVector],
    part_id: int,
    layer_num: int,
    out_path: str,
    dpi: int = 220,
    max_labels: int = 260,
) -> str:
    """渲染标注 `#vec_id` 序号与扫描方向箭头的轨迹编号地图，辅助 CSV 精确定位改参。"""
    with _MPL_RENDER_LOCK:
        return _render_vector_id_map_locked(vectors, part_id, layer_num, out_path, dpi=dpi, max_labels=max_labels)


def _render_vector_id_map_locked(
    vectors: Sequence[ScanVector],
    part_id: int,
    layer_num: int,
    out_path: str,
    dpi: int = 220,
    max_labels: int = 260,
) -> str:
    fig_dpi = min(dpi, 260)
    fig = _create_agg_figure((7.6, 6.8), dpi=fig_dpi)
    try:
        ax = fig.add_subplot(111)
        zone_colors = {
            "contour": "#1f77b4", "core": "#2ca02c", "downskin": "#ff7f0e",
            "upskin": "#9467bd", "thinwall": "#d62728", "support": "#7f7f7f",
        }
        active = [v for v in vectors if v.enabled]
        if max_labels <= 0:
            step_label = max(len(active) + 1, 1)
        else:
            step_label = max(1, len(active) // max_labels) if len(active) > max_labels else 1
        line_segs, line_cols = [], []
        spot_x, spot_y, spot_cols = [], [], []
        for idx, v in enumerate(active):
            ex1, ey1, ex2, ey2 = v.effective_endpoints()
            col = zone_colors.get(v.zone, "#2ca02c")
            if v.is_spot:
                spot_x.append(ex1)
                spot_y.append(ey1)
                spot_cols.append(col)
                if idx % step_label == 0:
                    ax.text(ex1, ey1, f"#{v.vec_id}", fontsize=6.2, color="#111111")
            else:
                line_segs.append([(ex1, ey1), (ex2, ey2)])
                line_cols.append(col)
                mx, my = (ex1 + ex2) * 0.5, (ey1 + ey2) * 0.5
                dx, dy = ex2 - ex1, ey2 - ey1
                if v.length_mm > 0.15 and idx % step_label == 0:
                    ax.annotate(
                        "", xy=(mx + dx * 0.12, my + dy * 0.12), xytext=(mx - dx * 0.12, my - dy * 0.12),
                        arrowprops={"arrowstyle": "->", "color": col, "lw": 0.9},
                    )
                if idx % step_label == 0:
                    ax.text(mx, my, f"#{v.vec_id}", fontsize=6.0, color="#111111", ha="center")
        if line_segs:
            ax.add_collection(LineCollection(line_segs, colors=line_cols, linewidths=1.1, alpha=0.88))
        if spot_x:
            ax.scatter(spot_x, spot_y, c=spot_cols, s=12, zorder=3)
        ax.autoscale()
        ax.set_aspect("equal", adjustable="box")
        ax.grid(True, linestyle=":", alpha=0.35)
        ax.set_xlabel("Local X (mm)")
        ax.set_ylabel("Local Y (mm)")
        ax.set_title(f"Vector ID & Direction Map | Part {part_id} Layer {layer_num} (N={len(active)})")
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        fig.tight_layout()
        fig.savefig(out_path, dpi=fig_dpi)
        return out_path
    finally:
        fig.clear()


from .visualizer_ext import (  # noqa: E402, F401
    render_3d_interactive_html,
    render_benchmark_comparison_chart,
    render_scan_animation,
)
