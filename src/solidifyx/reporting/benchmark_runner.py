"""SolidifyX v2.0 多策略对比评测（Benchmark）调度运行器模块。

说明：
    - 默认对比策略集合由 `DEFAULT_BENCHMARK_SCHEMES` 定义，采用语义直观的英文 Key：
      `BasicLine` / `IslandPartition` / `AdaptiveFull` / `AdaptiveCoreMerge`；
    - 通过 `LEGACY_SCHEME_ALIASES` 与 `resolve_scheme_name()` 兼容旧版名称
      （`Baseline` / `Scheme_A` / `Scheme_B` / `Scheme_B_HullCore`）。
"""

from __future__ import annotations

import csv
import gc
import os
import sys
import threading
import time
import tracemalloc
from dataclasses import asdict
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..config.csv_parser import parse_csv_config, serialize_project_csv
from ..utils.io_utils import atomic_write_csv_rows, atomic_write_json, validate_project_name
from .metrics import evaluate_compiled_project
from ..models import GlobalConfig, PartConfig
from ..utils.path_utils import resolve_path_against_csv
from ..engine.pipeline import compile_project_from_csv
from ..version_info import get_resource_root

# tracemalloc 为进程级全局状态，加互斥锁避免并发任务互相 reset_peak / stop
_TRACEMALLOC_LOCK = threading.Lock()

# 默认多策略对比清单（按优化复杂度递增排列）
DEFAULT_BENCHMARK_SCHEMES: Tuple[str, ...] = (
    "BasicLine",
    "IslandPartition",
    "AdaptiveFull",
    "AdaptiveCoreMerge",
)

# 各对比策略对应的编译开关矩阵（字符串 "0"/"1"/"2" 便于直接覆写 CSV 单元格）
_SCHEME_SWITCHES: Dict[str, Dict[str, str]] = {
    # 基础平行线扫基线：关闭所有自适应分区、分岛、路径优化与短线热控
    "BasicLine": dict(zone="0", island="0", mono="0", tsp="0", upwind="0", short="0", core="1"),
    # 棋盘格分区策略：开启棋盘格分岛 + 单调防跨孔 + TSP + 逆风排序（不做特征分区与短线热控）
    "IslandPartition": dict(zone="0", island="1", mono="1", tsp="1", upwind="1", short="0", core="1"),
    # 全自适应优化策略：开启特征自适应分区 + 单调拆区 + TSP + 逆风排序 + 短线热控
    "AdaptiveFull": dict(zone="1", island="0", mono="1", tsp="1", upwind="1", short="1", core="1"),
    # 全自适应 + 核心区隔层合并：在 AdaptiveFull 基础上每 2 层合并扫描一次核心区
    "AdaptiveCoreMerge": dict(zone="1", island="0", mono="1", tsp="1", upwind="1", short="1", core="2"),
}

# 历史策略名兼容映射（仅用于解析旧脚本/旧 API 请求）
LEGACY_SCHEME_ALIASES: Dict[str, str] = {
    "Baseline": "BasicLine",
    "Scheme_A": "IslandPartition",
    "Scheme_B": "AdaptiveFull",
    "Scheme_B_HullCore": "AdaptiveCoreMerge",
}


def resolve_scheme_name(scheme: str) -> str:
    """将对比策略名称（含历史别名）规范化为 `_SCHEME_SWITCHES` 中的标准 Key。"""
    raw = str(scheme or "").strip()
    canonical = LEGACY_SCHEME_ALIASES.get(raw, raw)
    if canonical not in _SCHEME_SWITCHES:
        raise ValueError(f"未知对比策略 '{scheme}'，支持: {sorted(_SCHEME_SWITCHES)}")
    return canonical


def _write_benchmark_csv(
    out_csv: str,
    entity_cli: str,
    support_cli: str,
    scheme: str,
) -> str:
    """为指定标准测试件与对比策略生成临时工艺 CSV 配置文件。"""
    canonical = resolve_scheme_name(scheme)
    sw = _SCHEME_SWITCHES[canonical]
    gcfg = GlobalConfig(base_plate_x_mm=120.0, base_plate_y_mm=120.0, visualize_max_dpi=120)
    part = PartConfig(
        part_id=1, geometry_source="cli", cli_file_path=os.path.abspath(entity_cli),
        support_cli_file_path=os.path.abspath(support_cli) if support_cli else "",
        coordinate_mode="keep_magics", power_hatch_w=140.0, scan_speed_hatch_mm_s=700.0,
        line_offset_hatch_mm=0.22, line_order_hatch=1, power_contour_w=110.0,
        scan_speed_contour_mm_s=550.0, beam_compensation_mm=0.04, contour_loops=1,
        contour_spacing_mm=0.08, contour_hatch_overlap_mm=0.02, thinwall_threshold_mm=0.35,
        min_skin_width_mm=0.18, island_size_mm=4.5, export_editable_vectors="all",
        switch_create_local_view=0, switch_adaptive_zoning=int(sw["zone"]),
        core_combine_layers=int(sw["core"]), switch_island_partition=int(sw["island"]),
        switch_monotone_decomp=int(sw["mono"]), switch_tsp_sort=int(sw["tsp"]),
        switch_upwind_sort=int(sw["upwind"]), switch_short_vec_control=int(sw["short"]),
    )
    return serialize_project_csv(gcfg, [part], out_csv)


def _clone_csv_with_scheme(src_csv: str, out_csv: str, scheme: str) -> str:
    """复制既有 CSV 并覆写策略开关行（保留用户原始多零件几何与核心工艺参数）。

    同时将相对路径格式的 CLI / 支撑 / 规则路径锚定为绝对路径，防止复制到临时
    `configs/` 子目录后相对引用失效。
    """
    canonical = resolve_scheme_name(scheme)
    switches = _SCHEME_SWITCHES[canonical]
    key_override = {
        "Switch_adaptive_zoning": switches["zone"],
        "Switch_island_partition": switches["island"],
        "Switch_monotone_decomp": switches["mono"],
        "Switch_tsp_sort": switches["tsp"],
        "Switch_upwind_sort": switches["upwind"],
        "Switch_short_vec_control": switches["short"],
        "Core_combine_layers": switches["core"],
        "Switch_create_local spatial view": "0",
        "Export_editable_vectors": "all",
    }

    try:
        with open(src_csv, "r", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.reader(f))
    except UnicodeDecodeError:
        with open(src_csv, "r", encoding="gb18030", newline="") as f:
            rows = list(csv.reader(f))

    valid_part_cols: List[int] = []
    for r in rows:
        if r and r[0].strip() == "Parts_No":
            valid_part_cols = [idx for idx in range(2, len(r)) if r[idx].strip()]
            break
    if not valid_part_cols:
        valid_part_cols = [2]

    seen_keys = set()
    n_cols = max((len(r) for r in rows), default=max(valid_part_cols) + 1)
    out_rows: List[List[str]] = []
    for r in rows:
        if not r:
            continue
        k = r[0].strip()
        seen_keys.add(k)
        new_r = list(r)
        if k in ("Cli_file_path", "Support_cli_file_path", "Override_rules_path"):
            for idx in range(2, len(new_r)):
                p = new_r[idx].strip().strip('"').strip("'").strip()
                if p:
                    new_r[idx] = resolve_path_against_csv(p, src_csv)
        if k in key_override:
            while len(new_r) < max(3, n_cols):
                new_r.append("")
            for idx in valid_part_cols:
                new_r[idx] = key_override[k]
        out_rows.append(new_r)

    for k, val in key_override.items():
        if k not in seen_keys:
            row = [k, "# Benchmark override"] + [""] * max(1, n_cols - 2)
            for idx in valid_part_cols:
                row[idx] = val
            out_rows.append(row)

    # 若原 CSV 为纯模式且本次基准开启自适应分区，对齐 Thinwall_strategy 防冲突
    row_by_key = {r[0].strip(): r for r in out_rows if r}
    pure_row = row_by_key.get("Pure_scan_mode")
    if switches["zone"] == "1" and pure_row is not None:
        tw_row = row_by_key.get("Thinwall_strategy")
        if tw_row is None:
            tw_row = ["Thinwall_strategy", "# Benchmark reconcile"] + [""] * max(1, n_cols - 2)
            out_rows.append(tw_row)
        while len(tw_row) < max(3, n_cols):
            tw_row.append("")
        for idx in valid_part_cols:
            if idx < len(pure_row):
                pm = pure_row[idx].split("#", 1)[0].strip().lower()
                if pm in ("full_spot", "spot_only"):
                    tw_row[idx] = "spot"
                elif pm in ("full_line", "line_only") and tw_row[idx].split("#", 1)[0].strip().lower() == "spot":
                    tw_row[idx] = "medial"

    return atomic_write_csv_rows(os.path.abspath(out_csv), out_rows)


def _discover_default_archetypes(repo_root: Optional[str] = None) -> List[Tuple[str, str, str]]:
    """定位或生成标准三构型数据集 `(name, entity_cli, support_cli)`（兼容 PyInstaller 打包）。"""
    root = repo_root or get_resource_root()
    samples_dir = os.path.join(root, "templates", "samples")
    expected = [
        ("PlanarTopology", os.path.join(samples_dir, "archetype1_planar_topology.cli"), ""),
        (
            "OverhangBracket",
            os.path.join(samples_dir, "archetype2_overhang_bracket.cli"),
            os.path.join(samples_dir, "archetype2_support.cli"),
        ),
        ("MultiIslandLattice", os.path.join(samples_dir, "archetype3_multi_island_lattice.cli"), ""),
    ]
    if not all(os.path.exists(ent) and (not sup or os.path.exists(sup)) for _, ent, sup in expected):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass and os.path.normcase(os.path.abspath(root)) == os.path.normcase(os.path.abspath(meipass)):
            raise FileNotFoundError(f"打包环境中缺少默认 Benchmark 样例 CLI，禁止向 _MEIPASS 写入: {samples_dir}")
        script_path = os.path.join(root, "scripts", "make_sample_cli.py")
        if os.path.exists(script_path):
            import importlib.util

            spec = importlib.util.spec_from_file_location("make_sample_cli", script_path)
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                gen_fn = getattr(mod, "generate_default_samples", None) or getattr(mod, "generate_all_samples", None)
                if gen_fn is not None:
                    gen_fn(samples_dir)
    missing = [p for _, ent, sup in expected for p in ((ent, sup) if sup else (ent,)) if not os.path.exists(p)]
    if missing:
        raise FileNotFoundError(f"未找到默认 Benchmark 样例 CLI (resource_root={root}): {missing}")
    return expected


def run_ablation_benchmark(
    output_dir: str,
    csv_path: Optional[str] = None,
    schemes: Sequence[str] = DEFAULT_BENCHMARK_SCHEMES,
) -> Dict[str, Any]:
    """执行跨测试件的多策略自动对比评测（BasicLine / IslandPartition / AdaptiveFull / AdaptiveCoreMerge）。

    返回包含 `output_dir`、`records`、`summary_csv`、`report_json` 与 `chart_path` 的汇总字典。
    """
    if not schemes:
        raise ValueError("schemes 不能为空，请至少选择一个对比策略。")
    canonical_schemes = list(dict.fromkeys(resolve_scheme_name(s) for s in schemes))
    abs_out = os.path.abspath(output_dir)
    cfg_dir = os.path.join(abs_out, "configs")
    runs_dir = os.path.join(abs_out, "runs")
    os.makedirs(cfg_dir, exist_ok=True)
    os.makedirs(runs_dir, exist_ok=True)

    tasks: List[Tuple[str, str, str]] = []
    if csv_path is not None:
        arch_name = validate_project_name(os.path.splitext(os.path.basename(csv_path))[0])
        tasks.append((arch_name, os.path.abspath(csv_path), "custom_csv"))
    else:
        tasks.extend(_discover_default_archetypes())

    # 序列化访问进程级 tracemalloc，防止并发对比评测任务互相重置峰值内存计数
    records: List[Dict[str, Any]] = []
    with _TRACEMALLOC_LOCK:
        was_tracing = tracemalloc.is_tracing()
        if not was_tracing:
            tracemalloc.start()

        try:
            for arch_name, src_path, src_kind in tasks:
                for sch in canonical_schemes:
                    run_csv = os.path.join(cfg_dir, f"{arch_name}_{sch}.csv")
                    if src_kind == "custom_csv":
                        _clone_csv_with_scheme(src_path, run_csv, sch)
                    else:
                        _write_benchmark_csv(run_csv, src_path, src_kind, sch)

                    _, parsed_parts = parse_csv_config(run_csv)
                    short_min = min((p.short_vec_min_len_mm for p in parsed_parts), default=0.05)
                    relax_t = min((p.thermal_relax_time_s for p in parsed_parts), default=0.002)
                    jump_v = max((p.jump_speed_estimate_mm_s for p in parsed_parts), default=2500.0)

                    gc.collect()
                    tracemalloc.reset_peak()
                    t0 = time.perf_counter()
                    res = compile_project_from_csv(
                        csv_path=run_csv,
                        output_root=runs_dir,
                        project_name=f"{arch_name}_{sch}",
                        allow_collision=True,
                    )
                    wall_s = time.perf_counter() - t0
                    _, peak_bytes = tracemalloc.get_traced_memory()
                    peak_mb = peak_bytes / (1024.0 * 1024.0)

                    m = evaluate_compiled_project(
                        project_dir=res["project_dir"],
                        scheme_name=sch,
                        archetype_name=arch_name,
                        wall_time_s=wall_s,
                        peak_memory_mb=peak_mb,
                        short_vec_min_len_mm=short_min,
                        thermal_relax_time_s=relax_t,
                        jump_speed_estimate_mm_s=jump_v,
                        save_outputs=True,
                    )
                    records.append(asdict(m))
        finally:
            if not was_tracing:
                tracemalloc.stop()

    summary_csv = os.path.join(abs_out, "benchmark_summary.csv")
    if records:
        cols = list(records[0].keys())
        atomic_write_csv_rows(
            summary_csv,
            [cols, *[[rec[c] for c in cols] for rec in records]],
        )

    report_json = os.path.join(abs_out, "benchmark_report.json")
    atomic_write_json(report_json, records)

    from .visualizer_ext import render_benchmark_comparison_chart

    chart_path = render_benchmark_comparison_chart(
        records,
        out_path=os.path.join(abs_out, "Benchmark_Ablation_Comparison.png"),
    )

    return {
        "output_dir": abs_out,
        "records": records,
        "summary_csv": summary_csv,
        "report_json": report_json,
        "chart_path": chart_path,
    }
