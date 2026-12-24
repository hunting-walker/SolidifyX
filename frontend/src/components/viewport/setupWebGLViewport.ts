/**
 * Three.js 视口 WebGL 初始化与销毁辅助模块。
 *
 * 负责创建场景、正交/透视双相机、`WebGLRenderer`、`OrbitControls`、回放焦点球体、
 * 上下文丢失/恢复监听、捕获阶段指针拦截注册与 `ResizeObserver`，并返回统一清理函数。
 */
import {
  Color,
  Mesh,
  MeshBasicMaterial,
  Object3D,
  OrthographicCamera,
  PerspectiveCamera,
  Scene,
  SphereGeometry,
  WebGLRenderer,
  type Camera,
  type CanvasTexture,
  type Group,
} from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import type { ViewMode } from "../../types";
import { createSpotSpriteTexture, disposeThreeGroup } from "../threeHelpers";

export interface InitViewportWebGLParams {
  host: HTMLDivElement;
  initialViewMode: ViewMode;
  groups: {
    plate: Group;
    chamber: Group;
    world: Group;
    highlight: Group;
    roi: Group;
    overlay: Group;
  };
  onPointerDownCapture: (e: PointerEvent) => void;
  onControlsChange: () => void;
  onContextLost: () => void;
  onContextRestored: () => void;
  onResize: (w: number, h: number) => void;
  onBeforeDispose: () => void;
}

export interface ViewportWebGLResources {
  scene: Scene;
  renderer: WebGLRenderer;
  perspCam: PerspectiveCamera;
  orthoCam: OrthographicCamera;
  initialActiveCam: Camera;
  controls: OrbitControls;
  spotTex: CanvasTexture;
  focusMarker: Mesh;
  dispose: () => void;
}

export function initViewportWebGL(params: InitViewportWebGLParams): ViewportWebGLResources {
  const { host, initialViewMode, groups } = params;
  Object3D.DEFAULT_UP.set(0, 0, 1);

  const scene = new Scene();
  scene.background = new Color(0x0d0f12);

  const w = Math.max(host.clientWidth, 320);
  const h = Math.max(host.clientHeight, 240);
  const renderer = new WebGLRenderer({ antialias: true, powerPreference: "high-performance" });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.setSize(w, h);
  host.appendChild(renderer.domElement);

  const perspCam = new PerspectiveCamera(42, w / h, 0.05, 5000);
  perspCam.up.set(0, 0, 1);
  perspCam.position.set(40, -50, 45);

  const aspect = w / h;
  const orthoCam = new OrthographicCamera(-35 * aspect, 35 * aspect, 35, -35, 0.1, 3000);
  orthoCam.up.set(0, 1, 0);
  orthoCam.position.set(0, 0, 400);

  const initialActiveCam: Camera = initialViewMode === "2d" ? orthoCam : perspCam;
  host.addEventListener("pointerdown", params.onPointerDownCapture, { capture: true });

  const controls = new OrbitControls(initialActiveCam, renderer.domElement);
  controls.enableDamping = true;
  controls.dampingFactor = 0.12;
  controls.screenSpacePanning = true;
  controls.addEventListener("change", params.onControlsChange);

  const spotTex = createSpotSpriteTexture();
  scene.add(groups.plate, groups.chamber, groups.world, groups.highlight, groups.roi, groups.overlay);

  const onContextLost = (ev: Event) => {
    ev.preventDefault();
    params.onContextLost();
  };
  const onContextRestored = () => params.onContextRestored();
  renderer.domElement.addEventListener("webglcontextlost", onContextLost);
  renderer.domElement.addEventListener("webglcontextrestored", onContextRestored);

  const focusMarker = new Mesh(new SphereGeometry(0.24, 14, 14), new MeshBasicMaterial({ color: 0x34d399 }));
  focusMarker.visible = false;
  groups.overlay.add(focusMarker);

  const ro = new ResizeObserver(() => {
    if (host.clientWidth < 10 || host.clientHeight < 10) return;
    const nw = Math.max(host.clientWidth, 100);
    const nh = Math.max(host.clientHeight, 100);
    renderer.setSize(nw, nh);
    perspCam.aspect = nw / nh;
    perspCam.updateProjectionMatrix();
    const halfH = (orthoCam.top - orthoCam.bottom) / 2;
    orthoCam.left = -halfH * (nw / nh);
    orthoCam.right = halfH * (nw / nh);
    orthoCam.updateProjectionMatrix();
    params.onResize(nw, nh);
  });
  ro.observe(host);

  const dispose = () => {
    params.onBeforeDispose();
    renderer.domElement.removeEventListener("webglcontextlost", onContextLost);
    renderer.domElement.removeEventListener("webglcontextrestored", onContextRestored);
    host.removeEventListener("pointerdown", params.onPointerDownCapture, { capture: true });
    ro.disconnect();
    controls.removeEventListener("change", params.onControlsChange);
    controls.dispose();
    Object.values(groups).forEach((g) => disposeThreeGroup(g));
    spotTex.dispose();
    renderer.dispose();
    if (renderer.domElement.parentNode === host) host.removeChild(renderer.domElement);
  };

  return { scene, renderer, perspCam, orthoCam, initialActiveCam, controls, spotTex, focusMarker, dispose };
}
