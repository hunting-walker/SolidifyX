import React, { useEffect, useState } from "react";
import { fetchFsList } from "../api";
import type { FsEntry, FsListResponse } from "../types";

export type FsPickerMode = "csv" | "project" | "cli" | "csv_save";

interface FsPickerModalProps {
  mode: FsPickerMode;
  title?: string;
  initialPath?: string;
  onSelect: (path: string) => void;
  onClose: () => void;
}

export const FsPickerModal: React.FC<FsPickerModalProps> = ({
  mode,
  title,
  initialPath,
  onSelect,
  onClose,
}) => {
  const [data, setData] = useState<FsListResponse | null>(null);
  const [pathInput, setPathInput] = useState(initialPath || "");
  const [saveFileName, setSaveFileName] = useState(() => {
    if (mode !== "csv_save" || !initialPath) return "custom_config.csv";
    const base = initialPath.replace(/^.*[\\/]/, "");
    return base.toLowerCase().endsWith(".csv") ? base : "custom_config.csv";
  });
  const [error, setError] = useState("");

  const browse = async (target?: string) => {
    setError("");
    try {
      const res = await fetchFsList(target);
      setData(res);
      setPathInput(res.current_path);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  useEffect(() => {
    void browse(initialPath);
  }, [initialPath]);

  const handleEntryClick = (entry: FsEntry) => {
    if (entry.kind === "dir") {
      if (mode === "project" && entry.is_project) {
        onSelect(entry.path);
        return;
      }
      void browse(entry.path);
    } else if ((mode === "csv" || mode === "csv_save") && entry.ext === ".csv") {
      onSelect(entry.path);
    } else if (mode === "cli" && entry.ext === ".cli") {
      onSelect(entry.path);
    }
  };

  const handleSaveHere = () => {
    if (!data) return;
    let fname = saveFileName.trim() || "custom_config.csv";
    if (!fname.toLowerCase().endsWith(".csv")) fname += ".csv";
    const sep = data.current_path.includes("\\") ? "\\" : "/";
    const baseDir = data.current_path.endsWith(sep) ? data.current_path.slice(0, -1) : data.current_path;
    onSelect(`${baseDir}${sep}${fname}`);
  };

  const defaultTitle =
    mode === "csv"
      ? "选择 SolidifyX 配置 CSV 文件"
      : mode === "csv_save"
        ? "选择配置 CSV 保存位置"
        : mode === "cli"
          ? "选择 Magics 切片 .cli 文件"
          : "选择已编译 SolidifyX 工程目录";

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-box" onClick={(e) => e.stopPropagation()}>
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            padding: "10px 14px",
            borderBottom: "1px solid var(--border)",
          }}
        >
          <strong>{title || defaultTitle}</strong>
          <button className="btn" onClick={onClose}>
            关闭
          </button>
        </div>

        <div style={{ padding: "8px 14px", borderBottom: "1px solid var(--border)", display: "flex", flexDirection: "column", gap: 6 }}>
          <div className="input-group">
            <input
              type="text"
              value={pathInput}
              onChange={(e) => setPathInput(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && void browse(pathInput)}
            />
            <button className="btn" onClick={() => void browse(pathInput)}>
              跳转
            </button>
            {data?.parent_path && (
              <button className="btn" onClick={() => void browse(data.parent_path || undefined)}>
                上级目录
              </button>
            )}
            {mode === "project" && data?.is_current_project && (
              <button className="btn primary" onClick={() => onSelect(data.current_path)}>
                打开当前工程
              </button>
            )}
          </div>
          {data && (
            <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
              {data.bookmarks.map((bm) => (
                <button
                  key={bm.path}
                  className="btn"
                  style={{ fontSize: 11, padding: "3px 8px" }}
                  onClick={() => void browse(bm.path)}
                >
                  {bm.label}
                </button>
              ))}
            </div>
          )}
          {error && <div style={{ color: "var(--err)", fontSize: 12 }}>{error}</div>}
        </div>

        <div className="modal-body">
          {data?.entries.map((item) => {
            const clickable =
              item.kind === "dir" ||
              ((mode === "csv" || mode === "csv_save") && item.ext === ".csv") ||
              (mode === "cli" && item.ext === ".cli");
            return (
              <div
                key={item.path}
                className="fs-entry"
                style={{ opacity: clickable ? 1 : 0.45 }}
                onClick={() => clickable && handleEntryClick(item)}
              >
                <span>
                  {item.kind === "dir" ? (item.is_project ? "📦 " : "📁 ") : "📄 "}
                  {item.name}
                </span>
                <span style={{ fontSize: 11, color: "var(--text-muted)", fontFamily: "var(--font-mono)" }}>
                  {item.is_project
                    ? "已编译工程（点击打开）"
                    : item.kind === "dir"
                      ? "目录"
                      : `${((item.size_bytes || 0) / 1024).toFixed(1)} KB`}
                </span>
              </div>
            );
          })}
          {data && data.entries.length === 0 && (
            <div style={{ color: "var(--text-muted)", padding: 16, textAlign: "center" }}>
              当前目录下无匹配文件或子目录
            </div>
          )}
        </div>

        {mode === "csv_save" && (
          <div style={{ padding: "8px 14px", borderTop: "1px solid var(--border)", display: "flex", gap: 8, alignItems: "center" }}>
            <span style={{ fontSize: 12, color: "var(--text-muted)", whiteSpace: "nowrap" }}>文件名:</span>
            <input
              type="text"
              value={saveFileName}
              onChange={(e) => setSaveFileName(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && handleSaveHere()}
            />
            <button className="btn primary" style={{ whiteSpace: "nowrap" }} onClick={handleSaveHere}>
              保存至此目录
            </button>
          </div>
        )}
      </div>
    </div>
  );
};
