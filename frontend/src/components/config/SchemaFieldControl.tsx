/**
 * 配置编辑器单字段动态控件渲染器（依据后端 Schema 渲染开关/枚举/数值/序列列表/文件路径拾取与校验高亮）。
 */
import React, { useId } from "react";
import type { CliInspectResponse, ConfigFieldSchema, PartConfigForm } from "../../types";
import { DraftNumberInput } from "../DraftNumberInput";
import type { FsPickerMode } from "../FsPickerModal";
import { IconCheck } from "../Icons";
import { parseFloatListInput, parseIntListInput } from "./configHelpers";

export type PartPickerTarget = "cli_cur" | "support_cur" | "rules_cur";

interface SchemaFieldControlProps {
  field: ConfigFieldSchema;
  part: PartConfigForm;
  activeIdx: number;
  cliInfo: CliInspectResponse | null;
  errMsg?: string;
  isFlash: boolean;
  lockSpotXY: boolean;
  spotDwellDraft: string;
  supportIdsDraft: string;
  fieldWrapRefs: React.MutableRefObject<Record<string, HTMLDivElement | null>>;
  onLockSpotXYChange: (locked: boolean) => void;
  onSpotDwellDraftChange: (v: string) => void;
  onSupportIdsDraftChange: (v: string) => void;
  onUpdatePart: (patch: Partial<PartConfigForm>) => void;
  onOpenPicker: (mode: FsPickerMode, target: PartPickerTarget) => void;
}

export const SchemaFieldControl: React.FC<SchemaFieldControlProps> = ({
  field: f,
  part,
  activeIdx,
  cliInfo,
  errMsg,
  isFlash,
  lockSpotXY,
  spotDwellDraft,
  supportIdsDraft,
  fieldWrapRefs,
  onLockSpotXYChange,
  onSpotDwellDraftChange,
  onSupportIdsDraftChange,
  onUpdatePart,
  onOpenPicker,
}) => {
  const controlId = useId();
  const rec = part as unknown as Record<string, unknown>;
  const rawVal = rec[f.field];
  const wrapClass = `field-row schema-field ${errMsg ? "has-err" : ""} ${isFlash ? "flash-field" : ""}`;
  const setRef = (el: HTMLDivElement | null) => {
    fieldWrapRefs.current[f.field] = el;
  };

  if (f.field === "spot_offset_x_mm" || f.field === "spot_offset_y_mm") {
    const isX = f.field === "spot_offset_x_mm";
    return (
      <div key={f.field} className={wrapClass} ref={setRef} title={`${f.csv_key}：${f.description}`}>
        <div className="field-label-row">
          <label htmlFor={controlId}>
            {f.label} ({f.unit || "mm"}) <span className="csv-key-hint">{f.csv_key}</span>
          </label>
          {isX && (
            <label className="check-label" style={{ fontSize: 10 }}>
              <input
                type="checkbox"
                checked={lockSpotXY}
                onChange={(e) => onLockSpotXYChange(e.target.checked)}
              />
              锁定 X=Y
            </label>
          )}
        </div>
        <DraftNumberInput
          id={controlId}
          syncKey={activeIdx}
          value={Number(rawVal) || 0.05}
          fallback={0.05}
          min={f.min ?? undefined}
          hasError={Boolean(errMsg)}
          onCommit={(v) =>
            onUpdatePart(
              lockSpotXY
                ? { spot_offset_x_mm: v, spot_offset_y_mm: v }
                : isX
                  ? { spot_offset_x_mm: v }
                  : { spot_offset_y_mm: v }
            )
          }
        />
      </div>
    );
  }

  if (f.field === "spot_dwell_time_s") {
    return (
      <div key={f.field} className={wrapClass} ref={setRef} title={`${f.csv_key}：${f.description}`}>
        <label className="field-label-row" htmlFor={controlId}>
          <span>
            {f.label} {f.unit ? `(${f.unit})` : ""}
          </span>
          <span className="csv-key-hint">{f.csv_key}</span>
        </label>
        <input
          id={controlId}
          type="text"
          className={errMsg ? "input-error" : undefined}
          value={spotDwellDraft}
          onChange={(e) => onSpotDwellDraftChange(e.target.value)}
          onBlur={() => {
            const fallback = part.spot_dwell_time_s.length > 0 ? part.spot_dwell_time_s : [0.002];
            const parsed = parseFloatListInput(spotDwellDraft, fallback);
            onSpotDwellDraftChange(parsed.join(","));
            onUpdatePart({ spot_dwell_time_s: parsed });
          }}
        />
      </div>
    );
  }

  if (f.field === "support_entity_ids") {
    return (
      <div
        key={f.field}
        className={wrapClass}
        style={{ gridColumn: "1 / -1" }}
        ref={setRef}
        title={`${f.csv_key}：${f.description}`}
      >
        <label className="field-label-row" htmlFor={controlId}>
          <span>{f.label}</span>
          <span className="csv-key-hint">{f.csv_key}</span>
        </label>
        <input
          id={controlId}
          type="text"
          placeholder="如 2,3"
          className={errMsg ? "input-error" : undefined}
          value={supportIdsDraft}
          onChange={(e) => onSupportIdsDraftChange(e.target.value)}
          onBlur={() => {
            const parsed = parseIntListInput(supportIdsDraft);
            onSupportIdsDraftChange(parsed.join(","));
            onUpdatePart({ support_entity_ids: parsed });
          }}
        />
        {cliInfo && cliInfo.closed_entity_ids.length > 1 && (
          <div style={{ display: "flex", gap: 4, flexWrap: "wrap", marginTop: 2 }}>
            {cliInfo.closed_entity_ids.map((eid) => {
              const active = part.support_entity_ids.includes(eid);
              return (
                <button
                  key={eid}
                  type="button"
                  className={`chip-btn ${active ? "active" : ""}`}
                  style={{ display: "inline-flex", alignItems: "center", gap: 3 }}
                  onClick={() => {
                    const next = active
                      ? part.support_entity_ids.filter((x) => x !== eid)
                      : [...part.support_entity_ids, eid].sort((a, b) => a - b);
                    onSupportIdsDraftChange(next.join(","));
                    onUpdatePart({ support_entity_ids: next });
                  }}
                >
                  <span>ID {eid}</span>
                  {active && <IconCheck size={11} />}
                </button>
              );
            })}
          </div>
        )}
      </div>
    );
  }

  if (f.type === "path") {
    const pickerMap: Record<string, PartPickerTarget> = {
      cli_file_path: "cli_cur",
      support_cli_file_path: "support_cur",
      override_rules_path: "rules_cur",
    };
    const pTgt = pickerMap[f.field];
    return (
      <div
        key={f.field}
        className={wrapClass}
        style={{ gridColumn: "1 / -1" }}
        ref={setRef}
        title={`${f.csv_key}：${f.description}`}
      >
        <label className="field-label-row" htmlFor={controlId}>
          <span>{f.label}</span>
          <span className="csv-key-hint">{f.csv_key}</span>
        </label>
        <div className="input-group">
          <input
            id={controlId}
            type="text"
            className={errMsg ? "input-error" : undefined}
            value={String(rawVal ?? "")}
            onChange={(e) => onUpdatePart({ [f.field]: e.target.value } as Partial<PartConfigForm>)}
          />
          {pTgt && (
            <button
              className="btn"
              type="button"
              onClick={() => onOpenPicker(pTgt === "rules_cur" ? "json" : "cli", pTgt)}
            >
              浏览
            </button>
          )}
        </div>
      </div>
    );
  }

  if (f.type === "switch") {
    return (
      <div key={f.field} className={wrapClass} ref={setRef} title={`${f.csv_key}：${f.description}`}>
        <label className="check-label" style={{ paddingTop: 10, color: "var(--text-main)" }}>
          <input
            type="checkbox"
            checked={Number(rawVal) === 1}
            onChange={(e) =>
              onUpdatePart({ [f.field]: e.target.checked ? 1 : 0 } as Partial<PartConfigForm>)
            }
          />
          <span>{f.label}</span>
        </label>
        <span className="csv-key-hint" style={{ paddingLeft: 20 }}>
          {f.csv_key}
        </span>
      </div>
    );
  }

  if (f.type === "enum" && f.options) {
    const isNum = typeof f.options[0]?.value === "number";
    return (
      <div key={f.field} className={wrapClass} ref={setRef} title={`${f.csv_key}：${f.description}`}>
        <label className="field-label-row" htmlFor={controlId}>
          <span>{f.label}</span>
          <span className="csv-key-hint">{f.csv_key}</span>
        </label>
        <select
          id={controlId}
          className={errMsg ? "input-error" : undefined}
          value={String(rawVal ?? "")}
          onChange={(e) =>
            onUpdatePart({
              [f.field]: isNum ? Number(e.target.value) : e.target.value,
            } as Partial<PartConfigForm>)
          }
        >
          {f.options.map((op) => (
            <option key={String(op.value)} value={String(op.value)}>
              {op.label}
            </option>
          ))}
        </select>
      </div>
    );
  }

  if (f.type === "float" || f.type === "int") {
    const numVal = Number(rawVal);
    const disabled =
      (f.field === "cx_mm" || f.field === "cy_mm") &&
      part.geometry_source === "cli" &&
      part.coordinate_mode === "keep_magics";
    return (
      <div key={f.field} className={wrapClass} ref={setRef} title={`${f.csv_key}：${f.description}`}>
        <label className="field-label-row" htmlFor={controlId}>
          <span>
            {f.label}
            {f.unit ? ` (${f.unit})` : ""}
          </span>
          <span className="csv-key-hint">{f.csv_key}</span>
        </label>
        <DraftNumberInput
          id={controlId}
          syncKey={`${activeIdx}-${part.cx_mm}-${part.cy_mm}`}
          value={Number.isFinite(numVal) ? numVal : 0}
          fallback={f.min ?? 0}
          min={f.min ?? undefined}
          max={f.max ?? undefined}
          integer={f.type === "int"}
          disabled={disabled}
          hasError={Boolean(errMsg)}
          onCommit={(v) => onUpdatePart({ [f.field]: v } as Partial<PartConfigForm>)}
        />
      </div>
    );
  }

  return (
    <div key={f.field} className={wrapClass} ref={setRef} title={`${f.csv_key}：${f.description}`}>
      <label className="field-label-row" htmlFor={controlId}>
        <span>
          {f.label}
          {f.unit ? ` (${f.unit})` : ""}
        </span>
        <span className="csv-key-hint">{f.csv_key}</span>
      </label>
      <input
        id={controlId}
        type="text"
        className={errMsg ? "input-error" : undefined}
        value={String(rawVal ?? "")}
        onChange={(e) => onUpdatePart({ [f.field]: e.target.value } as Partial<PartConfigForm>)}
      />
    </div>
  );
};
