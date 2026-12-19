import React, { useEffect, useState } from "react";
import { applyProjectRule, fetchProjectRules } from "../../api";
import type {
  AuditReport,
  PickedVectorInfo,
  ProjectOpenResponse,
  RoiBoxLocal,
  RulesResponse,
  ZoneKey,
} from "../../types";
import { ZONE_META } from "../../types";
import { ConfirmModal } from "../ConfirmModal";
import { DraftNumberInput } from "../DraftNumberInput";
import { parseOptionalFinite } from "./drawerHelpers";

interface CrossLayerRulesTabProps {
  project: ProjectOpenResponse | null;
  activeLayer: number;
  totalLayers: number;
  defaultPartId: number;
  selectedVectors: PickedVectorInfo[];
  roiBox: RoiBoxLocal | null;
  roiToolActive: boolean;
  busy: boolean;
  onBusyChange: (b: boolean) => void;
  onToggleRoiTool: () => void;
  onRoiBoxChange: (roi: RoiBoxLocal) => void;
  onProjectMutated: (newAudit: AuditReport | undefined, logMsg: string) => void;
  onLog: (level: "INFO" | "WARN" | "ERROR", msg: string) => void;
}

export const CrossLayerRulesTab: React.FC<CrossLayerRulesTabProps> = ({
  project,
  activeLayer,
  totalLayers,
  defaultPartId,
  selectedVectors,
  roiBox,
  roiToolActive,
  busy,
  onBusyChange,
  onToggleRoiTool,
  onRoiBoxChange,
  onProjectMutated,
  onLog,
}) => {
  // 前端规则模式枚举（提交后端时仍映射为 `add_roi` / `add_template` 协议动作）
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
  const [ruleReverseDir, setRuleReverseDir] = useState(false);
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
    if (!Number.isInteger(layerStart) || !Number.isInteger(layerEnd) || layerStart < 1 || layerStart > layerEnd) {
      onLog("ERROR", `跨层规则层区间非法：[${layerStart}, ${layerEnd}]，要求起始层 <= 终止层且 >= 1`);
      return;
    }
    if (sp.ok && sp.value !== null && sp.value > 10 && vecKind !== "line") {
      onLog("ERROR", "跨层规则被拦截：目标速度/驻留 > 10 且规则可能作用于点熔轨迹，请限定为仅线扫或将驻留时间控制在 <= 10 s");
      return;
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

    if (ruleKind === "roi") {
      const boxCheck = roiBox || {
        part_id: rulePartId,
        layer_num: activeLayer,
        xmin_mm: -2,
        xmax_mm: 2,
        ymin_mm: -2,
        ymax_mm: 2,
      };
      if (
        !Number.isFinite(boxCheck.xmin_mm) ||
        !Number.isFinite(boxCheck.xmax_mm) ||
        !Number.isFinite(boxCheck.ymin_mm) ||
        !Number.isFinite(boxCheck.ymax_mm) ||
        boxCheck.xmin_mm > boxCheck.xmax_mm ||
        boxCheck.ymin_mm > boxCheck.ymax_mm
      ) {
        onLog("ERROR", "跨层 ROI 坐标范围非法：请确保 xmin <= xmax 且 ymin <= ymax 且为有限数值");
        return;
      }
    }

    onBusyChange(true);
    try {
      let res: RulesResponse;
      if (ruleKind === "roi") {
        const box = roiBox || {
          part_id: rulePartId,
          layer_num: activeLayer,
          xmin_mm: -2,
          xmax_mm: 2,
          ymin_mm: -2,
          ymax_mm: 2,
        };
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
      onBusyChange(false);
    }
  };

  const handleClearRules = async () => {
    if (!project) return;
    onBusyChange(true);
    try {
      const res = await applyProjectRule({ project_dir: project.project_dir, action: "clear" });
      setRulesHistory(res);
      onLog("INFO", `已清空规则历史文件: ${res.rules_path}`);
    } catch (e) {
      onLog("ERROR", `清空规则历史失败: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      onBusyChange(false);
    }
  };

  const activeBox = roiBox || {
    part_id: rulePartId,
    layer_num: activeLayer,
    xmin_mm: -2,
    xmax_mm: 2,
    ymin_mm: -2,
    ymax_mm: 2,
  };

  return (
    <>
      <div className="card">
        <div className="card-title">
          <span>跨层批量修改规则</span>
          <button
            className={`btn ${roiToolActive ? "primary" : ""}`}
            style={{ padding: "2px 8px", fontSize: 11 }}
            onClick={onToggleRoiTool}
          >
            {roiToolActive ? "取消框选" : "2D 框选区域"}
          </button>
        </div>

        <div className="field-row">
          <label>规则类型</label>
          <select
            value={ruleKind}
            onChange={(e) => setRuleKind(e.target.value as "roi" | "zone_broadcast" | "vector_id_broadcast")}
          >
            <option value="roi">按 2D 矩形区域 (ROI)</option>
            <option value="zone_broadcast">按特征分区批量应用</option>
            <option value="vector_id_broadcast">按选中轨迹编号批量应用</option>
          </select>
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
            <DraftNumberInput
              value={layerEnd}
              fallback={totalLayers}
              min={1}
              max={totalLayers}
              integer
              onCommit={setLayerEnd}
            />
          </div>
        </div>

        {ruleKind === "roi" && (
          <>
            <div className="grid-2">
              <div className="field-row">
                <label>局部 Xmin (mm)</label>
                <DraftNumberInput
                  value={activeBox.xmin_mm}
                  fallback={-2}
                  onCommit={(v) => onRoiBoxChange({ ...activeBox, xmin_mm: v })}
                />
              </div>
              <div className="field-row">
                <label>局部 Xmax (mm)</label>
                <DraftNumberInput
                  value={activeBox.xmax_mm}
                  fallback={2}
                  onCommit={(v) => onRoiBoxChange({ ...activeBox, xmax_mm: v })}
                />
              </div>
              <div className="field-row">
                <label>局部 Ymin (mm)</label>
                <DraftNumberInput
                  value={activeBox.ymin_mm}
                  fallback={-2}
                  onCommit={(v) => onRoiBoxChange({ ...activeBox, ymin_mm: v })}
                />
              </div>
              <div className="field-row">
                <label>局部 Ymax (mm)</label>
                <DraftNumberInput
                  value={activeBox.ymax_mm}
                  fallback={2}
                  onCommit={(v) => onRoiBoxChange({ ...activeBox, ymax_mm: v })}
                />
              </div>
            </div>
            <div className="grid-3">
              <div className="field-row">
                <label>层奇偶</label>
                <select value={parity} onChange={(e) => setParity(e.target.value as "all" | "odd" | "even")}>
                  <option value="all">全部层</option>
                  <option value="odd">仅奇数层</option>
                  <option value="even">仅偶数层</option>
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
              <div className="field-row">
                <label>区域判定</label>
                <select
                  value={matchMode}
                  onChange={(e) => setMatchMode(e.target.value as "midpoint" | "any_endpoint" | "intersects_box")}
                >
                  <option value="midpoint">中点在框内</option>
                  <option value="any_endpoint">任一端点在框内</option>
                  <option value="intersects_box">线段与框相交</option>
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
                <option key={z} value={z}>
                  {ZONE_META[z].label}
                </option>
              ))}
            </select>
          </div>
        )}

        {ruleKind === "vector_id_broadcast" && (
          <div style={{ fontSize: 11, color: "var(--text-muted)" }}>
            将应用至以下选中 <code>vec_id</code>:{" "}
            {selectedVectors
              .slice(0, 12)
              .map((v) => `#${v.vec_id}`)
              .join(", ")}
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
              <option value="keep">保持不变</option>
              <option value="enable">全部启用</option>
              <option value="disable">全部禁用</option>
            </select>
          </div>
          <label className="check-label" style={{ alignSelf: "end", paddingBottom: 6 }}>
            <input type="checkbox" checked={ruleReverseDir} onChange={(e) => setRuleReverseDir(e.target.checked)} />
            翻转线扫方向
          </label>
        </div>

        <div className="field-row">
          <label>规则备注</label>
          <input type="text" placeholder="如 悬垂微区降功" value={ruleNote} onChange={(e) => setRuleNote(e.target.value)} />
        </div>

        <button className="btn primary" disabled={busy || !project} onClick={() => void handleApplyCrossLayerRule()}>
          应用跨层规则并校验
        </button>
      </div>

      {rulesHistory && (
        <div className="card">
          <div className="card-title">
            <span title="override_rules.json">
              已应用规则记录 ({rulesHistory.ruleset.roi_rules.length + rulesHistory.ruleset.template_rules.length} 条)
            </span>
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
              [TPL #{i + 1}] P{r.part_id} L{r.target_layer_start}-{r.target_layer_end} {r.match_by}=
              {r.match_zone || r.match_vec_ids.length}
            </div>
          ))}
        </div>
      )}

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
    </>
  );
};
