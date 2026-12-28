/**
 * 配置编辑器纯函数（`configHelpers.ts`）单元测试。
 */
import assert from "node:assert/strict";
import test from "node:test";
import {
  buildLayoutGeomKey,
  isFieldVisible,
  parseFloatListInput,
  parseIntListInput,
} from "../src/components/config/configHelpers.ts";
import type { ConfigFieldSchema, GlobalConfigForm, PartConfigForm } from "../src/types.ts";

test("parseFloatListInput and parseIntListInput parse clean values and fall back safely", () => {
  assert.deepEqual(parseFloatListInput("30, 40.5, bad, , 50", [30]), [30, 40.5, 50]);
  assert.deepEqual(parseFloatListInput(" , abc, NaN", [25]), [25]);
  assert.deepEqual(parseIntListInput("1, 2.5, 3, foo, -4"), [1, 3, -4]);
  assert.deepEqual(parseIntListInput(""), []);
});

test("isFieldVisible respects visible_when and showHidden override", () => {
  const field = {
    field: "spot_dwell_time_s",
    visible_when: { melt_strategy: [2, 3] },
  } as unknown as ConfigFieldSchema;
  const linePart = { melt_strategy: 1 } as PartConfigForm;
  const spotPart = { melt_strategy: 2 } as PartConfigForm;

  assert.equal(isFieldVisible(field, linePart, false), false);
  assert.equal(isFieldVisible(field, linePart, true), true);
  assert.equal(isFieldVisible(field, spotPart, false), true);
});

test("buildLayoutGeomKey ignores process power edits and reacts to geometry edits", () => {
  const gcfg = {
    base_plate_x_mm: 100,
    base_plate_y_mm: 100,
    layer_thickness_um: [30],
  } as GlobalConfigForm;
  const basePart = {
    part_id: 1,
    geometry_source: "rect",
    cli_file_path: "",
    support_cli_file_path: "",
    support_entity_ids: [],
    coordinate_mode: "override",
    cx_mm: 0,
    cy_mm: 0,
    sample_size_x_mm: 5,
    sample_size_y_mm: 5,
    layer_start: 1,
    layer_end: 2,
    melt_strategy: 1,
    rotate_angle_deg: 0,
    switch_contour: 1,
    contour_offset_mm: 0,
    switch_support: 0,
    gas_flow_angle_deg: 0,
    switch_upwind_sort: 1,
    power_hatch_w: 150,
  } as unknown as PartConfigForm;

  assert.equal(buildLayoutGeomKey("a.csv", null, [basePart]), "");
  const k1 = buildLayoutGeomKey("a.csv", gcfg, [basePart]);
  const kPowerChanged = buildLayoutGeomKey("a.csv", gcfg, [{ ...basePart, power_hatch_w: 220 }]);
  const kMoved = buildLayoutGeomKey("a.csv", gcfg, [{ ...basePart, cx_mm: 10 }]);
  assert.equal(k1, kPowerChanged);
  assert.notEqual(k1, kMoved);
});
