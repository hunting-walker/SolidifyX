/**
 * 左侧工程管理侧边栏：向导创建、CSV/工程打开、编译参数开关、排布预览与最近打开列表。
 */
import React, { useId } from "react";
import type { ProjectOpenResponse, RecentState } from "../types";
import { IconBox, IconClose, IconFile, IconFolder, IconPlus, IconSliders } from "./Icons";

interface ProjectSidebarPanelProps {
  width: number;
  project: ProjectOpenResponse | null;
  displayMode: "toolpath" | "layout";
  csvPath: string;
  outputRoot: string;
  projectName: string;
  allowCollision: boolean;
  exportAllSemantics: boolean;
  generateVisuals: boolean;
  recent?: RecentState | null;
  onCsvPathChange: (v: string) => void;
  onOutputRootChange: (v: string) => void;
  onProjectNameChange: (v: string) => void;
  onAllowCollisionChange: (v: boolean) => void;
  onExportAllSemanticsChange: (v: boolean) => void;
  onGenerateVisualsChange: (v: boolean) => void;
  onDisplayModeChange: (m: "toolpath" | "layout") => void;
  onOpenWizard: () => void;
  onPickCsv: () => void;
  onPickProject: () => void;
  onPreviewLayout: () => void;
  onOpenConfig: () => void;
  onExportTemplate: () => void;
  onOpenEval: () => void;
  onOpenRecentProject?: (path: string) => void;
  onSelectRecentCsv?: (path: string) => void;
  onRemoveRecent?: (kind: "project" | "csv", path: string) => void;
  onClearRecent?: () => void;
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
  generateVisuals,
  recent,
  onCsvPathChange,
  onOutputRootChange,
  onProjectNameChange,
  onAllowCollisionChange,
  onExportAllSemanticsChange,
  onGenerateVisualsChange,
  onDisplayModeChange,
  onOpenWizard,
  onPickCsv,
  onPickProject,
  onPreviewLayout,
  onOpenConfig,
  onExportTemplate,
  onOpenEval,
  onOpenRecentProject,
  onSelectRecentCsv,
  onRemoveRecent,
  onClearRecent,
}) => {
  const idPrefix = useId();
  const hasRecent = Boolean(recent && (recent.projects.length > 0 || recent.csvs.length > 0));
  return (
    <aside className="sidebar" style={{ width }}>
      <div className="card">
        <div className="card-title">
          <span>工程管理</span>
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
          <IconPlus size={14} /> 从 .cli 新建工程
        </button>

        <div className="grid-2">
          <button className="btn" onClick={onPickProject}>
            <IconBox size={13} /> 打开工程
          </button>
          <button className="btn" onClick={onOpenConfig}>
            <IconSliders size={13} /> 编辑工艺配置
          </button>
        </div>
      </div>

      <div className="card">
        <div className="card-title">
          <span>编译与输出设置</span>
        </div>

        <div className="field-row">
          <label htmlFor={`${idPrefix}-csv-path`}>配置文件 (.csv)</label>
          <div className="input-group">
            <input id={`${idPrefix}-csv-path`} type="text" value={csvPath} onChange={(e) => onCsvPathChange(e.target.value)} />
            <button type="button" className="btn" onClick={onPickCsv}>
              <IconFolder size={13} /> 浏览
            </button>
          </div>
        </div>

        <div className="grid-2">
          <div className="field-row">
            <label htmlFor={`${idPrefix}-output-root`}>输出目录</label>
            <input id={`${idPrefix}-output-root`} type="text" value={outputRoot} onChange={(e) => onOutputRootChange(e.target.value)} />
          </div>
          <div className="field-row">
            <label htmlFor={`${idPrefix}-project-name`}>工程名称（可选）</label>
            <input
              id={`${idPrefix}-project-name`}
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
            碰撞时中止编译
          </label>
          <label className="check-label" title="导出全层可编辑轨迹，以便在 3D 视口中保留各特征分区着色">
            <input
              type="checkbox"
              checked={exportAllSemantics}
              onChange={(e) => onExportAllSemanticsChange(e.target.checked)}
            />
            保留全层分区着色
          </label>
        </div>

        <label
          className="check-label"
          style={{ fontSize: 12 }}
          title="勾选后将按配置中「导出与视图」的离线出图开关，在工程根目录 VisualOutput/ 下生成检查图、GIF 与离线 3D HTML（会增加编译耗时）"
        >
          <input
            type="checkbox"
            checked={generateVisuals}
            onChange={(e) => onGenerateVisualsChange(e.target.checked)}
          />
          同时导出离线检查图 (VisualOutput)
        </label>

        <div className="grid-2">
          <button className="btn" onClick={onPreviewLayout}>
            预览基板排布
          </button>
          <button className="btn" onClick={onExportTemplate}>
            <IconFile size={13} /> 导出配置模板
          </button>
        </div>
        <button className="btn" onClick={onOpenEval}>
          工艺评估与策略对比
        </button>
      </div>

      {hasRecent && recent && (
        <div className="card">
          <div className="card-title">
            <span>最近打开</span>
            {onClearRecent && (
              <button
                className="btn"
                type="button"
                style={{ padding: "1px 6px", fontSize: 10 }}
                onClick={onClearRecent}
              >
                清空
              </button>
            )}
          </div>
          {recent.projects.length > 0 && (
            <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <div style={{ fontSize: 10, color: "var(--text-muted)" }}>工程</div>
              {recent.projects.slice(0, 6).map((item) => (
                <div key={`p:${item.path}`} style={{ display: "flex", gap: 4, alignItems: "center" }}>
                  <button
                    className="btn"
                    type="button"
                    disabled={!item.exists}
                    style={{
                      flex: 1,
                      justifyContent: "flex-start",
                      padding: "3px 6px",
                      fontSize: 11,
                      overflow: "hidden",
                      textOverflow: "ellipsis",
                      whiteSpace: "nowrap",
                      opacity: item.exists ? 1 : 0.5,
                    }}
                    title={item.exists ? item.path : `路径已失效: ${item.path}`}
                    onClick={() => onOpenRecentProject?.(item.path)}
                  >
                    <IconBox size={11} /> {item.name}
                  </button>
                  {onRemoveRecent && (
                    <button
                      className="btn icon-btn"
                      type="button"
                      title="移除此记录"
                      onClick={() => onRemoveRecent("project", item.path)}
                    >
                      <IconClose size={11} />
                    </button>
                  )}
                </div>
              ))}
            </div>
          )}
          {recent.csvs.length > 0 && (
            <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <div style={{ fontSize: 10, color: "var(--text-muted)" }}>配置文件</div>
              {recent.csvs.slice(0, 6).map((item) => (
                <div key={`c:${item.path}`} style={{ display: "flex", gap: 4, alignItems: "center" }}>
                  <button
                    className="btn"
                    type="button"
                    disabled={!item.exists}
                    style={{
                      flex: 1,
                      justifyContent: "flex-start",
                      padding: "3px 6px",
                      fontSize: 11,
                      overflow: "hidden",
                      textOverflow: "ellipsis",
                      whiteSpace: "nowrap",
                      opacity: item.exists ? 1 : 0.5,
                    }}
                    title={item.exists ? item.path : `路径已失效: ${item.path}`}
                    onClick={() => onSelectRecentCsv?.(item.path)}
                  >
                    <IconFile size={11} /> {item.name}
                  </button>
                  {onRemoveRecent && (
                    <button
                      className="btn icon-btn"
                      type="button"
                      title="移除此记录"
                      onClick={() => onRemoveRecent("csv", item.path)}
                    >
                      <IconClose size={11} />
                    </button>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </aside>
  );
};
