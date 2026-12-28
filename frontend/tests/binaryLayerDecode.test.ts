import assert from "node:assert/strict";
import test from "node:test";

import { decodeCompactLayersBinary } from "../src/api.ts";

function buildSfx1Frame(
  slices: Array<{
    part_id: number;
    layer_num: number;
    z_mm: number;
    cx_mm: number;
    cy_mm: number;
    source: string;
    coords: number[];
    params: number[];
    meta: number[];
    flags: number[];
  }>
): ArrayBuffer {
  const headerObj = {
    project_dir: "demo",
    zone_labels: ["contour", "core", "downskin", "upskin", "thinwall", "support"],
    stats: {
      total_vectors: slices.reduce((a, s) => a + s.flags.length, 0),
      line_vectors: slices.reduce((a, s) => a + s.flags.length, 0),
      spot_vectors: 0,
      disabled_vectors: 0,
      total_jump_mm: 0,
      zone_counts: { contour: 0, core: 0, downskin: 0, upskin: 0, thinwall: 0, support: 0 },
      power_range: [100, 200],
      speed_range: [500, 700],
      dwell_range: [0, 0],
    },
    slices: slices.map((s) => ({
      part_id: s.part_id,
      layer_num: s.layer_num,
      z_mm: s.z_mm,
      cx_mm: s.cx_mm,
      cy_mm: s.cy_mm,
      source: s.source,
      count: s.flags.length,
    })),
  };
  const hdrBytes = new TextEncoder().encode(JSON.stringify(headerObj));
  const hdrPad = (4 - (hdrBytes.length % 4)) % 4;
  let totalLen = 8 + hdrBytes.length + hdrPad;
  for (const s of slices) {
    const cnt = s.flags.length;
    totalLen += cnt * 16 + cnt * 16 + cnt * 24 + cnt + ((4 - (cnt % 4)) % 4);
  }
  const buf = new ArrayBuffer(totalLen);
  const bytes = new Uint8Array(buf);
  const view = new DataView(buf);
  bytes[0] = 0x53; // S
  bytes[1] = 0x46; // F
  bytes[2] = 0x58; // X
  bytes[3] = 0x31; // 1
  view.setUint32(4, hdrBytes.length, true);
  bytes.set(hdrBytes, 8);
  let off = 8 + hdrBytes.length + hdrPad;
  for (const s of slices) {
    const cnt = s.flags.length;
    new Float32Array(buf, off, cnt * 4).set(s.coords);
    off += cnt * 16;
    new Float32Array(buf, off, cnt * 4).set(s.params);
    off += cnt * 16;
    new Int32Array(buf, off, cnt * 6).set(s.meta);
    off += cnt * 24;
    new Uint8Array(buf, off, cnt).set(s.flags);
    off += cnt + ((4 - (cnt % 4)) % 4);
  }
  return buf;
}

test("decodeCompactLayersBinary unpacks multiple odd-count aligned slices", () => {
  const buf = buildSfx1Frame([
    {
      part_id: 1,
      layer_num: 1,
      z_mm: 0.03,
      cx_mm: 1,
      cy_mm: 2,
      source: "csv",
      coords: [0, 0, 1.5, 0],
      params: [120, 600, 0, 0.001],
      meta: [1, 1, 0, 0, 0, 0],
      flags: [1],
    },
    {
      part_id: 1,
      layer_num: 2,
      z_mm: 0.06,
      cx_mm: 1,
      cy_mm: 2,
      source: "txt",
      coords: [0, 0, 1, 0, 1, 0, 2, 0, 2, 0, 2, 0],
      params: [100, 500, 0, 0, 150, 700, 0, 0, 90, 0.002, 0, 0],
      meta: [1, 1, 1, 0, 0, 0, 2, 2, 1, 0, 0, 0, 3, 3, 1, 1, 0, 0],
      flags: [1, 3, 0],
    },
  ]);

  const decoded = decodeCompactLayersBinary(buf);
  assert.equal(decoded.project_dir, "demo");
  assert.equal(decoded.slices.length, 2);
  assert.equal(decoded.slices[0].count, 1);
  assert.ok(decoded.slices[0].coords instanceof Float32Array);
  assert.equal(decoded.slices[0].coords[2], 1.5);
  assert.equal(decoded.slices[1].count, 3);
  assert.deepEqual(Array.from(decoded.slices[1].flags!), [1, 3, 0]);
  assert.equal(decoded.slices[1].params[4], 150);
  assert.equal(decoded.slices[1].meta[15], 1);
});

test("decodeCompactLayersBinary rejects invalid magic header", () => {
  const bad = new Uint8Array([0x41, 0x42, 0x43, 0x44, 0, 0, 0, 0]).buffer;
  assert.throws(() => decodeCompactLayersBinary(bad), /魔数/);
});
