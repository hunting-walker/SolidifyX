/**
 * 后台编译与多策略 Benchmark 的 SSE 实时日志流管理 Hook。
 *
 * 封装双通道 `EventSource` 生命周期、有限次断线重试、组件卸载清理及并发编译保护。
 */
import { useEffect, useRef, useState } from "react";
import { startBuildJob } from "../api";
import type { SchemeMetrics } from "../types";

interface UseJobStreamsParams {
  csvPath: string;
  outputRoot: string;
  projectName: string;
  allowCollision: boolean;
  exportAllSemantics: boolean;
  generateVisuals: boolean;
  onLog: (level: "INFO" | "WARN" | "ERROR", msg: string, ts?: string) => void;
  onOpenDrawer: () => void;
  onBuildDone: (projectDir: string) => Promise<void>;
  onBenchmarkDone: (records: SchemeMetrics[]) => void;
}

export function useJobStreams(params: UseJobStreamsParams) {
  const buildEventSourceRef = useRef<EventSource | null>(null);
  const benchmarkEventSourceRef = useRef<EventSource | null>(null);
  const [building, setBuilding] = useState(false);
  const [buildProgress, setBuildProgress] = useState<{ done: number; total: number } | null>(null);
  const [benchmarkRecords, setBenchmarkRecords] = useState<SchemeMetrics[]>([]);
  const [benchmarkRunning, setBenchmarkRunning] = useState(false);

  const closeEventSource = (kind?: "build" | "benchmark") => {
    if (!kind || kind === "build") {
      buildEventSourceRef.current?.close();
      buildEventSourceRef.current = null;
    }
    if (!kind || kind === "benchmark") {
      benchmarkEventSourceRef.current?.close();
      benchmarkEventSourceRef.current = null;
    }
  };

  useEffect(() => () => closeEventSource(), []);

  /** 订阅编译或 Benchmark 的 SSE 日志流，支持有限次自动重连与终态自动收尾。 */
  const attachJobStream = (jobId: string, kind: "build" | "benchmark") => {
    closeEventSource(kind);
    const refSlot = kind === "build" ? buildEventSourceRef : benchmarkEventSourceRef;
    const es = new EventSource(`/api/build/stream/${jobId}`);
    refSlot.current = es;
    const closeCurrent = () => {
      es.close();
      if (refSlot.current === es) refSlot.current = null;
    };
    let retryCount = 0;

    es.onmessage = (msg) => {
      retryCount = 0;
      let evt: Record<string, unknown>;
      try {
        evt = JSON.parse(msg.data) as Record<string, unknown>;
      } catch {
        return;
      }
      if (evt.event === "log") {
        params.onLog(evt.level as "INFO" | "WARN" | "ERROR", String(evt.message), String(evt.ts || ""));
      } else if (evt.event === "layer") {
        setBuildProgress({ done: Number(evt.done_layers || 0), total: Number(evt.total_layers || 1) });
      } else if (evt.event === "done") {
        closeCurrent();
        setBuilding(false);
        setBuildProgress(null);
        if (!evt.aborted && typeof evt.project_dir === "string") {
          void params.onBuildDone(evt.project_dir);
        } else if (evt.aborted) {
          params.onOpenDrawer();
        }
      } else if (evt.event === "benchmark_done") {
        closeCurrent();
        setBenchmarkRunning(false);
        const recs = (evt.records as SchemeMetrics[]) || [];
        setBenchmarkRecords(recs);
        params.onBenchmarkDone(recs);
      } else if (evt.event === "error") {
        closeCurrent();
        params.onOpenDrawer();
        params.onLog("ERROR", String(evt.message || "后台任务异常中止"));
        if (kind === "build") {
          setBuilding(false);
          setBuildProgress(null);
        } else {
          setBenchmarkRunning(false);
        }
      }
    };

    es.onerror = () => {
      if (es.readyState === EventSource.CONNECTING && retryCount < 3) {
        retryCount += 1;
        return;
      }
      closeCurrent();
      params.onOpenDrawer();
      params.onLog(
        "WARN",
        `${kind === "build" ? "编译" : "策略对比评测"} SSE 实时日志流连接中断或已断开 (${jobId})`
      );
      if (kind === "build") {
        setBuilding(false);
        setBuildProgress(null);
      } else {
        setBenchmarkRunning(false);
      }
    };
  };

  const handleStartBuild = async (overrideCsv?: string, overrideProjectName?: string) => {
    if (building) return;
    closeEventSource("build");
    setBuilding(true);
    setBuildProgress(null);
    const effectiveProjectName = overrideProjectName !== undefined ? overrideProjectName : params.projectName;
    try {
      const { job_id } = await startBuildJob({
        csv_path: overrideCsv || params.csvPath,
        output_root: params.outputRoot || "output",
        project_name: effectiveProjectName.trim() || undefined,
        allow_collision: params.allowCollision,
        force_export_all_vectors: params.exportAllSemantics,
        generate_visuals: params.generateVisuals,
      });
      attachJobStream(job_id, "build");
    } catch (e) {
      setBuilding(false);
      setBuildProgress(null);
      params.onOpenDrawer();
      params.onLog("ERROR", `启动编译失败: ${e instanceof Error ? e.message : String(e)}`);
    }
  };

  return {
    building,
    buildProgress,
    benchmarkRecords,
    setBenchmarkRecords,
    benchmarkRunning,
    setBenchmarkRunning,
    closeEventSource,
    attachJobStream,
    handleStartBuild,
  };
}
