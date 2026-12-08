"""新建工程与 `.cli` 切片导入向导对话框（`NewProjectWizardDialog`）。

功能职责：
    1. 支持批量导入 Magics `.cli`（自动匹配配对同名 `*_support.cli` / `*_sup.cli`），
       也可混加 `rect` 试样，并通过 `inspect_cli_summary` 展示切片摘要与悬空 Z 告警；
    2. 参数表单与联动状态控制确保 `v_support`、`spot_ox`/`spot_oy` 与开关完整持久化；
    3. 支持非破坏性 `Clone & DoE Auto-Grid`：仅展开当前选中母版零件并保留其余零件；
    4. 生成标准配置 CSV 至 `<Output_Root>/<ProjectName>/<ProjectName>_config.csv` 并同步主工作台。
"""

from __future__ import annotations

import os
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from .cli_loader import CliInspectionSummary, inspect_cli_summary
from .csv_serializer import apply_preset_to_part, clone_part_as_doe_grid, serialize_project_csv
from .gui_widgets import (
    COORD_CN_TO_KEY, COORD_KEY_TO_CN, GEOM_CN_TO_KEY, GEOM_KEY_TO_CN,
    INTERLACE_CN_TO_KEY, INTERLACE_KEY_TO_CN, MELT_LABEL_BY_ID, MELT_OPTIONS,
    PURE_CN_TO_KEY, PURE_KEY_TO_CN, THIN_CN_TO_KEY, THIN_KEY_TO_CN,
    apply_dpi_window_fit, build_wizard_tabs, get_dpi_scale,
    make_modal_dialog, next_available_project_name,
)
from .models import GlobalConfig, PartConfig


def _find_companion_support_cli(entity_path: str, batch_paths: Sequence[str]) -> str:
    """自动匹配与实体 `.cli` 同源的配套支撑文件路径（*_support / *_sup / *-support）。"""
    stem, ext = os.path.splitext(os.path.basename(entity_path))
    folder = os.path.dirname(os.path.abspath(entity_path))
    candidates = [f"{stem}_support{ext}", f"{stem}_sup{ext}", f"{stem}-support{ext}"]
    batch_norm = {os.path.normcase(os.path.abspath(p)): os.path.abspath(p) for p in batch_paths}
    for cand in candidates:
        full = os.path.join(folder, cand)
        if os.path.normcase(full) in batch_norm:
            return batch_norm[os.path.normcase(full)]
        if os.path.exists(full):
            return full
    return ""


def _parse_melt_id(raw: str) -> int:
    head = (raw or "1").split("-", 1)[0].strip()
    val = int(float(head or "1"))
    return val if val in (1, 2, 3, 4, 5) else 1


class NewProjectWizardDialog(tk.Toplevel):
    """Tab 1 一键式新建工程 / `.cli` 多零件导入与正交排布向导。"""

    def __init__(
        self,
        parent: tk.Misc,
        default_output_root: str = "output",
        on_created: Optional[Callable[[str, str, str], None]] = None,
    ) -> None:
        super().__init__(parent)
        self.title("新建工程与切片导入向导")
        self._on_created = on_created
        self.global_cfg = GlobalConfig(base_plate_x_mm=100.0, base_plate_y_mm=100.0)
        self.parts: List[PartConfig] = []
        self.inspect_cache: Dict[str, CliInspectionSummary] = {}
        self.current_idx: int = -1
        self._custom_csv_overridden = False
        self._loading_form = False
        self._field_widgets: Dict[str, tk.Widget] = {}

        self._init_vars(os.path.abspath(default_output_root))
        self._build_ui()
        apply_dpi_window_fit(self, 1180, 790, max_ratio=0.86, min_screen_ratio=0.70)
        make_modal_dialog(self, parent)

    def _init_vars(self, out_root: str) -> None:
        self.var_proj_name = tk.StringVar(value=next_available_project_name(out_root))
        self.var_out_root = tk.StringVar(value=out_root)
        self.var_csv_target = tk.StringVar()
        self.var_bp_x, self.var_bp_y = tk.StringVar(value="100"), tk.StringVar(value="100")
        self.var_thick, self.var_wait_after = tk.StringVar(value="30"), tk.StringVar(value="5")
        self.var_preset = tk.StringVar(value="scheme_b")
        self.var_doe_rows, self.var_doe_cols = tk.StringVar(value="2"), tk.StringVar(value="2")
        self.var_doe_gap = tk.StringVar(value="6.0")
        self.var_doe_dp, self.var_doe_dv = tk.StringVar(value="20.0"), tk.StringVar(value="100.0")

        self.fvars: Dict[str, tk.StringVar] = {
            k: tk.StringVar()
            for k in (
                "geom_src", "cli_path", "sup_cli", "sup_ids", "coord_mode", "cx", "cy", "sx", "sy",
                "l_start", "l_end", "melt_strategy", "interlace_mode", "wait_round", "pure_mode",
                "power_h", "speed_h", "offset_h", "order_h", "dwell", "spot_dx", "spot_dy", "spot_ox", "spot_oy",
                "sw_contour", "c_loops", "beam_comp", "p_contour", "v_contour",
                "p_support", "v_support", "sw_zone", "overhang_deg", "thin_w",
                "down_p", "down_v", "thin_strat", "core_comb", "sw_mono", "sw_tsp",
                "sw_short", "exp_vecs", "sw_zview", "sw_jview", "sw_idview", "sw_3d",
            )
        }
        self._sync_default_csv_path()
        self.var_proj_name.trace_add("write", lambda *_: self._sync_default_csv_path())
        self.var_out_root.trace_add("write", lambda *_: self._sync_default_csv_path())
        for key in ("geom_src", "coord_mode", "melt_strategy"):
            self.fvars[key].trace_add("write", lambda *_: self._sync_form_field_states())

    def _sync_default_csv_path(self) -> None:
        if self._custom_csv_overridden:
            return
        pname = self.var_proj_name.get().strip() or "SolidifyX_Project"
        root = self.var_out_root.get().strip() or "output"
        self.var_csv_target.set(os.path.join(root, pname, f"{pname}_config.csv"))

    def _build_ui(self) -> None:
        hdr = ttk.LabelFrame(self, text="1. 工程归档与基板参数", padding=8)
        hdr.pack(fill=tk.X, padx=8, pady=(6, 4))
        r1a = ttk.Frame(hdr); r1a.pack(fill=tk.X, pady=2)
        ttk.Label(r1a, text="工程名称:").pack(side=tk.LEFT, padx=(4, 2))
        ttk.Entry(r1a, textvariable=self.var_proj_name, width=22).pack(side=tk.LEFT, padx=2)
        ttk.Label(r1a, text="输出根目录:").pack(side=tk.LEFT, padx=(8, 2))
        ttk.Entry(r1a, textvariable=self.var_out_root, width=32).pack(side=tk.LEFT, padx=2, fill=tk.X, expand=True)
        ttk.Button(r1a, text="浏览", command=self._browse_out_root).pack(side=tk.LEFT, padx=2)

        r1b = ttk.Frame(hdr); r1b.pack(fill=tk.X, pady=2)
        for lbl, var, w in [("基板 X(mm):", self.var_bp_x, 6), ("× Y(mm):", self.var_bp_y, 6), ("名义层厚(μm):", self.var_thick, 6), ("层间冷却(s):", self.var_wait_after, 6)]:
            ttk.Label(r1b, text=lbl).pack(side=tk.LEFT, padx=(4, 2))
            ttk.Entry(r1b, textvariable=var, width=w).pack(side=tk.LEFT, padx=2)

        r2 = ttk.Frame(hdr); r2.pack(fill=tk.X, pady=2)
        ttk.Label(r2, text="配置 CSV 路径:").pack(side=tk.LEFT, padx=4)
        ttk.Entry(r2, textvariable=self.var_csv_target, width=64).pack(side=tk.LEFT, padx=4, fill=tk.X, expand=True)
        ttk.Button(r2, text="另存为", command=self._browse_target_csv).pack(side=tk.RIGHT, padx=2)

        foot = ttk.Frame(self, padding=(8, 6)); foot.pack(side=tk.BOTTOM, fill=tk.X)
        ttk.Button(foot, text="取消", command=self.destroy).pack(side=tk.RIGHT, padx=4)
        ttk.Button(foot, text="保存配置并预览排布", command=self._on_finish_click).pack(side=tk.RIGHT, padx=4)

        body = ttk.PanedWindow(self, orient=tk.HORIZONTAL)
        body.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)
        self._build_left_parts_pane(body)
        right = ttk.LabelFrame(body, text="3. 选中零件工艺参数配置", padding=6)
        body.add(right, weight=6)
        build_wizard_tabs(self, right)

    def _build_left_parts_pane(self, paned: ttk.PanedWindow) -> None:
        left = ttk.LabelFrame(paned, text="2. 零件清单与切片预检", padding=6)
        paned.add(left, weight=4)
        b1 = ttk.Frame(left); b1.pack(fill=tk.X, pady=2)
        ttk.Button(b1, text="批量导入 .cli", command=self._browse_cli_files).pack(side=tk.LEFT, padx=2)
        ttk.Button(b1, text="+ 添加矩形试样", command=self.add_rect_part).pack(side=tk.LEFT, padx=2)
        ttk.Button(b1, text="移除选中", command=self._remove_selected_part).pack(side=tk.RIGHT, padx=2)

        self.lbl_inspect = ttk.Label(left, text="请导入 .cli 或添加试样以查看切片摘要...", justify=tk.LEFT, wraplength=int(360 * get_dpi_scale(left)))
        self.lbl_inspect.pack(side=tk.BOTTOM, fill=tk.X, pady=(4, 0))

        doe = ttk.LabelFrame(left, text="正交阵列克隆排布（仅扩展当前选中零件）", padding=5)
        doe.pack(side=tk.BOTTOM, fill=tk.X, pady=3)
        d_row = ttk.Frame(doe); d_row.pack(fill=tk.X)
        for lbl, var in [("行×列:", self.var_doe_rows), ("×", self.var_doe_cols), ("间距(mm):", self.var_doe_gap), ("Δ功率(W):", self.var_doe_dp), ("Δ速度/驻留:", self.var_doe_dv)]:
            ttk.Label(d_row, text=lbl).pack(side=tk.LEFT)
            ttk.Entry(d_row, textvariable=var, width=5).pack(side=tk.LEFT, padx=2)
        ttk.Button(doe, text="克隆生成正交矩阵", command=self._on_clone_doe_click).pack(fill=tk.X, pady=(4, 0))

        self.lst_parts = tk.Listbox(left, height=8, exportselection=False)
        self.lst_parts.pack(side=tk.TOP, fill=tk.BOTH, expand=True, pady=4)
        self.lst_parts.bind("<<ListboxSelect>>", lambda _e: self._on_select_part())

    def _sync_form_field_states(self) -> None:
        if self._loading_form:
            return
        gsrc = GEOM_CN_TO_KEY.get(self.fvars["geom_src"].get().strip(), "cli")
        cmode = COORD_CN_TO_KEY.get(self.fvars["coord_mode"].get().strip(), "keep_magics")
        if gsrc == "rect" and cmode == "keep_magics":
            self.fvars["coord_mode"].set(COORD_KEY_TO_CN["override"])
            cmode = "override"
        melt_id = _parse_melt_id(self.fvars["melt_strategy"].get())
        pure_key = PURE_CN_TO_KEY.get(self.fvars["pure_mode"].get().strip(), "adaptive")
        if (melt_id in (1, 4, 5) and pure_key == "full_spot") or (melt_id in (2, 3) and pure_key == "full_line"):
            self.fvars["pure_mode"].set(PURE_KEY_TO_CN["adaptive"])

        def _set_state(keys: Sequence[str], enabled: bool) -> None:
            st = "normal" if enabled else "disabled"
            for k in keys:
                if k in self._field_widgets:
                    self._field_widgets[k].configure(state=st)  # type: ignore[call-arg]

        _set_state(["cli_path", "cli_path_btn", "sup_cli", "sup_cli_btn", "sup_cli_clr", "sup_ids"], gsrc == "cli")
        _set_state(["sx", "sy", "l_start", "l_end"], gsrc == "rect")
        _set_state(["cx", "cy"], not (gsrc == "cli" and cmode == "keep_magics"))
        if "interlace_mode" in self._field_widgets:
            self._field_widgets["interlace_mode"].configure(state="readonly" if melt_id == 1 else "disabled")  # type: ignore[call-arg]
        _set_state(["dwell", "spot_dx", "spot_dy", "spot_ox", "spot_oy"], melt_id in (2, 3))

    def _browse_out_root(self) -> None:
        d = filedialog.askdirectory(title="选择工程输出根目录", parent=self)
        if d:
            self.var_out_root.set(d)

    def _browse_target_csv(self) -> None:
        p = filedialog.asksaveasfilename(title="另存配置 CSV", defaultextension=".csv", parent=self)
        if p:
            self._custom_csv_overridden = True
            self.var_csv_target.set(p)

    def _browse_cli_files(self) -> None:
        paths = filedialog.askopenfilenames(title="选择一个或多个 Magics .cli 文件", filetypes=[("CLI Files", "*.cli")], parent=self)
        if paths:
            self.add_cli_files(list(paths))

    def _browse_single_cli(self) -> None:
        p = filedialog.askopenfilename(title="选择实体 .cli 文件", filetypes=[("CLI Files", "*.cli")], parent=self)
        if p:
            abs_p = os.path.abspath(p)
            self.inspect_cache[abs_p] = inspect_cli_summary(abs_p)
            self.fvars["cli_path"].set(abs_p)
            sup = _find_companion_support_cli(abs_p, [])
            if sup and not self.fvars["sup_cli"].get().strip():
                self.fvars["sup_cli"].set(sup)
            self._on_apply_part_form()

    def _browse_support_cli(self) -> None:
        p = filedialog.askopenfilename(title="选择支撑 .cli 文件", filetypes=[("CLI Files", "*.cli")], parent=self)
        if p:
            self.fvars["sup_cli"].set(os.path.abspath(p))
            self._on_apply_part_form()

    def _clear_support_cli(self) -> None:
        self.fvars["sup_cli"].set("")
        self._on_apply_part_form()

    def add_cli_files(self, paths: Sequence[str]) -> List[PartConfig]:
        """批量导入 `.cli` 文件，自动匹配同伴支撑并写入预检摘要。"""
        self._save_form_to_current_part()
        norm_set = [os.path.abspath(p) for p in paths]
        sup_marked = {os.path.normcase(p) for p in norm_set if os.path.splitext(os.path.basename(p))[0].lower().endswith(("_support", "_sup", "-support"))}
        added: List[PartConfig] = []
        next_pid = max((p.part_id for p in self.parts), default=0) + 1
        for p in norm_set:
            if os.path.normcase(p) in sup_marked and any(
                os.path.normcase(_find_companion_support_cli(ent, norm_set)) == os.path.normcase(p)
                for ent in norm_set if os.path.normcase(ent) not in sup_marked
            ):
                continue
            sup_path = _find_companion_support_cli(p, norm_set)
            summary = inspect_cli_summary(p)
            self.inspect_cache[p] = summary
            if not self.parts:
                self.var_thick.set(f"{summary.inferred_thickness_um:g}")
            part = apply_preset_to_part(
                PartConfig(part_id=next_pid, geometry_source="cli", cli_file_path=p, support_cli_file_path=sup_path, coordinate_mode="keep_magics", export_editable_vectors="1-2", switch_create_vector_id_view=1),
                "scheme_b",
            )
            next_pid += 1
            self.parts.append(part)
            added.append(part)
        self._refresh_parts_listbox(select_idx=len(self.parts) - 1 if self.parts else -1)
        return added

    def add_rect_part(self) -> PartConfig:
        """添加一个 `rect` 随炉矩形/点熔对比试样。"""
        self._save_form_to_current_part()
        next_pid = max((p.part_id for p in self.parts), default=0) + 1
        part = PartConfig(
            part_id=next_pid, geometry_source="rect", coordinate_mode="override",
            cx_mm=20.0, cy_mm=0.0, sample_size_x_mm=5.0, sample_size_y_mm=5.0,
            layer_start=1, layer_end=5, export_editable_vectors="1", switch_create_vector_id_view=1,
        )
        self.parts.append(part)
        self._refresh_parts_listbox(select_idx=len(self.parts) - 1)
        return part

    def _remove_selected_part(self) -> None:
        if 0 <= self.current_idx < len(self.parts):
            del self.parts[self.current_idx]
            for idx, item in enumerate(self.parts, start=1):
                item.part_id = idx
            next_idx = min(self.current_idx, len(self.parts) - 1)
            self.current_idx = -1
            self._refresh_parts_listbox(select_idx=next_idx)

    def clone_selected_doe_grid(
        self, rows: int, cols: int, gap_mm: float = 6.0, delta_power_w: float = 20.0, delta_speed: float = 100.0
    ) -> List[PartConfig]:
        """以当前选中零件为母版生成居中 `rows × cols` DoE 矩阵，并保留清单内其余零件。"""
        if not self._save_form_to_current_part(strict=True) or not (0 <= self.current_idx < len(self.parts)):
            return []
        src_idx = self.current_idx
        src = self.parts[src_idx]
        fp_size: Optional[Tuple[float, float]] = None
        if src.geometry_source == "cli" and src.cli_file_path in self.inspect_cache:
            s = self.inspect_cache[src.cli_file_path]
            fp_size = (s.size_x_mm, s.size_y_mm)
        grid_parts = clone_part_as_doe_grid(
            src, rows=rows, cols=cols, gap_x_mm=gap_mm, gap_y_mm=gap_mm,
            delta_power_row_w=delta_power_w, delta_speed_col=delta_speed,
            start_part_id=1, footprint_size_xy_mm=fp_size,
        )
        self.parts[src_idx : src_idx + 1] = grid_parts
        for idx, item in enumerate(self.parts, start=1):
            item.part_id = idx
        self.current_idx = -1
        self._refresh_parts_listbox(select_idx=src_idx)
        return grid_parts

    def _on_clone_doe_click(self) -> None:
        try:
            self.clone_selected_doe_grid(
                max(1, int(float(self.var_doe_rows.get() or 2))),
                max(1, int(float(self.var_doe_cols.get() or 2))),
                float(self.var_doe_gap.get() or 6.0),
                float(self.var_doe_dp.get() or 0.0),
                float(self.var_doe_dv.get() or 0.0),
            )
        except Exception as exc:
            if self.winfo_viewable():
                messagebox.showerror("DoE 参数无效", str(exc), parent=self)

    def _on_apply_preset(self) -> None:
        if not (0 <= self.current_idx < len(self.parts)):
            return
        self._save_form_to_current_part()
        raw_lbl = self.cmb_preset.get().split("|", 1)[0].strip()
        key = getattr(self, "_preset_key_by_label", {}).get(raw_lbl, raw_lbl)
        apply_preset_to_part(self.parts[self.current_idx], key)
        self._load_part_into_form(self.parts[self.current_idx])
        self._refresh_current_listbox_label()

    def _on_apply_part_form(self) -> None:
        if self._save_form_to_current_part(strict=True):
            self._refresh_current_listbox_label()
            self._load_part_into_form(self.parts[self.current_idx])

    def _format_part_row(self, p: PartConfig) -> str:
        tag = os.path.basename(p.cli_file_path) if p.geometry_source == "cli" else f"矩形 {p.sample_size_x_mm:g}×{p.sample_size_y_mm:g}"
        loc = "切片原位" if p.coordinate_mode == "keep_magics" else f"({p.cx_mm:g},{p.cy_mm:g})"
        return f"零件{p.part_id} [{GEOM_KEY_TO_CN.get(p.geometry_source, p.geometry_source)}] {tag} {loc} {p.power_hatch_w:g}W"

    def _refresh_current_listbox_label(self) -> None:
        if 0 <= self.current_idx < len(self.parts):
            self.lst_parts.delete(self.current_idx)
            self.lst_parts.insert(self.current_idx, self._format_part_row(self.parts[self.current_idx]))
            self.lst_parts.selection_set(self.current_idx)

    def _refresh_parts_listbox(self, select_idx: int = -1) -> None:
        self.lst_parts.delete(0, tk.END)
        for p in self.parts:
            self.lst_parts.insert(tk.END, self._format_part_row(p))
        if 0 <= select_idx < len(self.parts):
            self.lst_parts.selection_set(select_idx)
            self.current_idx = select_idx
            self._load_part_into_form(self.parts[select_idx])
        elif not self.parts:
            self.current_idx = -1
            self.lbl_inspect.configure(text="请导入 .cli 或添加试样以查看切片摘要...")

    def _on_select_part(self) -> None:
        sel = self.lst_parts.curselection()
        if not sel or int(sel[0]) == self.current_idx:
            return
        self._save_form_to_current_part()
        self._refresh_current_listbox_label()
        self.current_idx = int(sel[0])
        self._load_part_into_form(self.parts[self.current_idx])

    def _load_part_into_form(self, p: PartConfig) -> None:
        self._loading_form = True
        try:
            vals = {
                "geom_src": GEOM_KEY_TO_CN.get(p.geometry_source, "CLI 切片"), "cli_path": p.cli_file_path, "sup_cli": p.support_cli_file_path,
                "sup_ids": ",".join(str(x) for x in p.support_entity_ids), "coord_mode": COORD_KEY_TO_CN.get(p.coordinate_mode, "指定全局坐标"),
                "cx": f"{p.cx_mm:g}", "cy": f"{p.cy_mm:g}", "sx": f"{p.sample_size_x_mm:g}", "sy": f"{p.sample_size_y_mm:g}",
                "l_start": str(p.layer_start), "l_end": str(p.layer_end),
                "melt_strategy": MELT_LABEL_BY_ID.get(p.melt_strategy, MELT_OPTIONS[0]),
                "interlace_mode": INTERLACE_KEY_TO_CN.get(p.line_interlace_mode, "顺序跳线"),
                "wait_round": f"{p.wait_after_round_s:g}",
                "pure_mode": PURE_KEY_TO_CN.get(p.pure_scan_mode, "自适应混合"),
                "power_h": f"{p.power_hatch_w:g}", "speed_h": f"{p.scan_speed_hatch_mm_s:g}", "offset_h": f"{p.line_offset_hatch_mm:g}",
                "order_h": str(p.line_order_hatch), "dwell": ",".join(f"{d:g}" for d in p.spot_dwell_time_s),
                "spot_dx": f"{p.spot_offset_x_mm:g}", "spot_dy": f"{p.spot_offset_y_mm:g}", "spot_ox": str(p.spot_order_x), "spot_oy": str(p.spot_order_y),
                "sw_contour": str(p.switch_contour), "c_loops": str(p.contour_loops), "beam_comp": f"{p.beam_compensation_mm:g}",
                "p_contour": f"{p.power_contour_w:g}", "v_contour": f"{p.scan_speed_contour_mm_s:g}",
                "p_support": f"{p.power_support_w:g}", "v_support": f"{p.scan_speed_support_mm_s:g}",
                "sw_zone": str(p.switch_adaptive_zoning), "overhang_deg": f"{p.overhang_angle_threshold_deg:g}",
                "thin_w": f"{p.thinwall_threshold_mm:g}", "down_p": f"{p.downskin_power_w:g}", "down_v": f"{p.downskin_speed_mm_s:g}",
                "thin_strat": THIN_KEY_TO_CN.get(p.thinwall_strategy, "中轴线扫"), "core_comb": str(p.core_combine_layers), "sw_mono": str(p.switch_monotone_decomp),
                "sw_tsp": str(p.switch_tsp_sort), "sw_short": str(p.switch_short_vec_control), "exp_vecs": p.export_editable_vectors,
                "sw_zview": str(p.switch_create_zone_view), "sw_jview": str(p.switch_create_jump_view),
                "sw_idview": str(p.switch_create_vector_id_view), "sw_3d": str(p.switch_create_3d_html),
            }
            for k, v in vals.items():
                self.fvars[k].set(v)
        finally:
            self._loading_form = False
        self._sync_form_field_states()
        if p.geometry_source == "cli" and p.cli_file_path in self.inspect_cache:
            s = self.inspect_cache[p.cli_file_path]
            msg = f"[切片摘要] {'二进制' if s.is_binary else '文本'} | {s.layer_count} 层 (Z={s.z_min_mm:.2f}~{s.z_max_mm:.2f} mm, ΔZ≈{s.inferred_thickness_um:g} μm) | 尺寸={s.size_x_mm:.2f}×{s.size_y_mm:.2f} mm | 封闭轮廓ID={s.closed_entity_ids}"
            if s.is_floating_z and not p.support_cli_file_path:
                msg += f"\n提示：首层 Z={s.z_min_mm:.3f} mm 悬空于零点之上，请确认是否漏选支撑文件或切片已贴底。"
            self.lbl_inspect.configure(text=msg)
        else:
            self.lbl_inspect.configure(text=f"[矩形试样] {p.sample_size_x_mm:g}×{p.sample_size_y_mm:g} mm | 第 {p.layer_start}-{p.layer_end} 层")

    def _save_form_to_current_part(self, strict: bool = False) -> bool:
        if not (0 <= self.current_idx < len(self.parts)):
            return True
        p, fv = self.parts[self.current_idx], self.fvars
        try:
            p.geometry_source = GEOM_CN_TO_KEY.get(fv["geom_src"].get().strip(), "cli")  # type: ignore[assignment]
            p.cli_file_path, p.support_cli_file_path = fv["cli_path"].get().strip(), fv["sup_cli"].get().strip()
            p.support_entity_ids = [int(t.strip()) for t in fv["sup_ids"].get().split(",") if t.strip()]
            raw_coord = COORD_CN_TO_KEY.get(fv["coord_mode"].get().strip(), "keep_magics")
            p.coordinate_mode = "override" if (raw_coord == "override" or p.geometry_source == "rect") else "keep_magics"
            p.cx_mm, p.cy_mm = float(fv["cx"].get() or 0.0), float(fv["cy"].get() or 0.0)
            p.sample_size_x_mm, p.sample_size_y_mm = float(fv["sx"].get() or 5.0), float(fv["sy"].get() or 5.0)
            p.layer_start, p.layer_end = int(float(fv["l_start"].get() or 1)), int(float(fv["l_end"].get() or 5))
            p.melt_strategy = _parse_melt_id(fv["melt_strategy"].get())
            p.line_interlace_mode = INTERLACE_CN_TO_KEY.get(fv["interlace_mode"].get().strip(), "sequential")  # type: ignore[assignment]
            p.wait_after_round_s = float(fv["wait_round"].get() or 0.0)
            p.pure_scan_mode = PURE_CN_TO_KEY.get(fv["pure_mode"].get().strip(), "adaptive")  # type: ignore[assignment]
            p.power_hatch_w, p.scan_speed_hatch_mm_s = float(fv["power_h"].get() or 120.0), float(fv["speed_h"].get() or 600.0)
            p.line_offset_hatch_mm, p.line_order_hatch = float(fv["offset_h"].get() or 0.1), int(float(fv["order_h"].get() or 1))
            p.spot_dwell_time_s = [float(t.strip()) for t in fv["dwell"].get().split(",") if t.strip()] or [0.002]
            p.spot_offset_x_mm, p.spot_offset_y_mm = float(fv["spot_dx"].get() or 0.1), float(fv["spot_dy"].get() or 0.1)
            p.spot_order_x, p.spot_order_y = int(float(fv["spot_ox"].get() or 1)), int(float(fv["spot_oy"].get() or 1))
            p.switch_contour, p.contour_loops = int(float(fv["sw_contour"].get() or 0)), int(float(fv["c_loops"].get() or 1))
            p.beam_compensation_mm = float(fv["beam_comp"].get() or 0.04)
            p.power_contour_w, p.scan_speed_contour_mm_s = float(fv["p_contour"].get() or 110.0), float(fv["v_contour"].get() or 500.0)
            p.power_support_w, p.scan_speed_support_mm_s = float(fv["p_support"].get() or 80.0), float(fv["v_support"].get() or 700.0)
            p.switch_adaptive_zoning = int(float(fv["sw_zone"].get() or 0))
            p.overhang_angle_threshold_deg, p.thinwall_threshold_mm = float(fv["overhang_deg"].get() or 45.0), float(fv["thin_w"].get() or 0.25)
            p.downskin_power_w, p.downskin_speed_mm_s = float(fv["down_p"].get() or 80.0), float(fv["down_v"].get() or 700.0)
            p.thinwall_strategy = THIN_CN_TO_KEY.get(fv["thin_strat"].get().strip(), "medial")  # type: ignore[assignment]
            p.core_combine_layers = int(float(fv["core_comb"].get() or 1))
            p.switch_monotone_decomp, p.switch_tsp_sort = int(float(fv["sw_mono"].get() or 0)), int(float(fv["sw_tsp"].get() or 0))
            p.switch_short_vec_control = int(float(fv["sw_short"].get() or 0))
            p.export_editable_vectors = fv["exp_vecs"].get().strip() or "1-2"
            p.switch_create_zone_view, p.switch_create_jump_view = int(float(fv["sw_zview"].get() or 0)), int(float(fv["sw_jview"].get() or 0))
            p.switch_create_vector_id_view, p.switch_create_3d_html = int(float(fv["sw_idview"].get() or 0)), int(float(fv["sw_3d"].get() or 0))
            return True
        except Exception as exc:
            if strict and self.winfo_viewable():
                messagebox.showerror("零件参数格式有误", f"请检查数字格式:\n{exc}", parent=self)
            return False

    def save_and_finish(self) -> str:
        """校验并生成标准配置 CSV，触发主窗口自动预览后关闭向导对话框。"""
        if not self._save_form_to_current_part(strict=True):
            raise ValueError("当前选中零件存在无效参数，请检查后重试。")
        if not self.parts:
            raise ValueError("请至少导入 1 个 .cli 切片或添加 1 个矩形试样。")
        self.global_cfg = GlobalConfig(
            base_plate_x_mm=float(self.var_bp_x.get() or 100.0), base_plate_y_mm=float(self.var_bp_y.get() or 100.0),
            layer_thickness_um=[float(self.var_thick.get() or 30.0)], wait_after_layer_s=[float(self.var_wait_after.get() or 5.0)],
        )
        out_csv = serialize_project_csv(self.global_cfg, self.parts, self.var_csv_target.get().strip())
        if self._on_created is not None:
            self._on_created(out_csv, self.var_out_root.get().strip(), self.var_proj_name.get().strip())
        self.destroy()
        return out_csv

    def _on_finish_click(self) -> None:
        try:
            self.save_and_finish()
        except Exception as exc:
            if self.winfo_viewable():
                messagebox.showerror("配置保存失败", str(exc), parent=self)
