"""SolidifyX 桌面图形工作台主窗口。

功能职责：
    1. **统一工程状态机**：新建向导、切换 CSV 或导出模板时重置 `current_project_dir`
       并清空第 2/3 页签的旧工程视图、指标与三维路径，防止跨工程串台；
    2. **工程构建与排布页签**：集成单实例向导、基板排布预览、安全碰撞中止处理与异步编译；
    3. **逐轨迹精调页签**：嵌入 `VectorEditorPanel` 进行单条/批量/区域/跨层工艺研究精调；
    4. **可视化与评估页签**：支持零件/层选择、异步动画与离线三维视图生成及五维消融对比。
"""

from __future__ import annotations

import ctypes
import glob
import json
import os
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import webbrowser
from typing import Any, Dict, List, Optional

from PIL import Image

from .cli_loader import build_global_z_grid, index_cli_file, map_index_to_global_layers
from .csv_parser import parse_csv_config
from .editor_gui import VectorEditorPanel
from .gui_widgets import (
    apply_dpi_window_fit, build_tab1_widgets, build_tab3_widgets, cancel_canvas_idle,
    configure_hidpi_ttk_styles, discover_project_parts_and_layers, draw_canvas_placeholder,
    infer_project_name_from_csv, safe_canvas_draw,
)
from .layout import prepare_project_layout
from .metrics import evaluate_compiled_project, run_ablation_benchmark
from .pipeline import build_project_from_csv, export_starter_template
from .vector_io import import_machine_txt_to_vectors
from .version_info import get_app_title
from .visualizer_ext import render_3d_interactive_html, render_scan_animation
from .wizard_gui import NewProjectWizardDialog


def _enable_windows_dpi_awareness() -> None:
    """开启 Windows 进程级 DPI 感知（非 Windows 静默跳过）。"""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # type: ignore[attr-defined]
    except Exception:
        pass


class SolidifyXWorkbenchApp:
    """SolidifyX v2.0 三页签科研工艺与生产编制一体化桌面应用主类。"""

    def __init__(self, root: tk.Tk, initial_project_dir: Optional[str] = None, initial_tab: int = 0) -> None:
        self.root = root
        self._app_title = get_app_title()
        self.root.title(self._app_title)
        self._msg_queue: "queue.Queue[tuple]" = queue.Queue()
        self.current_project_dir: str = ""
        self.last_html3d_path: str = ""
        self.active_wizard: Optional[NewProjectWizardDialog] = None
        self._vis_part_layers: Dict[int, List[int]] = {}
        self._poll_after_id: Optional[str] = None

        self._build_ui()
        apply_dpi_window_fit(self.root, 1440, 900, max_ratio=0.88, min_screen_ratio=0.76)
        if initial_project_dir and os.path.isdir(initial_project_dir):
            self.load_project_into_workbench(initial_project_dir)
        else:
            self.tab_editor.clear_workspace("就绪：请在【工程构建与排布】中创建/编译工程，或点击上方打开工程/单层文件")
            self._clear_tab3_view("暂无已编译工程，请先完成构建或点击上方【打开工程】")
            draw_canvas_placeholder(self.ax_layout, self.canvas_layout, "尚未加载配置 CSV", "点击【+ 新建工程 / 导入 .cli 向导】或【选择 CSV】开始")
        self.notebook.select(initial_tab)
        self.root.bind("<Destroy>", self._on_root_destroy)
        self._poll_after_id = self.root.after(120, self._poll_worker_queue)

    def _on_root_destroy(self, event: tk.Event) -> None:
        if event.widget is not self.root:
            return
        if self._poll_after_id is not None:
            try: self.root.after_cancel(self._poll_after_id)
            except tk.TclError: pass
            self._poll_after_id = None
        for cv in (self.canvas_layout, self.canvas_vis, self.tab_editor.canvas):
            cancel_canvas_idle(cv)

    def _build_ui(self) -> None:
        configure_hidpi_ttk_styles(self.root)
        foot = ttk.Frame(self.root, padding=(8, 2, 8, 5))
        foot.pack(side=tk.BOTTOM, fill=tk.X)
        self.var_global_status = tk.StringVar(value=f"{self._app_title} 就绪")
        ttk.Label(foot, textvariable=self.var_global_status, anchor=tk.W).pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.progress = ttk.Progressbar(foot, mode="indeterminate", length=180)
        self.progress.pack(side=tk.RIGHT)

        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=6, pady=(6, 2))
        self.tab_build = ttk.Frame(self.notebook, padding=8)
        self.tab_editor = VectorEditorPanel(self.notebook, on_status=self._update_global_status)
        self.tab_visual = ttk.Frame(self.notebook, padding=8)
        self.notebook.add(self.tab_build, text="1. 工程构建与排布")
        self.notebook.add(self.tab_editor, text="2. 逐轨迹精调")
        self.notebook.add(self.tab_visual, text="3. 可视化与评估")

        self.var_csv_path = tk.StringVar()
        self.var_out_root = tk.StringVar(value=os.path.abspath("output"))
        self.var_proj_name = tk.StringVar()
        self.var_strict_layout = tk.BooleanVar(value=False)
        build_tab1_widgets(self)

        self.var_vis_proj, self.var_img_choice = tk.StringVar(), tk.StringVar()
        self.var_vis_part, self.var_vis_layer = tk.StringVar(), tk.IntVar(value=1)
        self.var_bench_use_current = tk.BooleanVar(value=True)
        build_tab3_widgets(self)

    def _update_global_status(self, msg: str) -> None:
        self.var_global_status.set(msg)

    # ------------------------------------------------------------------
    # Tab 1: 工程构建、单实例向导与状态同步
    # ------------------------------------------------------------------
    def open_new_project_wizard(self) -> NewProjectWizardDialog:
        """打开单实例新建工程 / `.cli` 导入向导，并在生成配置后重置旧工程视图。"""
        if self.active_wizard is not None:
            try:
                if self.active_wizard.winfo_exists():
                    self.active_wizard.lift(); self.active_wizard.focus_force()
                    return self.active_wizard
            except tk.TclError:
                pass
        dlg = NewProjectWizardDialog(
            self.root,
            default_output_root=self.var_out_root.get().strip() or "output",
            on_created=self._on_wizard_created,
        )
        self.active_wizard = dlg
        return dlg

    def activate_pending_config(self, csv_path: str, out_root: Optional[str] = None, proj_name: Optional[str] = None) -> None:
        """切换到新配置 CSV 时同步清空已编译工程状态与 Tab 2/Tab 3 旧内容，防止串台。"""
        abs_csv = os.path.abspath(csv_path)
        self.var_csv_path.set(abs_csv)
        if out_root:
            self.var_out_root.set(os.path.abspath(out_root))
        eff_name = (proj_name or "").strip() or infer_project_name_from_csv(abs_csv)
        self.var_proj_name.set(eff_name)

        self.current_project_dir = self.last_html3d_path = ""
        self.tab_editor.clear_workspace(f"已加载待编译配置 [{eff_name}]，请先在首页点击【开始编译与审计】")
        self._clear_tab3_view(f"新配置 [{eff_name}] 尚未编译，已重置并清空上一工程视图")
        self._update_global_status(f"待编译新工程配置: {eff_name}")
        self.notebook.select(0)
        self._append_log(f"[待编译配置] 切换工程 [{eff_name}] <- {abs_csv}")
        self._preview_layout()

    def _on_wizard_created(self, csv_path: str, out_root: str, proj_name: str) -> None:
        self.active_wizard = None
        self.activate_pending_config(csv_path, out_root=out_root, proj_name=proj_name)

    def _browse_csv(self) -> None:
        p = filedialog.askopenfilename(title="选择 SolidifyX 参数配置 CSV", filetypes=[("CSV", "*.csv")])
        if p:
            self.activate_pending_config(p, proj_name=infer_project_name_from_csv(p))

    def _browse_out_root(self) -> None:
        d = filedialog.askdirectory(title="选择输出根目录")
        if d:
            self.var_out_root.set(d)

    def _export_template_ui(self) -> None:
        p = filedialog.asksaveasfilename(title="保存标准配置模板 CSV", defaultextension=".csv", initialfile="SolidifyX_v2.0_Template.csv")
        if p:
            saved = export_starter_template(p)
            self.activate_pending_config(saved, proj_name=infer_project_name_from_csv(saved))

    def _append_log(self, msg: str) -> None:
        self.txt_build_log.insert(tk.END, msg + "\n")
        self.txt_build_log.see(tk.END)

    def _collect_layout_preview(self, csv_path: str):
        gcfg, parts = parse_csv_config(csv_path)
        prepared = prepare_project_layout(gcfg, parts)
        return gcfg, prepared.placements, prepared.conflict_report, prepared.floating_z_warning

    def _preview_layout(self) -> None:
        csv_path = self.var_csv_path.get().strip()
        if not csv_path or not os.path.exists(csv_path):
            if self.root.winfo_viewable():
                messagebox.showwarning("提示", "请先选择有效的配置 CSV 文件。")
            return
        try:
            gcfg, placements, rep, extra_note = self._collect_layout_preview(csv_path)
            self._draw_layout_preview(gcfg.base_plate_x_mm, gcfg.base_plate_y_mm, placements)
            self._append_log(f"[排布预览]\n{rep.format_summary()}{extra_note}")
        except Exception as exc:
            if self.root.winfo_viewable():
                messagebox.showerror("预览失败", str(exc))

    def _draw_layout_preview(self, bp_x: float, bp_y: float, placements: list) -> None:
        self.ax_layout.clear()
        self.ax_layout.set_facecolor("#ffffff")
        hx, hy = bp_x / 2.0, bp_y / 2.0
        self.ax_layout.plot([-hx, hx, hx, -hx, -hx], [-hy, -hy, hy, hy, -hy], "k-", linewidth=1.2)
        for pl in placements:
            for poly in pl.global_footprint.geoms:
                xs, ys = poly.exterior.xy
                self.ax_layout.fill(xs, ys, alpha=0.35, label=f"零件 {pl.part_id}")
                self.ax_layout.plot(xs, ys, linewidth=1.1)
            self.ax_layout.text(pl.global_cx_mm, pl.global_cy_mm, f"零件{pl.part_id}\n{pl.layer_start}-{pl.layer_end}层", ha="center", va="center", fontsize=8)
        self.ax_layout.set_xlim(-hx * 1.08, hx * 1.08); self.ax_layout.set_ylim(-hy * 1.08, hy * 1.08)
        self.ax_layout.set_aspect("equal", adjustable="box"); self.ax_layout.grid(True, linestyle=":", alpha=0.35)
        self.ax_layout.set_title(f"基板排布预览 ({bp_x:g}×{bp_y:g} mm)")
        safe_canvas_draw(self.canvas_layout)

    def _start_build_async(self) -> None:
        csv_path = self.var_csv_path.get().strip()
        if not csv_path or not os.path.exists(csv_path):
            if self.root.winfo_viewable():
                messagebox.showwarning("提示", "请先选择有效的配置 CSV 文件。")
            return
        try:
            gcfg, placements, rep, extra_note = self._collect_layout_preview(csv_path)
            self._draw_layout_preview(gcfg.base_plate_x_mm, gcfg.base_plate_y_mm, placements)
            if extra_note:
                self._append_log(extra_note.strip())
            if rep.has_severe_collision:
                if self.var_strict_layout.get():
                    if self.root.winfo_viewable():
                        messagebox.showerror("严重碰撞已中止", rep.format_summary())
                    return
                if self.root.winfo_viewable() and not messagebox.askyesno("严重碰撞提醒", f"{rep.format_summary()}\n\n是否强制继续编译？"):
                    return
        except Exception as exc:
            if self.root.winfo_viewable():
                messagebox.showerror("配置预检失败", str(exc))
            return

        self.btn_build.configure(state=tk.DISABLED); self.progress.start(12)
        self._append_log(f"[后台编译] 已启动编译任务: {csv_path}")
        threading.Thread(
            target=lambda: self._run_bg("build_ok", lambda: build_project_from_csv(
                csv_path=csv_path, output_root=self.var_out_root.get().strip() or "output",
                project_name=self.var_proj_name.get().strip() or None, allow_collision=not self.var_strict_layout.get(),
            )),
            daemon=True,
        ).start()

    def _jump_to_editor(self) -> None:
        if self.current_project_dir and os.path.isdir(self.current_project_dir):
            if self.tab_editor.project_dir != os.path.abspath(self.current_project_dir):
                self.tab_editor.load_project(self.current_project_dir)
            self.notebook.select(1)
        elif self.root.winfo_viewable():
            messagebox.showinfo("尚未编译工程", "当前待编译配置尚未生成轨迹文件，请先点击【开始编译与审计】。")

    # ------------------------------------------------------------------
    # Tab 3: 可视化与五维评估
    # ------------------------------------------------------------------
    def _clear_tab3_view(self, reason: str) -> None:
        self.last_html3d_path = ""; self.var_vis_proj.set(""); self.cmb_images["values"] = []; self.var_img_choice.set("")
        self._vis_part_layers = {}; self.cmb_vis_part["values"] = []; self.var_vis_part.set(""); self.var_vis_layer.set(1)
        self.txt_metrics.delete("1.0", tk.END); self.txt_metrics.insert(tk.END, reason + "\n")
        draw_canvas_placeholder(self.ax_vis, self.canvas_vis, "暂无已编译工程视图", reason)

    def _browse_vis_project(self) -> None:
        d = filedialog.askdirectory(title="选择已编译工程根目录")
        if d:
            self.load_project_into_workbench(d)

    def _on_vis_part_changed(self) -> None:
        if self.var_vis_part.get():
            lyrs = self._vis_part_layers.get(int(self.var_vis_part.get()), [1])
            self.spn_vis_layer.configure(from_=lyrs[0], to=lyrs[-1])
            self.var_vis_layer.set(lyrs[0])

    def _display_metrics_report(self, m: Any, label: str) -> None:
        self.txt_metrics.delete("1.0", tk.END)
        self.txt_metrics.insert(
            tk.END,
            f"=== 五维定量评估报告（{label}）===\n"
            f"1. 成形效率：总轨迹 {m.total_vectors} 条（线扫 {m.line_vectors}，点熔 {m.spot_vectors}），"
            f"空跳 {m.total_jump_mm:.2f} mm（占比 {m.jump_ratio_pct:.2f}%），预估耗时 {m.estimated_process_time_s:.2f} s\n"
            f"2. 分区与保真：轮廓 {m.contour_vectors}，下表面 {m.downskin_vectors}，薄壁 {m.thinwall_vectors}，"
            f"核心合并压缩 {m.core_layer_compression_ratio:.2f}x，超短线占比 {m.sub_threshold_short_ratio_pct:.2f}%\n"
            f"3. 热安全性：能量均一性变异 {m.energy_cv_pct:.2f}%，热弛豫补偿 {m.thermal_wait_comp_count} 处，"
            f"急转过热风险点 {m.short_turn_risk_count} 处\n"
            f"4. 协议审计：{'通过' if m.audit_passed else '未通过'}（错误数 {m.audit_error_count}）\n",
        )

    def load_project_into_workbench(self, project_dir: str) -> None:
        abs_proj = os.path.abspath(project_dir)
        self.current_project_dir = abs_proj
        self.var_vis_proj.set(abs_proj)
        html_cand = os.path.join(abs_proj, "laser1", "VisualOutput", "Interactive_3D_Preview.html")
        self.last_html3d_path = html_cand if os.path.isfile(html_cand) else ""

        self._vis_part_layers = discover_project_parts_and_layers(abs_proj)
        self.cmb_vis_part["values"] = [str(p) for p in sorted(self._vis_part_layers)]
        if self._vis_part_layers:
            self.var_vis_part.set(str(sorted(self._vis_part_layers)[0])); self._on_vis_part_changed()
        else:
            self.var_vis_part.set("")

        self.txt_metrics.delete("1.0", tk.END)
        met_json = os.path.join(abs_proj, "laser1", "VisualOutput", "metrics_report.json")
        if os.path.isfile(met_json):
            try:
                with open(met_json, "r", encoding="utf-8") as mf:
                    self.txt_metrics.insert(tk.END, json.dumps(json.loads(mf.read()), ensure_ascii=False, indent=2) + "\n")
            except Exception:
                self.txt_metrics.insert(tk.END, f"已加载工程 [{os.path.basename(abs_proj)}]，点击【评估五维指标】查看报告。\n")
        else:
            self.txt_metrics.insert(tk.END, f"已加载工程 [{os.path.basename(abs_proj)}]，点击【评估五维指标】计算并保存报告。\n")

        self.tab_editor.load_project(abs_proj)
        self._refresh_visual_list()

    def _refresh_visual_list(self) -> None:
        if not self.current_project_dir:
            return
        vis_dir = os.path.join(self.current_project_dir, "laser1", "VisualOutput")
        names = [os.path.basename(p) for p in sorted(glob.glob(os.path.join(vis_dir, "*.png")))]
        self.cmb_images["values"] = names
        if names:
            self.var_img_choice.set(names[0])
            self._show_selected_image()
        else:
            self.var_img_choice.set("")
            draw_canvas_placeholder(self.ax_vis, self.canvas_vis, "该工程尚无 PNG 图像", "可在配置开启分区/编号图，或直接运行评估/GIF/3D")

    def _show_selected_image(self, direct_path: Optional[str] = None) -> None:
        path = direct_path or os.path.join(self.current_project_dir, "laser1", "VisualOutput", self.var_img_choice.get())
        if not path or not os.path.exists(path):
            return
        self.ax_vis.clear()
        with Image.open(path) as img:
            self.ax_vis.imshow(img.copy())
        self.ax_vis.set_axis_off(); self.ax_vis.set_title(os.path.basename(path), fontsize=9)
        safe_canvas_draw(self.canvas_vis)

    def _eval_current_project_ui(self) -> None:
        p = self.var_vis_proj.get().strip() or self.current_project_dir
        if not p or not os.path.isdir(p):
            if self.root.winfo_viewable():
                messagebox.showinfo("提示", "请先编译或打开一个已编译工程目录。")
            return
        self.progress.start(12)
        threading.Thread(target=lambda: self._run_bg("eval_ok", lambda: (p, evaluate_compiled_project(p, save_outputs=True))), daemon=True).start()

    def _render_gif_ui(self) -> None:
        p = self.var_vis_proj.get().strip() or self.current_project_dir
        if not p or not os.path.isdir(p):
            return
        pid, lyr = int(self.var_vis_part.get() or 1), int(self.var_vis_layer.get() or 1)
        txt_path = os.path.join(p, "laser1", f"laser_1_part_{pid}_layer_{lyr}.txt")
        if not os.path.exists(txt_path):
            if self.root.winfo_viewable():
                messagebox.showwarning("未找到层文件", f"不存在目标层机器文件:\n{txt_path}")
            return
        out_gif = os.path.join(p, "laser1", "VisualOutput", f"Scan_Animation_Part_{pid}_Layer_{lyr}.gif")
        self.progress.start(12)
        threading.Thread(target=lambda: self._run_bg("gif_ok", lambda: render_scan_animation(import_machine_txt_to_vectors(txt_path), pid, lyr, out_gif)), daemon=True).start()

    def _render_html3d_ui(self) -> None:
        p = self.var_vis_proj.get().strip() or self.current_project_dir
        if p and os.path.isdir(p):
            self.progress.start(12)
            threading.Thread(target=lambda: self._run_bg("html3d_ok", lambda: render_3d_interactive_html(p)), daemon=True).start()

    def _open_html3d(self) -> None:
        if not self.last_html3d_path or not os.path.exists(self.last_html3d_path):
            p = self.var_vis_proj.get().strip() or self.current_project_dir
            if p and os.path.isdir(p):
                self.last_html3d_path = render_3d_interactive_html(p)
        if self.last_html3d_path and os.path.exists(self.last_html3d_path):
            webbrowser.open(Path(self.last_html3d_path).resolve().as_uri())

    def _start_benchmark_async(self) -> None:
        out_dir = filedialog.askdirectory(title="选择消融 Benchmark 输出目录")
        if not out_dir:
            return
        self.btn_bench.configure(state=tk.DISABLED); self.progress.start(12)
        csv_opt = (self.var_csv_path.get().strip() or None) if self.var_bench_use_current.get() else None
        threading.Thread(target=lambda: self._run_bg("bench_ok", lambda: run_ablation_benchmark(output_dir=out_dir, csv_path=csv_opt)), daemon=True).start()

    def _run_bg(self, kind: str, fn: Any) -> None:
        try:
            self._msg_queue.put((kind, fn()))
        except Exception as exc:
            self._msg_queue.put(("error", f"执行异常: {exc}"))

    def _poll_worker_queue(self) -> None:
        try:
            while True:
                kind, payload = self._msg_queue.get_nowait()
                self.progress.stop()
                if kind == "build_ok":
                    self.btn_build.configure(state=tk.NORMAL)
                    gcfg = payload["global_cfg"]
                    if payload.get("aborted"):
                        self._draw_layout_preview(gcfg.base_plate_x_mm, gcfg.base_plate_y_mm, payload["placements"])
                        summary = payload["conflict_report"].format_summary()
                        self._append_log(f"[编译中止 - 严重碰撞]\n{summary}")
                        self._update_global_status("检测到严重碰撞，严格模式已中止编译")
                        if self.root.winfo_viewable():
                            messagebox.showwarning("严重碰撞已中止编译", summary)
                        continue
                    self.load_project_into_workbench(payload["project_dir"])
                    self._draw_layout_preview(gcfg.base_plate_x_mm, gcfg.base_plate_y_mm, payload["placements"])
                    rep = payload["audit_report"]
                    self._append_log(f"[编译完成] {payload['project_dir']}\n{payload['conflict_report'].format_summary()}\n[协议审计] {'通过' if rep.passed else '未通过'} | 文件数={rep.checked_files} | 总轨迹数={rep.total_vectors}")
                    self._update_global_status(f"编译完成: {payload['project_dir']}")
                elif kind == "eval_ok":
                    self._display_metrics_report(payload[1], os.path.basename(payload[0]))
                    self._update_global_status("五维指标已写入 laser1/VisualOutput/metrics_report.json")
                elif kind == "gif_ok":
                    self._update_global_status(f"扫描动画已生成: {os.path.basename(payload)}")
                    if self.root.winfo_viewable():
                        messagebox.showinfo("动画生成完成", f"已生成:\n{payload}")
                elif kind == "html3d_ok":
                    self.last_html3d_path = payload
                    self._update_global_status(f"离线三维视图已生成: {os.path.basename(payload)}")
                    if self.root.winfo_viewable():
                        messagebox.showinfo("三维视图完成", f"离线三维交互预览已生成:\n{payload}")
                elif kind == "bench_ok":
                    self.btn_bench.configure(state=tk.NORMAL)
                    self._show_selected_image(direct_path=payload["chart_path"])
                    self.txt_metrics.delete("1.0", tk.END)
                    self.txt_metrics.insert(tk.END, f"消融对比完成！汇总表: {payload['summary_csv']}\n\n")
                    for rec in payload["records"]:
                        self.txt_metrics.insert(tk.END, f"[{rec['archetype']} | {rec['scheme']}] 空跳={rec['total_jump_mm']:.1f}mm ({rec['jump_ratio_pct']:.1f}%), 薄壁={rec['thinwall_vectors']}, 审计={'通过' if rec['audit_passed'] else '未通过'}, 耗时={rec['wall_time_s']:.2f}s\n")
                    self._update_global_status("四方案消融对比已完成")
                elif kind == "error":
                    self.btn_build.configure(state=tk.NORMAL); self.btn_bench.configure(state=tk.NORMAL)
                    self._append_log(f"[错误] {payload}")
                    if self.root.winfo_viewable():
                        messagebox.showerror("执行异常", str(payload))
        except queue.Empty:
            pass
        if self.root.winfo_exists():
            self._poll_after_id = self.root.after(120, self._poll_worker_queue)


def run_gui(initial_project_dir: Optional[str] = None, initial_tab: int = 0) -> None:
    """启动 SolidifyX v2.0 桌面工作台主事件循环。"""
    _enable_windows_dpi_awareness()
    root = tk.Tk()
    SolidifyXWorkbenchApp(root, initial_project_dir=initial_project_dir, initial_tab=initial_tab)
    root.mainloop()
