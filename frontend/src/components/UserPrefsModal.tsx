/**
 * 用户级工作台偏好设置弹窗（持久化至 `~/.solidifyx/preferences.json`，包含端口/日志级别/默认输出目录）。
 */
import React, { useEffect, useRef, useState } from "react";
import type { UserPreferences } from "../types";
import { FsPickerModal } from "./FsPickerModal";
import { IconClose, IconFolder } from "./Icons";

interface UserPrefsModalProps {
  open: boolean;
  userHomeDir: string;
  logsDir: string;
  preferences: UserPreferences;
  onClose: () => void;
  onSave: (patch: Partial<UserPreferences>) => Promise<void>;
  onReset: () => Promise<void>;
}

export const UserPrefsModal: React.FC<UserPrefsModalProps> = ({
  open,
  userHomeDir,
  logsDir,
  preferences,
  onClose,
  onSave,
  onReset,
}) => {
  const [defaultOut, setDefaultOut] = useState(preferences.default_output_dir);
  const [pathMode, setPathMode] = useState<"relative" | "absolute">(preferences.path_mode);
  const [defaultPort, setDefaultPort] = useState(String(preferences.server.default_port));
  const [openBrowser, setOpenBrowser] = useState(preferences.server.open_browser);
  const [logLevel, setLogLevel] = useState(preferences.server.log_level);
  const [pickingDir, setPickingDir] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const backdropPressedRef = useRef(false);

  useEffect(() => {
    if (!open) return;
    setDefaultOut(preferences.default_output_dir);
    setPathMode(preferences.path_mode);
    setDefaultPort(String(preferences.server.default_port));
    setOpenBrowser(preferences.server.open_browser);
    setLogLevel(preferences.server.log_level);
    setErr("");
  }, [open, preferences]);

  useEffect(() => {
    if (!open || pickingDir) return;
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, pickingDir, onClose]);

  if (!open) return null;

  const handleSave = async () => {
    const portNum = Number(defaultPort.trim() || "0");
    if (!Number.isInteger(portNum) || (portNum !== 0 && (portNum < 1024 || portNum > 65535))) {
      setErr("默认端口须为 0（自动分配）或 1024~65535 整数。");
      return;
    }
    setBusy(true);
    setErr("");
    try {
      await onSave({
        default_output_dir: defaultOut.trim(),
        path_mode: pathMode,
        server: {
          default_port: portNum,
          open_browser: openBrowser,
          log_level: logLevel,
        },
      });
      onClose();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const handleReset = async () => {
    setBusy(true);
    setErr("");
    try {
      await onReset();
      onClose();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <div
        className="modal-backdrop"
        onMouseDown={(e) => {
          backdropPressedRef.current = e.target === e.currentTarget;
        }}
        onClick={(e) => {
          if (backdropPressedRef.current && e.target === e.currentTarget) onClose();
          backdropPressedRef.current = false;
        }}
      >
        <div className="modal-box" role="dialog" aria-modal="true" style={{ maxWidth: 520 }} onClick={(e) => e.stopPropagation()}>
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              padding: "10px 14px",
              borderBottom: "1px solid var(--border)",
            }}
          >
            <strong>工作台偏好设置 (~/.solidifyx)</strong>
            <button className="btn icon-btn" onClick={onClose} aria-label="关闭">
              <IconClose size={14} />
            </button>
          </div>

          <div className="modal-body" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
            <div style={{ fontSize: 11, color: "var(--text-muted)", background: "var(--bg-input)", padding: "8px 10px", borderRadius: 6, fontFamily: "var(--font-mono)", lineHeight: 1.5 }}>
              <div>配置目录: {userHomeDir || "~/.solidifyx"}</div>
              <div>日志目录: {logsDir || "~/.solidifyx/logs"}</div>
              <div style={{ marginTop: 4, fontFamily: "inherit" }}>
                注：此目录仅保存工作台偏好、最近记录、运行日志与自定义预设模板；工程工艺参数仍完整保存在各工程 CSV 中。
              </div>
            </div>

            <div className="field-row">
              <label>默认输出目录（留空使用工作目录 ./output）</label>
              <div className="input-group">
                <input
                  type="text"
                  placeholder="例如 D:\SolidifyX_Projects"
                  value={defaultOut}
                  onChange={(e) => setDefaultOut(e.target.value)}
                />
                <button className="btn" type="button" onClick={() => setPickingDir(true)}>
                  <IconFolder size={13} /> 浏览
                </button>
              </div>
            </div>

            <div className="grid-2" style={{ gap: 10 }}>
              <div className="field-row">
                <label>CSV 默认路径保存格式</label>
                <select value={pathMode} onChange={(e) => setPathMode(e.target.value as "relative" | "absolute")}>
                  <option value="relative">相对路径（推荐）</option>
                  <option value="absolute">绝对路径</option>
                </select>
              </div>
              <div className="field-row">
                <label>默认监听端口（重启生效，0=自动）</label>
                <input
                  type="number"
                  min={0}
                  max={65535}
                  value={defaultPort}
                  onChange={(e) => setDefaultPort(e.target.value)}
                />
              </div>
            </div>

            <div className="grid-2" style={{ gap: 10, alignItems: "end" }}>
              <div className="field-row">
                <label>运行日志级别（重启生效）</label>
                <select
                  value={logLevel}
                  onChange={(e) => setLogLevel(e.target.value as UserPreferences["server"]["log_level"])}
                >
                  <option value="DEBUG">DEBUG</option>
                  <option value="INFO">INFO</option>
                  <option value="WARNING">WARNING（推荐）</option>
                  <option value="ERROR">ERROR</option>
                </select>
              </div>
              <label className="check-label" style={{ paddingBottom: 6 }}>
                <input
                  type="checkbox"
                  checked={openBrowser}
                  onChange={(e) => setOpenBrowser(e.target.checked)}
                />
                启动时自动打开浏览器
              </label>
            </div>

            {err && <div style={{ color: "var(--err)", fontSize: 12 }}>{err}</div>}
          </div>

          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              gap: 8,
              padding: "10px 14px",
              borderTop: "1px solid var(--border)",
            }}
          >
            <button className="btn" type="button" disabled={busy} onClick={() => void handleReset()}>
              恢复默认偏好
            </button>
            <div style={{ display: "flex", gap: 6 }}>
              <button className="btn" type="button" disabled={busy} onClick={onClose}>
                取消
              </button>
              <button className="btn primary" type="button" disabled={busy} onClick={() => void handleSave()}>
                保存设置
              </button>
            </div>
          </div>
        </div>
      </div>

      {pickingDir && (
        <FsPickerModal
          mode="dir"
          title="选择默认输出目录"
          initialPath={defaultOut || undefined}
          onClose={() => setPickingDir(false)}
          onSelect={(dir) => {
            setPickingDir(false);
            setDefaultOut(dir);
          }}
        />
      )}
    </>
  );
};
