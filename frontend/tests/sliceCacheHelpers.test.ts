import assert from "node:assert/strict";
import test from "node:test";

import { assembleLayerResponse, touchAndPutSliceCache } from "../src/hooks/sliceCacheHelpers.ts";
import type { LayerSliceCompact, ZoneKey } from "../src/types.ts";

const ZONE_LABELS: ZoneKey[] = ["contour", "core", "downskin", "upskin", "thinwall", "support"];

function makeSlice(part_id: number, layer_num: number): LayerSliceCompact {
  return {
    part_id,
    layer_num,
    z_mm: layer_num * 0.03,
    cx_mm: 0,
    cy_mm: 0,
    source: "csv",
    count: 1,
    coords: new Float32Array([0, 0, 1, 0]),
    params: new Float32Array([100, 500, 0, 0]),
    meta: new Int32Array([1, 1, 0, 0, 0, 0]),
    flags: new Uint8Array([1]),
  };
}

test("touchAndPutSliceCache preserves entire active cutaway window under LRU eviction", () => {
  const cache = new Map<string, LayerSliceCompact[]>();
  // Pre-fill 200 entries with 101:contour..149:contour at the oldest front (reproducing the P0 jump scenario)
  for (let k = 101; k <= 149; k++) {
    cache.set(`${k}:contour`, [makeSlice(1, k)]);
  }
  for (let k = 1; k <= 100; k++) {
    cache.set(`${k}:contour`, [makeSlice(1, k)]);
  }
  for (let k = 152; k <= 202; k++) {
    cache.set(`${k}:full`, [makeSlice(1, k)]);
  }
  assert.equal(cache.size, 200);

  // Active window at layer 151 is [102..151]; 150:contour and 151:full are newly fetched (not yet in cache)
  const activeKeys: string[] = [];
  for (let k = 102; k <= 149; k++) activeKeys.push(`${k}:contour`);
  activeKeys.push("150:contour", "151:full");

  touchAndPutSliceCache(
    cache,
    activeKeys,
    [
      ["150:contour", [makeSlice(1, 150)]],
      ["151:full", [makeSlice(1, 151)]],
    ],
    200
  );

  assert.equal(cache.size, 200);
  // Every active key in [102..151] must remain present
  for (const key of activeKeys) {
    assert.ok(cache.has(key), `active key evicted: ${key}`);
  }
  // Oldest two non-active keys (101:contour and 1:contour) must be evicted
  assert.equal(cache.has("101:contour"), false);
  assert.equal(cache.has("1:contour"), false);
});

test("assembleLayerResponse computes exact multi-part stats with disabled and spot vectors", () => {
  const slices: LayerSliceCompact[] = [
    {
      part_id: 1,
      layer_num: 1,
      z_mm: 0.03,
      cx_mm: 0,
      cy_mm: 0,
      source: "csv",
      count: 3,
      coords: new Float32Array([
        0, 0, 2, 0,      // active line (contour)
        10, 0, 12, 0,    // disabled line
        5, 0, 5, 0,      // active spot (core), jump from (2,0) to (5,0) = 3.0mm
      ]),
      params: new Float32Array([
        120, 600, 0, 0,
        999, 999, 0, 0,
        80, 0.0025, 0, 0,
      ]),
      meta: new Int32Array([
        1, 1, 0, 0, 0, 0,
        2, 2, 1, 0, 0, 0,
        3, 3, 1, 1, 0, 0,
      ]),
      flags: new Uint8Array([1, 0, 1]),
    },
    {
      part_id: 2,
      layer_num: 1,
      z_mm: 0.03,
      cx_mm: 20,
      cy_mm: 0,
      source: "txt",
      count: 2,
      coords: new Float32Array([
        0, 0, 1, 0,      // active line (core)
        1, 4, 2, 4,      // active line (core), jump from (1,0) to (1,4) = 4.0mm
      ]),
      params: new Float32Array([
        200, 800, 0, 0,
        150, 700, 0, 0,
      ]),
      meta: new Int32Array([
        1, 1, 1, 0, 0, 0,
        2, 2, 1, 0, 0, 0,
      ]),
      flags: new Uint8Array([1, 1]),
    },
  ];

  const res = assembleLayerResponse("proj", ZONE_LABELS, slices);
  assert.equal(res.stats.total_vectors, 4);
  assert.equal(res.stats.line_vectors, 3);
  assert.equal(res.stats.spot_vectors, 1);
  assert.equal(res.stats.disabled_vectors, 1);
  assert.equal(res.stats.total_jump_mm, 7);
  assert.deepEqual(res.stats.zone_counts, {
    contour: 1, core: 3, downskin: 0, upskin: 0, thinwall: 0, support: 0,
  });
  assert.deepEqual(res.stats.power_range, [80, 200]);
  assert.deepEqual(res.stats.speed_range, [600, 800]);
  assert.deepEqual(res.stats.dwell_range, [0.0025, 0.0025]);
});
