import React, { useEffect, useState } from "react";
import {
  applyProjectRule,
  editLayerVectors,
  evaluateProjectMetrics,
  fetchProjectRules,
  startBenchmarkJob,
} from "../api";
import type {
  AuditReport,
  EditMode,
  LayerQueryResponse,
  PickedVectorInfo,
  ProjectOpenResponse,
  RoiBoxLocal,
  RulesResponse,
  SchemeMetrics,
  ZoneKey,
} from "../types";
import { ZONE_META } from "../types";
import { ConfirmModal } from "./ConfirmModal";
import { DraftNumberInput } from "./DraftNumberInput";
import { IconClose } from "./Icons";

export type RightDrawerTab = "edit" | "rules" | "eval";

function parseOptionalFinite(
  raw: string,
  label: string,
  opts?: { min?: number; positive?: boolean }
): { ok: true; value: number | null } | { ok: false; error: string } {
  const trimmed = raw.trim();
  if (trimmed === "") return { ok: true, value: null };
  const n = Number(trimmed);
  if (!Number.isFinite(n)) return { ok: false, error: `${label} 必须是合法数字` };
  if (opts?.positive && n <= 0) return { ok: false, error: `${label} 必须大于 0` };
  if (opts?.min !== undefined && n < opts.min) return { ok: false, error: `${label} 不能小于 ${opts.min}` };
  return { ok: true, value: n };
}

interface RightWorkbenchDrawerProps {
  project: ProjectOpenResponse | null;
  activeLayer: number;
  partFilter: number | "all";
  layerData: LayerQueryResponse | null;
  selectedVectors: PickedVectorInfo[];
  roiBox: RoiBoxLocal | null;
  roiToolActive: boolean;
  includeDisabled: boolean;
  csvPath: string;
  activeTab: RightDrawerTab;
  benchmarkRecords: SchemeMetrics[];
  benchmarkRunning: boolean;
  onTabChange: (tab: RightDrawerTab) => void;
  onClose: () => void;
  onToggleIncludeDisabled: (v: boolean) => void;
  onQuickSelectVectors: (vecs: PickedVectorInfo[]) => void;
  onToggleRoiTool: () => void;
  onRoiBoxChange: (roi: RoiBoxLocal) => void;
  onProjectMutated: (newAudit: AuditReport | undefined, logMsg: string) => void;
  onBenchmarkStarted: (jobId: string) => void;
  onLog: (level: "INFO" | "WARN" | "ERROR", msg: string) => void;
}

export const RightWorkbenchDrawer: React.FC<RightWorkbenchDrawerProps> = ({
  project,
  activeLayer,
  partFilter,
  layerData,
  selectedVectors,
  roiBox,
  roiToolActive,
  includeDisabled,
  csvPath,
  activeTab,
  benchmarkRecords,
  benchmarkRunning,
  onTabChange,
  onClose,
  onToggleIncludeDisabled,
  onQuickSelectVectors,
  onToggleRoiTool,
  onRoiBoxChange,
  onProjectMutated,
  onBenchmarkStarted,
  onLog,
}) => {
  const [busy, setBusy] = useState(false);

  // 单层批量改参状态
  const [powerMode, setPowerMode] = useState<EditMode>("keep");
  const [powerVal, setPowerVal] = useState(110);
  const [powerEndVal, setPowerEndVal] = useState(140);
  const [speedMode, setSpeedMode] = useState<EditMode>("keep");
  const [speedVal, setSpeedVal] = useState(600);
  const [speedEndVal, setSpeedEndVal] = useState(800);
  const [beforeWaitStr, setBeforeWaitStr] = useState("");
  const [afterWaitStr, setAfterWaitStr] = useState("");
  const [reverseDir, setReverseDir] = useState(false);
  const [enabledOpt, setEnabledOpt] = useState<"keep" | "enable" | "disable">("keep");
  const [shortThreshMm, setShortThreshMm] = useState(0.4);
  const [quickZone, setQuickZone] = useState<ZoneKey>("contour");

  // 跨层规则状态
  const totalLayers = Math.max(1, project?.manifest.total_layers || 1);
  const defaultPartId =
    selectedVectors[0]?.part_id ||
    roiBox?.part_id ||
    (partFilter === "all" ? Number(Object.keys(project?.manifest.parts || { 1: {} })[0] || 1) : partFilter);

  const [ruleKind, setRuleKind] = useState<"roi" | "tpl_zone" | "tpl_vecid">("roi");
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
  const [ruleReverseDir, setRuleReverseDir] = useState(false);
  const [ruleEnabledOpt, setRuleEnabledOpt] = useState<"keep" | "enable" | "disable">("keep");
  const [ruleNote, setRuleNote] = useState("");
  const [rulesHistory, setRulesHistory] = useState<RulesResponse | null>(null);

  // 五维评估与消融对比状态
  const [metrics, setMetrics] = useState<SchemeMetrics | null>(null);
  const [benchSource, setBenchSource] = useState<"archetypes" | "csv">("archetypes");
  const [confirmClearOpen, setConfirmClearOpen] = useState(false);

  useEffect(() => {
    setRulePartId(defaultPartId);
    setLayerEnd(totalLayers);
    setMetrics(null);
  }, [project?.project_dir, totalLayers]);

  useEffect(() => {
    if (roiBox) {
      setRulePartId(roiBox.part_id);
      setRuleKind("roi");
    }
  }, [roiBox]);

  useEffect(() => {
    if (!project) {
      setRulesHistory(null);
      return;
    }
    void fetchProjectRules(project.project_dir)
      .then(setRulesHistory)
      .catch(() => undefined);
  }, [project?.project_dir]);

  const targetPartId = selectedVectors[0]?.part_id || defaultPartId;
  const targetLayer = selectedVectors[0]?.layer_num || activeLayer;

  const currentLayerEntries = (): PickedVectorInfo[] => {
    if (!layerData) return [];
    const out: PickedVectorInfo[] = [];
    for (const sl of layerData.slices) {
      if (sl.layer_num !== activeLayer) continue;
      if (partFilter !== "all" && sl.part_id !== partFilter) continue;
      for (let i = 0; i < sl.count; i++) {
        const cb = i * 4;
        const mb = i * 6;
        const x1 = sl.coords[cb];
        const y1 = sl.coords[cb + 1];
        const x2 = sl.coords[cb + 2];
        const y2 = sl.coords[cb + 3];
        const fl = sl.flags ? sl.flags[i] : 1;
        out.push({
          part_id: sl.part_id,
          layer_num: sl.layer_num,
          z_mm: sl.z_mm,
          vec_id: sl.meta[mb],
          exec_order: sl.meta[mb + 1],
          zone: layerData.zone_labels[sl.meta[mb + 2]] || "core",
          is_spot: sl.meta[mb + 3] === 1,
          enabled: (fl & 1) !== 0,
          reverse_dir: (fl & 2) !== 0,
          island_id: sl.meta[mb + 4],
          round_id: sl.meta[mb + 5],
          x1,
          y1,
          x2,
          y2,
          gx1: x1 + sl.cx_mm,
          gy1: y1 + sl.cy_mm,
          gx2: x2 + sl.cx_mm,
          gy2: y2 + sl.cy_mm,
          length_mm: sl.meta[mb + 3] === 1 ? 0 : Math.hypot(x2 - x1, y2 - y1),
          power_w: sl.params[cb],
          speed_or_dwell: sl.params[cb + 1],
          before_wait_s: sl.params[cb + 2],
          after_wait_s: sl.params[cb + 3],
        });
      }
    }
    return out;
  };

  const selectByFilter = (mode: "all" | "zone" | "short" | "clear") => {
    if (mode === "clear") {
      onQuickSelectVectors([]);
      return;
    }
    const items = currentLayerEntries();
    if (items.length === 0) return;
    const pid = partFilter === "all" ? items[0].part_id : partFilter;
    const samePart = items.filter((it) => it.part_id === pid);
    if (mode === "all") onQuickSelectVectors(samePart);
    else if (mode === "zone") onQuickSelectVectors(samePart.filter((it) => it.zone === quickZone));
    else if (mode === "short") onQuickSelectVectors(samePart.filter((it) => !it.is_spot && it.length_mm <= shortThreshMm));
  };

  const handlePowerModeChange = (nextMode: EditMode) => {
    setPowerMode(nextMode);
    if (nextMode === "scale") setPowerVal(1.0);
    else if (nextMode === "set") setPowerVal(110);
    else if (nextMode === "ramp") {
      setPowerVal(100);
      setPowerEndVal(140);
    }
  };

  const handleSpeedModeChange = (nextMode: EditMode) => {
    setSpeedMode(nextMode);
    const allSpots = selectedVectors.length > 0 && selectedVectors.every((v) => v.is_spot);
    if (nextMode === "scale") setSpeedVal(1.0);
    else if (nextMode === "set") setSpeedVal(allSpots ? 0.002 : 600);
    else if (nextMode === "ramp") {
      setSpeedVal(allSpots ? 0.001 : 500);
      setSpeedEndVal(allSpots ? 0.003 : 800);
    }
  };

  const handleSaveLayerEdit = async () => {
    if (!project || selectedVectors.length === 0) return;
    if (powerMode !== "keep" && (!Number.isFinite(powerVal) || powerVal < 0)) {
      onLog("ERROR", "批量改参被拦截：功率目标值/倍率必须为非负有限数值");
      return;
    }
    if (powerMode === "ramp" && (!Number.isFinite(powerEndVal) || powerEndVal < 0)) {
      onLog("ERROR", "批量改参被拦截：终止功率必须为非负有限数值");
      return;
    }
    if (speedMode !== "keep" && (!Number.isFinite(speedVal) || speedVal <= 0)) {
      onLog("ERROR", "批量改参被拦截：速度/驻留目标值或倍率必须大于 0");
      return;
    }
    if (speedMode === "ramp" && (!Number.isFinite(speedEndVal) || speedEndVal <= 0)) {
      onLog("ERROR", "批量改参被拦截：终止速度/驻留必须大于 0");
      return;
    }
    const bw = parseOptionalFinite(beforeWaitStr, "出光前等待", { min: 0 });
    if (!bw.ok) {
      onLog("ERROR", `批量改参被拦截：${bw.error}`);
      return;
    }
    const aw = parseOptionalFinite(afterWaitStr, "出光后等待", { min: 0 });
    if (!aw.ok) {
      onLog("ERROR", `批量改参被拦截：${aw.error}`);
      return;
    }

    setBusy(true);
    try {
      const res = await editLayerVectors({
        project_dir: project.project_dir,
        part_id: targetPartId,
        layer_num: targetLayer,
        vec_ids: selectedVectors.map((v) => v.vec_id),
        power_mode: powerMode,
        power_val: powerVal,
        power_end_val: powerEndVal,
        speed_mode: speedMode,
        speed_val: speedVal,
        speed_end_val: speedEndVal,
        before_wait_s: bw.value,
        after_wait_s: aw.value,
        reverse_dir: reverseDir,
        enabled: enabledOpt === "keep" ? null : enabledOpt === "enable",
      });
      onProjectMutated(
        res.audit_report,
        `已改写 Part ${targetPartId} Layer ${targetLayer} 共 ${res.edited_count} 条轨迹 -> 审计 ${res.audit_report.passed ? "PASS" : "FAIL"}`
      );
    } catch (e) {
      onLog("ERROR", `批量改参失败: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setBusy(false);
    }
  };

  const handleApplyCrossLayerRule = async () => {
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
    const payloadCommon = {
      power_w: pw.ok ? pw.value : null,
      power_scale: pws.ok ? pws.value : null,
      speed_or_dwell: sp.ok ? sp.value : null,
      speed_scale: sps.ok ? sps.value : null,
      before_wait_s: rbw.ok ? rbw.value : null,
      after_wait_s: raw.ok ? raw.value : null,
      reverse_dir: ruleReverseDir,
      enabled: ruleEnabledOpt === "keep" ? null : ruleEnabledOpt === "enable",
      layer_parity: parity,
      vector_kind: vecKind,
      note: ruleNote.trim(),
    };

    setBusy(true);
    try {
      let res: RulesResponse;
      if (ruleKind === "roi") {
        const box = roiBox || { part_id: rulePartId, layer_num: activeLayer, xmin_mm: -2, xmax_mm: 2, ymin_mm: -2, ymax_mm: 2 };
        res = await applyProjectRule({
          project_dir: project.project_dir,
          action: "add_roi",
          roi_rule: {
            ...payloadCommon,
            part_id: rulePartId,
            layer_start: layerStart,
            layer_end: layerEnd,
            xmin_mm: box.xmin_mm,
            xmax_mm: box.xmax_mm,
            ymin_mm: box.ymin_mm,
            ymax_mm: box.ymax_mm,
            zones: roiZones,
            match_mode: matchMode,
          },
        });
      } else {
        if (ruleKind === "tpl_vecid" && selectedVectors.length === 0) {
          onLog("WARN", "请先在视口选中参考轨迹 vec_id，再按 vec_id 跨层广播");
          setBusy(false);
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
            match_by: ruleKind === "tpl_zone" ? "zone" : "vec_id",
            match_vec_ids: ruleKind === "tpl_vecid" ? selectedVectors.map((v) => v.vec_id) : [],
            match_zone: ruleKind === "tpl_zone" ? tplZone : null,
            bbox_mm: null,
          },
        });
      }
      setRulesHistory(res);
      onProjectMutated(
        res.audit_report,
        `跨层规则已命中 ${res.total_hits ?? 0} 条轨迹（更新 ${(res.updated_files || []).length} 个层文件），审计 ${res.audit_report?.passed ? "PASS" : "FAIL"}`
      );
      if (res.warnings && res.warnings.length > 0) {
        res.warnings.forEach((w) => onLog("WARN", w));
      }
    } catch (e) {
      onLog("ERROR", `应用跨层规则失败: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setBusy(false);
    }
  };

  const handleClearRules = async () => {
    if (!project) return;
    setBusy(true);
    try {
      const res = await applyProjectRule({ project_dir: project.project_dir, action: "clear" });
      setRulesHistory(res);
      onLog("INFO", `已清空规则历史文件: ${res.rules_path}`);
    } catch (e) {
      onLog("ERROR", `清空规则历史失败: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setBusy(false);
    }
  };

  const handleEvaluateMetrics = async () => {
    if (!project) return;
    setBusy(true);
    try {
      const res = await evaluateProjectMetrics(project.project_dir);
      setMetrics(res.metrics);
      onLog("INFO", `五维评测完成: 总轨迹 ${res.metrics.total_vectors}, 空跳 ${res.metrics.total_jump_mm.toFixed(1)} mm (${res.metrics.jump_ratio_pct.toFixed(1)}%), 能量CV ${res.metrics.energy_cv_pct.toFixed(2)}%`);
    } catch (e) {
      onLog("ERROR", `五维评测失败: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setBusy(false);
    }
  };

  const handleRunBenchmark = async () => {
    setBusy(true);
    try {
      const res = await startBenchmarkJob({
        output_dir: "output/benchmark_web",
        csv_path: benchSource === "csv" ? csvPath : undefined,
      });
      onBenchmarkStarted(res.job_id);
    } catch (e) {
      onLog("ERROR", `启动消融评测失败: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setBusy(false);
    }
  };

  const activeBox = roiBox || { part_id: rulePartId, layer_num: activeLayer, xmin_mm: -2, xmax_mm: 2, ymin_mm: -2, ymax_mm: 2 };

  return (
    <aside className="right-drawer">
      <div
        style={{
          padding: "8px 10px",
          borderBottom: "1px solid var(--border)",
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          gap: 6,
        }}
      >
        <div className="seg-btn" style={{ flex: 1 }}>
          <button style={{ flex: 1 }} className={activeTab === "edit" ? "active" : ""} onClick={() => onTabChange("edit")}>
            精调 ({selectedVectors.length})
          </button>
          <button style={{ flex: 1 }} className={activeTab === "rules" ? "active" : ""} onClick={() => onTabChange("rules")}>
            跨层规则
          </button>
          <button style={{ flex: 1 }} className={activeTab === "eval" ? "active" : ""} onClick={() => onTabChange("eval")}>
            五维评估
          </button>
        </div>
        <button className="btn icon-btn" onClick={onClose} aria-label="关闭抽屉">
          <IconClose size={14} />
        </button>
      </div>

      <div className="right-scroll">
        {activeTab === "edit" && (
          <>
            <div className="card">
              <div className="card-title">
                <span>选中范围 (P{targetPartId} / L{targetLayer})</span>
                <span className="badge">{selectedVectors.length} 条</span>
              </div>
              <div className="grid-2">
                <button className="btn" onClick={() => selectByFilter("all")}>全选当前层</button>
                <button className="btn" onClick={() => selectByFilter("clear")}>清空选择</button>
              </div>
              <div className="input-group">
                <select value={quickZone} onChange={(e) => setQuickZone(e.target.value as ZoneKey)}>
                  {(Object.keys(ZONE_META) as ZoneKey[]).map((z) => (
                    <option key={z} value={z}>{ZONE_META[z].label}</option>
                  ))}
                </select>
                <button className="btn" style={{ whiteSpace: "nowrap" }} onClick={() => selectByFilter("zone")}>
                  按分区选
                </button>
              </div>
              <div className="input-group">
                <DraftNumberInput
                  value={shortThreshMm}
                  fallback={0.4}
                  min={0.01}
                  onCommit={setShortThreshMm}
                />
                <button className="btn" style={{ whiteSpace: "nowrap" }} onClick={() => selectByFilter("short")}>
                  选短线 ≤ mm
                </button>
              </div>
              <label className="check-label">
                <input
                  type="checkbox"
                  checked={includeDisabled}
                  onChange={(e) => onToggleIncludeDisabled(e.target.checked)}
                />
                显示已禁用轨迹 (enabled=0)
              </label>
            </div>

            <div className="card">
              <div className="card-title"><span>批量参量改写与回编</span></div>
              <div className="grid-2">
                <div className="field-row">
                  <label>功率模式</label>
                  <select value={powerMode} onChange={(e) => handlePowerModeChange(e.target.value as EditMode)}>
                    <option value="keep">keep (保持)</option>
                    <option value="set">set (设值 W)</option>
                    <option value="scale">scale (倍率 ×)</option>
                    <option value="ramp">ramp (首尾渐变)</option>
                  </select>
                </div>
                {powerMode !== "keep" && (
                  <div className="field-row">
                    <label>{powerMode === "scale" ? "功率倍率 ×" : powerMode === "ramp" ? "起始功率 (W)" : "目标功率 (W)"}</label>
                    <DraftNumberInput
                      syncKey={`p-${powerMode}`}
                      value={powerVal}
                      fallback={powerMode === "scale" ? 1 : 110}
                      min={0}
                      onCommit={setPowerVal}
                    />
                  </div>
                )}
                {powerMode === "ramp" && (
                  <div className="field-row">
                    <label>终止功率 (W)</label>
                    <DraftNumberInput
                      syncKey={`pe-${powerMode}`}
                      value={powerEndVal}
                      fallback={140}
                      min={0}
                      onCommit={setPowerEndVal}
                    />
                  </div>
                )}
              </div>

              <div className="grid-2">
                <div className="field-row">
                  <label>速度 / 驻留模式</label>
                  <select value={speedMode} onChange={(e) => handleSpeedModeChange(e.target.value as EditMode)}>
                    <option value="keep">keep (保持)</option>
                    <option value="set">set (设值)</option>
                    <option value="scale">scale (倍率 ×)</option>
                    <option value="ramp">ramp (首尾渐变)</option>
                  </select>
                </div>
                {speedMode !== "keep" && (
                  <div className="field-row">
                    <label>{speedMode === "scale" ? "速度/驻留倍率 ×" : speedMode === "ramp" ? "起始值 (mm/s 或 s)" : "目标值 (mm/s 或 s)"}</label>
                    <DraftNumberInput
                      syncKey={`s-${speedMode}`}
                      value={speedVal}
                      fallback={speedMode === "scale" ? 1 : 600}
                      min={1e-6}
                      onCommit={setSpeedVal}
                    />
                  </div>
                )}
                {speedMode === "ramp" && (
                  <div className="field-row">
                    <label>终止值 (mm/s 或 s)</label>
                    <DraftNumberInput
                      syncKey={`se-${speedMode}`}
                      value={speedEndVal}
                      fallback={800}
                      min={1e-6}
                      onCommit={setSpeedEndVal}
                    />
                  </div>
                )}
              </div>

              <div className="grid-2">
                <div className="field-row">
                  <label>出光前等待 (s, 留空保持)</label>
                  <input type="text" placeholder="保持" value={beforeWaitStr} onChange={(e) => setBeforeWaitStr(e.target.value)} />
                </div>
                <div className="field-row">
                  <label>出光后等待 (s, 留空保持)</label>
                  <input type="text" placeholder="保持" value={afterWaitStr} onChange={(e) => setAfterWaitStr(e.target.value)} />
                </div>
              </div>

              <div className="grid-2">
                <div className="field-row">
                  <label>启用开关</label>
                  <select value={enabledOpt} onChange={(e) => setEnabledOpt(e.target.value as "keep" | "enable" | "disable")}>
                    <option value="keep">保持原状</option>
                    <option value="enable">全部启用 (1)</option>
                    <option value="disable">全部禁用 (0)</option>
                  </select>
                </div>
                <label className="check-label" style={{ alignSelf: "end", paddingBottom: 6 }}>
                  <input type="checkbox" checked={reverseDir} onChange={(e) => setReverseDir(e.target.checked)} />
                  翻转线扫方向
                </label>
              </div>

              <button
                className="btn primary"
                disabled={busy || !project || selectedVectors.length === 0}
                onClick={() => void handleSaveLayerEdit()}
              >
                保存回编并重审计 ({selectedVectors.length} 条)
              </button>
            </div>
          </>
        )}

        {activeTab === "rules" && (
          <>
            <div className="card">
              <div className="card-title">
                <span>跨层 ROI / 模板广播规则</span>
                <button className={`btn ${roiToolActive ? "primary" : ""}`} style={{ padding: "2px 8px", fontSize: 11 }} onClick={onToggleRoiTool}>
                  {roiToolActive ? "框选中 (取消)" : "2D 视口框选 ROI"}
                </button>
              </div>

              <div className="field-row">
                <label>规则类型</label>
                <select value={ruleKind} onChange={(e) => setRuleKind(e.target.value as "roi" | "tpl_zone" | "tpl_vecid")}>
                  <option value="roi">空间 ROI 矩形框 (零件局部坐标)</option>
                  <option value="tpl_zone">按特征分区跨层广播 (Zone)</option>
                  <option value="tpl_vecid">按当前选中 vec_id 跨层广播</option>
                </select>
              </div>

              <div className="grid-3">
                <div className="field-row">
                  <label>零件 Part</label>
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

              {ruleKind === "roi" && (
                <>
                  <div className="grid-2">
                    <div className="field-row">
                      <label>局部 Xmin (mm)</label>
                      <DraftNumberInput value={activeBox.xmin_mm} fallback={-2} onCommit={(v) => onRoiBoxChange({ ...activeBox, xmin_mm: v })} />
                    </div>
                    <div className="field-row">
                      <label>局部 Xmax (mm)</label>
                      <DraftNumberInput value={activeBox.xmax_mm} fallback={2} onCommit={(v) => onRoiBoxChange({ ...activeBox, xmax_mm: v })} />
                    </div>
                    <div className="field-row">
                      <label>局部 Ymin (mm)</label>
                      <DraftNumberInput value={activeBox.ymin_mm} fallback={-2} onCommit={(v) => onRoiBoxChange({ ...activeBox, ymin_mm: v })} />
                    </div>
                    <div className="field-row">
                      <label>局部 Ymax (mm)</label>
                      <DraftNumberInput value={activeBox.ymax_mm} fallback={2} onCommit={(v) => onRoiBoxChange({ ...activeBox, ymax_mm: v })} />
                    </div>
                  </div>
                  <div className="grid-3">
                    <div className="field-row">
                      <label>层奇偶</label>
                      <select value={parity} onChange={(e) => setParity(e.target.value as "all" | "odd" | "even")}>
                        <option value="all">all</option>
                        <option value="odd">odd 奇数</option>
                        <option value="even">even 偶数</option>
                      </select>
                    </div>
                    <div className="field-row">
                      <label>向量类型</label>
                      <select value={vecKind} onChange={(e) => setVecKind(e.target.value as "all" | "line" | "spot")}>
                        <option value="all">all</option>
                        <option value="line">line 线扫</option>
                        <option value="spot">spot 点熔</option>
                      </select>
                    </div>
                    <div className="field-row">
                      <label>ROI 命中</label>
                      <select value={matchMode} onChange={(e) => setMatchMode(e.target.value as "midpoint" | "any_endpoint" | "intersects_box")}>
                        <option value="midpoint">midpoint 中点</option>
                        <option value="any_endpoint">any_endpoint</option>
                        <option value="intersects_box">intersects 相交</option>
                      </select>
                    </div>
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
                        {zk}
                      </label>
                    ))}
                  </div>
                </>
              )}

              {ruleKind === "tpl_zone" && (
                <div className="field-row">
                  <label>目标特征分区</label>
                  <select value={tplZone} onChange={(e) => setTplZone(e.target.value as ZoneKey)}>
                    {(Object.keys(ZONE_META) as ZoneKey[]).map((z) => (
                      <option key={z} value={z}>{ZONE_META[z].label}</option>
                    ))}
                  </select>
                </div>
              )}

              {ruleKind === "tpl_vecid" && (
                <div style={{ fontSize: 11, color: "var(--text-muted)" }}>
                  将应用至以下选中 vec_id: {selectedVectors.slice(0, 12).map((v) => `#${v.vec_id}`).join(", ")}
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
              </div>

              <div className="grid-2">
                <div className="field-row">
                  <label>出光前等待 (s, 留空保持)</label>
                  <input type="text" placeholder="保持" value={ruleBeforeWaitStr} onChange={(e) => setRuleBeforeWaitStr(e.target.value)} />
                </div>
                <div className="field-row">
                  <label>出光后等待 (s, 留空保持)</label>
                  <input type="text" placeholder="保持" value={ruleAfterWaitStr} onChange={(e) => setRuleAfterWaitStr(e.target.value)} />
                </div>
              </div>

              <div className="grid-2">
                <div className="field-row">
                  <label>启用开关</label>
                  <select value={ruleEnabledOpt} onChange={(e) => setRuleEnabledOpt(e.target.value as "keep" | "enable" | "disable")}>
                    <option value="keep">保持原状</option>
                    <option value="enable">全部启用 (1)</option>
                    <option value="disable">全部禁用 (0)</option>
                  </select>
                </div>
                <label className="check-label" style={{ alignSelf: "end", paddingBottom: 6 }}>
                  <input type="checkbox" checked={ruleReverseDir} onChange={(e) => setRuleReverseDir(e.target.checked)} />
                  翻转线扫方向
                </label>
              </div>

              <div className="field-row">
                <label>规则备注 (note)</label>
                <input type="text" placeholder="如 悬垂微区降功" value={ruleNote} onChange={(e) => setRuleNote(e.target.value)} />
              </div>

              <button className="btn primary" disabled={busy || !project} onClick={() => void handleApplyCrossLayerRule()}>
                广播跨层规则并重审计
              </button>
            </div>

            {rulesHistory && (
              <div className="card">
                <div className="card-title">
                  <span>override_rules.json ({rulesHistory.ruleset.roi_rules.length + rulesHistory.ruleset.template_rules.length} 条)</span>
                  <button
                    className="btn"
                    disabled={busy}
                    style={{ padding: "2px 6px", fontSize: 11 }}
                    title="仅清空 override_rules.json 规则记录，不会回滚磁盘上已改写的层文件"
                    onClick={() => setConfirmClearOpen(true)}
                  >
                    清空规则记录
                  </button>
                </div>
                {rulesHistory.ruleset.roi_rules.map((r, i) => (
                  <div key={`roi-${i}`} style={{ fontSize: 11, fontFamily: "var(--font-mono)", color: "var(--text-muted)" }}>
                    [ROI #{i + 1}] P{r.part_id} L{r.layer_start}-{r.layer_end} [{r.xmin_mm},{r.xmax_mm}]×[{r.ymin_mm},{r.ymax_mm}]
                    {r.power_w !== null ? ` P=${r.power_w}W` : ""} {r.note ? `(${r.note})` : ""}
                  </div>
                ))}
                {rulesHistory.ruleset.template_rules.map((r, i) => (
                  <div key={`tpl-${i}`} style={{ fontSize: 11, fontFamily: "var(--font-mono)", color: "var(--text-muted)" }}>
                    [TPL #{i + 1}] P{r.part_id} L{r.target_layer_start}-{r.target_layer_end} {r.match_by}={r.match_zone || r.match_vec_ids.length}
                  </div>
                ))}
              </div>
            )}
          </>
        )}

        {activeTab === "eval" && (
          <>
            <div className="card">
              <div className="card-title"><span>当前工程五维定量指标</span></div>
              <button className="btn primary" disabled={busy || !project} onClick={() => void handleEvaluateMetrics()}>
                评估当前已打开工程
              </button>
              {metrics && (
                <div className="metrics-grid">
                  <div className="metric-box">
                    <div className="hud-k">1. 空跳比 / 预估耗时</div>
                    <div className="metric-val">{metrics.jump_ratio_pct.toFixed(1)}% · {metrics.estimated_process_time_s.toFixed(1)}s</div>
                  </div>
                  <div className="metric-box">
                    <div className="hud-k">2. 薄壁轨迹 / 碎线率</div>
                    <div className="metric-val">{metrics.thinwall_vectors} 条 · {metrics.sub_threshold_short_ratio_pct.toFixed(2)}%</div>
                  </div>
                  <div className="metric-box">
                    <div className="hud-k">3. 能量 CV / 热补偿</div>
                    <div className="metric-val">{metrics.energy_cv_pct.toFixed(2)}% · {metrics.thermal_wait_comp_count} 次</div>
                  </div>
                  <div className="metric-box">
                    <div className="hud-k">4. 协议审计 / 核心压缩</div>
                    <div className="metric-val">{metrics.audit_passed ? "PASS" : "FAIL"} · {metrics.core_layer_compression_ratio.toFixed(2)}×</div>
                  </div>
                  <div className="metric-box" style={{ gridColumn: "1 / -1" }}>
                    <div className="hud-k">5. 计算性能 / 峰值内存</div>
                    <div className="metric-val">
                      {metrics.wall_time_s.toFixed(2)} s ({metrics.layer_sec_avg.toFixed(3)} s/层) · {metrics.peak_memory_mb.toFixed(1)} MB
                    </div>
                  </div>
                </div>
              )}
            </div>

            <div className="card">
              <div className="card-title"><span>四方案消融对比评测 (SSE)</span></div>
              <div className="field-row">
                <label>评测数据源</label>
                <select value={benchSource} onChange={(e) => setBenchSource(e.target.value as "archetypes" | "csv")}>
                  <option value="archetypes">内置标准三构型数据集 (3×4 完整矩阵)</option>
                  <option value="csv">当前配置 CSV ({csvPath.replace(/^.*[\\/]/, "")})</option>
                </select>
              </div>
              <button className="btn" disabled={busy || benchmarkRunning} onClick={() => void handleRunBenchmark()}>
                {benchmarkRunning ? "正在消融评测..." : "运行四方案消融对比"}
              </button>
              {benchmarkRecords.length > 0 && (
                <div style={{ overflowX: "auto" }}>
                  <table className="bench-table">
                    <thead>
                      <tr>
                        <th>构型/方案</th>
                        <th>空跳%</th>
                        <th>碎线%</th>
                        <th>CV%</th>
                        <th>耗时s</th>
                        <th>审计</th>
                      </tr>
                    </thead>
                    <tbody>
                      {benchmarkRecords.map((rec, i) => (
                        <tr key={i}>
                          <td>{rec.archetype}/{rec.scheme}</td>
                          <td>{rec.jump_ratio_pct.toFixed(1)}</td>
                          <td>{rec.sub_threshold_short_ratio_pct.toFixed(2)}</td>
                          <td>{rec.energy_cv_pct.toFixed(2)}</td>
                          <td>{rec.wall_time_s.toFixed(2)}</td>
                          <td style={{ color: rec.audit_passed ? "#34d399" : "#f87171" }}>
                            {rec.audit_passed ? "PASS" : "FAIL"}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </>
        )}
      </div>

      <ConfirmModal
        open={confirmClearOpen}
        title="清空规则记录"
        message="此操作仅清空工程根目录下的 override_rules.json 规则历史记录，不会回滚或撤销已经写回磁盘层文件 (.txt / _vectors.csv) 的参数修改。确定继续吗？"
        confirmLabel="仅清空规则记录"
        danger
        onCancel={() => setConfirmClearOpen(false)}
        onConfirm={() => {
          setConfirmClearOpen(false);
          void handleClearRules();
        }}
      />
    </aside>
  );
};
