"""SolidifyX v2.0 Stage 2 APIRouter：CSV 双向配置、CLI 预检、DoE、逐向量/ROI 精调与五维评测。"""

from __future__ import annotations

import math
import os
from contextlib import nullcontext
from typing import Any, Dict, List, Literal, Optional, Tuple

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field, model_validator

from ..reporting.benchmark_runner import resolve_scheme_name
from ..config.csv_presets import DEFAULT_PRESET_KEY
from ..config.csv_schema import get_config_schema
from ..utils.io_utils import validate_local_path_safe, validate_project_name
from ..config.project_init import (
    create_project_from_cli_specs,
    inspect_cli_batch,
    preview_project_from_cli_specs,
    sanitize_project_stem,
)
from ..user.user_store import record_recent_csv, resolve_preset_for_init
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
from .rules_schemas import LayerBatchEditReq, RulesApplyReq, ensure_finite_opt as _ensure_finite
from .security import ProjectLockManager, to_http_exception as _http_err

# 单次 DoE 正交阵列最大允许零件数，防止误操作生成巨型配置文件
MAX_DOE_CELLS = 100


# === CLI 预检与向导初始化请求模型 ===


class CliInspectReq(BaseModel):
    """单个 `.cli` 切片元信息预检请求。"""

    cli_path: str
    csv_path: str = ""


class CliBatchInspectReq(BaseModel):
    """批量 `.cli` 或目录扫描预检请求（上限 200 个文件）。"""

    cli_paths: List[str] = Field(default_factory=list, max_length=200)
    directory: Optional[str] = None


class InitFromCliReq(BaseModel):
    """向导步骤 2 预览与步骤 4 落盘共用的工程初始化请求模型。"""

    project_name: str = "solidifyx_project"
    save_dir: str = "output"
    parts_specs: List[Dict[str, Any]] = Field(max_length=200)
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

    @model_validator(mode="after")
    def _check_init(self) -> "InitFromCliReq":
        if not self.plate_xy_mm or any(not math.isfinite(float(x)) or float(x) <= 0.0 for x in self.plate_xy_mm[:2]):
            raise ValueError("plate_xy_mm 必须为正有限数值。")
        if not math.isfinite(self.gap_x_mm) or self.gap_x_mm < 0.0 or not math.isfinite(self.gap_y_mm) or self.gap_y_mm < 0.0:
            raise ValueError("gap_x_mm / gap_y_mm 必须为非负有限数值。")
        if self.layer_thickness_um is not None and (not math.isfinite(self.layer_thickness_um) or self.layer_thickness_um <= 0.0):
            raise ValueError("layer_thickness_um 必须为正有限数值。")
        return self


# === CSV 配置与 DoE 请求模型 ===


class CsvPathOnlyReq(BaseModel):
    """仅携带配置 CSV 路径的加载请求。"""

    csv_path: str


class SaveCsvConfigReq(BaseModel):
    """全量保存全局与零件配置至 CSV 的请求（上限 200 个零件）。"""

    csv_path: str
    global_config: Dict[str, Any]
    parts: List[Dict[str, Any]] = Field(max_length=200)
    path_mode: Literal["relative", "absolute"] = "relative"


class PreviewLayoutReq(BaseModel):
    """内存级配置校验与基板排布预览请求。"""

    csv_path: str = ""
    global_config: Dict[str, Any]
    parts: List[Dict[str, Any]] = Field(max_length=200)
    skip_layout: bool = False


class ApplyPresetReq(BaseModel):
    """向单个零件草稿套用内置或自定义预设的请求。"""

    part: Dict[str, Any]
    preset_key: str
    time_decimal_places: Optional[int] = Field(default=None, ge=3, le=6)


class DoeGridReq(BaseModel):
    """基于模板零件生成正交工艺阵列（rows × cols <= 100）的请求。"""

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


# === 评测与多策略 Benchmark 请求模型 ===


class ProjectEvalReq(BaseModel):
    """单工程五维工艺指标评估请求。"""

    project_dir: str


class BenchmarkStartReq(BaseModel):
    """多策略对比评测异步任务启动请求（最多 8 组方案）。"""

    output_dir: str = "output/benchmark_web"
    csv_path: Optional[str] = None
    schemes: Optional[List[str]] = Field(default=None, max_length=8)


def build_stage2_router(
    job_mgr: BuildJobManager,
    project_locks: Optional[ProjectLockManager] = None,
) -> APIRouter:
    """构建并挂载 Stage 2 交互配置、轨迹精调与五维评测全部路由。"""
    router = APIRouter()

    def _lock(target: str) -> Any:
        return project_locks.acquire_for(target, timeout=2.0) if project_locks is not None else nullcontext()

    def _validate_specs_paths(specs: List[Dict[str, Any]]) -> None:
        for spec in specs:
            raw_cli = str(spec.get("cli_file_path", "") or "").strip()
            if raw_cli:
                validate_local_path_safe(raw_cli, required_exts=(".cli",))
            raw_sup = str(spec.get("support_cli_file_path", "") or "").strip()
            if raw_sup:
                validate_local_path_safe(raw_sup, required_exts=(".cli",))

    @router.post("/api/cli/inspect")
    def api_cli_inspect(req: CliInspectReq) -> Dict[str, Any]:
        try:
            return inspect_cli_payload(req.cli_path, csv_path=req.csv_path)
        except Exception as exc:
            raise _http_err(exc) from exc

    @router.post("/api/cli/inspect-batch")
    def api_cli_inspect_batch(req: CliBatchInspectReq) -> Dict[str, Any]:
        try:
            safe_clis = [validate_local_path_safe(p, required_exts=(".cli",)) for p in req.cli_paths if str(p).strip()]
            safe_dir = validate_local_path_safe(req.directory) if (req.directory and req.directory.strip()) else None
            return inspect_cli_batch(cli_paths=safe_clis, directory=safe_dir)
        except Exception as exc:
            raise _http_err(exc) from exc

    @router.post("/api/project/preview-init")
    def api_project_preview_init(req: InitFromCliReq) -> Dict[str, Any]:
        try:
            _validate_specs_paths(req.parts_specs)
            px = float(req.plate_xy_mm[0]) if len(req.plate_xy_mm) >= 1 else 100.0
            py = float(req.plate_xy_mm[1]) if len(req.plate_xy_mm) >= 2 else px
            if req.layout_mode == "doe_grid" and isinstance(req.doe_params, dict):
                r_cnt = int(req.doe_params.get("rows", 2))
                c_cnt = int(req.doe_params.get("cols", 2))
                if r_cnt * c_cnt > MAX_DOE_CELLS:
                    raise ValueError(f"DoE 阵列总数 {r_cnt}x{c_cnt} 超出上限 {MAX_DOE_CELLS} 件。")
            eff_preset, custom_fields = resolve_preset_for_init(req.preset_key)
            return preview_project_from_cli_specs(
                parts_specs=req.parts_specs,
                layout_mode=req.layout_mode,
                doe_params=req.doe_params,
                preset_key=eff_preset,
                plate_xy_mm=(px, py),
                layer_thickness_um=req.layer_thickness_um,
                quick_overrides=req.quick_overrides,
                gap_x_mm=req.gap_x_mm,
                gap_y_mm=req.gap_y_mm,
                custom_preset_fields=custom_fields,
            )
        except Exception as exc:
            raise _http_err(exc) from exc

    @router.post("/api/project/init-from-cli")
    def api_project_init_from_cli(req: InitFromCliReq) -> Dict[str, Any]:
        try:
            _validate_specs_paths(req.parts_specs)
            safe_name = sanitize_project_stem(validate_project_name(req.project_name))
            safe_dir = validate_local_path_safe(req.save_dir or "output")
            px = float(req.plate_xy_mm[0]) if len(req.plate_xy_mm) >= 1 else 100.0
            py = float(req.plate_xy_mm[1]) if len(req.plate_xy_mm) >= 2 else px
            if req.layout_mode == "doe_grid" and isinstance(req.doe_params, dict):
                r_cnt = int(req.doe_params.get("rows", 2))
                c_cnt = int(req.doe_params.get("cols", 2))
                if r_cnt * c_cnt > MAX_DOE_CELLS:
                    raise ValueError(f"DoE 阵列总数 {r_cnt}x{c_cnt} 超出上限 {MAX_DOE_CELLS} 件。")
            eff_preset, custom_fields = resolve_preset_for_init(req.preset_key)
            cfg_target = os.path.join(safe_dir, f"{safe_name}_config.csv")
            slices_target = os.path.join(safe_dir, f"{safe_name}_slices")
            # 同时锁定配置文件与拷贝切片目录，避免并发初始化交叉写入
            lock_ctx = (
                project_locks.acquire_many([cfg_target, slices_target], timeout=2.0)
                if project_locks is not None
                else nullcontext()
            )
            with lock_ctx:
                res = create_project_from_cli_specs(
                    project_name=safe_name,
                    save_dir=safe_dir,
                    parts_specs=req.parts_specs,
                    layout_mode=req.layout_mode,
                    doe_params=req.doe_params,
                    preset_key=eff_preset,
                    plate_xy_mm=(px, py),
                    layer_thickness_um=req.layer_thickness_um,
                    quick_overrides=req.quick_overrides,
                    copy_cli_into_project=req.copy_cli_into_project,
                    path_mode=req.path_mode,
                    gap_x_mm=req.gap_x_mm,
                    gap_y_mm=req.gap_y_mm,
                    custom_preset_fields=custom_fields,
                )
            record_recent_csv(res["csv_path"])
            return res
        except Exception as exc:
            raise _http_err(exc) from exc

    @router.get("/api/config/default")
    def api_config_default() -> Dict[str, Any]:
        return get_default_config_payload()

    @router.get("/api/config/schema")
    def api_config_schema() -> Dict[str, Any]:
        return get_config_schema()

    @router.post("/api/config/load")
    def api_config_load(req: CsvPathOnlyReq) -> Dict[str, Any]:
        try:
            safe_csv = validate_local_path_safe(req.csv_path, required_exts=(".csv",))
            with _lock(safe_csv):
                res = load_csv_config_payload(safe_csv)
            record_recent_csv(res["csv_path"])
            return res
        except Exception as exc:
            raise _http_err(exc) from exc

    @router.post("/api/config/save")
    def api_config_save(req: SaveCsvConfigReq) -> Dict[str, Any]:
        try:
            safe_csv = validate_local_path_safe(req.csv_path, required_exts=(".csv",))
            with _lock(safe_csv):
                res = save_csv_config_payload(
                    safe_csv,
                    req.global_config,
                    req.parts,
                    path_mode=req.path_mode,
                )
            record_recent_csv(res["csv_path"])
            return res
        except Exception as exc:
            raise _http_err(exc) from exc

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
            raise _http_err(exc) from exc

    @router.post("/api/config/apply-preset")
    def api_config_apply_preset(req: ApplyPresetReq) -> Dict[str, Any]:
        try:
            return apply_preset_payload(req.part, req.preset_key, time_decimal_places=req.time_decimal_places)
        except Exception as exc:
            raise _http_err(exc) from exc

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
            raise _http_err(exc) from exc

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
                    direction_mode=req.direction_mode,
                    direction_angle_deg=req.direction_angle_deg,
                    reverse_order=req.reverse_order,
                    enabled=req.enabled,
                )
        except Exception as exc:
            raise _http_err(exc) from exc

    @router.get("/api/project/rules")
    def api_project_rules(project_dir: str = Query(...)) -> Dict[str, Any]:
        try:
            safe_proj = validate_local_path_safe(project_dir)
            with _lock(safe_proj):
                return get_project_rules_payload(safe_proj)
        except Exception as exc:
            raise _http_err(exc) from exc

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
                    region_strategy_rule=(
                        req.region_strategy_rule.model_dump()
                        if req.region_strategy_rule is not None
                        else None
                    ),
                    remove_kind=req.remove_kind,
                    remove_index=req.remove_index,
                    restore_layers=req.restore_layers,
                )
        except Exception as exc:
            raise _http_err(exc) from exc

    @router.post("/api/metrics/evaluate")
    def api_metrics_evaluate(req: ProjectEvalReq) -> Dict[str, Any]:
        try:
            safe_proj = validate_local_path_safe(req.project_dir)
            with _lock(safe_proj):
                return evaluate_project_metrics_payload(safe_proj)
        except Exception as exc:
            raise _http_err(exc) from exc

    @router.post("/api/benchmark/start")
    def api_benchmark_start(req: BenchmarkStartReq) -> Dict[str, Any]:
        try:
            safe_out = validate_local_path_safe(req.output_dir or "output/benchmark_web")
            safe_csv = validate_local_path_safe(req.csv_path, required_exts=(".csv",)) if req.csv_path else None
            # 统一将历史方案别名映射为规范 Key，并按首次出现顺序去重
            eff_schemes = (
                list(dict.fromkeys(resolve_scheme_name(s) for s in req.schemes))
                if req.schemes
                else None
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if safe_csv and not os.path.isfile(safe_csv):
            raise HTTPException(status_code=404, detail=f"未找到配置文件: {req.csv_path}")
        try:
            job = job_mgr.start_benchmark(
                output_dir=safe_out,
                csv_path=safe_csv,
                schemes=eff_schemes,
            )
            return {"job_id": job.job_id}
        except TooManyJobsError as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc

    return router
