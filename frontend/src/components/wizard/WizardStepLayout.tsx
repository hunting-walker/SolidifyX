/**
 * 新建工程向导步骤 2：基板排布模式选择、SVG 轮廓实时预览与面积占用率统计。
 */
import React from "react";
import type { LayoutPreviewResponse } from "../../types";
import { DraftNumberInput } from "../DraftNumberInput";

interface WizardStepLayoutProps {
  layoutMode: "keep_magics" | "auto_grid" | "doe_grid";
  canDoe: boolean;
  isSpotPreset: boolean;
  plateX: number;
  plateY: number;
  gapX: number;
  gapY: number;
  doeRows: number;
  doeCols: number;
  doeDeltaPower: number;
  doeDeltaSpeed: number;
  doeDeltaDwell: number;
  step2Preview: LayoutPreviewResponse | null;
  onLayoutModeChange: (m: "keep_magics" | "auto_grid" | "doe_grid") => void;
  onPlateXChange: (v: number) => void;
  onPlateYChange: (v: number) => void;
  onGapXChange: (v: number) => void;
  onGapYChange: (v: number) => void;
  onDoeRowsChange: (v: number) => void;
  onDoeColsChange: (v: number) => void;
  onDoeDeltaPowerChange: (v: number) => void;
  onDoeDeltaSpeedChange: (v: number) => void;
  onDoeDeltaDwellChange: (v: number) => void;
}

function computePolygonArea(pts: [number, number][]): number {
  let s = 0;
  for (let i = 0; i < pts.length; i++) {
    const [x1, y1] = pts[i];
    const [x2, y2] = pts[(i + 1) % pts.length];
    s += x1 * y2 - x2 * y1;
  }
  return Math.abs(s) * 0.5;
}

function ringToSvgPath(pts: [number, number][]): string {
  if (pts.length === 0) return "";
  return pts.map((p, i) => `${i === 0 ? "M" : "L"}${p[0]},${p[1]}`).join(" ") + " Z";
}

export const WizardStepLayout: React.FC<WizardStepLayoutProps> = ({
  layoutMode,
  canDoe,
  isSpotPreset,
  plateX,
  plateY,
  gapX,
  gapY,
  doeRows,
  doeCols,
  doeDeltaPower,
  doeDeltaSpeed,
  doeDeltaDwell,
  step2Preview,
  onLayoutModeChange,
  onPlateXChange,
  onPlateYChange,
  onGapXChange,
  onGapYChange,
  onDoeRowsChange,
  onDoeColsChange,
  onDoeDeltaPowerChange,
  onDoeDeltaSpeedChange,
  onDoeDeltaDwellChange,
}) => {
  const totalArea =
    step2Preview?.parts.reduce(
      (sum, pt) =>
        sum +
        pt.polygons.reduce((ps, poly) => {
          const outer = computePolygonArea(poly.exterior);
          const holesArea = (poly.holes || []).reduce((hs, h) => hs + computePolygonArea(h), 0);
          return ps + Math.max(0, outer - holesArea);
        }, 0),
      0
    ) || 0;
  const plateArea = Math.max(1, plateX * plateY);
  const occupancyPct = ((totalArea / plateArea) * 100).toFixed(2);

  return (
    <>
      <div className="grid-3">
        <div
          className={`wizard-mode-card ${layoutMode === "keep_magics" ? "active" : ""}`}
          role="button"
          tabIndex={0}
          onClick={() => onLayoutModeChange("keep_magics")}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              onLayoutModeChange("keep_magics");
            }
          }}
        >
          <strong>保持原始切片坐标</strong>
          <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 4 }}>
            直接使用切片导出坐标，保留装配件相对定位。
          </div>
        </div>
        <div
          className={`wizard-mode-card ${layoutMode === "auto_grid" ? "active" : ""}`}
          role="button"
          tabIndex={0}
          onClick={() => onLayoutModeChange("auto_grid")}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              onLayoutModeChange("auto_grid");
            }
          }}
        >
          <strong>自动居中排布</strong>
          <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 4 }}>
            按真实包围盒自动行列居中并保持安全间距。
          </div>
        </div>
        <div
          className={`wizard-mode-card ${layoutMode === "doe_grid" ? "active" : ""} ${!canDoe ? "disabled" : ""}`}
          role="button"
          tabIndex={canDoe ? 0 : -1}
          aria-disabled={!canDoe}
          onClick={() => canDoe && onLayoutModeChange("doe_grid")}
          onKeyDown={(e) => {
            if (canDoe && (e.key === "Enter" || e.key === " ")) {
              e.preventDefault();
              onLayoutModeChange("doe_grid");
            }
          }}
        >
          <strong>正交工艺阵列 (DoE)</strong>
          <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 4 }}>
            {canDoe ? "将单件复制为多行功率 × 多列速度/驻留试验阵列。" : "仅当导入 1 个实体零件时可用。"}
          </div>
        </div>
      </div>

      <div className="grid-4" style={{ display: "grid", gridTemplateColumns: "repeat(4, 1fr)", gap: 8 }}>
        <div className="field-row">
          <label>基板宽 X (mm)</label>
          <DraftNumberInput value={plateX} fallback={100} min={10} onCommit={onPlateXChange} />
        </div>
        <div className="field-row">
          <label>基板深 Y (mm)</label>
          <DraftNumberInput value={plateY} fallback={100} min={10} onCommit={onPlateYChange} />
        </div>
        <div className="field-row">
          <label>排布间距 X (mm)</label>
          <DraftNumberInput value={gapX} fallback={5} min={0} onCommit={onGapXChange} />
        </div>
        <div className="field-row">
          <label>排布间距 Y (mm)</label>
          <DraftNumberInput value={gapY} fallback={5} min={0} onCommit={onGapYChange} />
        </div>
      </div>

      {layoutMode === "doe_grid" && canDoe && (
        <div
          className="grid-4"
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(4, 1fr)",
            gap: 8,
            padding: 8,
            borderRadius: 6,
            background: "var(--bg-input)",
            border: "1px solid var(--border)",
          }}
        >
          <div className="field-row">
            <label>行数</label>
            <DraftNumberInput value={doeRows} fallback={2} min={1} max={8} integer onCommit={onDoeRowsChange} />
          </div>
          <div className="field-row">
            <label>列数</label>
            <DraftNumberInput value={doeCols} fallback={2} min={1} max={8} integer onCommit={onDoeColsChange} />
          </div>
          <div className="field-row">
            <label>每行功率步进 (W)</label>
            <DraftNumberInput value={doeDeltaPower} fallback={15} onCommit={onDoeDeltaPowerChange} />
          </div>
          <div className="field-row">
            <label>{isSpotPreset ? "每列驻留步进 (s)" : "每列速度步进 (mm/s)"}</label>
            {isSpotPreset ? (
              <DraftNumberInput value={doeDeltaDwell} fallback={0.0005} onCommit={onDoeDeltaDwellChange} />
            ) : (
              <DraftNumberInput value={doeDeltaSpeed} fallback={100} onCommit={onDoeDeltaSpeedChange} />
            )}
          </div>
        </div>
      )}

      {step2Preview && (
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "180px 1fr",
            gap: 12,
            alignItems: "center",
            background: "var(--bg-input)",
            padding: 10,
            borderRadius: 8,
            border: "1px solid var(--border)",
          }}
        >
          <svg
            viewBox={`${-plateX / 2} ${-plateY / 2} ${plateX} ${plateY}`}
            style={{
              width: 170,
              height: 170,
              background: "#121316",
              border: "1px solid var(--border-bright)",
              borderRadius: 6,
              transform: "scaleY(-1)",
            }}
          >
            <rect
              x={-plateX / 2}
              y={-plateY / 2}
              width={plateX}
              height={plateY}
              fill="none"
              stroke="#3a3f4a"
              strokeWidth={0.8}
            />
            {step2Preview.parts.map((pt) =>
              pt.polygons.map((poly, pi) => {
                const d = [ringToSvgPath(poly.exterior), ...(poly.holes || []).map(ringToSvgPath)]
                  .filter(Boolean)
                  .join(" ");
                const fill =
                  pt.status === "collision" || pt.status === "out_of_bounds"
                    ? "rgba(239,68,68,0.45)"
                    : pt.status === "xy_only"
                      ? "rgba(245,158,11,0.45)"
                      : "rgba(56,189,248,0.38)";
                const stroke =
                  pt.status === "collision" || pt.status === "out_of_bounds"
                    ? "#ef4444"
                    : pt.status === "xy_only"
                      ? "#f59e0b"
                      : "#38bdf8";
                return (
                  <path
                    key={`${pt.part_id}-${pi}`}
                    d={d}
                    fillRule="evenodd"
                    fill={fill}
                    stroke={stroke}
                    strokeWidth={Math.max(0.5, plateX * 0.008)}
                  />
                );
              })
            )}
          </svg>
          <div style={{ display: "flex", flexDirection: "column", gap: 6, fontSize: 12 }}>
            <div>
              <strong>碰撞与边界检查：</strong>
              <span
                style={{
                  color:
                    step2Preview.has_severe_collision || step2Preview.out_of_bounds.length > 0
                      ? "var(--err)"
                      : "var(--pass)",
                }}
              >
                {step2Preview.summary}
              </span>
            </div>
            <div style={{ fontFamily: "var(--font-mono)", fontSize: 11, color: "var(--text-muted)" }}>
              零件总数: {step2Preview.parts.length} | 基板面积占用率: {occupancyPct}% ({totalArea.toFixed(1)} /{" "}
              {plateArea.toFixed(0)} mm²)
            </div>
          </div>
        </div>
      )}
    </>
  );
};
