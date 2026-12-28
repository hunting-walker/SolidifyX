/**
 * 左侧轨迹检查侧边栏：零件与叠层模式切换、层区间控制、Z 拉伸/透明度、着色方式与分区显隐开关。
 */
import React, { useId } from "react";
import type { ColorMode, LayerQueryResponse, ProjectOpenResponse, StackMode, ViewMode, ZoneKey } from "../types";
import { ZONE_META } from "../types";
import { DraftNumberInput } from "./DraftNumberInput";

interface InspectSidebarPanelProps {
  width: number;
  project: ProjectOpenResponse | null;
  viewMode: ViewMode;
  stackMode: StackMode;
  partFilter: number | "all";
  activeLayer: number;
  rangeStart: number;
  rangeEnd: number;
  ghostPrev: boolean;
  lowerOpacity: number;
  lowerContourOnly: boolean;
  zScale: number;
  colorMode: ColorMode;
  visibleZones: Record<ZoneKey, boolean>;
  showSpots: boolean;
  showJumps: boolean;
  showArrows: boolean;
  showChamberEnvelope: boolean;
  layerData: LayerQueryResponse | null;
  onPartFilterChange: (v: number | "all") => void;
  onStackModeChange: (m: StackMode) => void;
  onRangeStartChange: (v: number) => void;
  onRangeEndChange: (v: number) => void;
  onGhostPrevChange: (v: boolean) => void;
  onLowerOpacityChange: (v: number) => void;
  onLowerContourOnlyChange: (v: boolean) => void;
  onZScaleChange: (v: number) => void;
  onColorModeChange: (m: ColorMode) => void;
  onToggleZone: (z: ZoneKey) => void;
  onShowSpotsChange: (v: boolean) => void;
  onShowJumpsChange: (v: boolean) => void;
  onShowArrowsChange: (v: boolean) => void;
  onShowChamberEnvelopeChange: (v: boolean) => void;
}

export const InspectSidebarPanel: React.FC<InspectSidebarPanelProps> = ({
  width,
  project,
  viewMode,
  stackMode,
  partFilter,
  activeLayer,
  rangeStart,
  rangeEnd,
  ghostPrev,
  lowerOpacity,
  lowerContourOnly,
  zScale,
  colorMode,
  visibleZones,
  showSpots,
  showJumps,
  showArrows,
  showChamberEnvelope,
  layerData,
  onPartFilterChange,
  onStackModeChange,
  onRangeStartChange,
  onRangeEndChange,
  onGhostPrevChange,
  onLowerOpacityChange,
  onLowerContourOnlyChange,
  onZScaleChange,
  onColorModeChange,
  onToggleZone,
  onShowSpotsChange,
  onShowJumpsChange,
  onShowArrowsChange,
  onShowChamberEnvelopeChange,
}) => {
  const idPrefix = useId();
  const totalLayers = Math.max(1, project?.manifest.total_layers || 1);
  const partIds = project ? Object.keys(project.manifest.parts).map(Number).sort((a, b) => a - b) : [];

  return (
    <aside className="sidebar" style={{ width }}>
      <div className="sidebar-scroll">
      <div className="card">
        <div className="card-title">
          <span>分层与视图控制</span>
          {project && (
            <span className="tabular" style={{ fontFamily: "var(--font-mono)", fontSize: 11, color: "var(--accent)" }}>
              L{activeLayer}/{totalLayers} · Z={(project.layer_z_mm[String(activeLayer)] || 0).toFixed(3)} mm
            </span>
          )}
        </div>

        <div className="field-row">
          <label htmlFor={`${idPrefix}-part-filter`}>零件范围</label>
          <select
            id={`${idPrefix}-part-filter`}
            value={String(partFilter)}
            onChange={(e) => onPartFilterChange(e.target.value === "all" ? "all" : Number(e.target.value))}
          >
            <option value="all">全部零件</option>
            {partIds.map((pid) => (
              <option key={pid} value={pid}>
                零件 P{pid}
              </option>
            ))}
          </select>
        </div>

        <div className="seg-btn" style={{ width: "100%" }}>
          {(
            [
              ["cutaway3d", "3D 剖切"],
              ["single", "单层查看"],
              ["range", "多层区间"],
            ] as [StackMode, string][]
          ).map(([m, lbl]) => (
            <button
              key={m}
              type="button"
              aria-pressed={stackMode === m}
              style={{ flex: 1 }}
              className={stackMode === m ? "active" : ""}
              onClick={() => onStackModeChange(m)}
            >
              {lbl}
            </button>
          ))}
        </div>

        {stackMode === "range" ? (
          <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            <div className="grid-2">
              <div className="field-row">
                <label htmlFor={`${idPrefix}-range-start`}>起始层</label>
                <DraftNumberInput
                  id={`${idPrefix}-range-start`}
                  value={rangeStart}
                  fallback={1}
                  min={1}
                  max={totalLayers}
                  integer
                  onCommit={(v) => onRangeStartChange(v)}
                />
              </div>
              <div className="field-row">
                <label htmlFor={`${idPrefix}-range-end`}>终止层</label>
                <DraftNumberInput
                  id={`${idPrefix}-range-end`}
                  value={rangeEnd}
                  fallback={totalLayers}
                  min={1}
                  max={totalLayers}
                  integer
                  onCommit={(v) => onRangeEndChange(v)}
                />
              </div>
            </div>
            {totalLayers > 50 && (
              <div style={{ fontSize: 11, color: "var(--text-muted)" }}>
                单次叠加最多显示 50 层（调整起止层将自动滑动窗口）。
              </div>
            )}
          </div>
        ) : (
          <div style={{ fontSize: 11, color: "var(--text-muted)" }}>
            请使用视口右侧 Z 轴层滑块或键盘 <code>←</code> / <code>→</code> / <code>↑</code> / <code>↓</code> 切层。
          </div>
        )}

        {stackMode === "single" && (
          <label className="check-label">
            <input type="checkbox" checked={ghostPrev} onChange={(e) => onGhostPrevChange(e.target.checked)} />
            叠加前一层半透明参考
          </label>
        )}

        {(stackMode === "cutaway3d" || (stackMode === "single" && ghostPrev)) && (
          <div className="field-row">
            <div style={{ display: "flex", justifyContent: "space-between", fontSize: 11 }}>
              <span className="tabular" style={{ color: "var(--text-muted)" }}>
                下层透明度 ({Math.round(lowerOpacity * 100)}%)
              </span>
              <label className="check-label" style={{ fontSize: 11 }}>
                <input
                  type="checkbox"
                  checked={lowerContourOnly}
                  onChange={(e) => onLowerContourOnlyChange(e.target.checked)}
                />
                下层仅显示轮廓/支撑
              </label>
            </div>
            <input
              type="range"
              aria-label="下层透明度"
              min={0.05}
              max={0.6}
              step={0.05}
              value={lowerOpacity}
              onChange={(e) => onLowerOpacityChange(Number(e.target.value))}
            />
          </div>
        )}

        {viewMode === "3d" && (
          <>
            <div className="field-row">
              <label htmlFor={`${idPrefix}-z-scale`} className="tabular">Z 轴显示拉伸：{zScale}×</label>
              <input
                id={`${idPrefix}-z-scale`}
                type="range"
                min={1}
                max={30}
                step={1}
                value={zScale}
                onChange={(e) => onZScaleChange(Number(e.target.value))}
              />
            </div>
            <label className="check-label">
              <input
                type="checkbox"
                checked={showChamberEnvelope}
                onChange={(e) => onShowChamberEnvelopeChange(e.target.checked)}
              />
              显示成型缸边界
            </label>
          </>
        )}
      </div>

      <div className="card">
        <div className="card-title">
          <span>显示过滤与着色</span>
        </div>
        <div className="field-row">
          <select aria-label="着色方式" value={colorMode} onChange={(e) => onColorModeChange(e.target.value as ColorMode)}>
            <option value="zone">按特征分区着色</option>
            <option value="power">按激光功率着色 (W)</option>
            <option value="speed">按速度 / 驻留时间着色</option>
            <option value="order">按扫描顺序着色</option>
          </select>
        </div>

        <div className="zone-list">
          {(Object.keys(ZONE_META) as ZoneKey[]).map((zk) => {
            const cnt = layerData?.stats.zone_counts[zk] ?? 0;
            const on = visibleZones[zk];
            return (
              <button key={zk} type="button" aria-pressed={on} className={`zone-chip ${on ? "" : "off"}`} onClick={() => onToggleZone(zk)}>
                <span style={{ display: "flex", alignItems: "center", gap: 5 }}>
                  <span className="zone-dot" style={{ background: ZONE_META[zk].color }} />
                  {ZONE_META[zk].label.split(" ")[0]}
                </span>
                <span style={{ fontFamily: "var(--font-mono)", color: "var(--text-muted)" }}>{cnt}</span>
              </button>
            );
          })}
        </div>

        <div className="check-row" style={{ marginTop: 2 }}>
          <label className="check-label">
            <input type="checkbox" checked={showSpots} onChange={(e) => onShowSpotsChange(e.target.checked)} />
            点熔点阵
          </label>
          <label className="check-label">
            <input type="checkbox" checked={showJumps} onChange={(e) => onShowJumpsChange(e.target.checked)} />
            空跳连线
          </label>
          <label className="check-label">
            <input type="checkbox" checked={showArrows} onChange={(e) => onShowArrowsChange(e.target.checked)} />
            方向箭头
          </label>
        </div>
      </div>
      </div>
    </aside>
  );
};
