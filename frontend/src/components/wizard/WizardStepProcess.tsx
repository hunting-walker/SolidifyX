import React from "react";
import type { PresetOption } from "../../types";
import { DraftNumberInput } from "../DraftNumberInput";

interface WizardStepProcessProps {
  presets: PresetOption[];
  presetKey: string;
  isSpotPreset: boolean;
  quickPower: number;
  quickSpeed: number;
  quickDwell: string;
  quickHatch: number;
  quickThickness: number;
  quickContour: boolean;
  quickZoning: boolean;
  quickExport: string;
  onSelectPreset: (key: string) => void;
  onQuickPowerChange: (v: number) => void;
  onQuickSpeedChange: (v: number) => void;
  onQuickDwellChange: (v: string) => void;
  onQuickHatchChange: (v: number) => void;
  onQuickThicknessChange: (v: number) => void;
  onQuickContourChange: (v: boolean) => void;
  onQuickZoningChange: (v: boolean) => void;
  onQuickExportChange: (v: string) => void;
}

export const WizardStepProcess: React.FC<WizardStepProcessProps> = ({
  presets,
  presetKey,
  isSpotPreset,
  quickPower,
  quickSpeed,
  quickDwell,
  quickHatch,
  quickThickness,
  quickContour,
  quickZoning,
  quickExport,
  onSelectPreset,
  onQuickPowerChange,
  onQuickSpeedChange,
  onQuickDwellChange,
  onQuickHatchChange,
  onQuickThicknessChange,
  onQuickContourChange,
  onQuickZoningChange,
  onQuickExportChange,
}) => (
  <>
    <div className="field-row">
      <label>工艺预设模板</label>
      <select value={presetKey} onChange={(e) => onSelectPreset(e.target.value)}>
        {presets.map((pr) => (
          <option key={pr.key} value={pr.key}>
            {pr.label}
          </option>
        ))}
      </select>
    </div>
    <div className="grid-2" style={{ gap: 10 }}>
      <div className="field-row">
        <label>
          填充激光功率 <code>Power_hatch</code> (W)
        </label>
        <DraftNumberInput value={quickPower} fallback={120} min={0} onCommit={onQuickPowerChange} />
      </div>
      {isSpotPreset ? (
        <div className="field-row">
          <label>
            点熔驻留时间 <code>Spot_dwell_time</code> (s)
          </label>
          <input type="text" value={quickDwell} onChange={(e) => onQuickDwellChange(e.target.value)} />
        </div>
      ) : (
        <div className="field-row">
          <label>
            填充线扫速度 <code>Scan_speed_hatch</code> (mm/s)
          </label>
          <DraftNumberInput value={quickSpeed} fallback={600} min={1} onCommit={onQuickSpeedChange} />
        </div>
      )}
      <div className="field-row">
        <label>扫描线距 / 点距 (mm)</label>
        <DraftNumberInput value={quickHatch} fallback={0.15} min={0.005} onCommit={onQuickHatchChange} />
      </div>
      <div className="field-row">
        <label>
          名义层厚 <code>Layer_thickness</code> (um)
        </label>
        <DraftNumberInput value={quickThickness} fallback={30} min={1} onCommit={onQuickThicknessChange} />
      </div>
      <div className="field-row">
        <label>
          可编辑 CSV 导出层 <code>Export_editable_vectors</code>
        </label>
        <input type="text" value={quickExport} onChange={(e) => onQuickExportChange(e.target.value)} />
      </div>
      <div className="check-row" style={{ alignSelf: "end", paddingBottom: 4 }}>
        <label className="check-label">
          <input type="checkbox" checked={quickContour} onChange={(e) => onQuickContourChange(e.target.checked)} />
          开启轮廓扫描
        </label>
        <label className="check-label">
          <input type="checkbox" checked={quickZoning} onChange={(e) => onQuickZoningChange(e.target.checked)} />
          6 分区自适应
        </label>
      </div>
    </div>
  </>
);
