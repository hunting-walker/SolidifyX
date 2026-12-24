/**
 * SolidifyX 2D/3D Three.js 核心交互视口组件。
 *
 * 架构说明：
 *  1. 渲染调度采用按需 `requestAnimationFrame`（`scheduleRender`）+ 阻尼余震帧（`settleFramesRef`），静止时零 GPU 空转；
 *  2. 2D 模式切换为正交顶视相机（锁旋转），3D 模式为透视相机，通过 `worldGroup` / `highlightGroup` / `roiGroup` 分层隔离重建开销；
 *  3. 交互支持：零件布局拖拽与 Shift(1mm)/Alt(5mm) 吸附、矩形/多点折线 ROI 绘制与顶点浮窗跟随、单/多选轨迹拾取及 WebGL 上下文丢失恢复。
 */
import React, { useEffect, useImperativeHandle, useRef, useState } from "react";
import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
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
import { IconLock } from "./Icons";
import {
  buildBuildPlateGroup,
  buildChamberEnvelopeGroup,
  createSpotSpriteTexture,
  disposeThreeGroup,
  distToSegmentSq2D,
  pointInLayoutPart,
} from "./threeHelpers";
import {
  buildToolpathOrLayoutScene,
  vectorKeyOf,
  type PlaybackStep,
  type RawBounds,
  type TopPickEntry,
} from "./viewport/buildToolpathScene";
import {
  buildRoiOverlayThreeGroup,
  computePolygonBounds,
  round3,
  vectorMatchesRoiLocal,
} from "./viewport/roiGeometry";
import { ViewportEmptyState } from "./viewport/ViewportEmptyState";
import { ViewportLayerScrubber } from "./viewport/ViewportLayerScrubber";
import { ViewportPlaybackBar } from "./viewport/ViewportPlaybackBar";
import { ViewportRoiVertexOverlay } from "./viewport/ViewportRoiVertexOverlay";
import { ViewportVectorHud } from "./viewport/ViewportVectorHud";
import { ViewportViewCube, type ViewCubeHandle } from "./viewport/ViewportViewCube";

export { vectorKeyOf };

export interface ViewportHandle {
  applyCameraPreset: (preset: CameraPreset) => void;
}

interface ThreeViewportProps {
  viewMode: ViewMode;
  stackMode: StackMode;
  activeLayer: number;
  totalLayers: number;
  activeLayerZmm: number;
  zScale: number;
  lowerOpacity: number;
  lowerContourOnly: boolean;
  colorMode: ColorMode;
  visibleZones: Record<ZoneKey, boolean>;
  showSpots: boolean;
  showJumps: boolean;
  showArrows: boolean;
  playbackRatio: number;
  playing: boolean;
  playAllLayers: boolean;
  playbackSpeed: 0.5 | 1 | 2 | 4;
  basePlateX: number;
  basePlateY: number;
  gasFlowAngleDeg?: number;
  showChamberEnvelope?: boolean;
  allowLayoutDrag?: boolean;
  hasProject: boolean;
  layerData: LayerQueryResponse | null;
  layoutPreview: LayoutPreviewResponse | null;
  displayMode: "toolpath" | "layout";
  selectedVecKeys: string[];
  roiTool: RoiDrawTool;
  activeRoi: RoiBoxLocal | null;
  selectedRoiVertexIdx: number | null;
  onSelectRoiVertex: (idx: number | null) => void;
  onSelectionChange: (selected: PickedVectorInfo[], primary: PickedVectorInfo | null) => void;
  onRoiSelected: (roi: RoiBoxLocal, matched: PickedVectorInfo[]) => void;
  onRoiChange: (roi: RoiBoxLocal, matched: PickedVectorInfo[]) => void;
  onRoiToolChange: (tool: RoiDrawTool) => void;
  onActiveLayerChange: (layer: number) => void;
  onTogglePlay: () => void;
  onTogglePlayAllLayers: () => void;
  onCyclePlaybackSpeed: () => void;
  onPlaybackRatioChange: (ratio: number) => void;
  onEmptyNewProject: () => void;
  onEmptyOpenProject: () => void;
  onEmptyExportTemplate: () => void;
  selectedLayoutPartId?: number | null;
  onLayoutPartSelect?: (partId: number) => void;
  onLayoutPartMove?: (partId: number, nextCx: number, nextCy: number) => void;
  fitRequest?: { id: number; preset: CameraPreset; targetMode?: "layout" | "toolpath" } | null;
}

export const ThreeViewport = React.forwardRef<ViewportHandle, ThreeViewportProps>(
  (props, ref) => {
    const wrapRef = useRef<HTMLDivElement | null>(null);
    const hostRef = useRef<HTMLDivElement | null>(null);
    const viewCubeRef = useRef<ViewCubeHandle | null>(null);
    const cursorTextRef = useRef<HTMLSpanElement | null>(null);
    const [pickedVec, setPickedVec] = useState<PickedVectorInfo | null>(null);
    const [marquee, setMarquee] = useState<{ x1: number; y1: number; x2: number; y2: number } | null>(null);
    const pointerDownPosRef = useRef<{ x: number; y: number } | null>(null);
    const dragMovedRef = useRef(false);
    const marqueeStartRef = useRef<{ x: number; y: number } | null>(null);
    const capturedPointerIdRef = useRef<number | null>(null);
    const releasedPointerIdRef = useRef<number | null>(null);
    const playbackRatioRef = useRef(props.playbackRatio);
    playbackRatioRef.current = props.playbackRatio;
    const pickedInfoMapRef = useRef<Map<string, PickedVectorInfo>>(new Map());

    const sceneRef = useRef<THREE.Scene | null>(null);
    const rendererRef = useRef<THREE.WebGLRenderer | null>(null);
    const perspCamRef = useRef<THREE.PerspectiveCamera | null>(null);
    const orthoCamRef = useRef<THREE.OrthographicCamera | null>(null);
    const activeCamRef = useRef<THREE.Camera | null>(null);
    const controlsRef = useRef<OrbitControls | null>(null);

    const plateGroupRef = useRef<THREE.Group>(new THREE.Group());
    const chamberGroupRef = useRef<THREE.Group>(new THREE.Group());
    const worldGroupRef = useRef<THREE.Group>(new THREE.Group());
    const highlightGroupRef = useRef<THREE.Group>(new THREE.Group());
    const roiGroupRef = useRef<THREE.Group>(new THREE.Group());
    const overlayGroupRef = useRef<THREE.Group>(new THREE.Group());
    const spotTexRef = useRef<THREE.CanvasTexture | null>(null);
    const [draftPolyPts, setDraftPolyPts] = useState<[number, number][]>([]);
    const draftPolyPtsRef = useRef<[number, number][]>([]);
    draftPolyPtsRef.current = draftPolyPts;
    const cursorWorldRef = useRef<[number, number] | null>(null);
    const roiOverlayRafRef = useRef<number>(0);
    const [hostSize, setHostSize] = useState<{ w: number; h: number }>({ w: 800, h: 600 });
    const [draggingVertexIdx, setDraggingVertexIdx] = useState<number | null>(null);
    const roiVertexRefs = useRef<Map<number, HTMLDivElement>>(new Map());
    const vertexDragRef = useRef<{
      idx: number;
      startClientX: number;
      startClientY: number;
      origX: number;
      origY: number;
      curX: number;
      curY: number;
      moved: boolean;
      cx: number;
      cy: number;
      pendingPts: [number, number][] | null;
    } | null>(null);

    const topLinesObjRef = useRef<THREE.LineSegments | null>(null);
    const topSpotsObjRef = useRef<THREE.Points | null>(null);
    const topJumpsObjRef = useRef<THREE.LineSegments | null>(null);
    const topArrowsObjRef = useRef<THREE.Mesh | null>(null);
    const lowerLinesMatRef = useRef<THREE.LineBasicMaterial | null>(null);
    const roiPopoverRef = useRef<HTMLDivElement | null>(null);
    const topFocusMarkerRef = useRef<THREE.Mesh | null>(null);
    const topPickListRef = useRef<TopPickEntry[]>([]);
    const topTimelineRef = useRef<PlaybackStep[]>([]);
    const layoutPartGroupsRef = useRef<Map<number, THREE.Group>>(new Map());
    const layoutLabelRefs = useRef<Map<number, HTMLDivElement>>(new Map());
    const layoutDragRef = useRef<{
      partId: number;
      startWorldX: number;
      startWorldY: number;
      origCx: number;
      origCy: number;
      curCx: number;
      curCy: number;
      canDrag: boolean;
    } | null>(null);
    const pendingDragsRef = useRef<
      Map<number, { origCx: number; origCy: number; curCx: number; curCy: number }>
    >(new Map());
    const lastLayoutPreviewRef = useRef<LayoutPreviewResponse | null>(null);
    const lastFitRequestIdRef = useRef<number>(0);
    const handleHostPointerDownCaptureRef = useRef<(e: PointerEvent) => void>(() => {});
    const [layoutHudNotice, setLayoutHudNotice] = useState<string>("");
    const [layoutDragHud, setLayoutDragHud] = useState<{ partId: number; cx: number; cy: number; snap: string } | null>(null);
    const [contextLost, setContextLost] = useState<boolean>(false);
    const contextLostRef = useRef<boolean>(false);
    const lastDragHudKeyRef = useRef<string>("");
    const lastCursorTextRef = useRef<string>("");
    const propsRef = useRef(props);
    propsRef.current = props;

    const rafHandleRef = useRef<number>(0);
    const isRunningFrameRef = useRef<boolean>(false);
    const settleFramesRef = useRef<number>(0);
    const projVecRef = useRef(new THREE.Vector3());
    const raycasterRef = useRef(new THREE.Raycaster());
    const ndcVecRef = useRef(new THREE.Vector2());
    const planeRef = useRef(new THREE.Plane(new THREE.Vector3(0, 0, 1), 0));
    const hitPtRef = useRef(new THREE.Vector3());
    const lastCamPosRef = useRef(new THREE.Vector3());
    const lastTargetRef = useRef(new THREE.Vector3());

    const rawBoundsRef = useRef<RawBounds>({ valid: false, minX: 0, maxX: 0, minY: 0, maxY: 0, minZ: 0, maxZ: 0 });
    const boundsCenterRef = useRef<THREE.Vector3>(new THREE.Vector3(0, 0, 0));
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

    /** 调度按需渲染帧：同步 ViewCube 姿态、布局徽章及多边形 ROI 顶点/坐标浮窗屏幕投影。 */
    const scheduleRender = (extraSettleFrames = 2) => {
      settleFramesRef.current = Math.max(settleFramesRef.current, extraSettleFrames);
      if (contextLostRef.current) return;
      if (rafHandleRef.current !== 0 || isRunningFrameRef.current) return;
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

          const lp = propsRef.current.layoutPreview;
          if (propsRef.current.displayMode === "layout" && lp) {
            const cw = host.clientWidth || 1;
            const ch = host.clientHeight || 1;
            const pv = projVecRef.current;
            for (const pt of lp.parts) {
              const el = layoutLabelRefs.current.get(pt.part_id);
              if (!el) continue;
              const grp = layoutPartGroupsRef.current.get(pt.part_id);
              const gx = pt.cx_mm + (grp ? grp.position.x : 0);
              const gy = pt.cy_mm + (grp ? grp.position.y : 0);
              pv.set(gx, gy, 0.12).project(cam);
              if (!Number.isFinite(pv.z) || pv.z < -1 || pv.z > 1) {
                el.style.display = "none";
              } else {
                el.style.display = "";
                const sx = (pv.x * 0.5 + 0.5) * cw;
                const sy = (-pv.y * 0.5 + 0.5) * ch;
                el.style.transform = `translate(-50%, -50%) translate(${sx.toFixed(1)}px, ${sy.toFixed(1)}px)`;
              }
            }
          }

          const roi = propsRef.current.activeRoi;
          const ld = propsRef.current.layerData;
          if (
            propsRef.current.displayMode === "toolpath" &&
            roi &&
            roi.shape === "polygon" &&
            roi.polygon_xy_mm &&
            roi.polygon_xy_mm.length >= 3 &&
            ld
          ) {
            const sl =
              ld.slices.find((s) => s.part_id === roi.part_id && s.layer_num === propsRef.current.activeLayer) ||
              ld.slices.find((s) => s.part_id === roi.part_id);
            if (sl) {
              const cw = host.clientWidth || 1;
              const ch = host.clientHeight || 1;
              const pv = projVecRef.current;
              const effZ = effectiveZScale();
              const zWorld = (sl.z_mm + 0.008) * effZ;
              let selScreen: [number, number] | null = null;
              for (let i = 0; i < roi.polygon_xy_mm.length; i++) {
                const el = roiVertexRefs.current.get(i);
                if (!el) continue;
                const [lx, ly] = roi.polygon_xy_mm[i];
                pv.set(lx + sl.cx_mm, ly + sl.cy_mm, zWorld).project(cam);
                if (!Number.isFinite(pv.z) || pv.z < -1 || pv.z > 1) {
                  el.style.display = "none";
                } else {
                  el.style.display = "";
                  const sx = (pv.x * 0.5 + 0.5) * cw;
                  const sy = (-pv.y * 0.5 + 0.5) * ch;
                  el.style.transform = `translate(${sx.toFixed(1)}px, ${sy.toFixed(1)}px) translate(-50%, -50%)`;
                  if (i === propsRef.current.selectedRoiVertexIdx) selScreen = [sx, sy];
                }
              }
              const popEl = roiPopoverRef.current;
              if (popEl && selScreen && !vertexDragRef.current) {
                const pw = 216;
                const ph = 122;
                const left = Math.max(10, Math.min(Math.max(10, cw - pw - 10), selScreen[0] + 16));
                const top = Math.max(52, Math.min(Math.max(52, ch - ph - 48), selScreen[1] - 18));
                popEl.style.left = `${left.toFixed(1)}px`;
                popEl.style.top = `${top.toFixed(1)}px`;
              }
            }
          }
        } finally {
          isRunningFrameRef.current = false;
        }

        if (moved) {
          settleFramesRef.current = Math.max(settleFramesRef.current, 2);
        } else if (settleFramesRef.current > 0) {
          settleFramesRef.current -= 1;
        }
        if (settleFramesRef.current > 0 && !contextLostRef.current) {
          rafHandleRef.current = requestAnimationFrame(run);
        }
      };
      rafHandleRef.current = requestAnimationFrame(run);
    };

    /** 按当前显示模式与 Z 拉伸比同步相机近/远裁剪面及包围球中心，防止 Z 缩放后画面裁切。 */
    const syncScaledBounds = (scaleZ: number) => {
      const effScale = effectiveZScale(propsRef.current.displayMode, scaleZ);
      const rb = rawBoundsRef.current;
      if (rb.valid) {
        const cx = (rb.minX + rb.maxX) / 2;
        const cy = (rb.minY + rb.maxY) / 2;
        const cz = (rb.minZ + rb.maxZ) / 2;
        boundsCenterRef.current.set(cx, cy, cz * effScale);
        boundsRadiusRef.current = Math.max(
          5,
          Math.hypot(rb.maxX - rb.minX, rb.maxY - rb.minY, (rb.maxZ - rb.minZ) * effScale) * 0.55
        );
      } else {
        boundsCenterRef.current.set(0, 0, 0);
        boundsRadiusRef.current = Math.max(propsRef.current.basePlateX, propsRef.current.basePlateY) * 0.45;
      }
      const r = Math.max(boundsRadiusRef.current, 6);
      if (perspCamRef.current) {
        perspCamRef.current.near = Math.max(0.05, r * 0.001);
        perspCamRef.current.far = Math.max(5000, r * 12);
        perspCamRef.current.updateProjectionMatrix();
      }
      if (orthoCamRef.current) {
        orthoCamRef.current.near = 0.1;
        orthoCamRef.current.far = Math.max(3000, r * 8);
        orthoCamRef.current.updateProjectionMatrix();
      }
      if (topFocusMarkerRef.current) {
        const s = Math.max(0.6, Math.min(2.8, boundsRadiusRef.current * 0.018));
        topFocusMarkerRef.current.scale.set(s, s, s);
      }
    };

    const getVisiblePickList = (): TopPickEntry[] => {
      const r = Math.max(0.01, Math.min(1, playbackRatioRef.current));
      const timeline = topTimelineRef.current;
      const list = topPickListRef.current;
      if (r >= 0.999 || timeline.length === 0) return list;
      const stepIdx = Math.min(timeline.length - 1, Math.max(0, Math.floor((timeline.length - 1) * r)));
      const pCnt = timeline[stepIdx]?.pickCount ?? list.length;
      return list.slice(0, pCnt);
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
      const mode = modeOverride || propsRef.current.viewMode;
      const ctrl = controlsRef.current;
      const persp = perspCamRef.current;
      const ortho = orthoCamRef.current;
      const host = hostRef.current;
      if (!ctrl || !persp || !ortho || !host) return;

      const c = boundsCenterRef.current;
      const r = Math.max(boundsRadiusRef.current, 6);
      const prevTarget = ctrl.target.clone();
      ctrl.target.copy(c);

      if (mode === "2d" || preset === "top") {
        const aspect = Math.max(host.clientWidth / Math.max(host.clientHeight, 1), 0.1);
        const halfH = r * 1.15;
        ortho.left = -halfH * aspect;
        ortho.right = halfH * aspect;
        ortho.top = halfH;
        ortho.bottom = -halfH;
        ortho.zoom = 1;
        ortho.near = 0.1;
        ortho.far = Math.max(3000, r * 8);
        ortho.position.set(c.x, c.y, c.z + Math.max(400, r * 3));
        ortho.up.set(0, 1, 0);
        ortho.updateProjectionMatrix();
        if (mode === "2d") {
          ctrl.object = ortho;
          activeCamRef.current = ortho;
          ctrl.enableRotate = false;
          ctrl.mouseButtons = { LEFT: THREE.MOUSE.PAN, MIDDLE: THREE.MOUSE.PAN, RIGHT: THREE.MOUSE.PAN };
          ctrl.update();
          scheduleRender(4);
          return;
        }
      }

      persp.near = Math.max(0.05, r * 0.001);
      persp.far = Math.max(5000, r * 12);
      ctrl.object = persp;
      activeCamRef.current = persp;
      ctrl.enableRotate = true;
      ctrl.mouseButtons = { LEFT: THREE.MOUSE.ROTATE, MIDDLE: THREE.MOUSE.PAN, RIGHT: THREE.MOUSE.PAN };
      const dist = r * 2.15;
      if (preset === "fit") {
        const dir = new THREE.Vector3().subVectors(persp.position, prevTarget);
        if (dir.lengthSq() < 1e-6) dir.set(0.72, -0.85, 0.72);
        dir.normalize().multiplyScalar(dist * 1.25);
        persp.position.copy(c).add(dir);
      } else if (preset === "top") persp.position.set(c.x, c.y - 0.01, c.z + dist * 1.2);
      else if (preset === "front") persp.position.set(c.x, c.y - dist * 1.2, c.z + r * 0.25);
      else if (preset === "right") persp.position.set(c.x + dist * 1.2, c.y, c.z + r * 0.25);
      else persp.position.set(c.x + dist * 0.72, c.y - dist * 0.85, c.z + dist * 0.72);
      persp.up.set(0, 0, 1);
      persp.updateProjectionMatrix();
      ctrl.update();
      scheduleRender(4);
    };

    useImperativeHandle(ref, () => ({
      applyCameraPreset: (preset: CameraPreset) => applyPresetInternal(preset),
    }));

    useEffect(() => {
      const host = hostRef.current;
      if (!host) return;
      THREE.Object3D.DEFAULT_UP.set(0, 0, 1);

      const scene = new THREE.Scene();
      scene.background = new THREE.Color(0x0d0f12);
      sceneRef.current = scene;

      const w = Math.max(host.clientWidth, 320);
      const h = Math.max(host.clientHeight, 240);
      const renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: "high-performance" });
      renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
      renderer.setSize(w, h);
      host.appendChild(renderer.domElement);
      rendererRef.current = renderer;

      const persp = new THREE.PerspectiveCamera(42, w / h, 0.05, 5000);
      persp.up.set(0, 0, 1);
      persp.position.set(40, -50, 45);
      perspCamRef.current = persp;

      const aspect = w / h;
      const ortho = new THREE.OrthographicCamera(-35 * aspect, 35 * aspect, 35, -35, 0.1, 3000);
      ortho.up.set(0, 1, 0);
      ortho.position.set(0, 0, 400);
      orthoCamRef.current = ortho;

      activeCamRef.current = props.viewMode === "2d" ? ortho : persp;
      const onHostPointerDownCapture = (e: PointerEvent) => handleHostPointerDownCaptureRef.current(e);
      host.addEventListener("pointerdown", onHostPointerDownCapture, { capture: true });

      const controls = new OrbitControls(activeCamRef.current, renderer.domElement);
      controls.enableDamping = true;
      controls.dampingFactor = 0.12;
      controls.screenSpacePanning = true;
      controlsRef.current = controls;
      const onCtrlChange = () => scheduleRender(6);
      controls.addEventListener("change", onCtrlChange);

      spotTexRef.current = createSpotSpriteTexture();
      scene.add(plateGroupRef.current);
      scene.add(chamberGroupRef.current);
      scene.add(worldGroupRef.current);
      scene.add(highlightGroupRef.current);
      scene.add(roiGroupRef.current);
      scene.add(overlayGroupRef.current);

      const onContextLost = (ev: Event) => {
        ev.preventDefault();
        contextLostRef.current = true;
        setContextLost(true);
        if (rafHandleRef.current !== 0) {
          cancelAnimationFrame(rafHandleRef.current);
          rafHandleRef.current = 0;
        }
      };
      const onContextRestored = () => {
        contextLostRef.current = false;
        setContextLost(false);
        scheduleRender(4);
      };
      renderer.domElement.addEventListener("webglcontextlost", onContextLost);
      renderer.domElement.addEventListener("webglcontextrestored", onContextRestored);

      const focus = new THREE.Mesh(
        new THREE.SphereGeometry(0.24, 14, 14),
        new THREE.MeshBasicMaterial({ color: 0x34d399 })
      );
      focus.visible = false;
      topFocusMarkerRef.current = focus;
      overlayGroupRef.current.add(focus);

      scheduleRender(2);

      const ro = new ResizeObserver(() => {
        if (host.clientWidth < 10 || host.clientHeight < 10) return;
        const nw = Math.max(host.clientWidth, 100);
        const nh = Math.max(host.clientHeight, 100);
        setHostSize({ w: nw, h: nh });
        renderer.setSize(nw, nh);
        persp.aspect = nw / nh;
        persp.updateProjectionMatrix();
        const halfH = (ortho.top - ortho.bottom) / 2;
        const asp = nw / nh;
        ortho.left = -halfH * asp;
        ortho.right = halfH * asp;
        ortho.updateProjectionMatrix();
        scheduleRender(2);
      });
      ro.observe(host);

      return () => {
        if (rafHandleRef.current !== 0) {
          cancelAnimationFrame(rafHandleRef.current);
          rafHandleRef.current = 0;
        }
        isRunningFrameRef.current = false;
        settleFramesRef.current = 0;
        renderer.domElement.removeEventListener("webglcontextlost", onContextLost);
        renderer.domElement.removeEventListener("webglcontextrestored", onContextRestored);
        host.removeEventListener("pointerdown", onHostPointerDownCapture, { capture: true });
        ro.disconnect();
        controls.removeEventListener("change", onCtrlChange);
        controls.dispose();
        disposeThreeGroup(plateGroupRef.current);
        disposeThreeGroup(chamberGroupRef.current);
        disposeThreeGroup(worldGroupRef.current);
        disposeThreeGroup(highlightGroupRef.current);
        disposeThreeGroup(roiGroupRef.current);
        disposeThreeGroup(overlayGroupRef.current);
        spotTexRef.current?.dispose();
        renderer.dispose();
        if (renderer.domElement.parentNode === host) host.removeChild(renderer.domElement);
      };
    }, []);

    useEffect(() => {
      if (props.layoutPreview !== lastLayoutPreviewRef.current || props.displayMode !== "layout") {
        lastLayoutPreviewRef.current = props.layoutPreview;
        pendingDragsRef.current.clear();
      }
      const grp = worldGroupRef.current;
      disposeThreeGroup(grp);
      pickedInfoMapRef.current.clear();

      const built = buildToolpathOrLayoutScene({
        worldGroup: grp,
        displayMode: props.displayMode,
        layoutPreview: props.layoutPreview,
        selectedLayoutPartId: props.selectedLayoutPartId,
        layoutPartGroups: layoutPartGroupsRef.current,
        activeDrag: layoutDragRef.current,
        pendingDrags: pendingDragsRef.current,
        layerData: props.layerData,
        stackMode: props.stackMode,
        activeLayer: props.activeLayer,
        lowerOpacity: propsRef.current.lowerOpacity,
        lowerContourOnly: props.lowerContourOnly,
        colorMode: props.colorMode,
        visibleZones: props.visibleZones,
        showSpots: props.showSpots,
        showJumps: props.showJumps,
        showArrows: props.showArrows,
        spotTex: spotTexRef.current,
        pickedInfoMap: pickedInfoMapRef.current,
      });

      topLinesObjRef.current = built.topLinesObj;
      topSpotsObjRef.current = built.topSpotsObj;
      topJumpsObjRef.current = built.topJumpsObj;
      topArrowsObjRef.current = built.topArrowsObj;
      lowerLinesMatRef.current = built.lowerLinesMat;
      topPickListRef.current = built.pickList;
      topTimelineRef.current = built.timeline;
      rawBoundsRef.current = built.bounds;
      syncScaledBounds(props.zScale);
      applyPlaybackDrawRange();
      scheduleRender(2);
    }, [
      props.layerData,
      props.layoutPreview,
      props.selectedLayoutPartId,
      props.displayMode,
      props.stackMode,
      props.activeLayer,
      props.lowerContourOnly,
      props.colorMode,
      props.visibleZones,
      props.showSpots,
      props.showJumps,
      props.showArrows,
    ]);

    // === 轻量快速通道：仅调整下层透明度材质，避免滑块拖动触发全量场景重建 ===
    useEffect(() => {
      if (lowerLinesMatRef.current) {
        lowerLinesMatRef.current.opacity = props.lowerOpacity;
        scheduleRender(1);
      }
    }, [props.lowerOpacity]);

    useEffect(() => {
      const effZ = effectiveZScale(props.displayMode, props.zScale);
      worldGroupRef.current.scale.set(1, 1, effZ);
      highlightGroupRef.current.scale.set(1, 1, effZ);
      roiGroupRef.current.scale.set(1, 1, effZ);
      syncScaledBounds(props.zScale);
      applyPlaybackDrawRange();
      scheduleRender(2);
    }, [props.zScale, props.displayMode, props.basePlateX, props.basePlateY]);

    useEffect(() => {
      disposeThreeGroup(plateGroupRef.current);
      plateGroupRef.current.add(
        buildBuildPlateGroup(props.basePlateX, props.basePlateY, {
          gasFlowAngleDeg: props.gasFlowAngleDeg ?? 0,
          showGasFlow: true,
          showChamberEnvelope: false,
        })
      );
      scheduleRender(2);
    }, [props.basePlateX, props.basePlateY, props.gasFlowAngleDeg]);

    useEffect(() => {
      disposeThreeGroup(chamberGroupRef.current);
      if (props.viewMode === "3d" && props.showChamberEnvelope) {
        const effZ = effectiveZScale(props.displayMode, props.zScale);
        chamberGroupRef.current.add(
          buildChamberEnvelopeGroup(
            props.basePlateX,
            props.basePlateY,
            Math.max(18, (rawBoundsRef.current.maxZ || 1.2) * effZ * 1.25)
          )
        );
      }
      scheduleRender(2);
    }, [
      props.basePlateX,
      props.basePlateY,
      props.showChamberEnvelope,
      props.viewMode,
      props.zScale,
      props.layerData,
      props.displayMode,
      props.stackMode,
      props.activeLayer,
    ]);

    useEffect(() => {
      applyPresetInternal(props.viewMode === "2d" ? "top" : "iso", props.viewMode);
    }, [props.viewMode]);

    useEffect(() => {
      const req = props.fitRequest;
      if (!req || req.id === lastFitRequestIdRef.current) return;
      if (req.targetMode && req.targetMode !== props.displayMode) return;
      const hasReadyData =
        (props.displayMode === "layout" && Boolean(props.layoutPreview)) ||
        (props.displayMode === "toolpath" && Boolean(props.layerData));
      if (!hasReadyData) return;
      lastFitRequestIdRef.current = req.id;
      applyPresetInternal(req.preset, props.viewMode);
    }, [props.fitRequest, props.displayMode, props.layoutPreview, props.layerData, props.viewMode]);

    useEffect(() => {
      if (props.displayMode !== "layout") {
        setLayoutHudNotice("");
        setLayoutDragHud(null);
      }
      scheduleRender(2);
    }, [props.displayMode]);

    useEffect(() => {
      applyPlaybackDrawRange();
    }, [props.playbackRatio, props.layerData, props.activeLayer]);

    useEffect(() => {
      const hg = highlightGroupRef.current;
      disposeThreeGroup(hg);
      const selSet = new Set(props.selectedVecKeys);
      const hiLinePos: number[] = [];
      const hiLineCol: number[] = [];
      const hiSpotPos: number[] = [];
      const hiStartPos: number[] = [];
      const hiEndPos: number[] = [];
      const hiArrowPos: number[] = [];
      let primary: PickedVectorInfo | null = null;
      const isSingle = props.selectedVecKeys.length === 1;
      const showDetailMarkers = props.selectedVecKeys.length <= 500;

      for (const item of topPickListRef.current) {
        if (!selSet.has(vectorKeyOf(item.info))) continue;
        primary = item.info;
        if (item.info.is_spot) {
          hiSpotPos.push(item.gx1, item.gy1, item.gz + 0.006);
        } else {
          const lz = item.gz + 0.006;
          const mx = (item.gx1 + item.gx2) * 0.5;
          const my = (item.gy1 + item.gy2) * 0.5;
          hiLinePos.push(item.gx1, item.gy1, lz, mx, my, lz, mx, my, lz, item.gx2, item.gy2, lz);
          hiLineCol.push(
            0.1, 0.92, 0.52,
            0.4, 0.96, 1.0,
            0.4, 0.96, 1.0,
            1.0, 0.58, 0.1
          );

          if (showDetailMarkers) {
            const dx = item.gx2 - item.gx1;
            const dy = item.gy2 - item.gy1;
            const l = Math.hypot(dx, dy);
            if (l > 1e-4) {
              const zDot = item.gz + 0.007;
              hiStartPos.push(item.gx1, item.gy1, zDot);
              hiEndPos.push(item.gx2, item.gy2, zDot);

              const ux = dx / l;
              const uy = dy / l;
              const px = -uy;
              const py = ux;
              const baseLen = Math.min(0.32, Math.max(0.06, l * 0.22));
              const headLen = Math.min(0.58, Math.max(0.11, baseLen * (isSingle ? 1.75 : 1.45)));
              const headHalfW = Math.min(0.22, headLen * 0.42);
              const tx = item.gx1 + dx * 0.66;
              const ty = item.gy1 + dy * 0.66;
              const bx = tx - ux * headLen;
              const by = ty - uy * headLen;
              hiArrowPos.push(
                tx, ty, zDot,
                bx + px * headHalfW, by + py * headHalfW, zDot,
                bx - px * headHalfW, by - py * headHalfW, zDot
              );
            }
          }
        }
      }

      if (hiLinePos.length > 0) {
        const lg = new THREE.BufferGeometry();
        lg.setAttribute("position", new THREE.Float32BufferAttribute(hiLinePos, 3));
        lg.setAttribute("color", new THREE.Float32BufferAttribute(hiLineCol, 3));
        const hiLines = new THREE.LineSegments(
          lg,
          new THREE.LineBasicMaterial({ vertexColors: true, depthTest: false })
        );
        hiLines.renderOrder = 11;
        hg.add(hiLines);
      }
      if (hiArrowPos.length > 0) {
        const ag = new THREE.BufferGeometry();
        ag.setAttribute("position", new THREE.Float32BufferAttribute(hiArrowPos, 3));
        const hiArrows = new THREE.Mesh(
          ag,
          new THREE.MeshBasicMaterial({ color: 0xf97316, side: THREE.DoubleSide, depthTest: false })
        );
        hiArrows.renderOrder = 12;
        hg.add(hiArrows);
      }
      if (hiStartPos.length > 0) {
        const sg = new THREE.BufferGeometry();
        sg.setAttribute("position", new THREE.Float32BufferAttribute(hiStartPos, 3));
        const hiStarts = new THREE.Points(
          sg,
          new THREE.PointsMaterial({
            color: 0x10b981,
            size: isSingle ? 8 : 6,
            sizeAttenuation: false,
            map: spotTexRef.current,
            transparent: true,
            alphaTest: 0.1,
            depthTest: false,
          })
        );
        hiStarts.renderOrder = 13;
        hg.add(hiStarts);
      }
      if (hiEndPos.length > 0) {
        const eg = new THREE.BufferGeometry();
        eg.setAttribute("position", new THREE.Float32BufferAttribute(hiEndPos, 3));
        const hiEnds = new THREE.Points(
          eg,
          new THREE.PointsMaterial({
            color: 0xf97316,
            size: isSingle ? 7 : 5,
            sizeAttenuation: false,
            map: spotTexRef.current,
            transparent: true,
            alphaTest: 0.1,
            depthTest: false,
          })
        );
        hiEnds.renderOrder = 13;
        hg.add(hiEnds);
      }
      if (hiSpotPos.length > 0) {
        const pg = new THREE.BufferGeometry();
        pg.setAttribute("position", new THREE.Float32BufferAttribute(hiSpotPos, 3));
        const hiSpots = new THREE.Points(
          pg,
          new THREE.PointsMaterial({ color: 0x22d3ee, size: 9, sizeAttenuation: false, depthTest: false })
        );
        hiSpots.renderOrder = 12;
        hg.add(hiSpots);
      }

      setPickedVec(props.selectedVecKeys.length === 1 ? primary : null);
      scheduleRender(1);
    }, [
      props.selectedVecKeys,
      props.layerData,
      props.activeLayer,
      props.displayMode,
      props.visibleZones,
      props.showSpots,
      props.stackMode,
      props.lowerContourOnly,
    ]);

    const rebuildRoiOverlay = (overridePts?: [number, number][]) => {
      const p = propsRef.current;
      const rg = roiGroupRef.current;
      disposeThreeGroup(rg);
      if (p.displayMode === "toolpath" && p.layerData) {
        const refSlice =
          (p.activeRoi
            ? p.layerData.slices.find((s) => s.part_id === p.activeRoi!.part_id && s.layer_num === p.activeLayer) ||
              p.layerData.slices.find((s) => s.part_id === p.activeRoi!.part_id)
            : p.layerData.slices.find((s) => s.layer_num === p.activeLayer) || p.layerData.slices[0]);
        if (refSlice) {
          const effRoi =
            overridePts && p.activeRoi
              ? { ...p.activeRoi, shape: "polygon" as const, polygon_xy_mm: overridePts, ...computePolygonBounds(overridePts) }
              : p.activeRoi;
          rg.add(
            buildRoiOverlayThreeGroup(
              effRoi,
              draftPolyPtsRef.current,
              p.roiTool === "polygon" ? cursorWorldRef.current : null,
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

    const scheduleRoiOverlayUpdate = (overridePts?: [number, number][]) => {
      if (roiOverlayRafRef.current) cancelAnimationFrame(roiOverlayRafRef.current);
      roiOverlayRafRef.current = requestAnimationFrame(() => {
        roiOverlayRafRef.current = 0;
        rebuildRoiOverlay(overridePts);
      });
    };

    useEffect(() => {
      rebuildRoiOverlay();
    }, [
      props.activeRoi,
      props.selectedRoiVertexIdx,
      draftPolyPts,
      props.roiTool,
      props.layerData,
      props.activeLayer,
      props.displayMode,
    ]);

    useEffect(() => {
      return () => {
        if (roiOverlayRafRef.current) cancelAnimationFrame(roiOverlayRafRef.current);
      };
    }, []);

    useEffect(() => {
      if (props.roiTool !== "polygon") {
        setDraftPolyPts([]);
        cursorWorldRef.current = null;
      }
    }, [props.roiTool, props.displayMode]);

    const resolveRoiTargetSlice = (gXmin: number, gXmax: number, gYmin: number, gYmax: number, hitEntries: TopPickEntry[]) => {
      const ld = props.layerData!;
      let targetPartId = ld.slices[0]?.part_id || 1;
      if (hitEntries.length > 0) {
        const counts = new Map<number, number>();
        for (const it of hitEntries) counts.set(it.info.part_id, (counts.get(it.info.part_id) || 0) + 1);
        let bestCnt = -1;
        counts.forEach((cnt, pid) => {
          if (cnt > bestCnt) {
            bestCnt = cnt;
            targetPartId = pid;
          }
        });
      } else {
        const boxCx = (gXmin + gXmax) * 0.5;
        const boxCy = (gYmin + gYmax) * 0.5;
        let bestDist = Infinity;
        for (const sl of ld.slices) {
          const d = Math.hypot(sl.cx_mm - boxCx, sl.cy_mm - boxCy);
          if (d < bestDist) {
            bestDist = d;
            targetPartId = sl.part_id;
          }
        }
      }
      const targetSlice =
        ld.slices.find((s) => s.part_id === targetPartId && s.layer_num === props.activeLayer) ||
        ld.slices.find((s) => s.part_id === targetPartId);
      return { targetPartId, targetSlice };
    };

    const matchVectorsInRoi = (roi: RoiBoxLocal): PickedVectorInfo[] => {
      return getVisiblePickList()
        .filter((it) => {
          if (it.info.layer_num !== roi.layer_num) return false;
          if (it.info.part_id !== roi.part_id) return false;
          return vectorMatchesRoiLocal(it.info, roi, "midpoint");
        })
        .map((it) => it.info);
    };

    const finalizeDraftPolygon = (ptsGlobal?: [number, number][]) => {
      const gPts = ptsGlobal ?? draftPolyPtsRef.current;
      if (gPts.length < 3 || !props.layerData) return;
      const gXs = gPts.map((p) => p[0]);
      const gYs = gPts.map((p) => p[1]);
      const gXmin = Math.min(...gXs), gXmax = Math.max(...gXs);
      const gYmin = Math.min(...gYs), gYmax = Math.max(...gYs);
      const roughCandidates = getVisiblePickList().filter((it) => {
        if (props.stackMode !== "range" && it.info.layer_num !== props.activeLayer) return false;
        const mx = (it.gx1 + it.gx2) * 0.5;
        const my = (it.gy1 + it.gy2) * 0.5;
        return mx >= gXmin && mx <= gXmax && my >= gYmin && my <= gYmax;
      });
      const { targetPartId, targetSlice } = resolveRoiTargetSlice(gXmin, gXmax, gYmin, gYmax, roughCandidates);
      const cx = targetSlice?.cx_mm || 0;
      const cy = targetSlice?.cy_mm || 0;
      const localPts: [number, number][] = gPts.map(([gx, gy]) => [round3(gx - cx), round3(gy - cy)]);
      const roi: RoiBoxLocal = {
        part_id: targetPartId,
        layer_num: targetSlice?.layer_num ?? props.activeLayer,
        shape: "polygon",
        polygon_xy_mm: localPts,
        ...computePolygonBounds(localPts),
      };
      const matched = matchVectorsInRoi(roi);
      setDraftPolyPts([]);
      cursorWorldRef.current = null;
      setPickedVec(matched.length === 1 ? matched[0] : null);
      props.onRoiSelected(roi, matched);
      props.onRoiToolChange("none");
    };

    useEffect(() => {
      if (props.roiTool !== "polygon") return;
      const onKey = (ev: KeyboardEvent) => {
        const tgt = ev.target as HTMLElement | null;
        if (tgt instanceof HTMLInputElement || tgt instanceof HTMLSelectElement || tgt instanceof HTMLTextAreaElement) return;
        if (ev.key === "Escape") {
          setDraftPolyPts([]);
          cursorWorldRef.current = null;
          props.onRoiToolChange("none");
        } else if (ev.key === "Backspace" && draftPolyPtsRef.current.length > 0) {
          ev.preventDefault();
          setDraftPolyPts((prev) => prev.slice(0, -1));
        } else if (ev.key === "Enter" && draftPolyPtsRef.current.length >= 3) {
          ev.preventDefault();
          finalizeDraftPolygon();
        }
      };
      window.addEventListener("keydown", onKey);
      return () => window.removeEventListener("keydown", onKey);
    }, [props.roiTool, props.layerData, props.activeLayer, props.stackMode, props.onRoiSelected, props.onRoiToolChange]);

    const applyPolygonVerticesUpdate = (nextPts: [number, number][]) => {
      const roi = props.activeRoi;
      if (!roi) return;
      const nextRoi: RoiBoxLocal = {
        ...roi,
        shape: "polygon",
        polygon_xy_mm: nextPts.map(([x, y]) => [round3(x), round3(y)]),
        ...computePolygonBounds(nextPts),
      };
      const matched = matchVectorsInRoi(nextRoi);
      props.onRoiChange(nextRoi, matched);
    };

    /** 将屏幕像素坐标反投影至当前激活层（或布局模式 Z=0）的水平工作平面。 */
    const unprojectToBuildPlane = (clientX: number, clientY: number): THREE.Vector3 | null => {
      const host = hostRef.current;
      const cam = activeCamRef.current;
      if (!host || !cam) return null;
      const rect = host.getBoundingClientRect();
      ndcVecRef.current.set(((clientX - rect.left) / rect.width) * 2 - 1, -((clientY - rect.top) / rect.height) * 2 + 1);
      raycasterRef.current.setFromCamera(ndcVecRef.current, cam);
      const targetZ = getActiveSliceZWorld();
      planeRef.current.constant = -targetZ;
      return raycasterRef.current.ray.intersectPlane(planeRef.current, hitPtRef.current) ? hitPtRef.current : null;
    };

    const releaseMarqueeCapture = (el: HTMLDivElement, pointerId?: number, fromNormalUp = false) => {
      const pid = pointerId ?? capturedPointerIdRef.current;
      capturedPointerIdRef.current = null;
      if (pid !== null && pid !== undefined) {
        try {
          if (typeof el.hasPointerCapture !== "function" || el.hasPointerCapture(pid)) {
            if (fromNormalUp) releasedPointerIdRef.current = pid;
            el.releasePointerCapture(pid);
          }
        } catch {
          releasedPointerIdRef.current = null;
        }
      }
    };

    /** 在捕获阶段拦截布局拖拽、多边形 ROI 落点与矩形框选，防止 OrbitControls 抢占左键。 */
    handleHostPointerDownCaptureRef.current = (e: PointerEvent) => {
      const host = hostRef.current;
      const wrap = wrapRef.current;
      const domEl = rendererRef.current?.domElement;
      if (!host || !wrap || !domEl) return;
      if (e.target !== domEl && e.target !== host) return;

      releasedPointerIdRef.current = null;
      const rect = host.getBoundingClientRect();
      const lx = e.clientX - rect.left;
      const ly = e.clientY - rect.top;
      pointerDownPosRef.current = { x: lx, y: ly };
      dragMovedRef.current = false;

      if (e.button === 0 && props.displayMode === "layout" && props.layoutPreview) {
        const hitPt = unprojectToBuildPlane(e.clientX, e.clientY);
        if (hitPt) {
          const getPendingOffset = (partId: number) => {
            const pend = pendingDragsRef.current.get(partId);
            return pend ? { dx: pend.curCx - pend.origCx, dy: pend.curCy - pend.origCy } : { dx: 0, dy: 0 };
          };
          const hitPart = [...props.layoutPreview.parts].reverse().find((pt) => {
            const { dx, dy } = getPendingOffset(pt.part_id);
            return pointInLayoutPart(hitPt.x - dx, hitPt.y - dy, pt);
          });
          if (hitPart) {
            props.onLayoutPartSelect?.(hitPart.part_id);
            const isKeepMagics = hitPart.geometry_source === "cli" && hitPart.coordinate_mode !== "override";
            if (props.viewMode === "2d") {
              e.preventDefault();
              e.stopPropagation();
              setLayoutHudNotice("");
              if (!props.allowLayoutDrag) {
                setLayoutHudNotice("只读排布预览：切入左侧「配置」面板后可拖拽调整坐标");
              } else if (isKeepMagics) {
                layoutDragRef.current = {
                  partId: hitPart.part_id, startWorldX: hitPt.x, startWorldY: hitPt.y,
                  origCx: hitPart.cx_mm, origCy: hitPart.cy_mm, curCx: hitPart.cx_mm, curCy: hitPart.cy_mm, canDrag: false,
                };
              } else {
                const { dx, dy } = getPendingOffset(hitPart.part_id);
                const curCx = Number((hitPart.cx_mm + dx).toFixed(3));
                const curCy = Number((hitPart.cy_mm + dy).toFixed(3));
                pendingDragsRef.current.delete(hitPart.part_id);
                if (controlsRef.current) controlsRef.current.enabled = false;
                try {
                  wrap.setPointerCapture(e.pointerId);
                  capturedPointerIdRef.current = e.pointerId;
                } catch {
                  capturedPointerIdRef.current = null;
                }
                layoutDragRef.current = {
                  partId: hitPart.part_id, startWorldX: hitPt.x - dx, startWorldY: hitPt.y - dy,
                  origCx: hitPart.cx_mm, origCy: hitPart.cy_mm, curCx, curCy, canDrag: true,
                };
                lastDragHudKeyRef.current = `${hitPart.part_id}:${curCx}:${curCy}:`;
                setLayoutDragHud({ partId: hitPart.part_id, cx: curCx, cy: curCy, snap: "" });
              }
            }
            return;
          } else {
            setLayoutHudNotice("");
          }
        }
      }

      if (props.displayMode === "toolpath" && props.roiTool === "polygon" && props.layerData) {
        if (e.button === 2) {
          if (draftPolyPtsRef.current.length >= 3) {
            e.preventDefault();
            e.stopPropagation();
            finalizeDraftPolygon();
          }
          return;
        }
        if (e.button === 0) {
          e.preventDefault();
          e.stopPropagation();
          if (e.detail >= 2) return;
          const hitPt = unprojectToBuildPlane(e.clientX, e.clientY);
          if (!hitPt) return;
          const curPts = draftPolyPtsRef.current;
          const cam = activeCamRef.current;
          if (curPts.length >= 3 && cam) {
            const snapZ = getActiveSliceZWorld();
            const p0 = new THREE.Vector3(curPts[0][0], curPts[0][1], snapZ).project(cam);
            const sx0 = (p0.x * 0.5 + 0.5) * rect.width;
            const sy0 = (-p0.y * 0.5 + 0.5) * rect.height;
            if (Math.hypot(lx - sx0, ly - sy0) <= 13) {
              finalizeDraftPolygon(curPts);
              return;
            }
          }
          if (curPts.length > 0 && Math.hypot(hitPt.x - curPts[curPts.length - 1][0], hitPt.y - curPts[curPts.length - 1][1]) < 1e-3) {
            return;
          }
          setDraftPolyPts([...curPts, [hitPt.x, hitPt.y]]);
          return;
        }
      }

      if (e.button === 0 && props.displayMode === "toolpath" && (props.roiTool === "rect" || (e.shiftKey && props.viewMode === "2d" && props.roiTool === "none"))) {
        e.preventDefault();
        e.stopPropagation();
        if (controlsRef.current) controlsRef.current.enabled = false;
        try {
          wrap.setPointerCapture(e.pointerId);
          capturedPointerIdRef.current = e.pointerId;
        } catch {
          capturedPointerIdRef.current = null;
        }
        marqueeStartRef.current = { x: lx, y: ly };
        setMarquee({ x1: lx, y1: ly, x2: lx, y2: ly });
      }
    };

    const handlePointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
      const host = hostRef.current;
      if (!host) return;
      if (e.pointerType === "mouse" && e.buttons === 0 && capturedPointerIdRef.current === null) {
        pointerDownPosRef.current = null;
        if (layoutDragRef.current && !layoutDragRef.current.canDrag) {
          layoutDragRef.current = null;
        }
      }
      const rect = host.getBoundingClientRect();
      const lx = e.clientX - rect.left;
      const ly = e.clientY - rect.top;
      if (pointerDownPosRef.current && Math.hypot(lx - pointerDownPosRef.current.x, ly - pointerDownPosRef.current.y) > 4) {
        dragMovedRef.current = true;
      }
      if (marqueeStartRef.current) {
        setMarquee({ x1: marqueeStartRef.current.x, y1: marqueeStartRef.current.y, x2: lx, y2: ly });
      }
      const hitPt = unprojectToBuildPlane(e.clientX, e.clientY);
      const vDrag = vertexDragRef.current;
      if (vDrag && hitPt && props.activeRoi?.polygon_xy_mm) {
        if (Math.hypot(e.clientX - vDrag.startClientX, e.clientY - vDrag.startClientY) > 3) {
          vDrag.moved = true;
        }
        let nx = hitPt.x - vDrag.cx;
        let ny = hitPt.y - vDrag.cy;
        if (e.altKey) {
          nx = Math.round(nx);
          ny = Math.round(ny);
        } else if (e.shiftKey) {
          nx = Math.round(nx * 2) * 0.5;
          ny = Math.round(ny * 2) * 0.5;
        }
        vDrag.curX = round3(nx);
        vDrag.curY = round3(ny);
        if (vDrag.moved) {
          const nextPts: [number, number][] = props.activeRoi.polygon_xy_mm.map((pt, i) =>
            i === vDrag.idx ? [vDrag.curX, vDrag.curY] : pt
          );
          vDrag.pendingPts = nextPts;
          const el = roiVertexRefs.current.get(vDrag.idx);
          const cam = activeCamRef.current;
          if (el && cam) {
            const dragZ = getActiveSliceZWorld();
            const pv = projVecRef.current.set(vDrag.curX + vDrag.cx, vDrag.curY + vDrag.cy, dragZ).project(cam);
            if (Number.isFinite(pv.z) && pv.z >= -1 && pv.z <= 1) {
              const sx = (pv.x * 0.5 + 0.5) * rect.width;
              const sy = (-pv.y * 0.5 + 0.5) * rect.height;
              el.style.transform = `translate(${sx.toFixed(1)}px, ${sy.toFixed(1)}px) translate(-50%, -50%)`;
            }
          }
          scheduleRoiOverlayUpdate(nextPts);
        }
        return;
      }
      if (hitPt) {
        if (props.displayMode === "toolpath" && props.roiTool === "polygon") {
          cursorWorldRef.current = [hitPt.x, hitPt.y];
          scheduleRoiOverlayUpdate();
        }
        const nextCursor = `XY: ${hitPt.x.toFixed(2)}, ${hitPt.y.toFixed(2)} mm`;
        if (cursorTextRef.current && lastCursorTextRef.current !== nextCursor) {
          lastCursorTextRef.current = nextCursor;
          cursorTextRef.current.textContent = nextCursor;
        }
        const drag = layoutDragRef.current;
        if (drag && drag.canDrag) {
          let nextCx = drag.origCx + (hitPt.x - drag.startWorldX);
          let nextCy = drag.origCy + (hitPt.y - drag.startWorldY);
          let snapLabel = "";
          if (e.altKey) {
            nextCx = Math.round(nextCx / 5) * 5;
            nextCy = Math.round(nextCy / 5) * 5;
            snapLabel = "Alt: 5 mm 吸附";
          } else if (e.shiftKey) {
            nextCx = Math.round(nextCx);
            nextCy = Math.round(nextCy);
            snapLabel = "Shift: 1 mm 吸附";
          }
          drag.curCx = Number(nextCx.toFixed(3));
          drag.curCy = Number(nextCy.toFixed(3));
          const partGrp = layoutPartGroupsRef.current.get(drag.partId);
          if (partGrp) {
            partGrp.position.set(drag.curCx - drag.origCx, drag.curCy - drag.origCy, 0);
            scheduleRender(1);
          }
          const hudKey = `${drag.partId}:${drag.curCx}:${drag.curCy}:${snapLabel}`;
          if (lastDragHudKeyRef.current !== hudKey) {
            lastDragHudKeyRef.current = hudKey;
            setLayoutDragHud({ partId: drag.partId, cx: drag.curCx, cy: drag.curCy, snap: snapLabel });
          }
        } else if (drag && !drag.canDrag && dragMovedRef.current) {
          setLayoutHudNotice("当前保持原始切片坐标，请先在定位方式中切换为「自定义基板坐标」");
        }
      }
    };

    const handlePointerUp = (e: React.PointerEvent<HTMLDivElement>) => {
      const host = hostRef.current;
      const vDrag = vertexDragRef.current;
      if (vDrag) {
        vertexDragRef.current = null;
        setDraggingVertexIdx(null);
        if (controlsRef.current) controlsRef.current.enabled = true;
        releaseMarqueeCapture(e.currentTarget, e.pointerId, true);
        if (vDrag.moved && vDrag.pendingPts) {
          applyPolygonVerticesUpdate(vDrag.pendingPts);
        } else if (!vDrag.moved) {
          props.onSelectRoiVertex(vDrag.idx);
        }
        return;
      }
      const mStart = marqueeStartRef.current;
      const drag = layoutDragRef.current;
      layoutDragRef.current = null;
      marqueeStartRef.current = null;
      pointerDownPosRef.current = null;
      if (controlsRef.current) controlsRef.current.enabled = true;
      releaseMarqueeCapture(e.currentTarget, e.pointerId, true);

      if (drag) {
        if (drag.canDrag) {
          lastDragHudKeyRef.current = "";
          setLayoutDragHud(null);
          const hasOffset = Math.hypot(drag.curCx - drag.origCx, drag.curCy - drag.origCy) > 1e-4;
          if (hasOffset) {
            pendingDragsRef.current.set(drag.partId, {
              origCx: drag.origCx,
              origCy: drag.origCy,
              curCx: drag.curCx,
              curCy: drag.curCy,
            });
          } else {
            pendingDragsRef.current.delete(drag.partId);
          }
          if (hasOffset || dragMovedRef.current) {
            props.onLayoutPartMove?.(drag.partId, drag.curCx, drag.curCy);
          }
        }
        return;
      }
      if (!mStart) return;
      setMarquee(null);
      if (!host) return;
      const rect = host.getBoundingClientRect();
      if (Math.abs(e.clientX - rect.left - mStart.x) < 6 || Math.abs(e.clientY - rect.top - mStart.y) < 6) return;

      const pA = unprojectToBuildPlane(rect.left + mStart.x, rect.top + mStart.y);
      const ax = pA ? pA.x : 0;
      const ay = pA ? pA.y : 0;
      const pB = unprojectToBuildPlane(e.clientX, e.clientY);
      if (!pA || !pB || !props.layerData) return;

      const gXmin = Math.min(ax, pB.x), gXmax = Math.max(ax, pB.x);
      const gYmin = Math.min(ay, pB.y), gYmax = Math.max(ay, pB.y);
      const hitEntries = getVisiblePickList().filter((item) => {
        if (props.stackMode !== "range" && item.info.layer_num !== props.activeLayer) return false;
        const mx = (item.gx1 + item.gx2) * 0.5;
        const my = (item.gy1 + item.gy2) * 0.5;
        return mx >= gXmin && mx <= gXmax && my >= gYmin && my <= gYmax;
      });

      const { targetPartId, targetSlice } = resolveRoiTargetSlice(gXmin, gXmax, gYmin, gYmax, hitEntries);
      const targetLayerNum = targetSlice?.layer_num ?? props.activeLayer;
      const cx = targetSlice?.cx_mm || 0, cy = targetSlice?.cy_mm || 0;
      const roi: RoiBoxLocal = {
        part_id: targetPartId, layer_num: targetLayerNum,
        shape: "rect",
        xmin_mm: Number((gXmin - cx).toFixed(3)), xmax_mm: Number((gXmax - cx).toFixed(3)),
        ymin_mm: Number((gYmin - cy).toFixed(3)), ymax_mm: Number((gYmax - cy).toFixed(3)),
      };
      const matched = hitEntries
        .filter((it) => it.info.part_id === targetPartId && it.info.layer_num === targetLayerNum)
        .map((it) => it.info);
      setPickedVec(matched.length === 1 ? matched[0] : null);
      props.onRoiSelected(roi, matched);
      props.onRoiToolChange("none");
    };

    const abortActiveInteraction = (el: HTMLDivElement, pointerId?: number) => {
      const activeDrag = layoutDragRef.current;
      if (activeDrag?.canDrag) {
        const partGrp = layoutPartGroupsRef.current.get(activeDrag.partId);
        if (partGrp) {
          partGrp.position.set(0, 0, 0);
          scheduleRender(1);
        }
        pendingDragsRef.current.delete(activeDrag.partId);
      }
      lastDragHudKeyRef.current = "";
      releaseMarqueeCapture(el, pointerId, false);
      pointerDownPosRef.current = null;
      dragMovedRef.current = false;
      marqueeStartRef.current = null;
      layoutDragRef.current = null;
      vertexDragRef.current = null;
      setDraggingVertexIdx(null);
      setLayoutDragHud(null);
      if (controlsRef.current) controlsRef.current.enabled = true;
      setMarquee(null);
    };

    const handlePointerCancel = (e: React.PointerEvent<HTMLDivElement>) => {
      releasedPointerIdRef.current = null;
      abortActiveInteraction(e.currentTarget, e.pointerId);
    };

    const handleLostPointerCapture = (e: React.PointerEvent<HTMLDivElement>) => {
      if (e.target !== e.currentTarget) return;
      if (releasedPointerIdRef.current === e.pointerId) {
        releasedPointerIdRef.current = null;
        return;
      }
      if (!layoutDragRef.current && !marqueeStartRef.current && !vertexDragRef.current) return;
      abortActiveInteraction(e.currentTarget, e.pointerId);
    };

    /** 单击拾取最近扫描向量（支持 Shift 同层同零件多选/反选，阈值 12px 半径）。 */
    const handleClick = (e: React.MouseEvent<HTMLDivElement>) => {
      if (dragMovedRef.current) {
        dragMovedRef.current = false;
        return;
      }
      if (props.displayMode === "layout" || props.roiTool === "polygon") return;
      const host = hostRef.current, cam = activeCamRef.current, list = getVisiblePickList();
      if (!host || !cam || list.length === 0) return;

      const effZ = effectiveZScale();
      const rect = host.getBoundingClientRect();
      const px = e.clientX - rect.left, py = e.clientY - rect.top;
      let best: TopPickEntry | null = null, bestDist2 = 144;
      const v1 = new THREE.Vector3(), v2 = new THREE.Vector3();

      for (const item of list) {
        v1.set(item.gx1, item.gy1, item.gz * effZ).project(cam);
        v2.set(item.gx2, item.gy2, item.gz * effZ).project(cam);
        if (v1.z < -1 || v1.z > 1 || v2.z < -1 || v2.z > 1) continue;
        const d2 = distToSegmentSq2D(
          px, py,
          (v1.x * 0.5 + 0.5) * rect.width, (-v1.y * 0.5 + 0.5) * rect.height,
          (v2.x * 0.5 + 0.5) * rect.width, (-v2.y * 0.5 + 0.5) * rect.height
        );
        if (d2 < bestDist2) {
          bestDist2 = d2;
          best = item;
        }
      }

      if (best) {
        if (e.shiftKey) {
          const existing = props.selectedVecKeys
            .map((k) => pickedInfoMapRef.current.get(k))
            .filter((v): v is PickedVectorInfo => Boolean(v && v.part_id === best!.info.part_id && v.layer_num === best!.info.layer_num));
          const bKey = vectorKeyOf(best.info);
          const next = existing.some((v) => vectorKeyOf(v) === bKey)
            ? existing.filter((v) => vectorKeyOf(v) !== bKey)
            : [...existing, best.info];
          setPickedVec(next.length === 1 ? next[0] : null);
          props.onSelectionChange(next, next.length === 1 ? next[0] : null);
        } else {
          setPickedVec(best.info);
          props.onSelectionChange([best.info], best.info);
        }
      } else if (!e.shiftKey) {
        setPickedVec(null);
        props.onSelectionChange([], null);
      }
    };

    const stats = props.layerData?.stats;
    const isSpotOnlySpeed = Boolean(props.colorMode === "speed" && stats && stats.line_vectors === 0 && stats.spot_vectors > 0);
    const isMixedSpeed = Boolean(props.colorMode === "speed" && stats && stats.line_vectors > 0 && stats.spot_vectors > 0);
    const colorBarStart = !stats ? "" : props.colorMode === "power" ? `${stats.power_range[0]} W` : props.colorMode === "speed" ? (isSpotOnlySpeed ? `${(stats.dwell_range[0] * 1000).toFixed(3)} ms` : `${stats.speed_range[0]} mm/s`) : "起点";
    const colorBarEnd = !stats ? "" : props.colorMode === "power" ? `${stats.power_range[1]} W` : props.colorMode === "speed" ? (isSpotOnlySpeed ? `${(stats.dwell_range[1] * 1000).toFixed(3)} ms` : isMixedSpeed ? `${stats.speed_range[1]} mm/s · ${(stats.dwell_range[1] * 1000).toFixed(2)} ms` : `${stats.speed_range[1]} mm/s`) : "终点";

    const showEmptyCard = !props.hasProject && !(props.displayMode === "layout" && props.layoutPreview);
    const showLayerScrubber = props.displayMode === "toolpath" && props.hasProject && props.stackMode !== "range";
    const showPlaybackBar = props.displayMode === "toolpath" && props.hasProject;

    return (
      <div
        ref={wrapRef}
        className="viewport-wrap"
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerUp}
        onPointerCancel={handlePointerCancel}
        onLostPointerCapture={handleLostPointerCapture}
        onClick={handleClick}
        onDoubleClick={() => {
          if (props.displayMode === "toolpath" && props.roiTool === "polygon" && draftPolyPtsRef.current.length >= 3) {
            finalizeDraftPolygon();
          }
        }}
        onContextMenu={(ev) => {
          if (props.displayMode === "toolpath" && props.roiTool === "polygon") {
            ev.preventDefault();
          }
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

        {contextLost && (
          <div className="viewport-top-pill" style={{ top: 50 }}>
            <span className="badge warn-badge">WebGL 上下文暂时丢失，正在尝试恢复渲染…</span>
          </div>
        )}

        {props.displayMode === "layout" && props.layoutPreview && (
          <div className="layout-label-layer">
            {props.layoutPreview.parts.map((pt) => {
              const isSelected = props.selectedLayoutPartId === pt.part_id;
              const isLocked = pt.geometry_source === "cli" && pt.coordinate_mode !== "override";
              return (
                <div
                  key={pt.part_id}
                  ref={(el) => {
                    if (el) layoutLabelRefs.current.set(pt.part_id, el);
                    else layoutLabelRefs.current.delete(pt.part_id);
                  }}
                  className={`layout-part-badge ${isSelected ? "selected" : ""} status-${pt.status}`}
                >
                  P{pt.part_id}
                  {isLocked && <IconLock size={10} />}
                </div>
              );
            })}
          </div>
        )}

        {props.displayMode === "layout" && (
          <div className="viewport-top-pill" onClick={(ev) => ev.stopPropagation()} onPointerDown={(ev) => ev.stopPropagation()}>
            <span className="badge">
              {props.allowLayoutDrag
                ? props.viewMode === "2d"
                  ? "2D 基板排布：点击选中 · 拖动自定义坐标零件调整位置（Shift 1mm / Alt 5mm）"
                  : "切换至 2D 视图可拖拽零件"
                : "只读排布预览 · 切入左侧「配置」面板可拖拽调整位置"}
            </span>
            {layoutDragHud && (
              <span className="badge pass">
                P{layoutDragHud.partId}: ({layoutDragHud.cx.toFixed(2)}, {layoutDragHud.cy.toFixed(2)}) mm
                {layoutDragHud.snap ? ` · ${layoutDragHud.snap}` : ""}
              </span>
            )}
            {layoutHudNotice && <span className="badge warn-badge">{layoutHudNotice}</span>}
          </div>
        )}

        {props.displayMode === "toolpath" && props.hasProject && (
          <div className="viewport-top-pill" onClick={(ev) => ev.stopPropagation()} onPointerDown={(ev) => ev.stopPropagation()}>
            <div className="seg-btn">
              <button className={props.roiTool === "none" ? "active" : ""} onClick={() => props.onRoiToolChange("none")}>
                点选查看
              </button>
              <button className={props.roiTool === "rect" ? "active" : ""} onClick={() => props.onRoiToolChange("rect")}>
                矩形框选
              </button>
              <button className={props.roiTool === "polygon" ? "active" : ""} onClick={() => props.onRoiToolChange("polygon")}>
                多点折线
              </button>
            </div>
            {props.roiTool === "polygon" && (
              <>
                <span className="badge">
                  已落 {draftPolyPts.length} 点{draftPolyPts.length >= 3 ? " · 点首点/双击/Enter 闭合" : " · 至少 3 点"}
                </span>
                {draftPolyPts.length > 0 && (
                  <button className="btn" style={{ padding: "2px 6px", fontSize: 11 }} onClick={() => setDraftPolyPts((p) => p.slice(0, -1))}>
                    撤销
                  </button>
                )}
                {draftPolyPts.length >= 3 && (
                  <button className="btn primary" style={{ padding: "2px 8px", fontSize: 11 }} onClick={() => finalizeDraftPolygon()}>
                    闭合完成
                  </button>
                )}
                <button className="btn" style={{ padding: "2px 6px", fontSize: 11 }} onClick={() => { setDraftPolyPts([]); cursorWorldRef.current = null; props.onRoiToolChange("none"); }}>
                  取消
                </button>
              </>
            )}
            {props.roiTool !== "polygon" && props.selectedVecKeys.length > 0 && (
              <span className="badge pass">已选 {props.selectedVecKeys.length} 条</span>
            )}
          </div>
        )}

        {props.displayMode === "toolpath" && props.activeRoi?.shape === "polygon" && (props.activeRoi.polygon_xy_mm?.length || 0) >= 3 && (
          <ViewportRoiVertexOverlay
            activeRoi={props.activeRoi}
            selectedVertexIdx={props.selectedRoiVertexIdx}
            vertexRefs={roiVertexRefs}
            popoverRef={roiPopoverRef}
            hostWidth={hostSize.w}
            hostHeight={hostSize.h}
            draggingVertexIdx={draggingVertexIdx}
            onVertexPointerDown={(idx, e) => {
              if (e.button !== 0) return;
              const pts = props.activeRoi?.polygon_xy_mm;
              const ld = props.layerData;
              if (!pts || !pts[idx] || !ld || !wrapRef.current) return;
              const sl =
                ld.slices.find((s) => s.part_id === props.activeRoi!.part_id && s.layer_num === props.activeLayer) ||
                ld.slices.find((s) => s.part_id === props.activeRoi!.part_id);
              const cx = sl?.cx_mm || 0;
              const cy = sl?.cy_mm || 0;
              if (controlsRef.current) controlsRef.current.enabled = false;
              try {
                wrapRef.current.setPointerCapture(e.pointerId);
                capturedPointerIdRef.current = e.pointerId;
              } catch {
                capturedPointerIdRef.current = null;
              }
              vertexDragRef.current = {
                idx,
                startClientX: e.clientX,
                startClientY: e.clientY,
                origX: pts[idx][0],
                origY: pts[idx][1],
                curX: pts[idx][0],
                curY: pts[idx][1],
                moved: false,
                cx,
                cy,
                pendingPts: null,
              };
              setDraggingVertexIdx(idx);
            }}
            onSelectVertex={props.onSelectRoiVertex}
            onCommitVertexCoord={(idx, x, y) => {
              const pts = props.activeRoi?.polygon_xy_mm;
              if (!pts) return;
              applyPolygonVerticesUpdate(pts.map((pt, i) => (i === idx ? [x, y] : pt)));
            }}
            onInsertVertexAfter={(idx) => {
              const pts = props.activeRoi?.polygon_xy_mm;
              if (!pts) return;
              const a = pts[idx];
              const b = pts[(idx + 1) % pts.length];
              const mid: [number, number] = [round3((a[0] + b[0]) * 0.5), round3((a[1] + b[1]) * 0.5)];
              const next = [...pts.slice(0, idx + 1), mid, ...pts.slice(idx + 1)];
              applyPolygonVerticesUpdate(next);
              props.onSelectRoiVertex(idx + 1);
            }}
            onDeleteVertex={(idx) => {
              const pts = props.activeRoi?.polygon_xy_mm;
              if (!pts || pts.length <= 3) return;
              const next = pts.filter((_, i) => i !== idx);
              applyPolygonVerticesUpdate(next);
              props.onSelectRoiVertex(null);
            }}
          />
        )}

        {showLayerScrubber && (
          <ViewportLayerScrubber
            activeLayer={props.activeLayer}
            totalLayers={props.totalLayers}
            zMm={props.activeLayerZmm}
            onChangeLayer={props.onActiveLayerChange}
          />
        )}

        {showPlaybackBar && (
          <ViewportPlaybackBar
            playbackRatio={props.playbackRatio}
            playing={props.playing}
            playAllLayers={props.playAllLayers}
            playbackSpeed={props.playbackSpeed}
            activeLayer={props.activeLayer}
            totalLayers={props.totalLayers}
            stackMode={props.stackMode}
            onTogglePlay={props.onTogglePlay}
            onTogglePlayAllLayers={props.onTogglePlayAllLayers}
            onCycleSpeed={props.onCyclePlaybackSpeed}
            onReset={() => props.onPlaybackRatioChange(1.0)}
            onChangeRatio={props.onPlaybackRatioChange}
          />
        )}

        {marquee && (
          <div
            className="roi-marquee"
            style={{
              left: Math.min(marquee.x1, marquee.x2),
              top: Math.min(marquee.y1, marquee.y2),
              width: Math.abs(marquee.x2 - marquee.x1),
              height: Math.abs(marquee.y2 - marquee.y1),
            }}
          />
        )}

        {pickedVec && (
          <ViewportVectorHud
            pickedVec={pickedVec}
            onClose={() => {
              setPickedVec(null);
              props.onSelectionChange([], null);
            }}
          />
        )}

        <div
          className="viewport-bottom-bar"
          onPointerDown={(ev) => ev.stopPropagation()}
          onPointerUp={(ev) => ev.stopPropagation()}
          onClick={(ev) => ev.stopPropagation()}
        >
          <div className="floating-pill">
            <span ref={cursorTextRef}>XY: --</span>
            {stats && (
              <>
                <span style={{ color: "var(--border-bright)" }}>|</span>
                <span>
                  总数 {stats.total_vectors} (线 {stats.line_vectors} / 点 {stats.spot_vectors}) · 空跳 {stats.total_jump_mm.toFixed(1)} mm
                </span>
              </>
            )}
          </div>

          {props.colorMode !== "zone" && stats && (
            <div className="floating-pill">
              <span>{colorBarStart}</span>
              <div className={`colorbar ${props.colorMode === "power" ? "colorbar-inferno" : "colorbar-turbo"}`} />
              <span>{colorBarEnd}</span>
            </div>
          )}
        </div>
      </div>
    );
  }
);
