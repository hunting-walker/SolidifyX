/**
 * 视口包围球同步与相机预设切换纯辅助模块。
 *
 * 约定：2D 模式使用正交顶视相机并锁定旋转（左键平移），3D 模式使用透视相机并按当前 Z 拉伸比动态更新近远裁剪面。
 */
import {
  MOUSE,
  Vector3,
  type Camera,
  type Mesh,
  type OrthographicCamera,
  type PerspectiveCamera,
} from "three";
import type { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import type { CameraPreset, ViewMode } from "../../types";
import type { RawBounds } from "./buildToolpathScene";

export interface SyncScaledBoundsParams {
  rawBounds: RawBounds;
  effectiveZScale: number;
  basePlateX: number;
  basePlateY: number;
  boundsCenter: Vector3;
  perspCam: PerspectiveCamera | null;
  orthoCam: OrthographicCamera | null;
  focusMarker: Mesh | null;
}

/** 按当前显示模式与 Z 拉伸比同步相机近/远裁剪面及包围球中心，防止 Z 缩放后画面裁切。 */
export function syncScaledBounds(params: SyncScaledBoundsParams): number {
  const {
    rawBounds: rb,
    effectiveZScale: effScale,
    basePlateX,
    basePlateY,
    boundsCenter,
    perspCam,
    orthoCam,
    focusMarker,
  } = params;

  let radius: number;
  if (rb.valid) {
    const cx = (rb.minX + rb.maxX) / 2;
    const cy = (rb.minY + rb.maxY) / 2;
    const cz = (rb.minZ + rb.maxZ) / 2;
    boundsCenter.set(cx, cy, cz * effScale);
    radius = Math.max(
      5,
      Math.hypot(rb.maxX - rb.minX, rb.maxY - rb.minY, (rb.maxZ - rb.minZ) * effScale) * 0.55
    );
  } else {
    boundsCenter.set(0, 0, 0);
    radius = Math.max(basePlateX, basePlateY) * 0.45;
  }

  const r = Math.max(radius, 6);
  if (perspCam) {
    perspCam.near = Math.max(0.05, r * 0.001);
    perspCam.far = Math.max(5000, r * 12);
    perspCam.updateProjectionMatrix();
  }
  if (orthoCam) {
    orthoCam.near = 0.1;
    orthoCam.far = Math.max(3000, r * 8);
    orthoCam.updateProjectionMatrix();
  }
  if (focusMarker) {
    const s = Math.max(0.6, Math.min(2.8, radius * 0.018));
    focusMarker.scale.set(s, s, s);
  }
  return radius;
}

export interface ApplyCameraPresetParams {
  preset: CameraPreset;
  mode: ViewMode;
  controls: OrbitControls;
  perspCam: PerspectiveCamera;
  orthoCam: OrthographicCamera;
  hostWidth: number;
  hostHeight: number;
  boundsCenter: Vector3;
  boundsRadius: number;
  setActiveCamera: (cam: Camera) => void;
}

/** 将正交/透视相机切换至指定预设视角并同步 OrbitControls 按键语义。 */
export function applyCameraPreset(params: ApplyCameraPresetParams): void {
  const {
    preset,
    mode,
    controls: ctrl,
    perspCam: persp,
    orthoCam: ortho,
    hostWidth,
    hostHeight,
    boundsCenter: c,
    boundsRadius,
    setActiveCamera,
  } = params;

  const r = Math.max(boundsRadius, 6);
  const prevTarget = ctrl.target.clone();
  ctrl.target.copy(c);

  if (mode === "2d" || preset === "top") {
    const aspect = Math.max(hostWidth / Math.max(hostHeight, 1), 0.1);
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
      setActiveCamera(ortho);
      ctrl.enableRotate = false;
      ctrl.mouseButtons = { LEFT: MOUSE.PAN, MIDDLE: MOUSE.PAN, RIGHT: MOUSE.PAN };
      ctrl.update();
      return;
    }
  }

  persp.near = Math.max(0.05, r * 0.001);
  persp.far = Math.max(5000, r * 12);
  ctrl.object = persp;
  setActiveCamera(persp);
  ctrl.enableRotate = true;
  ctrl.mouseButtons = { LEFT: MOUSE.ROTATE, MIDDLE: MOUSE.PAN, RIGHT: MOUSE.PAN };
  const dist = r * 2.15;
  if (preset === "fit") {
    const dir = new Vector3().subVectors(persp.position, prevTarget);
    if (dir.lengthSq() < 1e-6) dir.set(0.72, -0.85, 0.72);
    dir.normalize().multiplyScalar(dist * 1.25);
    persp.position.copy(c).add(dir);
  } else if (preset === "top") {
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
}
