/**
 * SolidifyX v2.0 本地 Web 工作台根组件。
 *
 * 职责概览：
 *  1. 组合 `useUserWorkspacePrefs`、`useJobStreams`、`useLayerPlayback` 三个业务 Hook；
 *  2. 协调工程打开、排布预览、导航未保存保护、侧边栏拖拽调宽与 `beforeunload` 提示；
 *  3. 按需懒加载重型工作区面板（`ConfigEditorPanel`、`RightWorkbenchDrawer`）与根级弹窗（`AppModals`）。
 */
import React, { useMemo, useRef, useState, useEffect } from "react";
import {
  exportTemplateCsv,
  fetchLayoutPreview,
  openProjectDir,
  recordRecentItem,
  removeRecentItem,
  shutdownServer,
} from "./api";
import { AppModals } from "./components/AppModals";
import type { ConfigEditorHandle } from "./components/ConfigEditorPanel";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { InspectSidebarPanel } from "./components/InspectSidebarPanel";
import { LogStatusDrawer } from "./components/LogStatusDrawer";
import { ModeRail, type RailSection } from "./components/ModeRail";
import { ProjectSidebarPanel } from "./components/ProjectSidebarPanel";
import type { RightDrawerTab } from "./components/RightWorkbenchDrawer";
import { ThreeViewport, vectorKeyOf, type ViewportHandle } from "./components/ThreeViewport";
import { WorkbenchTopbar } from "./components/WorkbenchTopbar";
import { useJobStreams } from "./hooks/useJobStreams";
import { MAX_LAYER_QUERY_SPAN, useLayerPlayback } from "./hooks/useLayerPlayback";
import { useUserWorkspacePrefs } from "./hooks/useUserWorkspacePrefs";
import type {
  CameraPreset,
  ColorMode,
  LayoutPreviewResponse,
  LogEntry,
  PickedVectorInfo,
  ProjectOpenResponse,
  RoiBoxLocal,
  RoiDrawTool,
  StackMode,
  UserPreferences,
  ViewMode,
  ZoneKey,
} from "./types";

const LazyConfigEditorPanel = React.lazy(() =>
  import("./components/ConfigEditorPanel").then((m) => ({ default: m.ConfigEditorPanel }))
);
const LazyRightWorkbenchDrawer = React.lazy(() =>
  import("./components/RightWorkbenchDrawer").then((m) => ({ default: m.RightWorkbenchDrawer }))
);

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
  const resizeCleanupRef = useRef<(() => void) | null>(null);
  const fitSeqRef = useRef(0);
  const openSeqRef = useRef(0);
  const previewSeqRef = useRef(0);

  const [fitRequest, setFitRequest] = useState<{ id: number; preset: CameraPreset; targetMode?: "layout" | "toolpath" } | null>(null);
  const [shuttingDown, setShuttingDown] = useState(false);
  const [confirmExitOpen, setConfirmExitOpen] = useState(false);
  const [confirmCompileDirtyOpen, setConfirmCompileDirtyOpen] = useState(false);
  const [prefsOpen, setPrefsOpen] = useState(false);
  const [wizardOpen, setWizardOpen] = useState(false);
  const [pendingNavAction, setPendingNavAction] = useState<(() => void) | null>(null);
  const [pickerMode, setPickerMode] = useState<"csv" | "project" | null>(null);

  const [csvPath, setCsvPath] = useState("templates/SolidifyX_v2.0_Template.csv");
  const [projectName, setProjectName] = useState("");
  const [allowCollision, setAllowCollision] = useState(true);
  const [exportAllSemantics, setExportAllSemantics] = useState(true);
  const [generateVisuals, setGenerateVisuals] = useState(false);
  const [railSection, setRailSection] = useState<RailSection>("project");
  const [leftCollapsed, setLeftCollapsed] = useState(false);
  const [sidebarWidth, setSidebarWidth] = useState(356);
  const [resizingSidebar, setResizingSidebar] = useState(false);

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

  const [drawerOpen, setDrawerOpen] = useState(false);
  const [logFilter, setLogFilter] = useState<"ALL" | "WARN" | "ERROR">("ALL");
  const [logs, setLogs] = useState<LogEntry[]>([]);
  const [selectedLayoutPartId, setSelectedLayoutPartId] = useState<number | null>(1);
  const [rightOpen, setRightOpen] = useState(false);
  const [rightTab, setRightTab] = useState<RightDrawerTab>("edit");
  const [selectedVectors, setSelectedVectors] = useState<PickedVectorInfo[]>([]);
  const [roiBox, setRoiBox] = useState<RoiBoxLocal | null>(null);
  const [roiTool, setRoiTool] = useState<RoiDrawTool>("none");
  const [selectedRoiVertexIdx, setSelectedRoiVertexIdx] = useState<number | null>(null);
  const [includeDisabled, setIncludeDisabled] = useState(false);
  const [layerReloadSeq, setLayerReloadSeq] = useState(0);

  const requestViewportFit = (preset: CameraPreset, targetMode?: "layout" | "toolpath") => {
    fitSeqRef.current += 1;
    setFitRequest({ id: fitSeqRef.current, preset, targetMode });
  };

  const pushLog = (level: "INFO" | "WARN" | "ERROR", message: string, ts?: string) => {
    const stamp = ts || new Date().toTimeString().slice(0, 8);
    setLogs((prev) => [...prev.slice(-250), { id: logSeqRef.current++, ts: stamp, level, message }]);
  };

  const applyHydratedPrefs = (p: UserPreferences) => {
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
  };

  const layerState = useLayerPlayback({
    project, displayMode, stackMode, setStackMode, partFilter, activeLayer, setActiveLayer,
    rangeStart, rangeEnd, ghostPrev, includeDisabled, lowerContourOnly, layerReloadSeq, roiTool,
    keyboardBlocked: Boolean(pickerMode || wizardOpen || confirmExitOpen || confirmCompileDirtyOpen || pendingNavAction || prefsOpen),
    onLivePlaybackRatio: (r) => viewportRef.current?.setPlaybackRatioLive(r),
    onLog: pushLog,
  });

  const loadOpenedProjectRef = useRef<(projDir: string) => Promise<void>>(async () => {});
  const wsPrefs = useUserWorkspacePrefs({
    allowCollision, exportAllSemantics, sidebarWidth,
    viewport: {
      viewMode, stackMode, colorMode, zScale, ghostPrev, lowerOpacity,
      lowerContourOnly, showSpots, showJumps, showArrows, showChamberEnvelope,
    },
    applyHydratedPreferences: applyHydratedPrefs,
    onInitialCsvResolved: (preferredCsv) => setCsvPath((prev) => (prev === "templates/SolidifyX_v2.0_Template.csv" ? preferredCsv : prev)),
    onAutoOpenProject: (projDir) => loadOpenedProjectRef.current(projDir),
    onLog: pushLog,
  });

  const jobs = useJobStreams({
    csvPath, outputRoot: wsPrefs.outputRoot, projectName, allowCollision, exportAllSemantics, generateVisuals,
    onLog: pushLog, onOpenDrawer: () => setDrawerOpen(true),
    onBuildDone: (projDir) => loadOpenedProjectRef.current(projDir),
    onBenchmarkDone: () => { setRightOpen(true); setRightTab("eval"); },
  });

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
      jobs.setBenchmarkRecords([]);
      layerState.resetForProjectOpen();
      const maxLyr = Math.max(1, res.manifest.total_layers || 1);
      const initPartCount = Math.max(1, Object.keys(res.manifest.parts || {}).length);
      const initSpan = Math.max(1, Math.min(MAX_LAYER_QUERY_SPAN, Math.floor(200 / initPartCount)));
      setActiveLayer(maxLyr);
      setRangeStart(1);
      setRangeEnd(Math.min(maxLyr, initSpan));
      setPartFilter("all");
      wsPrefs.suppressNextPrefSave();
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
      wsPrefs.refreshRecentState();
    } catch (e) {
      if (seq !== openSeqRef.current) return;
      pushLog("ERROR", `打开工程失败: ${e instanceof Error ? e.message : String(e)}`);
    }
  };
  loadOpenedProjectRef.current = loadOpenedProject;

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

  useEffect(() => { setSelectedVectors([]); }, [activeLayer, partFilter]);
  useEffect(() => () => { resizeCleanupRef.current?.(); resizeCleanupRef.current = null; }, []);

  const startResizingSidebar = (e: React.PointerEvent<HTMLDivElement>) => {
    e.preventDefault();
    resizeCleanupRef.current?.();
    setResizingSidebar(true);
    const startX = e.clientX;
    const startW = sidebarWidth;
    const onMove = (me: PointerEvent) => setSidebarWidth(Math.max(280, Math.min(520, startW + (me.clientX - startX))));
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
    if (!leftCollapsed && railSection === sec) { setLeftCollapsed(true); return; }
    setLeftCollapsed(false);
    setRailSection(sec);
    if (sec === "config") {
      wsPrefs.suppressNextPrefSave();
      if (sidebarWidth < 400) setSidebarWidth(420);
      setDisplayMode("layout");
      setViewMode("2d");
    } else if (sec === "inspect" && project) {
      setDisplayMode("toolpath");
    }
  };

  const handleSelectRailSection = (sec: RailSection) => {
    const leavingConfig =
      railSection === "config" && sec !== "config" && Boolean(configEditorRef.current?.hasUnsavedChanges());
    if (leavingConfig) setPendingNavAction(() => () => applySelectRailSection(sec));
    else applySelectRailSection(sec);
  };

  const handlePreviewLayout = async () => {
    const seq = ++previewSeqRef.current;
    try {
      const rep = await fetchLayoutPreview(csvPath);
      if (seq !== previewSeqRef.current) return;
      setLayoutPreview(rep);
      setDisplayMode("layout");
      wsPrefs.suppressNextPrefSave();
      setViewMode("2d");
      pushLog(
        rep.has_severe_collision ? "WARN" : "INFO",
        `[排布预览] ${rep.summary}${rep.floating_z_warning ? "\n" + rep.floating_z_warning : ""}`
      );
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

  const executeShutdown = async () => {
    if (shuttingDown) return;
    setShuttingDown(true);
    jobs.closeEventSource();
    try {
      await shutdownServer();
      pushLog("INFO", "已请求退出 SolidifyX 本地工作台服务，可安全关闭此浏览器标签页。");
      window.close();
    } catch (e) {
      setShuttingDown(false);
      pushLog("ERROR", `退出工作台失败: ${e instanceof Error ? e.message : String(e)}`);
    }
  };

  const selectedVecKeys = useMemo(() => selectedVectors.map(vectorKeyOf), [selectedVectors]);
  const activeGasAngle = useMemo(() => {
    const lpPart = layoutPreview?.parts[0];
    if (lpPart && typeof lpPart.gas_flow_angle_deg === "number") return lpPart.gas_flow_angle_deg;
    const firstPart = project ? Object.values(project.manifest.parts)[0] : undefined;
    return firstPart?.gas_flow_angle_deg ?? 0;
  }, [layoutPreview, project]);

  const handleRoiToolChange = (tool: RoiDrawTool) => {
    setRoiTool(tool);
    if (tool !== "none") {
      setSelectedRoiVertexIdx(null);
      setDisplayMode("toolpath");
      wsPrefs.suppressNextPrefSave();
      setViewMode("2d");
    }
  };

  return (
    <div className="app-shell">
      <WorkbenchTopbar
        version={wsPrefs.version} project={project} viewMode={viewMode}
        building={jobs.building} buildProgress={jobs.buildProgress} shuttingDown={shuttingDown}
        onViewModeChange={setViewMode}
        onStartBuild={() => {
          if (railSection === "config" && configEditorRef.current?.hasUnsavedChanges()) {
            setConfirmCompileDirtyOpen(true);
            return;
          }
          void jobs.handleStartBuild();
        }}
        onOpenPrefs={() => setPrefsOpen(true)} onRequestShutdown={() => setConfirmExitOpen(true)}
      />

      <div className="main-area">
        <ModeRail
          activeSection={railSection} leftCollapsed={leftCollapsed} rightOpen={rightOpen}
          selectedCount={selectedVectors.length} onSelectSection={handleSelectRailSection}
          onToggleLeftCollapse={() => setLeftCollapsed((v) => !v)} onToggleRightDrawer={() => setRightOpen((v) => !v)}
        />

        {railSection === "config" && (
          <React.Suspense
            fallback={
              <aside className="config-panel" style={leftCollapsed ? { display: "none" } : { width: sidebarWidth }}>
                <div className="config-scroll" style={{ color: "var(--text-muted)" }}>正在加载配置工作台...</div>
              </aside>
            }
          >
            <LazyConfigEditorPanel
              ref={configEditorRef} width={sidebarWidth} hidden={leftCollapsed} initialCsvPath={csvPath}
              defaultPathMode={wsPrefs.defaultPathMode} lastBrowseDir={wsPrefs.lastBrowseDir}
              generateVisuals={generateVisuals} onGenerateVisualsChange={setGenerateVisuals}
              onDefaultPathModeChange={wsPrefs.setDefaultPathMode} onBrowseDirUsed={wsPrefs.setLastBrowseDir}
              onClose={() => { if (project) { setRailSection("inspect"); setDisplayMode("toolpath"); } else setRailSection("project"); }}
              onLog={pushLog} onActivePartIdChange={setSelectedLayoutPartId}
              onLayoutPreviewChange={(preview, fitTop) => {
                setLayoutPreview(preview); setDisplayMode("layout");
                if (fitTop) { wsPrefs.suppressNextPrefSave(); setViewMode("2d"); requestViewportFit("top", "layout"); }
              }}
              onConfigSaved={(res) => {
                setCsvPath(res.csv_path); wsPrefs.refreshRecentState();
                if (res.layout_preview) {
                  setLayoutPreview(res.layout_preview); setDisplayMode("layout");
                  wsPrefs.suppressNextPrefSave(); setViewMode("2d"); requestViewportFit("top", "layout");
                }
              }}
              onCompileSaved={(savedCsv) => {
                setCsvPath(savedCsv); setProjectName(""); setRailSection("inspect");
                setDrawerOpen(true); void jobs.handleStartBuild(savedCsv, "");
              }}
            />
          </React.Suspense>
        )}

        {!leftCollapsed && railSection === "project" && (
          <ProjectSidebarPanel
            width={sidebarWidth} project={project} displayMode={displayMode} csvPath={csvPath}
            outputRoot={wsPrefs.outputRoot} projectName={projectName} allowCollision={allowCollision}
            exportAllSemantics={exportAllSemantics} generateVisuals={generateVisuals} recent={wsPrefs.recentState}
            onCsvPathChange={setCsvPath} onOutputRootChange={wsPrefs.setOutputRoot}
            onProjectNameChange={setProjectName} onAllowCollisionChange={setAllowCollision}
            onExportAllSemanticsChange={setExportAllSemantics}
            onGenerateVisualsChange={setGenerateVisuals}
            onDisplayModeChange={(mode) => {
              if (mode === "layout" && !layoutPreview && csvPath.trim()) void handlePreviewLayout();
              else setDisplayMode(mode);
            }}
            onOpenWizard={() => setWizardOpen(true)} onPickCsv={() => setPickerMode("csv")}
            onPickProject={() => setPickerMode("project")} onPreviewLayout={() => void handlePreviewLayout()}
            onOpenConfig={() => handleSelectRailSection("config")} onExportTemplate={() => void handleExportTemplate()}
            onOpenEval={() => { setRightOpen(true); setRightTab("eval"); }}
            onOpenRecentProject={(p) => void loadOpenedProject(p)}
            onSelectRecentCsv={(p) => {
              setCsvPath(p);
              void recordRecentItem("csv", p).then((r) => wsPrefs.setRecentState(r.recent)).catch(() => undefined);
              pushLog("INFO", `已选定配置 CSV: ${p}`);
            }}
            onRemoveRecent={(kind, p) => void removeRecentItem(kind, p).then((r) => wsPrefs.setRecentState(r.recent)).catch(() => undefined)}
            onClearRecent={() => void removeRecentItem("all").then((r) => wsPrefs.setRecentState(r.recent)).catch(() => undefined)}
          />
        )}

        {!leftCollapsed && railSection === "inspect" && (
          <InspectSidebarPanel
            width={sidebarWidth} project={project} viewMode={viewMode} stackMode={stackMode}
            partFilter={partFilter} activeLayer={activeLayer} rangeStart={rangeStart} rangeEnd={rangeEnd}
            ghostPrev={ghostPrev} lowerOpacity={lowerOpacity} lowerContourOnly={lowerContourOnly}
            zScale={zScale} colorMode={colorMode} visibleZones={visibleZones} showSpots={showSpots}
            showJumps={showJumps} showArrows={showArrows} showChamberEnvelope={showChamberEnvelope}
            layerData={layerState.layerData}
            onPartFilterChange={(v) => {
              layerState.stopPlayback();
              setPartFilter(v);
              const nextSpan = Math.max(1, Math.min(MAX_LAYER_QUERY_SPAN, Math.floor(200 / (v === "all" ? layerState.projectPartCount : 1))));
              setRangeEnd((prev) => Math.max(rangeStart, Math.min(layerState.totalLayers, prev, rangeStart + nextSpan - 1)));
            }}
            onStackModeChange={(m) => { if (m === "range") layerState.stopPlayback(); setStackMode(m); }}
            onRangeStartChange={(v) => {
              const s = Math.max(1, Math.min(layerState.totalLayers, v));
              setRangeStart(s);
              setRangeEnd((prev) => Math.max(s, Math.min(layerState.totalLayers, prev, s + layerState.effectiveMaxSpan - 1)));
            }}
            onRangeEndChange={(v) => {
              const e = Math.max(1, Math.min(layerState.totalLayers, v));
              setRangeEnd(e);
              setRangeStart((prev) => Math.min(e, Math.max(1, prev, e - layerState.effectiveMaxSpan + 1)));
            }}
            onGhostPrevChange={setGhostPrev} onLowerOpacityChange={setLowerOpacity}
            onLowerContourOnlyChange={setLowerContourOnly} onZScaleChange={setZScale}
            onColorModeChange={setColorMode}
            onToggleZone={(zk) => setVisibleZones((p) => ({ ...p, [zk]: !p[zk] }))}
            onShowSpotsChange={setShowSpots} onShowJumpsChange={setShowJumps}
            onShowArrowsChange={setShowArrows} onShowChamberEnvelopeChange={setShowChamberEnvelope}
          />
        )}

        {!leftCollapsed && (
          <div
            role="separator"
            aria-orientation="vertical"
            aria-label="调整左侧边栏宽度"
            aria-valuenow={sidebarWidth}
            aria-valuemin={280}
            aria-valuemax={520}
            tabIndex={0}
            className={`panel-resizer ${resizingSidebar ? "dragging" : ""}`}
            onPointerDown={startResizingSidebar}
            onKeyDown={(e) => {
              if (e.key === "ArrowLeft") {
                e.preventDefault();
                setSidebarWidth((w) => Math.max(280, w - 16));
              } else if (e.key === "ArrowRight") {
                e.preventDefault();
                setSidebarWidth((w) => Math.min(520, w + 16));
              } else if (e.key === "Home") {
                e.preventDefault();
                setSidebarWidth(280);
              } else if (e.key === "End") {
                e.preventDefault();
                setSidebarWidth(520);
              }
            }}
            title="拖拽或按左右方向键调整左侧工作栏宽度"
          />
        )}

        <main className="main-viewport-region" aria-label="2D/3D 轨迹视口">
          <ErrorBoundary compact title="3D 视口渲染出现异常" onReset={() => setDisplayMode("toolpath")}>
          <ThreeViewport
            ref={viewportRef} fitRequest={fitRequest} viewMode={viewMode} stackMode={stackMode}
            activeLayer={activeLayer} totalLayers={layerState.totalLayers}
            activeLayerZmm={project?.layer_z_mm[String(activeLayer)] || 0}
            zScale={viewMode === "2d" ? 1 : zScale} lowerOpacity={lowerOpacity}
            lowerContourOnly={lowerContourOnly} colorMode={colorMode} visibleZones={visibleZones}
            showSpots={showSpots} showJumps={showJumps} showArrows={showArrows}
            playbackRatio={layerState.playbackRatio} playing={layerState.playing}
            playAllLayers={layerState.playAllLayers} playbackSpeed={layerState.playbackSpeed}
            basePlateX={layoutPreview?.base_plate_x_mm || project?.manifest.base_plate_x_mm || 100}
            basePlateY={layoutPreview?.base_plate_y_mm || project?.manifest.base_plate_y_mm || 100}
            gasFlowAngleDeg={activeGasAngle} showChamberEnvelope={showChamberEnvelope}
            allowLayoutDrag={!leftCollapsed && railSection === "config"}
            hasProject={Boolean(project)} layerData={layerState.layerData} layoutPreview={layoutPreview}
            displayMode={displayMode} selectedVecKeys={selectedVecKeys} roiTool={roiTool} activeRoi={roiBox}
            selectedRoiVertexIdx={selectedRoiVertexIdx} onSelectRoiVertex={setSelectedRoiVertexIdx}
            selectedLayoutPartId={selectedLayoutPartId}
            onLayoutPartSelect={(pid) => { setSelectedLayoutPartId(pid); configEditorRef.current?.selectPartById(pid); }}
            onLayoutPartMove={(pid, nextCx, nextCy) => { setSelectedLayoutPartId(pid); configEditorRef.current?.movePartById(pid, nextCx, nextCy); }}
            onSelectionChange={(sel) => { setSelectedVectors(sel); if (sel.length >= 2) { setRightOpen(true); setRightTab("edit"); } }}
            onRoiSelected={(roi, matched) => {
              setRoiBox(roi); setSelectedRoiVertexIdx(null); setSelectedVectors(matched);
              setRightOpen(true); setRightTab(roi.shape === "polygon" ? "rules" : matched.length > 0 ? "edit" : "rules");
              const desc = roi.shape === "polygon" && roi.polygon_xy_mm
                ? `${roi.polygon_xy_mm.length} 边形`
                : `[${roi.xmin_mm}, ${roi.xmax_mm}]×[${roi.ymin_mm}, ${roi.ymax_mm}]`;
              pushLog("INFO", `2D ROI 区域 Part ${roi.part_id} ${desc}：命中 ${matched.length} 条轨迹`);
            }}
            onRoiChange={(nextRoi, matched) => { setRoiBox(nextRoi); setSelectedVectors(matched); }}
            onRoiToolChange={handleRoiToolChange}
            onActiveLayerChange={layerState.handleUserActiveLayerChange}
            onTogglePlay={layerState.togglePlay} onTogglePlayAllLayers={layerState.togglePlayAllLayers}
            onCyclePlaybackSpeed={layerState.cyclePlaybackSpeed}
            onPlaybackRatioChange={(r) => { layerState.stopPlayback(); layerState.setPlaybackRatio(r); }}
            onEmptyNewProject={() => setWizardOpen(true)} onEmptyOpenProject={() => setPickerMode("project")}
            onEmptyExportTemplate={() => void handleExportTemplate()}
          />
        </ErrorBoundary>
        </main>

        {rightOpen && (
          <React.Suspense
            fallback={<aside className="right-drawer"><div style={{ padding: 14, color: "var(--text-muted)", fontSize: 12 }}>正在加载右侧工具抽屉...</div></aside>}
          >
            <LazyRightWorkbenchDrawer
              project={project} activeLayer={activeLayer} partFilter={partFilter}
              layerData={layerState.layerData} selectedVectors={selectedVectors} roiBox={roiBox}
              roiTool={roiTool} selectedVertexIdx={selectedRoiVertexIdx} gasFlowAngleDeg={activeGasAngle}
              includeDisabled={includeDisabled} csvPath={csvPath} activeTab={rightTab}
              benchmarkRecords={jobs.benchmarkRecords} benchmarkRunning={jobs.benchmarkRunning}
              onTabChange={setRightTab} onClose={() => setRightOpen(false)}
              onToggleIncludeDisabled={setIncludeDisabled} onQuickSelectVectors={setSelectedVectors}
              onRoiToolChange={handleRoiToolChange} onSelectVertex={setSelectedRoiVertexIdx}
              onRoiBoxChange={setRoiBox}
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
                        if (nextParts[key]) nextParts[key] = { ...nextParts[key], pure_scan_mode: "adaptive" };
                      }
                      nextManifest = { ...prev.manifest, parts: nextParts };
                    }
                    return { ...prev, manifest: nextManifest, audit_report: newAudit || prev.audit_report };
                  });
                }
                setLayerReloadSeq((s) => s + 1);
                pushLog(newAudit && !newAudit.passed ? "ERROR" : "INFO", msg);
              }}
              onBenchmarkStarted={(jobId) => { jobs.setBenchmarkRunning(true); setDrawerOpen(true); jobs.attachJobStream(jobId, "benchmark"); }}
              onLog={pushLog}
            />
          </React.Suspense>
        )}
      </div>

      <LogStatusDrawer
        drawerOpen={drawerOpen} building={jobs.building} buildProgress={jobs.buildProgress}
        logFilter={logFilter} logs={logs} onToggleOpen={() => setDrawerOpen((v) => !v)}
        onLogFilterChange={setLogFilter} onClearLogs={() => setLogs([])}
      />

      <AppModals
        confirmExitOpen={confirmExitOpen} onCancelExit={() => setConfirmExitOpen(false)}
        onConfirmExit={() => { setConfirmExitOpen(false); void executeShutdown(); }}
        confirmCompileDirtyOpen={confirmCompileDirtyOpen}
        onCancelCompileDirty={() => setConfirmCompileDirtyOpen(false)}
        onConfirmCompileDirty={() => { setConfirmCompileDirtyOpen(false); void jobs.handleStartBuild(); }}
        pendingNavAction={pendingNavAction} onCancelPendingNav={() => setPendingNavAction(null)}
        onConfirmPendingNav={() => { const act = pendingNavAction; setPendingNavAction(null); if (act) act(); }}
        pickerMode={pickerMode} project={project} outputRoot={wsPrefs.outputRoot}
        lastBrowseDir={wsPrefs.lastBrowseDir} onClosePicker={() => setPickerMode(null)}
        onSelectFsPath={(mode, selected) => {
          setPickerMode(null);
          const parentDir = selected.replace(/[\\/][^\\/]+$/, "");
          if (parentDir && parentDir !== selected) wsPrefs.setLastBrowseDir(parentDir);
          if (mode === "csv") {
            setCsvPath(selected);
            void recordRecentItem("csv", selected).then((r) => wsPrefs.setRecentState(r.recent)).catch(() => undefined);
            pushLog("INFO", `已选定配置 CSV: ${selected}`);
          } else void loadOpenedProject(selected);
        }}
        prefsOpen={prefsOpen} userPrefs={wsPrefs.userPrefs} userHomeDir={wsPrefs.userHomeDir}
        logsDir={wsPrefs.logsDir} onClosePrefs={() => setPrefsOpen(false)}
        onSavePrefs={wsPrefs.handleSaveUserPrefs} onResetPrefs={wsPrefs.handleResetUserPrefs}
        wizardOpen={wizardOpen} defaultPathMode={wsPrefs.defaultPathMode} samplesDir={wsPrefs.samplesDir}
        onCloseWizard={() => setWizardOpen(false)} onLog={pushLog}
        onWizardCreatedForEdit={(res) => {
          setWizardOpen(false); setCsvPath(res.csv_path); wsPrefs.refreshRecentState();
          setProjectName(""); setLayoutPreview(res.layout_preview); setDisplayMode("layout");
          wsPrefs.suppressNextPrefSave(); setViewMode("2d"); setLeftCollapsed(false);
          setRailSection("config"); if (sidebarWidth < 400) setSidebarWidth(420);
          requestViewportFit("top", "layout");
        }}
        onWizardCreatedForBuild={(res) => {
          setWizardOpen(false); setCsvPath(res.csv_path); wsPrefs.refreshRecentState();
          setProjectName(""); setLayoutPreview(res.layout_preview); setDisplayMode("layout");
          wsPrefs.suppressNextPrefSave(); setViewMode("2d"); setDrawerOpen(true);
          requestViewportFit("top", "layout"); void jobs.handleStartBuild(res.csv_path, "");
        }}
      />
    </div>
  );
};
