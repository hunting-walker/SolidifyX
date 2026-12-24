/**
 * 2D/3D 视口主场景构建器（基板排布预览 + 分层刀路轨迹）。
 *
 * 设计要点：
 *  - 布局模式：将外轮廓与内孔转为 `ShapeGeometry` 填充（对退化自相交轮廓用 `try/catch` 兜底仅保留边线）；
 *  - 刀路模式：分离下层半透明参考线材质 `lowerLinesMat` 以便滑块实时调透明度；
 *  - 顶层轨迹按绘制顺序记录 `timeline` 顶点前缀计数，供播放条直接驱动 `setDrawRange`。
 */
import * as THREE from "three";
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

export interface BuildSceneResult {
  topLinesObj: THREE.LineSegments | null;
  topSpotsObj: THREE.Points | null;
  topJumpsObj: THREE.LineSegments | null;
  topArrowsObj: THREE.Mesh | null;
  lowerLinesMat: THREE.LineBasicMaterial | null;
  pickList: TopPickEntry[];
  timeline: PlaybackStep[];
  bounds: RawBounds;
}

/** 生成单条轨迹在视口选择集合中的全局唯一键 `part_id:layer_num:vec_id`。 */
export function vectorKeyOf(v: PickedVectorInfo): string {
  return `${v.part_id}:${v.layer_num}:${v.vec_id}`;
}

export function buildToolpathOrLayoutScene(params: {
  worldGroup: THREE.Group;
  displayMode: "toolpath" | "layout";
  layoutPreview: LayoutPreviewResponse | null;
  selectedLayoutPartId?: number | null;
  layoutPartGroups: Map<number, THREE.Group>;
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
  spotTex: THREE.CanvasTexture | null;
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
  let topLinesObj: THREE.LineSegments | null = null;
  let topSpotsObj: THREE.Points | null = null;
  let topJumpsObj: THREE.LineSegments | null = null;
  let topArrowsObj: THREE.Mesh | null = null;
  let lowerLinesMat: THREE.LineBasicMaterial | null = null;

  let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity, minZ = Infinity, maxZ = -Infinity;
  const expandBox = (x: number, y: number, z: number) => {
    if (x < minX) minX = x;
    if (x > maxX) maxX = x;
    if (y < minY) minY = y;
    if (y > maxY) maxY = y;
    if (z < minZ) minZ = z;
    if (z > maxZ) maxZ = z;
  };

  if (displayMode === "layout" && layoutPreview) {
    layoutPartGroups.clear();
    for (const pt of layoutPreview.parts) {
      const isSelected = selectedLayoutPartId === pt.part_id;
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
        try {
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
        } catch {
          /* skip degenerate polygon fill */
        }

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
    const lowerLinePos: number[] = [];
    const lowerLineCol: number[] = [];
    const topLinePos: number[] = [];
    const topLineCol: number[] = [];
    const topSpotPos: number[] = [];
    const topSpotCol: number[] = [];
    const jumpPos: number[] = [];
    const arrowPos: number[] = [];

    const isTopSlice = (lyr: number) => (stackMode === "range" ? true : lyr === activeLayer);
    // 超过 8000 条顶层矢量时按步长抽稀方向箭头三角形，防止大件帧率骤降
    const totalTopEst = slices.reduce((acc, sl) => acc + (isTopSlice(sl.layer_num) ? sl.count : 0), 0);
    const MAX_ARROWS = 8000;
    const arrowStride = totalTopEst > MAX_ARROWS ? Math.ceil(totalTopEst / MAX_ARROWS) : 1;
    let arrowSeq = 0;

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

        if (!visibleZones[zone]) continue;
        if (!topFlag && sl.source === "csv" && lowerContourOnly && zone !== "contour" && zone !== "support") {
          continue;
        }

        expandBox(gx1, gy1, sl.z_mm);
        expandBox(gx2, gy2, sl.z_mm);

        let [r, g, b] = colorForVector(
          colorMode,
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
          if (!isSpot || showSpots) {
            pickList.push({ gx1, gy1, gx2, gy2, gz: sl.z_mm, info });
            pickedInfoMap.set(vectorKeyOf(info), info);
          }

          if (showJumps && hasPrev) {
            if (Math.hypot(gx1 - prevEx, gy1 - prevEy) > 1e-3) {
              jumpPos.push(prevEx, prevEy, sl.z_mm, gx1, gy1, sl.z_mm);
            }
          }
          prevEx = gx2;
          prevEy = gy2;
          hasPrev = true;

          if (isSpot) {
            if (showSpots) {
              topSpotPos.push(gx1, gy1, sl.z_mm);
              topSpotCol.push(r, g, b);
            }
          } else {
            topLinePos.push(gx1, gy1, sl.z_mm, gx2, gy2, sl.z_mm);
            if (showArrows) {
              const sr = r * 0.52;
              const sg = g * 0.52;
              const sb = b * 0.52;
              const er = Math.min(1, r * 1.18 + 0.14);
              const eg = Math.min(1, g * 1.18 + 0.14);
              const eb = Math.min(1, b * 1.18 + 0.14);
              topLineCol.push(sr, sg, sb, er, eg, eb);

              const dx = gx2 - gx1;
              const dy = gy2 - gy1;
              const l = Math.hypot(dx, dy);
              if (l > 0.03 && arrowSeq++ % arrowStride === 0) {
                const ux = dx / l;
                const uy = dy / l;
                const px = -uy;
                const py = ux;
                const headLen = Math.min(0.32, Math.max(0.06, l * 0.22));
                const headHalfW = Math.min(0.11, headLen * 0.4);
                const az = sl.z_mm + 0.004;
                const tx = gx1 + dx * 0.66;
                const ty = gy1 + dy * 0.66;
                const bx = tx - ux * headLen;
                const by = ty - uy * headLen;
                arrowPos.push(
                  tx,
                  ty,
                  az,
                  bx + px * headHalfW,
                  by + py * headHalfW,
                  az,
                  bx - px * headHalfW,
                  by - py * headHalfW,
                  az
                );
              }
            } else {
              topLineCol.push(r, g, b, r, g, b);
            }
          }

          timeline.push({
            lineVerts: topLinePos.length / 3,
            spotVerts: topSpotPos.length / 3,
            jumpVerts: jumpPos.length / 3,
            arrowVerts: arrowPos.length / 3,
            pickCount: pickList.length,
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
      lowerLinesMat = new THREE.LineBasicMaterial({
        vertexColors: true,
        transparent: true,
        opacity: lowerOpacity,
      });
      worldGroup.add(new THREE.LineSegments(lg, lowerLinesMat));
    }

    if (jumpPos.length > 0) {
      const jg = new THREE.BufferGeometry();
      jg.setAttribute("position", new THREE.Float32BufferAttribute(jumpPos, 3));
      topJumpsObj = new THREE.LineSegments(
        jg,
        new THREE.LineBasicMaterial({ color: 0xf43f5e, transparent: true, opacity: 0.38 })
      );
      worldGroup.add(topJumpsObj);
    }

    if (topLinePos.length > 0) {
      const tg = new THREE.BufferGeometry();
      tg.setAttribute("position", new THREE.Float32BufferAttribute(topLinePos, 3));
      tg.setAttribute("color", new THREE.Float32BufferAttribute(topLineCol, 3));
      topLinesObj = new THREE.LineSegments(tg, new THREE.LineBasicMaterial({ vertexColors: true }));
      worldGroup.add(topLinesObj);
    }

    if (arrowPos.length > 0) {
      const ag = new THREE.BufferGeometry();
      ag.setAttribute("position", new THREE.Float32BufferAttribute(arrowPos, 3));
      topArrowsObj = new THREE.Mesh(
        ag,
        new THREE.MeshBasicMaterial({
          color: 0xfef08a,
          transparent: true,
          opacity: 0.92,
          side: THREE.DoubleSide,
          depthWrite: false,
        })
      );
      topArrowsObj.renderOrder = 2;
      worldGroup.add(topArrowsObj);
    }

    if (topSpotPos.length > 0) {
      const sg = new THREE.BufferGeometry();
      sg.setAttribute("position", new THREE.Float32BufferAttribute(topSpotPos, 3));
      sg.setAttribute("color", new THREE.Float32BufferAttribute(topSpotCol, 3));
      topSpotsObj = new THREE.Points(
        sg,
        new THREE.PointsMaterial({
          size: 5.5,
          sizeAttenuation: false,
          vertexColors: true,
          map: spotTex,
          transparent: true,
          alphaTest: 0.1,
        })
      );
      worldGroup.add(topSpotsObj);
    }
  }

  return {
    topLinesObj,
    topSpotsObj,
    topJumpsObj,
    topArrowsObj,
    lowerLinesMat,
    pickList,
    timeline,
    bounds: Number.isFinite(minX)
      ? { valid: true, minX, maxX, minY, maxY, minZ, maxZ }
      : { valid: false, minX: 0, maxX: 0, minY: 0, maxY: 0, minZ: 0, maxZ: 0 },
  };
}
