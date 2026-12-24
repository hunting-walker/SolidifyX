/**
 * SolidifyX v2.0 本地 Web 工作台根组件。
 *
 * 职责概览：
 *  1. 维护全局偏好水合（~/.solidifyx）与防抖持久化，通过 `suppressPrefSaveRef` 避免程序化切视图污染用户偏好；
 *  2. 调度工程打开、排布预览、按零件数动态限流的零抽稀分层轨迹查询（单次 <= 200 切片）及请求序号防竞态；
 *  3. 管理后台编译 / 多策略 Benchmark 的 SSE 实时日志流、逐层播放动画与离开未保存配置的确认保护。
 */
import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  exportTemplateCsv,
  fetchHealth,
  fetchLayerData,
  fetchLayoutPreview,
  fetchUserState,
  openProjectDir,
  recordRecentItem,
  removeRecentItem,
  resetUserPreferences,
  shutdownServer,
  startBuildJob,
  updateUserPreferences,
} from "./api";
import { ConfigEditorPanel, type ConfigEditorHandle } from "./components/ConfigEditorPanel";
import { ConfirmModal } from "./components/ConfirmModal";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { FsPickerModal } from "./components/FsPickerModal";
import { InspectSidebarPanel } from "./components/InspectSidebarPanel";
import { LogStatusDrawer } from "./components/LogStatusDrawer";
import { ModeRail, type RailSection } from "./components/ModeRail";
import { NewProjectWizardModal } from "./components/NewProjectWizardModal";
import { ProjectSidebarPanel } from "./components/ProjectSidebarPanel";
import { RightWorkbenchDrawer, type RightDrawerTab } from "./components/RightWorkbenchDrawer";
import { ThreeViewport, vectorKeyOf, type ViewportHandle } from "./components/ThreeViewport";
import { UserPrefsModal } from "./components/UserPrefsModal";
import { WorkbenchTopbar } from "./components/WorkbenchTopbar";
import type {
  CameraPreset,
  ColorMode,
  LayerQueryResponse,
  LayoutPreviewResponse,
  LogEntry,
  PickedVectorInfo,
  ProjectOpenResponse,
  RecentState,
  RoiBoxLocal,
  RoiDrawTool,
  SchemeMetrics,
  StackMode,
  UserPreferences,
  ViewMode,
  ZoneKey,
} from "./types";

/** 单次分层查询允许的最大层跨度上限（与后端 MAX_LAYER_QUERY_SPAN 保持一致）。 */
const MAX_LAYER_QUERY_SPAN = 50;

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
  const resizeCleanupRef = useRef<(() => void) | null>(null);
  // === 异步防竞态序号与偏好持久化抑制标记 ===
  const fitSeqRef = useRef(0);
  const openSeqRef = useRef(0);
  const previewSeqRef = useRef(0);
  const suppressPrefSaveRef = useRef(false);
  /** 跳过下一次偏好自动回写，防止代码自动切 2D/单层或改宽时覆盖用户显式偏好。 */
  const suppressNextPrefSave = () => {
    suppressPrefSaveRef.current = true;
  };
  const [fitRequest, setFitRequest] = useState<{
    id: number;
    preset: CameraPreset;
    targetMode?: "layout" | "toolpath";
  } | null>(null);
  const [shuttingDown, setShuttingDown] = useState(false);
  const [confirmExitOpen, setConfirmExitOpen] = useState(false);
  const [confirmCompileDirtyOpen, setConfirmCompileDirtyOpen] = useState(false);
  const [prefsOpen, setPrefsOpen] = useState(false);
  const [userHomeDir, setUserHomeDir] = useState("");
  const [logsDir, setLogsDir] = useState("");
  const [userPrefs, setUserPrefs] = useState<UserPreferences | null>(null);
  const [recentState, setRecentState] = useState<RecentState | null>(null);
  const [defaultPathMode, setDefaultPathMode] = useState<"relative" | "absolute">("relative");
  const [lastBrowseDir, setLastBrowseDir] = useState("");
  const prefsHydratedRef = useRef(false);
  const savePrefsTimerRef = useRef<number | null>(null);

  const [version, setVersion] = useState("2.0.0");
  const [samplesDir, setSamplesDir] = useState("");
  const [csvPath, setCsvPath] = useState("templates/SolidifyX_v2.0_Template.csv");
  const [outputRoot, setOutputRoot] = useState("output");
  const [projectName, setProjectName] = useState("");
  const [allowCollision, setAllowCollision] = useState(true);
  const [exportAllSemantics, setExportAllSemantics] = useState(true);
  const [building, setBuilding] = useState(false);
  const [buildProgress, setBuildProgress] = useState<{ done: number; total: number } | null>(null);

  const [railSection, setRailSection] = useState<RailSection>("project");
  const [leftCollapsed, setLeftCollapsed] = useState(false);
  const [sidebarWidth, setSidebarWidth] = useState(356);
  const [resizingSidebar, setResizingSidebar] = useState(false);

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
  const [lowerOpacity, setLowerOpacity] = useState(0.2);
  const [lowerContourOnly, setLowerContourOnly] = useState(true);
  const [zScale, setZScale] = useState(12);
  const [showChamberEnvelope, setShowChamberEnvelope] = useState(true);
  const [colorMode, setColorMode] = useState<ColorMode>("zone");
  const [visibleZones, setVisibleZones] = useState<Record<ZoneKey, boolean>>(ALL_ZONES_ON);
  const [showSpots, setShowSpots] = useState(true);
  const [showJumps, setShowJumps] = useState(false);
  const [showArrows, setShowArrows] = useState(true);

  const [layerData, setLayerData] = useState<LayerQueryResponse | null>(null);
  const [playbackRatio, setPlaybackRatio] = useState(1.0);
  const [playing, setPlaying] = useState(false);
  const [playAllLayers, setPlayAllLayers] = useState(false);
  const [playbackSpeed, setPlaybackSpeed] = useState<0.5 | 1 | 2 | 4>(1);
  const [loadedLayerKey, setLoadedLayerKey] = useState("");
  const playAllLayersRef = useRef(playAllLayers);
  playAllLayersRef.current = playAllLayers;

  const [drawerOpen, setDrawerOpen] = useState(false);
  const [logFilter, setLogFilter] = useState<"ALL" | "WARN" | "ERROR">("ALL");
  const [logs, setLogs] = useState<LogEntry[]>([]);

  const [wizardOpen, setWizardOpen] = useState(false);
  const [pendingNavAction, setPendingNavAction] = useState<(() => void) | null>(null);
  const [selectedLayoutPartId, setSelectedLayoutPartId] = useState<number | null>(1);
  const [rightOpen, setRightOpen] = useState(false);
  const [rightTab, setRightTab] = useState<RightDrawerTab>("edit");
  const [selectedVectors, setSelectedVectors] = useState<PickedVectorInfo[]>([]);
  const [roiBox, setRoiBox] = useState<RoiBoxLocal | null>(null);
  const [roiTool, setRoiTool] = useState<RoiDrawTool>("none");
  const [selectedRoiVertexIdx, setSelectedRoiVertexIdx] = useState<number | null>(null);
  const [includeDisabled, setIncludeDisabled] = useState(false);
  const [layerReloadSeq, setLayerReloadSeq] = useState(0);
  const [benchmarkRecords, setBenchmarkRecords] = useState<SchemeMetrics[]>([]);
  const [benchmarkRunning, setBenchmarkRunning] = useState(false);

  const requestViewportFit = (preset: CameraPreset, targetMode?: "layout" | "toolpath") => {
    fitSeqRef.current += 1;
    setFitRequest({ id: fitSeqRef.current, preset, targetMode });
  };

  const pushLog = (level: "INFO" | "WARN" | "ERROR", message: string, ts?: string) => {
    const stamp = ts || new Date().toTimeString().slice(0, 8);
    setLogs((prev) => [...prev.slice(-250), { id: logSeqRef.current++, ts: stamp, level, message }]);
  };

  const loadOpenedProject = async (projDir: string) => {
    const seq = ++openSeqRef.current;
    try {
      const res = await openProjectDir(projDir);
      if (seq !== openSeqRef.current) return;
      setProject(res);
      setDisplayMode("toolpath");
      setRailSection("inspect");
      setLeftCollapsed(false);
      setSelectedVectors([]);
      setRoiBox(null);
      setRoiTool("none");
      setSelectedRoiVertexIdx(null);
      setBenchmarkRecords([]);
      setLayerData(null);
      const maxLyr = Math.max(1, res.manifest.total_layers || 1);
      const initPartCount = Math.max(1, Object.keys(res.manifest.parts || {}).length);
      const initSpan = Math.max(1, Math.min(MAX_LAYER_QUERY_SPAN, Math.floor(200 / initPartCount)));
      setActiveLayer(maxLyr);
      setRangeStart(1);
      setRangeEnd(Math.min(maxLyr, initSpan));
      setPartFilter("all");
      setPlaybackRatio(1.0);
      setPlaying(false);
      setPlayAllLayers(false);
      setLoadedLayerKey("");
      suppressNextPrefSave();
      if (maxLyr > 50) setStackMode("single");

      const totalH = res.layer_z_mm[String(maxLyr)] || maxLyr * 0.03;
      setZScale(totalH > 0 ? Math.max(1, Math.min(24, Math.round(12 / totalH))) : 8);
      pushLog(
        res.audit_report.passed ? "INFO" : "ERROR",
        `已加载工程 [${res.project_name}]：${maxLyr} 层，总轨迹 ${res.audit_report.total_vectors} 条，审计 ${res.audit_report.passed ? "PASS" : "FAIL"}`
      );
      if (maxLyr > 50) {
        pushLog("INFO", `工程包含 ${maxLyr} 层（> 50 层大件），已默认进入「单层查看」模式以优化加载速度`);
      }
      requestViewportFit(viewModeRef.current === "2d" ? "top" : "iso", "toolpath");
      void fetchUserState()
        .then((st) => setRecentState(st.recent))
        .catch(() => undefined);
    } catch (e) {
      if (seq !== openSeqRef.current) return;
      pushLog("ERROR", `打开工程失败: ${e instanceof Error ? e.message : String(e)}`);
    }
  };

  // === 启动阶段：拉取健康信息、用户偏好与最近记录（支持 ?project= 深链自动打开） ===
  useEffect(() => {
    void (async () => {
      try {
        const [h, ust] = await Promise.all([
          fetchHealth(),
          fetchUserState().catch(() => null),
        ]);
        setVersion(h.version);
        if (h.samples_dir) setSamplesDir(h.samples_dir);
        if (h.user_home_dir) setUserHomeDir(h.user_home_dir);
        let preferredCsv = h.default_template_csv || "";
        if (ust) {
          setUserHomeDir(ust.user_home_dir);
          setLogsDir(ust.logs_dir);
          setUserPrefs(ust.preferences);
          setRecentState(ust.recent);
          const p = ust.preferences;
          if (p.default_output_dir) setOutputRoot(p.default_output_dir);
          if (p.last_browse_dir) setLastBrowseDir(p.last_browse_dir);
          setDefaultPathMode(p.path_mode);
          setAllowCollision(p.allow_collision);
          setExportAllSemantics(p.export_all_semantics);
          setSidebarWidth(p.sidebar_width);
          setViewMode(p.viewport.view_mode);
          setStackMode(p.viewport.stack_mode);
          setColorMode(p.viewport.color_mode);
          setZScale(p.viewport.z_scale);
          setGhostPrev(p.viewport.ghost_prev);
          setLowerOpacity(p.viewport.lower_opacity);
          setLowerContourOnly(p.viewport.lower_contour_only);
          setShowSpots(p.viewport.show_spots);
          setShowJumps(p.viewport.show_jumps);
          setShowArrows(p.viewport.show_arrows);
          setShowChamberEnvelope(p.viewport.show_chamber_envelope);
          const recentCsv = ust.recent.csvs.find((c) => c.exists);
          if (recentCsv) preferredCsv = recentCsv.path;
        }
        if (preferredCsv) {
          setCsvPath((prev) =>
            prev === "templates/SolidifyX_v2.0_Template.csv" ? preferredCsv : prev
          );
        }
        window.setTimeout(() => {
          prefsHydratedRef.current = true;
        }, 0);
        const qp = new URLSearchParams(window.location.search).get("project");
        const initProj = qp || h.initial_project_dir;
        if (initProj) await loadOpenedProject(initProj);
        else pushLog("INFO", `SolidifyX ${h.version} 本地 Web 工作台就绪 (工作目录: ${h.cwd})`);
      } catch (e) {
        pushLog("ERROR", `连接后端失败: ${e instanceof Error ? e.message : String(e)}`);
      }
    })();
  }, []);

  // === 偏好自动持久化（500ms 防抖；跳过程序化状态同步引发的一次性变更） ===
  useEffect(() => {
    if (!prefsHydratedRef.current) return;
    if (suppressPrefSaveRef.current) {
      suppressPrefSaveRef.current = false;
      return;
    }
    if (savePrefsTimerRef.current !== null) window.clearTimeout(savePrefsTimerRef.current);
    savePrefsTimerRef.current = window.setTimeout(() => {
      void updateUserPreferences({
        last_browse_dir: lastBrowseDir,
        path_mode: defaultPathMode,
        allow_collision: allowCollision,
        export_all_semantics: exportAllSemantics,
        sidebar_width: sidebarWidth,
        viewport: {
          view_mode: viewMode,
          stack_mode: stackMode,
          color_mode: colorMode,
          z_scale: zScale,
          ghost_prev: ghostPrev,
          lower_opacity: lowerOpacity,
          lower_contour_only: lowerContourOnly,
          show_spots: showSpots,
          show_jumps: showJumps,
          show_arrows: showArrows,
          show_chamber_envelope: showChamberEnvelope,
        },
      })
        .then((res) => setUserPrefs(res.preferences))
        .catch(() => undefined);
    }, 500);
    return () => {
      if (savePrefsTimerRef.current !== null) window.clearTimeout(savePrefsTimerRef.current);
    };
  }, [
    lastBrowseDir,
    defaultPathMode,
    allowCollision,
    exportAllSemantics,
    sidebarWidth,
    viewMode,
    stackMode,
    colorMode,
    zScale,
    ghostPrev,
    lowerOpacity,
    lowerContourOnly,
    showSpots,
    showJumps,
    showArrows,
    showChamberEnvelope,
  ]);

  // === 分层查询预算计算：确保 (零件数 × 层数) 严格不超过后端 200 切片上限 ===
  const fetchLowerContourOnly = stackMode === "cutaway3d" && lowerContourOnly;
  const totalLayers = Math.max(1, project?.manifest.total_layers || 1);
  const projectPartCount = Math.max(1, Object.keys(project?.manifest.parts || {}).length);
  const activePartCount = partFilter === "all" ? projectPartCount : 1;
  const effectiveMaxSpan = Math.max(1, Math.min(MAX_LAYER_QUERY_SPAN, Math.floor(200 / activePartCount)));
  const clampedActiveLayer = Math.max(1, Math.min(totalLayers, activeLayer));
  const currentLayerReqKey =
    project && displayMode === "toolpath"
      ? `${project.project_dir}|${clampedActiveLayer}|${partFilter}|${stackMode}|${rangeStart}|${rangeEnd}|${ghostPrev}|${includeDisabled}|${fetchLowerContourOnly}|${layerReloadSeq}`
      : "";
  const isLayerReady = Boolean(currentLayerReqKey && loadedLayerKey === currentLayerReqKey);
  const hasActiveLayerVectors = Boolean(
    layerData &&
      layerData.slices.some((sl) => (stackMode === "range" || sl.layer_num === clampedActiveLayer) && sl.count > 0)
  );

  const stopPlayback = () => {
    setPlaying(false);
    setPlayAllLayers(false);
  };

  const handleUserActiveLayerChange = (nextLayer: number) => {
    stopPlayback();
    setActiveLayer(nextLayer);
  };

  useEffect(() => {
    if (!project || displayMode !== "toolpath") return;
    const ac = new AbortController();
    const lyr = clampedActiveLayer;
    const reqKey = currentLayerReqKey;

    const rangeLo = Math.max(1, Math.min(rangeStart, rangeEnd));
    const rangeHi = Math.min(totalLayers, Math.max(rangeStart, rangeEnd), rangeLo + effectiveMaxSpan - 1);
    const queryParams =
      stackMode === "cutaway3d"
        ? {
            projectDir: project.project_dir,
            partId: partFilter,
            layerNum: lyr,
            layerStart: Math.max(1, lyr - effectiveMaxSpan + 1),
            layerEnd: lyr,
            includeDisabled,
            lowerContourOnly: fetchLowerContourOnly,
            activeLayer: lyr,
            signal: ac.signal,
          }
        : stackMode === "range"
          ? {
              projectDir: project.project_dir,
              partId: partFilter,
              layerNum: lyr,
              layerStart: rangeLo,
              layerEnd: rangeHi,
              includeDisabled,
              signal: ac.signal,
            }
          : { projectDir: project.project_dir, partId: partFilter, layerNum: lyr, includePrev: ghostPrev, includeDisabled, signal: ac.signal };

    const delayMs = playAllLayersRef.current ? 0 : stackMode === "cutaway3d" ? 80 : 35;
    const timer = window.setTimeout(() => {
      void fetchLayerData(queryParams)
        .then((res) => {
          if (!ac.signal.aborted) {
            setLayerData(res);
            setLoadedLayerKey(reqKey);
          }
        })
        .catch((e) => {
          if (ac.signal.aborted || (e instanceof DOMException && e.name === "AbortError")) return;
          setPlaying(false);
          setPlayAllLayers(false);
          pushLog("ERROR", `读取层轨迹失败: ${e instanceof Error ? e.message : String(e)}`);
        });
    }, delayMs);

    return () => {
      window.clearTimeout(timer);
      ac.abort();
    };
  }, [project, displayMode, stackMode, partFilter, clampedActiveLayer, rangeStart, rangeEnd, ghostPrev, includeDisabled, fetchLowerContourOnly, layerReloadSeq, currentLayerReqKey, effectiveMaxSpan]);

  // === 键盘快捷键：左右/上下方向键逐层步进（弹窗或折线绘制期间禁用） ===
  useEffect(() => {
    const onKey = (ev: KeyboardEvent) => {
      if (ev.altKey || ev.ctrlKey || ev.metaKey) return;
      const tgt = ev.target as HTMLElement | null;
      if (tgt instanceof HTMLInputElement || tgt instanceof HTMLSelectElement || tgt instanceof HTMLTextAreaElement || tgt?.isContentEditable) return;
      if (!project || displayMode === "layout" || pickerMode || wizardOpen || confirmExitOpen || confirmCompileDirtyOpen || pendingNavAction || prefsOpen || roiTool === "polygon") return;
      const maxL = Math.max(1, project.manifest.total_layers || 1);
      if (ev.key === "ArrowLeft" || ev.key === "ArrowDown") {
        if (ev.key === "ArrowDown") ev.preventDefault();
        stopPlayback();
        setActiveLayer((v) => Math.max(1, v - 1));
      } else if (ev.key === "ArrowRight" || ev.key === "ArrowUp") {
        if (ev.key === "ArrowUp") ev.preventDefault();
        stopPlayback();
        setActiveLayer((v) => Math.min(maxL, v + 1));
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [project, displayMode, pickerMode, wizardOpen, confirmExitOpen, confirmCompileDirtyOpen, pendingNavAction, prefsOpen, roiTool]);

  // === 浏览器标签页关闭/刷新保护：存在未保存 CSV 草稿时触发原生离开提示 ===
  useEffect(() => {
    const onBeforeUnload = (ev: BeforeUnloadEvent) => {
      if (configEditorRef.current?.hasUnsavedChanges()) {
        ev.preventDefault();
        ev.returnValue = "";
      }
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, []);

  useEffect(() => {
    setSelectedVectors([]);
  }, [activeLayer, partFilter]);

  useEffect(() => {
    if (!project || displayMode !== "toolpath") {
      stopPlayback();
    }
  }, [project, displayMode]);

  useEffect(() => {
    if (!playing || !isLayerReady) return;
    if (playAllLayers && !hasActiveLayerVectors) return;
    const timer = window.setInterval(() => {
      setPlaybackRatio((prev) => Math.min(1.0, prev + 0.015 * playbackSpeed));
    }, 33);
    return () => window.clearInterval(timer);
  }, [playing, isLayerReady, playAllLayers, hasActiveLayerVectors, playbackSpeed]);

  useEffect(() => {
    if (!playing || !isLayerReady) return;
    const layerDone = playbackRatio >= 1.0 || (playAllLayers && !hasActiveLayerVectors);
    if (!layerDone) return;
    if (playAllLayers && stackMode !== "range" && clampedActiveLayer < totalLayers) {
      const pauseMs = !hasActiveLayerVectors ? 60 : Math.round(160 / Math.max(1, playbackSpeed));
      const timer = window.setTimeout(() => {
        setPlaybackRatio(0.01);
        setActiveLayer((v) => Math.min(totalLayers, v + 1));
      }, pauseMs);
      return () => window.clearTimeout(timer);
    }
    stopPlayback();
  }, [playing, isLayerReady, playbackRatio, playAllLayers, hasActiveLayerVectors, stackMode, clampedActiveLayer, totalLayers, playbackSpeed]);

  useEffect(() => {
    return () => {
      resizeCleanupRef.current?.();
      resizeCleanupRef.current = null;
    };
  }, []);

  const startResizingSidebar = (e: React.PointerEvent<HTMLDivElement>) => {
    e.preventDefault();
    resizeCleanupRef.current?.();
    setResizingSidebar(true);
    const startX = e.clientX;
    const startW = sidebarWidth;
    const onMove = (me: PointerEvent) => {
      const next = Math.max(280, Math.min(520, startW + (me.clientX - startX)));
      setSidebarWidth(next);
    };
    const cleanup = () => {
      setResizingSidebar(false);
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", cleanup);
      window.removeEventListener("pointercancel", cleanup);
      if (resizeCleanupRef.current === cleanup) resizeCleanupRef.current = null;
    };
    resizeCleanupRef.current = cleanup;
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", cleanup);
    window.addEventListener("pointercancel", cleanup);
  };

  const applySelectRailSection = (sec: RailSection) => {
    if (!leftCollapsed && railSection === sec) {
      setLeftCollapsed(true);
      return;
    }
    setLeftCollapsed(false);
    setRailSection(sec);
    if (sec === "config") {
      suppressNextPrefSave();
      if (sidebarWidth < 400) setSidebarWidth(420);
      setDisplayMode("layout");
      setViewMode("2d");
    } else if (sec === "inspect" && project) {
      setDisplayMode("toolpath");
    }
  };

  const handleSelectRailSection = (sec: RailSection) => {
    const leavingConfig =
      railSection === "config" &&
      sec !== "config" &&
      Boolean(configEditorRef.current?.hasUnsavedChanges());
    if (leavingConfig) {
      setPendingNavAction(() => () => applySelectRailSection(sec));
      return;
    }
    applySelectRailSection(sec);
  };

  const handlePreviewLayout = async () => {
    const seq = ++previewSeqRef.current;
    try {
      const rep = await fetchLayoutPreview(csvPath);
      if (seq !== previewSeqRef.current) return;
      setLayoutPreview(rep);
      setDisplayMode("layout");
      suppressNextPrefSave();
      setViewMode("2d");
      pushLog(rep.has_severe_collision ? "WARN" : "INFO", `[排布预览] ${rep.summary}${rep.floating_z_warning ? "\n" + rep.floating_z_warning : ""}`);
      requestViewportFit("top", "layout");
    } catch (e) {
      if (seq !== previewSeqRef.current) return;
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
      buildEventSourceRef.current?.close();
      buildEventSourceRef.current = null;
    }
    if (!kind || kind === "benchmark") {
      benchmarkEventSourceRef.current?.close();
      benchmarkEventSourceRef.current = null;
    }
  };

  useEffect(() => () => closeEventSource(), []);

  /** 订阅编译或 Benchmark 的 SSE 日志流，支持有限次自动重连与终态自动收尾。 */
  const attachJobStream = (jobId: string, kind: "build" | "benchmark") => {
    closeEventSource(kind);
    const refSlot = kind === "build" ? buildEventSourceRef : benchmarkEventSourceRef;
    const es = new EventSource(`/api/build/stream/${jobId}`);
    refSlot.current = es;
    const closeCurrent = () => {
      es.close();
      if (refSlot.current === es) refSlot.current = null;
    };
    let retryCount = 0;
    es.onmessage = (msg) => {
      retryCount = 0;
      let evt: Record<string, unknown>;
      try {
        evt = JSON.parse(msg.data) as Record<string, unknown>;
      } catch {
        return;
      }
      if (evt.event === "log") pushLog(evt.level as "INFO" | "WARN" | "ERROR", String(evt.message), String(evt.ts || ""));
      else if (evt.event === "layer") setBuildProgress({ done: Number(evt.done_layers || 0), total: Number(evt.total_layers || 1) });
      else if (evt.event === "done") {
        closeCurrent();
        setBuilding(false);
        setBuildProgress(null);
        if (!evt.aborted && typeof evt.project_dir === "string") {
          void loadOpenedProject(evt.project_dir);
        } else if (evt.aborted) {
          setDrawerOpen(true);
        }
      } else if (evt.event === "benchmark_done") {
        closeCurrent();
        setBenchmarkRunning(false);
        setBenchmarkRecords((evt.records as SchemeMetrics[]) || []);
        setRightOpen(true);
        setRightTab("eval");
      } else if (evt.event === "error") {
        closeCurrent();
        setDrawerOpen(true);
        pushLog("ERROR", String(evt.message || "后台任务异常中止"));
        if (kind === "build") {
          setBuilding(false);
          setBuildProgress(null);
        } else setBenchmarkRunning(false);
      }
    };
    es.onerror = () => {
      if (es.readyState === EventSource.CONNECTING && retryCount < 3) {
        retryCount += 1;
        return;
      }
      closeCurrent();
      setDrawerOpen(true);
      pushLog("WARN", `${kind === "build" ? "编译" : "策略对比评测"} SSE 实时日志流连接中断或已断开 (${jobId})`);
      if (kind === "build") {
        setBuilding(false);
        setBuildProgress(null);
      } else setBenchmarkRunning(false);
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

  const handleStartBuild = async (overrideCsv?: string, overrideProjectName?: string) => {
    if (building) return;
    closeEventSource("build");
    setBuilding(true);
    setBuildProgress(null);
    const effectiveProjectName = overrideProjectName !== undefined ? overrideProjectName : projectName;
    try {
      const { job_id } = await startBuildJob({
        csv_path: overrideCsv || csvPath,
        output_root: outputRoot || "output",
        project_name: effectiveProjectName.trim() || undefined,
        allow_collision: allowCollision,
        force_export_all_vectors: exportAllSemantics,
      });
      attachJobStream(job_id, "build");
    } catch (e) {
      setBuilding(false);
      setBuildProgress(null);
      setDrawerOpen(true);
      pushLog("ERROR", `启动编译失败: ${e instanceof Error ? e.message : String(e)}`);
    }
  };

  const selectedVecKeys = useMemo(() => selectedVectors.map(vectorKeyOf), [selectedVectors]);
  const activeGasAngle = useMemo(() => {
    const lpPart = layoutPreview?.parts[0];
    if (lpPart && typeof lpPart.gas_flow_angle_deg === "number") return lpPart.gas_flow_angle_deg;
    const firstPart = project ? Object.values(project.manifest.parts)[0] : undefined;
    return firstPart?.gas_flow_angle_deg ?? 0;
  }, [layoutPreview, project]);

  return (
    <div className="app-shell">
      <WorkbenchTopbar
        version={version}
        project={project}
        viewMode={viewMode}
        building={building}
        buildProgress={buildProgress}
        shuttingDown={shuttingDown}
        onViewModeChange={setViewMode}
        onStartBuild={() => {
          if (railSection === "config" && configEditorRef.current?.hasUnsavedChanges()) {
            setConfirmCompileDirtyOpen(true);
            return;
          }
          void handleStartBuild();
        }}
        onOpenPrefs={() => setPrefsOpen(true)}
        onRequestShutdown={() => setConfirmExitOpen(true)}
      />

      <div className="main-area">
        <ModeRail
          activeSection={railSection}
          leftCollapsed={leftCollapsed}
          rightOpen={rightOpen}
          selectedCount={selectedVectors.length}
          onSelectSection={handleSelectRailSection}
          onToggleLeftCollapse={() => setLeftCollapsed((v) => !v)}
          onToggleRightDrawer={() => setRightOpen((v) => !v)}
        />

        {railSection === "config" && (
          <ConfigEditorPanel
            ref={configEditorRef}
            width={sidebarWidth}
            hidden={leftCollapsed}
            initialCsvPath={csvPath}
            defaultPathMode={defaultPathMode}
            lastBrowseDir={lastBrowseDir}
            onDefaultPathModeChange={setDefaultPathMode}
            onBrowseDirUsed={setLastBrowseDir}
            onClose={() => {
              if (project) {
                setRailSection("inspect");
                setDisplayMode("toolpath");
              } else {
                setRailSection("project");
              }
            }}
            onLog={pushLog}
            onActivePartIdChange={(pid) => setSelectedLayoutPartId(pid)}
            onLayoutPreviewChange={(preview, fitTop) => {
              setLayoutPreview(preview);
              setDisplayMode("layout");
              if (fitTop) {
                suppressNextPrefSave();
                setViewMode("2d");
                requestViewportFit("top", "layout");
              }
            }}
            onConfigSaved={(res) => {
              setCsvPath(res.csv_path);
              void fetchUserState().then((st) => setRecentState(st.recent)).catch(() => undefined);
              if (res.layout_preview) {
                setLayoutPreview(res.layout_preview);
                setDisplayMode("layout");
                suppressNextPrefSave();
                setViewMode("2d");
                requestViewportFit("top", "layout");
              }
            }}
            onCompileSaved={(savedCsv) => {
              setCsvPath(savedCsv);
              setProjectName("");
              setRailSection("inspect");
              setDrawerOpen(true);
              void handleStartBuild(savedCsv, "");
            }}
          />
        )}

        {!leftCollapsed && railSection === "project" && (
          <ProjectSidebarPanel
            width={sidebarWidth}
            project={project}
            displayMode={displayMode}
            csvPath={csvPath}
            outputRoot={outputRoot}
            projectName={projectName}
            allowCollision={allowCollision}
            exportAllSemantics={exportAllSemantics}
            recent={recentState}
            onCsvPathChange={setCsvPath}
            onOutputRootChange={setOutputRoot}
            onProjectNameChange={setProjectName}
            onAllowCollisionChange={setAllowCollision}
            onExportAllSemanticsChange={setExportAllSemantics}
            onDisplayModeChange={(mode) => {
              if (mode === "layout" && !layoutPreview && csvPath.trim()) {
                void handlePreviewLayout();
              } else {
                setDisplayMode(mode);
              }
            }}
            onOpenWizard={() => setWizardOpen(true)}
            onPickCsv={() => setPickerMode("csv")}
            onPickProject={() => setPickerMode("project")}
            onPreviewLayout={() => void handlePreviewLayout()}
            onOpenConfig={() => handleSelectRailSection("config")}
            onExportTemplate={() => void handleExportTemplate()}
            onOpenEval={() => {
              setRightOpen(true);
              setRightTab("eval");
            }}
            onOpenRecentProject={(p) => void loadOpenedProject(p)}
            onSelectRecentCsv={(p) => {
              setCsvPath(p);
              void recordRecentItem("csv", p).then((r) => setRecentState(r.recent)).catch(() => undefined);
              pushLog("INFO", `已选定配置 CSV: ${p}`);
            }}
            onRemoveRecent={(kind, p) => {
              void removeRecentItem(kind, p).then((r) => setRecentState(r.recent)).catch(() => undefined);
            }}
            onClearRecent={() => {
              void removeRecentItem("all").then((r) => setRecentState(r.recent)).catch(() => undefined);
            }}
          />
        )}

        {!leftCollapsed && railSection === "inspect" && (
          <InspectSidebarPanel
            width={sidebarWidth}
            project={project}
            viewMode={viewMode}
            stackMode={stackMode}
            partFilter={partFilter}
            activeLayer={activeLayer}
            rangeStart={rangeStart}
            rangeEnd={rangeEnd}
            ghostPrev={ghostPrev}
            lowerOpacity={lowerOpacity}
            lowerContourOnly={lowerContourOnly}
            zScale={zScale}
            colorMode={colorMode}
            visibleZones={visibleZones}
            showSpots={showSpots}
            showJumps={showJumps}
            showArrows={showArrows}
            showChamberEnvelope={showChamberEnvelope}
            layerData={layerData}
            onPartFilterChange={(v) => {
              stopPlayback();
              setPartFilter(v);
              const nextSpan = Math.max(1, Math.min(MAX_LAYER_QUERY_SPAN, Math.floor(200 / (v === "all" ? projectPartCount : 1))));
              setRangeEnd((prev) => Math.max(rangeStart, Math.min(totalLayers, prev, rangeStart + nextSpan - 1)));
            }}
            onStackModeChange={(m) => {
              if (m === "range") stopPlayback();
              setStackMode(m);
            }}
            onRangeStartChange={(v) => {
              const s = Math.max(1, Math.min(totalLayers, v));
              setRangeStart(s);
              setRangeEnd((prev) => Math.max(s, Math.min(totalLayers, prev, s + effectiveMaxSpan - 1)));
            }}
            onRangeEndChange={(v) => {
              const e = Math.max(1, Math.min(totalLayers, v));
              setRangeEnd(e);
              setRangeStart((prev) => Math.min(e, Math.max(1, prev, e - effectiveMaxSpan + 1)));
            }}
            onGhostPrevChange={setGhostPrev}
            onLowerOpacityChange={setLowerOpacity}
            onLowerContourOnlyChange={setLowerContourOnly}
            onZScaleChange={setZScale}
            onColorModeChange={setColorMode}
            onToggleZone={(zk) => setVisibleZones((p) => ({ ...p, [zk]: !p[zk] }))}
            onShowSpotsChange={setShowSpots}
            onShowJumpsChange={setShowJumps}
            onShowArrowsChange={setShowArrows}
            onShowChamberEnvelopeChange={setShowChamberEnvelope}
          />
        )}

        {!leftCollapsed && (
          <div
            className={`panel-resizer ${resizingSidebar ? "dragging" : ""}`}
            onPointerDown={startResizingSidebar}
            title="拖拽调整左侧工作栏宽度"
          />
        )}

        <ErrorBoundary
          compact
          title="3D 视口渲染出现异常"
          onReset={() => setDisplayMode("toolpath")}
        >
          <ThreeViewport
          ref={viewportRef}
          fitRequest={fitRequest}
          viewMode={viewMode}
          stackMode={stackMode}
          activeLayer={activeLayer}
          totalLayers={totalLayers}
          activeLayerZmm={project?.layer_z_mm[String(activeLayer)] || 0}
          zScale={viewMode === "2d" ? 1 : zScale}
          lowerOpacity={lowerOpacity}
          lowerContourOnly={lowerContourOnly}
          colorMode={colorMode}
          visibleZones={visibleZones}
          showSpots={showSpots}
          showJumps={showJumps}
          showArrows={showArrows}
          playbackRatio={playbackRatio}
          playing={playing}
          playAllLayers={playAllLayers}
          playbackSpeed={playbackSpeed}
          basePlateX={layoutPreview?.base_plate_x_mm || project?.manifest.base_plate_x_mm || 100}
          basePlateY={layoutPreview?.base_plate_y_mm || project?.manifest.base_plate_y_mm || 100}
          gasFlowAngleDeg={activeGasAngle}
          showChamberEnvelope={showChamberEnvelope}
          allowLayoutDrag={!leftCollapsed && railSection === "config"}
          hasProject={Boolean(project)}
          layerData={layerData}
          layoutPreview={layoutPreview}
          displayMode={displayMode}
          selectedVecKeys={selectedVecKeys}
          roiTool={roiTool}
          activeRoi={roiBox}
          selectedRoiVertexIdx={selectedRoiVertexIdx}
          onSelectRoiVertex={setSelectedRoiVertexIdx}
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
            setSelectedRoiVertexIdx(null);
            setSelectedVectors(matched);
            setRightOpen(true);
            setRightTab(roi.shape === "polygon" ? "rules" : matched.length > 0 ? "edit" : "rules");
            const desc =
              roi.shape === "polygon" && roi.polygon_xy_mm
                ? `${roi.polygon_xy_mm.length} 边形`
                : `[${roi.xmin_mm}, ${roi.xmax_mm}]×[${roi.ymin_mm}, ${roi.ymax_mm}]`;
            pushLog("INFO", `2D ROI 区域 Part ${roi.part_id} ${desc}：命中 ${matched.length} 条轨迹`);
          }}
          onRoiChange={(nextRoi, matched) => {
            setRoiBox(nextRoi);
            setSelectedVectors(matched);
          }}
          onRoiToolChange={(tool) => {
            setRoiTool(tool);
            if (tool !== "none") {
              setSelectedRoiVertexIdx(null);
              setDisplayMode("toolpath");
              suppressNextPrefSave();
              setViewMode("2d");
            }
          }}
          onActiveLayerChange={handleUserActiveLayerChange}
          onTogglePlay={() => {
            if (playing) {
              stopPlayback();
              return;
            }
            setPlayAllLayers(false);
            if (playbackRatio >= 0.99) setPlaybackRatio(0.01);
            setPlaying(true);
          }}
          onTogglePlayAllLayers={() => {
            if (!project) return;
            if (playing && playAllLayers) {
              stopPlayback();
              return;
            }
            if (stackMode === "range") {
              setStackMode(totalLayers > 50 ? "single" : "cutaway3d");
            }
            if (clampedActiveLayer >= totalLayers && playbackRatio >= 0.99) {
              setActiveLayer(1);
              setPlaybackRatio(0.01);
            } else if (playbackRatio >= 0.99) {
              setPlaybackRatio(0.01);
            }
            setPlayAllLayers(true);
            setPlaying(true);
          }}
          onCyclePlaybackSpeed={() => {
            setPlaybackSpeed((prev) => (prev === 0.5 ? 1 : prev === 1 ? 2 : prev === 2 ? 4 : 0.5));
          }}
          onPlaybackRatioChange={(r) => {
            stopPlayback();
            setPlaybackRatio(r);
          }}
          onEmptyNewProject={() => setWizardOpen(true)}
          onEmptyOpenProject={() => setPickerMode("project")}
          onEmptyExportTemplate={() => void handleExportTemplate()}
        />
        </ErrorBoundary>

        {rightOpen && (
          <RightWorkbenchDrawer
            project={project}
            activeLayer={activeLayer}
            partFilter={partFilter}
            layerData={layerData}
            selectedVectors={selectedVectors}
            roiBox={roiBox}
            roiTool={roiTool}
            selectedVertexIdx={selectedRoiVertexIdx}
            gasFlowAngleDeg={activeGasAngle}
            includeDisabled={includeDisabled}
            csvPath={csvPath}
            activeTab={rightTab}
            benchmarkRecords={benchmarkRecords}
            benchmarkRunning={benchmarkRunning}
            onTabChange={setRightTab}
            onClose={() => setRightOpen(false)}
            onToggleIncludeDisabled={setIncludeDisabled}
            onQuickSelectVectors={setSelectedVectors}
            onRoiToolChange={(tool) => {
              setRoiTool(tool);
              if (tool !== "none") {
                setSelectedRoiVertexIdx(null);
                setDisplayMode("toolpath");
                suppressNextPrefSave();
                setViewMode("2d");
              }
            }}
            onSelectVertex={setSelectedRoiVertexIdx}
            onRoiBoxChange={(nextRoi) => setRoiBox(nextRoi)}
            onProjectMutated={(newAudit, msg, promotedParts) => {
              setSelectedVectors([]);
              if (newAudit || (promotedParts && promotedParts.length > 0)) {
                setProject((prev) => {
                  if (!prev) return prev;
                  let nextManifest = prev.manifest;
                  if (promotedParts && promotedParts.length > 0) {
                    const nextParts = { ...prev.manifest.parts };
                    for (const pid of promotedParts) {
                      const key = String(pid);
                      if (nextParts[key]) {
                        nextParts[key] = { ...nextParts[key], pure_scan_mode: "adaptive" };
                      }
                    }
                    nextManifest = { ...prev.manifest, parts: nextParts };
                  }
                  return {
                    ...prev,
                    manifest: nextManifest,
                    audit_report: newAudit || prev.audit_report,
                  };
                });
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

      <LogStatusDrawer
        drawerOpen={drawerOpen}
        building={building}
        buildProgress={buildProgress}
        logFilter={logFilter}
        logs={logs}
        onToggleOpen={() => setDrawerOpen((v) => !v)}
        onLogFilterChange={setLogFilter}
        onClearLogs={() => setLogs([])}
      />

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

      <ConfirmModal
        open={confirmCompileDirtyOpen}
        title="配置尚未保存"
        message="CSV 配置编辑器尚有未保存的修改。若直接编译，后端将仅读取磁盘上的旧 CSV 文件。确定忽略未保存修改并继续编译？"
        confirmLabel="仍按磁盘文件编译"
        danger
        onCancel={() => setConfirmCompileDirtyOpen(false)}
        onConfirm={() => {
          setConfirmCompileDirtyOpen(false);
          void handleStartBuild();
        }}
      />

      <ConfirmModal
        open={Boolean(pendingNavAction)}
        title="离开配置工作台"
        message="CSV 配置编辑器尚有未保存的修改，切换面板将丢失未保存草稿，确定继续？"
        confirmLabel="放弃修改并切换"
        danger
        onCancel={() => setPendingNavAction(null)}
        onConfirm={() => {
          const act = pendingNavAction;
          setPendingNavAction(null);
          if (act) act();
        }}
      />

      {pickerMode && (
        <FsPickerModal
          mode={pickerMode}
          initialPath={pickerMode === "project" ? project?.project_dir || outputRoot : lastBrowseDir || undefined}
          onClose={() => setPickerMode(null)}
          onSelect={(selected) => {
            setPickerMode(null);
            const parentDir = selected.replace(/[\\/][^\\/]+$/, "");
            if (parentDir && parentDir !== selected) setLastBrowseDir(parentDir);
            if (pickerMode === "csv") {
              setCsvPath(selected);
              void recordRecentItem("csv", selected).then((r) => setRecentState(r.recent)).catch(() => undefined);
              pushLog("INFO", `已选定配置 CSV: ${selected}`);
            } else {
              void loadOpenedProject(selected);
            }
          }}
        />
      )}

      {userPrefs && (
        <UserPrefsModal
          open={prefsOpen}
          userHomeDir={userHomeDir}
          logsDir={logsDir}
          preferences={userPrefs}
          onClose={() => setPrefsOpen(false)}
          onSave={async (patch) => {
            const res = await updateUserPreferences(patch);
            setUserPrefs(res.preferences);
            if (res.preferences.default_output_dir) setOutputRoot(res.preferences.default_output_dir);
            else setOutputRoot("output");
            setDefaultPathMode(res.preferences.path_mode);
            pushLog("INFO", "已保存工作台偏好设置至 ~/.solidifyx/preferences.json");
          }}
          onReset={async () => {
            const res = await resetUserPreferences();
            suppressNextPrefSave();
            setUserPrefs(res.preferences);
            setOutputRoot("output");
            setLastBrowseDir("");
            setDefaultPathMode(res.preferences.path_mode);
            setAllowCollision(res.preferences.allow_collision);
            setExportAllSemantics(res.preferences.export_all_semantics);
            setSidebarWidth(res.preferences.sidebar_width);
            setViewMode(res.preferences.viewport.view_mode);
            setStackMode(res.preferences.viewport.stack_mode);
            setColorMode(res.preferences.viewport.color_mode);
            setZScale(res.preferences.viewport.z_scale);
            setGhostPrev(res.preferences.viewport.ghost_prev);
            setLowerOpacity(res.preferences.viewport.lower_opacity);
            setLowerContourOnly(res.preferences.viewport.lower_contour_only);
            setShowSpots(res.preferences.viewport.show_spots);
            setShowJumps(res.preferences.viewport.show_jumps);
            setShowArrows(res.preferences.viewport.show_arrows);
            setShowChamberEnvelope(res.preferences.viewport.show_chamber_envelope);
            pushLog("INFO", "已恢复默认工作台偏好设置");
          }}
        />
      )}

      {wizardOpen && (
        <NewProjectWizardModal
          defaultOutputDir={outputRoot}
          defaultPathMode={defaultPathMode}
          samplesDir={samplesDir}
          onClose={() => setWizardOpen(false)}
          onLog={pushLog}
          onCreatedForEdit={(res) => {
            setWizardOpen(false);
            setCsvPath(res.csv_path);
            void fetchUserState().then((st) => setRecentState(st.recent)).catch(() => undefined);
            setProjectName("");
            setLayoutPreview(res.layout_preview);
            setDisplayMode("layout");
            suppressNextPrefSave();
            setViewMode("2d");
            setLeftCollapsed(false);
            setRailSection("config");
            if (sidebarWidth < 400) setSidebarWidth(420);
            requestViewportFit("top", "layout");
          }}
          onCreatedForBuild={(res) => {
            setWizardOpen(false);
            setCsvPath(res.csv_path);
            void fetchUserState().then((st) => setRecentState(st.recent)).catch(() => undefined);
            setProjectName("");
            setLayoutPreview(res.layout_preview);
            setDisplayMode("layout");
            suppressNextPrefSave();
            setViewMode("2d");
            setDrawerOpen(true);
            requestViewportFit("top", "layout");
            void handleStartBuild(res.csv_path, "");
          }}
        />
      )}
    </div>
  );
};
