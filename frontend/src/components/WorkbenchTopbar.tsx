/**
 * 工作台顶部标题与操作栏（版本/工程审计徽章、2D/3D 切换、编译触发、偏好设置与安全退出）。
 */
import React from "react";
import type { ProjectOpenResponse, ViewMode } from "../types";
import { IconBox, IconPlay, IconPower, IconSliders } from "./Icons";

interface WorkbenchTopbarProps {
  version: string;
  project: ProjectOpenResponse | null;
  viewMode: ViewMode;
  building: boolean;
  buildProgress: { done: number; total: number } | null;
  shuttingDown: boolean;
  onViewModeChange: (m: ViewMode) => void;
  onStartBuild: () => void;
  onOpenPrefs: () => void;
  onRequestShutdown: () => void;
}

export const WorkbenchTopbar: React.FC<WorkbenchTopbarProps> = ({
  version,
  project,
  viewMode,
  building,
  buildProgress,
  shuttingDown,
  onViewModeChange,
  onStartBuild,
  onOpenPrefs,
  onRequestShutdown,
}) => {
  const totalLayers = Math.max(1, project?.manifest.total_layers || 1);
  const audit = project?.audit_report;

  return (
    <header className="topbar">
      <div className="brand">
        <span style={{ color: "var(--accent)", display: "inline-flex" }}>
          <IconBox size={17} />
        </span>
        <span className="brand-title">SolidifyX</span>
        <span className="badge">v{version}</span>
        {project && (
          <span
            className="badge"
            style={{ maxWidth: 340, overflow: "hidden", textOverflow: "ellipsis" }}
            title={`${project.project_name} · ${totalLayers} 层 (${project.manifest.base_plate_x_mm}×${project.manifest.base_plate_y_mm} mm)`}
          >
            {project.project_name} · {totalLayers} 层 ({project.manifest.base_plate_x_mm}×{project.manifest.base_plate_y_mm} mm)
          </span>
        )}
        {audit && (
          <span className={`badge ${audit.passed ? "pass" : "fail"}`}>
            {audit.passed ? "校验通过" : `校验未通过 (${audit.errors.length})`}
          </span>
        )}
      </div>

      <div className="toolbar-group">
        <div className="seg-btn">
          <button type="button" aria-pressed={viewMode === "2d"} className={viewMode === "2d" ? "active" : ""} onClick={() => onViewModeChange("2d")}>
            2D 视图
          </button>
          <button type="button" aria-pressed={viewMode === "3d"} className={viewMode === "3d" ? "active" : ""} onClick={() => onViewModeChange("3d")}>
            3D 视图
          </button>
        </div>

        <button type="button" className="btn primary" disabled={building} onClick={onStartBuild}>
          <IconPlay size={13} />
          {building
            ? buildProgress
              ? `编译 ${buildProgress.done}/${buildProgress.total}`
              : "编译中..."
            : "开始编译"}
        </button>

        <button type="button" className="btn" onClick={onOpenPrefs} title="打开工作台偏好设置 (~/.solidifyx)">
          <IconSliders size={13} />
          偏好
        </button>

        <button
          type="button"
          className="btn"
          disabled={shuttingDown}
          onClick={onRequestShutdown}
          title="退出 SolidifyX 本地工作台服务"
        >
          <IconPower size={13} />
          {shuttingDown ? "退出中" : "退出"}
        </button>
      </div>
    </header>
  );
};
