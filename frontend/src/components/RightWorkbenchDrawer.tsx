/**
 * 右侧精调工作抽屉容器，统一托管“单层精调”、“跨层规则”与“工艺评估”三个页签及共享忙碌态。
 */
import React, { useState } from "react";
import type {
  AuditReport,
  LayerQueryResponse,
  PickedVectorInfo,
  ProjectOpenResponse,
  RoiBoxLocal,
  RoiDrawTool,
  SchemeMetrics,
} from "../types";
import { IconClose } from "./Icons";
import { CrossLayerRulesTab } from "./drawer/CrossLayerRulesTab";
import { EvaluationTab } from "./drawer/EvaluationTab";
import { LayerEditTab } from "./drawer/LayerEditTab";

export type RightDrawerTab = "edit" | "rules" | "eval";

interface RightWorkbenchDrawerProps {
  project: ProjectOpenResponse | null;
  activeLayer: number;
  partFilter: number | "all";
  layerData: LayerQueryResponse | null;
  selectedVectors: PickedVectorInfo[];
  roiBox: RoiBoxLocal | null;
  roiTool: RoiDrawTool;
  selectedVertexIdx: number | null;
  gasFlowAngleDeg?: number;
  includeDisabled: boolean;
  csvPath: string;
  activeTab: RightDrawerTab;
  benchmarkRecords: SchemeMetrics[];
  benchmarkRunning: boolean;
  onTabChange: (tab: RightDrawerTab) => void;
  onClose: () => void;
  onToggleIncludeDisabled: (v: boolean) => void;
  onQuickSelectVectors: (vecs: PickedVectorInfo[]) => void;
  onRoiToolChange: (tool: RoiDrawTool) => void;
  onSelectVertex: (idx: number | null) => void;
  onRoiBoxChange: (roi: RoiBoxLocal) => void;
  onProjectMutated: (
    newAudit: AuditReport | undefined,
    logMsg: string,
    promotedParts?: number[]
  ) => void;
  onBenchmarkStarted: (jobId: string) => void;
  onLog: (level: "INFO" | "WARN" | "ERROR", msg: string) => void;
}

export const RightWorkbenchDrawer: React.FC<RightWorkbenchDrawerProps> = ({
  project,
  activeLayer,
  partFilter,
  layerData,
  selectedVectors,
  roiBox,
  roiTool,
  selectedVertexIdx,
  gasFlowAngleDeg = 0,
  includeDisabled,
  csvPath,
  activeTab,
  benchmarkRecords,
  benchmarkRunning,
  onTabChange,
  onClose,
  onToggleIncludeDisabled,
  onQuickSelectVectors,
  onRoiToolChange,
  onSelectVertex,
  onRoiBoxChange,
  onProjectMutated,
  onBenchmarkStarted,
  onLog,
}) => {
  const [busy, setBusy] = useState(false);

  const totalLayers = Math.max(1, project?.manifest.total_layers || 1);
  const defaultPartId =
    selectedVectors[0]?.part_id ||
    roiBox?.part_id ||
    (partFilter === "all" ? Number(Object.keys(project?.manifest.parts || { 1: {} })[0] || 1) : partFilter);
  const targetPartId = selectedVectors[0]?.part_id || defaultPartId;
  const targetLayer = selectedVectors[0]?.layer_num || activeLayer;

  return (
    <aside className="right-drawer">
      <div
        style={{
          padding: "10px 12px",
          borderBottom: "1px solid var(--border)",
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          gap: 6,
        }}
      >
        <div className="seg-btn" role="tablist" aria-label="右侧工具抽屉" style={{ flex: 1 }}>
          <button type="button" role="tab" aria-selected={activeTab === "edit"} style={{ flex: 1 }} className={activeTab === "edit" ? "active" : ""} onClick={() => onTabChange("edit")}>
            单层精调 ({selectedVectors.length})
          </button>
          <button type="button" role="tab" aria-selected={activeTab === "rules"} style={{ flex: 1 }} className={activeTab === "rules" ? "active" : ""} onClick={() => onTabChange("rules")}>
            跨层规则
          </button>
          <button type="button" role="tab" aria-selected={activeTab === "eval"} style={{ flex: 1 }} className={activeTab === "eval" ? "active" : ""} onClick={() => onTabChange("eval")}>
            工艺评估
          </button>
        </div>
        <button type="button" className="btn icon-btn" onClick={onClose} aria-label="关闭抽屉">
          <IconClose size={14} />
        </button>
      </div>

      <div className="right-scroll">
        {activeTab === "edit" && (
          <LayerEditTab
            project={project}
            activeLayer={activeLayer}
            partFilter={partFilter}
            layerData={layerData}
            selectedVectors={selectedVectors}
            targetPartId={targetPartId}
            targetLayer={targetLayer}
            includeDisabled={includeDisabled}
            gasFlowAngleDeg={gasFlowAngleDeg}
            busy={busy}
            onBusyChange={setBusy}
            onToggleIncludeDisabled={onToggleIncludeDisabled}
            onQuickSelectVectors={onQuickSelectVectors}
            onProjectMutated={onProjectMutated}
            onLog={onLog}
          />
        )}

        {activeTab === "rules" && (
          <CrossLayerRulesTab
            project={project}
            activeLayer={activeLayer}
            totalLayers={totalLayers}
            defaultPartId={defaultPartId}
            selectedVectors={selectedVectors}
            roiBox={roiBox}
            roiTool={roiTool}
            selectedVertexIdx={selectedVertexIdx}
            gasFlowAngleDeg={gasFlowAngleDeg}
            busy={busy}
            onBusyChange={setBusy}
            onRoiToolChange={onRoiToolChange}
            onSelectVertex={onSelectVertex}
            onRoiBoxChange={onRoiBoxChange}
            onProjectMutated={onProjectMutated}
            onLog={onLog}
          />
        )}

        {activeTab === "eval" && (
          <EvaluationTab
            project={project}
            csvPath={csvPath}
            benchmarkRecords={benchmarkRecords}
            benchmarkRunning={benchmarkRunning}
            busy={busy}
            onBusyChange={setBusy}
            onBenchmarkStarted={onBenchmarkStarted}
            onLog={onLog}
          />
        )}
      </div>
    </aside>
  );
};
