/**
 * 工艺预设管理栏：支持套用内置/自定义预设、另存为新预设、删除及 JSON 预设包导入导出。
 */
import React, { useRef, useState } from "react";
import type { PresetOption } from "../../types";

interface UserPresetBarProps {
  presets: PresetOption[];
  selectedPreset: string;
  busy: boolean;
  onSelectPreset: (key: string) => void;
  onApplyPreset: () => void;
  onSavePreset: (label: string, description: string) => Promise<void>;
  onDeletePreset: (preset: PresetOption) => void;
  onExportPreset: (presetKey: string) => void;
  onImportPresetFile: (file: File) => void;
}

export const UserPresetBar: React.FC<UserPresetBarProps> = ({
  presets,
  selectedPreset,
  busy,
  onSelectPreset,
  onApplyPreset,
  onSavePreset,
  onDeletePreset,
  onExportPreset,
  onImportPresetFile,
}) => {
  const [savingOpen, setSavingOpen] = useState(false);
  const [labelDraft, setLabelDraft] = useState("");
  const [descDraft, setDescDraft] = useState("");
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const builtinPresets = presets.filter((p) => p.builtin !== false);
  const userPresets = presets.filter((p) => p.builtin === false);
  const activeOption = presets.find((p) => p.key === selectedPreset);
  const isCustomSelected = activeOption?.builtin === false;

  const submitSave = async () => {
    const clean = labelDraft.trim();
    if (!clean) return;
    await onSavePreset(clean, descDraft.trim());
    setLabelDraft("");
    setDescDraft("");
    setSavingOpen(false);
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
      <div className="input-group">
        <select value={selectedPreset} onChange={(e) => onSelectPreset(e.target.value)}>
          <optgroup label="内置工艺预设">
            {builtinPresets.map((pr) => (
              <option key={pr.key} value={pr.key}>
                {pr.label}
              </option>
            ))}
          </optgroup>
          {userPresets.length > 0 && (
            <optgroup label="我的自定义预设 (~/.solidifyx)">
              {userPresets.map((pr) => (
                <option key={pr.key} value={pr.key} title={pr.description || pr.label}>
                  {pr.label}
                </option>
              ))}
            </optgroup>
          )}
        </select>
        <button className="btn" type="button" disabled={busy} style={{ whiteSpace: "nowrap" }} onClick={onApplyPreset}>
          应用预设
        </button>
      </div>

      <div style={{ display: "flex", gap: 4, flexWrap: "wrap" }}>
        <button
          className="btn"
          type="button"
          disabled={busy}
          style={{ padding: "2px 7px", fontSize: 11 }}
          onClick={() => setSavingOpen((v) => !v)}
        >
          存为预设
        </button>
        <button
          className="btn"
          type="button"
          disabled={busy || !activeOption}
          style={{ padding: "2px 7px", fontSize: 11 }}
          onClick={() => onExportPreset(selectedPreset)}
        >
          导出
        </button>
        <button
          className="btn"
          type="button"
          disabled={busy}
          style={{ padding: "2px 7px", fontSize: 11 }}
          onClick={() => fileInputRef.current?.click()}
        >
          导入
        </button>
        <button
          className="btn"
          type="button"
          disabled={busy || !isCustomSelected}
          style={{ padding: "2px 7px", fontSize: 11 }}
          title={isCustomSelected ? "删除此自定义预设" : "内置预设不可删除"}
          onClick={() => {
            if (activeOption && activeOption.builtin === false) onDeletePreset(activeOption);
          }}
        >
          删除
        </button>
        <input
          ref={fileInputRef}
          type="file"
          accept=".json,application/json"
          style={{ display: "none" }}
          onChange={(e) => {
            const f = e.target.files?.[0];
            e.target.value = "";
            if (f) onImportPresetFile(f);
          }}
        />
      </div>

      {savingOpen && (
        <div
          style={{
            display: "flex",
            flexDirection: "column",
            gap: 5,
            padding: 8,
            borderRadius: 6,
            border: "1px solid var(--border)",
            background: "var(--bg-input)",
          }}
        >
          <input
            type="text"
            placeholder="预设名称（如 Ti6Al4V 薄壁）"
            value={labelDraft}
            maxLength={80}
            onChange={(e) => setLabelDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key !== "Enter") return;
              if (e.nativeEvent.isComposing || e.keyCode === 229) return;
              e.preventDefault();
              void submitSave();
            }}
          />
          <input
            type="text"
            placeholder="备注说明（可选）"
            value={descDraft}
            maxLength={300}
            onChange={(e) => setDescDraft(e.target.value)}
          />
          <div style={{ display: "flex", justifyContent: "flex-end", gap: 4 }}>
            <button className="btn" type="button" style={{ padding: "2px 8px", fontSize: 11 }} onClick={() => setSavingOpen(false)}>
              取消
            </button>
            <button
              className="btn primary"
              type="button"
              disabled={busy || !labelDraft.trim()}
              style={{ padding: "2px 8px", fontSize: 11 }}
              onClick={() => void submitSave()}
            >
              保存至 ~/.solidifyx
            </button>
          </div>
        </div>
      )}
    </div>
  );
};
