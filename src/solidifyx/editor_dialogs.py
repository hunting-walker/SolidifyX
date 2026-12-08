"""Tab 2 逐轨迹编辑弹窗组件：单行双击微调框 (`InlineVectorEditDialog`) 与跨层 ROI 规则管理框 (`RuleManagerDialog`)。"""

from __future__ import annotations

import os
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any, Callable, List, Optional, Tuple

from .gui_widgets import (
    BATCH_CN_TO_KEY,
    BATCH_MODES,
    TYPE_CN_TO_KEY,
    TYPE_FILTERS,
    ZONE_CN_TO_KEY,
    ZONE_COLORS,
    ZONE_FILTERS,
    ZONE_KEY_TO_CN,
    apply_dpi_window_fit,
    configure_hidpi_ttk_styles,
    find_nearest_vector_index,
    get_dpi_scale,
    make_modal_dialog,
    render_editor_canvas,
)
from .models import ScanVector
from .override_rules import (
    LayerTemplateRule,
    OverrideRuleSet,
    RoiOverrideRule,
    apply_ruleset_to_project,
    load_override_ruleset,
    save_override_ruleset,
)

__all__ = [
    "ZONE_COLORS",
    "apply_dpi_window_fit",
    "configure_hidpi_ttk_styles",
    "find_nearest_vector_index",
    "get_dpi_scale",
    "render_editor_canvas",
    "InlineVectorEditDialog",
    "RuleManagerDialog",
    "build_filter_and_tree",
    "build_batch_controls_box",
]


class InlineVectorEditDialog(tk.Toplevel):
    """双击 Tab 2 Treeview 任意轨迹行弹出的单条微调对话框（6 项可编辑参数 + 启用/反向）。"""

    def __init__(
        self,
        parent: tk.Misc,
        vec: ScanVector,
        on_commit: Callable[[ScanVector], None],
        min_spot_dwell_s: float = 0.000050,
    ) -> None:
        super().__init__(parent)
        self.title(f"单条轨迹精调 — #{vec.vec_id}（{ZONE_KEY_TO_CN.get(vec.zone, vec.zone)}）")
        self.vec = vec
        self._on_commit = on_commit
        self.min_spot_dwell_s = max(1e-6, float(min_spot_dwell_s))
        self.updated = False

        frm = ttk.Frame(self, padding=10)
        frm.pack(fill=tk.BOTH, expand=True)

        self.v_power = tk.StringVar(value=f"{vec.power_w:g}")
        self.v_speed = tk.StringVar(value=f"{vec.speed_or_dwell:.6f}" if vec.is_spot else f"{vec.speed_or_dwell:g}")
        self.v_bw = tk.StringVar(value=f"{vec.before_wait_s:.6f}")
        self.v_aw = tk.StringVar(value=f"{vec.after_wait_s:.6f}")
        self.v_order = tk.StringVar(value=str(vec.exec_order))
        self.v_on = tk.BooleanVar(value=vec.enabled)
        self.v_rev = tk.BooleanVar(value=vec.reverse_dir)

        rows = [
            ("激光功率 (W):", self.v_power),
            (f"点熔驻留 (≥{self.min_spot_dwell_s:g}s):" if vec.is_spot else "扫描速度 (mm/s):", self.v_speed),
            ("出光前延时 (s):", self.v_bw),
            ("出光后延时 (s):", self.v_aw),
            ("执行顺序:", self.v_order),
        ]
        for idx, (lbl, var) in enumerate(rows):
            ttk.Label(frm, text=lbl).grid(row=idx, column=0, sticky=tk.W, pady=4)
            ttk.Entry(frm, textvariable=var, width=16).grid(row=idx, column=1, sticky=tk.E, pady=4)

        chk = ttk.Frame(frm)
        chk.grid(row=5, column=0, columnspan=2, sticky=tk.W, pady=6)
        ttk.Checkbutton(chk, text="启用该轨迹", variable=self.v_on).pack(side=tk.LEFT, padx=(0, 14))
        if not vec.is_spot:
            ttk.Checkbutton(chk, text="反向扫描", variable=self.v_rev).pack(side=tk.LEFT)

        btns = ttk.Frame(frm)
        btns.grid(row=6, column=0, columnspan=2, sticky=tk.E, pady=8)
        ttk.Button(btns, text="取消", command=self.destroy).pack(side=tk.RIGHT, padx=4)
        ttk.Button(btns, text="确认修改", command=self._apply).pack(side=tk.RIGHT)
        apply_dpi_window_fit(self, 440, 350, max_ratio=0.75)
        make_modal_dialog(self, parent)

    def _apply(self) -> None:
        try:
            power_val = float(self.v_power.get())
            spd_val = float(self.v_speed.get())
            bw_val = float(self.v_bw.get())
            aw_val = float(self.v_aw.get())
            order_val = int(float(self.v_order.get()))
            if power_val < 0.0:
                raise ValueError("激光功率不能为负数。")
            if spd_val <= 0.0:
                raise ValueError("速度或驻留时间必须大于 0。")
            if bw_val < 0.0 or aw_val < 0.0:
                raise ValueError("等待延时不能为负数。")
            if order_val < 1:
                raise ValueError("执行顺序必须 >= 1。")
        except Exception as exc:
            if self.winfo_viewable():
                messagebox.showerror("输入无效", str(exc), parent=self)
            return

        self.vec.power_w = power_val
        self.vec.speed_or_dwell = max(self.min_spot_dwell_s, spd_val) if self.vec.is_spot else spd_val
        self.vec.before_wait_s = bw_val
        self.vec.after_wait_s = aw_val
        self.vec.exec_order = order_val
        self.vec.enabled = bool(self.v_on.get())
        if not self.vec.is_spot:
            self.vec.reverse_dir = bool(self.v_rev.get())
        self.updated = True
        self._on_commit(self.vec)
        self.destroy()


class RuleManagerDialog(tk.Toplevel):
    """完整跨层同构模板与空间 ROI 规则配置、持久化与全工程应用弹窗。"""

    def __init__(
        self,
        parent: tk.Misc,
        project_dir: str,
        part_id: int,
        cur_layer: int,
        layer_bounds: Tuple[int, int],
        selected_ids: List[int],
        roi_mm: Optional[Tuple[float, float, float, float]],
        on_applied: Callable[[dict], None],
    ) -> None:
        super().__init__(parent)
        self.title("跨层模板与空间区域规则管理器")
        self.project_dir = project_dir
        self.part_id = part_id
        self.cur_layer = cur_layer
        self.selected_ids = selected_ids
        self._on_applied = on_applied

        self.rules_path = os.path.join(project_dir, "laser1", "EditableVectors", "override_rules.json")
        self.ruleset = load_override_ruleset(self.rules_path) if os.path.exists(self.rules_path) else OverrideRuleSet()

        self._init_vars(layer_bounds, roi_mm)
        self._build_ui()
        self._refresh_list()
        apply_dpi_window_fit(self, 840, 580, max_ratio=0.82)
        make_modal_dialog(self, parent)

    def _init_vars(self, layer_bounds: Tuple[int, int], roi_mm: Optional[Tuple[float, float, float, float]]) -> None:
        r = roi_mm or (-5.0, 5.0, -5.0, 5.0)
        self.v_kind = tk.StringVar(value="区域框选" if roi_mm is not None else "跨层模板")
        self.v_lstart = tk.StringVar(value=str(layer_bounds[0]))
        self.v_lend = tk.StringVar(value=str(layer_bounds[1]))
        self.v_parity = tk.StringVar(value="全部层")
        self.v_zone = tk.StringVar(value="全部")
        self.v_vtype = tk.StringVar(value="全部")
        self.v_xmin = tk.StringVar(value=f"{r[0]:.3f}")
        self.v_xmax = tk.StringVar(value=f"{r[1]:.3f}")
        self.v_ymin = tk.StringVar(value=f"{r[2]:.3f}")
        self.v_ymax = tk.StringVar(value=f"{r[3]:.3f}")
        self.v_pmode = tk.StringVar(value="直接设定")
        self.v_pval = tk.StringVar(value="")
        self.v_smode = tk.StringVar(value="保持不变")
        self.v_sval = tk.StringVar(value="")
        self.v_bw = tk.StringVar(value="")
        self.v_aw = tk.StringVar(value="")
        self.v_rev = tk.BooleanVar(value=False)
        self.v_en = tk.StringVar(value="保持不变")

    def _build_ui(self) -> None:
        frm = ttk.LabelFrame(self, text=f"新增规则（零件 {self.part_id}，参考第 {self.cur_layer} 层）", padding=8)
        frm.pack(fill=tk.X, padx=8, pady=6)

        r1 = ttk.Frame(frm)
        r1.pack(fill=tk.X, pady=2)
        ttk.Label(r1, text="类型:").pack(side=tk.LEFT)
        ttk.Combobox(r1, textvariable=self.v_kind, width=9, state="readonly", values=("区域框选", "跨层模板")).pack(side=tk.LEFT, padx=3)
        ttk.Label(r1, text="层区间:").pack(side=tk.LEFT)
        ttk.Entry(r1, textvariable=self.v_lstart, width=5).pack(side=tk.LEFT)
        ttk.Label(r1, text="-").pack(side=tk.LEFT)
        ttk.Entry(r1, textvariable=self.v_lend, width=5).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Label(r1, text="奇偶:").pack(side=tk.LEFT)
        ttk.Combobox(r1, textvariable=self.v_parity, width=7, state="readonly", values=("全部层", "奇数层", "偶数层")).pack(side=tk.LEFT, padx=3)
        ttk.Label(r1, text="分区:").pack(side=tk.LEFT)
        ttk.Combobox(r1, textvariable=self.v_zone, width=8, state="readonly", values=ZONE_FILTERS).pack(side=tk.LEFT, padx=3)
        ttk.Label(r1, text="类型:").pack(side=tk.LEFT)
        ttk.Combobox(r1, textvariable=self.v_vtype, width=6, state="readonly", values=TYPE_FILTERS).pack(side=tk.LEFT, padx=3)

        r2 = ttk.Frame(frm)
        r2.pack(fill=tk.X, pady=3)
        for lbl, var in [("区域 X范围:", self.v_xmin), ("~", self.v_xmax), ("Y范围:", self.v_ymin), ("~", self.v_ymax)]:
            ttk.Label(r2, text=lbl).pack(side=tk.LEFT)
            ttk.Entry(r2, textvariable=var, width=7).pack(side=tk.LEFT, padx=2)

        r3 = ttk.Frame(frm)
        r3.pack(fill=tk.X, pady=3)
        ttk.Label(r3, text="功率(W):").pack(side=tk.LEFT)
        ttk.Combobox(r3, textvariable=self.v_pmode, width=8, state="readonly", values=("保持不变", "直接设定", "比例缩放")).pack(side=tk.LEFT, padx=2)
        ttk.Entry(r3, textvariable=self.v_pval, width=7).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Label(r3, text="速度/驻留:").pack(side=tk.LEFT)
        ttk.Combobox(r3, textvariable=self.v_smode, width=8, state="readonly", values=("保持不变", "直接设定", "比例缩放")).pack(side=tk.LEFT, padx=2)
        ttk.Entry(r3, textvariable=self.v_sval, width=7).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Label(r3, text="前/后延时(s):").pack(side=tk.LEFT)
        ttk.Entry(r3, textvariable=self.v_bw, width=6).pack(side=tk.LEFT, padx=1)
        ttk.Entry(r3, textvariable=self.v_aw, width=6).pack(side=tk.LEFT, padx=2)

        r4 = ttk.Frame(frm)
        r4.pack(fill=tk.X, pady=3)
        ttk.Checkbutton(r4, text="反向扫描", variable=self.v_rev).pack(side=tk.LEFT)
        ttk.Label(r4, text="启用状态:").pack(side=tk.LEFT, padx=(8, 2))
        ttk.Combobox(r4, textvariable=self.v_en, width=8, state="readonly", values=("保持不变", "强制启用", "跳过禁用")).pack(side=tk.LEFT)
        ttk.Button(r4, text="+ 添加至规则集", command=self._add_rule).pack(side=tk.RIGHT)

        foot = ttk.Frame(self, padding=8)
        foot.pack(side=tk.BOTTOM, fill=tk.X)
        ttk.Button(foot, text="删除选中规则", command=self._delete_selected_rule).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(foot, text="清空全部", command=self._clear_rules).pack(side=tk.LEFT)
        ttk.Button(foot, text="取消", command=self.destroy).pack(side=tk.RIGHT, padx=4)
        ttk.Button(foot, text="保存并应用至全工程", command=self._commit_project).pack(side=tk.RIGHT)

        lst_frm = ttk.LabelFrame(self, text="已配置规则列表", padding=6)
        lst_frm.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)
        self.lst_rules = tk.Listbox(lst_frm)
        self.lst_rules.pack(fill=tk.BOTH, expand=True)

    def _has_pending_action(self) -> bool:
        return any([
            BATCH_CN_TO_KEY.get(self.v_pmode.get(), "keep") != "keep" and bool(self.v_pval.get().strip()),
            BATCH_CN_TO_KEY.get(self.v_smode.get(), "keep") != "keep" and bool(self.v_sval.get().strip()),
            bool(self.v_bw.get().strip()),
            bool(self.v_aw.get().strip()),
            bool(self.v_rev.get()),
            self.v_en.get() not in ("保持不变", "keep"),
        ])

    def _add_rule(self) -> bool:
        try:
            ls, le = int(float(self.v_lstart.get())), int(float(self.v_lend.get()))
            if ls > le:
                raise ValueError("起始层不能大于终止层。")
            z = ZONE_CN_TO_KEY.get(self.v_zone.get(), self.v_zone.get())
            pm = BATCH_CN_TO_KEY.get(self.v_pmode.get(), self.v_pmode.get())
            sm = BATCH_CN_TO_KEY.get(self.v_smode.get(), self.v_smode.get())
            parity = {"全部层": "all", "奇数层": "odd", "偶数层": "even"}.get(self.v_parity.get(), self.v_parity.get())
            vk = TYPE_CN_TO_KEY.get(self.v_vtype.get(), self.v_vtype.get())
            p_set = float(self.v_pval.get()) if pm == "set" and self.v_pval.get().strip() else None
            p_sc = float(self.v_pval.get()) if pm == "scale" and self.v_pval.get().strip() else None
            s_set = float(self.v_sval.get()) if sm == "set" and self.v_sval.get().strip() else None
            s_sc = float(self.v_sval.get()) if sm == "scale" and self.v_sval.get().strip() else None
            bw = float(self.v_bw.get()) if self.v_bw.get().strip() else None
            aw = float(self.v_aw.get()) if self.v_aw.get().strip() else None
            en_val = True if self.v_en.get() in ("强制启用", "enable") else (False if self.v_en.get() in ("跳过禁用", "skip") else None)
            if not any(v is not None for v in (p_set, p_sc, s_set, s_sc, bw, aw, en_val)) and not self.v_rev.get():
                raise ValueError("请至少设置一项待修改的功率、速度/驻留、等待时间、反向或启禁动作。")

            if self.v_kind.get() in ("区域框选", "roi"):
                xmin, xmax = float(self.v_xmin.get()), float(self.v_xmax.get())
                ymin, ymax = float(self.v_ymin.get()), float(self.v_ymax.get())
                self.ruleset.roi_rules.append(
                    RoiOverrideRule(
                        part_id=self.part_id, layer_start=ls, layer_end=le,
                        xmin_mm=min(xmin, xmax), xmax_mm=max(xmin, xmax),
                        ymin_mm=min(ymin, ymax), ymax_mm=max(ymin, ymax),
                        zones=[] if z == "all" else [z], layer_parity=parity,  # type: ignore[arg-type]
                        vector_kind=vk, power_w=p_set, power_scale=p_sc,  # type: ignore[arg-type]
                        speed_or_dwell=s_set, speed_scale=s_sc, before_wait_s=bw, after_wait_s=aw,
                        reverse_dir=bool(self.v_rev.get()), enabled=en_val,
                    )
                )
            else:
                self.ruleset.template_rules.append(
                    LayerTemplateRule(
                        part_id=self.part_id, source_layer=self.cur_layer, target_layer_start=ls, target_layer_end=le,
                        match_by="zone" if z != "all" else "vec_id", match_vec_ids=list(self.selected_ids),
                        match_zone=None if z == "all" else z, layer_parity=parity,  # type: ignore[arg-type]
                        vector_kind=vk, power_w=p_set, power_scale=p_sc,  # type: ignore[arg-type]
                        speed_or_dwell=s_set, speed_scale=s_sc, before_wait_s=bw, after_wait_s=aw,
                        reverse_dir=bool(self.v_rev.get()), enabled=en_val,
                    )
                )
        except Exception as exc:
            if self.winfo_viewable():
                messagebox.showerror("规则参数无效", str(exc), parent=self)
            return False
        self._refresh_list()
        return True

    def _delete_selected_rule(self) -> None:
        sel = self.lst_rules.curselection()
        if not sel:
            return
        idx = int(sel[0])
        t_cnt = len(self.ruleset.template_rules)
        if idx < t_cnt:
            del self.ruleset.template_rules[idx]
        elif idx - t_cnt < len(self.ruleset.roi_rules):
            del self.ruleset.roi_rules[idx - t_cnt]
        self._refresh_list()

    def _clear_rules(self) -> None:
        self.ruleset = OverrideRuleSet()
        self._refresh_list()

    def _refresh_list(self) -> None:
        self.lst_rules.delete(0, tk.END)
        for r in self.ruleset.template_rules:
            self.lst_rules.insert(tk.END, f"[跨层模板 零件{r.part_id}] 第{r.target_layer_start}-{r.target_layer_end}层 ({r.layer_parity}) 功率={r.power_w or r.power_scale}")
        for r in self.ruleset.roi_rules:
            self.lst_rules.insert(tk.END, f"[区域框选 零件{r.part_id}] 第{r.layer_start}-{r.layer_end}层 [{r.xmin_mm:.1f},{r.xmax_mm:.1f}]×[{r.ymin_mm:.1f},{r.ymax_mm:.1f}] 功率={r.power_w or r.power_scale}")

    def _commit_project(self) -> None:
        if not self.ruleset.template_rules and not self.ruleset.roi_rules and self._has_pending_action():
            if not self._add_rule():
                return
        save_override_ruleset(self.ruleset, self.rules_path)
        res = apply_ruleset_to_project(self.project_dir, self.ruleset)
        self._on_applied(res)
        self.destroy()


def build_filter_and_tree(panel: Any, right: ttk.Frame) -> ttk.Treeview:
    """搭建 Tab 2 筛选条件栏（分区/线点类型/最大长度/#ID）与双向同步 Treeview 表格。"""
    flt = ttk.Frame(right)
    flt.pack(fill=tk.X, pady=(0, 4))
    ttk.Label(flt, text="分区:").pack(side=tk.LEFT)
    cmb_z = ttk.Combobox(flt, textvariable=panel.var_zone_filter, width=8, state="readonly", values=ZONE_FILTERS)
    cmb_z.pack(side=tk.LEFT, padx=2)
    cmb_z.bind("<<ComboboxSelected>>", lambda _e: panel._refresh_tree())

    ttk.Label(flt, text="类型:").pack(side=tk.LEFT, padx=(4, 1))
    cmb_t = ttk.Combobox(flt, textvariable=panel.var_type_filter, width=6, state="readonly", values=TYPE_FILTERS)
    cmb_t.pack(side=tk.LEFT, padx=2)
    cmb_t.bind("<<ComboboxSelected>>", lambda _e: panel._refresh_tree())

    ttk.Label(flt, text="长度≤").pack(side=tk.LEFT, padx=(4, 1))
    e_len = ttk.Entry(flt, textvariable=panel.var_max_len, width=6)
    e_len.pack(side=tk.LEFT, padx=2)
    e_len.bind("<Return>", lambda _e: panel._refresh_tree())

    ttk.Label(flt, text="编号:").pack(side=tk.LEFT, padx=(4, 1))
    ent_s = ttk.Entry(flt, textvariable=panel.var_search, width=8)
    ent_s.pack(side=tk.LEFT, padx=2)
    ent_s.bind("<KeyRelease>", lambda _e: panel._refresh_tree())
    ttk.Button(flt, text="筛选", command=panel._refresh_tree).pack(side=tk.LEFT, padx=3)
    ttk.Button(flt, text="取消全选", command=lambda: panel.select_indices([])).pack(side=tk.RIGHT, padx=2)
    ttk.Button(flt, text="全选", command=lambda: panel.select_indices(panel.visible_indices)).pack(side=tk.RIGHT, padx=2)

    scale = get_dpi_scale(right)
    cols = ("vec_id", "order", "on", "zone", "kind", "power", "speed", "bw", "aw", "len")
    tree = ttk.Treeview(right, columns=cols, show="headings", selectmode="extended", height=9)
    for cid, lbl, w in [
        ("vec_id", "编号", 44), ("order", "顺序", 48), ("on", "启用", 38), ("zone", "分区", 68),
        ("kind", "类型", 46), ("power", "功率(W)", 58), ("speed", "速度/驻留", 68), ("bw", "前延时(s)", 66), ("aw", "后延时(s)", 66), ("len", "长度(mm)", 62),
    ]:
        tree.heading(cid, text=lbl)
        tree.column(cid, width=int(w * scale), minwidth=int(w * 0.75 * scale), anchor=tk.CENTER)
    vsb = ttk.Scrollbar(right, orient=tk.VERTICAL, command=tree.yview)
    tree.configure(yscrollcommand=vsb.set)
    tree.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
    vsb.place(in_=tree, relx=1.0, rely=0.0, relheight=1.0, anchor="ne")
    tree.bind("<<TreeviewSelect>>", panel._on_tree_select)
    tree.bind("<Double-1>", panel._on_tree_double_click)
    return tree


def build_batch_controls_box(panel: Any, parent: ttk.Frame) -> None:
    """搭建 Tab 2 右下角批量改参（set/scale/ramp）、反向、顺排及跨层广播工具栏。"""
    box = ttk.LabelFrame(parent, text="批量参数与顺序调整（输入数值自动切直接设定；首尾渐变启用终点）", padding=6)
    box.pack(side=tk.BOTTOM, fill=tk.X, pady=(4, 2))
    r1 = ttk.Frame(box)
    r1.pack(fill=tk.X, pady=2)
    for attr_prefix, lbl, mvar, v1, v2 in [
        ("power", "功率(W):", panel.var_power_mode, panel.var_power_v1, panel.var_power_v2),
        ("speed", "速度/驻留:", panel.var_speed_mode, panel.var_speed_v1, panel.var_speed_v2),
    ]:
        ttk.Label(r1, text=lbl).pack(side=tk.LEFT, padx=(4, 0))
        ttk.Combobox(r1, textvariable=mvar, width=8, state="readonly", values=BATCH_MODES).pack(side=tk.LEFT, padx=2)
        e1 = ttk.Entry(r1, textvariable=v1, width=7)
        e1.pack(side=tk.LEFT, padx=1)
        ttk.Label(r1, text="->").pack(side=tk.LEFT)
        e2 = ttk.Entry(r1, textvariable=v2, width=7)
        e2.pack(side=tk.LEFT, padx=1)
        setattr(panel, f"_ent_{attr_prefix}_v1", e1)
        setattr(panel, f"_ent_{attr_prefix}_v2", e2)

    r2 = ttk.Frame(box)
    r2.pack(fill=tk.X, pady=2)
    ttk.Label(r2, text="前延时(s):").pack(side=tk.LEFT)
    ttk.Entry(r2, textvariable=panel.var_wait_before, width=7).pack(side=tk.LEFT, padx=2)
    ttk.Label(r2, text="后延时(s):").pack(side=tk.LEFT, padx=(6, 0))
    ttk.Entry(r2, textvariable=panel.var_wait_after, width=7).pack(side=tk.LEFT, padx=2)
    ttk.Button(r2, text="应用修改", command=panel.apply_current_batch_params).pack(side=tk.RIGHT, padx=2)
    ttk.Button(r2, text="反向扫描", command=panel.reverse_selected).pack(side=tk.RIGHT, padx=2)
    ttk.Button(r2, text="启用/禁用", command=panel.toggle_selected_enabled).pack(side=tk.RIGHT, padx=2)

    r3 = ttk.Frame(box)
    r3.pack(fill=tk.X, pady=2)
    ttk.Button(r3, text="上移 ↑", command=lambda: panel.move_selected_order(-1)).pack(side=tk.LEFT, padx=2)
    ttk.Button(r3, text="下移 ↓", command=lambda: panel.move_selected_order(1)).pack(side=tk.LEFT, padx=2)
    ttk.Button(r3, text="选中倒序", command=panel.flip_selected_sequence).pack(side=tk.LEFT, padx=2)
    ttk.Button(r3, text="导出 CSV", command=panel.export_current_csv).pack(side=tk.LEFT, padx=(8, 2))
    ttk.Button(r3, text="导入 CSV", command=panel._browse_import_csv).pack(side=tk.LEFT, padx=2)

    r4 = ttk.Frame(box)
    r4.pack(fill=tk.X, pady=(3, 1))
    ttk.Button(r4, text="跨层/区域规则", command=panel._open_rule_manager).pack(side=tk.LEFT, padx=2)
    ttk.Button(r4, text="★ 审计并保存 TXT", command=panel._ui_save_and_audit).pack(side=tk.RIGHT, padx=2)
