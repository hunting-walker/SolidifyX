import React, { useEffect, useState } from "react";
import {
  fetchPresets,
  initProjectFromCli,
  inspectCliBatch,
  previewConfigLayout,
} from "../api";
import type {
  CliBatchInspectResponse,
  CliBatchPartItem,
  GlobalConfigForm,
  InitFromCliResponse,
  LayoutPreviewResponse,
  PartConfigForm,
  PresetOption,
} from "../types";
import { FsPickerModal } from "./FsPickerModal";

interface NewProjectWizardModalProps {
  defaultOutputDir: string;
  onClose: () => void;
  onCreatedForEdit: (res: InitFromCliResponse) => void;
  onCreatedForBuild: (res: InitFromCliResponse) => void;
  onLog: (level: "INFO" | "WARN" | "ERROR", msg: string) => void;
}

const STEP_TITLES = [
  "1. 导入切片与智能配对",
  "2. 基板排布方式",
  "3. 工艺预设与核心参数",
  "4. 保存工程",
];

function buildDraftPartFromSpec(
  spec: CliBatchPartItem,
  idx: number,
  presetKey: string,
  quickPower: number,
  quickSpeed: number,
  quickDwell: string,
  quickHatch: number,
  quickContour: boolean,
  quickZoning: boolean,
  quickExport: string,
  coordMode: "keep_magics" | "override",
  cx: number,
  cy: number
): PartConfigForm {
  const isSpot = presetKey === "spot_research";
  const dwells = quickDwell
    .split(",")
    .map((s) => Number(s.trim()))
    .filter((n) => Number.isFinite(n) && n > 0);
  return {
    part_id: idx + 1,
    laser_no: 1,
    geometry_source: "cli",
    cli_file_path: spec.cli_file_path,
    support_cli_file_path: spec.support_cli_file_path || "",
    support_entity_ids: spec.support_entity_ids || [],
    coordinate_mode: coordMode,
    cx_mm: cx,
    cy_mm: cy,
    layer_start: 1,
    layer_end: Math.max(1, spec.layer_count),
    sample_size_x_mm: spec.size_x_mm || 10,
    sample_size_y_mm: spec.size_y_mm || 10,
    melt_strategy: isSpot ? 3 : presetKey === "spiral_inward" ? 4 : 1,
    line_interlace_mode: presetKey === "interlaced_line" ? "halving" : "sequential",
    pure_scan_mode: isSpot
      ? "full_spot"
      : presetKey === "interlaced_line" || presetKey === "spiral_inward"
        ? "full_line"
        : "adaptive",
    power_hatch_w: quickPower,
    scan_speed_hatch_mm_s: quickSpeed,
    line_offset_hatch_mm: quickHatch,
    line_order_hatch: presetKey === "interlaced_line" ? 8 : 1,
    rotate_angle_deg: 0,
    switch_interlayer_rotate: 1,
    interlayer_rotate_step_deg: isSpot ? 60 : 67,
    interlayer_offset_x_mm: isSpot ? 1 : 0,
    interlayer_offset_y_mm: 0,
    spot_dwell_time_s: dwells.length > 0 ? dwells : [0.002],
    spot_offset_x_mm: quickHatch,
    spot_offset_y_mm: quickHatch,
    spot_order_x: isSpot ? 2 : 1,
    spot_order_y: isSpot ? 2 : 1,
    wait_before_melt_s: 0,
    wait_after_melt_s: 0,
    wait_after_round_s: isSpot || presetKey === "interlaced_line" ? 0.02 : 0,
    switch_contour: quickContour ? 1 : 0,
    power_contour_w: 100,
    scan_speed_contour_mm_s: 500,
    contour_offset_mm: 0,
    beam_compensation_mm: 0.04,
    contour_loops: 1,
    contour_spacing_mm: 0.08,
    contour_hatch_overlap_mm: 0.02,
    contour_seam_shift: 1,
    contour_order: "before_hatch",
    switch_support: 0,
    power_support_w: 80,
    scan_speed_support_mm_s: 600,
    support_mesh_number_x: 2,
    support_mesh_number_y: 2,
    switch_adaptive_zoning: quickZoning ? 1 : 0,
    downskin_layers: 1,
    upskin_layers: 1,
    overhang_angle_threshold_deg: 45,
    min_skin_width_mm: 0.15,
    thinwall_threshold_mm: 0.25,
    zone_overlap_mm: 0.02,
    downskin_power_w: 80,
    downskin_speed_mm_s: 700,
    downskin_strategy: 0,
    downskin_dwell_s: 0.0015,
    upskin_power_w: 90,
    upskin_speed_mm_s: 600,
    upskin_strategy: 0,
    upskin_dwell_s: 0.0018,
    thinwall_power_w: 85,
    thinwall_speed_mm_s: 650,
    thinwall_strategy: isSpot ? "spot" : "medial",
    thinwall_dwell_s: 0.0015,
    core_combine_layers: 1,
    switch_island_partition: 0,
    island_size_mm: 5,
    island_min_area_ratio: 0.15,
    switch_monotone_decomp: 1,
    switch_tsp_sort: 1,
    switch_upwind_sort: 1,
    gas_flow_angle_deg: 0,
    jump_speed_estimate_mm_s: 2500,
    switch_short_vec_control: 1,
    short_vec_min_len_mm: 0.05,
    min_spot_dwell_s: 0.00005,
    short_vec_crit_len_mm: 0.4,
    short_vec_min_power_ratio: 0.55,
    thermal_relax_time_s: 0.002,
    export_editable_vectors: quickExport || "all",
    override_rules_path: "",
    switch_create_animation: 0,
    scan_offset_visualize_mm: 0,
    spot_per_frame_visualize: 100,
    switch_create_local_view: 1,
    switch_create_contour_view: 0,
    switch_create_support_view: 0,
    switch_create_3d_html: 0,
    switch_create_zone_view: 1,
    switch_create_jump_view: 1,
    switch_create_vector_id_view: 1,
  };
}

function computePolygonArea(pts: [number, number][]): number {
  let s = 0;
  for (let i = 0; i < pts.length; i++) {
    const [x1, y1] = pts[i];
    const [x2, y2] = pts[(i + 1) % pts.length];
    s += x1 * y2 - x2 * y1;
  }
  return Math.abs(s) * 0.5;
}

export const NewProjectWizardModal: React.FC<NewProjectWizardModalProps> = ({
  defaultOutputDir,
  onClose,
  onCreatedForEdit,
  onCreatedForBuild,
  onLog,
}) => {
  const [step, setStep] = useState(0);
  const [busy, setBusy] = useState(false);
  const [errorMsg, setErrorMsg] = useState("");
  const [batchRes, setBatchRes] = useState<CliBatchInspectResponse | null>(null);
  const [draftParts, setDraftParts] = useState<CliBatchPartItem[]>([]);
  const [pickerTarget, setPickerTarget] = useState<
    null | { kind: "cli_multi" | "scan_dir" | "save_dir" | "bind_support"; partIndex?: number }
  >(null);

  const [layoutMode, setLayoutMode] = useState<"keep_magics" | "auto_grid" | "doe_grid">("auto_grid");
  const [plateX, setPlateX] = useState(100);
  const [plateY, setPlateY] = useState(100);
  const [gapX, setGapX] = useState(5);
  const [gapY, setGapY] = useState(5);
  const [doeRows, setDoeRows] = useState(2);
  const [doeCols, setDoeCols] = useState(2);
  const [doeDeltaPower, setDoeDeltaPower] = useState(15);
  const [doeDeltaSpeed, setDoeDeltaSpeed] = useState(100);
  const [step2Preview, setStep2Preview] = useState<LayoutPreviewResponse | null>(null);

  const [presets, setPresets] = useState<PresetOption[]>([]);
  const [presetKey, setPresetKey] = useState("scheme_b");
  const [quickPower, setQuickPower] = useState(120);
  const [quickSpeed, setQuickSpeed] = useState(600);
  const [quickDwell, setQuickDwell] = useState("0.002");
  const [quickHatch, setQuickHatch] = useState(0.15);
  const [quickThickness, setQuickThickness] = useState(30);
  const [quickContour, setQuickContour] = useState(true);
  const [quickZoning, setQuickZoning] = useState(true);
  const [quickExport, setQuickExport] = useState("all");

  const [projectName, setProjectName] = useState("my_cli_project");
  const [saveDir, setSaveDir] = useState(defaultOutputDir || "output");
  const [copyCliIntoProject, setCopyCliIntoProject] = useState(true);

  useEffect(() => {
    void fetchPresets()
      .then((r) => setPresets(r.presets))
      .catch(() => undefined);
  }, []);

  const applyBatchResult = (res: CliBatchInspectResponse) => {
    setBatchRes(res);
    setDraftParts(res.parts);
    setQuickThickness(res.recommended_layer_thickness_um || 30);
    setPlateX(res.recommended_plate_xy_mm[0] || 100);
    setPlateY(res.recommended_plate_xy_mm[1] || 100);
    if (res.parts.length === 1) {
      setLayoutMode("keep_magics");
      const stem = res.parts[0].name.replace(/\.cli$/i, "");
      if (stem) setProjectName(`${stem}_proj`);
    } else {
      setLayoutMode("auto_grid");
    }
    setErrorMsg("");
  };

  const handleInspectBatch = async (cliPaths?: string[], directory?: string) => {
    setBusy(true);
    setErrorMsg("");
    try {
      const res = await inspectCliBatch({ cliPaths, directory });
      applyBatchResult(res);
      onLog("INFO", `[新建向导] 已扫描 ${res.parts.length} 个零件，推荐基板 ${res.recommended_plate_xy_mm[0]}×${res.recommended_plate_xy_mm[1]} mm`);
    } catch (e) {
      setErrorMsg(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  // Step 2 实时预览排布与占用率
  useEffect(() => {
    if (step !== 1 || draftParts.length === 0) return;
    let cancelled = false;
    const gcfg: GlobalConfigForm = {
      base_plate_x_mm: plateX,
      base_plate_y_mm: plateY,
      layer_thickness_um: [quickThickness || 30],
      wait_before_layer_s: [0],
      wait_after_layer_s: [5],
      time_decimal_places: 6,
      empty_layer_policy: "placeholder",
      visualize_max_dpi: 300,
    };

    let previewParts: PartConfigForm[] = [];
    if (layoutMode === "keep_magics") {
      previewParts = draftParts.map((sp, i) =>
        buildDraftPartFromSpec(sp, i, presetKey, quickPower, quickSpeed, quickDwell, quickHatch, quickContour, quickZoning, quickExport, "keep_magics", 0, 0)
      );
    } else if (layoutMode === "auto_grid") {
      const cols = Math.max(1, Math.ceil(Math.sqrt(draftParts.length)));
      const rows = Math.max(1, Math.ceil(draftParts.length / cols));
      const colW = Array.from({ length: cols }, () => 0.5);
      const rowH = Array.from({ length: rows }, () => 0.5);
      draftParts.forEach((sp, idx) => {
        const r = Math.floor(idx / cols);
        const c = idx % cols;
        colW[c] = Math.max(colW[c], sp.size_x_mm || 10);
        rowH[r] = Math.max(rowH[r], sp.size_y_mm || 10);
      });
      const totalW = colW.reduce((a, b) => a + b, 0) + gapX * Math.max(0, cols - 1);
      const totalH = rowH.reduce((a, b) => a + b, 0) + gapY * Math.max(0, rows - 1);
      const colCx: number[] = [];
      let cxCursor = -totalW / 2;
      for (let c = 0; c < cols; c++) {
        colCx.push(cxCursor + colW[c] / 2);
        cxCursor += colW[c] + gapX;
      }
      const rowCy: number[] = [];
      let cyCursor = totalH / 2;
      for (let r = 0; r < rows; r++) {
        rowCy.push(cyCursor - rowH[r] / 2);
        cyCursor -= rowH[r] + gapY;
      }
      previewParts = draftParts.map((sp, idx) => {
        const r = Math.floor(idx / cols);
        const c = idx % cols;
        return buildDraftPartFromSpec(
          sp,
          idx,
          presetKey,
          quickPower,
          quickSpeed,
          quickDwell,
          quickHatch,
          quickContour,
          quickZoning,
          quickExport,
          "override",
          Number(colCx[c].toFixed(3)),
          Number(rowCy[r].toFixed(3))
        );
      });
    } else {
      const sp = draftParts[0];
      const pitchX = Math.max(sp.size_x_mm || 10, 0.5) + gapX;
      const pitchY = Math.max(sp.size_y_mm || 10, 0.5) + gapY;
      let pid = 0;
      for (let r = 0; r < doeRows; r++) {
        for (let c = 0; c < doeCols; c++) {
          const cx = Number(((c - (doeCols - 1) / 2) * pitchX).toFixed(3));
          const cy = Number((((doeRows - 1) / 2 - r) * pitchY).toFixed(3));
          previewParts.push(
            buildDraftPartFromSpec(sp, pid++, presetKey, quickPower, quickSpeed, quickDwell, quickHatch, quickContour, quickZoning, quickExport, "override", cx, cy)
          );
        }
      }
    }

    const timer = window.setTimeout(() => {
      void previewConfigLayout({ globalConfig: gcfg, parts: previewParts })
        .then((res) => {
          if (!cancelled && res.layout_preview) {
            setStep2Preview(res.layout_preview);
          }
        })
        .catch(() => undefined);
    }, 150);

    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [step, draftParts, layoutMode, plateX, plateY, gapX, gapY, doeRows, doeCols, quickThickness, presetKey]);

  const handleSelectPreset = (key: string) => {
    setPresetKey(key);
    if (key === "thinwall_lattice") {
      setQuickPower(110);
      setQuickSpeed(700);
      setQuickHatch(0.08);
      setQuickZoning(true);
    } else if (key === "spot_research") {
      setQuickPower(100);
      setQuickDwell("0.002");
      setQuickHatch(0.15);
      setQuickZoning(false);
    } else if (key === "baseline") {
      setQuickPower(120);
      setQuickSpeed(600);
      setQuickHatch(0.15);
      setQuickZoning(false);
    } else {
      setQuickPower(120);
      setQuickSpeed(600);
      setQuickHatch(0.15);
      setQuickZoning(true);
    }
  };

  const toggleSupportEntityId = (partIndex: number, eid: number) => {
    setDraftParts((prev) =>
      prev.map((item, idx) => {
        if (idx !== partIndex) return item;
        const exists = item.support_entity_ids.includes(eid);
        const nextIds = exists
          ? item.support_entity_ids.filter((x) => x !== eid)
          : [...item.support_entity_ids, eid].sort((a, b) => a - b);
        return { ...item, support_entity_ids: nextIds };
      })
    );
  };

  const handleSubmit = async (compileAfter: boolean) => {
    if (draftParts.length === 0) return;
    setBusy(true);
    setErrorMsg("");
    try {
      const res = await initProjectFromCli({
        project_name: projectName.trim() || "solidifyx_project",
        save_dir: saveDir.trim() || "output",
        parts_specs: draftParts.map((p) => ({
          cli_file_path: p.cli_file_path,
          support_cli_file_path: p.support_cli_file_path || "",
          support_entity_ids: p.support_entity_ids || [],
        })),
        layout_mode: layoutMode,
        doe_params:
          layoutMode === "doe_grid"
            ? {
                rows: doeRows,
                cols: doeCols,
                gap_x_mm: gapX,
                gap_y_mm: gapY,
                delta_power_row_w: doeDeltaPower,
                delta_speed_col: doeDeltaSpeed,
              }
            : undefined,
        preset_key: presetKey,
        plate_xy_mm: [plateX, plateY],
        layer_thickness_um: quickThickness,
        quick_overrides: {
          power_hatch_w: quickPower,
          scan_speed_hatch_mm_s: quickSpeed,
          spot_dwell_time_s: quickDwell,
          line_offset_hatch_mm: quickHatch,
          switch_contour: quickContour ? 1 : 0,
          switch_adaptive_zoning: quickZoning ? 1 : 0,
          export_editable_vectors: quickExport,
        },
        copy_cli_into_project: copyCliIntoProject,
        path_mode: "relative",
        gap_x_mm: gapX,
        gap_y_mm: gapY,
      });
      onLog("INFO", `[新建向导] 已创建工程 CSV: ${res.csv_path} (${res.parts.length} 个零件)`);
      if (compileAfter) onCreatedForBuild(res);
      else onCreatedForEdit(res);
    } catch (e) {
      setErrorMsg(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const totalArea =
    step2Preview?.parts.reduce(
      (sum, pt) => sum + pt.polygons.reduce((ps, poly) => ps + computePolygonArea(poly.exterior), 0),
      0
    ) || 0;
  const plateArea = Math.max(1, plateX * plateY);
  const occupancyPct = ((totalArea / plateArea) * 100).toFixed(2);
  const canDoe = draftParts.length === 1;
  const floatingUnpaired = draftParts.filter(
    (p) => p.is_floating_z && !p.support_cli_file_path && p.support_entity_ids.length === 0
  );
  const needsBiggerPlate =
    batchRes &&
    (batchRes.recommended_plate_xy_mm[0] > plateX || batchRes.recommended_plate_xy_mm[1] > plateY);

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-box wizard-modal" onClick={(e) => e.stopPropagation()}>
        <div className="wizard-header">
          <div>
            <strong>从 .cli 新建工程向导</strong>
            <span style={{ marginLeft: 10, fontSize: 11, color: "var(--text-muted)" }}>
              导入 Magics 切片 → 智能配对支撑 → 基板排布 → 生成工程 CSV
            </span>
          </div>
          <button className="btn" onClick={onClose}>
            关闭
          </button>
        </div>

        <div className="wizard-steps">
          {STEP_TITLES.map((t, idx) => (
            <button
              key={t}
              className={`wizard-step-tab ${step === idx ? "active" : idx < step ? "done" : ""}`}
              disabled={idx > 0 && draftParts.length === 0}
              onClick={() => setStep(idx)}
            >
              {t}
            </button>
          ))}
        </div>

        <div className="modal-body" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          {errorMsg && <div className="alert-banner err">{errorMsg}</div>}

          {step === 0 && (
            <>
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
                <button
                  className="btn primary"
                  disabled={busy}
                  onClick={() => setPickerTarget({ kind: "cli_multi" })}
                >
                  多选 .cli 文件
                </button>
                <button
                  className="btn"
                  disabled={busy}
                  onClick={() => setPickerTarget({ kind: "scan_dir" })}
                >
                  扫描整个目录
                </button>
                <button
                  className="btn"
                  disabled={busy}
                  onClick={() => void handleInspectBatch(undefined, "templates/samples")}
                >
                  导入内置算例目录
                </button>
                {draftParts.length > 0 && (
                  <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                    已归并 <strong style={{ color: "var(--text-main)" }}>{draftParts.length}</strong> 个零件，推荐层厚{" "}
                    <span style={{ fontFamily: "var(--font-mono)" }}>{quickThickness} um</span>
                  </span>
                )}
              </div>

              {batchRes?.thickness_mismatch_warning && (
                <div className="alert-banner warn">⚠ {batchRes.thickness_mismatch_warning}</div>
              )}
              {floatingUnpaired.length > 0 && (
                <div className="alert-banner warn">
                  ⚠ 悬空无支撑提醒：{floatingUnpaired.map((p) => `${p.name} (Z_min=${p.z_min_mm} mm)`).join("、")} 尚未配对支撑 `.cli` 或 `Support_entity_ids`。
                </div>
              )}
              {needsBiggerPlate && batchRes && (
                <div className="alert-banner warn" style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <span>
                    ⚠ 零件原始范围超出当前 {plateX}×{plateY} mm 基板，建议适配为{" "}
                    {batchRes.recommended_plate_xy_mm[0]}×{batchRes.recommended_plate_xy_mm[1]} mm。
                  </span>
                  <button
                    className="btn primary"
                    style={{ padding: "2px 8px", fontSize: 11 }}
                    onClick={() => {
                      setPlateX(batchRes.recommended_plate_xy_mm[0]);
                      setPlateY(batchRes.recommended_plate_xy_mm[1]);
                    }}
                  >
                    一键适配基板尺寸
                  </button>
                </div>
              )}

              {draftParts.length === 0 ? (
                <div style={{ padding: 28, textAlign: "center", color: "var(--text-muted)", border: "1px dashed var(--border-bright)", borderRadius: 8 }}>
                  请先点击上方「多选 .cli 文件」或「扫描整个目录」导入切片文件。系统会自动将 `*_support.cli` 与实体配对合并。
                </div>
              ) : (
                <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                  {draftParts.map((pt, idx) => (
                    <div key={pt.cli_file_path} className="wizard-part-card">
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                        <div>
                          <strong>P{idx + 1} · {pt.name}</strong>
                          <span style={{ marginLeft: 8, fontSize: 11, fontFamily: "var(--font-mono)", color: "var(--text-muted)" }}>
                            {pt.layer_count} 层 · {pt.size_x_mm}×{pt.size_y_mm} mm · Z=[{pt.z_min_mm}, {pt.z_max_mm}] · dz≈{pt.inferred_thickness_um} um
                          </span>
                        </div>
                        <button
                          className="btn"
                          style={{ padding: "2px 7px", fontSize: 11 }}
                          onClick={() => setDraftParts((prev) => prev.filter((_, i) => i !== idx))}
                        >
                          移除
                        </button>
                      </div>

                      <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap", fontSize: 11 }}>
                        <span style={{ color: "var(--text-muted)" }}>配套支撑 .cli:</span>
                        <span style={{ fontFamily: "var(--font-mono)", color: pt.support_cli_file_path ? "var(--pass)" : "var(--text-muted)" }}>
                          {pt.support_cli_file_path || "未配对"}
                        </span>
                        <button
                          className="btn"
                          style={{ padding: "2px 7px", fontSize: 11 }}
                          onClick={() => setPickerTarget({ kind: "bind_support", partIndex: idx })}
                        >
                          改绑支撑
                        </button>
                        {pt.support_cli_file_path && (
                          <button
                            className="btn"
                            style={{ padding: "2px 7px", fontSize: 11 }}
                            onClick={() =>
                              setDraftParts((prev) =>
                                prev.map((it, i) => (i === idx ? { ...it, support_cli_file_path: "" } : it))
                              )
                            }
                          >
                            解绑
                          </button>
                        )}
                      </div>

                      {pt.closed_entity_ids.length > 1 && (
                        <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap", fontSize: 11 }}>
                          <span style={{ color: "var(--text-muted)" }}>单文件支撑 Entity IDs:</span>
                          {pt.closed_entity_ids.map((eid) => {
                            const active = pt.support_entity_ids.includes(eid);
                            return (
                              <button
                                key={eid}
                                className={`chip-btn ${active ? "active" : ""}`}
                                onClick={() => toggleSupportEntityId(idx, eid)}
                              >
                                ID {eid} {active ? "✓支撑" : ""}
                              </button>
                            );
                          })}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </>
          )}

          {step === 1 && (
            <>
              <div className="grid-3">
                <div
                  className={`wizard-mode-card ${layoutMode === "keep_magics" ? "active" : ""}`}
                  onClick={() => setLayoutMode("keep_magics")}
                >
                  <strong>保持 Magics 原始坐标</strong>
                  <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 4 }}>
                    `keep_magics`：直接使用切片导出坐标，保留装配件相对定位。
                  </div>
                </div>
                <div
                  className={`wizard-mode-card ${layoutMode === "auto_grid" ? "active" : ""}`}
                  onClick={() => setLayoutMode("auto_grid")}
                >
                  <strong>自动居中防碰撞排布</strong>
                  <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 4 }}>
                    `override`：按真实包围盒自动行列居中并保持安全间距。
                  </div>
                </div>
                <div
                  className={`wizard-mode-card ${layoutMode === "doe_grid" ? "active" : ""} ${!canDoe ? "disabled" : ""}`}
                  onClick={() => canDoe && setLayoutMode("doe_grid")}
                >
                  <strong>单件正交 DoE 阵列</strong>
                  <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 4 }}>
                    {canDoe ? "复制单件为行(ΔP)×列(Δv/τ)正交工艺试验阵列。" : "仅当导入 1 个实体零件时可用。"}
                  </div>
                </div>
              </div>

              <div className="grid-4" style={{ display: "grid", gridTemplateColumns: "repeat(4, 1fr)", gap: 8 }}>
                <div className="field-row">
                  <label>基板宽 X (mm)</label>
                  <input type="number" min={10} value={plateX} onChange={(e) => setPlateX(Math.max(10, Number(e.target.value) || 100))} />
                </div>
                <div className="field-row">
                  <label>基板深 Y (mm)</label>
                  <input type="number" min={10} value={plateY} onChange={(e) => setPlateY(Math.max(10, Number(e.target.value) || 100))} />
                </div>
                <div className="field-row">
                  <label>排布间距 X (mm)</label>
                  <input type="number" min={0} value={gapX} onChange={(e) => setGapX(Math.max(0, Number(e.target.value) || 0))} />
                </div>
                <div className="field-row">
                  <label>排布间距 Y (mm)</label>
                  <input type="number" min={0} value={gapY} onChange={(e) => setGapY(Math.max(0, Number(e.target.value) || 0))} />
                </div>
              </div>

              {layoutMode === "doe_grid" && canDoe && (
                <div className="grid-4" style={{ display: "grid", gridTemplateColumns: "repeat(4, 1fr)", gap: 8, padding: 8, borderRadius: 6, background: "var(--bg-input)", border: "1px solid var(--border)" }}>
                  <div className="field-row">
                    <label>阵列行数 (ΔP)</label>
                    <input type="number" min={1} max={8} value={doeRows} onChange={(e) => setDoeRows(Math.max(1, Number(e.target.value) || 1))} />
                  </div>
                  <div className="field-row">
                    <label>阵列列数 (Δv/τ)</label>
                    <input type="number" min={1} max={8} value={doeCols} onChange={(e) => setDoeCols(Math.max(1, Number(e.target.value) || 1))} />
                  </div>
                  <div className="field-row">
                    <label>行步进 ΔPower (W)</label>
                    <input type="number" value={doeDeltaPower} onChange={(e) => setDoeDeltaPower(Number(e.target.value) || 0)} />
                  </div>
                  <div className="field-row">
                    <label>列步进 ΔSpeed / Dwell</label>
                    <input type="number" value={doeDeltaSpeed} onChange={(e) => setDoeDeltaSpeed(Number(e.target.value) || 0)} />
                  </div>
                </div>
              )}

              {step2Preview && (
                <div style={{ display: "grid", gridTemplateColumns: "180px 1fr", gap: 12, alignItems: "center", background: "var(--bg-input)", padding: 10, borderRadius: 8, border: "1px solid var(--border)" }}>
                  <svg
                    viewBox={`${-plateX / 2} ${-plateY / 2} ${plateX} ${plateY}`}
                    style={{ width: 170, height: 170, background: "#090f1a", border: "1px solid var(--border-bright)", borderRadius: 6, transform: "scaleY(-1)" }}
                  >
                    <rect x={-plateX / 2} y={-plateY / 2} width={plateX} height={plateY} fill="none" stroke="#334663" strokeWidth={0.8} />
                    {step2Preview.parts.map((pt) =>
                      pt.polygons.map((poly, pi) => {
                        const d = poly.exterior.map((p, i) => `${i === 0 ? "M" : "L"}${p[0]},${p[1]}`).join(" ") + " Z";
                        const fill = pt.status === "collision" || pt.status === "out_of_bounds" ? "rgba(239,68,68,0.45)" : pt.status === "xy_only" ? "rgba(245,158,11,0.45)" : "rgba(56,189,248,0.38)";
                        const stroke = pt.status === "collision" || pt.status === "out_of_bounds" ? "#ef4444" : pt.status === "xy_only" ? "#f59e0b" : "#38bdf8";
                        return <path key={`${pt.part_id}-${pi}`} d={d} fill={fill} stroke={stroke} strokeWidth={Math.max(0.5, plateX * 0.008)} />;
                      })
                    )}
                  </svg>
                  <div style={{ display: "flex", flexDirection: "column", gap: 6, fontSize: 12 }}>
                    <div>
                      <strong>碰撞与边界检查：</strong>
                      <span style={{ color: step2Preview.has_severe_collision || step2Preview.out_of_bounds.length > 0 ? "var(--err)" : "var(--pass)" }}>
                        {step2Preview.summary}
                      </span>
                    </div>
                    <div style={{ fontFamily: "var(--font-mono)", fontSize: 11, color: "var(--text-muted)" }}>
                      零件总数: {step2Preview.parts.length} | 基板面积占用率: {occupancyPct}% ({totalArea.toFixed(1)} / {plateArea.toFixed(0)} mm²)
                    </div>
                  </div>
                </div>
              )}
            </>
          )}

          {step === 2 && (
            <>
              <div className="field-row">
                <label>工艺预设模板</label>
                <select value={presetKey} onChange={(e) => handleSelectPreset(e.target.value)}>
                  {presets.map((pr) => (
                    <option key={pr.key} value={pr.key}>
                      {pr.label}
                    </option>
                  ))}
                </select>
              </div>
              <div className="grid-2" style={{ gap: 10 }}>
                <div className="field-row">
                  <label>填充激光功率 Power_hatch (W)</label>
                  <input type="number" min={0} value={quickPower} onChange={(e) => setQuickPower(Math.max(0, Number(e.target.value) || 0))} />
                </div>
                {presetKey === "spot_research" ? (
                  <div className="field-row">
                    <label>点熔驻留时间 Spot_dwell_time (s)</label>
                    <input type="text" value={quickDwell} onChange={(e) => setQuickDwell(e.target.value)} />
                  </div>
                ) : (
                  <div className="field-row">
                    <label>填充线扫速度 Scan_speed_hatch (mm/s)</label>
                    <input type="number" min={1} value={quickSpeed} onChange={(e) => setQuickSpeed(Math.max(1, Number(e.target.value) || 1))} />
                  </div>
                )}
                <div className="field-row">
                  <label>扫描线距 / 点距 (mm)</label>
                  <input type="number" step="0.01" min={0.005} value={quickHatch} onChange={(e) => setQuickHatch(Math.max(0.005, Number(e.target.value) || 0.05))} />
                </div>
                <div className="field-row">
                  <label>名义层厚 Layer_thickness (um)</label>
                  <input type="number" min={1} value={quickThickness} onChange={(e) => setQuickThickness(Math.max(1, Number(e.target.value) || 30))} />
                </div>
                <div className="field-row">
                  <label>可编辑 CSV 导出层 Export_editable_vectors</label>
                  <input type="text" value={quickExport} onChange={(e) => setQuickExport(e.target.value)} />
                </div>
                <div className="check-row" style={{ alignSelf: "end", paddingBottom: 4 }}>
                  <label className="check-label">
                    <input type="checkbox" checked={quickContour} onChange={(e) => setQuickContour(e.target.checked)} />
                    开启轮廓扫描
                  </label>
                  <label className="check-label">
                    <input type="checkbox" checked={quickZoning} onChange={(e) => setQuickZoning(e.target.checked)} />
                    6 分区自适应
                  </label>
                </div>
              </div>
            </>
          )}

          {step === 3 && (
            <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
              <div className="field-row">
                <label>工程名称（输出 CSV 为 &lt;工程名&gt;_config.csv）</label>
                <input type="text" value={projectName} onChange={(e) => setProjectName(e.target.value)} />
              </div>
              <div className="field-row">
                <label>保存目录</label>
                <div className="input-group">
                  <input type="text" value={saveDir} onChange={(e) => setSaveDir(e.target.value)} />
                  <button className="btn" onClick={() => setPickerTarget({ kind: "save_dir" })}>
                    选择目录
                  </button>
                </div>
              </div>
              <label className="check-label">
                <input
                  type="checkbox"
                  checked={copyCliIntoProject}
                  onChange={(e) => setCopyCliIntoProject(e.target.checked)}
                />
                复制 `.cli` 到工程子目录（便携模式：自动生成 `*_slices/` 并写入相对路径）
              </label>
              <div style={{ fontSize: 11, fontFamily: "var(--font-mono)", color: "var(--text-muted)", background: "var(--bg-input)", padding: 8, borderRadius: 6, border: "1px solid var(--border)" }}>
                目标文件: {saveDir}/{projectName || "solidifyx_project"}_config.csv · 零件数: {layoutMode === "doe_grid" ? doeRows * doeCols : draftParts.length} · 预设: {presetKey} · 排布: {layoutMode}
              </div>
            </div>
          )}
        </div>

        <div className="wizard-footer">
          <button className="btn" disabled={step === 0 || busy} onClick={() => setStep((s) => Math.max(0, s - 1))}>
            上一步
          </button>
          <div style={{ display: "flex", gap: 8 }}>
            {step < 3 ? (
              <button
                className="btn primary"
                disabled={draftParts.length === 0 || busy}
                onClick={() => setStep((s) => Math.min(3, s + 1))}
              >
                下一步 →
              </button>
            ) : (
              <>
                <button className="btn" disabled={busy} onClick={() => void handleSubmit(false)}>
                  创建并进入可视化编辑
                </button>
                <button className="btn primary" disabled={busy} onClick={() => void handleSubmit(true)}>
                  创建并立即编译
                </button>
              </>
            )}
          </div>
        </div>
      </div>

      {pickerTarget && (
        <FsPickerModal
          mode={
            pickerTarget.kind === "cli_multi"
              ? "cli_multi"
              : pickerTarget.kind === "bind_support"
                ? "cli"
                : "dir"
          }
          initialPath={
            pickerTarget.kind === "bind_support" && pickerTarget.partIndex !== undefined
              ? draftParts[pickerTarget.partIndex]?.cli_file_path
              : pickerTarget.kind === "save_dir"
                ? saveDir
                : undefined
          }
          onClose={() => setPickerTarget(null)}
          onSelect={(sel) => {
            const tgt = pickerTarget;
            setPickerTarget(null);
            if (tgt.kind === "scan_dir") {
              void handleInspectBatch(undefined, sel);
            } else if (tgt.kind === "save_dir") {
              setSaveDir(sel);
            } else if (tgt.kind === "bind_support" && tgt.partIndex !== undefined) {
              setDraftParts((prev) =>
                prev.map((it, i) => (i === tgt.partIndex ? { ...it, support_cli_file_path: sel } : it))
              );
            }
          }}
          onSelectMulti={(paths) => {
            setPickerTarget(null);
            void handleInspectBatch(paths, undefined);
          }}
        />
      )}
    </div>
  );
};
