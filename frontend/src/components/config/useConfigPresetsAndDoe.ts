/**
 * 配置编辑器工艺预设 CRUD/导入导出（含 409 覆盖确认）与 DoE 阵列生成 Hook。
 */
import { useEffect, useState } from "react";
import {
  ApiError,
  applyPresetToPartConfig,
  deleteUserPreset,
  exportUserPreset,
  fetchPresets,
  generateDoeGrid,
  importUserPreset,
  saveUserPreset,
} from "../../api";
import type { GlobalConfigForm, PartConfigForm, PresetOption } from "../../types";

export interface ConfirmRequest {
  title: string;
  message: string;
  confirmLabel: string;
  danger?: boolean;
  action: () => void;
}

interface UseConfigPresetsAndDoeParams {
  csvPath: string;
  globalCfg: GlobalConfigForm | null;
  currentPart: PartConfigForm | null;
  activeIdx: number;
  busy: boolean;
  setBusy: (b: boolean) => void;
  setParts: React.Dispatch<React.SetStateAction<PartConfigForm[]>>;
  setActiveIdx: (idx: number) => void;
  flushDraftsToConfig: () => { nextGlobalCfg: GlobalConfigForm; nextParts: PartConfigForm[] };
  onRequestConfirm: (confirm: ConfirmRequest) => void;
  onLog: (level: "INFO" | "WARN" | "ERROR", msg: string) => void;
}

export function useConfigPresetsAndDoe(p: UseConfigPresetsAndDoeParams) {
  const [presets, setPresets] = useState<PresetOption[]>([]);
  const [selectedPreset, setSelectedPreset] = useState("adaptive_line");

  const [doeRows, setDoeRows] = useState(2);
  const [doeCols, setDoeCols] = useState(2);
  const [doeGapX, setDoeGapX] = useState(5);
  const [doeGapY, setDoeGapY] = useState(5);
  const [doeDeltaPower, setDoeDeltaPower] = useState(15);
  const [doeDeltaSpeed, setDoeDeltaSpeed] = useState(100);
  const [doeDeltaDwell, setDoeDeltaDwell] = useState(0.0005);

  useEffect(() => {
    void fetchPresets()
      .then((r) => setPresets(r.presets))
      .catch((e) => p.onLog("ERROR", `加载工艺预设列表失败: ${e instanceof Error ? e.message : String(e)}`));
  }, []);

  const handleSaveUserPreset = async (label: string, description: string) => {
    if (!p.currentPart || p.busy) return;
    const { nextParts } = p.flushDraftsToConfig();
    const targetPart = nextParts[p.activeIdx] || p.currentPart;
    p.setBusy(true);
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
      p.onLog("INFO", `已保存自定义工艺预设「${res.preset.label}」(${res.preset.key})`);
    } catch (e) {
      p.onLog("ERROR", `保存自定义预设失败: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      p.setBusy(false);
    }
  };

  const handleDeleteUserPreset = (preset: PresetOption) => {
    p.onRequestConfirm({
      title: "删除自定义预设",
      message: `确认从 ~/.solidifyx/presets 永久删除预设「${preset.label}」？已生成的工程 CSV 不受影响。`,
      confirmLabel: "删除",
      danger: true,
      action: () => {
        void (async () => {
          p.setBusy(true);
          try {
            const res = await deleteUserPreset(preset.key);
            setPresets(res.presets);
            setSelectedPreset("adaptive_line");
            p.onLog("INFO", `已删除自定义预设「${preset.label}」`);
          } catch (e) {
            p.onLog("ERROR", `删除自定义预设失败: ${e instanceof Error ? e.message : String(e)}`);
          } finally {
            p.setBusy(false);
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
      p.onLog("INFO", `已导出预设包: ${a.download}`);
    } catch (e) {
      p.onLog("ERROR", `导出预设失败: ${e instanceof Error ? e.message : String(e)}`);
    }
  };

  /** 执行外部预设包导入；遇到 HTTP 409 同名冲突且未允许覆盖时弹出确认对话框。 */
  const runImportBundle = async (bundle: Record<string, unknown>, overwrite: boolean) => {
    p.setBusy(true);
    try {
      const res = await importUserPreset(bundle, overwrite);
      setPresets(res.presets);
      setSelectedPreset(res.preset.key);
      p.onLog("INFO", `已导入自定义预设「${res.preset.label}」(${res.preset.key})`);
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      if (!overwrite && e instanceof ApiError && e.status === 409) {
        p.onRequestConfirm({
          title: "预设标识已存在",
          message: "已存在同名自定义预设，是否用导入文件覆盖？",
          confirmLabel: "覆盖导入",
          danger: true,
          action: () => void runImportBundle(bundle, true),
        });
      } else {
        p.onLog("ERROR", `导入预设失败: ${msg}`);
      }
    } finally {
      p.setBusy(false);
    }
  };

  const handleImportPresetFile = (file: File) => {
    void file
      .text()
      .then((txt) => JSON.parse(txt) as Record<string, unknown>)
      .then((parsed) => runImportBundle(parsed, false))
      .catch((e) => p.onLog("ERROR", `读取预设 JSON 失败: ${e instanceof Error ? e.message : String(e)}`));
  };

  const handleApplyPreset = async () => {
    if (!p.currentPart || p.busy) return;
    const { nextParts } = p.flushDraftsToConfig();
    const targetPart = nextParts[p.activeIdx] || p.currentPart;
    const targetPartId = targetPart.part_id;
    const keepExport = targetPart.export_editable_vectors || "all";
    const presetToApply = selectedPreset;
    p.setBusy(true);
    try {
      const res = await applyPresetToPartConfig(
        targetPart,
        presetToApply,
        p.globalCfg?.time_decimal_places
      );
      p.setParts((prev) =>
        prev.map((item) =>
          item.part_id === targetPartId
            ? { ...item, ...res.part, part_id: targetPartId, export_editable_vectors: keepExport }
            : item
        )
      );
      const presetLabel = presets.find((pr) => pr.key === presetToApply)?.label || presetToApply;
      p.onLog("INFO", `Part ${targetPartId} 已应用预设「${presetLabel}」`);
    } catch (e) {
      p.onLog("ERROR", `套用预设失败: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      p.setBusy(false);
    }
  };

  const handleGenerateDoe = async (replaceAll: boolean) => {
    if (!p.currentPart || p.busy) return;
    if (
      !Number.isInteger(doeRows) ||
      !Number.isInteger(doeCols) ||
      doeRows < 1 ||
      doeCols < 1 ||
      doeRows * doeCols > 100
    ) {
      p.onLog("ERROR", `DoE 阵列规模 (${doeRows}×${doeCols}=${doeRows * doeCols}) 非法或超过上限 100 件`);
      return;
    }
    const { nextParts } = p.flushDraftsToConfig();
    const targetPart = nextParts[p.activeIdx] || p.currentPart;
    p.setBusy(true);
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
        csv_path: p.csvPath,
      });
      if (replaceAll) {
        p.setParts(res.parts);
        p.setActiveIdx(0);
      } else {
        p.setParts((prev) => [...prev, ...res.parts].map((item, idx) => ({ ...item, part_id: idx + 1 })));
      }
      p.onLog("INFO", `已生成 ${doeRows}×${doeCols} = ${res.parts.length} 件 DoE 正交试样阵列`);
    } catch (e) {
      p.onLog("ERROR", `DoE 生成失败: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      p.setBusy(false);
    }
  };

  return {
    presets,
    selectedPreset,
    setSelectedPreset,
    doeRows,
    setDoeRows,
    doeCols,
    setDoeCols,
    doeGapX,
    setDoeGapX,
    doeGapY,
    setDoeGapY,
    doeDeltaPower,
    setDoeDeltaPower,
    doeDeltaSpeed,
    setDoeDeltaSpeed,
    doeDeltaDwell,
    setDoeDeltaDwell,
    handleSaveUserPreset,
    handleDeleteUserPreset,
    handleExportPreset,
    handleImportPresetFile,
    handleApplyPreset,
    handleGenerateDoe,
  };
}
