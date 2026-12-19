"""SolidifyX v2.0 Web 后台编译任务队列与 SSE 实时事件流管理器。"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
import uuid
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, AsyncGenerator, Dict, Generator, List, Optional, Sequence, Tuple

from ..benchmark_runner import DEFAULT_BENCHMARK_SCHEMES, run_ablation_benchmark
from ..pipeline import compile_project_from_csv
from .security import ProjectLockManager


class TooManyJobsError(RuntimeError):
    """后台并发编译/Benchmark 任务数量达到上限时抛出。"""


def _now_ts() -> str:
    return datetime.now().strftime("%H:%M:%S.%f")[:-3]


# 运行期可回放 SSE 任务对象：事件按追加顺序编号，支持前端断线后按 Last-Event-ID 续传
@dataclass
class BuildJob:
    """单个异步编译任务状态与可回放事件缓冲容器。"""

    job_id: str
    csv_path: str
    output_root: str
    project_name: Optional[str]
    allow_collision: bool
    force_export_all_vectors: bool
    events: List[Dict[str, Any]] = field(default_factory=list)
    done: bool = False
    _cond: threading.Condition = field(default_factory=threading.Condition)
    _async_waiters: List[Tuple[asyncio.AbstractEventLoop, asyncio.Event]] = field(default_factory=list)

    def _notify_async_locked(self) -> None:
        for loop, ev in list(self._async_waiters):
            try:
                loop.call_soon_threadsafe(ev.set)
            except RuntimeError:
                pass

    def push(self, payload: Dict[str, Any]) -> None:
        item = {"ts": _now_ts(), **payload}
        with self._cond:
            self.events.append(item)
            self._cond.notify_all()
            self._notify_async_locked()

    def log(self, level: str, message: str) -> None:
        self.push({"event": "log", "level": level, "message": message})

    def finish(self) -> None:
        with self._cond:
            self.done = True
            self._cond.notify_all()
            self._notify_async_locked()


class BuildJobManager:
    """线程安全的构建任务调度器（支持多客户端重连回放与 SSE 推送）。"""

    def __init__(
        self,
        max_completed_jobs: int = 20,
        max_active_jobs: int = 4,
        project_locks: Optional[ProjectLockManager] = None,
    ) -> None:
        self._lock = threading.Lock()
        self._jobs: Dict[str, BuildJob] = {}
        self._max_completed_jobs = max(1, int(max_completed_jobs))
        self._max_active_jobs = max(1, int(max_active_jobs))
        self._project_locks = project_locks
        self._completed_order: List[str] = []

    def _active_job_count_locked(self) -> int:
        return sum(1 for j in self._jobs.values() if not j.done)

    def _prune_completed_locked(self) -> None:
        """在锁内按 FIFO 淘汰超出上限的最早已完成任务，避免长期运行内存无限增长。"""
        self._completed_order = [jid for jid in self._completed_order if jid in self._jobs]
        known = set(self._completed_order)
        for jid, job in list(self._jobs.items()):
            if job.done and jid not in known:
                self._completed_order.append(jid)
                known.add(jid)
        while len(self._completed_order) > self._max_completed_jobs:
            oldest_id = self._completed_order.pop(0)
            old_job = self._jobs.get(oldest_id)
            if old_job is not None and old_job.done:
                del self._jobs[oldest_id]

    def _on_job_finished(self, job_id: str) -> None:
        with self._lock:
            if job_id in self._jobs and job_id not in self._completed_order:
                self._completed_order.append(job_id)
            self._prune_completed_locked()

    def get(self, job_id: str) -> Optional[BuildJob]:
        with self._lock:
            return self._jobs.get(job_id)

    def start_build(
        self,
        csv_path: str,
        output_root: str,
        project_name: Optional[str] = None,
        allow_collision: bool = True,
        force_export_all_vectors: bool = True,
    ) -> BuildJob:
        job_id = uuid.uuid4().hex[:12]
        job = BuildJob(
            job_id=job_id,
            csv_path=csv_path,
            output_root=output_root,
            project_name=project_name,
            allow_collision=allow_collision,
            force_export_all_vectors=force_export_all_vectors,
        )
        with self._lock:
            self._prune_completed_locked()
            if self._active_job_count_locked() >= self._max_active_jobs:
                raise TooManyJobsError(
                    f"后台并发任务数已达上限 ({self._max_active_jobs})，请等待现有任务完成。"
                )
            self._jobs[job_id] = job

        job.log("INFO", f"已启动纯内核编译任务: {csv_path}")
        thread = threading.Thread(target=self._worker, args=(job,), daemon=True)
        thread.start()
        return job

    def _worker(self, job: BuildJob) -> None:
        def _on_progress(evt: Dict[str, Any]) -> None:
            ev_name = evt.get("event")
            if ev_name == "layout":
                if evt.get("has_severe_collision"):
                    job.log("WARN", f"基板排布检测发现严重碰撞：\n{evt.get('summary', '')}")
                else:
                    job.log("INFO", f"基板排布检测完成：{evt.get('summary', '')}")
                if evt.get("floating_z_warning"):
                    job.log("WARN", str(evt["floating_z_warning"]).strip())
                job.push(evt)
            elif ev_name == "layer":
                job.push(evt)
                if evt.get("layer_num") == 1 or evt.get("done_layers") == evt.get("total_layers") or evt.get("done_layers", 0) % 5 == 0:
                    job.log(
                        "INFO",
                        f"Part {evt.get('part_id')} Layer {evt.get('layer_num')} "
                        f"({evt.get('done_layers')}/{evt.get('total_layers')}) -> {evt.get('vectors')} vectors",
                    )
            elif ev_name == "audit":
                lvl = "INFO" if evt.get("passed") else "ERROR"
                job.log(
                    lvl,
                    f"协议审计 {'通过' if evt.get('passed') else '失败'} | 文件数={evt.get('checked_files')} | 总指令={evt.get('total_vectors')}",
                )
                for err in evt.get("errors", []):
                    job.log("ERROR", str(err))
                job.push(evt)

        try:
            proj_name = job.project_name or os.path.splitext(os.path.basename(job.csv_path))[0]
            target_dir = os.path.abspath(os.path.join(job.output_root, proj_name))
            lock_ctx = (
                self._project_locks.lock_for(target_dir)
                if self._project_locks is not None
                else nullcontext()
            )
            with lock_ctx:
                res = compile_project_from_csv(
                    csv_path=job.csv_path,
                    output_root=job.output_root,
                    project_name=job.project_name,
                    allow_collision=job.allow_collision,
                    on_progress=_on_progress,
                    force_export_all_vectors=job.force_export_all_vectors,
                )
            if res.get("aborted"):
                rep = res["conflict_report"]
                job.log("ERROR", f"严格防碰撞已中止编译：\n{rep.format_summary()}")
                job.push({
                    "event": "done",
                    "aborted": True,
                    "project_dir": res["project_dir"],
                    "conflict_summary": rep.format_summary(),
                })
                return

            rep = res["audit_report"]
            manifest_data: Dict[str, Any] = {}
            manifest_path = res.get("manifest_path")
            if manifest_path:
                with open(manifest_path, "r", encoding="utf-8") as mf:
                    manifest_data = json.load(mf)
            job.push({
                "event": "done",
                "aborted": False,
                "project_dir": res["project_dir"],
                "manifest": manifest_data,
                "audit_report": {
                    "passed": rep.passed,
                    "checked_files": rep.checked_files,
                    "total_vectors": rep.total_vectors,
                    "line_vectors": rep.line_vectors,
                    "spot_vectors": rep.spot_vectors,
                    "errors": rep.errors,
                    "warnings": rep.warnings,
                },
            })
        except Exception as exc:
            job.log("ERROR", f"编译异常中止: {exc}")
            job.push({"event": "error", "message": str(exc)})
        finally:
            job.finish()
            self._on_job_finished(job.job_id)

    def start_benchmark(
        self,
        output_dir: str,
        csv_path: Optional[str] = None,
        schemes: Optional[Sequence[str]] = None,
    ) -> BuildJob:
        """启动多策略对比评测后台任务（通过同一 SSE 通道推送进度与对比结果）。"""
        job_id = uuid.uuid4().hex[:12]
        job = BuildJob(
            job_id=job_id,
            csv_path=csv_path or "",
            output_root=output_dir,
            project_name="Benchmark",
            allow_collision=True,
            force_export_all_vectors=False,
        )
        with self._lock:
            self._prune_completed_locked()
            if self._active_job_count_locked() >= self._max_active_jobs:
                raise TooManyJobsError(
                    f"后台并发任务数已达上限 ({self._max_active_jobs})，请等待现有任务完成。"
                )
            self._jobs[job_id] = job

        # 未显式指定策略时运行默认四组对比策略；若传历史别名会在 runner 内统一规范化
        target_schemes = tuple(schemes) if schemes else DEFAULT_BENCHMARK_SCHEMES
        src_desc = csv_path if csv_path else "内置标准测试件"
        job.log("INFO", f"已启动多策略对比评测: 数据源={src_desc}, 方案={list(target_schemes)}")
        thread = threading.Thread(target=self._benchmark_worker, args=(job, target_schemes), daemon=True)
        thread.start()
        return job

    def _benchmark_worker(self, job: BuildJob, schemes: Tuple[str, ...]) -> None:
        try:
            res = run_ablation_benchmark(
                output_dir=job.output_root,
                csv_path=job.csv_path or None,
                schemes=schemes,
            )
            for rec in res.get("records", []):
                job.log(
                    "INFO" if rec.get("audit_passed") else "ERROR",
                    f"[{rec.get('archetype')} / {rec.get('scheme')}] "
                    f"轨迹={rec.get('total_vectors')} 空跳={float(rec.get('total_jump_mm', 0.0)):.1f}mm "
                    f"碎线率={float(rec.get('sub_threshold_short_ratio_pct', 0.0)):.2f}% "
                    f"能量CV={float(rec.get('energy_cv_pct', 0.0)):.2f}% "
                    f"审计={'PASS' if rec.get('audit_passed') else 'FAIL'}",
                )
            job.push({
                "event": "benchmark_done",
                "output_dir": res["output_dir"],
                "records": res["records"],
                "summary_csv": res["summary_csv"],
                "report_json": res["report_json"],
                "chart_path": res["chart_path"],
            })
        except Exception as exc:
            job.log("ERROR", f"策略对比评测异常中止: {exc}")
            job.push({"event": "error", "message": str(exc)})
        finally:
            job.finish()
            self._on_job_finished(job.job_id)


def iter_sse_events(job: BuildJob, start_cursor: int = 0) -> Generator[str, None, None]:
    """将 `BuildJob` 事件序列按 `text/event-stream` 格式流式输出至前端。"""
    cursor = max(0, int(start_cursor))
    while True:
        batch: List[Dict[str, Any]] = []
        batch_start = cursor
        is_done = False
        with job._cond:
            while cursor >= len(job.events) and not job.done:
                job._cond.wait(timeout=1.0)
                if cursor >= len(job.events) and not job.done:
                    break
            if cursor < len(job.events):
                batch_start = cursor
                batch = job.events[cursor:]
                cursor = len(job.events)
            is_done = job.done and cursor >= len(job.events)

        if batch:
            for offset, item in enumerate(batch):
                event_id = batch_start + offset + 1
                yield f"id: {event_id}\ndata: {json.dumps(item, ensure_ascii=False)}\n\n"
        elif not is_done:
            yield f"data: {json.dumps({'event': 'ping', 'ts': _now_ts()})}\n\n"

        if is_done:
            break
        time.sleep(0.01)


async def iter_sse_events_async(
    job: BuildJob,
    start_cursor: int = 0,
) -> AsyncGenerator[str, None]:
    """异步非阻塞地将 `BuildJob` 事件序列按 `text/event-stream` 格式流式输出至 FastAPI。"""
    loop = asyncio.get_running_loop()
    wake_ev = asyncio.Event()
    waiter = (loop, wake_ev)
    with job._cond:
        job._async_waiters.append(waiter)

    cursor = max(0, int(start_cursor))
    try:
        while True:
            batch: List[Dict[str, Any]] = []
            batch_start = cursor
            is_done = False
            with job._cond:
                wake_ev.clear()
                if cursor < len(job.events):
                    batch_start = cursor
                    batch = job.events[cursor:]
                    cursor = len(job.events)
                is_done = job.done and cursor >= len(job.events)

            if batch:
                for offset, item in enumerate(batch):
                    event_id = batch_start + offset + 1
                    yield f"id: {event_id}\ndata: {json.dumps(item, ensure_ascii=False)}\n\n"
            elif not is_done:
                try:
                    await asyncio.wait_for(wake_ev.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    yield f"data: {json.dumps({'event': 'ping', 'ts': _now_ts()})}\n\n"
                continue

            if is_done:
                break
            await asyncio.sleep(0.005)
    finally:
        with job._cond:
            try:
                job._async_waiters.remove(waiter)
            except ValueError:
                pass
