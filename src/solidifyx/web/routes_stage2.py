"""SolidifyX v2.0 Stage 2 APIRouter：CSV 双向配置、CLI 预检、DoE、逐向量/ROI 精调与五维评测。"""

from __future__ import annotations

import math
import os
from contextlib import nullcontext
from typing import Any, Dict, List, Literal, Optional, Tuple

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..csv_presets import DEFAULT_PRESET_KEY
from ..csv_schema import get_config_schema
from ..io_utils import validate_local_path_safe, validate_project_name
from ..override_rules import EditMode, LayerParity, RoiMatchMode, TemplateMatchBy, VectorKindFilter
from ..project_init import (
    create_project_from_cli_specs,
    inspect_cli_batch,
    preview_project_from_cli_specs,
)
from .config_service import (
    apply_preset_payload,
    generate_doe_grid_payload,
    get_default_config_payload,
    inspect_cli_payload,
    load_csv_config_payload,
    preview_config_layout_payload,
    save_csv_config_payload,
)
from .edit_service import (
    apply_project_rule_payload,
    batch_edit_layer_vectors,
    evaluate_project_metrics_payload,
    get_project_rules_payload,
)
from .jobs import BuildJobManager, TooManyJobsError
from .security import ProjectLockManager

MAX_DOE_CELLS = 100


def _ensure_finite(v: Optional[float]) -> Optional[float]:
    if v is not None and not math.isfinite(float(v)):
        raise ValueError("数值必须为有限浮点数。")
    return v


class CliInspectReq(BaseModel):
    cli_path: str
    csv_path: str = ""


class CliBatchInspectReq(BaseModel):
    cli_paths: List[str] = []
    directory: Optional[str] = None


class InitFromCliReq(BaseModel):
    project_name: str = "solidifyx_project"
    save_dir: str = "output"
    parts_specs: List[Dict[str, Any]]
    layout_mode: Literal["keep_magics", "auto_grid", "doe_grid"] = "keep_magics"
    doe_params: Optional[Dict[str, Any]] = None
    preset_key: str = DEFAULT_PRESET_KEY
    plate_xy_mm: List[float] = [100.0, 100.0]
    layer_thickness_um: Optional[float] = None
    quick_overrides: Optional[Dict[str, Any]] = None
    copy_cli_into_project: bool = False
    path_mode: Literal["relative", "absolute"] = "relative"
    gap_x_mm: float = 5.0
    gap_y_mm: float = 5.0


class CsvPathOnlyReq(BaseModel):
    csv_path: str


class SaveCsvConfigReq(BaseModel):
    csv_path: str
    global_config: Dict[str, Any]
    parts: List[Dict[str, Any]]
    path_mode: Literal["relative", "absolute"] = "relative"


class PreviewLayoutReq(BaseModel):
    csv_path: str = ""
    global_config: Dict[str, Any]
    parts: List[Dict[str, Any]]
    skip_layout: bool = False


class ApplyPresetReq(BaseModel):
    part: Dict[str, Any]
    preset_key: str


class DoeGridReq(BaseModel):
    part: Dict[str, Any]
    rows: int = Field(default=2, ge=1, le=50)
    cols: int = Field(default=2, ge=1, le=50)
    gap_x_mm: float = Field(default=5.0, ge=0.0)
    gap_y_mm: float = Field(default=5.0, ge=0.0)
    delta_power_row_w: float = 10.0
    delta_speed_col: Optional[float] = None
    start_part_id: int = Field(default=1, ge=1)
    csv_path: str = ""

    @model_validator(mode="after")
    def _check_doe(self) -> "DoeGridReq":
        if self.rows * self.cols > MAX_DOE_CELLS:
            raise ValueError(f"DoE 阵列总数 {self.rows}x{self.cols} 超出上限 {MAX_DOE_CELLS} 件。")
        for fv in (self.gap_x_mm, self.gap_y_mm, self.delta_power_row_w, self.delta_speed_col):
            _ensure_finite(fv)
        return self


class LayerBatchEditReq(BaseModel):
    project_dir: str
    part_id: int = Field(ge=1)
    layer_num: int = Field(ge=1)
    vec_ids: List[int] = Field(min_length=1)
    power_mode: EditMode = "keep"
    power_val: float = 0.0
    power_end_val: float = 0.0
    speed_mode: EditMode = "keep"
    speed_val: float = 0.0
    speed_end_val: float = 0.0
    before_wait_s: Optional[float] = Field(default=None, ge=0.0)
    after_wait_s: Optional[float] = Field(default=None, ge=0.0)
    reverse_dir: bool = False
    enabled: Optional[bool] = None

    @model_validator(mode="after")
    def _check_finite(self) -> "LayerBatchEditReq":
        for fv in (self.power_val, self.power_end_val, self.speed_val, self.speed_end_val, self.before_wait_s, self.after_wait_s):
            _ensure_finite(fv)
        return self


class RoiOverrideRuleReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    part_id: int = Field(ge=1)
    layer_start: int = Field(ge=1)
    layer_end: int = Field(ge=1)
    xmin_mm: float
    xmax_mm: float
    ymin_mm: float
    ymax_mm: float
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
    enabled: Optional[bool] = None
    note: str = ""

    @model_validator(mode="after")
    def _check_roi(self) -> "RoiOverrideRuleReq":
        if self.layer_start > self.layer_end:
            raise ValueError(f"ROI 层区间非法: layer_start={self.layer_start} > layer_end={self.layer_end}")
        for fv in (self.xmin_mm, self.xmax_mm, self.ymin_mm, self.ymax_mm, self.power_w, self.speed_or_dwell, self.power_scale, self.speed_scale, self.before_wait_s, self.after_wait_s):
            _ensure_finite(fv)
        return self


class LayerTemplateRuleReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    part_id: int = Field(ge=1)
    source_layer: int = Field(ge=1)
    target_layer_start: int = Field(ge=1)
    target_layer_end: int = Field(ge=1)
    match_by: TemplateMatchBy = "vec_id"
    match_vec_ids: List[int] = []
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
    enabled: Optional[bool] = None
    note: str = ""

    @field_validator("bbox_mm")
    @classmethod
    def _check_bbox(cls, v: Optional[Tuple[float, float, float, float]]) -> Optional[Tuple[float, float, float, float]]:
        if v is not None:
            for c in v:
                _ensure_finite(c)
        return v

    @model_validator(mode="after")
    def _check_tpl(self) -> "LayerTemplateRuleReq":
        if self.target_layer_start > self.target_layer_end:
            raise ValueError(f"模板层区间非法: {self.target_layer_start} > {self.target_layer_end}")
        for fv in (self.power_w, self.speed_or_dwell, self.power_scale, self.speed_scale, self.before_wait_s, self.after_wait_s):
            _ensure_finite(fv)
        return self


class RulesApplyReq(BaseModel):
    project_dir: str
    action: Literal["add_roi", "add_template", "clear"]
    roi_rule: Optional[RoiOverrideRuleReq] = None
    template_rule: Optional[LayerTemplateRuleReq] = None


class ProjectEvalReq(BaseModel):
    project_dir: str


class BenchmarkStartReq(BaseModel):
    output_dir: str = "output/benchmark_web"
    csv_path: Optional[str] = None
    schemes: Optional[List[str]] = None


def build_stage2_router(
    job_mgr: BuildJobManager,
    project_locks: Optional[ProjectLockManager] = None,
) -> APIRouter:
    """构建并挂载 Stage 2 交互配置、轨迹精调与五维评测全部路由。"""
    router = APIRouter()

    def _lock(target: str) -> Any:
        return project_locks.lock_for(target) if project_locks is not None else nullcontext()

    @router.post("/api/cli/inspect")
    def api_cli_inspect(req: CliInspectReq) -> Dict[str, Any]:
        try:
            return inspect_cli_payload(req.cli_path, csv_path=req.csv_path)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/cli/inspect-batch")
    def api_cli_inspect_batch(req: CliBatchInspectReq) -> Dict[str, Any]:
        try:
            return inspect_cli_batch(cli_paths=req.cli_paths, directory=req.directory)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/project/preview-init")
    def api_project_preview_init(req: InitFromCliReq) -> Dict[str, Any]:
        try:
            px = float(req.plate_xy_mm[0]) if len(req.plate_xy_mm) >= 1 else 100.0
            py = float(req.plate_xy_mm[1]) if len(req.plate_xy_mm) >= 2 else px
            if req.layout_mode == "doe_grid" and isinstance(req.doe_params, dict):
                r_cnt = int(req.doe_params.get("rows", 2))
                c_cnt = int(req.doe_params.get("cols", 2))
                if r_cnt * c_cnt > MAX_DOE_CELLS:
                    raise ValueError(f"DoE 阵列总数 {r_cnt}x{c_cnt} 超出上限 {MAX_DOE_CELLS} 件。")
            return preview_project_from_cli_specs(
                parts_specs=req.parts_specs,
                layout_mode=req.layout_mode,
                doe_params=req.doe_params,
                preset_key=req.preset_key,
                plate_xy_mm=(px, py),
                layer_thickness_um=req.layer_thickness_um,
                quick_overrides=req.quick_overrides,
                gap_x_mm=req.gap_x_mm,
                gap_y_mm=req.gap_y_mm,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/project/init-from-cli")
    def api_project_init_from_cli(req: InitFromCliReq) -> Dict[str, Any]:
        try:
            safe_name = validate_project_name(req.project_name)
            safe_dir = validate_local_path_safe(req.save_dir or "output")
            px = float(req.plate_xy_mm[0]) if len(req.plate_xy_mm) >= 1 else 100.0
            py = float(req.plate_xy_mm[1]) if len(req.plate_xy_mm) >= 2 else px
            if req.layout_mode == "doe_grid" and isinstance(req.doe_params, dict):
                r_cnt = int(req.doe_params.get("rows", 2))
                c_cnt = int(req.doe_params.get("cols", 2))
                if r_cnt * c_cnt > MAX_DOE_CELLS:
                    raise ValueError(f"DoE 阵列总数 {r_cnt}x{c_cnt} 超出上限 {MAX_DOE_CELLS} 件。")
            with _lock(os.path.join(safe_dir, f"{safe_name}_config.csv")):
                return create_project_from_cli_specs(
                    project_name=safe_name,
                    save_dir=safe_dir,
                    parts_specs=req.parts_specs,
                    layout_mode=req.layout_mode,
                    doe_params=req.doe_params,
                    preset_key=req.preset_key,
                    plate_xy_mm=(px, py),
                    layer_thickness_um=req.layer_thickness_um,
                    quick_overrides=req.quick_overrides,
                    copy_cli_into_project=req.copy_cli_into_project,
                    path_mode=req.path_mode,
                    gap_x_mm=req.gap_x_mm,
                    gap_y_mm=req.gap_y_mm,
                )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/api/config/default")
    def api_config_default() -> Dict[str, Any]:
        return get_default_config_payload()

    @router.get("/api/config/schema")
    def api_config_schema() -> Dict[str, Any]:
        return get_config_schema()

    @router.post("/api/config/load")
    def api_config_load(req: CsvPathOnlyReq) -> Dict[str, Any]:
        try:
            return load_csv_config_payload(req.csv_path)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/config/save")
    def api_config_save(req: SaveCsvConfigReq) -> Dict[str, Any]:
        try:
            safe_csv = validate_local_path_safe(req.csv_path, required_exts=(".csv",))
            with _lock(safe_csv):
                return save_csv_config_payload(
                    safe_csv,
                    req.global_config,
                    req.parts,
                    path_mode=req.path_mode,
                )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/config/preview-layout")
    def api_config_preview_layout(req: PreviewLayoutReq) -> Dict[str, Any]:
        try:
            return preview_config_layout_payload(
                global_data=req.global_config,
                parts_data=req.parts,
                csv_path=req.csv_path,
                skip_layout=req.skip_layout,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/config/apply-preset")
    def api_config_apply_preset(req: ApplyPresetReq) -> Dict[str, Any]:
        try:
            return apply_preset_payload(req.part, req.preset_key)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/config/doe-grid")
    def api_config_doe_grid(req: DoeGridReq) -> Dict[str, Any]:
        try:
            return generate_doe_grid_payload(
                part_data=req.part,
                rows=req.rows,
                cols=req.cols,
                gap_x_mm=req.gap_x_mm,
                gap_y_mm=req.gap_y_mm,
                delta_power_row_w=req.delta_power_row_w,
                delta_speed_col=req.delta_speed_col,
                start_part_id=req.start_part_id,
                csv_path=req.csv_path,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/project/layer/edit")
    def api_project_layer_edit(req: LayerBatchEditReq) -> Dict[str, Any]:
        try:
            safe_proj = validate_local_path_safe(req.project_dir)
            with _lock(safe_proj):
                return batch_edit_layer_vectors(
                    project_dir=safe_proj,
                    part_id=req.part_id,
                    layer_num=req.layer_num,
                    vec_ids=req.vec_ids,
                    power_mode=req.power_mode,
                    power_val=req.power_val,
                    power_end_val=req.power_end_val,
                    speed_mode=req.speed_mode,
                    speed_val=req.speed_val,
                    speed_end_val=req.speed_end_val,
                    before_wait_s=req.before_wait_s,
                    after_wait_s=req.after_wait_s,
                    reverse_dir=req.reverse_dir,
                    enabled=req.enabled,
                )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/api/project/rules")
    def api_project_rules(project_dir: str = Query(...)) -> Dict[str, Any]:
        try:
            safe_proj = validate_local_path_safe(project_dir)
            with _lock(safe_proj):
                return get_project_rules_payload(safe_proj)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/project/rules/apply")
    def api_project_rules_apply(req: RulesApplyReq) -> Dict[str, Any]:
        try:
            safe_proj = validate_local_path_safe(req.project_dir)
            with _lock(safe_proj):
                return apply_project_rule_payload(
                    project_dir=safe_proj,
                    action=req.action,
                    roi_rule=req.roi_rule.model_dump() if req.roi_rule is not None else None,
                    template_rule=req.template_rule.model_dump() if req.template_rule is not None else None,
                )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/metrics/evaluate")
    def api_metrics_evaluate(req: ProjectEvalReq) -> Dict[str, Any]:
        try:
            safe_proj = validate_local_path_safe(req.project_dir)
            with _lock(safe_proj):
                return evaluate_project_metrics_payload(safe_proj)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/benchmark/start")
    def api_benchmark_start(req: BenchmarkStartReq) -> Dict[str, Any]:
        try:
            safe_out = validate_local_path_safe(req.output_dir or "output/benchmark_web")
            safe_csv = validate_local_path_safe(req.csv_path, required_exts=(".csv",)) if req.csv_path else None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if safe_csv and not os.path.isfile(safe_csv):
            raise HTTPException(status_code=404, detail=f"未找到配置文件: {req.csv_path}")
        try:
            job = job_mgr.start_benchmark(
                output_dir=safe_out,
                csv_path=safe_csv,
                schemes=req.schemes,
            )
            return {"job_id": job.job_id}
        except TooManyJobsError as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc

    return router
