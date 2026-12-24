"""基于滑动窗口的层间布尔与形态学特征分类模块（Core / Down-skin / Up-skin / Thin-wall）。

功能职责：
    1. 提供 `SlidingSliceWindow` 有界缓存读取器：在 Pass 2 流式编译第 k 层时，内存中仅维持
       `[k - m_down, k + m_up]` 窗口内的 `MultiPolygon` 截面并自动淘汰历史层，保证千层构件低内存；
    2. 在 `cli` 模式下基于**串行剥壳与临界悬垂角容差**拆分四大工艺特征域：
       - **Thin-wall（薄壁与锐角区）**：利用 mitered 形态学开运算预先剥离，避免轮廓+横扫双重重熔；
       - **Contour + 净填充域 `infill_domain`**：仅在剥离薄壁后的主体内执行多圈轮廓内缩；
       - **Down-skin（悬垂下表面）**：对下方参考层按实际层厚与临界角 `alpha_crit` 外扩自支撑容差
         `delta_i = sum(h) * cot(alpha_crit)` 后求差集，并用 `Min_skin_width` 滤除陡壁假悬垂毛刺；
       - **Up-skin（上表面）**与 **Core（核心区）**：按 `Thin-wall > Down-skin > Up-skin > Core` 优先级划定，
         并支持 `Core_combine_layers` 隔层合并填充。

坐标系约定：
    `SlidingSliceWindow` 与 `LayerZones` 内全部多边形均处于**零件局部坐标系（单位：mm）**。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from shapely import contains_xy
from shapely.geometry import LineString, MultiPolygon, Polygon
from shapely.ops import unary_union

from .cli_loader import CliFileIndex, CliLayerSpan, SliceGeometry, read_cli_slice
from .cli_topology import _ensure_multipolygon as _canon_ensure_multipolygon
from ..models import EPSILON, PartConfig, ScanVector
from ..planner.contour import extract_contours_and_infill_domain


def _ensure_multipolygon(geom) -> MultiPolygon:
    """将任意 Shapely 几何体规范化为仅包含有效面域的 MultiPolygon。"""
    return _canon_ensure_multipolygon(geom, min_area=1e-8)


@dataclass
class LayerZones:
    """单层截面的串行剥壳与特征分区几何结果（零件局部坐标，mm）。"""

    raw_solid: MultiPolygon
    contour_domain: MultiPolygon
    infill_domain: MultiPolygon
    thinwall: MultiPolygon
    downskin: MultiPolygon
    upskin: MultiPolygon
    core: MultiPolygon


@dataclass
class SlidingSliceWindow:
    """Pass 2 滑动窗口截面缓存器，确保内存中仅保留 `[k - m_down, k + m_up]` 层几何。

    设计说明：
        解析千层大型复杂零件（如多孔点阵或叶轮）时，全件截面常驻内存会导致内存峰值飙升；
        每次调用 `advance_to(k, m_down, m_up)` 会自动淘汰窗口外的历史切片对象。
    """

    cli_index: CliFileIndex
    layer_spans: Dict[int, CliLayerSpan]
    local_shift_xy_mm: Tuple[float, float] = (0.0, 0.0)
    support_entity_ids: Tuple[int, ...] = ()
    _cache: Dict[int, MultiPolygon] = field(default_factory=dict)
    _support_cache: Dict[int, MultiPolygon] = field(default_factory=dict)
    _open_support_cache: Dict[int, MultiPolygon] = field(default_factory=dict)
    _raw_slice_cache: Dict[int, SliceGeometry] = field(default_factory=dict)

    @property
    def cache_size(self) -> int:
        """返回当前常驻缓存的层切片数量（用于内存上限监控与单测验证）。"""
        return len(self._cache)

    def get_raw_slice(self, global_layer: int) -> Optional[SliceGeometry]:
        """按需读取并缓存单层完整 `SliceGeometry`（供特征分类与支撑规划复用）。"""
        if global_layer in self._raw_slice_cache:
            return self._raw_slice_cache[global_layer]
        span = self.layer_spans.get(global_layer)
        if span is None:
            self._cache.setdefault(global_layer, MultiPolygon())
            self._support_cache.setdefault(global_layer, MultiPolygon())
            return None
        sl = read_cli_slice(
            self.cli_index,
            span,
            global_layer=global_layer,
            shift_xy_mm=self.local_shift_xy_mm,
            support_entity_ids=self.support_entity_ids or None,
        )
        self._raw_slice_cache[global_layer] = sl
        self._cache[global_layer] = sl.solid_poly
        self._support_cache[global_layer] = sl.support_poly
        return sl

    def get_slice(self, global_layer: int) -> MultiPolygon:
        """按需读取（或从窗口缓存命中）指定全局层号的实体截面多边形。"""
        if global_layer in self._cache:
            return self._cache[global_layer]
        sl = self.get_raw_slice(global_layer)
        return sl.solid_poly if sl is not None else MultiPolygon()

    def get_support_slice(self, global_layer: int) -> MultiPolygon:
        """获取单文件 CLI 通过 `Support_entity_ids` 分流出的支撑闭合截面多边形。"""
        if global_layer not in self._support_cache:
            self.get_slice(global_layer)
        return self._support_cache.get(global_layer, MultiPolygon())

    def get_open_support_buffer(self, global_layer: int) -> MultiPolygon:
        """懒加载计算当前层开放折线/支撑 hatch 缓冲后的包络面域（用于精确碰撞与悬垂判定）。"""
        if global_layer in self._open_support_cache:
            return self._open_support_cache[global_layer]
        sl = self.get_raw_slice(global_layer)
        if sl is None:
            open_sup_poly = MultiPolygon()
        else:
            open_geoms = [
                LineString(pl).buffer(0.04) for pl in sl.open_polylines if len(pl) >= 2
            ] + [
                LineString([(x1, y1), (x2, y2)]).buffer(0.04)
                for x1, y1, x2, y2 in sl.hatch_segments
            ]
            open_sup_poly = (
                _ensure_multipolygon(unary_union(open_geoms)) if open_geoms else MultiPolygon()
            )
        self._open_support_cache[global_layer] = open_sup_poly
        return open_sup_poly

    def advance_to(self, current_layer: int, m_down: int, m_up: int) -> None:
        """推进滑动窗口至第 `current_layer` 层，预加载参考层并立即释放窗口外旧对象。"""
        lo = current_layer - max(m_down, 0)
        hi = current_layer + max(m_up, 0)
        stale_keys = [lyr for lyr in self._cache if lyr < lo or lyr > hi]
        for lyr in stale_keys:
            del self._cache[lyr]
            self._support_cache.pop(lyr, None)
            self._open_support_cache.pop(lyr, None)
            self._raw_slice_cache.pop(lyr, None)
        for lyr in range(lo, hi + 1):
            if lyr in self.layer_spans and lyr not in self._cache:
                self.get_slice(lyr)


def _layer_thickness_mm(effective_thickness_um: Sequence[float], layer_num: int) -> float:
    """查询指定全局层号对应的名义层厚并换算为毫米（mm）。"""
    if not effective_thickness_um:
        return 0.030
    idx = min(max(layer_num - 1, 0), len(effective_thickness_um) - 1)
    return max(float(effective_thickness_um[idx]) / 1000.0, 0.001)


def _extract_thin_wall_region(
    slice_poly: MultiPolygon,
    part_cfg: PartConfig,
) -> Tuple[MultiPolygon, MultiPolygon]:
    """利用 mitered 形态学开运算提取宽度小于 `2*w_thin` 的薄壁与锐角区 `T_k`。

    原理说明：
        采用 `join_style='mitre', mitre_limit=2.2`：对常规 90°/钝角厚块（斜接比 sqrt(2)≈1.414 < 2.2）
        膨胀恢复后与原外轮廓完全重合，不会误切出虚假角部碎片；而对于壁厚 < 2*w_thin 的窄壁
        以及尖角角度 < ~54° 的锐利楔角，腐蚀消失或斜接截断后便被精确剥离至 `thinwall` 域。
    """
    w_eff = max(part_cfg.thinwall_threshold_mm, 0.02)
    eroded = _ensure_multipolygon(slice_poly.buffer(-w_eff, join_style="mitre", mitre_limit=2.2))
    reopened = (
        _ensure_multipolygon(eroded.buffer(w_eff, join_style="mitre", mitre_limit=2.2))
        if not eroded.is_empty
        else MultiPolygon()
    )

    if reopened.is_empty:
        # 整层全部属于窄壁或微小岛屿：直接整体交由薄壁规划器接管
        return slice_poly, MultiPolygon()

    raw_thin = _ensure_multipolygon(slice_poly.difference(reopened))
    sliver_tol = 0.005
    min_area = 1e-4
    valid_thin: List[Polygon] = []
    for comp in raw_thin.geoms:
        if comp.area < min_area:
            continue
        # 过滤沿厚壁边界因浮点微偏产生的一维细丝伪影（独立于 short_vec_min_len_mm）
        if comp.buffer(-sliver_tol).is_empty:
            continue
        valid_thin.append(comp)

    thinwall = _ensure_multipolygon(unary_union(valid_thin)) if valid_thin else MultiPolygon()
    thick_body = (
        _ensure_multipolygon(slice_poly.difference(thinwall))
        if not thinwall.is_empty
        else slice_poly
    )
    return thinwall, thick_body


def _morphological_skin_filter(skin_poly: MultiPolygon, min_skin_width_mm: float) -> MultiPolygon:
    """利用形态学开运算滤除宽度小于 `Min_skin_width` 的假悬垂细条，防止切出海量微米碎线。"""
    if skin_poly.is_empty:
        return MultiPolygon()
    r_s = 0.5 * max(min_skin_width_mm, 0.0)
    if r_s <= EPSILON:
        return skin_poly
    eroded = _ensure_multipolygon(skin_poly.buffer(-r_s, join_style="round"))
    if eroded.is_empty:
        return MultiPolygon()
    reopened = _ensure_multipolygon(eroded.buffer(r_s, join_style="round"))
    return _ensure_multipolygon(reopened.intersection(skin_poly))


def _contour_net_offset_mm(part_cfg: PartConfig) -> float:
    """计算轮廓剥壳向内净缩进距离（mm），供连续斜壁表皮深度穿透换算。"""
    if part_cfg.switch_contour == 1 and part_cfg.contour_loops > 0:
        band = part_cfg.beam_compensation_mm + part_cfg.contour_loops * part_cfg.contour_spacing_mm
        net_off = min(-band + part_cfg.contour_hatch_overlap_mm, -part_cfg.beam_compensation_mm)
        return max(-net_off, 0.0)
    return max(part_cfg.beam_compensation_mm, 0.0)


def _filter_skin_slivers(geom: MultiPolygon, min_tol_mm: float = 0.001) -> MultiPolygon:
    """剔除几何作差产生的微米级浮点细丝伪影。"""
    if geom.is_empty:
        return MultiPolygon()
    kept = [g for g in geom.geoms if g.area > 1e-6 and not g.buffer(-min_tol_mm).is_empty]
    return _ensure_multipolygon(unary_union(kept)) if kept else MultiPolygon()


def _down_ref_union(
    window: SlidingSliceWindow,
    support_window: Optional[SlidingSliceWindow],
    ref_lyr: int,
) -> MultiPolygon:
    """合并参考层的实体截面、单文件支撑与独立支撑包络。"""
    pieces = [
        window.get_slice(ref_lyr),
        window.get_support_slice(ref_lyr),
        window.get_open_support_buffer(ref_lyr),
    ]
    if support_window is not None:
        pieces.append(support_window.get_slice(ref_lyr))
        pieces.append(support_window.get_open_support_buffer(ref_lyr))
    non_empty = [g for g in pieces if not g.is_empty]
    return _ensure_multipolygon(unary_union(non_empty)) if non_empty else MultiPolygon()


def _cap_overhang_contour_power(
    contour_vecs: List[ScanVector],
    raw_active_down: MultiPolygon,
    c_setback: float,
    part_cfg: PartConfig,
) -> None:
    """对落入悬垂外边界的轮廓矢量按 Down-skin 线能量上限降载，抑制悬垂外缘过烧。"""
    e_down = part_cfg.downskin_power_w / max(part_cfg.downskin_speed_mm_s, 1e-6)
    e_cont = part_cfg.power_contour_w / max(part_cfg.scan_speed_contour_mm_s, 1e-6)
    if e_cont <= e_down + 1e-9 or raw_active_down.is_empty:
        return
    scale_p = max(e_down / e_cont, 0.25)
    overhang_rim = _ensure_multipolygon(raw_active_down.buffer(c_setback + 0.04, join_style="round"))
    if overhang_rim.is_empty:
        return
    for cv in contour_vecs:
        mx, my = 0.5 * (cv.x1 + cv.x2), 0.5 * (cv.y1 + cv.y2)
        if contains_xy(overhang_rim, mx, my):
            cv.power_w = min(cv.power_w, max(5.0, cv.power_w * scale_p))


def classify_layer_zones(
    window: SlidingSliceWindow,
    part_cfg: PartConfig,
    layer_num: int,
    effective_thickness_um: Sequence[float],
    support_window: Optional[SlidingSliceWindow] = None,
) -> Tuple[List[ScanVector], LayerZones]:
    """执行第 `layer_num` 层的串行剥壳与四维工艺特征分类。"""
    m_down = max(part_cfg.downskin_layers, 0)
    m_up = max(part_cfg.upskin_layers, 0)
    c_setback = _contour_net_offset_mm(part_cfg)
    h_nom = _layer_thickness_mm(effective_thickness_um, layer_num)
    target_z_mm = c_setback + 1.6 * max(part_cfg.min_skin_width_mm, 0.12)
    slope_steps = min(12, max(1, int(math.ceil(target_z_mm / max(h_nom, 0.005)))))
    win_down = max(m_down, slope_steps if m_down >= 1 else 0)
    win_up = max(m_up, slope_steps if m_up >= 1 else 0)
    window.advance_to(layer_num, win_down, win_up)
    if support_window is not None:
        support_window.advance_to(layer_num, win_down, 0)

    slice_poly = window.get_slice(layer_num)
    if slice_poly.is_empty:
        empty_mp = MultiPolygon()
        return [], LayerZones(empty_mp, empty_mp, empty_mp, empty_mp, empty_mp, empty_mp, empty_mp)

    if part_cfg.switch_adaptive_zoning != 1:
        contour_vecs, infill_poly = extract_contours_and_infill_domain(slice_poly, part_cfg, layer_num)
        empty_mp = MultiPolygon()
        return contour_vecs, LayerZones(slice_poly, slice_poly, infill_poly, empty_mp, empty_mp, empty_mp, infill_poly)

    # 1) 薄壁与锐角预剥离；2) 完整轮廓外表面剥壳（不切内部接根）与净填充域
    thinwall, thick_body = _extract_thin_wall_region(slice_poly, part_cfg)
    if not thick_body.is_empty:
        contour_vecs, infill_domain = extract_contours_and_infill_domain(
            thick_body, part_cfg, layer_num, full_slice_poly=slice_poly
        )
    else:
        contour_vecs, infill_domain = [], MultiPolygon()

    if not thinwall.is_empty and not infill_domain.is_empty and part_cfg.zone_overlap_mm > EPSILON:
        thinwall = _ensure_multipolygon(
            thinwall.buffer(part_cfg.zone_overlap_mm, join_style="mitre", mitre_limit=2.2).intersection(slice_poly)
        )

    alpha_deg = min(max(part_cfg.overhang_angle_threshold_deg, 5.0), 85.0)
    cot_alpha = 1.0 / math.tan(math.radians(alpha_deg))
    present_layers = sorted(window.layer_spans.keys())
    cur_pos = present_layers.index(layer_num) if layer_num in window.layer_spans else -1
    part_dz_vals = sorted(
        float(window.layer_spans[present_layers[i]].z_mm - window.layer_spans[present_layers[i - 1]].z_mm)
        for i in range(1, len(present_layers))
        if hasattr(window.layer_spans[present_layers[i]], "z_mm")
        and hasattr(window.layer_spans[present_layers[i - 1]], "z_mm")
        and window.layer_spans[present_layers[i]].z_mm > window.layer_spans[present_layers[i - 1]].z_mm + 1e-6
    )
    part_dz_mm = part_dz_vals[len(part_dz_vals) // 2] if part_dz_vals else h_nom
    gap_limit_mm = max(1.8 * part_dz_mm, 1.8 * h_nom, 0.005)

    # 3) 悬垂下表面（Down-skin）：同基准外轮廓判悬垂 + 连续斜壁物理深度穿透 + 悬垂轮廓降载
    downskin = MultiPolygon()
    if m_down >= 1 and layer_num > 1:
        max_avail = layer_num - 1
        n_check = min(m_down, max_avail)
        supported_m: Optional[MultiPolygon] = None
        cum_thick_mm, upper_lyr, last_ref = 0.0, layer_num, layer_num
        for step in range(1, n_check + 1):
            cand_ref = present_layers[cur_pos - step] if (cur_pos > 0 and cur_pos - step >= 0) else (layer_num - step)
            if cand_ref < 1:
                break
            step_dz = sum(_layer_thickness_mm(effective_thickness_um, k) for k in range(cand_ref + 1, upper_lyr + 1))
            if step_dz > gap_limit_mm:
                break
            last_ref = cand_ref
            cum_thick_mm += step_dz
            upper_lyr = last_ref
            prev_poly = _down_ref_union(window, support_window, last_ref)
            env_i = _ensure_multipolygon(prev_poly.buffer(cum_thick_mm * cot_alpha, join_style="round")) if not prev_poly.is_empty else MultiPolygon()
            supported_m = env_i if supported_m is None else _ensure_multipolygon(supported_m.intersection(env_i))
            if supported_m.is_empty:
                break

        raw_active_down = _filter_skin_slivers(
            slice_poly if (supported_m is None or supported_m.is_empty) else _ensure_multipolygon(slice_poly.difference(supported_m))
        )
        if not raw_active_down.is_empty:
            if not infill_domain.is_empty:
                d_direct = infill_domain if (supported_m is None or supported_m.is_empty) else _ensure_multipolygon(infill_domain.difference(supported_m))
                d_comb = d_direct
                n_deep = min(slope_steps, max_avail)
                if n_deep > n_check:
                    cum_z, up_l, ref_deep = cum_thick_mm, last_ref, last_ref
                    for step in range(n_check + 1, n_deep + 1):
                        cand_ref = present_layers[cur_pos - step] if (cur_pos > 0 and cur_pos - step >= 0) else (layer_num - step)
                        if cand_ref < 1:
                            break
                        step_dz = sum(_layer_thickness_mm(effective_thickness_um, k) for k in range(cand_ref + 1, up_l + 1))
                        if step_dz > gap_limit_mm:
                            break
                        ref_deep = cand_ref
                        cum_z += step_dz
                        up_l = ref_deep
                        if cum_z >= target_z_mm - 1e-6:
                            break
                    prev_deep = _down_ref_union(window, support_window, ref_deep)
                    env_deep = _ensure_multipolygon(prev_deep.buffer(cum_z * cot_alpha, join_style="round")) if not prev_deep.is_empty else MultiPolygon()
                    deep_unsp = _filter_skin_slivers(slice_poly if env_deep.is_empty else _ensure_multipolygon(slice_poly.difference(env_deep)))
                    if not deep_unsp.is_empty:
                        gate = _ensure_multipolygon(raw_active_down.buffer(c_setback + cum_z * cot_alpha + 0.35, join_style="round"))
                        d_slope = slice_poly if prev_deep.is_empty else _ensure_multipolygon(slice_poly.difference(prev_deep))
                        d_slope_infill = _ensure_multipolygon(d_slope.intersection(gate).intersection(infill_domain))
                        if not d_slope_infill.is_empty:
                            d_comb = _ensure_multipolygon(unary_union([d_direct, d_slope_infill]))
                downskin = _morphological_skin_filter(d_comb, part_cfg.min_skin_width_mm)
            if contour_vecs and part_cfg.switch_contour == 1:
                _cap_overhang_contour_power(contour_vecs, raw_active_down, c_setback, part_cfg)

    # 4) 上表面（Up-skin）：同基准外轮廓判顶面/退台 + 连续浅斜顶面深度穿透
    upskin = MultiPolygon()
    total_part_layers = max(len(present_layers) if cur_pos >= 0 else (part_cfg.layer_end - part_cfg.layer_start + 1), 1)
    treat_beyond_end_as_air = total_part_layers > (m_down + m_up)
    if not infill_domain.is_empty and m_up >= 1:
        covered_m: Optional[MultiPolygon] = None
        cum_up_mm, lower_lyr, checked_any = 0.0, layer_num, False
        last_up_lyr, last_beyond = layer_num, False
        for step in range(1, m_up + 1):
            target_lyr = present_layers[cur_pos + step] if (cur_pos >= 0 and cur_pos + step < len(present_layers)) else (layer_num + step)
            is_beyond = (cur_pos >= 0 and cur_pos + step >= len(present_layers)) or (cur_pos < 0 and target_lyr > part_cfg.layer_end)
            if is_beyond and not treat_beyond_end_as_air:
                continue
            step_dz = sum(_layer_thickness_mm(effective_thickness_um, k) for k in range(lower_lyr + 1, target_lyr + 1))
            if not is_beyond and step_dz > gap_limit_mm:
                break
            checked_any = True
            last_up_lyr, last_beyond = target_lyr, is_beyond
            cum_up_mm += step_dz
            lower_lyr = target_lyr
            next_poly = MultiPolygon() if is_beyond else window.get_slice(target_lyr)
            env_j = _ensure_multipolygon(next_poly.buffer(cum_up_mm * cot_alpha, join_style="round")) if not next_poly.is_empty else MultiPolygon()
            covered_m = env_j if covered_m is None else _ensure_multipolygon(covered_m.intersection(env_j))
            if covered_m.is_empty:
                break

        if checked_any:
            raw_active_up = _filter_skin_slivers(
                slice_poly if (covered_m is None or covered_m.is_empty) else _ensure_multipolygon(slice_poly.difference(covered_m))
            )
            if not raw_active_up.is_empty:
                u_direct = infill_domain if (covered_m is None or covered_m.is_empty) else _ensure_multipolygon(infill_domain.difference(covered_m))
                u_comb = u_direct
                if slope_steps > m_up and not last_beyond:
                    cum_z_up, lo_l = cum_up_mm, last_up_lyr
                    deep_up_lyr, deep_beyond = last_up_lyr, False
                    for step in range(m_up + 1, slope_steps + 1):
                        t_lyr = present_layers[cur_pos + step] if (cur_pos >= 0 and cur_pos + step < len(present_layers)) else (layer_num + step)
                        is_b = (cur_pos >= 0 and cur_pos + step >= len(present_layers)) or (cur_pos < 0 and t_lyr > part_cfg.layer_end)
                        if is_b and not treat_beyond_end_as_air:
                            break
                        step_dz = sum(_layer_thickness_mm(effective_thickness_um, k) for k in range(lo_l + 1, t_lyr + 1))
                        if not is_b and step_dz > gap_limit_mm:
                            break
                        deep_up_lyr, deep_beyond = t_lyr, is_b
                        cum_z_up += step_dz
                        lo_l = t_lyr
                        if is_b or cum_z_up >= target_z_mm - 1e-6:
                            break
                    if deep_up_lyr != last_up_lyr or deep_beyond:
                        next_deep = MultiPolygon() if deep_beyond else window.get_slice(deep_up_lyr)
                        env_up_d = _ensure_multipolygon(next_deep.buffer(cum_z_up * cot_alpha, join_style="round")) if not next_deep.is_empty else MultiPolygon()
                        deep_uncov = _filter_skin_slivers(slice_poly if env_up_d.is_empty else _ensure_multipolygon(slice_poly.difference(env_up_d)))
                        if not deep_uncov.is_empty:
                            gate_up = _ensure_multipolygon(raw_active_up.buffer(c_setback + cum_z_up * cot_alpha + 0.35, join_style="round"))
                            u_slope = slice_poly if next_deep.is_empty else _ensure_multipolygon(slice_poly.difference(next_deep))
                            u_slope_infill = _ensure_multipolygon(u_slope.intersection(gate_up).intersection(infill_domain))
                            if not u_slope_infill.is_empty:
                                u_comb = _ensure_multipolygon(unary_union([u_direct, u_slope_infill]))
                u_filtered = _morphological_skin_filter(u_comb, part_cfg.min_skin_width_mm)
                upskin = _ensure_multipolygon(u_filtered.difference(downskin)) if not downskin.is_empty else u_filtered

    # 5) 核心实体区（Core）与可选 Hull-Core 隔层合并
    core = _ensure_multipolygon(infill_domain.difference(downskin.union(upskin)))
    if part_cfg.zone_overlap_mm > EPSILON and not infill_domain.is_empty:
        if not downskin.is_empty and not core.is_empty:
            downskin = _ensure_multipolygon(
                downskin.buffer(part_cfg.zone_overlap_mm, join_style="mitre", mitre_limit=2.0).intersection(infill_domain)
            )
        if not upskin.is_empty and not core.is_empty:
            upskin = _ensure_multipolygon(
                upskin.buffer(part_cfg.zone_overlap_mm, join_style="mitre", mitre_limit=2.0).intersection(infill_domain).difference(downskin)
            )

    if part_cfg.core_combine_layers > 1:
        d_layer = layer_num - part_cfg.layer_start + 1
        next_sl = window.get_slice(layer_num + 1)
        exposes_next = next_sl.is_empty or (not core.is_empty and not next_sl.buffer(1e-4).covers(core))
        if (
            d_layer % part_cfg.core_combine_layers != 0
            and layer_num != part_cfg.layer_start
            and layer_num != part_cfg.layer_end
            and upskin.is_empty
            and not exposes_next
        ):
            core = MultiPolygon()

    return contour_vecs, LayerZones(slice_poly, thick_body, infill_domain, thinwall, downskin, upskin, core)
