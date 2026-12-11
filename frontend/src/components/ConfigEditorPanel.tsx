import React, { useEffect, useImperativeHandle, useMemo, useRef, useState } from "react";
import {
  applyPresetToPartConfig,
  fetchConfigSchema,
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
  ConfigFieldSchema,
  ConfigGroupSchema,
  ConfigValidationError,
  CsvSaveResponse,
  GlobalConfigForm,
  LayoutPreviewResponse,
  PartConfigForm,
  PresetOption,
} from "../types";
import { CsvMatrixModal } from "./CsvMatrixModal";
import { FsPickerModal, type FsPickerMode } from "./FsPickerModal";

export interface ConfigEditorHandle {
  selectPartById: (partId: number) => void;
  movePartById: (partId: number, cx: number, cy: number) => void;
}

interface ConfigEditorPanelProps {
  initialCsvPath: string;
  width?: number;
  onClose: () => void;
  onLayoutPreviewChange?: (preview: LayoutPreviewResponse, fitTop?: boolean) => void;
  onActivePartIdChange?: (partId: number) => void;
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

function isFieldVisible(
  f: ConfigFieldSchema,
  part: PartConfigForm,
  showHidden: boolean
): boolean {
  if (showHidden || !f.visible_when) return true;
  const rec = part as unknown as Record<string, unknown>;
  for (const [depKey, allowed] of Object.entries(f.visible_when)) {
    const val = rec[depKey];
    if (!allowed.includes(val as string | number)) return false;
  }
  return true;
}

interface DraftNumberInputProps {
  value: number;
  fallback: number;
  onCommit: (val: number) => void;
  min?: number;
  max?: number;
  integer?: boolean;
  disabled?: boolean;
  hasError?: boolean;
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
  hasError = false,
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
      className={hasError ? "input-error" : undefined}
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

export const ConfigEditorPanel = React.forwardRef<ConfigEditorHandle, ConfigEditorPanelProps>(
  (
    {
      initialCsvPath,
      width,
      onClose,
      onLayoutPreviewChange,
      onActivePartIdChange,
      onConfigSaved,
      onCompileSaved,
      onLog,
    },
    ref
  ) => {
    const [csvPath, setCsvPath] = useState(initialCsvPath);
    const [globalCfg, setGlobalCfg] = useState<GlobalConfigForm | null>(null);
    const [parts, setParts] = useState<PartConfigForm[]>([]);
    const [activeIdx, setActiveIdx] = useState(0);
    const [presets, setPresets] = useState<PresetOption[]>([]);
    const [selectedPreset, setSelectedPreset] = useState("scheme_b");
    const [cliInfo, setCliInfo] = useState<CliInspectResponse | null>(null);
    const [pickerTarget, setPickerTarget] = useState<
      | null
      | {
          mode: FsPickerMode;
          target: "csv_load" | "csv_save" | "cli_add" | "cli_cur" | "support_cur" | "rules_cur";
        }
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

    const [groups, setGroups] = useState<ConfigGroupSchema[]>([]);
    const [partFields, setPartFields] = useState<ConfigFieldSchema[]>([]);
    const [activeGroup, setActiveGroup] = useState("geometry");
    const [showHiddenFields, setShowHiddenFields] = useState(false);
    const [matrixOpen, setMatrixOpen] = useState(false);
    const [highlightedFieldKey, setHighlightedFieldKey] = useState<string | null>(null);
    const fieldWrapRefs = useRef<Record<string, HTMLDivElement | null>>({});

    const [doeRows, setDoeRows] = useState(2);
    const [doeCols, setDoeCols] = useState(2);
    const [doeGapX, setDoeGapX] = useState(5);
    const [doeGapY, setDoeGapY] = useState(5);
    const [doeDeltaPower, setDoeDeltaPower] = useState(15);
    const [doeDeltaSpeed, setDoeDeltaSpeed] = useState(100);
    const [doeDeltaDwell, setDoeDeltaDwell] = useState(0.0005);
    const [layerThicknessDraft, setLayerThicknessDraft] = useState("30");
    const [waitAfterDraft, setWaitAfterDraft] = useState("0");
    const [waitBeforeDraft, setWaitBeforeDraft] = useState("0");
    const [spotDwellDraft, setSpotDwellDraft] = useState("0.002");
    const [supportIdsDraft, setSupportIdsDraft] = useState("");

    const currentPart = parts[activeIdx] || null;

    useEffect(() => {
      if (currentPart && onActivePartIdChange) {
        onActivePartIdChange(currentPart.part_id);
      }
    }, [currentPart?.part_id]);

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

    const applyDiskBaseline = (
      nextPath: string,
      gcfg: GlobalConfigForm,
      partsList: PartConfigForm[]
    ) => {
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
      void fetchPresets()
        .then((r) => setPresets(r.presets))
        .catch(() => undefined);
      void fetchConfigSchema()
        .then((sch) => {
          setGroups(sch.groups);
          setPartFields(sch.part_fields);
        })
        .catch(() => undefined);
      void loadFromPathOrDefault(initialCsvPath);
    }, []);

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

    const flushDraftsToConfig = (): {
      nextGlobalCfg: GlobalConfigForm;
      nextParts: PartConfigForm[];
    } => {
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

    useImperativeHandle(ref, () => ({
      selectPartById: (partId: number) => {
        const idx = parts.findIndex((p) => p.part_id === partId);
        if (idx >= 0 && idx !== activeIdx) {
          flushDraftsToConfig();
          setActiveIdx(idx);
        }
      },
      movePartById: (partId: number, cx: number, cy: number) => {
        setParts((prev) =>
          prev.map((p) =>
            p.part_id === partId
              ? { ...p, cx_mm: Number(cx.toFixed(3)), cy_mm: Number(cy.toFixed(3)) }
              : p
          )
        );
      },
    }));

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

    const updateCurrentPart = (patch: Partial<PartConfigForm>) => {
      setParts((prev) => prev.map((p, idx) => (idx === activeIdx ? { ...p, ...patch } : p)));
    };

    const handleAddCliPart = async (cliPath: string) => {
      const { nextParts } = flushDraftsToConfig();
      setBusy(true);
      try {
        const info = await inspectCliFile(cliPath);
        const basePart = nextParts[activeIdx] || currentPart;
        const baseTemplate = basePart ? { ...basePart } : (await fetchDefaultConfig()).parts[0];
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
        updateCurrentPart({
          ...res.part,
          export_editable_vectors: targetPart.export_editable_vectors || "all",
        });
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
        const isLineStrategy = [1, 4, 5].includes(targetPart.melt_strategy);
        const startId = replaceAll ? 1 : nextParts.length + 1;
        const res = await generateDoeGrid({
          part: targetPart,
          rows: doeRows,
          cols: doeCols,
          gap_x_mm: doeGapX,
          gap_y_mm: doeGapY,
          delta_power_row_w: doeDeltaPower,
          delta_speed_col: isLineStrategy ? doeDeltaSpeed : doeDeltaDwell,
          start_part_id: startId,
          csv_path: csvPath,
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

    const fieldErrorMap = useMemo(() => {
      const m = new Map<string, string>();
      for (const err of validationErrors) {
        const key = `${err.scope}:${err.part_id || 0}:${err.field}`;
        m.set(key, err.message);
      }
      return m;
    }, [validationErrors]);

    const jumpToError = (err: ConfigValidationError) => {
      if (err.scope === "part" && err.part_id) {
        const targetIdx = parts.findIndex((p) => p.part_id === err.part_id);
        if (targetIdx >= 0 && targetIdx !== activeIdx) {
          flushDraftsToConfig();
          setActiveIdx(targetIdx);
        }
        const fMeta = partFields.find((f) => f.field === err.field);
        if (fMeta) {
          setActiveGroup(fMeta.group);
          const tp = parts[targetIdx >= 0 ? targetIdx : activeIdx];
          if (tp && !isFieldVisible(fMeta, tp, false)) {
            setShowHiddenFields(true);
          }
        }
      }
      const key = `${err.scope}:${err.part_id || 0}:${err.field}`;
      setHighlightedFieldKey(key);
      window.setTimeout(() => {
        const el = fieldWrapRefs.current[err.field];
        if (el) el.scrollIntoView({ behavior: "smooth", block: "center" });
      }, 60);
    };

    const visibleGroupFields = useMemo(() => {
      if (!currentPart) return [];
      return partFields.filter(
        (f) =>
          f.field !== "part_id" &&
          f.group === activeGroup &&
          isFieldVisible(f, currentPart, showHiddenFields)
      );
    }, [partFields, activeGroup, currentPart, showHiddenFields]);

    const hiddenCountInGroup = useMemo(() => {
      if (!currentPart) return 0;
      return partFields.filter(
        (f) =>
          f.field !== "part_id" &&
          f.group === activeGroup &&
          !isFieldVisible(f, currentPart, false)
      ).length;
    }, [partFields, activeGroup, currentPart]);

    if (!globalCfg || !currentPart) {
      return (
        <aside className="config-panel" style={width ? { width } : undefined}>
          <div className="config-scroll">
            <div style={{ color: "var(--text-muted)" }}>正在初始化配置工作台...</div>
          </div>
        </aside>
      );
    }

    const renderSchemaField = (f: ConfigFieldSchema) => {
      const rec = currentPart as unknown as Record<string, unknown>;
      const rawVal = rec[f.field];
      const errKey = `part:${currentPart.part_id}:${f.field}`;
      const errMsg = fieldErrorMap.get(errKey);
      const isFlash = highlightedFieldKey === errKey;

      const wrapClass = `field-row schema-field ${errMsg ? "has-err" : ""} ${isFlash ? "flash-field" : ""}`;

      if (f.field === "spot_offset_x_mm" || f.field === "spot_offset_y_mm") {
        const isX = f.field === "spot_offset_x_mm";
        return (
          <div
            key={f.field}
            className={wrapClass}
            ref={(el) => {
              fieldWrapRefs.current[f.field] = el;
            }}
            title={`${f.csv_key}：${f.description}`}
          >
            <label style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <span>
                {f.label} ({f.unit || "mm"})
              </span>
              {isX && (
                <label className="check-label" style={{ fontSize: 10 }}>
                  <input
                    type="checkbox"
                    checked={lockSpotXY}
                    onChange={(e) => setLockSpotXY(e.target.checked)}
                  />
                  锁定 X=Y
                </label>
              )}
            </label>
            <DraftNumberInput
              syncKey={activeIdx}
              value={Number(rawVal) || 0.05}
              fallback={0.05}
              min={f.min ?? undefined}
              hasError={Boolean(errMsg)}
              onCommit={(v) =>
                updateCurrentPart(
                  lockSpotXY
                    ? { spot_offset_x_mm: v, spot_offset_y_mm: v }
                    : isX
                      ? { spot_offset_x_mm: v }
                      : { spot_offset_y_mm: v }
                )
              }
            />
          </div>
        );
      }

      if (f.field === "spot_dwell_time_s") {
        return (
          <div
            key={f.field}
            className={wrapClass}
            ref={(el) => {
              fieldWrapRefs.current[f.field] = el;
            }}
            title={`${f.csv_key}：${f.description}`}
          >
            <label>
              {f.label} {f.unit ? `(${f.unit})` : ""}
            </label>
            <input
              type="text"
              className={errMsg ? "input-error" : undefined}
              value={spotDwellDraft}
              onChange={(e) => setSpotDwellDraft(e.target.value)}
              onBlur={() => {
                const fallback =
                  currentPart.spot_dwell_time_s.length > 0 ? currentPart.spot_dwell_time_s : [0.002];
                const parsed = parseFloatListInput(spotDwellDraft, fallback);
                setSpotDwellDraft(parsed.join(","));
                updateCurrentPart({ spot_dwell_time_s: parsed });
              }}
            />
          </div>
        );
      }

      if (f.field === "support_entity_ids") {
        return (
          <div
            key={f.field}
            className={wrapClass}
            style={{ gridColumn: "1 / -1" }}
            ref={(el) => {
              fieldWrapRefs.current[f.field] = el;
            }}
            title={`${f.csv_key}：${f.description}`}
          >
            <label>{f.label}</label>
            <input
              type="text"
              placeholder="如 2,3"
              className={errMsg ? "input-error" : undefined}
              value={supportIdsDraft}
              onChange={(e) => setSupportIdsDraft(e.target.value)}
              onBlur={() => {
                const parsed = parseIntListInput(supportIdsDraft);
                setSupportIdsDraft(parsed.join(","));
                updateCurrentPart({ support_entity_ids: parsed });
              }}
            />
            {cliInfo && cliInfo.closed_entity_ids.length > 1 && (
              <div style={{ display: "flex", gap: 4, flexWrap: "wrap", marginTop: 2 }}>
                {cliInfo.closed_entity_ids.map((eid) => {
                  const active = currentPart.support_entity_ids.includes(eid);
                  return (
                    <button
                      key={eid}
                      type="button"
                      className={`chip-btn ${active ? "active" : ""}`}
                      onClick={() => {
                        const next = active
                          ? currentPart.support_entity_ids.filter((x) => x !== eid)
                          : [...currentPart.support_entity_ids, eid].sort((a, b) => a - b);
                        setSupportIdsDraft(next.join(","));
                        updateCurrentPart({ support_entity_ids: next });
                      }}
                    >
                      ID {eid} {active ? "✓" : ""}
                    </button>
                  );
                })}
              </div>
            )}
          </div>
        );
      }

      if (f.type === "path") {
        const pickerMap: Record<string, "cli_cur" | "support_cur" | "rules_cur"> = {
          cli_file_path: "cli_cur",
          support_cli_file_path: "support_cur",
          override_rules_path: "rules_cur",
        };
        const pTgt = pickerMap[f.field];
        return (
          <div
            key={f.field}
            className={wrapClass}
            style={{ gridColumn: "1 / -1" }}
            ref={(el) => {
              fieldWrapRefs.current[f.field] = el;
            }}
            title={`${f.csv_key}：${f.description}`}
          >
            <label>{f.label}</label>
            <div className="input-group">
              <input
                type="text"
                className={errMsg ? "input-error" : undefined}
                value={String(rawVal ?? "")}
                onChange={(e) => updateCurrentPart({ [f.field]: e.target.value } as Partial<PartConfigForm>)}
              />
              {pTgt && (
                <button
                  className="btn"
                  type="button"
                  onClick={() =>
                    setPickerTarget({
                      mode: pTgt === "rules_cur" ? "json" : "cli",
                      target: pTgt,
                    })
                  }
                >
                  浏览
                </button>
              )}
            </div>
          </div>
        );
      }

      if (f.type === "switch") {
        return (
          <div
            key={f.field}
            className={wrapClass}
            ref={(el) => {
              fieldWrapRefs.current[f.field] = el;
            }}
            title={`${f.csv_key}：${f.description}`}
          >
            <label className="check-label" style={{ paddingTop: 14, color: "var(--text-main)" }}>
              <input
                type="checkbox"
                checked={Number(rawVal) === 1}
                onChange={(e) =>
                  updateCurrentPart({ [f.field]: e.target.checked ? 1 : 0 } as Partial<PartConfigForm>)
                }
              />
              {f.label}
            </label>
          </div>
        );
      }

      if (f.type === "enum" && f.options) {
        const isNum = typeof f.options[0]?.value === "number";
        return (
          <div
            key={f.field}
            className={wrapClass}
            ref={(el) => {
              fieldWrapRefs.current[f.field] = el;
            }}
            title={`${f.csv_key}：${f.description}`}
          >
            <label>{f.label}</label>
            <select
              className={errMsg ? "input-error" : undefined}
              value={String(rawVal ?? "")}
              onChange={(e) =>
                updateCurrentPart({
                  [f.field]: isNum ? Number(e.target.value) : e.target.value,
                } as Partial<PartConfigForm>)
              }
            >
              {f.options.map((op) => (
                <option key={String(op.value)} value={String(op.value)}>
                  {op.label}
                </option>
              ))}
            </select>
          </div>
        );
      }

      if (f.type === "float" || f.type === "int") {
        const numVal = Number(rawVal);
        const disabled =
          (f.field === "cx_mm" || f.field === "cy_mm") &&
          currentPart.geometry_source === "cli" &&
          currentPart.coordinate_mode === "keep_magics";
        return (
          <div
            key={f.field}
            className={wrapClass}
            ref={(el) => {
              fieldWrapRefs.current[f.field] = el;
            }}
            title={`${f.csv_key}：${f.description}`}
          >
            <label>
              {f.label}
              {f.unit ? ` (${f.unit})` : ""}
            </label>
            <DraftNumberInput
              syncKey={`${activeIdx}-${currentPart.cx_mm}-${currentPart.cy_mm}`}
              value={Number.isFinite(numVal) ? numVal : 0}
              fallback={f.min ?? 0}
              min={f.min ?? undefined}
              max={f.max ?? undefined}
              integer={f.type === "int"}
              disabled={disabled}
              hasError={Boolean(errMsg)}
              onCommit={(v) =>
                updateCurrentPart({ [f.field]: v } as Partial<PartConfigForm>)
              }
            />
          </div>
        );
      }

      return (
        <div
          key={f.field}
          className={wrapClass}
          ref={(el) => {
            fieldWrapRefs.current[f.field] = el;
          }}
          title={`${f.csv_key}：${f.description}`}
        >
          <label>
            {f.label}
            {f.unit ? ` (${f.unit})` : ""}
          </label>
          <input
            type="text"
            className={errMsg ? "input-error" : undefined}
            value={String(rawVal ?? "")}
            onChange={(e) =>
              updateCurrentPart({ [f.field]: e.target.value } as Partial<PartConfigForm>)
            }
          />
        </div>
      );
    };

    return (
      <aside className="config-panel" style={width ? { width } : undefined}>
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
              <div className="validation-bar">
                {validationErrors.map((err, i) => (
                  <button
                    key={`${err.scope}-${err.part_id}-${err.field}-${i}`}
                    type="button"
                    className="validation-item-btn"
                    onClick={() => jumpToError(err)}
                  >
                    • {err.scope === "global" ? "[全局]" : `[P${err.part_id}]`} {err.message} (点击定位)
                  </button>
                ))}
                {layoutError && <div style={{ fontSize: 11 }}>• [排布] {layoutError}</div>}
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
              <button
                className="btn"
                style={{ flex: 1 }}
                onClick={() => void loadFromPathOrDefault(csvPath)}
              >
                重新读取 CSV
              </button>
              <button
                className="btn"
                style={{ flex: 1 }}
                onClick={() => void loadFromPathOrDefault(undefined)}
              >
                重置空白模板
              </button>
              <button
                className="btn primary"
                style={{ flex: 1.2 }}
                onClick={() => {
                  flushDraftsToConfig();
                  setMatrixOpen(true);
                }}
              >
                展开全表矩阵视图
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
                  hasError={fieldErrorMap.has("global:0:base_plate_x_mm")}
                  onCommit={(v) =>
                    setGlobalCfg((prev) => (prev ? { ...prev, base_plate_x_mm: v } : prev))
                  }
                />
              </div>
              <div className="field-row">
                <label>基板 Y (mm)</label>
                <DraftNumberInput
                  value={globalCfg.base_plate_y_mm}
                  fallback={100}
                  min={1}
                  hasError={fieldErrorMap.has("global:0:base_plate_y_mm")}
                  onCommit={(v) =>
                    setGlobalCfg((prev) => (prev ? { ...prev, base_plate_y_mm: v } : prev))
                  }
                />
              </div>
              <div className="field-row">
                <label>名义层厚 (um)</label>
                <input
                  type="text"
                  value={layerThicknessDraft}
                  onChange={(e) => setLayerThicknessDraft(e.target.value)}
                  onBlur={() => {
                    const parsed = parseFloatListInput(
                      layerThicknessDraft,
                      globalCfg.layer_thickness_um
                    );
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
              <summary>全局高级选项（等待/时间小数位/空层/DPI）</summary>
              <div className="details-body grid-2">
                <div className="field-row">
                  <label>层前等待 (s)</label>
                  <input
                    type="text"
                    value={waitBeforeDraft}
                    onChange={(e) => setWaitBeforeDraft(e.target.value)}
                    onBlur={() => {
                      const parsed = parseFloatListInput(waitBeforeDraft, [0]);
                      setWaitBeforeDraft(parsed.join(","));
                      setGlobalCfg((prev) =>
                        prev ? { ...prev, wait_before_layer_s: parsed } : prev
                      );
                    }}
                  />
                </div>
                <div className="field-row">
                  <label>时间小数位 (3~6)</label>
                  <DraftNumberInput
                    value={globalCfg.time_decimal_places}
                    fallback={6}
                    min={3}
                    max={6}
                    integer
                    hasError={fieldErrorMap.has("global:0:time_decimal_places")}
                    onCommit={(v) =>
                      setGlobalCfg((prev) => (prev ? { ...prev, time_decimal_places: v } : prev))
                    }
                  />
                </div>
                <div className="field-row">
                  <label>空层策略</label>
                  <select
                    value={globalCfg.empty_layer_policy}
                    onChange={(e) =>
                      setGlobalCfg({
                        ...globalCfg,
                        empty_layer_policy: e.target.value as "placeholder" | "error",
                      })
                    }
                  >
                    <option value="placeholder">placeholder</option>
                    <option value="error">error</option>
                  </select>
                </div>
                <div className="field-row">
                  <label>离线出图 DPI</label>
                  <DraftNumberInput
                    value={globalCfg.visualize_max_dpi}
                    fallback={300}
                    min={72}
                    max={1200}
                    integer
                    onCommit={(v) =>
                      setGlobalCfg((prev) => (prev ? { ...prev, visualize_max_dpi: v } : prev))
                    }
                  />
                </div>
              </div>
            </details>
          </div>

          <div className="card">
            <div className="card-title">
              <span>零件列表 ({parts.length} 个)</span>
              <div style={{ display: "flex", gap: 4 }}>
                <button
                  className="btn"
                  style={{ padding: "2px 6px", fontSize: 11 }}
                  onClick={() => setPickerTarget({ mode: "cli", target: "cli_add" })}
                >
                  + .cli
                </button>
                <button
                  className="btn"
                  style={{ padding: "2px 6px", fontSize: 11 }}
                  onClick={handleAddRectPart}
                >
                  + 矩形
                </button>
                <button
                  className="btn"
                  style={{ padding: "2px 6px", fontSize: 11 }}
                  onClick={handleDuplicateCurrent}
                >
                  复制
                </button>
                <button
                  className="btn"
                  style={{ padding: "2px 6px", fontSize: 11 }}
                  onClick={handleDeleteCurrent}
                >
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
                  CLI: {cliInfo.layer_count}层 · {cliInfo.size_x_mm}×{cliInfo.size_y_mm}mm · Z=[
                  {cliInfo.z_min_mm}, {cliInfo.z_max_mm}] · dz≈{cliInfo.inferred_thickness_um}um
                </div>
                <div style={{ color: "var(--text-muted)" }}>
                  Entity IDs: [{cliInfo.closed_entity_ids.join(", ") || "none"}]
                  {cliInfo.is_floating_z && (
                    <span style={{ color: "var(--warn)", marginLeft: 6 }}>⚠ 悬空起始 Z</span>
                  )}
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
              <button
                className="btn"
                style={{ whiteSpace: "nowrap" }}
                onClick={() => void handleApplyPreset()}
              >
                套用预设
              </button>
            </div>

            {groups.length > 0 && (
              <>
                <div className="schema-tabs">
                  {groups.map((g) => {
                    const grpErr = validationErrors.some((err) => {
                      if (err.scope !== "part" || err.part_id !== currentPart.part_id) return false;
                      const fm = partFields.find((f) => f.field === err.field);
                      return fm?.group === g.key;
                    });
                    return (
                      <button
                        key={g.key}
                        className={`schema-tab ${activeGroup === g.key ? "active" : ""} ${grpErr ? "err-tab" : ""}`}
                        onClick={() => setActiveGroup(g.key)}
                        title={g.description}
                      >
                        {g.label}
                      </button>
                    );
                  })}
                </div>

                <div className="grid-2" style={{ gap: 7 }}>
                  {visibleGroupFields.map((f) => renderSchemaField(f))}
                </div>

                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", borderTop: "1px solid var(--border)", paddingTop: 6 }}>
                  <label className="check-label" style={{ fontSize: 11, color: "var(--text-muted)" }}>
                    <input
                      type="checkbox"
                      checked={showHiddenFields}
                      onChange={(e) => setShowHiddenFields(e.target.checked)}
                    />
                    显示当前模式隐藏字段 ({hiddenCountInGroup})
                  </label>
                  <span style={{ fontSize: 10, color: "var(--text-muted)" }}>
                    悬停标签可查看 CSV 键名与说明
                  </span>
                </div>
              </>
            )}

            <details className="details-group">
              <summary>DoE 正交实验矩阵一键扩展（基于当前零件）</summary>
              <div className="details-body">
                <div className="grid-3">
                  <div className="field-row">
                    <label>行数 (ΔP)</label>
                    <DraftNumberInput
                      value={doeRows}
                      fallback={1}
                      min={1}
                      max={8}
                      integer
                      onCommit={setDoeRows}
                    />
                  </div>
                  <div className="field-row">
                    <label>列数 (Δv/τ)</label>
                    <DraftNumberInput
                      value={doeCols}
                      fallback={1}
                      min={1}
                      max={8}
                      integer
                      onCommit={setDoeCols}
                    />
                  </div>
                  <div className="field-row">
                    <label>间距 X/Y (mm)</label>
                    <DraftNumberInput
                      value={doeGapX}
                      fallback={2}
                      min={0}
                      onCommit={(v) => {
                        setDoeGapX(v);
                        setDoeGapY(v);
                      }}
                    />
                  </div>
                  <div className="field-row">
                    <label>ΔPower/行 (W)</label>
                    <DraftNumberInput value={doeDeltaPower} fallback={0} onCommit={setDoeDeltaPower} />
                  </div>
                  <div className="field-row">
                    <label>{[1, 4, 5].includes(currentPart.melt_strategy) ? "ΔSpeed (mm/s)" : "ΔDwell (s)"}</label>
                    {[1, 4, 5].includes(currentPart.melt_strategy) ? (
                      <DraftNumberInput value={doeDeltaSpeed} fallback={100} onCommit={setDoeDeltaSpeed} />
                    ) : (
                      <DraftNumberInput value={doeDeltaDwell} fallback={0.0005} onCommit={setDoeDeltaDwell} />
                    )}
                  </div>
                </div>
                <div className="grid-2">
                  <button className="btn" onClick={() => void handleGenerateDoe(true)}>
                    生成并替换列表
                  </button>
                  <button className="btn" onClick={() => void handleGenerateDoe(false)}>
                    生成并追加零件
                  </button>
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

        {matrixOpen && (
          <CsvMatrixModal
            groups={groups}
            partFields={partFields}
            parts={parts}
            validationErrors={validationErrors}
            onChangeParts={(nextParts) => setParts(nextParts)}
            onSelectPart={(idx) => setActiveIdx(idx)}
            onClose={() => setMatrixOpen(false)}
          />
        )}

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
                    : pickerTarget.target === "rules_cur"
                      ? currentPart.override_rules_path || csvPath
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
              } else if (tgt === "rules_cur") {
                updateCurrentPart({ override_rules_path: sel });
              }
            }}
          />
        )}
      </aside>
    );
  }
);
