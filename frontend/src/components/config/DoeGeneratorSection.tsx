/**
 * 配置编辑器内置正交工艺阵列（DoE）快速生成区块。
 */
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
      <summary>批量参数阵列生成（DoE 正交实验）</summary>
      <div className="details-body">
        <div className="grid-3">
          <div className="field-row">
            <label>行数（功率步进）</label>
            <DraftNumberInput value={doeRows} fallback={1} min={1} max={8} integer onCommit={onDoeRowsChange} />
          </div>
          <div className="field-row">
            <label>列数（速度/驻留）</label>
            <DraftNumberInput value={doeCols} fallback={1} min={1} max={8} integer onCommit={onDoeColsChange} />
          </div>
          <div className="field-row">
            <label>零件间距 (mm)</label>
            <DraftNumberInput value={doeGapX} fallback={2} min={0} onCommit={onDoeGapChange} />
          </div>
          <div className="field-row">
            <label>每行功率增量 (W)</label>
            <DraftNumberInput value={doeDeltaPower} fallback={0} onCommit={onDoeDeltaPowerChange} />
          </div>
          <div className="field-row">
            <label>{isLineStrategy ? "每列速度增量 (mm/s)" : "每列驻留增量 (s)"}</label>
            {isLineStrategy ? (
              <DraftNumberInput value={doeDeltaSpeed} fallback={100} onCommit={onDoeDeltaSpeedChange} />
            ) : (
              <DraftNumberInput value={doeDeltaDwell} fallback={0.0005} onCommit={onDoeDeltaDwellChange} />
            )}
          </div>
        </div>
        <div className="grid-2">
          <button type="button" className="btn" disabled={busy} onClick={() => onGenerateDoe(true)}>
            替换现有零件
          </button>
          <button type="button" className="btn" disabled={busy} onClick={() => onGenerateDoe(false)}>
            追加到列表
          </button>
        </div>
      </div>
    </details>
  );
};
