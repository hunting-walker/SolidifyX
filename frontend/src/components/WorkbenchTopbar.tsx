import React from "react";
import type { ProjectOpenResponse, ViewMode } from "../types";
import { IconBox, IconPlay, IconPower } from "./Icons";

interface WorkbenchTopbarProps {
  version: string;
  project: ProjectOpenResponse | null;
  viewMode: ViewMode;
  building: boolean;
  buildProgress: { done: number; total: number } | null;
  shuttingDown: boolean;
  onViewModeChange: (m: ViewMode) => void;
  onStartBuild: () => void;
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
            AUDIT {audit.passed ? "PASS" : `FAIL (${audit.errors.length})`}
          </span>
        )}
      </div>

      <div className="toolbar-group">
        <div className="seg-btn">
          <button className={viewMode === "2d" ? "active" : ""} onClick={() => onViewModeChange("2d")}>
            2D 正交
          </button>
          <button className={viewMode === "3d" ? "active" : ""} onClick={() => onViewModeChange("3d")}>
            3D 立体
          </button>
        </div>

        <button className="btn primary" disabled={building} onClick={onStartBuild}>
          <IconPlay size={13} />
          {building
            ? buildProgress
              ? `编译 ${buildProgress.done}/${buildProgress.total}`
              : "编译中..."
            : "编译并审计"}
        </button>

        <button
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
