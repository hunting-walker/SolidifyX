import React from "react";
import type { ProjectOpenResponse } from "../types";
import { IconBox, IconFile, IconFolder, IconPlus, IconSliders } from "./Icons";

interface ProjectSidebarPanelProps {
  width: number;
  project: ProjectOpenResponse | null;
  displayMode: "toolpath" | "layout";
  csvPath: string;
  outputRoot: string;
  projectName: string;
  allowCollision: boolean;
  exportAllSemantics: boolean;
  onCsvPathChange: (v: string) => void;
  onOutputRootChange: (v: string) => void;
  onProjectNameChange: (v: string) => void;
  onAllowCollisionChange: (v: boolean) => void;
  onExportAllSemanticsChange: (v: boolean) => void;
  onDisplayModeChange: (m: "toolpath" | "layout") => void;
  onOpenWizard: () => void;
  onPickCsv: () => void;
  onPickProject: () => void;
  onPreviewLayout: () => void;
  onOpenConfig: () => void;
  onExportTemplate: () => void;
  onOpenEval: () => void;
}

export const ProjectSidebarPanel: React.FC<ProjectSidebarPanelProps> = ({
  width,
  project,
  displayMode,
  csvPath,
  outputRoot,
  projectName,
  allowCollision,
  exportAllSemantics,
  onCsvPathChange,
  onOutputRootChange,
  onProjectNameChange,
  onAllowCollisionChange,
  onExportAllSemanticsChange,
  onDisplayModeChange,
  onOpenWizard,
  onPickCsv,
  onPickProject,
  onPreviewLayout,
  onOpenConfig,
  onExportTemplate,
  onOpenEval,
}) => {
  return (
    <aside className="sidebar" style={{ width }}>
      <div className="card">
        <div className="card-title">
          <span>工程构建与导入</span>
          {project && (
            <div className="seg-btn">
              <button className={displayMode === "toolpath" ? "active" : ""} onClick={() => onDisplayModeChange("toolpath")}>
                轨迹
              </button>
              <button className={displayMode === "layout" ? "active" : ""} onClick={() => onDisplayModeChange("layout")}>
                排布
              </button>
            </div>
          )}
        </div>

        <button className="btn primary" style={{ width: "100%", padding: "8px 12px" }} onClick={onOpenWizard}>
          <IconPlus size={14} /> 从 .cli 切片新建工程
        </button>

        <div className="grid-2">
          <button className="btn" onClick={onPickProject}>
            <IconBox size={13} /> 打开已有工程
          </button>
          <button className="btn" onClick={onOpenConfig}>
            <IconSliders size={13} /> 配置参数表
          </button>
        </div>
      </div>

      <div className="card">
        <div className="card-title">
          <span>编译配置与输出选项</span>
        </div>

        <div className="field-row">
          <label>配置 CSV 路径</label>
          <div className="input-group">
            <input type="text" value={csvPath} onChange={(e) => onCsvPathChange(e.target.value)} />
            <button className="btn" onClick={onPickCsv}>
              <IconFolder size={13} /> 浏览
            </button>
          </div>
        </div>

        <div className="grid-2">
          <div className="field-row">
            <label>输出根目录</label>
            <input type="text" value={outputRoot} onChange={(e) => onOutputRootChange(e.target.value)} />
          </div>
          <div className="field-row">
            <label>工程目录名 (可选)</label>
            <input
              type="text"
              placeholder="默认取 CSV 名"
              value={projectName}
              onChange={(e) => onProjectNameChange(e.target.value)}
            />
          </div>
        </div>

        <div className="check-row">
          <label className="check-label">
            <input
              type="checkbox"
              checked={!allowCollision}
              onChange={(e) => onAllowCollisionChange(!e.target.checked)}
            />
            严重碰撞严格中止
          </label>
          <label className="check-label" title="输出全层 EditableVectors 以在 3D 视口保留 6 大分区语义色">
            <input
              type="checkbox"
              checked={exportAllSemantics}
              onChange={(e) => onExportAllSemanticsChange(e.target.checked)}
            />
            保留全层语义色
          </label>
        </div>

        <div className="grid-2">
          <button className="btn" onClick={onPreviewLayout}>
            预览基板排布
          </button>
          <button className="btn" onClick={onExportTemplate}>
            <IconFile size={13} /> 导出模板 CSV
          </button>
        </div>
        <button className="btn" onClick={onOpenEval}>
          打开五维指标 / 消融评测
        </button>
      </div>
    </aside>
  );
};
