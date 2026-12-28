/**
 * 视口声明式 HUD 与状态覆盖层组件集合。
 *
 * 包含 WebGL 上下文丢失提示条、布局模式零件标签层、顶部模式/ROI 工具栏、
 * 矩形框选虚线框以及底部光标坐标/统计/色标栏（标签位置由 `projectOverlays` 命令式驱动）。
 */
import React from "react";
import type {
  ColorMode,
  LayerQueryResponse,
  LayoutPreviewResponse,
  RoiDrawTool,
  ViewMode,
} from "../../types";
import { IconLock } from "../Icons";

interface ViewportOverlayBarsProps {
  contextLost: boolean;
  displayMode: "toolpath" | "layout";
  viewMode: ViewMode;
  hasProject: boolean;
  allowLayoutDrag?: boolean;
  layoutPreview: LayoutPreviewResponse | null;
  selectedLayoutPartId?: number | null;
  layoutLabelRefs: React.MutableRefObject<Map<number, HTMLDivElement>>;
  layoutDragHud: { partId: number; cx: number; cy: number; snap: string } | null;
  layoutHudNotice: string;
  roiTool: RoiDrawTool;
  draftPolyCount: number;
  selectedVecCount: number;
  marquee: { x1: number; y1: number; x2: number; y2: number } | null;
  cursorTextRef: React.RefObject<HTMLSpanElement | null>;
  layerData: LayerQueryResponse | null;
  colorMode: ColorMode;
  onRoiToolChange: (tool: RoiDrawTool) => void;
  onUndoDraftPoint: () => void;
  onFinalizeDraftPolygon: () => void;
  onCancelDraftPolygon: () => void;
}

export const ViewportOverlayBars: React.FC<ViewportOverlayBarsProps> = ({
  contextLost,
  displayMode,
  viewMode,
  hasProject,
  allowLayoutDrag,
  layoutPreview,
  selectedLayoutPartId,
  layoutLabelRefs,
  layoutDragHud,
  layoutHudNotice,
  roiTool,
  draftPolyCount,
  selectedVecCount,
  marquee,
  cursorTextRef,
  layerData,
  colorMode,
  onRoiToolChange,
  onUndoDraftPoint,
  onFinalizeDraftPolygon,
  onCancelDraftPolygon,
}) => {
  const stats = layerData?.stats;
  const isSpotOnlySpeed = Boolean(
    colorMode === "speed" && stats && stats.line_vectors === 0 && stats.spot_vectors > 0
  );
  const isMixedSpeed = Boolean(
    colorMode === "speed" && stats && stats.line_vectors > 0 && stats.spot_vectors > 0
  );
  const colorBarStart = !stats
    ? ""
    : colorMode === "power"
      ? `${stats.power_range[0]} W`
      : colorMode === "speed"
        ? isSpotOnlySpeed
          ? `${(stats.dwell_range[0] * 1000).toFixed(3)} ms`
          : `${stats.speed_range[0]} mm/s`
        : "起点";
  const colorBarEnd = !stats
    ? ""
    : colorMode === "power"
      ? `${stats.power_range[1]} W`
      : colorMode === "speed"
        ? isSpotOnlySpeed
          ? `${(stats.dwell_range[1] * 1000).toFixed(3)} ms`
          : isMixedSpeed
            ? `${stats.speed_range[1]} mm/s · ${(stats.dwell_range[1] * 1000).toFixed(2)} ms`
            : `${stats.speed_range[1]} mm/s`
        : "终点";

  return (
    <>
      {contextLost && (
        <div className="viewport-top-pill" style={{ top: 50 }}>
          <span className="badge warn-badge">WebGL 上下文暂时丢失，正在尝试恢复渲染…</span>
        </div>
      )}

      {displayMode === "layout" && layoutPreview && (
        <div className="layout-label-layer">
          {layoutPreview.parts.map((pt) => {
            const isSelected = selectedLayoutPartId === pt.part_id;
            const isLocked = pt.geometry_source === "cli" && pt.coordinate_mode !== "override";
            return (
              <div
                key={pt.part_id}
                ref={(el) => {
                  if (el) layoutLabelRefs.current.set(pt.part_id, el);
                  else layoutLabelRefs.current.delete(pt.part_id);
                }}
                className={`layout-part-badge ${isSelected ? "selected" : ""} status-${pt.status}`}
              >
                P{pt.part_id}
                {isLocked && <IconLock size={10} />}
              </div>
            );
          })}
        </div>
      )}

      {displayMode === "layout" && (
        <div
          className="viewport-top-pill"
          onClick={(ev) => ev.stopPropagation()}
          onPointerDown={(ev) => ev.stopPropagation()}
        >
          <span className="badge">
            {allowLayoutDrag
              ? viewMode === "2d"
                ? "2D 基板排布：点击选中 · 拖动自定义坐标零件调整位置（Shift 1mm / Alt 5mm）"
                : "切换至 2D 视图可拖拽零件"
              : "只读排布预览 · 切入左侧「配置」面板可拖拽调整位置"}
          </span>
          {layoutDragHud && (
            <span className="badge pass">
              P{layoutDragHud.partId}: ({layoutDragHud.cx.toFixed(2)}, {layoutDragHud.cy.toFixed(2)}) mm
              {layoutDragHud.snap ? ` · ${layoutDragHud.snap}` : ""}
            </span>
          )}
          {layoutHudNotice && <span className="badge warn-badge">{layoutHudNotice}</span>}
        </div>
      )}

      {displayMode === "toolpath" && hasProject && (
        <div
          className="viewport-top-pill"
          onClick={(ev) => ev.stopPropagation()}
          onPointerDown={(ev) => ev.stopPropagation()}
        >
          <div className="seg-btn">
            <button type="button" aria-pressed={roiTool === "none"} className={roiTool === "none" ? "active" : ""} onClick={() => onRoiToolChange("none")}>
              点选查看
            </button>
            <button type="button" aria-pressed={roiTool === "rect"} className={roiTool === "rect" ? "active" : ""} onClick={() => onRoiToolChange("rect")}>
              矩形框选
            </button>
            <button type="button" aria-pressed={roiTool === "polygon"} className={roiTool === "polygon" ? "active" : ""} onClick={() => onRoiToolChange("polygon")}>
              多点折线
            </button>
          </div>
          {roiTool === "polygon" && (
            <>
              <span className="badge">
                已落 {draftPolyCount} 点{draftPolyCount >= 3 ? " · 点首点/双击/Enter 闭合" : " · 至少 3 点"}
              </span>
              {draftPolyCount > 0 && (
                <button type="button" className="btn btn-compact" onClick={onUndoDraftPoint}>
                  撤销
                </button>
              )}
              {draftPolyCount >= 3 && (
                <button
                  type="button"
                  className="btn btn-compact primary"
                  onClick={onFinalizeDraftPolygon}
                >
                  闭合完成
                </button>
              )}
              <button type="button" className="btn btn-compact" onClick={onCancelDraftPolygon}>
                取消
              </button>
            </>
          )}
          {roiTool !== "polygon" && selectedVecCount > 0 && (
            <span className="badge pass">已选 {selectedVecCount} 条</span>
          )}
        </div>
      )}

      {marquee && (
        <div
          className="roi-marquee"
          style={{
            left: Math.min(marquee.x1, marquee.x2),
            top: Math.min(marquee.y1, marquee.y2),
            width: Math.abs(marquee.x2 - marquee.x1),
            height: Math.abs(marquee.y2 - marquee.y1),
          }}
        />
      )}

      <div
        className="viewport-bottom-bar"
        onPointerDown={(ev) => ev.stopPropagation()}
        onPointerUp={(ev) => ev.stopPropagation()}
        onClick={(ev) => ev.stopPropagation()}
      >
        <div className="floating-pill">
          <span ref={cursorTextRef}>XY: --</span>
          {stats && (
            <>
              <span style={{ color: "var(--border-bright)" }}>|</span>
              <span>
                总数 {stats.total_vectors} (线 {stats.line_vectors} / 点 {stats.spot_vectors}) · 空跳{" "}
                {stats.total_jump_mm.toFixed(1)} mm
              </span>
            </>
          )}
        </div>

        {colorMode !== "zone" && stats && (
          <div className="floating-pill">
            <span>{colorBarStart}</span>
            <div className={`colorbar ${colorMode === "power" ? "colorbar-inferno" : "colorbar-turbo"}`} />
            <span>{colorBarEnd}</span>
          </div>
        )}
      </div>
    </>
  );
};
