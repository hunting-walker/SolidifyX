/**
 * 单层逐向量参数精调页签。
 *
 * 安全防护：
 *  - 提交前严格按 `(targetPartId, targetLayer)` 过滤选中轨迹，防止跨层 `vec_id` 误改当前层；
 *  - 若选区包含点熔轨迹且目标/终止驻留 > 10s，立即前端拦截以防误填线扫速度造成过烧。
 */
import React, { useState } from "react";
import { editLayerVectors } from "../../api";
import type {
  AuditReport,
  DirectionMode,
  EditMode,
  LayerQueryResponse,
  PickedVectorInfo,
  ProjectOpenResponse,
  ZoneKey,
} from "../../types";
import { ZONE_META } from "../../types";
import { DraftNumberInput } from "../DraftNumberInput";
import { parseOptionalFinite } from "./drawerHelpers";

interface LayerEditTabProps {
  project: ProjectOpenResponse | null;
  activeLayer: number;
  partFilter: number | "all";
  layerData: LayerQueryResponse | null;
  selectedVectors: PickedVectorInfo[];
  targetPartId: number;
  targetLayer: number;
  includeDisabled: boolean;
  gasFlowAngleDeg?: number;
  busy: boolean;
  onBusyChange: (b: boolean) => void;
  onToggleIncludeDisabled: (v: boolean) => void;
  onQuickSelectVectors: (vecs: PickedVectorInfo[]) => void;
  onProjectMutated: (newAudit: AuditReport | undefined, logMsg: string) => void;
  onLog: (level: "INFO" | "WARN" | "ERROR", msg: string) => void;
}

export const LayerEditTab: React.FC<LayerEditTabProps> = ({
  project,
  activeLayer,
  partFilter,
  layerData,
  selectedVectors,
  targetPartId,
  targetLayer,
  includeDisabled,
  gasFlowAngleDeg = 0,
  busy,
  onBusyChange,
  onToggleIncludeDisabled,
  onQuickSelectVectors,
  onProjectMutated,
  onLog,
}) => {
  const [powerMode, setPowerMode] = useState<EditMode>("keep");
  const [powerVal, setPowerVal] = useState(110);
  const [powerEndVal, setPowerEndVal] = useState(140);
  const [speedMode, setSpeedMode] = useState<EditMode>("keep");
  const [speedVal, setSpeedVal] = useState(600);
  const [speedEndVal, setSpeedEndVal] = useState(800);
  const [beforeWaitStr, setBeforeWaitStr] = useState("");
  const [afterWaitStr, setAfterWaitStr] = useState("");
  const [directionMode, setDirectionMode] = useState<DirectionMode>("keep");
  const [directionAngleDeg, setDirectionAngleDeg] = useState(0);
  const [reverseOrder, setReverseOrder] = useState(false);
  const [enabledOpt, setEnabledOpt] = useState<"keep" | "enable" | "disable">("keep");
  const [shortThreshMm, setShortThreshMm] = useState(0.4);
  const [quickZone, setQuickZone] = useState<ZoneKey>("contour");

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
    const distinctParts = Array.from(new Set(items.map((it) => it.part_id)));
    const pid =
      partFilter === "all"
        ? distinctParts.includes(targetPartId)
          ? targetPartId
          : items[0].part_id
        : partFilter;
    const samePart = items.filter((it) => it.part_id === pid);
    const picked =
      mode === "all"
        ? samePart
        : mode === "zone"
          ? samePart.filter((it) => it.zone === quickZone)
          : samePart.filter((it) => !it.is_spot && it.length_mm <= shortThreshMm);
    onQuickSelectVectors(picked);
    if (partFilter === "all" && distinctParts.length > 1) {
      onLog("INFO", `单层精调每次仅针对单个零件：当前快捷选择已锁定 Part ${pid}（命中 ${picked.length} 条）；如需切换零件请在左侧调整筛选或先点击目标轨迹。`);
    }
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

  /** 快捷执行选中轨迹的逐条反向或执行顺序整体反转。 */
  const runQuickDirectionOrOrder = async (mode: "reverse" | "flip_order") => {
    if (!project || selectedVectors.length === 0) return;
    const scopedVectors = selectedVectors.filter(
      (v) => v.part_id === targetPartId && v.layer_num === targetLayer
    );
    if (scopedVectors.length === 0) {
      onLog("WARN", `当前选区不包含 Part ${targetPartId} 第 ${targetLayer} 层轨迹，已取消操作`);
      return;
    }
    if (scopedVectors.length < selectedVectors.length) {
      onLog(
        "WARN",
        `已忽略 ${selectedVectors.length - scopedVectors.length} 条跨层/跨零件轨迹，仅编辑 P${targetPartId}/L${targetLayer} 的 ${scopedVectors.length} 条`
      );
    }
    onBusyChange(true);
    try {
      const res = await editLayerVectors({
        project_dir: project.project_dir,
        part_id: targetPartId,
        layer_num: targetLayer,
        vec_ids: scopedVectors.map((v) => v.vec_id),
        power_mode: "keep",
        power_val: 0,
        power_end_val: 0,
        speed_mode: "keep",
        speed_val: 0,
        speed_end_val: 0,
        before_wait_s: null,
        after_wait_s: null,
        reverse_dir: mode === "reverse",
        direction_mode: mode === "reverse" ? "reverse" : "keep",
        direction_angle_deg: 0,
        reverse_order: mode === "flip_order",
        enabled: null,
      });
      if (res.applied === false) {
        onLog(
          "ERROR",
          `快捷调整预审计未通过（未写入磁盘）：${res.audit_report.errors.join("; ")}`
        );
      } else {
        onProjectMutated(
          res.audit_report,
          `已${mode === "reverse" ? "翻转线扫方向" : "反转执行顺序"} P${targetPartId}/L${targetLayer} 共 ${res.edited_count} 条 -> 审计 ${res.audit_report.passed ? "PASS" : "FAIL"}`
        );
      }
    } catch (e) {
      onLog("ERROR", `快捷调整失败: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      onBusyChange(false);
    }
  };

  const handleSaveLayerEdit = async () => {
    if (!project || selectedVectors.length === 0) return;
    const scopedVectors = selectedVectors.filter(
      (v) => v.part_id === targetPartId && v.layer_num === targetLayer
    );
    if (scopedVectors.length === 0) {
      onLog("WARN", `当前选区不包含 Part ${targetPartId} 第 ${targetLayer} 层轨迹，已取消操作`);
      return;
    }
    if (scopedVectors.length < selectedVectors.length) {
      onLog(
        "WARN",
        `已忽略 ${selectedVectors.length - scopedVectors.length} 条跨层/跨零件轨迹，仅编辑 P${targetPartId}/L${targetLayer} 的 ${scopedVectors.length} 条`
      );
    }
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
    const hasSpotSelected = scopedVectors.some((v) => v.is_spot);
    if (
      (speedMode === "set" || speedMode === "ramp") &&
      hasSpotSelected &&
      (speedVal > 10 || (speedMode === "ramp" && speedEndVal > 10))
    ) {
      onLog("ERROR", "批量改参被拦截：选区包含点熔轨迹，驻留时间超过 10 s（防止误填线扫速度导致过烧）");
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

    onBusyChange(true);
    try {
      const res = await editLayerVectors({
        project_dir: project.project_dir,
        part_id: targetPartId,
        layer_num: targetLayer,
        vec_ids: scopedVectors.map((v) => v.vec_id),
        power_mode: powerMode,
        power_val: powerVal,
        power_end_val: powerEndVal,
        speed_mode: speedMode,
        speed_val: speedVal,
        speed_end_val: speedEndVal,
        before_wait_s: bw.value,
        after_wait_s: aw.value,
        reverse_dir: directionMode === "reverse",
        direction_mode: directionMode,
        direction_angle_deg: directionAngleDeg,
        reverse_order: reverseOrder,
        enabled: enabledOpt === "keep" ? null : enabledOpt === "enable",
      });
      if (res.applied === false) {
        onLog(
          "ERROR",
          `批量改参预审计未通过（未写入磁盘）：${res.audit_report.errors.join("; ")}`
        );
      } else {
        setDirectionMode("keep");
        setReverseOrder(false);
        onProjectMutated(
          res.audit_report,
          `已改写 Part ${targetPartId} Layer ${targetLayer} 共 ${res.edited_count} 条轨迹 -> 审计 ${res.audit_report.passed ? "PASS" : "FAIL"}`
        );
      }
    } catch (e) {
      onLog("ERROR", `批量改参失败: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      onBusyChange(false);
    }
  };

  return (
    <>
      <div className="card">
        <div className="card-title">
          <span>
            选中范围 (P{targetPartId} / L{targetLayer})
          </span>
          <span className="badge">{selectedVectors.length} 条</span>
        </div>
        <div className="grid-2">
          <button className="btn" onClick={() => selectByFilter("all")}>
            {partFilter === "all" && Object.keys(project?.manifest.parts || {}).length > 1
              ? `全选 P${targetPartId} 当前层`
              : "全选当前层"}
          </button>
          <button className="btn" onClick={() => selectByFilter("clear")}>
            清空选择
          </button>
        </div>
        <div className="input-group">
          <select value={quickZone} onChange={(e) => setQuickZone(e.target.value as ZoneKey)}>
            {(Object.keys(ZONE_META) as ZoneKey[]).map((z) => (
              <option key={z} value={z}>
                {ZONE_META[z].label}
              </option>
            ))}
          </select>
          <button className="btn" style={{ whiteSpace: "nowrap" }} onClick={() => selectByFilter("zone")}>
            按分区选
          </button>
        </div>
        <div className="input-group">
          <DraftNumberInput value={shortThreshMm} fallback={0.4} min={0.01} onCommit={setShortThreshMm} />
          <button className="btn" style={{ whiteSpace: "nowrap" }} onClick={() => selectByFilter("short")}>
            筛选短线
          </button>
        </div>
        <div className="grid-2">
          <button
            className="btn"
            disabled={busy || !project || selectedVectors.length === 0}
            onClick={() => void runQuickDirectionOrOrder("reverse")}
          >
            一键翻转方向
          </button>
          <button
            className="btn"
            disabled={busy || !project || selectedVectors.length < 2}
            onClick={() => void runQuickDirectionOrOrder("flip_order")}
          >
            一键反转顺序
          </button>
        </div>
        <label className="check-label">
          <input
            type="checkbox"
            checked={includeDisabled}
            onChange={(e) => onToggleIncludeDisabled(e.target.checked)}
          />
          显示已禁用轨迹
        </label>
      </div>

      <div className="card">
        <div className="card-title">
          <span>批量修改选中轨迹</span>
        </div>
        <div className="grid-2">
          <div className="field-row">
            <label>功率模式</label>
            <select value={powerMode} onChange={(e) => handlePowerModeChange(e.target.value as EditMode)}>
              <option value="keep">保持不变</option>
              <option value="set">统一设值 (W)</option>
              <option value="scale">按倍率缩放 (×)</option>
              <option value="ramp">首尾线性渐变</option>
            </select>
          </div>
          {powerMode !== "keep" && (
            <div className="field-row">
              <label>
                {powerMode === "scale" ? "功率倍率 ×" : powerMode === "ramp" ? "起始功率 (W)" : "目标功率 (W)"}
              </label>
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
              <option value="keep">保持不变</option>
              <option value="set">统一设值</option>
              <option value="scale">按倍率缩放 (×)</option>
              <option value="ramp">首尾线性渐变</option>
            </select>
          </div>
          {speedMode !== "keep" && (
            <div className="field-row">
              <label>
                {speedMode === "scale"
                  ? "速度/驻留倍率 ×"
                  : speedMode === "ramp"
                    ? "起始值 (mm/s 或 s)"
                    : "目标值 (mm/s 或 s)"}
              </label>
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
              <option value="keep">保持不变</option>
              <option value="enable">全部启用</option>
              <option value="disable">全部禁用</option>
            </select>
          </div>
          <div className="field-row">
            <label>线扫方向调整</label>
            <select value={directionMode} onChange={(e) => setDirectionMode(e.target.value as DirectionMode)}>
              <option value="keep">保持不变</option>
              <option value="reverse">逐条反向</option>
              <option value="align_angle">统一单向</option>
              <option value="serpentine">蛇形往返</option>
            </select>
          </div>
        </div>

        <div className="grid-2" style={{ alignItems: "end" }}>
          {directionMode === "align_angle" ? (
            <div className="field-row">
              <label>
                目标方位角 (°){" "}
                <button
                  className="chip-btn"
                  style={{ padding: "0 4px", marginLeft: 4 }}
                  onClick={() => setDirectionAngleDeg((Math.round(gasFlowAngleDeg) + 180) % 360)}
                >
                  逆风
                </button>
              </label>
              <DraftNumberInput value={directionAngleDeg} fallback={0} onCommit={setDirectionAngleDeg} />
            </div>
          ) : (
            <div />
          )}
          <label className="check-label" style={{ paddingBottom: 6 }}>
            <input type="checkbox" checked={reverseOrder} onChange={(e) => setReverseOrder(e.target.checked)} />
            反转选区执行顺序
          </label>
        </div>

        <button
          className="btn primary"
          disabled={busy || !project || selectedVectors.length === 0}
          onClick={() => void handleSaveLayerEdit()}
        >
          应用修改并校验 ({selectedVectors.length} 条)
        </button>
      </div>
    </>
  );
};
