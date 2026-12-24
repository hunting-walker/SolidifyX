/**
 * 五维工艺指标评估与多策略对比评测页签。
 *
 * 使用 `evalSeqRef` 请求序号防止切换工程或重复点击时过期响应覆盖当前指标与 `busy` 状态。
 */
import React, { useEffect, useRef, useState } from "react";
import { evaluateProjectMetrics, startBenchmarkJob } from "../../api";
import type { ProjectOpenResponse, SchemeMetrics } from "../../types";

interface EvaluationTabProps {
  project: ProjectOpenResponse | null;
  csvPath: string;
  benchmarkRecords: SchemeMetrics[];
  benchmarkRunning: boolean;
  busy: boolean;
  onBusyChange: (b: boolean) => void;
  onBenchmarkStarted: (jobId: string) => void;
  onLog: (level: "INFO" | "WARN" | "ERROR", msg: string) => void;
}

const ARCHETYPE_LABELS: Record<string, string> = {
  PlanarTopology: "平面拓扑件",
  OverhangBracket: "悬垂支架件",
  MultiIslandLattice: "多孔晶格件",
};

// 对比策略展示名称映射：以新规范 Key 为主，同时保留旧代号映射以兼容历史评测报告
const SCHEME_LABELS: Record<string, string> = {
  BasicLine: "基础平行线",
  IslandPartition: "棋盘格分区",
  AdaptiveFull: "全自适应优化",
  AdaptiveCoreMerge: "自适应 + 隔层合并",
  Baseline: "基础平行线",
  Scheme_A: "棋盘格分区",
  Scheme_B: "全自适应优化",
  Scheme_B_HullCore: "自适应 + 隔层合并",
};

export const EvaluationTab: React.FC<EvaluationTabProps> = ({
  project,
  csvPath,
  benchmarkRecords,
  benchmarkRunning,
  busy,
  onBusyChange,
  onBenchmarkStarted,
  onLog,
}) => {
  const [metrics, setMetrics] = useState<SchemeMetrics | null>(null);
  // 评测数据源："builtin_samples" 使用内置三类标准件；"current_csv" 使用当前配置文件
  const [benchSource, setBenchSource] = useState<"builtin_samples" | "current_csv">("builtin_samples");

  const evalSeqRef = useRef(0);

  useEffect(() => {
    evalSeqRef.current += 1;
    setMetrics(null);
  }, [project?.project_dir]);

  useEffect(() => () => {
    evalSeqRef.current += 1;
  }, []);

  const handleEvaluateMetrics = async () => {
    if (!project) return;
    const seq = ++evalSeqRef.current;
    onBusyChange(true);
    try {
      const res = await evaluateProjectMetrics(project.project_dir);
      if (seq !== evalSeqRef.current) return;
      setMetrics(res.metrics);
      onLog(
        "INFO",
        `工艺指标评估完成: 总轨迹 ${res.metrics.total_vectors}, 空跳 ${res.metrics.total_jump_mm.toFixed(1)} mm (${res.metrics.jump_ratio_pct.toFixed(1)}%), 能量 CV ${res.metrics.energy_cv_pct.toFixed(2)}%`
      );
    } catch (e) {
      if (seq !== evalSeqRef.current) return;
      onLog("ERROR", `工艺指标评估失败: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      if (seq === evalSeqRef.current) onBusyChange(false);
    }
  };

  const handleRunBenchmark = async () => {
    onBusyChange(true);
    try {
      const res = await startBenchmarkJob({
        output_dir: "output/benchmark_web",
        csv_path: benchSource === "current_csv" ? csvPath : undefined,
      });
      onBenchmarkStarted(res.job_id);
    } catch (e) {
      onLog("ERROR", `启动策略对比评测失败: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      onBusyChange(false);
    }
  };

  return (
    <>
      <div className="card">
        <div className="card-title">
          <span>当前工程工艺指标</span>
        </div>
        <button className="btn primary" disabled={busy || !project} onClick={() => void handleEvaluateMetrics()}>
          评估当前工程
        </button>
        {metrics && (
          <div className="metrics-grid">
            <div className="metric-box">
              <div className="hud-k">1. 空跳比 / 预估耗时</div>
              <div className="metric-val">
                {metrics.jump_ratio_pct.toFixed(1)}% · {metrics.estimated_process_time_s.toFixed(1)}s
              </div>
            </div>
            <div className="metric-box">
              <div className="hud-k">2. 薄壁轨迹 / 超短线占比</div>
              <div className="metric-val">
                {metrics.thinwall_vectors} 条 · {metrics.sub_threshold_short_ratio_pct.toFixed(2)}%
              </div>
            </div>
            <div className="metric-box">
              <div className="hud-k">3. 能量波动 CV / 热补偿</div>
              <div className="metric-val">
                {metrics.energy_cv_pct.toFixed(2)}% · {metrics.thermal_wait_comp_count} 次
              </div>
            </div>
            <div className="metric-box">
              <div className="hud-k">4. 合规校验 / 隔层合并比</div>
              <div className="metric-val">
                {metrics.audit_passed ? "通过" : "未通过"} · {metrics.core_layer_compression_ratio.toFixed(2)}×
              </div>
            </div>
            <div className="metric-box" style={{ gridColumn: "1 / -1" }}>
              <div className="hud-k">5. 编译耗时 / 峰值内存</div>
              <div className="metric-val">
                {metrics.wall_time_s.toFixed(2)} s ({metrics.layer_sec_avg.toFixed(3)} s/层) ·{" "}
                {metrics.peak_memory_mb.toFixed(1)} MB
              </div>
            </div>
          </div>
        )}
      </div>

      <div className="card">
        <div className="card-title">
          <span>多策略对比评测</span>
        </div>
        <div className="field-row">
          <label>评测数据源</label>
          <select value={benchSource} onChange={(e) => setBenchSource(e.target.value as "builtin_samples" | "current_csv")}>
            <option value="builtin_samples">内置标准测试件（3 类构型）</option>
            <option value="current_csv">当前配置文件 ({csvPath.replace(/^.*[\\/]/, "")})</option>
          </select>
        </div>
        <button className="btn" disabled={busy || benchmarkRunning} onClick={() => void handleRunBenchmark()}>
          {benchmarkRunning ? "正在对比评测..." : "运行多策略对比评测"}
        </button>
        {benchmarkRecords.length > 0 && (
          <div style={{ overflowX: "auto" }}>
            <table className="bench-table">
              <thead>
                <tr>
                  <th>测试件 / 策略</th>
                  <th>空跳%</th>
                  <th>超短线%</th>
                  <th>CV%</th>
                  <th>耗时s</th>
                  <th>校验</th>
                </tr>
              </thead>
              <tbody>
                {benchmarkRecords.map((rec, i) => (
                  <tr key={i}>
                    <td>
                      {ARCHETYPE_LABELS[rec.archetype] || rec.archetype} / {SCHEME_LABELS[rec.scheme] || rec.scheme}
                    </td>
                    <td>{rec.jump_ratio_pct.toFixed(1)}</td>
                    <td>{rec.sub_threshold_short_ratio_pct.toFixed(2)}</td>
                    <td>{rec.energy_cv_pct.toFixed(2)}</td>
                    <td>{rec.wall_time_s.toFixed(2)}</td>
                    <td style={{ color: rec.audit_passed ? "#34d399" : "#f87171" }}>
                      {rec.audit_passed ? "通过" : "未通过"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </>
  );
};
