/** 视口与渲染基础枚举类型 */
export type ViewMode = "2d" | "3d";
export type StackMode = "cutaway3d" | "single" | "range";
export type ColorMode = "zone" | "power" | "speed" | "order";
export type CameraPreset = "iso" | "top" | "front" | "right" | "fit";

/** 6 大工艺特征分区键（与后端 `ZONE_CODES` 一一对应） */
export type ZoneKey = "contour" | "core" | "downskin" | "upskin" | "thinwall" | "support";

export interface HealthInfo {
  status: string;
  version: string;
  title: string;
  initial_project_dir: string | null;
  cwd: string;
  default_template_csv?: string;
  samples_dir?: string;
  user_home_dir?: string;
}

export interface FsBookmark {
  label: string;
  path: string;
}

export interface FsEntry {
  name: string;
  path: string;
  kind: "dir" | "file";
  is_project?: boolean;
  ext?: string;
  size_bytes?: number;
}

export interface FsListResponse {
  current_path: string;
  parent_path: string | null;
  is_current_project: boolean;
  warning?: string;
  bookmarks: FsBookmark[];
  entries: FsEntry[];
  truncated?: boolean;
  total_entries?: number;
}

export interface LayoutPolygon {
  exterior: [number, number][];
  holes: [number, number][][];
}

export interface LayoutPartPreview {
  part_id: number;
  geometry_source: string;
  coordinate_mode?: "keep_magics" | "override";
  melt_strategy: number;
  cx_mm: number;
  cy_mm: number;
  layer_start: number;
  layer_end: number;
  status: "normal" | "xy_only" | "collision" | "out_of_bounds";
  gas_flow_angle_deg?: number;
  switch_upwind_sort?: number;
  polygons: LayoutPolygon[];
}

export interface LayoutPreviewResponse {
  csv_path: string;
  base_plate_x_mm: number;
  base_plate_y_mm: number;
  has_severe_collision: boolean;
  summary: string;
  floating_z_warning: string;
  collisions: { part_a: number; part_b: number; area_mm2: number }[];
  xy_only: { part_a: number; part_b: number; area_mm2: number }[];
  out_of_bounds: { part_id: number; reason: string }[];
  parts: LayoutPartPreview[];
}

export interface AuditReport {
  passed: boolean;
  checked_files: number;
  total_vectors: number;
  line_vectors: number;
  spot_vectors: number;
  errors: string[];
  warnings: string[];
}

export interface ManifestPartMeta {
  part_id: number;
  cx_mm: number;
  cy_mm: number;
  layer_start: number;
  layer_end: number;
  geometry_source: string;
  pure_scan_mode?: "adaptive" | "full_spot" | "full_line";
  min_spot_dwell_s: number;
  gas_flow_angle_deg?: number;
  switch_upwind_sort?: number;
  global_bounds_mm: [number, number, number, number];
}

export interface ProjectOpenResponse {
  project_dir: string;
  project_name: string;
  manifest: {
    schema_version: string;
    base_plate_x_mm: number;
    base_plate_y_mm: number;
    time_decimal_places: number;
    total_layers: number;
    layer_thickness_um: number[];
    parts: Record<string, ManifestPartMeta>;
  };
  audit_report: AuditReport;
  layer_z_mm: Record<string, number>;
  available_layers_by_part: Record<string, number[]>;
  editable_csv_layers: Record<string, number[]>;
  supports_region_replan?: boolean;
  replan_unavailable_reason?: string;
}

/**
 * 单零件单层的零抽稀紧凑轨迹数据包（减少 JSON 序列化体积）。
 * 每条向量（索引 `i` in `0..count-1`）在各扁平数组中的步长布局：
 * - `coords` (步长 4): `[x1, y1, x2, y2]`（零件局部坐标 mm）
 * - `params` (步长 4): `[power_w, speed_or_dwell, before_wait_s, after_wait_s]`
 * - `meta`   (步长 6): `[vec_id, exec_order, zone_code, is_spot(0/1), island_id, round_id]`
 * - `flags`  (步长 1): 位掩码，bit0=enabled，bit1=reverse_dir
 */
export interface LayerSliceCompact {
  part_id: number;
  layer_num: number;
  z_mm: number;
  cx_mm: number;
  cy_mm: number;
  source: string;
  count: number;
  coords: number[];
  params: number[];
  meta: number[];
  flags?: number[];
}

export interface LayerQueryResponse {
  project_dir: string;
  zone_labels: ZoneKey[];
  slices: LayerSliceCompact[];
  stats: {
    total_vectors: number;
    line_vectors: number;
    spot_vectors: number;
    disabled_vectors?: number;
    total_jump_mm: number;
    zone_counts: Record<ZoneKey, number>;
    power_range: [number, number];
    speed_range: [number, number];
    dwell_range: [number, number];
  };
}

export interface LogEntry {
  id: number;
  ts: string;
  level: "INFO" | "WARN" | "ERROR";
  message: string;
}

export interface PickedVectorInfo {
  part_id: number;
  layer_num: number;
  z_mm: number;
  vec_id: number;
  exec_order: number;
  zone: ZoneKey;
  is_spot: boolean;
  enabled?: boolean;
  reverse_dir?: boolean;
  island_id: number;
  round_id: number;
  x1: number;
  y1: number;
  x2: number;
  y2: number;
  gx1: number;
  gy1: number;
  gx2: number;
  gy2: number;
  length_mm: number;
  power_w: number;
  speed_or_dwell: number;
  before_wait_s: number;
  after_wait_s: number;
}

export interface PresetOption {
  key: string;
  label: string;
  builtin?: boolean;
  slug?: string;
  description?: string;
  base_preset?: string;
  updated_at?: string;
  defaults?: Record<string, unknown>;
  fields?: Record<string, unknown>;
}

export interface ViewportPreferences {
  view_mode: ViewMode;
  stack_mode: StackMode;
  color_mode: ColorMode;
  z_scale: number;
  ghost_prev: boolean;
  lower_opacity: number;
  lower_contour_only: boolean;
  show_spots: boolean;
  show_jumps: boolean;
  show_arrows: boolean;
  show_chamber_envelope: boolean;
}

export interface ServerPreferences {
  default_port: number;
  open_browser: boolean;
  log_level: "DEBUG" | "INFO" | "WARNING" | "ERROR";
}

export interface UserPreferences {
  schema_version: string;
  default_output_dir: string;
  last_browse_dir: string;
  path_mode: "relative" | "absolute";
  allow_collision: boolean;
  export_all_semantics: boolean;
  sidebar_width: number;
  viewport: ViewportPreferences;
  server: ServerPreferences;
}

export interface RecentEntry {
  path: string;
  name: string;
  opened_at: string;
  exists: boolean;
}

export interface RecentState {
  projects: RecentEntry[];
  csvs: RecentEntry[];
}

export interface UserStateResponse {
  user_home_dir: string;
  logs_dir: string;
  preferences: UserPreferences;
  recent: RecentState;
}

export interface PresetBundleResponse {
  solidifyx_preset_bundle: string;
  preset: {
    slug: string;
    label: string;
    description?: string;
    base_preset?: string;
    fields: Record<string, unknown>;
  };
}

export interface CliInspectResponse {
  file_path: string;
  is_binary: boolean;
  units_mm: number;
  layer_count: number;
  z_min_mm: number;
  z_max_mm: number;
  inferred_thickness_um: number;
  xy_bounds_mm: [number, number, number, number];
  size_x_mm: number;
  size_y_mm: number;
  closed_entity_ids: number[];
  has_open_polylines: boolean;
  has_hatches: boolean;
  is_floating_z: boolean;
  suggested_support_cli: string;
}

export interface GlobalConfigForm {
  base_plate_x_mm: number;
  base_plate_y_mm: number;
  layer_thickness_um: number[];
  wait_before_layer_s: number[];
  wait_after_layer_s: number[];
  time_decimal_places: number;
  empty_layer_policy: "placeholder" | "error";
  visualize_max_dpi: number;
}

export interface PartConfigForm {
  part_id: number;
  laser_no: number;
  geometry_source: "cli" | "rect";
  cli_file_path: string;
  support_cli_file_path: string;
  support_entity_ids: number[];
  coordinate_mode: "keep_magics" | "override";
  cx_mm: number;
  cy_mm: number;
  layer_start: number;
  layer_end: number;
  sample_size_x_mm: number;
  sample_size_y_mm: number;
  melt_strategy: number;
  line_interlace_mode: "sequential" | "halving";
  pure_scan_mode: "adaptive" | "full_spot" | "full_line";
  power_hatch_w: number;
  scan_speed_hatch_mm_s: number;
  line_offset_hatch_mm: number;
  line_order_hatch: number;
  rotate_angle_deg: number;
  switch_interlayer_rotate: number;
  interlayer_rotate_step_deg: number;
  interlayer_offset_x_mm: number;
  interlayer_offset_y_mm: number;
  spot_dwell_time_s: number[];
  spot_offset_x_mm: number;
  spot_offset_y_mm: number;
  spot_order_x: number;
  spot_order_y: number;
  wait_before_melt_s: number;
  wait_after_melt_s: number;
  wait_after_round_s: number;
  switch_contour: number;
  power_contour_w: number;
  scan_speed_contour_mm_s: number;
  contour_offset_mm: number;
  beam_compensation_mm: number;
  contour_loops: number;
  contour_spacing_mm: number;
  contour_hatch_overlap_mm: number;
  contour_seam_shift: number;
  contour_order: "before_hatch" | "after_hatch";
  switch_support: number;
  power_support_w: number;
  scan_speed_support_mm_s: number;
  support_mesh_number_x: number;
  support_mesh_number_y: number;
  switch_adaptive_zoning: number;
  downskin_layers: number;
  upskin_layers: number;
  overhang_angle_threshold_deg: number;
  min_skin_width_mm: number;
  thinwall_threshold_mm: number;
  zone_overlap_mm: number;
  downskin_power_w: number;
  downskin_speed_mm_s: number;
  downskin_strategy: number;
  downskin_dwell_s: number;
  upskin_power_w: number;
  upskin_speed_mm_s: number;
  upskin_strategy: number;
  upskin_dwell_s: number;
  thinwall_power_w: number;
  thinwall_speed_mm_s: number;
  thinwall_strategy: "medial" | "spot";
  thinwall_dwell_s: number;
  core_combine_layers: number;
  switch_island_partition: number;
  island_size_mm: number;
  island_min_area_ratio: number;
  switch_monotone_decomp: number;
  switch_tsp_sort: number;
  switch_upwind_sort: number;
  gas_flow_angle_deg: number;
  jump_speed_estimate_mm_s: number;
  switch_short_vec_control: number;
  short_vec_min_len_mm: number;
  min_spot_dwell_s: number;
  short_vec_crit_len_mm: number;
  short_vec_min_power_ratio: number;
  thermal_relax_time_s: number;
  export_editable_vectors: string;
  override_rules_path: string;
  switch_create_animation: number;
  scan_offset_visualize_mm: number;
  spot_per_frame_visualize: number;
  switch_create_local_view: number;
  switch_create_contour_view: number;
  switch_create_support_view: number;
  switch_create_3d_html: number;
  switch_create_zone_view: number;
  switch_create_jump_view: number;
  switch_create_vector_id_view: number;
}

export interface CsvConfigPayload {
  csv_path: string;
  global_config: GlobalConfigForm;
  parts: PartConfigForm[];
}

export interface CsvSaveResponse extends CsvConfigPayload {
  layout_preview: LayoutPreviewResponse | null;
  layout_error: string;
}

export interface ConfigValidationError {
  scope: "global" | "part";
  part_id: number | null;
  field: string;
  message: string;
}

export interface PreviewConfigLayoutResponse {
  valid: boolean;
  errors: ConfigValidationError[];
  layout_preview: LayoutPreviewResponse | null;
  layout_error: string;
  layout_skipped?: boolean;
}

export interface CliBatchPartItem extends CliInspectResponse {
  part_id: number;
  name: string;
  cli_file_path: string;
  support_cli_file_path: string;
  support_entity_ids: number[];
}

export interface CliBatchInspectResponse {
  parts: CliBatchPartItem[];
  unmatched_supports: string[];
  recommended_layer_thickness_um: number;
  thickness_mismatch_warning: string;
  floating_parts: { part_id: number; name: string; z_min_mm: number; cli_file_path: string }[];
  recommended_plate_xy_mm: [number, number];
}

export interface InitFromCliResponse {
  csv_path: string;
  project_name: string;
  slices_dir: string;
  global_config: GlobalConfigForm;
  parts: PartConfigForm[];
  layout_preview: LayoutPreviewResponse;
}

export type ConfigFieldType =
  | "float"
  | "int"
  | "enum"
  | "switch"
  | "float_list"
  | "int_list"
  | "str"
  | "path";

export interface ConfigFieldOption {
  value: string | number;
  label: string;
}

/** 动态配置字段 Schema（由后端 `/api/config/schema` 下发，驱动表单与表格视图） */
export interface ConfigFieldSchema {
  field: string;
  csv_key: string;
  label: string;
  group: string;
  unit: string;
  type: ConfigFieldType;
  min: number | null;
  max: number | null;
  options: ConfigFieldOption[] | null;
  description: string;
  visible_when: Record<string, (string | number)[]> | null;
}

export interface ConfigGroupSchema {
  key: string;
  label: string;
  description: string;
}

export interface ConfigSchemaResponse {
  groups: ConfigGroupSchema[];
  global_fields: ConfigFieldSchema[];
  part_fields: ConfigFieldSchema[];
  total_count: number;
}

export type RoiDrawTool = "none" | "rect" | "polygon";
export type DirectionMode = "keep" | "reverse" | "align_angle" | "serpentine";
export type AngleMode = "inherit" | "absolute" | "delta";
export type RegionStrategyTarget =
  | "keep"
  | "line"
  | "spot_rect"
  | "spot_hex"
  | "spiral_in"
  | "spiral_out";

export interface RoiBoxLocal {
  part_id: number;
  layer_num: number;
  xmin_mm: number;
  xmax_mm: number;
  ymin_mm: number;
  ymax_mm: number;
  shape?: "rect" | "polygon";
  polygon_xy_mm?: [number, number][];
}

export type EditMode = "keep" | "set" | "scale" | "ramp";

export interface LayerEditPayload {
  project_dir: string;
  part_id: number;
  layer_num: number;
  vec_ids: number[];
  power_mode: EditMode;
  power_val: number;
  power_end_val: number;
  speed_mode: EditMode;
  speed_val: number;
  speed_end_val: number;
  before_wait_s: number | null;
  after_wait_s: number | null;
  reverse_dir: boolean;
  direction_mode?: DirectionMode;
  direction_angle_deg?: number;
  reverse_order?: boolean;
  enabled: boolean | null;
}

export interface LayerEditResponse {
  edited_count: number;
  applied?: boolean;
  csv_path: string;
  audit_report: AuditReport;
}

export interface RoiOverrideRulePayload {
  part_id: number;
  layer_start: number;
  layer_end: number;
  xmin_mm: number;
  xmax_mm: number;
  ymin_mm: number;
  ymax_mm: number;
  polygon_xy_mm?: [number, number][] | null;
  zones: ZoneKey[];
  match_mode: "midpoint" | "any_endpoint" | "intersects_box";
  layer_parity: "all" | "odd" | "even";
  vector_kind: "all" | "line" | "spot";
  power_w: number | null;
  speed_or_dwell: number | null;
  power_scale: number | null;
  speed_scale: number | null;
  before_wait_s: number | null;
  after_wait_s: number | null;
  reverse_dir: boolean;
  direction_mode?: DirectionMode;
  direction_angle_deg?: number;
  reverse_order?: boolean;
  enabled: boolean | null;
  note: string;
}

export interface LayerTemplateRulePayload {
  part_id: number;
  source_layer: number;
  target_layer_start: number;
  target_layer_end: number;
  match_by: "vec_id" | "zone" | "bbox";
  match_vec_ids: number[];
  match_zone: ZoneKey | null;
  bbox_mm: [number, number, number, number] | null;
  layer_parity: "all" | "odd" | "even";
  vector_kind: "all" | "line" | "spot";
  power_w: number | null;
  speed_or_dwell: number | null;
  power_scale: number | null;
  speed_scale: number | null;
  before_wait_s: number | null;
  after_wait_s: number | null;
  reverse_dir: boolean;
  direction_mode?: DirectionMode;
  direction_angle_deg?: number;
  reverse_order?: boolean;
  enabled: boolean | null;
  note: string;
}

export interface RegionStrategyRulePayload {
  part_id: number;
  layer_start: number;
  layer_end: number;
  xmin_mm: number;
  xmax_mm: number;
  ymin_mm: number;
  ymax_mm: number;
  polygon_xy_mm?: [number, number][] | null;
  zones: ZoneKey[];
  layer_parity: "all" | "odd" | "even";
  target_strategy: RegionStrategyTarget;
  angle_mode: AngleMode;
  angle_deg: number;
  direction_mode: DirectionMode;
  direction_angle_deg: number;
  reverse_order: boolean;
  power_w: number | null;
  speed_mm_s: number | null;
  dwell_s: number | null;
  line_offset_mm: number | null;
  spot_offset_x_mm: number | null;
  spot_offset_y_mm: number | null;
  before_wait_s: number | null;
  after_wait_s: number | null;
  overlap_mm: number | null;
  note: string;
}

/** 跨层覆盖规则集合（对应工程根目录 `override_rules.json`） */
export interface OverrideRuleSetPayload {
  schema_version: string;
  roi_rules: RoiOverrideRulePayload[];
  template_rules: LayerTemplateRulePayload[];
  region_strategy_rules?: RegionStrategyRulePayload[];
}

export interface RulesResponse {
  rules_path: string;
  exists?: boolean;
  applied?: boolean;
  ruleset: OverrideRuleSetPayload;
  total_hits?: number;
  updated_files?: string[];
  warnings?: string[];
  promoted_parts?: number[];
  audit_report?: AuditReport;
}

/** 单个测试件在单一规划策略下的五维量化评估指标 */
export interface SchemeMetrics {
  archetype: string;
  scheme: string;
  part_count: number;
  total_layers: number;
  total_vectors: number;
  line_vectors: number;
  spot_vectors: number;
  total_scan_len_mm: number;
  total_jump_mm: number;
  jump_ratio_pct: number;
  estimated_process_time_s: number;
  contour_vectors: number;
  downskin_vectors: number;
  thinwall_vectors: number;
  core_layer_compression_ratio: number;
  sub_threshold_short_count: number;
  sub_threshold_short_ratio_pct: number;
  energy_cv_pct: number;
  thermal_wait_comp_count: number;
  short_turn_risk_count: number;
  audit_passed: boolean;
  audit_error_count: number;
  wall_time_s: number;
  peak_memory_mb: number;
  layer_sec_avg: number;
}

export const ZONE_META: Record<ZoneKey, { label: string; color: string }> = {
  contour: { label: "轮廓 Contour", color: "#38bdf8" },
  core: { label: "核心 Core", color: "#3b82f6" },
  downskin: { label: "下表面 Down-skin", color: "#f59e0b" },
  upskin: { label: "上表面 Up-skin", color: "#10b981" },
  thinwall: { label: "薄壁 Thin-wall", color: "#ef4444" },
  support: { label: "支撑 Support", color: "#a855f7" },
};
