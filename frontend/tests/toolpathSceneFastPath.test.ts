import assert from "node:assert/strict";
import test from "node:test";
import { Group } from "three";

import {
  buildToolpathOrLayoutScene,
  recolorToolpathScene,
  updateLayoutSelectionMaterials,
} from "../src/components/viewport/buildToolpathScene.ts";
import type { LayerQueryResponse, LayoutPreviewResponse, ZoneKey } from "../src/types.ts";

const ALL_ZONES: Record<ZoneKey, boolean> = {
  contour: true,
  downskin: true,
  upskin: true,
  core: true,
  thinwall: true,
  support: true,
};

function makeSampleLayerData(): LayerQueryResponse {
  return {
    project_dir: "demo",
    zone_labels: ["contour", "core", "downskin", "upskin", "thinwall", "support"],
    slices: [
      {
        part_id: 1,
        layer_num: 1,
        z_mm: 0.03,
        cx_mm: 0,
        cy_mm: 0,
        source: "csv",
        count: 1,
        coords: [0, 0, 2, 0],
        params: [100, 500, 0, 0],
        meta: [1, 1, 0, 0, 0, 0],
        flags: [1],
      },
      {
        part_id: 1,
        layer_num: 2,
        z_mm: 0.06,
        cx_mm: 0,
        cy_mm: 0,
        source: "csv",
        count: 2,
        coords: [0, 0, 2, 0, 1, 1, 1, 1],
        params: [200, 600, 0, 0, 120, 0.002, 0, 0],
        meta: [1, 1, 1, 0, 0, 0, 2, 2, 1, 1, 0, 0],
        flags: [1, 1],
      },
    ],
    stats: {
      total_vectors: 3,
      line_vectors: 2,
      spot_vectors: 1,
      total_jump_mm: 0,
      zone_counts: { contour: 1, core: 2, downskin: 0, upskin: 0, thinwall: 0, support: 0 },
      power_range: [100, 200],
      speed_range: [500, 600],
      dwell_range: [0.002, 0.002],
    },
  };
}

test("buildToolpathOrLayoutScene preallocates TypedArrays and keeps hidden layers toggleable", () => {
  const wg = new Group();
  const ld = makeSampleLayerData();
  const built = buildToolpathOrLayoutScene({
    worldGroup: wg,
    displayMode: "toolpath",
    layoutPreview: null,
    layoutPartGroups: new Map(),
    layerData: ld,
    stackMode: "cutaway3d",
    activeLayer: 2,
    lowerOpacity: 0.2,
    lowerContourOnly: true,
    colorMode: "zone",
    visibleZones: ALL_ZONES,
    showSpots: false,
    showJumps: false,
    showArrows: false,
    spotTex: null,
    pickedInfoMap: new Map(),
  });

  assert.ok(built.topLinesObj);
  assert.ok(built.topSpotsObj);
  assert.ok(built.topJumpsObj);
  assert.ok(built.topArrowsObj);
  assert.ok(built.lowerLinesObj);
  assert.equal(built.topSpotsObj.visible, false);
  assert.equal(built.topJumpsObj.visible, false);
  assert.equal(built.topArrowsObj.visible, false);
  assert.ok(built.topLinesObj.geometry.getAttribute("position").array instanceof Float32Array);
  assert.equal(built.topLinesObj.geometry.getAttribute("position").count, 2);
  assert.equal(built.colorTargets.topLines.length, 2);
  assert.equal(built.colorTargets.topSpots.length, 2);
  assert.equal(built.colorTargets.lowerLines.length, 2);
});

test("recolorToolpathScene updates color arrays in-place for colorMode and arrow gradient", () => {
  const wg = new Group();
  const ld = makeSampleLayerData();
  const built = buildToolpathOrLayoutScene({
    worldGroup: wg,
    displayMode: "toolpath",
    layoutPreview: null,
    layoutPartGroups: new Map(),
    layerData: ld,
    stackMode: "cutaway3d",
    activeLayer: 2,
    lowerOpacity: 0.2,
    lowerContourOnly: true,
    colorMode: "zone",
    visibleZones: ALL_ZONES,
    showSpots: true,
    showJumps: false,
    showArrows: false,
    spotTex: null,
    pickedInfoMap: new Map(),
  });
  const colAttr = built.topLinesObj!.geometry.getAttribute("color");
  const prevR0 = colAttr.array[0];

  recolorToolpathScene(built, ld, "power", false);
  assert.notEqual(colAttr.array[0], prevR0);
  const flatR0 = colAttr.array[0];
  const flatR1 = colAttr.array[3];
  assert.equal(flatR0, flatR1);

  recolorToolpathScene(built, ld, "power", true);
  assert.ok(colAttr.array[0] < flatR0);
  assert.ok(colAttr.array[3] >= flatR1);
});

test("updateLayoutSelectionMaterials toggles highlight without rebuilding geometries", () => {
  const wg = new Group();
  const preview: LayoutPreviewResponse = {
    base_plate_x_mm: 100,
    base_plate_y_mm: 100,
    has_severe_collision: false,
    collisions: [],
    xy_only: [],
    out_of_bounds: [],
    summary: "ok",
    parts: [
      {
        part_id: 1,
        cx_mm: -10,
        cy_mm: 0,
        layer_start: 1,
        layer_end: 2,
        status: "ok",
        polygons: [{ exterior: [[-12, -2], [-8, -2], [-8, 2], [-12, 2]], holes: [] }],
      },
      {
        part_id: 2,
        cx_mm: 10,
        cy_mm: 0,
        layer_start: 1,
        layer_end: 2,
        status: "xy_only",
        polygons: [{ exterior: [[8, -2], [12, -2], [12, 2], [8, 2]], holes: [] }],
      },
    ],
  };
  const built = buildToolpathOrLayoutScene({
    worldGroup: wg,
    displayMode: "layout",
    layoutPreview: preview,
    selectedLayoutPartId: 1,
    layoutPartGroups: new Map(),
    layerData: null,
    stackMode: "single",
    activeLayer: 1,
    lowerOpacity: 0.2,
    lowerContourOnly: false,
    colorMode: "zone",
    visibleZones: ALL_ZONES,
    showSpots: true,
    showJumps: false,
    showArrows: true,
    spotTex: null,
    pickedInfoMap: new Map(),
  });
  const p1 = built.layoutPartStyles.get(1)!;
  const p2 = built.layoutPartStyles.get(2)!;
  assert.equal(p1.fillMats[0].opacity, 0.42);
  assert.equal(p1.edgeMats[0].color.getHex(), 0xf59e0b);
  assert.equal(p2.fillMats[0].opacity, 0.26);

  updateLayoutSelectionMaterials(built.layoutPartStyles, 2);
  assert.equal(p1.fillMats[0].opacity, 0.26);
  assert.equal(p1.edgeMats[0].color.getHex(), p1.baseColor);
  assert.equal(p2.fillMats[0].opacity, 0.42);
  assert.equal(p2.edgeMats[0].color.getHex(), 0xf59e0b);
});
