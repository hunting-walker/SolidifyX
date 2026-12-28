/**
 * Three.js 视口通用辅助库：色带映射、基板网格与气流标识、资源释放与二维几何拾取判定。
 */
import {
  BoxGeometry,
  BufferAttribute,
  BufferGeometry,
  CanvasTexture,
  DoubleSide,
  Float32BufferAttribute,
  Group,
  LineBasicMaterial,
  LineLoop,
  LineSegments,
  LinearFilter,
  Mesh,
  MeshBasicMaterial,
  PlaneGeometry,
  Vector3,
  type Line,
  type Points,
  type PointsMaterial,
} from "three";
import type { ColorMode, LayoutPartPreview, ZoneKey } from "../types";

/** 分区着色固定调色板（RGB 0~1），与右侧抽屉分区徽章色系保持一致。 */
export const ZONE_PALETTE: Record<ZoneKey, [number, number, number]> = {
  contour: [0.13, 0.83, 0.93],
  core: [0.23, 0.51, 0.96],
  downskin: [0.96, 0.62, 0.04],
  upskin: [0.06, 0.73, 0.51],
  thinwall: [0.94, 0.27, 0.27],
  support: [0.66, 0.33, 0.97],
};

const INFERNO_STOPS: readonly [number, number, number][] = [
  [0.001, 0.000, 0.014],
  [0.122, 0.047, 0.282],
  [0.333, 0.059, 0.427],
  [0.545, 0.161, 0.506],
  [0.737, 0.216, 0.329],
  [0.898, 0.369, 0.141],
  [0.980, 0.576, 0.047],
  [0.988, 0.808, 0.145],
  [0.988, 0.998, 0.645],
];

const TURBO_STOPS: readonly [number, number, number][] = [
  [0.190, 0.072, 0.232],
  [0.276, 0.242, 0.624],
  [0.231, 0.533, 0.933],
  [0.125, 0.788, 0.745],
  [0.353, 0.945, 0.451],
  [0.749, 0.969, 0.204],
  [0.984, 0.745, 0.141],
  [0.914, 0.322, 0.063],
  [0.479, 0.016, 0.012],
];

function sampleStops(stops: readonly [number, number, number][], t: number): [number, number, number] {
  const c = Math.max(0, Math.min(1, t));
  const scaled = c * (stops.length - 1);
  const idx = Math.min(stops.length - 2, Math.floor(scaled));
  const k = scaled - idx;
  const a = stops[idx];
  const b = stops[idx + 1];
  return [
    a[0] + (b[0] - a[0]) * k,
    a[1] + (b[1] - a[1]) * k,
    a[2] + (b[2] - a[2]) * k,
  ];
}

export function infernoColor(t: number): [number, number, number] {
  return sampleStops(INFERNO_STOPS, t);
}

export function turboColor(t: number): [number, number, number] {
  return sampleStops(TURBO_STOPS, t);
}

/** 生成柔和径向渐变圆形纹理，用于渲染点熔激光光斑点云。 */
export function createSpotSpriteTexture(): CanvasTexture {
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
  const tex = new CanvasTexture(cv);
  tex.needsUpdate = true;
  return tex;
}

function makeTextPlane(
  text: string,
  widthMm: number,
  heightMm: number,
  color = "#9ca3af",
  fontPx = 28
): Mesh {
  const cv = document.createElement("canvas");
  cv.width = 256;
  cv.height = 64;
  const ctx = cv.getContext("2d")!;
  ctx.clearRect(0, 0, cv.width, cv.height);
  ctx.font = `600 ${fontPx}px "Cascadia Code", Consolas, monospace`;
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillStyle = color;
  ctx.fillText(text, cv.width / 2, cv.height / 2);
  const tex = new CanvasTexture(cv);
  tex.minFilter = LinearFilter;
  tex.userData.disposeWithGroup = true;
  const geom = new PlaneGeometry(widthMm, heightMm);
  const mat = new MeshBasicMaterial({
    map: tex,
    transparent: true,
    depthWrite: false,
    side: DoubleSide,
  });
  return new Mesh(geom, mat);
}

export interface BuildPlateOptions {
  gasFlowAngleDeg?: number;
  showGasFlow?: boolean;
  showChamberEnvelope?: boolean;
  chamberHeightMm?: number;
}

export function buildChamberEnvelopeGroup(
  basePlateX: number,
  basePlateY: number,
  chamberHeightMm?: number
): Group {
  const bpX = Math.max(basePlateX || 100, 10);
  const bpY = Math.max(basePlateY || 100, 10);
  const hx = bpX / 2;
  const hy = bpY / 2;
  const ch = Math.max(12, chamberHeightMm ?? Math.max(bpX, bpY) * 0.45);
  const grp = new Group();
  const envVerts = new Float32Array([
    -hx, -hy, 0, -hx, -hy, ch,
    hx, -hy, 0, hx, -hy, ch,
    hx, hy, 0, hx, hy, ch,
    -hx, hy, 0, -hx, hy, ch,
    -hx, -hy, ch, hx, -hy, ch,
    hx, -hy, ch, hx, hy, ch,
    hx, hy, ch, -hx, hy, ch,
    -hx, hy, ch, -hx, -hy, ch,
  ]);
  const eg = new BufferGeometry();
  eg.setAttribute("position", new BufferAttribute(envVerts, 3));
  grp.add(
    new LineSegments(
      eg,
      new LineBasicMaterial({ color: 0x4b5563, transparent: true, opacity: 0.4 })
    )
  );
  return grp;
}

/** 构建三维成形基板模型（含顶底边框、5/20mm 刻度网格、标尺文字与保护气流方向箭头）。 */
export function buildBuildPlateGroup(
  bpX: number,
  bpY: number,
  options?: BuildPlateOptions
): Group {
  const grp = new Group();
  const hx = bpX / 2;
  const hy = bpY / 2;
  const thickness = 1.8;

  // 带物理厚度的石墨金属基板主体（顶面沉降 -0.05 mm 避免 z=0 深度冲突）
  const plateGeom = new BoxGeometry(bpX, bpY, thickness);
  const plateMat = new MeshBasicMaterial({ color: 0x16181d });
  const plateMesh = new Mesh(plateGeom, plateMat);
  plateMesh.position.set(0, 0, -0.05 - thickness / 2);
  grp.add(plateMesh);

  // 顶面与底面金属倒角边框线
  const topBorderPts = [
    new Vector3(-hx, -hy, -0.02),
    new Vector3(hx, -hy, -0.02),
    new Vector3(hx, hy, -0.02),
    new Vector3(-hx, hy, -0.02),
  ];
  grp.add(
    new LineLoop(
      new BufferGeometry().setFromPoints(topBorderPts),
      new LineBasicMaterial({ color: 0x525a66 })
    )
  );
  const botZ = -0.05 - thickness;
  const botBorderPts = [
    new Vector3(-hx, -hy, botZ),
    new Vector3(hx, -hy, botZ),
    new Vector3(hx, hy, botZ),
    new Vector3(-hx, hy, botZ),
  ];
  grp.add(
    new LineLoop(
      new BufferGeometry().setFromPoints(botBorderPts),
      new LineBasicMaterial({ color: 0x2a2e36 })
    )
  );

  // 5mm 次刻度网格 + 20mm 主刻度网格（中性低饱和石墨线）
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
    const g = new BufferGeometry();
    g.setAttribute("position", new Float32BufferAttribute(minorVerts, 3));
    grp.add(new LineSegments(g, new LineBasicMaterial({ color: 0x20232a })));
  }
  if (majorVerts.length) {
    const g = new BufferGeometry();
    g.setAttribute("position", new Float32BufferAttribute(majorVerts, 3));
    grp.add(new LineSegments(g, new LineBasicMaterial({ color: 0x313640 })));
  }

  // 基板边缘刻度线与数字标尺（自适应步长）
  const maxSpan = Math.max(bpX, bpY);
  const labelStep = maxSpan > 240 ? 50 : maxSpan > 120 ? 25 : 20;
  const tickLen = Math.max(1.5, maxSpan * 0.018);
  const labelW = Math.max(10, maxSpan * 0.11);
  const labelH = labelW * 0.25;
  const tickVerts: number[] = [];

  for (let x = -Math.floor(hx / labelStep) * labelStep; x <= hx + 1e-4; x += labelStep) {
    tickVerts.push(x, -hy, -0.015, x, -hy - tickLen, -0.015);
    const lbl = makeTextPlane(x === 0 ? "0" : `${x > 0 ? "+" : ""}${Math.round(x)}`, labelW, labelH, "#7b8494", 26);
    lbl.position.set(x, -hy - tickLen - labelH * 0.65, -0.015);
    grp.add(lbl);
  }
  for (let y = -Math.floor(hy / labelStep) * labelStep; y <= hy + 1e-4; y += labelStep) {
    tickVerts.push(-hx, y, -0.015, -hx - tickLen, y, -0.015);
    const lbl = makeTextPlane(y === 0 ? "0" : `${y > 0 ? "+" : ""}${Math.round(y)}`, labelW, labelH, "#7b8494", 26);
    lbl.position.set(-hx - tickLen - labelW * 0.42, y, -0.015);
    grp.add(lbl);
  }
  if (tickVerts.length) {
    const tg = new BufferGeometry();
    tg.setAttribute("position", new Float32BufferAttribute(tickVerts, 3));
    grp.add(new LineSegments(tg, new LineBasicMaterial({ color: 0x6b7280 })));
  }

  // 保护气流向矢量箭头（体现 PBF-LB 逆风带序工艺方向）
  if (options?.showGasFlow !== false) {
    const angDeg = options?.gasFlowAngleDeg ?? 0;
    const angRad = (angDeg * Math.PI) / 180;
    const ux = Math.cos(angRad);
    const uy = Math.sin(angRad);
    const px = -uy;
    const py = ux;
    const arrowLen = Math.max(10, Math.min(24, maxSpan * 0.18));
    const headLen = arrowLen * 0.24;
    const offsetDist = Math.max(hx, hy) + Math.max(6, maxSpan * 0.08);
    const gasVerts: number[] = [];

    for (const lane of [-1, 0, 1]) {
      const cx = -ux * offsetDist + px * lane * (arrowLen * 0.55);
      const cy = -uy * offsetDist + py * lane * (arrowLen * 0.55);
      const sx = cx - ux * (arrowLen * 0.45);
      const sy = cy - uy * (arrowLen * 0.45);
      const ex = cx + ux * (arrowLen * 0.55);
      const ey = cy + uy * (arrowLen * 0.55);
      gasVerts.push(sx, sy, 0.02, ex, ey, 0.02);
      gasVerts.push(
        ex, ey, 0.02,
        ex - headLen * (ux * 0.85 - uy * 0.5), ey - headLen * (uy * 0.85 + ux * 0.5), 0.02,
        ex, ey, 0.02,
        ex - headLen * (ux * 0.85 + uy * 0.5), ey - headLen * (uy * 0.85 - ux * 0.5), 0.02
      );
    }
    const gg = new BufferGeometry();
    gg.setAttribute("position", new Float32BufferAttribute(gasVerts, 3));
    grp.add(
      new LineSegments(
        gg,
        new LineBasicMaterial({ color: 0x38bdf8, transparent: true, opacity: 0.72 })
      )
    );
    const gasLbl = makeTextPlane(`GAS ${Math.round(angDeg)}°`, labelW * 1.4, labelH * 1.1, "#38bdf8", 24);
    gasLbl.position.set(
      -ux * (offsetDist + arrowLen * 0.78),
      -uy * (offsetDist + arrowLen * 0.78),
      0.02
    );
    grp.add(gasLbl);
  }

  // 可切换 3D 成型缸包络线框（若未单独挂载 chamberGroup 则按需兼容附着）
  if (options?.showChamberEnvelope) {
    grp.add(buildChamberEnvelopeGroup(bpX, bpY, options.chamberHeightMm));
  }

  // 右手坐标系 XYZ 基准轴指示器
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
  const axGeom = new BufferGeometry();
  axGeom.setAttribute("position", new BufferAttribute(axesVerts, 3));
  axGeom.setAttribute("color", new BufferAttribute(axesCols, 3));
  grp.add(new LineSegments(axGeom, new LineBasicMaterial({ vertexColors: true })));

  return grp;
}

export function disposeThreeGroup(group: Group): void {
  const geoms = new Set<BufferGeometry>();
  const mats = new Set<MeshBasicMaterial | PointsMaterial | LineBasicMaterial>();
  const texs = new Set<CanvasTexture>();
  group.traverse((obj) => {
    const m = obj as Mesh | Line | Points;
    if (m.geometry) geoms.add(m.geometry);
    if (m.material) {
      const matList = Array.isArray(m.material) ? m.material : [m.material];
      for (const mat of matList) {
        const typedMat = mat as MeshBasicMaterial | PointsMaterial | LineBasicMaterial;
        mats.add(typedMat);
        const map = (typedMat as MeshBasicMaterial | PointsMaterial).map;
        if (map && map.userData?.disposeWithGroup === true) {
          texs.add(map as CanvasTexture);
        }
      }
    }
  });
  for (const g of geoms) g.dispose();
  for (const t of texs) t.dispose();
  for (const mat of mats) mat.dispose();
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

/** 根据当前着色模式（分区 / 功率 / 速度或驻留 / 顺序）计算单条向量 RGB 颜色。 */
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
    return infernoColor((power - pRange[0]) / span);
  }
  if (mode === "speed") {
    const rng = isSpot ? dRange : sRange;
    const span = Math.max(rng[1] - rng[0], 1e-9);
    return turboColor((speedOrDwell - rng[0]) / span);
  }
  return turboColor((order - 1) / Math.max(totalInSlice - 1, 1));
}

/** 射线法判断点是否在二维多边形环内（含边上容差命中，`yi/yj` 异侧已保证分母非零）。 */
export function pointInRing2D(px: number, py: number, ring: [number, number][]): boolean {
  const tolSq = 1e-12;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const [xi, yi] = ring[i];
    const [xj, yj] = ring[j];
    if (distToSegmentSq2D(px, py, xj, yj, xi, yi) <= tolSq) return true;
  }
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const [xi, yi] = ring[i];
    const [xj, yj] = ring[j];
    const intersect = (yi > py) !== (yj > py) && px < ((xj - xi) * (py - yi)) / (yj - yi) + xi;
    if (intersect) inside = !inside;
  }
  return inside;
}

/** 判断全局坐标 `(px, py)` 是否落入布局零件真实多边形内（自动挖除内孔）。 */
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
