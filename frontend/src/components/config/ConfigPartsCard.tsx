/**
 * 配置编辑器零件编辑主卡片组件。
 *
 * 包含零件列表增删复制操作栏、零件切换 Pills、CLI 摘要信息框、`UserPresetBar`、
 * Schema 分组页签与字段表单网格、隐藏参数开关以及 `DoeGeneratorSection`。
 */
import React, { useMemo } from "react";
import type {
  CliInspectResponse,
  ConfigFieldSchema,
  ConfigGroupSchema,
  ConfigValidationError,
  PartConfigForm,
  PresetOption,
} from "../../types";
import type { FsPickerMode } from "../FsPickerModal";
import { IconAlert } from "../Icons";
import { isFieldVisible } from "./configHelpers";
import { DoeGeneratorSection } from "./DoeGeneratorSection";
import { SchemaFieldControl } from "./SchemaFieldControl";
import { UserPresetBar } from "./UserPresetBar";

interface ConfigPartsCardProps {
  parts: PartConfigForm[];
  currentPart: PartConfigForm;
  activeIdx: number;
  busy: boolean;
  cliInfo: CliInspectResponse | null;
  presets: PresetOption[];
  selectedPreset: string;
  groups: ConfigGroupSchema[];
  partFields: ConfigFieldSchema[];
  activeGroup: string;
  showHiddenFields: boolean;
  validationErrors: ConfigValidationError[];
  fieldErrorMap: Map<string, string>;
  highlightedFieldKey: string | null;
  lockSpotXY: boolean;
  spotDwellDraft: string;
  supportIdsDraft: string;
  fieldWrapRefs: React.MutableRefObject<Record<string, HTMLDivElement | null>>;
  doeRows: number;
  doeCols: number;
  doeGapX: number;
  doeDeltaPower: number;
  doeDeltaSpeed: number;
  doeDeltaDwell: number;
  onAddCliPart: () => void;
  onAddRectPart: () => void;
  onDuplicatePart: () => void;
  onDeletePart: () => void;
  onSelectPartIndex: (idx: number) => void;
  onSelectPreset: (key: string) => void;
  onApplyPreset: () => void;
  onSavePreset: (label: string, description: string) => Promise<void>;
  onDeletePreset: (preset: PresetOption) => void;
  onExportPreset: (presetKey: string) => void;
  onImportPresetFile: (file: File) => void;
  onActiveGroupChange: (key: string) => void;
  onShowHiddenFieldsChange: (v: boolean) => void;
  onLockSpotXYChange: (v: boolean) => void;
  onSpotDwellDraftChange: (v: string) => void;
  onSupportIdsDraftChange: (v: string) => void;
  onUpdatePart: (patch: Partial<PartConfigForm>) => void;
  onOpenPicker: (
    mode: FsPickerMode,
    target: "csv_load" | "csv_save" | "cli_add" | "cli_cur" | "support_cur" | "rules_cur"
  ) => void;
  onDoeRowsChange: (v: number) => void;
  onDoeColsChange: (v: number) => void;
  onDoeGapChange: (v: number) => void;
  onDoeDeltaPowerChange: (v: number) => void;
  onDoeDeltaSpeedChange: (v: number) => void;
  onDoeDeltaDwellChange: (v: number) => void;
  onGenerateDoe: (replaceAll: boolean) => void;
}

export const ConfigPartsCard: React.FC<ConfigPartsCardProps> = (p) => {
  const visibleGroupFields = useMemo(
    () =>
      p.partFields.filter(
        (f) => f.field !== "part_id" && f.group === p.activeGroup && isFieldVisible(f, p.currentPart, p.showHiddenFields)
      ),
    [p.partFields, p.activeGroup, p.currentPart, p.showHiddenFields]
  );

  const hiddenCountInGroup = useMemo(
    () =>
      p.partFields.filter(
        (f) => f.field !== "part_id" && f.group === p.activeGroup && !isFieldVisible(f, p.currentPart, false)
      ).length,
    [p.partFields, p.activeGroup, p.currentPart]
  );

  return (
    <div className="card">
      <div className="card-title">
        <span>零件列表 ({p.parts.length} 个)</span>
        <div style={{ display: "flex", gap: 4, flexWrap: "wrap" }}>
          <button type="button" className="btn" disabled={p.busy} style={{ padding: "4px 8px", fontSize: 11 }} onClick={p.onAddCliPart}>
            + 切片
          </button>
          <button type="button" className="btn" disabled={p.busy} style={{ padding: "4px 8px", fontSize: 11 }} onClick={p.onAddRectPart}>
            + 矩形
          </button>
          <button type="button" className="btn" disabled={p.busy} style={{ padding: "4px 8px", fontSize: 11 }} onClick={p.onDuplicatePart}>
            复制
          </button>
          <button type="button" className="btn" disabled={p.busy} style={{ padding: "4px 8px", fontSize: 11 }} onClick={p.onDeletePart}>
            删除
          </button>
        </div>
      </div>

      <div className="part-pills">
        {p.parts.map((pt, idx) => (
          <button
            key={pt.part_id}
            type="button"
            aria-pressed={idx === p.activeIdx}
            className={`btn ${idx === p.activeIdx ? "primary" : ""}`}
            style={{ padding: "4px 8px", fontSize: 11 }}
            onClick={() => p.onSelectPartIndex(idx)}
          >
            P{pt.part_id} · {pt.geometry_source === "cli" ? "切片" : "矩形"}
          </button>
        ))}
      </div>

      {p.cliInfo && (
        <div
          style={{
            background: "var(--bg-input)",
            border: `1px solid ${p.cliInfo.is_floating_z ? "var(--warn)" : "var(--border)"}`,
            borderRadius: 6,
            padding: "6px 8px",
            fontSize: 11,
            fontFamily: "var(--font-mono)",
          }}
        >
          <div>
            CLI: {p.cliInfo.layer_count}层 · {p.cliInfo.size_x_mm}×{p.cliInfo.size_y_mm}mm · Z=[
            {p.cliInfo.z_min_mm}, {p.cliInfo.z_max_mm}] · dz≈{p.cliInfo.inferred_thickness_um}um
          </div>
          <div style={{ color: "var(--text-muted)", display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
            <span>Entity IDs: [{p.cliInfo.closed_entity_ids.join(", ") || "none"}]</span>
            {p.cliInfo.is_floating_z && (
              <span style={{ color: "var(--warn)", display: "inline-flex", alignItems: "center", gap: 3 }}>
                <IconAlert size={12} />
                <span>悬空起始 Z</span>
              </span>
            )}
          </div>
        </div>
      )}

      <UserPresetBar
        presets={p.presets}
        selectedPreset={p.selectedPreset}
        busy={p.busy}
        onSelectPreset={p.onSelectPreset}
        onApplyPreset={p.onApplyPreset}
        onSavePreset={p.onSavePreset}
        onDeletePreset={p.onDeletePreset}
        onExportPreset={p.onExportPreset}
        onImportPresetFile={p.onImportPresetFile}
      />

      {p.groups.length > 0 && (
        <>
          <div className="schema-tabs">
            {p.groups.map((g) => {
              const grpErr = p.validationErrors.some((err) => {
                if (err.scope !== "part" || err.part_id !== p.currentPart.part_id) return false;
                return p.partFields.find((f) => f.field === err.field)?.group === g.key;
              });
              return (
                <button
                  key={g.key}
                  type="button"
                  aria-pressed={p.activeGroup === g.key}
                  className={`schema-tab ${p.activeGroup === g.key ? "active" : ""} ${grpErr ? "err-tab" : ""}`}
                  onClick={() => p.onActiveGroupChange(g.key)}
                  title={g.description}
                >
                  {g.label}
                </button>
              );
            })}
          </div>

          <div className="grid-2">
            {visibleGroupFields.map((f) => (
              <SchemaFieldControl
                key={f.field}
                field={f}
                part={p.currentPart}
                activeIdx={p.activeIdx}
                cliInfo={p.cliInfo}
                errMsg={p.fieldErrorMap.get(`part:${p.currentPart.part_id}:${f.field}`)}
                isFlash={p.highlightedFieldKey === `part:${p.currentPart.part_id}:${f.field}`}
                lockSpotXY={p.lockSpotXY}
                spotDwellDraft={p.spotDwellDraft}
                supportIdsDraft={p.supportIdsDraft}
                fieldWrapRefs={p.fieldWrapRefs}
                onLockSpotXYChange={p.onLockSpotXYChange}
                onSpotDwellDraftChange={p.onSpotDwellDraftChange}
                onSupportIdsDraftChange={p.onSupportIdsDraftChange}
                onUpdatePart={p.onUpdatePart}
                onOpenPicker={p.onOpenPicker}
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
                checked={p.showHiddenFields}
                onChange={(e) => p.onShowHiddenFieldsChange(e.target.checked)}
              />
              显示其余隐藏参数 ({hiddenCountInGroup})
            </label>
            <span style={{ fontSize: 10, color: "var(--text-muted)" }}>悬停参数名查看详细说明</span>
          </div>
        </>
      )}

      <DoeGeneratorSection
        meltStrategy={p.currentPart.melt_strategy}
        busy={p.busy}
        doeRows={p.doeRows}
        doeCols={p.doeCols}
        doeGapX={p.doeGapX}
        doeDeltaPower={p.doeDeltaPower}
        doeDeltaSpeed={p.doeDeltaSpeed}
        doeDeltaDwell={p.doeDeltaDwell}
        onDoeRowsChange={p.onDoeRowsChange}
        onDoeColsChange={p.onDoeColsChange}
        onDoeGapChange={p.onDoeGapChange}
        onDoeDeltaPowerChange={p.onDoeDeltaPowerChange}
        onDoeDeltaSpeedChange={p.onDoeDeltaSpeedChange}
        onDoeDeltaDwellChange={p.onDoeDeltaDwellChange}
        onGenerateDoe={p.onGenerateDoe}
      />
    </div>
  );
};
