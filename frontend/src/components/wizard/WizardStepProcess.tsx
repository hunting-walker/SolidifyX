/**
 * 新建工程向导步骤 3：工艺预设选择与常用快捷参数（功率/速度/驻留/间距/轮廓/分区）设置。
 */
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
      <label>工艺预设</label>
      <select value={presetKey} onChange={(e) => onSelectPreset(e.target.value)}>
        {presets.some((p) => p.builtin === false) ? (
          <>
            <optgroup label="内置工艺预设">
              {presets
                .filter((pr) => pr.builtin !== false)
                .map((pr) => (
                  <option key={pr.key} value={pr.key}>
                    {pr.label}
                  </option>
                ))}
            </optgroup>
            <optgroup label="我的自定义预设 (~/.solidifyx)">
              {presets
                .filter((pr) => pr.builtin === false)
                .map((pr) => (
                  <option key={pr.key} value={pr.key}>
                    {pr.label}
                  </option>
                ))}
            </optgroup>
          </>
        ) : (
          presets.map((pr) => (
            <option key={pr.key} value={pr.key}>
              {pr.label}
            </option>
          ))
        )}
      </select>
    </div>
    <div className="grid-2" style={{ gap: 10 }}>
      <div className="field-row" title="Power_hatch">
        <label>填充激光功率 (W)</label>
        <DraftNumberInput value={quickPower} fallback={120} min={0} onCommit={onQuickPowerChange} />
      </div>
      {isSpotPreset ? (
        <div className="field-row" title="Spot_dwell_time">
          <label>点熔驻留时间 (s)</label>
          <input type="text" value={quickDwell} onChange={(e) => onQuickDwellChange(e.target.value)} />
        </div>
      ) : (
        <div className="field-row" title="Scan_speed_hatch">
          <label>填充线扫速度 (mm/s)</label>
          <DraftNumberInput value={quickSpeed} fallback={600} min={1} onCommit={onQuickSpeedChange} />
        </div>
      )}
      <div className="field-row" title="Line_offset_hatch / Spot_offset_x">
        <label>扫描线距 / 点距 (mm)</label>
        <DraftNumberInput value={quickHatch} fallback={0.15} min={0.005} onCommit={onQuickHatchChange} />
      </div>
      <div className="field-row" title="Layer_thickness">
        <label>名义层厚 (um)</label>
        <DraftNumberInput value={quickThickness} fallback={30} min={1} onCommit={onQuickThicknessChange} />
      </div>
      <div className="field-row" title="Export_editable_vectors">
        <label>导出可编辑轨迹层</label>
        <input type="text" value={quickExport} onChange={(e) => onQuickExportChange(e.target.value)} />
      </div>
      <div className="check-row" style={{ alignSelf: "end", paddingBottom: 4 }}>
        <label className="check-label">
          <input type="checkbox" checked={quickContour} onChange={(e) => onQuickContourChange(e.target.checked)} />
          开启轮廓扫描
        </label>
        <label className="check-label">
          <input type="checkbox" checked={quickZoning} onChange={(e) => onQuickZoningChange(e.target.checked)} />
          特征分区自适应
        </label>
      </div>
    </div>
  </>
);
