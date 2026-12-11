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
  StackMode,
  ViewMode,
  ZoneKey,
} from "../types";
import { ZONE_META } from "../types";
import { IconClose, IconLock } from "./Icons";
import {
  buildBuildPlateGroup,
  colorForVector,
  createSpotSpriteTexture,
  disposeThreeGroup,
  distToSegmentSq2D,
  pointInLayoutPart,
} from "./threeHelpers";

export interface ViewportHandle {
  applyCameraPreset: (preset: CameraPreset) => void;
}

interface ThreeViewportProps {
  viewMode: ViewMode;
  stackMode: StackMode;
  activeLayer: number;
  zScale: number;
  lowerOpacity: number;
  lowerContourOnly: boolean;
  colorMode: ColorMode;
  visibleZones: Record<ZoneKey, boolean>;
  showSpots: boolean;
  showJumps: boolean;
  showArrows: boolean;
  playbackRatio: number;
  basePlateX: number;
  basePlateY: number;
  gasFlowAngleDeg?: number;
  showChamberEnvelope?: boolean;
  allowLayoutDrag?: boolean;
  layerData: LayerQueryResponse | null;
  layoutPreview: LayoutPreviewResponse | null;
  displayMode: "toolpath" | "layout";
  selectedVecKeys: string[];
  roiToolActive: boolean;
  activeRoi: RoiBoxLocal | null;
  onSelectionChange: (selected: PickedVectorInfo[], primary: PickedVectorInfo | null) => void;
  onRoiSelected: (roi: RoiBoxLocal, matched: PickedVectorInfo[]) => void;
  onRoiToolChange: (active: boolean) => void;
  selectedLayoutPartId?: number | null;
  onLayoutPartSelect?: (partId: number) => void;
  onLayoutPartMove?: (partId: number, nextCx: number, nextCy: number) => void;
}

export function vectorKeyOf(v: PickedVectorInfo): string {
  return `${v.part_id}:${v.layer_num}:${v.vec_id}`;
}

interface TopPickEntry {
  info: PickedVectorInfo;
  gx1: number;
  gy1: number;
  gx2: number;
  gy2: number;
  gz: number;
}

interface PlaybackStep {
  lineVerts: number;
  spotVerts: number;
  jumpVerts: number;
  arrowVerts: number;
  gx2: number;
  gy2: number;
  gz: number;
}

export const ThreeViewport = React.forwardRef<ViewportHandle, ThreeViewportProps>(
  (props, ref) => {
    const hostRef = useRef<HTMLDivElement | null>(null);
    const cursorTextRef = useRef<HTMLSpanElement | null>(null);
    const [pickedVec, setPickedVec] = useState<PickedVectorInfo | null>(null);
    const [marquee, setMarquee] = useState<{ x1: number; y1: number; x2: number; y2: number } | null>(null);
    const pointerDownPosRef = useRef<{ x: number; y: number } | null>(null);
    const dragMovedRef = useRef(false);
    const marqueeStartRef = useRef<{ x: number; y: number } | null>(null);
    const capturedPointerIdRef = useRef<number | null>(null);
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
    const worldGroupRef = useRef<THREE.Group>(new THREE.Group());
    const highlightGroupRef = useRef<THREE.Group>(new THREE.Group());
    const overlayGroupRef = useRef<THREE.Group>(new THREE.Group());
    const spotTexRef = useRef<THREE.CanvasTexture | null>(null);

    const topLinesObjRef = useRef<THREE.LineSegments | null>(null);
    const topSpotsObjRef = useRef<THREE.Points | null>(null);
    const topJumpsObjRef = useRef<THREE.LineSegments | null>(null);
    const topArrowsObjRef = useRef<THREE.LineSegments | null>(null);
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
    const [layoutHudNotice, setLayoutHudNotice] = useState<string>("");
    const [layoutDragHud, setLayoutDragHud] = useState<{ partId: number; cx: number; cy: number; snap: string } | null>(null);
    const propsRef = useRef(props);
    propsRef.current = props;

    // 复用对象与按需渲染调度器
    const rafHandleRef = useRef<number>(0);
    const settleFramesRef = useRef<number>(0);
    const projVecRef = useRef(new THREE.Vector3());
    const raycasterRef = useRef(new THREE.Raycaster());
    const ndcVecRef = useRef(new THREE.Vector2());
    const planeRef = useRef(new THREE.Plane(new THREE.Vector3(0, 0, 1), 0));
    const hitPtRef = useRef(new THREE.Vector3());
    const lastCamPosRef = useRef(new THREE.Vector3());
    const lastTargetRef = useRef(new THREE.Vector3());

    const rawBoundsRef = useRef<{
      valid: boolean;
      minX: number;
      maxX: number;
      minY: number;
      maxY: number;
      minZ: number;
      maxZ: number;
    }>({ valid: false, minX: 0, maxX: 0, minY: 0, maxY: 0, minZ: 0, maxZ: 0 });
    const boundsCenterRef = useRef<THREE.Vector3>(new THREE.Vector3(0, 0, 0));
    const boundsRadiusRef = useRef<number>(25);

    const scheduleRender = (extraSettleFrames = 2) => {
      settleFramesRef.current = Math.max(settleFramesRef.current, extraSettleFrames);
      if (rafHandleRef.current !== 0) return;
      const run = () => {
        rafHandleRef.current = 0;
        const renderer = rendererRef.current;
        const scene = sceneRef.current;
        const cam = activeCamRef.current;
        const ctrl = controlsRef.current;
        const host = hostRef.current;
        if (!renderer || !scene || !cam || !host) return;

        let moved = false;
        if (ctrl) {
          lastCamPosRef.current.copy(cam.position);
          lastTargetRef.current.copy(ctrl.target);
          ctrl.update();
          moved =
            lastCamPosRef.current.distanceToSquared(cam.position) > 1e-8 ||
            lastTargetRef.current.distanceToSquared(ctrl.target) > 1e-8;
        }

        renderer.render(scene, cam);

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
            const sx = (pv.x * 0.5 + 0.5) * cw;
            const sy = (-pv.y * 0.5 + 0.5) * ch;
            el.style.transform = `translate(-50%, -50%) translate(${sx.toFixed(1)}px, ${sy.toFixed(1)}px)`;
          }
        }

        if (moved) {
          settleFramesRef.current = Math.max(settleFramesRef.current, 2);
        } else if (settleFramesRef.current > 0) {
          settleFramesRef.current -= 1;
        }
        if (settleFramesRef.current > 0) {
          rafHandleRef.current = requestAnimationFrame(run);
        }
      };
      rafHandleRef.current = requestAnimationFrame(run);
    };

    const syncScaledBounds = (scaleZ: number) => {
      const rb = rawBoundsRef.current;
      if (rb.valid) {
        const cx = (rb.minX + rb.maxX) / 2;
        const cy = (rb.minY + rb.maxY) / 2;
        const cz = (rb.minZ + rb.maxZ) / 2;
        boundsCenterRef.current.set(cx, cy, cz * scaleZ);
        boundsRadiusRef.current = Math.max(
          5,
          Math.hypot(rb.maxX - rb.minX, rb.maxY - rb.minY, (rb.maxZ - rb.minZ) * scaleZ) * 0.55
        );
      } else {
        boundsCenterRef.current.set(0, 0, 0);
        boundsRadiusRef.current = Math.max(props.basePlateX, props.basePlateY) * 0.45;
      }
    };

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
        focus.position.set(st.gx2, st.gy2, st.gz * propsRef.current.zScale);
        focus.visible = true;
      } else if (focus) {
        focus.visible = false;
      }
      scheduleRender(1);
    };

    const applyPresetInternal = (preset: CameraPreset, modeOverride?: ViewMode) => {
      const mode = modeOverride || props.viewMode;
      const ctrl = controlsRef.current;
      const persp = perspCamRef.current;
      const ortho = orthoCamRef.current;
      const host = hostRef.current;
      if (!ctrl || !persp || !ortho || !host) return;

      const c = boundsCenterRef.current;
      const r = Math.max(boundsRadiusRef.current, 6);
      ctrl.target.copy(c);

      if (mode === "2d" || preset === "top") {
        const aspect = Math.max(host.clientWidth / Math.max(host.clientHeight, 1), 0.1);
        const halfH = r * 1.15;
        ortho.left = -halfH * aspect;
        ortho.right = halfH * aspect;
        ortho.top = halfH;
        ortho.bottom = -halfH;
        ortho.zoom = 1;
        ortho.position.set(c.x, c.y, c.z + 400);
        ortho.up.set(0, 1, 0);
        ortho.updateProjectionMatrix();
        if (mode === "2d") {
          ctrl.object = ortho;
          activeCamRef.current = ortho;
          ctrl.enableRotate = false;
          ctrl.mouseButtons = {
            LEFT: THREE.MOUSE.PAN,
            MIDDLE: THREE.MOUSE.PAN,
            RIGHT: THREE.MOUSE.PAN,
          };
          ctrl.update();
          scheduleRender(4);
          return;
        }
      }

      ctrl.object = persp;
      activeCamRef.current = persp;
      ctrl.enableRotate = true;
      ctrl.mouseButtons = {
        LEFT: THREE.MOUSE.ROTATE,
        MIDDLE: THREE.MOUSE.PAN,
        RIGHT: THREE.MOUSE.PAN,
      };
      const dist = r * 2.15;
      if (preset === "top") {
        persp.position.set(c.x, c.y - 0.01, c.z + dist * 1.2);
      } else if (preset === "front") {
        persp.position.set(c.x, c.y - dist * 1.2, c.z + r * 0.25);
      } else if (preset === "right") {
        persp.position.set(c.x + dist * 1.2, c.y, c.z + r * 0.25);
      } else {
        persp.position.set(c.x + dist * 0.72, c.y - dist * 0.85, c.z + dist * 0.72);
      }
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
      const controls = new OrbitControls(activeCamRef.current, renderer.domElement);
      controls.enableDamping = true;
      controls.dampingFactor = 0.12;
      controls.screenSpacePanning = true;
      controlsRef.current = controls;

      const onCtrlChange = () => scheduleRender(6);
      controls.addEventListener("change", onCtrlChange);

      spotTexRef.current = createSpotSpriteTexture();
      scene.add(plateGroupRef.current);
      scene.add(worldGroupRef.current);
      scene.add(highlightGroupRef.current);
      scene.add(overlayGroupRef.current);

      const focus = new THREE.Mesh(
        new THREE.SphereGeometry(0.24, 14, 14),
        new THREE.MeshBasicMaterial({ color: 0x34d399 })
      );
      focus.visible = false;
      topFocusMarkerRef.current = focus;
      overlayGroupRef.current.add(focus);

      scheduleRender(2);

      const ro = new ResizeObserver(() => {
        const nw = Math.max(host.clientWidth, 100);
        const nh = Math.max(host.clientHeight, 100);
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
        ro.disconnect();
        controls.removeEventListener("change", onCtrlChange);
        controls.dispose();
        disposeThreeGroup(plateGroupRef.current);
        disposeThreeGroup(worldGroupRef.current);
        disposeThreeGroup(highlightGroupRef.current);
        disposeThreeGroup(overlayGroupRef.current);
        spotTexRef.current?.dispose();
        renderer.dispose();
        if (renderer.domElement.parentNode === host) {
          host.removeChild(renderer.domElement);
        }
      };
    }, []);

    // 更新基板与成型缸包络
    useEffect(() => {
      disposeThreeGroup(plateGroupRef.current);
      plateGroupRef.current.add(
        buildBuildPlateGroup(props.basePlateX, props.basePlateY, {
          gasFlowAngleDeg: props.gasFlowAngleDeg ?? 0,
          showGasFlow: true,
          showChamberEnvelope: props.viewMode === "3d" && Boolean(props.showChamberEnvelope),
          chamberHeightMm: Math.max(18, (rawBoundsRef.current.maxZ || 1.2) * props.zScale * 1.25),
        })
      );
      scheduleRender(2);
    }, [props.basePlateX, props.basePlateY, props.gasFlowAngleDeg, props.showChamberEnvelope, props.viewMode, props.zScale]);

    // 切换 2D / 3D 相机模式
    useEffect(() => {
      applyPresetInternal(props.viewMode === "2d" ? "top" : "iso", props.viewMode);
    }, [props.viewMode]);

    useEffect(() => {
      if (props.displayMode !== "layout") {
        setLayoutHudNotice("");
        setLayoutDragHud(null);
      }
      scheduleRender(2);
    }, [props.displayMode]);

    // Z 轴拉伸缩放仅改变 worldGroup / highlightGroup scale.z
    useEffect(() => {
      worldGroupRef.current.scale.set(1, 1, props.zScale);
      highlightGroupRef.current.scale.set(1, 1, props.zScale);
      syncScaledBounds(props.zScale);
      applyPlaybackDrawRange();
      scheduleRender(2);
    }, [props.zScale, props.basePlateX, props.basePlateY]);

    // 构建核心工具路径或排布预览几何
    useEffect(() => {
      const grp = worldGroupRef.current;
      disposeThreeGroup(grp);
      topLinesObjRef.current = null;
      topSpotsObjRef.current = null;
      topJumpsObjRef.current = null;
      topArrowsObjRef.current = null;
      topPickListRef.current = [];
      topTimelineRef.current = [];
      pickedInfoMapRef.current.clear();

      let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity, minZ = Infinity, maxZ = -Infinity;
      const expandBox = (x: number, y: number, z: number) => {
        if (x < minX) minX = x;
        if (x > maxX) maxX = x;
        if (y < minY) minY = y;
        if (y > maxY) maxY = y;
        if (z < minZ) minZ = z;
        if (z > maxZ) maxZ = z;
      };

      if (props.displayMode === "layout" && props.layoutPreview) {
        layoutPartGroupsRef.current.clear();
        for (const pt of props.layoutPreview.parts) {
          const isSelected = props.selectedLayoutPartId === pt.part_id;
          const col =
            pt.status === "collision" || pt.status === "out_of_bounds"
              ? 0xef4444
              : pt.status === "xy_only"
                ? 0xf59e0b
                : 0x22d3ee;
          const partGrp = new THREE.Group();
          for (const poly of pt.polygons) {
            if (poly.exterior.length < 3) continue;
            const shape = new THREE.Shape(poly.exterior.map(([x, y]) => new THREE.Vector2(x, y)));
            for (const hole of poly.holes) {
              if (hole.length >= 3) {
                shape.holes.push(new THREE.Path(hole.map(([x, y]) => new THREE.Vector2(x, y))));
              }
            }
            const geom = new THREE.ShapeGeometry(shape);
            const mesh = new THREE.Mesh(
              geom,
              new THREE.MeshBasicMaterial({
                color: col,
                transparent: true,
                opacity: isSelected ? 0.42 : 0.26,
                side: THREE.DoubleSide,
              })
            );
            mesh.position.z = 0.04;
            partGrp.add(mesh);

            const edgeZ = isSelected ? 0.11 : 0.08;
            const edgeCol = isSelected ? 0xf59e0b : col;
            const edgePts = poly.exterior.map(([x, y]) => new THREE.Vector3(x, y, edgeZ));
            poly.exterior.forEach(([x, y]) => expandBox(x, y, 0));
            partGrp.add(
              new THREE.Line(
                new THREE.BufferGeometry().setFromPoints(edgePts),
                new THREE.LineBasicMaterial({ color: edgeCol })
              )
            );
            for (const hole of poly.holes) {
              if (hole.length < 3) continue;
              const holePts = hole.map(([x, y]) => new THREE.Vector3(x, y, edgeZ));
              partGrp.add(
                new THREE.LineLoop(
                  new THREE.BufferGeometry().setFromPoints(holePts),
                  new THREE.LineBasicMaterial({ color: edgeCol })
                )
              );
            }
          }
          const activeDrag = layoutDragRef.current;
          if (activeDrag && activeDrag.canDrag && activeDrag.partId === pt.part_id) {
            partGrp.position.set(activeDrag.curCx - activeDrag.origCx, activeDrag.curCy - activeDrag.origCy, 0);
          }
          layoutPartGroupsRef.current.set(pt.part_id, partGrp);
          grp.add(partGrp);
        }
      } else if (props.layerData && props.layerData.slices.length > 0) {
        const { slices, zone_labels, stats } = props.layerData;
        const lowerLinePos: number[] = [];
        const lowerLineCol: number[] = [];
        const topLinePos: number[] = [];
        const topLineCol: number[] = [];
        const topSpotPos: number[] = [];
        const topSpotCol: number[] = [];
        const jumpPos: number[] = [];
        const arrowPos: number[] = [];

        const isTopSlice = (lyr: number) =>
          props.stackMode === "range" ? true : lyr === props.activeLayer;

        for (const sl of slices) {
          const topFlag = isTopSlice(sl.layer_num);
          const count = sl.count;
          let prevEx = 0;
          let prevEy = 0;
          let hasPrev = false;

          for (let i = 0; i < count; i++) {
            const cBase = i * 4;
            const mBase = i * 6;
            const x1 = sl.coords[cBase];
            const y1 = sl.coords[cBase + 1];
            const x2 = sl.coords[cBase + 2];
            const y2 = sl.coords[cBase + 3];
            const gx1 = x1 + sl.cx_mm;
            const gy1 = y1 + sl.cy_mm;
            const gx2 = x2 + sl.cx_mm;
            const gy2 = y2 + sl.cy_mm;

            const power = sl.params[cBase];
            const spd = sl.params[cBase + 1];
            const bw = sl.params[cBase + 2];
            const aw = sl.params[cBase + 3];

            const vecId = sl.meta[mBase];
            const execOrder = sl.meta[mBase + 1];
            const zCode = sl.meta[mBase + 2];
            const isSpot = sl.meta[mBase + 3] === 1;
            const islandId = sl.meta[mBase + 4];
            const roundId = sl.meta[mBase + 5];
            const flag = sl.flags ? sl.flags[i] : 1;
            const isEnabled = (flag & 1) !== 0;
            const isRev = (flag & 2) !== 0;
            const zone = zone_labels[zCode] || "core";

            if (!props.visibleZones[zone]) continue;
            if (!topFlag && sl.source === "csv" && props.lowerContourOnly && zone !== "contour" && zone !== "support") {
              continue;
            }

            expandBox(gx1, gy1, sl.z_mm);
            expandBox(gx2, gy2, sl.z_mm);

            let [r, g, b] = colorForVector(
              props.colorMode,
              zone,
              power,
              spd,
              isSpot,
              execOrder,
              count,
              stats.power_range,
              stats.speed_range,
              stats.dwell_range
            );
            if (!isEnabled) {
              r = 0.34;
              g = 0.38;
              b = 0.44;
            }

            if (topFlag) {
              const lenMm = isSpot ? 0 : Math.hypot(gx2 - gx1, gy2 - gy1);
              const info: PickedVectorInfo = {
                part_id: sl.part_id,
                layer_num: sl.layer_num,
                z_mm: sl.z_mm,
                vec_id: vecId,
                exec_order: execOrder,
                zone,
                is_spot: isSpot,
                enabled: isEnabled,
                reverse_dir: isRev,
                island_id: islandId,
                round_id: roundId,
                x1,
                y1,
                x2,
                y2,
                gx1,
                gy1,
                gx2,
                gy2,
                length_mm: lenMm,
                power_w: power,
                speed_or_dwell: spd,
                before_wait_s: bw,
                after_wait_s: aw,
              };
              topPickListRef.current.push({ gx1, gy1, gx2, gy2, gz: sl.z_mm, info });
              pickedInfoMapRef.current.set(vectorKeyOf(info), info);

              if (props.showJumps && hasPrev) {
                if (Math.hypot(gx1 - prevEx, gy1 - prevEy) > 1e-3) {
                  jumpPos.push(prevEx, prevEy, sl.z_mm, gx1, gy1, sl.z_mm);
                }
              }
              prevEx = gx2;
              prevEy = gy2;
              hasPrev = true;

              if (isSpot) {
                if (props.showSpots) {
                  topSpotPos.push(gx1, gy1, sl.z_mm);
                  topSpotCol.push(r, g, b);
                }
              } else {
                topLinePos.push(gx1, gy1, sl.z_mm, gx2, gy2, sl.z_mm);
                topLineCol.push(r, g, b, r, g, b);

                if (props.showArrows) {
                  const dx = gx2 - gx1;
                  const dy = gy2 - gy1;
                  const l = Math.hypot(dx, dy);
                  if (l > 0.08) {
                    const ux = dx / l;
                    const uy = dy / l;
                    const hl = Math.min(0.14, l * 0.28);
                    const mx = gx1 + dx * 0.68;
                    const my = gy1 + dy * 0.68;
                    arrowPos.push(
                      mx, my, sl.z_mm + 0.002, mx - hl * (ux * 0.85 - uy * 0.5), my - hl * (uy * 0.85 + ux * 0.5), sl.z_mm + 0.002,
                      mx, my, sl.z_mm + 0.002, mx - hl * (ux * 0.85 + uy * 0.5), my - hl * (uy * 0.85 - ux * 0.5), sl.z_mm + 0.002
                    );
                  }
                }
              }

              topTimelineRef.current.push({
                lineVerts: topLinePos.length / 3,
                spotVerts: topSpotPos.length / 3,
                jumpVerts: jumpPos.length / 3,
                arrowVerts: arrowPos.length / 3,
                gx2,
                gy2,
                gz: sl.z_mm,
              });
            } else if (!isSpot) {
              lowerLinePos.push(gx1, gy1, sl.z_mm, gx2, gy2, sl.z_mm);
              lowerLineCol.push(
                r * 0.52 + 0.22,
                g * 0.52 + 0.24,
                b * 0.52 + 0.28,
                r * 0.52 + 0.22,
                g * 0.52 + 0.24,
                b * 0.52 + 0.28
              );
            }
          }
        }

        if (lowerLinePos.length > 0) {
          const lg = new THREE.BufferGeometry();
          lg.setAttribute("position", new THREE.Float32BufferAttribute(lowerLinePos, 3));
          lg.setAttribute("color", new THREE.Float32BufferAttribute(lowerLineCol, 3));
          grp.add(
            new THREE.LineSegments(
              lg,
              new THREE.LineBasicMaterial({
                vertexColors: true,
                transparent: true,
                opacity: props.lowerOpacity,
              })
            )
          );
        }

        if (jumpPos.length > 0) {
          const jg = new THREE.BufferGeometry();
          jg.setAttribute("position", new THREE.Float32BufferAttribute(jumpPos, 3));
          const jObj = new THREE.LineSegments(
            jg,
            new THREE.LineBasicMaterial({ color: 0xf43f5e, transparent: true, opacity: 0.38 })
          );
          topJumpsObjRef.current = jObj;
          grp.add(jObj);
        }

        if (arrowPos.length > 0) {
          const ag = new THREE.BufferGeometry();
          ag.setAttribute("position", new THREE.Float32BufferAttribute(arrowPos, 3));
          const aObj = new THREE.LineSegments(
            ag,
            new THREE.LineBasicMaterial({ color: 0x67e8f9, transparent: true, opacity: 0.72 })
          );
          topArrowsObjRef.current = aObj;
          grp.add(aObj);
        }

        if (topLinePos.length > 0) {
          const tg = new THREE.BufferGeometry();
          tg.setAttribute("position", new THREE.Float32BufferAttribute(topLinePos, 3));
          tg.setAttribute("color", new THREE.Float32BufferAttribute(topLineCol, 3));
          const obj = new THREE.LineSegments(tg, new THREE.LineBasicMaterial({ vertexColors: true }));
          topLinesObjRef.current = obj;
          grp.add(obj);
        }

        if (topSpotPos.length > 0) {
          const sg = new THREE.BufferGeometry();
          sg.setAttribute("position", new THREE.Float32BufferAttribute(topSpotPos, 3));
          sg.setAttribute("color", new THREE.Float32BufferAttribute(topSpotCol, 3));
          const ptsObj = new THREE.Points(
            sg,
            new THREE.PointsMaterial({
              size: 5.5,
              sizeAttenuation: false,
              vertexColors: true,
              map: spotTexRef.current,
              transparent: true,
              alphaTest: 0.1,
            })
          );
          topSpotsObjRef.current = ptsObj;
          grp.add(ptsObj);
        }
      }

      if (Number.isFinite(minX)) {
        rawBoundsRef.current = { valid: true, minX, maxX, minY, maxY, minZ, maxZ };
      } else {
        rawBoundsRef.current = { valid: false, minX: 0, maxX: 0, minY: 0, maxY: 0, minZ: 0, maxZ: 0 };
      }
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
      props.lowerOpacity,
      props.lowerContourOnly,
      props.colorMode,
      props.visibleZones,
      props.showSpots,
      props.showJumps,
      props.showArrows,
    ]);

    // GPU 时序播放滑块裁剪
    useEffect(() => {
      applyPlaybackDrawRange();
    }, [props.playbackRatio, props.layerData, props.activeLayer]);

    // 高亮组与 ROI 框更新
    useEffect(() => {
      const hg = highlightGroupRef.current;
      disposeThreeGroup(hg);
      const selSet = new Set(props.selectedVecKeys);
      const hiLinePos: number[] = [];
      const hiSpotPos: number[] = [];
      let primary: PickedVectorInfo | null = null;

      for (const item of topPickListRef.current) {
        const k = vectorKeyOf(item.info);
        if (!selSet.has(k)) continue;
        primary = item.info;
        if (item.info.is_spot) {
          hiSpotPos.push(item.gx1, item.gy1, item.gz + 0.005);
        } else {
          hiLinePos.push(item.gx1, item.gy1, item.gz + 0.005, item.gx2, item.gy2, item.gz + 0.005);
        }
      }

      if (hiLinePos.length > 0) {
        const lg = new THREE.BufferGeometry();
        lg.setAttribute("position", new THREE.Float32BufferAttribute(hiLinePos, 3));
        hg.add(new THREE.LineSegments(lg, new THREE.LineBasicMaterial({ color: 0x22d3ee })));
      }
      if (hiSpotPos.length > 0) {
        const pg = new THREE.BufferGeometry();
        pg.setAttribute("position", new THREE.Float32BufferAttribute(hiSpotPos, 3));
        hg.add(new THREE.Points(pg, new THREE.PointsMaterial({ color: 0x22d3ee, size: 9, sizeAttenuation: false })));
      }

      if (props.selectedVecKeys.length === 1 && primary) {
        setPickedVec(primary);
      } else if (props.selectedVecKeys.length === 0) {
        setPickedVec(null);
      }

      if (props.activeRoi && props.layerData && props.displayMode === "toolpath") {
        const sl =
          props.layerData.slices.find(
            (s) => s.part_id === props.activeRoi!.part_id && s.layer_num === props.activeLayer
          ) || props.layerData.slices.find((s) => s.part_id === props.activeRoi!.part_id);
        if (sl) {
          const x0 = props.activeRoi.xmin_mm + sl.cx_mm;
          const x1 = props.activeRoi.xmax_mm + sl.cx_mm;
          const y0 = props.activeRoi.ymin_mm + sl.cy_mm;
          const y1 = props.activeRoi.ymax_mm + sl.cy_mm;
          const z = sl.z_mm + 0.006;
          const rectPts = [
            new THREE.Vector3(x0, y0, z),
            new THREE.Vector3(x1, y0, z),
            new THREE.Vector3(x1, y1, z),
            new THREE.Vector3(x0, y1, z),
            new THREE.Vector3(x0, y0, z),
          ];
          hg.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints(rectPts), new THREE.LineBasicMaterial({ color: 0x34d399 })));
        }
      }
      scheduleRender(1);
    }, [props.selectedVecKeys, props.activeRoi, props.layerData, props.activeLayer, props.displayMode]);

    // 悬停读取世界坐标（零对象分配、直写 DOM Ref）
    const unprojectToBuildPlane = (clientX: number, clientY: number): THREE.Vector3 | null => {
      const host = hostRef.current;
      const cam = activeCamRef.current;
      if (!host || !cam) return null;
      const rect = host.getBoundingClientRect();
      ndcVecRef.current.set(
        ((clientX - rect.left) / rect.width) * 2 - 1,
        -((clientY - rect.top) / rect.height) * 2 + 1
      );
      raycasterRef.current.setFromCamera(ndcVecRef.current, cam);
      const targetZ = props.displayMode === "layout" ? 0 : (topPickListRef.current[0]?.gz ?? 0) * props.zScale;
      planeRef.current.constant = -targetZ;
      return raycasterRef.current.ray.intersectPlane(planeRef.current, hitPtRef.current) ? hitPtRef.current : null;
    };

    const releaseMarqueeCapture = (el: HTMLDivElement, pointerId?: number) => {
      const pid = pointerId ?? capturedPointerIdRef.current;
      capturedPointerIdRef.current = null;
      if (pid !== null && pid !== undefined) {
        try {
          if (typeof el.hasPointerCapture !== "function" || el.hasPointerCapture(pid)) {
            el.releasePointerCapture(pid);
          }
        } catch {
          /* ignore release error */
        }
      }
    };

    const handlePointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
      const host = hostRef.current;
      if (!host) return;
      const rect = host.getBoundingClientRect();
      const lx = e.clientX - rect.left;
      const ly = e.clientY - rect.top;
      pointerDownPosRef.current = { x: lx, y: ly };
      dragMovedRef.current = false;

      if (e.button === 0 && props.displayMode === "layout" && props.layoutPreview) {
        const hitPt = unprojectToBuildPlane(e.clientX, e.clientY);
        if (hitPt) {
          const hitPart = [...props.layoutPreview.parts]
            .reverse()
            .find((pt) => pointInLayoutPart(hitPt.x, hitPt.y, pt));
          if (hitPart) {
            props.onLayoutPartSelect?.(hitPart.part_id);
            const isKeepMagics =
              hitPart.geometry_source === "cli" && hitPart.coordinate_mode !== "override";
            if (props.viewMode === "2d") {
              setLayoutHudNotice("");
              if (!props.allowLayoutDrag) {
                setLayoutHudNotice("只读排布预览：打开左侧「配置 / 排布」面板后可拖拽调整坐标");
              } else if (isKeepMagics) {
                layoutDragRef.current = {
                  partId: hitPart.part_id,
                  startWorldX: hitPt.x,
                  startWorldY: hitPt.y,
                  origCx: hitPart.cx_mm,
                  origCy: hitPart.cy_mm,
                  curCx: hitPart.cx_mm,
                  curCy: hitPart.cy_mm,
                  canDrag: false,
                };
              } else {
                if (controlsRef.current) controlsRef.current.enabled = false;
                try {
                  e.currentTarget.setPointerCapture(e.pointerId);
                  capturedPointerIdRef.current = e.pointerId;
                } catch {
                  capturedPointerIdRef.current = null;
                }
                layoutDragRef.current = {
                  partId: hitPart.part_id,
                  startWorldX: hitPt.x,
                  startWorldY: hitPt.y,
                  origCx: hitPart.cx_mm,
                  origCy: hitPart.cy_mm,
                  curCx: hitPart.cx_mm,
                  curCy: hitPart.cy_mm,
                  canDrag: true,
                };
                setLayoutDragHud({ partId: hitPart.part_id, cx: hitPart.cx_mm, cy: hitPart.cy_mm, snap: "" });
              }
            }
            return;
          } else {
            setLayoutHudNotice("");
          }
        }
      }

      const wantMarquee =
        e.button === 0 &&
        props.displayMode === "toolpath" &&
        (props.roiToolActive || (e.shiftKey && props.viewMode === "2d"));
      if (wantMarquee) {
        if (controlsRef.current) controlsRef.current.enabled = false;
        try {
          e.currentTarget.setPointerCapture(e.pointerId);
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
      const rect = host.getBoundingClientRect();
      const lx = e.clientX - rect.left;
      const ly = e.clientY - rect.top;
      if (pointerDownPosRef.current) {
        if (Math.hypot(lx - pointerDownPosRef.current.x, ly - pointerDownPosRef.current.y) > 4) {
          dragMovedRef.current = true;
        }
      }
      if (marqueeStartRef.current) {
        setMarquee({ x1: marqueeStartRef.current.x, y1: marqueeStartRef.current.y, x2: lx, y2: ly });
      }
      const hitPt = unprojectToBuildPlane(e.clientX, e.clientY);
      if (hitPt) {
        if (cursorTextRef.current) {
          cursorTextRef.current.textContent = `XY: ${hitPt.x.toFixed(2)}, ${hitPt.y.toFixed(2)} mm`;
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
          setLayoutDragHud({ partId: drag.partId, cx: drag.curCx, cy: drag.curCy, snap: snapLabel });
        } else if (drag && !drag.canDrag && dragMovedRef.current) {
          setLayoutHudNotice("当前为 keep_magics 模式，请先切换为 override 坐标映射");
        }
      }
    };

    const handlePointerUp = (e: React.PointerEvent<HTMLDivElement>) => {
      const host = hostRef.current;
      const mStart = marqueeStartRef.current;
      const drag = layoutDragRef.current;
      layoutDragRef.current = null;
      marqueeStartRef.current = null;
      pointerDownPosRef.current = null;
      if (controlsRef.current) controlsRef.current.enabled = true;
      releaseMarqueeCapture(e.currentTarget, e.pointerId);

      if (drag) {
        if (drag.canDrag) {
          setLayoutDragHud(null);
          if (Math.hypot(drag.curCx - drag.origCx, drag.curCy - drag.origCy) > 1e-4) {
            props.onLayoutPartMove?.(drag.partId, drag.curCx, drag.curCy);
          }
        }
        return;
      }

      if (!mStart) return;
      setMarquee(null);

      if (!host) return;
      const rect = host.getBoundingClientRect();
      const lx = e.clientX - rect.left;
      const ly = e.clientY - rect.top;
      if (Math.abs(lx - mStart.x) < 6 || Math.abs(ly - mStart.y) < 6) {
        return;
      }
      const pA = unprojectToBuildPlane(rect.left + mStart.x, rect.top + mStart.y);
      const ax = pA ? pA.x : 0;
      const ay = pA ? pA.y : 0;
      const pB = unprojectToBuildPlane(e.clientX, e.clientY);
      if (!pA || !pB || !props.layerData) return;

      const gXmin = Math.min(ax, pB.x);
      const gXmax = Math.max(ax, pB.x);
      const gYmin = Math.min(ay, pB.y);
      const gYmax = Math.max(ay, pB.y);
      const hitEntries = topPickListRef.current.filter((item) => {
        if (item.info.layer_num !== props.activeLayer) return false;
        const mx = (item.gx1 + item.gx2) * 0.5;
        const my = (item.gy1 + item.gy2) * 0.5;
        return mx >= gXmin && mx <= gXmax && my >= gYmin && my <= gYmax;
      });

      let targetPartId = props.layerData.slices[0]?.part_id || 1;
      if (hitEntries.length > 0) {
        const counts = new Map<number, number>();
        for (const it of hitEntries) {
          counts.set(it.info.part_id, (counts.get(it.info.part_id) || 0) + 1);
        }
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
        for (const sl of props.layerData.slices) {
          const d = Math.hypot(sl.cx_mm - boxCx, sl.cy_mm - boxCy);
          if (d < bestDist) {
            bestDist = d;
            targetPartId = sl.part_id;
          }
        }
      }

      const targetSlice = props.layerData.slices.find((s) => s.part_id === targetPartId);
      const cx = targetSlice?.cx_mm || 0;
      const cy = targetSlice?.cy_mm || 0;
      const roi: RoiBoxLocal = {
        part_id: targetPartId,
        layer_num: props.activeLayer,
        xmin_mm: Number((gXmin - cx).toFixed(3)),
        xmax_mm: Number((gXmax - cx).toFixed(3)),
        ymin_mm: Number((gYmin - cy).toFixed(3)),
        ymax_mm: Number((gYmax - cy).toFixed(3)),
      };
      const matched = hitEntries
        .filter((it) => it.info.part_id === targetPartId)
        .map((it) => it.info);
      setPickedVec(matched.length === 1 ? matched[0] : null);
      props.onRoiSelected(roi, matched);
      props.onRoiToolChange(false);
    };

    const handlePointerCancel = (e: React.PointerEvent<HTMLDivElement>) => {
      releaseMarqueeCapture(e.currentTarget, e.pointerId);
      pointerDownPosRef.current = null;
      dragMovedRef.current = false;
      marqueeStartRef.current = null;
      layoutDragRef.current = null;
      setLayoutDragHud(null);
      if (controlsRef.current) controlsRef.current.enabled = true;
      setMarquee(null);
    };

    const handleClick = (e: React.MouseEvent<HTMLDivElement>) => {
      if (dragMovedRef.current) {
        dragMovedRef.current = false;
        return;
      }
      if (props.displayMode === "layout") return;
      const host = hostRef.current;
      const cam = activeCamRef.current;
      const list = topPickListRef.current;
      if (!host || !cam || list.length === 0) return;

      const rect = host.getBoundingClientRect();
      const px = e.clientX - rect.left;
      const py = e.clientY - rect.top;

      let best: TopPickEntry | null = null;
      let bestDist2 = 144;
      const v1 = new THREE.Vector3();
      const v2 = new THREE.Vector3();

      for (const item of list) {
        v1.set(item.gx1, item.gy1, item.gz * props.zScale).project(cam);
        v2.set(item.gx2, item.gy2, item.gz * props.zScale).project(cam);
        if (v1.z < -1 || v1.z > 1 || v2.z < -1 || v2.z > 1) continue;
        const sx1 = (v1.x * 0.5 + 0.5) * rect.width;
        const sy1 = (-v1.y * 0.5 + 0.5) * rect.height;
        const sx2 = (v2.x * 0.5 + 0.5) * rect.width;
        const sy2 = (-v2.y * 0.5 + 0.5) * rect.height;
        const d2 = distToSegmentSq2D(px, py, sx1, sy1, sx2, sy2);
        if (d2 < bestDist2) {
          bestDist2 = d2;
          best = item;
        }
      }

      if (best) {
        if (e.shiftKey) {
          const existing = props.selectedVecKeys
            .map((k) => pickedInfoMapRef.current.get(k))
            .filter((v): v is PickedVectorInfo =>
              Boolean(v && v.part_id === best!.info.part_id && v.layer_num === best!.info.layer_num)
            );
          const bKey = vectorKeyOf(best.info);
          const has = existing.some((v) => vectorKeyOf(v) === bKey);
          const next = has ? existing.filter((v) => vectorKeyOf(v) !== bKey) : [...existing, best.info];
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
    const isSpotOnlySpeed = Boolean(
      props.colorMode === "speed" && stats && stats.line_vectors === 0 && stats.spot_vectors > 0
    );
    const isMixedSpeed = Boolean(
      props.colorMode === "speed" && stats && stats.line_vectors > 0 && stats.spot_vectors > 0
    );
    const colorBarStart = !stats
      ? ""
      : props.colorMode === "power"
        ? `${stats.power_range[0]} W`
        : props.colorMode === "speed"
          ? isSpotOnlySpeed
            ? `${(stats.dwell_range[0] * 1000).toFixed(3)} ms`
            : `${stats.speed_range[0]} mm/s`
          : "Start";
    const colorBarEnd = !stats
      ? ""
      : props.colorMode === "power"
        ? `${stats.power_range[1]} W`
        : props.colorMode === "speed"
          ? isSpotOnlySpeed
            ? `${(stats.dwell_range[1] * 1000).toFixed(3)} ms`
            : isMixedSpeed
              ? `${stats.speed_range[1]} mm/s · ${(stats.dwell_range[1] * 1000).toFixed(2)} ms`
              : `${stats.speed_range[1]} mm/s`
          : "End";

    return (
      <div
        className="viewport-wrap"
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerUp}
        onPointerCancel={handlePointerCancel}
        onLostPointerCapture={handlePointerCancel}
        onClick={handleClick}
      >
        <div ref={hostRef} className="viewport-canvas-host" />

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
                  ? "2D 基板排布：点击选中 · 拖动 override/rect 零件调整位置 (Shift 1mm / Alt 5mm)"
                  : "切至 2D 正交审图可拖拽"
                : "只读排布预览 · 进入配置面板可拖拽调整零件位置"}
            </span>
            {layoutDragHud && (
              <span className="badge pass">
                P{layoutDragHud.partId}: ({layoutDragHud.cx.toFixed(2)}, {layoutDragHud.cy.toFixed(2)}) mm
                {layoutDragHud.snap ? ` · ${layoutDragHud.snap}` : ""}
              </span>
            )}
            {layoutHudNotice && (
              <span className="badge warn-badge">{layoutHudNotice}</span>
            )}
          </div>
        )}

        {props.displayMode === "toolpath" && (
          <div className="viewport-top-pill" onClick={(ev) => ev.stopPropagation()} onPointerDown={(ev) => ev.stopPropagation()}>
            <div className="seg-btn">
              <button
                className={!props.roiToolActive ? "active" : ""}
                onClick={() => props.onRoiToolChange(false)}
              >
                漫游点选
              </button>
              <button
                className={props.roiToolActive ? "active" : ""}
                onClick={() => props.onRoiToolChange(true)}
              >
                2D 框选 ROI
              </button>
            </div>
            {props.selectedVecKeys.length > 0 && (
              <span className="badge pass">已选 {props.selectedVecKeys.length} 条</span>
            )}
          </div>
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
          <div
            className="hud-card"
            onPointerDown={(ev) => ev.stopPropagation()}
            onPointerUp={(ev) => ev.stopPropagation()}
            onClick={(ev) => ev.stopPropagation()}
          >
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <strong>
                轨迹 #{pickedVec.vec_id} · {ZONE_META[pickedVec.zone]?.label || pickedVec.zone}
                {pickedVec.enabled === false ? " [已禁用]" : ""}
              </strong>
              <button
                className="btn icon-btn"
                aria-label="关闭轨迹详情"
                onClick={(ev) => {
                  ev.stopPropagation();
                  setPickedVec(null);
                  props.onSelectionChange([], null);
                }}
              >
                <IconClose size={13} />
              </button>
            </div>
            <div className="hud-grid">
              <span className="hud-k">零件/层号</span>
              <span>Part {pickedVec.part_id} / L{pickedVec.layer_num} (Z={pickedVec.z_mm.toFixed(3)} mm)</span>
              <span className="hud-k">执行序/类型</span>
              <span>#{pickedVec.exec_order} · {pickedVec.is_spot ? "定点点熔" : "线性扫描"}</span>
              <span className="hud-k">激光功率</span>
              <span>{pickedVec.power_w.toFixed(2)} W</span>
              <span className="hud-k">{pickedVec.is_spot ? "驻留时间" : "扫描速度"}</span>
              <span>
                {pickedVec.is_spot
                  ? `${(pickedVec.speed_or_dwell * 1000).toFixed(3)} ms`
                  : `${pickedVec.speed_or_dwell.toFixed(1)} mm/s`}
              </span>
              <span className="hud-k">{pickedVec.is_spot ? "单点能量" : "线能量密度"}</span>
              <span>
                {pickedVec.is_spot
                  ? `${(pickedVec.power_w * pickedVec.speed_or_dwell * 1000).toFixed(3)} mJ`
                  : `${(pickedVec.power_w / Math.max(pickedVec.speed_or_dwell, 1e-6)).toFixed(4)} J/mm`}
              </span>
              <span className="hud-k">长度 / 岛轮</span>
              <span>{pickedVec.length_mm.toFixed(3)} mm · Isl={pickedVec.island_id} R={pickedVec.round_id}</span>
              <span className="hud-k">前后等待</span>
              <span>{pickedVec.before_wait_s.toFixed(4)}s / {pickedVec.after_wait_s.toFixed(4)}s</span>
              <span className="hud-k">局部起点</span>
              <span>({pickedVec.x1.toFixed(3)}, {pickedVec.y1.toFixed(3)})</span>
              <span className="hud-k">局部终点</span>
              <span>({pickedVec.x2.toFixed(3)}, {pickedVec.y2.toFixed(3)})</span>
            </div>
          </div>
        )}

        <div className="viewport-bottom-bar">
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
