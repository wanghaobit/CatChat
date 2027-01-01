"""Controlled shell execution for a bot with host-operation authorization.

When ``enable_shell`` is enabled the bot has explicit owner authorization to
operate the host computer through these tools (default working directory is
``workspace/``, with root-directory full scans and timeouts still enforced).
"""

from __future__ import annotations

import asyncio
import os
import re
import signal
from pathlib import Path
from typing import Any

MAX_OUTPUT_BYTES = 8 * 1024
_ROOT_SCAN_RE = re.compile(
    r"(?:^|[;&|]\s*)find(?:\s+-[HLP]+)*\s+/(?:\*|\s|$)"
)


class ShellTools:
    """Run owner-authorized shell commands (default cwd ``workspace/``).

    Root-directory full scans (``find /``) and timeouts remain blocked, and
    high-risk or irreversible operations should be confirmed with the owner.
    """

    def __init__(
        self,
        workspace: Any,
        *,
        enabled: bool = True,
        max_output_bytes: int = MAX_OUTPUT_BYTES,
    ) -> None:
        if hasattr(workspace, "workspace_dir"):
            root = Path(workspace.workspace_dir)
        else:
            base = Path(workspace)
            if (base / "AGENT.md").exists() or (base / "skills").exists():
                root = base / "workspace"
            else:
                root = base
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.enabled = bool(enabled)
        self.max_output_bytes = max(0, int(max_output_bytes))

    @staticmethod
    def _truncate(data: bytes, limit: int) -> tuple[str, bool]:
        truncated = len(data) > limit
        clipped = data[:limit] if truncated else data
        return clipped.decode("utf-8", errors="replace"), truncated

    @staticmethod
    async def _read_stream(
        stream: Any, limit: int
    ) -> tuple[bytes, bool]:
        if stream is None:
            return b"", False
        buffer = bytearray()
        truncated = False
        chunk_size = 4096
        while True:
            chunk = await stream.read(chunk_size)
            if not chunk:
                break
            if len(buffer) < limit:
                take = min(len(chunk), limit - len(buffer))
                buffer.extend(chunk[:take])
                if take < len(chunk):
                    truncated = True
            else:
                truncated = True
        return bytes(buffer), truncated

    @staticmethod
    async def _cancel_stream_tasks(*tasks: Any) -> None:
        for task in tasks:
            if task is not None and not task.done():
                task.cancel()
        pending = [
            task
            for task in tasks
            if task is not None and not task.done()
        ]
        if pending:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*pending, return_exceptions=True),
                    timeout=0.5,
                )
            except (TimeoutError, asyncio.CancelledError):
                pass
            except Exception:  # noqa: BLE001, S110 - best effort cleanup
                pass

    @staticmethod
    async def _terminate_process_group(
        proc: Any,
        *,
        grace_seconds: float = 0.3,
        kill_seconds: float = 1.0,
    ) -> None:
        if proc is None:
            return
        pid = int(getattr(proc, "pid", 0) or 0)
        if os.name == "posix" and pid > 0:
            pgid: int | None = None
            try:
                pgid = os.getpgid(pid)
            except (ProcessLookupError, PermissionError, OSError):
                # start_new_session makes the session leader's pid its pgid
                # even after the leader itself has exited.
                pgid = pid if pid > 0 else None
            if pgid is not None and pgid > 0:
                try:
                    os.killpg(pgid, signal.SIGTERM)
                except (ProcessLookupError, PermissionError, OSError):
                    try:
                        os.kill(pid, signal.SIGTERM)
                    except (ProcessLookupError, PermissionError, OSError):
                        pass
                if getattr(proc, "returncode", None) is None:
                    try:
                        await asyncio.wait_for(
                            proc.wait(), timeout=grace_seconds
                        )
                    except (TimeoutError, asyncio.CancelledError):
                        pass
                    except Exception:  # noqa: BLE001, S110
                        pass
                group_alive = False
                try:
                    os.killpg(pgid, 0)
                    group_alive = True
                except (ProcessLookupError, OSError):
                    group_alive = False
                except PermissionError:
                    group_alive = True
                if (
                    getattr(proc, "returncode", None) is None
                    or group_alive
                ):
                    try:
                        os.killpg(pgid, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError, OSError):
                        try:
                            os.kill(pid, signal.SIGKILL)
                        except (
                            ProcessLookupError,
                            PermissionError,
                            OSError,
                        ):
                            pass
                    if getattr(proc, "returncode", None) is None:
                        try:
                            await asyncio.wait_for(
                                proc.wait(), timeout=kill_seconds
                            )
                        except (TimeoutError, asyncio.CancelledError):
                            pass
                        except Exception:  # noqa: BLE001, S110
                            pass
                    return
        try:
            if getattr(proc, "returncode", None) is None:
                proc.kill()
        except (ProcessLookupError, OSError):
            pass
        try:
            if getattr(proc, "returncode", None) is None:
                await asyncio.wait_for(proc.wait(), timeout=kill_seconds)
        except (TimeoutError, asyncio.CancelledError):
            pass
        except Exception:  # noqa: BLE001, S110
            pass

    async def run_shell(
        self,
        command: str,
        timeout_sec: float = 30,
        ctx: Any = None,
    ) -> dict[str, Any]:
        del ctx
        if not self.enabled:
            raise PermissionError("run_shell is disabled for this bot")
        if not isinstance(command, str) or not command.strip():
            raise ValueError("command must not be empty")
        if _ROOT_SCAN_RE.search(command):
            message = (
                "禁止全盘扫描根目录 /，请在当前工作目录 .（workspace）内查找文件"
            )
            return {
                "ok": False,
                "error": "root_scan_forbidden",
                "message": message,
                "returncode": None,
                "stdout": "",
                "stderr": message,
                "truncated": False,
            }
        try:
            timeout = float(timeout_sec)
        except (TypeError, ValueError):
            timeout = 30.0
        if timeout <= 0:
            raise ValueError("timeout_sec must be positive")
        timeout = min(timeout, 120.0)
        spawn_kwargs: dict[str, Any] = {
            "cwd": str(self.root),
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
        }
        if os.name == "posix":
            spawn_kwargs["start_new_session"] = True
        proc = await asyncio.create_subprocess_shell(
            command, **spawn_kwargs
        )
        stdout_task = asyncio.create_task(
            self._read_stream(proc.stdout, self.max_output_bytes)
        )
        stderr_task = asyncio.create_task(
            self._read_stream(proc.stderr, self.max_output_bytes)
        )
        try:
            results = await asyncio.wait_for(
                asyncio.gather(
                    proc.wait(), stdout_task, stderr_task
                ),
                timeout=timeout,
            )
        except TimeoutError:
            await self._terminate_process_group(proc)
            await self._cancel_stream_tasks(stdout_task, stderr_task)
            return {
                "ok": False,
                "error": "timeout",
                "returncode": None,
                "stdout": "",
                "stderr": "",
                "truncated": False,
            }
        except asyncio.CancelledError:
            await self._terminate_process_group(proc)
            await self._cancel_stream_tasks(stdout_task, stderr_task)
            raise
        stdout_bytes, stdout_stream_truncated = results[1]
        stderr_bytes, stderr_stream_truncated = results[2]
        stdout, truncated_stdout = self._truncate(
            stdout_bytes or b"", self.max_output_bytes
        )
        stderr, truncated_stderr = self._truncate(
            stderr_bytes or b"", self.max_output_bytes
        )
        returncode = int(proc.returncode or 0)
        return {
            "ok": returncode == 0,
            "returncode": returncode,
            "stdout": stdout,
            "stderr": stderr,
            "truncated": (
                truncated_stdout
                or truncated_stderr
                or stdout_stream_truncated
                or stderr_stream_truncated
            ),
        }


__all__ = ["MAX_OUTPUT_BYTES", "ShellTools"]
