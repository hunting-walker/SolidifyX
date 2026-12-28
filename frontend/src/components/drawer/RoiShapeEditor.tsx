/**
 * 空间 ROI 几何形状编辑器：支持矩形范围 ↔ 多点闭合折线互转及顶点坐标逐项增删改。
 */
import React from "react";
import type { RoiBoxLocal } from "../../types";
import { DraftNumberInput } from "../DraftNumberInput";
import { computePolygonBounds, rectToPolygon, round3 } from "../viewport/roiGeometry";

interface RoiShapeEditorProps {
  roi: RoiBoxLocal;
  selectedVertexIdx: number | null;
  onSelectVertex: (idx: number | null) => void;
  onChange: (nextRoi: RoiBoxLocal) => void;
}

export const RoiShapeEditor: React.FC<RoiShapeEditorProps> = ({
  roi,
  selectedVertexIdx,
  onSelectVertex,
  onChange,
}) => {
  const isPoly = roi.shape === "polygon" && (roi.polygon_xy_mm?.length || 0) >= 3;
  const pts = isPoly ? roi.polygon_xy_mm! : [];

  const updatePolyPoints = (nextPts: [number, number][]) => {
    const clean: [number, number][] = nextPts.map(([x, y]) => [round3(x), round3(y)]);
    onChange({
      ...roi,
      shape: "polygon",
      polygon_xy_mm: clean,
      ...computePolygonBounds(clean),
    });
  };

  if (!isPoly) {
    return (
      <>
        <div className="grid-2">
          <div className="field-row">
            <label>局部 Xmin (mm)</label>
            <DraftNumberInput
              value={roi.xmin_mm}
              fallback={-2}
              onCommit={(v) => onChange({ ...roi, shape: "rect", xmin_mm: round3(v) })}
            />
          </div>
          <div className="field-row">
            <label>局部 Xmax (mm)</label>
            <DraftNumberInput
              value={roi.xmax_mm}
              fallback={2}
              onCommit={(v) => onChange({ ...roi, shape: "rect", xmax_mm: round3(v) })}
            />
          </div>
          <div className="field-row">
            <label>局部 Ymin (mm)</label>
            <DraftNumberInput
              value={roi.ymin_mm}
              fallback={-2}
              onCommit={(v) => onChange({ ...roi, shape: "rect", ymin_mm: round3(v) })}
            />
          </div>
          <div className="field-row">
            <label>局部 Ymax (mm)</label>
            <DraftNumberInput
              value={roi.ymax_mm}
              fallback={2}
              onCommit={(v) => onChange({ ...roi, shape: "rect", ymax_mm: round3(v) })}
            />
          </div>
        </div>
        <button
          className="btn"
          style={{ padding: "3px 8px", fontSize: 11 }}
          onClick={() => updatePolyPoints(rectToPolygon(roi))}
        >
          转为多点折线编辑（支持逐点改坐标）
        </button>
      </>
    );
  }

  return (
    <div className="roi-vertex-panel">
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", fontSize: 11 }}>
        <span>多点折线顶点 ({pts.length} 点 · 点击画布圆点也可改坐标)</span>
        <button
          className="btn"
          style={{ padding: "1px 6px", fontSize: 11 }}
          onClick={() => {
            onSelectVertex(null);
            onChange({
              ...roi,
              shape: "rect",
              polygon_xy_mm: undefined,
              ...computePolygonBounds(pts),
            });
          }}
        >
          转回矩形框
        </button>
      </div>
      <div className="roi-vertex-table-wrap">
        <table className="roi-vertex-table">
          <thead>
            <tr>
              <th>#</th>
              <th>X (mm)</th>
              <th>Y (mm)</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            {pts.map(([px, py], idx) => {
              const isSel = selectedVertexIdx === idx;
              return (
                <tr
                  key={`vt-${idx}`}
                  className={isSel ? "selected" : ""}
                  onClick={() => onSelectVertex(idx)}
                >
                  <td style={{ textAlign: "center", fontWeight: 600 }}>{idx + 1}</td>
                  <td>
                    <DraftNumberInput
                      syncKey={`vx-${idx}-${px}`}
                      value={px}
                      fallback={px}
                      onCommit={(v) => updatePolyPoints(pts.map((p, i) => (i === idx ? [v, p[1]] : p)))}
                    />
                  </td>
                  <td>
                    <DraftNumberInput
                      syncKey={`vy-${idx}-${py}`}
                      value={py}
                      fallback={py}
                      onCommit={(v) => updatePolyPoints(pts.map((p, i) => (i === idx ? [p[0], v] : p)))}
                    />
                  </td>
                  <td>
                    <div style={{ display: "flex", gap: 2, justifyContent: "center" }}>
                      <button
                        type="button"
                        className="btn btn-compact"
                        style={{ padding: "0 5px" }}
                        title="在当前顶点后插入中点"
                        aria-label={`在顶点 ${idx + 1} 后插入中点`}
                        onClick={(e) => {
                          e.stopPropagation();
                          const b = pts[(idx + 1) % pts.length];
                          const mid: [number, number] = [round3((px + b[0]) * 0.5), round3((py + b[1]) * 0.5)];
                          updatePolyPoints([...pts.slice(0, idx + 1), mid, ...pts.slice(idx + 1)]);
                          onSelectVertex(idx + 1);
                        }}
                      >
                        +
                      </button>
                      <button
                        type="button"
                        className="btn btn-compact"
                        disabled={pts.length <= 3}
                        style={{ padding: "0 5px" }}
                        title="删除该顶点"
                        aria-label={`删除顶点 ${idx + 1}`}
                        onClick={(e) => {
                          e.stopPropagation();
                          if (pts.length <= 3) return;
                          updatePolyPoints(pts.filter((_, i) => i !== idx));
                          onSelectVertex(null);
                        }}
                      >
                        ×
                      </button>
                    </div>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <div style={{ display: "flex", gap: 6 }}>
        <button
          className="btn"
          style={{ flex: 1, padding: "2px 6px", fontSize: 11 }}
          onClick={() => {
            const last = pts[pts.length - 1];
            const first = pts[0];
            const mid: [number, number] = [round3((last[0] + first[0]) * 0.5), round3((last[1] + first[1]) * 0.5)];
            updatePolyPoints([...pts, mid]);
            onSelectVertex(pts.length);
          }}
        >
          + 追加顶点
        </button>
      </div>
    </div>
  );
};
