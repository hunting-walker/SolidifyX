"""SolidifyX v2.0 Web 后台编译任务队列与 SSE 实时事件流管理器。"""

from __future__ import annotations

import asyncio
from collections import deque
import json
import math
import os
import threading
import time
import uuid
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, AsyncGenerator, Deque, Dict, Generator, List, Optional, Sequence, Tuple

from ..reporting.benchmark_runner import DEFAULT_BENCHMARK_SCHEMES, run_ablation_benchmark
from ..utils.io_utils import validate_project_name
from ..engine.pipeline import build_project_from_csv, compile_project_from_csv
from .layer_cache import invalidate_layer_cache
from .security import ProjectLockManager


class TooManyJobsError(RuntimeError):
    """后台并发编译/Benchmark 任务数量达到上限时抛出。"""


def _now_ts() -> str:
    return datetime.now().strftime("%H:%M:%S.%f")[:-3]


# 单任务事件环形缓冲与并发 SSE 订阅上限，避免慢客户端或长构建耗尽内存
MAX_JOB_EVENTS = 2000
MAX_SSE_WAITERS_PER_JOB = 16


def _sanitize_json_obj(obj: Any) -> Any:
    """递归将 NaN/Inf 替换为 `None`，确保 SSE 事件严格符合 JSON 规范。"""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: _sanitize_json_obj(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_json_obj(v) for v in obj]
    return obj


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
    generate_visuals: bool = False
    events: Deque[Dict[str, Any]] = field(default_factory=deque)
    _sse_lines: Deque[str] = field(default_factory=deque)
    _dropped_events: int = 0
    done: bool = False
    cancel_event: threading.Event = field(default_factory=threading.Event)
    _cond: threading.Condition = field(default_factory=threading.Condition)
    _async_waiters: List[Tuple[asyncio.AbstractEventLoop, asyncio.Event]] = field(default_factory=list)

    def _notify_async_locked(self) -> None:
        for loop, ev in list(self._async_waiters):
            try:
                loop.call_soon_threadsafe(ev.set)
            except RuntimeError:
                pass

    def wake_waiters(self) -> None:
        with self._cond:
            self._cond.notify_all()
            self._notify_async_locked()

    def push(self, payload: Dict[str, Any]) -> None:
        # 锁外预序列化 JSON，降低持锁时间；终态事件不受环形淘汰影响
        item = {"ts": _now_ts(), **payload}
        try:
            body_json = json.dumps(item, ensure_ascii=False, allow_nan=False)
        except ValueError:
            item = _sanitize_json_obj(item)
            body_json = json.dumps(item, ensure_ascii=False, allow_nan=False)
        with self._cond:
            event_id = self._dropped_events + len(self.events) + 1
            if len(self.events) >= MAX_JOB_EVENTS and payload.get("event") not in ("done", "error", "benchmark_done"):
                self.events.popleft()
                self._sse_lines.popleft()
                self._dropped_events += 1
            sse_frame = f"id: {event_id}\ndata: {body_json}\n\n"
            self.events.append(item)
            self._sse_lines.append(sse_frame)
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

    def cancel(self, job_id: str) -> bool:
        job = self.get(job_id)
        if job is None:
            return False
        job.cancel_event.set()
        job.wake_waiters()
        return True

    def wake_all_sse(self) -> None:
        """服务关闭时唤醒所有阻塞在条件变量或异步事件上的 SSE 订阅者。"""
        with self._lock:
            jobs = list(self._jobs.values())
        for j in jobs:
            j.wake_waiters()

    def start_build(
        self,
        csv_path: str,
        output_root: str,
        project_name: Optional[str] = None,
        allow_collision: bool = True,
        force_export_all_vectors: bool = True,
        generate_visuals: bool = False,
    ) -> BuildJob:
        job_id = uuid.uuid4().hex[:12]
        job = BuildJob(
            job_id=job_id,
            csv_path=csv_path,
            output_root=output_root,
            project_name=project_name,
            allow_collision=allow_collision,
            force_export_all_vectors=force_export_all_vectors,
            generate_visuals=generate_visuals,
        )
        with self._lock:
            self._prune_completed_locked()
            if self._active_job_count_locked() >= self._max_active_jobs:
                raise TooManyJobsError(
                    f"后台并发任务数已达上限 ({self._max_active_jobs})，请等待现有任务完成。"
                )
            self._jobs[job_id] = job

        start_msg = (
            f"已启动编译任务（含离线检查图 VisualOutput）: {csv_path}"
            if generate_visuals
            else f"已启动纯内核编译任务: {csv_path}"
        )
        job.log("INFO", start_msg)
        thread = threading.Thread(target=self._worker, args=(job,), daemon=True)
        try:
            thread.start()
        except Exception as exc:
            job.push({"event": "error", "message": f"启动编译线程失败: {exc}"})
            job.finish()
            self._on_job_finished(job_id)
            raise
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
            proj_name = validate_project_name(
                job.project_name or os.path.splitext(os.path.basename(job.csv_path))[0]
            )
            target_dir = os.path.abspath(os.path.join(job.output_root, proj_name))
            # 按字典序同时锁住输入 CSV 与目标输出目录，防止并发编辑/编译竞态
            lock_ctx = (
                self._project_locks.acquire_many([job.csv_path, target_dir])
                if self._project_locks is not None
                else nullcontext()
            )
            with lock_ctx:
                if job.generate_visuals:
                    res = build_project_from_csv(
                        csv_path=job.csv_path,
                        output_root=job.output_root,
                        project_name=job.project_name,
                        allow_collision=job.allow_collision,
                        generate_visuals=True,
                        on_progress=_on_progress,
                        force_export_all_vectors=job.force_export_all_vectors,
                    )
                else:
                    res = compile_project_from_csv(
                        csv_path=job.csv_path,
                        output_root=job.output_root,
                        project_name=job.project_name,
                        allow_collision=job.allow_collision,
                        on_progress=_on_progress,
                        force_export_all_vectors=job.force_export_all_vectors,
                    )
                invalidate_layer_cache(res.get("project_dir") or target_dir)
            if res.get("aborted"):
                rep = res["conflict_report"]
                overview_p = res.get("overview_path")
                if overview_p:
                    job.log("INFO", "已导出排布碰撞总览图至 VisualOutput/")
                job.log("ERROR", f"严格防碰撞已中止编译：\n{rep.format_summary()}")
                job.push({
                    "event": "done",
                    "aborted": True,
                    "project_dir": res["project_dir"],
                    "generated_plots_count": 1 if overview_p else 0,
                    "conflict_summary": rep.format_summary(),
                })
                return

            plots = res.get("generated_plots") or []
            if job.generate_visuals and plots:
                job.log("INFO", f"已导出 {len(plots)} 项离线检查图/HTML 至 VisualOutput/")
            rep = res["audit_report"]
            job.push({
                "event": "done",
                "aborted": False,
                "project_dir": res["project_dir"],
                "generated_plots_count": len(plots),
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

        # 未显式指定策略时运行默认四组对比策略
        target_schemes = tuple(schemes) if schemes else DEFAULT_BENCHMARK_SCHEMES
        src_desc = csv_path if csv_path else "内置标准测试件"
        job.log("INFO", f"已启动多策略对比评测: 数据源={src_desc}, 方案={list(target_schemes)}")
        thread = threading.Thread(target=self._benchmark_worker, args=(job, target_schemes), daemon=True)
        try:
            thread.start()
        except Exception as exc:
            job.push({"event": "error", "message": f"启动评测线程失败: {exc}"})
            job.finish()
            self._on_job_finished(job_id)
            raise
        return job

    def _benchmark_worker(self, job: BuildJob, schemes: Tuple[str, ...]) -> None:
        try:
            lock_paths = [job.output_root, *([job.csv_path] if job.csv_path else [])]
            out_lock = (
                self._project_locks.acquire_many(lock_paths)
                if self._project_locks is not None
                else nullcontext()
            )
            with out_lock:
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
        frames: List[str] = []
        is_done = False
        with job._cond:
            if cursor < job._dropped_events:
                cursor = job._dropped_events
            total_id = job._dropped_events + len(job.events)
            while cursor >= total_id and not job.done:
                job._cond.wait(timeout=1.0)
                total_id = job._dropped_events + len(job.events)
                if cursor >= total_id and not job.done:
                    break
            if cursor < job._dropped_events:
                cursor = job._dropped_events
            local_start = cursor - job._dropped_events
            if local_start < len(job._sse_lines):
                frames = list(job._sse_lines)[local_start:]
                cursor = job._dropped_events + len(job._sse_lines)
            is_done = job.done and cursor >= (job._dropped_events + len(job._sse_lines))

        if frames:
            for frame in frames:
                yield frame
        elif not is_done:
            yield f"data: {json.dumps({'event': 'ping', 'ts': _now_ts()})}\n\n"

        if is_done:
            break
        time.sleep(0.01)


async def iter_sse_events_async(
    job: BuildJob,
    start_cursor: int = 0,
    shutdown_event: Optional[threading.Event] = None,
) -> AsyncGenerator[str, None]:
    """异步非阻塞地将 `BuildJob` 事件序列按 `text/event-stream` 格式流式输出至 FastAPI。"""
    loop = asyncio.get_running_loop()
    wake_ev = asyncio.Event()
    waiter = (loop, wake_ev)
    limit_reached = False
    with job._cond:
        if len(job._async_waiters) >= MAX_SSE_WAITERS_PER_JOB:
            limit_reached = True
        else:
            job._async_waiters.append(waiter)
    # 必须先释放条件锁再 yield，防止消费端挂起期间阻塞工作线程 push/finish
    if limit_reached:
        yield f"data: {json.dumps({'event': 'error', 'message': '当前任务 SSE 订阅数已达上限'}, ensure_ascii=False)}\n\n"
        return

    cursor = max(0, int(start_cursor))
    try:
        while True:
            if shutdown_event is not None and shutdown_event.is_set():
                break
            frames: List[str] = []
            is_done = False
            with job._cond:
                wake_ev.clear()
                if cursor < job._dropped_events:
                    cursor = job._dropped_events
                local_start = cursor - job._dropped_events
                if local_start < len(job._sse_lines):
                    frames = list(job._sse_lines)[local_start:]
                    cursor = job._dropped_events + len(job._sse_lines)
                is_done = job.done and cursor >= (job._dropped_events + len(job._sse_lines))

            if frames:
                for frame in frames:
                    yield frame
            elif not is_done:
                try:
                    await asyncio.wait_for(wake_ev.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    if shutdown_event is not None and shutdown_event.is_set():
                        break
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
