/**
 * 2D/3D 视口主场景构建器（基板排布预览 + 分层刀路轨迹）。
 *
 * 设计要点：
 *  - 布局模式：每零件复用 1 个填充材质与 1 个轮廓材质，支持零重建高亮切换；
 *  - 刀路模式：两遍预分配 `Float32Array` 零拷贝上传 WebGL；始终构建点熔/空跳/箭头对象，
 *    切换显隐直接改 `.visible`，切换着色模式仅原地覆写 `color` 属性数组；
 *  - 顶层轨迹按绘制顺序记录 `timeline` 顶点前缀计数，供播放条直接驱动 `setDrawRange`。
 */
import {
  BufferGeometry,
  DoubleSide,
  Float32BufferAttribute,
  Group,
  Line,
  LineBasicMaterial,
  LineLoop,
  LineSegments,
  Mesh,
  MeshBasicMaterial,
  Path,
  Points,
  PointsMaterial,
  Shape,
  ShapeGeometry,
  Vector2,
  Vector3,
  type CanvasTexture,
} from "three";
import type {
  ColorMode,
  LayerQueryResponse,
  LayoutPreviewResponse,
  PickedVectorInfo,
  StackMode,
  ZoneKey,
} from "../../types";
import { colorForVector } from "../threeHelpers";

export interface TopPickEntry {
  info: PickedVectorInfo;
  gx1: number;
  gy1: number;
  gx2: number;
  gy2: number;
  gz: number;
}

export interface PlaybackStep {
  lineVerts: number;
  spotVerts: number;
  jumpVerts: number;
  arrowVerts: number;
  pickCount: number;
  gx2: number;
  gy2: number;
  gz: number;
}

export interface RawBounds {
  valid: boolean;
  minX: number;
  maxX: number;
  minY: number;
  maxY: number;
  minZ: number;
  maxZ: number;
}

export interface LayoutPartStyleHandle {
  fillMats: MeshBasicMaterial[];
  edgeMats: LineBasicMaterial[];
  edgeGroup: Group | null;
  baseColor: number;
}

export interface ColorTargetBuffers {
  /** 每条顶层线段对应 `[sliceIdx, vecIdx]` */
  topLines: Int32Array;
  /** 每个顶层点熔对应 `[sliceIdx, vecIdx]` */
  topSpots: Int32Array;
  /** 每条下层线段对应 `[sliceIdx, vecIdx]` */
  lowerLines: Int32Array;
}

export interface BuildSceneResult {
  topLinesObj: LineSegments | null;
  topSpotsObj: Points | null;
  topJumpsObj: LineSegments | null;
  topArrowsObj: Mesh | null;
  lowerLinesObj: LineSegments | null;
  lowerLinesMat: LineBasicMaterial | null;
  layoutPartStyles: Map<number, LayoutPartStyleHandle>;
  colorTargets: ColorTargetBuffers;
  pickList: TopPickEntry[];
  timeline: PlaybackStep[];
  bounds: RawBounds;
}

/** 生成单条轨迹在视口选择集合中的全局唯一键 `part_id:layer_num:vec_id`。 */
export function vectorKeyOf(v: PickedVectorInfo): string {
  return `${v.part_id}:${v.layer_num}:${v.vec_id}`;
}

/** 零重建快路径：仅原地更新布局零件选中/非选中填充透明度、轮廓高亮色与边线 Z 抬高。 */
export function updateLayoutSelectionMaterials(
  layoutPartStyles: Map<number, LayoutPartStyleHandle>,
  selectedLayoutPartId: number | null | undefined
): void {
  layoutPartStyles.forEach((handle, pid) => {
    const isSelected = selectedLayoutPartId === pid;
    const fillOpacity = isSelected ? 0.42 : 0.26;
    const edgeHex = isSelected ? 0xf59e0b : handle.baseColor;
    for (const fm of handle.fillMats) {
      fm.opacity = fillOpacity;
    }
    for (const em of handle.edgeMats) {
      em.color.setHex(edgeHex);
    }
    if (handle.edgeGroup) {
      handle.edgeGroup.position.z = isSelected ? 0.03 : 0;
    }
  });
}

function writeRgbPair(
  colArr: Float32Array,
  vertOffset: number,
  r: number,
  g: number,
  b: number,
  gradient: boolean
): void {
  const cOff = vertOffset * 3;
  if (gradient) {
    colArr[cOff] = r * 0.52;
    colArr[cOff + 1] = g * 0.52;
    colArr[cOff + 2] = b * 0.52;
    colArr[cOff + 3] = Math.min(1, r * 1.18 + 0.14);
    colArr[cOff + 4] = Math.min(1, g * 1.18 + 0.14);
    colArr[cOff + 5] = Math.min(1, b * 1.18 + 0.14);
  } else {
    colArr[cOff] = r;
    colArr[cOff + 1] = g;
    colArr[cOff + 2] = b;
    colArr[cOff + 3] = r;
    colArr[cOff + 4] = g;
    colArr[cOff + 5] = b;
  }
}

/** 零重建快路径：按新 `colorMode` 或 `showArrows` 原地覆写顶层/下层顶点颜色缓冲区。 */
export function recolorToolpathScene(
  targets: {
    topLinesObj: LineSegments | null;
    topSpotsObj: Points | null;
    lowerLinesObj: LineSegments | null;
    colorTargets: ColorTargetBuffers;
  },
  layerData: LayerQueryResponse | null,
  colorMode: ColorMode,
  showArrows: boolean
): void {
  if (!layerData || layerData.slices.length === 0) return;
  const { slices, zone_labels, stats } = layerData;
  const { topLines, topSpots, lowerLines } = targets.colorTargets;

  if (targets.topLinesObj && topLines.length > 0) {
    const colAttr = targets.topLinesObj.geometry.getAttribute("color") as Float32BufferAttribute | undefined;
    if (colAttr) {
      const colArr = colAttr.array as Float32Array;
      const n = topLines.length / 2;
      for (let k = 0; k < n; k++) {
        const sIdx = topLines[k * 2];
        const i = topLines[k * 2 + 1];
        const sl = slices[sIdx];
        if (!sl) continue;
        const cBase = i * 4;
        const mBase = i * 6;
        const flag = sl.flags ? sl.flags[i] : 1;
        let r: number, g: number, b: number;
        if ((flag & 1) === 0) {
          r = 0.34;
          g = 0.38;
          b = 0.44;
        } else {
          const zone = zone_labels[sl.meta[mBase + 2]] || "core";
          [r, g, b] = colorForVector(
            colorMode, zone, sl.params[cBase], sl.params[cBase + 1], false,
            sl.meta[mBase + 1], sl.count, stats.power_range, stats.speed_range, stats.dwell_range
          );
        }
        writeRgbPair(colArr, k * 2, r, g, b, showArrows);
      }
      colAttr.needsUpdate = true;
    }
  }

  if (targets.topSpotsObj && topSpots.length > 0) {
    const colAttr = targets.topSpotsObj.geometry.getAttribute("color") as Float32BufferAttribute | undefined;
    if (colAttr) {
      const colArr = colAttr.array as Float32Array;
      const n = topSpots.length / 2;
      for (let k = 0; k < n; k++) {
        const sIdx = topSpots[k * 2];
        const i = topSpots[k * 2 + 1];
        const sl = slices[sIdx];
        if (!sl) continue;
        const cBase = i * 4;
        const mBase = i * 6;
        const flag = sl.flags ? sl.flags[i] : 1;
        let r: number, g: number, b: number;
        if ((flag & 1) === 0) {
          r = 0.34;
          g = 0.38;
          b = 0.44;
        } else {
          const zone = zone_labels[sl.meta[mBase + 2]] || "core";
          [r, g, b] = colorForVector(
            colorMode, zone, sl.params[cBase], sl.params[cBase + 1], true,
            sl.meta[mBase + 1], sl.count, stats.power_range, stats.speed_range, stats.dwell_range
          );
        }
        const cOff = k * 3;
        colArr[cOff] = r;
        colArr[cOff + 1] = g;
        colArr[cOff + 2] = b;
      }
      colAttr.needsUpdate = true;
    }
  }

  if (targets.lowerLinesObj && lowerLines.length > 0) {
    const colAttr = targets.lowerLinesObj.geometry.getAttribute("color") as Float32BufferAttribute | undefined;
    if (colAttr) {
      const colArr = colAttr.array as Float32Array;
      const n = lowerLines.length / 2;
      for (let k = 0; k < n; k++) {
        const sIdx = lowerLines[k * 2];
        const i = lowerLines[k * 2 + 1];
        const sl = slices[sIdx];
        if (!sl) continue;
        const cBase = i * 4;
        const mBase = i * 6;
        const flag = sl.flags ? sl.flags[i] : 1;
        let r: number, g: number, b: number;
        if ((flag & 1) === 0) {
          r = 0.34;
          g = 0.38;
          b = 0.44;
        } else {
          const zone = zone_labels[sl.meta[mBase + 2]] || "core";
          [r, g, b] = colorForVector(
            colorMode, zone, sl.params[cBase], sl.params[cBase + 1], false,
            sl.meta[mBase + 1], sl.count, stats.power_range, stats.speed_range, stats.dwell_range
          );
        }
        writeRgbPair(colArr, k * 2, r * 0.52 + 0.22, g * 0.52 + 0.24, b * 0.52 + 0.28, false);
      }
      colAttr.needsUpdate = true;
    }
  }
}

export function buildToolpathOrLayoutScene(params: {
  worldGroup: Group;
  displayMode: "toolpath" | "layout";
  layoutPreview: LayoutPreviewResponse | null;
  selectedLayoutPartId?: number | null;
  layoutPartGroups: Map<number, Group>;
  activeDrag?: {
    partId: number;
    origCx: number;
    origCy: number;
    curCx: number;
    curCy: number;
    canDrag: boolean;
  } | null;
  pendingDrags?: Map<number, { origCx: number; origCy: number; curCx: number; curCy: number }> | null;
  layerData: LayerQueryResponse | null;
  stackMode: StackMode;
  activeLayer: number;
  lowerOpacity: number;
  lowerContourOnly: boolean;
  colorMode: ColorMode;
  visibleZones: Record<ZoneKey, boolean>;
  showSpots: boolean;
  showJumps: boolean;
  showArrows: boolean;
  spotTex: CanvasTexture | null;
  pickedInfoMap: Map<string, PickedVectorInfo>;
}): BuildSceneResult {
  const {
    worldGroup,
    displayMode,
    layoutPreview,
    selectedLayoutPartId,
    layoutPartGroups,
    activeDrag,
    pendingDrags,
    layerData,
    stackMode,
    activeLayer,
    lowerOpacity,
    lowerContourOnly,
    colorMode,
    visibleZones,
    showSpots,
    showJumps,
    showArrows,
    spotTex,
    pickedInfoMap,
  } = params;

  const pickList: TopPickEntry[] = [];
  const timeline: PlaybackStep[] = [];
  const layoutPartStyles = new Map<number, LayoutPartStyleHandle>();
  let topLinesObj: LineSegments | null = null;
  let topSpotsObj: Points | null = null;
  let topJumpsObj: LineSegments | null = null;
  let topArrowsObj: Mesh | null = null;
  let lowerLinesObj: LineSegments | null = null;
  let lowerLinesMat: LineBasicMaterial | null = null;
  let colorTargets: ColorTargetBuffers = {
    topLines: new Int32Array(0),
    topSpots: new Int32Array(0),
    lowerLines: new Int32Array(0),
  };

  let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity, minZ = Infinity, maxZ = -Infinity;
  const expandBox = (x: number, y: number, z: number) => {
    if (x < minX) minX = x;
    if (x > maxX) maxX = x;
    if (y < minY) minY = y;
    if (y > maxY) maxY = y;
    if (z < minZ) minZ = z;
    if (z > maxZ) maxZ = z;
  };

  layoutPartGroups.clear();
  if (displayMode === "layout" && layoutPreview) {
    for (const pt of layoutPreview.parts) {
      const isSelected = selectedLayoutPartId === pt.part_id;
      const baseColor =
        pt.status === "collision" || pt.status === "out_of_bounds"
          ? 0xef4444
          : pt.status === "xy_only"
            ? 0xf59e0b
            : 0x22d3ee;
      const fillMat = new MeshBasicMaterial({
        color: baseColor,
        transparent: true,
        opacity: isSelected ? 0.42 : 0.26,
        side: DoubleSide,
      });
      const edgeMat = new LineBasicMaterial({ color: isSelected ? 0xf59e0b : baseColor });
      const edgeZ = 0.08;
      const partGrp = new Group();
      const edgeGroup = new Group();
      edgeGroup.position.z = isSelected ? 0.03 : 0;
      let usedFill = false;
      let usedEdge = false;

      for (const poly of pt.polygons) {
        if (poly.exterior.length < 3) continue;
        const shape = new Shape(poly.exterior.map(([x, y]) => new Vector2(x, y)));
        for (const hole of poly.holes) {
          if (hole.length >= 3) {
            shape.holes.push(new Path(hole.map(([x, y]) => new Vector2(x, y))));
          }
        }
        try {
          const geom = new ShapeGeometry(shape);
          const mesh = new Mesh(geom, fillMat);
          mesh.position.z = 0.04;
          partGrp.add(mesh);
          usedFill = true;
        } catch {
          /* skip degenerate polygon fill */
        }

        const edgePts = poly.exterior.map(([x, y]) => new Vector3(x, y, edgeZ));
        poly.exterior.forEach(([x, y]) => expandBox(x, y, 0));
        edgeGroup.add(new Line(new BufferGeometry().setFromPoints(edgePts), edgeMat));
        usedEdge = true;
        for (const hole of poly.holes) {
          if (hole.length < 3) continue;
          const holePts = hole.map(([x, y]) => new Vector3(x, y, edgeZ));
          edgeGroup.add(new LineLoop(new BufferGeometry().setFromPoints(holePts), edgeMat));
        }
      }
      if (usedEdge) partGrp.add(edgeGroup);
      if (!usedFill) fillMat.dispose();
      if (!usedEdge) edgeMat.dispose();
      layoutPartStyles.set(pt.part_id, {
        fillMats: usedFill ? [fillMat] : [],
        edgeMats: usedEdge ? [edgeMat] : [],
        edgeGroup: usedEdge ? edgeGroup : null,
        baseColor,
      });

      const pend = pendingDrags?.get(pt.part_id);
      if (activeDrag && activeDrag.canDrag && activeDrag.partId === pt.part_id) {
        partGrp.position.set(activeDrag.curCx - activeDrag.origCx, activeDrag.curCy - activeDrag.origCy, 0);
      } else if (pend) {
        partGrp.position.set(pend.curCx - pend.origCx, pend.curCy - pend.origCy, 0);
      }
      layoutPartGroups.set(pt.part_id, partGrp);
      worldGroup.add(partGrp);
    }
  } else if (layerData && layerData.slices.length > 0) {
    const { slices, zone_labels, stats } = layerData;
    const isTopSlice = (lyr: number) => (stackMode === "range" ? true : lyr === activeLayer);

    // 超过 8000 条顶层矢量时按步长抽稀方向箭头三角形，防止大件帧率骤降
    const totalTopEst = slices.reduce((acc, sl) => acc + (isTopSlice(sl.layer_num) ? sl.count : 0), 0);
    const MAX_ARROWS = 8000;
    const arrowStride = totalTopEst > MAX_ARROWS ? Math.ceil(totalTopEst / MAX_ARROWS) : 1;

    // Pass 1：精确统计各缓冲区元素数，避免 number[].push 动态扩容拷贝
    let lowerLineCnt = 0;
    let topLineCnt = 0;
    let topSpotCnt = 0;
    let jumpCnt = 0;
    let arrowCnt = 0;
    let arrowSeqCount = 0;

    for (let sIdx = 0; sIdx < slices.length; sIdx++) {
      const sl = slices[sIdx];
      const topFlag = isTopSlice(sl.layer_num);
      const count = sl.count;
      let prevEx = 0;
      let prevEy = 0;
      let hasPrev = false;

      for (let i = 0; i < count; i++) {
        const cBase = i * 4;
        const mBase = i * 6;
        const zone = zone_labels[sl.meta[mBase + 2]] || "core";
        if (!visibleZones[zone]) continue;
        if (!topFlag && sl.source === "csv" && lowerContourOnly && zone !== "contour" && zone !== "support") {
          continue;
        }
        const isSpot = sl.meta[mBase + 3] === 1;
        if (topFlag) {
          const gx1 = sl.coords[cBase] + sl.cx_mm;
          const gy1 = sl.coords[cBase + 1] + sl.cy_mm;
          const gx2 = sl.coords[cBase + 2] + sl.cx_mm;
          const gy2 = sl.coords[cBase + 3] + sl.cy_mm;
          if (hasPrev && Math.hypot(gx1 - prevEx, gy1 - prevEy) > 1e-3) {
            jumpCnt++;
          }
          prevEx = gx2;
          prevEy = gy2;
          hasPrev = true;

          if (isSpot) {
            topSpotCnt++;
          } else {
            topLineCnt++;
            if (Math.hypot(gx2 - gx1, gy2 - gy1) > 0.03 && arrowSeqCount++ % arrowStride === 0) {
              arrowCnt++;
            }
          }
        } else if (!isSpot) {
          lowerLineCnt++;
        }
      }
    }

    const lowerLinePos = new Float32Array(lowerLineCnt * 6);
    const lowerLineCol = new Float32Array(lowerLineCnt * 6);
    const lowerLineTargets = new Int32Array(lowerLineCnt * 2);

    const topLinePos = new Float32Array(topLineCnt * 6);
    const topLineCol = new Float32Array(topLineCnt * 6);
    const topLineTargets = new Int32Array(topLineCnt * 2);

    const topSpotPos = new Float32Array(topSpotCnt * 3);
    const topSpotCol = new Float32Array(topSpotCnt * 3);
    const topSpotTargets = new Int32Array(topSpotCnt * 2);

    const jumpPos = new Float32Array(jumpCnt * 6);
    const arrowPos = new Float32Array(arrowCnt * 9);

    colorTargets = {
      topLines: topLineTargets,
      topSpots: topSpotTargets,
      lowerLines: lowerLineTargets,
    };

    let lowerIdx = 0;
    let topLineIdx = 0;
    let topSpotIdx = 0;
    let jumpIdx = 0;
    let arrowIdx = 0;
    let arrowSeq = 0;

    // Pass 2：按偏移直接填充预分配 TypedArray，零数组扩容
    for (let sIdx = 0; sIdx < slices.length; sIdx++) {
      const sl = slices[sIdx];
      const topFlag = isTopSlice(sl.layer_num);
      const count = sl.count;
      let prevEx = 0;
      let prevEy = 0;
      let hasPrev = false;

      for (let i = 0; i < count; i++) {
        const cBase = i * 4;
        const mBase = i * 6;
        const zCode = sl.meta[mBase + 2];
        const zone = zone_labels[zCode] || "core";
        if (!visibleZones[zone]) continue;
        if (!topFlag && sl.source === "csv" && lowerContourOnly && zone !== "contour" && zone !== "support") {
          continue;
        }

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
        const isSpot = sl.meta[mBase + 3] === 1;
        const islandId = sl.meta[mBase + 4];
        const roundId = sl.meta[mBase + 5];
        const flag = sl.flags ? sl.flags[i] : 1;
        const isEnabled = (flag & 1) !== 0;
        const isRev = (flag & 2) !== 0;

        expandBox(gx1, gy1, sl.z_mm);
        expandBox(gx2, gy2, sl.z_mm);

        let r: number, g: number, b: number;
        if (!isEnabled) {
          r = 0.34;
          g = 0.38;
          b = 0.44;
        } else {
          [r, g, b] = colorForVector(
            colorMode, zone, power, spd, isSpot, execOrder, count,
            stats.power_range, stats.speed_range, stats.dwell_range
          );
        }

        if (topFlag) {
          const lenMm = isSpot ? 0 : Math.hypot(gx2 - gx1, gy2 - gy1);
          const info: PickedVectorInfo = {
            part_id: sl.part_id, layer_num: sl.layer_num, z_mm: sl.z_mm,
            vec_id: vecId, exec_order: execOrder, zone, is_spot: isSpot,
            enabled: isEnabled, reverse_dir: isRev, island_id: islandId, round_id: roundId,
            x1, y1, x2, y2, gx1, gy1, gx2, gy2,
            length_mm: lenMm, power_w: power, speed_or_dwell: spd,
            before_wait_s: bw, after_wait_s: aw,
          };
          pickList.push({ gx1, gy1, gx2, gy2, gz: sl.z_mm, info });
          pickedInfoMap.set(vectorKeyOf(info), info);

          if (hasPrev && Math.hypot(gx1 - prevEx, gy1 - prevEy) > 1e-3) {
            const jOff = jumpIdx * 6;
            jumpPos[jOff] = prevEx;
            jumpPos[jOff + 1] = prevEy;
            jumpPos[jOff + 2] = sl.z_mm;
            jumpPos[jOff + 3] = gx1;
            jumpPos[jOff + 4] = gy1;
            jumpPos[jOff + 5] = sl.z_mm;
            jumpIdx++;
          }
          prevEx = gx2;
          prevEy = gy2;
          hasPrev = true;

          if (isSpot) {
            const pOff = topSpotIdx * 3;
            topSpotPos[pOff] = gx1;
            topSpotPos[pOff + 1] = gy1;
            topSpotPos[pOff + 2] = sl.z_mm;
            topSpotCol[pOff] = r;
            topSpotCol[pOff + 1] = g;
            topSpotCol[pOff + 2] = b;
            topSpotTargets[topSpotIdx * 2] = sIdx;
            topSpotTargets[topSpotIdx * 2 + 1] = i;
            topSpotIdx++;
          } else {
            const lOff = topLineIdx * 6;
            topLinePos[lOff] = gx1;
            topLinePos[lOff + 1] = gy1;
            topLinePos[lOff + 2] = sl.z_mm;
            topLinePos[lOff + 3] = gx2;
            topLinePos[lOff + 4] = gy2;
            topLinePos[lOff + 5] = sl.z_mm;
            writeRgbPair(topLineCol, topLineIdx * 2, r, g, b, showArrows);
            topLineTargets[topLineIdx * 2] = sIdx;
            topLineTargets[topLineIdx * 2 + 1] = i;
            topLineIdx++;

            const dx = gx2 - gx1;
            const dy = gy2 - gy1;
            if (lenMm > 0.03 && arrowSeq++ % arrowStride === 0) {
              const ux = dx / lenMm;
              const uy = dy / lenMm;
              const px = -uy;
              const py = ux;
              const headLen = Math.min(0.32, Math.max(0.06, lenMm * 0.22));
              const headHalfW = Math.min(0.11, headLen * 0.4);
              const az = sl.z_mm + 0.004;
              const tx = gx1 + dx * 0.66;
              const ty = gy1 + dy * 0.66;
              const bx = tx - ux * headLen;
              const by = ty - uy * headLen;
              const aOff = arrowIdx * 9;
              arrowPos[aOff] = tx;
              arrowPos[aOff + 1] = ty;
              arrowPos[aOff + 2] = az;
              arrowPos[aOff + 3] = bx + px * headHalfW;
              arrowPos[aOff + 4] = by + py * headHalfW;
              arrowPos[aOff + 5] = az;
              arrowPos[aOff + 6] = bx - px * headHalfW;
              arrowPos[aOff + 7] = by - py * headHalfW;
              arrowPos[aOff + 8] = az;
              arrowIdx++;
            }
          }

          timeline.push({
            lineVerts: topLineIdx * 2,
            spotVerts: topSpotIdx,
            jumpVerts: jumpIdx * 2,
            arrowVerts: arrowIdx * 3,
            pickCount: pickList.length,
            gx2,
            gy2,
            gz: sl.z_mm,
          });
        } else if (!isSpot) {
          const lOff = lowerIdx * 6;
          lowerLinePos[lOff] = gx1;
          lowerLinePos[lOff + 1] = gy1;
          lowerLinePos[lOff + 2] = sl.z_mm;
          lowerLinePos[lOff + 3] = gx2;
          lowerLinePos[lOff + 4] = gy2;
          lowerLinePos[lOff + 5] = sl.z_mm;
          writeRgbPair(lowerLineCol, lowerIdx * 2, r * 0.52 + 0.22, g * 0.52 + 0.24, b * 0.52 + 0.28, false);
          lowerLineTargets[lowerIdx * 2] = sIdx;
          lowerLineTargets[lowerIdx * 2 + 1] = i;
          lowerIdx++;
        }
      }
    }

    if (lowerLineCnt > 0) {
      const lg = new BufferGeometry();
      lg.setAttribute("position", new Float32BufferAttribute(lowerLinePos, 3));
      lg.setAttribute("color", new Float32BufferAttribute(lowerLineCol, 3));
      lowerLinesMat = new LineBasicMaterial({
        vertexColors: true,
        transparent: true,
        opacity: lowerOpacity,
      });
      lowerLinesObj = new LineSegments(lg, lowerLinesMat);
      worldGroup.add(lowerLinesObj);
    }

    if (jumpCnt > 0) {
      const jg = new BufferGeometry();
      jg.setAttribute("position", new Float32BufferAttribute(jumpPos, 3));
      topJumpsObj = new LineSegments(
        jg,
        new LineBasicMaterial({ color: 0xf43f5e, transparent: true, opacity: 0.38 })
      );
      topJumpsObj.visible = showJumps;
      worldGroup.add(topJumpsObj);
    }

    if (topLineCnt > 0) {
      const tg = new BufferGeometry();
      tg.setAttribute("position", new Float32BufferAttribute(topLinePos, 3));
      tg.setAttribute("color", new Float32BufferAttribute(topLineCol, 3));
      topLinesObj = new LineSegments(tg, new LineBasicMaterial({ vertexColors: true }));
      worldGroup.add(topLinesObj);
    }

    if (arrowCnt > 0) {
      const ag = new BufferGeometry();
      ag.setAttribute("position", new Float32BufferAttribute(arrowPos, 3));
      topArrowsObj = new Mesh(
        ag,
        new MeshBasicMaterial({
          color: 0xfef08a,
          transparent: true,
          opacity: 0.92,
          side: DoubleSide,
          depthWrite: false,
        })
      );
      topArrowsObj.renderOrder = 2;
      topArrowsObj.visible = showArrows;
      worldGroup.add(topArrowsObj);
    }

    if (topSpotCnt > 0) {
      const sg = new BufferGeometry();
      sg.setAttribute("position", new Float32BufferAttribute(topSpotPos, 3));
      sg.setAttribute("color", new Float32BufferAttribute(topSpotCol, 3));
      topSpotsObj = new Points(
        sg,
        new PointsMaterial({
          size: 5.5,
          sizeAttenuation: false,
          vertexColors: true,
          map: spotTex,
          transparent: true,
          alphaTest: 0.1,
        })
      );
      topSpotsObj.visible = showSpots;
      worldGroup.add(topSpotsObj);
    }
  }

  return {
    topLinesObj,
    topSpotsObj,
    topJumpsObj,
    topArrowsObj,
    lowerLinesObj,
    lowerLinesMat,
    layoutPartStyles,
    colorTargets,
    pickList,
    timeline,
    bounds: Number.isFinite(minX)
      ? { valid: true, minX, maxX, minY, maxY, minZ, maxZ }
      : { valid: false, minX: 0, maxX: 0, minY: 0, maxY: 0, minZ: 0, maxZ: 0 },
  };
}
