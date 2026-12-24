/**
 * 视口底部轨迹回放控制条（单层/全层连续播放、倍速切换、进度拖动与重置）。
 */
import React from "react";
import type { StackMode } from "../../types";
import { IconLayers, IconPause, IconPlay, IconRotateCcw } from "../Icons";

interface ViewportPlaybackBarProps {
  playbackRatio: number;
  playing: boolean;
  playAllLayers: boolean;
  playbackSpeed: 0.5 | 1 | 2 | 4;
  activeLayer: number;
  totalLayers: number;
  stackMode: StackMode;
  onTogglePlay: () => void;
  onTogglePlayAllLayers: () => void;
  onCycleSpeed: () => void;
  onReset: () => void;
  onChangeRatio: (r: number) => void;
}

export const ViewportPlaybackBar: React.FC<ViewportPlaybackBarProps> = ({
  playbackRatio,
  playing,
  playAllLayers,
  playbackSpeed,
  activeLayer,
  totalLayers,
  stackMode,
  onTogglePlay,
  onTogglePlayAllLayers,
  onCycleSpeed,
  onReset,
  onChangeRatio,
}) => {
  const singlePlaying = playing && !playAllLayers;
  const allPlaying = playing && playAllLayers;

  return (
    <div
      className="viewport-playback-bar"
      onPointerDown={(e) => e.stopPropagation()}
      onPointerUp={(e) => e.stopPropagation()}
      onClick={(e) => e.stopPropagation()}
    >
      <button
        type="button"
        className={`btn icon-btn ${singlePlaying ? "primary" : ""}`}
        style={{ borderRadius: "999px", width: 26, height: 26, padding: 0 }}
        title={singlePlaying ? "暂停单层回放" : "播放当前层扫描时序"}
        onClick={onTogglePlay}
      >
        {singlePlaying ? <IconPause size={12} /> : <IconPlay size={12} />}
      </button>
      <button
        type="button"
        className={`btn ${allPlaying ? "primary" : ""}`}
        style={{
          borderRadius: "999px",
          padding: "3px 9px",
          fontSize: 11,
          whiteSpace: "nowrap",
          display: "inline-flex",
          alignItems: "center",
          gap: 4,
        }}
        title={allPlaying ? "暂停连续播放" : "从当前层（若已在末层则从第 1 层）起逐层连续播放至顶层"}
        onClick={onTogglePlayAllLayers}
      >
        {allPlaying ? <IconPause size={11} /> : <IconLayers size={11} />}
        <span>{allPlaying ? "暂停播放" : "连续播放"}</span>
      </button>
      <button
        type="button"
        className="btn icon-btn"
        style={{ borderRadius: "999px", width: 24, height: 24, padding: 0 }}
        title="显示全层 (100%)"
        onClick={onReset}
      >
        <IconRotateCcw size={12} />
      </button>
      <button
        type="button"
        className="btn tabular"
        style={{
          borderRadius: "999px",
          padding: "2px 6px",
          fontSize: 11,
          fontFamily: "var(--font-mono)",
          minWidth: 36,
          whiteSpace: "nowrap",
        }}
        title="切换播放倍速 (0.5× / 1× / 2× / 4×)"
        onClick={onCycleSpeed}
      >
        {playbackSpeed}×
      </button>
      <input
        type="range"
        min={0.01}
        max={1.0}
        step={0.01}
        value={playbackRatio}
        style={{ flex: 1, minWidth: 90 }}
        onChange={(e) => onChangeRatio(Number(e.target.value))}
      />
      <span
        className="tabular"
        style={{
          fontFamily: "var(--font-mono)",
          fontSize: 11,
          color: "var(--text-main)",
          whiteSpace: "nowrap",
          textAlign: "right",
        }}
      >
        {stackMode === "range"
          ? `${Math.round(playbackRatio * 100)}%`
          : `L${activeLayer}/${totalLayers} · ${Math.round(playbackRatio * 100)}%`}
      </span>
    </div>
  );
};
