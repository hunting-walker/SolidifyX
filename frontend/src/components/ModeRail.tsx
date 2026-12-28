/**
 * 最左侧图标导航轨：在工程、配置、检查三模式间切换并控制左右面板折叠。
 */
import React from "react";
import { IconActivity, IconLayers, IconPanelLeft, IconProject, IconSliders } from "./Icons";

export type RailSection = "project" | "config" | "inspect";

interface ModeRailProps {
  activeSection: RailSection;
  leftCollapsed: boolean;
  rightOpen: boolean;
  selectedCount: number;
  onSelectSection: (sec: RailSection) => void;
  onToggleLeftCollapse: () => void;
  onToggleRightDrawer: () => void;
}

export const ModeRail: React.FC<ModeRailProps> = ({
  activeSection,
  leftCollapsed,
  rightOpen,
  selectedCount,
  onSelectSection,
  onToggleLeftCollapse,
  onToggleRightDrawer,
}) => {
  return (
    <nav className="mode-rail" aria-label="工作台模式导航">
      <div className="mode-rail-group">
        <button
          type="button"
          aria-pressed={!leftCollapsed && activeSection === "project"}
          className={`rail-btn ${!leftCollapsed && activeSection === "project" ? "active" : ""}`}
          title="工程管理：新建、打开工程与编译设置"
          onClick={() => onSelectSection("project")}
        >
          <IconProject size={16} />
          <span>工程</span>
        </button>
        <button
          type="button"
          aria-pressed={!leftCollapsed && activeSection === "config"}
          className={`rail-btn ${!leftCollapsed && activeSection === "config" ? "active" : ""}`}
          title="工艺配置与排布：参数编辑与 2D 基板拖拽"
          onClick={() => onSelectSection("config")}
        >
          <IconSliders size={16} />
          <span>配置</span>
        </button>
        <button
          type="button"
          aria-pressed={!leftCollapsed && activeSection === "inspect"}
          className={`rail-btn ${!leftCollapsed && activeSection === "inspect" ? "active" : ""}`}
          title="轨迹预览：分层剖切、分区筛选与着色显示"
          onClick={() => onSelectSection("inspect")}
        >
          <IconLayers size={16} />
          <span>预览</span>
        </button>
        <button
          type="button"
          aria-pressed={rightOpen}
          className={`rail-btn ${rightOpen ? "active" : ""}`}
          title="精调与评估：单层轨迹修改、跨层规则与工艺指标"
          onClick={onToggleRightDrawer}
        >
          <IconActivity size={16} />
          <span>精调</span>
          {selectedCount > 0 && <span className="rail-badge-dot">{selectedCount > 99 ? "99+" : selectedCount}</span>}
        </button>
      </div>

      <div className="mode-rail-group">
        <button
          type="button"
          aria-pressed={!leftCollapsed}
          className="rail-btn"
          title={leftCollapsed ? "展开左侧工作面板" : "折叠左侧工作面板以最大化视口"}
          onClick={onToggleLeftCollapse}
        >
          <IconPanelLeft size={16} />
          <span>{leftCollapsed ? "展开" : "收起"}</span>
        </button>
      </div>
    </nav>
  );
};
