/**
 * 多边形 ROI 顶点 DOM 手柄与选中顶点坐标编辑浮窗。
 *
 * 注意：新建手柄在首帧 WebGL 投影定位前保持隐藏（避免闪现在左上角 `(0, 0)`），
 * 随后由 `ThreeViewport.scheduleRender` 直接通过 DOM ref 同步屏幕位置与浮窗偏移，避免触发 React 重渲染。
 */
import React, { useEffect, useState } from "react";
import type { RoiBoxLocal } from "../../types";
import { round3 } from "./roiGeometry";

interface ViewportRoiVertexOverlayProps {
  activeRoi: RoiBoxLocal;
  selectedVertexIdx: number | null;
  vertexRefs: React.MutableRefObject<Map<number, HTMLDivElement>>;
  popoverRef: React.MutableRefObject<HTMLDivElement | null>;
  hostWidth: number;
  hostHeight: number;
  draggingVertexIdx: number | null;
  onVertexPointerDown: (idx: number, e: React.PointerEvent<HTMLDivElement>) => void;
  onSelectVertex: (idx: number | null) => void;
  onCommitVertexCoord: (idx: number, x: number, y: number) => void;
  onInsertVertexAfter: (idx: number) => void;
  onDeleteVertex: (idx: number) => void;
}

export const ViewportRoiVertexOverlay: React.FC<ViewportRoiVertexOverlayProps> = ({
  activeRoi,
  selectedVertexIdx,
  vertexRefs,
  popoverRef,
  hostWidth,
  hostHeight,
  draggingVertexIdx,
  onVertexPointerDown,
  onSelectVertex,
  onCommitVertexCoord,
  onInsertVertexAfter,
  onDeleteVertex,
}) => {
  const pts = activeRoi.shape === "polygon" ? activeRoi.polygon_xy_mm || [] : [];
  const [editX, setEditX] = useState("");
  const [editY, setEditY] = useState("");
  const [popPos, setPopPos] = useState<{ left: number; top: number }>({ left: 16, top: 56 });

  const selPt =
    selectedVertexIdx !== null && selectedVertexIdx >= 0 && selectedVertexIdx < pts.length
      ? pts[selectedVertexIdx]
      : null;

  useEffect(() => {
    if (selectedVertexIdx === null || !selPt) return;
    setEditX(String(round3(selPt[0])));
    setEditY(String(round3(selPt[1])));
    const el = vertexRefs.current.get(selectedVertexIdx);
    if (el) {
      const m = el.style.transform.match(/translate\(([-\d.]+)px,\s*([-\d.]+)px\)/);
      if (m) {
        const vx = parseFloat(m[1]);
        const vy = parseFloat(m[2]);
        const pw = 216;
        const ph = 122;
        const left = Math.max(10, Math.min(Math.max(10, hostWidth - pw - 10), vx + 16));
        const top = Math.max(52, Math.min(Math.max(52, hostHeight - ph - 48), vy - 18));
        setPopPos({ left, top });
      }
    }
  }, [selectedVertexIdx, selPt?.[0], selPt?.[1], hostWidth, hostHeight]);

  if (pts.length < 3) return null;

  const commitDraft = () => {
    if (selectedVertexIdx === null) return;
    if (editX.trim() === "" || editY.trim() === "") return;
    const nx = Number(editX);
    const ny = Number(editY);
    if (!Number.isFinite(nx) || !Number.isFinite(ny)) return;
    onCommitVertexCoord(selectedVertexIdx, round3(nx), round3(ny));
  };

  return (
    <div className="roi-vertex-layer">
      {pts.map((_, idx) => {
        const isSel = selectedVertexIdx === idx;
        return (
          <div
            key={`rv-${idx}`}
            ref={(el) => {
              // 仅在首次挂载时隐藏，防止后续 React 重渲染把已定位手柄重置为 display:none
              if (el) {
                if (!vertexRefs.current.has(idx)) el.style.display = "none";
                vertexRefs.current.set(idx, el);
              } else {
                vertexRefs.current.delete(idx);
              }
            }}
            className={`roi-vertex-handle ${isSel ? "selected" : ""}`}
            title={`顶点 #${idx + 1}：单击手改坐标 · 拖拽移动 (Shift 0.5mm / Alt 1mm) · 右键删除`}
            onPointerDown={(e) => {
              e.stopPropagation();
              onVertexPointerDown(idx, e);
            }}
            onClick={(e) => {
              e.stopPropagation();
            }}
            onContextMenu={(e) => {
              e.preventDefault();
              e.stopPropagation();
              if (pts.length > 3) onDeleteVertex(idx);
            }}
          >
            {idx + 1}
          </div>
        );
      })}

      {selectedVertexIdx !== null && selPt && draggingVertexIdx === null && (
        <div
          ref={popoverRef}
          className="roi-vertex-popover"
          style={{ left: popPos.left, top: popPos.top }}
          onPointerDown={(e) => e.stopPropagation()}
          onPointerUp={(e) => e.stopPropagation()}
          onClick={(e) => e.stopPropagation()}
        >
          <div className="roi-vertex-popover-head">
            <span>顶点 #{selectedVertexIdx + 1} (局部 mm)</span>
            <button
              className="btn"
              style={{ padding: "1px 5px", fontSize: 11 }}
              onClick={() => onSelectVertex(null)}
              aria-label="关闭顶点坐标浮窗"
            >
              ×
            </button>
          </div>
          <div className="grid-2" style={{ gap: 6 }}>
            <label className="field-row">
              <span>X (mm)</span>
              <input
                type="number"
                step="0.1"
                value={editX}
                onChange={(e) => setEditX(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                    e.preventDefault();
                    commitDraft();
                  } else if (e.key === "Escape") {
                    onSelectVertex(null);
                  }
                }}
              />
            </label>
            <label className="field-row">
              <span>Y (mm)</span>
              <input
                type="number"
                step="0.1"
                value={editY}
                onChange={(e) => setEditY(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                    e.preventDefault();
                    commitDraft();
                  } else if (e.key === "Escape") {
                    onSelectVertex(null);
                  }
                }}
              />
            </label>
          </div>
          <div style={{ display: "flex", gap: 4, marginTop: 6 }}>
            <button className="btn primary" style={{ flex: 1, padding: "2px 6px", fontSize: 11 }} onClick={commitDraft}>
              应用
            </button>
            <button
              className="btn"
              style={{ padding: "2px 6px", fontSize: 11 }}
              title="在该顶点与下一点之间插入中点"
              onClick={() => onInsertVertexAfter(selectedVertexIdx)}
            >
              +插点
            </button>
            <button
              className="btn"
              disabled={pts.length <= 3}
              style={{ padding: "2px 6px", fontSize: 11 }}
              onClick={() => onDeleteVertex(selectedVertexIdx)}
            >
              删点
            </button>
          </div>
        </div>
      )}
    </div>
  );
};
