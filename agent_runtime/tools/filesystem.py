"""Sandboxed filesystem tools limited to one bot's ``workspace/`` directory."""

from __future__ import annotations

from pathlib import Path
from typing import Any


class FilesystemTools:
    """Read/write/list helpers with hard path confinement."""

    def __init__(self, workspace: Any) -> None:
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

    def _safe_path(self, relative_path: str, *, allow_root: bool = False) -> Path:
        if not isinstance(relative_path, str):
            raise TypeError("relative_path must be a string")
        raw = relative_path.strip()
        if not raw:
            raise ValueError("relative_path must not be empty")
        if "\x00" in raw or "\\" in raw:
            raise PermissionError("path contains forbidden characters")
        candidate_input = Path(raw)
        if candidate_input.is_absolute():
            raise PermissionError("absolute paths are not allowed")
        parts = candidate_input.parts
        if any(part == ".." for part in parts):
            raise PermissionError("path traversal ('..') is not allowed")
        if any(part.lower() == "skills" for part in parts):
            raise PermissionError("access to skills/ via file tools is forbidden")
        root_resolved = self.root.resolve()
        candidate = (self.root / candidate_input).resolve()
        if not candidate.is_relative_to(root_resolved):
            raise PermissionError("path escapes the bot workspace")
        if candidate == root_resolved and not allow_root:
            raise PermissionError("path must point inside the workspace")
        return candidate

    async def read_file(self, relative_path: str) -> dict[str, Any]:
        path = self._safe_path(relative_path)
        if not path.is_file():
            raise FileNotFoundError(f"file not found: {relative_path}")
        content = path.read_text(encoding="utf-8", errors="replace")
        return {"ok": True, "path": relative_path, "content": content}

    async def write_file(self, relative_path: str, content: str) -> dict[str, Any]:
        path = self._safe_path(relative_path)
        if path.exists() and path.is_dir():
            raise IsADirectoryError(f"target is a directory: {relative_path}")
        path.parent.mkdir(parents=True, exist_ok=True)
        text = "" if content is None else str(content)
        path.write_text(text, encoding="utf-8")
        return {
            "ok": True,
            "path": relative_path,
            "bytes": len(text.encode("utf-8")),
        }

    async def list_dir(self, relative_path: str = ".") -> dict[str, Any]:
        path = self._safe_path(relative_path, allow_root=True)
        if not path.exists():
            raise FileNotFoundError(f"directory not found: {relative_path}")
        if not path.is_dir():
            raise NotADirectoryError(f"not a directory: {relative_path}")
        entries: list[str] = []
        details: list[dict[str, Any]] = []
        for child in sorted(path.iterdir(), key=lambda item: item.name):
            kind = "dir" if child.is_dir() else "file"
            entries.append(child.name)
            details.append({"name": child.name, "type": kind})
        return {
            "ok": True,
            "path": relative_path,
            "entries": entries,
            "details": details,
        }


def resolve_workspace_file(workspace: Any, relative_path: str) -> Path:
    """Resolve an existing regular file strictly inside the bot workspace.

    Reuses :class:`FilesystemTools`' path confinement rules: absolute paths,
    ``..`` traversal, backslashes, ``skills/`` access and symlink escapes are
    rejected. The target must exist and be a regular file.
    """

    if not isinstance(relative_path, str):
        raise TypeError("image_path must be a string")
    tools = FilesystemTools(workspace)
    path = tools._safe_path(relative_path)
    if not path.exists():
        raise FileNotFoundError(f"file not found: {relative_path}")
    if not path.is_file():
        raise IsADirectoryError(f"not a regular file: {relative_path}")
    return path


__all__ = ["FilesystemTools", "resolve_workspace_file"]
