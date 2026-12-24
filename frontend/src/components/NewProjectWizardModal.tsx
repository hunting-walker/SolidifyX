/**
 * 四步新建工程向导弹窗（导入 `.cli` -> 基板排布 -> 工艺预设 -> 保存与创建）。
 *
 * 约定：仅在用户未手动改动间距前保留非对称点熔预设的原始 X/Y 点距；支持 `defaultPathMode` 透传与 Escape 关闭。
 */
import React, { useEffect, useRef, useState } from "react";
import {
  fetchPresets,
  initProjectFromCli,
  inspectCliBatch,
  previewInitFromCli,
} from "../api";
import type {
  CliBatchInspectResponse,
  CliBatchPartItem,
  InitFromCliResponse,
  LayoutPreviewResponse,
  PresetOption,
} from "../types";
import { FsPickerModal } from "./FsPickerModal";
import { IconChevronRight, IconClose } from "./Icons";
import { WizardStepImport } from "./wizard/WizardStepImport";
import { WizardStepLayout } from "./wizard/WizardStepLayout";
import { WizardStepProcess } from "./wizard/WizardStepProcess";
import { WizardStepSave } from "./wizard/WizardStepSave";

interface NewProjectWizardModalProps {
  defaultOutputDir: string;
  defaultPathMode?: "relative" | "absolute";
  samplesDir?: string;
  onClose: () => void;
  onCreatedForEdit: (res: InitFromCliResponse) => void;
  onCreatedForBuild: (res: InitFromCliResponse) => void;
  onLog: (level: "INFO" | "WARN" | "ERROR", msg: string) => void;
}

const STEP_TITLES = [
  "1. 导入切片",
  "2. 基板排布",
  "3. 工艺设置",
  "4. 保存并创建",
];

export const NewProjectWizardModal: React.FC<NewProjectWizardModalProps> = ({
  defaultOutputDir,
  defaultPathMode = "relative",
  samplesDir,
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
  const [pickerTarget, setPickerTarget] = useState<null | {
    kind: "cli_multi" | "scan_dir" | "save_dir" | "bind_support";
    partIndex?: number;
  }>(null);

  const [layoutMode, setLayoutMode] = useState<"keep_magics" | "auto_grid" | "doe_grid">("auto_grid");
  const [plateX, setPlateX] = useState(100);
  const [plateY, setPlateY] = useState(100);
  const [gapX, setGapX] = useState(5);
  const [gapY, setGapY] = useState(5);
  const [doeRows, setDoeRows] = useState(2);
  const [doeCols, setDoeCols] = useState(2);
  const [doeDeltaPower, setDoeDeltaPower] = useState(15);
  const [doeDeltaSpeed, setDoeDeltaSpeed] = useState(100);
  const [doeDeltaDwell, setDoeDeltaDwell] = useState(0.0005);
  const [step2Preview, setStep2Preview] = useState<LayoutPreviewResponse | null>(null);

  // 步骤 3：工艺预设与常用快速参数（默认值来自后端 /api/presets）
  const [presets, setPresets] = useState<PresetOption[]>([]);
  const [presetKey, setPresetKey] = useState("adaptive_line");
  const [quickPower, setQuickPower] = useState(120);
  const [quickSpeed, setQuickSpeed] = useState(600);
  const [quickDwell, setQuickDwell] = useState("0.002");
  const [quickHatch, setQuickHatch] = useState(0.15);
  const [quickThickness, setQuickThickness] = useState(30);
  const [quickContour, setQuickContour] = useState(true);
  const [quickZoning, setQuickZoning] = useState(true);
  const [quickExport, setQuickExport] = useState("all");
  const [hatchTouched, setHatchTouched] = useState(false);
  const quickTouchedRef = useRef(false);

  const [projectName, setProjectName] = useState("my_cli_project");
  const [saveDir, setSaveDir] = useState(defaultOutputDir || "output");
  const [copyCliIntoProject, setCopyCliIntoProject] = useState(true);

  const selectedDefaults = presets.find((p) => p.key === presetKey)?.defaults;
  const backdropPressedRef = useRef(false);
  // 优先读取后端返回的权威 `is_spot` 标记，仅在列表尚未加载完成时走本地兜底判断
  const isSpotPreset =
    typeof selectedDefaults?.is_spot === "boolean"
      ? selectedDefaults.is_spot
      : presetKey === "honeycomb_spot" || [2, 3].includes(Number(selectedDefaults?.melt_strategy || 1));

  const applyPresetDefaults = (d: PresetOption["defaults"]) => {
    if (!d) return;
    if (typeof d.power_hatch_w === "number") setQuickPower(d.power_hatch_w);
    if (typeof d.scan_speed_hatch_mm_s === "number") setQuickSpeed(d.scan_speed_hatch_mm_s);
    const isSpot =
      typeof d.is_spot === "boolean" ? d.is_spot : d.melt_strategy === 2 || d.melt_strategy === 3;
    const spacing = isSpot ? d.spot_offset_x_mm : d.line_offset_hatch_mm;
    if (typeof spacing === "number") setQuickHatch(spacing);
    if (Array.isArray(d.spot_dwell_time_s) && d.spot_dwell_time_s.length > 0) {
      setQuickDwell(d.spot_dwell_time_s.join(","));
    }
    if (typeof d.switch_contour === "number") setQuickContour(d.switch_contour === 1);
    if (typeof d.switch_adaptive_zoning === "number") setQuickZoning(d.switch_adaptive_zoning === 1);
  };

  useEffect(() => {
    let cancelled = false;
    void fetchPresets()
      .then((r) => {
        if (cancelled) return;
        setPresets(r.presets);
        if (!quickTouchedRef.current) {
          const initialPreset = r.presets.find((p) => p.key === presetKey);
          if (initialPreset?.defaults) applyPresetDefaults(initialPreset.defaults);
        }
      })
      .catch((e) => {
        if (!cancelled) {
          onLog("WARN", `加载工艺预设列表失败: ${e instanceof Error ? e.message : String(e)}`);
        }
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (pickerTarget || busy) return;
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [pickerTarget, busy, onClose]);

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
      onLog(
        "INFO",
        `[新建向导] 已扫描 ${res.parts.length} 个零件，推荐基板 ${res.recommended_plate_xy_mm[0]}×${res.recommended_plate_xy_mm[1]} mm`
      );
    } catch (e) {
      setErrorMsg(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  /** 构造步骤 2 预览与步骤 4 落盘共用的请求载荷（点熔且未改间距时不覆写非对称点距）。 */
  const buildRequestPayload = () => ({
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
            delta_speed_col: isSpotPreset ? doeDeltaDwell : doeDeltaSpeed,
          }
        : undefined,
    preset_key: presetKey,
    plate_xy_mm: [plateX, plateY] as [number, number],
    layer_thickness_um: quickThickness,
    quick_overrides: {
      power_hatch_w: quickPower,
      scan_speed_hatch_mm_s: quickSpeed,
      spot_dwell_time_s: quickDwell,
      ...(!isSpotPreset || hatchTouched ? { line_offset_hatch_mm: quickHatch } : {}),
      switch_contour: quickContour ? 1 : 0,
      switch_adaptive_zoning: quickZoning ? 1 : 0,
      export_editable_vectors: quickExport,
    },
    gap_x_mm: gapX,
    gap_y_mm: gapY,
  });

  useEffect(() => {
    if (step !== 1 || draftParts.length === 0) return;
    let cancelled = false;
    const timer = window.setTimeout(() => {
      void previewInitFromCli(buildRequestPayload())
        .then((res) => {
          if (!cancelled) {
            setStep2Preview(res.layout_preview);
            setErrorMsg("");
          }
        })
        .catch((e) => {
          if (!cancelled) setErrorMsg(e instanceof Error ? e.message : String(e));
        });
    }, 180);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [
    step,
    draftParts,
    layoutMode,
    plateX,
    plateY,
    gapX,
    gapY,
    doeRows,
    doeCols,
    doeDeltaPower,
    doeDeltaSpeed,
    doeDeltaDwell,
    quickThickness,
    quickPower,
    quickSpeed,
    quickDwell,
    quickHatch,
    quickContour,
    quickZoning,
    quickExport,
    hatchTouched,
    isSpotPreset,
    presetKey,
  ]);

  // 切换预设时联动回填步骤 3 的快捷输入框，避免界面显示与实际下发参数不一致
  const handleSelectPreset = (key: string) => {
    quickTouchedRef.current = true;
    setHatchTouched(false);
    setPresetKey(key);
    const d = presets.find((p) => p.key === key)?.defaults;
    if (d) applyPresetDefaults(d);
  };

  const handleSubmit = async (compileAfter: boolean) => {
    if (draftParts.length === 0) return;
    if (layoutMode === "doe_grid" && doeRows * doeCols > 100) {
      setErrorMsg("DoE 阵列总零件数不得超过 100");
      return;
    }
    if (isSpotPreset) {
      const dwellVals = quickDwell
        .split(/[,;\s]+/)
        .map((s) => s.trim())
        .filter(Boolean)
        .map(Number);
      if (dwellVals.length === 0 || dwellVals.some((v) => !Number.isFinite(v) || v <= 0 || v > 10)) {
        setErrorMsg("点熔驻留时间 Spot_dwell_time 必须为逗号分隔的 (0, 10] 秒内有效数值");
        return;
      }
    }
    setBusy(true);
    setErrorMsg("");
    try {
      const res = await initProjectFromCli({
        project_name: projectName.trim() || "solidifyx_project",
        save_dir: saveDir.trim() || "output",
        copy_cli_into_project: copyCliIntoProject,
        path_mode: copyCliIntoProject ? "relative" : defaultPathMode,
        ...buildRequestPayload(),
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

  const canDoe = draftParts.length === 1;

  return (
    <div
      className="modal-backdrop"
      onMouseDown={(e) => {
        backdropPressedRef.current = e.target === e.currentTarget;
      }}
      onClick={(e) => {
        if (!busy && backdropPressedRef.current && e.target === e.currentTarget) onClose();
        backdropPressedRef.current = false;
      }}
    >
      <div className="modal-box wizard-modal" role="dialog" aria-modal="true" onClick={(e) => e.stopPropagation()}>
        <div className="wizard-header">
          <div>
            <strong>新建工程向导</strong>
            <span style={{ marginLeft: 10, fontSize: 11, color: "var(--text-muted)" }}>
              导入 .cli 切片 · 自动配对支撑 · 基板排布 · 选择工艺预设
            </span>
          </div>
          <button
            className="btn"
            disabled={busy}
            style={{ display: "inline-flex", alignItems: "center", gap: 4 }}
            onClick={onClose}
          >
            <IconClose size={13} />
            <span>关闭</span>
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
            <WizardStepImport
              busy={busy}
              batchRes={batchRes}
              draftParts={draftParts}
              plateX={plateX}
              plateY={plateY}
              quickThickness={quickThickness}
              onPickMultiCli={() => setPickerTarget({ kind: "cli_multi" })}
              onScanDir={() => setPickerTarget({ kind: "scan_dir" })}
              onImportSamples={() => void handleInspectBatch(undefined, samplesDir || "templates/samples")}
              onAdaptPlate={(px, py) => {
                setPlateX(px);
                setPlateY(py);
              }}
              onRemovePart={(idx) => setDraftParts((prev) => prev.filter((_, i) => i !== idx))}
              onBindSupport={(idx) => setPickerTarget({ kind: "bind_support", partIndex: idx })}
              onClearSupport={(idx) =>
                setDraftParts((prev) =>
                  prev.map((it, i) => (i === idx ? { ...it, support_cli_file_path: "" } : it))
                )
              }
              onToggleSupportEntityId={(idx, eid) =>
                setDraftParts((prev) =>
                  prev.map((item, i) => {
                    if (i !== idx) return item;
                    const exists = item.support_entity_ids.includes(eid);
                    const nextIds = exists
                      ? item.support_entity_ids.filter((x) => x !== eid)
                      : [...item.support_entity_ids, eid].sort((a, b) => a - b);
                    return { ...item, support_entity_ids: nextIds };
                  })
                )
              }
            />
          )}

          {step === 1 && (
            <WizardStepLayout
              layoutMode={layoutMode}
              canDoe={canDoe}
              isSpotPreset={isSpotPreset}
              plateX={plateX}
              plateY={plateY}
              gapX={gapX}
              gapY={gapY}
              doeRows={doeRows}
              doeCols={doeCols}
              doeDeltaPower={doeDeltaPower}
              doeDeltaSpeed={doeDeltaSpeed}
              doeDeltaDwell={doeDeltaDwell}
              step2Preview={step2Preview}
              onLayoutModeChange={setLayoutMode}
              onPlateXChange={setPlateX}
              onPlateYChange={setPlateY}
              onGapXChange={setGapX}
              onGapYChange={setGapY}
              onDoeRowsChange={setDoeRows}
              onDoeColsChange={setDoeCols}
              onDoeDeltaPowerChange={setDoeDeltaPower}
              onDoeDeltaSpeedChange={setDoeDeltaSpeed}
              onDoeDeltaDwellChange={setDoeDeltaDwell}
            />
          )}

          {step === 2 && (
            <WizardStepProcess
              presets={presets}
              presetKey={presetKey}
              isSpotPreset={isSpotPreset}
              quickPower={quickPower}
              quickSpeed={quickSpeed}
              quickDwell={quickDwell}
              quickHatch={quickHatch}
              quickThickness={quickThickness}
              quickContour={quickContour}
              quickZoning={quickZoning}
              quickExport={quickExport}
              onSelectPreset={handleSelectPreset}
              onQuickPowerChange={(v) => {
                quickTouchedRef.current = true;
                setQuickPower(v);
              }}
              onQuickSpeedChange={(v) => {
                quickTouchedRef.current = true;
                setQuickSpeed(v);
              }}
              onQuickDwellChange={(v) => {
                quickTouchedRef.current = true;
                setQuickDwell(v);
              }}
              onQuickHatchChange={(v) => {
                quickTouchedRef.current = true;
                setHatchTouched(true);
                setQuickHatch(v);
              }}
              onQuickThicknessChange={setQuickThickness}
              onQuickContourChange={(v) => {
                quickTouchedRef.current = true;
                setQuickContour(v);
              }}
              onQuickZoningChange={(v) => {
                quickTouchedRef.current = true;
                setQuickZoning(v);
              }}
              onQuickExportChange={setQuickExport}
            />
          )}

          {step === 3 && (
            <WizardStepSave
              projectName={projectName}
              saveDir={saveDir}
              copyCliIntoProject={copyCliIntoProject}
              partCount={layoutMode === "doe_grid" ? doeRows * doeCols : draftParts.length}
              presetKey={presetKey}
              presetLabel={presets.find((p) => p.key === presetKey)?.label || presetKey}
              layoutMode={layoutMode}
              onProjectNameChange={setProjectName}
              onSaveDirChange={setSaveDir}
              onCopyCliChange={setCopyCliIntoProject}
              onBrowseSaveDir={() => setPickerTarget({ kind: "save_dir" })}
            />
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
                style={{ display: "inline-flex", alignItems: "center", gap: 4 }}
                disabled={draftParts.length === 0 || busy}
                onClick={() => setStep((s) => Math.min(3, s + 1))}
              >
                <span>下一步</span>
                <IconChevronRight size={13} />
              </button>
            ) : (
              <>
                <button className="btn" disabled={busy} onClick={() => void handleSubmit(false)}>
                  创建并编辑配置
                </button>
                <button className="btn primary" disabled={busy} onClick={() => void handleSubmit(true)}>
                  创建并开始编译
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
            if (tgt.kind === "scan_dir") void handleInspectBatch(undefined, sel);
            else if (tgt.kind === "save_dir") setSaveDir(sel);
            else if (tgt.kind === "bind_support" && tgt.partIndex !== undefined) {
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
