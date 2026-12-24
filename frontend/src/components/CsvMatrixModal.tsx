/**
 * 多零件参数横向对比矩阵弹窗（支持关键字搜索、仅差异项钉选、一键对齐 P1 与线性递增填充）。
 */
import React, { useEffect, useMemo, useRef, useState } from "react";
import type {
  ConfigFieldSchema,
  ConfigGroupSchema,
  ConfigValidationError,
  PartConfigForm,
} from "../types";
import { DraftNumberInput } from "./DraftNumberInput";
import { IconChevronDown, IconChevronRight } from "./Icons";

interface CsvMatrixModalProps {
  groups: ConfigGroupSchema[];
  partFields: ConfigFieldSchema[];
  parts: PartConfigForm[];
  validationErrors: ConfigValidationError[];
  onChangeParts: (nextParts: PartConfigForm[]) => void;
  onSelectPart?: (partIdx: number) => void;
  onClose: () => void;
}

function serializeCellValue(val: unknown): string {
  if (Array.isArray(val)) return val.join(", ");
  if (val === undefined || val === null) return "";
  return String(val);
}

export const CsvMatrixModal: React.FC<CsvMatrixModalProps> = ({
  groups,
  partFields,
  parts,
  validationErrors,
  onChangeParts,
  onSelectPart,
  onClose,
}) => {
  const backdropPressedRef = useRef(false);
  const rampBackdropPressedRef = useRef(false);
  const [search, setSearch] = useState("");
  const [onlyDiff, setOnlyDiff] = useState(false);
  const [pinnedDiffFields, setPinnedDiffFields] = useState<Set<string>>(new Set());
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});
  const [rampPopup, setRampPopup] = useState<{
    field: ConfigFieldSchema;
    startVal: number;
    stepVal: number;
  } | null>(null);

  useEffect(() => {
    if (!onlyDiff || parts.length <= 1) {
      setPinnedDiffFields(new Set());
      return;
    }
    const diffSet = new Set<string>();
    for (const f of partFields) {
      if (f.field === "part_id") continue;
      const firstVal = serializeCellValue((parts[0] as unknown as Record<string, unknown>)[f.field]);
      if (parts.some((p) => serializeCellValue((p as unknown as Record<string, unknown>)[f.field]) !== firstVal)) {
        diffSet.add(f.field);
      }
    }
    setPinnedDiffFields(diffSet);
  }, [onlyDiff]);

  useEffect(() => {
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key !== "Escape") return;
      if (rampPopup) setRampPopup(null);
      else onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [rampPopup, onClose]);

  const errSet = useMemo(() => {
    const s = new Set<string>();
    for (const err of validationErrors) {
      if (err.scope === "part" && err.part_id) {
        s.add(`${err.part_id}:${err.field}`);
      }
    }
    return s;
  }, [validationErrors]);

  const editableFields = useMemo(
    () => partFields.filter((f) => f.field !== "part_id"),
    [partFields]
  );

  const filteredByGroup = useMemo(() => {
    const q = search.trim().toLowerCase();
    const map = new Map<string, ConfigFieldSchema[]>();
    for (const g of groups) map.set(g.key, []);

    for (const f of editableFields) {
      if (q) {
        const hit =
          f.label.toLowerCase().includes(q) ||
          f.csv_key.toLowerCase().includes(q) ||
          f.field.toLowerCase().includes(q);
        if (!hit) continue;
      }
      if (onlyDiff && parts.length > 1) {
        const firstVal = serializeCellValue((parts[0] as unknown as Record<string, unknown>)[f.field]);
        const hasDiff = parts.some(
          (p) => serializeCellValue((p as unknown as Record<string, unknown>)[f.field]) !== firstVal
        );
        if (!hasDiff && !pinnedDiffFields.has(f.field)) continue;
      }
      const list = map.get(f.group) || [];
      list.push(f);
      map.set(f.group, list);
    }
    return map;
  }, [groups, editableFields, search, onlyDiff, pinnedDiffFields, parts]);

  const updateCell = (partIdx: number, fieldName: string, nextVal: unknown) => {
    const next = parts.map((p, idx) =>
      idx === partIdx ? ({ ...p, [fieldName]: nextVal } as PartConfigForm) : p
    );
    onChangeParts(next);
  };

  /** 将 P1 的当前字段值深拷贝同步至其余全部零件。 */
  const syncAllToP1 = (f: ConfigFieldSchema) => {
    if (parts.length <= 1) return;
    const p1Val = (parts[0] as unknown as Record<string, unknown>)[f.field];
    const cloned = Array.isArray(p1Val) ? [...p1Val] : p1Val;
    const next = parts.map((p, idx) =>
      idx === 0 ? p : ({ ...p, [f.field]: Array.isArray(cloned) ? [...cloned] : cloned } as PartConfigForm)
    );
    onChangeParts(next);
  };

  const openRampModal = (f: ConfigFieldSchema) => {
    const raw = (parts[0] as unknown as Record<string, unknown>)[f.field];
    let initStart = 0;
    if (Array.isArray(raw) && raw.length > 0) {
      initStart = Number(raw[0]) || 0;
    } else if (typeof raw === "number") {
      initStart = raw;
    } else {
      initStart = Number(raw) || 0;
    }
    const defaultStep = f.field.includes("power")
      ? 10
      : f.field.includes("speed")
        ? 50
        : f.field.includes("dwell")
          ? 0.0005
          : f.type === "int"
            ? 1
            : 0.05;
    setRampPopup({ field: f, startVal: initStart, stepVal: defaultStep });
  };

  const applyRamp = () => {
    if (!rampPopup) return;
    const { field, startVal, stepVal } = rampPopup;
    const next = parts.map((p, idx) => {
      let val = startVal + idx * stepVal;
      if (field.min !== null && val < field.min) val = field.min;
      if (field.max !== null && val > field.max) val = field.max;
      if (field.type === "int" || field.type === "switch") {
        val = Math.round(val);
      } else {
        val = Number(val.toFixed(6));
      }
      const finalVal = field.type === "float_list" ? [val] : val;
      return { ...p, [field.field]: finalVal } as PartConfigForm;
    });
    onChangeParts(next);
    setRampPopup(null);
  };

  const renderCell = (p: PartConfigForm, partIdx: number, f: ConfigFieldSchema) => {
    const raw = (p as unknown as Record<string, unknown>)[f.field];
    const hasErr = errSet.has(`${p.part_id}:${f.field}`);
    const errStyle = hasErr ? { borderColor: "#ef4444", background: "rgba(239,68,68,0.14)" } : undefined;

    if (f.type === "switch") {
      return (
        <label style={{ display: "inline-flex", alignItems: "center", gap: 6, cursor: "pointer" }}>
          <input
            type="checkbox"
            checked={Number(raw) === 1}
            onChange={(e) => updateCell(partIdx, f.field, e.target.checked ? 1 : 0)}
          />
          <span style={{ fontSize: 11, color: "var(--text-muted)" }}>{Number(raw) === 1 ? "1" : "0"}</span>
        </label>
      );
    }

    if (f.type === "enum" && f.options) {
      const isNum = typeof f.options[0]?.value === "number";
      return (
        <select
          style={errStyle}
          value={String(raw ?? "")}
          onChange={(e) =>
            updateCell(partIdx, f.field, isNum ? Number(e.target.value) : e.target.value)
          }
        >
          {f.options.map((op) => (
            <option key={String(op.value)} value={String(op.value)}>
              {op.label}
            </option>
          ))}
        </select>
      );
    }

    if (f.type === "float" || f.type === "int") {
      const numVal = Number(raw);
      return (
        <DraftNumberInput
          syncKey={`${p.part_id}-${f.field}`}
          value={Number.isFinite(numVal) ? numVal : 0}
          fallback={f.min ?? 0}
          min={f.min ?? undefined}
          max={f.max ?? undefined}
          integer={f.type === "int"}
          hasError={hasErr}
          onCommit={(v) => updateCell(partIdx, f.field, v)}
        />
      );
    }

    if (f.type === "float_list") {
      return (
        <MatrixListInput
          value={Array.isArray(raw) ? raw.join(", ") : String(raw ?? "")}
          style={errStyle}
          onCommit={(txt) => {
            const tokens = txt
              .split(",")
              .map((s) => s.trim())
              .filter((s) => s !== "");
            if (tokens.length === 0) return false;
            const nums = tokens.map((s) => Number(s));
            if (nums.some((n) => !Number.isFinite(n))) return false;
            updateCell(partIdx, f.field, nums);
            return nums.join(", ");
          }}
        />
      );
    }

    if (f.type === "int_list") {
      return (
        <MatrixListInput
          value={Array.isArray(raw) ? raw.join(", ") : String(raw ?? "")}
          style={errStyle}
          onCommit={(txt) => {
            const tokens = txt
              .split(",")
              .map((s) => s.trim())
              .filter((s) => s !== "");
            const nums = tokens.map((s) => Number(s));
            if (nums.some((n) => !Number.isInteger(n))) return false;
            updateCell(partIdx, f.field, nums);
            return nums.join(", ");
          }}
        />
      );
    }

    return (
      <input
        type="text"
        style={errStyle}
        value={String(raw ?? "")}
        onChange={(e) => updateCell(partIdx, f.field, e.target.value)}
      />
    );
  };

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
      <div className="modal-box matrix-modal" role="dialog" aria-modal="true" onClick={(e) => e.stopPropagation()}>
        <div className="wizard-header">
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <strong>多零件参数对比表</strong>
            <span className="badge">{parts.length} 个零件 × {editableFields.length} 项参数</span>
            {validationErrors.length > 0 && (
              <span className="badge fail">{validationErrors.length} 项校验告警</span>
            )}
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <input
              type="text"
              placeholder="搜索参数名或字段键..."
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              style={{ width: 220 }}
            />
            <label className="check-label" style={{ whiteSpace: "nowrap", fontSize: 12 }}>
              <input
                type="checkbox"
                checked={onlyDiff}
                onChange={(e) => setOnlyDiff(e.target.checked)}
              />
              仅显示差异项
            </label>
            <button
              className="btn"
              onClick={() => setCollapsed({})}
            >
              全部展开
            </button>
            <button className="btn primary" onClick={onClose}>
              完成并返回
            </button>
          </div>
        </div>

        <div className="matrix-scroll">
          <table className="matrix-table">
            <thead>
              <tr>
                <th className="matrix-sticky-col">参数名称 / 字段 / 单位</th>
                {parts.map((p, idx) => (
                  <th
                    key={p.part_id}
                    style={{ minWidth: 145, cursor: onSelectPart ? "pointer" : "default" }}
                    onClick={() => onSelectPart && onSelectPart(idx)}
                    title="点击切换左侧当前编辑零件"
                  >
                    P{p.part_id} · {p.geometry_source === "cli" ? "切片" : "矩形"}
                  </th>
                ))}
                <th className="matrix-sticky-ops">快捷操作</th>
              </tr>
            </thead>
            <tbody>
              {groups.map((g) => {
                const rows = filteredByGroup.get(g.key) || [];
                if (rows.length === 0) return null;
                const isCol = !!collapsed[g.key];
                return (
                  <React.Fragment key={g.key}>
                    <tr
                      className="matrix-group-row"
                      onClick={() => setCollapsed((prev) => ({ ...prev, [g.key]: !prev[g.key] }))}
                    >
                      <td colSpan={parts.length + 2}>
                        <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                          {isCol ? <IconChevronRight size={13} /> : <IconChevronDown size={13} />}
                          {g.label} ({rows.length} 项) — <span style={{ fontWeight: 400, color: "var(--text-muted)" }}>{g.description}</span>
                        </span>
                      </td>
                    </tr>
                    {!isCol &&
                      rows.map((f) => {
                        const firstVal = parts.length > 0 ? serializeCellValue((parts[0] as unknown as Record<string, unknown>)[f.field]) : "";
                        const rowHasDiff =
                          parts.length > 1 &&
                          parts.some((p) => serializeCellValue((p as unknown as Record<string, unknown>)[f.field]) !== firstVal);
                        const canRamp = f.type === "float" || f.type === "int" || f.type === "float_list";
                        return (
                          <tr key={f.field} className={rowHasDiff ? "matrix-row-diff" : ""}>
                            <td className="matrix-sticky-col" title={f.description}>
                              <div style={{ fontWeight: 600, fontSize: 12 }}>
                                {f.label}
                                {f.unit ? <span style={{ color: "var(--accent)", marginLeft: 4 }}>({f.unit})</span> : null}
                              </div>
                              <div style={{ fontFamily: "var(--font-mono)", fontSize: 10, color: "var(--text-muted)" }}>
                                {f.csv_key}
                              </div>
                            </td>
                            {parts.map((p, idx) => (
                              <td key={`${f.field}-${p.part_id}`}>{renderCell(p, idx, f)}</td>
                            ))}
                            <td className="matrix-sticky-ops">
                              <div style={{ display: "flex", gap: 4 }}>
                                <button
                                  className="btn"
                                  style={{ padding: "2px 6px", fontSize: 11 }}
                                  disabled={parts.length <= 1}
                                  title="将该行所有零件参数同步为 P1 的当前值"
                                  onClick={() => syncAllToP1(f)}
                                >
                                  同步 P1
                                </button>
                                <button
                                  className="btn"
                                  style={{ padding: "2px 6px", fontSize: 11 }}
                                  disabled={!canRamp || parts.length <= 1}
                                  title="按起始值与步长线性递增填充全部零件"
                                  onClick={() => openRampModal(f)}
                                >
                                  等差填充
                                </button>
                              </div>
                            </td>
                          </tr>
                        );
                      })}
                  </React.Fragment>
                );
              })}
            </tbody>
          </table>
        </div>

        {rampPopup && (
          <div
            className="modal-backdrop"
            style={{ zIndex: 70 }}
            onMouseDown={(e) => {
              rampBackdropPressedRef.current = e.target === e.currentTarget;
            }}
            onClick={(e) => {
              if (rampBackdropPressedRef.current && e.target === e.currentTarget) setRampPopup(null);
              rampBackdropPressedRef.current = false;
            }}
          >
            <div className="modal-box" role="dialog" aria-modal="true" style={{ width: 380, padding: 14, gap: 10 }} onClick={(e) => e.stopPropagation()}>
              <strong>线性递增填充：{rampPopup.field.label} ({rampPopup.field.csv_key})</strong>
              <div className="grid-2">
                <div className="field-row">
                  <label>P1 起始值 {rampPopup.field.unit ? `(${rampPopup.field.unit})` : ""}</label>
                  <DraftNumberInput
                    value={rampPopup.startVal}
                    fallback={0}
                    onCommit={(v) => setRampPopup({ ...rampPopup, startVal: v })}
                  />
                </div>
                <div className="field-row">
                  <label>相邻零件步长 Δ</label>
                  <DraftNumberInput
                    value={rampPopup.stepVal}
                    fallback={0}
                    onCommit={(v) => setRampPopup({ ...rampPopup, stepVal: v })}
                  />
                </div>
              </div>
              <div style={{ fontSize: 11, fontFamily: "var(--font-mono)", color: "var(--text-muted)" }}>
                预览:{" "}
                {parts
                  .slice(0, 5)
                  .map((_, i) => `P${i + 1}=${Number((rampPopup.startVal + i * rampPopup.stepVal).toFixed(5))}`)
                  .join(" , ")}
                {parts.length > 5 ? " ..." : ""}
              </div>
              <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
                <button className="btn" onClick={() => setRampPopup(null)}>
                  取消
                </button>
                <button className="btn primary" onClick={applyRamp}>
                  应用到全部零件
                </button>
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
};

const MatrixListInput: React.FC<{
  value: string;
  style?: React.CSSProperties;
  onCommit: (val: string) => string | boolean | void;
}> = ({ value, style, onCommit }) => {
  const [draft, setDraft] = useState(value);
  React.useEffect(() => {
    setDraft(value);
  }, [value]);
  return (
    <input
      type="text"
      style={style}
      value={draft}
      onChange={(e) => setDraft(e.target.value)}
      onBlur={() => {
        const res = onCommit(draft);
        if (res === false) setDraft(value);
        else if (typeof res === "string") setDraft(res);
      }}
    />
  );
};
