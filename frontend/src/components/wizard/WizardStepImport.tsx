/**
 * 新建工程向导步骤 1：多选/目录扫描 `.cli` 切片、自动支撑配对与实体 ID 绑定管理。
 */
import React from "react";
import type { CliBatchInspectResponse, CliBatchPartItem } from "../../types";
import { IconAlert, IconCheck } from "../Icons";

interface WizardStepImportProps {
  busy: boolean;
  batchRes: CliBatchInspectResponse | null;
  draftParts: CliBatchPartItem[];
  plateX: number;
  plateY: number;
  quickThickness: number;
  onPickMultiCli: () => void;
  onScanDir: () => void;
  onImportSamples: () => void;
  onAdaptPlate: (px: number, py: number) => void;
  onRemovePart: (idx: number) => void;
  onBindSupport: (idx: number) => void;
  onClearSupport: (idx: number) => void;
  onToggleSupportEntityId: (idx: number, eid: number) => void;
}

export const WizardStepImport: React.FC<WizardStepImportProps> = ({
  busy,
  batchRes,
  draftParts,
  plateX,
  plateY,
  quickThickness,
  onPickMultiCli,
  onScanDir,
  onImportSamples,
  onAdaptPlate,
  onRemovePart,
  onBindSupport,
  onClearSupport,
  onToggleSupportEntityId,
}) => {
  const floatingUnpaired = draftParts.filter(
    (p) => p.is_floating_z && !p.support_cli_file_path && p.support_entity_ids.length === 0
  );
  const needsBiggerPlate =
    batchRes &&
    (batchRes.recommended_plate_xy_mm[0] > plateX || batchRes.recommended_plate_xy_mm[1] > plateY);

  return (
    <>
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
        <button className="btn primary" disabled={busy} onClick={onPickMultiCli}>
          选择 .cli 文件
        </button>
        <button className="btn" disabled={busy} onClick={onScanDir}>
          扫描文件夹
        </button>
        <button className="btn" disabled={busy} onClick={onImportSamples}>
          加载内置示例
        </button>
        {draftParts.length > 0 && (
          <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
            已归并 <strong style={{ color: "var(--text-main)" }}>{draftParts.length}</strong> 个零件，推荐层厚{" "}
            <span style={{ fontFamily: "var(--font-mono)" }}>{quickThickness} um</span>
          </span>
        )}
      </div>

      {batchRes?.thickness_mismatch_warning && (
        <div className="alert-banner warn" style={{ display: "flex", alignItems: "center", gap: 6 }}>
          <IconAlert size={14} />
          <span>{batchRes.thickness_mismatch_warning}</span>
        </div>
      )}
      {floatingUnpaired.length > 0 && (
        <div className="alert-banner warn" style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
          <IconAlert size={14} />
          <span>
            悬空无支撑提醒：{floatingUnpaired.map((p) => `${p.name} (Z_min=${p.z_min_mm} mm)`).join("、")} 尚未配对支撑{" "}
            <code>.cli</code> 或 <code>Support_entity_ids</code>。
          </span>
        </div>
      )}
      {needsBiggerPlate && batchRes && (
        <div className="alert-banner warn" style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
          <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
            <IconAlert size={14} />
            <span>
              零件原始范围超出当前 {plateX}×{plateY} mm 基板，建议适配为{" "}
              {batchRes.recommended_plate_xy_mm[0]}×{batchRes.recommended_plate_xy_mm[1]} mm。
            </span>
          </span>
          <button
            className="btn primary"
            style={{ padding: "2px 8px", fontSize: 11, flexShrink: 0 }}
            onClick={() => onAdaptPlate(batchRes.recommended_plate_xy_mm[0], batchRes.recommended_plate_xy_mm[1])}
          >
            一键适配基板尺寸
          </button>
        </div>
      )}

      {draftParts.length === 0 ? (
        <div
          style={{
            padding: 28,
            textAlign: "center",
            color: "var(--text-muted)",
            border: "1px dashed var(--border-bright)",
            borderRadius: 8,
          }}
        >
          请先点击上方「选择 <code>.cli</code> 文件」或「扫描文件夹」导入切片文件。系统会自动将{" "}
          <code>*_support.cli</code> 与实体配对合并。
        </div>
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          {draftParts.map((pt, idx) => (
            <div key={pt.cli_file_path} className="wizard-part-card">
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                <div>
                  <strong>
                    P{idx + 1} · {pt.name}
                  </strong>
                  <span
                    style={{
                      marginLeft: 8,
                      fontSize: 11,
                      fontFamily: "var(--font-mono)",
                      color: "var(--text-muted)",
                    }}
                  >
                    {pt.layer_count} 层 · {pt.size_x_mm}×{pt.size_y_mm} mm · Z=[{pt.z_min_mm}, {pt.z_max_mm}] · dz≈
                    {pt.inferred_thickness_um} um
                  </span>
                </div>
                <button className="btn" style={{ padding: "2px 7px", fontSize: 11 }} onClick={() => onRemovePart(idx)}>
                  移除
                </button>
              </div>

              <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap", fontSize: 11 }}>
                <span style={{ color: "var(--text-muted)" }}>配套支撑 .cli:</span>
                <span
                  style={{
                    fontFamily: "var(--font-mono)",
                    color: pt.support_cli_file_path ? "var(--pass)" : "var(--text-muted)",
                  }}
                >
                  {pt.support_cli_file_path || "未配对"}
                </span>
                <button className="btn" style={{ padding: "2px 7px", fontSize: 11 }} onClick={() => onBindSupport(idx)}>
                  选择支撑
                </button>
                {pt.support_cli_file_path && (
                  <button
                    className="btn"
                    style={{ padding: "2px 7px", fontSize: 11 }}
                    onClick={() => onClearSupport(idx)}
                  >
                    清除
                  </button>
                )}
              </div>

              {pt.closed_entity_ids.length > 1 && (
                <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap", fontSize: 11 }}>
                  <span style={{ color: "var(--text-muted)" }}>支撑实体 ID：</span>
                  {pt.closed_entity_ids.map((eid) => {
                    const active = pt.support_entity_ids.includes(eid);
                    return (
                      <button
                        key={eid}
                        type="button"
                        className={`chip-btn ${active ? "active" : ""}`}
                        style={{ display: "inline-flex", alignItems: "center", gap: 3 }}
                        onClick={() => onToggleSupportEntityId(idx, eid)}
                      >
                        <span>ID {eid}</span>
                        {active && (
                          <>
                            <IconCheck size={11} />
                            <span>支撑</span>
                          </>
                        )}
                      </button>
                    );
                  })}
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </>
  );
};
