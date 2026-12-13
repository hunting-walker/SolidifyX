"""SolidifyX v2.0 短向量热调控与协议防呆安全过滤模块。"""

from __future__ import annotations

import copy
import math
from typing import List, Sequence

import numpy as np
from scipy.spatial import cKDTree

from ..io_utils import ceil_to_decimals
from ..models import DEFAULT_TIME_DECIMALS, PartConfig, ScanVector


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
                        if prev_v.zone == v.zone and prev_v.round_id == v.round_id:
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
                if p_spot >= 5.0:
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
                    if prev_v.zone == v.zone and prev_v.round_id == v.round_id:
                        prev_v.after_wait_s += excess_wait
                        break
            continue

        # 规则 B：L_min <= L < L_crit 的短扫描线按线性映射平滑降功，防止频繁折返过烧
        if v.zone in ("core", "downskin", "upskin") and seg_len < l_crit and l_crit > l_min + 1e-9:
            ratio = alpha_min + (1.0 - alpha_min) * ((seg_len - l_min) / (l_crit - l_min))
            v.power_w = v.power_w * ratio

        regulated.append(v)

    # 规则 C：基于回转跳转时间估算（计入已有前后等待），对过快连续回转行补足热弛豫冷却等待差值
    jump_thresh = 3.0 * max(part_cfg.line_offset_hatch_mm, 0.1)
    v_jump = max(part_cfg.jump_speed_estimate_mm_s, 1.0)
    relax_thresh = max(part_cfg.thermal_relax_time_s, 0.0)

    if relax_thresh > 0.0 and len(regulated) >= 2:
        for i in range(len(regulated) - 1):
            curr_v = regulated[i]
            next_v = regulated[i + 1]
            if curr_v.is_spot or next_v.is_spot:
                continue
            cx1, cy1, ex, ey = curr_v.effective_endpoints()
            sx, sy, nx2, ny2 = next_v.effective_endpoints()
            if (ex - cx1) * (nx2 - sx) + (ey - cy1) * (ny2 - sy) >= 0.0:
                continue
            d_jump = math.hypot(sx - ex, sy - ey)
            if d_jump <= jump_thresh:
                t_exec = curr_v.length_mm / max(curr_v.speed_or_dwell, 1e-6)
                dt = (
                    t_exec
                    + d_jump / v_jump
                    + max(curr_v.after_wait_s, 0.0)
                    + max(next_v.before_wait_s, 0.0)
                )
                if dt < relax_thresh:
                    curr_v.after_wait_s += (relax_thresh - dt)

    return regulated
