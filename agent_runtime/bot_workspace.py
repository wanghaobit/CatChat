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
from collections.abc import Iterable
from datetime import date as date_cls
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .timezone_utils import now_in_timezone

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .config import BotConfig

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
SUPPORTED_LANGUAGES = ("zh-CN", "zh-TW", "en")
DEFAULT_LANGUAGE = "zh-CN"
DEFAULT_SOUL_PRESET = "casual_friend"
MAX_MEMORY_CHARS = 12_000
MAX_USER_CHARS = 6_000
MAX_DIARY_CHARS = 3_000
PLACEHOLDER_LINE = "- （暂无记录）"
DEFAULT_BIO = "一个住在聊天软件里、认真过日子的普通朋友。"

_SECTION_HEADING_RE = re.compile(r"^##\s+(.+?)\s*$", re.MULTILINE)
_DIARY_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def normalize_language(value: Any) -> str:
    """Normalize template language codes; unsupported values fallback zh-CN."""

    raw = str(value or "").strip().replace("_", "-").lower()
    if raw in {"zh-cn", "zh-hans", "zh-sg"}:
        return "zh-CN"
    if raw in {"zh-tw", "zh-hant", "zh-hk", "zh-mo"}:
        return "zh-TW"
    if raw in {"en", "en-us", "en-gb", "en-au", "en-ca"}:
        return "en"
    return DEFAULT_LANGUAGE


def _validate_diary_date(value: Any) -> str:
    raw = "" if value is None else str(value)
    if "\x00" in raw or "/" in raw or "\\" in raw or ".." in raw:
        raise ValueError("invalid diary date: path traversal rejected")
    text = raw.strip()
    if not _DIARY_DATE_RE.fullmatch(text):
        raise ValueError("invalid diary date: expected YYYY-MM-DD")
    try:
        datetime.strptime(text, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError(f"invalid diary date: {text}") from exc
    return text


def _diary_summary(text: str) -> str:
    for line in str(text or "").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith(("- ", "* ")):
            stripped = stripped[2:].strip()
        if stripped:
            return stripped[:100]
    return ""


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
        persona_template: str | None = None,
        display_name: str | None = None,
        bio: str | None = None,
        initialize: bool = True,
        timezone: str | None = None,
        language: str = DEFAULT_LANGUAGE,
        soul_preset: str = DEFAULT_SOUL_PRESET,
        custom_soul: str | None = None,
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
        self.language = normalize_language(language)
        if persona_template is not None:
            resolved_preset = str(persona_template).strip()
        else:
            resolved_preset = str(soul_preset or "").strip()
        self.soul_preset = resolved_preset or DEFAULT_SOUL_PRESET
        self.persona_template = self.soul_preset
        self.custom_soul = custom_soul
        self.display_name = display_name or self.bot_id
        self.bio = bio or DEFAULT_BIO
        self.timezone = str(timezone or "")
        self.max_memory_chars = MAX_MEMORY_CHARS
        self.max_user_chars = MAX_USER_CHARS
        self.max_diary_chars = MAX_DIARY_CHARS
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
    def memory_dir(self) -> Path:
        return self.root / "memory"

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
        configured_preset = str(
            getattr(bot, "soul_preset", "") or ""
        ).strip()
        legacy_template = (
            None if configured_preset else getattr(bot, "persona_template", None)
        )
        return cls(
            Path(bots_dir) / bot.id,
            persona_template=legacy_template,
            soul_preset=configured_preset or DEFAULT_SOUL_PRESET,
            custom_soul=getattr(bot, "custom_soul", None),
            language=getattr(bot, "language", DEFAULT_LANGUAGE)
            or DEFAULT_LANGUAGE,
            display_name=bot.display_name,
            bio=bot.bio,
            initialize=initialize,
            timezone=getattr(bot, "timezone", "") or "",
        )

    # ------------------------------------------------------------------
    # Initialisation
    # ------------------------------------------------------------------
    def ensure_initialized(
        self,
        language: str | None = None,
        soul_preset: str | None = None,
        custom_soul: str | None = None,
        display_name: str | None = None,
    ) -> None:
        """Update template options and create only missing workspace files."""

        if language is not None:
            self.language = normalize_language(language)
        if soul_preset is not None:
            cleaned = str(soul_preset).strip()
            self.soul_preset = cleaned or DEFAULT_SOUL_PRESET
            self.persona_template = self.soul_preset
        if custom_soul is not None:
            self.custom_soul = custom_soul
        if display_name is not None:
            self.display_name = display_name or self.bot_id
        self.initialize()

    def initialize(self) -> None:
        with self._lock:
            self.root.mkdir(parents=True, exist_ok=True)
            self.memory_dir.mkdir(parents=True, exist_ok=True)
            self.skills_dir.mkdir(parents=True, exist_ok=True)
            self.archive_dir.mkdir(parents=True, exist_ok=True)
            self.workspace_dir.mkdir(parents=True, exist_ok=True)
            if not self.agent_path.exists():
                _atomic_write(
                    self.agent_path,
                    self._render_template(
                        self._template_path("AGENT.md"), persona=False
                    ),
                )
            if not self.soul_path.exists():
                if (
                    isinstance(self.custom_soul, str)
                    and self.custom_soul.strip()
                ):
                    soul_text = self._render_text(
                        self.custom_soul, persona=True
                    )
                else:
                    soul_text = self._render_template(
                        self._soul_template_path(), persona=True
                    )
                _atomic_write(self.soul_path, soul_text)
            if not self.memory_path.exists():
                _atomic_write(
                    self.memory_path,
                    self._render_template(
                        self._template_path("MEMORY.md"), persona=False
                    ),
                )
            if not self.user_path.exists():
                _atomic_write(
                    self.user_path,
                    self._render_template(
                        self._template_path("USER.md"), persona=False
                    ),
                )
            if not self.registry_path.exists():
                _atomic_write(
                    self.registry_path,
                    '{\n  "schemaVersion": 1,\n  "skills": {}\n}\n',
                )

    def _language_templates_dir(self) -> Path:
        candidate = TEMPLATES_DIR / self.language
        if candidate.is_dir():
            return candidate
        return TEMPLATES_DIR

    def _template_path(self, filename: str) -> Path:
        language_dir = self._language_templates_dir()
        primary = language_dir / filename
        if primary.is_file():
            return primary
        fallback = TEMPLATES_DIR / filename
        if fallback.is_file():
            return fallback
        return primary

    def _soul_template_path(self) -> Path:
        language_dir = self._language_templates_dir()
        candidates = [
            language_dir / f"SOUL_{self.soul_preset}.md",
            language_dir / f"SOUL_{DEFAULT_SOUL_PRESET}.md",
            TEMPLATES_DIR / f"SOUL_{self.soul_preset}.md",
            TEMPLATES_DIR / f"SOUL_{DEFAULT_SOUL_PRESET}.md",
            TEMPLATES_DIR / "SOUL_tech_friend.md",
        ]
        for candidate in candidates:
            if candidate.is_file():
                return candidate
        return candidates[-1]

    def _render_text(self, text: str, *, persona: bool) -> str:
        if persona:
            text = text.replace("{{bot_name}}", self.display_name or "朋友")
            text = text.replace("{{bio}}", self.bio or DEFAULT_BIO)
        return text

    def _render_template(self, path: Path, *, persona: bool) -> str:
        return self._render_text(path.read_text(encoding="utf-8"), persona=persona)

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
    # Daily diaries (Layer 3)
    # ------------------------------------------------------------------
    @staticmethod
    def _diary_section_bounds(
        lines: list[str], section: str
    ) -> tuple[int, int] | None:
        for index, line in enumerate(lines):
            match = _SECTION_HEADING_RE.match(line)
            if match and match.group(1).strip() == section:
                end = len(lines)
                for position in range(index + 1, len(lines)):
                    if _SECTION_HEADING_RE.match(lines[position]):
                        end = position
                        break
                return index, end
        return None

    def list_diaries(
        self,
        days: int = 14,
        *,
        today: Any | None = None,
        timezone: str | None = None,
    ) -> list[dict[str, Any]]:
        try:
            days_value = int(days)
        except (TypeError, ValueError):
            days_value = 14
        days_value = max(1, min(90, days_value))
        if today is None:
            tz_name = (
                timezone
                if timezone is not None
                else (self.timezone or None)
            )
            reference = now_in_timezone(tz_name).date()
        elif isinstance(today, datetime):
            reference = today.date()
        elif isinstance(today, date_cls):
            reference = today
        else:
            reference = datetime.strptime(
                str(today), "%Y-%m-%d"
            ).date()
        cutoff = reference - timedelta(days=days_value - 1)
        entries: list[dict[str, Any]] = []
        if not self.memory_dir.is_dir():
            return entries
        for path in self.memory_dir.glob("*.md"):
            if not _DIARY_DATE_RE.fullmatch(path.stem):
                continue
            try:
                diary_date = datetime.strptime(
                    path.stem, "%Y-%m-%d"
                ).date()
            except ValueError:
                continue
            if diary_date < cutoff or diary_date > reference:
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                continue
            entries.append(
                {
                    "date": path.stem,
                    "summary": _diary_summary(text),
                    "path": f"memory/{path.name}",
                    "size": len(text),
                }
            )
        entries.sort(key=lambda item: str(item["date"]), reverse=True)
        return entries

    def read_diary(self, date: str) -> str:
        date_text = _validate_diary_date(date)
        path = self.memory_dir / f"{date_text}.md"
        if not path.exists():
            return ""
        try:
            return path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return ""

    def merge_diary_sections(
        self,
        date: str,
        diary_bullets: Iterable[str] | None = None,
        remembered_details: Iterable[str] | None = None,
        *,
        max_chars: int | None = None,
    ) -> dict[str, Any]:
        date_text = _validate_diary_date(date)
        limit = (
            self.max_diary_chars
            if max_chars is None
            else int(max_chars)
        )
        if limit <= 0:
            raise ValueError("diary max_chars must be positive")
        path = self.memory_dir / f"{date_text}.md"
        with self._lock:
            existed = path.exists()
            try:
                original = path.read_text(encoding="utf-8")
            except FileNotFoundError:
                original = ""
            lines = original.replace("\r\n", "\n").splitlines()
            if not any(line.strip() for line in lines):
                lines = [f"# {date_text} 日记"]
            existing = {
                line.strip() for line in lines if line.strip()
            }
            added = {"diaryBullets": 0, "rememberedDetails": 0}
            truncated = False
            sections = (
                ("今日片段", diary_bullets or [], "diaryBullets"),
                (
                    "记住的细节与挂念",
                    remembered_details or [],
                    "rememberedDetails",
                ),
            )
            for section_name, raw_entries, count_key in sections:
                for raw_entry in raw_entries:
                    cleaned = " ".join(str(raw_entry or "").split())
                    if cleaned.startswith(("- ", "* ")):
                        cleaned = cleaned[2:].strip()
                    if not cleaned:
                        continue
                    bullet = f"- {cleaned}"
                    if bullet in existing or cleaned in existing:
                        continue
                    bounds = self._diary_section_bounds(
                        lines, section_name
                    )
                    if bounds is None:
                        if lines and lines[-1].strip():
                            lines.append("")
                        lines.append(f"## {section_name}")
                        insert_at = len(lines)
                    else:
                        start, end = bounds
                        insert_at = end
                        while (
                            insert_at > start + 1
                            and not lines[insert_at - 1].strip()
                        ):
                            insert_at -= 1
                    candidate_lines = (
                        lines[:insert_at] + [bullet] + lines[insert_at:]
                    )
                    candidate = (
                        "\n".join(candidate_lines).rstrip() + "\n"
                    )
                    if len(candidate) > limit:
                        truncated = True
                        continue
                    lines = candidate_lines
                    existing.add(bullet)
                    added[count_key] += 1
            result = "\n".join(lines).rstrip() + "\n"
            if len(result) > limit:
                result = result[: max(0, limit - 1)].rstrip() + "\n"
                truncated = True
            added_total = (
                added["diaryBullets"] + added["rememberedDetails"]
            )
            if added_total > 0 or existed:
                path.parent.mkdir(parents=True, exist_ok=True)
                _atomic_write(path, result)
        return {
            "ok": True,
            "date": date_text,
            "path": f"memory/{date_text}.md",
            "diaryBullets": added["diaryBullets"],
            "rememberedDetails": added["rememberedDetails"],
            "truncated": truncated,
            "content": result,
        }

    def append_diary(
        self,
        entry: str,
        date: str | None = None,
        max_chars: int | None = MAX_DIARY_CHARS,
        *,
        timezone: str | None = None,
    ) -> str:
        raw = str(entry or "").strip()
        if not raw:
            raise ValueError("diary entry must not be empty")
        if date is None:
            tz_name = (
                timezone
                if timezone is not None
                else (self.timezone or None)
            )
            date_text = now_in_timezone(tz_name).strftime("%Y-%m-%d")
        else:
            date_text = _validate_diary_date(date)
        entries = [
            line.strip()
            for line in raw.splitlines()
            if line.strip()
        ]
        result = self.merge_diary_sections(
            date_text,
            entries,
            None,
            max_chars=max_chars,
        )
        effective_limit = (
            self.max_diary_chars
            if max_chars is None
            else int(max_chars)
        )
        if result["diaryBullets"] == 0:
            if result["truncated"]:
                raise ValueError(
                    f"diary entry exceeds {effective_limit} character limit"
                )
            return f"日记 {date_text} 已存在相同内容"
        suffix = "（已截断）" if result["truncated"] else ""
        return (
            f"日记 {date_text} 追加 {result['diaryBullets']} 条{suffix}"
        )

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
    "DEFAULT_LANGUAGE",
    "DEFAULT_SOUL_PRESET",
    "MAX_DIARY_CHARS",
    "MAX_MEMORY_CHARS",
    "MAX_USER_CHARS",
    "SUPPORTED_LANGUAGES",
    "TEMPLATES_DIR",
    "BotWorkspace",
    "create_bot_workspace",
    "normalize_language",
]
