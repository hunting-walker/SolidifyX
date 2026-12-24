/**
 * 新建工程向导步骤 4：工程名称、保存目录、便携式切片拷贝选项与摘要确认。
 */
import React from "react";

const LAYOUT_MODE_LABELS: Record<"keep_magics" | "auto_grid" | "doe_grid", string> = {
  keep_magics: "保持原始坐标",
  auto_grid: "自动居中排布",
  doe_grid: "正交工艺阵列",
};

interface WizardStepSaveProps {
  projectName: string;
  saveDir: string;
  copyCliIntoProject: boolean;
  partCount: number;
  presetKey: string;
  presetLabel?: string;
  layoutMode: "keep_magics" | "auto_grid" | "doe_grid";
  onProjectNameChange: (v: string) => void;
  onSaveDirChange: (v: string) => void;
  onCopyCliChange: (v: boolean) => void;
  onBrowseSaveDir: () => void;
}

export const WizardStepSave: React.FC<WizardStepSaveProps> = ({
  projectName,
  saveDir,
  copyCliIntoProject,
  partCount,
  presetKey,
  presetLabel,
  layoutMode,
  onProjectNameChange,
  onSaveDirChange,
  onCopyCliChange,
  onBrowseSaveDir,
}) => (
  <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
    <div className="field-row">
      <label>
        工程名称（输出 CSV 为 <code>&lt;工程名&gt;_config.csv</code>）
      </label>
      <input type="text" value={projectName} onChange={(e) => onProjectNameChange(e.target.value)} />
    </div>
    <div className="field-row">
      <label>保存目录</label>
      <div className="input-group">
        <input type="text" value={saveDir} onChange={(e) => onSaveDirChange(e.target.value)} />
        <button className="btn" type="button" onClick={onBrowseSaveDir}>
          选择目录
        </button>
      </div>
    </div>
    <label className="check-label">
      <input
        type="checkbox"
        checked={copyCliIntoProject}
        onChange={(e) => onCopyCliChange(e.target.checked)}
      />
      <span>
        复制 <code>.cli</code> 到工程子目录（便携模式：自动生成 <code>*_slices/</code> 并写入相对路径）
      </span>
    </label>
    <div
      style={{
        fontSize: 11,
        fontFamily: "var(--font-mono)",
        color: "var(--text-muted)",
        background: "var(--bg-input)",
        padding: 8,
        borderRadius: 6,
        border: "1px solid var(--border)",
      }}
    >
      目标文件: {saveDir}/{projectName || "solidifyx_project"}_config.csv · 零件数: {partCount} · 预设:{" "}
      {presetLabel || presetKey} · 排布: {LAYOUT_MODE_LABELS[layoutMode]}
    </div>
  </div>
);
