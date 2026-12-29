"""On-disk persona workspace for one bot.

Each bot owns exactly one directory containing its persona documents, its
private skill library and a sandboxed ``workspace/`` directory.  Memory edits
are backed up automatically and return a concise delta description that can be
recorded in ``pending_zone_c_deltas`` without touching the frozen Zone A
snapshot of the current epoch.
"""

from __future__ import annotations

import os
import re
import shutil
import threading
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .config import BotConfig

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
MAX_MEMORY_CHARS = 12_000
MAX_USER_CHARS = 6_000
PLACEHOLDER_LINE = "- （暂无记录）"
DEFAULT_BIO = "一个住在聊天软件里、认真过日子的普通朋友。"

_SECTION_HEADING_RE = re.compile(r"^##\s+(.+?)\s*$", re.MULTILINE)


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _backup_file(path: Path) -> None:
    if path.exists():
        backup = path.with_name(f"{path.name}.bak")
        shutil.copyfile(path, backup)


class BotWorkspace:
    """Initialised workspace for one bot directory.

    ``BotWorkspace(bots_dir, bot_id)`` and ``BotWorkspace(bot_dir)`` are both
    accepted.  Missing persona files are created from ``agent_runtime/templates``
    while existing files are never overwritten.
    """

    def __init__(
        self,
        path: str | Path | None = None,
        bot_id: str | None = None,
        *,
        bots_dir: str | Path | None = None,
        bot_dir: str | Path | None = None,
        persona_template: str = "tech_friend",
        display_name: str | None = None,
        bio: str | None = None,
        initialize: bool = True,
    ) -> None:
        if path is None:
            path = bot_dir if bot_dir is not None else bots_dir
        if path is None:
            raise ValueError("BotWorkspace requires a bot directory path")
        base = Path(path)
        if bot_id is not None:
            self.root = base / str(bot_id)
            self.bot_id = str(bot_id)
        else:
            self.root = base
            self.bot_id = base.name
        self.persona_template = persona_template or "tech_friend"
        self.display_name = display_name or self.bot_id
        self.bio = bio or DEFAULT_BIO
        self.max_memory_chars = MAX_MEMORY_CHARS
        self.max_user_chars = MAX_USER_CHARS
        self._lock = threading.RLock()
        if initialize:
            self.initialize()

    # ------------------------------------------------------------------
    # Paths
    # ------------------------------------------------------------------
    @property
    def bot_dir(self) -> Path:
        return self.root

    @property
    def agent_path(self) -> Path:
        return self.root / "AGENT.md"

    @property
    def soul_path(self) -> Path:
        return self.root / "SOUL.md"

    @property
    def memory_path(self) -> Path:
        return self.root / "MEMORY.md"

    @property
    def user_path(self) -> Path:
        return self.root / "USER.md"

    @property
    def skills_dir(self) -> Path:
        return self.root / "skills"

    @property
    def archive_dir(self) -> Path:
        return self.skills_dir / "_archive"

    @property
    def registry_path(self) -> Path:
        return self.skills_dir / "registry.json"

    @property
    def workspace_dir(self) -> Path:
        return self.root / "workspace"

    @property
    def session_db_path(self) -> Path:
        return self.root / "session.sqlite"

    @property
    def session_lock_path(self) -> Path:
        return self.root / "session.lock"

    # ------------------------------------------------------------------
    # Construction helpers
    # ------------------------------------------------------------------
    @classmethod
    def from_bot_config(
        cls, bots_dir: str | Path, bot: BotConfig, *, initialize: bool = True
    ) -> BotWorkspace:
        return cls(
            Path(bots_dir) / bot.id,
            persona_template=bot.persona_template,
            display_name=bot.display_name,
            bio=bot.bio,
            initialize=initialize,
        )

    # ------------------------------------------------------------------
    # Initialisation
    # ------------------------------------------------------------------
    def initialize(self) -> None:
        with self._lock:
            self.root.mkdir(parents=True, exist_ok=True)
            self.skills_dir.mkdir(parents=True, exist_ok=True)
            self.archive_dir.mkdir(parents=True, exist_ok=True)
            self.workspace_dir.mkdir(parents=True, exist_ok=True)
            if not self.agent_path.exists():
                _atomic_write(
                    self.agent_path,
                    self._render_template(TEMPLATES_DIR / "AGENT.md", persona=False),
                )
            if not self.soul_path.exists():
                _atomic_write(
                    self.soul_path,
                    self._render_template(self._soul_template_path(), persona=True),
                )
            if not self.memory_path.exists():
                _atomic_write(
                    self.memory_path,
                    self._render_template(TEMPLATES_DIR / "MEMORY.md", persona=False),
                )
            if not self.user_path.exists():
                _atomic_write(
                    self.user_path,
                    self._render_template(TEMPLATES_DIR / "USER.md", persona=False),
                )
            if not self.registry_path.exists():
                _atomic_write(
                    self.registry_path,
                    '{\n  "schemaVersion": 1,\n  "skills": {}\n}\n',
                )

    def _soul_template_path(self) -> Path:
        candidate = TEMPLATES_DIR / f"SOUL_{self.persona_template}.md"
        if candidate.is_file():
            return candidate
        fallback = TEMPLATES_DIR / "SOUL_casual_friend.md"
        if fallback.is_file():
            return fallback
        return TEMPLATES_DIR / "SOUL_tech_friend.md"

    def _render_template(self, path: Path, *, persona: bool) -> str:
        text = path.read_text(encoding="utf-8")
        if persona:
            text = text.replace("{{bot_name}}", self.display_name or "朋友")
            text = text.replace("{{bio}}", self.bio or DEFAULT_BIO)
        return text

    # ------------------------------------------------------------------
    # Readers
    # ------------------------------------------------------------------
    def _read(self, path: Path) -> str:
        if not path.exists():
            self.initialize()
        try:
            return path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return ""

    def read_agent_md(self) -> str:
        return self._read(self.agent_path)

    def read_soul_md(self) -> str:
        return self._read(self.soul_path)

    def read_memory_md(self) -> str:
        return self._read(self.memory_path)

    def read_user_md(self) -> str:
        return self._read(self.user_path)

    # ------------------------------------------------------------------
    # Memory editing
    # ------------------------------------------------------------------
    def append_memory(self, entry: str, *, max_chars: int | None = None) -> str:
        """Append one concise bullet to ``MEMORY.md`` and return a delta line."""

        cleaned = str(entry).strip()
        if not cleaned:
            raise ValueError("memory entry must not be empty")
        cleaned = " ".join(cleaned.splitlines()).strip()
        bullet = f"- {cleaned}"
        limit = self.max_memory_chars if max_chars is None else int(max_chars)
        with self._lock:
            original = self.read_memory_md()
            if bullet in {line.strip() for line in original.splitlines()}:
                return f"MEMORY.md 已存在相同记忆：{cleaned[:60]}"
            candidate = self._append_bullet_to_section(
                original, "长期记忆", bullet
            )
            candidate = self._cap_memory(candidate, limit, keep_bullet=cleaned)
            _backup_file(self.memory_path)
            _atomic_write(self.memory_path, candidate)
        snippet = cleaned if len(cleaned) <= 60 else cleaned[:59] + "…"
        return f"MEMORY.md 追加：{snippet}"

    def update_memory_section(self, section: str, content: str) -> str:
        """Replace the body of a ``## section`` in ``MEMORY.md``."""

        normalized = str(section).strip().lstrip("#").strip()
        if not normalized:
            raise ValueError("section name must not be empty")
        body = str(content).strip()
        with self._lock:
            original = self.read_memory_md()
            candidate = self._replace_section(original, normalized, body)
            if len(candidate) > self.max_memory_chars:
                candidate = self._trim_memory_to_limit(
                    candidate, self.max_memory_chars
                )
            _backup_file(self.memory_path)
            _atomic_write(self.memory_path, candidate)
        return f"MEMORY.md 更新章节「{normalized}」"

    def update_user_profile(self, content: str) -> str:
        """Replace ``USER.md`` with the latest profile notes."""

        cleaned = str(content).strip()
        if not cleaned:
            raise ValueError("user profile content must not be empty")
        with self._lock:
            if len(cleaned) > self.max_user_chars:
                cleaned = cleaned[: self.max_user_chars - 1] + "…"
            if not cleaned.endswith("\n"):
                cleaned += "\n"
            _backup_file(self.user_path)
            _atomic_write(self.user_path, cleaned)
        return f"USER.md 更新（{len(cleaned.strip())}字）"

    # ------------------------------------------------------------------
    # Internal markdown helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _append_bullet_to_section(text: str, section: str, bullet: str) -> str:
        normalized = text.replace("\r\n", "\n")
        lines = normalized.splitlines()
        heading_index: int | None = None
        for idx, line in enumerate(lines):
            match = _SECTION_HEADING_RE.match(line)
            if match and match.group(1).strip() == section:
                heading_index = idx
                break
        if heading_index is None:
            base = normalized.rstrip()
            if base:
                base += "\n"
            return f"{base}\n## {section}\n{bullet}\n"
        end_index = len(lines)
        for idx in range(heading_index + 1, len(lines)):
            if _SECTION_HEADING_RE.match(lines[idx]):
                end_index = idx
                break
        section_lines = lines[heading_index + 1 : end_index]
        # Drop the template placeholder when real memories arrive.
        section_lines = [
            line for line in section_lines if line.strip() != PLACEHOLDER_LINE
        ]
        # Remove trailing blank lines before appending the new bullet.
        while section_lines and not section_lines[-1].strip():
            section_lines.pop()
        if not section_lines:
            section_lines = [bullet]
        else:
            section_lines.append(bullet)
        rebuilt = (
            lines[: heading_index + 1]
            + section_lines
            + lines[end_index:]
        )
        result = "\n".join(rebuilt)
        if not result.endswith("\n"):
            result += "\n"
        return result

    @staticmethod
    def _replace_section(text: str, section: str, content: str) -> str:
        normalized = text.replace("\r\n", "\n")
        lines = normalized.splitlines()
        heading_index: int | None = None
        for idx, line in enumerate(lines):
            match = _SECTION_HEADING_RE.match(line)
            if match and match.group(1).strip() == section:
                heading_index = idx
                break
        content_lines = content.splitlines() if content else []
        if heading_index is None:
            base = normalized.rstrip()
            if base:
                base += "\n"
            body = "\n".join(content_lines) if content_lines else PLACEHOLDER_LINE
            return f"{base}\n## {section}\n{body}\n"
        end_index = len(lines)
        for idx in range(heading_index + 1, len(lines)):
            if _SECTION_HEADING_RE.match(lines[idx]):
                end_index = idx
                break
        new_lines = (
            lines[: heading_index + 1]
            + content_lines
            + [""]
            + lines[end_index:]
        )
        # Collapse duplicate blank lines around section boundaries.
        collapsed: list[str] = []
        for line in new_lines:
            if not line.strip() and collapsed and not collapsed[-1].strip():
                continue
            collapsed.append(line)
        result = "\n".join(collapsed).rstrip() + "\n"
        return result

    @staticmethod
    def _memory_section_bounds(lines: list[str], section: str) -> tuple[int, int] | None:
        start: int | None = None
        for idx, line in enumerate(lines):
            match = _SECTION_HEADING_RE.match(line)
            if match and match.group(1).strip() == section:
                start = idx
                break
        if start is None:
            return None
        end = len(lines)
        for idx in range(start + 1, len(lines)):
            if _SECTION_HEADING_RE.match(lines[idx]):
                end = idx
                break
        return start, end

    @classmethod
    def _cap_memory(cls, text: str, limit: int, *, keep_bullet: str) -> str:
        if len(text) <= limit:
            return text
        lines = text.replace("\r\n", "\n").splitlines()
        bounds = cls._memory_section_bounds(lines, "长期记忆")
        keep_line = f"- {keep_bullet}"
        if bounds is not None:
            start, end = bounds
            if keep_line not in lines[start + 1 : end]:
                keep_line = next(
                    (
                        line
                        for line in reversed(lines[start + 1 : end])
                        if line.startswith("- ")
                    ),
                    "",
                )
        while len("\n".join(lines)) + 1 > limit:
            removed = False
            if bounds is not None:
                start, end = bounds
                for idx in range(start + 1, end):
                    line = lines[idx]
                    if (
                        line.startswith("- ")
                        and line != keep_line
                        and line.strip() != PLACEHOLDER_LINE
                    ):
                        del lines[idx]
                        end -= 1
                        bounds = (start, end)
                        removed = True
                        break
            if not removed:
                break
        result = "\n".join(lines)
        if len(result) + 1 > limit and bounds is not None and keep_line:
            # Still oversized: trim the retained newest bullet text itself
            # while keeping the markdown headers intact.
            start, end = bounds
            for idx in range(start + 1, end):
                if lines[idx] == keep_line:
                    other_lines = [
                        line for pos, line in enumerate(lines) if pos != idx
                    ]
                    other_len = len("\n".join(other_lines)) + 1
                    budget = limit - other_len - 2  # room for newline + ellipsis
                    if budget >= 2:
                        lines[idx] = lines[idx][:budget] + "…"
                    else:
                        lines[idx] = "- …"
                    result = "\n".join(lines)
                    break
        if len(result) + 1 > limit:
            result = result[: max(0, limit - 1)]
        if not result.endswith("\n"):
            result += "\n"
        return result[:limit] if len(result) > limit else result

    @classmethod
    def _trim_memory_to_limit(cls, text: str, limit: int) -> str:
        lines = text.replace("\r\n", "\n").splitlines()
        bounds = cls._memory_section_bounds(lines, "长期记忆")
        while len("\n".join(lines)) > limit and bounds is not None:
            start, end = bounds
            removed = False
            for idx in range(start + 1, end):
                line = lines[idx]
                if line.startswith("- ") and line.strip() != PLACEHOLDER_LINE:
                    del lines[idx]
                    end -= 1
                    bounds = (start, end)
                    removed = True
                    break
            if not removed:
                break
        result = "\n".join(lines)
        if len(result) > limit:
            result = result[: limit - 1] + "…"
        if not result.endswith("\n"):
            result += "\n"
        return result


def create_bot_workspace(
    bots_dir: str | Path,
    bot: BotConfig,
    *,
    initialize: bool = True,
) -> BotWorkspace:
    """Convenience factory mirroring :meth:`BotWorkspace.from_bot_config`."""

    return BotWorkspace.from_bot_config(bots_dir, bot, initialize=initialize)


__all__ = [
    "MAX_MEMORY_CHARS",
    "MAX_USER_CHARS",
    "TEMPLATES_DIR",
    "BotWorkspace",
    "create_bot_workspace",
]
