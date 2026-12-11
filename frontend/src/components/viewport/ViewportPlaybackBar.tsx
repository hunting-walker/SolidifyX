import React from "react";
import { IconPause, IconPlay, IconRotateCcw } from "../Icons";

interface ViewportPlaybackBarProps {
  playbackRatio: number;
  playing: boolean;
  onTogglePlay: () => void;
  onReset: () => void;
  onChangeRatio: (r: number) => void;
}

export const ViewportPlaybackBar: React.FC<ViewportPlaybackBarProps> = ({
  playbackRatio,
  playing,
  onTogglePlay,
  onReset,
  onChangeRatio,
}) => {
  return (
    <div
      className="viewport-playback-bar"
      onPointerDown={(e) => e.stopPropagation()}
      onPointerUp={(e) => e.stopPropagation()}
      onClick={(e) => e.stopPropagation()}
    >
      <button
        type="button"
        className="btn primary icon-btn"
        style={{ borderRadius: "999px", width: 26, height: 26, padding: 0 }}
        title={playing ? "暂停回放" : "播放扫描时序"}
        onClick={onTogglePlay}
      >
        {playing ? <IconPause size={12} /> : <IconPlay size={12} />}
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
      <input
        type="range"
        min={0.01}
        max={1.0}
        step={0.01}
        value={playbackRatio}
        style={{ flex: 1 }}
        onChange={(e) => onChangeRatio(Number(e.target.value))}
      />
      <span
        className="tabular"
        style={{
          fontFamily: "var(--font-mono)",
          fontSize: 11,
          color: "var(--text-main)",
          minWidth: 38,
          textAlign: "right",
        }}
      >
        {Math.round(playbackRatio * 100)}%
      </span>
    </div>
  );
};
