"""逐轨迹交互编辑器面板（Tab 2：`VectorEditorPanel`），支持工程目录与免工程单文件双模式。

功能职责：
    1. 支持加载编译后工程目录，或打开任意独立 `.txt` / `_vectors.csv`（位于工程目录内时自动切入全工程视图）；
    2. 交互画布在局部改参/拾取后严格保留当前缩放视野 (`reset_view=False`)，尊重工具栏 Zoom/Pan 状态；
    3. 维护未保存修改标志 (`dirty`) 防误切层丢失改参；支持批量 `set/scale/ramp` 联动、
       双击单条改参自动按 `exec_order` 重排、跨层/ROI 规则广播与协议审计回写。
"""

from __future__ import annotations

import os
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .editor_dialogs import InlineVectorEditDialog, RuleManagerDialog, build_batch_controls_box, build_filter_and_tree
from .gui_widgets import (
    BATCH_CN_TO_KEY, COLOR_CN_TO_KEY, TYPE_CN_TO_KEY, ZONE_CN_TO_KEY, ZONE_KEY_TO_CN,
    build_editor_shell_layout, draw_canvas_placeholder, find_nearest_vector_index, render_editor_canvas,
)
from .models import AuditReport, GlobalConfig, ScanVector
from .override_rules import apply_batch_edit_to_vectors, vector_matches_roi
from .vector_io import (
    detect_project_context_from_file, export_layer_vectors_csv, import_machine_txt_to_vectors,
    load_edited_vectors_csv, save_and_audit_editor_layer, scan_project_metadata,
)


class VectorEditorPanel(ttk.Frame):
    """Tab 2 嵌入式逐轨迹交互精调面板（支持工程加载与独立单层文件双模式）。"""

    def __init__(self, parent: tk.Misc, on_status: Optional[Callable[[str], None]] = None) -> None:
        super().__init__(parent)
        self._on_status = on_status
        self.project_dir = self.standalone_txt_path = self.standalone_csv_path = ""
        self.standalone_mode = self.dirty = self._syncing_tree = False
        self.layer_index: Dict[int, List[int]] = {}
        self.vectors: List[ScanVector] = []
        self.visible_indices: List[int] = []
        self.selected_indices: List[int] = []
        self.last_roi_mm: Optional[Tuple[float, float, float, float]] = None
        self.global_cfg, self.min_dwell_by_part = GlobalConfig(), {}
        self._active_part_id, self._active_layer_num, self._rect_selector = None, 1, None

        self._init_tk_vars()
        self._build_layout()
        self._wire_batch_ux()

    def _init_tk_vars(self) -> None:
        self.var_proj, self.var_part = tk.StringVar(), tk.StringVar()
        self.var_layer = tk.IntVar(value=1)
        self.var_color_mode = tk.StringVar(value="功率")
        self.var_show_jumps = tk.BooleanVar(value=False)
        self.var_show_arrows = tk.BooleanVar(value=True)
        self.var_show_ids = tk.BooleanVar(value=False)
        self.var_roi_drag = tk.BooleanVar(value=True)
        self.var_zone_filter, self.var_type_filter = tk.StringVar(value="全部"), tk.StringVar(value="全部")
        self.var_max_len, self.var_search = tk.StringVar(), tk.StringVar()
        self.var_power_mode = tk.StringVar(value="保持不变")
        self.var_power_v1, self.var_power_v2 = tk.StringVar(value="120"), tk.StringVar(value="140")
        self.var_speed_mode = tk.StringVar(value="保持不变")
        self.var_speed_v1, self.var_speed_v2 = tk.StringVar(value="600"), tk.StringVar(value="800")
        self.var_wait_before, self.var_wait_after = tk.StringVar(), tk.StringVar()
        self.var_status = tk.StringVar(value="就绪：请打开已编译工程或单层 .txt / _vectors.csv 文件")

    def _build_layout(self) -> None: build_editor_shell_layout(self)
    def _build_filter_and_tree(self, right: ttk.Frame) -> None: self.tree = build_filter_and_tree(self, right)
    def _build_param_controls(self, parent: ttk.Frame) -> None: build_batch_controls_box(self, parent)

    def _wire_batch_ux(self) -> None:
        def _sync_ramp(*_args: Any) -> None:
            for mvar, e2_name in ((self.var_power_mode, "_ent_power_v2"), (self.var_speed_mode, "_ent_speed_v2")):
                ent = getattr(self, e2_name, None)
                if ent is not None:
                    ent.configure(state=tk.NORMAL if BATCH_CN_TO_KEY.get(mvar.get(), mvar.get()) == "ramp" else tk.DISABLED)

        self.var_power_mode.trace_add("write", _sync_ramp); self.var_speed_mode.trace_add("write", _sync_ramp)
        _sync_ramp()
        for ent_name, mvar in (("_ent_power_v1", self.var_power_mode), ("_ent_speed_v1", self.var_speed_mode)):
            ent = getattr(self, ent_name, None)
            if ent is not None:
                ent.bind("<FocusIn>", lambda _e, w=ent: setattr(w, "_val_on_focus", w.get()))
                ent.bind("<KeyRelease>", lambda _e, w=ent, mv=mvar: mv.set("直接设定") if BATCH_CN_TO_KEY.get(mv.get(), mv.get()) == "keep" and w.get() != getattr(w, "_val_on_focus", w.get()) else None)

    def _set_status(self, text: str) -> None:
        self.var_status.set(text)
        if self._on_status is not None:
            self._on_status(text)

    def clear_workspace(self, message: str = "当前新配置尚未编译，请先在 Tab 1 点击【开始编译与审计】") -> None:
        """切换新配置时彻底清空 Tab 2 的旧工程路径、向量列表、表格与画布图像。"""
        self.project_dir = self.standalone_txt_path = self.standalone_csv_path = ""
        self.standalone_mode = self.dirty = False
        self.layer_index, self.vectors, self.visible_indices, self.selected_indices = {}, [], [], []
        self.last_roi_mm, self._active_part_id, self._active_layer_num = None, None, 1
        self.var_proj.set(""); self.cmb_part["values"] = []; self.var_part.set("")
        self.var_layer.set(1); self.lbl_layer_total.configure(text="/ 0")
        self.tree.delete(*self.tree.get_children())
        draw_canvas_placeholder(self.ax, self.canvas, "当前未加载轨迹", message)
        self._set_status(message)

    def _confirm_unsaved_before_switch(self) -> bool:
        if not (self.dirty and self.winfo_viewable()):
            return True
        ans = messagebox.askyesnocancel("未保存的修改", "当前层存在未保存修改，切换前是否先保存并审计？\n(是=保存并切换，否=放弃修改，取消=留在此层)", parent=self)
        if ans is None:
            return False
        if ans:
            try:
                self.save_and_audit_current_layer()
            except Exception as exc:
                messagebox.showerror("保存失败", str(exc), parent=self)
                return False
        return True

    def _warn_empty_selection(self, action_name: str) -> None:
        msg = f"请先选中至少一条轨迹后再执行【{action_name}】。"
        self._set_status(f"提示: {msg}")
        if self.winfo_viewable():
            messagebox.showinfo("未选中轨迹", msg, parent=self)

    def _browse_project(self) -> None:
        if self._confirm_unsaved_before_switch():
            d = filedialog.askdirectory(title="选择 SolidifyX 输出工程根目录")
            if d:
                self.load_project(d)

    def _browse_standalone_file(self) -> None:
        if self._confirm_unsaved_before_switch():
            p = filedialog.askopenfilename(title="打开单层 .txt 或 _vectors.csv", filetypes=[("Vector Files", "*.txt *.csv")])
            if p:
                self.load_standalone_file(p)

    def load_standalone_file(self, file_path: str) -> None:
        """打开任意独立 `.txt` 或 `_vectors.csv`；若处于工程内部则自动切入全工程视图。"""
        abs_p = os.path.abspath(file_path)
        ctx = detect_project_context_from_file(abs_p)
        if ctx is not None:
            proj_root, pid, lyr = ctx
            self.load_project(proj_root)
            if pid is not None and lyr is not None:
                self.select_part_layer(pid, lyr)
            return

        self.standalone_mode, self.project_dir, self.layer_index = True, "", {}
        self.var_proj.set(abs_p)
        stem = os.path.splitext(abs_p)[0]
        if abs_p.lower().endswith(".csv"):
            self.standalone_csv_path = abs_p
            self.standalone_txt_path = (stem[:-8] if stem.endswith("_vectors") else stem) + ".txt"
            self.vectors = load_edited_vectors_csv(abs_p, keep_disabled=True)
        else:
            self.standalone_txt_path, self.standalone_csv_path = abs_p, stem + "_vectors.csv"
            self.vectors = import_machine_txt_to_vectors(abs_p)

        self.dirty, self._active_part_id, self.selected_indices = False, None, []
        self.cmb_part["values"] = []; self.var_part.set(""); self.lbl_layer_total.configure(text="/ 1")
        self._refresh_tree()
        self._redraw_canvas(reset_view=True)
        self._set_status(f"[独立单文件模式] {os.path.basename(abs_p)} ({len(self.vectors)} 条轨迹)")

    def load_project(self, project_dir: str) -> None:
        abs_proj = os.path.abspath(project_dir)
        self.global_cfg, self.min_dwell_by_part, self.layer_index = scan_project_metadata(abs_proj)
        self.standalone_mode, self.project_dir, self.dirty = False, abs_proj, False
        self.var_proj.set(abs_proj)
        self.cmb_part["values"] = [str(p) for p in sorted(self.layer_index)]
        if self.layer_index:
            p0 = sorted(self.layer_index)[0]
            self.select_part_layer(p0, self.layer_index[p0][0])
        else:
            self.vectors = []
            self._refresh_tree()
            draw_canvas_placeholder(self.ax, self.canvas, "未发现轨迹 TXT 文件", abs_proj)

    def select_part_layer(self, part_id: int, layer_num: int) -> None:
        if part_id not in self.layer_index:
            return
        self.var_part.set(str(part_id))
        layers = self.layer_index[part_id]
        self.spn_layer.configure(from_=layers[0], to=layers[-1])
        self.lbl_layer_total.configure(text=f"/ {layers[-1]}")
        self.var_layer.set(layer_num if layer_num in layers else layers[0])
        self._load_current_layer()

    def _on_part_changed(self) -> None:
        if not self.var_part.get():
            return
        pid = int(self.var_part.get())
        if pid == self._active_part_id: return
        if not self._confirm_unsaved_before_switch():
            if self._active_part_id is not None: self.var_part.set(str(self._active_part_id))
            return
        self.select_part_layer(pid, self.layer_index.get(pid, [1])[0])

    def _on_layer_commit(self) -> None:
        if self.standalone_mode or not self.var_part.get(): return
        try: target = int(self.var_layer.get())
        except Exception: self.var_layer.set(self._active_layer_num); return
        layers = self.layer_index.get(int(self.var_part.get()), [1])
        target = min(max(target, layers[0]), layers[-1]); self.var_layer.set(target)
        if target == self._active_layer_num: return
        if not self._confirm_unsaved_before_switch():
            self.var_layer.set(self._active_layer_num); return
        self._load_current_layer()

    def _step_layer(self, delta: int) -> None:
        if self.standalone_mode or not self.var_part.get(): return
        layers = self.layer_index.get(int(self.var_part.get()), [])
        if not layers: return
        target = min(max(self._active_layer_num + delta, layers[0]), layers[-1])
        if target != self._active_layer_num and self._confirm_unsaved_before_switch():
            self.var_layer.set(target); self._load_current_layer()

    def _current_part_and_layer(self) -> Tuple[int, int]:
        try:
            return int(self.var_part.get() or 1), int(self.var_layer.get())
        except Exception:
            return (self._active_part_id or 1), self._active_layer_num

    def _load_current_layer(self) -> None:
        if self.standalone_mode or not self.project_dir or not self.var_part.get():
            return
        pid, lyr = self._current_part_and_layer()
        self._active_part_id, self._active_layer_num = pid, lyr
        csv_p = os.path.join(self.project_dir, "laser1", "EditableVectors", f"part_{pid}_layer_{lyr}_vectors.csv")
        txt_p = os.path.join(self.project_dir, "laser1", f"laser_1_part_{pid}_layer_{lyr}.txt")
        if os.path.exists(csv_p):
            self.vectors, src = load_edited_vectors_csv(csv_p, keep_disabled=True), "CSV"
        elif os.path.exists(txt_p):
            self.vectors, src = import_machine_txt_to_vectors(txt_p), "TXT"
        else:
            self.vectors, src = [], "Empty"
        self.dirty, self.selected_indices = False, []
        self._refresh_tree()
        self._redraw_canvas(reset_view=True)
        self._set_status(f"零件 {pid} 第 {lyr} 层 ({src})：共 {len(self.vectors)} 条轨迹")

    def _refresh_tree(self) -> None:
        z_f = ZONE_CN_TO_KEY.get(self.var_zone_filter.get(), self.var_zone_filter.get())
        t_f = TYPE_CN_TO_KEY.get(self.var_type_filter.get(), self.var_type_filter.get())
        kw = self.var_search.get().strip().lower()
        try: max_len = float(self.var_max_len.get().strip()) if self.var_max_len.get().strip() else None
        except ValueError: max_len = None
        self.tree.delete(*self.tree.get_children()); self.visible_indices = []
        for idx, v in enumerate(self.vectors):
            if (z_f != "all" and v.zone != z_f) or (t_f == "line" and v.is_spot) or (t_f == "spot" and not v.is_spot): continue
            if (max_len is not None and v.length_mm > max_len + 1e-6) or (kw and kw not in f"{v.vec_id} {v.zone} {v.exec_order}".lower()): continue
            self.visible_indices.append(idx)
            spd_fmt = f"{v.speed_or_dwell:.6f}" if v.is_spot else f"{v.speed_or_dwell:.2f}"
            self.tree.insert("", tk.END, iid=str(idx), values=(
                v.vec_id, v.exec_order, "1" if v.enabled else "0", ZONE_KEY_TO_CN.get(v.zone, v.zone),
                "点熔" if v.is_spot else ("反向" if v.reverse_dir else "线扫"),
                f"{v.power_w:.2f}", spd_fmt, f"{v.before_wait_s:.6f}", f"{v.after_wait_s:.6f}", f"{v.length_mm:.3f}",
            ))
        self.select_indices([i for i in self.selected_indices if i in self.visible_indices], redraw=False)

    def select_indices(self, indices: Sequence[int], redraw: bool = True) -> None:
        seen, cleaned = set(), []
        for idx in indices:
            if 0 <= idx < len(self.vectors) and idx not in seen:
                seen.add(idx); cleaned.append(idx)
        self.selected_indices = cleaned
        self._syncing_tree = True
        try:
            vis_set = set(self.visible_indices)
            ids = [str(i) for i in cleaned if i in vis_set]
            self.tree.selection_set(ids)
            if ids:
                self.tree.see(ids[0])
        finally:
            self._syncing_tree = False
        if redraw:
            self._redraw_canvas(reset_view=False)

    def _on_tree_select(self, _evt: tk.Event) -> None:
        if not self._syncing_tree:
            self.selected_indices = [int(iid) for iid in self.tree.selection()]
            self._redraw_canvas(reset_view=False)

    def _on_tree_double_click(self, _evt: tk.Event) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        idx = int(sel[0])
        if 0 <= idx < len(self.vectors):
            min_dwell = self.min_dwell_by_part.get(self._current_part_and_layer()[0] if not self.standalone_mode else 1, 0.000050)

            def _after(_v: ScanVector) -> None:
                self.vectors.sort(key=lambda item: (item.exec_order, item.vec_id))
                for seq_idx, item in enumerate(self.vectors, start=1):
                    item.exec_order = seq_idx
                self.dirty = True
                self._refresh_tree()
                self._redraw_canvas(reset_view=False)

            InlineVectorEditDialog(self, self.vectors[idx], on_commit=_after, min_spot_dwell_s=min_dwell)

    def _toggle_selector(self) -> None:
        if self._rect_selector is not None:
            self._rect_selector.set_active(bool(self.var_roi_drag.get()))

    def _on_roi_box(self, eclick: Any, erelease: Any) -> None:
        if getattr(self.toolbar, "mode", "") or eclick.xdata is None or erelease.xdata is None:
            return
        bounds = (min(eclick.xdata, erelease.xdata), max(eclick.xdata, erelease.xdata), min(eclick.ydata, erelease.ydata), max(eclick.ydata, erelease.ydata))
        self.last_roi_mm = bounds
        hits = [i for i, v in enumerate(self.vectors) if vector_matches_roi(v, *bounds, match_mode="intersects_box")]
        self.select_indices(hits)
        self._set_status(f"ROI 框选命中 {len(hits)} 条轨迹")

    def _on_canvas_click(self, event: Any) -> None:
        if getattr(self.toolbar, "mode", "") or self.var_roi_drag.get() or event.inaxes != self.ax or event.xdata is None or event.ydata is None:
            return
        tol = max(0.25, 0.03 * abs(self.ax.get_xlim()[1] - self.ax.get_xlim()[0]))
        best_idx = find_nearest_vector_index(self.vectors, float(event.xdata), float(event.ydata), tol=tol)
        if best_idx >= 0:
            self.select_indices([best_idx])

    def _redraw_canvas(self, reset_view: bool = False) -> None:
        if not self.vectors and not self.project_dir and not self.standalone_mode:
            draw_canvas_placeholder(self.ax, self.canvas, "当前未加载轨迹", self.var_status.get())
            return
        title = os.path.basename(self.standalone_txt_path) if self.standalone_mode else f"零件 {self._current_part_and_layer()[0]} 第 {self._current_part_and_layer()[1]} 层"
        render_editor_canvas(
            ax=self.ax, canvas=self.canvas, vectors=self.vectors, selected_indices=self.selected_indices,
            color_mode=COLOR_CN_TO_KEY.get(self.var_color_mode.get(), self.var_color_mode.get()), show_jumps=bool(self.var_show_jumps.get()),
            show_arrows=bool(self.var_show_arrows.get()), show_ids=bool(self.var_show_ids.get()),
            title=title, reset_view=reset_view,
        )

    def _current_min_dwell(self) -> float:
        pid = self._current_part_and_layer()[0] if not self.standalone_mode else 1
        return self.min_dwell_by_part.get(pid, 0.000050)

    def apply_current_batch_params(self) -> int:
        if not self.selected_indices:
            self._warn_empty_selection("应用修改")
            return 0
        p_mode = BATCH_CN_TO_KEY.get(self.var_power_mode.get(), self.var_power_mode.get())
        s_mode = BATCH_CN_TO_KEY.get(self.var_speed_mode.get(), self.var_speed_mode.get())
        bw_str, aw_str = self.var_wait_before.get().strip(), self.var_wait_after.get().strip()
        if p_mode == "keep" and s_mode == "keep" and not bw_str and not aw_str:
            msg = "当前功率、速度模式均为保持不变且延时留空，未修改任何参数。"
            self._set_status(msg)
            if self.winfo_viewable():
                messagebox.showinfo("提示", msg, parent=self)
            return 0
        try:
            cnt = apply_batch_edit_to_vectors(
                self.vectors, self.selected_indices,
                power_mode=p_mode, power_val=float(self.var_power_v1.get() or 0.0), power_end_val=float(self.var_power_v2.get() or 0.0),  # type: ignore[arg-type]
                speed_mode=s_mode, speed_val=float(self.var_speed_v1.get() or 0.0), speed_end_val=float(self.var_speed_v2.get() or 0.0),  # type: ignore[arg-type]
                before_wait_s=float(bw_str) if bw_str else None, after_wait_s=float(aw_str) if aw_str else None,
                min_spot_dwell_s=self._current_min_dwell(),
            )
        except ValueError as exc:
            if self.winfo_viewable():
                messagebox.showerror("批量参数格式无效", str(exc), parent=self)
            return 0
        self.dirty = True
        self._refresh_tree()
        self._redraw_canvas(reset_view=False)
        self._set_status(f"已批量更新 {cnt} 条向量 *未保存")
        return cnt

    def reverse_selected(self) -> int:
        if not self.selected_indices:
            self._warn_empty_selection("反向"); return 0
        cnt = apply_batch_edit_to_vectors(
            self.vectors, self.selected_indices, reverse_dir=True, min_spot_dwell_s=self._current_min_dwell()
        )
        self.dirty = True; self._refresh_tree(); self._redraw_canvas(reset_view=False)
        return cnt

    def toggle_selected_enabled(self) -> int:
        if not self.selected_indices:
            self._warn_empty_selection("启/禁"); return 0
        cnt = apply_batch_edit_to_vectors(
            self.vectors,
            self.selected_indices,
            enabled=not all(self.vectors[i].enabled for i in self.selected_indices),
            min_spot_dwell_s=self._current_min_dwell(),
        )
        self.dirty = True; self._refresh_tree(); self._redraw_canvas(reset_view=False)
        return cnt

    def move_selected_order(self, direction: int) -> None:
        sel = sorted(set(self.selected_indices))
        if not sel:
            self._warn_empty_selection("移动顺序"); return
        if (direction < 0 and sel[0] == 0) or (direction > 0 and sel[-1] >= len(self.vectors) - 1):
            return
        new_sel: List[int] = []
        for idx in (sel if direction < 0 else reversed(sel)):
            self.vectors[idx], self.vectors[idx + direction] = self.vectors[idx + direction], self.vectors[idx]
            new_sel.append(idx + direction)
        for seq_idx, v in enumerate(self.vectors, start=1):
            v.exec_order = seq_idx
        self.dirty, self.selected_indices = True, sorted(new_sel)
        self._refresh_tree(); self._redraw_canvas(reset_view=False)

    def flip_selected_sequence(self) -> None:
        sel = sorted(set(self.selected_indices))
        if len(sel) < 2:
            self._warn_empty_selection("倒序（至少选中 2 条）"); return
        for pos, vec in zip(sel, [self.vectors[i] for i in reversed(sel)]):
            self.vectors[pos] = vec
        for seq_idx, v in enumerate(self.vectors, start=1):
            v.exec_order = seq_idx
        self.dirty = True; self._refresh_tree(); self._redraw_canvas(reset_view=False)

    def export_current_csv(self) -> Optional[str]:
        if not self.vectors:
            return None
        if self.standalone_mode:
            out = export_layer_vectors_csv(self.standalone_csv_path, self.vectors, time_decimals=self.global_cfg.time_decimal_places)
        elif self.project_dir:
            pid, lyr = self._current_part_and_layer()
            out = export_layer_vectors_csv(os.path.join(self.project_dir, "laser1", "EditableVectors", f"part_{pid}_layer_{lyr}_vectors.csv"), self.vectors, time_decimals=self.global_cfg.time_decimal_places)
        else:
            return None
        self._set_status(f"已导出 CSV: {os.path.basename(out)}")
        return out

    def import_csv_into_current_layer(self, csv_path: str) -> None:
        self.vectors = load_edited_vectors_csv(csv_path, keep_disabled=True)
        self.dirty, self.selected_indices = True, []
        self._refresh_tree(); self._redraw_canvas(reset_view=True)

    def _browse_import_csv(self) -> None:
        p = filedialog.askopenfilename(title="导入可编辑轨迹 CSV", filetypes=[("Vector CSV", "*.csv")])
        if p:
            self.import_csv_into_current_layer(p)

    def save_and_audit_current_layer(self) -> AuditReport:
        """智能双模式写盘与审计：独立单文件写配对 TXT+CSV 并跑单层审计；工程模式跑全目录审计。"""
        pid, lyr = self._current_part_and_layer() if not self.standalone_mode else (1, 1)
        rep = save_and_audit_editor_layer(
            project_dir=self.project_dir, standalone_mode=self.standalone_mode,
            standalone_txt_path=self.standalone_txt_path, standalone_csv_path=self.standalone_csv_path,
            vectors=self.vectors, global_cfg=self.global_cfg, min_dwell_by_part=self.min_dwell_by_part,
            part_id=pid, layer_num=lyr,
        )
        self.dirty = False
        self._set_status(f"{'单层审计' if self.standalone_mode else '工程审计'} {'通过' if rep.passed else '未通过'} | 文件数={rep.checked_files} | 轨迹数={rep.total_vectors}")
        return rep

    def _ui_save_and_audit(self) -> None:
        try:
            rep = self.save_and_audit_current_layer()
            if not rep.passed: messagebox.showerror("协议审计失败", "\n".join(rep.errors[:10]))
            else: messagebox.showinfo("保存并审计通过", f"已写出合规机器文件且审计通过（共 {rep.total_vectors} 条轨迹）。")
        except Exception as exc:
            messagebox.showerror("保存失败", str(exc))

    def _open_rule_manager(self) -> None:
        if not self.project_dir:
            messagebox.showinfo("提示", "跨层与区域规则广播需在完整工程模式下运行。"); return
        pid, cur_lyr = self._current_part_and_layer()
        layers = self.layer_index.get(pid, [cur_lyr])
        sel_ids = [self.vectors[i].vec_id for i in self.selected_indices if i < len(self.vectors)]
        RuleManagerDialog(self, self.project_dir, pid, cur_lyr, (layers[0], layers[-1]), sel_ids, self.last_roi_mm,
                          on_applied=lambda res: (self._load_current_layer(), self._set_status(f"规则广播完成：命中 {res['total_hits']} 条，审计={'通过' if res['audit_report'].passed else '未通过'}")))
