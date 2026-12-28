/**
 * 分层零抽稀轨迹查询、动态切片预算与逐层播放动画 Hook。
 *
 * 严格遵循后端单次 `<= 200` 切片与 `<= MAX_LAYER_QUERY_SPAN`（50 层）预算，
 * 内置请求防抖与 `AbortController` 取消，避免快速拖动层滑块导致旧响应覆盖新层。
 */
import { useEffect, useRef, useState } from "react";
import { fetchLayerData } from "../api";
import type { LayerQueryResponse, LayerSliceCompact, ProjectOpenResponse, RoiDrawTool, StackMode, ZoneKey } from "../types";

/** 单次分层查询允许的最大层跨度上限（与后端 MAX_LAYER_QUERY_SPAN 保持一致）。 */
export const MAX_LAYER_QUERY_SPAN = 50;
const MAX_CLIENT_SLICE_CACHE = 200;

function assembleLayerResponse(
  projectDir: string,
  zoneLabels: ZoneKey[],
  slices: LayerSliceCompact[]
): LayerQueryResponse {
  const zoneCounts: Record<ZoneKey, number> = {
    contour: 0, core: 0, downskin: 0, upskin: 0, thinwall: 0, support: 0,
  };
  let lineCnt = 0;
  let spotCnt = 0;
  let disabledCnt = 0;
  let jumpMm = 0;
  let pMin = Infinity, pMax = -Infinity;
  let spdMin = Infinity, spdMax = -Infinity;
  let dwMin = Infinity, dwMax = -Infinity;

  for (const sl of slices) {
    let hasPrev = false;
    let prevEx = 0, prevEy = 0;
    for (let i = 0; i < sl.count; i++) {
      const cBase = i * 4;
      const mBase = i * 6;
      const flag = sl.flags ? sl.flags[i] : 1;
      if ((flag & 1) === 0) {
        disabledCnt++;
        continue;
      }
      const x1 = sl.coords[cBase], y1 = sl.coords[cBase + 1];
      const x2 = sl.coords[cBase + 2], y2 = sl.coords[cBase + 3];
      if (hasPrev) jumpMm += Math.hypot(x1 - prevEx, y1 - prevEy);
      prevEx = x2; prevEy = y2; hasPrev = true;

      const zKey = zoneLabels[sl.meta[mBase + 2]] || "core";
      zoneCounts[zKey] = (zoneCounts[zKey] || 0) + 1;
      const pw = sl.params[cBase];
      const sd = sl.params[cBase + 1];
      if (pw < pMin) pMin = pw;
      if (pw > pMax) pMax = pw;
      if (sl.meta[mBase + 3] === 1) {
        spotCnt++;
        if (sd < dwMin) dwMin = sd;
        if (sd > dwMax) dwMax = sd;
      } else {
        lineCnt++;
        if (sd < spdMin) spdMin = sd;
        if (sd > spdMax) spdMax = sd;
      }
    }
  }

  return {
    project_dir: projectDir,
    zone_labels: zoneLabels,
    slices,
    stats: {
      total_vectors: lineCnt + spotCnt,
      line_vectors: lineCnt,
      spot_vectors: spotCnt,
      disabled_vectors: disabledCnt,
      total_jump_mm: Math.round(jumpMm * 1000) / 1000,
      zone_counts: zoneCounts,
      power_range: [Number.isFinite(pMin) ? Math.round(pMin * 1000) / 1000 : 0, Number.isFinite(pMax) ? Math.round(pMax * 1000) / 1000 : 0],
      speed_range: [Number.isFinite(spdMin) ? Math.round(spdMin * 1000) / 1000 : 0, Number.isFinite(spdMax) ? Math.round(spdMax * 1000) / 1000 : 0],
      dwell_range: [Number.isFinite(dwMin) ? Math.round(dwMin * 1e6) / 1e6 : 0, Number.isFinite(dwMax) ? Math.round(dwMax * 1e6) / 1e6 : 0],
    },
  };
}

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
  const sliceCacheRef = useRef<{
    scope: string;
    zoneLabels: ZoneKey[];
    map: Map<string, LayerSliceCompact[]>;
  }>({ scope: "", zoneLabels: ["contour", "core", "downskin", "upskin", "thinwall", "support"], map: new Map() });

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
    sliceCacheRef.current.scope = "";
    sliceCacheRef.current.map.clear();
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
    const cacheScope = `${p.project.project_dir}|${p.partFilter}|${p.includeDisabled}|${p.layerReloadSeq}`;
    if (sliceCacheRef.current.scope !== cacheScope) {
      sliceCacheRef.current.scope = cacheScope;
      sliceCacheRef.current.map.clear();
    }
    const cacheMap = sliceCacheRef.current.map;
    const putCache = (key: string, val: LayerSliceCompact[]) => {
      if (cacheMap.has(key)) cacheMap.delete(key);
      cacheMap.set(key, val);
      while (cacheMap.size > MAX_CLIENT_SLICE_CACHE) {
        const oldest = cacheMap.keys().next().value;
        if (oldest === undefined) break;
        cacheMap.delete(oldest);
      }
    };

    const timer = window.setTimeout(() => {
      if (p.stackMode === "cutaway3d" && p.project) {
        const winLo = Math.max(1, lyr - effectiveMaxSpan + 1);
        const needKey = (targetLyr: number) =>
          `${targetLyr}:${fetchLowerContourOnly && targetLyr !== lyr ? "contour" : "full"}`;
        const missing: number[] = [];
        for (let k = winLo; k <= lyr; k++) {
          if (!cacheMap.has(needKey(k))) missing.push(k);
        }
        const assembleWindow = () => {
          const merged: LayerSliceCompact[] = [];
          for (let k = winLo; k <= lyr; k++) {
            const arr = cacheMap.get(needKey(k));
            if (arr) merged.push(...arr);
          }
          setLayerData(assembleLayerResponse(p.project!.project_dir, sliceCacheRef.current.zoneLabels, merged));
          setLoadedLayerKey(reqKey);
        };
        if (missing.length === 0) {
          assembleWindow();
          return;
        }
        const missLo = missing[0];
        const missHi = missing[missing.length - 1];
        void fetchLayerData({
          projectDir: p.project.project_dir,
          partId: p.partFilter,
          layerNum: lyr,
          layerStart: missLo,
          layerEnd: missHi,
          includeDisabled: p.includeDisabled,
          lowerContourOnly: fetchLowerContourOnly,
          activeLayer: lyr,
          signal: ac.signal,
        })
          .then((res) => {
            if (ac.signal.aborted) return;
            sliceCacheRef.current.zoneLabels = res.zone_labels;
            const grouped = new Map<number, LayerSliceCompact[]>();
            for (const sl of res.slices) {
              const list = grouped.get(sl.layer_num) || [];
              list.push(sl);
              grouped.set(sl.layer_num, list);
            }
            for (let k = missLo; k <= missHi; k++) {
              putCache(needKey(k), grouped.get(k) || []);
            }
            assembleWindow();
          })
          .catch((e) => {
            if (ac.signal.aborted || (e instanceof DOMException && e.name === "AbortError")) return;
            stopPlayback();
            p.onLog("ERROR", `读取层轨迹失败: ${e instanceof Error ? e.message : String(e)}`);
          });
        return;
      }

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
