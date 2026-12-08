"""SolidifyX v2.0 桌面端共用界面辅助、表单布局器与安全画布渲染模块 (`gui_widgets.py`)。

功能职责：
    1. Windows / Tkinter 高分屏 DPI 缩放、安全模态弹窗与自动递增工程名/磁盘扫描；
    2. 保留缩放视野的 `render_editor_canvas`、`draw_canvas_placeholder` 与 `safe_canvas_draw`
       （避免无头隐藏测试销毁主循环时遗留孤立 Tcl `idle_draw` 句柄）；
    3. 抽离 Tab 1、Tab 3 与新建工程向导的参数表单构建器，保持主 GUI 模块精简可读 (`<= 480` 行)。
"""

from __future__ import annotations

import glob
import math
import os
import re
import tkinter as tk
from tkinter import scrolledtext, ttk
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import matplotlib as mpl
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk
from matplotlib.collections import LineCollection
from matplotlib.figure import Figure
from matplotlib.widgets import RectangleSelector
import numpy as np

from .csv_serializer import PROCESS_PRESETS
from .models import ScanVector

mpl.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
mpl.rcParams["axes.unicode_minus"] = False

ZONE_COLORS: Dict[str, str] = {
    "contour": "#0284c7", "core": "#2563eb", "downskin": "#d97706",
    "upskin": "#059669", "thinwall": "#dc2626", "support": "#7c3aed",
}

MELT_OPTIONS: Tuple[str, ...] = (
    "1 - 连续线扫", "2 - 矩形点熔", "3 - 蜂窝点熔", "4 - 回形线(外→内)", "5 - 回形线(内→外)",
)
MELT_LABEL_BY_ID: Dict[int, str] = {i + 1: opt for i, opt in enumerate(MELT_OPTIONS)}
ZONE_KEY_TO_CN: Dict[str, str] = {"all": "全部", "contour": "轮廓", "downskin": "下表面", "upskin": "上表面", "thinwall": "薄壁", "core": "核心", "support": "支撑"}
ZONE_CN_TO_KEY: Dict[str, str] = {v: k for k, v in ZONE_KEY_TO_CN.items()} | {k: k for k in ZONE_KEY_TO_CN}
ZONE_FILTERS: Tuple[str, ...] = tuple(ZONE_KEY_TO_CN.values())
TYPE_FILTERS: Tuple[str, ...] = ("全部", "线扫", "点熔")
TYPE_CN_TO_KEY: Dict[str, str] = {"全部": "all", "all": "all", "线扫": "line", "line": "line", "点熔": "spot", "spot": "spot"}
BATCH_MODES: Tuple[str, ...] = ("保持不变", "直接设定", "比例缩放", "首尾渐变")
BATCH_CN_TO_KEY: Dict[str, str] = {"保持不变": "keep", "keep": "keep", "直接设定": "set", "set": "set", "比例缩放": "scale", "scale": "scale", "首尾渐变": "ramp", "ramp": "ramp"}
COLOR_MODES: Tuple[str, ...] = ("功率", "速度", "分区", "顺序")
COLOR_CN_TO_KEY: Dict[str, str] = {"功率": "power", "power": "power", "速度": "speed", "speed": "speed", "分区": "zone", "zone": "zone", "顺序": "order", "order": "order"}
GEOM_KEY_TO_CN: Dict[str, str] = {"cli": "CLI 切片", "rect": "矩形试样"}
GEOM_CN_TO_KEY: Dict[str, str] = {v: k for k, v in GEOM_KEY_TO_CN.items()} | {k: k for k in GEOM_KEY_TO_CN}
COORD_KEY_TO_CN: Dict[str, str] = {"keep_magics": "保持切片原位", "override": "指定全局坐标"}
COORD_CN_TO_KEY: Dict[str, str] = {v: k for k, v in COORD_KEY_TO_CN.items()} | {k: k for k in COORD_KEY_TO_CN}
THIN_KEY_TO_CN: Dict[str, str] = {"medial": "中轴线扫", "spot": "点熔填充"}
THIN_CN_TO_KEY: Dict[str, str] = {v: k for k, v in THIN_KEY_TO_CN.items()} | {k: k for k in THIN_KEY_TO_CN}
INTERLACE_KEY_TO_CN: Dict[str, str] = {"sequential": "顺序跳线", "halving": "对半插空"}
INTERLACE_CN_TO_KEY: Dict[str, str] = {v: k for k, v in INTERLACE_KEY_TO_CN.items()} | {k: k for k in INTERLACE_KEY_TO_CN}
PURE_KEY_TO_CN: Dict[str, str] = {"adaptive": "自适应混合", "full_spot": "严格全点熔", "full_line": "严格全线扫"}
PURE_CN_TO_KEY: Dict[str, str] = {v: k for k, v in PURE_KEY_TO_CN.items()} | {k: k for k in PURE_KEY_TO_CN}


def get_dpi_scale(widget: tk.Misc) -> float:
    """获取逻辑 DPI 缩放倍率（96 DPI = 1.0；144 DPI = 1.5；192 DPI = 2.0）。"""
    try:
        return max(1.0, float(widget.winfo_fpixels("1i")) / 96.0)
    except Exception:
        return 1.0


def apply_dpi_window_fit(win: tk.Wm, logical_w: int, logical_h: int, max_ratio: float = 0.86, min_screen_ratio: float = 0.0) -> float:
    """按屏幕 DPI 与组件需求动态居中窗口，避免高分屏裁切。"""
    scale = get_dpi_scale(win)  # type: ignore[arg-type]
    sw = max(800, int(win.winfo_screenwidth()))  # type: ignore[attr-defined]
    sh = max(600, int(win.winfo_screenheight()))  # type: ignore[attr-defined]
    win.update_idletasks()  # type: ignore[attr-defined]
    req_w, req_h = int(win.winfo_reqwidth()), int(win.winfo_reqheight())  # type: ignore[attr-defined]
    w = min(int(sw * max_ratio), max(req_w + 28, int(logical_w * scale), int(sw * min_screen_ratio)))
    h = min(int(sh * max_ratio), max(req_h + 28, int(logical_h * scale), int(sh * min_screen_ratio)))
    x, y = max(0, (sw - w) // 2), max(0, (sh - h) // 2)
    win.geometry(f"{w}x{h}+{x}+{y}")
    win.minsize(min(w, int(logical_w * 0.78 * scale)), min(h, int(logical_h * 0.78 * scale)))
    setattr(win, "_applied_geometry", (w, h))
    return scale


def configure_hidpi_ttk_styles(root: tk.Misc) -> float:
    """按系统 DPI 缩放 ttk Treeview 行高与按钮/页签内边距。"""
    scale = get_dpi_scale(root)
    style = ttk.Style(root)
    style.configure("Treeview", rowheight=max(24, int(22 * scale)))
    style.configure("Treeview.Heading", padding=(4, 4))
    style.configure("TButton", padding=(8, 4))
    style.configure("TNotebook.Tab", padding=(12, 5))
    return scale


def make_modal_dialog(dlg: tk.Toplevel, parent: tk.Misc) -> None:
    """安全将子窗口置顶为模态对话框；无头隐藏测试环境跳过系统级抢占。"""
    top = parent.winfo_toplevel()
    if not top.winfo_viewable():
        return
    dlg.transient(top)
    dlg.lift()
    dlg.update_idletasks()
    if dlg.winfo_viewable():
        try:
            dlg.grab_set()
            dlg.focus_force()
        except tk.TclError:
            pass


def cancel_canvas_idle(canvas: Any) -> None:
    """销毁前取消残留的 Matplotlib `after_idle` 重绘任务，防止跨 Tcl 解释器悬空句柄。"""
    idle_id = getattr(canvas, "_idle_draw_id", None)
    if idle_id is not None:
        try:
            canvas.get_tk_widget().after_cancel(idle_id)
        except Exception:
            pass
        setattr(canvas, "_idle_draw_id", None)


def safe_canvas_draw(canvas: Any) -> None:
    """窗口可见时调度 `draw_idle`；无头隐藏窗口下清理挂起句柄后直接跳过。"""
    try:
        if not canvas.get_tk_widget().winfo_viewable():
            cancel_canvas_idle(canvas)
            return
    except Exception:
        return
    canvas.draw_idle()


def next_available_project_name(output_root: str, prefix: str = "SolidifyX_Study_") -> str:
    """扫描输出根目录，返回首个未被占用的默认工程名（如 `SolidifyX_Study_02`）。"""
    root = os.path.abspath(output_root or "output")
    for idx in range(1, 1000):
        cand = f"{prefix}{idx:02d}"
        if not os.path.exists(os.path.join(root, cand)):
            return cand
    return f"{prefix}999"


def infer_project_name_from_csv(csv_path: str) -> str:
    """从配置 CSV 文件名推导工程名（自动剥离 `_config` 后缀）。"""
    stem = os.path.splitext(os.path.basename(csv_path))[0].strip()
    if stem.lower().endswith("_config") and len(stem) > 7:
        stem = stem[:-7]
    return stem or "SolidifyX_Project"


def discover_project_parts_and_layers(project_dir: str) -> Dict[int, List[int]]:
    """扫描工程目录下的机器轨迹 TXT，返回 `{part_id: sorted_layers}` 映射。"""
    laser1 = os.path.join(os.path.abspath(project_dir), "laser1")
    pattern = re.compile(r"^laser_1_part_(\d+)_layer_(\d+)\.txt$", re.IGNORECASE)
    mapping: Dict[int, set[int]] = {}
    for path in glob.glob(os.path.join(laser1, "laser_1_part_*_layer_*.txt")):
        m = pattern.match(os.path.basename(path))
        if m:
            mapping.setdefault(int(m.group(1)), set()).add(int(m.group(2)))
    return {pid: sorted(lyrs) for pid, lyrs in sorted(mapping.items())}


def draw_canvas_placeholder(ax: Any, canvas: Any, title: str, subtitle: str = "") -> None:
    """工程未编译或切换配置时绘制空白占位提示，防止残留旧图。"""
    ax.clear()
    ax.set_facecolor("#f8fafc")
    ax.set_xticks([])
    ax.set_yticks([])
    ax.set_xlim(0.0, 1.0)
    ax.set_ylim(0.0, 1.0)
    ax.text(0.5, 0.56, title, ha="center", va="center", fontsize=11, fontweight="bold", color="#334155")
    if subtitle:
        ax.text(0.5, 0.42, subtitle, ha="center", va="center", fontsize=9, color="#64748b")
    ax.set_title("")
    setattr(ax, "_has_vector_bounds", False)
    safe_canvas_draw(canvas)


def find_nearest_vector_index(vectors: Sequence[ScanVector], px: float, py: float, tol: float) -> int:
    """检索与点击坐标 `(px, py)` 最近的轨迹下标；超出容差 `tol` 返回 `-1`。"""
    best_idx, best_dist = -1, float("inf")
    for idx, v in enumerate(vectors):
        x1, y1, x2, y2 = v.effective_endpoints()
        dx, dy = x2 - x1, y2 - y1
        len2 = dx * dx + dy * dy
        t = 0.0 if len2 <= 1e-12 else max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / len2))
        d = math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))
        if d < best_dist:
            best_idx, best_dist = idx, d
    return best_idx if best_dist <= tol else -1


def render_editor_canvas(
    ax: Any, canvas: Any, vectors: Sequence[ScanVector], selected_indices: Sequence[int],
    color_mode: str, show_jumps: bool, show_arrows: bool, show_ids: bool, title: str, reset_view: bool = True,
) -> None:
    """在 Tab 2 交互画布绘制轨迹，局部拾取与改参时保留用户缩放视野 (`reset_view=False`)。"""
    had_bounds = bool(getattr(ax, "_has_vector_bounds", False))
    saved_xlim, saved_ylim = ax.get_xlim(), ax.get_ylim()
    ax.clear()
    ax.set_facecolor("#ffffff")
    if not vectors:
        draw_canvas_placeholder(ax, canvas, "当前层无轨迹数据", title)
        return
    c_mode = COLOR_CN_TO_KEY.get(color_mode, color_mode)

    dis_segs = [[v.effective_endpoints()[:2], v.effective_endpoints()[2:]] for v in vectors if not v.enabled and not v.is_spot]
    if dis_segs:
        ax.add_collection(LineCollection(dis_segs, colors="#cbd5e1", linewidths=0.7, linestyles="dotted", zorder=1))

    active_lines = [v for v in vectors if v.enabled and not v.is_spot]
    if active_lines:
        segs = [[v.effective_endpoints()[:2], v.effective_endpoints()[2:]] for v in active_lines]
        if c_mode == "zone":
            lc = LineCollection(segs, colors=[ZONE_COLORS.get(v.zone, "#2563eb") for v in active_lines], linewidths=1.25, zorder=2)
        else:
            vals = np.array([v.power_w if c_mode == "power" else (v.speed_or_dwell if c_mode == "speed" else v.exec_order) for v in active_lines], dtype=float)
            norm = (vals - vals.min()) / max(float(vals.max() - vals.min()), 1e-6)
            lc = LineCollection(segs, array=norm, cmap="plasma", linewidths=1.25, zorder=2)
        ax.add_collection(lc)

    spots = [v for v in vectors if v.enabled and v.is_spot]
    if spots:
        ax.scatter([v.x1 for v in spots], [v.y1 for v in spots], c="#0f766e", s=14, zorder=3)

    if show_jumps:
        ordered = sorted([v for v in vectors if v.enabled], key=lambda item: item.exec_order)
        jumps = [[a.effective_endpoints()[2:], b.effective_endpoints()[:2]] for a, b in zip(ordered, ordered[1:]) if math.hypot(b.effective_endpoints()[0] - a.effective_endpoints()[2], b.effective_endpoints()[1] - a.effective_endpoints()[3]) > 1e-3]
        if jumps:
            ax.add_collection(LineCollection(jumps, colors="#ef4444", linewidths=0.75, linestyles="--", alpha=0.55, zorder=2))

    if show_arrows:
        arr_src = [vectors[i] for i in selected_indices if i < len(vectors) and not vectors[i].is_spot] or (active_lines if len(active_lines) <= 80 else [])
        for v in arr_src[:60]:
            ex1, ey1, ex2, ey2 = v.effective_endpoints()
            ax.annotate("", xy=(ex2, ey2), xytext=(ex1, ey1), arrowprops=dict(arrowstyle="->", color="#0e7490", lw=0.9), zorder=4)

    if show_ids:
        for v in [item for item in vectors if item.enabled][:120]:
            ex1, ey1, ex2, ey2 = v.effective_endpoints()
            ax.text(0.5 * (ex1 + ex2), 0.5 * (ey1 + ey2), f"#{v.vec_id}", fontsize=6.5, color="#334155", zorder=7)

    sel_lines = [vectors[i] for i in selected_indices if i < len(vectors) and not vectors[i].is_spot]
    if sel_lines:
        ax.add_collection(LineCollection([[v.effective_endpoints()[:2], v.effective_endpoints()[2:]] for v in sel_lines], colors="#06b6d4", linewidths=2.6, zorder=5))
    sel_spots = [vectors[i] for i in selected_indices if i < len(vectors) and vectors[i].is_spot]
    if sel_spots:
        ax.scatter([v.x1 for v in sel_spots], [v.y1 for v in sel_spots], edgecolors="#06b6d4", facecolors="none", s=55, linewidths=1.8, zorder=6)

    if reset_view or not had_bounds:
        ax.autoscale()
    else:
        ax.set_xlim(saved_xlim)
        ax.set_ylim(saved_ylim)
    setattr(ax, "_has_vector_bounds", True)
    ax.set_aspect("equal", adjustable="box")
    ax.grid(True, linestyle=":", alpha=0.35)
    ax.set_xlabel("局部 X (mm)")
    ax.set_ylabel("局部 Y (mm)")
    ax.set_title(f"{title} | 共 {len(vectors)} 条 | 已选 {len(selected_indices)} 条")
    safe_canvas_draw(canvas)


def build_tab1_widgets(app: Any) -> None:
    """构建主窗口 Tab 1 界面控件并绑定至 `app` 属性。"""
    form = ttk.LabelFrame(app.tab_build, text="工程配置、向导与编译控制", padding=8)
    form.pack(fill=tk.X, pady=(0, 6))
    r1 = ttk.Frame(form); r1.pack(fill=tk.X, pady=2)
    ttk.Button(r1, text="+ 新建工程 / 导入 .cli 向导", command=app.open_new_project_wizard).pack(side=tk.LEFT, padx=(0, 6))
    ttk.Label(r1, text="配置 CSV:").pack(side=tk.LEFT)
    ttk.Entry(r1, textvariable=app.var_csv_path, width=44).pack(side=tk.LEFT, padx=4, fill=tk.X, expand=True)
    ttk.Button(r1, text="选择 CSV", command=app._browse_csv).pack(side=tk.LEFT, padx=2)
    ttk.Button(r1, text="导出标准模板", command=app._export_template_ui).pack(side=tk.LEFT, padx=2)

    r2 = ttk.Frame(form); r2.pack(fill=tk.X, pady=4)
    ttk.Label(r2, text="输出根目录:").pack(side=tk.LEFT)
    ttk.Entry(r2, textvariable=app.var_out_root, width=36).pack(side=tk.LEFT, padx=4)
    ttk.Button(r2, text="浏览", command=app._browse_out_root).pack(side=tk.LEFT, padx=2)
    ttk.Label(r2, text="工程名称(可选):").pack(side=tk.LEFT, padx=(10, 2))
    ttk.Entry(r2, textvariable=app.var_proj_name, width=18).pack(side=tk.LEFT, padx=2)
    ttk.Checkbutton(r2, text="严格防碰撞中止", variable=app.var_strict_layout).pack(side=tk.LEFT, padx=8)

    btns = ttk.Frame(form); btns.pack(fill=tk.X, pady=2)
    app.btn_build = ttk.Button(btns, text="开始编译与审计", command=app._start_build_async)
    app.btn_build.pack(side=tk.LEFT, padx=2)
    ttk.Button(btns, text="预览基板排布", command=app._preview_layout).pack(side=tk.LEFT, padx=4)
    ttk.Button(btns, text="进入逐轨迹精调 ->", command=app._jump_to_editor).pack(side=tk.RIGHT, padx=2)

    paned = ttk.PanedWindow(app.tab_build, orient=tk.HORIZONTAL); paned.pack(fill=tk.BOTH, expand=True)
    left = ttk.LabelFrame(paned, text="基板轮廓排布预览", padding=4); paned.add(left, weight=5)
    app.fig_layout = Figure(figsize=(5.4, 5.0), dpi=100)
    app.ax_layout = app.fig_layout.add_subplot(111)
    app.canvas_layout = FigureCanvasTkAgg(app.fig_layout, master=left)
    app.canvas_layout.get_tk_widget().pack(fill=tk.BOTH, expand=True)
    right = ttk.LabelFrame(paned, text="编译与协议审计日志", padding=4); paned.add(right, weight=5)
    app.txt_build_log = scrolledtext.ScrolledText(right, wrap=tk.WORD, font=("Consolas", 9))
    app.txt_build_log.pack(fill=tk.BOTH, expand=True)


def build_tab3_widgets(app: Any) -> None:
    """构建主窗口 Tab 3 可视化、异步动画与消融评估控件并绑定至 `app`。"""
    bar = ttk.LabelFrame(app.tab_visual, text="工程分析、动画预览与消融评估", padding=6)
    bar.pack(fill=tk.X, pady=(0, 6))
    r1 = ttk.Frame(bar); r1.pack(fill=tk.X, pady=2)
    ttk.Label(r1, text="目标工程:").pack(side=tk.LEFT)
    ttk.Entry(r1, textvariable=app.var_vis_proj, width=44).pack(side=tk.LEFT, padx=4, fill=tk.X, expand=True)
    ttk.Button(r1, text="打开工程", command=app._browse_vis_project).pack(side=tk.LEFT, padx=2)

    r2 = ttk.Frame(bar); r2.pack(fill=tk.X, pady=3)
    ttk.Button(r2, text="评估五维指标", command=app._eval_current_project_ui).pack(side=tk.LEFT, padx=2)
    ttk.Label(r2, text="动画零件:").pack(side=tk.LEFT, padx=(6, 2))
    app.cmb_vis_part = ttk.Combobox(r2, textvariable=app.var_vis_part, width=5, state="readonly")
    app.cmb_vis_part.pack(side=tk.LEFT)
    app.cmb_vis_part.bind("<<ComboboxSelected>>", lambda _e: app._on_vis_part_changed())
    ttk.Label(r2, text="层:").pack(side=tk.LEFT, padx=(4, 2))
    app.spn_vis_layer = ttk.Spinbox(r2, from_=1, to=9999, textvariable=app.var_vis_layer, width=5)
    app.spn_vis_layer.pack(side=tk.LEFT, padx=(0, 4))
    ttk.Button(r2, text="生成扫描动画", command=app._render_gif_ui).pack(side=tk.LEFT, padx=2)
    ttk.Button(r2, text="生成离线 3D 视图", command=app._render_html3d_ui).pack(side=tk.LEFT, padx=2)
    ttk.Button(r2, text="浏览器预览 3D", command=app._open_html3d).pack(side=tk.LEFT, padx=2)
    ttk.Checkbutton(r2, text="仅测当前 CSV", variable=app.var_bench_use_current).pack(side=tk.RIGHT, padx=4)
    app.btn_bench = ttk.Button(r2, text="运行四方案消融对比", command=app._start_benchmark_async)
    app.btn_bench.pack(side=tk.RIGHT, padx=2)

    r3 = ttk.Frame(bar); r3.pack(fill=tk.X, pady=2)
    ttk.Label(r3, text="视图选择:").pack(side=tk.LEFT)
    app.cmb_images = ttk.Combobox(r3, textvariable=app.var_img_choice, width=56, state="readonly")
    app.cmb_images.pack(side=tk.LEFT, padx=4, fill=tk.X, expand=True)
    app.cmb_images.bind("<<ComboboxSelected>>", lambda _e: app._show_selected_image())

    paned = ttk.PanedWindow(app.tab_visual, orient=tk.HORIZONTAL); paned.pack(fill=tk.BOTH, expand=True)
    img_frame = ttk.LabelFrame(paned, text="工程图像查看器", padding=4); paned.add(img_frame, weight=6)
    app.fig_vis = Figure(figsize=(6.0, 5.0), dpi=100)
    app.ax_vis = app.fig_vis.add_subplot(111)
    app.canvas_vis = FigureCanvasTkAgg(app.fig_vis, master=img_frame)
    app.canvas_vis.get_tk_widget().pack(fill=tk.BOTH, expand=True)
    met_frame = ttk.LabelFrame(paned, text="五维定量指标与消融汇总", padding=4); paned.add(met_frame, weight=4)
    app.txt_metrics = scrolledtext.ScrolledText(met_frame, wrap=tk.WORD, font=("Consolas", 9))
    app.txt_metrics.pack(fill=tk.BOTH, expand=True)


def build_wizard_tabs(wiz: Any, right: ttk.LabelFrame) -> None:
    """搭建新建向导右侧双页签语义化表单与预设应用栏。"""
    pre_bar = ttk.Frame(right); pre_bar.pack(fill=tk.X, pady=(0, 4))
    ttk.Label(pre_bar, text="策略预设:").pack(side=tk.LEFT)
    wiz._preset_key_by_label = {v: k for k, v in PROCESS_PRESETS.items()}
    wiz.cmb_preset = ttk.Combobox(pre_bar, width=32, state="readonly", values=list(PROCESS_PRESETS.values()))
    wiz.cmb_preset.current(0); wiz.cmb_preset.pack(side=tk.LEFT, padx=4, fill=tk.X, expand=True)
    ttk.Button(pre_bar, text="应用预设", command=wiz._on_apply_preset).pack(side=tk.LEFT, padx=2)
    ttk.Button(pre_bar, text="更新当前零件", command=wiz._on_apply_part_form).pack(side=tk.LEFT, padx=2)

    nb = ttk.Notebook(right); nb.pack(fill=tk.BOTH, expand=True)
    t_core, t_adv = ttk.Frame(nb, padding=6), ttk.Frame(nb, padding=6)
    nb.add(t_core, text="核心几何与熔融参数")
    nb.add(t_adv, text="自适应分区与视图导出")

    for r_idx, (lbl, key, browse_cb, clr_cb) in enumerate([
        ("CLI 实体路径:", "cli_path", wiz._browse_single_cli, None),
        ("支撑 CLI 路径:", "sup_cli", wiz._browse_support_cli, wiz._clear_support_cli),
    ]):
        ttk.Label(t_core, text=lbl).grid(row=r_idx, column=0, sticky=tk.W, padx=(4, 2), pady=3)
        box = ttk.Frame(t_core); box.grid(row=r_idx, column=1, columnspan=3, sticky=tk.EW, padx=(0, 6), pady=3)
        ent = ttk.Entry(box, textvariable=wiz.fvars[key]); ent.pack(side=tk.LEFT, fill=tk.X, expand=True)
        btn = ttk.Button(box, text="浏览", width=6, command=browse_cb); btn.pack(side=tk.LEFT, padx=2)
        wiz._field_widgets[key], wiz._field_widgets[f"{key}_btn"] = ent, btn
        if clr_cb is not None:
            bclr = ttk.Button(box, text="清空", width=5, command=clr_cb); bclr.pack(side=tk.LEFT, padx=1)
            wiz._field_widgets[f"{key}_clr"] = bclr

    _grid(wiz, t_core, 2, [
        ("几何来源:", "geom_src", 14, tuple(GEOM_KEY_TO_CN.values())), ("坐标映射模式:", "coord_mode", 14, tuple(COORD_KEY_TO_CN.values())),
        ("全局中心 X(mm):", "cx", 12, None), ("全局中心 Y(mm):", "cy", 12, None),
        ("试样尺寸 X(mm):", "sx", 12, None), ("试样尺寸 Y(mm):", "sy", 12, None),
        ("试样起始层:", "l_start", 12, None), ("试样终止层:", "l_end", 12, None),
        ("单文件支撑 ID:", "sup_ids", 14, None), ("熔融策略:", "melt_strategy", 18, MELT_OPTIONS),
        ("填充功率(W):", "power_h", 12, None), ("线扫速度(mm/s):", "speed_h", 12, None),
        ("扫描线距(mm):", "offset_h", 12, None), ("跳线步距:", "order_h", 12, None),
        ("跳线排布模式:", "interlace_mode", 14, tuple(INTERLACE_KEY_TO_CN.values())), ("轮间冷却(s):", "wait_round", 12, None),
        ("纯度约束模式:", "pure_mode", 14, tuple(PURE_KEY_TO_CN.values())), ("点熔驻留(s):", "dwell", 14, None),
        ("点距 X(mm):", "spot_dx", 12, None), ("点距 Y(mm):", "spot_dy", 12, None),
        ("跳点步距 X:", "spot_ox", 12, None), ("跳点步距 Y:", "spot_oy", 12, None),
        ("启用轮廓扫描:", "sw_contour", 0, "check"), ("轮廓圈数:", "c_loops", 12, None),
        ("光斑补偿(mm):", "beam_comp", 12, None), ("轮廓功率(W):", "p_contour", 12, None),
        ("轮廓速度(mm/s):", "v_contour", 12, None), ("支撑功率(W):", "p_support", 12, None),
        ("支撑速度(mm/s):", "v_support", 12, None),
    ])
    _grid(wiz, t_adv, 0, [
        ("启用自适应分区:", "sw_zone", 0, "check"), ("临界悬垂角(°):", "overhang_deg", 12, None),
        ("薄壁阈值(mm):", "thin_w", 12, None), ("薄壁策略:", "thin_strat", 12, tuple(THIN_KEY_TO_CN.values())),
        ("下表面功率(W):", "down_p", 12, None), ("下表面速度(mm/s):", "down_v", 12, None),
        ("核心合并层数:", "core_comb", 12, None), ("导出可编辑 CSV:", "exp_vecs", 14, None),
        ("启用单调多边形分解:", "sw_mono", 0, "check"), ("启用 TSP 空跳排序:", "sw_tsp", 0, "check"),
        ("启用短线防过热控制:", "sw_short", 0, "check"), ("导出分区视图:", "sw_zview", 0, "check"),
        ("导出空跳对比图:", "sw_jview", 0, "check"), ("导出向量编号图:", "sw_idview", 0, "check"),
        ("生成离线 3D 视图:", "sw_3d", 0, "check"),
    ])


def _grid(wiz: Any, parent: ttk.Frame, start_row: int, specs: Sequence[Tuple[str, str, int, Any]]) -> None:
    parent.columnconfigure(1, weight=1); parent.columnconfigure(3, weight=1)
    for idx, (label, key, width, kind) in enumerate(specs):
        r, c = start_row + idx // 2, idx % 2
        if kind == "check":
            w: tk.Widget = ttk.Checkbutton(parent, text=label, variable=wiz.fvars[key], onvalue="1", offvalue="0")
            w.grid(row=r, column=c * 2, columnspan=2, sticky=tk.W, padx=(4, 6), pady=3)
        else:
            ttk.Label(parent, text=label).grid(row=r, column=c * 2, sticky=tk.W, padx=(4, 2), pady=3)
            w = ttk.Combobox(parent, textvariable=wiz.fvars[key], width=width, state="readonly", values=kind) if isinstance(kind, tuple) else ttk.Entry(parent, textvariable=wiz.fvars[key], width=width)
            w.grid(row=r, column=c * 2 + 1, sticky=tk.W, padx=(0, 8), pady=3)
        wiz._field_widgets[key] = w


def build_editor_shell_layout(panel: Any) -> None:
    """构建 Tab 2 顶部路径栏、层/着色工具条、左右分栏交互画布与树形表格。"""
    top1 = ttk.Frame(panel, padding=(6, 4, 6, 2)); top1.pack(fill=tk.X)
    ttk.Label(top1, text="当前路径:").pack(side=tk.LEFT)
    ttk.Entry(top1, textvariable=panel.var_proj, width=36).pack(side=tk.LEFT, padx=4, fill=tk.X, expand=True)
    ttk.Button(top1, text="打开工程", command=panel._browse_project).pack(side=tk.LEFT, padx=2)
    ttk.Button(top1, text="打开单层文件", command=panel._browse_standalone_file).pack(side=tk.LEFT, padx=2)

    top2 = ttk.Frame(panel, padding=(6, 2, 6, 4)); top2.pack(fill=tk.X)
    ttk.Label(top2, text="零件:").pack(side=tk.LEFT)
    panel.cmb_part = ttk.Combobox(top2, textvariable=panel.var_part, width=6, state="readonly")
    panel.cmb_part.pack(side=tk.LEFT, padx=(2, 8))
    panel.cmb_part.bind("<<ComboboxSelected>>", lambda _e: panel._on_part_changed())

    ttk.Label(top2, text="层号:").pack(side=tk.LEFT)
    ttk.Button(top2, text="<", width=3, command=lambda: panel._step_layer(-1)).pack(side=tk.LEFT, padx=2)
    panel.spn_layer = ttk.Spinbox(top2, from_=1, to=9999, textvariable=panel.var_layer, width=6, command=panel._on_layer_commit)
    panel.spn_layer.pack(side=tk.LEFT, padx=2); panel.spn_layer.bind("<Return>", lambda _e: panel._on_layer_commit())
    panel.lbl_layer_total = ttk.Label(top2, text="/ 0"); panel.lbl_layer_total.pack(side=tk.LEFT, padx=(1, 2))
    ttk.Button(top2, text=">", width=3, command=lambda: panel._step_layer(1)).pack(side=tk.LEFT, padx=(2, 6))

    ttk.Label(top2, text="着色:").pack(side=tk.LEFT)
    cmb_c = ttk.Combobox(top2, textvariable=panel.var_color_mode, width=7, state="readonly", values=COLOR_MODES)
    cmb_c.pack(side=tk.LEFT, padx=(2, 6)); cmb_c.bind("<<ComboboxSelected>>", lambda _e: panel._redraw_canvas(reset_view=False))

    for txt, var, cmd in [
        ("方向箭头", panel.var_show_arrows, lambda: panel._redraw_canvas(reset_view=False)),
        ("轨迹编号", panel.var_show_ids, lambda: panel._redraw_canvas(reset_view=False)),
        ("空跳连线", panel.var_show_jumps, lambda: panel._redraw_canvas(reset_view=False)),
        ("拖拽框选", panel.var_roi_drag, panel._toggle_selector),
    ]:
        ttk.Checkbutton(top2, text=txt, variable=var, command=cmd).pack(side=tk.LEFT, padx=3)
    ttk.Button(top2, text="复位视野", command=lambda: panel._redraw_canvas(reset_view=True)).pack(side=tk.RIGHT, padx=2)

    ttk.Label(panel, textvariable=panel.var_status, padding=(6, 2)).pack(side=tk.BOTTOM, fill=tk.X)
    paned = ttk.PanedWindow(panel, orient=tk.HORIZONTAL); paned.pack(fill=tk.BOTH, expand=True, padx=6, pady=4)
    left = ttk.Frame(paned); paned.add(left, weight=5)
    panel.fig = Figure(figsize=(5.4, 5.0), dpi=100); panel.ax = panel.fig.add_subplot(111)
    panel.canvas = FigureCanvasTkAgg(panel.fig, master=left)
    panel.toolbar = NavigationToolbar2Tk(panel.canvas, left, pack_toolbar=False)
    panel.toolbar.update(); panel.toolbar.pack(side=tk.BOTTOM, fill=tk.X)
    panel.canvas.get_tk_widget().pack(side=tk.TOP, fill=tk.BOTH, expand=True)
    panel.canvas.mpl_connect("button_press_event", panel._on_canvas_click)
    panel._rect_selector = RectangleSelector(panel.ax, panel._on_roi_box, useblit=False, button=[1], minspanx=0.05, minspany=0.05, spancoords="data", interactive=False)
    panel._toggle_selector()

    right = ttk.Frame(paned, padding=(4, 0)); paned.add(right, weight=6)
    panel._build_param_controls(right); panel._build_filter_and_tree(right); safe_canvas_draw(panel.canvas)
