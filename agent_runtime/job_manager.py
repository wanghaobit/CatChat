"""Background shell job manager with process-group isolation and callbacks."""

from __future__ import annotations

import asyncio
import inspect
import os
import signal
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .channels.base import InboundEnvelope


def _pid_exists(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


class BackgroundJobManager:
    """Runs shell jobs in isolated process groups and reports completion."""

    def __init__(
        self,
        store: Any = None,
        workspace: Any = None,
        actor: Any = None,
        *,
        bot_config: Any = None,
        max_concurrent_jobs: int = 3,
        default_timeout_seconds: float = 1800.0,
        tail_bytes: int = 16384,
        read_chunk_size: int = 4096,
        kill_timeout_seconds: float = 3.0,
        now_func: Callable[[], float] | None = None,
    ) -> None:
        if (
            actor is None
            and store is not None
            and hasattr(store, "store")
            and hasattr(store, "workspace")
            and not hasattr(store, "connection")
        ):
            actor = store
            store = getattr(actor, "store", None)
            if workspace is None:
                workspace = getattr(actor, "workspace", None)
        if store is None and actor is not None:
            store = getattr(actor, "store", None)
        if workspace is None and actor is not None:
            workspace = getattr(actor, "workspace", None)
        if bot_config is None and actor is not None:
            bot_config = getattr(actor, "bot_config", None)
        self.store = store
        self.workspace = workspace
        self.actor = actor
        self.bot_config = bot_config
        self.max_concurrent_jobs = max(1, int(max_concurrent_jobs))
        self.default_timeout_seconds = max(
            0.01, float(default_timeout_seconds)
        )
        self.tail_bytes = max(256, int(tail_bytes))
        self.read_chunk_size = max(256, int(read_chunk_size))
        self.kill_timeout_seconds = max(0.1, float(kill_timeout_seconds))
        self.now_func = now_func
        self._processes: dict[str, asyncio.subprocess.Process] = {}
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        self._live_tails: dict[str, str] = {}
        self._last_flush: dict[str, float] = {}
        self._cancelled: set[str] = set()
        self._stopping = False
        self._started = False
        self._cleanup_stale()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _now_ms(self) -> int:
        if callable(self.now_func):
            return int(float(self.now_func()) * 1000)
        return int(time.time() * 1000)

    def _workspace_dir(self) -> Path:
        workspace = self.workspace
        if workspace is None:
            raise ValueError("workspace is not configured for background jobs")
        if hasattr(workspace, "workspace_dir"):
            path = Path(workspace.workspace_dir)
        else:
            base = Path(workspace)
            path = base if base.name == "workspace" else base / "workspace"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _cleanup_stale(self) -> int:
        if self.store is None:
            return 0
        method = getattr(
            self.store, "mark_stale_running_jobs_interrupted", None
        )
        if not callable(method):
            return 0
        try:
            return int(method())
        except Exception:  # noqa: BLE001 - startup recovery best effort
            return 0

    def _audit(
        self,
        event_type: str,
        job: dict[str, Any],
        detail: dict[str, Any],
    ) -> None:
        if self.store is None:
            return
        try:
            self.store.record_audit(
                event_type,
                channel_type=str(job.get("channel") or ""),
                channel_id=str(job.get("channel_id") or ""),
                detail={"job_id": job.get("job_id"), **detail},
            )
        except Exception:  # noqa: BLE001, S110 - audit best effort
            pass

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    async def start(self) -> BackgroundJobManager:
        self._stopping = False
        self._started = True
        self._cleanup_stale()
        return self

    async def stop(self) -> None:
        self._stopping = True
        running_ids: list[str] = []
        if self.store is not None:
            try:
                running_ids.extend(
                    str(item["job_id"])
                    for item in self.store.list_background_jobs(
                        include_finished=False, limit=100
                    )
                )
            except Exception:  # noqa: BLE001, S110
                pass
        for job_id in list(self._processes):
            if job_id not in running_ids:
                running_ids.append(job_id)
        for job_id in running_ids:
            self._cancelled.add(job_id)
            process = self._processes.get(job_id)
            job = (
                self.store.get_background_job(job_id)
                if self.store is not None
                else None
            )
            pid = (
                int(process.pid)
                if process is not None
                else int(job.get("pid") or 0)
                if job is not None
                else 0
            )
            if self.store is not None:
                try:
                    self.store.update_background_job(
                        job_id,
                        status="cancelled",
                        cancel_reason="manager_stopped",
                        finished_at=self._now_ms(),
                        output_tail=self._live_tails.get(
                            job_id,
                            str(job.get("output_tail") or "")
                            if job is not None
                            else "",
                        ),
                    )
                except Exception:  # noqa: BLE001, S110
                    pass
            await self._terminate_pid_group(
                pid, process, timeout=self.kill_timeout_seconds
            )
        for task in list(self._tasks.values()):
            if task.done():
                continue
            task.cancel()
        if self._tasks:
            try:
                await asyncio.wait_for(
                    asyncio.gather(
                        *self._tasks.values(), return_exceptions=True
                    ),
                    timeout=2.0,
                )
            except Exception:  # noqa: BLE001, S110
                pass
        self._tasks.clear()
        self._processes.clear()
        self._live_tails.clear()
        self._last_flush.clear()
        self._started = False

    # ------------------------------------------------------------------
    # Process group termination
    # ------------------------------------------------------------------
    @staticmethod
    def _signal_group(pid: int, sig: int) -> None:
        if pid <= 0:
            return
        try:
            pgid = os.getpgid(pid)
        except (ProcessLookupError, PermissionError, OSError):
            pgid = None
        if pgid is not None:
            try:
                os.killpg(pgid, sig)
                return
            except (ProcessLookupError, PermissionError, OSError):
                pass
        try:
            os.kill(pid, sig)
        except (ProcessLookupError, PermissionError, OSError):
            pass

    async def _terminate_pid_group(
        self,
        pid: int,
        process: asyncio.subprocess.Process | None = None,
        *,
        timeout: float | None = None,
    ) -> None:
        wait_seconds = (
            self.kill_timeout_seconds if timeout is None else float(timeout)
        )
        if process is not None and process.returncode is not None:
            return
        if process is None and not _pid_exists(pid):
            return
        self._signal_group(pid, signal.SIGTERM)
        deadline = asyncio.get_running_loop().time() + wait_seconds
        if process is not None:
            remaining = max(0.05, deadline - asyncio.get_running_loop().time())
            try:
                await asyncio.wait_for(process.wait(), timeout=remaining)
                return
            except TimeoutError:
                pass
        else:
            while asyncio.get_running_loop().time() < deadline:
                if not _pid_exists(pid):
                    return
                await asyncio.sleep(0.05)
            self._signal_group(pid, signal.SIGKILL)
            return
        self._signal_group(pid, signal.SIGKILL)
        try:
            await asyncio.wait_for(process.wait(), timeout=1.5)
        except TimeoutError:
            pass

    # ------------------------------------------------------------------
    # Start / monitor jobs
    # ------------------------------------------------------------------
    async def start_job(
        self,
        title: str,
        command: str,
        *,
        channel: str = "cli",
        channel_id: str = "terminal",
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        if self._stopping:
            return {
                "ok": False,
                "error": "job_manager_stopped",
                "message": "后台任务管理器正在停止",
            }
        if self.store is None:
            return {
                "ok": False,
                "error": "job_store_unavailable",
                "message": "后台任务存储不可用",
            }
        clean_title = str(title or "").strip()
        clean_command = str(command or "").strip()
        if not clean_title or not clean_command:
            return {
                "ok": False,
                "error": "invalid_arguments",
                "message": "title 与 command 不能为空",
            }
        timeout = (
            self.default_timeout_seconds
            if timeout_seconds is None
            else float(timeout_seconds)
        )
        if timeout <= 0:
            return {
                "ok": False,
                "error": "invalid_arguments",
                "message": "timeout_seconds 必须大于 0",
            }
        try:
            running = [
                item
                for item in self.store.list_background_jobs(
                    include_finished=False, limit=100
                )
                if str(item.get("status")) == "running"
            ]
            if len(running) >= self.max_concurrent_jobs:
                return {
                    "ok": False,
                    "error": "max_concurrent_jobs",
                    "message": (
                        f"并发后台任务已达上限 "
                        f"({self.max_concurrent_jobs})"
                    ),
                }
            cwd = self._workspace_dir()
            process = await asyncio.create_subprocess_shell(
                clean_command,
                cwd=str(cwd),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                start_new_session=True,
            )
        except Exception as exc:  # noqa: BLE001 - return structured failure
            return {
                "ok": False,
                "error": "spawn_failed",
                "message": str(exc),
            }
        job_id = f"job_{uuid.uuid4().hex[:12]}"
        started_at = self._now_ms()
        job = self.store.create_background_job(
            job_id,
            clean_title,
            clean_command,
            str(channel or "cli"),
            str(channel_id or "terminal"),
            pid=process.pid,
            started_at=started_at,
        )
        self._processes[job_id] = process
        self._live_tails[job_id] = ""
        self._tasks[job_id] = asyncio.create_task(
            self._monitor_job(dict(job), process, timeout),
            name=f"background-job-{job_id}",
        )
        self._audit(
            "job_started",
            dict(job),
            {"title": clean_title, "pid": process.pid},
        )
        return {
            "ok": True,
            "job_id": job_id,
            "title": clean_title,
            "status": "running",
            "pid": process.pid,
            "note": (
                "后台任务已异步启动，严禁在本轮 sleep 或轮询等待；"
                "请先用 send_reply 告知用户并结束本轮，任务完成后系统会自动推送汇报。"
            ),
        }

    def adopt_process(
        self,
        process: asyncio.subprocess.Process,
        command: str,
        *,
        stdout_collector: Any,
        stderr_collector: Any,
        stdout_task: asyncio.Task[Any],
        stderr_task: asyncio.Task[Any],
        channel: str,
        channel_id: str,
        started_at: int | None = None,
        timeout_seconds: float | None = None,
        detach_seconds: float = 10.0,
    ) -> dict[str, Any]:
        """Seamlessly adopt a live ``run_shell`` subprocess without interrupting it."""
        if self._stopping or self.store is None:
            return {
                "ok": False,
                "error": "job_manager_unavailable",
                "message": "后台任务管理器不可用",
            }
        running = [
            item
            for item in self.store.list_background_jobs(
                include_finished=False, limit=100
            )
            if str(item.get("status")) == "running"
        ]
        if len(running) >= self.max_concurrent_jobs:
            return {
                "ok": False,
                "error": "max_concurrent_jobs",
                "message": f"并发后台任务已达上限 ({self.max_concurrent_jobs})",
            }
        clean_command = str(command or "").strip()
        one_line = " ".join(clean_command.split())
        short_cmd = one_line[:36] + ("…" if len(one_line) > 36 else "")
        clean_title = f"后台命令: {short_cmd}" if short_cmd else "后台命令"
        timeout = (
            self.default_timeout_seconds
            if timeout_seconds is None
            else max(1.0, float(timeout_seconds))
        )
        job_id = f"job_{uuid.uuid4().hex[:12]}"
        job_started_at = (
            int(started_at) if started_at is not None else self._now_ms()
        )
        job = self.store.create_background_job(
            job_id,
            clean_title,
            clean_command,
            str(channel or "cli"),
            str(channel_id or "terminal"),
            pid=process.pid,
            started_at=job_started_at,
        )
        tail_buffer = bytearray()

        def _append_tail(chunk: bytes) -> None:
            if not chunk:
                return
            tail_buffer.extend(chunk)
            if len(tail_buffer) > self.tail_bytes:
                del tail_buffer[: len(tail_buffer) - self.tail_bytes]
            text = bytes(tail_buffer).decode("utf-8", errors="replace")
            self._live_tails[job_id] = text
            now = time.monotonic()
            last = self._last_flush.get(job_id)
            if last is None or now - last >= 0.1:
                if self.store is not None:
                    try:
                        self.store.update_background_job(
                            job_id, output_tail=text
                        )
                    except Exception:  # noqa: BLE001, S110
                        pass
                self._last_flush[job_id] = now

        init_out = stdout_collector.attach_tail_sink(_append_tail)
        init_err = stderr_collector.attach_tail_sink(_append_tail)
        self._live_tails[job_id] = ""
        if init_out:
            _append_tail(init_out)
        if init_err:
            _append_tail(init_err)
        self._processes[job_id] = process
        self._tasks[job_id] = asyncio.create_task(
            self._monitor_job(
                dict(job),
                process,
                timeout,
                reader_tasks=(stdout_task, stderr_task),
            ),
            name=f"background-job-{job_id}",
        )
        self._audit(
            "job_started",
            dict(job),
            {
                "title": clean_title,
                "pid": process.pid,
                "promoted_from_run_shell": True,
            },
        )
        detach_label = (
            str(int(detach_seconds))
            if float(detach_seconds).is_integer()
            else f"{float(detach_seconds):.1f}"
        )
        return {
            "ok": True,
            "promoted_to_background": True,
            "job_id": job_id,
            "title": clean_title,
            "status": "running",
            "pid": process.pid,
            "stdout": init_out.decode("utf-8", errors="replace")[:1000],
            "stderr": init_err.decode("utf-8", errors="replace")[:1000],
            "note": (
                f"该命令运行超过 {detach_label} 秒，已自动无缝转为后台任务继续执行（未中断进程）。"
                "严禁在本轮再用 run_shell/sleep、get_job_output 或 list_jobs 等待或轮询；"
                "请立即调用 send_reply 简短告知用户任务正在后台进行并结束本轮，"
                "任务完成后系统会自动推送 [后台任务汇报]。"
            ),
        }

    async def _drain_output(
        self, job_id: str, process: asyncio.subprocess.Process
    ) -> None:
        stream = process.stdout
        if stream is None:
            return
        buffer = bytearray()
        while True:
            chunk = await stream.read(self.read_chunk_size)
            if not chunk:
                break
            buffer.extend(chunk)
            if len(buffer) > self.tail_bytes:
                del buffer[: len(buffer) - self.tail_bytes]
            text = bytes(buffer).decode("utf-8", errors="replace")
            self._live_tails[job_id] = text
            now = time.monotonic()
            last = self._last_flush.get(job_id)
            if last is None or now - last >= 0.1:
                if self.store is not None:
                    try:
                        self.store.update_background_job(
                            job_id, output_tail=text
                        )
                    except Exception:  # noqa: BLE001, S110
                        pass
                self._last_flush[job_id] = now

    async def _emit_completion(
        self, job: dict[str, Any], status: str, tail: str
    ) -> None:
        if self.actor is None:
            return
        sink = getattr(self.actor, "ingest_event", None)
        if not callable(sink):
            return
        ok = status == "completed"
        event_type = "job.completed" if ok else "job.failed"
        exit_code = job.get("exit_code")
        title = str(job.get("title") or "")
        text = (
            f"[后台任务汇报] {title} 已结束"
            f"（status={status}, exit_code={exit_code}）。\n"
            f"输出尾部：\n{tail[-2000:]}"
        )
        envelope = InboundEnvelope(
            channel=str(job.get("channel") or "cli"),
            channel_id=str(job.get("channel_id") or "terminal"),
            event_type=event_type,
            is_direct_addressed=True,
            sender_name="后台任务汇报",
            text=text,
            meta={
                "job_id": job.get("job_id"),
                "title": title,
                "status": status,
                "exit_code": exit_code,
                "output_tail": tail,
            },
        )
        try:
            result = sink(envelope)
            if inspect.isawaitable(result):
                await result
        except Exception as exc:  # noqa: BLE001 - callback best effort
            self._audit(
                "error",
                job,
                {"kind": "job_callback", "error": str(exc)},
            )

    async def _monitor_job(
        self,
        job: dict[str, Any],
        process: asyncio.subprocess.Process,
        timeout_seconds: float,
        *,
        reader_tasks: tuple[asyncio.Task[Any], ...] | None = None,
    ) -> None:
        job_id = str(job["job_id"])
        if reader_tasks is None:
            readers: tuple[asyncio.Task[Any], ...] = (
                asyncio.create_task(
                    self._drain_output(job_id, process),
                    name=f"background-job-output-{job_id}",
                ),
            )
        else:
            readers = tuple(reader_tasks)
        timed_out = False
        try:
            try:
                await asyncio.wait_for(
                    process.wait(), timeout=timeout_seconds
                )
            except TimeoutError:
                timed_out = True
                await self._terminate_pid_group(
                    int(process.pid or 0),
                    process,
                    timeout=self.kill_timeout_seconds,
                )
            try:
                await asyncio.wait_for(
                    asyncio.gather(*readers, return_exceptions=True),
                    timeout=1.0,
                )
            except TimeoutError:
                for reader in readers:
                    if not reader.done():
                        reader.cancel()
                for reader in readers:
                    try:
                        await reader
                    except (asyncio.CancelledError, Exception):  # noqa: BLE001, S110
                        pass
            except asyncio.CancelledError:
                raise
            if job_id in self._cancelled or self._stopping:
                return
            if self.store is None:
                return
            exit_code = process.returncode
            status = (
                "timed_out"
                if timed_out
                else ("completed" if exit_code == 0 else "failed")
            )
            tail = self._live_tails.get(job_id, "")
            finished_at = self._now_ms()
            updated = self.store.update_background_job(
                job_id,
                status=status,
                exit_code=exit_code,
                finished_at=finished_at,
                output_tail=tail,
            )
            final_job = dict(updated) if updated is not None else dict(job)
            self._audit(
                "job_finished",
                final_job,
                {
                    "status": status,
                    "exit_code": exit_code,
                    "elapsed_seconds": max(
                        0,
                        int(
                            (
                                finished_at
                                - int(job.get("started_at") or finished_at)
                            )
                            / 1000
                        ),
                    ),
                },
            )
            self._processes.pop(job_id, None)
            self._tasks.pop(job_id, None)
            await self._emit_completion(final_job, status, tail)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - never leak monitor errors
            if self.store is not None:
                try:
                    self.store.update_background_job(
                        job_id,
                        status="failed",
                        finished_at=self._now_ms(),
                        output_tail=self._live_tails.get(job_id, ""),
                    )
                except Exception:  # noqa: BLE001, S110
                    pass
            self._audit(
                "error",
                job,
                {"kind": "job_monitor", "error": str(exc)},
            )
        finally:
            for reader in readers:
                if not reader.done():
                    reader.cancel()
            self._processes.pop(job_id, None)
            self._tasks.pop(job_id, None)

    # ------------------------------------------------------------------
    # Query / cancel
    # ------------------------------------------------------------------
    def list_jobs(
        self, include_finished: bool = False
    ) -> list[dict[str, Any]]:
        if self.store is None:
            return []
        rows = self.store.list_background_jobs(
            include_finished=include_finished, limit=50
        )
        now_ms = self._now_ms()
        jobs: list[dict[str, Any]] = []
        for row in rows:
            data = dict(row)
            started_at = int(data.get("started_at") or now_ms)
            end_ms = int(data.get("finished_at") or now_ms)
            elapsed_seconds = max(0, int((end_ms - started_at) / 1000))
            tail = self._live_tails.get(str(data["job_id"]))
            if tail is None:
                tail = str(data.get("output_tail") or "")
            data.setdefault("output_tail", tail)
            data["tail"] = tail
            data["elapsed_seconds"] = elapsed_seconds
            data["elapsed"] = f"{elapsed_seconds}s"
            jobs.append(data)
        return jobs

    def running_jobs_snapshot(self) -> list[dict[str, Any]]:
        running = self.list_jobs(include_finished=False)
        snapshot: list[dict[str, Any]] = []
        for job in running:
            if str(job.get("status")) != "running":
                continue
            item = dict(job)
            tail = str(item.get("tail") or "")
            item["tail"] = tail[-2000:]
            snapshot.append(item)
        return snapshot

    def get_job_output(
        self, job_id: str, tail_chars: int = 2000
    ) -> dict[str, Any]:
        if self.store is None:
            return {
                "ok": False,
                "error": "job_store_unavailable",
                "message": "后台任务存储不可用",
            }
        job = self.store.get_background_job(str(job_id))
        if job is None:
            return {
                "ok": False,
                "error": "job_not_found",
                "message": f"后台任务不存在：{job_id}",
            }
        data = dict(job)
        live = self._live_tails.get(str(job_id))
        tail = live if live is not None and data.get("status") == "running" else str(
            data.get("output_tail") or ""
        )
        try:
            limit = max(0, int(tail_chars))
        except (TypeError, ValueError):
            limit = 2000
        output = tail[-limit:] if limit > 0 else ""
        return {
            "ok": True,
            "job_id": str(job_id),
            "title": data.get("title") or "",
            "status": data.get("status") or "",
            "exit_code": data.get("exit_code"),
            "output": output,
            "output_tail": output,
            "tail": output,
        }

    async def cancel_job(
        self, job_id: str, reason: str = "user_cancelled"
    ) -> dict[str, Any]:
        if self.store is None:
            return {
                "ok": False,
                "error": "job_store_unavailable",
                "message": "后台任务存储不可用",
            }
        jid = str(job_id or "")
        job = self.store.get_background_job(jid)
        if job is None:
            return {
                "ok": False,
                "error": "job_not_found",
                "message": f"后台任务不存在：{job_id}",
            }
        status = str(job.get("status") or "")
        if status == "cancelled":
            return {
                "ok": True,
                "job_id": jid,
                "status": "cancelled",
                "cancelled": True,
            }
        if status != "running":
            return {
                "ok": False,
                "error": "job_not_running",
                "message": f"后台任务已结束：{status}",
            }
        self._cancelled.add(jid)
        cancel_reason = str(reason or "user_cancelled")
        now_ms = self._now_ms()
        updated = self.store.update_background_job(
            jid,
            status="cancelled",
            cancel_reason=cancel_reason,
            finished_at=now_ms,
            output_tail=self._live_tails.get(
                jid, str(job.get("output_tail") or "")
            ),
        )
        final_job = dict(updated) if updated is not None else dict(job)
        self._audit(
            "job_cancelled",
            final_job,
            {"reason": cancel_reason},
        )
        process = self._processes.get(jid)
        pid = (
            int(process.pid)
            if process is not None
            else int(job.get("pid") or 0)
        )
        await self._terminate_pid_group(
            pid, process, timeout=self.kill_timeout_seconds
        )
        task = self._tasks.get(jid)
        if (
            task is not None
            and task is not asyncio.current_task()
            and not task.done()
        ):
            try:
                await asyncio.wait_for(
                    asyncio.shield(task), timeout=1.0
                )
            except TimeoutError:
                task.cancel()
            except Exception:  # noqa: BLE001, S110
                pass
        self._processes.pop(jid, None)
        self._tasks.pop(jid, None)
        return {
            "ok": True,
            "job_id": jid,
            "status": "cancelled",
            "cancelled": True,
        }


__all__ = ["BackgroundJobManager"]
