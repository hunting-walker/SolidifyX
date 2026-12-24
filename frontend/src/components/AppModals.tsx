/**
 * 工作台根级弹窗集合组件。
 *
 * 集中托管退出确认、未保存配置编译确认、离开配置确认、文件浏览器，
 * 以及按需 `React.lazy` 懒加载的偏好设置弹窗与新建工程向导弹窗。
 */
import React from "react";
import type { InitFromCliResponse, ProjectOpenResponse, UserPreferences } from "../types";
import { ConfirmModal } from "./ConfirmModal";
import { FsPickerModal } from "./FsPickerModal";

const LazyNewProjectWizardModal = React.lazy(() =>
  import("./NewProjectWizardModal").then((m) => ({ default: m.NewProjectWizardModal }))
);
const LazyUserPrefsModal = React.lazy(() =>
  import("./UserPrefsModal").then((m) => ({ default: m.UserPrefsModal }))
);

interface AppModalsProps {
  confirmExitOpen: boolean;
  onCancelExit: () => void;
  onConfirmExit: () => void;
  confirmCompileDirtyOpen: boolean;
  onCancelCompileDirty: () => void;
  onConfirmCompileDirty: () => void;
  pendingNavAction: (() => void) | null;
  onCancelPendingNav: () => void;
  onConfirmPendingNav: () => void;
  pickerMode: "csv" | "project" | null;
  project: ProjectOpenResponse | null;
  outputRoot: string;
  lastBrowseDir: string;
  onClosePicker: () => void;
  onSelectFsPath: (mode: "csv" | "project", selected: string) => void;
  prefsOpen: boolean;
  userPrefs: UserPreferences | null;
  userHomeDir: string;
  logsDir: string;
  onClosePrefs: () => void;
  onSavePrefs: (patch: Partial<UserPreferences>) => Promise<void>;
  onResetPrefs: () => Promise<void>;
  wizardOpen: boolean;
  defaultPathMode: "relative" | "absolute";
  samplesDir: string;
  onCloseWizard: () => void;
  onWizardCreatedForEdit: (res: InitFromCliResponse) => void;
  onWizardCreatedForBuild: (res: InitFromCliResponse) => void;
  onLog: (level: "INFO" | "WARN" | "ERROR", msg: string) => void;
}

export const AppModals: React.FC<AppModalsProps> = ({
  confirmExitOpen,
  onCancelExit,
  onConfirmExit,
  confirmCompileDirtyOpen,
  onCancelCompileDirty,
  onConfirmCompileDirty,
  pendingNavAction,
  onCancelPendingNav,
  onConfirmPendingNav,
  pickerMode,
  project,
  outputRoot,
  lastBrowseDir,
  onClosePicker,
  onSelectFsPath,
  prefsOpen,
  userPrefs,
  userHomeDir,
  logsDir,
  onClosePrefs,
  onSavePrefs,
  onResetPrefs,
  wizardOpen,
  defaultPathMode,
  samplesDir,
  onCloseWizard,
  onWizardCreatedForEdit,
  onWizardCreatedForBuild,
  onLog,
}) => (
  <>
    <ConfirmModal
      open={confirmExitOpen}
      title="退出 SolidifyX 工作台"
      message="确定要关闭 SolidifyX 本地工作台服务进程吗？未保存的草稿不会自动写入磁盘。"
      confirmLabel="退出服务"
      danger
      onCancel={onCancelExit}
      onConfirm={onConfirmExit}
    />

    <ConfirmModal
      open={confirmCompileDirtyOpen}
      title="配置尚未保存"
      message="CSV 配置编辑器尚有未保存的修改。若直接编译，后端将仅读取磁盘上的旧 CSV 文件。确定忽略未保存修改并继续编译？"
      confirmLabel="仍按磁盘文件编译"
      danger
      onCancel={onCancelCompileDirty}
      onConfirm={onConfirmCompileDirty}
    />

    <ConfirmModal
      open={Boolean(pendingNavAction)}
      title="离开配置工作台"
      message="CSV 配置编辑器尚有未保存的修改，切换面板将丢失未保存草稿，确定继续？"
      confirmLabel="放弃修改并切换"
      danger
      onCancel={onCancelPendingNav}
      onConfirm={onConfirmPendingNav}
    />

    {pickerMode && (
      <FsPickerModal
        mode={pickerMode}
        initialPath={pickerMode === "project" ? project?.project_dir || outputRoot : lastBrowseDir || undefined}
        onClose={onClosePicker}
        onSelect={(selected) => onSelectFsPath(pickerMode, selected)}
      />
    )}

    {prefsOpen && userPrefs && (
      <React.Suspense fallback={null}>
        <LazyUserPrefsModal
          open={prefsOpen}
          userHomeDir={userHomeDir}
          logsDir={logsDir}
          preferences={userPrefs}
          onClose={onClosePrefs}
          onSave={onSavePrefs}
          onReset={onResetPrefs}
        />
      </React.Suspense>
    )}

    {wizardOpen && (
      <React.Suspense fallback={null}>
        <LazyNewProjectWizardModal
          defaultOutputDir={outputRoot}
          defaultPathMode={defaultPathMode}
          samplesDir={samplesDir}
          onClose={onCloseWizard}
          onLog={onLog}
          onCreatedForEdit={onWizardCreatedForEdit}
          onCreatedForBuild={onWizardCreatedForBuild}
        />
      </React.Suspense>
    )}
  </>
);
