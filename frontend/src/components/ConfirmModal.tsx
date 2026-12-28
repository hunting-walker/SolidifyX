/**
 * 通用二次确认模态框（基于原生 `<dialog>`，支持 Escape / 轻点关闭与危险操作安全聚焦）。
 */
import React, { useId } from "react";
import { IconAlert, IconClose } from "./Icons";
import { ModalDialog } from "./ModalDialog";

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
  const titleId = useId();

  return (
    <ModalDialog
      open={open}
      onClose={onCancel}
      labelledBy={titleId}
      style={{ width: 420, maxWidth: "92vw" }}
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
        <h1 id={titleId} className="modal-title" style={{ fontWeight: 600 }}>
          <IconAlert size={16} />
          {title}
        </h1>
        <button type="button" className="btn icon-btn" onClick={onCancel} aria-label="关闭">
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
        <button type="button" className="btn" autoFocus={danger} onClick={onCancel}>
          {cancelLabel}
        </button>
        <button
          type="button"
          className={`btn ${danger ? "danger" : "primary"}`}
          autoFocus={!danger}
          onClick={onConfirm}
        >
          {confirmLabel}
        </button>
      </div>
    </ModalDialog>
  );
};
