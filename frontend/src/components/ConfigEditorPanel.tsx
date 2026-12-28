/**
 * CSV 多零件工艺配置编辑器面板。
 *
 * 功能：按后端 `/api/config/schema` 动态渲染参数表单，维护文本草稿列表（`flushDraftsToConfig`），
 * 基于磁盘快照计算未保存脏状态，并支持防抖排布预览；预设 CRUD 与 DoE 生成委托至 `useConfigPresetsAndDoe`，
 * 顶部工具卡与零件卡片分别拆分至 `ConfigHeaderCard` 与 `ConfigPartsCard`。
 */
import React, { useEffect, useImperativeHandle, useMemo, useRef, useState } from "react";
import {
  applyPresetToPartConfig,
  fetchConfigSchema,
  fetchDefaultConfig,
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
} from "../types";
import { ConfirmModal } from "./ConfirmModal";
import { FsPickerModal, type FsPickerMode } from "./FsPickerModal";
import { ConfigHeaderCard } from "./config/ConfigHeaderCard";
import { ConfigPartsCard } from "./config/ConfigPartsCard";
import { GLOBAL_ADVANCED_FIELDS, GlobalConfigCard } from "./config/GlobalConfigCard";
import {
  buildLayoutGeomKey,
  isFieldVisible,
  parseFloatListInput,
  parseIntListInput,
} from "./config/configHelpers";
import { useConfigPresetsAndDoe, type ConfirmRequest } from "./config/useConfigPresetsAndDoe";

const LazyCsvMatrixModal = React.lazy(() =>
  import("./CsvMatrixModal").then((m) => ({ default: m.CsvMatrixModal }))
);

export interface ConfigEditorHandle {
  selectPartById: (partId: number) => void;
  movePartById: (partId: number, cx: number, cy: number) => void;
  hasUnsavedChanges: () => boolean;
}

interface ConfigEditorPanelProps {
  initialCsvPath: string; width?: number; hidden?: boolean;
  defaultPathMode?: "relative" | "absolute"; lastBrowseDir?: string;
  generateVisuals?: boolean;
  onGenerateVisualsChange?: (v: boolean) => void;
  onDefaultPathModeChange?: (mode: "relative" | "absolute") => void;
  onBrowseDirUsed?: (dir: string) => void; onClose: () => void;
  onLayoutPreviewChange?: (preview: LayoutPreviewResponse, fitTop?: boolean) => void;
  onActivePartIdChange?: (partId: number) => void;
  onConfigSaved: (res: CsvSaveResponse) => void; onCompileSaved: (csvPath: string) => void;
  onLog: (level: "INFO" | "WARN" | "ERROR", msg: string) => void;
}

export const ConfigEditorPanel = React.forwardRef<ConfigEditorHandle, ConfigEditorPanelProps>(
  (
    {
      initialCsvPath, width, hidden = false, defaultPathMode = "relative", lastBrowseDir,
      generateVisuals = false, onGenerateVisualsChange,
      onDefaultPathModeChange, onBrowseDirUsed, onClose, onLayoutPreviewChange,
      onActivePartIdChange, onConfigSaved, onCompileSaved, onLog,
    },
    ref
  ) => {
    const [csvPath, setCsvPath] = useState(initialCsvPath);
    const [globalCfg, setGlobalCfg] = useState<GlobalConfigForm | null>(null);
    const [parts, setParts] = useState<PartConfigForm[]>([]);
    const [activeIdx, setActiveIdx] = useState(0);
    const [pathMode, setPathMode] = useState<"relative" | "absolute">(defaultPathMode);
    const [cliInfo, setCliInfo] = useState<CliInspectResponse | null>(null);
    const [pickerTarget, setPickerTarget] = useState<{
      mode: FsPickerMode;
      target: "csv_load" | "csv_save" | "cli_add" | "cli_cur" | "support_cur" | "rules_cur";
    } | null>(null);
    const [busy, setBusy] = useState(false);
    const [lockSpotXY, setLockSpotXY] = useState(false);
    const [validationErrors, setValidationErrors] = useState<ConfigValidationError[]>([]);
    const [layoutError, setLayoutError] = useState("");
    const [diskSnapshot, setDiskSnapshot] = useState<{
      csvPath: string;
      globalCfg: GlobalConfigForm;
      parts: PartConfigForm[];
    } | null>(null);
    const [pendingConfirm, setPendingConfirm] = useState<ConfirmRequest | null>(null);

    const previewSeqRef = useRef(0);
    const loadSeqRef = useRef(0);
    const skipNextDebounceRef = useRef(false);
    const lastLayoutGeomKeyRef = useRef("");
    const lastOwnCsvPathRef = useRef(initialCsvPath);
    const partsLengthRef = useRef(parts.length);
    partsLengthRef.current = parts.length;
    const [initError, setInitError] = useState("");
    const advDetailsRef = useRef<HTMLDetailsElement>(null);
    const fieldWrapRefs = useRef<Record<string, HTMLDivElement | null>>({});

    const [groups, setGroups] = useState<ConfigGroupSchema[]>([]);
    const [partFields, setPartFields] = useState<ConfigFieldSchema[]>([]);
    const [activeGroup, setActiveGroup] = useState("geometry");
    const [showHiddenFields, setShowHiddenFields] = useState(false);
    const [matrixOpen, setMatrixOpen] = useState(false);
    const [highlightedFieldKey, setHighlightedFieldKey] = useState<string | null>(null);

    const [layerThicknessDraft, setLayerThicknessDraft] = useState("30");
    const [waitAfterDraft, setWaitAfterDraft] = useState("0");
    const [waitBeforeDraft, setWaitBeforeDraft] = useState("0");
    const [spotDwellDraft, setSpotDwellDraft] = useState("0.002");
    const [supportIdsDraft, setSupportIdsDraft] = useState("");

    const currentPart = parts[activeIdx] || null;

    /** 将逗号分隔的文本草稿（层厚、等待时间、驻留时间、支撑 ID）统一回刷进结构化配置对象。 */
    const flushDraftsToConfig = () => {
      if (!globalCfg) return { nextGlobalCfg: globalCfg as unknown as GlobalConfigForm, nextParts: parts };
      const nextThickness = parseFloatListInput(layerThicknessDraft, globalCfg.layer_thickness_um);
      const nextWaitAfter = parseFloatListInput(waitAfterDraft, globalCfg.wait_after_layer_s);
      const nextWaitBefore = parseFloatListInput(waitBeforeDraft, globalCfg.wait_before_layer_s);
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
        const nextDwell = parseFloatListInput(
          spotDwellDraft,
          p.spot_dwell_time_s.length > 0 ? p.spot_dwell_time_s : [0.002]
        );
        const nextSupportIds = parseIntListInput(supportIdsDraft);
        setSpotDwellDraft(nextDwell.join(","));
        setSupportIdsDraft(nextSupportIds.join(","));
        return { ...p, spot_dwell_time_s: nextDwell, support_entity_ids: nextSupportIds };
      });
      setParts(nextParts);
      return { nextGlobalCfg, nextParts };
    };

    const presetsDoe = useConfigPresetsAndDoe({
      csvPath, globalCfg, currentPart, activeIdx, busy, setBusy, setParts,
      setActiveIdx, flushDraftsToConfig, onRequestConfirm: setPendingConfirm, onLog,
    });

    useEffect(() => {
      if (currentPart && onActivePartIdChange) onActivePartIdChange(currentPart.part_id);
    }, [currentPart?.part_id]);

    const runInMemoryPreview = async (
      gcfg: GlobalConfigForm,
      partsList: PartConfigForm[],
      targetCsvPath: string,
      fitTop = false,
      skipLayout = false
    ) => {
      const seq = ++previewSeqRef.current;
      const geomKey = buildLayoutGeomKey(targetCsvPath, gcfg, partsList);
      try {
        const res = await previewConfigLayout({ csvPath: targetCsvPath, globalConfig: gcfg, parts: partsList, skipLayout });
        if (seq !== previewSeqRef.current) return;
        setValidationErrors(res.errors || []);
        setLayoutError(res.layout_error || "");
        if (!skipLayout) {
          lastLayoutGeomKeyRef.current = geomKey;
          if (res.layout_preview && onLayoutPreviewChange) onLayoutPreviewChange(res.layout_preview, fitTop);
        }
      } catch (e) {
        if (seq !== previewSeqRef.current) return;
        setLayoutError(e instanceof Error ? e.message : String(e));
      }
    };

    // 记录最近一次与磁盘一致的配置快照，用于判断是否有未保存草稿（isDirty）
    const applyDiskBaseline = (nextPath: string, gcfg: GlobalConfigForm, partsList: PartConfigForm[]) => {
      setDiskSnapshot({
        csvPath: nextPath,
        globalCfg: structuredClone(gcfg),
        parts: structuredClone(partsList),
      });
    };

    const loadFromPathOrDefault = async (targetPath?: string) => {
      const seq = ++loadSeqRef.current;
      setBusy(true);
      setInitError("");
      try {
        const cfg = targetPath ? await loadCsvConfig(targetPath) : await fetchDefaultConfig();
        if (seq !== loadSeqRef.current) return;
        skipNextDebounceRef.current = true;
        lastOwnCsvPathRef.current = cfg.csv_path;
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
        await runInMemoryPreview(cfg.global_config, cfg.parts, cfg.csv_path, true, false);
      } catch (e) {
        if (seq !== loadSeqRef.current) return;
        onLog("WARN", `无法读取 '${targetPath || ""}' (${e instanceof Error ? e.message : String(e)})，尝试初始化默认配置模板`);
        try {
          const def = await fetchDefaultConfig();
          if (seq !== loadSeqRef.current) return;
          skipNextDebounceRef.current = true;
          lastOwnCsvPathRef.current = def.csv_path;
          setCsvPath(def.csv_path);
          setGlobalCfg(def.global_config);
          setParts(def.parts);
          setActiveIdx(0);
          setDiskSnapshot(null);
          await runInMemoryPreview(def.global_config, def.parts, def.csv_path, true, false);
        } catch (fallbackErr) {
          if (seq !== loadSeqRef.current) return;
          const fallbackMsg = fallbackErr instanceof Error ? fallbackErr.message : String(fallbackErr);
          setInitError(fallbackMsg);
          setLayoutError(`初始化默认配置模板失败: ${fallbackMsg}`);
          onLog("ERROR", `初始化默认配置模板失败: ${fallbackMsg}`);
        }
      } finally {
        if (seq === loadSeqRef.current) setBusy(false);
      }
    };

    useEffect(() => {
      void fetchConfigSchema()
        .then((sch) => { setGroups(sch.groups); setPartFields(sch.part_fields); })
        .catch((e) => onLog("ERROR", `加载配置参数 Schema 失败: ${e instanceof Error ? e.message : String(e)}`));
      lastOwnCsvPathRef.current = initialCsvPath;
      void loadFromPathOrDefault(initialCsvPath);
    }, []);

    useEffect(() => {
      if (!initialCsvPath || initialCsvPath === lastOwnCsvPathRef.current) return;
      lastOwnCsvPathRef.current = initialCsvPath;
      void loadFromPathOrDefault(initialCsvPath);
    }, [initialCsvPath]);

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

    useEffect(() => { setPathMode(defaultPathMode); }, [defaultPathMode]);

    const diskBaselineJson = useMemo(() => (diskSnapshot ? JSON.stringify(diskSnapshot) : ""), [diskSnapshot]);
    const currentDraftJson = useMemo(() => (globalCfg ? JSON.stringify({ csvPath, globalCfg, parts }) : ""), [csvPath, globalCfg, parts]);
    const isDirty = Boolean(globalCfg && (!diskBaselineJson || diskBaselineJson !== currentDraftJson));
    const layoutGeomKey = useMemo(() => buildLayoutGeomKey(csvPath, globalCfg, parts), [csvPath, globalCfg, parts]);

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
          prev.map((p) => (p.part_id === partId ? { ...p, cx_mm: Number(cx.toFixed(3)), cy_mm: Number(cy.toFixed(3)) } : p))
        );
      },
      hasUnsavedChanges: () => isDirty,
    }));

    useEffect(() => {
      if (!currentPart || currentPart.geometry_source !== "cli" || !currentPart.cli_file_path) {
        setCliInfo(null);
        return;
      }
      let cancelled = false;
      void inspectCliFile(currentPart.cli_file_path, csvPath)
        .then((info) => { if (!cancelled) setCliInfo(info); })
        .catch(() => { if (!cancelled) setCliInfo(null); });
      return () => { cancelled = true; };
    }, [activeIdx, currentPart?.geometry_source, currentPart?.cli_file_path, csvPath]);

    // 仅在几何/坐标/策略等影响排布的字段变更时触发防抖内存排布预览，避免改功率时重复算包围盒
    useEffect(() => {
      if (!globalCfg || parts.length === 0) return;
      if (skipNextDebounceRef.current) { skipNextDebounceRef.current = false; return; }
      const skipLayout = layoutGeomKey !== "" && layoutGeomKey === lastLayoutGeomKeyRef.current;
      const timer = window.setTimeout(() => { void runInMemoryPreview(globalCfg, parts, csvPath, false, skipLayout); }, 250);
      return () => window.clearTimeout(timer);
    }, [globalCfg, parts, csvPath, layoutGeomKey]);

    const guardDirtyAction = (confirm: ConfirmRequest) => {
      if (!isDirty) confirm.action();
      else setPendingConfirm(confirm);
    };

    const handleRevertToDisk = () => {
      if (!diskSnapshot) return;
      const restoredGlobal = structuredClone(diskSnapshot.globalCfg);
      const restoredParts = structuredClone(diskSnapshot.parts);
      skipNextDebounceRef.current = true;
      setCsvPath(diskSnapshot.csvPath);
      setGlobalCfg(restoredGlobal);
      setParts(restoredParts);
      setActiveIdx(0);
      void runInMemoryPreview(restoredGlobal, restoredParts, diskSnapshot.csvPath, true, false);
      onLog("INFO", `已还原到磁盘版本: ${diskSnapshot.csvPath}`);
    };

    const updateCurrentPart = (patch: Partial<PartConfigForm>) => {
      setParts((prev) => prev.map((p, idx) => (idx === activeIdx ? { ...p, ...patch } : p)));
    };

    const handleAddCliPart = async (cliPath: string) => {
      if (busy) return;
      const { nextParts } = flushDraftsToConfig();
      setBusy(true);
      try {
        const info = await inspectCliFile(cliPath, csvPath);
        const baseTemplate = nextParts[activeIdx] || currentPart || (await fetchDefaultConfig()).parts[0];
        const presetRes = await applyPresetToPartConfig(
          { ...baseTemplate }, presetsDoe.selectedPreset || "adaptive_line", globalCfg?.time_decimal_places
        );
        const insertedIdx = partsLengthRef.current;
        setParts((prev) => [
          ...prev,
          {
            ...presetRes.part, part_id: prev.length + 1, geometry_source: "cli",
            cli_file_path: info.file_path, support_cli_file_path: info.suggested_support_cli || "",
            coordinate_mode: prev.length === 0 ? "keep_magics" : "override", export_editable_vectors: "all",
          },
        ]);
        setActiveIdx(insertedIdx);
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
      if (!currentPart || busy) return;
      const { nextParts } = flushDraftsToConfig();
      const basePart = nextParts[activeIdx] || currentPart;
      setParts([
        ...nextParts,
        {
          ...basePart, part_id: nextParts.length + 1, geometry_source: "rect",
          cli_file_path: "", support_cli_file_path: "", coordinate_mode: "override",
          cx_mm: Number((basePart.cx_mm + 12).toFixed(2)), sample_size_x_mm: 5, sample_size_y_mm: 5,
          layer_start: 1, layer_end: 5, export_editable_vectors: "all",
        },
      ]);
      setActiveIdx(nextParts.length);
    };

    const handleDuplicateCurrent = () => {
      if (!currentPart || busy) return;
      const { nextParts } = flushDraftsToConfig();
      const basePart = nextParts[activeIdx] || currentPart;
      setParts([
        ...nextParts,
        { ...basePart, part_id: nextParts.length + 1, coordinate_mode: "override", cx_mm: Number((basePart.cx_mm + 12).toFixed(2)) },
      ]);
      setActiveIdx(nextParts.length);
    };

    const handleDeleteCurrent = () => {
      if (busy) return;
      const { nextParts } = flushDraftsToConfig();
      if (nextParts.length <= 1) { onLog("WARN", "至少保留 1 个零件"); return; }
      setParts(nextParts.filter((_, idx) => idx !== activeIdx).map((p, idx) => ({ ...p, part_id: idx + 1 })));
      setActiveIdx(Math.max(0, activeIdx - 1));
    };

    const saveAndPreview = async (compileAfter: boolean) => {
      if (!globalCfg || parts.length === 0) return;
      const { nextGlobalCfg, nextParts } = flushDraftsToConfig();
      setBusy(true);
      try {
        const res = await saveCsvConfig(csvPath, nextGlobalCfg, nextParts, pathMode);
        skipNextDebounceRef.current = true;
        lastOwnCsvPathRef.current = res.csv_path;
        setCsvPath(res.csv_path);
        setGlobalCfg(res.global_config);
        setParts(res.parts);
        applyDiskBaseline(res.csv_path, res.global_config, res.parts);
        lastLayoutGeomKeyRef.current = buildLayoutGeomKey(res.csv_path, res.global_config, res.parts);
        setValidationErrors([]);
        setLayoutError(res.layout_error || "");
        onConfigSaved(res);
        if (res.layout_error) onLog("WARN", `CSV 已保存，但排布预览未完成: ${res.layout_error}`);
        else if (res.layout_preview) {
          onLog(
            res.layout_preview.has_severe_collision ? "WARN" : "INFO",
            `CSV 已保存并刷新排布 (${res.csv_path})：${res.layout_preview.summary}`
          );
        }
        if (compileAfter) onCompileSaved(res.csv_path);
      } catch (e) {
        const msg = e instanceof Error ? e.message : String(e);
        setLayoutError(`保存配置失败: ${msg}`);
        onLog("ERROR", `保存配置失败: ${msg}`);
      } finally {
        setBusy(false);
      }
    };

    const fieldErrorMap = useMemo(() => {
      const m = new Map<string, string>();
      for (const err of validationErrors) m.set(`${err.scope}:${err.part_id || 0}:${err.field}`, err.message);
      return m;
    }, [validationErrors]);

    const jumpToError = (err: ConfigValidationError) => {
      if (err.scope === "part" && err.part_id) {
        const targetIdx = parts.findIndex((p) => p.part_id === err.part_id);
        if (targetIdx >= 0 && targetIdx !== activeIdx) { flushDraftsToConfig(); setActiveIdx(targetIdx); }
        const fMeta = partFields.find((f) => f.field === err.field);
        if (fMeta) {
          setActiveGroup(fMeta.group);
          const tp = parts[targetIdx >= 0 ? targetIdx : activeIdx];
          if (tp && !isFieldVisible(fMeta, tp, false)) setShowHiddenFields(true);
        }
      } else if (err.scope === "global" && GLOBAL_ADVANCED_FIELDS.has(err.field) && advDetailsRef.current) {
        advDetailsRef.current.open = true;
      }
      setHighlightedFieldKey(`${err.scope}:${err.part_id || 0}:${err.field}`);
      window.setTimeout(() => {
        const el = fieldWrapRefs.current[err.scope === "global" ? `global:${err.field}` : err.field];
        if (el) el.scrollIntoView({ behavior: "smooth", block: "center" });
      }, 60);
    };

    if (!globalCfg || !currentPart) {
      return (
        <aside className="config-panel" style={hidden ? { display: "none" } : width ? { width } : undefined}>
          <div className="config-scroll">
            {initError ? (
              <div className="validation-bar" style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                <div>配置工作台初始化失败：{initError}</div>
                <button className="btn" type="button" disabled={busy} onClick={() => void loadFromPathOrDefault(initialCsvPath)}>重新加载</button>
              </div>
            ) : (
              <div style={{ color: "var(--text-muted)" }}>正在初始化配置工作台...</div>
            )}
          </div>
        </aside>
      );
    }

    return (
      <aside className="config-panel" style={hidden ? { display: "none" } : width ? { width } : undefined}>
        <div className="config-scroll">
          <ConfigHeaderCard
            csvPath={csvPath} isDirty={isDirty} hasDiskSnapshot={Boolean(diskSnapshot)}
            validationErrors={validationErrors} layoutError={layoutError}
            onCsvPathChange={setCsvPath} onGuardDirtyAction={guardDirtyAction}
            onRevertToDisk={handleRevertToDisk} onClose={onClose} onJumpToError={jumpToError}
            onOpenCsvPicker={() => setPickerTarget({ mode: "csv", target: "csv_load" })}
            onSaveAsCsvPicker={() => setPickerTarget({ mode: "csv_save", target: "csv_save" })}
            onReloadCsv={() => void loadFromPathOrDefault(csvPath)}
            onRestoreDefaultTemplate={() => void loadFromPathOrDefault(undefined)}
            onOpenMatrixView={() => { flushDraftsToConfig(); setMatrixOpen(true); }}
          />

          <GlobalConfigCard
            globalCfg={globalCfg} layerThicknessDraft={layerThicknessDraft}
            waitAfterDraft={waitAfterDraft} waitBeforeDraft={waitBeforeDraft}
            fieldErrorMap={fieldErrorMap} highlightedFieldKey={highlightedFieldKey}
            fieldWrapRefs={fieldWrapRefs} advDetailsRef={advDetailsRef}
            onLayerThicknessDraftChange={setLayerThicknessDraft} onWaitAfterDraftChange={setWaitAfterDraft}
            onWaitBeforeDraftChange={setWaitBeforeDraft}
            onUpdateGlobalCfg={(patch) => setGlobalCfg((prev) => (prev ? { ...prev, ...patch } : prev))}
          />

          <ConfigPartsCard
            parts={parts} currentPart={currentPart} activeIdx={activeIdx} busy={busy} cliInfo={cliInfo}
            presets={presetsDoe.presets} selectedPreset={presetsDoe.selectedPreset}
            groups={groups} partFields={partFields} activeGroup={activeGroup}
            showHiddenFields={showHiddenFields} validationErrors={validationErrors}
            fieldErrorMap={fieldErrorMap} highlightedFieldKey={highlightedFieldKey}
            lockSpotXY={lockSpotXY} spotDwellDraft={spotDwellDraft} supportIdsDraft={supportIdsDraft}
            fieldWrapRefs={fieldWrapRefs} doeRows={presetsDoe.doeRows} doeCols={presetsDoe.doeCols}
            doeGapX={presetsDoe.doeGapX} doeDeltaPower={presetsDoe.doeDeltaPower}
            doeDeltaSpeed={presetsDoe.doeDeltaSpeed} doeDeltaDwell={presetsDoe.doeDeltaDwell}
            onAddCliPart={() => setPickerTarget({ mode: "cli", target: "cli_add" })}
            onAddRectPart={handleAddRectPart} onDuplicatePart={handleDuplicateCurrent} onDeletePart={handleDeleteCurrent}
            onSelectPartIndex={(idx) => { if (idx !== activeIdx) { flushDraftsToConfig(); setActiveIdx(idx); } }}
            onSelectPreset={presetsDoe.setSelectedPreset} onApplyPreset={() => void presetsDoe.handleApplyPreset()}
            onSavePreset={presetsDoe.handleSaveUserPreset} onDeletePreset={presetsDoe.handleDeleteUserPreset}
            onExportPreset={(k) => void presetsDoe.handleExportPreset(k)} onImportPresetFile={presetsDoe.handleImportPresetFile}
            onActiveGroupChange={setActiveGroup} onShowHiddenFieldsChange={setShowHiddenFields}
            onLockSpotXYChange={setLockSpotXY} onSpotDwellDraftChange={setSpotDwellDraft}
            onSupportIdsDraftChange={setSupportIdsDraft} onUpdatePart={updateCurrentPart}
            onOpenPicker={(mode, target) => setPickerTarget({ mode, target })}
            onDoeRowsChange={presetsDoe.setDoeRows} onDoeColsChange={presetsDoe.setDoeCols}
            onDoeGapChange={(v) => { presetsDoe.setDoeGapX(v); presetsDoe.setDoeGapY(v); }}
            onDoeDeltaPowerChange={presetsDoe.setDoeDeltaPower}
            onDoeDeltaSpeedChange={presetsDoe.setDoeDeltaSpeed}
            onDoeDeltaDwellChange={presetsDoe.setDoeDeltaDwell}
            onGenerateDoe={(replaceAll) => void presetsDoe.handleGenerateDoe(replaceAll)}
          />
        </div>

        <div className="config-footer" style={{ display: "flex", flexDirection: "column", gap: 6, alignItems: "stretch" }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", fontSize: 11 }}>
            <span style={{ color: "var(--text-muted)" }}>路径保存格式</span>
            <select
              style={{ width: 150, padding: "2px 6px", fontSize: 11 }} value={pathMode}
              onChange={(e) => {
                const nextMode = e.target.value as "relative" | "absolute";
                setPathMode(nextMode); onDefaultPathModeChange?.(nextMode);
              }}
            >
              <option value="relative">相对路径（推荐）</option>
              <option value="absolute">绝对路径</option>
            </select>
          </div>
          {onGenerateVisualsChange && (
            <label
              className="check-label"
              style={{ fontSize: 11, color: "var(--text-muted)" }}
              title="勾选后点击「保存并编译」将按「导出与视图」中的离线开关在 VisualOutput/ 下输出检查图与 HTML"
            >
              <input
                type="checkbox"
                checked={Boolean(generateVisuals)}
                onChange={(e) => onGenerateVisualsChange(e.target.checked)}
              />
              编译时同时导出离线检查图 (VisualOutput)
            </label>
          )}
          <div style={{ display: "flex", gap: 6 }}>
            <button className="btn" style={{ flex: 1 }} disabled={busy} onClick={() => void saveAndPreview(false)}>保存配置</button>
            <button className="btn primary" style={{ flex: 1 }} disabled={busy} onClick={() => void saveAndPreview(true)}>保存并编译</button>
          </div>
        </div>

        <ConfirmModal
          open={Boolean(pendingConfirm)} title={pendingConfirm?.title || ""} message={pendingConfirm?.message || ""}
          confirmLabel={pendingConfirm?.confirmLabel || "确认"} danger={pendingConfirm?.danger}
          onCancel={() => setPendingConfirm(null)}
          onConfirm={() => { const act = pendingConfirm?.action; setPendingConfirm(null); if (act) act(); }}
        />

        {matrixOpen && (
          <React.Suspense fallback={null}>
            <LazyCsvMatrixModal
              groups={groups} partFields={partFields} parts={parts} validationErrors={validationErrors}
              onChangeParts={setParts} onSelectPart={setActiveIdx} onClose={() => setMatrixOpen(false)}
            />
          </React.Suspense>
        )}

        {pickerTarget && (
          <FsPickerModal
            mode={pickerTarget.mode}
            initialPath={
              pickerTarget.target === "cli_cur" ? currentPart.cli_file_path || lastBrowseDir || csvPath
                : pickerTarget.target === "support_cur" ? currentPart.support_cli_file_path || currentPart.cli_file_path || lastBrowseDir || csvPath
                  : pickerTarget.target === "cli_add" ? currentPart.cli_file_path || lastBrowseDir || csvPath
                    : pickerTarget.target === "rules_cur" ? currentPart.override_rules_path || lastBrowseDir || csvPath
                      : lastBrowseDir || csvPath
            }
            onClose={() => setPickerTarget(null)}
            onSelect={(sel) => {
              const tgt = pickerTarget.target; setPickerTarget(null);
              const parentDir = sel.replace(/[\\/][^\\/]+$/, "");
              if (parentDir && parentDir !== sel) onBrowseDirUsed?.(parentDir);
              if (tgt === "csv_load") void loadFromPathOrDefault(sel);
              else if (tgt === "csv_save") setCsvPath(sel);
              else if (tgt === "cli_add") void handleAddCliPart(sel);
              else if (tgt === "cli_cur") updateCurrentPart({ cli_file_path: sel });
              else if (tgt === "support_cur") updateCurrentPart({ support_cli_file_path: sel });
              else if (tgt === "rules_cur") updateCurrentPart({ override_rules_path: sel });
            }}
          />
        )}
      </aside>
    );
  }
);
