import * as THREE from "three";
import type { ColorMode, LayoutPartPreview, ZoneKey } from "../types";

export const ZONE_PALETTE: Record<ZoneKey, [number, number, number]> = {
  contour: [0.22, 0.74, 0.97],
  core: [0.23, 0.51, 0.96],
  downskin: [0.96, 0.62, 0.04],
  upskin: [0.06, 0.73, 0.51],
  thinwall: [0.94, 0.27, 0.27],
  support: [0.66, 0.33, 0.97],
};

export function jetColor(t: number): [number, number, number] {
  const c = Math.max(0, Math.min(1, t));
  if (c < 0.25) {
    const k = c / 0.25;
    return [0.11 * (1 - k) + 0.02 * k, 0.31 * (1 - k) + 0.71 * k, 0.85 * (1 - k) + 0.83 * k];
  }
  if (c < 0.5) {
    const k = (c - 0.25) / 0.25;
    return [0.02 * (1 - k) + 0.13 * k, 0.71 * (1 - k) + 0.77 * k, 0.83 * (1 - k) + 0.37 * k];
  }
  if (c < 0.75) {
    const k = (c - 0.5) / 0.25;
    return [0.13 * (1 - k) + 0.92 * k, 0.77 * (1 - k) + 0.70 * k, 0.37 * (1 - k) + 0.03 * k];
  }
  const k = (c - 0.75) / 0.25;
  return [0.92 * (1 - k) + 0.94 * k, 0.70 * (1 - k) + 0.27 * k, 0.03 * (1 - k) + 0.27 * k];
}

export function createSpotSpriteTexture(): THREE.CanvasTexture {
  const cv = document.createElement("canvas");
  cv.width = 64;
  cv.height = 64;
  const ctx = cv.getContext("2d")!;
  const grad = ctx.createRadialGradient(32, 32, 2, 32, 32, 30);
  grad.addColorStop(0.0, "rgba(255,255,255,1.0)");
  grad.addColorStop(0.55, "rgba(255,255,255,0.92)");
  grad.addColorStop(0.85, "rgba(255,255,255,0.28)");
  grad.addColorStop(1.0, "rgba(255,255,255,0.0)");
  ctx.fillStyle = grad;
  ctx.fillRect(0, 0, 64, 64);
  const tex = new THREE.CanvasTexture(cv);
  tex.needsUpdate = true;
  return tex;
}

export function buildBuildPlateGroup(bpX: number, bpY: number): THREE.Group {
  const grp = new THREE.Group();
  const hx = bpX / 2;
  const hy = bpY / 2;

  // 金属成形基板台面（沉降 -0.05 mm 避免 z=0 闪烁）
  const plateGeom = new THREE.PlaneGeometry(bpX, bpY);
  const plateMat = new THREE.MeshBasicMaterial({
    color: 0x101724,
    side: THREE.DoubleSide,
  });
  const plateMesh = new THREE.Mesh(plateGeom, plateMat);
  plateMesh.position.set(0, 0, -0.06);
  grp.add(plateMesh);

  // 基板轮廓线
  const borderPts = [
    new THREE.Vector3(-hx, -hy, -0.02),
    new THREE.Vector3(hx, -hy, -0.02),
    new THREE.Vector3(hx, hy, -0.02),
    new THREE.Vector3(-hx, hy, -0.02),
  ];
  const borderGeom = new THREE.BufferGeometry().setFromPoints(borderPts);
  grp.add(new THREE.LineLoop(borderGeom, new THREE.LineBasicMaterial({ color: 0x3b82f6 })));

  // 5mm 次刻度网格 + 20mm 主刻度网格（XY 平面）
  const minorVerts: number[] = [];
  const majorVerts: number[] = [];
  const step = 5;
  for (let x = -Math.floor(hx / step) * step; x <= hx + 1e-4; x += step) {
    const target = Math.abs(x % 20) < 1e-4 ? majorVerts : minorVerts;
    target.push(x, -hy, -0.04, x, hy, -0.04);
  }
  for (let y = -Math.floor(hy / step) * step; y <= hy + 1e-4; y += step) {
    const target = Math.abs(y % 20) < 1e-4 ? majorVerts : minorVerts;
    target.push(-hx, y, -0.04, hx, y, -0.04);
  }
  if (minorVerts.length) {
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.Float32BufferAttribute(minorVerts, 3));
    grp.add(new THREE.LineSegments(g, new THREE.LineBasicMaterial({ color: 0x1b2638 })));
  }
  if (majorVerts.length) {
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.Float32BufferAttribute(majorVerts, 3));
    grp.add(new THREE.LineSegments(g, new THREE.LineBasicMaterial({ color: 0x2b3c57 })));
  }

  // 右手坐标系 XYZ 基准轴指示器（原点微抬 -0.01）
  const axesVerts = new Float32Array([
    0, 0, 0, Math.min(12, hx * 0.35), 0, 0,
    0, 0, 0, 0, Math.min(12, hy * 0.35), 0,
    0, 0, 0, 0, 0, Math.min(10, Math.max(bpX, bpY) * 0.15),
  ]);
  const axesCols = new Float32Array([
    0.94, 0.27, 0.27, 0.94, 0.27, 0.27,
    0.13, 0.77, 0.37, 0.13, 0.77, 0.37,
    0.22, 0.74, 0.97, 0.22, 0.74, 0.97,
  ]);
  const axGeom = new THREE.BufferGeometry();
  axGeom.setAttribute("position", new THREE.BufferAttribute(axesVerts, 3));
  axGeom.setAttribute("color", new THREE.BufferAttribute(axesCols, 3));
  grp.add(new THREE.LineSegments(axGeom, new THREE.LineBasicMaterial({ vertexColors: true })));

  return grp;
}

export function disposeThreeGroup(group: THREE.Group): void {
  group.traverse((obj) => {
    const m = obj as THREE.Mesh | THREE.Line | THREE.Points;
    if (m.geometry) m.geometry.dispose();
    if (m.material) {
      if (Array.isArray(m.material)) {
        m.material.forEach((mat) => mat.dispose());
      } else {
        m.material.dispose();
      }
    }
  });
  group.clear();
}

export function distToSegmentSq2D(
  px: number,
  py: number,
  x1: number,
  y1: number,
  x2: number,
  y2: number
): number {
  const dx = x2 - x1;
  const dy = y2 - y1;
  const l2 = dx * dx + dy * dy;
  if (l2 <= 1e-12) return (px - x1) * (px - x1) + (py - y1) * (py - y1);
  const t = Math.max(0, Math.min(1, ((px - x1) * dx + (py - y1) * dy) / l2));
  const qx = x1 + t * dx;
  const qy = y1 + t * dy;
  return (px - qx) * (px - qx) + (py - qy) * (py - qy);
}

export function colorForVector(
  mode: ColorMode,
  zone: ZoneKey,
  power: number,
  speedOrDwell: number,
  isSpot: boolean,
  order: number,
  totalInSlice: number,
  pRange: [number, number],
  sRange: [number, number],
  dRange: [number, number]
): [number, number, number] {
  if (mode === "zone") return ZONE_PALETTE[zone] || ZONE_PALETTE.core;
  if (mode === "power") {
    const span = Math.max(pRange[1] - pRange[0], 1e-6);
    return jetColor((power - pRange[0]) / span);
  }
  if (mode === "speed") {
    const rng = isSpot ? dRange : sRange;
    const span = Math.max(rng[1] - rng[0], 1e-9);
    return jetColor((speedOrDwell - rng[0]) / span);
  }
  return jetColor((order - 1) / Math.max(totalInSlice - 1, 1));
}

export function pointInRing2D(px: number, py: number, ring: [number, number][]): boolean {
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const [xi, yi] = ring[i];
    const [xj, yj] = ring[j];
    const intersect = (yi > py) !== (yj > py) && px < ((xj - xi) * (py - yi)) / (yj - yi + 1e-12) + xi;
    if (intersect) inside = !inside;
  }
  return inside;
}

export function pointInLayoutPart(px: number, py: number, part: LayoutPartPreview): boolean {
  for (const poly of part.polygons) {
    if (poly.exterior.length >= 3 && pointInRing2D(px, py, poly.exterior)) {
      let inHole = false;
      for (const hole of poly.holes) {
        if (hole.length >= 3 && pointInRing2D(px, py, hole)) {
          inHole = true;
          break;
        }
      }
      if (!inHole) return true;
    }
  }
  return false;
}
