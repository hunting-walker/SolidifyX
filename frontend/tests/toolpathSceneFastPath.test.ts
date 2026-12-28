import assert from "node:assert/strict";
import test from "node:test";
import { type BufferAttribute, Group } from "three";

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
        coords: new Float32Array([0, 0, 2, 0]),
        params: new Float32Array([100, 500, 0, 0]),
        meta: new Int32Array([1, 1, 0, 0, 0, 0]),
        flags: new Uint8Array([1]),
      },
      {
        part_id: 1,
        layer_num: 2,
        z_mm: 0.06,
        cx_mm: 0,
        cy_mm: 0,
        source: "csv",
        count: 3,
        coords: new Float32Array([0, 0, 2, 0, 1, 1, 1, 1, 2, 0, 4, 0]),
        params: new Float32Array([200, 600, 0, 0, 120, 0.002, 0, 0, 180, 550, 0, 0]),
        meta: new Int32Array([1, 1, 1, 0, 0, 0, 2, 2, 1, 1, 0, 0, 3, 3, 1, 0, 0, 0]),
        flags: new Uint8Array([1, 1, 0]),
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
  assert.equal(built.topLinesObj.geometry.getAttribute("position").count, 4);
  assert.equal(built.colorTargets.topLines.length, 4);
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
  const colAttr = built.topLinesObj!.geometry.getAttribute("color") as BufferAttribute;
  const spotColAttr = built.topSpotsObj!.geometry.getAttribute("color") as BufferAttribute;
  const lowColAttr = built.lowerLinesObj!.geometry.getAttribute("color") as BufferAttribute;
  const prevR0 = colAttr.array[0];
  const prevSpotR0 = spotColAttr.array[0];
  const prevLowR0 = lowColAttr.array[0];
  const prevVer = colAttr.version;

  recolorToolpathScene(built, ld, "power", false);
  assert.notEqual(colAttr.array[0], prevR0);
  assert.notEqual(lowColAttr.array[0], prevLowR0);
  assert.ok(colAttr.version > prevVer);
  // Disabled second line (vertices 2 & 3 -> index 6,7,8) must stay gray
  assert.ok(Math.abs(colAttr.array[6] - 0.34) < 1e-4);
  assert.ok(Math.abs(colAttr.array[7] - 0.38) < 1e-4);
  const flatR0 = colAttr.array[0];
  const flatR1 = colAttr.array[3];
  assert.equal(flatR0, flatR1);

  recolorToolpathScene(built, ld, "speed", true);
  assert.notEqual(spotColAttr.array[0], prevSpotR0);
  recolorToolpathScene(built, ld, "power", true);
  assert.ok(colAttr.array[0] < flatR0);
  assert.ok(colAttr.array[3] >= flatR1);
});

test("updateLayoutSelectionMaterials toggles highlight and edgeGroup z-order without rebuilding geometries", () => {
  const wg = new Group();
  const preview: LayoutPreviewResponse = {
    csv_path: "demo.csv",
    base_plate_x_mm: 100,
    base_plate_y_mm: 100,
    has_severe_collision: false,
    collisions: [],
    xy_only: [],
    out_of_bounds: [],
    summary: "ok",
    floating_z_warning: "",
    parts: [
      {
        part_id: 1,
        geometry_source: "rect",
        melt_strategy: 1,
        cx_mm: -10,
        cy_mm: 0,
        layer_start: 1,
        layer_end: 2,
        status: "normal",
        polygons: [{ exterior: [[-12, -2], [-8, -2], [-8, 2], [-12, 2]], holes: [] }],
      },
      {
        part_id: 2,
        geometry_source: "rect",
        melt_strategy: 1,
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
  assert.equal(p1.edgeGroup!.position.z, 0.03);
  assert.equal(p2.fillMats[0].opacity, 0.26);
  assert.equal(p2.edgeGroup!.position.z, 0);

  updateLayoutSelectionMaterials(built.layoutPartStyles, 2);
  assert.equal(p1.fillMats[0].opacity, 0.26);
  assert.equal(p1.edgeMats[0].color.getHex(), p1.baseColor);
  assert.equal(p1.edgeGroup!.position.z, 0);
  assert.equal(p2.fillMats[0].opacity, 0.42);
  assert.equal(p2.edgeMats[0].color.getHex(), 0xf59e0b);
  assert.equal(p2.edgeGroup!.position.z, 0.03);
});
