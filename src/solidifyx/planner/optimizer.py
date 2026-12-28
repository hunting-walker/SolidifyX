"""逆风向 TSP 空跳路径优化与逐向量热输入动态调控模块。

功能职责：
    1. `compute_total_jump_distance_mm`: 精确统计单层非出光振镜空跳总距离（mm）；
    2. `optimize_scan_path`: 按 `(zone, island_id, round_id)` 将轨迹聚合成扫描块（ScanBlock），
       支持：
       - **逆风向带分层排序（`Switch_upwind_sort`）**：沿保护气流方向从下风向到上风向推进，
         降低上游激光飞溅落入待熔区域污染粉床的概率；
       - **轻量 TSP 排序（`Switch_tsp_sort`）**：带内采用最近邻构造 + 有界 2-opt 局部交换；
       - **4 状态动态规划（4-State DP）**：对每个蛇形块评估 4 种入口/翻转组合，联合最小化
         块内步进跳与块间空跳总里程；
    3. `apply_short_vector_and_thermal_control`: 紧扣湖大 8 列分列精度协议实施逐向量调控：
       - **极短向量安全过滤与等能量点熔转换（`L < L_min`）**；
       - **短向量功率线性平滑衰减（`L_min <= L < L_crit`）**；
       - **局部回转冷却时间补偿（在第 8 列 `after_wait` 追加微秒级等待延迟）**。

坐标系约定：
    全部向量均处于零件局部坐标系（mm）。
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Set, Tuple

import numpy as np

from ..models import PartConfig, ScanVector
from .thermal_control import apply_short_vector_and_thermal_control


def compute_total_jump_distance_mm(vectors: Sequence[ScanVector]) -> float:
    """计算给定扫描向量序列在开启状态下的非出光空跳总距离（单位：mm）。"""
    active = [v for v in vectors if v.enabled]
    if len(active) < 2:
        return 0.0
    total = 0.0
    _, _, prev_ex, prev_ey = active[0].effective_endpoints()
    for v in active[1:]:
        sx, sy, ex, ey = v.effective_endpoints()
        total += math.hypot(sx - prev_ex, sy - prev_ey)
        prev_ex, prev_ey = ex, ey
    return total


def _block_internal_jump(vecs: Sequence[ScanVector]) -> float:
    """计算单个扫描块内部相邻向量之间的空跳总和（mm）。"""
    if len(vecs) < 2:
        return 0.0
    total = 0.0
    _, _, px, py = vecs[0].effective_endpoints()
    for v in vecs[1:]:
        sx, sy, ex, ey = v.effective_endpoints()
        total += math.hypot(sx - px, sy - py)
        px, py = ex, ey
    return total


def _flip_vec_endpoints(v: ScanVector) -> ScanVector:
    """返回起终点对调后的副本，保留全部工艺参数与元数据。"""
    c = copy.copy(v)
    if not c.is_spot:
        c.x1, c.y1, c.x2, c.y2 = v.x2, v.y2, v.x1, v.y1
    return c


@dataclass
class _ScanBlock:
    """用于空跳优化的基本连续扫描单元，预先构建 4 种有效进出方向状态。"""

    zone: str
    island_id: int
    round_id: int
    centroid_xy: Tuple[float, float]
    states: List[List[ScanVector]]
    state_starts: List[Tuple[float, float]]
    state_ends: List[Tuple[float, float]]
    state_internal_jumps: List[float]

    @classmethod
    def from_vectors(
        cls,
        vecs: List[ScanVector],
        lock_sequence: bool = False,
        lock_row_order: bool = False,
        round_id: Optional[int] = None,
    ) -> "_ScanBlock":
        first = vecs[0]
        xs = [v.x1 for v in vecs] + [v.x2 for v in vecs]
        ys = [v.y1 for v in vecs] + [v.y2 for v in vecs]
        cx = sum(xs) / len(xs)
        cy = sum(ys) / len(ys)

        # 构造 4 种块内遍历状态（锁序/锁行方向时复用共享引用，避免无意义拷贝与重复计算）
        s0 = [copy.copy(v) for v in vecs]
        if lock_sequence:
            states = [s0, s0, s0, s0]
        elif lock_row_order:
            s2 = [_flip_vec_endpoints(v) for v in vecs]
            states = [s0, s2, s0, s2]
        else:
            s1 = [_flip_vec_endpoints(v) for v in reversed(vecs)]
            s2 = [_flip_vec_endpoints(v) for v in vecs]
            s3 = [copy.copy(v) for v in reversed(vecs)]
            states = [s0, s1, s2, s3]

        starts: List[Tuple[float, float]] = []
        ends: List[Tuple[float, float]] = []
        internals: List[float] = []
        internal_cache: Dict[int, float] = {}
        for st in states:
            sx, sy, _, _ = st[0].effective_endpoints()
            _, _, ex, ey = st[-1].effective_endpoints()
            starts.append((sx, sy))
            ends.append((ex, ey))
            st_id = id(st)
            ij = internal_cache.get(st_id)
            if ij is None:
                ij = _block_internal_jump(st)
                internal_cache[st_id] = ij
            internals.append(ij)

        return cls(
            zone=first.zone,
            island_id=first.island_id,
            round_id=first.round_id if round_id is None else round_id,
            centroid_xy=(cx, cy),
            states=states,
            state_starts=starts,
            state_ends=ends,
            state_internal_jumps=internals,
        )


def _build_block_dist_matrix(blocks: List[_ScanBlock]) -> List[List[float]]:
    """分块向量化预计算所有扫描块之间的最小起止空跳矩阵 `dist_mat[a][b]`。"""
    m = len(blocks)
    ends = np.asarray([b.state_ends for b in blocks], dtype=np.float64)
    starts = np.asarray([b.state_starts for b in blocks], dtype=np.float64)
    dist_mat = np.empty((m, m), dtype=np.float64)
    chunk = 128
    for r0 in range(0, m, chunk):
        r1 = min(r0 + chunk, m)
        diff = ends[r0:r1, None, :, None, :] - starts[None, :, None, :, :]
        dist_mat[r0:r1, :] = np.hypot(diff[..., 0], diff[..., 1]).min(axis=(2, 3))
    return dist_mat.tolist()


def _tsp_order_band(
    blocks: List[_ScanBlock],
    prev_anchor_xy: Optional[Tuple[float, float]],
) -> List[_ScanBlock]:
    """对单个气流带内的扫描块执行最近邻贪心构造 + O(m²) 前缀和加速有界 2-opt 局部交换。"""
    m = len(blocks)
    if m <= 1:
        return blocks

    # 1) 最近邻贪心：尽量紧接上一带终点起扫
    remaining = list(range(m))
    order: List[int] = []
    curr_xy = prev_anchor_xy

    while remaining:
        if curr_xy is None:
            pick_idx = remaining.pop(0)
            curr_xy = blocks[pick_idx].state_ends[0]
        else:
            best_idx = remaining[0]
            best_state = 0
            best_d = float("inf")
            cx, cy = curr_xy
            for idx in remaining:
                for s_idx, pt in enumerate(blocks[idx].state_starts):
                    d = math.hypot(pt[0] - cx, pt[1] - cy)
                    if d < best_d:
                        best_d = d
                        best_idx = idx
                        best_state = s_idx
            remaining.remove(best_idx)
            pick_idx = best_idx
            curr_xy = blocks[pick_idx].state_ends[best_state]
        order.append(pick_idx)

    if m <= 3:
        return [blocks[i] for i in order]

    # 2) O(m²) 非对称前缀和加速 2-opt（数学上与整段有向边重算 100% 等价）
    dist_mat = _build_block_dist_matrix(blocks)
    fwd_pref = [0.0] * m
    rev_pref = [0.0] * m

    def _refresh_prefixes() -> None:
        """重建正向/反向累计空跳前缀和数组，支持 O(1) 评估 2-opt 翻转代价。"""
        acc_f = 0.0
        acc_r = 0.0
        for k in range(m - 1):
            u, v = order[k], order[k + 1]
            acc_f += dist_mat[u][v]
            acc_r += dist_mat[v][u]
            fwd_pref[k + 1] = acc_f
            rev_pref[k + 1] = acc_r

    _refresh_prefixes()
    max_iters = 50
    max_span = 120 if m > 280 else m
    for _ in range(max_iters):
        improved = False
        for i in range(1, m - 1):
            j_limit = min(m, i + max_span + 1)
            prev_node = order[i - 1]
            for j in range(i + 1, j_limit):
                oi, oj = order[i], order[j]
                tail_curr = dist_mat[oj][order[j + 1]] if j + 1 < m else 0.0
                tail_new = dist_mat[oi][order[j + 1]] if j + 1 < m else 0.0
                curr_cost = dist_mat[prev_node][oi] + (fwd_pref[j] - fwd_pref[i]) + tail_curr
                new_cost = dist_mat[prev_node][oj] + (rev_pref[j] - rev_pref[i]) + tail_new
                if new_cost + 1e-6 < curr_cost:
                    order[i : j + 1] = reversed(order[i : j + 1])
                    _refresh_prefixes()
                    improved = True
        if not improved:
            break

    return [blocks[i] for i in order]


def _dp_select_4state_orientations(ordered_blocks: List[_ScanBlock]) -> List[ScanVector]:
    """通过 4 状态动态规划确定每块的最佳入口与扫描方向，联合最小化块内+块间空跳。"""
    n = len(ordered_blocks)
    if n == 0:
        return []

    dp_cost = [[0.0] * 4 for _ in range(n)]
    dp_prev = [[-1] * 4 for _ in range(n)]

    for s in range(4):
        dp_cost[0][s] = ordered_blocks[0].state_internal_jumps[s]

    for i in range(1, n):
        b_prev = ordered_blocks[i - 1]
        b_curr = ordered_blocks[i]
        for s_curr in range(4):
            sx, sy = b_curr.state_starts[s_curr]
            best_val = float("inf")
            best_p = 0
            for s_prev in range(4):
                ex, ey = b_prev.state_ends[s_prev]
                jump_cost = math.hypot(sx - ex, sy - ey)
                cand = dp_cost[i - 1][s_prev] + jump_cost + b_curr.state_internal_jumps[s_curr]
                if cand < best_val:
                    best_val = cand
                    best_p = s_prev
            dp_cost[i][s_curr] = best_val
            dp_prev[i][s_curr] = best_p

    best_last_s = min(range(4), key=lambda s: dp_cost[n - 1][s])
    chosen_states = [0] * n
    curr_s = best_last_s
    for i in range(n - 1, -1, -1):
        chosen_states[i] = curr_s
        curr_s = dp_prev[i][curr_s]

    out: List[ScanVector] = []
    for blk, st_idx in zip(ordered_blocks, chosen_states):
        out.extend(blk.states[st_idx])
    return out


def _zone_effective_strategy(zone: str, part_cfg: PartConfig) -> int:
    """获取指定特征分区的有效熔融策略号（1..5）。"""
    if zone == "thinwall":
        return 2 if part_cfg.thinwall_strategy == "spot" else 1
    if zone == "downskin" and part_cfg.downskin_strategy != 0:
        return part_cfg.downskin_strategy
    if zone == "upskin" and part_cfg.upskin_strategy != 0:
        return part_cfg.upskin_strategy
    return part_cfg.melt_strategy


def optimize_scan_path(
    vectors: Sequence[ScanVector],
    part_cfg: PartConfig,
    force_lock_sequence: bool = False,
) -> List[ScanVector]:
    """对单层填充与薄壁向量执行逆风带分层、TSP 区域排序与 4 状态方向优化。

    参数：
        vectors: 待优化的内部填充与薄壁 `ScanVector` 序列。
        part_cfg: 单零件工艺配置。

    返回：
        重排与定向后的 `ScanVector` 列表（保持每个块的工艺属性不变）。
    """
    active = [copy.copy(v) for v in vectors if v.enabled]
    if len(active) <= 1:
        return active

    if part_cfg.switch_upwind_sort != 1 and part_cfg.switch_tsp_sort != 1:
        return active

    # 按 (zone, island_id, eff_round) 聚合连续扫描块；回形线整岛锁序聚合，不按 round_id 拆散
    distinct_line_rounds = {
        v.round_id
        for v in active
        if not v.is_spot and v.round_id > 0 and _zone_effective_strategy(v.zone, part_cfg) not in (4, 5)
    }
    distinct_spot_rounds = {
        v.round_id for v in active if v.is_spot and v.round_id > 0
    }
    multi_round_line = len(distinct_line_rounds) > 1
    multi_round_spot = len(distinct_spot_rounds) > 1

    blocks: List[_ScanBlock] = []
    grouped: Dict[Tuple[str, int, int, bool], List[ScanVector]] = {}
    group_order: List[Tuple[str, int, int, bool]] = []
    for v in active:
        z_strat = _zone_effective_strategy(v.zone, part_cfg)
        is_spiral = (not v.is_spot) and (z_strat in (4, 5))
        eff_round = 0 if is_spiral else v.round_id
        key = (v.zone, v.island_id, eff_round, v.is_spot)
        if key not in grouped:
            grouped[key] = []
            group_order.append(key)
        grouped[key].append(v)

    for key in group_order:
        grp = grouped[key]
        z_strat = _zone_effective_strategy(key[0], part_cfg)
        is_spiral = force_lock_sequence or ((not grp[0].is_spot) and (z_strat in (4, 5)))
        first_bw, first_aw = grp[0].before_wait_s, grp[0].after_wait_s
        has_asym_wait = any(
            abs(v.before_wait_s - first_bw) > 1e-9 or abs(v.after_wait_s - first_aw) > 1e-9
            for v in grp[1:]
        )
        lock_spot = grp[0].is_spot and (multi_round_spot or has_asym_wait)
        lock_line = (not grp[0].is_spot) and (is_spiral or has_asym_wait)
        blocks.append(
            _ScanBlock.from_vectors(
                grp,
                lock_sequence=(lock_line or lock_spot),
                lock_row_order=(multi_round_line and not grp[0].is_spot and not lock_line),
                round_id=key[2],
            )
        )

    if not blocks:
        return active

    def _order_band_group(
        sub_blocks: List[_ScanBlock], start_anchor: Optional[Tuple[float, float]]
    ) -> List[_ScanBlock]:
        if part_cfg.switch_upwind_sort == 1 and len(sub_blocks) > 1:
            rad = math.radians(part_cfg.gas_flow_angle_deg)
            gx, gy = math.cos(rad), math.sin(rad)
            projs = [gx * b.centroid_xy[0] + gy * b.centroid_xy[1] for b in sub_blocks]
            proj_by_id = {id(blk): proj for blk, proj in zip(sub_blocks, projs)}
            max_p, min_p = max(projs), min(projs)
            band_width = max(part_cfg.island_size_mm, 3.0)
            banded: Dict[int, List[_ScanBlock]] = {}
            for blk, proj in zip(sub_blocks, projs):
                band_idx = int(math.floor((max_p - proj) / band_width)) if max_p > min_p else 0
                banded.setdefault(band_idx, []).append(blk)

            res_blocks: List[_ScanBlock] = []
            band_anchor = start_anchor
            for b_idx in sorted(banded.keys()):
                band_list = banded[b_idx]
                if part_cfg.switch_tsp_sort == 1:
                    band_list = _tsp_order_band(band_list, band_anchor)
                else:
                    band_list = sorted(band_list, key=lambda b: -proj_by_id[id(b)])
                res_blocks.extend(band_list)
                band_anchor = res_blocks[-1].state_ends[0]
            return res_blocks
        return _tsp_order_band(sub_blocks, start_anchor) if part_cfg.switch_tsp_sort == 1 else sub_blocks

    # 多轮隔行线扫 / 多轮点熔严格锁死各 zone 内的 round_id 轮次先后；开启逆风时按全局轮次融合排序
    if multi_round_line or multi_round_spot:
        ordered_blocks: List[_ScanBlock] = []
        anchor: Optional[Tuple[float, float]] = None
        zone_distinct_rounds: Dict[str, Set[int]] = {}
        for blk in blocks:
            if blk.round_id > 0:
                zone_distinct_rounds.setdefault(blk.zone, set()).add(blk.round_id)

        def _transfer_zone_round_waits(orig_bucket: List[_ScanBlock], sub_ordered: List[_ScanBlock]) -> None:
            """同分区多轮重排后，将原末块上的 `wait_after_round_s` 迁移至新的真实末块。"""
            w = part_cfg.wait_after_round_s
            if w <= 0.0 or len(sub_ordered) <= 1:
                return
            zones_in_bucket = {b.zone for b in orig_bucket if b.round_id > 0}
            for z in zones_in_bucket:
                if len(zone_distinct_rounds.get(z, ())) <= 1:
                    continue
                orig_z = [b for b in orig_bucket if b.zone == z and b.round_id > 0]
                new_z = [b for b in sub_ordered if b.zone == z and b.round_id > 0]
                if (
                    len(new_z) > 1
                    and new_z[-1] is not orig_z[-1]
                    and orig_z[-1].states
                    and orig_z[-1].states[0]
                    and orig_z[-1].states[0][-1].after_wait_s >= w - 1e-9
                    and new_z[-1].states
                    and new_z[-1].states[0]
                    and new_z[-1].states[0][-1].after_wait_s < part_cfg.wait_after_melt_s + w - 1e-9
                ):
                    seen_orig: Set[int] = set()
                    for st in orig_z[-1].states:
                        if st and id(st) not in seen_orig:
                            seen_orig.add(id(st))
                            if st[-1].after_wait_s >= w - 1e-9:
                                st[-1].after_wait_s = max(0.0, st[-1].after_wait_s - w)
                    seen_new: Set[int] = set()
                    for st in new_z[-1].states:
                        if st and id(st) not in seen_new:
                            seen_new.add(id(st))
                            st[-1].after_wait_s += w

        if part_cfg.switch_upwind_sort == 1:
            global_buckets: Dict[int, List[_ScanBlock]] = {}
            for blk in blocks:
                g_round = 1 if blk.round_id <= 0 else blk.round_id
                global_buckets.setdefault(g_round, []).append(blk)
            for g_round in sorted(global_buckets.keys()):
                orig_bucket = global_buckets[g_round]
                sub_ordered = _order_band_group(orig_bucket, anchor)
                _transfer_zone_round_waits(orig_bucket, sub_ordered)
                ordered_blocks.extend(sub_ordered)
                if sub_ordered:
                    anchor = sub_ordered[-1].state_ends[0]
        else:
            non_round_blocks = [b for b in blocks if b.round_id <= 0]
            if non_round_blocks:
                sub_non = _order_band_group(non_round_blocks, anchor)
                ordered_blocks.extend(sub_non)
                anchor = sub_non[-1].state_ends[0]

            round_buckets: Dict[Tuple[str, int], List[_ScanBlock]] = {}
            zone_first_idx: Dict[str, int] = {}
            for blk in blocks:
                if blk.round_id <= 0:
                    continue
                if blk.zone not in zone_first_idx:
                    zone_first_idx[blk.zone] = len(zone_first_idx)
                rkey = (blk.zone, blk.round_id)
                round_buckets.setdefault(rkey, []).append(blk)

            round_order = sorted(round_buckets.keys(), key=lambda rk: (zone_first_idx[rk[0]], rk[1]))
            for rkey in round_order:
                orig_bucket = round_buckets[rkey]
                sub_ordered = _order_band_group(orig_bucket, anchor)
                _transfer_zone_round_waits(orig_bucket, sub_ordered)
                ordered_blocks.extend(sub_ordered)
                if sub_ordered:
                    anchor = sub_ordered[-1].state_ends[0]
    else:
        ordered_blocks = _order_band_group(blocks, None)

    # 2) 若开启 TSP，利用 4 状态 DP 对所有有序块联合精选最佳起止方向
    if part_cfg.switch_tsp_sort == 1:
        return _dp_select_4state_orientations(ordered_blocks)

    out: List[ScanVector] = []
    for blk in ordered_blocks:
        out.extend(blk.states[0])
    return out


__all__ = [
    "apply_short_vector_and_thermal_control",
    "compute_total_jump_distance_mm",
    "optimize_scan_path",
]
