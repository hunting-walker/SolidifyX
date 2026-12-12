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
      <div className="drawer-header" onClick={onToggleOpen}>
        <div style={{ display: "flex", alignItems: "center", gap: 10, minWidth: 0, flex: 1 }}>
          <span style={{ display: "inline-flex", alignItems: "center", gap: 5, fontWeight: 600, fontSize: 12, whiteSpace: "nowrap" }}>
            {drawerOpen ? <IconChevronDown size={13} /> : <IconChevronUp size={13} />}
            编译与审计日志
          </span>
          {buildProgress && (
            <span className="badge">
              {buildProgress.done}/{buildProgress.total} 层
            </span>
          )}
          <span className={`drawer-last-msg${lastLog ? ` log-${lastLog.level}` : ""}`}>
            {lastLog
              ? `[${lastLog.ts}] [${lastLog.level}] ${lastLog.message}`
              : "就绪 · 键盘 ←/→ 切层 · 点击轨迹查看 8 列协议"}
          </span>
        </div>
        <div className="toolbar-group" onClick={(e) => e.stopPropagation()}>
          {(["ALL", "WARN", "ERROR"] as const).map((lvl) => (
            <button
              key={lvl}
              className={`btn ${logFilter === lvl ? "primary" : ""}`}
              style={{ padding: "1px 7px", fontSize: 11 }}
              onClick={() => onLogFilterChange(lvl)}
            >
              {lvl}
            </button>
          ))}
          <button className="btn" style={{ padding: "1px 7px", fontSize: 11 }} onClick={onClearLogs}>
            清空
          </button>
          <button className="btn" style={{ padding: "1px 7px", fontSize: 11 }} onClick={onToggleOpen}>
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
