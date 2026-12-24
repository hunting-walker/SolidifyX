"""Web API 逐向量编辑、空间 ROI（矩形/多点折线）与区域策略重规划 Pydantic 校验模型。"""

from __future__ import annotations

import math
from typing import List, Literal, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..models import SUSPICIOUS_DWELL_MAX_S
from ..engine.region_rules import (
    ALLOWED_REGION_ZONES,
    AngleMode,
    DEFAULT_REGION_ZONES,
    DirectionMode,
    EditMode,
    LayerParity,
    RegionStrategyTarget,
    RoiMatchMode,
    TemplateMatchBy,
    VectorKindFilter,
)


# === 通用校验辅助 ===


def ensure_finite_opt(v: Optional[float]) -> Optional[float]:
    """校验可选浮点数非 NaN/Inf，供各请求模型复用。"""
    if v is not None and not math.isfinite(float(v)):
        raise ValueError("数值必须为有限浮点数。")
    return v


_ALL_ZONES = ("contour", "core", "downskin", "upskin", "thinwall", "support")


def _validate_polygon_xy(
    pts: Optional[List[Tuple[float, float]]],
) -> Optional[List[Tuple[float, float]]]:
    """校验闭合多边形 ROI 顶点数量（3~2048）与坐标有限性。"""
    if pts is None:
        return None
    if len(pts) < 3 or len(pts) > 2048:
        raise ValueError("多点折线闭合 ROI 顶点数须在 3~2048 之间。")
    for x, y in pts:
        if not (math.isfinite(float(x)) and math.isfinite(float(y))):
            raise ValueError(f"多边形顶点存在非有限坐标: ({x}, {y})。")
    return [(float(x), float(y)) for x, y in pts]


# === 单层逐向量批量编辑请求 ===


class LayerBatchEditReq(BaseModel):
    """单零件单层的逐向量参数/方向/顺序/启停批量编辑请求（禁止未知字段）。"""

    model_config = ConfigDict(extra="forbid")
    project_dir: str
    part_id: int = Field(ge=1)
    layer_num: int = Field(ge=1)
    vec_ids: List[int] = Field(min_length=1, max_length=50_000)
    power_mode: EditMode = "keep"
    power_val: float = 0.0
    power_end_val: float = 0.0
    speed_mode: EditMode = "keep"
    speed_val: float = 0.0
    speed_end_val: float = 0.0
    before_wait_s: Optional[float] = Field(default=None, ge=0.0)
    after_wait_s: Optional[float] = Field(default=None, ge=0.0)
    reverse_dir: bool = False
    direction_mode: DirectionMode = "keep"
    direction_angle_deg: float = 0.0
    reverse_order: bool = False
    enabled: Optional[bool] = None

    @model_validator(mode="after")
    def _check_finite(self) -> "LayerBatchEditReq":
        if any(v < 1 for v in self.vec_ids):
            raise ValueError("vec_ids 中所有编号必须 >= 1。")
        for fv in (
            self.power_val,
            self.power_end_val,
            self.speed_val,
            self.speed_end_val,
            self.before_wait_s,
            self.after_wait_s,
            self.direction_angle_deg,
        ):
            ensure_finite_opt(fv)
        if self.power_mode != "keep" and (self.power_val < 0.0 or (self.power_mode == "ramp" and self.power_end_val < 0.0)):
            raise ValueError("power_mode != 'keep' 时功率参数必须 >= 0。")
        if self.speed_mode != "keep" and (self.speed_val <= 0.0 or (self.speed_mode == "ramp" and self.speed_end_val <= 0.0)):
            raise ValueError("speed_mode != 'keep' 时速度/驻留参数必须 > 0。")
        return self


# === 跨层覆盖与区域策略重规划请求 ===


class RoiOverrideRuleReq(BaseModel):
    """按 2D 矩形或多点折线 ROI 跨层覆盖轨迹参数与方向的规则请求。"""

    model_config = ConfigDict(extra="forbid")
    part_id: int = Field(ge=1)
    layer_start: int = Field(ge=1, le=1_000_000)
    layer_end: int = Field(ge=1, le=1_000_000)
    xmin_mm: float
    xmax_mm: float
    ymin_mm: float
    ymax_mm: float
    polygon_xy_mm: Optional[List[Tuple[float, float]]] = None
    zones: List[str] = []
    match_mode: RoiMatchMode = "midpoint"
    layer_parity: LayerParity = "all"
    vector_kind: VectorKindFilter = "all"
    power_w: Optional[float] = Field(default=None, ge=0.0)
    speed_or_dwell: Optional[float] = Field(default=None, gt=0.0)
    power_scale: Optional[float] = Field(default=None, ge=0.0)
    speed_scale: Optional[float] = Field(default=None, gt=0.0)
    before_wait_s: Optional[float] = Field(default=None, ge=0.0)
    after_wait_s: Optional[float] = Field(default=None, ge=0.0)
    reverse_dir: bool = False
    direction_mode: DirectionMode = "keep"
    direction_angle_deg: float = 0.0
    reverse_order: bool = False
    enabled: Optional[bool] = None
    note: str = Field(default="", max_length=500)

    @field_validator("polygon_xy_mm")
    @classmethod
    def _check_poly(cls, v: Optional[List[Tuple[float, float]]]) -> Optional[List[Tuple[float, float]]]:
        return _validate_polygon_xy(v)

    @model_validator(mode="after")
    def _check_roi(self) -> "RoiOverrideRuleReq":
        if self.layer_start > self.layer_end:
            raise ValueError(f"ROI 层区间非法: layer_start={self.layer_start} > layer_end={self.layer_end}")
        bad_z = [z for z in self.zones if z not in _ALL_ZONES]
        if bad_z:
            raise ValueError(f"ROI zones 包含非法分区: {bad_z}")
        for fv in (
            self.xmin_mm,
            self.xmax_mm,
            self.ymin_mm,
            self.ymax_mm,
            self.power_w,
            self.speed_or_dwell,
            self.power_scale,
            self.speed_scale,
            self.before_wait_s,
            self.after_wait_s,
            self.direction_angle_deg,
        ):
            ensure_finite_opt(fv)
        return self


class LayerTemplateRuleReq(BaseModel):
    """从参考层提取 `vec_id`/分区模板并跨层广播覆盖的规则请求。"""

    model_config = ConfigDict(extra="forbid")
    part_id: int = Field(ge=1)
    source_layer: int = Field(ge=1, le=1_000_000)
    target_layer_start: int = Field(ge=1, le=1_000_000)
    target_layer_end: int = Field(ge=1, le=1_000_000)
    match_by: TemplateMatchBy = "vec_id"
    match_vec_ids: List[int] = Field(default_factory=list, max_length=50_000)
    match_zone: Optional[str] = None
    bbox_mm: Optional[Tuple[float, float, float, float]] = None
    layer_parity: LayerParity = "all"
    vector_kind: VectorKindFilter = "all"
    power_w: Optional[float] = Field(default=None, ge=0.0)
    speed_or_dwell: Optional[float] = Field(default=None, gt=0.0)
    power_scale: Optional[float] = Field(default=None, ge=0.0)
    speed_scale: Optional[float] = Field(default=None, gt=0.0)
    before_wait_s: Optional[float] = Field(default=None, ge=0.0)
    after_wait_s: Optional[float] = Field(default=None, ge=0.0)
    reverse_dir: bool = False
    direction_mode: DirectionMode = "keep"
    direction_angle_deg: float = 0.0
    reverse_order: bool = False
    enabled: Optional[bool] = None
    note: str = Field(default="", max_length=500)

    @field_validator("bbox_mm")
    @classmethod
    def _check_bbox(
        cls, v: Optional[Tuple[float, float, float, float]]
    ) -> Optional[Tuple[float, float, float, float]]:
        if v is not None:
            for c in v:
                ensure_finite_opt(c)
        return v

    @model_validator(mode="after")
    def _check_tpl(self) -> "LayerTemplateRuleReq":
        if self.target_layer_start > self.target_layer_end:
            raise ValueError(f"模板层区间非法: {self.target_layer_start} > {self.target_layer_end}")
        if any(v < 1 for v in self.match_vec_ids):
            raise ValueError("match_vec_ids 中所有编号必须 >= 1。")
        if self.match_zone is not None and self.match_zone not in _ALL_ZONES:
            raise ValueError(f"模板 match_zone 非法: {self.match_zone}")
        for fv in (
            self.power_w,
            self.speed_or_dwell,
            self.power_scale,
            self.speed_scale,
            self.before_wait_s,
            self.after_wait_s,
            self.direction_angle_deg,
        ):
            ensure_finite_opt(fv)
        return self


class RegionStrategyRuleReq(BaseModel):
    """局部区域填充策略重规划规则请求（限内部填充区，驻留时间受异常上限保护）。"""

    model_config = ConfigDict(extra="forbid")
    part_id: int = Field(ge=1)
    layer_start: int = Field(ge=1, le=1_000_000)
    layer_end: int = Field(ge=1, le=1_000_000)
    xmin_mm: float = 0.0
    xmax_mm: float = 0.0
    ymin_mm: float = 0.0
    ymax_mm: float = 0.0
    polygon_xy_mm: Optional[List[Tuple[float, float]]] = None
    zones: List[str] = Field(default_factory=lambda: list(DEFAULT_REGION_ZONES))
    layer_parity: LayerParity = "all"
    target_strategy: RegionStrategyTarget = "keep"
    angle_mode: AngleMode = "inherit"
    angle_deg: float = 0.0
    direction_mode: DirectionMode = "keep"
    direction_angle_deg: float = 0.0
    reverse_order: bool = False
    power_w: Optional[float] = Field(default=None, ge=0.0)
    speed_mm_s: Optional[float] = Field(default=None, gt=0.0)
    dwell_s: Optional[float] = Field(default=None, gt=0.0, le=SUSPICIOUS_DWELL_MAX_S)
    line_offset_mm: Optional[float] = Field(default=None, ge=0.005)
    spot_offset_x_mm: Optional[float] = Field(default=None, ge=0.005)
    spot_offset_y_mm: Optional[float] = Field(default=None, ge=0.005)
    before_wait_s: Optional[float] = Field(default=None, ge=0.0)
    after_wait_s: Optional[float] = Field(default=None, ge=0.0)
    overlap_mm: Optional[float] = Field(default=None, ge=0.0)
    note: str = Field(default="", max_length=500)

    @field_validator("polygon_xy_mm")
    @classmethod
    def _check_poly(cls, v: Optional[List[Tuple[float, float]]]) -> Optional[List[Tuple[float, float]]]:
        return _validate_polygon_xy(v)

    @model_validator(mode="after")
    def _check_region(self) -> "RegionStrategyRuleReq":
        if self.layer_start > self.layer_end:
            raise ValueError(f"区域策略层区间非法: layer_start={self.layer_start} > layer_end={self.layer_end}")
        bad_zones = [z for z in self.zones if z not in ALLOWED_REGION_ZONES]
        if bad_zones:
            raise ValueError(f"区域策略仅支持内部填充区 {list(ALLOWED_REGION_ZONES)}，当前包含: {bad_zones}")
        for fv in (
            self.xmin_mm,
            self.xmax_mm,
            self.ymin_mm,
            self.ymax_mm,
            self.angle_deg,
            self.direction_angle_deg,
            self.power_w,
            self.speed_mm_s,
            self.dwell_s,
            self.line_offset_mm,
            self.spot_offset_x_mm,
            self.spot_offset_y_mm,
            self.before_wait_s,
            self.after_wait_s,
            self.overlap_mm,
        ):
            ensure_finite_opt(fv)
        return self


class RulesApplyReq(BaseModel):
    """跨层规则增删/清空统一入口请求模型。"""

    model_config = ConfigDict(extra="forbid")
    project_dir: str
    action: Literal["add_roi", "add_template", "add_region_strategy", "remove_rule", "clear"]
    roi_rule: Optional[RoiOverrideRuleReq] = None
    template_rule: Optional[LayerTemplateRuleReq] = None
    region_strategy_rule: Optional[RegionStrategyRuleReq] = None
    remove_kind: Optional[Literal["roi", "template", "region_strategy"]] = None
    remove_index: Optional[int] = Field(default=None, ge=0)
    restore_layers: bool = False
