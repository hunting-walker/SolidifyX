"""SolidifyX v2.0 短向量热调控与协议防呆安全过滤模块。"""

from __future__ import annotations

from collections import deque
import copy
import math
from typing import Deque, List, Sequence, Tuple

import numpy as np
from scipy.spatial import cKDTree

from ..utils.io_utils import ceil_to_decimals
from ..models import DEFAULT_TIME_DECIMALS, SUSPICIOUS_DWELL_MAX_S, PartConfig, ScanVector


def _point_to_seg_dist(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
    """计算二维点 `(px, py)` 到线段 `(x1, y1)-(x2, y2)` 的最短欧氏距离。"""
    dx, dy = x2 - x1, y2 - y1
    l2 = dx * dx + dy * dy
    if l2 <= 1e-12:
        return math.hypot(px - x1, py - y1)
    t = min(1.0, max(0.0, ((px - x1) * dx + (py - y1) * dy) / l2))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def _segment_dist_mm(
    ax1: float, ay1: float, ax2: float, ay2: float,
    bx1: float, by1: float, bx2: float, by2: float,
    cutoff: float,
) -> float:
    """计算两二维线段最短欧氏距离（带包围盒快速剪枝与交叉零距判定）。"""
    if (
        max(ax1, ax2) + cutoff < min(bx1, bx2)
        or max(bx1, bx2) + cutoff < min(ax1, ax2)
        or max(ay1, ay2) + cutoff < min(by1, by2)
        or max(by1, by2) + cutoff < min(ay1, ay2)
    ):
        return cutoff + 1.0

    def _orient(px: float, py: float, qx: float, qy: float, rx: float, ry: float) -> float:
        """二维叉积方向判定：正/负分别表示左转/右转，用于快速线段相交测试。"""
        return (qx - px) * (ry - py) - (qy - py) * (rx - px)

    o1 = _orient(ax1, ay1, ax2, ay2, bx1, by1)
    o2 = _orient(ax1, ay1, ax2, ay2, bx2, by2)
    o3 = _orient(bx1, by1, bx2, by2, ax1, ay1)
    o4 = _orient(bx1, by1, bx2, by2, ax2, ay2)
    if (o1 * o2 < 0.0) and (o3 * o4 < 0.0):
        return 0.0

    return min(
        _point_to_seg_dist(ax1, ay1, bx1, by1, bx2, by2),
        _point_to_seg_dist(ax2, ay2, bx1, by1, bx2, by2),
        _point_to_seg_dist(bx1, by1, ax1, ay1, ax2, ay2),
        _point_to_seg_dist(bx2, by2, ax1, ay1, ax2, ay2),
    )


def apply_short_vector_and_thermal_control(
    vectors: Sequence[ScanVector],
    part_cfg: PartConfig,
    time_decimals: int = DEFAULT_TIME_DECIMALS,
) -> List[ScanVector]:
    """实施逐向量短线过滤/等能量点熔转换、短线功率衰减与局部回转冷却等待补偿。

    参数：
        vectors: 经路径排序后的单层 `ScanVector` 序列。
        part_cfg: 单零件工艺配置。
        time_decimals: 时间字段小数精度（用于兜底点熔驻留时间不低于时间分辨率）。

    返回：
        完成能量与等待调控、100% 满足 0.001 mm 协议防呆约束的 `ScanVector` 列表。
    """
    active = [copy.copy(v) for v in vectors if v.enabled]
    if not active:
        return []

    l_min = max(part_cfg.short_vec_min_len_mm, 0.0)
    l_crit = max(part_cfg.short_vec_crit_len_mm, l_min)
    alpha_min = min(max(part_cfg.short_vec_min_power_ratio, 0.05), 1.0)
    td = max(0, int(time_decimals))
    min_dwell = ceil_to_decimals(
        max(part_cfg.min_spot_dwell_s, 10.0 ** (-td), 1e-6),
        td,
    )

    # 关闭调控时，仅执行最底线的 0.001 mm 量化坍缩保护
    if part_cfg.switch_short_vec_control != 1:
        safe: List[ScanVector] = []
        for v in active:
            if not v.is_spot:
                rx1, ry1, rx2, ry2 = v.quantized_endpoints()
                if rx1 == rx2 and ry1 == ry2:
                    continue
            safe.append(v)
        return safe

    # 构造中点 KDTree，用于 O(log N) 判定极短向量是否位于孤立尖角末端
    mids = np.asarray(
        [[0.5 * (v.x1 + v.x2), 0.5 * (v.y1 + v.y2)] for v in active], dtype=np.float64
    )
    tree = cKDTree(mids) if len(active) > 1 else None
    iso_thresh = 0.75 * max(part_cfg.line_offset_hatch_mm, 0.05)

    regulated: List[ScanVector] = []
    for idx, v in enumerate(active):
        if v.is_spot:
            regulated.append(v)
            continue

        rx1, ry1, rx2, ry2 = v.quantized_endpoints()
        collapsed = (rx1 == rx2 and ry1 == ry2)
        seg_len = v.length_mm

        # 规则 A：低于 L_min 或量化重合的极短线段 -> 严格全线扫直接滤除；否则孤立尖角等能量转为定点点熔
        if seg_len < l_min or collapsed:
            if part_cfg.pure_scan_mode == "full_line":
                excess_wait = v.after_wait_s - part_cfg.wait_after_melt_s
                if excess_wait > 1e-9:
                    for prev_v in reversed(regulated):
                        if prev_v.zone == v.zone and prev_v.round_id == v.round_id and prev_v.island_id == v.island_id:
                            prev_v.after_wait_s += excess_wait
                            break
                continue
            if tree is not None:
                dists, _ = tree.query(mids[idx], k=2)
                nbr_dist = float(dists[1])
            else:
                nbr_dist = float("inf")

            if nbr_dist > iso_thresh:
                t_raw = max(seg_len, 0.001) / max(v.speed_or_dwell, 1e-6)
                t_dwell = ceil_to_decimals(max(t_raw, min_dwell), td)
                p_spot = v.power_w * (t_raw / t_dwell)
                if p_spot >= 5.0 and t_dwell <= SUSPICIOUS_DWELL_MAX_S:
                    mx, my = float(mids[idx, 0]), float(mids[idx, 1])
                    v.x1, v.y1, v.x2, v.y2 = mx, my, mx, my
                    v.power_w = p_spot
                    v.speed_or_dwell = t_dwell
                    v.is_spot = True
                    regulated.append(v)
                    continue
            excess_wait = v.after_wait_s - part_cfg.wait_after_melt_s
            if excess_wait > 1e-9:
                for prev_v in reversed(regulated):
                    if prev_v.zone == v.zone and prev_v.round_id == v.round_id and prev_v.island_id == v.island_id:
                        prev_v.after_wait_s += excess_wait
                        break
            continue

        # 规则 B：L_min <= L < L_crit 的短扫描线按线性映射平滑降功，防止频繁折返过烧
        if v.zone in ("core", "downskin", "upskin") and seg_len < l_crit and l_crit > l_min + 1e-9:
            ratio = alpha_min + (1.0 - alpha_min) * ((seg_len - l_min) / (l_crit - l_min))
            v.power_w = v.power_w * ratio

        regulated.append(v)

    # 规则 C：二维时空热历史弛豫补偿（同时覆盖紧邻回转、同向平行短扫道与非紧邻近距重访）
    jump_thresh = 3.0 * max(part_cfg.line_offset_hatch_mm, 0.1)
    heat_radius = 2.2 * max(part_cfg.line_offset_hatch_mm, 0.08)
    co_hop_min = max(0.4 * part_cfg.line_offset_hatch_mm, 0.025)
    v_jump = max(part_cfg.jump_speed_estimate_mm_s, 1.0)
    relax_thresh = max(part_cfg.thermal_relax_time_s, 0.0)

    if relax_thresh > 0.0 and len(regulated) >= 2:
        # (t_start, t_end, x1, y1, x2, y2, is_spot, length_mm)
        history: Deque[Tuple[float, float, float, float, float, float, bool, float]] = deque(maxlen=32)
        v0 = regulated[0]
        v0_x1, v0_y1, v0_x2, v0_y2 = v0.effective_endpoints()
        v0_exec = v0.speed_or_dwell if v0.is_spot else (v0.length_mm / max(v0.speed_or_dwell, 1e-6))
        t0_start = max(v0.before_wait_s, 0.0)
        history.append((t0_start, t0_start + v0_exec, v0_x1, v0_y1, v0_x2, v0_y2, v0.is_spot, v0.length_mm))

        for i in range(1, len(regulated)):
            curr_v = regulated[i]
            prev_v = regulated[i - 1]
            prev_t_start, prev_t_end, px1, py1, ex, ey, prev_spot, prev_len = history[-1]
            sx, sy, nx2, ny2 = curr_v.effective_endpoints()
            d_jump = math.hypot(sx - ex, sy - ey)
            t_cur_start = (
                prev_t_end
                + d_jump / v_jump
                + max(prev_v.after_wait_s, 0.0)
                + max(curr_v.before_wait_s, 0.0)
            )

            if not curr_v.is_spot:
                if not prev_spot:
                    dot = (ex - px1) * (nx2 - sx) + (ey - py1) * (ny2 - sy)
                    adj_reverse = (dot < 0.0) and (d_jump <= jump_thresh)
                    adj_parallel = (
                        dot >= 0.0
                        and d_jump > co_hop_min
                        and (prev_len < l_crit or curr_v.length_mm < l_crit)
                        and _segment_dist_mm(px1, py1, ex, ey, sx, sy, nx2, ny2, heat_radius) <= heat_radius
                    )
                    if adj_reverse or adj_parallel:
                        dt_adj = t_cur_start - prev_t_start
                        if dt_adj < relax_thresh:
                            need = ceil_to_decimals(relax_thresh - dt_adj, td)
                            prev_v.after_wait_s += need
                            t_cur_start += need

                if len(history) >= 2:
                    hist_items = list(history)[:-1]
                    max_need_2d = 0.0
                    for old_t_start, _, ox1, oy1, ox2, oy2, old_spot, _ in hist_items:
                        if old_spot:
                            continue
                        if (
                            math.hypot(sx - ox1, sy - oy1) <= 1e-4
                            or math.hypot(sx - ox2, sy - oy2) <= 1e-4
                        ):
                            continue
                        dt_2d = t_cur_start - old_t_start
                        if dt_2d >= relax_thresh:
                            continue
                        if _segment_dist_mm(ox1, oy1, ox2, oy2, sx, sy, nx2, ny2, heat_radius) <= heat_radius:
                            need_2d = relax_thresh - dt_2d
                            if need_2d > max_need_2d:
                                max_need_2d = need_2d
                    if max_need_2d > 1e-9:
                        need_aligned = ceil_to_decimals(max_need_2d, td)
                        prev_v.after_wait_s += need_aligned
                        t_cur_start += need_aligned

            while history and (t_cur_start - history[0][0]) >= relax_thresh:
                history.popleft()
            cur_exec = curr_v.speed_or_dwell if curr_v.is_spot else (curr_v.length_mm / max(curr_v.speed_or_dwell, 1e-6))
            history.append((t_cur_start, t_cur_start + cur_exec, sx, sy, nx2, ny2, curr_v.is_spot, curr_v.length_mm))

    return regulated
