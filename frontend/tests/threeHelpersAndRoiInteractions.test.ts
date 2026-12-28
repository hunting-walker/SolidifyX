/**
 * Three.js 纯几何/着色辅助（`threeHelpers.ts`）与 ROI 交互纯函数（`roiInteractionHelpers.ts`）单元测试。
 */
import assert from "node:assert/strict";
import test from "node:test";
import {
  ZONE_PALETTE,
  colorForVector,
  distToSegmentSq2D,
  pointInLayoutPart,
  pointInRing2D,
} from "../src/components/threeHelpers.ts";
import {
  buildFinalizedPolygonRoi,
  buildRectRoiFromDrag,
  deletePolygonVertexAt,
  insertPolygonMidpointAfter,
  resolveRoiTargetSlice,
} from "../src/components/viewport/roiInteractionHelpers.ts";
import type { TopPickEntry } from "../src/components/viewport/buildToolpathScene.ts";
import type { LayerQueryResponse, LayoutPartPreview } from "../src/types.ts";

function makePick(partId: number, layerNum: number, vecId: number, gx1: number, gy1: number, gx2: number, gy2: number, cx = 0, cy = 0): TopPickEntry {
  return {
    gx1,
    gy1,
    gx2,
    gy2,
    gz: 0.03 * layerNum,
    info: {
      part_id: partId,
      layer_num: layerNum,
      z_mm: 0.03 * layerNum,
      vec_id: vecId,
      exec_order: vecId,
      zone: "core",
      is_spot: false,
      enabled: true,
      reverse_dir: false,
      island_id: 0,
      round_id: 0,
      x1: gx1 - cx,
      y1: gy1 - cy,
      x2: gx2 - cx,
      y2: gy2 - cy,
      gx1,
      gy1,
      gx2,
      gy2,
      length_mm: Math.hypot(gx2 - gx1, gy2 - gy1),
      power_w: 150,
      speed_or_dwell: 600,
      before_wait_s: 0,
      after_wait_s: 0,
    },
  };
}

test("distToSegmentSq2D handles interior, endpoint, and degenerate zero-length segments", () => {
  assert.equal(distToSegmentSq2D(1, 2, 0, 0, 4, 0), 4);
  assert.equal(distToSegmentSq2D(6, 0, 0, 0, 4, 0), 4);
  assert.equal(distToSegmentSq2D(3, 4, 0, 0, 0, 0), 25);
});

test("pointInRing2D and pointInLayoutPart respect inner holes", () => {
  const outer: [number, number][] = [[0, 0], [10, 0], [10, 10], [0, 10]];
  const hole: [number, number][] = [[3, 3], [7, 3], [7, 7], [3, 7]];
  assert.equal(pointInRing2D(5, 5, outer), true);
  assert.equal(pointInRing2D(0, 5, outer), true);
  assert.equal(pointInRing2D(12, 5, outer), false);

  const part: LayoutPartPreview = {
    part_id: 1,
    geometry_source: "cli",
    coordinate_mode: "override",
    melt_strategy: 1,
    cx_mm: 5,
    cy_mm: 5,
    layer_start: 1,
    layer_end: 2,
    status: "normal",
    polygons: [{ exterior: outer, holes: [hole] }],
  };
  assert.equal(pointInLayoutPart(1, 1, part), true);
  assert.equal(pointInLayoutPart(5, 5, part), false);
});

test("colorForVector handles all modes and zero-span ranges safely", () => {
  assert.deepEqual(colorForVector("zone", "contour", 100, 500, false, 1, 10, [100, 100], [500, 500], [0.001, 0.001]), ZONE_PALETTE.contour);
  for (const mode of ["power", "speed", "order"] as const) {
    const c = colorForVector(mode, "core", 100, 0.002, true, 1, 1, [100, 100], [500, 500], [0.002, 0.002]);
    assert.equal(c.length, 3);
    for (const ch of c) {
      assert.equal(Number.isFinite(ch), true);
      assert.equal(ch >= 0 && ch <= 1, true);
    }
  }
});

test("resolveRoiTargetSlice votes by hit count and falls back to nearest center", () => {
  const layerData = {
    project_dir: "demo",
    slices: [
      { part_id: 1, layer_num: 1, z_mm: 0.03, cx_mm: 0, cy_mm: 0, count: 0, source: "txt", coords: [], params: [], meta: [] },
      { part_id: 2, layer_num: 1, z_mm: 0.03, cx_mm: 20, cy_mm: 0, count: 0, source: "txt", coords: [], params: [], meta: [] },
    ],
    zone_labels: ["core"],
    stats: {
      total_vectors: 0, line_vectors: 0, spot_vectors: 0, total_jump_mm: 0,
      zone_counts: { contour: 0, core: 0, downskin: 0, upskin: 0, thinwall: 0, support: 0 },
      power_range: [0, 0], speed_range: [0, 0], dwell_range: [0, 0],
    },
  } as LayerQueryResponse;

  const hits = [makePick(2, 1, 1, 19, 0, 21, 0, 20, 0), makePick(2, 1, 2, 19, 1, 21, 1, 20, 0), makePick(1, 1, 1, -1, 0, 1, 0, 0, 0)];
  assert.equal(resolveRoiTargetSlice(layerData, 1, -1, 21, -1, 1, hits).targetPartId, 2);
  assert.equal(resolveRoiTargetSlice(layerData, 1, 18, 22, -1, 1, []).targetPartId, 2);
  assert.equal(resolveRoiTargetSlice(layerData, 1, -2, 2, -1, 1, []).targetPartId, 1);

  const rectRes = buildRectRoiFromDrag(layerData, 1, "single", hits, 18, -2, 22, 2);
  assert.equal(rectRes.roi.part_id, 2);
  assert.equal(rectRes.roi.xmin_mm, -2);
  assert.equal(rectRes.roi.xmax_mm, 2);
  assert.equal(rectRes.matched.length, 2);

  const polyRes = buildFinalizedPolygonRoi(layerData, 1, "single", hits, [[18, -2], [22, -2], [22, 2], [18, 2]]);
  assert.equal(polyRes.roi.part_id, 2);
  assert.equal(polyRes.matched.length, 2);
});

test("insertPolygonMidpointAfter and deletePolygonVertexAt enforce minimum triangle", () => {
  const tri: [number, number][] = [[0, 0], [4, 0], [0, 4]];
  assert.equal(deletePolygonVertexAt(tri, 0), null);
  const quad = insertPolygonMidpointAfter(tri, 0);
  assert.deepEqual(quad, [[0, 0], [2, 0], [4, 0], [0, 4]]);
  assert.deepEqual(deletePolygonVertexAt(quad, 1), tri);
});
