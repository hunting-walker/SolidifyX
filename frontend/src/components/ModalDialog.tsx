/**
 * 基于原生 `<dialog>` + `showModal()` 的通用模态弹窗封装。
 *
 * 自动获得 Top Layer 堆叠、背景 `inert`、焦点锁定与关闭焦点归还；
 * 支持声明式 `closedby` 与老浏览器（Safari）指针坐标双校验轻点关闭回退。
 */
import React, { useEffect, useRef } from "react";
import { createPortal } from "react-dom";

export interface ModalDialogProps {
  open: boolean;
  onClose: () => void;
  lightDismiss?: boolean;
  dismissDisabled?: boolean;
  labelledBy?: string;
  ariaLabel?: string;
  className?: string;
  style?: React.CSSProperties;
  children: React.ReactNode;
}

export const ModalDialog: React.FC<ModalDialogProps> = ({
  open,
  onClose,
  lightDismiss = true,
  dismissDisabled = false,
  labelledBy,
  ariaLabel,
  className,
  style,
  children,
}) => {
  const dialogRef = useRef<HTMLDialogElement | null>(null);
  const onCloseRef = useRef(onClose);
  const dismissDisabledRef = useRef(dismissDisabled);
  const lightDismissRef = useRef(lightDismiss);
  const closingByPropRef = useRef(false);

  onCloseRef.current = onClose;
  dismissDisabledRef.current = dismissDisabled;
  lightDismissRef.current = lightDismiss;

  useEffect(() => {
    const dlg = dialogRef.current;
    if (!open || !dlg) return;

    closingByPropRef.current = false;
    if (!dlg.open) {
      dlg.showModal();
    }

    const handleCancel = (ev: Event) => {
      if (dismissDisabledRef.current) {
        ev.preventDefault();
      }
    };

    const handleClose = () => {
      dlg.returnValue = "";
      if (closingByPropRef.current) return;
      if (dismissDisabledRef.current) {
        // Guard against forced close-watcher dismissal (e.g. repeated Esc) while busy.
        if (!dlg.open) dlg.showModal();
        return;
      }
      onCloseRef.current();
    };

    dlg.addEventListener("cancel", handleCancel);
    dlg.addEventListener("close", handleClose);

    const hasNativeClosedBy = "closedBy" in HTMLDialogElement.prototype;
    let pressedOutside = false;

    const isOutsideDialog = (ev: PointerEvent): boolean => {
      if (ev.target !== dlg) return false;
      const r = dlg.getBoundingClientRect();
      return (
        ev.clientX < r.left ||
        ev.clientX > r.right ||
        ev.clientY < r.top ||
        ev.clientY > r.bottom
      );
    };

    const handlePointerDown = (ev: PointerEvent) => {
      pressedOutside = isOutsideDialog(ev);
    };

    const handlePointerUp = (ev: PointerEvent) => {
      const shouldClose =
        pressedOutside &&
        isOutsideDialog(ev) &&
        !dismissDisabledRef.current &&
        lightDismissRef.current;
      pressedOutside = false;
      if (shouldClose) {
        dlg.close();
      }
    };

    if (!hasNativeClosedBy) {
      dlg.addEventListener("pointerdown", handlePointerDown);
      dlg.addEventListener("pointerup", handlePointerUp);
    }

    return () => {
      dlg.removeEventListener("cancel", handleCancel);
      dlg.removeEventListener("close", handleClose);
      if (!hasNativeClosedBy) {
        dlg.removeEventListener("pointerdown", handlePointerDown);
        dlg.removeEventListener("pointerup", handlePointerUp);
      }
      if (dlg.open) {
        closingByPropRef.current = true;
        dlg.returnValue = "";
        dlg.close();
      }
    };
  }, [open]);

  if (!open) return null;

  const closedByValue = dismissDisabled
    ? "none"
    : lightDismiss
      ? "any"
      : "closerequest";

  const dialogEl = (
    <dialog
      ref={dialogRef}
      className={className ? `modal-dialog ${className}` : "modal-dialog"}
      style={style}
      aria-labelledby={labelledBy}
      aria-label={labelledBy ? undefined : ariaLabel}
      {...({ closedby: closedByValue } as Record<string, unknown>)}
    >
      {children}
    </dialog>
  );

  return typeof document !== "undefined" ? createPortal(dialogEl, document.body) : dialogEl;
};
