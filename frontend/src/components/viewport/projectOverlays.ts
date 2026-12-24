/**
 * 视口 3D→2D 屏幕坐标 DOM 覆盖层投影工具。
 *
 * 在 `requestAnimationFrame` 渲染帧内直接更新布局零件徽章与多边形 ROI 顶点圆点/坐标浮窗的位置，
 * 避免相机拖拽/阻尼期间触发 React 重渲染。
 */
import type { Camera, Group, Vector3 } from "three";
import type { LayerQueryResponse, LayoutPreviewResponse, RoiBoxLocal } from "../../types";

export interface ProjectOverlaysParams {
  cam: Camera;
  hostWidth: number;
  hostHeight: number;
  projVec: Vector3;
  displayMode: "toolpath" | "layout";
  layoutPreview: LayoutPreviewResponse | null;
  layoutLabelRefs: Map<number, HTMLDivElement>;
  layoutPartGroups: Map<number, Group>;
  activeRoi: RoiBoxLocal | null;
  layerData: LayerQueryResponse | null;
  activeLayer: number;
  effectiveZScale: number;
  selectedRoiVertexIdx: number | null;
  roiVertexRefs: Map<number, HTMLDivElement>;
  roiPopoverEl: HTMLDivElement | null;
  isDraggingVertex: boolean;
}

/** 同步布局零件徽章及多边形 ROI 顶点手柄/选中浮窗的屏幕像素坐标与裁剪显隐。 */
export function projectViewportOverlays(params: ProjectOverlaysParams): void {
  const {
    cam,
    hostWidth,
    hostHeight,
    projVec: pv,
    displayMode,
    layoutPreview: lp,
    layoutLabelRefs,
    layoutPartGroups,
    activeRoi: roi,
    layerData: ld,
    activeLayer,
    effectiveZScale: effZ,
    selectedRoiVertexIdx,
    roiVertexRefs,
    roiPopoverEl: popEl,
    isDraggingVertex,
  } = params;

  const cw = hostWidth || 1;
  const ch = hostHeight || 1;

  if (displayMode === "layout" && lp) {
    for (const pt of lp.parts) {
      const el = layoutLabelRefs.get(pt.part_id);
      if (!el) continue;
      const grp = layoutPartGroups.get(pt.part_id);
      const gx = pt.cx_mm + (grp ? grp.position.x : 0);
      const gy = pt.cy_mm + (grp ? grp.position.y : 0);
      pv.set(gx, gy, 0.12).project(cam);
      if (!Number.isFinite(pv.z) || pv.z < -1 || pv.z > 1) {
        el.style.display = "none";
      } else {
        el.style.display = "";
        const sx = (pv.x * 0.5 + 0.5) * cw;
        const sy = (-pv.y * 0.5 + 0.5) * ch;
        el.style.transform = `translate(-50%, -50%) translate(${sx.toFixed(1)}px, ${sy.toFixed(1)}px)`;
      }
    }
  }

  if (
    displayMode === "toolpath" &&
    roi &&
    roi.shape === "polygon" &&
    roi.polygon_xy_mm &&
    roi.polygon_xy_mm.length >= 3 &&
    ld
  ) {
    const sl =
      ld.slices.find((s) => s.part_id === roi.part_id && s.layer_num === activeLayer) ||
      ld.slices.find((s) => s.part_id === roi.part_id);
    if (sl) {
      const zWorld = (sl.z_mm + 0.008) * effZ;
      let selScreen: [number, number] | null = null;
      for (let i = 0; i < roi.polygon_xy_mm.length; i++) {
        const el = roiVertexRefs.get(i);
        if (!el) continue;
        const [lx, ly] = roi.polygon_xy_mm[i];
        pv.set(lx + sl.cx_mm, ly + sl.cy_mm, zWorld).project(cam);
        if (!Number.isFinite(pv.z) || pv.z < -1 || pv.z > 1) {
          el.style.display = "none";
        } else {
          el.style.display = "";
          const sx = (pv.x * 0.5 + 0.5) * cw;
          const sy = (-pv.y * 0.5 + 0.5) * ch;
          el.style.transform = `translate(${sx.toFixed(1)}px, ${sy.toFixed(1)}px) translate(-50%, -50%)`;
          if (i === selectedRoiVertexIdx) selScreen = [sx, sy];
        }
      }
      if (popEl && selScreen && !isDraggingVertex) {
        const pw = 216;
        const ph = 122;
        const left = Math.max(10, Math.min(Math.max(10, cw - pw - 10), selScreen[0] + 16));
        const top = Math.max(52, Math.min(Math.max(52, ch - ph - 48), selScreen[1] - 18));
        popEl.style.left = `${left.toFixed(1)}px`;
        popEl.style.top = `${top.toFixed(1)}px`;
      }
    }
  }
}
