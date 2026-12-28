/**
 * SolidifyX Web 工作台后端 REST API 客户端封装。
 *
 * 约定：
 *  - 所有非 2xx 响应统一解析 FastAPI `detail`（兼容 Pydantic 校验数组）并抛出携带 HTTP `status` 的 `ApiError`；
 *  - 所有写操作默认使用 `application/json` 以配合后端本地环回 CSRF 防护中间件。
 */
import type {
  CliBatchInspectResponse,
  CliInspectResponse,
  ConfigSchemaResponse,
  CsvConfigPayload,
  CsvSaveResponse,
  FsListResponse,
  GlobalConfigForm,
  HealthInfo,
  InitFromCliResponse,
  LayerEditPayload,
  LayerEditResponse,
  LayerQueryResponse,
  LayoutPreviewResponse,
  PartConfigForm,
  PresetBundleResponse,
  PresetOption,
  PreviewConfigLayoutResponse,
  ProjectOpenResponse,
  RecentState,
  RulesResponse,
  SchemeMetrics,
  UserPreferences,
  UserStateResponse,
} from "./types";

/** 携带 HTTP 状态码的结构化 API 异常，供调用方精确区分 409 冲突等业务状态。 */
export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

async function parseApiError(resp: Response): Promise<ApiError> {
  let msg = `${resp.status} ${resp.statusText}`;
  const rawText = await resp.text().catch(() => "");
  let extracted = false;
  if (rawText) {
    try {
      const err = JSON.parse(rawText);
      if (err && err.detail) {
        msg = Array.isArray(err.detail)
          ? err.detail
              .map((item: unknown) => {
                if (item && typeof item === "object") {
                  const rec = item as { loc?: unknown[]; msg?: unknown };
                  const loc = Array.isArray(rec.loc) ? rec.loc.join(".") : "";
                  return loc ? `${loc}: ${String(rec.msg ?? "")}` : String(rec.msg ?? JSON.stringify(item));
                }
                return String(item);
              })
              .join("; ")
          : typeof err.detail === "object"
            ? JSON.stringify(err.detail)
            : String(err.detail);
        extracted = true;
      }
    } catch {
      /* ignore JSON parse failure */
    }
    if (!extracted) {
      const snippet = rawText.trim().slice(0, 240);
      if (snippet) msg = `${msg}: ${snippet}`;
    }
  }
  return new ApiError(resp.status, msg);
}

async function reqJson<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(url, init);
  if (!resp.ok) {
    throw await parseApiError(resp);
  }
  return (await resp.json()) as T;
}

function postJson<T>(url: string, body: unknown): Promise<T> {
  return reqJson<T>(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

// === 基础与工程管理接口 ===

export function fetchHealth(): Promise<HealthInfo> {
  return reqJson<HealthInfo>("/api/health");
}

export function fetchPresets(): Promise<{ presets: PresetOption[] }> {
  return reqJson<{ presets: PresetOption[] }>("/api/presets");
}

export function fetchFsList(path?: string): Promise<FsListResponse> {
  const q = path ? `?path=${encodeURIComponent(path)}` : "";
  return reqJson<FsListResponse>(`/api/fs/list${q}`);
}

export function exportTemplateCsv(outPath: string): Promise<{ csv_path: string }> {
  return postJson<{ csv_path: string }>("/api/template/export", { out_path: outPath });
}

export function fetchLayoutPreview(csvPath: string): Promise<LayoutPreviewResponse> {
  return postJson<LayoutPreviewResponse>("/api/layout/preview", { csv_path: csvPath });
}

export function startBuildJob(payload: {
  csv_path: string;
  output_root: string;
  project_name?: string;
  allow_collision: boolean;
  force_export_all_vectors: boolean;
  generate_visuals?: boolean;
}): Promise<{ job_id: string }> {
  return postJson<{ job_id: string }>("/api/build/start", payload);
}

export function openProjectDir(projectDir: string): Promise<ProjectOpenResponse> {
  return postJson<ProjectOpenResponse>("/api/project/open", { project_dir: projectDir });
}

/** 将后端 `SFX1` 4 字节对齐小端二进制帧零拷贝解包为 `LayerQueryResponse`。 */
export function decodeCompactLayersBinary(buffer: ArrayBuffer): LayerQueryResponse {
  if (buffer.byteLength < 8) {
    throw new Error("无效的二进制轨迹帧：长度不足 8 字节。");
  }
  const view = new DataView(buffer);
  const magic =
    String.fromCharCode(view.getUint8(0)) +
    String.fromCharCode(view.getUint8(1)) +
    String.fromCharCode(view.getUint8(2)) +
    String.fromCharCode(view.getUint8(3));
  if (magic !== "SFX1") {
    throw new Error(`无效的二进制轨迹帧魔数: '${magic}'`);
  }
  const headerLen = view.getUint32(4, true);
  if (8 + headerLen > buffer.byteLength) {
    throw new Error("无效的二进制轨迹帧：头部越界。");
  }
  const headerJson = new TextDecoder("utf-8", { fatal: true }).decode(new Uint8Array(buffer, 8, headerLen));
  const header = JSON.parse(headerJson) as {
    project_dir: string;
    zone_labels: LayerQueryResponse["zone_labels"];
    stats: LayerQueryResponse["stats"];
    slices: Array<{
      part_id: number;
      layer_num: number;
      z_mm: number;
      cx_mm: number;
      cy_mm: number;
      source: string;
      count: number;
    }>;
  };
  if (!header || typeof header !== "object" || !Array.isArray(header.slices)) {
    throw new Error("无效的二进制轨迹帧：头部结构非法。");
  }
  let offset = 8 + headerLen;
  offset += (4 - (offset % 4)) % 4;
  if (offset > buffer.byteLength) {
    throw new Error("无效的二进制轨迹帧：头部填充越界。");
  }

  const detachSlices = header.slices.length > 1;
  const slices = header.slices.map((meta) => {
    const cnt = meta.count;
    if (!Number.isSafeInteger(cnt) || cnt < 0) {
      throw new Error(`无效的二进制轨迹帧：切片计数非法 (${String(cnt)})。`);
    }
    const sliceBytes = cnt * 57;
    const pad = (4 - (cnt % 4)) % 4;
    if (offset + sliceBytes + pad > buffer.byteLength) {
      throw new Error("无效的二进制轨迹帧：切片载荷越界。");
    }
    const srcBuf = detachSlices && sliceBytes > 0 ? buffer.slice(offset, offset + sliceBytes) : buffer;
    const baseOff = detachSlices && sliceBytes > 0 ? 0 : offset;
    const coords = new Float32Array(srcBuf, baseOff, cnt * 4);
    const params = new Float32Array(srcBuf, baseOff + cnt * 16, cnt * 4);
    const metaArr = new Int32Array(srcBuf, baseOff + cnt * 32, cnt * 6);
    const flags = new Uint8Array(srcBuf, baseOff + cnt * 56, cnt);
    offset += sliceBytes + pad;
    return {
      ...meta,
      coords,
      params,
      meta: metaArr,
      flags,
    };
  });

  return {
    project_dir: header.project_dir,
    zone_labels: header.zone_labels,
    stats: header.stats,
    slices,
  };
}

export async function fetchLayerData(params: {
  projectDir: string;
  partId: number | "all";
  layerNum: number;
  layerStart?: number;
  layerEnd?: number;
  includePrev?: boolean;
  includeDisabled?: boolean;
  lowerContourOnly?: boolean;
  activeLayer?: number;
  signal?: AbortSignal;
}): Promise<LayerQueryResponse> {
  const qs = new URLSearchParams({ project_dir: params.projectDir, format: "bin" });
  if (params.partId === "all") {
    qs.set("all_parts", "true");
  } else {
    qs.set("part_id", String(params.partId));
  }
  qs.set("layer_num", String(params.layerNum));
  if (params.layerStart !== undefined && params.layerEnd !== undefined) {
    qs.set("layer_start", String(params.layerStart));
    qs.set("layer_end", String(params.layerEnd));
  } else if (params.includePrev) {
    qs.set("include_prev", "true");
  }
  if (params.includeDisabled) {
    qs.set("include_disabled", "true");
  }
  if (params.lowerContourOnly) {
    qs.set("lower_contour_only", "true");
  }
  if (params.activeLayer !== undefined) {
    qs.set("active_layer", String(params.activeLayer));
  }
  const resp = await fetch(`/api/project/layer?${qs.toString()}`, { signal: params.signal });
  if (!resp.ok) {
    throw await parseApiError(resp);
  }
  const ctype = (resp.headers.get("content-type") || "").toLowerCase();
  if (ctype.includes("application/octet-stream")) {
    const buf = await resp.arrayBuffer();
    return decodeCompactLayersBinary(buf);
  }
  return (await resp.json()) as LayerQueryResponse;
}

// === 配置编辑、向导初始化与 DoE 接口 ===
export function inspectCliFile(cliPath: string, csvPath = ""): Promise<CliInspectResponse> {
  return postJson<CliInspectResponse>("/api/cli/inspect", { cli_path: cliPath, csv_path: csvPath });
}

export function inspectCliBatch(params: {
  cliPaths?: string[];
  directory?: string;
}): Promise<CliBatchInspectResponse> {
  return postJson<CliBatchInspectResponse>("/api/cli/inspect-batch", {
    cli_paths: params.cliPaths || [],
    directory: params.directory || null,
  });
}

export function previewInitFromCli(payload: {
  parts_specs: {
    cli_file_path: string;
    support_cli_file_path?: string;
    support_entity_ids?: number[];
  }[];
  layout_mode: "keep_magics" | "auto_grid" | "doe_grid";
  doe_params?: {
    rows: number;
    cols: number;
    gap_x_mm: number;
    gap_y_mm: number;
    delta_power_row_w: number;
    delta_speed_col?: number;
  };
  preset_key: string;
  plate_xy_mm: [number, number];
  layer_thickness_um?: number;
  quick_overrides?: Record<string, unknown>;
  gap_x_mm?: number;
  gap_y_mm?: number;
}): Promise<{ global_config: GlobalConfigForm; parts: PartConfigForm[]; layout_preview: LayoutPreviewResponse }> {
  return postJson<{ global_config: GlobalConfigForm; parts: PartConfigForm[]; layout_preview: LayoutPreviewResponse }>(
    "/api/project/preview-init",
    payload
  );
}

export function initProjectFromCli(payload: {
  project_name: string;
  save_dir: string;
  parts_specs: {
    cli_file_path: string;
    support_cli_file_path?: string;
    support_entity_ids?: number[];
  }[];
  layout_mode: "keep_magics" | "auto_grid" | "doe_grid";
  doe_params?: {
    rows: number;
    cols: number;
    gap_x_mm: number;
    gap_y_mm: number;
    delta_power_row_w: number;
    delta_speed_col?: number;
  };
  preset_key: string;
  plate_xy_mm: [number, number];
  layer_thickness_um?: number;
  quick_overrides?: Record<string, unknown>;
  copy_cli_into_project: boolean;
  path_mode?: "relative" | "absolute";
  gap_x_mm?: number;
  gap_y_mm?: number;
}): Promise<InitFromCliResponse> {
  return postJson<InitFromCliResponse>("/api/project/init-from-cli", payload);
}

export function fetchDefaultConfig(): Promise<CsvConfigPayload> {
  return reqJson<CsvConfigPayload>("/api/config/default");
}

export function fetchConfigSchema(): Promise<ConfigSchemaResponse> {
  return reqJson<ConfigSchemaResponse>("/api/config/schema");
}

export function loadCsvConfig(csvPath: string): Promise<CsvConfigPayload> {
  return postJson<CsvConfigPayload>("/api/config/load", { csv_path: csvPath });
}

export function saveCsvConfig(
  csvPath: string,
  globalConfig: GlobalConfigForm,
  parts: PartConfigForm[],
  pathMode: "relative" | "absolute" = "relative"
): Promise<CsvSaveResponse> {
  return postJson<CsvSaveResponse>("/api/config/save", {
    csv_path: csvPath,
    global_config: globalConfig,
    parts,
    path_mode: pathMode,
  });
}

export function previewConfigLayout(params: {
  csvPath?: string;
  globalConfig: GlobalConfigForm;
  parts: PartConfigForm[];
  skipLayout?: boolean;
}): Promise<PreviewConfigLayoutResponse> {
  return postJson<PreviewConfigLayoutResponse>("/api/config/preview-layout", {
    csv_path: params.csvPath || "",
    global_config: params.globalConfig,
    parts: params.parts,
    skip_layout: Boolean(params.skipLayout),
  });
}

export function applyPresetToPartConfig(
  part: PartConfigForm,
  presetKey: string,
  timeDecimalPlaces?: number
): Promise<{ part: PartConfigForm }> {
  return postJson<{ part: PartConfigForm }>("/api/config/apply-preset", {
    part,
    preset_key: presetKey,
    ...(timeDecimalPlaces !== undefined ? { time_decimal_places: timeDecimalPlaces } : {}),
  });
}

export function generateDoeGrid(params: {
  part: PartConfigForm;
  rows: number;
  cols: number;
  gap_x_mm: number;
  gap_y_mm: number;
  delta_power_row_w: number;
  delta_speed_col?: number;
  start_part_id: number;
  csv_path?: string;
}): Promise<{ parts: PartConfigForm[] }> {
  return postJson<{ parts: PartConfigForm[] }>("/api/config/doe-grid", params);
}

export function editLayerVectors(payload: LayerEditPayload): Promise<LayerEditResponse> {
  return postJson<LayerEditResponse>("/api/project/layer/edit", payload);
}

export function fetchProjectRules(projectDir: string): Promise<RulesResponse> {
  return reqJson<RulesResponse>(`/api/project/rules?project_dir=${encodeURIComponent(projectDir)}`);
}

export function applyProjectRule(payload: {
  project_dir: string;
  action: "add_roi" | "add_template" | "add_region_strategy" | "remove_rule" | "clear";
  roi_rule?: unknown;
  template_rule?: unknown;
  region_strategy_rule?: unknown;
  remove_kind?: "roi" | "template" | "region_strategy";
  remove_index?: number;
  restore_layers?: boolean;
}): Promise<RulesResponse> {
  return postJson<RulesResponse>("/api/project/rules/apply", payload);
}

export function evaluateProjectMetrics(projectDir: string): Promise<{ metrics: SchemeMetrics }> {
  return postJson<{ metrics: SchemeMetrics }>("/api/metrics/evaluate", { project_dir: projectDir });
}

export function startBenchmarkJob(payload: {
  output_dir?: string;
  csv_path?: string | null;
  schemes?: string[];
}): Promise<{ job_id: string }> {
  return postJson<{ job_id: string }>("/api/benchmark/start", payload);
}

export function shutdownServer(): Promise<{ status: string }> {
  return postJson<{ status: string }>("/api/shutdown", {});
}

// === 用户级偏好、最近记录与自定义预设接口 ===
export function fetchUserState(): Promise<UserStateResponse> {
  return reqJson<UserStateResponse>("/api/user/state");
}

export function updateUserPreferences(
  patch: Partial<Omit<UserPreferences, "viewport" | "server">> & {
    viewport?: Partial<UserPreferences["viewport"]>;
    server?: Partial<UserPreferences["server"]>;
  }
): Promise<{ preferences: UserPreferences; saved: boolean }> {
  return reqJson<{ preferences: UserPreferences; saved: boolean }>("/api/user/preferences", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ patch }),
  });
}

export function resetUserPreferences(): Promise<{ preferences: UserPreferences }> {
  return postJson<{ preferences: UserPreferences }>("/api/user/preferences/reset", {});
}

export function recordRecentItem(
  kind: "project" | "csv",
  path: string,
  name = ""
): Promise<{ recent: RecentState }> {
  return postJson<{ recent: RecentState }>("/api/user/recent", { kind, path, name });
}

export function removeRecentItem(
  kind: "project" | "csv" | "all",
  path?: string
): Promise<{ recent: RecentState }> {
  const qs = new URLSearchParams({ kind });
  if (path) qs.set("path", path);
  return reqJson<{ recent: RecentState }>(`/api/user/recent?${qs.toString()}`, { method: "DELETE" });
}

export function saveUserPreset(payload: {
  label: string;
  fields: Record<string, unknown>;
  slug?: string;
  description?: string;
  base_preset?: string;
  overwrite?: boolean;
}): Promise<{ preset: PresetOption; presets: PresetOption[] }> {
  return postJson<{ preset: PresetOption; presets: PresetOption[] }>("/api/user/presets", payload);
}

export function deleteUserPreset(
  presetKey: string
): Promise<{ deleted: string; presets: PresetOption[] }> {
  return reqJson<{ deleted: string; presets: PresetOption[] }>(
    `/api/user/presets/${encodeURIComponent(presetKey)}`,
    { method: "DELETE" }
  );
}

export function exportUserPreset(presetKey: string): Promise<PresetBundleResponse> {
  return reqJson<PresetBundleResponse>(
    `/api/user/presets/${encodeURIComponent(presetKey)}/export`
  );
}

export function importUserPreset(
  bundle: Record<string, unknown>,
  overwrite = false
): Promise<{ preset: PresetOption; presets: PresetOption[] }> {
  return postJson<{ preset: PresetOption; presets: PresetOption[] }>("/api/user/presets/import", {
    bundle,
    overwrite,
  });
}
