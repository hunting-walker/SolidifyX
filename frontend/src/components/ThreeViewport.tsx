/**
 * SolidifyX 2D/3D Three.js 核心交互视口组件。
 *
 * 架构说明：
 *  1. 渲染调度采用按需 `requestAnimationFrame`（`scheduleRender`）+ 阻尼余震帧（`settleFramesRef`），静止时零 GPU 空转；
 *  2. 2D 模式切换为正交顶视相机（锁旋转），3D 模式为透视相机，通过 `worldGroup` / `highlightGroup` / `roiGroup` 分层隔离重建开销；
 *  3. 交互逻辑委托至 `useViewportInteractions`，覆盖层投影/渲染与相机预设分别委托至 `projectOverlays`、`ViewportOverlayBars` 与 `cameraPresets`。
 */
import React, { useEffect, useImperativeHandle, useRef, useState } from "react";
import {
  Group,
  Vector3,
  type Camera,
  type CanvasTexture,
  type LineBasicMaterial,
  type LineSegments,
  type Mesh,
  type OrthographicCamera,
  type PerspectiveCamera,
  type Points,
  type Scene,
  type WebGLRenderer,
} from "three";
import type { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import type {
  CameraPreset,
  ColorMode,
  LayerQueryResponse,
  LayoutPreviewResponse,
  PickedVectorInfo,
  RoiBoxLocal,
  RoiDrawTool,
  StackMode,
  ViewMode,
  ZoneKey,
} from "../types";
import {
  buildBuildPlateGroup,
  buildChamberEnvelopeGroup,
  disposeThreeGroup,
} from "./threeHelpers";
import { populateHighlightGroup } from "./viewport/buildHighlightGroup";
import {
  buildToolpathOrLayoutScene,
  recolorToolpathScene,
  updateLayoutSelectionMaterials,
  vectorKeyOf,
  type ColorTargetBuffers,
  type LayoutPartStyleHandle,
  type PlaybackStep,
  type RawBounds,
  type TopPickEntry,
} from "./viewport/buildToolpathScene";
import { applyCameraPreset, syncScaledBounds } from "./viewport/cameraPresets";
import { projectViewportOverlays } from "./viewport/projectOverlays";
import { buildRoiOverlayThreeGroup, computePolygonBounds } from "./viewport/roiGeometry";
import { initViewportWebGL } from "./viewport/setupWebGLViewport";
import { useViewportInteractions, type VertexDragState } from "./viewport/useViewportInteractions";
import { ViewportEmptyState } from "./viewport/ViewportEmptyState";
import { ViewportLayerScrubber } from "./viewport/ViewportLayerScrubber";
import { ViewportOverlayBars } from "./viewport/ViewportOverlayBars";
import { ViewportPlaybackBar } from "./viewport/ViewportPlaybackBar";
import { ViewportRoiVertexOverlay } from "./viewport/ViewportRoiVertexOverlay";
import { ViewportVectorHud } from "./viewport/ViewportVectorHud";
import { ViewportViewCube, type ViewCubeHandle } from "./viewport/ViewportViewCube";

export { vectorKeyOf };

export interface ViewportHandle {
  applyCameraPreset: (preset: CameraPreset) => void;
  setPlaybackRatioLive: (ratio: number) => void;
}

interface ThreeViewportProps {
  viewMode: ViewMode; stackMode: StackMode; activeLayer: number; totalLayers: number; activeLayerZmm: number;
  zScale: number; lowerOpacity: number; lowerContourOnly: boolean; colorMode: ColorMode;
  visibleZones: Record<ZoneKey, boolean>; showSpots: boolean; showJumps: boolean; showArrows: boolean;
  playbackRatio: number; playing: boolean; playAllLayers: boolean; playbackSpeed: 0.5 | 1 | 2 | 4;
  basePlateX: number; basePlateY: number; gasFlowAngleDeg?: number; showChamberEnvelope?: boolean;
  allowLayoutDrag?: boolean; hasProject: boolean; layerData: LayerQueryResponse | null;
  layoutPreview: LayoutPreviewResponse | null; displayMode: "toolpath" | "layout"; selectedVecKeys: string[];
  roiTool: RoiDrawTool; activeRoi: RoiBoxLocal | null; selectedRoiVertexIdx: number | null;
  onSelectRoiVertex: (idx: number | null) => void;
  onSelectionChange: (selected: PickedVectorInfo[], primary: PickedVectorInfo | null) => void;
  onRoiSelected: (roi: RoiBoxLocal, matched: PickedVectorInfo[]) => void;
  onRoiChange: (roi: RoiBoxLocal, matched: PickedVectorInfo[]) => void;
  onRoiToolChange: (tool: RoiDrawTool) => void; onActiveLayerChange: (layer: number) => void;
  onTogglePlay: () => void; onTogglePlayAllLayers: () => void; onCyclePlaybackSpeed: () => void;
  onPlaybackRatioChange: (ratio: number) => void; onEmptyNewProject: () => void;
  onEmptyOpenProject: () => void; onEmptyExportTemplate: () => void;
  selectedLayoutPartId?: number | null;
  onLayoutPartSelect?: (partId: number) => void;
  onLayoutPartMove?: (partId: number, nextCx: number, nextCy: number) => void;
  fitRequest?: { id: number; preset: CameraPreset; targetMode?: "layout" | "toolpath" } | null;
}

export const ThreeViewport = React.forwardRef<ViewportHandle, ThreeViewportProps>((props, ref) => {
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const hostRef = useRef<HTMLDivElement | null>(null);
  const viewCubeRef = useRef<ViewCubeHandle | null>(null);
  const cursorTextRef = useRef<HTMLSpanElement | null>(null);
  const playbackRatioRef = useRef(props.playbackRatio);
  const pickedInfoMapRef = useRef<Map<string, PickedVectorInfo>>(new Map());

  const sceneRef = useRef<Scene | null>(null);
  const rendererRef = useRef<WebGLRenderer | null>(null);
  const perspCamRef = useRef<PerspectiveCamera | null>(null);
  const orthoCamRef = useRef<OrthographicCamera | null>(null);
  const activeCamRef = useRef<Camera | null>(null);
  const controlsRef = useRef<OrbitControls | null>(null);

  const plateGroupRef = useRef<Group>(new Group());
  const chamberGroupRef = useRef<Group>(new Group());
  const worldGroupRef = useRef<Group>(new Group());
  const highlightGroupRef = useRef<Group>(new Group());
  const roiGroupRef = useRef<Group>(new Group());
  const overlayGroupRef = useRef<Group>(new Group());
  const spotTexRef = useRef<CanvasTexture | null>(null);
  const roiOverlayRafRef = useRef<number>(0);
  const [hostSize, setHostSize] = useState<{ w: number; h: number }>({ w: 800, h: 600 });
  const roiVertexRefs = useRef<Map<number, HTMLDivElement>>(new Map());
  const roiPopoverRef = useRef<HTMLDivElement | null>(null);
  const vertexDragRefBridge = useRef<React.MutableRefObject<VertexDragState | null> | null>(null);

  const topLinesObjRef = useRef<LineSegments | null>(null);
  const topSpotsObjRef = useRef<Points | null>(null);
  const topJumpsObjRef = useRef<LineSegments | null>(null);
  const topArrowsObjRef = useRef<Mesh | null>(null);
  const lowerLinesObjRef = useRef<LineSegments | null>(null);
  const lowerLinesMatRef = useRef<LineBasicMaterial | null>(null);
  const layoutPartStylesRef = useRef<Map<number, LayoutPartStyleHandle>>(new Map());
  const colorTargetsRef = useRef<ColorTargetBuffers>({
    topLines: new Int32Array(0),
    topSpots: new Int32Array(0),
    lowerLines: new Int32Array(0),
  });
  const lastShowArrowsRef = useRef<boolean>(props.showArrows);
  const lastColorModeRef = useRef<ColorMode>(props.colorMode);
  const topFocusMarkerRef = useRef<Mesh | null>(null);
  const topPickListRef = useRef<TopPickEntry[]>([]);
  const topTimelineRef = useRef<PlaybackStep[]>([]);
  const layoutPartGroupsRef = useRef<Map<number, Group>>(new Map());
  const layoutLabelRefs = useRef<Map<number, HTMLDivElement>>(new Map());
  const lastLayoutPreviewRef = useRef<LayoutPreviewResponse | null>(null);
  const lastFitRequestIdRef = useRef<number>(0);

  const [contextLost, setContextLost] = useState<boolean>(false);
  const contextLostRef = useRef<boolean>(false);
  const propsRef = useRef(props);
  propsRef.current = props;

  const rafHandleRef = useRef<number>(0);
  const isRunningFrameRef = useRef<boolean>(false);
  const settleFramesRef = useRef<number>(0);
  const projVecRef = useRef(new Vector3());
  const lastCamPosRef = useRef(new Vector3());
  const lastTargetRef = useRef(new Vector3());
  const rawBoundsRef = useRef<RawBounds>({
    valid: false, minX: 0, maxX: 0, minY: 0, maxY: 0, minZ: 0, maxZ: 0,
  });
  const boundsCenterRef = useRef<Vector3>(new Vector3(0, 0, 0));
  const boundsRadiusRef = useRef<number>(25);

  const effectiveZScale = (mode = propsRef.current.displayMode, zScale = propsRef.current.zScale) =>
    mode === "layout" ? 1 : zScale;

  /** 返回当前激活层的世界 Z 坐标（mm × 有效 Z 拉伸比），统一反投影/吸附/拖拽平面。 */
  const getActiveSliceZWorld = (): number => {
    if (propsRef.current.displayMode === "layout") return 0;
    const ld = propsRef.current.layerData;
    const activeSlice = ld?.slices.find((s) => s.layer_num === propsRef.current.activeLayer);
    const zMm = activeSlice?.z_mm ?? propsRef.current.activeLayerZmm ?? topPickListRef.current[0]?.gz ?? 0;
    return zMm * effectiveZScale();
  };

  const getVisiblePickList = (): TopPickEntry[] => {
    const r = Math.max(0.01, Math.min(1, playbackRatioRef.current));
    const timeline = topTimelineRef.current;
    const list = topPickListRef.current;
    const sliced = r >= 0.999 || timeline.length === 0
      ? list
      : list.slice(0, timeline[Math.min(timeline.length - 1, Math.max(0, Math.floor((timeline.length - 1) * r)))]?.pickCount ?? list.length);
    return propsRef.current.showSpots ? sliced : sliced.filter((e) => !e.info.is_spot);
  };

  /** 调度按需渲染帧：同步 ViewCube 姿态、布局徽章及多边形 ROI 顶点/坐标浮窗屏幕投影。 */
  const scheduleRender = (extraSettleFrames = 2) => {
    settleFramesRef.current = Math.max(settleFramesRef.current, extraSettleFrames);
    if (contextLostRef.current || rafHandleRef.current !== 0 || isRunningFrameRef.current) return;
    const run = () => {
      rafHandleRef.current = 0;
      if (contextLostRef.current) return;
      const renderer = rendererRef.current;
      const scene = sceneRef.current;
      const cam = activeCamRef.current;
      const ctrl = controlsRef.current;
      const host = hostRef.current;
      if (!renderer || !scene || !cam || !host) return;

      isRunningFrameRef.current = true;
      let moved = false;
      try {
        if (ctrl) {
          lastCamPosRef.current.copy(cam.position);
          lastTargetRef.current.copy(ctrl.target);
          ctrl.update();
          moved =
            lastCamPosRef.current.distanceToSquared(cam.position) > 1e-8 ||
            lastTargetRef.current.distanceToSquared(ctrl.target) > 1e-8;
        }
        renderer.render(scene, cam);
        viewCubeRef.current?.syncQuaternion(cam.quaternion);
        projectViewportOverlays({
          cam,
          hostWidth: host.clientWidth,
          hostHeight: host.clientHeight,
          projVec: projVecRef.current,
          displayMode: propsRef.current.displayMode,
          layoutPreview: propsRef.current.layoutPreview,
          layoutLabelRefs: layoutLabelRefs.current,
          layoutPartGroups: layoutPartGroupsRef.current,
          activeRoi: propsRef.current.activeRoi,
          layerData: propsRef.current.layerData,
          activeLayer: propsRef.current.activeLayer,
          effectiveZScale: effectiveZScale(),
          selectedRoiVertexIdx: propsRef.current.selectedRoiVertexIdx,
          roiVertexRefs: roiVertexRefs.current,
          roiPopoverEl: roiPopoverRef.current,
          isDraggingVertex: Boolean(vertexDragRefBridge.current?.current),
        });
      } finally {
        isRunningFrameRef.current = false;
      }

      if (moved) settleFramesRef.current = Math.max(settleFramesRef.current, 2);
      else if (settleFramesRef.current > 0) settleFramesRef.current -= 1;
      if (settleFramesRef.current > 0 && !contextLostRef.current) {
        rafHandleRef.current = requestAnimationFrame(run);
      }
    };
    rafHandleRef.current = requestAnimationFrame(run);
  };

  const rebuildRoiOverlayRef = useRef<(overridePts?: [number, number][]) => void>(() => {});
  const scheduleRoiOverlayUpdate = (overridePts?: [number, number][]) => {
    if (roiOverlayRafRef.current) cancelAnimationFrame(roiOverlayRafRef.current);
    roiOverlayRafRef.current = requestAnimationFrame(() => {
      roiOverlayRafRef.current = 0;
      rebuildRoiOverlayRef.current(overridePts);
    });
  };

  const interactions = useViewportInteractions({
    displayMode: props.displayMode, viewMode: props.viewMode, stackMode: props.stackMode,
    activeLayer: props.activeLayer, allowLayoutDrag: props.allowLayoutDrag, layerData: props.layerData,
    layoutPreview: props.layoutPreview, selectedVecKeys: props.selectedVecKeys, showSpots: props.showSpots, roiTool: props.roiTool,
    activeRoi: props.activeRoi, wrapRef, hostRef, rendererRef, activeCamRef, controlsRef,
    layoutPartGroupsRef, roiVertexRefs, pickedInfoMapRef, cursorTextRef, projVecRef,
    getEffectiveZScale: () => effectiveZScale(), getActiveSliceZWorld, getVisiblePickList,
    scheduleRender, scheduleRoiOverlayUpdate, onSelectRoiVertex: props.onSelectRoiVertex,
    onSelectionChange: props.onSelectionChange, onRoiSelected: props.onRoiSelected,
    onRoiChange: props.onRoiChange, onRoiToolChange: props.onRoiToolChange,
    onLayoutPartSelect: props.onLayoutPartSelect, onLayoutPartMove: props.onLayoutPartMove,
  });
  // 桥接顶点拖拽 ref，确保 scheduleRender 首帧即可抑制浮窗抖动而不依赖 React 异步重渲染
  vertexDragRefBridge.current = interactions.vertexDragRef;

  rebuildRoiOverlayRef.current = (overridePts?: [number, number][]) => {
    const p = propsRef.current;
    const rg = roiGroupRef.current;
    disposeThreeGroup(rg);
    if (p.displayMode === "toolpath" && p.layerData) {
      const refSlice = p.activeRoi
        ? p.layerData.slices.find((s) => s.part_id === p.activeRoi!.part_id && s.layer_num === p.activeLayer) ||
          p.layerData.slices.find((s) => s.part_id === p.activeRoi!.part_id)
        : p.layerData.slices.find((s) => s.layer_num === p.activeLayer) || p.layerData.slices[0];
      if (refSlice) {
        const effRoi =
          overridePts && p.activeRoi
            ? { ...p.activeRoi, shape: "polygon" as const, polygon_xy_mm: overridePts, ...computePolygonBounds(overridePts) }
            : p.activeRoi;
        rg.add(
          buildRoiOverlayThreeGroup(
            effRoi,
            interactions.draftPolyPtsRef.current,
            p.roiTool === "polygon" ? interactions.cursorWorldRef.current : null,
            refSlice.cx_mm,
            refSlice.cy_mm,
            refSlice.z_mm,
            p.selectedRoiVertexIdx
          )
        );
      }
    }
    scheduleRender(1);
  };

  const updateScaledBounds = (scaleZ: number) => {
    boundsRadiusRef.current = syncScaledBounds({
      rawBounds: rawBoundsRef.current,
      effectiveZScale: effectiveZScale(propsRef.current.displayMode, scaleZ),
      basePlateX: propsRef.current.basePlateX,
      basePlateY: propsRef.current.basePlateY,
      boundsCenter: boundsCenterRef.current,
      perspCam: perspCamRef.current,
      orthoCam: orthoCamRef.current,
      focusMarker: topFocusMarkerRef.current,
    });
  };

  /** 根据回放进度通过 `setDrawRange` 动态裁剪顶层轨迹显示范围，零几何体重建开销。 */
  const applyPlaybackDrawRange = () => {
    const r = Math.max(0.01, Math.min(1, playbackRatioRef.current));
    const timeline = topTimelineRef.current;
    if (timeline.length === 0) {
      if (topFocusMarkerRef.current) topFocusMarkerRef.current.visible = false;
      return;
    }
    const stepIdx = r >= 0.999 ? timeline.length - 1 : Math.min(timeline.length - 1, Math.max(0, Math.floor((timeline.length - 1) * r)));
    const st = timeline[stepIdx];
    if (topLinesObjRef.current) topLinesObjRef.current.geometry.setDrawRange(0, st.lineVerts);
    if (topSpotsObjRef.current) topSpotsObjRef.current.geometry.setDrawRange(0, st.spotVerts);
    if (topJumpsObjRef.current) topJumpsObjRef.current.geometry.setDrawRange(0, st.jumpVerts);
    if (topArrowsObjRef.current) topArrowsObjRef.current.geometry.setDrawRange(0, st.arrowVerts);
    const focus = topFocusMarkerRef.current;
    if (focus && r < 0.999) {
      focus.position.set(st.gx2, st.gy2, st.gz * effectiveZScale());
      focus.visible = true;
    } else if (focus) {
      focus.visible = false;
    }
    scheduleRender(1);
  };

  const applyPresetInternal = (preset: CameraPreset, modeOverride?: ViewMode) => {
    const ctrl = controlsRef.current;
    const persp = perspCamRef.current;
    const ortho = orthoCamRef.current;
    const host = hostRef.current;
    if (!ctrl || !persp || !ortho || !host) return;
    applyCameraPreset({
      preset,
      mode: modeOverride || propsRef.current.viewMode,
      controls: ctrl,
      perspCam: persp,
      orthoCam: ortho,
      hostWidth: host.clientWidth,
      hostHeight: host.clientHeight,
      boundsCenter: boundsCenterRef.current,
      boundsRadius: boundsRadiusRef.current,
      setActiveCamera: (cam) => { activeCamRef.current = cam; },
    });
    scheduleRender(4);
  };

  useImperativeHandle(ref, () => ({
    applyCameraPreset: (preset: CameraPreset) => applyPresetInternal(preset),
    setPlaybackRatioLive: (ratio: number) => {
      playbackRatioRef.current = ratio;
      applyPlaybackDrawRange();
    },
  }));

  // === WebGL 渲染器、正交/透视双相机、OrbitControls 及上下文丢失恢复生命周期 ===
  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    const res = initViewportWebGL({
      host,
      initialViewMode: props.viewMode,
      groups: {
        plate: plateGroupRef.current,
        chamber: chamberGroupRef.current,
        world: worldGroupRef.current,
        highlight: highlightGroupRef.current,
        roi: roiGroupRef.current,
        overlay: overlayGroupRef.current,
      },
      onPointerDownCapture: (e) => interactions.handleHostPointerDownCaptureRef.current(e),
      onControlsChange: () => scheduleRender(6),
      onContextLost: () => {
        contextLostRef.current = true;
        setContextLost(true);
        if (rafHandleRef.current !== 0) { cancelAnimationFrame(rafHandleRef.current); rafHandleRef.current = 0; }
      },
      onContextRestored: () => { contextLostRef.current = false; setContextLost(false); scheduleRender(4); },
      onResize: (nw, nh) => { setHostSize({ w: nw, h: nh }); scheduleRender(2); },
      onBeforeDispose: () => {
        if (rafHandleRef.current !== 0) { cancelAnimationFrame(rafHandleRef.current); rafHandleRef.current = 0; }
        isRunningFrameRef.current = false;
        settleFramesRef.current = 0;
      },
    });
    sceneRef.current = res.scene;
    rendererRef.current = res.renderer;
    perspCamRef.current = res.perspCam;
    orthoCamRef.current = res.orthoCam;
    activeCamRef.current = res.initialActiveCam;
    controlsRef.current = res.controls;
    spotTexRef.current = res.spotTex;
    topFocusMarkerRef.current = res.focusMarker;
    scheduleRender(2);
    return res.dispose;
  }, []);

  // === 主场景重建（排布几何或分层刀路轨迹） ===
  useEffect(() => {
    if (props.layoutPreview !== lastLayoutPreviewRef.current || props.displayMode !== "layout") {
      lastLayoutPreviewRef.current = props.layoutPreview;
      interactions.pendingDragsRef.current.clear();
    }
    disposeThreeGroup(worldGroupRef.current);
    pickedInfoMapRef.current.clear();
    const p = propsRef.current;
    const built = buildToolpathOrLayoutScene({
      worldGroup: worldGroupRef.current, displayMode: props.displayMode, layoutPreview: props.layoutPreview,
      selectedLayoutPartId: p.selectedLayoutPartId, layoutPartGroups: layoutPartGroupsRef.current,
      activeDrag: interactions.layoutDragRef.current, pendingDrags: interactions.pendingDragsRef.current,
      layerData: props.layerData, stackMode: props.stackMode, activeLayer: props.activeLayer,
      lowerOpacity: p.lowerOpacity, lowerContourOnly: props.lowerContourOnly,
      colorMode: p.colorMode, visibleZones: props.visibleZones, showSpots: p.showSpots,
      showJumps: p.showJumps, showArrows: p.showArrows, spotTex: spotTexRef.current,
      pickedInfoMap: pickedInfoMapRef.current,
    });
    topLinesObjRef.current = built.topLinesObj;
    topSpotsObjRef.current = built.topSpotsObj;
    topJumpsObjRef.current = built.topJumpsObj;
    topArrowsObjRef.current = built.topArrowsObj;
    lowerLinesObjRef.current = built.lowerLinesObj;
    lowerLinesMatRef.current = built.lowerLinesMat;
    layoutPartStylesRef.current = built.layoutPartStyles;
    colorTargetsRef.current = built.colorTargets;
    lastShowArrowsRef.current = p.showArrows;
    lastColorModeRef.current = p.colorMode;
    topPickListRef.current = built.pickList;
    topTimelineRef.current = built.timeline;
    rawBoundsRef.current = built.bounds;
    updateScaledBounds(props.zScale);
    applyPlaybackDrawRange();
    scheduleRender(2);
  }, [props.layerData, props.layoutPreview, props.displayMode, props.stackMode, props.activeLayer, props.lowerContourOnly, props.visibleZones]);

  // === 轻量快路径：显隐切换仅改 .visible，不重建几何缓冲 ===
  useEffect(() => {
    if (topSpotsObjRef.current) topSpotsObjRef.current.visible = props.showSpots;
    if (topJumpsObjRef.current) topJumpsObjRef.current.visible = props.showJumps;
    if (topArrowsObjRef.current) topArrowsObjRef.current.visible = props.showArrows;
    if (lastShowArrowsRef.current !== props.showArrows) {
      lastShowArrowsRef.current = props.showArrows;
      if (topLinesObjRef.current && props.displayMode === "toolpath") {
        recolorToolpathScene(
          {
            topLinesObj: topLinesObjRef.current,
            topSpotsObj: null,
            lowerLinesObj: null,
            colorTargets: colorTargetsRef.current,
          },
          props.layerData,
          props.colorMode,
          props.showArrows
        );
      }
    }
    scheduleRender(1);
  }, [props.showSpots, props.showJumps, props.showArrows]);

  // === 轻量快路径：着色模式切换仅原地覆写 color TypedArray ===
  useEffect(() => {
    if (props.displayMode !== "toolpath") return;
    if (lastColorModeRef.current === props.colorMode) return;
    lastColorModeRef.current = props.colorMode;
    recolorToolpathScene(
      {
        topLinesObj: topLinesObjRef.current,
        topSpotsObj: topSpotsObjRef.current,
        lowerLinesObj: lowerLinesObjRef.current,
        colorTargets: colorTargetsRef.current,
      },
      props.layerData,
      props.colorMode,
      props.showArrows
    );
    scheduleRender(1);
  }, [props.colorMode]);

  // === 轻量快路径：布局选中高亮仅更新材质透明度与边线色 ===
  useEffect(() => {
    if (props.displayMode !== "layout") return;
    updateLayoutSelectionMaterials(layoutPartStylesRef.current, props.selectedLayoutPartId);
    scheduleRender(1);
  }, [props.selectedLayoutPartId, props.displayMode]);

  // === 轻量快速通道：仅调整下层透明度材质，避免滑块拖动触发全量场景重建 ===
  useEffect(() => {
    if (lowerLinesMatRef.current) { lowerLinesMatRef.current.opacity = props.lowerOpacity; scheduleRender(1); }
  }, [props.lowerOpacity]);

  useEffect(() => {
    const effZ = effectiveZScale(props.displayMode, props.zScale);
    worldGroupRef.current.scale.set(1, 1, effZ);
    highlightGroupRef.current.scale.set(1, 1, effZ);
    roiGroupRef.current.scale.set(1, 1, effZ);
    updateScaledBounds(props.zScale);
    applyPlaybackDrawRange();
    scheduleRender(2);
  }, [props.zScale, props.displayMode, props.basePlateX, props.basePlateY]);

  useEffect(() => {
    disposeThreeGroup(plateGroupRef.current);
    plateGroupRef.current.add(buildBuildPlateGroup(props.basePlateX, props.basePlateY, { gasFlowAngleDeg: props.gasFlowAngleDeg ?? 0, showGasFlow: true, showChamberEnvelope: false }));
    scheduleRender(2);
  }, [props.basePlateX, props.basePlateY, props.gasFlowAngleDeg]);

  useEffect(() => {
    disposeThreeGroup(chamberGroupRef.current);
    if (props.viewMode === "3d" && props.showChamberEnvelope) {
      const effZ = effectiveZScale(props.displayMode, props.zScale);
      chamberGroupRef.current.add(buildChamberEnvelopeGroup(props.basePlateX, props.basePlateY, Math.max(18, (rawBoundsRef.current.maxZ || 1.2) * effZ * 1.25)));
    }
    scheduleRender(2);
  }, [props.basePlateX, props.basePlateY, props.showChamberEnvelope, props.viewMode, props.zScale, props.layerData, props.displayMode, props.stackMode, props.activeLayer]);

  useEffect(() => { applyPresetInternal(props.viewMode === "2d" ? "top" : "iso", props.viewMode); }, [props.viewMode]);

  useEffect(() => {
    const req = props.fitRequest;
    if (!req || req.id === lastFitRequestIdRef.current) return;
    if (req.targetMode && req.targetMode !== props.displayMode) return;
    if (!(props.displayMode === "layout" ? props.layoutPreview : props.layerData)) return;
    lastFitRequestIdRef.current = req.id;
    applyPresetInternal(req.preset, props.viewMode);
  }, [props.fitRequest, props.displayMode, props.layoutPreview, props.layerData, props.viewMode]);

  useEffect(() => { scheduleRender(2); }, [props.displayMode]);
  useEffect(() => {
    if (!props.playing) {
      playbackRatioRef.current = props.playbackRatio;
    }
    applyPlaybackDrawRange();
  }, [props.playbackRatio, props.playing, props.layerData, props.activeLayer]);

  useEffect(() => {
    const visiblePicks = props.showSpots
      ? topPickListRef.current
      : topPickListRef.current.filter((e) => !e.info.is_spot);
    const primary = populateHighlightGroup(highlightGroupRef.current, visiblePicks, props.selectedVecKeys, spotTexRef.current);
    interactions.setPickedVec(primary);
    scheduleRender(1);
  }, [props.selectedVecKeys, props.layerData, props.activeLayer, props.displayMode, props.visibleZones, props.showSpots, props.stackMode, props.lowerContourOnly]);

  useEffect(() => {
    rebuildRoiOverlayRef.current();
  }, [props.activeRoi, props.selectedRoiVertexIdx, interactions.draftPolyPts, props.roiTool, props.layerData, props.activeLayer, props.displayMode]);

  useEffect(() => () => { if (roiOverlayRafRef.current) cancelAnimationFrame(roiOverlayRafRef.current); }, []);

  const showEmptyCard = !props.hasProject && !(props.displayMode === "layout" && props.layoutPreview);
  const showLayerScrubber = props.displayMode === "toolpath" && props.hasProject && props.stackMode !== "range";
  const showPlaybackBar = props.displayMode === "toolpath" && props.hasProject;

  return (
    <div
      ref={wrapRef}
      className="viewport-wrap"
      onPointerMove={interactions.handlePointerMove}
      onPointerUp={interactions.handlePointerUp}
      onPointerCancel={interactions.handlePointerCancel}
      onLostPointerCapture={interactions.handleLostPointerCapture}
      onClick={interactions.handleClick}
      onDoubleClick={() => {
        if (props.displayMode === "toolpath" && props.roiTool === "polygon" && interactions.draftPolyPtsRef.current.length >= 3) {
          interactions.finalizeDraftPolygon();
        }
      }}
      onContextMenu={(ev) => {
        if (props.displayMode === "toolpath" && props.roiTool === "polygon") ev.preventDefault();
      }}
    >
      <div ref={hostRef} className="viewport-canvas-host" />
      <ViewportViewCube ref={viewCubeRef} onApplyPreset={(preset) => applyPresetInternal(preset)} />
      {showEmptyCard && (
        <ViewportEmptyState
          onNewProject={props.onEmptyNewProject}
          onOpenProject={props.onEmptyOpenProject}
          onExportTemplate={props.onEmptyExportTemplate}
        />
      )}
      <ViewportOverlayBars
        contextLost={contextLost}
        displayMode={props.displayMode}
        viewMode={props.viewMode}
        hasProject={props.hasProject}
        allowLayoutDrag={props.allowLayoutDrag}
        layoutPreview={props.layoutPreview}
        selectedLayoutPartId={props.selectedLayoutPartId}
        layoutLabelRefs={layoutLabelRefs}
        layoutDragHud={interactions.layoutDragHud}
        layoutHudNotice={interactions.layoutHudNotice}
        roiTool={props.roiTool}
        draftPolyCount={interactions.draftPolyPts.length}
        selectedVecCount={props.selectedVecKeys.length}
        marquee={interactions.marquee}
        cursorTextRef={cursorTextRef}
        layerData={props.layerData}
        colorMode={props.colorMode}
        onRoiToolChange={props.onRoiToolChange}
        onUndoDraftPoint={() => interactions.setDraftPolyPts((prev) => prev.slice(0, -1))}
        onFinalizeDraftPolygon={() => interactions.finalizeDraftPolygon()}
        onCancelDraftPolygon={() => {
          interactions.setDraftPolyPts([]);
          interactions.cursorWorldRef.current = null;
          props.onRoiToolChange("none");
        }}
      />
      {props.displayMode === "toolpath" && props.activeRoi?.shape === "polygon" && (props.activeRoi.polygon_xy_mm?.length || 0) >= 3 && (
        <ViewportRoiVertexOverlay
          activeRoi={props.activeRoi}
          selectedVertexIdx={props.selectedRoiVertexIdx}
          vertexRefs={roiVertexRefs}
          popoverRef={roiPopoverRef}
          hostWidth={hostSize.w}
          hostHeight={hostSize.h}
          draggingVertexIdx={interactions.draggingVertexIdx}
          onVertexPointerDown={interactions.handleVertexPointerDown}
          onSelectVertex={props.onSelectRoiVertex}
          onCommitVertexCoord={interactions.handleCommitVertexCoord}
          onInsertVertexAfter={interactions.handleInsertVertexAfter}
          onDeleteVertex={interactions.handleDeleteVertex}
        />
      )}
      {showLayerScrubber && (
        <ViewportLayerScrubber activeLayer={props.activeLayer} totalLayers={props.totalLayers} zMm={props.activeLayerZmm} onChangeLayer={props.onActiveLayerChange} />
      )}
      {showPlaybackBar && (
        <ViewportPlaybackBar
          playbackRatio={props.playbackRatio} playing={props.playing} playAllLayers={props.playAllLayers}
          playbackSpeed={props.playbackSpeed} activeLayer={props.activeLayer} totalLayers={props.totalLayers}
          stackMode={props.stackMode} onTogglePlay={props.onTogglePlay} onTogglePlayAllLayers={props.onTogglePlayAllLayers}
          onCycleSpeed={props.onCyclePlaybackSpeed} onReset={() => props.onPlaybackRatioChange(1.0)} onChangeRatio={props.onPlaybackRatioChange}
        />
      )}
      {interactions.pickedVec && (
        <ViewportVectorHud
          pickedVec={interactions.pickedVec}
          onClose={() => { interactions.setPickedVec(null); props.onSelectionChange([], null); }}
        />
      )}
    </div>
  );
});
