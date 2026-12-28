/**
 * 配置编辑器顶部工具卡片组件。
 *
 * 呈现标题、未保存脏徽章、恢复已保存版本/返回按钮、可点击定位的校验错误与排布错误条、
 * 以及 CSV 路径栏与常用文件操作按钮。
 */
import React, { useId } from "react";
import type { ConfigValidationError } from "../../types";
import { IconChevronLeft } from "../Icons";
import type { ConfirmRequest } from "./useConfigPresetsAndDoe";

interface ConfigHeaderCardProps {
  csvPath: string;
  isDirty: boolean;
  hasDiskSnapshot: boolean;
  validationErrors: ConfigValidationError[];
  layoutError: string;
  onCsvPathChange: (nextPath: string) => void;
  onGuardDirtyAction: (confirm: ConfirmRequest) => void;
  onRevertToDisk: () => void;
  onClose: () => void;
  onJumpToError: (err: ConfigValidationError) => void;
  onOpenCsvPicker: () => void;
  onSaveAsCsvPicker: () => void;
  onReloadCsv: () => void;
  onRestoreDefaultTemplate: () => void;
  onOpenMatrixView: () => void;
}

export const ConfigHeaderCard: React.FC<ConfigHeaderCardProps> = ({
  csvPath,
  isDirty,
  hasDiskSnapshot,
  validationErrors,
  layoutError,
  onCsvPathChange,
  onGuardDirtyAction,
  onRevertToDisk,
  onClose,
  onJumpToError,
  onOpenCsvPicker,
  onSaveAsCsvPicker,
  onReloadCsv,
  onRestoreDefaultTemplate,
  onOpenMatrixView,
}) => {
  const csvInputId = useId();
  return (
  <div className="card">
    <div className="card-title">
      <span style={{ display: "flex", alignItems: "center", gap: 6 }}>
        <span>工艺参数配置</span>
        {isDirty && <span className="badge warn-badge">未保存 ●</span>}
      </span>
      <div style={{ display: "flex", gap: 4 }}>
        {hasDiskSnapshot && isDirty && (
          <button
            type="button"
            className="btn btn-compact"
            onClick={() =>
              onGuardDirtyAction({
                title: "恢复已保存版本",
                message: "确认放弃当前未保存的内存修改，恢复为磁盘上的 CSV 快照？",
                confirmLabel: "恢复",
                danger: true,
                action: onRevertToDisk,
              })
            }
          >
            恢复已保存版本
          </button>
        )}
        <button
          type="button"
          className="btn btn-compact"
          style={{ display: "inline-flex", alignItems: "center", gap: 3 }}
          onClick={() =>
            onGuardDirtyAction({
              title: "离开配置工作台",
              message: "当前存在未保存的 CSV 草稿修改，返回后未保存修改将丢失，确定离开？",
              confirmLabel: "确定返回",
              danger: true,
              action: onClose,
            })
          }
        >
          <IconChevronLeft size={12} />
          <span>返回</span>
        </button>
      </div>
    </div>

    {(validationErrors.length > 0 || layoutError) && (
      <div className="validation-bar">
        {validationErrors.map((err, i) => (
          <button
            key={`${err.scope}-${err.part_id}-${err.field}-${i}`}
            type="button"
            className="validation-item-btn"
            onClick={() => onJumpToError(err)}
          >
            • {err.scope === "global" ? "[全局]" : `[P${err.part_id}]`} {err.message} (点击定位)
          </button>
        ))}
        {layoutError && <div style={{ fontSize: 11 }}>• [排布] {layoutError}</div>}
      </div>
    )}

    <div className="field-row">
      <label htmlFor={csvInputId}>配置文件路径 (.csv)</label>
      <div className="input-group">
        <input id={csvInputId} type="text" value={csvPath} onChange={(e) => onCsvPathChange(e.target.value)} />
        <button
          type="button"
          className="btn"
          onClick={() =>
            onGuardDirtyAction({
              title: "打开其他 CSV",
              message: "当前存在未保存修改，打开新 CSV 后将替换当前草稿，是否继续？",
              confirmLabel: "继续浏览",
              danger: true,
              action: onOpenCsvPicker,
            })
          }
        >
          打开
        </button>
        <button type="button" className="btn" onClick={onSaveAsCsvPicker}>
          另存为
        </button>
      </div>
    </div>

    <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
      <button
        type="button"
        className="btn"
        style={{ flex: 1 }}
        onClick={() =>
          onGuardDirtyAction({
            title: "重新加载 CSV",
            message: "当前存在未保存修改，重新从磁盘读取将覆盖草稿，是否继续？",
            confirmLabel: "重新加载",
            danger: true,
            action: onReloadCsv,
          })
        }
      >
        重新加载
      </button>
      <button
        type="button"
        className="btn"
        style={{ flex: 1 }}
        onClick={() =>
          onGuardDirtyAction({
            title: "恢复默认模板",
            message: "确认重置为默认空白配置模板？当前未保存修改将丢失。",
            confirmLabel: "确认恢复",
            danger: true,
            action: onRestoreDefaultTemplate,
          })
        }
      >
        恢复默认模板
      </button>
      <button type="button" className="btn primary" style={{ flex: 1.2 }} onClick={onOpenMatrixView}>
        多零件表格视图
      </button>
    </div>
  </div>
  );
};
