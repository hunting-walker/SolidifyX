/**
 * 局部区域填充策略重规划表单（线扫 / 矩形或蜂窝点熔 / 内外回形线、角度与搭接控制）。
 */
import React, { useState } from "react";
import { applyProjectRule } from "../../api";
import type {
  AngleMode,
  AuditReport,
  DirectionMode,
  ProjectOpenResponse,
  RegionStrategyTarget,
  RoiBoxLocal,
  RulesResponse,
  ZoneKey,
} from "../../types";
import { ZONE_META } from "../../types";
import { DraftNumberInput } from "../DraftNumberInput";
import { parseOptionalFinite } from "./drawerHelpers";

const REGION_ZONE_KEYS: ZoneKey[] = ["core", "downskin", "upskin", "thinwall"];

interface RegionStrategyFormProps {
  project: ProjectOpenResponse | null;
  rulePartId: number;
  layerStart: number;
  layerEnd: number;
  parity: "all" | "odd" | "even";
  activeBox: RoiBoxLocal;
  gasFlowAngleDeg: number;
  busy: boolean;
  onBusyChange: (b: boolean) => void;
  onRulesUpdated: (res: RulesResponse) => void;
  onProjectMutated: (
    newAudit: AuditReport | undefined,
    logMsg: string,
    promotedParts?: number[]
  ) => void;
  onLog: (level: "INFO" | "WARN" | "ERROR", msg: string) => void;
}

export const RegionStrategyForm: React.FC<RegionStrategyFormProps> = ({
  project,
  rulePartId,
  layerStart,
  layerEnd,
  parity,
  activeBox,
  gasFlowAngleDeg,
  busy,
  onBusyChange,
  onRulesUpdated,
  onProjectMutated,
  onLog,
}) => {
  const [targetStrategy, setTargetStrategy] = useState<RegionStrategyTarget>("spot_hex");
  const [angleMode, setAngleMode] = useState<AngleMode>("inherit");
  const [angleDeg, setAngleDeg] = useState(45);
  const [directionMode, setDirectionMode] = useState<DirectionMode>("keep");
  const [directionAngleDeg, setDirectionAngleDeg] = useState(0);
  const [reverseOrder, setReverseOrder] = useState(false);
  const [zones, setZones] = useState<ZoneKey[]>(["core", "downskin", "upskin"]);
  const [powerStr, setPowerStr] = useState("");
  const [speedStr, setSpeedStr] = useState("");
  const [dwellStr, setDwellStr] = useState("");
  const [lineOffsetStr, setLineOffsetStr] = useState("");
  const [spotOffXStr, setSpotOffXStr] = useState("");
  const [spotOffYStr, setSpotOffYStr] = useState("");
  const [overlapStr, setOverlapStr] = useState("");
  const [beforeWaitStr, setBeforeWaitStr] = useState("");
  const [afterWaitStr, setAfterWaitStr] = useState("");
  const [note, setNote] = useState("");

  const supportsReplan = project ? project.supports_region_replan !== false : false;
  const partMeta = project?.manifest.parts[String(rulePartId)];
  const partPureMode = partMeta?.pure_scan_mode || "adaptive";
  const isSpotTarget = targetStrategy === "spot_rect" || targetStrategy === "spot_hex";
  const isLineTarget =
    targetStrategy === "line" || targetStrategy === "spiral_in" || targetStrategy === "spiral_out";
  const willPromote =
    (partPureMode === "full_line" && isSpotTarget) ||
    (partPureMode === "full_spot" && isLineTarget);

  const handleApply = async () => {
    if (!project) return;
    if (!supportsReplan) {
      onLog("ERROR", project.replan_unavailable_reason || "当前工程不支持区域策略重规划");
      return;
    }
    if (!Number.isInteger(layerStart) || !Number.isInteger(layerEnd) || layerStart < 1 || layerStart > layerEnd) {
      onLog("ERROR", `层区间非法：[${layerStart}, ${layerEnd}]`);
      return;
    }
    if (zones.length === 0) {
      onLog("ERROR", "请至少勾选一个作用内部填充区");
      return;
    }
    const isPoly = activeBox.shape === "polygon" && (activeBox.polygon_xy_mm?.length || 0) >= 3;

    const pChk = parseOptionalFinite(powerStr, "目标功率", { min: 0 });
    const sChk = parseOptionalFinite(speedStr, "线扫速度", { positive: true });
    const dChk = parseOptionalFinite(dwellStr, "点熔驻留", { positive: true });
    const loChk = parseOptionalFinite(lineOffsetStr, "线扫道距", { positive: true });
    const sxChk = parseOptionalFinite(spotOffXStr, "点距 X", { positive: true });
    const syChk = parseOptionalFinite(spotOffYStr, "点距 Y", { positive: true });
    const ovChk = parseOptionalFinite(overlapStr, "边界搭接", { min: 0 });
    const bwChk = parseOptionalFinite(beforeWaitStr, "出光前等待", { min: 0 });
    const awChk = parseOptionalFinite(afterWaitStr, "出光后等待", { min: 0 });
    for (const c of [pChk, sChk, dChk, loChk, sxChk, syChk, ovChk, bwChk, awChk]) {
      if (!c.ok) {
        onLog("ERROR", `区域策略参数非法：${c.error}`);
        return;
      }
    }
    if (dChk.ok && dChk.value !== null && dChk.value > 10) {
      onLog("ERROR", "点熔驻留时间不能超过 10 s");
      return;
    }

    onBusyChange(true);
    try {
      const res = await applyProjectRule({
        project_dir: project.project_dir,
        action: "add_region_strategy",
        region_strategy_rule: {
          part_id: rulePartId,
          layer_start: layerStart,
          layer_end: layerEnd,
          xmin_mm: activeBox.xmin_mm,
          xmax_mm: activeBox.xmax_mm,
          ymin_mm: activeBox.ymin_mm,
          ymax_mm: activeBox.ymax_mm,
          polygon_xy_mm: isPoly ? activeBox.polygon_xy_mm : null,
          zones,
          layer_parity: parity,
          target_strategy: targetStrategy,
          angle_mode: angleMode,
          angle_deg: angleDeg,
          direction_mode: directionMode,
          direction_angle_deg: directionAngleDeg,
          reverse_order: reverseOrder,
          power_w: pChk.ok ? pChk.value : null,
          speed_mm_s: sChk.ok ? sChk.value : null,
          dwell_s: dChk.ok ? dChk.value : null,
          line_offset_mm: loChk.ok ? loChk.value : null,
          spot_offset_x_mm: sxChk.ok ? sxChk.value : null,
          spot_offset_y_mm: syChk.ok ? syChk.value : null,
          before_wait_s: bwChk.ok ? bwChk.value : null,
          after_wait_s: awChk.ok ? awChk.value : null,
          overlap_mm: ovChk.ok ? ovChk.value : null,
          note: note.trim(),
        },
      });
      onRulesUpdated(res);
      if (res.applied === false) {
        onLog(
          "ERROR",
          `区域策略重规划预审计未通过（未写入磁盘）：${(res.audit_report?.errors || []).join("; ")}`
        );
      } else {
        onProjectMutated(
          res.audit_report,
          `区域策略重规划完成：更新 ${(res.updated_files || []).length} 个层文件，审计 ${res.audit_report?.passed ? "PASS" : "FAIL"}`,
          res.promoted_parts
        );
      }
      if (res.warnings?.length) res.warnings.forEach((w) => onLog("WARN", w));
    } catch (e) {
      onLog("ERROR", `区域策略重规划失败: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      onBusyChange(false);
    }
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
      {project && !supportsReplan && (
        <div className="badge warn-badge" style={{ whiteSpace: "normal", lineHeight: 1.4 }}>
          {project.replan_unavailable_reason || "当前工程不支持区域策略重规划，请重新编译工程。"}
        </div>
      )}

      <div className="field-row">
        <label>目标填充策略</label>
        <select
          value={targetStrategy}
          onChange={(e) => setTargetStrategy(e.target.value as RegionStrategyTarget)}
        >
          <option value="spot_hex">转为蜂窝点熔 (Spot Hex)</option>
          <option value="spot_rect">转为矩形点熔 (Spot Rect)</option>
          <option value="line">转为平行线扫 (Line Hatch)</option>
          <option value="spiral_in">转为回形线（外→内）</option>
          <option value="spiral_out">转为回形线（内→外）</option>
          <option value="keep">保持原策略（仅调角度/方向/参数）</option>
        </select>
      </div>

      {willPromote && (
        <div className="badge warn-badge" style={{ whiteSpace: "normal", lineHeight: 1.4 }}>
          提示：Part {rulePartId} 当前为 {partPureMode} 模式，应用后将自动切换为混合模式 (adaptive) 以通过协议审计。
        </div>
      )}

      <div className="grid-2">
        <div className="field-row">
          <label>线扫角度模式</label>
          <select value={angleMode} onChange={(e) => setAngleMode(e.target.value as AngleMode)}>
            <option value="inherit">继承默认层角度</option>
            <option value="absolute">固定绝对角度 (°)</option>
            <option value="delta">相对当前层偏角 (°)</option>
          </select>
        </div>
        {angleMode !== "inherit" && (
          <div className="field-row">
            <label>{angleMode === "absolute" ? "绝对角度 (°)" : "相对偏角 (°)"}</label>
            <DraftNumberInput value={angleDeg} fallback={45} onCommit={setAngleDeg} />
          </div>
        )}
      </div>

      <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
        <button className="chip-btn" onClick={() => { setAngleMode("absolute"); setAngleDeg(0); }}>0°</button>
        <button className="chip-btn" onClick={() => { setAngleMode("absolute"); setAngleDeg(45); }}>45°</button>
        <button className="chip-btn" onClick={() => { setAngleMode("absolute"); setAngleDeg(90); }}>90°</button>
        <button className="chip-btn" onClick={() => { setAngleMode("delta"); setAngleDeg(90); }}>+90°正交</button>
      </div>

      <div className="grid-2">
        <div className="field-row">
          <label>线扫方向调整</label>
          <select value={directionMode} onChange={(e) => setDirectionMode(e.target.value as DirectionMode)}>
            <option value="keep">默认优化</option>
            <option value="reverse">逐条反向</option>
            <option value="align_angle">统一单向</option>
            <option value="serpentine">蛇形往返</option>
          </select>
        </div>
        {directionMode === "align_angle" && (
          <div className="field-row">
            <div className="field-label-row">
              <label>方位角 (°)</label>
              <button
                type="button"
                className="chip-btn"
                style={{ padding: "0 4px" }}
                onClick={() => setDirectionAngleDeg((Math.round(gasFlowAngleDeg) + 180) % 360)}
              >
                逆风
              </button>
            </div>
            <DraftNumberInput value={directionAngleDeg} fallback={0} onCommit={setDirectionAngleDeg} />
          </div>
        )}
      </div>

      <label className="check-label">
        <input type="checkbox" checked={reverseOrder} onChange={(e) => setReverseOrder(e.target.checked)} />
        反转框内轨迹执行顺序 (Flip Seq)
      </label>

      <div style={{ display: "flex", flexWrap: "wrap", gap: 6, fontSize: 11 }}>
        <span style={{ color: "var(--text-muted)" }}>作用分区(保护轮廓/支撑):</span>
        {REGION_ZONE_KEYS.map((zk) => (
          <label key={zk} className="check-label">
            <input
              type="checkbox"
              checked={zones.includes(zk)}
              onChange={(e) =>
                setZones((prev) => (e.target.checked ? [...prev, zk] : prev.filter((x) => x !== zk)))
              }
            />
            {ZONE_META[zk].label.split(" ")[0]}
          </label>
        ))}
      </div>

      <details className="details-group">
        <summary>可选工艺参数覆盖（留空继承）</summary>
        <div className="details-body">
          <div className="grid-2">
            <div className="field-row">
              <label>功率 (W)</label>
              <input type="text" placeholder="继承" value={powerStr} onChange={(e) => setPowerStr(e.target.value)} />
            </div>
            <div className="field-row">
              <label>边界搭接 (mm)</label>
              <input type="text" placeholder="继承" value={overlapStr} onChange={(e) => setOverlapStr(e.target.value)} />
            </div>
            <div className="field-row">
              <label>线扫速度 (mm/s)</label>
              <input type="text" placeholder="继承" value={speedStr} onChange={(e) => setSpeedStr(e.target.value)} />
            </div>
            <div className="field-row">
              <label>线扫道距 (mm)</label>
              <input type="text" placeholder="继承" value={lineOffsetStr} onChange={(e) => setLineOffsetStr(e.target.value)} />
            </div>
            <div className="field-row">
              <label>点熔驻留 (s)</label>
              <input type="text" placeholder="如 0.002" value={dwellStr} onChange={(e) => setDwellStr(e.target.value)} />
            </div>
            <div className="field-row">
              <label>点距 X / Y (mm)</label>
              <div style={{ display: "flex", gap: 4 }}>
                <input type="text" placeholder="X" value={spotOffXStr} onChange={(e) => setSpotOffXStr(e.target.value)} />
                <input type="text" placeholder="Y" value={spotOffYStr} onChange={(e) => setSpotOffYStr(e.target.value)} />
              </div>
            </div>
            <div className="field-row">
              <label>出光前等待 (s)</label>
              <input type="text" placeholder="继承" value={beforeWaitStr} onChange={(e) => setBeforeWaitStr(e.target.value)} />
            </div>
            <div className="field-row">
              <label>出光后等待 (s)</label>
              <input type="text" placeholder="继承" value={afterWaitStr} onChange={(e) => setAfterWaitStr(e.target.value)} />
            </div>
          </div>
        </div>
      </details>

      <div className="field-row">
        <label>规则备注</label>
        <input type="text" placeholder="如 局部热节转蜂窝点熔" value={note} onChange={(e) => setNote(e.target.value)} />
      </div>

      <button
        className="btn primary"
        disabled={busy || !project || !supportsReplan}
        onClick={() => void handleApply()}
      >
        增量重规划选中区域并审计
      </button>
    </div>
  );
};
