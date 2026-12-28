/**
 * 空间区域与跨层规则管理页签（区域策略重规划 / 参数与方向覆盖）。
 *
 * 注意：
 *  - `roi` 覆盖规则必须基于真实绘制或编辑的 `roiBox`，避免静默提交合成默认值；
 *  - `vecKind` 选择器对所有匹配方式开放，以便跨层广播时限定“仅线扫”突破 10s 驻留防呆。
 */
import React, { useEffect, useState } from "react";
import { applyProjectRule, fetchProjectRules } from "../../api";
import type {
  AuditReport,
  DirectionMode,
  PickedVectorInfo,
  ProjectOpenResponse,
  RoiBoxLocal,
  RoiDrawTool,
  RulesResponse,
  ZoneKey,
} from "../../types";
import { ZONE_META } from "../../types";
import { ConfirmModal } from "../ConfirmModal";
import { DraftNumberInput } from "../DraftNumberInput";
import { parseOptionalFinite } from "./drawerHelpers";
import { RegionStrategyForm } from "./RegionStrategyForm";
import { RoiShapeEditor } from "./RoiShapeEditor";

const STRATEGY_LABEL: Record<string, string> = {
  keep: "保持原策略",
  line: "线扫",
  spot_rect: "矩形点熔",
  spot_hex: "蜂窝点熔",
  spiral_in: "回形内缩",
  spiral_out: "回形外扩",
};

interface CrossLayerRulesTabProps {
  project: ProjectOpenResponse | null;
  activeLayer: number;
  totalLayers: number;
  defaultPartId: number;
  selectedVectors: PickedVectorInfo[];
  roiBox: RoiBoxLocal | null;
  roiTool: RoiDrawTool;
  selectedVertexIdx: number | null;
  gasFlowAngleDeg?: number;
  busy: boolean;
  onBusyChange: (b: boolean) => void;
  onRoiToolChange: (tool: RoiDrawTool) => void;
  onSelectVertex: (idx: number | null) => void;
  onRoiBoxChange: (roi: RoiBoxLocal) => void;
  onProjectMutated: (
    newAudit: AuditReport | undefined,
    logMsg: string,
    promotedParts?: number[]
  ) => void;
  onLog: (level: "INFO" | "WARN" | "ERROR", msg: string) => void;
}

export const CrossLayerRulesTab: React.FC<CrossLayerRulesTabProps> = ({
  project,
  activeLayer,
  totalLayers,
  defaultPartId,
  selectedVectors,
  roiBox,
  roiTool,
  selectedVertexIdx,
  gasFlowAngleDeg = 0,
  busy,
  onBusyChange,
  onRoiToolChange,
  onSelectVertex,
  onRoiBoxChange,
  onProjectMutated,
  onLog,
}) => {
  const [panelMode, setPanelMode] = useState<"strategy" | "override">("strategy");
  const [ruleKind, setRuleKind] = useState<"roi" | "zone_broadcast" | "vector_id_broadcast">("roi");
  const [rulePartId, setRulePartId] = useState(defaultPartId);
  const [layerStart, setLayerStart] = useState(1);
  const [layerEnd, setLayerEnd] = useState(totalLayers);
  const [parity, setParity] = useState<"all" | "odd" | "even">("all");
  const [vecKind, setVecKind] = useState<"all" | "line" | "spot">("all");
  const [matchMode, setMatchMode] = useState<"midpoint" | "any_endpoint" | "intersects_box">("midpoint");
  const [roiZones, setRoiZones] = useState<ZoneKey[]>([]);
  const [tplZone, setTplZone] = useState<ZoneKey>("downskin");
  const [rulePowerStr, setRulePowerStr] = useState("");
  const [rulePowerScaleStr, setRulePowerScaleStr] = useState("");
  const [ruleSpeedStr, setRuleSpeedStr] = useState("");
  const [ruleSpeedScaleStr, setRuleSpeedScaleStr] = useState("");
  const [ruleBeforeWaitStr, setRuleBeforeWaitStr] = useState("");
  const [ruleAfterWaitStr, setRuleAfterWaitStr] = useState("");
  const [ruleDirMode, setRuleDirMode] = useState<DirectionMode>("keep");
  const [ruleDirAngleDeg, setRuleDirAngleDeg] = useState(0);
  const [ruleReverseOrder, setRuleReverseOrder] = useState(false);
  const [ruleEnabledOpt, setRuleEnabledOpt] = useState<"keep" | "enable" | "disable">("keep");
  const [ruleNote, setRuleNote] = useState("");
  const [rulesHistory, setRulesHistory] = useState<RulesResponse | null>(null);
  const [confirmClearOpen, setConfirmClearOpen] = useState(false);

  useEffect(() => {
    setRulePartId(defaultPartId);
    setLayerStart(1);
    setLayerEnd(totalLayers);
  }, [project?.project_dir]);

  useEffect(() => {
    setLayerStart((prev) => Math.max(1, Math.min(prev, totalLayers)));
    setLayerEnd(totalLayers);
  }, [totalLayers]);

  useEffect(() => {
    if (roiBox) {
      setRulePartId(roiBox.part_id);
      if (panelMode === "override") setRuleKind("roi");
    }
  }, [roiBox]);

  useEffect(() => {
    setRulesHistory(null);
    if (!project) return;
    let cancelled = false;
    void fetchProjectRules(project.project_dir)
      .then((res) => {
        if (!cancelled) setRulesHistory(res);
      })
      .catch((e) => {
        if (!cancelled) {
          onLog("ERROR", `读取规则历史失败: ${e instanceof Error ? e.message : String(e)}`);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [project?.project_dir]);

  const activeBox: RoiBoxLocal = roiBox || {
    part_id: rulePartId,
    layer_num: activeLayer,
    shape: "rect",
    xmin_mm: -2,
    xmax_mm: 2,
    ymin_mm: -2,
    ymax_mm: 2,
  };

  /** 提交参数/方向覆盖规则（ROI 模式或分区/vec_id 跨层广播），预审计失败不刷新磁盘状态。 */
  const handleApplyOverrideRule = async () => {
    if (!project) return;
    const pw = parseOptionalFinite(rulePowerStr, "目标功率", { min: 0 });
    const pws = parseOptionalFinite(rulePowerScaleStr, "功率倍率", { positive: true });
    const sp = parseOptionalFinite(ruleSpeedStr, "目标速度/驻留", { positive: true });
    const sps = parseOptionalFinite(ruleSpeedScaleStr, "速度倍率", { positive: true });
    const rbw = parseOptionalFinite(ruleBeforeWaitStr, "出光前等待", { min: 0 });
    const raw = parseOptionalFinite(ruleAfterWaitStr, "出光后等待", { min: 0 });
    for (const check of [pw, pws, sp, sps, rbw, raw]) {
      if (!check.ok) {
        onLog("ERROR", `跨层规则参数非法：${check.error}`);
        return;
      }
    }
    if (!Number.isInteger(layerStart) || !Number.isInteger(layerEnd) || layerStart < 1 || layerStart > layerEnd) {
      onLog("ERROR", `跨层规则层区间非法：[${layerStart}, ${layerEnd}]`);
      return;
    }
    if (sp.ok && sp.value !== null && sp.value > 10 && vecKind !== "line") {
      onLog("ERROR", "跨层规则被拦截：目标速度/驻留 > 10 且可能作用于点熔轨迹，请限定为仅线扫");
      return;
    }
    const payloadCommon = {
      power_w: pw.ok ? pw.value : null,
      power_scale: pws.ok ? pws.value : null,
      speed_or_dwell: sp.ok ? sp.value : null,
      speed_scale: sps.ok ? sps.value : null,
      before_wait_s: rbw.ok ? rbw.value : null,
      after_wait_s: raw.ok ? raw.value : null,
      direction_mode: ruleDirMode,
      direction_angle_deg: ruleDirAngleDeg,
      reverse_order: ruleReverseOrder,
      enabled: ruleEnabledOpt === "keep" ? null : ruleEnabledOpt === "enable",
      layer_parity: parity,
      vector_kind: vecKind,
      note: ruleNote.trim(),
    };

    onBusyChange(true);
    try {
      let res: RulesResponse;
      if (ruleKind === "roi") {
        if (!roiBox) {
          onLog("WARN", "请先在视口框选/绘制 ROI 区域或手动输入坐标，再应用 ROI 跨层规则");
          onBusyChange(false);
          return;
        }
        const isPoly = roiBox.shape === "polygon" && (roiBox.polygon_xy_mm?.length || 0) >= 3;
        res = await applyProjectRule({
          project_dir: project.project_dir,
          action: "add_roi",
          roi_rule: {
            ...payloadCommon,
            part_id: rulePartId,
            layer_start: layerStart,
            layer_end: layerEnd,
            xmin_mm: roiBox.xmin_mm,
            xmax_mm: roiBox.xmax_mm,
            ymin_mm: roiBox.ymin_mm,
            ymax_mm: roiBox.ymax_mm,
            polygon_xy_mm: isPoly ? roiBox.polygon_xy_mm : null,
            zones: roiZones,
            match_mode: matchMode,
          },
        });
      } else {
        if (ruleKind === "vector_id_broadcast" && selectedVectors.length === 0) {
          onLog("WARN", "请先在视口选中参考轨迹 vec_id，再按 vec_id 跨层广播");
          onBusyChange(false);
          return;
        }
        res = await applyProjectRule({
          project_dir: project.project_dir,
          action: "add_template",
          template_rule: {
            ...payloadCommon,
            part_id: rulePartId,
            source_layer: activeLayer,
            target_layer_start: layerStart,
            target_layer_end: layerEnd,
            match_by: ruleKind === "zone_broadcast" ? "zone" : "vec_id",
            match_vec_ids: ruleKind === "vector_id_broadcast" ? selectedVectors.map((v) => v.vec_id) : [],
            match_zone: ruleKind === "zone_broadcast" ? tplZone : null,
            bbox_mm: null,
          },
        });
      }
      setRulesHistory(res);
      if (res.applied === false) {
        onLog(
          "ERROR",
          `跨层规则预审计未通过（未写入磁盘）：${(res.audit_report?.errors || []).join("; ")}`
        );
      } else {
        setRuleDirMode("keep");
        setRuleReverseOrder(false);
        onProjectMutated(
          res.audit_report,
          `跨层规则已命中 ${res.total_hits ?? 0} 条轨迹（更新 ${(res.updated_files || []).length} 个层文件），审计 ${res.audit_report?.passed ? "PASS" : "FAIL"}`
        );
      }
      if (res.warnings?.length) res.warnings.forEach((w) => onLog("WARN", w));
    } catch (e) {
      onLog("ERROR", `应用跨层规则失败: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      onBusyChange(false);
    }
  };

  const handleRemoveRule = async (kind: "roi" | "template" | "region_strategy", index: number) => {
    if (!project) return;
    onBusyChange(true);
    try {
      const res = await applyProjectRule({
        project_dir: project.project_dir,
        action: "remove_rule",
        remove_kind: kind,
        remove_index: index,
      });
      setRulesHistory(res);
      if (res.applied === false) {
        onLog(
          "ERROR",
          `删除规则预审计未通过（未写入磁盘）：${(res.audit_report?.errors || []).join("; ")}`
        );
      } else if (kind === "region_strategy") {
        onProjectMutated(
          res.audit_report,
          `已删除区域策略规则 #${index + 1} 并还原 ${(res.updated_files || []).length} 个层文件`,
          res.promoted_parts
        );
      } else {
        onLog("INFO", `已从记录移除 ${kind} 规则 #${index + 1}`);
      }
      if (res.warnings?.length) res.warnings.forEach((w) => onLog("WARN", w));
    } catch (e) {
      onLog("ERROR", `删除规则失败: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      onBusyChange(false);
    }
  };

  const handleClearRules = async (restoreLayers: boolean) => {
    if (!project) return;
    onBusyChange(true);
    try {
      const res = await applyProjectRule({
        project_dir: project.project_dir,
        action: "clear",
        restore_layers: restoreLayers,
      });
      setRulesHistory(res);
      if (res.applied === false) {
        onLog(
          "ERROR",
          `清空规则预审计未通过（未写入磁盘）：${(res.audit_report?.errors || []).join("; ")}`
        );
      } else if (restoreLayers && (res.updated_files?.length || 0) > 0) {
        onProjectMutated(
          res.audit_report,
          `已清空规则并还原 ${res.updated_files!.length} 个重规划层文件`
        );
      } else {
        onLog("INFO", `已清空规则历史文件: ${res.rules_path}`);
      }
    } catch (e) {
      onLog("ERROR", `清空规则历史失败: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      onBusyChange(false);
    }
  };

  const regionRules = rulesHistory?.ruleset.region_strategy_rules || [];
  const roiRules = rulesHistory?.ruleset.roi_rules || [];
  const tplRules = rulesHistory?.ruleset.template_rules || [];
  const totalRuleCount = regionRules.length + roiRules.length + tplRules.length;

  return (
    <>
      <div className="card">
        <div className="card-title">
          <span>空间区域与跨层规则</span>
          <div style={{ display: "flex", gap: 4 }}>
            <button
              className={`btn ${roiTool === "rect" ? "primary" : ""}`}
              style={{ padding: "2px 6px", fontSize: 11 }}
              onClick={() => onRoiToolChange(roiTool === "rect" ? "none" : "rect")}
            >
              {roiTool === "rect" ? "取消矩形" : "矩形框选"}
            </button>
            <button
              className={`btn ${roiTool === "polygon" ? "primary" : ""}`}
              style={{ padding: "2px 6px", fontSize: 11 }}
              onClick={() => onRoiToolChange(roiTool === "polygon" ? "none" : "polygon")}
            >
              {roiTool === "polygon" ? "取消折线" : "多点折线"}
            </button>
          </div>
        </div>

        <div className="seg-btn">
          <button
            style={{ flex: 1 }}
            className={panelMode === "strategy" ? "active" : ""}
            onClick={() => setPanelMode("strategy")}
          >
            区域策略重规划
          </button>
          <button
            style={{ flex: 1 }}
            className={panelMode === "override" ? "active" : ""}
            onClick={() => setPanelMode("override")}
          >
            参数/方向覆盖
          </button>
        </div>

        <div className="grid-3">
          <div className="field-row">
            <label>目标零件</label>
            <DraftNumberInput value={rulePartId} fallback={1} min={1} integer onCommit={setRulePartId} />
          </div>
          <div className="field-row">
            <label>起始层</label>
            <DraftNumberInput value={layerStart} fallback={1} min={1} max={totalLayers} integer onCommit={setLayerStart} />
          </div>
          <div className="field-row">
            <label>终止层</label>
            <DraftNumberInput value={layerEnd} fallback={totalLayers} min={1} max={totalLayers} integer onCommit={setLayerEnd} />
          </div>
        </div>

        <div className="field-row">
          <label>层奇偶过滤</label>
          <select value={parity} onChange={(e) => setParity(e.target.value as "all" | "odd" | "even")}>
            <option value="all">全部层</option>
            <option value="odd">仅奇数层</option>
            <option value="even">仅偶数层</option>
          </select>
        </div>

        {(panelMode === "strategy" || ruleKind === "roi") && (
          <RoiShapeEditor
            roi={activeBox}
            selectedVertexIdx={selectedVertexIdx}
            onSelectVertex={onSelectVertex}
            onChange={onRoiBoxChange}
          />
        )}

        {panelMode === "strategy" ? (
          <RegionStrategyForm
            project={project}
            rulePartId={rulePartId}
            layerStart={layerStart}
            layerEnd={layerEnd}
            parity={parity}
            activeBox={activeBox}
            gasFlowAngleDeg={gasFlowAngleDeg}
            busy={busy}
            onBusyChange={onBusyChange}
            onRulesUpdated={setRulesHistory}
            onProjectMutated={onProjectMutated}
            onLog={onLog}
          />
        ) : (
          <>
            <div className="grid-2">
              <div className="field-row">
                <label>匹配方式</label>
                <select
                  value={ruleKind}
                  onChange={(e) => setRuleKind(e.target.value as "roi" | "zone_broadcast" | "vector_id_broadcast")}
                >
                  <option value="roi">按 2D 矩形/多点折线区域 (ROI)</option>
                  <option value="zone_broadcast">按特征分区批量应用</option>
                  <option value="vector_id_broadcast">按选中轨迹编号批量应用</option>
                </select>
              </div>
              <div className="field-row">
                <label>向量类型</label>
                <select value={vecKind} onChange={(e) => setVecKind(e.target.value as "all" | "line" | "spot")}>
                  <option value="all">全部轨迹</option>
                  <option value="line">仅线扫</option>
                  <option value="spot">仅点熔</option>
                </select>
              </div>
            </div>

            {ruleKind === "roi" && (
              <>
                <div className="field-row">
                  <label>区域判定</label>
                  <select
                    value={matchMode}
                    onChange={(e) => setMatchMode(e.target.value as "midpoint" | "any_endpoint" | "intersects_box")}
                  >
                    <option value="midpoint">中点在区内</option>
                    <option value="any_endpoint">任一端点在区内</option>
                    <option value="intersects_box">线段与区相交</option>
                  </select>
                </div>
                <div style={{ display: "flex", flexWrap: "wrap", gap: 6, fontSize: 11 }}>
                  {(Object.keys(ZONE_META) as ZoneKey[]).map((zk) => (
                    <label key={zk} className="check-label">
                      <input
                        type="checkbox"
                        checked={roiZones.includes(zk)}
                        onChange={(e) =>
                          setRoiZones((prev) => (e.target.checked ? [...prev, zk] : prev.filter((x) => x !== zk)))
                        }
                      />
                      {ZONE_META[zk].label.split(" ")[0]}
                    </label>
                  ))}
                </div>
              </>
            )}

            {ruleKind === "zone_broadcast" && (
              <div className="field-row">
                <label>目标特征分区</label>
                <select value={tplZone} onChange={(e) => setTplZone(e.target.value as ZoneKey)}>
                  {(Object.keys(ZONE_META) as ZoneKey[]).map((z) => (
                    <option key={z} value={z}>{ZONE_META[z].label}</option>
                  ))}
                </select>
              </div>
            )}

            {ruleKind === "vector_id_broadcast" && (
              <div style={{ fontSize: 11, color: "var(--text-muted)" }}>
                将应用至以下选中 <code>vec_id</code>:{" "}
                {selectedVectors.slice(0, 12).map((v) => `#${v.vec_id}`).join(", ")}
                {selectedVectors.length > 12 ? ` ... 等 ${selectedVectors.length} 条` : ""}
              </div>
            )}

            <div className="grid-2">
              <div className="field-row">
                <label>目标功率 (W, 留空跳过)</label>
                <input type="text" placeholder="如 115" value={rulePowerStr} onChange={(e) => setRulePowerStr(e.target.value)} />
              </div>
              <div className="field-row">
                <label>功率倍率 × (留空跳过)</label>
                <input type="text" placeholder="如 1.1" value={rulePowerScaleStr} onChange={(e) => setRulePowerScaleStr(e.target.value)} />
              </div>
              <div className="field-row">
                <label>目标速度/驻留 (留空跳过)</label>
                <input type="text" placeholder="如 550" value={ruleSpeedStr} onChange={(e) => setRuleSpeedStr(e.target.value)} />
              </div>
              <div className="field-row">
                <label>速度倍率 × (留空跳过)</label>
                <input type="text" placeholder="如 0.9" value={ruleSpeedScaleStr} onChange={(e) => setRuleSpeedScaleStr(e.target.value)} />
              </div>
              <div className="field-row">
                <label>出光前等待 (s)</label>
                <input type="text" placeholder="保持" value={ruleBeforeWaitStr} onChange={(e) => setRuleBeforeWaitStr(e.target.value)} />
              </div>
              <div className="field-row">
                <label>出光后等待 (s)</label>
                <input type="text" placeholder="保持" value={ruleAfterWaitStr} onChange={(e) => setRuleAfterWaitStr(e.target.value)} />
              </div>
            </div>

            <div className="grid-2">
              <div className="field-row">
                <label>启用开关</label>
                <select value={ruleEnabledOpt} onChange={(e) => setRuleEnabledOpt(e.target.value as "keep" | "enable" | "disable")}>
                  <option value="keep">保持不变</option>
                  <option value="enable">全部启用</option>
                  <option value="disable">全部禁用</option>
                </select>
              </div>
              <div className="field-row">
                <label>线扫方向调整</label>
                <select value={ruleDirMode} onChange={(e) => setRuleDirMode(e.target.value as DirectionMode)}>
                  <option value="keep">保持不变</option>
                  <option value="reverse">逐条反向</option>
                  <option value="align_angle">统一单向</option>
                  <option value="serpentine">蛇形往返</option>
                </select>
              </div>
            </div>

            <div className="grid-2" style={{ alignItems: "end" }}>
              {ruleDirMode === "align_angle" ? (
                <div className="field-row">
                  <div className="field-label-row">
                    <label>方位角 (°)</label>
                    <button
                      type="button"
                      className="chip-btn"
                      style={{ padding: "0 4px" }}
                      onClick={() => setRuleDirAngleDeg((Math.round(gasFlowAngleDeg) + 180) % 360)}
                    >
                      逆风
                    </button>
                  </div>
                  <DraftNumberInput value={ruleDirAngleDeg} fallback={0} onCommit={setRuleDirAngleDeg} />
                </div>
              ) : (
                <div />
              )}
              <label className="check-label" style={{ paddingBottom: 6 }}>
                <input type="checkbox" checked={ruleReverseOrder} onChange={(e) => setRuleReverseOrder(e.target.checked)} />
                反转执行顺序
              </label>
            </div>

            <div className="field-row">
              <label>规则备注</label>
              <input type="text" placeholder="如 悬垂微区降功" value={ruleNote} onChange={(e) => setRuleNote(e.target.value)} />
            </div>

            <button className="btn primary" disabled={busy || !project} onClick={() => void handleApplyOverrideRule()}>
              应用跨层参数/方向规则并校验
            </button>
          </>
        )}
      </div>

      {rulesHistory && (
        <div className="card">
          <div className="card-title">
            <span title="override_rules.json">已应用规则记录 ({totalRuleCount} 条)</span>
            <button
              className="btn"
              disabled={busy || totalRuleCount === 0}
              style={{ padding: "2px 6px", fontSize: 11 }}
              onClick={() => setConfirmClearOpen(true)}
            >
              清空规则
            </button>
          </div>
          {regionRules.map((r, i) => (
            <div key={`reg-${i}`} className="rule-history-row">
              <span>
                [策略 #{i + 1}] P{r.part_id} L{r.layer_start}-{r.layer_end}{" "}
                {r.polygon_xy_mm?.length ? `${r.polygon_xy_mm.length}边形` : `[${r.xmin_mm},${r.xmax_mm}]`} →{" "}
                {STRATEGY_LABEL[r.target_strategy] || r.target_strategy}
                {r.angle_mode === "absolute" ? ` ${r.angle_deg}°` : r.angle_mode === "delta" ? ` Δ${r.angle_deg}°` : ""}
                {r.direction_mode !== "keep" ? ` ${r.direction_mode}` : ""}
                {r.reverse_order ? " 逆序" : ""}
                {r.note ? ` (${r.note})` : ""}
              </span>
              <button className="btn" disabled={busy} style={{ padding: "1px 5px", fontSize: 10 }} onClick={() => void handleRemoveRule("region_strategy", i)}>
                删除还原
              </button>
            </div>
          ))}
          {roiRules.map((r, i) => (
            <div key={`roi-${i}`} className="rule-history-row">
              <span>
                [ROI #{i + 1}] P{r.part_id} L{r.layer_start}-{r.layer_end}{" "}
                {r.polygon_xy_mm?.length ? `${r.polygon_xy_mm.length}边形` : `[${r.xmin_mm},${r.xmax_mm}]×[${r.ymin_mm},${r.ymax_mm}]`}
                {r.power_w !== null ? ` P=${r.power_w}W` : ""}
                {r.direction_mode && r.direction_mode !== "keep" ? ` ${r.direction_mode}` : ""}
                {r.reverse_order ? " 逆序" : ""}
                {r.note ? ` (${r.note})` : ""}
              </span>
              <button className="btn" disabled={busy} style={{ padding: "1px 5px", fontSize: 10 }} onClick={() => void handleRemoveRule("roi", i)}>
                移除
              </button>
            </div>
          ))}
          {tplRules.map((r, i) => (
            <div key={`tpl-${i}`} className="rule-history-row">
              <span>
                [TPL #{i + 1}] P{r.part_id} L{r.target_layer_start}-{r.target_layer_end} {r.match_by}=
                {r.match_zone || r.match_vec_ids.length}
              </span>
              <button className="btn" disabled={busy} style={{ padding: "1px 5px", fontSize: 10 }} onClick={() => void handleRemoveRule("template", i)}>
                移除
              </button>
            </div>
          ))}
        </div>
      )}

      <ConfirmModal
        open={confirmClearOpen}
        title="清空规则记录"
        message={
          regionRules.length > 0
            ? "检测到存在区域策略重规划规则：点击确认将清空 override_rules.json 并增量还原受策略规则影响的层文件（参数/方向覆盖规则仅从记录移除）。确定继续吗？"
            : "此操作仅清空 override_rules.json 规则历史记录，不会回滚磁盘上已改写的参数/方向覆盖层。确定继续吗？"
        }
        confirmLabel={regionRules.length > 0 ? "清空并还原重规划层" : "仅清空规则记录"}
        danger
        onCancel={() => setConfirmClearOpen(false)}
        onConfirm={() => {
          setConfirmClearOpen(false);
          void handleClearRules(regionRules.length > 0);
        }}
      />
    </>
  );
};
