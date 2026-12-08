import React, { useEffect, useState } from "react";
import {
  applyPresetToPartConfig,
  fetchDefaultConfig,
  fetchPresets,
  generateDoeGrid,
  inspectCliFile,
  loadCsvConfig,
  saveCsvConfig,
} from "../api";
import type {
  CliInspectResponse,
  CsvSaveResponse,
  GlobalConfigForm,
  PartConfigForm,
  PresetOption,
} from "../types";
import { FsPickerModal, type FsPickerMode } from "./FsPickerModal";

interface ConfigEditorPanelProps {
  initialCsvPath: string;
  onClose: () => void;
  onConfigSaved: (res: CsvSaveResponse) => void;
  onCompileSaved: (csvPath: string) => void;
  onLog: (level: "INFO" | "WARN" | "ERROR", msg: string) => void;
}

function parseFloatListInput(raw: string, fallback: number[]): number[] {
  const arr = raw
    .split(",")
    .map((s) => Number(s.trim()))
    .filter((n) => Number.isFinite(n));
  return arr.length > 0 ? arr : fallback;
}

export const ConfigEditorPanel: React.FC<ConfigEditorPanelProps> = ({
  initialCsvPath,
  onClose,
  onConfigSaved,
  onCompileSaved,
  onLog,
}) => {
  const [csvPath, setCsvPath] = useState(initialCsvPath);
  const [globalCfg, setGlobalCfg] = useState<GlobalConfigForm | null>(null);
  const [parts, setParts] = useState<PartConfigForm[]>([]);
  const [activeIdx, setActiveIdx] = useState(0);
  const [presets, setPresets] = useState<PresetOption[]>([]);
  const [selectedPreset, setSelectedPreset] = useState("scheme_b");
  const [cliInfo, setCliInfo] = useState<CliInspectResponse | null>(null);
  const [pickerTarget, setPickerTarget] = useState<
    null | { mode: FsPickerMode; target: "csv_load" | "csv_save" | "cli_add" | "cli_cur" | "support_cur" }
  >(null);
  const [busy, setBusy] = useState(false);
  const [doeRows, setDoeRows] = useState(2);
  const [doeCols, setDoeCols] = useState(2);
  const [doeGapX, setDoeGapX] = useState(5);
  const [doeGapY, setDoeGapY] = useState(5);
  const [doeDeltaPower, setDoeDeltaPower] = useState(15);
  const [doeDeltaSpeed, setDoeDeltaSpeed] = useState(100);

  const loadFromPathOrDefault = async (targetPath?: string) => {
    setBusy(true);
    try {
      const cfg = targetPath ? await loadCsvConfig(targetPath) : await fetchDefaultConfig();
      setCsvPath(cfg.csv_path);
      setGlobalCfg(cfg.global_config);
      setParts(cfg.parts);
      setActiveIdx(0);
      setCliInfo(null);
      if (targetPath) {
        onLog("INFO", `已加载配置 CSV (${cfg.parts.length} 个零件): ${cfg.csv_path}`);
      }
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      onLog("WARN", `无法读取 '${targetPath || ""}' (${msg})，已初始化默认配置模板`);
      const def = await fetchDefaultConfig();
      setCsvPath(def.csv_path);
      setGlobalCfg(def.global_config);
      setParts(def.parts);
      setActiveIdx(0);
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    void fetchPresets().then((r) => setPresets(r.presets)).catch(() => undefined);
    void loadFromPathOrDefault(initialCsvPath);
  }, []);

  const currentPart = parts[activeIdx] || null;

  useEffect(() => {
    if (!currentPart || currentPart.geometry_source !== "cli" || !currentPart.cli_file_path) {
      setCliInfo(null);
      return;
    }
    let cancelled = false;
    void inspectCliFile(currentPart.cli_file_path)
      .then((info) => {
        if (!cancelled) setCliInfo(info);
      })
      .catch(() => {
        if (!cancelled) setCliInfo(null);
      });
    return () => {
      cancelled = true;
    };
  }, [activeIdx, currentPart?.geometry_source, currentPart?.cli_file_path]);

  const updateCurrentPart = (patch: Partial<PartConfigForm>) => {
    setParts((prev) => prev.map((p, idx) => (idx === activeIdx ? { ...p, ...patch } : p)));
  };

  const handleAddCliPart = async (cliPath: string) => {
    setBusy(true);
    try {
      const info = await inspectCliFile(cliPath);
      const baseTemplate = currentPart
        ? { ...currentPart }
        : (await fetchDefaultConfig()).parts[0];
      const presetRes = await applyPresetToPartConfig(baseTemplate, selectedPreset || "scheme_b");
      const newPart: PartConfigForm = {
        ...presetRes.part,
        part_id: parts.length + 1,
        geometry_source: "cli",
        cli_file_path: info.file_path,
        support_cli_file_path: info.suggested_support_cli || "",
        coordinate_mode: parts.length === 0 ? "keep_magics" : "override",
        export_editable_vectors: "all",
      };
      setParts((prev) => [...prev, newPart]);
      setActiveIdx(parts.length);
      setCliInfo(info);
      onLog(
        info.is_floating_z ? "WARN" : "INFO",
        `已导入 .cli: ${info.layer_count} 层 (${info.size_x_mm}×${info.size_y_mm} mm, dz=${info.inferred_thickness_um} um)` +
          (info.suggested_support_cli ? `，已自动配对支撑: ${info.suggested_support_cli}` : "")
      );
    } catch (e) {
      onLog("ERROR", `导入 CLI 失败: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setBusy(false);
    }
  };

  const handleAddRectPart = () => {
    if (!currentPart) return;
    const nextId = parts.length + 1;
    const copy: PartConfigForm = {
      ...currentPart,
      part_id: nextId,
      geometry_source: "rect",
      cli_file_path: "",
      support_cli_file_path: "",
      coordinate_mode: "override",
      cx_mm: Number((currentPart.cx_mm + 12).toFixed(2)),
      sample_size_x_mm: 5,
      sample_size_y_mm: 5,
      layer_start: 1,
      layer_end: 5,
      export_editable_vectors: "all",
    };
    setParts((prev) => [...prev, copy]);
    setActiveIdx(parts.length);
  };

  const handleDuplicateCurrent = () => {
    if (!currentPart) return;
    const copy: PartConfigForm = {
      ...currentPart,
      part_id: parts.length + 1,
      coordinate_mode: "override",
      cx_mm: Number((currentPart.cx_mm + 12).toFixed(2)),
    };
    setParts((prev) => [...prev, copy]);
    setActiveIdx(parts.length);
  };

  const handleDeleteCurrent = () => {
    if (parts.length <= 1) {
      onLog("WARN", "至少保留 1 个零件");
      return;
    }
    const next = parts
      .filter((_, idx) => idx !== activeIdx)
      .map((p, idx) => ({ ...p, part_id: idx + 1 }));
    setParts(next);
    setActiveIdx(Math.max(0, activeIdx - 1));
  };

  const handleApplyPreset = async () => {
    if (!currentPart) return;
    try {
      const res = await applyPresetToPartConfig(currentPart, selectedPreset);
      updateCurrentPart({ ...res.part, export_editable_vectors: currentPart.export_editable_vectors || "all" });
      onLog("INFO", `Part ${currentPart.part_id} 已套用预设 [${selectedPreset}]`);
    } catch (e) {
      onLog("ERROR", `套用预设失败: ${e instanceof Error ? e.message : String(e)}`);
    }
  };

  const handleGenerateDoe = async (replaceAll: boolean) => {
    if (!currentPart) return;
    try {
      const startId = replaceAll ? 1 : parts.length + 1;
      const res = await generateDoeGrid({
        part: currentPart,
        rows: doeRows,
        cols: doeCols,
        gap_x_mm: doeGapX,
        gap_y_mm: doeGapY,
        delta_power_row_w: doeDeltaPower,
        delta_speed_col: doeDeltaSpeed,
        start_part_id: startId,
      });
      if (replaceAll) {
        setParts(res.parts);
        setActiveIdx(0);
      } else {
        setParts((prev) => [...prev, ...res.parts].map((p, idx) => ({ ...p, part_id: idx + 1 })));
      }
      onLog("INFO", `已生成 ${doeRows}×${doeCols} = ${res.parts.length} 件 DoE 正交试样阵列`);
    } catch (e) {
      onLog("ERROR", `DoE 生成失败: ${e instanceof Error ? e.message : String(e)}`);
    }
  };

  const saveAndPreview = async (compileAfter: boolean) => {
    if (!globalCfg || parts.length === 0) return;
    setBusy(true);
    try {
      const res = await saveCsvConfig(csvPath, globalCfg, parts);
      setCsvPath(res.csv_path);
      setGlobalCfg(res.global_config);
      setParts(res.parts);
      onConfigSaved(res);
      if (res.layout_error) {
        onLog("WARN", `CSV 已保存，但排布预览未完成: ${res.layout_error}`);
      } else if (res.layout_preview) {
        onLog(
          res.layout_preview.has_severe_collision ? "WARN" : "INFO",
          `CSV 已保存并刷新排布 (${res.csv_path})：${res.layout_preview.summary}`
        );
      }
      if (compileAfter) {
        onCompileSaved(res.csv_path);
      }
    } catch (e) {
      onLog("ERROR", `保存配置失败: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setBusy(false);
    }
  };

  if (!globalCfg || !currentPart) {
    return (
      <aside className="config-panel">
        <div className="config-scroll">
          <div style={{ color: "var(--text-muted)" }}>正在初始化配置工作台...</div>
        </div>
      </aside>
    );
  }

  return (
    <aside className="config-panel">
      <div className="config-scroll">
        <div className="card">
          <div className="card-title">
            <span>CSV 双向可视化配置器</span>
            <button className="btn" style={{ padding: "2px 8px", fontSize: 11 }} onClick={onClose}>
              ← 返回审图栏
            </button>
          </div>
          <div className="field-row">
            <label>当前配置 CSV 路径</label>
            <div className="input-group">
              <input type="text" value={csvPath} onChange={(e) => setCsvPath(e.target.value)} />
              <button
                className="btn"
                onClick={() => setPickerTarget({ mode: "csv", target: "csv_load" })}
              >
                加载
              </button>
              <button
                className="btn"
                onClick={() => setPickerTarget({ mode: "csv_save", target: "csv_save" })}
              >
                另存路径
              </button>
            </div>
          </div>
          <div style={{ display: "flex", gap: 6 }}>
            <button className="btn" style={{ flex: 1 }} onClick={() => void loadFromPathOrDefault(csvPath)}>
              重新读取 CSV
            </button>
            <button className="btn" style={{ flex: 1 }} onClick={() => void loadFromPathOrDefault(undefined)}>
              重置空白模板
            </button>
          </div>
        </div>

        <div className="card">
          <div className="card-title">
            <span>全局基板与铺粉参数</span>
          </div>
          <div className="grid-2">
            <div className="field-row">
              <label>基板 X (mm)</label>
              <input
                type="number"
                step={5}
                value={globalCfg.base_plate_x_mm}
                onChange={(e) => setGlobalCfg({ ...globalCfg, base_plate_x_mm: Number(e.target.value) || 100 })}
              />
            </div>
            <div className="field-row">
              <label>基板 Y (mm)</label>
              <input
                type="number"
                step={5}
                value={globalCfg.base_plate_y_mm}
                onChange={(e) => setGlobalCfg({ ...globalCfg, base_plate_y_mm: Number(e.target.value) || 100 })}
              />
            </div>
            <div className="field-row">
              <label>名义层厚 (um)</label>
              <input
                type="text"
                value={globalCfg.layer_thickness_um.join(",")}
                onChange={(e) =>
                  setGlobalCfg({
                    ...globalCfg,
                    layer_thickness_um: parseFloatListInput(e.target.value, globalCfg.layer_thickness_um),
                  })
                }
              />
            </div>
            <div className="field-row">
              <label>层后等待 (s)</label>
              <input
                type="text"
                value={globalCfg.wait_after_layer_s.join(",")}
                onChange={(e) =>
                  setGlobalCfg({
                    ...globalCfg,
                    wait_after_layer_s: parseFloatListInput(e.target.value, globalCfg.wait_after_layer_s),
                  })
                }
              />
            </div>
          </div>
          <details className="details-group">
            <summary>全局高级选项（等待/时间小数位/空层策略）</summary>
            <div className="details-body grid-3">
              <div className="field-row">
                <label>层前等待 (s)</label>
                <input
                  type="text"
                  value={globalCfg.wait_before_layer_s.join(",")}
                  onChange={(e) =>
                    setGlobalCfg({
                      ...globalCfg,
                      wait_before_layer_s: parseFloatListInput(e.target.value, [0]),
                    })
                  }
                />
              </div>
              <div className="field-row">
                <label>时间小数位</label>
                <input
                  type="number"
                  min={3}
                  max={6}
                  value={globalCfg.time_decimal_places}
                  onChange={(e) => setGlobalCfg({ ...globalCfg, time_decimal_places: Number(e.target.value) || 6 })}
                />
              </div>
              <div className="field-row">
                <label>空层策略</label>
                <select
                  value={globalCfg.empty_layer_policy}
                  onChange={(e) =>
                    setGlobalCfg({ ...globalCfg, empty_layer_policy: e.target.value as "placeholder" | "error" })
                  }
                >
                  <option value="placeholder">placeholder</option>
                  <option value="error">error</option>
                </select>
              </div>
            </div>
          </details>
        </div>

        <div className="card">
          <div className="card-title">
            <span>零件列表 ({parts.length} 个)</span>
            <div style={{ display: "flex", gap: 4 }}>
              <button className="btn" style={{ padding: "2px 6px", fontSize: 11 }} onClick={() => setPickerTarget({ mode: "cli", target: "cli_add" })}>
                + .cli
              </button>
              <button className="btn" style={{ padding: "2px 6px", fontSize: 11 }} onClick={handleAddRectPart}>
                + 矩形
              </button>
              <button className="btn" style={{ padding: "2px 6px", fontSize: 11 }} onClick={handleDuplicateCurrent}>
                复制
              </button>
              <button className="btn" style={{ padding: "2px 6px", fontSize: 11 }} onClick={handleDeleteCurrent}>
                删
              </button>
            </div>
          </div>

          <div className="part-pills">
            {parts.map((p, idx) => (
              <button
                key={p.part_id}
                className={`btn ${idx === activeIdx ? "primary" : ""}`}
                style={{ padding: "3px 8px", fontSize: 11 }}
                onClick={() => setActiveIdx(idx)}
              >
                P{p.part_id} ({p.geometry_source})
              </button>
            ))}
          </div>

          {cliInfo && (
            <div
              style={{
                background: "var(--bg-input)",
                border: `1px solid ${cliInfo.is_floating_z ? "var(--warn)" : "var(--border)"}`,
                borderRadius: 6,
                padding: "6px 8px",
                fontSize: 11,
                fontFamily: "var(--font-mono)",
              }}
            >
              <div>
                CLI: {cliInfo.layer_count}层 · {cliInfo.size_x_mm}×{cliInfo.size_y_mm}mm · Z=[{cliInfo.z_min_mm}, {cliInfo.z_max_mm}] · dz≈{cliInfo.inferred_thickness_um}um
              </div>
              <div style={{ color: "var(--text-muted)" }}>
                Entity IDs: [{cliInfo.closed_entity_ids.join(", ") || "none"}]
                {cliInfo.is_floating_z && <span style={{ color: "var(--warn)", marginLeft: 6 }}>⚠ 悬空起始 Z</span>}
              </div>
            </div>
          )}

          <div className="input-group">
            <select value={selectedPreset} onChange={(e) => setSelectedPreset(e.target.value)}>
              {presets.map((pr) => (
                <option key={pr.key} value={pr.key}>
                  {pr.label}
                </option>
              ))}
            </select>
            <button className="btn" style={{ whiteSpace: "nowrap" }} onClick={() => void handleApplyPreset()}>
              套用预设
            </button>
          </div>

          <div className="grid-2">
            <div className="field-row">
              <label>几何源</label>
              <select
                value={currentPart.geometry_source}
                onChange={(e) => updateCurrentPart({ geometry_source: e.target.value as "cli" | "rect" })}
              >
                <option value="cli">cli (复杂切片)</option>
                <option value="rect">rect (矩形试样)</option>
              </select>
            </div>
            <div className="field-row">
              <label>坐标映射</label>
              <select
                value={currentPart.coordinate_mode}
                onChange={(e) => updateCurrentPart({ coordinate_mode: e.target.value as "keep_magics" | "override" })}
              >
                <option value="keep_magics">keep_magics</option>
                <option value="override">override (基板偏置)</option>
              </select>
            </div>
          </div>

          {currentPart.geometry_source === "cli" ? (
            <>
              <div className="field-row">
                <label>实体 .cli 文件</label>
                <div className="input-group">
                  <input
                    type="text"
                    value={currentPart.cli_file_path}
                    onChange={(e) => updateCurrentPart({ cli_file_path: e.target.value })}
                  />
                  <button className="btn" onClick={() => setPickerTarget({ mode: "cli", target: "cli_cur" })}>
                    浏览
                  </button>
                </div>
              </div>
              <div className="field-row">
                <label>配套支撑 .cli (可选)</label>
                <div className="input-group">
                  <input
                    type="text"
                    value={currentPart.support_cli_file_path}
                    onChange={(e) => updateCurrentPart({ support_cli_file_path: e.target.value })}
                  />
                  <button className="btn" onClick={() => setPickerTarget({ mode: "cli", target: "support_cur" })}>
                    浏览
                  </button>
                </div>
              </div>
            </>
          ) : (
            <div className="grid-2">
              <div className="field-row">
                <label>矩形宽 X (mm)</label>
                <input
                  type="number"
                  step={0.5}
                  value={currentPart.sample_size_x_mm}
                  onChange={(e) => updateCurrentPart({ sample_size_x_mm: Number(e.target.value) || 4 })}
                />
              </div>
              <div className="field-row">
                <label>矩形深 Y (mm)</label>
                <input
                  type="number"
                  step={0.5}
                  value={currentPart.sample_size_y_mm}
                  onChange={(e) => updateCurrentPart({ sample_size_y_mm: Number(e.target.value) || 4 })}
                />
              </div>
              <div className="field-row">
                <label>起始层</label>
                <input
                  type="number"
                  min={1}
                  value={currentPart.layer_start}
                  onChange={(e) => updateCurrentPart({ layer_start: Number(e.target.value) || 1 })}
                />
              </div>
              <div className="field-row">
                <label>终止层</label>
                <input
                  type="number"
                  min={1}
                  value={currentPart.layer_end}
                  onChange={(e) => updateCurrentPart({ layer_end: Number(e.target.value) || 1 })}
                />
              </div>
            </div>
          )}

          <div className="grid-2">
            <div className="field-row">
              <label>中心 X (mm)</label>
              <input
                type="number"
                step={1}
                disabled={currentPart.geometry_source === "cli" && currentPart.coordinate_mode === "keep_magics"}
                value={currentPart.cx_mm}
                onChange={(e) => updateCurrentPart({ cx_mm: Number(e.target.value) || 0 })}
              />
            </div>
            <div className="field-row">
              <label>中心 Y (mm)</label>
              <input
                type="number"
                step={1}
                disabled={currentPart.geometry_source === "cli" && currentPart.coordinate_mode === "keep_magics"}
                value={currentPart.cy_mm}
                onChange={(e) => updateCurrentPart({ cy_mm: Number(e.target.value) || 0 })}
              />
            </div>
            <div className="field-row">
              <label>熔融策略 (1线/2矩点/3蜂点/4外回/5内回)</label>
              <select
                value={currentPart.melt_strategy}
                onChange={(e) => updateCurrentPart({ melt_strategy: Number(e.target.value) || 1 })}
              >
                <option value={1}>1 = 隔行/平行线扫</option>
                <option value={2}>2 = 矩形网格点熔</option>
                <option value={3}>3 = 蜂窝六角点熔</option>
                <option value={4}>4 = 回形线(外→内)</option>
                <option value={5}>5 = 回形线(内→外)</option>
              </select>
            </div>
            <div className="field-row">
              <label>纯度约束</label>
              <select
                value={currentPart.pure_scan_mode}
                onChange={(e) => updateCurrentPart({ pure_scan_mode: e.target.value as PartConfigForm["pure_scan_mode"] })}
              >
                <option value="adaptive">adaptive (混合)</option>
                <option value="full_spot">full_spot (全点熔)</option>
                <option value="full_line">full_line (全线扫)</option>
              </select>
            </div>
            <div className="field-row">
              <label>填充功率 (W)</label>
              <input
                type="number"
                step={5}
                value={currentPart.power_hatch_w}
                onChange={(e) => updateCurrentPart({ power_hatch_w: Number(e.target.value) || 0 })}
              />
            </div>
            {currentPart.melt_strategy === 2 || currentPart.melt_strategy === 3 ? (
              <div className="field-row">
                <label>点熔驻留时间 (s)</label>
                <input
                  type="text"
                  value={currentPart.spot_dwell_time_s.join(",")}
                  onChange={(e) =>
                    updateCurrentPart({ spot_dwell_time_s: parseFloatListInput(e.target.value, [0.002]) })
                  }
                />
              </div>
            ) : (
              <div className="field-row">
                <label>线扫速度 (mm/s)</label>
                <input
                  type="number"
                  step={25}
                  value={currentPart.scan_speed_hatch_mm_s}
                  onChange={(e) => updateCurrentPart({ scan_speed_hatch_mm_s: Number(e.target.value) || 100 })}
                />
              </div>
            )}
            <div className="field-row">
              <label>扫描线间距 h (mm)</label>
              <input
                type="number"
                step={0.02}
                value={currentPart.line_offset_hatch_mm}
                onChange={(e) => updateCurrentPart({ line_offset_hatch_mm: Number(e.target.value) || 0.1 })}
              />
            </div>
            <div className="field-row">
              <label>可编辑 CSV 导出层</label>
              <input
                type="text"
                value={currentPart.export_editable_vectors}
                onChange={(e) => updateCurrentPart({ export_editable_vectors: e.target.value })}
              />
            </div>
          </div>

          <div className="check-row">
            <label className="check-label">
              <input
                type="checkbox"
                checked={currentPart.switch_contour === 1}
                onChange={(e) => updateCurrentPart({ switch_contour: e.target.checked ? 1 : 0 })}
              />
              开启轮廓扫描
            </label>
            <label className="check-label">
              <input
                type="checkbox"
                checked={currentPart.switch_adaptive_zoning === 1}
                onChange={(e) => updateCurrentPart({ switch_adaptive_zoning: e.target.checked ? 1 : 0 })}
              />
              6分区特征识别
            </label>
          </div>

          <details className="details-group">
            <summary>高级分组 1：跳线/跳点轮次、层间旋转与冷却等待</summary>
            <div className="details-body grid-3">
              <div className="field-row">
                <label>跳线步数</label>
                <input type="number" min={1} value={currentPart.line_order_hatch} onChange={(e) => updateCurrentPart({ line_order_hatch: Number(e.target.value) || 1 })} />
              </div>
              <div className="field-row">
                <label>点距 X/Y (mm)</label>
                <input type="number" step={0.02} value={currentPart.spot_offset_x_mm} onChange={(e) => updateCurrentPart({ spot_offset_x_mm: Number(e.target.value) || 0.1, spot_offset_y_mm: Number(e.target.value) || 0.1 })} />
              </div>
              <div className="field-row">
                <label>层间旋转步长(°)</label>
                <input type="number" value={currentPart.interlayer_rotate_step_deg} onChange={(e) => updateCurrentPart({ interlayer_rotate_step_deg: Number(e.target.value) || 0 })} />
              </div>
              <div className="field-row">
                <label>轮次末冷却 (s)</label>
                <input type="number" step={0.005} value={currentPart.wait_after_round_s} onChange={(e) => updateCurrentPart({ wait_after_round_s: Number(e.target.value) || 0 })} />
              </div>
              <div className="field-row">
                <label>隔行模式</label>
                <select value={currentPart.line_interlace_mode} onChange={(e) => updateCurrentPart({ line_interlace_mode: e.target.value as "sequential" | "halving" })}>
                  <option value="sequential">sequential</option>
                  <option value="halving">halving (对半插空)</option>
                </select>
              </div>
              <div className="field-row">
                <label>点熔轮次跳步 X</label>
                <input type="number" min={1} value={currentPart.spot_order_x} onChange={(e) => updateCurrentPart({ spot_order_x: Number(e.target.value) || 1 })} />
              </div>
            </div>
          </details>

          <details className="details-group">
            <summary>高级分组 2：轮廓补偿、实体支撑ID与支撑参数</summary>
            <div className="details-body grid-3">
              <div className="field-row">
                <label>轮廓功率 (W)</label>
                <input type="number" value={currentPart.power_contour_w} onChange={(e) => updateCurrentPart({ power_contour_w: Number(e.target.value) || 0 })} />
              </div>
              <div className="field-row">
                <label>轮廓速度 (mm/s)</label>
                <input type="number" value={currentPart.scan_speed_contour_mm_s} onChange={(e) => updateCurrentPart({ scan_speed_contour_mm_s: Number(e.target.value) || 1 })} />
              </div>
              <div className="field-row">
                <label>光斑补偿 (mm)</label>
                <input type="number" step={0.01} value={currentPart.beam_compensation_mm} onChange={(e) => updateCurrentPart({ beam_compensation_mm: Number(e.target.value) || 0 })} />
              </div>
              <div className="field-row">
                <label>支撑实体 IDs</label>
                <input
                  type="text"
                  placeholder="如 2,3"
                  value={currentPart.support_entity_ids.join(",")}
                  onChange={(e) =>
                    updateCurrentPart({
                      support_entity_ids: e.target.value
                        .split(",")
                        .map((s) => Number(s.trim()))
                        .filter((n) => Number.isInteger(n)),
                    })
                  }
                />
              </div>
              <div className="field-row">
                <label>支撑功率 (W)</label>
                <input type="number" value={currentPart.power_support_w} onChange={(e) => updateCurrentPart({ power_support_w: Number(e.target.value) || 0 })} />
              </div>
              <div className="field-row">
                <label>支撑速度 (mm/s)</label>
                <input type="number" value={currentPart.scan_speed_support_mm_s} onChange={(e) => updateCurrentPart({ scan_speed_support_mm_s: Number(e.target.value) || 1 })} />
              </div>
            </div>
          </details>

          <details className="details-group">
            <summary>高级分组 3：上下表面、薄壁中轴与分区优化器开关</summary>
            <div className="details-body grid-3">
              <div className="field-row">
                <label>Downskin 功率</label>
                <input type="number" value={currentPart.downskin_power_w} onChange={(e) => updateCurrentPart({ downskin_power_w: Number(e.target.value) || 0 })} />
              </div>
              <div className="field-row">
                <label>Upskin 功率</label>
                <input type="number" value={currentPart.upskin_power_w} onChange={(e) => updateCurrentPart({ upskin_power_w: Number(e.target.value) || 0 })} />
              </div>
              <div className="field-row">
                <label>薄壁阈值 (mm)</label>
                <input type="number" step={0.05} value={currentPart.thinwall_threshold_mm} onChange={(e) => updateCurrentPart({ thinwall_threshold_mm: Number(e.target.value) || 0.25 })} />
              </div>
              <div className="field-row">
                <label>薄壁策略</label>
                <select value={currentPart.thinwall_strategy} onChange={(e) => updateCurrentPart({ thinwall_strategy: e.target.value as "medial" | "spot" })}>
                  <option value="medial">medial (Voronoi 中轴)</option>
                  <option value="spot">spot (定点数点熔)</option>
                </select>
              </div>
              <div className="field-row">
                <label>短线门槛 (mm)</label>
                <input type="number" step={0.01} value={currentPart.short_vec_min_len_mm} onChange={(e) => updateCurrentPart({ short_vec_min_len_mm: Number(e.target.value) || 0.05 })} />
              </div>
              <div className="field-row">
                <label>核心合层</label>
                <input type="number" min={1} value={currentPart.core_combine_layers} onChange={(e) => updateCurrentPart({ core_combine_layers: Number(e.target.value) || 1 })} />
              </div>
            </div>
            <div className="check-row" style={{ marginTop: 6 }}>
              <label className="check-label">
                <input type="checkbox" checked={currentPart.switch_monotone_decomp === 1} onChange={(e) => updateCurrentPart({ switch_monotone_decomp: e.target.checked ? 1 : 0 })} />
                单调域拆岛
              </label>
              <label className="check-label">
                <input type="checkbox" checked={currentPart.switch_tsp_sort === 1} onChange={(e) => updateCurrentPart({ switch_tsp_sort: e.target.checked ? 1 : 0 })} />
                TSP 排序
              </label>
              <label className="check-label">
                <input type="checkbox" checked={currentPart.switch_upwind_sort === 1} onChange={(e) => updateCurrentPart({ switch_upwind_sort: e.target.checked ? 1 : 0 })} />
                逆风带序
              </label>
              <label className="check-label">
                <input type="checkbox" checked={currentPart.switch_short_vec_control === 1} onChange={(e) => updateCurrentPart({ switch_short_vec_control: e.target.checked ? 1 : 0 })} />
                短线热控
              </label>
            </div>
          </details>

          <details className="details-group">
            <summary>DoE 正交实验矩阵一键扩展（基于当前零件）</summary>
            <div className="details-body">
              <div className="grid-3">
                <div className="field-row">
                  <label>行数 (ΔP)</label>
                  <input type="number" min={1} max={8} value={doeRows} onChange={(e) => setDoeRows(Number(e.target.value) || 1)} />
                </div>
                <div className="field-row">
                  <label>列数 (Δv/τ)</label>
                  <input type="number" min={1} max={8} value={doeCols} onChange={(e) => setDoeCols(Number(e.target.value) || 1)} />
                </div>
                <div className="field-row">
                  <label>间距 X/Y (mm)</label>
                  <input type="number" step={1} value={doeGapX} onChange={(e) => { const v = Number(e.target.value) || 2; setDoeGapX(v); setDoeGapY(v); }} />
                </div>
                <div className="field-row">
                  <label>ΔPower/行 (W)</label>
                  <input type="number" step={5} value={doeDeltaPower} onChange={(e) => setDoeDeltaPower(Number(e.target.value) || 0)} />
                </div>
                <div className="field-row">
                  <label>ΔSpeed 或 Dwell</label>
                  <input type="number" step={10} value={doeDeltaSpeed} onChange={(e) => setDoeDeltaSpeed(Number(e.target.value) || 0)} />
                </div>
              </div>
              <div className="grid-2">
                <button className="btn" onClick={() => void handleGenerateDoe(true)}>生成并替换列表</button>
                <button className="btn" onClick={() => void handleGenerateDoe(false)}>生成并追加零件</button>
              </div>
            </div>
          </details>
        </div>
      </div>

      <div className="config-footer">
        <button className="btn" disabled={busy} onClick={() => void saveAndPreview(false)}>
          保存 CSV 并刷新排布
        </button>
        <button className="btn primary" disabled={busy} onClick={() => void saveAndPreview(true)}>
          保存并立即编译
        </button>
      </div>

      {pickerTarget && (
        <FsPickerModal
          mode={pickerTarget.mode}
          initialPath={csvPath}
          onClose={() => setPickerTarget(null)}
          onSelect={(sel) => {
            const tgt = pickerTarget.target;
            setPickerTarget(null);
            if (tgt === "csv_load") {
              void loadFromPathOrDefault(sel);
            } else if (tgt === "csv_save") {
              setCsvPath(sel);
            } else if (tgt === "cli_add") {
              void handleAddCliPart(sel);
            } else if (tgt === "cli_cur") {
              updateCurrentPart({ cli_file_path: sel });
            } else if (tgt === "support_cur") {
              updateCurrentPart({ support_cli_file_path: sel });
            }
          }}
        />
      )}
    </aside>
  );
};
