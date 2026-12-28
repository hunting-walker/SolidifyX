/**
 * 本地文件系统浏览与选择弹窗（支持 `.csv` / `.cli` / 多选 `.cli` / `.json` / 工程目录 / 保存位置）。
 * 使用 `browseSeqRef` 防止快速连续点击目录时慢响应覆盖当前列表，并支持键盘回车/空格操作。
 */
import React, { useEffect, useRef, useState } from "react";
import { fetchFsList } from "../api";
import type { FsEntry, FsListResponse } from "../types";
import { IconBox, IconClose, IconFile, IconFolder } from "./Icons";

export type FsPickerMode = "csv" | "project" | "cli" | "csv_save" | "cli_multi" | "dir" | "json";

interface FsPickerModalProps {
  mode: FsPickerMode;
  title?: string;
  initialPath?: string;
  onSelect: (path: string) => void;
  onSelectMulti?: (paths: string[]) => void;
  onClose: () => void;
}

export const FsPickerModal: React.FC<FsPickerModalProps> = ({
  mode,
  title,
  initialPath,
  onSelect,
  onSelectMulti,
  onClose,
}) => {
  const [data, setData] = useState<FsListResponse | null>(null);
  const [pathInput, setPathInput] = useState(initialPath || "");
  const [selectedMulti, setSelectedMulti] = useState<string[]>([]);
  const [saveFileName, setSaveFileName] = useState(() => {
    if (mode !== "csv_save" || !initialPath) return "custom_config.csv";
    const base = initialPath.replace(/^.*[\\/]/, "");
    return base.toLowerCase().endsWith(".csv") ? base : "custom_config.csv";
  });
  const [error, setError] = useState("");
  const backdropPressedRef = useRef(false);
  const browseSeqRef = useRef(0);

  const browse = async (target?: string, explicitJump = false) => {
    const seq = ++browseSeqRef.current;
    setError("");
    try {
      const res = await fetchFsList(target);
      if (seq !== browseSeqRef.current) return;
      setData(res);
      setPathInput(res.current_path);
      if (explicitJump && res.warning) setError(res.warning);
    } catch (e) {
      if (seq !== browseSeqRef.current) return;
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  useEffect(() => {
    setSelectedMulti([]);
    void browse(initialPath);
  }, [initialPath, mode]);

  useEffect(() => {
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const handleEntryClick = (entry: FsEntry) => {
    if (entry.kind === "dir") {
      if (mode === "project" && entry.is_project) {
        onSelect(entry.path);
        return;
      }
      void browse(entry.path);
    } else if ((mode === "csv" || mode === "csv_save") && entry.ext === ".csv") {
      onSelect(entry.path);
    } else if (mode === "json" && entry.ext === ".json") {
      onSelect(entry.path);
    } else if (mode === "cli" && entry.ext === ".cli") {
      onSelect(entry.path);
    } else if (mode === "cli_multi" && entry.ext === ".cli") {
      setSelectedMulti((prev) =>
        prev.includes(entry.path) ? prev.filter((p) => p !== entry.path) : [...prev, entry.path]
      );
    }
  };

  const selectAllCliInDir = () => {
    if (!data) return;
    const cliPaths = data.entries.filter((e) => e.kind === "file" && e.ext === ".cli").map((e) => e.path);
    setSelectedMulti((prev) => {
      const next = new Set(prev);
      cliPaths.forEach((p) => next.add(p));
      return Array.from(next);
    });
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
        : mode === "json"
          ? "选择跨层覆盖规则 .json 文件"
          : mode === "cli"
            ? "选择 Magics 切片 .cli 文件"
            : mode === "cli_multi"
              ? "多选 Magics 切片 .cli 文件"
              : mode === "dir"
                ? "选择目标目录"
                : "选择已编译 SolidifyX 工程目录";

  return (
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
      <div className="modal-box" role="dialog" aria-modal="true" onClick={(e) => e.stopPropagation()}>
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
          <button className="btn icon-btn" onClick={onClose} aria-label="关闭">
            <IconClose size={14} />
          </button>
        </div>

        <div style={{ padding: "8px 14px", borderBottom: "1px solid var(--border)", display: "flex", flexDirection: "column", gap: 6 }}>
          <div className="input-group">
            <input
              type="text"
              value={pathInput}
              onChange={(e) => setPathInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key !== "Enter") return;
                if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                e.preventDefault();
                void browse(pathInput, true);
              }}
            />
            <button className="btn" onClick={() => void browse(pathInput, true)}>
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
            {mode === "dir" && data && (
              <button className="btn primary" onClick={() => onSelect(data.current_path)}>
                选择当前目录
              </button>
            )}
            {mode === "cli_multi" && data && (
              <button className="btn" onClick={selectAllCliInDir}>
                全选本目录 .cli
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
          {data?.truncated && (
            <div className="alert-banner warn" style={{ marginBottom: 8 }}>
              当前目录共 {data.total_entries ?? data.entries.length} 项，仅显示前 300 项；如需打开其它项，请在上方输入子目录或文件路径跳转。
            </div>
          )}
          {data?.entries.map((item) => {
            const isCli = item.kind === "file" && item.ext === ".cli";
            const clickable =
              item.kind === "dir" ||
              ((mode === "csv" || mode === "csv_save") && item.ext === ".csv") ||
              (mode === "json" && item.ext === ".json") ||
              ((mode === "cli" || mode === "cli_multi") && isCli);
            const checked = mode === "cli_multi" && isCli && selectedMulti.includes(item.path);
            return (
              <div
                key={item.path}
                className="fs-entry"
                role={clickable ? "button" : undefined}
                tabIndex={clickable ? 0 : -1}
                style={{
                  opacity: clickable ? 1 : 0.42,
                  borderColor: checked ? "var(--accent)" : undefined,
                  background: checked ? "rgba(245, 158, 11, 0.12)" : undefined,
                }}
                onClick={() => clickable && handleEntryClick(item)}
                onKeyDown={(e) => {
                  if (clickable && (e.key === "Enter" || e.key === " ")) {
                    e.preventDefault();
                    handleEntryClick(item);
                  }
                }}
              >
                <span style={{ display: "flex", alignItems: "center", gap: 8 }}>
                  {mode === "cli_multi" && isCli && (
                    <input type="checkbox" readOnly checked={checked} />
                  )}
                  {item.kind === "dir" ? (
                    item.is_project ? <IconBox size={15} /> : <IconFolder size={15} />
                  ) : (
                    <IconFile size={15} />
                  )}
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
              onKeyDown={(e) => {
                if (e.key !== "Enter") return;
                if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                e.preventDefault();
                handleSaveHere();
              }}
            />
            <button className="btn primary" style={{ whiteSpace: "nowrap" }} onClick={handleSaveHere}>
              保存至此目录
            </button>
          </div>
        )}
        {mode === "cli_multi" && (
          <div style={{ padding: "8px 14px", borderTop: "1px solid var(--border)", display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
            <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
              已选择 <strong style={{ color: "var(--text-main)" }}>{selectedMulti.length}</strong> 个 .cli 文件
            </span>
            <div style={{ display: "flex", gap: 6 }}>
              <button className="btn" onClick={() => setSelectedMulti([])} disabled={selectedMulti.length === 0}>
                清空
              </button>
              <button
                className="btn primary"
                disabled={selectedMulti.length === 0}
                onClick={() => {
                  if (onSelectMulti) onSelectMulti(selectedMulti);
                  else if (selectedMulti[0]) onSelect(selectedMulti[0]);
                }}
              >
                确认导入 ({selectedMulti.length})
              </button>
            </div>
          </div>
        )}
        {mode === "dir" && data && (
          <div style={{ padding: "8px 14px", borderTop: "1px solid var(--border)", display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
            <span style={{ fontSize: 11, color: "var(--text-muted)", fontFamily: "var(--font-mono)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
              当前目录: {data.current_path}
            </span>
            <button className="btn primary" style={{ whiteSpace: "nowrap" }} onClick={() => onSelect(data.current_path)}>
              确定选择此目录
            </button>
          </div>
        )}
      </div>
    </div>
  );
};
