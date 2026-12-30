"""Controlled shell execution for a bot with host-operation authorization.

When ``enable_shell`` is enabled the bot has explicit owner authorization to
operate the host computer through these tools (default working directory is
``workspace/``, with root-directory full scans and timeouts still enforced).
"""

from __future__ import annotations

import asyncio
import re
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
        self.max_output_bytes = int(max_output_bytes)

    @staticmethod
    def _truncate(data: bytes, limit: int) -> tuple[str, bool]:
        truncated = len(data) > limit
        clipped = data[:limit] if truncated else data
        return clipped.decode("utf-8", errors="replace"), truncated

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
        proc = await asyncio.create_subprocess_shell(
            command,
            cwd=str(self.root),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                proc.communicate(), timeout=timeout
            )
        except TimeoutError:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            try:
                await proc.wait()
            except Exception:  # noqa: BLE001, S110 - best effort cleanup
                pass
            return {
                "ok": False,
                "error": "timeout",
                "returncode": None,
                "stdout": "",
                "stderr": "",
                "truncated": False,
            }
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
            "truncated": truncated_stdout or truncated_stderr,
        }


__all__ = ["MAX_OUTPUT_BYTES", "ShellTools"]
