/**
 * ROI 交互几何与切片归属纯辅助函数模块。
 *
 * 将矩形框选/多点折线闭合时的目标零件判定、局部坐标归一化、轨迹命中筛选与顶点增删改逻辑
 * 从 `useViewportInteractions` 中剥离，保持交互 Hook 精简清晰。
 */
import { Vector3, type Camera } from "three";
import type { LayerQueryResponse, PickedVectorInfo, RoiBoxLocal, StackMode } from "../../types";
import { distToSegmentSq2D } from "../threeHelpers";
import type { TopPickEntry } from "./buildToolpathScene";
import { computePolygonBounds, round3, vectorMatchesRoiLocal } from "./roiGeometry";

/** 根据候选命中分布（或框选中心最近邻）确定 ROI 归属的零件与切片。 */
export function resolveRoiTargetSlice(
  layerData: LayerQueryResponse,
  activeLayer: number,
  gXmin: number,
  gXmax: number,
  gYmin: number,
  gYmax: number,
  hitEntries: TopPickEntry[]
) {
  let targetPartId = layerData.slices[0]?.part_id || 1;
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
    for (const sl of layerData.slices) {
      const d = Math.hypot(sl.cx_mm - boxCx, sl.cy_mm - boxCy);
      if (d < bestDist) {
        bestDist = d;
        targetPartId = sl.part_id;
      }
    }
  }
  const targetSlice =
    layerData.slices.find((s) => s.part_id === targetPartId && s.layer_num === activeLayer) ||
    layerData.slices.find((s) => s.part_id === targetPartId);
  return { targetPartId, targetSlice };
}

/** 按中点命中模式筛选指定零件与层内落入 ROI 的可见轨迹。 */
export function matchVectorsInRoi(visiblePickList: TopPickEntry[], roi: RoiBoxLocal): PickedVectorInfo[] {
  return visiblePickList
    .filter((it) => {
      if (it.info.layer_num !== roi.layer_num) return false;
      if (it.info.part_id !== roi.part_id) return false;
      return vectorMatchesRoiLocal(it.info, roi, "midpoint");
    })
    .map((it) => it.info);
}

/** 将全局坐标闭合多边形转换为归属零件局部坐标 `RoiBoxLocal` 并返回命中轨迹列表。 */
export function buildFinalizedPolygonRoi(
  layerData: LayerQueryResponse,
  activeLayer: number,
  stackMode: StackMode,
  visiblePickList: TopPickEntry[],
  gPts: [number, number][]
): { roi: RoiBoxLocal; matched: PickedVectorInfo[] } {
  const gXs = gPts.map((pt) => pt[0]);
  const gYs = gPts.map((pt) => pt[1]);
  const gXmin = Math.min(...gXs);
  const gXmax = Math.max(...gXs);
  const gYmin = Math.min(...gYs);
  const gYmax = Math.max(...gYs);
  const roughCandidates = visiblePickList.filter((it) => {
    if (stackMode !== "range" && it.info.layer_num !== activeLayer) return false;
    const mx = (it.gx1 + it.gx2) * 0.5;
    const my = (it.gy1 + it.gy2) * 0.5;
    return mx >= gXmin && mx <= gXmax && my >= gYmin && my <= gYmax;
  });
  const { targetPartId, targetSlice } = resolveRoiTargetSlice(
    layerData,
    activeLayer,
    gXmin,
    gXmax,
    gYmin,
    gYmax,
    roughCandidates
  );
  const cx = targetSlice?.cx_mm || 0;
  const cy = targetSlice?.cy_mm || 0;
  const localPts: [number, number][] = gPts.map(([gx, gy]) => [round3(gx - cx), round3(gy - cy)]);
  const roi: RoiBoxLocal = {
    part_id: targetPartId,
    layer_num: targetSlice?.layer_num ?? activeLayer,
    shape: "polygon",
    polygon_xy_mm: localPts,
    ...computePolygonBounds(localPts),
  };
  return { roi, matched: matchVectorsInRoi(visiblePickList, roi) };
}

/** 将全局对角点拖拽矩形转换为归属零件局部坐标 `RoiBoxLocal` 并返回命中轨迹列表。 */
export function buildRectRoiFromDrag(
  layerData: LayerQueryResponse,
  activeLayer: number,
  stackMode: StackMode,
  visiblePickList: TopPickEntry[],
  ax: number,
  ay: number,
  bx: number,
  by: number
): { roi: RoiBoxLocal; matched: PickedVectorInfo[] } {
  const gXmin = Math.min(ax, bx);
  const gXmax = Math.max(ax, bx);
  const gYmin = Math.min(ay, by);
  const gYmax = Math.max(ay, by);
  const hitEntries = visiblePickList.filter((item) => {
    if (stackMode !== "range" && item.info.layer_num !== activeLayer) return false;
    const mx = (item.gx1 + item.gx2) * 0.5;
    const my = (item.gy1 + item.gy2) * 0.5;
    return mx >= gXmin && mx <= gXmax && my >= gYmin && my <= gYmax;
  });
  const { targetPartId, targetSlice } = resolveRoiTargetSlice(
    layerData,
    activeLayer,
    gXmin,
    gXmax,
    gYmin,
    gYmax,
    hitEntries
  );
  const targetLayerNum = targetSlice?.layer_num ?? activeLayer;
  const cx = targetSlice?.cx_mm || 0;
  const cy = targetSlice?.cy_mm || 0;
  const roi: RoiBoxLocal = {
    part_id: targetPartId,
    layer_num: targetLayerNum,
    shape: "rect",
    xmin_mm: round3(gXmin - cx),
    xmax_mm: round3(gXmax - cx),
    ymin_mm: round3(gYmin - cy),
    ymax_mm: round3(gYmax - cy),
  };
  const matched = hitEntries
    .filter((it) => it.info.part_id === targetPartId && it.info.layer_num === targetLayerNum)
    .map((it) => it.info);
  return { roi, matched };
}

/** 更新多边形 ROI 顶点并重新计算外接框与命中轨迹列表。 */
export function buildUpdatedPolygonRoi(
  activeRoi: RoiBoxLocal,
  nextPts: [number, number][],
  visiblePickList: TopPickEntry[]
): { nextRoi: RoiBoxLocal; matched: PickedVectorInfo[] } {
  const cleanPts: [number, number][] = nextPts.map(([x, y]) => [round3(x), round3(y)]);
  const nextRoi: RoiBoxLocal = {
    ...activeRoi,
    shape: "polygon",
    polygon_xy_mm: cleanPts,
    ...computePolygonBounds(cleanPts),
  };
  return { nextRoi, matched: matchVectorsInRoi(visiblePickList, nextRoi) };
}

/** 在多边形第 `idx` 条边中点插入新顶点。 */
export function insertPolygonMidpointAfter(pts: [number, number][], idx: number): [number, number][] {
  const a = pts[idx];
  const b = pts[(idx + 1) % pts.length];
  const mid: [number, number] = [round3((a[0] + b[0]) * 0.5), round3((a[1] + b[1]) * 0.5)];
  return [...pts.slice(0, idx + 1), mid, ...pts.slice(idx + 1)];
}

/** 删除多边形指定顶点（至少保留 3 个顶点，否则返回 `null`）。 */
export function deletePolygonVertexAt(pts: [number, number][], idx: number): [number, number][] | null {
  if (pts.length <= 3) return null;
  return pts.filter((_, i) => i !== idx);
}

/** 在屏幕像素空间内拾取距离点击位置最近的可见轨迹（默认最大半径 12 px）。 */
export function pickNearestVectorEntry(
  list: TopPickEntry[],
  cam: Camera,
  width: number,
  height: number,
  px: number,
  py: number,
  effZ: number,
  maxDistSq = 144
): TopPickEntry | null {
  let best: TopPickEntry | null = null;
  let bestDist2 = maxDistSq;
  const v1 = new Vector3();
  const v2 = new Vector3();
  for (const item of list) {
    v1.set(item.gx1, item.gy1, item.gz * effZ).project(cam);
    v2.set(item.gx2, item.gy2, item.gz * effZ).project(cam);
    if (v1.z < -1 || v1.z > 1 || v2.z < -1 || v2.z > 1) continue;
    const d2 = distToSegmentSq2D(
      px,
      py,
      (v1.x * 0.5 + 0.5) * width,
      (-v1.y * 0.5 + 0.5) * height,
      (v2.x * 0.5 + 0.5) * width,
      (-v2.y * 0.5 + 0.5) * height
    );
    if (d2 < bestDist2) {
      bestDist2 = d2;
      best = item;
    }
  }
  return best;
}
