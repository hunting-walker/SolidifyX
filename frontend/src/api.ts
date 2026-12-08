import type {
  FsListResponse,
  HealthInfo,
  LayerQueryResponse,
  LayoutPreviewResponse,
  ProjectOpenResponse,
} from "./types";

async function reqJson<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(url, init);
  if (!resp.ok) {
    let msg = `${resp.status} ${resp.statusText}`;
    try {
      const err = await resp.json();
      if (err && err.detail) msg = String(err.detail);
    } catch {
      /* ignore parse failure */
    }
    throw new Error(msg);
  }
  return (await resp.json()) as T;
}

export function fetchHealth(): Promise<HealthInfo> {
  return reqJson<HealthInfo>("/api/health");
}

export function fetchFsList(path?: string): Promise<FsListResponse> {
  const q = path ? `?path=${encodeURIComponent(path)}` : "";
  return reqJson<FsListResponse>(`/api/fs/list${q}`);
}

export function exportTemplateCsv(outPath: string): Promise<{ csv_path: string }> {
  return reqJson<{ csv_path: string }>("/api/template/export", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ out_path: outPath }),
  });
}

export function fetchLayoutPreview(csvPath: string): Promise<LayoutPreviewResponse> {
  return reqJson<LayoutPreviewResponse>("/api/layout/preview", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ csv_path: csvPath }),
  });
}

export function startBuildJob(payload: {
  csv_path: string;
  output_root: string;
  project_name?: string;
  allow_collision: boolean;
  force_export_all_vectors: boolean;
}): Promise<{ job_id: string }> {
  return reqJson<{ job_id: string }>("/api/build/start", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function openProjectDir(projectDir: string): Promise<ProjectOpenResponse> {
  return reqJson<ProjectOpenResponse>("/api/project/open", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ project_dir: projectDir }),
  });
}

export function fetchLayerData(params: {
  projectDir: string;
  partId: number | "all";
  layerNum: number;
  layerStart?: number;
  layerEnd?: number;
  includePrev?: boolean;
}): Promise<LayerQueryResponse> {
  const qs = new URLSearchParams({ project_dir: params.projectDir });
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
  return reqJson<LayerQueryResponse>(`/api/project/layer?${qs.toString()}`);
}
