export type ViewMode = "2d" | "3d";
export type StackMode = "cutaway3d" | "single" | "range";
export type ColorMode = "zone" | "power" | "speed" | "order";
export type CameraPreset = "iso" | "top" | "front" | "right" | "fit";

export type ZoneKey = "contour" | "core" | "downskin" | "upskin" | "thinwall" | "support";

export interface HealthInfo {
  status: string;
  version: string;
  title: string;
  initial_project_dir: string | null;
  cwd: string;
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
  bookmarks: FsBookmark[];
  entries: FsEntry[];
}

export interface LayoutPolygon {
  exterior: [number, number][];
  holes: [number, number][][];
}

export interface LayoutPartPreview {
  part_id: number;
  geometry_source: string;
  melt_strategy: number;
  cx_mm: number;
  cy_mm: number;
  layer_start: number;
  layer_end: number;
  status: "normal" | "xy_only" | "collision" | "out_of_bounds";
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
  min_spot_dwell_s: number;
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
}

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
}

export interface LayerQueryResponse {
  project_dir: string;
  zone_labels: ZoneKey[];
  slices: LayerSliceCompact[];
  stats: {
    total_vectors: number;
    line_vectors: number;
    spot_vectors: number;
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

export const ZONE_META: Record<ZoneKey, { label: string; color: string }> = {
  contour: { label: "轮廓 Contour", color: "#38bdf8" },
  core: { label: "核心 Core", color: "#3b82f6" },
  downskin: { label: "下表面 Down-skin", color: "#f59e0b" },
  upskin: { label: "上表面 Up-skin", color: "#10b981" },
  thinwall: { label: "薄壁 Thin-wall", color: "#ef4444" },
  support: { label: "支撑 Support", color: "#a855f7" },
};
