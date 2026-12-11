import React from "react";
import { IconBox, IconFile, IconPlus } from "../Icons";

interface ViewportEmptyStateProps {
  onNewProject: () => void;
  onOpenProject: () => void;
  onExportTemplate: () => void;
}

export const ViewportEmptyState: React.FC<ViewportEmptyStateProps> = ({
  onNewProject,
  onOpenProject,
  onExportTemplate,
}) => {
  return (
    <div
      className="viewport-empty-card"
      onPointerDown={(e) => e.stopPropagation()}
      onPointerUp={(e) => e.stopPropagation()}
      onClick={(e) => e.stopPropagation()}
    >
      <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
        <span
          style={{
            width: 34,
            height: 34,
            borderRadius: 8,
            background: "rgba(245, 158, 11, 0.14)",
            border: "1px solid rgba(245, 158, 11, 0.35)",
            color: "var(--accent)",
            display: "inline-flex",
            alignItems: "center",
            justifyContent: "center",
          }}
        >
          <IconBox size={18} />
        </span>
        <div>
          <div style={{ fontWeight: 700, fontSize: 14 }}>SolidifyX PBF-LB CAM 工作台</div>
          <div style={{ fontSize: 12, color: "var(--text-muted)", marginTop: 2 }}>
            导入 Magics <code>.cli</code> 切片规划路径，或打开已编译工程审图
          </div>
        </div>
      </div>

      <div style={{ display: "flex", flexDirection: "column", gap: 7 }}>
        <button className="btn primary" style={{ justifyContent: "flex-start", padding: "8px 12px" }} onClick={onNewProject}>
          <IconPlus size={14} /> 从 .cli 新建工程（批量配对支撑 / 防碰撞排布 / DoE）
        </button>
        <div className="grid-2">
          <button className="btn" onClick={onOpenProject}>
            <IconBox size={13} /> 打开已有工程
          </button>
          <button className="btn" onClick={onExportTemplate}>
            <IconFile size={13} /> 导出模板 CSV
          </button>
        </div>
      </div>
    </div>
  );
};
