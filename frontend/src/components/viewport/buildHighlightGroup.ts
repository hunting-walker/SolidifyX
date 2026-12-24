/**
 * 选中轨迹高亮层 Three.js 几何体构建器。
 *
 * 为选中线轨迹绘制起止渐变高亮线段，在 <= 500 条时叠加方向箭头与起/终点圆点标记，
 * 并为点熔轨迹叠加醒目高亮光点，所有高亮图层禁用深度测试以确保顶层清晰可见。
 */
import {
  BufferGeometry,
  DoubleSide,
  Float32BufferAttribute,
  LineBasicMaterial,
  LineSegments,
  Mesh,
  MeshBasicMaterial,
  Points,
  PointsMaterial,
  type CanvasTexture,
  type Group,
} from "three";
import type { PickedVectorInfo } from "../../types";
import { disposeThreeGroup } from "../threeHelpers";
import { vectorKeyOf, type TopPickEntry } from "./buildToolpathScene";

/** 重建选中轨迹高亮组并返回唯一选中项（多选或无选中返回 `null`）。 */
export function populateHighlightGroup(
  hg: Group,
  pickList: TopPickEntry[],
  selectedVecKeys: string[],
  spotTex: CanvasTexture | null
): PickedVectorInfo | null {
  disposeThreeGroup(hg);
  const selSet = new Set(selectedVecKeys);
  const hiLinePos: number[] = [];
  const hiLineCol: number[] = [];
  const hiSpotPos: number[] = [];
  const hiStartPos: number[] = [];
  const hiEndPos: number[] = [];
  const hiArrowPos: number[] = [];
  let primary: PickedVectorInfo | null = null;
  const isSingle = selectedVecKeys.length === 1;
  const showDetailMarkers = selectedVecKeys.length <= 500;

  for (const item of pickList) {
    if (!selSet.has(vectorKeyOf(item.info))) continue;
    primary = item.info;
    if (item.info.is_spot) {
      hiSpotPos.push(item.gx1, item.gy1, item.gz + 0.006);
    } else {
      const lz = item.gz + 0.006;
      const mx = (item.gx1 + item.gx2) * 0.5;
      const my = (item.gy1 + item.gy2) * 0.5;
      hiLinePos.push(item.gx1, item.gy1, lz, mx, my, lz, mx, my, lz, item.gx2, item.gy2, lz);
      hiLineCol.push(0.1, 0.92, 0.52, 0.4, 0.96, 1.0, 0.4, 0.96, 1.0, 1.0, 0.58, 0.1);

      if (showDetailMarkers) {
        const dx = item.gx2 - item.gx1;
        const dy = item.gy2 - item.gy1;
        const l = Math.hypot(dx, dy);
        if (l > 1e-4) {
          const zDot = item.gz + 0.007;
          hiStartPos.push(item.gx1, item.gy1, zDot);
          hiEndPos.push(item.gx2, item.gy2, zDot);

          const ux = dx / l;
          const uy = dy / l;
          const px = -uy;
          const py = ux;
          const baseLen = Math.min(0.32, Math.max(0.06, l * 0.22));
          const headLen = Math.min(0.58, Math.max(0.11, baseLen * (isSingle ? 1.75 : 1.45)));
          const headHalfW = Math.min(0.22, headLen * 0.42);
          const tx = item.gx1 + dx * 0.66;
          const ty = item.gy1 + dy * 0.66;
          const bx = tx - ux * headLen;
          const by = ty - uy * headLen;
          hiArrowPos.push(
            tx,
            ty,
            zDot,
            bx + px * headHalfW,
            by + py * headHalfW,
            zDot,
            bx - px * headHalfW,
            by - py * headHalfW,
            zDot
          );
        }
      }
    }
  }

  if (hiLinePos.length > 0) {
    const lg = new BufferGeometry();
    lg.setAttribute("position", new Float32BufferAttribute(hiLinePos, 3));
    lg.setAttribute("color", new Float32BufferAttribute(hiLineCol, 3));
    const hiLines = new LineSegments(lg, new LineBasicMaterial({ vertexColors: true, depthTest: false }));
    hiLines.renderOrder = 11;
    hg.add(hiLines);
  }
  if (hiArrowPos.length > 0) {
    const ag = new BufferGeometry();
    ag.setAttribute("position", new Float32BufferAttribute(hiArrowPos, 3));
    const hiArrows = new Mesh(
      ag,
      new MeshBasicMaterial({ color: 0xf97316, side: DoubleSide, depthTest: false })
    );
    hiArrows.renderOrder = 12;
    hg.add(hiArrows);
  }
  if (hiStartPos.length > 0) {
    const sg = new BufferGeometry();
    sg.setAttribute("position", new Float32BufferAttribute(hiStartPos, 3));
    const hiStarts = new Points(
      sg,
      new PointsMaterial({
        color: 0x10b981,
        size: isSingle ? 8 : 6,
        sizeAttenuation: false,
        map: spotTex,
        transparent: true,
        alphaTest: 0.1,
        depthTest: false,
      })
    );
    hiStarts.renderOrder = 13;
    hg.add(hiStarts);
  }
  if (hiEndPos.length > 0) {
    const eg = new BufferGeometry();
    eg.setAttribute("position", new Float32BufferAttribute(hiEndPos, 3));
    const hiEnds = new Points(
      eg,
      new PointsMaterial({
        color: 0xf97316,
        size: isSingle ? 7 : 5,
        sizeAttenuation: false,
        map: spotTex,
        transparent: true,
        alphaTest: 0.1,
        depthTest: false,
      })
    );
    hiEnds.renderOrder = 13;
    hg.add(hiEnds);
  }
  if (hiSpotPos.length > 0) {
    const pg = new BufferGeometry();
    pg.setAttribute("position", new Float32BufferAttribute(hiSpotPos, 3));
    const hiSpots = new Points(
      pg,
      new PointsMaterial({ color: 0x22d3ee, size: 9, sizeAttenuation: false, depthTest: false })
    );
    hiSpots.renderOrder = 12;
    hg.add(hiSpots);
  }

  return isSingle ? primary : null;
}
