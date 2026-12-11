import React, { useEffect, useState } from "react";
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
  const [benchSource, setBenchSource] = useState<"archetypes" | "csv">("archetypes");

  useEffect(() => {
    setMetrics(null);
  }, [project?.project_dir]);

  const handleEvaluateMetrics = async () => {
    if (!project) return;
    onBusyChange(true);
    try {
      const res = await evaluateProjectMetrics(project.project_dir);
      setMetrics(res.metrics);
      onLog(
        "INFO",
        `五维评测完成: 总轨迹 ${res.metrics.total_vectors}, 空跳 ${res.metrics.total_jump_mm.toFixed(1)} mm (${res.metrics.jump_ratio_pct.toFixed(1)}%), 能量CV ${res.metrics.energy_cv_pct.toFixed(2)}%`
      );
    } catch (e) {
      onLog("ERROR", `五维评测失败: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      onBusyChange(false);
    }
  };

  const handleRunBenchmark = async () => {
    onBusyChange(true);
    try {
      const res = await startBenchmarkJob({
        output_dir: "output/benchmark_web",
        csv_path: benchSource === "csv" ? csvPath : undefined,
      });
      onBenchmarkStarted(res.job_id);
    } catch (e) {
      onLog("ERROR", `启动消融评测失败: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      onBusyChange(false);
    }
  };

  return (
    <>
      <div className="card">
        <div className="card-title">
          <span>当前工程五维定量指标</span>
        </div>
        <button className="btn primary" disabled={busy || !project} onClick={() => void handleEvaluateMetrics()}>
          评估当前已打开工程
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
              <div className="hud-k">2. 薄壁轨迹 / 碎线率</div>
              <div className="metric-val">
                {metrics.thinwall_vectors} 条 · {metrics.sub_threshold_short_ratio_pct.toFixed(2)}%
              </div>
            </div>
            <div className="metric-box">
              <div className="hud-k">3. 能量 CV / 热补偿</div>
              <div className="metric-val">
                {metrics.energy_cv_pct.toFixed(2)}% · {metrics.thermal_wait_comp_count} 次
              </div>
            </div>
            <div className="metric-box">
              <div className="hud-k">4. 协议审计 / 核心压缩</div>
              <div className="metric-val">
                {metrics.audit_passed ? "PASS" : "FAIL"} · {metrics.core_layer_compression_ratio.toFixed(2)}×
              </div>
            </div>
            <div className="metric-box" style={{ gridColumn: "1 / -1" }}>
              <div className="hud-k">5. 计算性能 / 峰值内存</div>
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
          <span>四方案消融对比评测 (SSE)</span>
        </div>
        <div className="field-row">
          <label>评测数据源</label>
          <select value={benchSource} onChange={(e) => setBenchSource(e.target.value as "archetypes" | "csv")}>
            <option value="archetypes">内置标准三构型数据集 (3×4 完整矩阵)</option>
            <option value="csv">当前配置 CSV ({csvPath.replace(/^.*[\\/]/, "")})</option>
          </select>
        </div>
        <button className="btn" disabled={busy || benchmarkRunning} onClick={() => void handleRunBenchmark()}>
          {benchmarkRunning ? "正在消融评测..." : "运行四方案消融对比"}
        </button>
        {benchmarkRecords.length > 0 && (
          <div style={{ overflowX: "auto" }}>
            <table className="bench-table">
              <thead>
                <tr>
                  <th>构型/方案</th>
                  <th>空跳%</th>
                  <th>碎线%</th>
                  <th>CV%</th>
                  <th>耗时s</th>
                  <th>审计</th>
                </tr>
              </thead>
              <tbody>
                {benchmarkRecords.map((rec, i) => (
                  <tr key={i}>
                    <td>
                      {rec.archetype}/{rec.scheme}
                    </td>
                    <td>{rec.jump_ratio_pct.toFixed(1)}</td>
                    <td>{rec.sub_threshold_short_ratio_pct.toFixed(2)}</td>
                    <td>{rec.energy_cv_pct.toFixed(2)}</td>
                    <td>{rec.wall_time_s.toFixed(2)}</td>
                    <td style={{ color: rec.audit_passed ? "#34d399" : "#f87171" }}>
                      {rec.audit_passed ? "PASS" : "FAIL"}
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
