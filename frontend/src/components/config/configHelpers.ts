/**
 * 配置编辑器纯函数辅助集：浮点/整数列表草稿解析、字段动态显隐判断与排布几何签名生成。
 */
import type { ConfigFieldSchema, GlobalConfigForm, PartConfigForm } from "../../types";

export function parseFloatListInput(raw: string, fallback: number[]): number[] {
  const arr = raw
    .split(",")
    .map((s) => s.trim())
    .filter((s) => s !== "")
    .map((s) => Number(s))
    .filter((n) => Number.isFinite(n));
  return arr.length > 0 ? arr : fallback;
}

export function parseIntListInput(raw: string): number[] {
  return raw
    .split(",")
    .map((s) => s.trim())
    .filter((s) => s !== "")
    .map((s) => Number(s))
    .filter((n) => Number.isInteger(n));
}

export function isFieldVisible(
  f: ConfigFieldSchema,
  part: PartConfigForm,
  showHidden: boolean
): boolean {
  if (showHidden || !f.visible_when) return true;
  const rec = part as unknown as Record<string, unknown>;
  for (const [depKey, allowed] of Object.entries(f.visible_when)) {
    const val = rec[depKey];
    if (!allowed.includes(val as string | number)) return false;
  }
  return true;
}

export function buildLayoutGeomKey(
  csvPath: string,
  globalCfg: GlobalConfigForm | null,
  parts: PartConfigForm[]
): string {
  if (!globalCfg) return "";
  return JSON.stringify({
    csvPath,
    bx: globalCfg.base_plate_x_mm,
    by: globalCfg.base_plate_y_mm,
    lt: globalCfg.layer_thickness_um,
    parts: parts.map((p) => [
      p.part_id,
      p.geometry_source,
      p.cli_file_path,
      p.support_cli_file_path,
      p.support_entity_ids,
      p.coordinate_mode,
      p.cx_mm,
      p.cy_mm,
      p.sample_size_x_mm,
      p.sample_size_y_mm,
      p.layer_start,
      p.layer_end,
      p.melt_strategy,
      p.rotate_angle_deg,
      p.switch_contour,
      p.contour_offset_mm,
      p.switch_support,
      p.gas_flow_angle_deg,
      p.switch_upwind_sort,
    ]),
  });
}
