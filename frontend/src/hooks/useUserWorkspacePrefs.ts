/**
 * 工作台全局环境、用户偏好水合（~/.solidifyx）与防抖持久化 Hook。
 *
 * 约定：通过 `suppressNextPrefSave()` 屏蔽代码自动切 2D/单层或改宽触发的一次性偏好回写，
 * 避免覆盖用户在偏好面板中显式保存的默认值。
 */
import { useEffect, useRef, useState } from "react";
import {
  fetchHealth,
  fetchUserState,
  resetUserPreferences,
  updateUserPreferences,
} from "../api";
import type { ColorMode, RecentState, StackMode, UserPreferences, ViewMode } from "../types";

export interface ViewportPrefSnapshot {
  viewMode: ViewMode;
  stackMode: StackMode;
  colorMode: ColorMode;
  zScale: number;
  ghostPrev: boolean;
  lowerOpacity: number;
  lowerContourOnly: boolean;
  showSpots: boolean;
  showJumps: boolean;
  showArrows: boolean;
  showChamberEnvelope: boolean;
}

interface UseUserWorkspacePrefsParams {
  allowCollision: boolean;
  exportAllSemantics: boolean;
  sidebarWidth: number;
  viewport: ViewportPrefSnapshot;
  applyHydratedPreferences: (prefs: UserPreferences) => void;
  onInitialCsvResolved: (csvPath: string) => void;
  onAutoOpenProject: (projDir: string) => Promise<void>;
  onLog: (level: "INFO" | "WARN" | "ERROR", msg: string) => void;
}

export function useUserWorkspacePrefs(params: UseUserWorkspacePrefsParams) {
  const [version, setVersion] = useState("2.0.0");
  const [samplesDir, setSamplesDir] = useState("");
  const [userHomeDir, setUserHomeDir] = useState("");
  const [logsDir, setLogsDir] = useState("");
  const [userPrefs, setUserPrefs] = useState<UserPreferences | null>(null);
  const [recentState, setRecentState] = useState<RecentState | null>(null);
  const [defaultPathMode, setDefaultPathMode] = useState<"relative" | "absolute">("relative");
  const [lastBrowseDir, setLastBrowseDir] = useState("");
  const [outputRoot, setOutputRoot] = useState("output");

  const suppressPrefSaveRef = useRef(false);
  const prefsHydratedRef = useRef(false);
  const savePrefsTimerRef = useRef<number | null>(null);

  /** 跳过下一次偏好自动回写，防止程序化状态同步覆盖用户显式偏好。 */
  const suppressNextPrefSave = () => {
    suppressPrefSaveRef.current = true;
  };

  const refreshRecentState = () => {
    void fetchUserState()
      .then((st) => setRecentState(st.recent))
      .catch(() => undefined);
  };

  // === 启动阶段：拉取健康信息、用户偏好与最近记录（支持 ?project= 深链自动打开） ===
  useEffect(() => {
    void (async () => {
      try {
        const [h, ust] = await Promise.all([fetchHealth(), fetchUserState().catch(() => null)]);
        setVersion(h.version);
        if (h.samples_dir) setSamplesDir(h.samples_dir);
        if (h.user_home_dir) setUserHomeDir(h.user_home_dir);
        let preferredCsv = h.default_template_csv || "";
        if (ust) {
          setUserHomeDir(ust.user_home_dir);
          setLogsDir(ust.logs_dir);
          setUserPrefs(ust.preferences);
          setRecentState(ust.recent);
          const p = ust.preferences;
          if (p.default_output_dir) setOutputRoot(p.default_output_dir);
          if (p.last_browse_dir) setLastBrowseDir(p.last_browse_dir);
          setDefaultPathMode(p.path_mode);
          params.applyHydratedPreferences(p);
          const recentCsv = ust.recent.csvs.find((c) => c.exists);
          if (recentCsv) preferredCsv = recentCsv.path;
        }
        if (preferredCsv) params.onInitialCsvResolved(preferredCsv);
        window.setTimeout(() => {
          prefsHydratedRef.current = true;
        }, 0);
        const qp = new URLSearchParams(window.location.search).get("project");
        const initProj = qp || h.initial_project_dir;
        if (initProj) await params.onAutoOpenProject(initProj);
        else params.onLog("INFO", `SolidifyX ${h.version} 本地 Web 工作台就绪 (工作目录: ${h.cwd})`);
      } catch (e) {
        params.onLog("ERROR", `连接后端失败: ${e instanceof Error ? e.message : String(e)}`);
      }
    })();
  }, []);

  // === 偏好自动持久化（500ms 防抖；跳过程序化状态同步引发的一次性变更） ===
  const { viewport } = params;
  useEffect(() => {
    if (!prefsHydratedRef.current) return;
    if (suppressPrefSaveRef.current) {
      suppressPrefSaveRef.current = false;
      return;
    }
    if (savePrefsTimerRef.current !== null) window.clearTimeout(savePrefsTimerRef.current);
    savePrefsTimerRef.current = window.setTimeout(() => {
      void updateUserPreferences({
        last_browse_dir: lastBrowseDir,
        path_mode: defaultPathMode,
        allow_collision: params.allowCollision,
        export_all_semantics: params.exportAllSemantics,
        sidebar_width: params.sidebarWidth,
        viewport: {
          view_mode: viewport.viewMode,
          stack_mode: viewport.stackMode,
          color_mode: viewport.colorMode,
          z_scale: viewport.zScale,
          ghost_prev: viewport.ghostPrev,
          lower_opacity: viewport.lowerOpacity,
          lower_contour_only: viewport.lowerContourOnly,
          show_spots: viewport.showSpots,
          show_jumps: viewport.showJumps,
          show_arrows: viewport.showArrows,
          show_chamber_envelope: viewport.showChamberEnvelope,
        },
      })
        .then((res) => setUserPrefs(res.preferences))
        .catch(() => undefined);
    }, 500);
    return () => {
      if (savePrefsTimerRef.current !== null) window.clearTimeout(savePrefsTimerRef.current);
    };
  }, [
    lastBrowseDir,
    defaultPathMode,
    params.allowCollision,
    params.exportAllSemantics,
    params.sidebarWidth,
    viewport.viewMode,
    viewport.stackMode,
    viewport.colorMode,
    viewport.zScale,
    viewport.ghostPrev,
    viewport.lowerOpacity,
    viewport.lowerContourOnly,
    viewport.showSpots,
    viewport.showJumps,
    viewport.showArrows,
    viewport.showChamberEnvelope,
  ]);

  const handleSaveUserPrefs = async (patch: Partial<UserPreferences>) => {
    const res = await updateUserPreferences(patch);
    setUserPrefs(res.preferences);
    setOutputRoot(res.preferences.default_output_dir || "output");
    setDefaultPathMode(res.preferences.path_mode);
    params.onLog("INFO", "已保存工作台偏好设置至 ~/.solidifyx/preferences.json");
  };

  const handleResetUserPrefs = async () => {
    const res = await resetUserPreferences();
    suppressNextPrefSave();
    setUserPrefs(res.preferences);
    setOutputRoot("output");
    setLastBrowseDir("");
    setDefaultPathMode(res.preferences.path_mode);
    params.applyHydratedPreferences(res.preferences);
    params.onLog("INFO", "已恢复默认工作台偏好设置");
  };

  return {
    version,
    samplesDir,
    userHomeDir,
    logsDir,
    userPrefs,
    recentState,
    setRecentState,
    refreshRecentState,
    defaultPathMode,
    setDefaultPathMode,
    lastBrowseDir,
    setLastBrowseDir,
    outputRoot,
    setOutputRoot,
    suppressNextPrefSave,
    handleSaveUserPrefs,
    handleResetUserPrefs,
  };
}
