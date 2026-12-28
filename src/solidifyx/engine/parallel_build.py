"""Pass 2 分块多进程并行编译调度模块（严格零渲染/零 GUI 依赖，确定性输出）。"""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
import math
import os
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Sequence, Tuple

from .compiler import write_layer_txt
from .override_rules import OverrideRuleSet, apply_ruleset_to_layer
from .vector_io import export_layer_vectors_csv, summarize_layer_vectors
from ..config.config_validation import parse_layer_selection
from ..geometry.cli_loader import CliFileIndex, CliLayerSpan
from ..geometry.geometry_ops import SlidingSliceWindow
from ..models import GlobalConfig, PartConfig
from ..planner.adaptive_layer import plan_single_cli_layer, plan_single_rect_layer

LayerChunkResultItem = Tuple[int, int, Dict[str, Any], Optional[str]]


@dataclass(frozen=True)
class LayerChunkTask:
    """可跨进程 pickle 的单零件连续层编译任务块。"""

    part_cfg: PartConfig
    global_cfg: GlobalConfig
    layer_nums: Tuple[int, ...]
    export_layers: FrozenSet[int]
    laser1_dir: str
    edit_dir: str
    effective_thickness_um: Tuple[float, ...]
    local_shift_xy_mm: Tuple[float, float]
    entity_index: Optional[CliFileIndex]
    entity_spans: Optional[Dict[int, CliLayerSpan]]
    support_index: Optional[CliFileIndex]
    support_spans: Optional[Dict[int, CliLayerSpan]]
    override_ruleset: Optional[OverrideRuleSet]


def _execute_layer_chunk(task: LayerChunkTask) -> List[LayerChunkResultItem]:
    """在子进程（或受限环境顺序回退）内完成一个连续层块的规划、写盘与汇总。"""
    part = task.part_cfg
    pid = part.part_id
    gcfg = task.global_cfg
    ruleset = task.override_ruleset
    part_region_rules = ruleset.region_strategy_rules if ruleset is not None else ()

    entity_window = (
        SlidingSliceWindow(
            cli_index=task.entity_index,
            layer_spans=task.entity_spans or {},
            local_shift_xy_mm=task.local_shift_xy_mm,
            support_entity_ids=tuple(part.support_entity_ids),
        )
        if (part.geometry_source == "cli" and task.entity_index is not None)
        else None
    )
    support_window = (
        SlidingSliceWindow(
            cli_index=task.support_index,
            layer_spans=task.support_spans or {},
            local_shift_xy_mm=task.local_shift_xy_mm,
        )
        if (part.geometry_source == "cli" and task.support_index is not None)
        else None
    )

    results: List[LayerChunkResultItem] = []
    for layer_num in task.layer_nums:
        if part.geometry_source == "cli":
            assert entity_window is not None
            plan_res = plan_single_cli_layer(
                entity_window=entity_window,
                entity_spans=task.entity_spans or {},
                part_cfg=part,
                layer_num=layer_num,
                effective_thickness_um=task.effective_thickness_um,
                local_shift_xy_mm=task.local_shift_xy_mm,
                support_index=task.support_index,
                support_spans=task.support_spans,
                support_window=support_window,
                time_decimals=gcfg.time_decimal_places,
                collect_raw_snapshot=False,
                region_rules=part_region_rules,
            )
        else:
            plan_res = plan_single_rect_layer(
                part,
                layer_num,
                time_decimals=gcfg.time_decimal_places,
                collect_raw_snapshot=False,
                region_rules=part_region_rules,
            )

        layer_vectors = plan_res.vectors
        if ruleset is not None:
            apply_ruleset_to_layer(
                layer_vectors,
                part_id=pid,
                layer_num=layer_num,
                ruleset=ruleset,
                min_spot_dwell_s=part.min_spot_dwell_s,
                time_decimals=gcfg.time_decimal_places,
            )

        ordered_vecs = sorted(
            [v for v in layer_vectors if v.enabled],
            key=lambda item: (item.exec_order, item.vec_id),
        )
        active_txt_vectors = [v.with_applied_direction() for v in ordered_vecs]
        txt_path = os.path.join(task.laser1_dir, f"laser_1_part_{pid}_layer_{layer_num}.txt")
        write_layer_txt(
            txt_path,
            active_txt_vectors,
            global_cfg=gcfg,
            min_spot_dwell_s=part.min_spot_dwell_s,
            pure_scan_mode=part.pure_scan_mode,
            atomic=False,
        )
        summary_item = summarize_layer_vectors(pid, layer_num, layer_vectors, active_txt_vectors)
        exported_csv: Optional[str] = None
        if layer_num in task.export_layers:
            exported_csv = os.path.join(task.edit_dir, f"part_{pid}_layer_{layer_num}_vectors.csv")
            export_layer_vectors_csv(
                exported_csv,
                layer_vectors,
                time_decimals=gcfg.time_decimal_places,
                atomic=False,
            )
        results.append((pid, layer_num, summary_item, exported_csv))
    return results


def _slim_cli_index(idx: Optional[CliFileIndex]) -> Optional[CliFileIndex]:
    """剥离 Pass 2 用不到的 XY 投影轮廓与完整层表，减小跨进程 pickle 负载。"""
    if idx is None:
        return None
    return CliFileIndex(file_path=idx.file_path, is_binary=idx.is_binary, units_mm=idx.units_mm)


def estimate_pass2_work_units(
    part_configs: Sequence[PartConfig],
    placements: Sequence[Any],
) -> float:
    """基于 Pass 1 投影面积、扫描密度、层数与算法开关估算 Pass 2 计算量。"""
    total = 0.0
    for part, pl in zip(part_configs, placements):
        n_layers = max(0, int(pl.layer_end) - int(pl.layer_start) + 1)
        if n_layers <= 0:
            continue
        fp = getattr(pl, "global_footprint", None)
        area = float(fp.area) if (fp is not None and not fp.is_empty) else 0.0
        if area <= 0.0:
            total += n_layers * 50.0
            continue
        if part.pure_scan_mode == "full_spot" or part.melt_strategy in (2, 3):
            sx = max(float(part.spot_offset_x_mm), 0.01)
            sy = max(float(part.spot_offset_y_mm), 0.01)
            per_layer = area / (sx * sy)
        else:
            hatch = max(float(part.line_offset_hatch_mm), 0.01)
            span = min(max(math.sqrt(area), 1.0), max(float(part.island_size_mm), 5.0))
            per_layer = area / (hatch * span)
        complexity = (
            1.0
            + (0.35 if part.switch_adaptive_zoning == 1 else 0.0)
            + (0.25 if part.switch_monotone_decomp == 1 else 0.0)
            + (0.20 if part.switch_tsp_sort == 1 else 0.0)
        )
        total += n_layers * max(per_layer, 30.0) * complexity
    return total


def resolve_effective_workers(
    requested: Optional[int],
    total_layer_tasks: int,
    generate_visuals: bool,
    *,
    estimated_work_units: Optional[float] = None,
    is_windows: Optional[bool] = None,
) -> int:
    """决定本次 Pass 2 编译使用的进程数（1 表示单进程串行）。"""
    if generate_visuals or total_layer_tasks < 2:
        return 1
    cpu_cnt = os.cpu_count() or 1
    if requested is not None:
        req_int = max(1, int(requested))
        if os.name == "nt":
            req_int = min(req_int, 61)
        return min(req_int, total_layer_tasks) if req_int >= 2 else 1

    win = (os.name == "nt") if is_windows is None else bool(is_windows)
    if cpu_cnt < 2 or total_layer_tasks < 16:
        return 1
    max_by_layers = max(1, total_layer_tasks // 4)
    if win:
        if estimated_work_units is not None:
            if estimated_work_units < 80_000.0:
                return 1
            if estimated_work_units < 180_000.0:
                target = 4
            elif estimated_work_units < 320_000.0:
                target = 6
            else:
                target = 8
        else:
            if total_layer_tasks < 80:
                return 1
            target = 4 if total_layer_tasks < 160 else 8
    else:
        if estimated_work_units is not None:
            if estimated_work_units < 25_000.0:
                return 1
            target = 4 if estimated_work_units < 120_000.0 else 8
        else:
            if total_layer_tasks < 24:
                return 1
            target = 8
    eff = min(cpu_cnt, target, max_by_layers)
    return eff if eff >= 2 else 1


def build_and_run_parallel_pass2(
    *,
    eff_part_configs: Sequence[PartConfig],
    placements: Sequence[Any],
    global_cfg: GlobalConfig,
    eff_thick: Sequence[float],
    entity_indices: Dict[int, CliFileIndex],
    support_indices: Dict[int, CliFileIndex],
    entity_layer_maps: Dict[int, Dict[int, CliLayerSpan]],
    support_layer_maps: Dict[int, Dict[int, CliLayerSpan]],
    rulesets_by_pid: Dict[int, Optional[OverrideRuleSet]],
    laser1_dir: str,
    edit_dir: str,
    force_export_all_vectors: bool,
    max_workers: int,
    total_layer_tasks: int,
    on_layer_done: Optional[Callable[[int, int, int, int, int], None]] = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """按连续层块分发至进程池执行 Pass 2 并按 `(part_id, layer_num)` 确定性归并。"""
    chunk_size = max(2, min(32, math.ceil(total_layer_tasks / (max_workers * 2))))
    eff_thick_tuple = tuple(eff_thick)
    tasks: List[LayerChunkTask] = []
    has_exports = False

    for part, placement in zip(eff_part_configs, placements):
        pid = part.part_id
        export_set = frozenset(
            range(placement.layer_start, placement.layer_end + 1)
            if force_export_all_vectors
            else parse_layer_selection(part.export_editable_vectors, placement.layer_start, placement.layer_end)
        )
        if export_set:
            has_exports = True
        all_layers = list(range(placement.layer_start, placement.layer_end + 1))
        for start_i in range(0, len(all_layers), chunk_size):
            tasks.append(
                LayerChunkTask(
                    part_cfg=part,
                    global_cfg=global_cfg,
                    layer_nums=tuple(all_layers[start_i : start_i + chunk_size]),
                    export_layers=export_set,
                    laser1_dir=laser1_dir,
                    edit_dir=edit_dir,
                    effective_thickness_um=eff_thick_tuple,
                    local_shift_xy_mm=placement.local_shift_xy_mm,
                    entity_index=_slim_cli_index(entity_indices.get(pid)),
                    entity_spans=entity_layer_maps.get(pid),
                    support_index=_slim_cli_index(support_indices.get(pid)),
                    support_spans=support_layer_maps.get(pid),
                    override_ruleset=rulesets_by_pid.get(pid),
                )
            )

    if has_exports:
        os.makedirs(edit_dir, exist_ok=True)

    collected: List[LayerChunkResultItem] = []
    done_count = 0

    def _consume_chunk(items: List[LayerChunkResultItem]) -> None:
        nonlocal done_count
        collected.extend(items)
        for pid, lyr, summary, _ in items:
            done_count += 1
            if on_layer_done is not None:
                on_layer_done(pid, lyr, done_count, total_layer_tasks, int(summary["active_vectors"]))

    if len(tasks) <= 1:
        for t in tasks:
            _consume_chunk(_execute_layer_chunk(t))
    else:
        pool: Optional[ProcessPoolExecutor] = None
        futs = []
        fallback_serial = False
        try:
            pool = ProcessPoolExecutor(max_workers=min(max_workers, len(tasks)))
            futs = [pool.submit(_execute_layer_chunk, t) for t in tasks]
        except (PermissionError, OSError):
            # 仅在进程池创建/首次提交受限时回退顺序执行，不吞掉运行期 worker I/O 错误
            if pool is not None:
                pool.shutdown(wait=False, cancel_futures=True)
            pool = None
            fallback_serial = True

        if fallback_serial:
            for t in tasks:
                _consume_chunk(_execute_layer_chunk(t))
        else:
            assert pool is not None
            try:
                for fut in as_completed(futs):
                    _consume_chunk(fut.result())
            except BaseException:
                pool.shutdown(wait=True, cancel_futures=True)
                raise
            else:
                pool.shutdown(wait=True)

    collected.sort(key=lambda item: (item[0], item[1]))
    layer_summaries = [item[2] for item in collected]
    exported_csvs = [item[3] for item in collected if item[3] is not None]
    return layer_summaries, exported_csvs
