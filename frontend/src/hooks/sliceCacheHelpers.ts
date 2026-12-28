/**
 * 分层轨迹客户端 LRU 切片缓存与紧凑响应聚合纯函数（供 Hook 与单元测试共用）。
 */
import type { LayerQueryResponse, LayerSliceCompact, ZoneKey } from "../types.ts";

export const MAX_CLIENT_SLICE_CACHE = 200;

/**
 * 将一组单层紧凑切片聚合为完整 `LayerQueryResponse` 并重算全局统计与范围。
 */
export function assembleLayerResponse(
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

/**
 * 真正 LRU 更新：先将当前活跃窗口 `activeKeys` 提升到 Map 尾部（MRU），
 * 再写入新拉取条目 `entries`，最后仅淘汰最久未使用的非活跃键。
 */
export function touchAndPutSliceCache(
  cacheMap: Map<string, LayerSliceCompact[]>,
  activeKeys: readonly string[],
  entries: ReadonlyArray<readonly [string, LayerSliceCompact[]]>,
  maxEntries: number = MAX_CLIENT_SLICE_CACHE
): void {
  for (const k of activeKeys) {
    if (cacheMap.has(k)) {
      const val = cacheMap.get(k)!;
      cacheMap.delete(k);
      cacheMap.set(k, val);
    }
  }
  for (const [k, val] of entries) {
    if (cacheMap.has(k)) cacheMap.delete(k);
    cacheMap.set(k, val);
  }
  while (cacheMap.size > maxEntries) {
    const oldest = cacheMap.keys().next().value;
    if (oldest === undefined) break;
    cacheMap.delete(oldest);
  }
}
