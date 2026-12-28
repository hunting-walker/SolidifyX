/**
 * 支持输入态草稿缓冲的受控数值框：允许清空/输入负号小数点，失焦或回车时再按上下界提交。
 */
import React, { useEffect, useRef, useState } from "react";

export interface DraftNumberInputProps {
  id?: string;
  value: number;
  fallback: number;
  onCommit: (val: number) => void;
  min?: number;
  max?: number;
  step?: number | string;
  integer?: boolean;
  disabled?: boolean;
  hasError?: boolean;
  syncKey?: string | number;
  className?: string;
  style?: React.CSSProperties;
  placeholder?: string;
}

export const DraftNumberInput: React.FC<DraftNumberInputProps> = ({
  id,
  value,
  fallback,
  onCommit,
  min,
  max,
  integer = false,
  disabled = false,
  hasError = false,
  syncKey,
  className,
  style,
  placeholder,
}) => {
  const [draft, setDraft] = useState(() => (Number.isFinite(value) ? String(value) : String(fallback)));
  const focusedRef = useRef(false);

  useEffect(() => {
    if (!focusedRef.current) {
      setDraft(Number.isFinite(value) ? String(value) : String(fallback));
    }
  }, [value, fallback, syncKey]);

  const clampValue = (n: number): number => {
    let v = integer ? Math.round(n) : n;
    if (min !== undefined && v < min) v = min;
    if (max !== undefined && v > max) v = max;
    return v;
  };

  const cls = [hasError ? "input-error" : "", className || "", "tabular"].filter(Boolean).join(" ");

  return (
    <input
      id={id}
      type="text"
      inputMode={integer ? "numeric" : "decimal"}
      disabled={disabled}
      value={draft}
      placeholder={placeholder}
      style={style}
      className={cls}
      onFocus={() => {
        focusedRef.current = true;
      }}
      onChange={(e) => {
        const raw = e.target.value;
        setDraft(raw);
        const trimmed = raw.trim();
        if (
          trimmed === "" ||
          trimmed === "-" ||
          trimmed === "." ||
          trimmed === "-." ||
          trimmed.endsWith(".")
        ) {
          return;
        }
        const parsed = Number(trimmed);
        if (!Number.isFinite(parsed)) return;
        const val = integer ? Math.round(parsed) : parsed;
        if (min !== undefined && val < min) return;
        if (max !== undefined && val > max) return;
        onCommit(val);
      }}
      onBlur={() => {
        focusedRef.current = false;
        const trimmed = draft.trim();
        const parsed = trimmed === "" ? NaN : Number(trimmed);
        const finalVal = clampValue(Number.isFinite(parsed) ? parsed : fallback);
        onCommit(finalVal);
        setDraft(String(finalVal));
      }}
    />
  );
};
