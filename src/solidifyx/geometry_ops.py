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

from shapely.geometry import LineString, MultiPolygon, Polygon
from shapely.ops import unary_union

from .cli_loader import CliFileIndex, CliLayerSpan, SliceGeometry, read_cli_slice
from .cli_topology import _ensure_multipolygon as _canon_ensure_multipolygon
from .models import EPSILON, PartConfig, ScanVector
from .planner.contour import extract_contours_and_infill_domain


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


def classify_layer_zones(
    window: SlidingSliceWindow,
    part_cfg: PartConfig,
    layer_num: int,
    effective_thickness_um: Sequence[float],
    support_window: Optional[SlidingSliceWindow] = None,
) -> Tuple[List[ScanVector], LayerZones]:
    """执行第 `layer_num` 层的串行剥壳与四维工艺特征分类。

    参数：
        window: 实体切片滑动窗口缓存。
        part_cfg: 单零件工艺配置。
        layer_num: 当前全局整数层号。
        effective_thickness_um: 全局逐层层厚序列（um）。
        support_window: 可选配套支撑切片滑动窗口（用于在 Down-skin 判定中视为已支撑区）。

    返回：
        `(contour_vectors, LayerZones)` 二元组。
    """
    m_down = max(part_cfg.downskin_layers, 0)
    m_up = max(part_cfg.upskin_layers, 0)
    window.advance_to(layer_num, m_down, m_up)
    if support_window is not None:
        support_window.advance_to(layer_num, m_down, 0)

    slice_poly = window.get_slice(layer_num)
    if slice_poly.is_empty:
        empty_mp = MultiPolygon()
        return [], LayerZones(
            raw_solid=empty_mp,
            contour_domain=empty_mp,
            infill_domain=empty_mp,
            thinwall=empty_mp,
            downskin=empty_mp,
            upskin=empty_mp,
            core=empty_mp,
        )

    # 未启用自适应分区时退化为统一 Core 填充（保持与 Milestone 1 一致）
    if part_cfg.switch_adaptive_zoning != 1:
        contour_vecs, infill_poly = extract_contours_and_infill_domain(
            slice_poly, part_cfg, layer_num
        )
        empty_mp = MultiPolygon()
        return contour_vecs, LayerZones(
            raw_solid=slice_poly,
            contour_domain=slice_poly,
            infill_domain=infill_poly,
            thinwall=empty_mp,
            downskin=empty_mp,
            upskin=empty_mp,
            core=infill_poly,
        )

    # 1) 薄壁与锐角预剥离：保证薄壁不再被轮廓 + 横向填充重复扫描
    thinwall, thick_body = _extract_thin_wall_region(slice_poly, part_cfg)

    # 2) 对扣除薄壁后的主体生成多圈偏置轮廓，并得到净填充域 S_infill
    if not thick_body.is_empty:
        contour_vecs, infill_raw = extract_contours_and_infill_domain(
            thick_body, part_cfg, layer_num
        )
        infill_domain = (
            _ensure_multipolygon(infill_raw.difference(thinwall))
            if not thinwall.is_empty
            else infill_raw
        )
    else:
        contour_vecs = []
        infill_domain = MultiPolygon()

    # 若薄壁与主体邻接，微扩 zone_overlap 以确保薄壁扫描道可靠锚定入主体
    if not thinwall.is_empty and not infill_domain.is_empty and part_cfg.zone_overlap_mm > EPSILON:
        thinwall = _ensure_multipolygon(
            thinwall.buffer(part_cfg.zone_overlap_mm, join_style="mitre", mitre_limit=2.2)
            .intersection(slice_poly)
        )

    alpha_deg = min(max(part_cfg.overhang_angle_threshold_deg, 5.0), 85.0)
    cot_alpha = 1.0 / math.tan(math.radians(alpha_deg))

    present_layers = sorted(window.layer_spans.keys())
    cur_pos = present_layers.index(layer_num) if layer_num in window.layer_spans else -1

    # 3) 悬垂下表面（Down-skin）：首层直接着陆于金属基板（k=1），不判为粉床悬垂
    downskin = MultiPolygon()
    if not infill_domain.is_empty and m_down >= 1 and layer_num > 1 and cur_pos != 0:
        n_check = min(m_down, cur_pos if cur_pos > 0 else layer_num - 1)
        supported_intersection: Optional[MultiPolygon] = None
        cum_thick_mm = 0.0
        upper_lyr = layer_num
        for step in range(1, n_check + 1):
            ref_lyr = present_layers[cur_pos - step] if cur_pos > 0 else (layer_num - step)
            for k in range(ref_lyr + 1, upper_lyr + 1):
                cum_thick_mm += _layer_thickness_mm(effective_thickness_um, k)
            upper_lyr = ref_lyr
            delta_i = cum_thick_mm * cot_alpha
            pieces = [
                window.get_slice(ref_lyr),
                window.get_support_slice(ref_lyr),
                window.get_open_support_buffer(ref_lyr),
            ]
            if support_window is not None:
                pieces.append(support_window.get_slice(ref_lyr))
                pieces.append(support_window.get_open_support_buffer(ref_lyr))
            non_empty = [g for g in pieces if not g.is_empty]
            prev_poly = _ensure_multipolygon(unary_union(non_empty)) if non_empty else MultiPolygon()
            env_i = (
                _ensure_multipolygon(prev_poly.buffer(delta_i, join_style="round"))
                if not prev_poly.is_empty
                else MultiPolygon()
            )
            if supported_intersection is None:
                supported_intersection = env_i
            else:
                supported_intersection = _ensure_multipolygon(
                    supported_intersection.intersection(env_i)
                )
            if supported_intersection.is_empty:
                break

        if supported_intersection is None or supported_intersection.is_empty:
            d_raw = infill_domain
        else:
            d_raw = _ensure_multipolygon(infill_domain.difference(supported_intersection))
        downskin = _morphological_skin_filter(d_raw, part_cfg.min_skin_width_mm)

    # 4) 上表面（Up-skin）：当总层数 > m_down + m_up 时，超出 layer_end 视为空腔从而识别顶面层
    upskin = MultiPolygon()
    total_part_layers = max(len(present_layers) if cur_pos >= 0 else (part_cfg.layer_end - part_cfg.layer_start + 1), 1)
    treat_beyond_end_as_air = total_part_layers > (m_down + m_up)
    if not infill_domain.is_empty and m_up >= 1:
        covered_intersection: Optional[MultiPolygon] = None
        cum_thick_mm = 0.0
        checked_any = False
        lower_lyr = layer_num
        for step in range(1, m_up + 1):
            if cur_pos >= 0:
                if cur_pos + step < len(present_layers):
                    target_lyr = present_layers[cur_pos + step]
                    is_beyond = False
                else:
                    target_lyr = layer_num + step
                    is_beyond = True
            else:
                target_lyr = layer_num + step
                is_beyond = target_lyr > part_cfg.layer_end
            if is_beyond and not treat_beyond_end_as_air:
                continue
            checked_any = True
            for k in range(lower_lyr + 1, target_lyr + 1):
                cum_thick_mm += _layer_thickness_mm(effective_thickness_um, k)
            lower_lyr = target_lyr
            delta_j = cum_thick_mm * cot_alpha
            next_poly = MultiPolygon() if is_beyond else window.get_slice(target_lyr)
            env_j = (
                _ensure_multipolygon(next_poly.buffer(delta_j, join_style="round"))
                if not next_poly.is_empty
                else MultiPolygon()
            )
            if covered_intersection is None:
                covered_intersection = env_j
            else:
                covered_intersection = _ensure_multipolygon(covered_intersection.intersection(env_j))
            if covered_intersection.is_empty:
                break

        if checked_any:
            if covered_intersection is None or covered_intersection.is_empty:
                u_raw = infill_domain
            else:
                u_raw = _ensure_multipolygon(infill_domain.difference(covered_intersection))
            u_filtered = _morphological_skin_filter(u_raw, part_cfg.min_skin_width_mm)
            # 优先级: Down-skin > Up-skin
            upskin = (
                _ensure_multipolygon(u_filtered.difference(downskin))
                if not downskin.is_empty
                else u_filtered
            )

    # 5) 核心实体区（Core）与可选 Hull-Core 隔层合并
    core = _ensure_multipolygon(infill_domain.difference(downskin.union(upskin)))

    if part_cfg.zone_overlap_mm > EPSILON and not infill_domain.is_empty:
        if not downskin.is_empty and not core.is_empty:
            downskin = _ensure_multipolygon(
                downskin.buffer(part_cfg.zone_overlap_mm, join_style="mitre", mitre_limit=2.0)
                .intersection(infill_domain)
            )
        if not upskin.is_empty and not core.is_empty:
            upskin = _ensure_multipolygon(
                upskin.buffer(part_cfg.zone_overlap_mm, join_style="mitre", mitre_limit=2.0)
                .intersection(infill_domain)
                .difference(downskin)
            )

    # Hull-Core 隔层合并：保留轮廓与表皮逐层精细扫描，Core 仅按周期层高功率合并扫描
    if part_cfg.core_combine_layers > 1:
        d_layer = layer_num - part_cfg.layer_start + 1
        if d_layer % part_cfg.core_combine_layers != 0 and layer_num != part_cfg.layer_end:
            core = MultiPolygon()

    return contour_vecs, LayerZones(
        raw_solid=slice_poly,
        contour_domain=thick_body,
        infill_domain=infill_domain,
        thinwall=thinwall,
        downskin=downskin,
        upskin=upskin,
        core=core,
    )
