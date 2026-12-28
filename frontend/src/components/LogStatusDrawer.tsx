/**
 * 底部可折叠运行日志与编译进度状态抽屉（支持级别过滤、自动滚底与一键清空）。
 */
import React, { useEffect, useRef } from "react";
import type { LogEntry } from "../types";
import { IconChevronDown, IconChevronUp } from "./Icons";

interface LogStatusDrawerProps {
  drawerOpen: boolean;
  building: boolean;
  buildProgress: { done: number; total: number } | null;
  logFilter: "ALL" | "WARN" | "ERROR";
  logs: LogEntry[];
  onToggleOpen: () => void;
  onLogFilterChange: (f: "ALL" | "WARN" | "ERROR") => void;
  onClearLogs: () => void;
}

export const LogStatusDrawer: React.FC<LogStatusDrawerProps> = ({
  drawerOpen,
  building,
  buildProgress,
  logFilter,
  logs,
  onToggleOpen,
  onLogFilterChange,
  onClearLogs,
}) => {
  const bodyRef = useRef<HTMLDivElement | null>(null);
  const shownLogs = logs.filter((l) => logFilter === "ALL" || l.level === logFilter);
  const lastLog = logs[logs.length - 1];
  const lastShownLogId = shownLogs[shownLogs.length - 1]?.id ?? 0;

  useEffect(() => {
    if (drawerOpen && bodyRef.current) {
      bodyRef.current.scrollTop = bodyRef.current.scrollHeight;
    }
  }, [drawerOpen, shownLogs.length, lastShownLogId]);

  return (
    <section className="drawer">
      {building && buildProgress && (
        <div
          className="drawer-progress-line"
          style={{
            width: `${Math.min(100, Math.round((buildProgress.done / Math.max(1, buildProgress.total)) * 100))}%`,
          }}
        />
      )}
      <div className="drawer-header">
        <button
          type="button"
          className="drawer-toggle-btn"
          aria-expanded={drawerOpen}
          onClick={onToggleOpen}
        >
          <span style={{ display: "inline-flex", alignItems: "center", gap: 5, fontWeight: 600, fontSize: 12, whiteSpace: "nowrap" }}>
            {drawerOpen ? <IconChevronDown size={13} /> : <IconChevronUp size={13} />}
            运行日志
          </span>
          {buildProgress && (
            <span className="badge">
              {buildProgress.done}/{buildProgress.total} 层
            </span>
          )}
          <span className={`drawer-last-msg${lastLog ? ` log-${lastLog.level}` : ""}`}>
            {lastLog
              ? `[${lastLog.ts}] [${lastLog.level}] ${lastLog.message}`
              : "就绪 · 使用方向键切换层 · 点击轨迹查看详情"}
          </span>
        </button>
        <div className="toolbar-group">
          {(
            [
              ["ALL", "全部"],
              ["WARN", "警告"],
              ["ERROR", "错误"],
            ] as const
          ).map(([lvl, label]) => (
            <button
              key={lvl}
              type="button"
              className={`btn ${logFilter === lvl ? "primary" : ""}`}
              style={{ padding: "1px 7px", fontSize: 11 }}
              onClick={() => onLogFilterChange(lvl)}
            >
              {label}
            </button>
          ))}
          <button type="button" className="btn" style={{ padding: "1px 7px", fontSize: 11 }} onClick={onClearLogs}>
            清空
          </button>
          <button type="button" className="btn" style={{ padding: "1px 7px", fontSize: 11 }} onClick={onToggleOpen}>
            {drawerOpen ? "收起" : "展开"}
          </button>
        </div>
      </div>
      {drawerOpen && (
        <div ref={bodyRef} className="drawer-body">
          {shownLogs.map((l) => (
            <div key={l.id} className={`log-line log-${l.level}`}>
              [{l.ts}] [{l.level}] {l.message}
            </div>
          ))}
        </div>
      )}
    </section>
  );
};
