/**
 * 分层零抽稀轨迹查询、动态切片预算与逐层播放动画 Hook。
 *
 * 严格遵循后端单次 `<= 200` 切片与 `<= MAX_LAYER_QUERY_SPAN`（50 层）预算，
 * 内置请求防抖与 `AbortController` 取消，避免快速拖动层滑块导致旧响应覆盖新层。
 */
import { useEffect, useRef, useState } from "react";
import { fetchLayerData } from "../api";
import type { LayerQueryResponse, ProjectOpenResponse, RoiDrawTool, StackMode } from "../types";

/** 单次分层查询允许的最大层跨度上限（与后端 MAX_LAYER_QUERY_SPAN 保持一致）。 */
export const MAX_LAYER_QUERY_SPAN = 50;

interface UseLayerPlaybackParams {
  project: ProjectOpenResponse | null;
  displayMode: "toolpath" | "layout";
  stackMode: StackMode;
  setStackMode: (m: StackMode) => void;
  partFilter: number | "all";
  activeLayer: number;
  setActiveLayer: React.Dispatch<React.SetStateAction<number>>;
  rangeStart: number;
  rangeEnd: number;
  ghostPrev: boolean;
  includeDisabled: boolean;
  lowerContourOnly: boolean;
  layerReloadSeq: number;
  keyboardBlocked: boolean;
  roiTool: RoiDrawTool;
  onLivePlaybackRatio?: (ratio: number) => void;
  onLog: (level: "INFO" | "WARN" | "ERROR", msg: string) => void;
}

export function useLayerPlayback(p: UseLayerPlaybackParams) {
  const [layerData, setLayerData] = useState<LayerQueryResponse | null>(null);
  const [playbackRatio, setPlaybackRatio] = useState(1.0);
  const [playing, setPlaying] = useState(false);
  const [playAllLayers, setPlayAllLayers] = useState(false);
  const [playbackSpeed, setPlaybackSpeed] = useState<0.5 | 1 | 2 | 4>(1);
  const [loadedLayerKey, setLoadedLayerKey] = useState("");
  const playAllLayersRef = useRef(playAllLayers);
  playAllLayersRef.current = playAllLayers;
  const liveRatioRef = useRef(playbackRatio);
  liveRatioRef.current = playbackRatio;
  const onLiveRatioRef = useRef(p.onLivePlaybackRatio);
  onLiveRatioRef.current = p.onLivePlaybackRatio;

  const fetchLowerContourOnly = p.stackMode === "cutaway3d" && p.lowerContourOnly;
  const totalLayers = Math.max(1, p.project?.manifest.total_layers || 1);
  const projectPartCount = Math.max(1, Object.keys(p.project?.manifest.parts || {}).length);
  const activePartCount = p.partFilter === "all" ? projectPartCount : 1;
  const effectiveMaxSpan = Math.max(1, Math.min(MAX_LAYER_QUERY_SPAN, Math.floor(200 / activePartCount)));
  const clampedActiveLayer = Math.max(1, Math.min(totalLayers, p.activeLayer));
  const currentLayerReqKey =
    p.project && p.displayMode === "toolpath"
      ? `${p.project.project_dir}|${clampedActiveLayer}|${p.partFilter}|${p.stackMode}|${p.rangeStart}|${p.rangeEnd}|${p.ghostPrev}|${p.includeDisabled}|${fetchLowerContourOnly}|${p.layerReloadSeq}`
      : "";
  const isLayerReady = Boolean(currentLayerReqKey && loadedLayerKey === currentLayerReqKey);
  const hasActiveLayerVectors = Boolean(
    layerData &&
      layerData.slices.some((sl) => (p.stackMode === "range" || sl.layer_num === clampedActiveLayer) && sl.count > 0)
  );

  const stopPlayback = () => {
    setPlaying(false);
    setPlayAllLayers(false);
  };

  const resetForProjectOpen = () => {
    setLayerData(null);
    setPlaybackRatio(1.0);
    setPlaying(false);
    setPlayAllLayers(false);
    setLoadedLayerKey("");
  };

  const handleUserActiveLayerChange = (nextLayer: number) => {
    stopPlayback();
    p.setActiveLayer(nextLayer);
  };

  const togglePlay = () => {
    if (playing) {
      stopPlayback();
      return;
    }
    setPlayAllLayers(false);
    if (playbackRatio >= 0.99) setPlaybackRatio(0.01);
    setPlaying(true);
  };

  const togglePlayAllLayers = () => {
    if (!p.project) return;
    if (playing && playAllLayers) {
      stopPlayback();
      return;
    }
    if (p.stackMode === "range") p.setStackMode(totalLayers > 50 ? "single" : "cutaway3d");
    if (clampedActiveLayer >= totalLayers && playbackRatio >= 0.99) {
      p.setActiveLayer(1);
      setPlaybackRatio(0.01);
    } else if (playbackRatio >= 0.99) {
      setPlaybackRatio(0.01);
    }
    setPlayAllLayers(true);
    setPlaying(true);
  };

  const cyclePlaybackSpeed = () => {
    setPlaybackSpeed((prev) => (prev === 0.5 ? 1 : prev === 1 ? 2 : prev === 2 ? 4 : 0.5));
  };

  useEffect(() => {
    if (!p.project || p.displayMode !== "toolpath") return;
    const ac = new AbortController();
    const lyr = clampedActiveLayer;
    const reqKey = currentLayerReqKey;
    const rangeLo = Math.max(1, Math.min(p.rangeStart, p.rangeEnd));
    const rangeHi = Math.min(totalLayers, Math.max(p.rangeStart, p.rangeEnd), rangeLo + effectiveMaxSpan - 1);
    const queryParams =
      p.stackMode === "cutaway3d"
        ? {
            projectDir: p.project.project_dir,
            partId: p.partFilter,
            layerNum: lyr,
            layerStart: Math.max(1, lyr - effectiveMaxSpan + 1),
            layerEnd: lyr,
            includeDisabled: p.includeDisabled,
            lowerContourOnly: fetchLowerContourOnly,
            activeLayer: lyr,
            signal: ac.signal,
          }
        : p.stackMode === "range"
          ? {
              projectDir: p.project.project_dir,
              partId: p.partFilter,
              layerNum: lyr,
              layerStart: rangeLo,
              layerEnd: rangeHi,
              includeDisabled: p.includeDisabled,
              signal: ac.signal,
            }
          : {
              projectDir: p.project.project_dir,
              partId: p.partFilter,
              layerNum: lyr,
              includePrev: p.ghostPrev,
              includeDisabled: p.includeDisabled,
              signal: ac.signal,
            };

    const delayMs = playAllLayersRef.current ? 0 : p.stackMode === "cutaway3d" ? 80 : 35;
    const timer = window.setTimeout(() => {
      void fetchLayerData(queryParams)
        .then((res) => {
          if (!ac.signal.aborted) {
            setLayerData(res);
            setLoadedLayerKey(reqKey);
          }
        })
        .catch((e) => {
          if (ac.signal.aborted || (e instanceof DOMException && e.name === "AbortError")) return;
          stopPlayback();
          p.onLog("ERROR", `读取层轨迹失败: ${e instanceof Error ? e.message : String(e)}`);
        });
    }, delayMs);

    return () => {
      window.clearTimeout(timer);
      ac.abort();
    };
  }, [
    p.project, p.displayMode, p.stackMode, p.partFilter, clampedActiveLayer,
    p.rangeStart, p.rangeEnd, p.ghostPrev, p.includeDisabled, fetchLowerContourOnly,
    p.layerReloadSeq, currentLayerReqKey, effectiveMaxSpan, totalLayers,
  ]);

  // === 键盘快捷键：左右/上下方向键逐层步进（弹窗或折线绘制期间禁用） ===
  useEffect(() => {
    const onKey = (ev: KeyboardEvent) => {
      if (ev.altKey || ev.ctrlKey || ev.metaKey) return;
      const tgt = ev.target as HTMLElement | null;
      if (tgt instanceof HTMLInputElement || tgt instanceof HTMLSelectElement || tgt instanceof HTMLTextAreaElement || tgt?.isContentEditable) return;
      if (!p.project || p.displayMode === "layout" || p.keyboardBlocked || p.roiTool === "polygon") return;
      const maxL = Math.max(1, p.project.manifest.total_layers || 1);
      if (ev.key === "ArrowLeft" || ev.key === "ArrowDown") {
        if (ev.key === "ArrowDown") ev.preventDefault();
        stopPlayback();
        p.setActiveLayer((v) => Math.max(1, v - 1));
      } else if (ev.key === "ArrowRight" || ev.key === "ArrowUp") {
        if (ev.key === "ArrowUp") ev.preventDefault();
        stopPlayback();
        p.setActiveLayer((v) => Math.min(maxL, v + 1));
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [p.project, p.displayMode, p.keyboardBlocked, p.roiTool]);

  useEffect(() => {
    if (!p.project || p.displayMode !== "toolpath") stopPlayback();
  }, [p.project, p.displayMode]);

  useEffect(() => {
    if (!playing || !isLayerReady) return;
    if (playAllLayers && !hasActiveLayerVectors) return;
    let rafId = 0;
    let lastTs = performance.now();
    let lastUiSync = lastTs;
    let ratio = liveRatioRef.current;

    const tick = (now: number) => {
      const dtSec = Math.min(Math.max((now - lastTs) / 1000, 0), 0.1);
      lastTs = now;
      ratio = Math.min(1.0, ratio + 0.45 * playbackSpeed * dtSec);
      liveRatioRef.current = ratio;
      onLiveRatioRef.current?.(ratio);

      if (now - lastUiSync >= 80 || ratio >= 1.0) {
        lastUiSync = now;
        setPlaybackRatio(ratio);
      }
      if (ratio < 1.0) {
        rafId = window.requestAnimationFrame(tick);
      }
    };
    rafId = window.requestAnimationFrame(tick);
    return () => window.cancelAnimationFrame(rafId);
  }, [playing, isLayerReady, playAllLayers, hasActiveLayerVectors, playbackSpeed]);

  useEffect(() => {
    if (!playing || !isLayerReady) return;
    const layerDone = playbackRatio >= 1.0 || (playAllLayers && !hasActiveLayerVectors);
    if (!layerDone) return;
    if (playAllLayers && p.stackMode !== "range" && clampedActiveLayer < totalLayers) {
      const pauseMs = !hasActiveLayerVectors ? 60 : Math.round(160 / Math.max(1, playbackSpeed));
      const timer = window.setTimeout(() => {
        setPlaybackRatio(0.01);
        p.setActiveLayer((v) => Math.min(totalLayers, v + 1));
      }, pauseMs);
      return () => window.clearTimeout(timer);
    }
    stopPlayback();
  }, [playing, isLayerReady, playbackRatio, playAllLayers, hasActiveLayerVectors, p.stackMode, clampedActiveLayer, totalLayers, playbackSpeed]);

  return {
    layerData,
    totalLayers,
    projectPartCount,
    effectiveMaxSpan,
    clampedActiveLayer,
    playbackRatio,
    setPlaybackRatio,
    playing,
    playAllLayers,
    playbackSpeed,
    stopPlayback,
    resetForProjectOpen,
    handleUserActiveLayerChange,
    togglePlay,
    togglePlayAllLayers,
    cyclePlaybackSpeed,
  };
}
