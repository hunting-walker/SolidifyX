/**
 * 视口右侧垂直层号拖动条（Scrubber），支持指针拖拽浏览层高及当前物理 Z 高度提示。
 */
import React, { useRef, useState } from "react";
import { IconChevronDown, IconChevronUp } from "../Icons";

interface ViewportLayerScrubberProps {
  activeLayer: number;
  totalLayers: number;
  zMm: number;
  onChangeLayer: (layer: number) => void;
}

export const ViewportLayerScrubber: React.FC<ViewportLayerScrubberProps> = ({
  activeLayer,
  totalLayers,
  zMm,
  onChangeLayer,
}) => {
  const trackRef = useRef<HTMLDivElement | null>(null);
  const [hovering, setHovering] = useState(false);
  const [dragging, setDragging] = useState(false);

  const safeTotal = Math.max(1, totalLayers);
  const clamped = Math.max(1, Math.min(safeTotal, activeLayer));
  const ratio = safeTotal <= 1 ? 1 : (clamped - 1) / (safeTotal - 1);
  const pct = Math.round(ratio * 100);

  const layerFromClientY = (clientY: number) => {
    const el = trackRef.current;
    if (!el) return clamped;
    const rect = el.getBoundingClientRect();
    const norm = Math.max(0, Math.min(1, (rect.bottom - clientY) / Math.max(1, rect.height)));
    return Math.max(1, Math.min(safeTotal, Math.round(norm * (safeTotal - 1)) + 1));
  };

  return (
    <div
      className="viewport-layer-scrubber"
      onPointerDown={(e) => e.stopPropagation()}
      onPointerUp={(e) => e.stopPropagation()}
      onClick={(e) => e.stopPropagation()}
    >
      <button
        type="button"
        className="btn icon-btn"
        style={{ padding: "2px 4px" }}
        title="上一层 (↑)"
        disabled={clamped >= safeTotal}
        onClick={() => onChangeLayer(Math.min(safeTotal, clamped + 1))}
      >
        <IconChevronUp size={13} />
      </button>

      <div
        ref={trackRef}
        className="scrubber-track"
        onPointerEnter={() => setHovering(true)}
        onPointerLeave={() => setHovering(false)}
        onPointerDown={(e) => {
          e.stopPropagation();
          setDragging(true);
          try {
            e.currentTarget.setPointerCapture(e.pointerId);
          } catch {
            /* ignore */
          }
          onChangeLayer(layerFromClientY(e.clientY));
        }}
        onPointerMove={(e) => {
          if (!dragging) return;
          onChangeLayer(layerFromClientY(e.clientY));
        }}
        onPointerUp={(e) => {
          setDragging(false);
          try {
            if (e.currentTarget.hasPointerCapture(e.pointerId)) {
              e.currentTarget.releasePointerCapture(e.pointerId);
            }
          } catch {
            /* ignore */
          }
        }}
        onPointerCancel={() => setDragging(false)}
        onLostPointerCapture={() => setDragging(false)}
      >
        <div className="scrubber-fill" style={{ height: `${pct}%` }} />
        <div className="scrubber-thumb" style={{ bottom: `${pct}%` }} />
        {(hovering || dragging) && (
          <div className="scrubber-bubble" style={{ bottom: `${pct}%` }}>
            L{clamped} / {safeTotal} · Z={(Number.isFinite(zMm) ? zMm : 0).toFixed(3)} mm
          </div>
        )}
      </div>

      <button
        type="button"
        className="btn icon-btn"
        style={{ padding: "2px 4px" }}
        title="下一层 (↓)"
        disabled={clamped <= 1}
        onClick={() => onChangeLayer(Math.max(1, clamped - 1))}
      >
        <IconChevronDown size={13} />
      </button>

      <span className="tabular" style={{ fontSize: 10, fontFamily: "var(--font-mono)", color: "var(--text-muted)" }}>
        L{clamped}
      </span>
    </div>
  );
};
