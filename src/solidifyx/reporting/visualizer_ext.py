"""SolidifyX v2.0 扩展离线可视化模块（GIF/MP4 动画、纯离线 3D HTML 与消融评估柱状图）。

功能职责：
    1. `render_scan_animation`: 基于线程安全的 `Figure` + `FigureCanvasAgg` 与 Pillow 生成
       单层激光扫描动画（`.gif`，若环境可用 `ffmpeg` 可选同时导出 `.mp4`）；
    2. `render_3d_interactive_html`: 生成 100% 纯离线单文件 HTML5 Canvas 交互式 3D 预览器
       （零外链 CDN、零 WebGL 硬依赖），支持鼠标拖拽旋转、缩放、逐层滑块裁剪与功率/时间着色；
    3. `render_benchmark_comparison_chart`: 绘制方案消融对比四联图 `Benchmark_Ablation_Comparison.png`。

安全约定：
    严禁在本模块内使用有状态的 `matplotlib.pyplot`（`plt.*`）或 `tkinter`，
    确保后台工作线程并发渲染图像时 100% 线程安全。
"""

from __future__ import annotations

import html
import json
import math
import os
import re
import threading
from typing import Any, Dict, List, Optional, Sequence, Tuple

from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.collections import LineCollection
from matplotlib.colors import Normalize
from matplotlib.figure import Figure
import numpy as np
from PIL import Image

from ..engine.compiler import _parse_kv_blocks
from ..utils.io_utils import atomic_write_text
from ..models import GlobalConfig, ScanVector
from ..engine.vector_io import import_machine_txt_to_vectors

_TXT_LAYER_RE = re.compile(r"^laser_1_part_(\d+)_layer_(\d+)\.txt$")


_MPL_RENDER_LOCK = threading.RLock()
_FONT_FAMILIES = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]


def _configure_figure_fonts() -> None:
    """配置无状态 rcParams 字体列表，兼顾中英文标签显示（持锁以保障 matplotlib>=3.7 线程安全）。"""
    import matplotlib

    with _MPL_RENDER_LOCK:
        if list(matplotlib.rcParams.get("font.sans-serif", [])) != _FONT_FAMILIES:
            matplotlib.rcParams["font.sans-serif"] = list(_FONT_FAMILIES)
        if matplotlib.rcParams.get("axes.unicode_minus", True) is not False:
            matplotlib.rcParams["axes.unicode_minus"] = False


_configure_figure_fonts()


def render_scan_animation(
    vectors: Sequence[ScanVector],
    part_id: int,
    layer_num: int,
    out_path: str,
    max_frames: int = 40,
    fps: int = 10,
    dpi: int = 130,
    mp4_if_available: bool = False,
) -> str:
    """将单层扫描轨迹顺序分段渲染为轻量级离线 GIF（可选附加 MP4）。

    参数：
        vectors: 单层 `ScanVector` 序列（按实际执行顺序）。
        part_id: 零件编号。
        layer_num: 全局整数层号。
        out_path: `.gif` 输出文件绝对或相对路径。
        max_frames: 最大动画帧数上限（默认 40，防止千条轨迹单层生成耗时过长）。
        fps: 播放帧率（帧/秒）。
        dpi: 图像分辨率（DPI）。
        mp4_if_available: 若为 True 且检测到 `ffmpeg`，额外导出同名 `.mp4`。
    """
    with _MPL_RENDER_LOCK:
        return _render_scan_animation_locked(
            vectors, part_id, layer_num, out_path,
            max_frames=max_frames, fps=fps, dpi=dpi, mp4_if_available=mp4_if_available,
        )


def _render_scan_animation_locked(
    vectors: Sequence[ScanVector],
    part_id: int,
    layer_num: int,
    out_path: str,
    max_frames: int = 40,
    fps: int = 10,
    dpi: int = 130,
    mp4_if_available: bool = False,
) -> str:
    _configure_figure_fonts()
    dpi = max(72, min(int(dpi), 300))
    max_frames = max(2, min(int(max_frames), 60))
    abs_out = os.path.abspath(out_path)
    os.makedirs(os.path.dirname(abs_out), exist_ok=True)

    active = [v for v in vectors if v.enabled]
    if not active:
        fig = Figure(figsize=(5.5, 5.5), dpi=dpi)
        try:
            canvas = FigureCanvasAgg(fig)
            ax = fig.add_subplot(111)
            ax.text(0.5, 0.5, f"Part {part_id} Layer {layer_num}: Empty Layer", ha="center", va="center")
            ax.set_axis_off()
            canvas.draw()
            buf = np.asarray(canvas.buffer_rgba())
            Image.fromarray(buf).convert("P", palette=Image.Palette.ADAPTIVE).save(abs_out, format="GIF")
            return abs_out
        finally:
            fig.clear()

    endpts = [v.effective_endpoints() for v in active]
    all_x = [c for e in endpts for c in (e[0], e[2])]
    all_y = [c for e in endpts for c in (e[1], e[3])]
    xmin, xmax, ymin, ymax = min(all_x), max(all_x), min(all_y), max(all_y)
    pad = max(0.5, 0.08 * max(xmax - xmin, ymax - ymin))
    powers = [v.power_w for v in active]
    p_min, p_max = min(powers), max(powers)
    p_norm = Normalize(vmin=p_min, vmax=max(p_max, p_min + 1e-6))

    n_vec = len(active)
    cutoffs = np.linspace(1, n_vec, max(2, min(max_frames, n_vec)), dtype=int)
    frames: List[Image.Image] = []
    fig = Figure(figsize=(5.6, 5.6), dpi=dpi)
    try:
        canvas = FigureCanvasAgg(fig)
        ax = fig.add_subplot(111)
        for frame_idx, k in enumerate(cutoffs, start=1):
            ax.clear()
            ax.set_xlim(xmin - pad, xmax + pad)
            ax.set_ylim(ymin - pad, ymax + pad)
            ax.set_aspect("equal", adjustable="box")
            ax.grid(True, linestyle=":", alpha=0.3)

            bg_segs = [[(e[0], e[1]), (e[2], e[3])] for v, e in zip(active[k:], endpts[k:]) if not v.is_spot]
            if bg_segs:
                ax.add_collection(LineCollection(bg_segs, colors="#d9dee3", linewidths=0.7, zorder=1))

            done = list(zip(active[:k], endpts[:k]))
            done_lines = [(v, e) for v, e in done if not v.is_spot]
            if done_lines:
                segs = [[(e[0], e[1]), (e[2], e[3])] for _, e in done_lines]
                lc = LineCollection(segs, cmap="plasma", norm=p_norm, linewidths=1.35, zorder=2)
                lc.set_array(np.asarray([v.power_w for v, _ in done_lines], dtype=np.float64))
                ax.add_collection(lc)

            done_spots = [e for v, e in done if v.is_spot]
            if done_spots:
                ax.scatter([e[0] for e in done_spots], [e[1] for e in done_spots], c="#d62728", s=10, zorder=3)

            head_e = endpts[k - 1]
            ax.plot([head_e[2]], [head_e[3]], "o", color="#00d084", markersize=6.0, zorder=5)
            ax.set_xlabel("Local X (mm)")
            ax.set_ylabel("Local Y (mm)")
            ax.set_title(f"Scan Anim | Part {part_id} Layer {layer_num} | Vec {k}/{n_vec} ({frame_idx}/{len(cutoffs)})")
            canvas.draw()
            frames.append(Image.fromarray(np.asarray(canvas.buffer_rgba())).convert("P", palette=Image.Palette.ADAPTIVE))

        duration_ms = max(40, int(1000 / max(fps, 1)))
        frames[0].save(abs_out, save_all=True, append_images=frames[1:], duration=duration_ms, loop=0, optimize=False)
        if mp4_if_available:
            try:
                from matplotlib.animation import FFMpegWriter
                if FFMpegWriter.isAvailable():
                    mp4_path = os.path.splitext(abs_out)[0] + ".mp4"
                    writer = FFMpegWriter(fps=fps)
                    with writer.saving(fig, mp4_path, dpi):
                        for fr in frames:
                            ax.clear()
                            ax.imshow(fr.convert("RGB"))
                            ax.set_axis_off()
                            writer.grab_frame()
            except Exception:
                pass
        return abs_out
    finally:
        for fr in frames:
            try:
                fr.close()
            except Exception:
                pass
        fig.clear()


def _parse_project_positions_and_z(project_dir: str) -> Tuple[Dict[int, Tuple[float, float]], Dict[int, float]]:
    """读取 `manifest.json`（缺失时回退 `laser_1_position.txt`）的 `(cx, cy)` 与物理 Z 高度（mm）。"""
    manifest_path = os.path.join(project_dir, "manifest.json")
    pos_path = os.path.join(project_dir, "laser1", "laser_1_position.txt")
    pos_map: Dict[int, Tuple[float, float]] = {}

    loaded = False
    if os.path.exists(manifest_path):
        try:
            with open(manifest_path, "r", encoding="utf-8") as f:
                sc = json.load(f)
            if isinstance(sc, dict) and isinstance(sc.get("parts"), dict):
                for pid_str, pinfo in sc["parts"].items():
                    if isinstance(pinfo, dict):
                        pos_map[int(pid_str)] = (float(pinfo.get("cx_mm", 0.0)), float(pinfo.get("cy_mm", 0.0)))
                loaded = True
        except Exception:
            pass
    if not loaded and os.path.exists(pos_path):
        pos_kv = _parse_kv_blocks(pos_path)
        xs = [float(t.strip()) for t in pos_kv.get("part_position_x (mm)", "").split(",") if t.strip()]
        ys = [float(t.strip()) for t in pos_kv.get("part_position_y (mm)", "").split(",") if t.strip()]
        for idx, (x, y) in enumerate(zip(xs, ys), start=1):
            pos_map[idx] = (x, y)

    z_map: Dict[int, float] = {}
    ls_path = os.path.join(project_dir, "layer_setting.txt")
    if os.path.exists(ls_path):
        ls_kv = _parse_kv_blocks(ls_path)
        raw_thick = ls_kv.get("layer_thickness (um)", "")
        thicks = [float(tok.strip()) for tok in raw_thick.split(",") if tok.strip()]
        cum_z = 0.0
        for idx, um in enumerate(thicks, start=1):
            cum_z += um / 1000.0
            z_map[idx] = round(cum_z, 4)
    return pos_map, z_map


def render_3d_interactive_html(
    project_dir: str,
    out_path: Optional[str] = None,
    max_vectors_per_layer: int = 1200,
) -> str:
    """生成完全离线的单文件 3D 交互式轨道查看器 HTML（零外部 CDN 依赖）。

    特性：
        - 鼠标左键拖拽三维旋转（Yaw/Pitch），滚轮缩放，层滑块动态切片过滤；
        - 功率着色 / 分层着色一键切换；
        - 内嵌纯原生 HTML5 Canvas 投影引擎，断网环境与压缩包转发即可直接双击打开。
    """
    abs_proj = os.path.abspath(project_dir)
    laser1_dir = os.path.join(abs_proj, "laser1")
    if out_path is None:
        out_path = os.path.join(abs_proj, "VisualOutput", "Interactive_3D_Preview.html")
    abs_out = os.path.abspath(out_path)
    os.makedirs(os.path.dirname(abs_out), exist_ok=True)

    pos_map, z_map = _parse_project_positions_and_z(abs_proj)
    segments: List[List[Any]] = []
    max_layer = 1

    layer_entries: List[Tuple[int, int, str]] = []
    for fname in os.listdir(laser1_dir):
        m = _TXT_LAYER_RE.match(fname)
        if m:
            layer_entries.append((int(m.group(1)), int(m.group(2)), fname))
    layer_entries.sort(key=lambda item: (item[0], item[1]))

    for pid, lyr, fname in layer_entries:
        max_layer = max(max_layer, lyr)
        cx, cy = pos_map.get(pid, (0.0, 0.0))
        z_mm = z_map.get(lyr, lyr * 0.030)

        vecs = import_machine_txt_to_vectors(os.path.join(laser1_dir, fname))
        if max_vectors_per_layer > 0 and len(vecs) > max_vectors_per_layer:
            stride = max(1, math.ceil(len(vecs) / max_vectors_per_layer))
            vecs = vecs[::stride]

        for v in vecs:
            vals = (v.x1 + cx, v.y1 + cy, v.x2 + cx, v.y2 + cy, z_mm, v.power_w)
            if not all(math.isfinite(float(c)) for c in vals):
                continue
            segments.append(
                [
                    round(vals[0], 3),
                    round(vals[1], 3),
                    round(vals[2], 3),
                    round(vals[3], 3),
                    round(vals[4], 3),
                    lyr,
                    pid,
                    round(vals[5], 1),
                    1 if v.is_spot else 0,
                ]
            )

    # 全局向量数封顶 120k，防止超大零件导出的离线单文件 HTML 在浏览器中卡死
    max_total_segments = 120_000
    if len(segments) > max_total_segments:
        stride = max(1, math.ceil(len(segments) / max_total_segments))
        segments = segments[::stride]

    payload_json = json.dumps(segments, separators=(",", ":"), allow_nan=False)
    proj_title = html.escape(os.path.basename(abs_proj))
    html_text = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>SolidifyX v2.0 3D Preview - {proj_title}</title>
<style>
  body {{ margin:0; font-family: "Microsoft YaHei", sans-serif; background:#0f172a; color:#e2e8f0; overflow:hidden; }}
  #bar {{ display:flex; gap:14px; align-items:center; padding:8px 14px; background:#1e293b; border-bottom:1px solid #334155; font-size:13px; }}
  canvas {{ display:block; width:100vw; height:calc(100vh - 42px); cursor:grab; }}
  input[type=range] {{ width:160px; }}
  select, button {{ background:#334155; color:#f8fafc; border:1px solid #475569; padding:3px 8px; border-radius:4px; }}
</style>
</head>
<body>
<div id="bar">
  <strong>SolidifyX 3D Toolpath ({proj_title})</strong>
  <label>最大显示层 / Max Layer: <input id="lyrMax" type="range" min="1" max="{max_layer}" value="{max_layer}"> <span id="lyrVal">{max_layer}</span></label>
  <label>着色 / Color: <select id="cmode"><option value="power">功率 Power (W)</option><option value="layer">层高 Z-Layer</option></select></label>
  <button onclick="resetView()">重置视角 / Reset</button>
  <span id="stat">Vectors: {len(segments)}</span>
</div>
<canvas id="cv"></canvas>
<script>
const SEGS = {payload_json};
const MAX_LYR = {max_layer};
const cv = document.getElementById('cv');
const ctx = cv.getContext('2d');
let yaw = 0.65, pitch = 0.55, zoom = 1.0, panX = 0, panY = 0;
let drag = false, lastX = 0, lastY = 0;

let cx = 0, cy = 0, cz = 0, pMin = 1e9, pMax = -1e9, radius = 10;
if (SEGS.length > 0) {{
  let xMin = 1e9, xMax = -1e9, yMin = 1e9, yMax = -1e9, zMin = 1e9, zMax = -1e9;
  for (const s of SEGS) {{
    xMin = Math.min(xMin, s[0], s[2]); xMax = Math.max(xMax, s[0], s[2]);
    yMin = Math.min(yMin, s[1], s[3]); yMax = Math.max(yMax, s[1], s[3]);
    zMin = Math.min(zMin, s[4]); zMax = Math.max(zMax, s[4]);
    pMin = Math.min(pMin, s[7]); pMax = Math.max(pMax, s[7]);
  }}
  cx = 0.5 * (xMin + xMax); cy = 0.5 * (yMin + yMax); cz = 0.5 * (zMin + zMax);
  radius = Math.max(5, Math.hypot(xMax - xMin, yMax - yMin, zMax - zMin));
}}
function resetView() {{ yaw = 0.65; pitch = 0.55; zoom = 1.0; panX = 0; panY = 0; draw(); }}
function resize() {{ cv.width = window.innerWidth; cv.height = window.innerHeight - 42; draw(); }}
window.addEventListener('resize', resize);
cv.addEventListener('mousedown', e => {{ drag = true; lastX = e.clientX; lastY = e.clientY; }});
window.addEventListener('mouseup', () => drag = false);
window.addEventListener('mousemove', e => {{
  if (!drag) return;
  yaw += (e.clientX - lastX) * 0.008;
  pitch = Math.max(-1.45, Math.min(1.45, pitch + (e.clientY - lastY) * 0.008));
  lastX = e.clientX; lastY = e.clientY;
  draw();
}});
cv.addEventListener('wheel', e => {{
  e.preventDefault();
  zoom *= (e.deltaY < 0 ? 1.12 : 0.89);
  draw();
}}, {{ passive: false }});
document.getElementById('lyrMax').addEventListener('input', e => {{
  document.getElementById('lyrVal').textContent = e.target.value;
  draw();
}});
document.getElementById('cmode').addEventListener('change', draw);
function proj(x, y, z, scale) {{
  const dx = x - cx, dy = y - cy, dz = (z - cz) * 3.0;
  const x1 = dx * Math.cos(yaw) - dy * Math.sin(yaw);
  const y1 = dx * Math.sin(yaw) + dy * Math.cos(yaw);
  const z2 = y1 * Math.sin(pitch) + dz * Math.cos(pitch);
  const y2 = y1 * Math.cos(pitch) - dz * Math.sin(pitch);
  return [cv.width * 0.5 + panX + x1 * scale, cv.height * 0.5 + panY - z2 * scale, y2];
}}
function colorFor(s, mode) {{
  let t = mode === 'power' ? ((s[7] - pMin) / Math.max(pMax - pMin, 1e-6)) : (s[5] / Math.max(MAX_LYR, 1));
  const hue = Math.round((1.0 - Math.max(0, Math.min(1, t))) * 220);
  return `hsl(${{hue}}, 88%, 58%)`;
}}
function draw() {{
  ctx.fillStyle = '#0f172a';
  ctx.fillRect(0, 0, cv.width, cv.height);
  const lim = parseInt(document.getElementById('lyrMax').value, 10);
  const mode = document.getElementById('cmode').value;
  const scale = (Math.min(cv.width, cv.height) * 0.72 / radius) * zoom;
  ctx.lineWidth = 1.25;
  let shown = 0;
  for (const s of SEGS) {{
    if (s[5] > lim) continue;
    shown++;
    const p1 = proj(s[0], s[1], s[4], scale);
    ctx.strokeStyle = colorFor(s, mode);
    if (s[8] === 1) {{
      ctx.fillStyle = ctx.strokeStyle;
      ctx.fillRect(p1[0] - 1.5, p1[1] - 1.5, 3, 3);
    }} else {{
      const p2 = proj(s[2], s[3], s[4], scale);
      ctx.beginPath(); ctx.moveTo(p1[0], p1[1]); ctx.lineTo(p2[0], p2[1]); ctx.stroke();
    }}
  }}
  document.getElementById('stat').textContent = `Showing: ${{shown}} / ${{SEGS.length}} vectors`;
}}
resize();
</script>
</body>
</html>
"""
    return atomic_write_text(abs_out, html_text, encoding="utf-8")


def render_benchmark_comparison_chart(
    records: Sequence[Dict[str, Any]],
    out_path: str,
    dpi: int = 220,
) -> str:
    """绘制四维度多策略对比评估柱状图 `Benchmark_Ablation_Comparison.png`。"""
    with _MPL_RENDER_LOCK:
        return _render_benchmark_comparison_chart_locked(records, out_path, dpi=dpi)


def _render_benchmark_comparison_chart_locked(
    records: Sequence[Dict[str, Any]],
    out_path: str,
    dpi: int = 220,
) -> str:
    _configure_figure_fonts()
    dpi = max(72, min(int(dpi), 300))
    abs_out = os.path.abspath(out_path)
    os.makedirs(os.path.dirname(abs_out), exist_ok=True)

    fig = Figure(figsize=(13.2, 8.8), dpi=dpi)
    try:
        FigureCanvasAgg(fig)
        axes = [fig.add_subplot(2, 2, 1), fig.add_subplot(2, 2, 2), fig.add_subplot(2, 2, 3), fig.add_subplot(2, 2, 4)]
        archetypes = list(dict.fromkeys(r["archetype"] for r in records))
        schemes = list(dict.fromkeys(r["scheme"] for r in records))
        palette = ["#64748b", "#f59e0b", "#10b981", "#2563eb", "#8b5cf6"]
        lookup = {(r["archetype"], r["scheme"]): r for r in records}
        x = np.arange(len(archetypes), dtype=float)
        width = 0.78 / max(len(schemes), 1)
        panel_specs = [
            (axes[0], "total_jump_mm", "Total Jump Distance (mm) ↓", "Non-Lasering Travel (mm)"),
            (axes[1], "jump_ratio_pct", "Non-Lasering Jump Ratio (%) ↓", "Jump / Total Path (%)"),
            (axes[2], "short_turn_risk_count", "Thermal Hotspot Risks ↓", "Unrelaxed Short-Turn Count"),
            (axes[3], "wall_time_s", "Compile Wall Time (s) ↓", "Execution Time (s)"),
        ]
        for ax, field_name, title, ylabel in panel_specs:
            for s_idx, sch in enumerate(schemes):
                vals = [float(lookup[(arch, sch)].get(field_name, 0.0)) if (arch, sch) in lookup else 0.0 for arch in archetypes]
                offset = (s_idx - (len(schemes) - 1) / 2.0) * width
                bars = ax.bar(x + offset, vals, width=width * 0.92, color=palette[s_idx % len(palette)], label=sch, alpha=0.9)
                for bar, val in zip(bars, vals):
                    ax.text(bar.get_x() + bar.get_width() / 2.0, bar.get_height(), f"{val:.1f}" if val >= 10 else f"{val:.2f}", ha="center", va="bottom", fontsize=7.2)
            ax.set_xticks(x)
            ax.set_xticklabels(archetypes, fontsize=8.0, rotation=8)
            ax.set_ylabel(ylabel, fontsize=8.5)
            ax.set_title(title, fontsize=10.0, fontweight="bold")
            ax.grid(True, axis="y", linestyle=":", alpha=0.45)
        handles, labels = axes[0].get_legend_handles_labels()
        if handles:
            fig.legend(handles, labels, loc="upper center", bbox_to_anchor=(0.5, 0.945), ncol=len(schemes), fontsize=8.5, framealpha=0.92)
        fig.suptitle("SolidifyX v2.0 Multi-Strategy Benchmark Comparison", fontsize=12.0, fontweight="bold", y=0.985)
        fig.tight_layout(rect=(0.0, 0.0, 1.0, 0.90))
        fig.savefig(abs_out, dpi=dpi)
        return abs_out
    finally:
        fig.clear()
