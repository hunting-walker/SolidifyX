import React, { useEffect, useRef, useState } from "react";
import {
  applyPresetToPartConfig,
  fetchDefaultConfig,
  fetchPresets,
  generateDoeGrid,
  inspectCliFile,
  loadCsvConfig,
  previewConfigLayout,
  saveCsvConfig,
} from "../api";
import type {
  CliInspectResponse,
  ConfigValidationError,
  CsvSaveResponse,
  GlobalConfigForm,
  LayoutPreviewResponse,
  PartConfigForm,
  PresetOption,
} from "../types";
import { FsPickerModal, type FsPickerMode } from "./FsPickerModal";

interface ConfigEditorPanelProps {
  initialCsvPath: string;
  onClose: () => void;
  onLayoutPreviewChange?: (preview: LayoutPreviewResponse, fitTop?: boolean) => void;
  onConfigSaved: (res: CsvSaveResponse) => void;
  onCompileSaved: (csvPath: string) => void;
  onLog: (level: "INFO" | "WARN" | "ERROR", msg: string) => void;
}

function parseFloatListInput(raw: string, fallback: number[]): number[] {
  const arr = raw
    .split(",")
    .map((s) => s.trim())
    .filter((s) => s !== "")
    .map((s) => Number(s))
    .filter((n) => Number.isFinite(n));
  return arr.length > 0 ? arr : fallback;
}

function parseIntListInput(raw: string): number[] {
  return raw
    .split(",")
    .map((s) => s.trim())
    .filter((s) => s !== "")
    .map((s) => Number(s))
    .filter((n) => Number.isInteger(n));
}

interface DraftNumberInputProps {
  value: number;
  fallback: number;
  onCommit: (val: number) => void;
  min?: number;
  max?: number;
  integer?: boolean;
  disabled?: boolean;
  syncKey?: string | number;
}

const DraftNumberInput: React.FC<DraftNumberInputProps> = ({
  value,
  fallback,
  onCommit,
  min,
  max,
  integer = false,
  disabled = false,
  syncKey,
}) => {
  const [draft, setDraft] = useState(String(value));
  const focusedRef = useRef(false);

  useEffect(() => {
    if (!focusedRef.current) {
      setDraft(String(value));
    }
  }, [value, syncKey]);

  const clampValue = (n: number): number => {
    let v = integer ? Math.round(n) : n;
    if (min !== undefined && v < min) v = min;
    if (max !== undefined && v > max) v = max;
    return v;
  };

  return (
    <input
      type="text"
      inputMode={integer ? "numeric" : "decimal"}
      disabled={disabled}
      value={draft}
      onFocus={() => {
        focusedRef.current = true;
      }}
      onChange={(e) => {
        const raw = e.target.value;
        setDraft(raw);
        const trimmed = raw.trim();
        if (
          trimmed === "" ||
          trimmed === "-" ||
          trimmed === "." ||
          trimmed === "-." ||
          trimmed.endsWith(".")
        ) {
          return;
        }
        const parsed = Number(trimmed);
        if (!Number.isFinite(parsed)) return;
        const val = integer ? Math.round(parsed) : parsed;
        if (min !== undefined && val < min) return;
        if (max !== undefined && val > max) return;
        onCommit(val);
      }}
      onBlur={() => {
        focusedRef.current = false;
        const trimmed = draft.trim();
        const parsed = trimmed === "" ? NaN : Number(trimmed);
        const finalVal = clampValue(Number.isFinite(parsed) ? parsed : fallback);
        onCommit(finalVal);
        setDraft(String(finalVal));
      }}
    />
  );
};

export const ConfigEditorPanel: React.FC<ConfigEditorPanelProps> = ({
  initialCsvPath,
  onClose,
  onLayoutPreviewChange,
  onConfigSaved,
  onCompileSaved,
  onLog,
}) => {
  const [csvPath, setCsvPath] = useState(initialCsvPath);
  const [globalCfg, setGlobalCfg] = useState<GlobalConfigForm | null>(null);
  const [parts, setParts] = useState<PartConfigForm[]>([]);
  const [activeIdx, setActiveIdx] = useState(0);
  const [presets, setPresets] = useState<PresetOption[]>([]);
  const [selectedPreset, setSelectedPreset] = useState("scheme_b");
  const [cliInfo, setCliInfo] = useState<CliInspectResponse | null>(null);
  const [pickerTarget, setPickerTarget] = useState<
    null | { mode: FsPickerMode; target: "csv_load" | "csv_save" | "cli_add" | "cli_cur" | "support_cur" }
  >(null);
  const [busy, setBusy] = useState(false);
  const [lockSpotXY, setLockSpotXY] = useState(false);
  const [validationErrors, setValidationErrors] = useState<ConfigValidationError[]>([]);
  const [layoutError, setLayoutError] = useState("");
  const [diskSnapshot, setDiskSnapshot] = useState<{
    csvPath: string;
    globalCfg: GlobalConfigForm;
    parts: PartConfigForm[];
  } | null>(null);
  const previewSeqRef = useRef(0);
  const skipNextDebounceRef = useRef(false);
  const [doeRows, setDoeRows] = useState(2);
  const [doeCols, setDoeCols] = useState(2);
  const [doeGapX, setDoeGapX] = useState(5);
  const [doeGapY, setDoeGapY] = useState(5);
  const [doeDeltaPower, setDoeDeltaPower] = useState(15);
  const [doeDeltaSpeed, setDoeDeltaSpeed] = useState(100);
  const [layerThicknessDraft, setLayerThicknessDraft] = useState("30");
  const [waitAfterDraft, setWaitAfterDraft] = useState("0");
  const [waitBeforeDraft, setWaitBeforeDraft] = useState("0");
  const [spotDwellDraft, setSpotDwellDraft] = useState("0.002");
  const [supportIdsDraft, setSupportIdsDraft] = useState("");

  const runInMemoryPreview = async (
    gcfg: GlobalConfigForm,
    partsList: PartConfigForm[],
    targetCsvPath: string,
    fitTop = false
  ) => {
    const seq = ++previewSeqRef.current;
    try {
      const res = await previewConfigLayout({
        csvPath: targetCsvPath,
        globalConfig: gcfg,
        parts: partsList,
      });
      if (seq !== previewSeqRef.current) return;
      setValidationErrors(res.errors || []);
      setLayoutError(res.layout_error || "");
      if (res.layout_preview && onLayoutPreviewChange) {
        onLayoutPreviewChange(res.layout_preview, fitTop);
      }
    } catch (e) {
      if (seq !== previewSeqRef.current) return;
      setLayoutError(e instanceof Error ? e.message : String(e));
    }
  };

  const applyDiskBaseline = (nextPath: string, gcfg: GlobalConfigForm, partsList: PartConfigForm[]) => {
    setDiskSnapshot({
      csvPath: nextPath,
      globalCfg: JSON.parse(JSON.stringify(gcfg)) as GlobalConfigForm,
      parts: JSON.parse(JSON.stringify(partsList)) as PartConfigForm[],
    });
  };

  const loadFromPathOrDefault = async (targetPath?: string) => {
    setBusy(true);
    try {
      const cfg = targetPath ? await loadCsvConfig(targetPath) : await fetchDefaultConfig();
      skipNextDebounceRef.current = true;
      setCsvPath(cfg.csv_path);
      setGlobalCfg(cfg.global_config);
      setParts(cfg.parts);
      setActiveIdx(0);
      setCliInfo(null);
      if (targetPath) {
        applyDiskBaseline(cfg.csv_path, cfg.global_config, cfg.parts);
        onLog("INFO", `已加载配置 CSV (${cfg.parts.length} 个零件): ${cfg.csv_path}`);
      } else {
        setDiskSnapshot(null);
      }
      await runInMemoryPreview(cfg.global_config, cfg.parts, cfg.csv_path, true);
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      onLog("WARN", `无法读取 '${targetPath || ""}' (${msg})，已初始化默认配置模板`);
      const def = await fetchDefaultConfig();
      skipNextDebounceRef.current = true;
      setCsvPath(def.csv_path);
      setGlobalCfg(def.global_config);
      setParts(def.parts);
      setActiveIdx(0);
      setDiskSnapshot(null);
      await runInMemoryPreview(def.global_config, def.parts, def.csv_path, true);
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    void fetchPresets().then((r) => setPresets(r.presets)).catch(() => undefined);
    void loadFromPathOrDefault(initialCsvPath);
  }, []);

  const currentPart = parts[activeIdx] || null;

  const globalThicknessKey = globalCfg ? globalCfg.layer_thickness_um.join(",") : "";
  const globalWaitAfterKey = globalCfg ? globalCfg.wait_after_layer_s.join(",") : "";
  const globalWaitBeforeKey = globalCfg ? globalCfg.wait_before_layer_s.join(",") : "";
  const partDwellKey = currentPart ? currentPart.spot_dwell_time_s.join(",") : "";
  const partSupportIdsKey = currentPart ? currentPart.support_entity_ids.join(",") : "";

  useEffect(() => {
    if (!globalCfg) return;
    setLayerThicknessDraft(globalThicknessKey);
    setWaitAfterDraft(globalWaitAfterKey);
    setWaitBeforeDraft(globalWaitBeforeKey);
  }, [globalThicknessKey, globalWaitAfterKey, globalWaitBeforeKey]);

  useEffect(() => {
    if (!currentPart) return;
    setSpotDwellDraft(partDwellKey);
    setSupportIdsDraft(partSupportIdsKey);
  }, [activeIdx, partDwellKey, partSupportIdsKey]);

  const flushDraftsToConfig = (): { nextGlobalCfg: GlobalConfigForm; nextParts: PartConfigForm[] } => {
    if (!globalCfg) {
      return { nextGlobalCfg: globalCfg as unknown as GlobalConfigForm, nextParts: parts };
    }
    const nextThickness = parseFloatListInput(layerThicknessDraft, globalCfg.layer_thickness_um);
    const nextWaitAfter = parseFloatListInput(waitAfterDraft, globalCfg.wait_after_layer_s);
    const nextWaitBefore = parseFloatListInput(waitBeforeDraft, [0]);
    const nextGlobalCfg: GlobalConfigForm = {
      ...globalCfg,
      layer_thickness_um: nextThickness,
      wait_after_layer_s: nextWaitAfter,
      wait_before_layer_s: nextWaitBefore,
    };
    setLayerThicknessDraft(nextThickness.join(","));
    setWaitAfterDraft(nextWaitAfter.join(","));
    setWaitBeforeDraft(nextWaitBefore.join(","));
    setGlobalCfg(nextGlobalCfg);

    const nextParts = parts.map((p, idx) => {
      if (idx !== activeIdx) return p;
      const dwellFallback = p.spot_dwell_time_s.length > 0 ? p.spot_dwell_time_s : [0.002];
      const nextDwell = parseFloatListInput(spotDwellDraft, dwellFallback);
      const nextSupportIds = parseIntListInput(supportIdsDraft);
      setSpotDwellDraft(nextDwell.join(","));
      setSupportIdsDraft(nextSupportIds.join(","));
      return {
        ...p,
        spot_dwell_time_s: nextDwell,
        support_entity_ids: nextSupportIds,
      };
    });
    setParts(nextParts);
    return { nextGlobalCfg, nextParts };
  };

  useEffect(() => {
    if (!currentPart || currentPart.geometry_source !== "cli" || !currentPart.cli_file_path) {
      setCliInfo(null);
      return;
    }
    let cancelled = false;
    void inspectCliFile(currentPart.cli_file_path)
      .then((info) => {
        if (!cancelled) setCliInfo(info);
      })
      .catch(() => {
        if (!cancelled) setCliInfo(null);
      });
    return () => {
      cancelled = true;
    };
  }, [activeIdx, currentPart?.geometry_source, currentPart?.cli_file_path]);

  const updateCurrentPart = (patch: Partial<PartConfigForm>) => {
    setParts((prev) => prev.map((p, idx) => (idx === activeIdx ? { ...p, ...patch } : p)));
  };

  useEffect(() => {
    if (!globalCfg || parts.length === 0) return;
    if (skipNextDebounceRef.current) {
      skipNextDebounceRef.current = false;
      return;
    }
    const timer = window.setTimeout(() => {
      void runInMemoryPreview(globalCfg, parts, csvPath, false);
    }, 250);
    return () => window.clearTimeout(timer);
  }, [globalCfg, parts, csvPath]);

  const isDirty = Boolean(
    globalCfg &&
      (!diskSnapshot ||
        diskSnapshot.csvPath !== csvPath ||
        JSON.stringify(diskSnapshot.globalCfg) !== JSON.stringify(globalCfg) ||
        JSON.stringify(diskSnapshot.parts) !== JSON.stringify(parts))
  );

  const handleRevertToDisk = () => {
    if (!diskSnapshot) return;
    const restoredGlobal = JSON.parse(JSON.stringify(diskSnapshot.globalCfg)) as GlobalConfigForm;
    const restoredParts = JSON.parse(JSON.stringify(diskSnapshot.parts)) as PartConfigForm[];
    skipNextDebounceRef.current = true;
    setCsvPath(diskSnapshot.csvPath);
    setGlobalCfg(restoredGlobal);
    setParts(restoredParts);
    setActiveIdx(0);
    void runInMemoryPreview(restoredGlobal, restoredParts, diskSnapshot.csvPath, true);
    onLog("INFO", `已还原到磁盘版本: ${diskSnapshot.csvPath}`);
  };

  const handleAddCliPart = async (cliPath: string) => {
    const { nextParts } = flushDraftsToConfig();
    setBusy(true);
    try {
      const info = await inspectCliFile(cliPath);
      const basePart = nextParts[activeIdx] || currentPart;
      const baseTemplate = basePart
        ? { ...basePart }
        : (await fetchDefaultConfig()).parts[0];
      const presetRes = await applyPresetToPartConfig(baseTemplate, selectedPreset || "scheme_b");
      const newPart: PartConfigForm = {
        ...presetRes.part,
        part_id: nextParts.length + 1,
        geometry_source: "cli",
        cli_file_path: info.file_path,
        support_cli_file_path: info.suggested_support_cli || "",
        coordinate_mode: nextParts.length === 0 ? "keep_magics" : "override",
        export_editable_vectors: "all",
      };
      setParts([...nextParts, newPart]);
      setActiveIdx(nextParts.length);
      setCliInfo(info);
      onLog(
        info.is_floating_z ? "WARN" : "INFO",
        `已导入 .cli: ${info.layer_count} 层 (${info.size_x_mm}×${info.size_y_mm} mm, dz=${info.inferred_thickness_um} um)` +
          (info.suggested_support_cli ? `，已自动配对支撑: ${info.suggested_support_cli}` : "")
      );
    } catch (e) {
      onLog("ERROR", `导入 CLI 失败: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setBusy(false);
    }
  };

  const handleAddRectPart = () => {
    if (!currentPart) return;
    const { nextParts } = flushDraftsToConfig();
    const basePart = nextParts[activeIdx] || currentPart;
    const nextId = nextParts.length + 1;
    const copy: PartConfigForm = {
      ...basePart,
      part_id: nextId,
      geometry_source: "rect",
      cli_file_path: "",
      support_cli_file_path: "",
      coordinate_mode: "override",
      cx_mm: Number((basePart.cx_mm + 12).toFixed(2)),
      sample_size_x_mm: 5,
      sample_size_y_mm: 5,
      layer_start: 1,
      layer_end: 5,
      export_editable_vectors: "all",
    };
    setParts([...nextParts, copy]);
    setActiveIdx(nextParts.length);
  };

  const handleDuplicateCurrent = () => {
    if (!currentPart) return;
    const { nextParts } = flushDraftsToConfig();
    const basePart = nextParts[activeIdx] || currentPart;
    const copy: PartConfigForm = {
      ...basePart,
      part_id: nextParts.length + 1,
      coordinate_mode: "override",
      cx_mm: Number((basePart.cx_mm + 12).toFixed(2)),
    };
    setParts([...nextParts, copy]);
    setActiveIdx(nextParts.length);
  };

  const handleDeleteCurrent = () => {
    const { nextParts } = flushDraftsToConfig();
    if (nextParts.length <= 1) {
      onLog("WARN", "至少保留 1 个零件");
      return;
    }
    const next = nextParts
      .filter((_, idx) => idx !== activeIdx)
      .map((p, idx) => ({ ...p, part_id: idx + 1 }));
    setParts(next);
    setActiveIdx(Math.max(0, activeIdx - 1));
  };

  const handleApplyPreset = async () => {
    if (!currentPart) return;
    const { nextParts } = flushDraftsToConfig();
    const targetPart = nextParts[activeIdx] || currentPart;
    try {
      const res = await applyPresetToPartConfig(targetPart, selectedPreset);
      updateCurrentPart({ ...res.part, export_editable_vectors: targetPart.export_editable_vectors || "all" });
      onLog("INFO", `Part ${targetPart.part_id} 已套用预设 [${selectedPreset}]`);
    } catch (e) {
      onLog("ERROR", `套用预设失败: ${e instanceof Error ? e.message : String(e)}`);
    }
  };

  const handleGenerateDoe = async (replaceAll: boolean) => {
    if (!currentPart) return;
    const { nextParts } = flushDraftsToConfig();
    const targetPart = nextParts[activeIdx] || currentPart;
    try {
      const startId = replaceAll ? 1 : nextParts.length + 1;
      const res = await generateDoeGrid({
        part: targetPart,
        rows: doeRows,
        cols: doeCols,
        gap_x_mm: doeGapX,
        gap_y_mm: doeGapY,
        delta_power_row_w: doeDeltaPower,
        delta_speed_col: doeDeltaSpeed,
        start_part_id: startId,
      });
      if (replaceAll) {
        setParts(res.parts);
        setActiveIdx(0);
      } else {
        setParts([...nextParts, ...res.parts].map((p, idx) => ({ ...p, part_id: idx + 1 })));
      }
      onLog("INFO", `已生成 ${doeRows}×${doeCols} = ${res.parts.length} 件 DoE 正交试样阵列`);
    } catch (e) {
      onLog("ERROR", `DoE 生成失败: ${e instanceof Error ? e.message : String(e)}`);
    }
  };

  const saveAndPreview = async (compileAfter: boolean) => {
    if (!globalCfg || parts.length === 0) return;
    const { nextGlobalCfg, nextParts } = flushDraftsToConfig();
    setBusy(true);
    try {
      const res = await saveCsvConfig(csvPath, nextGlobalCfg, nextParts);
      skipNextDebounceRef.current = true;
      setCsvPath(res.csv_path);
      setGlobalCfg(res.global_config);
      setParts(res.parts);
      applyDiskBaseline(res.csv_path, res.global_config, res.parts);
      setValidationErrors([]);
      setLayoutError(res.layout_error || "");
      onConfigSaved(res);
      if (res.layout_error) {
        onLog("WARN", `CSV 已保存，但排布预览未完成: ${res.layout_error}`);
      } else if (res.layout_preview) {
        onLog(
          res.layout_preview.has_severe_collision ? "WARN" : "INFO",
          `CSV 已保存并刷新排布 (${res.csv_path})：${res.layout_preview.summary}`
        );
      }
      if (compileAfter) {
        onCompileSaved(res.csv_path);
      }
    } catch (e) {
      onLog("ERROR", `保存配置失败: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setBusy(false);
    }
  };

  if (!globalCfg || !currentPart) {
    return (
      <aside className="config-panel">
        <div className="config-scroll">
          <div style={{ color: "var(--text-muted)" }}>正在初始化配置工作台...</div>
        </div>
      </aside>
    );
  }

  return (
    <aside className="config-panel">
      <div className="config-scroll">
        <div className="card">
          <div className="card-title">
            <span style={{ display: "flex", alignItems: "center", gap: 6 }}>
              <span>CSV 双向可视化配置器</span>
              {isDirty && <span className="badge warn-badge">未保存 ●</span>}
            </span>
            <div style={{ display: "flex", gap: 4 }}>
              {diskSnapshot && isDirty && (
                <button
                  className="btn"
                  style={{ padding: "2px 7px", fontSize: 11 }}
                  onClick={handleRevertToDisk}
                >
                  还原到磁盘版本
                </button>
              )}
              <button className="btn" style={{ padding: "2px 8px", fontSize: 11 }} onClick={onClose}>
                ← 返回审图栏
              </button>
            </div>
          </div>
          {(validationErrors.length > 0 || layoutError) && (
            <div
              style={{
                background: "rgba(239, 68, 68, 0.12)",
                border: "1px solid rgba(239, 68, 68, 0.45)",
                borderRadius: 6,
                padding: "6px 8px",
                fontSize: 11,
                color: "#fca5a5",
                display: "flex",
                flexDirection: "column",
                gap: 3,
              }}
            >
              {validationErrors.map((err, i) => (
                <div key={`${err.scope}-${err.part_id}-${err.field}-${i}`}>
                  • {err.scope === "global" ? "[全局]" : `[P${err.part_id}]`} {err.message}
                </div>
              ))}
              {layoutError && <div>• [排布] {layoutError}</div>}
            </div>
          )}
          <div className="field-row">
            <label>当前配置 CSV 路径</label>
            <div className="input-group">
              <input type="text" value={csvPath} onChange={(e) => setCsvPath(e.target.value)} />
              <button
                className="btn"
                onClick={() => setPickerTarget({ mode: "csv", target: "csv_load" })}
              >
                加载
              </button>
              <button
                className="btn"
                onClick={() => setPickerTarget({ mode: "csv_save", target: "csv_save" })}
              >
                另存路径
              </button>
            </div>
          </div>
          <div style={{ display: "flex", gap: 6 }}>
            <button className="btn" style={{ flex: 1 }} onClick={() => void loadFromPathOrDefault(csvPath)}>
              重新读取 CSV
            </button>
            <button className="btn" style={{ flex: 1 }} onClick={() => void loadFromPathOrDefault(undefined)}>
              重置空白模板
            </button>
          </div>
        </div>

        <div className="card">
          <div className="card-title">
            <span>全局基板与铺粉参数</span>
          </div>
          <div className="grid-2">
            <div className="field-row">
              <label>基板 X (mm)</label>
              <DraftNumberInput
                value={globalCfg.base_plate_x_mm}
                fallback={100}
                min={1}
                onCommit={(v) => setGlobalCfg((prev) => (prev ? { ...prev, base_plate_x_mm: v } : prev))}
              />
            </div>
            <div className="field-row">
              <label>基板 Y (mm)</label>
              <DraftNumberInput
                value={globalCfg.base_plate_y_mm}
                fallback={100}
                min={1}
                onCommit={(v) => setGlobalCfg((prev) => (prev ? { ...prev, base_plate_y_mm: v } : prev))}
              />
            </div>
            <div className="field-row">
              <label>名义层厚 (um)</label>
              <input
                type="text"
                value={layerThicknessDraft}
                onChange={(e) => setLayerThicknessDraft(e.target.value)}
                onBlur={() => {
                  const parsed = parseFloatListInput(layerThicknessDraft, globalCfg.layer_thickness_um);
                  setLayerThicknessDraft(parsed.join(","));
                  setGlobalCfg((prev) => (prev ? { ...prev, layer_thickness_um: parsed } : prev));
                }}
              />
            </div>
            <div className="field-row">
              <label>层后等待 (s)</label>
              <input
                type="text"
                value={waitAfterDraft}
                onChange={(e) => setWaitAfterDraft(e.target.value)}
                onBlur={() => {
                  const parsed = parseFloatListInput(waitAfterDraft, globalCfg.wait_after_layer_s);
                  setWaitAfterDraft(parsed.join(","));
                  setGlobalCfg((prev) => (prev ? { ...prev, wait_after_layer_s: parsed } : prev));
                }}
              />
            </div>
          </div>
          <details className="details-group">
            <summary>全局高级选项（等待/时间小数位/空层策略）</summary>
            <div className="details-body grid-3">
              <div className="field-row">
                <label>层前等待 (s)</label>
                <input
                  type="text"
                  value={waitBeforeDraft}
                  onChange={(e) => setWaitBeforeDraft(e.target.value)}
                  onBlur={() => {
                    const parsed = parseFloatListInput(waitBeforeDraft, [0]);
                    setWaitBeforeDraft(parsed.join(","));
                    setGlobalCfg((prev) => (prev ? { ...prev, wait_before_layer_s: parsed } : prev));
                  }}
                />
              </div>
              <div className="field-row">
                <label>时间小数位</label>
                <DraftNumberInput
                  value={globalCfg.time_decimal_places}
                  fallback={6}
                  min={3}
                  max={6}
                  integer
                  onCommit={(v) => setGlobalCfg((prev) => (prev ? { ...prev, time_decimal_places: v } : prev))}
                />
              </div>
              <div className="field-row">
                <label>空层策略</label>
                <select
                  value={globalCfg.empty_layer_policy}
                  onChange={(e) =>
                    setGlobalCfg({ ...globalCfg, empty_layer_policy: e.target.value as "placeholder" | "error" })
                  }
                >
                  <option value="placeholder">placeholder</option>
                  <option value="error">error</option>
                </select>
              </div>
            </div>
          </details>
        </div>

        <div className="card">
          <div className="card-title">
            <span>零件列表 ({parts.length} 个)</span>
            <div style={{ display: "flex", gap: 4 }}>
              <button className="btn" style={{ padding: "2px 6px", fontSize: 11 }} onClick={() => setPickerTarget({ mode: "cli", target: "cli_add" })}>
                + .cli
              </button>
              <button className="btn" style={{ padding: "2px 6px", fontSize: 11 }} onClick={handleAddRectPart}>
                + 矩形
              </button>
              <button className="btn" style={{ padding: "2px 6px", fontSize: 11 }} onClick={handleDuplicateCurrent}>
                复制
              </button>
              <button className="btn" style={{ padding: "2px 6px", fontSize: 11 }} onClick={handleDeleteCurrent}>
                删
              </button>
            </div>
          </div>

          <div className="part-pills">
            {parts.map((p, idx) => (
              <button
                key={p.part_id}
                className={`btn ${idx === activeIdx ? "primary" : ""}`}
                style={{ padding: "3px 8px", fontSize: 11 }}
                onClick={() => {
                  if (idx !== activeIdx) {
                    flushDraftsToConfig();
                    setActiveIdx(idx);
                  }
                }}
              >
                P{p.part_id} ({p.geometry_source})
              </button>
            ))}
          </div>

          {cliInfo && (
            <div
              style={{
                background: "var(--bg-input)",
                border: `1px solid ${cliInfo.is_floating_z ? "var(--warn)" : "var(--border)"}`,
                borderRadius: 6,
                padding: "6px 8px",
                fontSize: 11,
                fontFamily: "var(--font-mono)",
              }}
            >
              <div>
                CLI: {cliInfo.layer_count}层 · {cliInfo.size_x_mm}×{cliInfo.size_y_mm}mm · Z=[{cliInfo.z_min_mm}, {cliInfo.z_max_mm}] · dz≈{cliInfo.inferred_thickness_um}um
              </div>
              <div style={{ color: "var(--text-muted)" }}>
                Entity IDs: [{cliInfo.closed_entity_ids.join(", ") || "none"}]
                {cliInfo.is_floating_z && <span style={{ color: "var(--warn)", marginLeft: 6 }}>⚠ 悬空起始 Z</span>}
              </div>
            </div>
          )}

          <div className="input-group">
            <select value={selectedPreset} onChange={(e) => setSelectedPreset(e.target.value)}>
              {presets.map((pr) => (
                <option key={pr.key} value={pr.key}>
                  {pr.label}
                </option>
              ))}
            </select>
            <button className="btn" style={{ whiteSpace: "nowrap" }} onClick={() => void handleApplyPreset()}>
              套用预设
            </button>
          </div>

          <div className="grid-2">
            <div className="field-row">
              <label>几何源</label>
              <select
                value={currentPart.geometry_source}
                onChange={(e) => updateCurrentPart({ geometry_source: e.target.value as "cli" | "rect" })}
              >
                <option value="cli">cli (复杂切片)</option>
                <option value="rect">rect (矩形试样)</option>
              </select>
            </div>
            <div className="field-row">
              <label>坐标映射</label>
              <select
                value={currentPart.coordinate_mode}
                onChange={(e) => updateCurrentPart({ coordinate_mode: e.target.value as "keep_magics" | "override" })}
              >
                <option value="keep_magics">keep_magics</option>
                <option value="override">override (基板偏置)</option>
              </select>
            </div>
          </div>

          {currentPart.geometry_source === "cli" ? (
            <>
              <div className="field-row">
                <label>实体 .cli 文件</label>
                <div className="input-group">
                  <input
                    type="text"
                    value={currentPart.cli_file_path}
                    onChange={(e) => updateCurrentPart({ cli_file_path: e.target.value })}
                  />
                  <button className="btn" onClick={() => setPickerTarget({ mode: "cli", target: "cli_cur" })}>
                    浏览
                  </button>
                </div>
              </div>
              <div className="field-row">
                <label>配套支撑 .cli (可选)</label>
                <div className="input-group">
                  <input
                    type="text"
                    value={currentPart.support_cli_file_path}
                    onChange={(e) => updateCurrentPart({ support_cli_file_path: e.target.value })}
                  />
                  <button className="btn" onClick={() => setPickerTarget({ mode: "cli", target: "support_cur" })}>
                    浏览
                  </button>
                </div>
              </div>
            </>
          ) : (
            <div className="grid-2">
              <div className="field-row">
                <label>矩形宽 X (mm)</label>
                <DraftNumberInput
                  syncKey={activeIdx}
                  value={currentPart.sample_size_x_mm}
                  fallback={4}
                  min={0.1}
                  onCommit={(v) => updateCurrentPart({ sample_size_x_mm: v })}
                />
              </div>
              <div className="field-row">
                <label>矩形深 Y (mm)</label>
                <DraftNumberInput
                  syncKey={activeIdx}
                  value={currentPart.sample_size_y_mm}
                  fallback={4}
                  min={0.1}
                  onCommit={(v) => updateCurrentPart({ sample_size_y_mm: v })}
                />
              </div>
              <div className="field-row">
                <label>起始层</label>
                <DraftNumberInput
                  syncKey={activeIdx}
                  value={currentPart.layer_start}
                  fallback={1}
                  min={1}
                  integer
                  onCommit={(v) => updateCurrentPart({ layer_start: v })}
                />
              </div>
              <div className="field-row">
                <label>终止层</label>
                <DraftNumberInput
                  syncKey={activeIdx}
                  value={currentPart.layer_end}
                  fallback={1}
                  min={1}
                  integer
                  onCommit={(v) => updateCurrentPart({ layer_end: v })}
                />
              </div>
            </div>
          )}

          <div className="grid-2">
            <div className="field-row">
              <label>中心 X (mm)</label>
              <DraftNumberInput
                syncKey={activeIdx}
                value={currentPart.cx_mm}
                fallback={0}
                disabled={currentPart.geometry_source === "cli" && currentPart.coordinate_mode === "keep_magics"}
                onCommit={(v) => updateCurrentPart({ cx_mm: v })}
              />
            </div>
            <div className="field-row">
              <label>中心 Y (mm)</label>
              <DraftNumberInput
                syncKey={activeIdx}
                value={currentPart.cy_mm}
                fallback={0}
                disabled={currentPart.geometry_source === "cli" && currentPart.coordinate_mode === "keep_magics"}
                onCommit={(v) => updateCurrentPart({ cy_mm: v })}
              />
            </div>
            <div className="field-row">
              <label>熔融策略 (1线/2矩点/3蜂点/4外回/5内回)</label>
              <select
                value={currentPart.melt_strategy}
                onChange={(e) => updateCurrentPart({ melt_strategy: Number(e.target.value) || 1 })}
              >
                <option value={1}>1 = 隔行/平行线扫</option>
                <option value={2}>2 = 矩形网格点熔</option>
                <option value={3}>3 = 蜂窝六角点熔</option>
                <option value={4}>4 = 回形线(外→内)</option>
                <option value={5}>5 = 回形线(内→外)</option>
              </select>
            </div>
            <div className="field-row">
              <label>纯度约束</label>
              <select
                value={currentPart.pure_scan_mode}
                onChange={(e) => updateCurrentPart({ pure_scan_mode: e.target.value as PartConfigForm["pure_scan_mode"] })}
              >
                <option value="adaptive">adaptive (混合)</option>
                <option value="full_spot">full_spot (全点熔)</option>
                <option value="full_line">full_line (全线扫)</option>
              </select>
            </div>
            <div className="field-row">
              <label>填充功率 (W)</label>
              <DraftNumberInput
                syncKey={activeIdx}
                value={currentPart.power_hatch_w}
                fallback={0}
                min={0}
                onCommit={(v) => updateCurrentPart({ power_hatch_w: v })}
              />
            </div>
            {currentPart.melt_strategy === 2 || currentPart.melt_strategy === 3 ? (
              <div className="field-row">
                <label>点熔驻留时间 (s)</label>
                <input
                  type="text"
                  value={spotDwellDraft}
                  onChange={(e) => setSpotDwellDraft(e.target.value)}
                  onBlur={() => {
                    const fallback = currentPart.spot_dwell_time_s.length > 0 ? currentPart.spot_dwell_time_s : [0.002];
                    const parsed = parseFloatListInput(spotDwellDraft, fallback);
                    setSpotDwellDraft(parsed.join(","));
                    updateCurrentPart({ spot_dwell_time_s: parsed });
                  }}
                />
              </div>
            ) : (
              <div className="field-row">
                <label>线扫速度 (mm/s)</label>
                <DraftNumberInput
                  syncKey={activeIdx}
                  value={currentPart.scan_speed_hatch_mm_s}
                  fallback={100}
                  min={0.001}
                  onCommit={(v) => updateCurrentPart({ scan_speed_hatch_mm_s: v })}
                />
              </div>
            )}
            <div className="field-row">
              <label>扫描线间距 h (mm)</label>
              <DraftNumberInput
                syncKey={activeIdx}
                value={currentPart.line_offset_hatch_mm}
                fallback={0.1}
                min={0.001}
                onCommit={(v) => updateCurrentPart({ line_offset_hatch_mm: v })}
              />
            </div>
            <div className="field-row">
              <label>可编辑 CSV 导出层</label>
              <input
                type="text"
                value={currentPart.export_editable_vectors}
                onChange={(e) => updateCurrentPart({ export_editable_vectors: e.target.value })}
              />
            </div>
          </div>

          <div className="check-row">
            <label className="check-label">
              <input
                type="checkbox"
                checked={currentPart.switch_contour === 1}
                onChange={(e) => updateCurrentPart({ switch_contour: e.target.checked ? 1 : 0 })}
              />
              开启轮廓扫描
            </label>
            <label className="check-label">
              <input
                type="checkbox"
                checked={currentPart.switch_adaptive_zoning === 1}
                onChange={(e) => updateCurrentPart({ switch_adaptive_zoning: e.target.checked ? 1 : 0 })}
              />
              6分区特征识别
            </label>
          </div>

          <details className="details-group">
            <summary>高级分组 1：跳线/跳点轮次、层间旋转与冷却等待</summary>
            <div className="details-body grid-3">
              <div className="field-row">
                <label>跳线步数</label>
                <DraftNumberInput syncKey={activeIdx} value={currentPart.line_order_hatch} fallback={1} min={1} integer onCommit={(v) => updateCurrentPart({ line_order_hatch: v })} />
              </div>
              <div className="field-row">
                <label style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <span>点距 X (mm)</span>
                  <label className="check-label" style={{ fontSize: 10 }}>
                    <input
                      type="checkbox"
                      checked={lockSpotXY}
                      onChange={(e) => setLockSpotXY(e.target.checked)}
                    />
                    锁定 X=Y
                  </label>
                </label>
                <DraftNumberInput
                  syncKey={activeIdx}
                  value={currentPart.spot_offset_x_mm}
                  fallback={0.1}
                  min={0.001}
                  onCommit={(v) =>
                    updateCurrentPart(lockSpotXY ? { spot_offset_x_mm: v, spot_offset_y_mm: v } : { spot_offset_x_mm: v })
                  }
                />
              </div>
              <div className="field-row">
                <label>点距 Y (mm)</label>
                <DraftNumberInput
                  syncKey={activeIdx}
                  value={currentPart.spot_offset_y_mm}
                  fallback={0.1}
                  min={0.001}
                  onCommit={(v) =>
                    updateCurrentPart(lockSpotXY ? { spot_offset_x_mm: v, spot_offset_y_mm: v } : { spot_offset_y_mm: v })
                  }
                />
              </div>
              <div className="field-row">
                <label>层间旋转步长(°)</label>
                <DraftNumberInput syncKey={activeIdx} value={currentPart.interlayer_rotate_step_deg} fallback={0} onCommit={(v) => updateCurrentPart({ interlayer_rotate_step_deg: v })} />
              </div>
              <div className="field-row">
                <label>轮次末冷却 (s)</label>
                <DraftNumberInput syncKey={activeIdx} value={currentPart.wait_after_round_s} fallback={0} min={0} onCommit={(v) => updateCurrentPart({ wait_after_round_s: v })} />
              </div>
              <div className="field-row">
                <label>隔行模式</label>
                <select value={currentPart.line_interlace_mode} onChange={(e) => updateCurrentPart({ line_interlace_mode: e.target.value as "sequential" | "halving" })}>
                  <option value="sequential">sequential</option>
                  <option value="halving">halving (对半插空)</option>
                </select>
              </div>
              <div className="field-row">
                <label>点熔轮次跳步 X</label>
                <DraftNumberInput syncKey={activeIdx} value={currentPart.spot_order_x} fallback={1} min={1} integer onCommit={(v) => updateCurrentPart({ spot_order_x: v })} />
              </div>
            </div>
          </details>

          <details className="details-group">
            <summary>高级分组 2：轮廓补偿、实体支撑ID与支撑参数</summary>
            <div className="details-body grid-3">
              <div className="field-row">
                <label>轮廓功率 (W)</label>
                <DraftNumberInput syncKey={activeIdx} value={currentPart.power_contour_w} fallback={0} min={0} onCommit={(v) => updateCurrentPart({ power_contour_w: v })} />
              </div>
              <div className="field-row">
                <label>轮廓速度 (mm/s)</label>
                <DraftNumberInput syncKey={activeIdx} value={currentPart.scan_speed_contour_mm_s} fallback={1} min={0.001} onCommit={(v) => updateCurrentPart({ scan_speed_contour_mm_s: v })} />
              </div>
              <div className="field-row">
                <label>光斑补偿 (mm)</label>
                <DraftNumberInput syncKey={activeIdx} value={currentPart.beam_compensation_mm} fallback={0} onCommit={(v) => updateCurrentPart({ beam_compensation_mm: v })} />
              </div>
              <div className="field-row">
                <label>支撑实体 IDs</label>
                <input
                  type="text"
                  placeholder="如 2,3"
                  value={supportIdsDraft}
                  onChange={(e) => setSupportIdsDraft(e.target.value)}
                  onBlur={() => {
                    const parsed = parseIntListInput(supportIdsDraft);
                    setSupportIdsDraft(parsed.join(","));
                    updateCurrentPart({ support_entity_ids: parsed });
                  }}
                />
              </div>
              <div className="field-row">
                <label>支撑功率 (W)</label>
                <DraftNumberInput syncKey={activeIdx} value={currentPart.power_support_w} fallback={0} min={0} onCommit={(v) => updateCurrentPart({ power_support_w: v })} />
              </div>
              <div className="field-row">
                <label>支撑速度 (mm/s)</label>
                <DraftNumberInput syncKey={activeIdx} value={currentPart.scan_speed_support_mm_s} fallback={1} min={0.001} onCommit={(v) => updateCurrentPart({ scan_speed_support_mm_s: v })} />
              </div>
            </div>
          </details>

          <details className="details-group">
            <summary>高级分组 3：上下表面、薄壁中轴与分区优化器开关</summary>
            <div className="details-body grid-3">
              <div className="field-row">
                <label>Downskin 功率</label>
                <DraftNumberInput syncKey={activeIdx} value={currentPart.downskin_power_w} fallback={0} min={0} onCommit={(v) => updateCurrentPart({ downskin_power_w: v })} />
              </div>
              <div className="field-row">
                <label>Upskin 功率</label>
                <DraftNumberInput syncKey={activeIdx} value={currentPart.upskin_power_w} fallback={0} min={0} onCommit={(v) => updateCurrentPart({ upskin_power_w: v })} />
              </div>
              <div className="field-row">
                <label>薄壁阈值 (mm)</label>
                <DraftNumberInput syncKey={activeIdx} value={currentPart.thinwall_threshold_mm} fallback={0.25} min={0.01} onCommit={(v) => updateCurrentPart({ thinwall_threshold_mm: v })} />
              </div>
              <div className="field-row">
                <label>薄壁策略</label>
                <select value={currentPart.thinwall_strategy} onChange={(e) => updateCurrentPart({ thinwall_strategy: e.target.value as "medial" | "spot" })}>
                  <option value="medial">medial (Voronoi 中轴)</option>
                  <option value="spot">spot (定点数点熔)</option>
                </select>
              </div>
              <div className="field-row">
                <label>短线门槛 (mm)</label>
                <DraftNumberInput syncKey={activeIdx} value={currentPart.short_vec_min_len_mm} fallback={0.05} min={0} onCommit={(v) => updateCurrentPart({ short_vec_min_len_mm: v })} />
              </div>
              <div className="field-row">
                <label>核心合层</label>
                <DraftNumberInput syncKey={activeIdx} value={currentPart.core_combine_layers} fallback={1} min={1} integer onCommit={(v) => updateCurrentPart({ core_combine_layers: v })} />
              </div>
            </div>
            <div className="check-row" style={{ marginTop: 6 }}>
              <label className="check-label">
                <input type="checkbox" checked={currentPart.switch_monotone_decomp === 1} onChange={(e) => updateCurrentPart({ switch_monotone_decomp: e.target.checked ? 1 : 0 })} />
                单调域拆岛
              </label>
              <label className="check-label">
                <input type="checkbox" checked={currentPart.switch_tsp_sort === 1} onChange={(e) => updateCurrentPart({ switch_tsp_sort: e.target.checked ? 1 : 0 })} />
                TSP 排序
              </label>
              <label className="check-label">
                <input type="checkbox" checked={currentPart.switch_upwind_sort === 1} onChange={(e) => updateCurrentPart({ switch_upwind_sort: e.target.checked ? 1 : 0 })} />
                逆风带序
              </label>
              <label className="check-label">
                <input type="checkbox" checked={currentPart.switch_short_vec_control === 1} onChange={(e) => updateCurrentPart({ switch_short_vec_control: e.target.checked ? 1 : 0 })} />
                短线热控
              </label>
            </div>
          </details>

          <details className="details-group">
            <summary>DoE 正交实验矩阵一键扩展（基于当前零件）</summary>
            <div className="details-body">
              <div className="grid-3">
                <div className="field-row">
                  <label>行数 (ΔP)</label>
                  <DraftNumberInput value={doeRows} fallback={1} min={1} max={8} integer onCommit={setDoeRows} />
                </div>
                <div className="field-row">
                  <label>列数 (Δv/τ)</label>
                  <DraftNumberInput value={doeCols} fallback={1} min={1} max={8} integer onCommit={setDoeCols} />
                </div>
                <div className="field-row">
                  <label>间距 X/Y (mm)</label>
                  <DraftNumberInput value={doeGapX} fallback={2} min={0} onCommit={(v) => { setDoeGapX(v); setDoeGapY(v); }} />
                </div>
                <div className="field-row">
                  <label>ΔPower/行 (W)</label>
                  <DraftNumberInput value={doeDeltaPower} fallback={0} onCommit={setDoeDeltaPower} />
                </div>
                <div className="field-row">
                  <label>ΔSpeed 或 Dwell</label>
                  <DraftNumberInput value={doeDeltaSpeed} fallback={0} onCommit={setDoeDeltaSpeed} />
                </div>
              </div>
              <div className="grid-2">
                <button className="btn" onClick={() => void handleGenerateDoe(true)}>生成并替换列表</button>
                <button className="btn" onClick={() => void handleGenerateDoe(false)}>生成并追加零件</button>
              </div>
            </div>
          </details>
        </div>
      </div>

      <div className="config-footer">
        <button className="btn" disabled={busy} onClick={() => void saveAndPreview(false)}>
          保存 CSV 并刷新排布
        </button>
        <button className="btn primary" disabled={busy} onClick={() => void saveAndPreview(true)}>
          保存并立即编译
        </button>
      </div>

      {pickerTarget && (
        <FsPickerModal
          mode={pickerTarget.mode}
          initialPath={
            pickerTarget.target === "cli_cur"
              ? currentPart.cli_file_path || csvPath
              : pickerTarget.target === "support_cur"
                ? currentPart.support_cli_file_path || currentPart.cli_file_path || csvPath
                : pickerTarget.target === "cli_add"
                  ? currentPart.cli_file_path || csvPath
                  : csvPath
          }
          onClose={() => setPickerTarget(null)}
          onSelect={(sel) => {
            const tgt = pickerTarget.target;
            setPickerTarget(null);
            if (tgt === "csv_load") {
              void loadFromPathOrDefault(sel);
            } else if (tgt === "csv_save") {
              setCsvPath(sel);
            } else if (tgt === "cli_add") {
              void handleAddCliPart(sel);
            } else if (tgt === "cli_cur") {
              updateCurrentPart({ cli_file_path: sel });
            } else if (tgt === "support_cur") {
              updateCurrentPart({ support_cli_file_path: sel });
            }
          }}
        />
      )}
    </aside>
  );
};
