/**
 * 视口交互状态与事件处理器 Hook。
 *
 * 封装布局零件点击/拖拽与 Shift(1mm)/Alt(5mm) 吸附、多点折线 ROI 绘制与快捷键、
 * 折线顶点拖拽/坐标编辑/插删点、矩形框选 ROI 以及单选/Shift 多选向量拾取。
 * 通过 `handleHostPointerDownCaptureRef` 暴露捕获阶段拦截器，确保先于 OrbitControls 接管左键。
 */
import React, { useEffect, useRef, useState } from "react";
import { Plane, Raycaster, Vector2, Vector3, type Camera, type Group, type WebGLRenderer } from "three";
import type { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import type {
  LayerQueryResponse,
  LayoutPreviewResponse,
  PickedVectorInfo,
  RoiBoxLocal,
  RoiDrawTool,
  StackMode,
  ViewMode,
} from "../../types";
import { pointInLayoutPart } from "../threeHelpers";
import { vectorKeyOf, type TopPickEntry } from "./buildToolpathScene";
import { round3 } from "./roiGeometry";
import {
  buildFinalizedPolygonRoi,
  buildRectRoiFromDrag,
  buildUpdatedPolygonRoi,
  deletePolygonVertexAt,
  insertPolygonMidpointAfter,
  pickNearestVectorEntry,
} from "./roiInteractionHelpers";

export interface LayoutDragState {
  partId: number; startWorldX: number; startWorldY: number;
  origCx: number; origCy: number; curCx: number; curCy: number; canDrag: boolean;
}

export interface VertexDragState {
  idx: number; startClientX: number; startClientY: number;
  origX: number; origY: number; curX: number; curY: number;
  moved: boolean; cx: number; cy: number; pendingPts: [number, number][] | null;
}

export interface PendingDragOffset { origCx: number; origCy: number; curCx: number; curCy: number; }

interface UseViewportInteractionsParams {
  displayMode: "toolpath" | "layout"; viewMode: ViewMode; stackMode: StackMode; activeLayer: number;
  allowLayoutDrag?: boolean; layerData: LayerQueryResponse | null; layoutPreview: LayoutPreviewResponse | null;
  selectedVecKeys: string[]; showSpots: boolean; roiTool: RoiDrawTool; activeRoi: RoiBoxLocal | null;
  wrapRef: React.RefObject<HTMLDivElement | null>; hostRef: React.RefObject<HTMLDivElement | null>;
  rendererRef: React.MutableRefObject<WebGLRenderer | null>;
  activeCamRef: React.MutableRefObject<Camera | null>;
  controlsRef: React.MutableRefObject<OrbitControls | null>;
  layoutPartGroupsRef: React.MutableRefObject<Map<number, Group>>;
  roiVertexRefs: React.MutableRefObject<Map<number, HTMLDivElement>>;
  pickedInfoMapRef: React.MutableRefObject<Map<string, PickedVectorInfo>>;
  cursorTextRef: React.RefObject<HTMLSpanElement | null>;
  projVecRef: React.MutableRefObject<Vector3>;
  getEffectiveZScale: () => number; getActiveSliceZWorld: () => number;
  getVisiblePickList: () => TopPickEntry[];
  scheduleRender: (extraSettleFrames?: number) => void;
  scheduleRoiOverlayUpdate: (overridePts?: [number, number][]) => void;
  onSelectRoiVertex: (idx: number | null) => void;
  onSelectionChange: (selected: PickedVectorInfo[], primary: PickedVectorInfo | null) => void;
  onRoiSelected: (roi: RoiBoxLocal, matched: PickedVectorInfo[]) => void;
  onRoiChange: (roi: RoiBoxLocal, matched: PickedVectorInfo[]) => void;
  onRoiToolChange: (tool: RoiDrawTool) => void;
  onLayoutPartSelect?: (partId: number) => void;
  onLayoutPartMove?: (partId: number, nextCx: number, nextCy: number) => void;
}

export function useViewportInteractions(p: UseViewportInteractionsParams) {
  const [pickedVec, setPickedVec] = useState<PickedVectorInfo | null>(null);
  const [marquee, setMarquee] = useState<{ x1: number; y1: number; x2: number; y2: number } | null>(null);
  const [draftPolyPts, setDraftPolyPts] = useState<[number, number][]>([]);
  const [draggingVertexIdx, setDraggingVertexIdx] = useState<number | null>(null);
  const [layoutHudNotice, setLayoutHudNotice] = useState<string>("");
  const [layoutDragHud, setLayoutDragHud] = useState<{ partId: number; cx: number; cy: number; snap: string } | null>(null);

  const pointerDownPosRef = useRef<{ x: number; y: number } | null>(null);
  const dragMovedRef = useRef(false);
  const marqueeStartRef = useRef<{ x: number; y: number } | null>(null);
  const capturedPointerIdRef = useRef<number | null>(null);
  const releasedPointerIdRef = useRef<number | null>(null);
  const draftPolyPtsRef = useRef<[number, number][]>([]);
  draftPolyPtsRef.current = draftPolyPts;
  const cursorWorldRef = useRef<[number, number] | null>(null);
  const vertexDragRef = useRef<VertexDragState | null>(null);
  const layoutDragRef = useRef<LayoutDragState | null>(null);
  const pendingDragsRef = useRef<Map<number, PendingDragOffset>>(new Map());
  const handleHostPointerDownCaptureRef = useRef<(e: PointerEvent) => void>(() => {});
  const lastDragHudKeyRef = useRef<string>("");
  const lastCursorTextRef = useRef<string>("");

  const raycasterRef = useRef(new Raycaster());
  const ndcVecRef = useRef(new Vector2());
  const planeRef = useRef(new Plane(new Vector3(0, 0, 1), 0));
  const hitPtRef = useRef(new Vector3());

  useEffect(() => {
    if (p.displayMode !== "layout") {
      setLayoutHudNotice("");
      setLayoutDragHud(null);
    }
  }, [p.displayMode]);

  useEffect(() => {
    if (p.roiTool !== "polygon") {
      setDraftPolyPts([]);
      cursorWorldRef.current = null;
    }
  }, [p.roiTool, p.displayMode]);

  const tryCaptureWrap = (wrap: HTMLDivElement, pointerId: number) => {
    if (p.controlsRef.current) p.controlsRef.current.enabled = false;
    try {
      wrap.setPointerCapture(pointerId);
      capturedPointerIdRef.current = pointerId;
    } catch {
      capturedPointerIdRef.current = null;
    }
  };

  const releaseCapture = (el: HTMLDivElement, pointerId?: number, fromNormalUp = false) => {
    const pid = pointerId ?? capturedPointerIdRef.current;
    capturedPointerIdRef.current = null;
    if (pid === null || pid === undefined) return;
    try {
      if (typeof el.hasPointerCapture !== "function" || el.hasPointerCapture(pid)) {
        if (fromNormalUp) releasedPointerIdRef.current = pid;
        el.releasePointerCapture(pid);
      }
    } catch {
      releasedPointerIdRef.current = null;
    }
  };

  const finalizeDraftPolygon = (ptsGlobal?: [number, number][]) => {
    const gPts = ptsGlobal ?? draftPolyPtsRef.current;
    if (gPts.length < 3 || !p.layerData) return;
    const { roi, matched } = buildFinalizedPolygonRoi(
      p.layerData,
      p.activeLayer,
      p.stackMode,
      p.getVisiblePickList(),
      gPts
    );
    setDraftPolyPts([]);
    cursorWorldRef.current = null;
    setPickedVec(matched.length === 1 ? matched[0] : null);
    p.onRoiSelected(roi, matched);
    p.onRoiToolChange("none");
  };

  useEffect(() => {
    if (p.roiTool !== "polygon") return;
    const onKey = (ev: KeyboardEvent) => {
      const tgt = ev.target as HTMLElement | null;
      if (tgt instanceof HTMLInputElement || tgt instanceof HTMLSelectElement || tgt instanceof HTMLTextAreaElement) return;
      if (ev.key === "Escape") {
        setDraftPolyPts([]);
        cursorWorldRef.current = null;
        p.onRoiToolChange("none");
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
  }, [p.roiTool, p.layerData, p.activeLayer, p.stackMode, p.onRoiSelected, p.onRoiToolChange]);

  const applyPolygonVerticesUpdate = (nextPts: [number, number][]) => {
    if (!p.activeRoi) return;
    const { nextRoi, matched } = buildUpdatedPolygonRoi(p.activeRoi, nextPts, p.getVisiblePickList());
    p.onRoiChange(nextRoi, matched);
  };

  /** 将屏幕像素坐标反投影至当前激活层（或布局模式 Z=0）的水平工作平面。 */
  const unprojectToBuildPlane = (clientX: number, clientY: number): Vector3 | null => {
    const host = p.hostRef.current;
    const cam = p.activeCamRef.current;
    if (!host || !cam) return null;
    const rect = host.getBoundingClientRect();
    ndcVecRef.current.set(
      ((clientX - rect.left) / rect.width) * 2 - 1,
      -((clientY - rect.top) / rect.height) * 2 + 1
    );
    raycasterRef.current.setFromCamera(ndcVecRef.current, cam);
    planeRef.current.constant = -p.getActiveSliceZWorld();
    return raycasterRef.current.ray.intersectPlane(planeRef.current, hitPtRef.current) ? hitPtRef.current : null;
  };

  /** 在捕获阶段拦截布局拖拽、多边形 ROI 落点与矩形框选，防止 OrbitControls 抢占左键。 */
  handleHostPointerDownCaptureRef.current = (e: PointerEvent) => {
    const host = p.hostRef.current;
    const wrap = p.wrapRef.current;
    const domEl = p.rendererRef.current?.domElement;
    if (!host || !wrap || !domEl || (e.target !== domEl && e.target !== host)) return;

    releasedPointerIdRef.current = null;
    const rect = host.getBoundingClientRect();
    const lx = e.clientX - rect.left;
    const ly = e.clientY - rect.top;
    pointerDownPosRef.current = { x: lx, y: ly };
    dragMovedRef.current = false;

    if (e.button === 0 && p.displayMode === "layout" && p.layoutPreview) {
      const hitPt = unprojectToBuildPlane(e.clientX, e.clientY);
      if (hitPt) {
        const getOffset = (partId: number) => {
          const pend = pendingDragsRef.current.get(partId);
          return pend ? { dx: pend.curCx - pend.origCx, dy: pend.curCy - pend.origCy } : { dx: 0, dy: 0 };
        };
        const hitPart = p.layoutPreview.parts.findLast((pt) => {
          const { dx, dy } = getOffset(pt.part_id);
          return pointInLayoutPart(hitPt.x - dx, hitPt.y - dy, pt);
        });
        if (hitPart) {
          p.onLayoutPartSelect?.(hitPart.part_id);
          const isKeepMagics = hitPart.geometry_source === "cli" && hitPart.coordinate_mode !== "override";
          if (p.viewMode === "2d") {
            e.preventDefault();
            e.stopPropagation();
            setLayoutHudNotice("");
            if (!p.allowLayoutDrag) {
              setLayoutHudNotice("只读排布预览：切入左侧「配置」面板后可拖拽调整坐标");
            } else if (isKeepMagics) {
              layoutDragRef.current = {
                partId: hitPart.part_id, startWorldX: hitPt.x, startWorldY: hitPt.y,
                origCx: hitPart.cx_mm, origCy: hitPart.cy_mm, curCx: hitPart.cx_mm, curCy: hitPart.cy_mm, canDrag: false,
              };
            } else {
              const { dx, dy } = getOffset(hitPart.part_id);
              const curCx = round3(hitPart.cx_mm + dx);
              const curCy = round3(hitPart.cy_mm + dy);
              pendingDragsRef.current.delete(hitPart.part_id);
              tryCaptureWrap(wrap, e.pointerId);
              layoutDragRef.current = {
                partId: hitPart.part_id, startWorldX: hitPt.x - dx, startWorldY: hitPt.y - dy,
                origCx: hitPart.cx_mm, origCy: hitPart.cy_mm, curCx, curCy, canDrag: true,
              };
              lastDragHudKeyRef.current = `${hitPart.part_id}:${curCx}:${curCy}:`;
              setLayoutDragHud({ partId: hitPart.part_id, cx: curCx, cy: curCy, snap: "" });
            }
          }
          return;
        }
        setLayoutHudNotice("");
      }
    }

    if (p.displayMode === "toolpath" && p.roiTool === "polygon" && p.layerData) {
      if (e.button === 2 && draftPolyPtsRef.current.length >= 3) {
        e.preventDefault();
        e.stopPropagation();
        finalizeDraftPolygon();
        return;
      }
      if (e.button === 0) {
        e.preventDefault();
        e.stopPropagation();
        if (e.detail >= 2) return;
        const hitPt = unprojectToBuildPlane(e.clientX, e.clientY);
        if (!hitPt) return;
        const curPts = draftPolyPtsRef.current;
        const cam = p.activeCamRef.current;
        if (curPts.length >= 3 && cam) {
          const p0 = new Vector3(curPts[0][0], curPts[0][1], p.getActiveSliceZWorld()).project(cam);
          if (Math.hypot(lx - (p0.x * 0.5 + 0.5) * rect.width, ly - (-p0.y * 0.5 + 0.5) * rect.height) <= 13) {
            finalizeDraftPolygon(curPts);
            return;
          }
        }
        if (curPts.length > 0 && Math.hypot(hitPt.x - curPts[curPts.length - 1][0], hitPt.y - curPts[curPts.length - 1][1]) < 1e-3) return;
        setDraftPolyPts([...curPts, [hitPt.x, hitPt.y]]);
        return;
      }
    }

    if (
      e.button === 0 &&
      p.displayMode === "toolpath" &&
      (p.roiTool === "rect" || (e.shiftKey && p.viewMode === "2d" && p.roiTool === "none"))
    ) {
      e.preventDefault();
      e.stopPropagation();
      tryCaptureWrap(wrap, e.pointerId);
      marqueeStartRef.current = { x: lx, y: ly };
      setMarquee({ x1: lx, y1: ly, x2: lx, y2: ly });
    }
  };

  const handlePointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const host = p.hostRef.current;
    if (!host) return;
    if (e.pointerType === "mouse" && e.buttons === 0 && capturedPointerIdRef.current === null) {
      pointerDownPosRef.current = null;
      if (layoutDragRef.current && !layoutDragRef.current.canDrag) layoutDragRef.current = null;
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
    if (vDrag && hitPt && p.activeRoi?.polygon_xy_mm) {
      if (Math.hypot(e.clientX - vDrag.startClientX, e.clientY - vDrag.startClientY) > 3) vDrag.moved = true;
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
        const nextPts: [number, number][] = p.activeRoi.polygon_xy_mm.map((pt, i) =>
          i === vDrag.idx ? [vDrag.curX, vDrag.curY] : pt
        );
        vDrag.pendingPts = nextPts;
        const el = p.roiVertexRefs.current.get(vDrag.idx);
        const cam = p.activeCamRef.current;
        if (el && cam) {
          const pv = p.projVecRef.current
            .set(vDrag.curX + vDrag.cx, vDrag.curY + vDrag.cy, p.getActiveSliceZWorld())
            .project(cam);
          if (Number.isFinite(pv.z) && pv.z >= -1 && pv.z <= 1) {
            const sx = (pv.x * 0.5 + 0.5) * rect.width;
            const sy = (-pv.y * 0.5 + 0.5) * rect.height;
            el.style.transform = `translate(${sx.toFixed(1)}px, ${sy.toFixed(1)}px) translate(-50%, -50%)`;
          }
        }
        p.scheduleRoiOverlayUpdate(nextPts);
      }
      return;
    }
    if (!hitPt) return;

    if (p.displayMode === "toolpath" && p.roiTool === "polygon") {
      cursorWorldRef.current = [hitPt.x, hitPt.y];
      p.scheduleRoiOverlayUpdate();
    }
    const nextCursor = `XY: ${hitPt.x.toFixed(2)}, ${hitPt.y.toFixed(2)} mm`;
    if (p.cursorTextRef.current && lastCursorTextRef.current !== nextCursor) {
      lastCursorTextRef.current = nextCursor;
      p.cursorTextRef.current.textContent = nextCursor;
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
      drag.curCx = round3(nextCx);
      drag.curCy = round3(nextCy);
      const partGrp = p.layoutPartGroupsRef.current.get(drag.partId);
      if (partGrp) {
        partGrp.position.set(drag.curCx - drag.origCx, drag.curCy - drag.origCy, 0);
        p.scheduleRender(1);
      }
      const hudKey = `${drag.partId}:${drag.curCx}:${drag.curCy}:${snapLabel}`;
      if (lastDragHudKeyRef.current !== hudKey) {
        lastDragHudKeyRef.current = hudKey;
        setLayoutDragHud({ partId: drag.partId, cx: drag.curCx, cy: drag.curCy, snap: snapLabel });
      }
    } else if (drag && !drag.canDrag && dragMovedRef.current) {
      setLayoutHudNotice("当前保持原始切片坐标，请先在定位方式中切换为「自定义基板坐标」");
    }
  };

  const handlePointerUp = (e: React.PointerEvent<HTMLDivElement>) => {
    const host = p.hostRef.current;
    const vDrag = vertexDragRef.current;
    if (vDrag) {
      vertexDragRef.current = null;
      setDraggingVertexIdx(null);
      if (p.controlsRef.current) p.controlsRef.current.enabled = true;
      releaseCapture(e.currentTarget, e.pointerId, true);
      if (vDrag.moved && vDrag.pendingPts) applyPolygonVerticesUpdate(vDrag.pendingPts);
      else if (!vDrag.moved) p.onSelectRoiVertex(vDrag.idx);
      return;
    }
    const mStart = marqueeStartRef.current;
    const drag = layoutDragRef.current;
    layoutDragRef.current = null;
    marqueeStartRef.current = null;
    pointerDownPosRef.current = null;
    if (p.controlsRef.current) p.controlsRef.current.enabled = true;
    releaseCapture(e.currentTarget, e.pointerId, true);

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
        if (hasOffset || dragMovedRef.current) p.onLayoutPartMove?.(drag.partId, drag.curCx, drag.curCy);
      }
      return;
    }
    if (!mStart) return;
    setMarquee(null);
    if (!host) return;
    const rect = host.getBoundingClientRect();
    if (Math.abs(e.clientX - rect.left - mStart.x) < 6 || Math.abs(e.clientY - rect.top - mStart.y) < 6) return;

    const pA = unprojectToBuildPlane(rect.left + mStart.x, rect.top + mStart.y);
    const pB = unprojectToBuildPlane(e.clientX, e.clientY);
    if (!pA || !pB || !p.layerData) return;

    const { roi, matched } = buildRectRoiFromDrag(
      p.layerData,
      p.activeLayer,
      p.stackMode,
      p.getVisiblePickList(),
      pA.x,
      pA.y,
      pB.x,
      pB.y
    );
    setPickedVec(matched.length === 1 ? matched[0] : null);
    p.onRoiSelected(roi, matched);
    p.onRoiToolChange("none");
  };

  const abortActiveInteraction = (el: HTMLDivElement, pointerId?: number) => {
    const activeDrag = layoutDragRef.current;
    if (activeDrag?.canDrag) {
      const partGrp = p.layoutPartGroupsRef.current.get(activeDrag.partId);
      if (partGrp) {
        partGrp.position.set(0, 0, 0);
        p.scheduleRender(1);
      }
      pendingDragsRef.current.delete(activeDrag.partId);
    }
    lastDragHudKeyRef.current = "";
    releaseCapture(el, pointerId, false);
    pointerDownPosRef.current = null;
    dragMovedRef.current = false;
    marqueeStartRef.current = null;
    layoutDragRef.current = null;
    vertexDragRef.current = null;
    setDraggingVertexIdx(null);
    setLayoutDragHud(null);
    if (p.controlsRef.current) p.controlsRef.current.enabled = true;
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
    if (p.displayMode === "layout" || p.roiTool === "polygon") return;
    const host = p.hostRef.current;
    const cam = p.activeCamRef.current;
    const list = p.getVisiblePickList();
    if (!host || !cam || list.length === 0) return;

    const rect = host.getBoundingClientRect();
    const best = pickNearestVectorEntry(
      list,
      cam,
      rect.width,
      rect.height,
      e.clientX - rect.left,
      e.clientY - rect.top,
      p.getEffectiveZScale()
    );

    if (best) {
      if (e.shiftKey) {
        const existing = p.selectedVecKeys
          .map((k) => p.pickedInfoMapRef.current.get(k))
          .filter((v): v is PickedVectorInfo =>
            Boolean(v && v.part_id === best!.info.part_id && v.layer_num === best!.info.layer_num && (p.showSpots || !v.is_spot))
          );
        const bKey = vectorKeyOf(best.info);
        const next = existing.some((v) => vectorKeyOf(v) === bKey)
          ? existing.filter((v) => vectorKeyOf(v) !== bKey)
          : [...existing, best.info];
        setPickedVec(next.length === 1 ? next[0] : null);
        p.onSelectionChange(next, next.length === 1 ? next[0] : null);
      } else {
        setPickedVec(best.info);
        p.onSelectionChange([best.info], best.info);
      }
    } else if (!e.shiftKey) {
      setPickedVec(null);
      p.onSelectionChange([], null);
    }
  };

  const handleVertexPointerDown = (idx: number, e: React.PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    const pts = p.activeRoi?.polygon_xy_mm;
    const ld = p.layerData;
    if (!pts || !pts[idx] || !ld || !p.wrapRef.current) return;
    const sl =
      ld.slices.find((s) => s.part_id === p.activeRoi!.part_id && s.layer_num === p.activeLayer) ||
      ld.slices.find((s) => s.part_id === p.activeRoi!.part_id);
    tryCaptureWrap(p.wrapRef.current, e.pointerId);
    vertexDragRef.current = {
      idx, startClientX: e.clientX, startClientY: e.clientY,
      origX: pts[idx][0], origY: pts[idx][1], curX: pts[idx][0], curY: pts[idx][1],
      moved: false, cx: sl?.cx_mm || 0, cy: sl?.cy_mm || 0, pendingPts: null,
    };
    setDraggingVertexIdx(idx);
  };

  const handleCommitVertexCoord = (idx: number, x: number, y: number) => {
    const pts = p.activeRoi?.polygon_xy_mm;
    if (pts) applyPolygonVerticesUpdate(pts.map((pt, i) => (i === idx ? [x, y] : pt)));
  };

  const handleInsertVertexAfter = (idx: number) => {
    const pts = p.activeRoi?.polygon_xy_mm;
    if (!pts) return;
    applyPolygonVerticesUpdate(insertPolygonMidpointAfter(pts, idx));
    p.onSelectRoiVertex(idx + 1);
  };

  const handleDeleteVertex = (idx: number) => {
    const pts = p.activeRoi?.polygon_xy_mm;
    if (!pts) return;
    const next = deletePolygonVertexAt(pts, idx);
    if (!next) return;
    applyPolygonVerticesUpdate(next);
    p.onSelectRoiVertex(null);
  };

  return {
    pickedVec, setPickedVec, marquee, draftPolyPts, setDraftPolyPts, draftPolyPtsRef, cursorWorldRef,
    draggingVertexIdx, vertexDragRef, layoutDragRef, pendingDragsRef, layoutHudNotice, layoutDragHud,
    handleHostPointerDownCaptureRef, finalizeDraftPolygon, handlePointerMove, handlePointerUp,
    handlePointerCancel, handleLostPointerCapture, handleClick, handleVertexPointerDown,
    handleCommitVertexCoord, handleInsertVertexAfter, handleDeleteVertex,
  };
}
