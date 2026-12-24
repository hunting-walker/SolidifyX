/**
 * ROI 局部几何工具（`roiGeometry.ts`）纯逻辑单元测试。
 */
import assert from "node:assert/strict";
import test from "node:test";
import {
  computePolygonBounds,
  normalizeRoiBounds,
  pointInRoiLocal,
  rectToPolygon,
  round3,
  vectorMatchesRoiLocal,
} from "../src/components/viewport/roiGeometry.ts";
import type { PickedVectorInfo, RoiBoxLocal } from "../src/types.ts";

function makeVec(
  x1: number,
  y1: number,
  x2: number,
  y2: number,
  isSpot = false
): PickedVectorInfo {
  return {
    part_id: 1,
    layer_num: 1,
    z_mm: 0.03,
    vec_id: 1,
    exec_order: 1,
    zone: "core",
    is_spot: isSpot,
    enabled: true,
    reverse_dir: false,
    island_id: 0,
    round_id: 0,
    x1,
    y1,
    x2,
    y2,
    gx1: x1,
    gy1: y1,
    gx2: x2,
    gy2: y2,
    length_mm: isSpot ? 0 : Math.hypot(x2 - x1, y2 - y1),
    power_w: 150,
    speed_or_dwell: isSpot ? 0.002 : 600,
    before_wait_s: 0,
    after_wait_s: 0,
  };
}

test("round3 eliminates negative zero and rounds to micron precision", () => {
  assert.equal(Object.is(round3(-0), 0), true);
  assert.equal(Object.is(round3(-0.0001), 0), true);
  assert.equal(round3(1.23456), 1.235);
  assert.equal(round3(-2.3454), -2.345);
});

test("computePolygonBounds handles normal and empty inputs", () => {
  assert.deepEqual(computePolygonBounds([]), {
    xmin_mm: -2,
    xmax_mm: 2,
    ymin_mm: -2,
    ymax_mm: 2,
  });
  assert.deepEqual(
    computePolygonBounds([
      [1.2345, -3.5],
      [-0.25, 4.1234],
      [2.0, 0.0],
    ]),
    { xmin_mm: -0.25, xmax_mm: 2, ymin_mm: -3.5, ymax_mm: 4.123 }
  );
});

test("rectToPolygon and normalizeRoiBounds handle inverted coords and polygons", () => {
  const rect: RoiBoxLocal = {
    part_id: 1,
    layer_num: 1,
    shape: "rect",
    xmin_mm: 5,
    xmax_mm: -2,
    ymin_mm: 3.1236,
    ymax_mm: 1,
  };
  assert.deepEqual(normalizeRoiBounds(rect), {
    part_id: 1,
    layer_num: 1,
    shape: "rect",
    xmin_mm: -2,
    xmax_mm: 5,
    ymin_mm: 1,
    ymax_mm: 3.124,
  });
  assert.deepEqual(rectToPolygon(rect), [
    [-2, 1],
    [5, 1],
    [5, 3.124],
    [-2, 3.124],
  ]);

  const poly: RoiBoxLocal = {
    part_id: 1,
    layer_num: 1,
    shape: "polygon",
    xmin_mm: 0,
    xmax_mm: 0,
    ymin_mm: 0,
    ymax_mm: 0,
    polygon_xy_mm: [
      [-1.0004, -1],
      [2.0006, -1],
      [1, 3],
    ],
  };
  const normPoly = normalizeRoiBounds(poly);
  assert.equal(normPoly.xmin_mm, -1);
  assert.equal(normPoly.xmax_mm, 2.001);
  assert.equal(normPoly.ymax_mm, 3);
});

test("pointInRoiLocal handles rect and concave U-shaped polygon", () => {
  const uRoi: RoiBoxLocal = {
    part_id: 1,
    layer_num: 1,
    shape: "polygon",
    xmin_mm: 0,
    xmax_mm: 6,
    ymin_mm: 0,
    ymax_mm: 4,
    polygon_xy_mm: [
      [0, 0],
      [6, 0],
      [6, 4],
      [4, 4],
      [4, 2],
      [2, 2],
      [2, 4],
      [0, 4],
    ],
  };
  assert.equal(pointInRoiLocal(1, 3, uRoi), true);
  assert.equal(pointInRoiLocal(5, 3, uRoi), true);
  assert.equal(pointInRoiLocal(3, 3, uRoi), false); // U 形凹槽空腔
  assert.equal(pointInRoiLocal(3, 1, uRoi), true);
  assert.equal(pointInRoiLocal(0, 2, uRoi), true); // 边界容差命中
});

test("vectorMatchesRoiLocal supports midpoint, any_endpoint, intersects_box, and spots", () => {
  const box: RoiBoxLocal = {
    part_id: 1,
    layer_num: 1,
    shape: "rect",
    xmin_mm: -1,
    xmax_mm: 1,
    ymin_mm: -1,
    ymax_mm: 1,
  };
  // 两端点都在盒外，但线段横穿矩形
  const crossing = makeVec(-5, 0, 5, 0);
  assert.equal(vectorMatchesRoiLocal(crossing, box, "midpoint"), true);
  assert.equal(vectorMatchesRoiLocal(crossing, box, "any_endpoint"), false);
  assert.equal(vectorMatchesRoiLocal(crossing, box, "intersects_box"), true);

  // 两端点在外且斜切角部（中点不在盒内，但线段相交）
  const cornerClip = makeVec(-1.5, 0.5, -0.5, 1.5);
  assert.equal(vectorMatchesRoiLocal(cornerClip, box, "midpoint"), true);
  const cornerFar = makeVec(-1.2, 0.4, 0.4, 1.8);
  assert.equal(vectorMatchesRoiLocal(cornerFar, box, "midpoint"), false);
  assert.equal(vectorMatchesRoiLocal(cornerFar, box, "any_endpoint"), false);
  assert.equal(vectorMatchesRoiLocal(cornerFar, box, "intersects_box"), true);

  // 点熔向量
  assert.equal(vectorMatchesRoiLocal(makeVec(0, 0, 0, 0, true), box, "intersects_box"), true);
  assert.equal(vectorMatchesRoiLocal(makeVec(2, 0, 2, 0, true), box, "intersects_box"), false);
});
