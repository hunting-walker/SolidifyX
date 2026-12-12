import React from "react";
import { DraftNumberInput } from "../DraftNumberInput";

interface DoeGeneratorSectionProps {
  meltStrategy: number;
  busy?: boolean;
  doeRows: number;
  doeCols: number;
  doeGapX: number;
  doeDeltaPower: number;
  doeDeltaSpeed: number;
  doeDeltaDwell: number;
  onDoeRowsChange: (v: number) => void;
  onDoeColsChange: (v: number) => void;
  onDoeGapChange: (v: number) => void;
  onDoeDeltaPowerChange: (v: number) => void;
  onDoeDeltaSpeedChange: (v: number) => void;
  onDoeDeltaDwellChange: (v: number) => void;
  onGenerateDoe: (replaceAll: boolean) => void;
}

export const DoeGeneratorSection: React.FC<DoeGeneratorSectionProps> = ({
  meltStrategy,
  busy = false,
  doeRows,
  doeCols,
  doeGapX,
  doeDeltaPower,
  doeDeltaSpeed,
  doeDeltaDwell,
  onDoeRowsChange,
  onDoeColsChange,
  onDoeGapChange,
  onDoeDeltaPowerChange,
  onDoeDeltaSpeedChange,
  onDoeDeltaDwellChange,
  onGenerateDoe,
}) => {
  const isLineStrategy = [1, 4, 5].includes(meltStrategy);
  return (
    <details className="details-group">
      <summary>DoE 正交实验矩阵一键扩展（基于当前零件）</summary>
      <div className="details-body">
        <div className="grid-3">
          <div className="field-row">
            <label>行数 (ΔP)</label>
            <DraftNumberInput value={doeRows} fallback={1} min={1} max={8} integer onCommit={onDoeRowsChange} />
          </div>
          <div className="field-row">
            <label>列数 (Δv/τ)</label>
            <DraftNumberInput value={doeCols} fallback={1} min={1} max={8} integer onCommit={onDoeColsChange} />
          </div>
          <div className="field-row">
            <label>间距 X/Y (mm)</label>
            <DraftNumberInput value={doeGapX} fallback={2} min={0} onCommit={onDoeGapChange} />
          </div>
          <div className="field-row">
            <label>ΔPower/行 (W)</label>
            <DraftNumberInput value={doeDeltaPower} fallback={0} onCommit={onDoeDeltaPowerChange} />
          </div>
          <div className="field-row">
            <label>{isLineStrategy ? "ΔSpeed (mm/s)" : "ΔDwell (s)"}</label>
            {isLineStrategy ? (
              <DraftNumberInput value={doeDeltaSpeed} fallback={100} onCommit={onDoeDeltaSpeedChange} />
            ) : (
              <DraftNumberInput value={doeDeltaDwell} fallback={0.0005} onCommit={onDoeDeltaDwellChange} />
            )}
          </div>
        </div>
        <div className="grid-2">
          <button type="button" className="btn" disabled={busy} onClick={() => onGenerateDoe(true)}>
            生成并替换列表
          </button>
          <button type="button" className="btn" disabled={busy} onClick={() => onGenerateDoe(false)}>
            生成并追加零件
          </button>
        </div>
      </div>
    </details>
  );
};
