/**
 * 空间 ROI（矩形 / 多点折线）局部坐标几何运算与 Three.js 叠层构建工具。
 *
 * 约定：所有 `RoiBoxLocal` 与 `PickedVectorInfo` 判定均使用**零件局部平面坐标（mm）**，
 * 仅在构建 Three.js 叠层对象时叠加零件中心偏移 `(cx, cy)` 与当前层高 `z`。
 */
import * as THREE from "three";
import type { PickedVectorInfo, RoiBoxLocal } from "../../types";
import { pointInRing2D } from "../threeHelpers";

/** 坐标四舍五入至微米级（0.001 mm）并消除 JavaScript 负零 `-0`。 */
export function round3(v: number): number {
  const r = Number(v.toFixed(3));
  return Object.is(r, -0) ? 0 : r;
}

/** 计算多边形顶点的轴对齐外接矩形边界（空数组返回默认 `[-2, 2]`）。 */
export function computePolygonBounds(pts: [number, number][]): {
  xmin_mm: number;
  xmax_mm: number;
  ymin_mm: number;
  ymax_mm: number;
} {
  let xmin = Infinity;
  let xmax = -Infinity;
  let ymin = Infinity;
  let ymax = -Infinity;
  for (const [x, y] of pts) {
    if (x < xmin) xmin = x;
    if (x > xmax) xmax = x;
    if (y < ymin) ymin = y;
    if (y > ymax) ymax = y;
  }
  if (!Number.isFinite(xmin)) {
    return { xmin_mm: -2, xmax_mm: 2, ymin_mm: -2, ymax_mm: 2 };
  }
  return {
    xmin_mm: round3(xmin),
    xmax_mm: round3(xmax),
    ymin_mm: round3(ymin),
    ymax_mm: round3(ymax),
  };
}

/** 将矩形 ROI 展开为逆时针 4 顶点闭合多边形环，便于切换为自由折线编辑。 */
export function rectToPolygon(roi: RoiBoxLocal): [number, number][] {
  const xlo = Math.min(roi.xmin_mm, roi.xmax_mm);
  const xhi = Math.max(roi.xmin_mm, roi.xmax_mm);
  const ylo = Math.min(roi.ymin_mm, roi.ymax_mm);
  const yhi = Math.max(roi.ymin_mm, roi.ymax_mm);
  return [
    [round3(xlo), round3(ylo)],
    [round3(xhi), round3(ylo)],
    [round3(xhi), round3(yhi)],
    [round3(xlo), round3(yhi)],
  ];
}

/** 规范化 ROI 边界顺序（保证 `xmin <= xmax`、`ymin <= ymax`）并同步多边形外接框。 */
export function normalizeRoiBounds(roi: RoiBoxLocal): RoiBoxLocal {
  if (roi.shape === "polygon" && roi.polygon_xy_mm && roi.polygon_xy_mm.length >= 3) {
    const cleanPts: [number, number][] = roi.polygon_xy_mm.map(([x, y]) => [round3(x), round3(y)]);
    return {
      ...roi,
      shape: "polygon",
      polygon_xy_mm: cleanPts,
      ...computePolygonBounds(cleanPts),
    };
  }
  return {
    ...roi,
    shape: "rect",
    xmin_mm: round3(Math.min(roi.xmin_mm, roi.xmax_mm)),
    xmax_mm: round3(Math.max(roi.xmin_mm, roi.xmax_mm)),
    ymin_mm: round3(Math.min(roi.ymin_mm, roi.ymax_mm)),
    ymax_mm: round3(Math.max(roi.ymin_mm, roi.ymax_mm)),
  };
}

function orient2D(ax: number, ay: number, bx: number, by: number, cx: number, cy: number): number {
  return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
}

function onSeg(ax: number, ay: number, bx: number, by: number, px: number, py: number): boolean {
  return (
    px >= Math.min(ax, bx) - 1e-6 &&
    px <= Math.max(ax, bx) + 1e-6 &&
    py >= Math.min(ay, by) - 1e-6 &&
    py <= Math.max(ay, by) + 1e-6
  );
}

function segsIntersect(
  ax: number, ay: number, bx: number, by: number,
  cx: number, cy: number, dx: number, dy: number
): boolean {
  const o1 = orient2D(ax, ay, bx, by, cx, cy);
  const o2 = orient2D(ax, ay, bx, by, dx, dy);
  const o3 = orient2D(cx, cy, dx, dy, ax, ay);
  const o4 = orient2D(cx, cy, dx, dy, bx, by);
  if (((o1 > 0 && o2 < 0) || (o1 < 0 && o2 > 0)) && ((o3 > 0 && o4 < 0) || (o3 < 0 && o4 > 0))) {
    return true;
  }
  if (Math.abs(o1) < 1e-7 && onSeg(ax, ay, bx, by, cx, cy)) return true;
  if (Math.abs(o2) < 1e-7 && onSeg(ax, ay, bx, by, dx, dy)) return true;
  if (Math.abs(o3) < 1e-7 && onSeg(cx, cy, dx, dy, ax, ay)) return true;
  if (Math.abs(o4) < 1e-7 && onSeg(cx, cy, dx, dy, bx, by)) return true;
  return false;
}

export function pointInRoiLocal(px: number, py: number, roi: RoiBoxLocal): boolean {
  if (roi.shape === "polygon" && roi.polygon_xy_mm && roi.polygon_xy_mm.length >= 3) {
    return pointInRing2D(px, py, roi.polygon_xy_mm);
  }
  const xlo = Math.min(roi.xmin_mm, roi.xmax_mm) - 1e-6;
  const xhi = Math.max(roi.xmin_mm, roi.xmax_mm) + 1e-6;
  const ylo = Math.min(roi.ymin_mm, roi.ymax_mm) - 1e-6;
  const yhi = Math.max(roi.ymin_mm, roi.ymax_mm) + 1e-6;
  return px >= xlo && px <= xhi && py >= ylo && py <= yhi;
}

/** 判断局部坐标线段/点是否按指定模式（中点 / 任一端点 / 相交）命中 ROI。 */
export function vectorMatchesRoiLocal(
  vec: PickedVectorInfo,
  roi: RoiBoxLocal,
  matchMode: "midpoint" | "any_endpoint" | "intersects_box" = "midpoint"
): boolean {
  if (matchMode === "midpoint") {
    return pointInRoiLocal((vec.x1 + vec.x2) * 0.5, (vec.y1 + vec.y2) * 0.5, roi);
  }
  if (matchMode === "any_endpoint") {
    return pointInRoiLocal(vec.x1, vec.y1, roi) || pointInRoiLocal(vec.x2, vec.y2, roi);
  }
  if (vec.is_spot) return pointInRoiLocal(vec.x1, vec.y1, roi);
  if (pointInRoiLocal(vec.x1, vec.y1, roi) || pointInRoiLocal(vec.x2, vec.y2, roi)) return true;
  const ring =
    roi.shape === "polygon" && roi.polygon_xy_mm && roi.polygon_xy_mm.length >= 3
      ? roi.polygon_xy_mm
      : rectToPolygon(roi);
  for (let i = 0; i < ring.length; i++) {
    const [cx, cy] = ring[i];
    const [dx, dy] = ring[(i + 1) % ring.length];
    if (segsIntersect(vec.x1, vec.y1, vec.x2, vec.y2, cx, cy, dx, dy)) return true;
  }
  return false;
}

/** 构建已定稿 ROI 区域、绘制中多边形草稿与选中顶点高亮标记的 Three.js 叠层组。 */
export function buildRoiOverlayThreeGroup(
  activeRoi: RoiBoxLocal | null,
  draftGlobalPts: [number, number][],
  cursorWorld: [number, number] | null,
  cx: number,
  cy: number,
  z: number,
  selectedVertexIdx: number | null
): THREE.Group {
  const grp = new THREE.Group();
  const zFill = z + 0.005;
  const zLine = z + 0.008;

  if (activeRoi) {
    const localRing =
      activeRoi.shape === "polygon" && activeRoi.polygon_xy_mm && activeRoi.polygon_xy_mm.length >= 3
        ? activeRoi.polygon_xy_mm
        : rectToPolygon(activeRoi);
    const gRing: [number, number][] = localRing.map(([lx, ly]) => [lx + cx, ly + cy]);

    if (gRing.length >= 3) {
      const shape = new THREE.Shape();
      shape.moveTo(gRing[0][0], gRing[0][1]);
      for (let i = 1; i < gRing.length; i++) shape.lineTo(gRing[i][0], gRing[i][1]);
      shape.closePath();
      try {
        const fillGeom = new THREE.ShapeGeometry(shape);
        const fillMesh = new THREE.Mesh(
          fillGeom,
          new THREE.MeshBasicMaterial({
            color: 0x10b981,
            transparent: true,
            opacity: 0.14,
            side: THREE.DoubleSide,
            depthTest: false,
            depthWrite: false,
          })
        );
        fillMesh.position.z = zFill;
        fillMesh.renderOrder = 9;
        grp.add(fillMesh);
      } catch {
        /* 退化自相交折线跳过半透明填充，仅绘制边界线 */
      }

      const borderPts = [...gRing, gRing[0]].map(([gx, gy]) => new THREE.Vector3(gx, gy, zLine));
      const border = new THREE.Line(
        new THREE.BufferGeometry().setFromPoints(borderPts),
        new THREE.LineBasicMaterial({ color: 0x34d399, depthTest: false })
      );
      border.renderOrder = 14;
      grp.add(border);

      if (selectedVertexIdx !== null && selectedVertexIdx >= 0 && selectedVertexIdx < gRing.length) {
        const [sx, sy] = gRing[selectedVertexIdx];
        const ringPt = new THREE.Points(
          new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(sx, sy, zLine + 0.002)]),
          new THREE.PointsMaterial({ color: 0xf97316, size: 12, sizeAttenuation: false, depthTest: false })
        );
        ringPt.renderOrder = 15;
        grp.add(ringPt);
      }
    }
  }

  if (draftGlobalPts.length > 0) {
    const pts3 = draftGlobalPts.map(([x, y]) => new THREE.Vector3(x, y, zLine + 0.002));
    if (cursorWorld) pts3.push(new THREE.Vector3(cursorWorld[0], cursorWorld[1], zLine + 0.002));
    const draftLine = new THREE.Line(
      new THREE.BufferGeometry().setFromPoints(pts3),
      new THREE.LineBasicMaterial({ color: 0x22d3ee, depthTest: false })
    );
    draftLine.renderOrder = 15;
    grp.add(draftLine);

    if (draftGlobalPts.length >= 2 && cursorWorld) {
      const closePts = [
        new THREE.Vector3(cursorWorld[0], cursorWorld[1], zLine + 0.001),
        new THREE.Vector3(draftGlobalPts[0][0], draftGlobalPts[0][1], zLine + 0.001),
      ];
      const closeMat = new THREE.LineDashedMaterial({
        color: 0x67e8f9,
        dashSize: 0.4,
        gapSize: 0.25,
        transparent: true,
        opacity: 0.72,
        depthTest: false,
      });
      const closeLine = new THREE.Line(new THREE.BufferGeometry().setFromPoints(closePts), closeMat);
      closeLine.computeLineDistances();
      closeLine.renderOrder = 15;
      grp.add(closeLine);
    }

    const vPos = draftGlobalPts.map(([x, y]) => new THREE.Vector3(x, y, zLine + 0.003));
    const nodes = new THREE.Points(
      new THREE.BufferGeometry().setFromPoints(vPos),
      new THREE.PointsMaterial({ color: 0x22d3ee, size: 8, sizeAttenuation: false, depthTest: false })
    );
    nodes.renderOrder = 16;
    grp.add(nodes);

    if (draftGlobalPts.length >= 3) {
      const startPt = new THREE.Points(
        new THREE.BufferGeometry().setFromPoints([
          new THREE.Vector3(draftGlobalPts[0][0], draftGlobalPts[0][1], zLine + 0.004),
        ]),
        new THREE.PointsMaterial({ color: 0x34d399, size: 12, sizeAttenuation: false, depthTest: false })
      );
      startPt.renderOrder = 17;
      grp.add(startPt);
    }
  }

  return grp;
}
