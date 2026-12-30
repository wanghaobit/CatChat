"""Standardised, conflict-free governance for a bot's autonomous skills.

There is exactly one skill root per bot: ``bots/<bot_id>/skills/`` with
``registry.json`` as the single source of truth and ``_archive/`` for retired
versions.  All writes pass through :class:`SkillManager` so schema checks,
deduplication, cooldowns, capacity limits and archival remain enforceable.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
)

from .bot_workspace import BotWorkspace
from .config import SkillsPolicyConfig
from .session_store import SessionStore

SLUG_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{2,48}$")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")
_ASCII_WORD_RE = re.compile(r"[a-z0-9]+")
_MAX_BODY_CHARS = 4000
_SLASH_ALIAS_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
BUILTIN_SLASH_NAMES = frozenset(
    {
        "help",
        "status",
        "model",
        "compact",
        "skills",
        "jobs",
        "reminders",
        "curate",
        "reset",
        "skill",
    }
)
_BUILTIN_SLASH_NAMES = BUILTIN_SLASH_NAMES
_DEFAULT_NOW = lambda: int(time.time() * 1000)


class SkillSchema(BaseModel):
    """Strict schema for a single ``SKILL.md`` definition."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    slug: str
    title: str
    summary: str
    tags: list[str]
    triggers: list[str]
    non_triggers: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("non_triggers", "nonTriggers"),
    )
    body: str
    command: str | None = None
    version: int = 1
    status: Literal["active", "archived", "draft"] = "active"

    @field_validator("command", mode="before")
    @classmethod
    def _coerce_command(cls, value: Any) -> str | None:
        if value is None:
            return None
        cleaned = str(value).strip().lower()
        return cleaned or None

    @field_validator("slug")
    @classmethod
    def _validate_slug(cls, value: str) -> str:
        cleaned = str(value).strip()
        if not SLUG_PATTERN.fullmatch(cleaned):
            raise ValueError(
                "slug must match ^[a-z0-9][a-z0-9-]{2,48}$"
            )
        return cleaned

    @field_validator("title")
    @classmethod
    def _validate_title(cls, value: str) -> str:
        cleaned = str(value).strip()
        if not cleaned:
            raise ValueError("title must not be empty")
        if len(cleaned) > 120:
            raise ValueError("title must be <= 120 characters")
        return cleaned

    @field_validator("summary")
    @classmethod
    def _validate_summary(cls, value: str) -> str:
        cleaned = str(value).strip()
        if not (10 <= len(cleaned) <= 80):
            raise ValueError("summary must be 10-80 characters")
        return cleaned

    @field_validator("tags", mode="before")
    @classmethod
    def _coerce_tags(cls, value: Any) -> Any:
        if isinstance(value, (tuple, set)):
            return list(value)
        return value

    @field_validator("tags")
    @classmethod
    def _validate_tags(cls, value: list[str]) -> list[str]:
        if not (1 <= len(value) <= 5):
            raise ValueError("tags must contain 1-5 items")
        cleaned: list[str] = []
        seen: set[str] = set()
        for item in value:
            tag = str(item).strip()
            if not tag:
                raise ValueError("tags must not contain empty strings")
            if len(tag) > 40:
                raise ValueError("each tag must be <= 40 characters")
            lowered = tag.lower()
            if lowered in seen:
                continue
            seen.add(lowered)
            cleaned.append(tag)
        if not cleaned:
            raise ValueError("tags must contain at least one tag")
        return cleaned

    @field_validator("triggers", mode="before")
    @classmethod
    def _coerce_triggers(cls, value: Any) -> Any:
        if isinstance(value, str):
            return [value]
        if isinstance(value, (tuple, set)):
            return list(value)
        return value

    @field_validator("triggers")
    @classmethod
    def _validate_triggers(cls, value: list[str]) -> list[str]:
        if len(value) < 1:
            raise ValueError("triggers must contain at least one item")
        cleaned: list[str] = []
        for item in value:
            trigger = str(item).strip()
            if not trigger:
                raise ValueError("triggers must not contain empty strings")
            cleaned.append(trigger)
        return cleaned

    @field_validator("non_triggers", mode="before")
    @classmethod
    def _coerce_non_triggers(cls, value: Any) -> Any:
        if value is None:
            return []
        if isinstance(value, str):
            return [value]
        if isinstance(value, (tuple, set)):
            return list(value)
        return value

    @field_validator("non_triggers")
    @classmethod
    def _validate_non_triggers(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item in value:
            text = str(item).strip()
            if text:
                cleaned.append(text)
        return cleaned

    @field_validator("body")
    @classmethod
    def _validate_body(cls, value: str) -> str:
        if not isinstance(value, str):
            raise TypeError("body must be a string")
        if len(value) > _MAX_BODY_CHARS:
            raise ValueError(f"body must be <= {_MAX_BODY_CHARS} characters")
        return value

    @field_validator("version")
    @classmethod
    def _validate_version(cls, value: int) -> int:
        if int(value) < 1:
            raise ValueError("version must be >= 1")
        return int(value)


def tokenize_for_similarity(text: str) -> set[str]:
    """Tokenize into English words plus Chinese bi-grams for Jaccard matching."""

    lowered = str(text or "").lower()
    tokens: set[str] = set(_ASCII_WORD_RE.findall(lowered))
    for run in _CJK_RE.findall(lowered):
        if len(run) == 1:
            tokens.add(run)
        else:
            for index in range(len(run) - 1):
                tokens.add(run[index : index + 2])
    return tokens


def jaccard_similarity(
    left: str | set[str], right: str | set[str]
) -> float:
    left_tokens = left if isinstance(left, set) else tokenize_for_similarity(left)
    right_tokens = right if isinstance(right, set) else tokenize_for_similarity(right)
    if not left_tokens and not right_tokens:
        return 0.0
    union = left_tokens | right_tokens
    if not union:
        return 0.0
    return len(left_tokens & right_tokens) / len(union)


# Friendly aliases for callers/tests.
tokenize = tokenize_for_similarity
compute_similarity = jaccard_similarity


def _skill_tokens(
    slug: str,
    tags: Iterable[str],
    summary: str,
    triggers: Iterable[str],
) -> set[str]:
    combined = " ".join(
        [slug, " ".join(tags), summary, " ".join(triggers)]
    )
    return tokenize_for_similarity(combined)


def render_skill_markdown(schema: SkillSchema) -> str:
    frontmatter = {
        "slug": schema.slug,
        "title": schema.title,
        "summary": schema.summary,
        "tags": list(schema.tags),
        "triggers": list(schema.triggers),
        "non_triggers": list(schema.non_triggers),
    }
    if schema.command:
        frontmatter["command"] = schema.command
    frontmatter["version"] = schema.version
    frontmatter["status"] = schema.status
    dumped = yaml.safe_dump(
        frontmatter, allow_unicode=True, sort_keys=False
    ).strip()
    body = schema.body.strip()
    return f"---\n{dumped}\n---\n\n{body}\n"


def parse_skill_markdown(text: str) -> tuple[dict[str, Any], str]:
    normalized = text.replace("\r\n", "\n")
    if not normalized.startswith("---"):
        raise ValueError("SKILL.md must start with YAML frontmatter")
    lines = normalized.splitlines()
    closing_index: int | None = None
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            closing_index = index
            break
    if closing_index is None:
        raise ValueError("SKILL.md frontmatter is not closed with ---")
    frontmatter_raw = "\n".join(lines[1:closing_index])
    try:
        frontmatter = yaml.safe_load(frontmatter_raw) or {}
    except yaml.YAMLError as exc:
        raise ValueError(f"invalid SKILL.md frontmatter: {exc}") from exc
    if not isinstance(frontmatter, dict):
        raise TypeError("SKILL.md frontmatter must be a mapping")
    body = "\n".join(lines[closing_index + 1 :]).lstrip("\n")
    return frontmatter, body


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


class SkillManager:
    """Single authoritative manager for one bot's skill library."""

    def __init__(
        self,
        workspace: BotWorkspace | str | Path | None = None,
        policy: SkillsPolicyConfig | None = None,
        store: SessionStore | None = None,
        *,
        skills_dir: str | Path | None = None,
        now_provider: Callable[[], int] | None = None,
        now_fn: Callable[[], int] | None = None,
    ) -> None:
        ws: BotWorkspace | None = None
        if skills_dir is not None:
            root = Path(skills_dir)
            parent = root.parent
            if isinstance(workspace, BotWorkspace):
                ws = workspace
            elif (parent / "AGENT.md").exists():
                ws = BotWorkspace(parent, initialize=False)
        elif isinstance(workspace, BotWorkspace):
            ws = workspace
            root = workspace.skills_dir
        elif workspace is not None:
            raw = Path(workspace)
            if raw.name == "skills":
                root = raw
                if (raw.parent / "AGENT.md").exists():
                    ws = BotWorkspace(raw.parent, initialize=False)
            else:
                root = raw / "skills"
                ws = BotWorkspace(raw, initialize=False)
        else:
            raise ValueError("workspace or skills_dir must be provided")
        self.workspace = ws
        self.skills_dir = root
        self.registry_path = root / "registry.json"
        self.archive_dir = root / "_archive"
        self.policy = policy or SkillsPolicyConfig()
        self.store = store
        self._now = now_provider or now_fn or _DEFAULT_NOW
        self._lock = threading.RLock()
        self._internal_turn = 0
        self._last_write_turn: int | None = None
        self._last_auto_turn: int | None = None
        self._last_auto_ts: int | None = None
        self._pending_deltas: list[str] = []
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        self.archive_dir.mkdir(parents=True, exist_ok=True)
        self._load_registry()

    # ------------------------------------------------------------------
    # Properties / registry persistence
    # ------------------------------------------------------------------
    @property
    def pending_deltas(self) -> list[str]:
        return list(self._pending_deltas)

    def _load_registry(self) -> dict[str, Any]:
        with self._lock:
            if not self.registry_path.exists():
                registry = {"schemaVersion": 1, "skills": {}}
                self._save_registry(registry)
                return registry
            try:
                raw = json.loads(self.registry_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                corrupt = self.registry_path.with_name("registry.json.corrupt")
                try:
                    shutil.copyfile(self.registry_path, corrupt)
                except OSError:
                    pass
                registry = {"schemaVersion": 1, "skills": {}}
                self._save_registry(registry)
                return registry
            if not isinstance(raw, dict):
                raw = {}
            skills = raw.get("skills")
            if not isinstance(skills, dict):
                skills = {}
            registry = {
                "schemaVersion": int(raw.get("schemaVersion", 1) or 1),
                "skills": skills,
            }
            return registry

    def _save_registry(self, registry: dict[str, Any]) -> None:
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        text = json.dumps(registry, ensure_ascii=False, indent=2) + "\n"
        _atomic_write_text(self.registry_path, text)

    # ------------------------------------------------------------------
    # Path / slug safety
    # ------------------------------------------------------------------
    @staticmethod
    def is_valid_slug(slug: Any) -> bool:
        return isinstance(slug, str) and bool(SLUG_PATTERN.fullmatch(slug))

    def _skill_dir(self, slug: str) -> Path:
        if not self.is_valid_slug(slug):
            raise ValueError(f"invalid skill slug: {slug!r}")
        root = self.skills_dir.resolve()
        candidate = (self.skills_dir / slug).resolve()
        if candidate.parent != root:
            raise ValueError("skill path escapes the skills directory")
        return self.skills_dir / slug

    def _skill_file(self, slug: str) -> Path:
        return self._skill_dir(slug) / "SKILL.md"

    # ------------------------------------------------------------------
    # Turn / cooldown state
    # ------------------------------------------------------------------
    def begin_turn(self) -> int:
        if self.store is not None:
            return self.store.increment_turns()
        self._internal_turn += 1
        return self._internal_turn

    advance_turn = begin_turn

    def _current_turn(self) -> int:
        if self.store is not None:
            raw = self.store.get_state("total_turns", "0") or "0"
            try:
                return int(raw)
            except ValueError:
                return 0
        return self._internal_turn

    def _get_last_write_turn(self) -> int | None:
        if self.store is not None:
            raw = self.store.get_state("last_skill_write_turn")
            if raw is None:
                return None
            try:
                return int(raw)
            except ValueError:
                return None
        return self._last_write_turn

    def _set_last_write_turn(self, turn: int) -> None:
        if self.store is not None:
            self.store.set_state("last_skill_write_turn", str(turn))
        else:
            self._last_write_turn = turn

    def _get_last_auto_turn(self) -> int | None:
        if self.store is not None:
            raw = self.store.get_state("last_auto_skill_turn")
            if raw is None:
                return None
            try:
                return int(raw)
            except ValueError:
                return None
        return self._last_auto_turn

    def _set_last_auto_turn(self, turn: int) -> None:
        if self.store is not None:
            self.store.set_state("last_auto_skill_turn", str(turn))
        else:
            self._last_auto_turn = turn

    def _get_last_auto_ts(self) -> int | None:
        if self.store is not None:
            raw = self.store.get_state("last_auto_skill_ts")
            if raw is None:
                return None
            try:
                return int(raw)
            except ValueError:
                return None
        return self._last_auto_ts

    def _set_last_auto_ts(self, ts: int) -> None:
        if self.store is not None:
            self.store.set_state("last_auto_skill_ts", str(ts))
        else:
            self._last_auto_ts = ts

    def _record_delta(self, delta: str) -> None:
        self._pending_deltas.append(delta)
        if self.store is not None:
            self.store.add_zone_c_delta(delta)

    # ------------------------------------------------------------------
    # Skill file helpers
    # ------------------------------------------------------------------
    def _read_skill_text(self, slug: str) -> str | None:
        try:
            path = self._skill_file(slug)
        except ValueError:
            return None
        if not path.is_file():
            return None
        try:
            return path.read_text(encoding="utf-8")
        except OSError:
            return None

    def _read_skill_body(self, slug: str) -> str:
        text = self._read_skill_text(slug)
        if text is None:
            return ""
        try:
            _, body = parse_skill_markdown(text)
            return body.strip()
        except ValueError:
            return text.strip()

    def _write_skill(self, schema: SkillSchema) -> tuple[Path, str]:
        skill_dir = self._skill_dir(schema.slug)
        skill_dir.mkdir(parents=True, exist_ok=True)
        path = skill_dir / "SKILL.md"
        content = render_skill_markdown(schema)
        _atomic_write_text(path, content)
        return path, content

    def _archive_dir_for(self, slug: str, version: int) -> Path:
        base = self.archive_dir / f"{slug}-v{int(version)}"
        if not base.exists():
            return base
        counter = 2
        while True:
            candidate = self.archive_dir / f"{slug}-v{int(version)}-{counter}"
            if not candidate.exists():
                return candidate
            counter += 1

    def _archive_locked(
        self,
        registry: dict[str, Any],
        slug: str,
        *,
        reason: str = "",
        superseded_by: str | None = None,
        now_ms: int | None = None,
    ) -> Path | None:
        skills = registry["skills"]
        meta = skills.get(slug)
        if not isinstance(meta, dict):
            meta = {}
        version = int(meta.get("version", 1) or 1)
        timestamp = self._now() if now_ms is None else int(now_ms)
        source = self.skills_dir / slug
        archived_to: Path | None = None
        if source.exists() and source.is_dir():
            self.archive_dir.mkdir(parents=True, exist_ok=True)
            destination = self._archive_dir_for(slug, version)
            shutil.move(str(source), str(destination))
            archived_to = destination
        if meta:
            meta["status"] = "archived"
            meta["updatedAt"] = timestamp
            meta["archivedAt"] = timestamp
            if reason:
                meta["archiveReason"] = reason
            if superseded_by:
                meta["supersededBy"] = superseded_by
            skills[slug] = meta
        return archived_to

    # ------------------------------------------------------------------
    # Dedup / conflict detection
    # ------------------------------------------------------------------
    def _proposal_tokens(self, schema: SkillSchema) -> set[str]:
        return _skill_tokens(
            schema.slug, schema.tags, schema.summary, schema.triggers
        )

    def _find_conflicts(
        self,
        registry: dict[str, Any],
        schema: SkillSchema,
        *,
        exclude_slugs: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        exclude = exclude_slugs or set()
        new_tokens = self._proposal_tokens(schema)
        threshold = float(self.policy.similarity_block_threshold)
        conflicts: list[dict[str, Any]] = []
        for slug, meta in registry.get("skills", {}).items():
            if slug in exclude:
                continue
            if not isinstance(meta, dict) or meta.get("status") != "active":
                continue
            existing_tokens = _skill_tokens(
                str(meta.get("slug") or slug),
                [str(t) for t in (meta.get("tags") or [])],
                str(meta.get("summary") or ""),
                [str(t) for t in (meta.get("triggers") or [])],
            )
            score = jaccard_similarity(new_tokens, existing_tokens)
            if score + 1e-12 < threshold:
                continue
            content = self._read_skill_text(str(slug)) or ""
            body = self._read_skill_body(str(slug))
            try:
                path_text = str(self._skill_file(str(slug)))
            except ValueError:
                path_text = ""
            conflicts.append(
                {
                    "slug": str(slug),
                    "title": meta.get("title", ""),
                    "summary": meta.get("summary", ""),
                    "tags": list(meta.get("tags") or []),
                    "triggers": list(meta.get("triggers") or []),
                    "nonTriggers": list(
                        meta.get("nonTriggers")
                        or meta.get("non_triggers")
                        or []
                    ),
                    "version": meta.get("version", 1),
                    "status": meta.get("status"),
                    "useCount": meta.get("useCount", 0),
                    "similarity": round(float(score), 4),
                    "content": content,
                    "skillMd": content,
                    "skill_md": content,
                    "body": body,
                    "path": path_text,
                }
            )
        conflicts.sort(key=lambda item: item["similarity"], reverse=True)
        return conflicts

    @staticmethod
    def _rejected(reason: str, message: str, **extra: Any) -> dict[str, Any]:
        result: dict[str, Any] = {
            "status": "rejected",
            "ok": False,
            "reason": reason,
            "code": reason,
            "message": message,
        }
        result.update(extra)
        return result

    # ------------------------------------------------------------------
    # Public write API
    # ------------------------------------------------------------------
    def upsert_skill(
        self,
        action: str,
        slug: str,
        title: str,
        summary: str,
        tags: list[str] | None,
        triggers: list[str] | None,
        non_triggers: list[str] | None = None,
        body: str = "",
        user_requested: bool = False,
        supersede_slug: str | None = None,
        command: str | None = None,
    ) -> dict[str, Any]:
        """Create or update a skill through the full governance pipeline."""

        with self._lock:
            if action not in {"create", "update"}:
                return self._rejected(
                    "invalid_action", "action must be 'create' or 'update'"
                )
            if not self.is_valid_slug(slug):
                return self._rejected(
                    "invalid_slug",
                    "slug 非法：必须匹配 ^[a-z0-9][a-z0-9-]{2,48}$，且禁止路径分隔符",
                    slug=slug,
                )
            try:
                self._skill_dir(slug)
            except ValueError as exc:
                return self._rejected("invalid_path", str(exc), slug=slug)

            schema_payload: dict[str, Any] = {
                "slug": slug,
                "title": title,
                "summary": summary,
                "tags": tags if tags is not None else [],
                "triggers": triggers if triggers is not None else [],
                "non_triggers": non_triggers or [],
                "body": body,
                "command": command,
                "version": 1,
                "status": "active",
            }
            try:
                schema = SkillSchema.model_validate(schema_payload)
            except ValidationError as exc:
                return self._rejected(
                    "invalid_schema",
                    "Skill Schema 校验失败，请修正字段长度或必填项",
                    errors=exc.errors(include_url=False),
                )

            turn = self._current_turn()
            last_write_turn = self._get_last_write_turn()
            if last_write_turn is not None and last_write_turn == turn:
                return self._rejected(
                    "rate_limited",
                    "本轮已经执行过一次技能写操作；每轮最多写入 1 次技能",
                )

            registry = self._load_registry()
            skills = registry["skills"]
            now_ms = self._now()

            if action == "create":
                if supersede_slug is not None:
                    if not self.is_valid_slug(supersede_slug) or supersede_slug == slug:
                        return self._rejected(
                            "invalid_supersede",
                            "supersede_slug 非法或与新建 slug 相同",
                        )
                    old_meta = skills.get(supersede_slug)
                    if not isinstance(old_meta, dict) or old_meta.get("status") != "active":
                        return self._rejected(
                            "invalid_supersede",
                            "supersede_slug 不存在或不是活跃技能",
                            supersede_slug=supersede_slug,
                        )

                if isinstance(skills.get(slug), dict) and skills[slug].get("status") == "active":
                    existing_conflict = self._find_conflicts(
                        registry,
                        schema,
                        exclude_slugs={
                            str(k)
                            for k, v in skills.items()
                            if isinstance(v, dict) and v.get("status") == "active" and k != slug
                        },
                    )
                    # Self-conflict is always 1.0; include the full existing skill.
                    self_conflicts = self._conflict_entry_for(
                        str(slug), registry, schema
                    )
                    similar = [self_conflicts] if self_conflicts else existing_conflict
                    return {
                        "status": "conflict_detected",
                        "ok": False,
                        "reason": "conflict_detected",
                        "slug": slug,
                        "similarSkills": similar,
                        "similar_skills": similar,
                        "message": (
                            "已存在同 slug 活跃技能，请改用 action='update' 或指定 supersede_slug"
                        ),
                    }

                active_slugs = [
                    str(k)
                    for k, v in skills.items()
                    if isinstance(v, dict) and v.get("status") == "active"
                ]
                effective_active = len(active_slugs) - (
                    1 if supersede_slug in active_slugs else 0
                )
                if effective_active >= int(self.policy.max_active_skills):
                    return self._rejected(
                        "active_limit",
                        "活跃技能数量已达上限，请先合并或归档旧技能",
                        activeCount=len(active_slugs),
                        maxActiveSkills=int(self.policy.max_active_skills),
                    )

                if not user_requested:
                    cooldown_turns = int(self.policy.auto_create_cooldown_turns)
                    cooldown_hours = int(self.policy.auto_create_cooldown_hours)
                    last_auto_turn = self._get_last_auto_turn()
                    last_auto_ts = self._get_last_auto_ts()
                    turn_limited = (
                        cooldown_turns > 0
                        and last_auto_turn is not None
                        and (turn - last_auto_turn) < cooldown_turns
                    )
                    time_limited = (
                        cooldown_hours > 0
                        and last_auto_ts is not None
                        and (now_ms - last_auto_ts)
                        < cooldown_hours * 3600 * 1000
                    )
                    if turn_limited or time_limited:
                        return self._rejected(
                            "cooldown",
                            "自主新建技能处于冷却配额中，请保持克制或由用户显式要求",
                            nextAllowedTurn=(
                                None
                                if last_auto_turn is None
                                else last_auto_turn + cooldown_turns
                            ),
                        )

                conflicts = self._find_conflicts(
                    registry,
                    schema,
                    exclude_slugs={supersede_slug} if supersede_slug else set(),
                )
                if conflicts:
                    return {
                        "status": "conflict_detected",
                        "ok": False,
                        "reason": "conflict_detected",
                        "slug": slug,
                        "similarSkills": conflicts,
                        "similar_skills": conflicts,
                        "message": (
                            "检测到高度相似技能；请改用 action='update' 迭代更新已有技能，"
                            "或通过 supersede_slug 显式替代旧技能使其归档"
                        ),
                    }

                superseded_path: Path | None = None
                if supersede_slug:
                    superseded_path = self._archive_locked(
                        registry,
                        supersede_slug,
                        reason=f"superseded by {slug}",
                        superseded_by=slug,
                        now_ms=now_ms,
                    )

                new_schema = schema.model_copy(update={"version": 1, "status": "active"})
                path, content = self._write_skill(new_schema)
                entry = {
                    "slug": new_schema.slug,
                    "title": new_schema.title,
                    "summary": new_schema.summary,
                    "tags": list(new_schema.tags),
                    "triggers": list(new_schema.triggers),
                    "nonTriggers": list(new_schema.non_triggers),
                    "version": 1,
                    "status": "active",
                    **(
                        {"command": new_schema.command}
                        if new_schema.command
                        else {}
                    ),
                    "useCount": 0,
                    "createdAt": now_ms,
                    "updatedAt": now_ms,
                    "lastUsedAt": None,
                    "supersededBy": None,
                }
                skills[slug] = entry
                self._save_registry(registry)

                if not user_requested:
                    self._set_last_auto_turn(turn)
                    self._set_last_auto_ts(now_ms)
                self._set_last_write_turn(turn)
                delta = f"技能「{slug}」v1 新建：{new_schema.summary}"
                self._record_delta(delta)
                result: dict[str, Any] = {
                    "status": "created",
                    "ok": True,
                    "action": "create",
                    "slug": slug,
                    "version": 1,
                    "skill": entry,
                    "content": content,
                    "path": str(path),
                    "delta": delta,
                }
                if supersede_slug:
                    result["supersededSlug"] = supersede_slug
                    result["archivePath"] = (
                        str(superseded_path) if superseded_path else None
                    )
                if self.store is None:
                    self._internal_turn += 1
                return result

            # action == "update"
            existing = skills.get(slug)
            if not isinstance(existing, dict) or existing.get("status") != "active":
                return self._rejected(
                    "not_found",
                    "技能不存在或已归档，无法更新",
                    slug=slug,
                )
            new_version = int(existing.get("version", 1) or 1) + 1
            updated_schema = schema.model_copy(
                update={"version": new_version, "status": "active"}
            )
            path, content = self._write_skill(updated_schema)
            updated_entry = dict(existing)
            updated_entry.update(
                {
                    "slug": slug,
                    "title": updated_schema.title,
                    "summary": updated_schema.summary,
                    "tags": list(updated_schema.tags),
                    "triggers": list(updated_schema.triggers),
                    "nonTriggers": list(updated_schema.non_triggers),
                    "version": new_version,
                    "status": "active",
                    "updatedAt": now_ms,
                }
            )
            if updated_schema.command:
                updated_entry["command"] = updated_schema.command
            else:
                updated_entry.pop("command", None)
            updated_entry.setdefault("useCount", 0)
            updated_entry.setdefault("createdAt", now_ms)
            updated_entry.setdefault("lastUsedAt", None)
            updated_entry.setdefault("supersededBy", None)
            skills[slug] = updated_entry
            self._save_registry(registry)
            self._set_last_write_turn(turn)
            delta = (
                f"技能「{slug}」更新至 v{new_version}：{updated_schema.summary}"
            )
            self._record_delta(delta)
            if self.store is None:
                self._internal_turn += 1
            return {
                "status": "updated",
                "ok": True,
                "action": "update",
                "slug": slug,
                "version": new_version,
                "skill": updated_entry,
                "content": content,
                "path": str(path),
                "delta": delta,
            }

    def _conflict_entry_for(
        self, slug: str, registry: dict[str, Any], schema: SkillSchema
    ) -> dict[str, Any] | None:
        meta = registry.get("skills", {}).get(slug)
        if not isinstance(meta, dict):
            return None
        existing_tokens = _skill_tokens(
            slug,
            [str(t) for t in (meta.get("tags") or [])],
            str(meta.get("summary") or ""),
            [str(t) for t in (meta.get("triggers") or [])],
        )
        score = jaccard_similarity(self._proposal_tokens(schema), existing_tokens)
        content = self._read_skill_text(slug) or ""
        return {
            "slug": slug,
            "title": meta.get("title", ""),
            "summary": meta.get("summary", ""),
            "tags": list(meta.get("tags") or []),
            "triggers": list(meta.get("triggers") or []),
            "nonTriggers": list(meta.get("nonTriggers") or []),
            "version": meta.get("version", 1),
            "status": meta.get("status"),
            "useCount": meta.get("useCount", 0),
            "similarity": round(float(score), 4),
            "content": content,
            "skillMd": content,
            "skill_md": content,
            "body": self._read_skill_body(slug),
            "path": str(self._skill_file(slug)),
        }

    # ------------------------------------------------------------------
    # Public read / archive / delete API
    # ------------------------------------------------------------------
    def list_skills(self, include_archived: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            registry = self._load_registry()
            entries: list[dict[str, Any]] = []
            for meta in registry.get("skills", {}).values():
                if not isinstance(meta, dict):
                    continue
                if not include_archived and meta.get("status") != "active":
                    continue
                entries.append(dict(meta))
            entries.sort(key=lambda item: str(item.get("slug", "")))
            return entries

    def list_slash_commands(self) -> list[dict[str, Any]]:
        """Descriptors for active skills mapped to dynamic slash commands."""

        entries: list[dict[str, Any]] = []
        used_commands: set[str] = set()
        for meta in self.list_skills():
            slug = str(meta.get("slug") or "").strip()
            if not slug:
                continue
            alias = ""
            text = self._read_skill_text(slug)
            if text:
                try:
                    frontmatter, _body = parse_skill_markdown(text)
                    raw_alias = frontmatter.get("command")
                    if raw_alias is None:
                        raw_alias = frontmatter.get("slash_command")
                except (TypeError, ValueError):
                    raw_alias = None
            else:
                raw_alias = None
            if raw_alias is None:
                raw_alias = meta.get("command")
            if raw_alias is not None:
                candidate = str(raw_alias).strip()
                if (
                    _SLASH_ALIAS_RE.fullmatch(candidate)
                    and candidate not in _BUILTIN_SLASH_NAMES
                ):
                    alias = candidate
            command_name = f"/{alias}" if alias else f"/skill:{slug}"
            if command_name in used_commands:
                command_name = f"/skill:{slug}"
            used_commands.add(command_name)
            title = str(meta.get("title") or slug)
            description = str(
                meta.get("summary")
                or meta.get("description")
                or ""
            )
            entries.append(
                {
                    "command": command_name,
                    "title": title,
                    "description": description,
                    "usage": f"{command_name} [补充说明]",
                    "source": "skill",
                    "adminOnly": False,
                    "requiresConfirm": False,
                    "skillSlug": slug,
                }
            )
        return entries

    def read_skill(self, slug: str) -> str | None:
        if not self.is_valid_slug(slug):
            return None
        with self._lock:
            registry = self._load_registry()
            meta = registry.get("skills", {}).get(slug)
            if not isinstance(meta, dict) or meta.get("status") != "active":
                return None
            content = self._read_skill_text(slug)
            if content is None:
                return None
            meta["useCount"] = int(meta.get("useCount", 0) or 0) + 1
            meta["lastUsedAt"] = self._now()
            registry["skills"][slug] = meta
            self._save_registry(registry)
            return content

    def archive_skill(self, slug: str, reason: str = "") -> dict[str, Any]:
        if not self.is_valid_slug(slug):
            return self._rejected("invalid_slug", "非法 slug", slug=slug)
        with self._lock:
            registry = self._load_registry()
            meta = registry.get("skills", {}).get(slug)
            if not isinstance(meta, dict) or meta.get("status") != "active":
                return {
                    "status": "not_found",
                    "ok": False,
                    "slug": slug,
                    "message": "活跃技能不存在",
                }
            now_ms = self._now()
            archived_to = self._archive_locked(
                registry, slug, reason=reason, now_ms=now_ms
            )
            self._save_registry(registry)
            delta = f"技能「{slug}」已归档" + (f"：{reason}" if reason else "")
            self._record_delta(delta)
            return {
                "status": "archived",
                "ok": True,
                "slug": slug,
                "archivePath": str(archived_to) if archived_to else None,
                "skill": dict(meta),
                "delta": delta,
            }

    def delete_skill(self, slug: str) -> dict[str, Any]:
        if not self.is_valid_slug(slug):
            return self._rejected("invalid_slug", "非法 slug", slug=slug)
        with self._lock:
            try:
                skill_dir = self._skill_dir(slug)
            except ValueError as exc:
                return self._rejected("invalid_path", str(exc), slug=slug)
            registry = self._load_registry()
            existed = slug in registry.get("skills", {}) or skill_dir.exists()
            if not existed:
                return {
                    "status": "not_found",
                    "ok": False,
                    "slug": slug,
                    "message": "技能不存在",
                }
            if skill_dir.exists() and skill_dir.is_dir():
                shutil.rmtree(skill_dir)
            registry.get("skills", {}).pop(slug, None)
            self._save_registry(registry)
            delta = f"技能「{slug}」已删除"
            self._record_delta(delta)
            return {"status": "deleted", "ok": True, "slug": slug, "delta": delta}

    # ------------------------------------------------------------------
    # Auditing / rendering
    # ------------------------------------------------------------------
    def audit_skills(self) -> dict[str, Any]:
        with self._lock:
            registry = self._load_registry()
            skills = registry.get("skills", {})
            disk_dirs: set[str] = set()
            if self.skills_dir.is_dir():
                for entry in self.skills_dir.iterdir():
                    if not entry.is_dir():
                        continue
                    if entry.name == "_archive" or entry.name.startswith("."):
                        continue
                    disk_dirs.add(entry.name)

            orphan_dirs = sorted(
                name for name in disk_dirs if name not in skills
            )
            broken_links: list[str] = []
            zombie_skills: list[str] = []
            active_entries: list[tuple[str, dict[str, Any]]] = []
            for key, meta in skills.items():
                if not isinstance(meta, dict):
                    broken_links.append(str(key))
                    continue
                slug = str(meta.get("slug") or key)
                status = meta.get("status")
                if status == "active":
                    active_entries.append((slug, meta))
                    if not self.is_valid_slug(slug):
                        broken_links.append(slug)
                        continue
                    skill_dir = self.skills_dir / slug
                    if not skill_dir.is_dir() or not (skill_dir / "SKILL.md").is_file():
                        broken_links.append(slug)
                    if int(meta.get("useCount", 0) or 0) == 0:
                        zombie_skills.append(slug)
            broken_links = sorted(set(broken_links))
            zombie_skills = sorted(set(zombie_skills))

            threshold = float(self.policy.similarity_block_threshold)
            token_cache: dict[str, set[str]] = {}
            tag_cache: dict[str, set[str]] = {}
            for slug, meta in active_entries:
                token_cache[slug] = _skill_tokens(
                    slug,
                    [str(t) for t in (meta.get("tags") or [])],
                    str(meta.get("summary") or ""),
                    [str(t) for t in (meta.get("triggers") or [])],
                )
                tag_cache[slug] = {
                    str(tag).strip().lower()
                    for tag in (meta.get("tags") or [])
                    if str(tag).strip()
                }
            similar_pairs: list[dict[str, Any]] = []
            ordered_active = sorted(active_entries, key=lambda item: item[0])
            for i, (slug_a, _) in enumerate(ordered_active):
                for slug_b, _ in ordered_active[i + 1 :]:
                    token_sim = jaccard_similarity(
                        token_cache[slug_a], token_cache[slug_b]
                    )
                    tags_a = tag_cache[slug_a]
                    tags_b = tag_cache[slug_b]
                    tag_union = tags_a | tags_b
                    tag_sim = (
                        len(tags_a & tags_b) / len(tag_union)
                        if tag_union
                        else 0.0
                    )
                    if token_sim + 1e-12 >= threshold or tag_sim >= 0.5:
                        similar_pairs.append(
                            {
                                "a": slug_a,
                                "b": slug_b,
                                "slugA": slug_a,
                                "slugB": slug_b,
                                "similarity": round(float(token_sim), 4),
                                "tagSimilarity": round(float(tag_sim), 4),
                                "sharedTags": sorted(tags_a & tags_b),
                            }
                        )
            similar_pairs.sort(
                key=lambda pair: (
                    -float(pair["similarity"]),
                    pair["a"],
                    pair["b"],
                )
            )
            ok = not (
                orphan_dirs or broken_links or zombie_skills or similar_pairs
            )
            return {
                "ok": ok,
                "orphanDirs": orphan_dirs,
                "orphan_dirs": orphan_dirs,
                "orphans": orphan_dirs,
                "brokenLinks": broken_links,
                "broken_links": broken_links,
                "zombieSkills": zombie_skills,
                "zombie_skills": zombie_skills,
                "zombies": zombie_skills,
                "similarPairs": similar_pairs,
                "similar_pairs": similar_pairs,
                "activeCount": len(active_entries),
                "totalCount": len(skills),
            }

    def render_zone_a_index(self) -> str:
        """Deterministic one-line-per-skill index for the frozen Zone A block."""

        entries = self.list_skills()
        lines = [
            f"- {entry.get('slug')}: {entry.get('summary', '')}"
            for entry in entries
        ]
        return "\n".join(lines)


__all__ = [
    "BUILTIN_SLASH_NAMES",
    "SkillManager",
    "SkillSchema",
    "compute_similarity",
    "jaccard_similarity",
    "parse_skill_markdown",
    "render_skill_markdown",
    "tokenize",
    "tokenize_for_similarity",
]
