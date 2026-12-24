/**
 * 通用二次确认模态框（支持 Escape 关闭、危险操作高亮与防拖拽误触背景关闭）。
 */
import React, { useEffect, useRef } from "react";
import { IconAlert, IconClose } from "./Icons";

interface ConfirmModalProps {
  open: boolean;
  title: string;
  message: string;
  confirmLabel?: string;
  cancelLabel?: string;
  danger?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}

export const ConfirmModal: React.FC<ConfirmModalProps> = ({
  open,
  title,
  message,
  confirmLabel = "确认",
  cancelLabel = "取消",
  danger = false,
  onConfirm,
  onCancel,
}) => {
  const backdropPressedRef = useRef(false);

  useEffect(() => {
    if (!open) return;
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") onCancel();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onCancel]);

  if (!open) return null;

  return (
    <div
      className="modal-backdrop"
      onMouseDown={(e) => {
        backdropPressedRef.current = e.target === e.currentTarget;
      }}
      onClick={(e) => {
        if (backdropPressedRef.current && e.target === e.currentTarget) onCancel();
        backdropPressedRef.current = false;
      }}
    >
      <div
        className="modal-box"
        role="dialog"
        aria-modal="true"
        style={{ width: 420, maxWidth: "92vw" }}
        onClick={(e) => e.stopPropagation()}
      >
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            padding: "10px 14px",
            borderBottom: "1px solid var(--border)",
          }}
        >
          <span style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 600 }}>
            <IconAlert size={16} />
            {title}
          </span>
          <button className="btn icon-btn" onClick={onCancel} aria-label="关闭">
            <IconClose size={14} />
          </button>
        </div>
        <div className="modal-body" style={{ padding: "14px", color: "var(--text-main)", lineHeight: 1.55 }}>
          {message}
        </div>
        <div
          style={{
            display: "flex",
            justifyContent: "flex-end",
            gap: 8,
            padding: "10px 14px",
            borderTop: "1px solid var(--border)",
            background: "var(--bg-input)",
          }}
        >
          <button className="btn" onClick={onCancel}>
            {cancelLabel}
          </button>
          <button
            className={`btn ${danger ? "danger" : "primary"}`}
            onClick={onConfirm}
          >
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
};
