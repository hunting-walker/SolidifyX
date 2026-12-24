/**
 * CSV 多零件工艺配置编辑器面板。
 *
 * 功能：按后端 `/api/config/schema` 动态渲染参数表单，维护文本草稿列表（`flushDraftsToConfig`），
 * 基于磁盘快照计算未保存脏状态，并支持防抖排布预览、DoE 阵列生成及自定义预设 CRUD/409 覆盖导入。
 */
import React, { useEffect, useImperativeHandle, useMemo, useRef, useState } from "react";
import {
  ApiError,
  applyPresetToPartConfig,
  deleteUserPreset,
  exportUserPreset,
  fetchConfigSchema,
  fetchDefaultConfig,
  fetchPresets,
  generateDoeGrid,
  importUserPreset,
  inspectCliFile,
  loadCsvConfig,
  previewConfigLayout,
  saveCsvConfig,
  saveUserPreset,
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
import { ConfirmModal } from "./ConfirmModal";
import { CsvMatrixModal } from "./CsvMatrixModal";
import { FsPickerModal, type FsPickerMode } from "./FsPickerModal";
import { IconAlert, IconChevronLeft } from "./Icons";
import { DoeGeneratorSection } from "./config/DoeGeneratorSection";
import { GLOBAL_ADVANCED_FIELDS, GlobalConfigCard } from "./config/GlobalConfigCard";
import { SchemaFieldControl } from "./config/SchemaFieldControl";
import { UserPresetBar } from "./config/UserPresetBar";
import {
  buildLayoutGeomKey,
  isFieldVisible,
  parseFloatListInput,
  parseIntListInput,
} from "./config/configHelpers";

export interface ConfigEditorHandle {
  selectPartById: (partId: number) => void;
  movePartById: (partId: number, cx: number, cy: number) => void;
  hasUnsavedChanges: () => boolean;
}

interface ConfigEditorPanelProps {
  initialCsvPath: string;
  width?: number;
  hidden?: boolean;
  defaultPathMode?: "relative" | "absolute";
  lastBrowseDir?: string;
  onDefaultPathModeChange?: (mode: "relative" | "absolute") => void;
  onBrowseDirUsed?: (dir: string) => void;
  onClose: () => void;
  onLayoutPreviewChange?: (preview: LayoutPreviewResponse, fitTop?: boolean) => void;
  onActivePartIdChange?: (partId: number) => void;
  onConfigSaved: (res: CsvSaveResponse) => void;
  onCompileSaved: (csvPath: string) => void;
  onLog: (level: "INFO" | "WARN" | "ERROR", msg: string) => void;
}

interface PendingConfirm {
  title: string;
  message: string;
  confirmLabel: string;
  danger?: boolean;
  action: () => void;
}

export const ConfigEditorPanel = React.forwardRef<ConfigEditorHandle, ConfigEditorPanelProps>(
  (
    {
      initialCsvPath,
      width,
      hidden = false,
      defaultPathMode = "relative",
      lastBrowseDir,
      onDefaultPathModeChange,
      onBrowseDirUsed,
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
    const [selectedPreset, setSelectedPreset] = useState("adaptive_line");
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
    const [pendingConfirm, setPendingConfirm] = useState<PendingConfirm | null>(null);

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
        const res = await previewConfigLayout({
          csvPath: targetCsvPath,
          globalConfig: gcfg,
          parts: partsList,
          skipLayout,
        });
        if (seq !== previewSeqRef.current) return;
        setValidationErrors(res.errors || []);
        setLayoutError(res.layout_error || "");
        if (!skipLayout) {
          lastLayoutGeomKeyRef.current = geomKey;
          if (res.layout_preview && onLayoutPreviewChange) {
            onLayoutPreviewChange(res.layout_preview, fitTop);
          }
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
        globalCfg: JSON.parse(JSON.stringify(gcfg)) as GlobalConfigForm,
        parts: JSON.parse(JSON.stringify(partsList)) as PartConfigForm[],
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
        const msg = e instanceof Error ? e.message : String(e);
        onLog("WARN", `无法读取 '${targetPath || ""}' (${msg})，尝试初始化默认配置模板`);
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
      void fetchPresets()
        .then((r) => setPresets(r.presets))
        .catch((e) => onLog("ERROR", `加载工艺预设列表失败: ${e instanceof Error ? e.message : String(e)}`));
      void fetchConfigSchema()
        .then((sch) => {
          setGroups(sch.groups);
          setPartFields(sch.part_fields);
        })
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

    const diskBaselineJson = useMemo(
      () => (diskSnapshot ? JSON.stringify(diskSnapshot) : ""),
      [diskSnapshot]
    );
    const currentDraftJson = useMemo(
      () => (globalCfg ? JSON.stringify({ csvPath, globalCfg, parts }) : ""),
      [csvPath, globalCfg, parts]
    );
    const isDirty = Boolean(globalCfg && (!diskBaselineJson || diskBaselineJson !== currentDraftJson));
    const layoutGeomKey = useMemo(
      () => buildLayoutGeomKey(csvPath, globalCfg, parts),
      [csvPath, globalCfg, parts]
    );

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
            p.part_id === partId ? { ...p, cx_mm: Number(cx.toFixed(3)), cy_mm: Number(cy.toFixed(3)) } : p
          )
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
        .then((info) => {
          if (!cancelled) setCliInfo(info);
        })
        .catch(() => {
          if (!cancelled) setCliInfo(null);
        });
      return () => {
        cancelled = true;
      };
    }, [activeIdx, currentPart?.geometry_source, currentPart?.cli_file_path, csvPath]);

    // 仅在几何/坐标/策略等影响排布的字段变更时触发防抖内存排布预览，避免改功率时重复算包围盒
    useEffect(() => {
      if (!globalCfg || parts.length === 0) return;
      if (skipNextDebounceRef.current) {
        skipNextDebounceRef.current = false;
        return;
      }
      const skipLayout = layoutGeomKey !== "" && layoutGeomKey === lastLayoutGeomKeyRef.current;
      const timer = window.setTimeout(() => {
        void runInMemoryPreview(globalCfg, parts, csvPath, false, skipLayout);
      }, 250);
      return () => window.clearTimeout(timer);
    }, [globalCfg, parts, csvPath, layoutGeomKey]);

    const guardDirtyAction = (confirm: PendingConfirm) => {
      if (!isDirty) {
        confirm.action();
        return;
      }
      setPendingConfirm(confirm);
    };

    const handleRevertToDisk = () => {
      if (!diskSnapshot) return;
      const restoredGlobal = JSON.parse(JSON.stringify(diskSnapshot.globalCfg)) as GlobalConfigForm;
      const restoredParts = JSON.parse(JSON.stringify(diskSnapshot.parts)) as PartConfigForm[];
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
          { ...baseTemplate },
          selectedPreset || "adaptive_line",
          globalCfg?.time_decimal_places
        );
        const insertedIdx = partsLengthRef.current;
        setParts((prev) => {
          const newPart: PartConfigForm = {
            ...presetRes.part,
            part_id: prev.length + 1,
            geometry_source: "cli",
            cli_file_path: info.file_path,
            support_cli_file_path: info.suggested_support_cli || "",
            coordinate_mode: prev.length === 0 ? "keep_magics" : "override",
            export_editable_vectors: "all",
          };
          return [...prev, newPart];
        });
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
          ...basePart,
          part_id: nextParts.length + 1,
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
        {
          ...basePart,
          part_id: nextParts.length + 1,
          coordinate_mode: "override",
          cx_mm: Number((basePart.cx_mm + 12).toFixed(2)),
        },
      ]);
      setActiveIdx(nextParts.length);
    };

    const handleDeleteCurrent = () => {
      if (busy) return;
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

    useEffect(() => {
      setPathMode(defaultPathMode);
    }, [defaultPathMode]);

    const handleSaveUserPreset = async (label: string, description: string) => {
      if (!currentPart || busy) return;
      const { nextParts } = flushDraftsToConfig();
      const targetPart = nextParts[activeIdx] || currentPart;
      setBusy(true);
      try {
        const res = await saveUserPreset({
          label,
          description,
          base_preset: selectedPreset,
          fields: targetPart as unknown as Record<string, unknown>,
          overwrite: true,
        });
        setPresets(res.presets);
        setSelectedPreset(res.preset.key);
        onLog("INFO", `已保存自定义工艺预设「${res.preset.label}」(${res.preset.key})`);
      } catch (e) {
        onLog("ERROR", `保存自定义预设失败: ${e instanceof Error ? e.message : String(e)}`);
      } finally {
        setBusy(false);
      }
    };

    const handleDeleteUserPreset = (preset: PresetOption) => {
      setPendingConfirm({
        title: "删除自定义预设",
        message: `确认从 ~/.solidifyx/presets 永久删除预设「${preset.label}」？已生成的工程 CSV 不受影响。`,
        confirmLabel: "删除",
        danger: true,
        action: () => {
          void (async () => {
            setBusy(true);
            try {
              const res = await deleteUserPreset(preset.key);
              setPresets(res.presets);
              setSelectedPreset("adaptive_line");
              onLog("INFO", `已删除自定义预设「${preset.label}」`);
            } catch (e) {
              onLog("ERROR", `删除自定义预设失败: ${e instanceof Error ? e.message : String(e)}`);
            } finally {
              setBusy(false);
            }
          })();
        },
      });
    };

    const handleExportPreset = async (presetKey: string) => {
      try {
        const bundle = await exportUserPreset(presetKey);
        const blob = new Blob([JSON.stringify(bundle, null, 2)], { type: "application/json" });
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = `${bundle.preset.slug || "preset"}.solidifyx-preset.json`;
        document.body.appendChild(a);
        a.click();
        a.remove();
        URL.revokeObjectURL(url);
        onLog("INFO", `已导出预设包: ${a.download}`);
      } catch (e) {
        onLog("ERROR", `导出预设失败: ${e instanceof Error ? e.message : String(e)}`);
      }
    };

    /** 执行外部预设包导入；遇到 HTTP 409 同名冲突且未允许覆盖时弹出确认对话框。 */
    const runImportBundle = async (bundle: Record<string, unknown>, overwrite: boolean) => {
      setBusy(true);
      try {
        const res = await importUserPreset(bundle, overwrite);
        setPresets(res.presets);
        setSelectedPreset(res.preset.key);
        onLog("INFO", `已导入自定义预设「${res.preset.label}」(${res.preset.key})`);
      } catch (e) {
        const msg = e instanceof Error ? e.message : String(e);
        if (!overwrite && e instanceof ApiError && e.status === 409) {
          setPendingConfirm({
            title: "预设标识已存在",
            message: "已存在同名自定义预设，是否用导入文件覆盖？",
            confirmLabel: "覆盖导入",
            danger: true,
            action: () => void runImportBundle(bundle, true),
          });
        } else {
          onLog("ERROR", `导入预设失败: ${msg}`);
        }
      } finally {
        setBusy(false);
      }
    };

    const handleImportPresetFile = (file: File) => {
      void file
        .text()
        .then((txt) => JSON.parse(txt) as Record<string, unknown>)
        .then((parsed) => runImportBundle(parsed, false))
        .catch((e) => onLog("ERROR", `读取预设 JSON 失败: ${e instanceof Error ? e.message : String(e)}`));
    };

    const handleApplyPreset = async () => {
      if (!currentPart || busy) return;
      const { nextParts } = flushDraftsToConfig();
      const targetPart = nextParts[activeIdx] || currentPart;
      const targetPartId = targetPart.part_id;
      const keepExport = targetPart.export_editable_vectors || "all";
      const presetToApply = selectedPreset;
      setBusy(true);
      try {
        const res = await applyPresetToPartConfig(
          targetPart,
          presetToApply,
          globalCfg?.time_decimal_places
        );
        setParts((prev) =>
          prev.map((p) =>
            p.part_id === targetPartId
              ? { ...p, ...res.part, part_id: targetPartId, export_editable_vectors: keepExport }
              : p
          )
        );
        const presetLabel = presets.find((pr) => pr.key === presetToApply)?.label || presetToApply;
        onLog("INFO", `Part ${targetPartId} 已应用预设「${presetLabel}」`);
      } catch (e) {
        onLog("ERROR", `套用预设失败: ${e instanceof Error ? e.message : String(e)}`);
      } finally {
        setBusy(false);
      }
    };

    const handleGenerateDoe = async (replaceAll: boolean) => {
      if (!currentPart || busy) return;
      if (!Number.isInteger(doeRows) || !Number.isInteger(doeCols) || doeRows < 1 || doeCols < 1 || doeRows * doeCols > 100) {
        onLog("ERROR", `DoE 阵列规模 (${doeRows}×${doeCols}=${doeRows * doeCols}) 非法或超过上限 100 件`);
        return;
      }
      const { nextParts } = flushDraftsToConfig();
      const targetPart = nextParts[activeIdx] || currentPart;
      setBusy(true);
      try {
        const isLineStrategy = [1, 4, 5].includes(targetPart.melt_strategy);
        const res = await generateDoeGrid({
          part: targetPart,
          rows: doeRows,
          cols: doeCols,
          gap_x_mm: doeGapX,
          gap_y_mm: doeGapY,
          delta_power_row_w: doeDeltaPower,
          delta_speed_col: isLineStrategy ? doeDeltaSpeed : doeDeltaDwell,
          start_part_id: replaceAll ? 1 : nextParts.length + 1,
          csv_path: csvPath,
        });
        if (replaceAll) {
          setParts(res.parts);
          setActiveIdx(0);
        } else {
          setParts((prev) => [...prev, ...res.parts].map((p, idx) => ({ ...p, part_id: idx + 1 })));
        }
        onLog("INFO", `已生成 ${doeRows}×${doeCols} = ${res.parts.length} 件 DoE 正交试样阵列`);
      } catch (e) {
        onLog("ERROR", `DoE 生成失败: ${e instanceof Error ? e.message : String(e)}`);
      } finally {
        setBusy(false);
      }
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
      for (const err of validationErrors) {
        m.set(`${err.scope}:${err.part_id || 0}:${err.field}`, err.message);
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
          if (tp && !isFieldVisible(fMeta, tp, false)) setShowHiddenFields(true);
        }
      } else if (err.scope === "global" && GLOBAL_ADVANCED_FIELDS.has(err.field) && advDetailsRef.current) {
        advDetailsRef.current.open = true;
      }
      const key = `${err.scope}:${err.part_id || 0}:${err.field}`;
      setHighlightedFieldKey(key);
      window.setTimeout(() => {
        const refKey = err.scope === "global" ? `global:${err.field}` : err.field;
        const el = fieldWrapRefs.current[refKey];
        if (el) el.scrollIntoView({ behavior: "smooth", block: "center" });
      }, 60);
    };

    const visibleGroupFields = useMemo(() => {
      if (!currentPart) return [];
      return partFields.filter(
        (f) => f.field !== "part_id" && f.group === activeGroup && isFieldVisible(f, currentPart, showHiddenFields)
      );
    }, [partFields, activeGroup, currentPart, showHiddenFields]);

    const hiddenCountInGroup = useMemo(() => {
      if (!currentPart) return 0;
      return partFields.filter(
        (f) => f.field !== "part_id" && f.group === activeGroup && !isFieldVisible(f, currentPart, false)
      ).length;
    }, [partFields, activeGroup, currentPart]);

    if (!globalCfg || !currentPart) {
      return (
        <aside className="config-panel" style={hidden ? { display: "none" } : width ? { width } : undefined}>
          <div className="config-scroll">
            {initError ? (
              <div className="validation-bar" style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                <div>配置工作台初始化失败：{initError}</div>
                <button
                  className="btn"
                  type="button"
                  disabled={busy}
                  onClick={() => void loadFromPathOrDefault(initialCsvPath)}
                >
                  重新加载
                </button>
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
          <div className="card">
            <div className="card-title">
              <span style={{ display: "flex", alignItems: "center", gap: 6 }}>
                <span>工艺参数配置</span>
                {isDirty && <span className="badge warn-badge">未保存 ●</span>}
              </span>
              <div style={{ display: "flex", gap: 4 }}>
                {diskSnapshot && isDirty && (
                  <button
                    className="btn"
                    style={{ padding: "2px 7px", fontSize: 11 }}
                    onClick={() =>
                      guardDirtyAction({
                        title: "恢复已保存版本",
                        message: "确认放弃当前未保存的内存修改，恢复为磁盘上的 CSV 快照？",
                        confirmLabel: "恢复",
                        danger: true,
                        action: handleRevertToDisk,
                      })
                    }
                  >
                    恢复已保存版本
                  </button>
                )}
                <button
                  className="btn"
                  style={{ padding: "2px 8px", fontSize: 11, display: "inline-flex", alignItems: "center", gap: 3 }}
                  onClick={() =>
                    guardDirtyAction({
                      title: "离开配置工作台",
                      message: "当前存在未保存的 CSV 草稿修改，返回后未保存修改将丢失，确定离开？",
                      confirmLabel: "确定返回",
                      danger: true,
                      action: onClose,
                    })
                  }
                >
                  <IconChevronLeft size={12} />
                  <span>返回</span>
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
              <label>配置文件路径 (.csv)</label>
              <div className="input-group">
                <input type="text" value={csvPath} onChange={(e) => setCsvPath(e.target.value)} />
                <button
                  className="btn"
                  onClick={() =>
                    guardDirtyAction({
                      title: "打开其他 CSV",
                      message: "当前存在未保存修改，打开新 CSV 后将替换当前草稿，是否继续？",
                      confirmLabel: "继续浏览",
                      danger: true,
                      action: () => setPickerTarget({ mode: "csv", target: "csv_load" }),
                    })
                  }
                >
                  打开
                </button>
                <button
                  className="btn"
                  onClick={() => setPickerTarget({ mode: "csv_save", target: "csv_save" })}
                >
                  另存为
                </button>
              </div>
            </div>
            <div style={{ display: "flex", gap: 6 }}>
              <button
                className="btn"
                style={{ flex: 1 }}
                onClick={() =>
                  guardDirtyAction({
                    title: "重新加载 CSV",
                    message: "当前存在未保存修改，重新从磁盘读取将覆盖草稿，是否继续？",
                    confirmLabel: "重新加载",
                    danger: true,
                    action: () => void loadFromPathOrDefault(csvPath),
                  })
                }
              >
                重新加载
              </button>
              <button
                className="btn"
                style={{ flex: 1 }}
                onClick={() =>
                  guardDirtyAction({
                    title: "恢复默认模板",
                    message: "确认重置为默认空白配置模板？当前未保存修改将丢失。",
                    confirmLabel: "确认恢复",
                    danger: true,
                    action: () => void loadFromPathOrDefault(undefined),
                  })
                }
              >
                恢复默认模板
              </button>
              <button
                className="btn primary"
                style={{ flex: 1.2 }}
                onClick={() => {
                  flushDraftsToConfig();
                  setMatrixOpen(true);
                }}
              >
                多零件表格视图
              </button>
            </div>
          </div>

          <GlobalConfigCard
            globalCfg={globalCfg}
            layerThicknessDraft={layerThicknessDraft}
            waitAfterDraft={waitAfterDraft}
            waitBeforeDraft={waitBeforeDraft}
            fieldErrorMap={fieldErrorMap}
            highlightedFieldKey={highlightedFieldKey}
            fieldWrapRefs={fieldWrapRefs}
            advDetailsRef={advDetailsRef}
            onLayerThicknessDraftChange={setLayerThicknessDraft}
            onWaitAfterDraftChange={setWaitAfterDraft}
            onWaitBeforeDraftChange={setWaitBeforeDraft}
            onUpdateGlobalCfg={(patch) => setGlobalCfg((prev) => (prev ? { ...prev, ...patch } : prev))}
          />

          <div className="card">
            <div className="card-title">
              <span>零件列表 ({parts.length} 个)</span>
              <div style={{ display: "flex", gap: 4 }}>
                <button
                  className="btn"
                  disabled={busy}
                  style={{ padding: "2px 6px", fontSize: 11 }}
                  onClick={() => setPickerTarget({ mode: "cli", target: "cli_add" })}
                >
                  + 切片
                </button>
                <button className="btn" disabled={busy} style={{ padding: "2px 6px", fontSize: 11 }} onClick={handleAddRectPart}>
                  + 矩形
                </button>
                <button className="btn" disabled={busy} style={{ padding: "2px 6px", fontSize: 11 }} onClick={handleDuplicateCurrent}>
                  复制
                </button>
                <button className="btn" disabled={busy} style={{ padding: "2px 6px", fontSize: 11 }} onClick={handleDeleteCurrent}>
                  删除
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
                  P{p.part_id} · {p.geometry_source === "cli" ? "切片" : "矩形"}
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
                <div style={{ color: "var(--text-muted)", display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                  <span>Entity IDs: [{cliInfo.closed_entity_ids.join(", ") || "none"}]</span>
                  {cliInfo.is_floating_z && (
                    <span style={{ color: "var(--warn)", display: "inline-flex", alignItems: "center", gap: 3 }}>
                      <IconAlert size={12} />
                      <span>悬空起始 Z</span>
                    </span>
                  )}
                </div>
              </div>
            )}

            <UserPresetBar
              presets={presets}
              selectedPreset={selectedPreset}
              busy={busy}
              onSelectPreset={setSelectedPreset}
              onApplyPreset={() => void handleApplyPreset()}
              onSavePreset={handleSaveUserPreset}
              onDeletePreset={handleDeleteUserPreset}
              onExportPreset={(k) => void handleExportPreset(k)}
              onImportPresetFile={handleImportPresetFile}
            />

            {groups.length > 0 && (
              <>
                <div className="schema-tabs">
                  {groups.map((g) => {
                    const grpErr = validationErrors.some((err) => {
                      if (err.scope !== "part" || err.part_id !== currentPart.part_id) return false;
                      return partFields.find((f) => f.field === err.field)?.group === g.key;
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
                  {visibleGroupFields.map((f) => (
                    <SchemaFieldControl
                      key={f.field}
                      field={f}
                      part={currentPart}
                      activeIdx={activeIdx}
                      cliInfo={cliInfo}
                      errMsg={fieldErrorMap.get(`part:${currentPart.part_id}:${f.field}`)}
                      isFlash={highlightedFieldKey === `part:${currentPart.part_id}:${f.field}`}
                      lockSpotXY={lockSpotXY}
                      spotDwellDraft={spotDwellDraft}
                      supportIdsDraft={supportIdsDraft}
                      fieldWrapRefs={fieldWrapRefs}
                      onLockSpotXYChange={setLockSpotXY}
                      onSpotDwellDraftChange={setSpotDwellDraft}
                      onSupportIdsDraftChange={setSupportIdsDraft}
                      onUpdatePart={updateCurrentPart}
                      onOpenPicker={(mode, target) => setPickerTarget({ mode, target })}
                    />
                  ))}
                </div>

                <div
                  style={{
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "center",
                    borderTop: "1px solid var(--border)",
                    paddingTop: 6,
                  }}
                >
                  <label className="check-label" style={{ fontSize: 11, color: "var(--text-muted)" }}>
                    <input
                      type="checkbox"
                      checked={showHiddenFields}
                      onChange={(e) => setShowHiddenFields(e.target.checked)}
                    />
                    显示其余隐藏参数 ({hiddenCountInGroup})
                  </label>
                  <span style={{ fontSize: 10, color: "var(--text-muted)" }}>悬停参数名查看详细说明</span>
                </div>
              </>
            )}

            <DoeGeneratorSection
              meltStrategy={currentPart.melt_strategy}
              busy={busy}
              doeRows={doeRows}
              doeCols={doeCols}
              doeGapX={doeGapX}
              doeDeltaPower={doeDeltaPower}
              doeDeltaSpeed={doeDeltaSpeed}
              doeDeltaDwell={doeDeltaDwell}
              onDoeRowsChange={setDoeRows}
              onDoeColsChange={setDoeCols}
              onDoeGapChange={(v) => {
                setDoeGapX(v);
                setDoeGapY(v);
              }}
              onDoeDeltaPowerChange={setDoeDeltaPower}
              onDoeDeltaSpeedChange={setDoeDeltaSpeed}
              onDoeDeltaDwellChange={setDoeDeltaDwell}
              onGenerateDoe={(replaceAll) => void handleGenerateDoe(replaceAll)}
            />
          </div>
        </div>

        <div className="config-footer" style={{ display: "flex", flexDirection: "column", gap: 6, alignItems: "stretch" }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", fontSize: 11 }}>
            <span style={{ color: "var(--text-muted)" }}>路径保存格式</span>
            <select
              style={{ width: 150, padding: "2px 6px", fontSize: 11 }}
              value={pathMode}
              onChange={(e) => {
                const nextMode = e.target.value as "relative" | "absolute";
                setPathMode(nextMode);
                onDefaultPathModeChange?.(nextMode);
              }}
            >
              <option value="relative">相对路径（推荐）</option>
              <option value="absolute">绝对路径</option>
            </select>
          </div>
          <div style={{ display: "flex", gap: 6 }}>
            <button className="btn" style={{ flex: 1 }} disabled={busy} onClick={() => void saveAndPreview(false)}>
              保存配置
            </button>
            <button
              className="btn primary"
              style={{ flex: 1 }}
              disabled={busy}
              onClick={() => void saveAndPreview(true)}
            >
              保存并编译
            </button>
          </div>
        </div>

        <ConfirmModal
          open={Boolean(pendingConfirm)}
          title={pendingConfirm?.title || ""}
          message={pendingConfirm?.message || ""}
          confirmLabel={pendingConfirm?.confirmLabel || "确认"}
          danger={pendingConfirm?.danger}
          onCancel={() => setPendingConfirm(null)}
          onConfirm={() => {
            const act = pendingConfirm?.action;
            setPendingConfirm(null);
            if (act) act();
          }}
        />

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
                ? currentPart.cli_file_path || lastBrowseDir || csvPath
                : pickerTarget.target === "support_cur"
                  ? currentPart.support_cli_file_path || currentPart.cli_file_path || lastBrowseDir || csvPath
                  : pickerTarget.target === "cli_add"
                    ? currentPart.cli_file_path || lastBrowseDir || csvPath
                    : pickerTarget.target === "rules_cur"
                      ? currentPart.override_rules_path || lastBrowseDir || csvPath
                      : lastBrowseDir || csvPath
            }
            onClose={() => setPickerTarget(null)}
            onSelect={(sel) => {
              const tgt = pickerTarget.target;
              setPickerTarget(null);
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
