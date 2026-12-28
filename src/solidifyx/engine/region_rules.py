"""空间 ROI / 跨层模板 / 区域策略重规划规则模型、多边形匹配与方向/顺序算子。

功能职责：
    1. 集中定义 `RoiOverrideRule`、`LayerTemplateRule`、`RegionStrategyRule` 与 `OverrideRuleSet`；
    2. 提供支持矩形与任意多点折线闭合多边形（`polygon_xy_mm`）的 Shapely 合法化构建与空间匹配；
    3. 提供统一的线扫方向模式（`keep` / `reverse` / `align_angle` / `serpentine`）与选区执行序反转
       （`reverse_order`）算子，供单层批量编辑、跨层规则与区域重规划共同调用。

坐标系与安全约定：
    - 全部 ROI / 多边形坐标均处于**零件局部坐标系（单位：mm）**；
    - 本模块严禁导入 `tkinter` 或 `matplotlib`，保证纯编译内核零渲染/GUI 依赖。
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Literal, Optional, Sequence, Tuple

from shapely import make_valid, prepare as shapely_prepare
from shapely.geometry import LineString, MultiPolygon, Point, Polygon, box as shapely_box

from ..geometry.cli_topology import _ensure_multipolygon
from ..models import ScanVector

EditMode = Literal["keep", "set", "scale", "ramp"]
RoiMatchMode = Literal["midpoint", "any_endpoint", "intersects_box"]
TemplateMatchBy = Literal["vec_id", "zone", "bbox"]
LayerParity = Literal["all", "odd", "even"]
VectorKindFilter = Literal["all", "line", "spot"]
DirectionMode = Literal["keep", "reverse", "align_angle", "serpentine"]
AngleMode = Literal["inherit", "absolute", "delta"]
RegionStrategyTarget = Literal[
    "keep", "line", "spot_rect", "spot_hex", "spiral_in", "spiral_out"
]

STRATEGY_TARGET_TO_INT: Dict[str, int] = {
    "line": 1,
    "spot_rect": 2,
    "spot_hex": 3,
    "spiral_in": 4,
    "spiral_out": 5,
}
ALLOWED_REGION_ZONES: Tuple[str, ...] = ("core", "downskin", "upskin", "thinwall")
DEFAULT_REGION_ZONES: Tuple[str, ...] = ("core", "downskin", "upskin")


def normalize_polygon_points(
    pts: Optional[Sequence[Sequence[float]]],
) -> Optional[List[Tuple[float, float]]]:
    """清洗并校验用户绘制的多点折线闭合多边形顶点列表（零件局部坐标，mm）。"""
    if pts is None:
        return None
    cleaned: List[Tuple[float, float]] = []
    for raw_pt in pts:
        if len(raw_pt) < 2:
            raise ValueError("多边形顶点至少需要包含 (x, y) 两个坐标。")
        x, y = float(raw_pt[0]), float(raw_pt[1])
        if not (math.isfinite(x) and math.isfinite(y)):
            raise ValueError(f"多边形顶点存在非有限坐标: ({x}, {y})。")
        if cleaned and math.hypot(x - cleaned[-1][0], y - cleaned[-1][1]) < 1e-6:
            continue
        cleaned.append((x, y))
    while (
        len(cleaned) >= 2
        and math.hypot(cleaned[-1][0] - cleaned[0][0], cleaned[-1][1] - cleaned[0][1]) < 1e-6
    ):
        cleaned.pop()
    if len(cleaned) < 3:
        raise ValueError(f"闭合多边形 ROI 至少需要 3 个不重合顶点，当前有效顶点数为 {len(cleaned)}。")
    return cleaned


def _check_opt_num(val: Any, name: str, *, min_val: Optional[float] = None, strict_gt: bool = False) -> None:
    if val is None:
        return
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
        raise ValueError(f"规则字段 '{name}' 必须为有限数值，当前为 {val!r}")
    fv = float(val)
    if min_val is not None and ((strict_gt and fv <= min_val) or (not strict_gt and fv < min_val)):
        op = ">" if strict_gt else ">="
        raise ValueError(f"规则字段 '{name}' 必须 {op} {min_val}，当前为 {fv}")


def _validate_rule_payload_nums(r: Any, label: str) -> None:
    _check_opt_num(getattr(r, "power_w", None), f"{label}.power_w", min_val=0.0)
    _check_opt_num(getattr(r, "speed_or_dwell", None), f"{label}.speed_or_dwell", min_val=0.0, strict_gt=True)
    _check_opt_num(getattr(r, "power_scale", None), f"{label}.power_scale", min_val=0.0)
    _check_opt_num(getattr(r, "speed_scale", None), f"{label}.speed_scale", min_val=0.0, strict_gt=True)
    _check_opt_num(getattr(r, "before_wait_s", None), f"{label}.before_wait_s", min_val=0.0)
    _check_opt_num(getattr(r, "after_wait_s", None), f"{label}.after_wait_s", min_val=0.0)


def _parse_optional_polygon(raw: Any) -> Optional[List[Tuple[float, float]]]:
    if raw is None:
        return None
    return normalize_polygon_points(raw)


def build_roi_multipolygon(
    xmin_mm: float,
    xmax_mm: float,
    ymin_mm: float,
    ymax_mm: float,
    polygon_xy_mm: Optional[Sequence[Sequence[float]]] = None,
) -> MultiPolygon:
    """将矩形或多点折线 ROI 规范化为合法非空的 Shapely `MultiPolygon`。"""
    norm_pts = normalize_polygon_points(polygon_xy_mm)
    if norm_pts is not None:
        raw_poly = Polygon(norm_pts)
        repaired = raw_poly if raw_poly.is_valid else make_valid(raw_poly)
        mp = _ensure_multipolygon(repaired, min_area=1e-6)
        if mp.is_empty or mp.area <= 1e-6:
            raise ValueError("多点折线闭合区域无效或面积近零（共线/退化），请调整顶点后重试。")
        return mp
    xlo, xhi = min(float(xmin_mm), float(xmax_mm)), max(float(xmin_mm), float(xmax_mm))
    ylo, yhi = min(float(ymin_mm), float(ymax_mm)), max(float(ymin_mm), float(ymax_mm))
    if not all(math.isfinite(v) for v in (xlo, xhi, ylo, yhi)):
        raise ValueError("矩形 ROI 坐标必须为有限数值。")
    mp = _ensure_multipolygon(shapely_box(xlo, ylo, xhi, yhi), min_area=0.0)
    if mp.is_empty or mp.area <= 1e-6:
        raise ValueError("矩形 ROI 面积近零，请检查 xmin/xmax 与 ymin/ymax。")
    return mp


@dataclass
class RoiOverrideRule:
    """空间 ROI 区域参数/方向覆盖规则（支持矩形或任意多点折线闭合多边形）。"""

    part_id: int
    layer_start: int
    layer_end: int
    xmin_mm: float
    xmax_mm: float
    ymin_mm: float
    ymax_mm: float
    zones: List[str] = field(default_factory=list)
    match_mode: RoiMatchMode = "midpoint"
    layer_parity: LayerParity = "all"
    vector_kind: VectorKindFilter = "all"
    power_w: Optional[float] = None
    speed_or_dwell: Optional[float] = None
    power_scale: Optional[float] = None
    speed_scale: Optional[float] = None
    before_wait_s: Optional[float] = None
    after_wait_s: Optional[float] = None
    enabled: Optional[bool] = None
    note: str = ""
    polygon_xy_mm: Optional[List[Tuple[float, float]]] = None
    direction_mode: DirectionMode = "keep"
    direction_angle_deg: float = 0.0
    reverse_order: bool = False


@dataclass
class LayerTemplateRule:
    """跨层模板广播规则（将参考层捕获的修改复用到目标层区间）。"""

    part_id: int
    source_layer: int
    target_layer_start: int
    target_layer_end: int
    match_by: TemplateMatchBy = "vec_id"
    match_vec_ids: List[int] = field(default_factory=list)
    match_zone: Optional[str] = None
    # 包围盒坐标固定为 (xmin_mm, ymin_mm, xmax_mm, ymax_mm)
    bbox_mm: Optional[Tuple[float, float, float, float]] = None
    layer_parity: LayerParity = "all"
    vector_kind: VectorKindFilter = "all"
    power_w: Optional[float] = None
    speed_or_dwell: Optional[float] = None
    power_scale: Optional[float] = None
    speed_scale: Optional[float] = None
    before_wait_s: Optional[float] = None
    after_wait_s: Optional[float] = None
    enabled: Optional[bool] = None
    note: str = ""
    direction_mode: DirectionMode = "keep"
    direction_angle_deg: float = 0.0
    reverse_order: bool = False


@dataclass
class RegionStrategyRule:
    """编译期与增量重编区域策略重规划规则（转点熔 / 转线扫 / 调线扫角度 / 控方向）。"""

    part_id: int
    layer_start: int
    layer_end: int
    xmin_mm: float = 0.0
    xmax_mm: float = 0.0
    ymin_mm: float = 0.0
    ymax_mm: float = 0.0
    polygon_xy_mm: Optional[List[Tuple[float, float]]] = None
    zones: List[str] = field(default_factory=lambda: list(DEFAULT_REGION_ZONES))
    layer_parity: LayerParity = "all"
    target_strategy: RegionStrategyTarget = "keep"
    angle_mode: AngleMode = "inherit"
    angle_deg: float = 0.0
    direction_mode: DirectionMode = "keep"
    direction_angle_deg: float = 0.0
    reverse_order: bool = False
    power_w: Optional[float] = None
    speed_mm_s: Optional[float] = None
    dwell_s: Optional[float] = None
    line_offset_mm: Optional[float] = None
    spot_offset_x_mm: Optional[float] = None
    spot_offset_y_mm: Optional[float] = None
    before_wait_s: Optional[float] = None
    after_wait_s: Optional[float] = None
    overlap_mm: Optional[float] = None
    note: str = ""

    def effective_zones(self) -> Tuple[str, ...]:
        """返回经白名单校验的有效目标内部填充区列表（默认保护轮廓与支撑）。"""
        if not self.zones:
            return DEFAULT_REGION_ZONES
        invalid = [z for z in self.zones if z not in ALLOWED_REGION_ZONES]
        if invalid:
            raise ValueError(
                f"区域策略重规划不支持分区 {invalid}，仅允许 {list(ALLOWED_REGION_ZONES)}。"
            )
        seen: List[str] = []
        for z in self.zones:
            if z not in seen:
                seen.append(z)
        return tuple(seen)


@dataclass
class OverrideRuleSet:
    """跨层模板、空间 ROI 参数规则与区域策略重规划规则集合（`override_rules.json`）。"""

    schema_version: str = "2.0"
    roi_rules: List[RoiOverrideRule] = field(default_factory=list)
    template_rules: List[LayerTemplateRule] = field(default_factory=list)
    region_strategy_rules: List[RegionStrategyRule] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        """序列化为可 JSON 落盘的字典结构。"""
        return {
            "schema_version": self.schema_version,
            "roi_rules": [asdict(r) for r in self.roi_rules],
            "template_rules": [asdict(r) for r in self.template_rules],
            "region_strategy_rules": [asdict(r) for r in self.region_strategy_rules],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "OverrideRuleSet":
        """从 JSON 字典恢复规则集对象并校验枚举与数值合法性。"""
        valid_dir = {"keep", "reverse", "align_angle", "serpentine"}
        valid_ang = {"inherit", "absolute", "delta"}
        valid_strat = {"keep", *STRATEGY_TARGET_TO_INT.keys()}
        valid_parity = {"all", "odd", "even"}
        valid_match = {"midpoint", "any_endpoint", "intersects_box"}
        valid_kind = {"all", "line", "spot"}
        valid_tpl_match = {"vec_id", "zone", "bbox"}

        roi_rules: List[RoiOverrideRule] = []
        for item in data.get("roi_rules", []):
            d = dict(item)
            legacy_rev = d.pop("reverse_dir", None)
            if bool(legacy_rev) and d.get("direction_mode", "keep") == "keep":
                d["direction_mode"] = "reverse"
            d["polygon_xy_mm"] = _parse_optional_polygon(d.get("polygon_xy_mm"))
            try:
                r = RoiOverrideRule(**d)
            except TypeError as exc:
                raise ValueError(f"ROI 规则字段非法: {exc}") from exc
            if r.layer_start > r.layer_end or r.layer_start < 1:
                raise ValueError(f"ROI 规则层区间非法: [{r.layer_start}, {r.layer_end}]")
            if r.direction_mode not in valid_dir or r.layer_parity not in valid_parity or r.match_mode not in valid_match or r.vector_kind not in valid_kind:
                raise ValueError(f"ROI 规则包含非法枚举值: dir={r.direction_mode}, parity={r.layer_parity}, match={r.match_mode}, kind={r.vector_kind}")
            for nm in ("xmin_mm", "xmax_mm", "ymin_mm", "ymax_mm", "direction_angle_deg"):
                _check_opt_num(getattr(r, nm), f"roi.{nm}")
            _validate_rule_payload_nums(r, "roi")
            roi_rules.append(r)

        template_rules: List[LayerTemplateRule] = []
        for item in data.get("template_rules", []):
            d = dict(item)
            legacy_rev = d.pop("reverse_dir", None)
            if bool(legacy_rev) and d.get("direction_mode", "keep") == "keep":
                d["direction_mode"] = "reverse"
            if d.get("bbox_mm") is not None:
                b = d["bbox_mm"]
                d["bbox_mm"] = (float(b[0]), float(b[1]), float(b[2]), float(b[3]))
            try:
                r = LayerTemplateRule(**d)
            except TypeError as exc:
                raise ValueError(f"模板规则字段非法: {exc}") from exc
            if r.target_layer_start > r.target_layer_end or r.target_layer_start < 1:
                raise ValueError(f"模板规则层区间非法: [{r.target_layer_start}, {r.target_layer_end}]")
            if r.direction_mode not in valid_dir or r.layer_parity not in valid_parity or r.vector_kind not in valid_kind or r.match_by not in valid_tpl_match:
                raise ValueError(f"模板规则包含非法枚举值: dir={r.direction_mode}, parity={r.layer_parity}, match_by={r.match_by}, kind={r.vector_kind}")
            _check_opt_num(r.direction_angle_deg, "template.direction_angle_deg")
            if r.bbox_mm is not None and not all(math.isfinite(float(c)) for c in r.bbox_mm):
                raise ValueError("模板规则 bbox_mm 必须为有限数值。")
            _validate_rule_payload_nums(r, "template")
            template_rules.append(r)

        region_rules: List[RegionStrategyRule] = []
        for item in data.get("region_strategy_rules", []):
            d = dict(item)
            d["polygon_xy_mm"] = _parse_optional_polygon(d.get("polygon_xy_mm"))
            try:
                r = RegionStrategyRule(**d)
            except TypeError as exc:
                raise ValueError(f"区域策略规则字段非法: {exc}") from exc
            if r.layer_start > r.layer_end or r.layer_start < 1:
                raise ValueError(f"区域策略规则层区间非法: [{r.layer_start}, {r.layer_end}]")
            if r.target_strategy not in valid_strat or r.angle_mode not in valid_ang or r.direction_mode not in valid_dir or r.layer_parity not in valid_parity:
                raise ValueError(f"区域策略规则包含非法枚举值: target={r.target_strategy}, angle={r.angle_mode}, dir={r.direction_mode}")
            for nm in ("xmin_mm", "xmax_mm", "ymin_mm", "ymax_mm", "angle_deg", "direction_angle_deg"):
                _check_opt_num(getattr(r, nm), f"region.{nm}")
            for nm, mn, gt in (("power_w", 0.0, False), ("speed_mm_s", 0.0, True), ("dwell_s", 0.0, True), ("line_offset_mm", 0.005, False), ("spot_offset_x_mm", 0.005, False), ("spot_offset_y_mm", 0.005, False), ("before_wait_s", 0.0, False), ("after_wait_s", 0.0, False), ("overlap_mm", 0.0, False)):
                _check_opt_num(getattr(r, nm), f"region.{nm}", min_val=mn, strict_gt=gt)
            r.effective_zones()
            region_rules.append(r)

        return cls(
            schema_version=str(data.get("schema_version", "2.0")),
            roi_rules=roi_rules,
            template_rules=template_rules,
            region_strategy_rules=region_rules,
        )


def layer_matches_parity(layer_num: int, parity: str) -> bool:
    """判断层号是否符合奇偶层筛选条件。"""
    if parity == "odd" and layer_num % 2 == 0:
        return False
    if parity == "even" and layer_num % 2 == 1:
        return False
    return True


def prepare_roi_geometry(
    xmin_mm: float,
    xmax_mm: float,
    ymin_mm: float,
    ymax_mm: float,
    polygon_xy_mm: Optional[Sequence[Sequence[float]]] = None,
) -> Any:
    """一次性预构建带 1e-6 容差缓冲与 Shapely 空间索引的 ROI 多边形，供逐向量高速复用。"""
    base = build_roi_multipolygon(xmin_mm, xmax_mm, ymin_mm, ymax_mm, polygon_xy_mm)
    buffered = base.buffer(1e-6)
    shapely_prepare(buffered)
    return buffered


def vector_matches_roi(
    vec: ScanVector,
    xmin_mm: float,
    xmax_mm: float,
    ymin_mm: float,
    ymax_mm: float,
    match_mode: RoiMatchMode = "midpoint",
    roi_poly: Optional[Any] = None,
    polygon_xy_mm: Optional[Sequence[Sequence[float]]] = None,
    *,
    prebuffered: bool = False,
) -> bool:
    """判断单条向量是否命中局部坐标矩形或多点折线闭合多边形 ROI。"""
    x1, y1, x2, y2 = vec.effective_endpoints()
    if polygon_xy_mm is not None or (roi_poly is not None and match_mode != "intersects_box"):
        poly = (
            roi_poly
            if roi_poly is not None
            else build_roi_multipolygon(xmin_mm, xmax_mm, ymin_mm, ymax_mm, polygon_xy_mm)
        )
        poly_tol = poly if prebuffered else (poly.buffer(1e-6) if polygon_xy_mm is not None else poly)
        if match_mode == "midpoint":
            mx, my = (x1 + x2) / 2.0, (y1 + y2) / 2.0
            return bool(poly_tol.covers(Point(mx, my)))
        if match_mode == "any_endpoint":
            return bool(poly_tol.covers(Point(x1, y1)) or poly_tol.covers(Point(x2, y2)))
        if vec.is_spot:
            return bool(poly_tol.covers(Point(x1, y1)))
        return bool(poly_tol.intersects(LineString([(x1, y1), (x2, y2)])))

    xlo, xhi = min(xmin_mm, xmax_mm), max(xmin_mm, xmax_mm)
    ylo, yhi = min(ymin_mm, ymax_mm), max(ymin_mm, ymax_mm)
    if match_mode == "midpoint":
        mx, my = (x1 + x2) / 2.0, (y1 + y2) / 2.0
        return (xlo - 1e-6 <= mx <= xhi + 1e-6) and (ylo - 1e-6 <= my <= yhi + 1e-6)
    if match_mode == "any_endpoint":
        p1_in = (xlo - 1e-6 <= x1 <= xhi + 1e-6) and (ylo - 1e-6 <= y1 <= yhi + 1e-6)
        p2_in = (xlo - 1e-6 <= x2 <= xhi + 1e-6) and (ylo - 1e-6 <= y2 <= yhi + 1e-6)
        return p1_in or p2_in
    poly = roi_poly if roi_poly is not None else shapely_box(xlo - 1e-6, ylo - 1e-6, xhi + 1e-6, yhi + 1e-6)
    if not prebuffered and roi_poly is not None:
        poly = roi_poly.buffer(1e-6)
    if vec.is_spot:
        return bool(poly.covers(Point(x1, y1)))
    return bool(poly.intersects(LineString([(x1, y1), (x2, y2)])))


def apply_direction_and_order(
    vectors: Sequence[ScanVector],
    indices: Sequence[int],
    *,
    direction_mode: DirectionMode = "keep",
    direction_angle_deg: float = 0.0,
    reverse_order: bool = False,
) -> None:
    """对选中向量集合执行线扫方向调整（反向/统一单向/蛇形往返）及执行序整体倒置。"""
    valid_idx = [i for i in dict.fromkeys(indices) if 0 <= i < len(vectors)]
    if not valid_idx:
        return
    ordered_idx = sorted(valid_idx, key=lambda i: (vectors[i].exec_order, vectors[i].vec_id))
    eff_mode = direction_mode

    if eff_mode == "reverse":
        for i in ordered_idx:
            vec = vectors[i]
            if not vec.is_spot:
                vec.reverse_dir = not vec.reverse_dir
    elif eff_mode == "align_angle":
        rad = math.radians(float(direction_angle_deg))
        ux, uy = math.cos(rad), math.sin(rad)
        for i in ordered_idx:
            vec = vectors[i]
            if vec.is_spot:
                continue
            x1, y1, x2, y2 = vec.effective_endpoints()
            dx, dy = x2 - x1, y2 - y1
            dot = dx * ux + dy * uy
            cross = ux * dy - uy * dx
            if dot < -1e-9 or (abs(dot) <= 1e-9 and cross < 0.0):
                vec.reverse_dir = not vec.reverse_dir
    elif eff_mode == "serpentine":
        prev_d: Optional[Tuple[float, float]] = None
        for i in ordered_idx:
            vec = vectors[i]
            if vec.is_spot:
                continue
            x1, y1, x2, y2 = vec.effective_endpoints()
            dx, dy = x2 - x1, y2 - y1
            if math.hypot(dx, dy) <= 1e-9:
                continue
            if prev_d is not None and (dx * prev_d[0] + dy * prev_d[1]) > 1e-9:
                vec.reverse_dir = not vec.reverse_dir
                dx, dy = -dx, -dy
            prev_d = (dx, dy)

    if reverse_order and len(ordered_idx) >= 2:
        # 保留多轮切片轮末冷却等待（反转后迁移至新轮末），并按原执行序位置互换顺序
        if isinstance(vectors, list):
            ordered_objs = [vectors[i] for i in ordered_idx]
            orig_pos = {id(v): pos for pos, v in enumerate(vectors)}
            vectors.sort(key=lambda v: (v.exec_order, v.vec_id, orig_pos[id(v)]))
            for seq_no, vec in enumerate(vectors, start=1):
                vec.exec_order = seq_no
            idx_by_obj = {id(v): i for i, v in enumerate(vectors)}
            ordered_idx = sorted((idx_by_obj[id(v)] for v in ordered_objs))
            if vectors[ordered_idx[-1]].round_id > 0 and len({vectors[i].round_id for i in ordered_idx}) == 1:
                base_aw = vectors[ordered_idx[0]].after_wait_s
                tail_aw = vectors[ordered_idx[-1]].after_wait_s
                if tail_aw > base_aw + 1e-9 and all(abs(vectors[i].after_wait_s - base_aw) <= 1e-9 for i in ordered_idx[:-1]):
                    excess = tail_aw - base_aw
                    vectors[ordered_idx[-1]].after_wait_s = base_aw
                    vectors[ordered_idx[0]].after_wait_s += excess
            slots = [vectors[i].exec_order for i in ordered_idx]
            for idx_pos, new_slot in zip(ordered_idx, reversed(slots)):
                vectors[idx_pos].exec_order = new_slot
            vectors.sort(key=lambda v: (v.exec_order, v.vec_id))
            for seq_no, vec in enumerate(vectors, start=1):
                vec.exec_order = seq_no
        else:
            slots = list(range(len(ordered_idx)))
            base_orders = sorted({vectors[i].exec_order for i in ordered_idx})
            if len(base_orders) == len(ordered_idx):
                slots = base_orders
            for idx_pos, new_slot in zip(ordered_idx, reversed(slots)):
                vectors[idx_pos].exec_order = new_slot
