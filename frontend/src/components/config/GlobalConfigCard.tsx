/**
 * 全局设备参数配置卡片（基板尺寸、层厚序列、层间等待与高级全局选项）。
 */
import React, { useId } from "react";
import type { GlobalConfigForm } from "../../types";
import { DraftNumberInput } from "../DraftNumberInput";
import { parseFloatListInput } from "./configHelpers";

export const GLOBAL_ADVANCED_FIELDS = new Set([
  "wait_before_layer_s",
  "time_decimal_places",
  "empty_layer_policy",
  "visualize_max_dpi",
]);

interface GlobalConfigCardProps {
  globalCfg: GlobalConfigForm;
  layerThicknessDraft: string;
  waitAfterDraft: string;
  waitBeforeDraft: string;
  fieldErrorMap: Map<string, string>;
  highlightedFieldKey: string | null;
  fieldWrapRefs: React.MutableRefObject<Record<string, HTMLDivElement | null>>;
  advDetailsRef: React.RefObject<HTMLDetailsElement | null>;
  onLayerThicknessDraftChange: (v: string) => void;
  onWaitAfterDraftChange: (v: string) => void;
  onWaitBeforeDraftChange: (v: string) => void;
  onUpdateGlobalCfg: (patch: Partial<GlobalConfigForm>) => void;
}

const KeyHint: React.FC<{ csvKey: string }> = ({ csvKey }) => (
  <span className="csv-key-hint">{csvKey}</span>
);

export const GlobalConfigCard: React.FC<GlobalConfigCardProps> = ({
  globalCfg,
  layerThicknessDraft,
  waitAfterDraft,
  waitBeforeDraft,
  fieldErrorMap,
  highlightedFieldKey,
  fieldWrapRefs,
  advDetailsRef,
  onLayerThicknessDraftChange,
  onWaitAfterDraftChange,
  onWaitBeforeDraftChange,
  onUpdateGlobalCfg,
}) => {
  const idPrefix = useId();
  const wrapCls = (field: string) => {
    const errKey = `global:0:${field}`;
    const hasErr = fieldErrorMap.has(errKey);
    const isFlash = highlightedFieldKey === errKey;
    return `field-row ${hasErr ? "has-err" : ""} ${isFlash ? "flash-field" : ""}`;
  };

  return (
    <div className="card">
      <div className="card-title">
        <span>全局基板与层厚设置</span>
      </div>
      <div className="grid-2">
        <div
          className={wrapCls("base_plate_x_mm")}
          ref={(el) => {
            fieldWrapRefs.current["global:base_plate_x_mm"] = el;
          }}
          title="Base_plate_size_x：基板 X 尺寸 (mm)"
        >
          <label className="field-label-row" htmlFor={`${idPrefix}-base_plate_x_mm`}>
            <span>基板 X (mm)</span>
            <KeyHint csvKey="Base_plate_size_x" />
          </label>
          <DraftNumberInput
            id={`${idPrefix}-base_plate_x_mm`}
            value={globalCfg.base_plate_x_mm}
            fallback={100}
            min={1}
            hasError={fieldErrorMap.has("global:0:base_plate_x_mm")}
            onCommit={(v) => onUpdateGlobalCfg({ base_plate_x_mm: v })}
          />
        </div>
        <div
          className={wrapCls("base_plate_y_mm")}
          ref={(el) => {
            fieldWrapRefs.current["global:base_plate_y_mm"] = el;
          }}
          title="Base_plate_size_y：基板 Y 尺寸 (mm)"
        >
          <label className="field-label-row" htmlFor={`${idPrefix}-base_plate_y_mm`}>
            <span>基板 Y (mm)</span>
            <KeyHint csvKey="Base_plate_size_y" />
          </label>
          <DraftNumberInput
            id={`${idPrefix}-base_plate_y_mm`}
            value={globalCfg.base_plate_y_mm}
            fallback={100}
            min={1}
            hasError={fieldErrorMap.has("global:0:base_plate_y_mm")}
            onCommit={(v) => onUpdateGlobalCfg({ base_plate_y_mm: v })}
          />
        </div>
        <div
          className={wrapCls("layer_thickness_um")}
          ref={(el) => {
            fieldWrapRefs.current["global:layer_thickness_um"] = el;
          }}
          title="Layer_thickness：名义层厚 (um，支持逗号分隔序列)"
        >
          <label className="field-label-row" htmlFor={`${idPrefix}-layer_thickness_um`}>
            <span>名义层厚 (um)</span>
            <KeyHint csvKey="Layer_thickness" />
          </label>
          <input
            id={`${idPrefix}-layer_thickness_um`}
            type="text"
            className={fieldErrorMap.has("global:0:layer_thickness_um") ? "input-error" : undefined}
            value={layerThicknessDraft}
            onChange={(e) => onLayerThicknessDraftChange(e.target.value)}
            onBlur={() => {
              const parsed = parseFloatListInput(layerThicknessDraft, globalCfg.layer_thickness_um);
              onLayerThicknessDraftChange(parsed.join(","));
              onUpdateGlobalCfg({ layer_thickness_um: parsed });
            }}
          />
        </div>
        <div
          className={wrapCls("wait_after_layer_s")}
          ref={(el) => {
            fieldWrapRefs.current["global:wait_after_layer_s"] = el;
          }}
          title="Wait_time_after_layer：每层后等待时间 (s)"
        >
          <label className="field-label-row" htmlFor={`${idPrefix}-wait_after_layer_s`}>
            <span>层后等待 (s)</span>
            <KeyHint csvKey="Wait_time_after_layer" />
          </label>
          <input
            id={`${idPrefix}-wait_after_layer_s`}
            type="text"
            className={fieldErrorMap.has("global:0:wait_after_layer_s") ? "input-error" : undefined}
            value={waitAfterDraft}
            onChange={(e) => onWaitAfterDraftChange(e.target.value)}
            onBlur={() => {
              const parsed = parseFloatListInput(waitAfterDraft, globalCfg.wait_after_layer_s);
              onWaitAfterDraftChange(parsed.join(","));
              onUpdateGlobalCfg({ wait_after_layer_s: parsed });
            }}
          />
        </div>
      </div>

      <details className="details-group" ref={advDetailsRef}>
        <summary>高级全局选项（等待 / 精度 / 空层 / 出图）</summary>
        <div className="details-body grid-2">
          <div
            className={wrapCls("wait_before_layer_s")}
            ref={(el) => {
              fieldWrapRefs.current["global:wait_before_layer_s"] = el;
            }}
            title="Wait_time_before_layer：每层前等待时间 (s)"
          >
            <label className="field-label-row" htmlFor={`${idPrefix}-wait_before_layer_s`}>
              <span>层前等待 (s)</span>
              <KeyHint csvKey="Wait_time_before_layer" />
            </label>
            <input
              id={`${idPrefix}-wait_before_layer_s`}
              type="text"
              className={fieldErrorMap.has("global:0:wait_before_layer_s") ? "input-error" : undefined}
              value={waitBeforeDraft}
              onChange={(e) => onWaitBeforeDraftChange(e.target.value)}
              onBlur={() => {
                const parsed = parseFloatListInput(waitBeforeDraft, [0]);
                onWaitBeforeDraftChange(parsed.join(","));
                onUpdateGlobalCfg({ wait_before_layer_s: parsed });
              }}
            />
          </div>
          <div
            className={wrapCls("time_decimal_places")}
            ref={(el) => {
              fieldWrapRefs.current["global:time_decimal_places"] = el;
            }}
            title="Time_decimal_places：第 6~8 列时间精度小数位 (3~6)"
          >
            <label className="field-label-row" htmlFor={`${idPrefix}-time_decimal_places`}>
              <span>时间小数位 (3~6)</span>
              <KeyHint csvKey="Time_decimal_places" />
            </label>
            <DraftNumberInput
              id={`${idPrefix}-time_decimal_places`}
              value={globalCfg.time_decimal_places}
              fallback={6}
              min={3}
              max={6}
              integer
              hasError={fieldErrorMap.has("global:0:time_decimal_places")}
              onCommit={(v) => onUpdateGlobalCfg({ time_decimal_places: v })}
            />
          </div>
          <div
            className={wrapCls("empty_layer_policy")}
            ref={(el) => {
              fieldWrapRefs.current["global:empty_layer_policy"] = el;
            }}
            title="Empty_layer_policy：空层保护策略"
          >
            <label className="field-label-row" htmlFor={`${idPrefix}-empty_layer_policy`}>
              <span>空层策略</span>
              <KeyHint csvKey="Empty_layer_policy" />
            </label>
            <select
              id={`${idPrefix}-empty_layer_policy`}
              className={fieldErrorMap.has("global:0:empty_layer_policy") ? "input-error" : undefined}
              value={globalCfg.empty_layer_policy}
              onChange={(e) =>
                onUpdateGlobalCfg({
                  empty_layer_policy: e.target.value as "placeholder" | "error",
                })
              }
            >
              <option value="placeholder">安全占位跳过</option>
              <option value="error">严格报错中止</option>
            </select>
          </div>
          <div
            className={wrapCls("visualize_max_dpi")}
            ref={(el) => {
              fieldWrapRefs.current["global:visualize_max_dpi"] = el;
            }}
            title="Visualize_max_dpi：离线出图最大 DPI"
          >
            <label className="field-label-row" htmlFor={`${idPrefix}-visualize_max_dpi`}>
              <span>离线出图 DPI</span>
              <KeyHint csvKey="Visualize_max_dpi" />
            </label>
            <DraftNumberInput
              id={`${idPrefix}-visualize_max_dpi`}
              value={globalCfg.visualize_max_dpi}
              fallback={300}
              min={72}
              max={1200}
              integer
              hasError={fieldErrorMap.has("global:0:visualize_max_dpi")}
              onCommit={(v) => onUpdateGlobalCfg({ visualize_max_dpi: v })}
            />
          </div>
        </div>
      </details>
    </div>
  );
};
