import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  exportTemplateCsv,
  fetchHealth,
  fetchLayerData,
  fetchLayoutPreview,
  openProjectDir,
  shutdownServer,
  startBuildJob,
} from "./api";
import { ConfigEditorPanel, type ConfigEditorHandle } from "./components/ConfigEditorPanel";
import { ConfirmModal } from "./components/ConfirmModal";
import { FsPickerModal } from "./components/FsPickerModal";
import { IconChevronDown, IconChevronUp, IconPause, IconPlay } from "./components/Icons";
import { NewProjectWizardModal } from "./components/NewProjectWizardModal";
import { RightWorkbenchDrawer, type RightDrawerTab } from "./components/RightWorkbenchDrawer";
import { ThreeViewport, vectorKeyOf, type ViewportHandle } from "./components/ThreeViewport";
import type {
  CameraPreset,
  ColorMode,
  LayerQueryResponse,
  LayoutPreviewResponse,
  LogEntry,
  PickedVectorInfo,
  ProjectOpenResponse,
  RoiBoxLocal,
  SchemeMetrics,
  StackMode,
  ViewMode,
  ZoneKey,
} from "./types";
import { ZONE_META } from "./types";

const ALL_ZONES_ON: Record<ZoneKey, boolean> = {
  contour: true,
  core: true,
  downskin: true,
  upskin: true,
  thinwall: true,
  support: true,
};

export const App: React.FC = () => {
  const viewportRef = useRef<ViewportHandle | null>(null);
  const configEditorRef = useRef<ConfigEditorHandle | null>(null);
  const logSeqRef = useRef(1);
  const buildEventSourceRef = useRef<EventSource | null>(null);
  const benchmarkEventSourceRef = useRef<EventSource | null>(null);
  const [shuttingDown, setShuttingDown] = useState(false);
  const [confirmExitOpen, setConfirmExitOpen] = useState(false);

  const [version, setVersion] = useState("2.0.0");
  const [csvPath, setCsvPath] = useState("templates/SolidifyX_v2.0_Template.csv");
  const [outputRoot, setOutputRoot] = useState("output");
  const [projectName, setProjectName] = useState("");
  const [allowCollision, setAllowCollision] = useState(true);
  const [exportAllSemantics, setExportAllSemantics] = useState(true);
  const [building, setBuilding] = useState(false);
  const [buildProgress, setBuildProgress] = useState<{ done: number; total: number } | null>(null);

  const [pickerMode, setPickerMode] = useState<"csv" | "project" | null>(null);
  const [project, setProject] = useState<ProjectOpenResponse | null>(null);
  const [layoutPreview, setLayoutPreview] = useState<LayoutPreviewResponse | null>(null);
  const [displayMode, setDisplayMode] = useState<"toolpath" | "layout">("toolpath");

  const [viewMode, setViewMode] = useState<ViewMode>("3d");
  const viewModeRef = useRef<ViewMode>(viewMode);
  viewModeRef.current = viewMode;
  const [stackMode, setStackMode] = useState<StackMode>("cutaway3d");
  const [partFilter, setPartFilter] = useState<number | "all">("all");
  const [activeLayer, setActiveLayer] = useState(1);
  const [rangeStart, setRangeStart] = useState(1);
  const [rangeEnd, setRangeEnd] = useState(1);
  const [ghostPrev, setGhostPrev] = useState(true);
  const [lowerOpacity, setLowerOpacity] = useState(0.20);
  const [lowerContourOnly, setLowerContourOnly] = useState(true);
  const [zScale, setZScale] = useState(12);
  const [colorMode, setColorMode] = useState<ColorMode>("zone");
  const [visibleZones, setVisibleZones] = useState<Record<ZoneKey, boolean>>(ALL_ZONES_ON);
  const [showSpots, setShowSpots] = useState(true);
  const [showJumps, setShowJumps] = useState(false);
  const [showArrows, setShowArrows] = useState(false);

  const [layerData, setLayerData] = useState<LayerQueryResponse | null>(null);
  const [playbackRatio, setPlaybackRatio] = useState(1.0);
  const [playing, setPlaying] = useState(false);

  const [drawerOpen, setDrawerOpen] = useState(false);
  const [logFilter, setLogFilter] = useState<"ALL" | "WARN" | "ERROR">("ALL");
  const [logs, setLogs] = useState<LogEntry[]>([]);

  // Stage 2 交互配置、选区编辑、跨层规则与五维评测状态
  const [configOpen, setConfigOpen] = useState(false);
  const [wizardOpen, setWizardOpen] = useState(false);
  const [selectedLayoutPartId, setSelectedLayoutPartId] = useState<number | null>(1);
  const [rightOpen, setRightOpen] = useState(false);
  const [rightTab, setRightTab] = useState<RightDrawerTab>("edit");
  const [selectedVectors, setSelectedVectors] = useState<PickedVectorInfo[]>([]);
  const [roiBox, setRoiBox] = useState<RoiBoxLocal | null>(null);
  const [roiToolActive, setRoiToolActive] = useState(false);
  const [includeDisabled, setIncludeDisabled] = useState(false);
  const [layerReloadSeq, setLayerReloadSeq] = useState(0);
  const [benchmarkRecords, setBenchmarkRecords] = useState<SchemeMetrics[]>([]);
  const [benchmarkRunning, setBenchmarkRunning] = useState(false);

  const pushLog = (level: "INFO" | "WARN" | "ERROR", message: string, ts?: string) => {
    const stamp = ts || new Date().toTimeString().slice(0, 8);
    setLogs((prev) => [...prev.slice(-250), { id: logSeqRef.current++, ts: stamp, level, message }]);
  };

  const loadOpenedProject = async (projDir: string) => {
    try {
      const res = await openProjectDir(projDir);
      setProject(res);
      setDisplayMode("toolpath");
      setSelectedVectors([]);
      setRoiBox(null);
      setRoiToolActive(false);
      setBenchmarkRecords([]);
      setLayerData(null);
      const maxLyr = Math.max(1, res.manifest.total_layers || 1);
      setActiveLayer(maxLyr);
      setRangeStart(1);
      setRangeEnd(maxLyr);
      setPartFilter("all");
      setPlaybackRatio(1.0);
      setPlaying(false);
      if (maxLyr > 50) {
        setStackMode("single");
      }
      // 薄样件自动拉高 Z 拉伸倍率方便三维审查
      const totalH = res.layer_z_mm[String(maxLyr)] || maxLyr * 0.03;
      const autoScale = totalH > 0 ? Math.max(1, Math.min(24, Math.round(12 / totalH))) : 8;
      setZScale(autoScale);
      pushLog(
        res.audit_report.passed ? "INFO" : "ERROR",
        `已加载工程 [${res.project_name}]：${maxLyr} 层，总轨迹 ${res.audit_report.total_vectors} 条，审计 ${res.audit_report.passed ? "PASS" : "FAIL"}`
      );
      if (maxLyr > 50) {
        pushLog("INFO", `工程包含 ${maxLyr} 层（> 50 层大件），已默认进入「单层精审」模式以优化内存与加载速度；可手动切至「层区间」或「3D 剖切透视」`);
      }
      setTimeout(() => viewportRef.current?.applyCameraPreset(viewModeRef.current === "2d" ? "top" : "iso"), 80);
    } catch (e) {
      pushLog("ERROR", `打开工程失败: ${e instanceof Error ? e.message : String(e)}`);
    }
  };

  useEffect(() => {
    void (async () => {
      try {
        const h = await fetchHealth();
        setVersion(h.version);
        const qp = new URLSearchParams(window.location.search).get("project");
        const initProj = qp || h.initial_project_dir;
        if (initProj) {
          await loadOpenedProject(initProj);
        } else {
          pushLog("INFO", `SolidifyX ${h.version} 本地 Web 工作台就绪 (工作目录: ${h.cwd})`);
        }
      } catch (e) {
        pushLog("ERROR", `连接后端失败: ${e instanceof Error ? e.message : String(e)}`);
      }
    })();
  }, []);

  const fetchLowerContourOnly = stackMode === "cutaway3d" && lowerContourOnly;

  // 根据模式与当前层自动拉取 2D/3D 轨迹（带防抖与 AbortController 取消过期请求）
  useEffect(() => {
    if (!project || displayMode !== "toolpath") return;
    const ac = new AbortController();
    const total = Math.max(1, project.manifest.total_layers || 1);
    const lyr = Math.max(1, Math.min(total, activeLayer));

    const queryParams =
      stackMode === "cutaway3d"
        ? {
            projectDir: project.project_dir,
            partId: partFilter,
            layerNum: lyr,
            layerStart: 1,
            layerEnd: lyr,
            includeDisabled,
            lowerContourOnly: fetchLowerContourOnly,
            activeLayer: lyr,
            signal: ac.signal,
          }
        : stackMode === "range"
          ? { projectDir: project.project_dir, partId: partFilter, layerNum: lyr, layerStart: rangeStart, layerEnd: rangeEnd, includeDisabled, signal: ac.signal }
          : { projectDir: project.project_dir, partId: partFilter, layerNum: lyr, includePrev: ghostPrev, includeDisabled, signal: ac.signal };

    const delayMs = stackMode === "cutaway3d" ? 80 : 35;
    const timer = window.setTimeout(() => {
      void fetchLayerData(queryParams)
        .then((res) => {
          if (!ac.signal.aborted) setLayerData(res);
        })
        .catch((e) => {
          if (ac.signal.aborted || (e instanceof DOMException && e.name === "AbortError")) return;
          pushLog("ERROR", `读取层轨迹失败: ${e instanceof Error ? e.message : String(e)}`);
        });
    }, delayMs);

    return () => {
      window.clearTimeout(timer);
      ac.abort();
    };
  }, [project, displayMode, stackMode, partFilter, activeLayer, rangeStart, rangeEnd, ghostPrev, includeDisabled, fetchLowerContourOnly, layerReloadSeq]);

  // 键盘左右键快速切换层号
  useEffect(() => {
    const onKey = (ev: KeyboardEvent) => {
      if (ev.altKey || ev.ctrlKey || ev.metaKey) return;
      const tgt = ev.target as HTMLElement | null;
      if (
        tgt instanceof HTMLInputElement ||
        tgt instanceof HTMLSelectElement ||
        tgt instanceof HTMLTextAreaElement ||
        tgt?.isContentEditable
      ) {
        return;
      }
      if (!project || displayMode === "layout" || pickerMode || wizardOpen || confirmExitOpen) return;
      const maxL = Math.max(1, project.manifest.total_layers || 1);
      if (ev.key === "ArrowLeft") {
        setActiveLayer((v) => Math.max(1, v - 1));
      } else if (ev.key === "ArrowRight") {
        setActiveLayer((v) => Math.min(maxL, v + 1));
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [project, displayMode, pickerMode, wizardOpen, confirmExitOpen]);

  // 时序回放动画循环
  useEffect(() => {
    if (!playing) return;
    const timer = window.setInterval(() => {
      setPlaybackRatio((prev) => {
        if (prev >= 1.0) {
          setPlaying(false);
          return 1.0;
        }
        return Math.min(1.0, prev + 0.02);
      });
    }, 33);
    return () => window.clearInterval(timer);
  }, [playing]);

  const handlePreviewLayout = async () => {
    try {
      const rep = await fetchLayoutPreview(csvPath);
      setLayoutPreview(rep);
      setDisplayMode("layout");
      setViewMode("2d");
      pushLog(rep.has_severe_collision ? "WARN" : "INFO", `[排布预览] ${rep.summary}${rep.floating_z_warning ? "\n" + rep.floating_z_warning : ""}`);
      setTimeout(() => viewportRef.current?.applyCameraPreset("top"), 60);
    } catch (e) {
      pushLog("ERROR", `排布预览失败: ${e instanceof Error ? e.message : String(e)}`);
    }
  };

  const handleExportTemplate = async () => {
    try {
      const out = await exportTemplateCsv("output/SolidifyX_Template_Custom.csv");
      setCsvPath(out.csv_path);
      pushLog("INFO", `已导出标准配置模板: ${out.csv_path}`);
    } catch (e) {
      pushLog("ERROR", `导出模板失败: ${e instanceof Error ? e.message : String(e)}`);
    }
  };

  const closeEventSource = (kind?: "build" | "benchmark") => {
    if (!kind || kind === "build") {
      if (buildEventSourceRef.current) {
        buildEventSourceRef.current.close();
        buildEventSourceRef.current = null;
      }
    }
    if (!kind || kind === "benchmark") {
      if (benchmarkEventSourceRef.current) {
        benchmarkEventSourceRef.current.close();
        benchmarkEventSourceRef.current = null;
      }
    }
  };

  useEffect(() => {
    return () => {
      closeEventSource();
    };
  }, []);

  const attachJobStream = (jobId: string, kind: "build" | "benchmark") => {
    closeEventSource(kind);
    const refSlot = kind === "build" ? buildEventSourceRef : benchmarkEventSourceRef;
    const es = new EventSource(`/api/build/stream/${jobId}`);
    refSlot.current = es;
    const closeCurrent = () => {
      es.close();
      if (refSlot.current === es) {
        refSlot.current = null;
      }
    };
    es.onmessage = (msg) => {
      let evt: Record<string, unknown>;
      try {
        evt = JSON.parse(msg.data) as Record<string, unknown>;
      } catch {
        return;
      }
      if (evt.event === "log") {
        pushLog(evt.level as "INFO" | "WARN" | "ERROR", String(evt.message), String(evt.ts || ""));
      } else if (evt.event === "layer") {
        setBuildProgress({
          done: Number(evt.done_layers || 0),
          total: Number(evt.total_layers || 1),
        });
      } else if (evt.event === "done") {
        closeCurrent();
        setBuilding(false);
        if (!evt.aborted && typeof evt.project_dir === "string") {
          void loadOpenedProject(evt.project_dir);
        }
      } else if (evt.event === "benchmark_done") {
        closeCurrent();
        setBenchmarkRunning(false);
        setBenchmarkRecords((evt.records as SchemeMetrics[]) || []);
        setRightOpen(true);
        setRightTab("eval");
      } else if (evt.event === "error") {
        closeCurrent();
        if (kind === "build") setBuilding(false);
        else setBenchmarkRunning(false);
      }
    };
    es.onerror = () => {
      closeCurrent();
      pushLog("WARN", `${kind === "build" ? "编译" : "消融评测"} SSE 实时日志流连接中断或已断开 (${jobId})`);
      if (kind === "build") setBuilding(false);
      else setBenchmarkRunning(false);
    };
  };

  const executeShutdown = async () => {
    if (shuttingDown) return;
    setShuttingDown(true);
    closeEventSource();
    try {
      await shutdownServer();
      pushLog("INFO", "已请求退出 SolidifyX 本地工作台服务，可安全关闭此浏览器标签页。");
      window.close();
    } catch (e) {
      setShuttingDown(false);
      pushLog("ERROR", `退出工作台失败: ${e instanceof Error ? e.message : String(e)}`);
    }
  };

  const handleStartBuild = async (overrideCsv?: string) => {
    closeEventSource("build");
    setBuilding(true);
    setBuildProgress(null);
    try {
      const { job_id } = await startBuildJob({
        csv_path: overrideCsv || csvPath,
        output_root: outputRoot || "output",
        project_name: projectName.trim() || undefined,
        allow_collision: allowCollision,
        force_export_all_vectors: exportAllSemantics,
      });
      attachJobStream(job_id, "build");
    } catch (e) {
      setBuilding(false);
      pushLog("ERROR", `启动编译失败: ${e instanceof Error ? e.message : String(e)}`);
    }
  };

  const totalLayers = Math.max(1, project?.manifest.total_layers || 1);
  const partIds = project ? Object.keys(project.manifest.parts).map(Number).sort((a, b) => a - b) : [];
  const audit = project?.audit_report;
  const shownLogs = logs.filter((l) => logFilter === "ALL" || l.level === logFilter);
  const selectedVecKeys = useMemo(() => selectedVectors.map(vectorKeyOf), [selectedVectors]);
  const activeGasAngle = useMemo(() => {
    const lpPart = layoutPreview?.parts[0];
    if (lpPart && typeof lpPart.gas_flow_angle_deg === "number") return lpPart.gas_flow_angle_deg;
    const firstPart = project ? Object.values(project.manifest.parts)[0] : undefined;
    return firstPart?.gas_flow_angle_deg ?? 0;
  }, [layoutPreview, project]);
  const lastLog = logs[logs.length - 1];

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand">
          <span className="brand-title">SolidifyX</span>
          <span className="badge">v{version}</span>
          {project && (
            <span className="badge">
              {project.project_name} · {totalLayers} 层 ({project.manifest.base_plate_x_mm}×{project.manifest.base_plate_y_mm} mm)
            </span>
          )}
          {audit && (
            <span className={`badge ${audit.passed ? "pass" : "fail"}`}>
              AUDIT {audit.passed ? "PASS" : `FAIL (${audit.errors.length})`}
            </span>
          )}
        </div>

        <div className="toolbar-group">
          <div className="seg-btn">
            <button
              className={viewMode === "2d" ? "active" : ""}
              onClick={() => setViewMode("2d")}
            >
              2D 正交审图
            </button>
            <button
              className={viewMode === "3d" ? "active" : ""}
              onClick={() => setViewMode("3d")}
            >
              3D 立体轨道
            </button>
          </div>
          {(
            [
              ["iso", "等轴测"],
              ["top", "俯视"],
              ["front", "前视"],
              ["right", "右视"],
              ["fit", "适配"],
            ] as [CameraPreset, string][]
          ).map(([preset, lbl]) => (
            <button
              key={preset}
              className="btn"
              onClick={() => viewportRef.current?.applyCameraPreset(preset)}
            >
              {lbl}
            </button>
          ))}
          <button
            className={`btn ${rightOpen ? "primary" : ""}`}
            onClick={() => setRightOpen((v) => !v)}
          >
            精调与评估{selectedVectors.length > 0 ? ` (${selectedVectors.length})` : ""}
          </button>
          <button
            className="btn"
            disabled={shuttingDown}
            onClick={() => setConfirmExitOpen(true)}
          >
            {shuttingDown ? "正在退出..." : "退出工作台"}
          </button>
        </div>
      </header>

      <div className="main-area">
        {configOpen ? (
          <ConfigEditorPanel
            ref={configEditorRef}
            initialCsvPath={csvPath}
            onClose={() => setConfigOpen(false)}
            onLog={pushLog}
            onActivePartIdChange={(pid) => setSelectedLayoutPartId(pid)}
            onLayoutPreviewChange={(preview, fitTop) => {
              setLayoutPreview(preview);
              setDisplayMode("layout");
              if (fitTop) {
                setViewMode("2d");
                setTimeout(() => viewportRef.current?.applyCameraPreset("top"), 60);
              }
            }}
            onConfigSaved={(res) => {
              setCsvPath(res.csv_path);
              if (res.layout_preview) {
                setLayoutPreview(res.layout_preview);
                setDisplayMode("layout");
                setViewMode("2d");
                setTimeout(() => viewportRef.current?.applyCameraPreset("top"), 60);
              }
            }}
            onCompileSaved={(savedCsv) => {
              setCsvPath(savedCsv);
              setConfigOpen(false);
              void handleStartBuild(savedCsv);
            }}
          />
        ) : (
          <aside className="sidebar">
          <div className="card">
            <div className="card-title">
              <span>工程构建与打开</span>
              {project && (
                <div className="seg-btn">
                  <button
                    className={displayMode === "toolpath" ? "active" : ""}
                    onClick={() => setDisplayMode("toolpath")}
                  >
                    轨迹
                  </button>
                  <button
                    className={displayMode === "layout" ? "active" : ""}
                    onClick={() => setDisplayMode("layout")}
                  >
                    排布
                  </button>
                </div>
              )}
            </div>

            <div className="field-row">
              <label>配置 CSV 路径</label>
              <div className="input-group">
                <input type="text" value={csvPath} onChange={(e) => setCsvPath(e.target.value)} />
                <button className="btn" onClick={() => setPickerMode("csv")}>浏览</button>
              </div>
            </div>

            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 6 }}>
              <div className="field-row">
                <label>输出根目录</label>
                <input type="text" value={outputRoot} onChange={(e) => setOutputRoot(e.target.value)} />
              </div>
              <div className="field-row">
                <label>工程目录名(可选)</label>
                <input
                  type="text"
                  placeholder="默认取 CSV 名"
                  value={projectName}
                  onChange={(e) => setProjectName(e.target.value)}
                />
              </div>
            </div>

            <div className="check-row">
              <label className="check-label">
                <input
                  type="checkbox"
                  checked={!allowCollision}
                  onChange={(e) => setAllowCollision(!e.target.checked)}
                />
                严重碰撞严格中止
              </label>
              <label className="check-label" title="输出全层 EditableVectors 以在 3D 视口保留 6 大分区语义色">
                <input
                  type="checkbox"
                  checked={exportAllSemantics}
                  onChange={(e) => setExportAllSemantics(e.target.checked)}
                />
                保留全层分区语义
              </label>
            </div>

            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 6 }}>
              <button
                className="btn primary"
                style={{ gridColumn: "1 / -1" }}
                onClick={() => setWizardOpen(true)}
              >
                + 从 .cli 新建工程
              </button>
              <button className="btn" onClick={() => void handlePreviewLayout()}>
                预览基板排布
              </button>
              <button className="btn primary" disabled={building} onClick={() => void handleStartBuild()}>
                {building ? "编译中..." : "编译并审计"}
              </button>
              <button
                className="btn"
                onClick={() => {
                  setConfigOpen(true);
                  setDisplayMode("layout");
                  setViewMode("2d");
                }}
              >
                可视化配置 CSV
              </button>
              <button className="btn" onClick={() => setPickerMode("project")}>
                打开已有工程
              </button>
              <button className="btn" onClick={() => void handleExportTemplate()}>
                导出模板 CSV
              </button>
              <button
                className="btn"
                onClick={() => {
                  setRightOpen(true);
                  setRightTab("eval");
                }}
              >
                五维指标 / 消融
              </button>
            </div>
          </div>

          <div className="card">
            <div className="card-title">
              <span>分层与三维剖切审查</span>
              {project && (
                <span style={{ fontFamily: "var(--font-mono)", fontSize: 11, color: "var(--accent)" }}>
                  Z={(project.layer_z_mm[String(activeLayer)] || 0).toFixed(3)} mm
                </span>
              )}
            </div>

            <div className="field-row">
              <label>零件范围</label>
              <select
                value={String(partFilter)}
                onChange={(e) =>
                  setPartFilter(e.target.value === "all" ? "all" : Number(e.target.value))
                }
              >
                <option value="all">全部零件（全局基板装配）</option>
                {partIds.map((pid) => (
                  <option key={pid} value={pid}>
                    零件 Part {pid}
                  </option>
                ))}
              </select>
            </div>

            <div className="seg-btn" style={{ width: "100%" }}>
              {(
                [
                  ["cutaway3d", "3D 剖切透视"],
                  ["single", "单层精审"],
                  ["range", "层区间"],
                ] as [StackMode, string][]
              ).map(([m, lbl]) => (
                <button
                  key={m}
                  style={{ flex: 1 }}
                  className={stackMode === m ? "active" : ""}
                  onClick={() => setStackMode(m)}
                >
                  {lbl}
                </button>
              ))}
            </div>

            {stackMode !== "range" ? (
              <div className="field-row">
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <label>当前审图顶层 (键盘 ← / →)</label>
                  <div className="input-group" style={{ width: 120 }}>
                    <button
                      className="btn"
                      style={{ padding: "2px 7px" }}
                      onClick={() => setActiveLayer((v) => Math.max(1, v - 1))}
                    >
                      -
                    </button>
                    <input
                      type="number"
                      min={1}
                      max={totalLayers}
                      value={activeLayer}
                      onChange={(e) => setActiveLayer(Math.max(1, Math.min(totalLayers, Number(e.target.value) || 1)))}
                    />
                    <button
                      className="btn"
                      style={{ padding: "2px 7px" }}
                      onClick={() => setActiveLayer((v) => Math.min(totalLayers, v + 1))}
                    >
                      +
                    </button>
                  </div>
                </div>
                <input
                  type="range"
                  min={1}
                  max={totalLayers}
                  value={activeLayer}
                  onChange={(e) => setActiveLayer(Number(e.target.value))}
                />
              </div>
            ) : (
              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 6 }}>
                <div className="field-row">
                  <label>起始层</label>
                  <input
                    type="number"
                    min={1}
                    max={rangeEnd}
                    value={rangeStart}
                    onChange={(e) => setRangeStart(Math.max(1, Math.min(rangeEnd, Number(e.target.value) || 1)))}
                  />
                </div>
                <div className="field-row">
                  <label>终止层</label>
                  <input
                    type="number"
                    min={rangeStart}
                    max={totalLayers}
                    value={rangeEnd}
                    onChange={(e) => setRangeEnd(Math.max(rangeStart, Math.min(totalLayers, Number(e.target.value) || totalLayers)))}
                  />
                </div>
              </div>
            )}

            {stackMode === "single" && (
              <label className="check-label">
                <input type="checkbox" checked={ghostPrev} onChange={(e) => setGhostPrev(e.target.checked)} />
                叠加前一层半透明残影 (Layer k-1)
              </label>
            )}

            {(stackMode === "cutaway3d" || (stackMode === "single" && ghostPrev)) && (
              <div className="field-row">
                <div style={{ display: "flex", justifyContent: "space-between", fontSize: 11 }}>
                  <span style={{ color: "var(--text-muted)" }}>
                    下层透明度 ({Math.round(lowerOpacity * 100)}%)
                  </span>
                  <label className="check-label" style={{ fontSize: 11 }}>
                    <input
                      type="checkbox"
                      checked={lowerContourOnly}
                      onChange={(e) => setLowerContourOnly(e.target.checked)}
                    />
                    下层仅显外壳/支撑
                  </label>
                </div>
                <input
                  type="range"
                  min={0.05}
                  max={0.60}
                  step={0.05}
                  value={lowerOpacity}
                  onChange={(e) => setLowerOpacity(Number(e.target.value))}
                />
              </div>
            )}

            {viewMode === "3d" && (
              <div className="field-row">
                <label>Z 轴视觉拉伸倍率: {zScale}×</label>
                <input
                  type="range"
                  min={1}
                  max={30}
                  step={1}
                  value={zScale}
                  onChange={(e) => setZScale(Number(e.target.value))}
                />
              </div>
            )}

            <div className="field-row">
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <label>出光时序回放 ({Math.round(playbackRatio * 100)}%)</label>
                <button
                  className="btn"
                  style={{ padding: "2px 8px", fontSize: 11 }}
                  onClick={() => {
                    if (playbackRatio >= 0.99) setPlaybackRatio(0.02);
                    setPlaying((p) => !p);
                  }}
                >
                  {playing ? <><IconPause size={11} /> 暂停</> : <><IconPlay size={11} /> 播放</>}
                </button>
              </div>
              <input
                type="range"
                min={0.01}
                max={1.0}
                step={0.01}
                value={playbackRatio}
                onChange={(e) => {
                  setPlaying(false);
                  setPlaybackRatio(Number(e.target.value));
                }}
              />
            </div>
          </div>

          <div className="card">
            <div className="card-title">
              <span>通道过滤与着色映射</span>
            </div>
            <div className="field-row">
              <select value={colorMode} onChange={(e) => setColorMode(e.target.value as ColorMode)}>
                <option value="zone">按特征分区着色 (Zone)</option>
                <option value="power">按激光功率着色 (Power W)</option>
                <option value="speed">按扫描速度/驻留着色</option>
                <option value="order">按出光执行序着色 (Order)</option>
              </select>
            </div>

            <div className="zone-list">
              {(Object.keys(ZONE_META) as ZoneKey[]).map((zk) => {
                const cnt = layerData?.stats.zone_counts[zk] ?? 0;
                const on = visibleZones[zk];
                return (
                  <button
                    key={zk}
                    className={`zone-chip ${on ? "" : "off"}`}
                    onClick={() => setVisibleZones((p) => ({ ...p, [zk]: !p[zk] }))}
                  >
                    <span style={{ display: "flex", alignItems: "center", gap: 5 }}>
                      <span className="zone-dot" style={{ background: ZONE_META[zk].color }} />
                      {ZONE_META[zk].label.split(" ")[0]}
                    </span>
                    <span style={{ fontFamily: "var(--font-mono)", color: "var(--text-muted)" }}>{cnt}</span>
                  </button>
                );
              })}
            </div>

            <div className="check-row" style={{ marginTop: 2 }}>
              <label className="check-label">
                <input type="checkbox" checked={showSpots} onChange={(e) => setShowSpots(e.target.checked)} />
                点熔点阵
              </label>
              <label className="check-label">
                <input type="checkbox" checked={showJumps} onChange={(e) => setShowJumps(e.target.checked)} />
                空跳连线
              </label>
              <label className="check-label">
                <input type="checkbox" checked={showArrows} onChange={(e) => setShowArrows(e.target.checked)} />
                扫描箭头
              </label>
            </div>
          </div>
          </aside>
        )}

        <ThreeViewport
          ref={viewportRef}
          viewMode={viewMode}
          stackMode={stackMode}
          activeLayer={activeLayer}
          zScale={viewMode === "2d" ? 1 : zScale}
          lowerOpacity={lowerOpacity}
          lowerContourOnly={lowerContourOnly}
          colorMode={colorMode}
          visibleZones={visibleZones}
          showSpots={showSpots}
          showJumps={showJumps}
          showArrows={showArrows}
          playbackRatio={playbackRatio}
          basePlateX={layoutPreview?.base_plate_x_mm || project?.manifest.base_plate_x_mm || 100}
          basePlateY={layoutPreview?.base_plate_y_mm || project?.manifest.base_plate_y_mm || 100}
          gasFlowAngleDeg={activeGasAngle}
          allowLayoutDrag={configOpen}
          layerData={layerData}
          layoutPreview={layoutPreview}
          displayMode={displayMode}
          selectedVecKeys={selectedVecKeys}
          roiToolActive={roiToolActive}
          activeRoi={roiBox}
          selectedLayoutPartId={selectedLayoutPartId}
          onLayoutPartSelect={(pid) => {
            setSelectedLayoutPartId(pid);
            configEditorRef.current?.selectPartById(pid);
          }}
          onLayoutPartMove={(pid, nextCx, nextCy) => {
            setSelectedLayoutPartId(pid);
            configEditorRef.current?.movePartById(pid, nextCx, nextCy);
          }}
          onSelectionChange={(sel) => {
            setSelectedVectors(sel);
            if (sel.length >= 2) {
              setRightOpen(true);
              setRightTab("edit");
            }
          }}
          onRoiSelected={(roi, matched) => {
            setRoiBox(roi);
            setSelectedVectors(matched);
            setRightOpen(true);
            setRightTab(matched.length > 0 ? "edit" : "rules");
            pushLog(
              "INFO",
              `2D ROI 框选 Part ${roi.part_id} [${roi.xmin_mm}, ${roi.xmax_mm}]×[${roi.ymin_mm}, ${roi.ymax_mm}]：命中 ${matched.length} 条轨迹`
            );
          }}
          onRoiToolChange={(act) => {
            setRoiToolActive(act);
            if (act) {
              setDisplayMode("toolpath");
              setViewMode("2d");
            }
          }}
        />

        {rightOpen && (
          <RightWorkbenchDrawer
            project={project}
            activeLayer={activeLayer}
            partFilter={partFilter}
            layerData={layerData}
            selectedVectors={selectedVectors}
            roiBox={roiBox}
            roiToolActive={roiToolActive}
            includeDisabled={includeDisabled}
            csvPath={csvPath}
            activeTab={rightTab}
            benchmarkRecords={benchmarkRecords}
            benchmarkRunning={benchmarkRunning}
            onTabChange={setRightTab}
            onClose={() => setRightOpen(false)}
            onToggleIncludeDisabled={setIncludeDisabled}
            onQuickSelectVectors={setSelectedVectors}
            onToggleRoiTool={() => {
              const next = !roiToolActive;
              setRoiToolActive(next);
              if (next) {
                setDisplayMode("toolpath");
                setViewMode("2d");
              }
            }}
            onRoiBoxChange={setRoiBox}
            onProjectMutated={(newAudit, msg) => {
              if (newAudit) {
                setProject((prev) => (prev ? { ...prev, audit_report: newAudit } : prev));
              }
              setLayerReloadSeq((s) => s + 1);
              pushLog(newAudit && !newAudit.passed ? "ERROR" : "INFO", msg);
            }}
            onBenchmarkStarted={(jobId) => {
              setBenchmarkRunning(true);
              setDrawerOpen(true);
              attachJobStream(jobId, "benchmark");
            }}
            onLog={pushLog}
          />
        )}
      </div>

      <section className="drawer">
        {building && buildProgress && (
          <div
            className="drawer-progress-line"
            style={{ width: `${Math.min(100, Math.round((buildProgress.done / Math.max(1, buildProgress.total)) * 100))}%` }}
          />
        )}
        <div className="drawer-header" onClick={() => setDrawerOpen((v) => !v)}>
          <div style={{ display: "flex", alignItems: "center", gap: 10, minWidth: 0, flex: 1 }}>
            <span style={{ display: "inline-flex", alignItems: "center", gap: 5, fontWeight: 600, fontSize: 12, whiteSpace: "nowrap" }}>
              {drawerOpen ? <IconChevronDown size={13} /> : <IconChevronUp size={13} />}
              编译与审计日志
            </span>
            {buildProgress && (
              <span className="badge">
                {buildProgress.done}/{buildProgress.total} 层
              </span>
            )}
            <span className="drawer-last-msg">
              {lastLog ? `[${lastLog.ts}] [${lastLog.level}] ${lastLog.message}` : "就绪 · 键盘 ←/→ 切层 · 点击轨迹查看 8 列协议"}
            </span>
          </div>
          <div className="toolbar-group" onClick={(e) => e.stopPropagation()}>
            {(["ALL", "WARN", "ERROR"] as const).map((lvl) => (
              <button
                key={lvl}
                className={`btn ${logFilter === lvl ? "primary" : ""}`}
                style={{ padding: "1px 7px", fontSize: 11 }}
                onClick={() => setLogFilter(lvl)}
              >
                {lvl}
              </button>
            ))}
            <button
              className="btn"
              style={{ padding: "1px 7px", fontSize: 11 }}
              onClick={() => setLogs([])}
            >
              清空
            </button>
            <button
              className="btn"
              style={{ padding: "1px 7px", fontSize: 11 }}
              onClick={() => setDrawerOpen((v) => !v)}
            >
              {drawerOpen ? "收起" : "展开"}
            </button>
          </div>
        </div>
        {drawerOpen && (
          <div className="drawer-body">
            {shownLogs.map((l) => (
              <div key={l.id} className={`log-line log-${l.level}`}>
                [{l.ts}] [{l.level}] {l.message}
              </div>
            ))}
          </div>
        )}
      </section>

      <ConfirmModal
        open={confirmExitOpen}
        title="退出 SolidifyX 工作台"
        message="确定要关闭 SolidifyX 本地工作台服务进程吗？未保存的草稿不会自动写入磁盘。"
        confirmLabel="退出服务"
        danger
        onCancel={() => setConfirmExitOpen(false)}
        onConfirm={() => {
          setConfirmExitOpen(false);
          void executeShutdown();
        }}
      />

      {pickerMode && (
        <FsPickerModal
          mode={pickerMode}
          initialPath={pickerMode === "project" ? project?.project_dir || outputRoot : undefined}
          onClose={() => setPickerMode(null)}
          onSelect={(selected) => {
            setPickerMode(null);
            if (pickerMode === "csv") {
              setCsvPath(selected);
              pushLog("INFO", `已选定配置 CSV: ${selected}`);
            } else {
              void loadOpenedProject(selected);
            }
          }}
        />
      )}
      {wizardOpen && (
        <NewProjectWizardModal
          defaultOutputDir={outputRoot}
          onClose={() => setWizardOpen(false)}
          onLog={pushLog}
          onCreatedForEdit={(res) => {
            setWizardOpen(false);
            setCsvPath(res.csv_path);
            setLayoutPreview(res.layout_preview);
            setDisplayMode("layout");
            setViewMode("2d");
            setConfigOpen(true);
            setTimeout(() => viewportRef.current?.applyCameraPreset("top"), 60);
          }}
          onCreatedForBuild={(res) => {
            setWizardOpen(false);
            setCsvPath(res.csv_path);
            setLayoutPreview(res.layout_preview);
            void handleStartBuild(res.csv_path);
          }}
        />
      )}
    </div>
  );
};
