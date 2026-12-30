"""Ephemeral slash-command engine shared by the local bus and CLI."""

from __future__ import annotations

import asyncio
import inspect
import json
import secrets
import time
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

from .config import LlmConfig, RuntimeConfig
from .prompt_builder import PromptBuilder
from .runtime_overrides import (
    mask_api_key,
    update_bot_runtime_config,
)

_CONFIRM_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
_RESET_TTL_SECONDS = 60

_BUILTIN_SLASH_COMMANDS: tuple[dict[str, Any], ...] = (
    {
        "command": "/status",
        "title": "查看状态",
        "description": "查看当前会话、模型与缓存命中率",
        "usage": "/status",
        "source": "builtin",
        "adminOnly": False,
        "requiresConfirm": False,
        "skillSlug": None,
    },
    {
        "command": "/model",
        "title": "切换模型",
        "description": "查看或切换当前 Bot 使用的模型",
        "usage": "/model [default|<provider>/<model>]",
        "source": "builtin",
        "adminOnly": False,
        "requiresConfirm": False,
        "skillSlug": None,
    },
    {
        "command": "/skills",
        "title": "技能列表",
        "description": "查看当前 Bot 的活跃技能",
        "usage": "/skills [list|show <slug>]",
        "source": "builtin",
        "adminOnly": False,
        "requiresConfirm": False,
        "skillSlug": None,
    },
    {
        "command": "/reminders",
        "title": "定时提醒",
        "description": "查看或取消定时提醒",
        "usage": "/reminders [cancel <id>]",
        "source": "builtin",
        "adminOnly": False,
        "requiresConfirm": False,
        "skillSlug": None,
    },
    {
        "command": "/jobs",
        "title": "后台任务",
        "description": "查看或取消后台任务",
        "usage": "/jobs [cancel <job_id>]",
        "source": "builtin",
        "adminOnly": False,
        "requiresConfirm": False,
        "skillSlug": None,
    },
    {
        "command": "/curate",
        "title": "整理记忆",
        "description": "手动触发一次今日记忆整理",
        "usage": "/curate [YYYY-MM-DD]",
        "source": "builtin",
        "adminOnly": False,
        "requiresConfirm": False,
        "skillSlug": None,
    },
    {
        "command": "/reset",
        "title": "重置上下文",
        "description": "重置当前会话上下文（需确认）",
        "usage": "/reset [confirm <code>]",
        "source": "builtin",
        "adminOnly": True,
        "requiresConfirm": True,
        "skillSlug": None,
    },
)


def build_slash_commands_catalog(
    actor: Any, *, is_admin: bool = False
) -> list[dict[str, Any]]:
    """Ordered builtin + active-skill slash command descriptors for one bot."""

    commands = [
        dict(item)
        for item in _BUILTIN_SLASH_COMMANDS
        if is_admin or not bool(item.get("adminOnly"))
    ]
    skill_manager = (
        getattr(actor, "skill_manager", None)
        if actor is not None
        else None
    )
    if skill_manager is not None:
        lister = getattr(skill_manager, "list_slash_commands", None)
        if callable(lister):
            try:
                skill_commands = lister()
            except Exception:  # noqa: BLE001 - catalog best effort
                skill_commands = []
            if isinstance(skill_commands, list):
                seen = {
                    str(item.get("command") or "").lower()
                    for item in commands
                }
                for item in skill_commands:
                    if not isinstance(item, Mapping):
                        continue
                    descriptor = dict(item)
                    command_name = str(
                        descriptor.get("command") or ""
                    )
                    if (
                        not command_name
                        or command_name.lower() in seen
                    ):
                        continue
                    seen.add(command_name.lower())
                    commands.append(descriptor)
    return commands


def _strip_routing_tokens(command: str) -> str:
    tokens = str(command or "").strip().split()
    cleaned: list[str] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token == "--bot":
            index += 2 if index + 1 < len(tokens) else 1
            continue
        if token.startswith("--bot="):
            index += 1
            continue
        if token.startswith("@") and len(token) > 1:
            index += 1
            continue
        cleaned.append(token)
        index += 1
    return " ".join(cleaned)


def _row_to_dict(item: Any) -> dict[str, Any]:
    if isinstance(item, Mapping):
        return dict(item)
    if hasattr(item, "__dict__"):
        return {
            key: value
            for key, value in vars(item).items()
            if not key.startswith("_")
        }
    return {"id": str(item)}


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


class SlashCommandEngine:
    """Executes ephemeral ``/`` commands and returns private receipt cards."""

    build_slash_commands_catalog = staticmethod(
        build_slash_commands_catalog
    )

    def __init__(
        self,
        manager: Any = None,
        actor: Any = None,
        *,
        now_func: Any = None,
    ) -> None:
        if (
            manager is not None
            and actor is None
            and hasattr(manager, "store")
            and hasattr(manager, "workspace")
            and not hasattr(manager, "actors")
        ):
            actor = manager
            manager = None
        self.manager = manager
        self.actor = actor
        self.now_func = now_func
        self._reset_tokens: dict[str, dict[str, Any]] = {}
        self._pending_resets = self._reset_tokens

    def bind_actor(self, actor: Any) -> SlashCommandEngine:
        self.actor = actor
        return self

    def _now_ts(self) -> float:
        if callable(self.now_func):
            return float(self.now_func())
        return time.time()

    def _manager_config(self) -> RuntimeConfig | None:
        config = getattr(self.manager, "config", None)
        if isinstance(config, RuntimeConfig):
            return config
        actor_config = getattr(self.actor, "runtime_config", None)
        if isinstance(actor_config, RuntimeConfig):
            return actor_config
        if isinstance(self.manager, RuntimeConfig):
            return self.manager
        return None

    def _find_bot_config(
        self, bot_id: str | None, actor: Any = None
    ) -> Any | None:
        bot = getattr(actor, "bot_config", None) if actor is not None else None
        if bot is not None and (
            not bot_id
            or str(getattr(bot, "id", "")) == str(bot_id)
            or str(getattr(bot, "account_id", "")) == str(bot_id)
        ):
            return bot
        config = self._manager_config()
        if config is not None:
            for candidate in config.bots:
                if str(candidate.id) == str(bot_id) or str(
                    candidate.account_id
                ) == str(bot_id):
                    return candidate
        return bot

    def _resolve_actor(
        self, bot_id: str | None, actor: Any = None
    ) -> Any | None:
        if actor is not None:
            return actor
        if self.actor is not None:
            if not bot_id:
                return self.actor
            if str(getattr(self.actor, "bot_id", "")) == str(bot_id):
                return self.actor
            bot_cfg = getattr(self.actor, "bot_config", None)
            if bot_cfg is not None and (
                str(getattr(bot_cfg, "id", "")) == str(bot_id)
                or str(getattr(bot_cfg, "account_id", "")) == str(bot_id)
            ):
                return self.actor
        actors = getattr(self.manager, "actors", None)
        if isinstance(actors, Mapping) and bot_id:
            if str(bot_id) in actors:
                return actors[str(bot_id)]
            for candidate in actors.values():
                if candidate is None:
                    continue
                cfg = getattr(candidate, "bot_config", None)
                if str(getattr(candidate, "bot_id", "")) == str(bot_id):
                    return candidate
                if cfg is not None and (
                    str(getattr(cfg, "id", "")) == str(bot_id)
                    or str(getattr(cfg, "account_id", "")) == str(bot_id)
                ):
                    return candidate
        return self.actor

    def _identity(
        self, bot_id: str | None, actor: Any = None
    ) -> tuple[str, str, str]:
        bot = self._find_bot_config(bot_id, actor)
        resolved_id = str(
            getattr(bot, "id", None)
            or getattr(actor, "bot_id", None)
            or bot_id
            or ""
        )
        account = str(
            getattr(bot, "account_id", None)
            or getattr(actor, "account_id", None)
            or resolved_id
        )
        display = str(
            getattr(actor, "display_name", None)
            or getattr(bot, "display_name", None)
            or resolved_id
        )
        return resolved_id, account, display

    def _receipt(
        self,
        *,
        ok: bool,
        command: str,
        title: str,
        message: str,
        bot_id: str | None = None,
        actor: Any = None,
        requires_confirmation: bool = False,
        confirm_command: str | None = None,
        confirm_token: str | None = None,
        expires_in_seconds: int = 0,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        resolved_id, account, display = self._identity(bot_id, actor)
        return {
            "ok": bool(ok),
            "ephemeral": True,
            "botId": resolved_id,
            "botAccountId": account,
            "botDisplayName": display,
            "command": command,
            "title": title,
            "message": message,
            "requiresConfirmation": bool(requires_confirmation),
            "confirmCommand": confirm_command,
            "confirmToken": confirm_token,
            "expiresInSeconds": int(expires_in_seconds),
            "data": dict(data or {}),
        }

    # ------------------------------------------------------------------
    # Flexible public entry points
    # ------------------------------------------------------------------
    async def execute(
        self,
        bot_id_or_command: Any = None,
        command_or_payload: Any = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        kwargs = dict(kwargs)
        actor_override = kwargs.pop("actor", None)
        if "command" in kwargs and command_or_payload is None:
            command_or_payload = kwargs.pop("command")
        if bot_id_or_command is None and (
            "bot_id" in kwargs or "botId" in kwargs
        ):
            bot_id_or_command = kwargs.pop(
                "bot_id", kwargs.pop("botId", None)
            )
        if (
            hasattr(bot_id_or_command, "store")
            and hasattr(bot_id_or_command, "workspace")
        ):
            actor_override = actor_override or bot_id_or_command
            bot_id = kwargs.pop(
                "bot_id",
                kwargs.pop(
                    "botId",
                    getattr(bot_id_or_command, "bot_id", None),
                ),
            )
            command = command_or_payload
        else:
            bot_id = bot_id_or_command
            command = command_or_payload
        if isinstance(bot_id, Mapping):
            payload = dict(bot_id)
            bot_id = payload.get("bot_id") or payload.get("botId")
            if command is None:
                command = payload.get("command")
            for key, value in payload.items():
                kwargs.setdefault(key, value)
        if isinstance(command, Mapping):
            payload = dict(command)
            command = payload.get("command")
            for key, value in payload.items():
                if key not in {"command", "bot_id", "botId"}:
                    kwargs.setdefault(key, value)
        if (
            command is None
            and isinstance(bot_id, str)
            and bot_id.strip().startswith(("/", "@"))
        ):
            command = bot_id
            bot_id = kwargs.pop("bot_id", kwargs.pop("botId", None))
            if bot_id is None and self.actor is not None:
                bot_id = getattr(self.actor, "bot_id", None)
        if bot_id is None:
            bot_id = kwargs.pop("bot_id", kwargs.pop("botId", None))
        user_id = str(
            kwargs.pop("user_id", kwargs.pop("userId", "owner")) or ""
        )
        user_role = str(
            kwargs.pop("user_role", kwargs.pop("userRole", "user")) or "user"
        ).strip().lower()
        sender_name = str(
            kwargs.pop("sender_name", kwargs.pop("senderName", "")) or ""
        )
        conv_id = kwargs.pop(
            "conv_id", kwargs.pop("convId", kwargs.pop("conversationId", None))
        )
        conversation_type = kwargs.pop(
            "conversation_type", kwargs.pop("conversationType", None)
        )
        actor = self._resolve_actor(
            None if bot_id is None else str(bot_id), actor_override
        )
        original = str(command or "").strip()
        cleaned = _strip_routing_tokens(original)
        if not cleaned or not cleaned.startswith("/"):
            return self._receipt(
                ok=False,
                command=cleaned or original,
                title="无效指令",
                message="指令不能为空且必须以 / 开头",
                bot_id=None if bot_id is None else str(bot_id),
                actor=actor,
            )
        tokens = cleaned.split()
        command_name = tokens[0].lower()
        args = tokens[1:]
        context = {
            "bot_id": None if bot_id is None else str(bot_id),
            "user_id": user_id,
            "user_role": user_role,
            "sender_name": sender_name,
            "conv_id": conv_id,
            "conversation_type": conversation_type,
            "actor": actor,
            "command": cleaned,
        }
        try:
            if command_name == "/help":
                return self._cmd_help(cleaned, bot_id, actor)
            if command_name == "/status":
                return await self._cmd_status(cleaned, bot_id, actor)
            if command_name == "/model":
                return await self._cmd_model(
                    cleaned, args, bot_id, actor, context
                )
            if command_name == "/compact":
                return await self._cmd_compact(
                    cleaned, bot_id, actor, context
                )
            if command_name == "/skills":
                return await self._cmd_skills(
                    cleaned, args, bot_id, actor, context
                )
            if command_name == "/jobs":
                return await self._cmd_jobs(
                    cleaned, args, bot_id, actor, context
                )
            if command_name == "/reminders":
                return await self._cmd_reminders(
                    cleaned, args, bot_id, actor, context
                )
            if command_name == "/reset":
                return await self._cmd_reset(
                    cleaned, args, bot_id, actor, context
                )
            if command_name == "/curate":
                return await self._cmd_curate(
                    cleaned, args, bot_id, actor, context
                )
            if command_name.startswith("/skill:"):
                slug = command_name[len("/skill:") :].strip()
                return await self._cmd_skill_command(
                    cleaned, slug, args, bot_id, actor, context
                )
            alias_slug = self._skill_slug_for_command(
                actor, command_name
            )
            if alias_slug is not None:
                return await self._cmd_skill_command(
                    cleaned, alias_slug, args, bot_id, actor, context
                )
            return self._receipt(
                ok=False,
                command=cleaned,
                title="未知指令",
                message=f"未知指令：{command_name}；发送 /help 查看可用指令",
                bot_id=bot_id,
                actor=actor,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - receipts must not crash bus
            return self._receipt(
                ok=False,
                command=cleaned,
                title="指令执行失败",
                message=f"指令执行失败：{exc}",
                bot_id=bot_id,
                actor=actor,
            )

    handle = execute
    handle_command = execute
    execute_command = execute
    process = execute

    # ------------------------------------------------------------------
    # /help
    # ------------------------------------------------------------------
    def _cmd_help(
        self, command: str, bot_id: str | None, actor: Any
    ) -> dict[str, Any]:
        lines = [
            "/help — 查看所有可用斜杠指令",
            "/status — 查看 Bot 状态、模型、时区、社交阈值与任务/提醒数量",
            "/model — 查看当前模型与可用提供商；/model default 恢复全局默认；/model <model> 或 /model <provider>/<model> 切换（管理员）",
            "/compact — 立即压缩当前会话上下文（管理员）",
            "/skills [list|show <slug>|audit|archive <slug>] — 查看/巡检技能库（归档需管理员）",
            "/jobs [cancel <job_id>] — 查看/取消后台任务（取消需管理员或发起者）",
            "/reminders [cancel <id>] — 查看/取消定时提醒",
            "/reset — 重置对话上下文（仅管理员，需 60 秒确认码；绝不改动 SOUL/AGENT/MEMORY/USER/skills 文件）",
            "/curate [YYYY-MM-DD] — 手动触发一次后台记忆整理（默认今天）",
            "/skill:<slug> [附加说明] — 按 Bot 活跃技能执行快捷指令",
        ]
        return self._receipt(
            ok=True,
            command=command,
            title="可用斜杠指令",
            message="\n".join(lines),
            bot_id=bot_id,
            actor=actor,
            data={"commands": [line.split(" — ", 1)[0] for line in lines]},
        )

    # ------------------------------------------------------------------
    # /status
    # ------------------------------------------------------------------
    async def _actor_jobs(
        self, actor: Any, *, include_finished: bool = False
    ) -> list[dict[str, Any]]:
        manager = getattr(actor, "job_manager", None)
        if manager is None:
            return []
        raw: Any = None
        methods = (
            "list_jobs",
            "list_running_jobs",
            "list_running",
            "running_jobs",
        )
        for name in methods:
            method = getattr(manager, name, None)
            if not callable(method):
                continue
            try:
                try:
                    result = method(include_finished=include_finished)
                except TypeError:
                    try:
                        result = method(include_inactive=include_finished)
                    except TypeError:
                        result = method()
                result = await _maybe_await(result)
            except Exception:  # noqa: BLE001, S112 - optional integration
                continue
            if isinstance(result, Mapping) and isinstance(
                result.get("jobs"), list
            ):
                raw = result["jobs"]
                break
            if isinstance(result, list):
                raw = result
                break
            if isinstance(result, Mapping):
                raw = list(result.values())
                break
        if raw is None:
            for attr_name in ("jobs", "running_jobs", "_jobs"):
                attr = getattr(manager, attr_name, None)
                if isinstance(attr, Mapping):
                    raw = list(attr.values())
                    break
                if isinstance(attr, list):
                    raw = attr
                    break
        jobs = [_row_to_dict(item) for item in (raw or [])]
        if "list_jobs" in methods:
            # Include finished only when requested; otherwise prefer running.
            filtered: list[dict[str, Any]] = []
            for job in jobs:
                status = str(job.get("status", "running") or "running").lower()
                if include_finished or status in {
                    "running",
                    "pending",
                    "queued",
                }:
                    filtered.append(job)
            if filtered or any(
                "status" in job for job in jobs
            ):
                jobs = filtered
        return jobs

    async def _actor_reminders(
        self, actor: Any, *, include_inactive: bool = False
    ) -> list[dict[str, Any]]:
        scheduler = getattr(actor, "reminder_scheduler", None)
        if scheduler is None:
            return []
        raw: Any = None
        for name in (
            "list_reminders",
            "list_active",
            "list_all",
            "reminders",
        ):
            method = getattr(scheduler, name, None)
            if not callable(method):
                continue
            try:
                try:
                    result = method(include_inactive=include_inactive)
                except TypeError:
                    try:
                        result = method(include_finished=include_inactive)
                    except TypeError:
                        result = method()
                result = await _maybe_await(result)
            except Exception:  # noqa: BLE001, S112 - optional integration
                continue
            if isinstance(result, Mapping) and isinstance(
                result.get("reminders"), list
            ):
                raw = result["reminders"]
                break
            if isinstance(result, list):
                raw = result
                break
            if isinstance(result, Mapping):
                raw = list(result.values())
                break
            if result is None:
                raw = []
                break
        if raw is None:
            for attr_name in (
                "reminders",
                "active_reminders",
                "_reminders",
            ):
                attr = getattr(scheduler, attr_name, None)
                if isinstance(attr, Mapping):
                    raw = list(attr.values())
                    break
                if isinstance(attr, list):
                    raw = attr
                    break
        items = [_row_to_dict(item) for item in (raw or [])]
        if not include_inactive:
            items = [
                item
                for item in items
                if str(item.get("status", "active") or "active").lower()
                in {"active", "pending"}
            ]
        return items

    async def _find_reminder_for_cancel(
        self,
        actor: Any,
        scheduler: Any,
        reminder_id: str,
    ) -> dict[str, Any] | None:
        if scheduler is not None:
            getter = getattr(scheduler, "get_reminder", None)
            if callable(getter):
                try:
                    result = getter(reminder_id)
                    result = await _maybe_await(result)
                except Exception:  # noqa: BLE001 - best effort
                    result = None
                if isinstance(result, Mapping):
                    return dict(result)
        store = getattr(actor, "store", None) if actor is not None else None
        if store is not None:
            store_getter = getattr(store, "get_reminder", None)
            if callable(store_getter):
                try:
                    result = store_getter(reminder_id)
                    result = await _maybe_await(result)
                except Exception:  # noqa: BLE001 - best effort
                    result = None
                if isinstance(result, Mapping):
                    return dict(result)
        for item in await self._actor_reminders(actor, include_inactive=True):
            item_id = (
                item.get("id")
                or item.get("reminder_id")
                or item.get("reminderId")
            )
            if str(item_id) == str(reminder_id):
                return item
        return None

    async def _cmd_status(
        self, command: str, bot_id: str | None, actor: Any
    ) -> dict[str, Any]:
        base: dict[str, Any] = {}
        if actor is not None:
            getter = getattr(actor, "get_status", None)
            if callable(getter):
                try:
                    result = await _maybe_await(getter())
                    if isinstance(result, Mapping):
                        base = dict(result)
                except Exception:  # noqa: BLE001 - fallback status below
                    base = {}
        store = getattr(actor, "store", None)
        epoch_id = base.get("epochId", 0)
        if store is not None and hasattr(store, "get_current_epoch"):
            try:
                epoch = store.get_current_epoch()
                if epoch is not None:
                    epoch_id = int(epoch.get("epoch_id", epoch_id or 0))
            except Exception:  # noqa: BLE001, S110
                pass
        if not epoch_id and store is not None:
            try:
                epoch_id = int(store.get_state("current_epoch_id", "0") or 0)
            except Exception:  # noqa: BLE001
                epoch_id = 0
        last_seq = int(
            base.get(
                "lastProcessedSeq",
                store.get_last_processed_seq()
                if store is not None
                and hasattr(store, "get_last_processed_seq")
                else 0,
            )
            or 0
        )
        total_turns = base.get("totalTurns")
        if total_turns is None and store is not None:
            try:
                total_turns = int(store.get_state("total_turns", "0") or 0)
            except Exception:  # noqa: BLE001
                total_turns = 0
        cache_rate = float(base.get("cacheHitRate", 0.0) or 0.0)
        config = self._manager_config()
        bot = self._find_bot_config(bot_id, actor)
        llm = getattr(actor, "llm_config", None)
        if llm is None and bot is not None:
            try:
                llm = bot.resolved_llm(config) if config else bot.resolved_llm()
            except Exception:  # noqa: BLE001
                llm = LlmConfig()
        if llm is None:
            llm = LlmConfig()
        provider = str(
            base.get("llmProvider", getattr(llm, "provider", "") or "")
            or ""
        )
        model = str(
            base.get("llmModel", getattr(llm, "model", "") or "") or ""
        )
        triage_model = str(
            base.get(
                "triageModel",
                getattr(llm, "triage_model", "") or "",
            )
            or ""
        )
        timezone = str(base.get("timezone", "") or "")
        if not timezone and actor is not None:
            tz_getter = getattr(actor, "effective_timezone", None)
            if callable(tz_getter):
                try:
                    timezone = str(tz_getter() or "")
                except Exception:  # noqa: BLE001
                    timezone = ""
            if not timezone:
                timezone = str(getattr(actor, "timezone", "") or "")
        if not timezone and bot is not None:
            timezone = str(getattr(bot, "timezone", "") or "")
        if not timezone and config is not None:
            timezone = str(config.timezone or "")
        social_source = getattr(bot, "social", None) if bot is not None else None
        if social_source is None and actor is not None:
            actor_bot = getattr(actor, "bot_config", None)
            social_source = getattr(actor_bot, "social", None)
        social = {
            "groupReplyThreshold": int(
                getattr(social_source, "group_reply_threshold", 55)
            ),
            "feedReplyThreshold": int(
                getattr(social_source, "feed_reply_threshold", 60)
            ),
            "turnContinuationDrive": int(
                getattr(social_source, "turn_continuation_drive", 25)
            ),
            "proactiveFeedPostDrive": int(
                getattr(social_source, "proactive_feed_post_drive", 25)
            ),
            "proactiveDmDrive": int(
                getattr(social_source, "proactive_dm_drive", 15)
            ),
        }
        jobs = await self._actor_jobs(actor) if actor is not None else []
        reminders = (
            await self._actor_reminders(actor) if actor is not None else []
        )
        active_skills = base.get("activeSkills")
        if active_skills is None:
            skill_manager = getattr(actor, "skill_manager", None)
            lister = getattr(skill_manager, "list_skills", None)
            if callable(lister):
                try:
                    active_skills = len(list(lister()))
                except Exception:  # noqa: BLE001
                    active_skills = 0
            else:
                active_skills = 0
        resolved_id, account, display = self._identity(bot_id, actor)
        message = (
            f"Bot: {display} ({resolved_id} / {account})\n"
            f"Epoch: {int(epoch_id)} | 累计对话轮次: {int(total_turns or 0)} "
            f"| 水位线: {last_seq}\n"
            f"KV Cache 命中率: {cache_rate:.4f}\n"
            f"当前 LLM: {provider or 'default'} / {model} | "
            f"Triage: {triage_model}\n"
            f"当前时区: {timezone or '系统本地时区'}\n"
            f"社交阈值: 群聊={social['groupReplyThreshold']}, "
            f"广场={social['feedReplyThreshold']}, "
            f"续话={social['turnContinuationDrive']}, "
            f"主动发帖={social['proactiveFeedPostDrive']}, "
            f"主动私聊={social['proactiveDmDrive']}\n"
            f"运行中后台任务: {len(jobs)} | 活跃提醒: {len(reminders)} "
            f"| 活跃技能: {int(active_skills or 0)}"
        )
        return self._receipt(
            ok=True,
            command=command,
            title="Bot 运行状态",
            message=message,
            bot_id=bot_id,
            actor=actor,
            data={
                "botId": resolved_id,
                "accountId": account,
                "displayName": display,
                "epochId": int(epoch_id),
                "totalTurns": int(total_turns or 0),
                "lastProcessedSeq": last_seq,
                "cacheHitRate": cache_rate,
                "llmProvider": provider,
                "llmModel": model,
                "triageModel": triage_model,
                "timezone": timezone,
                "social": social,
                "runningJobs": len(jobs),
                "activeReminders": len(reminders),
                "activeSkills": int(active_skills or 0),
            },
        )

    # ------------------------------------------------------------------
    # /model
    # ------------------------------------------------------------------
    async def _cmd_model(
        self,
        command: str,
        args: list[str],
        bot_id: str | None,
        actor: Any,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        target: str | None = None
        triage_target: str | None = None
        index = 0
        while index < len(args):
            token = args[index]
            if token == "--persist":
                index += 1
                continue
            if token == "--triage":
                if index + 1 >= len(args):
                    return self._receipt(
                        ok=False,
                        command=command,
                        title="模型切换失败",
                        message="--triage 需要一个模型名",
                        bot_id=bot_id,
                        actor=actor,
                    )
                triage_target = args[index + 1]
                index += 2
                continue
            if token.startswith("--triage="):
                triage_target = token.split("=", 1)[1]
                index += 1
                continue
            if token.startswith("-"):
                return self._receipt(
                    ok=False,
                    command=command,
                    title="模型切换失败",
                    message=f"未知参数：{token}",
                    bot_id=bot_id,
                    actor=actor,
                )
            if target is None:
                target = token
                index += 1
            else:
                return self._receipt(
                    ok=False,
                    command=command,
                    title="模型切换失败",
                    message=f"多余的参数：{token}",
                    bot_id=bot_id,
                    actor=actor,
                )
        config = self._manager_config()
        bot = self._find_bot_config(bot_id, actor)
        llm = getattr(actor, "llm_config", None)
        if llm is None and bot is not None:
            try:
                llm = bot.resolved_llm(config) if config else bot.resolved_llm()
            except Exception:  # noqa: BLE001
                llm = LlmConfig()
        if llm is None:
            llm = LlmConfig()
        if target is None and triage_target is None:
            providers: dict[str, Any] = {}
            provider_names: list[str] = []
            if config is not None:
                for name in sorted(config.providers):
                    provider = config.providers[name]
                    provider_names.append(name)
                    providers[name] = {
                        "baseUrl": provider.base_url,
                        "defaultModel": provider.default_model,
                        "apiKeyConfigured": bool(provider.api_key),
                        "apiKeyMasked": mask_api_key(provider.api_key),
                    }
            lines = [
                (
                    f"当前模型: {llm.provider or 'default'}/{llm.model} "
                    f"(Triage: {llm.triage_model})"
                )
            ]
            if provider_names:
                details = []
                for name in provider_names:
                    info = providers[name]
                    details.append(
                        f"{name}({info['defaultModel'] or '未设默认模型'})"
                    )
                lines.append("可用提供商: " + ", ".join(details))
            else:
                lines.append("可用提供商: （未配置提供商池）")
            lines.append(
                "用法: /model default | /model <model> | "
                "/model <provider>/<model> [--triage <model>]"
            )
            return self._receipt(
                ok=True,
                command=command,
                title="当前模型",
                message="\n".join(lines),
                bot_id=bot_id,
                actor=actor,
                data={
                    "provider": str(llm.provider or ""),
                    "model": llm.model,
                    "triageModel": llm.triage_model,
                    "providers": providers,
                    "availableProviders": provider_names,
                },
            )
        if context.get("user_role") != "admin":
            return self._receipt(
                ok=False,
                command=command,
                title="无权限",
                message="仅管理员可切换模型",
                bot_id=bot_id,
                actor=actor,
            )
        payload: dict[str, Any]
        if target is not None and target.lower() == "default":
            if triage_target:
                payload = {
                    "useCustomLlm": True,
                    "llmOverride": {"triage_model": triage_target},
                }
            else:
                payload = {"useCustomLlm": False}
        else:
            override: dict[str, Any] = {}
            if target is not None:
                if "/" in target:
                    provider_name, model_name = target.split("/", 1)
                    provider_name = provider_name.strip()
                    model_name = model_name.strip()
                    if not provider_name or not model_name:
                        return self._receipt(
                            ok=False,
                            command=command,
                            title="模型切换失败",
                            message="模型格式应为 <provider>/<model>",
                            bot_id=bot_id,
                            actor=actor,
                        )
                    if (
                        config is not None
                        and config.providers
                        and provider_name not in config.providers
                    ):
                        return self._receipt(
                            ok=False,
                            command=command,
                            title="模型切换失败",
                            message=f"未知提供商：{provider_name}",
                            bot_id=bot_id,
                            actor=actor,
                        )
                    override["provider"] = provider_name
                    override["model"] = model_name
                else:
                    override["model"] = target.strip()
            if triage_target:
                override["triage_model"] = triage_target
            payload = {"useCustomLlm": True, "llmOverride": override}
        real_bot_id = str(
            getattr(bot, "id", None)
            or getattr(actor, "bot_id", None)
            or bot_id
            or ""
        )
        manager = self.manager
        if manager is not None and hasattr(manager, "config"):
            await update_bot_runtime_config(manager, real_bot_id, payload)
        elif config is not None and bot is not None:
            fake_actors: dict[str, Any] = {}
            if actor is not None:
                fake_actors[real_bot_id] = actor
            fake_manager = SimpleNamespace(
                config=config,
                actors=fake_actors,
                llm_clients={},
                llm_factory=None,
            )
            await update_bot_runtime_config(
                fake_manager, real_bot_id, payload
            )
        elif bot is not None:
            if payload.get("useCustomLlm") is False:
                bot.llm = {}
                bot.use_custom_llm = False
            else:
                merged = dict(bot.llm or {})
                merged.update(payload.get("llmOverride") or {})
                bot.llm = merged
                bot.use_custom_llm = True
            if actor is not None:
                try:
                    actor.llm_config = (
                        bot.resolved_llm(config)
                        if config
                        else bot.resolved_llm()
                    )
                except Exception:  # noqa: BLE001, S110
                    pass
        updated_bot = self._find_bot_config(bot_id, actor)
        updated_llm = getattr(actor, "llm_config", None)
        if updated_llm is None and updated_bot is not None:
            try:
                updated_llm = (
                    updated_bot.resolved_llm(config)
                    if config
                    else updated_bot.resolved_llm()
                )
            except Exception:  # noqa: BLE001
                updated_llm = llm
        if updated_llm is None:
            updated_llm = llm
        message = (
            f"模型已切换：{updated_llm.provider or 'default'}/"
            f"{updated_llm.model}（Triage: {updated_llm.triage_model}）"
        )
        return self._receipt(
            ok=True,
            command=command,
            title="模型已切换",
            message=message,
            bot_id=bot_id,
            actor=actor,
            data={
                "provider": str(updated_llm.provider or ""),
                "model": updated_llm.model,
                "triageModel": updated_llm.triage_model,
            },
        )

    # ------------------------------------------------------------------
    # /compact
    # ------------------------------------------------------------------
    async def _actor_command(
        self, actor: Any, name: str, args: dict[str, Any] | None = None
    ) -> Any:
        if actor is None:
            return None
        executor = getattr(actor, "execute_command", None)
        if callable(executor):
            try:
                try:
                    result = executor(name, args or {})
                except TypeError:
                    result = executor(name)
                return await _maybe_await(result)
            except Exception:  # noqa: BLE001 - fallback below
                return None
        return None

    async def _cmd_compact(
        self,
        command: str,
        bot_id: str | None,
        actor: Any,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        if context.get("user_role") != "admin":
            return self._receipt(
                ok=False,
                command=command,
                title="无权限",
                message="仅管理员可执行 /compact",
                bot_id=bot_id,
                actor=actor,
            )
        if actor is None:
            return self._receipt(
                ok=False,
                command=command,
                title="压缩失败",
                message="当前 Bot 未在线",
                bot_id=bot_id,
                actor=actor,
            )
        store = getattr(actor, "store", None)
        before_epoch = 0
        if store is not None and hasattr(store, "get_current_epoch"):
            try:
                epoch = store.get_current_epoch()
                if epoch is not None:
                    before_epoch = int(epoch.get("epoch_id", 0))
            except Exception:  # noqa: BLE001
                before_epoch = 0
        result = await self._actor_command(actor, "compact", {})
        if not isinstance(result, Mapping):
            compressor = getattr(actor, "compressor", None)
            compactor = getattr(compressor, "maybe_compact", None)
            if callable(compactor):
                try:
                    compacted = await compactor(
                        store,
                        getattr(actor, "workspace", None),
                        getattr(actor, "skill_manager", None),
                        getattr(actor, "llm_client", None),
                        getattr(actor, "llm_config", LlmConfig()),
                        force=True,
                    )
                    result = {
                        "ok": True,
                        "compacted": bool(compacted),
                    }
                except Exception as exc:  # noqa: BLE001
                    result = {"ok": False, "message": str(exc)}
            else:
                result = {"ok": True, "compacted": False}
        after_epoch = before_epoch
        if store is not None and hasattr(store, "get_current_epoch"):
            try:
                epoch = store.get_current_epoch()
                if epoch is not None:
                    after_epoch = int(epoch.get("epoch_id", 0))
            except Exception:  # noqa: BLE001, S110
                pass
        compacted = bool(
            result.get("compacted", after_epoch != before_epoch)
        )
        ok = bool(result.get("ok", True))
        return self._receipt(
            ok=ok,
            command=command,
            title="压缩完成" if ok else "压缩失败",
            message=(
                "上下文压缩完成，已开启新 Epoch。"
                if compacted
                else "当前上下文无需压缩。"
            )
            if ok
            else str(result.get("message") or "上下文压缩失败"),
            bot_id=bot_id,
            actor=actor,
            data={
                "compacted": compacted,
                "beforeEpoch": before_epoch,
                "afterEpoch": after_epoch,
            },
        )

    # ------------------------------------------------------------------
    # /skills
    # ------------------------------------------------------------------
    async def _cmd_skills(
        self,
        command: str,
        args: list[str],
        bot_id: str | None,
        actor: Any,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        sub = args[0].lower() if args else "list"
        if sub in {"list", "ls"}:
            result = await self._actor_command(actor, "skills_list", {})
            skills: Any = None
            if isinstance(result, Mapping):
                skills = result.get("skills")
            if not isinstance(skills, list):
                manager = getattr(actor, "skill_manager", None)
                lister = getattr(manager, "list_skills", None)
                if callable(lister):
                    skills = lister()
            skills = list(skills or [])
            if not skills:
                message = "（当前暂无活跃技能）"
            else:
                lines = []
                for item in skills:
                    if not isinstance(item, Mapping):
                        continue
                    slug = str(item.get("slug") or item.get("name") or "")
                    version = item.get("version", 1)
                    summary = str(item.get("summary") or "")
                    lines.append(f"- {slug} (v{version}): {summary}")
                message = "\n".join(lines) if lines else "（当前暂无活跃技能）"
            return self._receipt(
                ok=True,
                command=command,
                title="活跃技能",
                message=message,
                bot_id=bot_id,
                actor=actor,
                data={"skills": skills},
            )
        if sub == "audit":
            result = await self._actor_command(actor, "skills_audit", {})
            report: Any = result
            if isinstance(result, Mapping) and "report" in result:
                report = result.get("report")
            if result is None:
                manager = getattr(actor, "skill_manager", None)
                auditor = getattr(manager, "audit_skills", None)
                if callable(auditor):
                    report = auditor()
            if report is None:
                report = {}
            return self._receipt(
                ok=True,
                command=command,
                title="技能库巡检",
                message=json.dumps(report, ensure_ascii=False, default=str),
                bot_id=bot_id,
                actor=actor,
                data={"report": report},
            )
        if sub == "show":
            slug = args[1] if len(args) > 1 else ""
            result = await self._actor_command(
                actor, "skills_show", {"slug": slug}
            )
            if result is None:
                manager = getattr(actor, "skill_manager", None)
                reader = getattr(manager, "read_skill", None)
                content = reader(slug) if callable(reader) else None
                result = (
                    {"ok": True, "slug": slug, "content": content}
                    if content is not None
                    else {"ok": False, "message": "技能不存在"}
                )
            if not isinstance(result, Mapping):
                result = {"ok": False, "message": "技能不存在"}
            ok = bool(result.get("ok", True))
            return self._receipt(
                ok=ok,
                command=command,
                title="技能详情" if ok else "技能不存在",
                message=str(result.get("content") or result.get("message") or ""),
                bot_id=bot_id,
                actor=actor,
                data=dict(result),
            )
        if sub == "archive":
            if context.get("user_role") != "admin":
                return self._receipt(
                    ok=False,
                    command=command,
                    title="无权限",
                    message="仅管理员可归档技能",
                    bot_id=bot_id,
                    actor=actor,
                )
            slug = args[1] if len(args) > 1 else ""
            reason = " ".join(args[2:]) if len(args) > 2 else ""
            result = await self._actor_command(
                actor, "skills_archive", {"slug": slug, "reason": reason}
            )
            if not isinstance(result, Mapping):
                result = {"ok": False, "message": "归档失败"}
            ok = bool(result.get("ok", True))
            return self._receipt(
                ok=ok,
                command=command,
                title="技能已归档" if ok else "归档失败",
                message=json.dumps(result, ensure_ascii=False, default=str),
                bot_id=bot_id,
                actor=actor,
                data=dict(result),
            )
        return self._receipt(
            ok=False,
            command=command,
            title="参数错误",
            message="用法：/skills [list|show <slug>|audit|archive <slug>]",
            bot_id=bot_id,
            actor=actor,
        )

    # ------------------------------------------------------------------
    # /jobs
    # ------------------------------------------------------------------
    async def _cmd_jobs(
        self,
        command: str,
        args: list[str],
        bot_id: str | None,
        actor: Any,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        manager = getattr(actor, "job_manager", None) if actor else None
        if manager is None:
            return self._receipt(
                ok=True,
                command=command,
                title="后台任务",
                message="当前暂无运行中后台任务",
                bot_id=bot_id,
                actor=actor,
                data={"jobs": []},
            )
        if args and args[0].lower() in {"cancel", "stop"}:
            if len(args) < 2 or not args[1].strip():
                return self._receipt(
                    ok=False,
                    command=command,
                    title="取消任务失败",
                    message="用法：/jobs cancel <job_id>",
                    bot_id=bot_id,
                    actor=actor,
                )
            job_id = args[1].strip()
            jobs = await self._actor_jobs(actor, include_finished=True)
            job = next(
                (
                    item
                    for item in jobs
                    if str(
                        item.get("job_id")
                        or item.get("jobId")
                        or item.get("id")
                        or ""
                    )
                    == job_id
                ),
                None,
            )
            if job is None and jobs:
                return self._receipt(
                    ok=False,
                    command=command,
                    title="取消任务失败",
                    message=f"未找到后台任务：{job_id}",
                    bot_id=bot_id,
                    actor=actor,
                )
            user_role = context.get("user_role", "user")
            if user_role != "admin":
                owner = None
                if job is not None:
                    owner = (
                        job.get("user_id")
                        or job.get("userId")
                        or job.get("owner_user_id")
                        or job.get("ownerUserId")
                        or job.get("owner_id")
                        or job.get("ownerId")
                        or job.get("initiator_id")
                        or job.get("initiatorId")
                        or job.get("initiator_user_id")
                        or job.get("initiatorUserId")
                        or job.get("created_by")
                        or job.get("createdBy")
                        or job.get("owner")
                        or job.get("user")
                    )
                if not owner or str(owner) != context.get("user_id"):
                    return self._receipt(
                        ok=False,
                        command=command,
                        title="无权限",
                        message="仅管理员或任务发起者可以取消后台任务",
                        bot_id=bot_id,
                        actor=actor,
                    )
            canceller = getattr(manager, "cancel_job", None)
            if not callable(canceller):
                canceller = getattr(manager, "cancel", None)
            if not callable(canceller):
                return self._receipt(
                    ok=False,
                    command=command,
                    title="取消任务失败",
                    message="当前任务管理器不支持取消任务",
                    bot_id=bot_id,
                    actor=actor,
                )
            try:
                try:
                    result = canceller(
                        job_id, reason="用户通过斜杠指令取消"
                    )
                except TypeError:
                    result = canceller(job_id)
                result = await _maybe_await(result)
            except Exception as exc:  # noqa: BLE001
                return self._receipt(
                    ok=False,
                    command=command,
                    title="取消任务失败",
                    message=str(exc),
                    bot_id=bot_id,
                    actor=actor,
                )
            if isinstance(result, Mapping) and result.get("ok") is False:
                return self._receipt(
                    ok=False,
                    command=command,
                    title="取消任务失败",
                    message=str(
                        result.get("message") or "取消后台任务失败"
                    ),
                    bot_id=bot_id,
                    actor=actor,
                    data=dict(result),
                )
            return self._receipt(
                ok=True,
                command=command,
                title="后台任务已取消",
                message=f"已取消后台任务：{job_id}",
                bot_id=bot_id,
                actor=actor,
                data={"jobId": job_id},
            )
        jobs = await self._actor_jobs(actor, include_finished=False)
        if not jobs:
            message = "当前暂无运行中后台任务"
        else:
            lines = []
            for job in jobs:
                job_id = (
                    job.get("job_id")
                    or job.get("jobId")
                    or job.get("id")
                    or ""
                )
                title = job.get("title") or job.get("name") or ""
                status = job.get("status", "running")
                elapsed = job.get("elapsed")
                if elapsed is None:
                    elapsed = job.get("elapsed_seconds", job.get("elapsedSeconds"))
                if isinstance(elapsed, (int, float)):
                    elapsed_text = f"{int(elapsed)}s"
                elif elapsed is None:
                    elapsed_text = ""
                else:
                    elapsed_text = str(elapsed)
                tail = str(
                    job.get("tail")
                    or job.get("output_tail")
                    or job.get("outputTail")
                    or ""
                )
                lines.append(
                    f"- {job_id} | {status} | {title} | "
                    f"elapsed={elapsed_text} | tail={tail[:200]}"
                )
            message = "\n".join(lines)
        return self._receipt(
            ok=True,
            command=command,
            title="后台任务",
            message=message,
            bot_id=bot_id,
            actor=actor,
            data={"jobs": jobs},
        )

    # ------------------------------------------------------------------
    # /reminders
    # ------------------------------------------------------------------
    async def _cmd_reminders(
        self,
        command: str,
        args: list[str],
        bot_id: str | None,
        actor: Any,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        scheduler = (
            getattr(actor, "reminder_scheduler", None) if actor else None
        )
        if scheduler is None:
            return self._receipt(
                ok=True,
                command=command,
                title="定时提醒",
                message="当前暂无活跃提醒",
                bot_id=bot_id,
                actor=actor,
                data={"reminders": []},
            )
        if args and args[0].lower() in {"cancel", "stop"}:
            if len(args) < 2 or not args[1].strip():
                return self._receipt(
                    ok=False,
                    command=command,
                    title="取消提醒失败",
                    message="用法：/reminders cancel <id>",
                    bot_id=bot_id,
                    actor=actor,
                )
            reminder_id = args[1].strip()
            reminder = await self._find_reminder_for_cancel(
                actor, scheduler, reminder_id
            )
            user_role = str(
                context.get("user_role") or "user"
            ).strip().lower()
            conv_id = str(context.get("conv_id") or "").strip()
            conv_type = str(
                context.get("conversation_type") or ""
            ).strip().lower()
            if user_role != "admin":
                reminder_channel_id = ""
                if isinstance(reminder, Mapping):
                    reminder_channel_id = str(
                        reminder.get("channel_id")
                        or reminder.get("channelId")
                        or ""
                    ).strip()
                allowed = (
                    conv_type == "direct"
                    and bool(conv_id)
                    and reminder_channel_id == conv_id
                )
                if not allowed:
                    return self._receipt(
                        ok=False,
                        command=command,
                        title="无权限",
                        message="仅管理员或私聊本人可取消该提醒",
                        bot_id=bot_id,
                        actor=actor,
                    )
            canceller = getattr(scheduler, "cancel_reminder", None)
            if not callable(canceller):
                canceller = getattr(scheduler, "cancel", None)
            if not callable(canceller):
                return self._receipt(
                    ok=False,
                    command=command,
                    title="取消提醒失败",
                    message="当前提醒调度器不支持取消提醒",
                    bot_id=bot_id,
                    actor=actor,
                )
            try:
                result = canceller(reminder_id)
                result = await _maybe_await(result)
            except Exception as exc:  # noqa: BLE001
                return self._receipt(
                    ok=False,
                    command=command,
                    title="取消提醒失败",
                    message=str(exc),
                    bot_id=bot_id,
                    actor=actor,
                )
            if isinstance(result, Mapping) and result.get("ok") is False:
                return self._receipt(
                    ok=False,
                    command=command,
                    title="取消提醒失败",
                    message=str(result.get("message") or "取消提醒失败"),
                    bot_id=bot_id,
                    actor=actor,
                    data=dict(result),
                )
            return self._receipt(
                ok=True,
                command=command,
                title="提醒已取消",
                message=f"已取消提醒：{reminder_id}",
                bot_id=bot_id,
                actor=actor,
                data={"reminderId": reminder_id},
            )
        reminders = await self._actor_reminders(
            actor, include_inactive=False
        )
        if not reminders:
            message = "当前暂无活跃提醒"
        else:
            lines = []
            for item in reminders:
                reminder_id = (
                    item.get("id")
                    or item.get("reminder_id")
                    or item.get("reminderId")
                    or ""
                )
                content = item.get("content") or item.get("text") or ""
                next_run = item.get("next_run_at") or item.get("nextRunAt")
                lines.append(
                    f"- {reminder_id} | {content} | next={next_run}"
                )
            message = "\n".join(lines)
        return self._receipt(
            ok=True,
            command=command,
            title="定时提醒",
            message=message,
            bot_id=bot_id,
            actor=actor,
            data={"reminders": reminders},
        )

    # ------------------------------------------------------------------
    # Dynamic skill slash commands
    # ------------------------------------------------------------------
    def _skill_slash_descriptors(self, actor: Any) -> list[dict[str, Any]]:
        if actor is None:
            return []
        skill_manager = getattr(actor, "skill_manager", None)
        if skill_manager is None:
            return []
        lister = getattr(skill_manager, "list_slash_commands", None)
        if not callable(lister):
            return []
        try:
            entries = lister()
        except Exception:  # noqa: BLE001
            return []
        return (
            [dict(item) for item in entries if isinstance(item, Mapping)]
            if isinstance(entries, list)
            else []
        )

    def _skill_slug_for_command(
        self, actor: Any, command_name: str
    ) -> str | None:
        wanted = str(command_name or "").strip().lower()
        if not wanted:
            return None
        for descriptor in self._skill_slash_descriptors(actor):
            if (
                str(descriptor.get("command") or "").lower()
                == wanted
            ):
                slug = str(descriptor.get("skillSlug") or "").strip()
                if slug:
                    return slug
        return None

    async def _cmd_skill_command(
        self,
        command: str,
        slug: str,
        args: list[str],
        bot_id: str | None,
        actor: Any,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        clean_slug = str(slug or "").strip().lower()
        if not clean_slug:
            return self._receipt(
                ok=False,
                command=command,
                title="技能不存在",
                message="请使用 /skill:<slug> 指定要执行的技能",
                bot_id=bot_id,
                actor=actor,
                data={"error": "skill_not_found", "skillSlug": ""},
            )
        skill_manager = (
            getattr(actor, "skill_manager", None)
            if actor is not None
            else None
        )
        if skill_manager is None:
            return self._receipt(
                ok=False,
                command=command,
                title="技能不可用",
                message="当前 Bot 没有可用的技能管理器",
                bot_id=bot_id,
                actor=actor,
                data={"error": "skill_manager_unavailable"},
            )
        content = skill_manager.read_skill(clean_slug)
        if content is None:
            return self._receipt(
                ok=False,
                command=command,
                title="技能不存在",
                message=f"技能不存在或未激活：{clean_slug}",
                bot_id=bot_id,
                actor=actor,
                data={
                    "error": "skill_not_found",
                    "skillSlug": clean_slug,
                },
            )
        descriptors = self._skill_slash_descriptors(actor)
        descriptor = next(
            (
                item
                for item in descriptors
                if str(item.get("skillSlug") or "")
                == clean_slug
            ),
            None,
        )
        command_name = (
            str(descriptor.get("command") or "")
            if descriptor is not None
            else f"/skill:{clean_slug}"
        )
        skill_title = (
            str(descriptor.get("title") or clean_slug)
            if descriptor is not None
            else clean_slug
        )
        extra = " ".join(str(item) for item in args).strip()
        skill_prompt = (
            "[SKILL TRIGGER]\n"
            f"请严格按照技能「{skill_title}」的指引完成用户请求。\n\n"
            f"{content}\n\n"
            f"用户补充说明：{extra or '（无补充说明）'}"
        )
        triggered = False
        execution: Any = None
        execution_error: str | None = None
        hook = (
            getattr(actor, "run_skill_command", None)
            if actor is not None
            else None
        )
        if callable(hook):
            try:
                hook_result: Any = None
                try:
                    hook_result = hook(
                        slug=clean_slug,
                        content=content,
                        instructions=extra,
                        command=command,
                        context=context,
                    )
                except TypeError:
                    try:
                        hook_result = hook(
                            slug=clean_slug,
                            content=content,
                            instructions=extra,
                            command=command,
                        )
                    except TypeError:
                        try:
                            hook_result = hook(
                                clean_slug, content, extra
                            )
                        except TypeError:
                            try:
                                hook_result = hook(
                                    clean_slug, content
                                )
                            except TypeError:
                                try:
                                    hook_result = hook(skill_prompt)
                                except TypeError:
                                    hook_result = hook(
                                        clean_slug, extra
                                    )
                if inspect.isawaitable(hook_result):
                    hook_result = await hook_result
                triggered = True
                execution = hook_result
            except Exception as exc:  # noqa: BLE001
                execution_error = str(exc)
        store = getattr(actor, "store", None) if actor is not None else None
        if store is not None:
            try:
                store.record_audit(
                    "skill_op",
                    detail={
                        "operation": "slash_skill",
                        "slug": clean_slug,
                        "command": command,
                        "args": extra[:200],
                        "triggered": triggered,
                    },
                )
            except Exception:  # noqa: BLE001, S110
                pass
        execution_ok = True
        if isinstance(execution, Mapping) and execution.get("ok") is False:
            execution_ok = False
        reply_text = ""
        woken = False
        if isinstance(execution, Mapping):
            woken = bool(execution.get("woken"))
            reply_text = str(
                execution.get("reply")
                or execution.get("summary")
                or execution.get("message")
                or ""
            ).strip()
        elif isinstance(execution, str):
            reply_text = execution.strip()
        bot_name = str(
            getattr(actor, "display_name", None)
            or getattr(
                getattr(actor, "bot_config", None),
                "display_name",
                None,
            )
            or bot_id
            or "Bot"
        ).strip() or "Bot"
        if not execution_ok:
            message = (
                reply_text
                or f"技能「{skill_title}」执行失败"
            )
        elif woken:
            message = (
                f"已唤醒 {bot_name} 按技能「{skill_title}」执行，"
                "请稍候查看回复"
            )
        elif reply_text:
            message = (
                f"已执行技能「{skill_title}」：{reply_text[:500]}"
            )
        elif triggered:
            message = f"已按技能「{skill_title}」执行"
            if extra:
                message += f"：{extra}"
        else:
            message = f"已读取技能「{skill_title}」"
            if extra:
                message += f"，已附上补充说明：{extra}"
        data: dict[str, Any] = {
            "skillSlug": clean_slug,
            "skillTitle": skill_title,
            "command": command_name,
            "args": extra,
            "content": content,
            "skillContent": content,
            "prompt": skill_prompt,
            "triggered": triggered,
            "woken": woken,
        }
        if isinstance(execution, Mapping):
            data["result"] = dict(execution)
        if execution_error:
            data["executionError"] = execution_error
        return self._receipt(
            ok=execution_ok,
            command=command,
            title=(
                "技能指令已执行"
                if execution_ok
                else "技能指令执行失败"
            ),
            message=message,
            bot_id=bot_id,
            actor=actor,
            data=data,
        )

    # ------------------------------------------------------------------
    # /curate
    # ------------------------------------------------------------------
    async def _cmd_curate(
        self,
        command: str,
        args: list[str],
        bot_id: str | None,
        actor: Any,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        date_arg: str | None = None
        for token in args:
            if not token.startswith("-"):
                date_arg = token
                break
        curator = getattr(actor, "memory_curator", None)
        if curator is None:
            from .memory_curator import MemoryCurator

            bot = self._find_bot_config(bot_id, actor)
            curator = MemoryCurator(
                actor=actor,
                store=getattr(actor, "store", None),
                workspace=getattr(actor, "workspace", None),
                bot_config=bot,
                runtime_config=self._manager_config(),
                llm_client=getattr(actor, "llm_client", None),
            )
        try:
            result = await curator.curate_date(
                date=date_arg, force=True
            )
        except Exception as exc:  # noqa: BLE001 - receipts never throw
            return self._receipt(
                ok=False,
                command=command,
                title="记忆整理失败",
                message=f"记忆整理失败：{exc}",
                bot_id=bot_id,
                actor=actor,
                data={"error": str(exc)},
            )
        status = str(result.get("status") or "")
        date_text = str(result.get("date") or date_arg or "")
        if status == "curated":
            message = (
                f"已完成 {date_text} 记忆整理："
                f"日记 {result.get('diaryBullets', 0)} 条、"
                f"长期记忆 {result.get('memoryAdditions', 0)} 条、"
                f"用户画像 {result.get('userProfileUpdates', 0)} 条"
            )
        elif status == "skipped_quiet_day":
            message = (
                f"{date_text} 有效对话不足 2 条，已跳过记忆整理（未调用 LLM）"
            )
        elif status == "skipped_already_curated":
            message = f"{date_text} 今日已整理过（幂等跳过）"
        else:
            message = f"记忆整理：{status or '完成'}（{date_text}）"
        return self._receipt(
            ok=bool(result.get("ok", True)),
            command=command,
            title=(
                "记忆整理完成"
                if bool(result.get("ok", True))
                else "记忆整理失败"
            ),
            message=message,
            bot_id=bot_id,
            actor=actor,
            data=dict(result),
        )

    # ------------------------------------------------------------------
    # /reset (four safety rails)
    # ------------------------------------------------------------------
    def _new_reset_token(self) -> str:
        for _ in range(100):
            token = "".join(
                secrets.choice(_CONFIRM_ALPHABET) for _ in range(6)
            )
            if token not in self._reset_tokens:
                return token
        return secrets.token_hex(3).upper()

    def _prune_reset_tokens(self, now: float) -> None:
        expired = [
            token
            for token, record in self._reset_tokens.items()
            if now >= float(record.get("expires_at", 0))
        ]
        for token in expired:
            self._reset_tokens.pop(token, None)

    async def _cancel_actor_jobs_for_reset(self, actor: Any) -> int:
        if actor is None:
            return 0
        manager = getattr(actor, "job_manager", None)
        if manager is None:
            return 0
        jobs = await self._actor_jobs(actor, include_finished=False)
        cancelled = 0
        canceller = getattr(manager, "cancel_job", None)
        if not callable(canceller):
            canceller = getattr(manager, "cancel", None)
        for job in jobs:
            job_id = (
                job.get("job_id")
                or job.get("jobId")
                or job.get("id")
                or ""
            )
            if not job_id or not callable(canceller):
                continue
            try:
                try:
                    await _maybe_await(
                        canceller(
                            str(job_id),
                            reason="admin_slash_reset",
                        )
                    )
                except TypeError:
                    await _maybe_await(canceller(str(job_id)))
                cancelled += 1
            except Exception:  # noqa: BLE001, S112 - best effort before reset
                continue
        if not jobs:
            cancel_all = getattr(manager, "cancel_all", None)
            if callable(cancel_all):
                try:
                    result = await _maybe_await(
                        cancel_all(reason="admin_slash_reset")
                    )
                    if isinstance(result, list):
                        cancelled += len(result)
                    elif isinstance(result, int):
                        cancelled += result
                except Exception:  # noqa: BLE001, S110
                    pass
        return cancelled

    async def _cmd_reset(
        self,
        command: str,
        args: list[str],
        bot_id: str | None,
        actor: Any,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        if context.get("user_role") != "admin":
            return self._receipt(
                ok=False,
                command=command,
                title="无权限",
                message="仅管理员可执行 /reset",
                bot_id=bot_id,
                actor=actor,
            )
        now = self._now_ts()
        resolved_id, _account, display = self._identity(bot_id, actor)
        user_id = str(context.get("user_id") or "")
        if not args:
            self._prune_reset_tokens(now)
            token = self._new_reset_token()
            expires_at = now + _RESET_TTL_SECONDS
            for existing_token, record in list(self._reset_tokens.items()):
                if (
                    record.get("bot_id") == resolved_id
                    and record.get("user_id") == user_id
                ):
                    self._reset_tokens.pop(existing_token, None)
            self._reset_tokens[token] = {
                "bot_id": resolved_id,
                "user_id": user_id,
                "expires_at": expires_at,
                "created_at": now,
            }
            confirm_command = f"/reset confirm {token}"
            message = (
                f"⚠️ 高风险操作：{display} 在终端、所有私聊、群聊与动态广场共享同一个单 Session。\n"
                "本次重置仅清空她在所有渠道的对话上下文并开启新 Epoch，"
                "不会改动 SOUL / AGENT / MEMORY / USER / skills 文件。\n"
                f"如确认执行，请在 60 秒内发送：{confirm_command}"
            )
            return self._receipt(
                ok=True,
                command=command,
                title="确认重置会话",
                message=message,
                bot_id=bot_id,
                actor=actor,
                requires_confirmation=True,
                confirm_command=confirm_command,
                confirm_token=token,
                expires_in_seconds=_RESET_TTL_SECONDS,
                data={
                    "expiresInSeconds": _RESET_TTL_SECONDS,
                    "hardResetSupported": False,
                },
            )
        sub = args[0].lower()
        if sub != "confirm":
            return self._receipt(
                ok=False,
                command=command,
                title="不支持的重置方式",
                message=(
                    "不支持硬重置，`/reset` 仅重置对话上下文，"
                    "绝不删除或修改 `SOUL.md`/`AGENT.md`/`MEMORY.md`/"
                    "`USER.md`/`skills/`。"
                ),
                bot_id=bot_id,
                actor=actor,
                data={"hardResetSupported": False},
            )
        if len(args) < 2 or not args[1].strip():
            return self._receipt(
                ok=False,
                command=command,
                title="确认令牌无效",
                message="请提供确认码，例如：/reset confirm ABC123",
                bot_id=bot_id,
                actor=actor,
            )
        token = args[1].strip().upper()
        record = self._reset_tokens.get(token)
        if record is None:
            return self._receipt(
                ok=False,
                command=command,
                title="确认令牌无效",
                message="确认令牌无效或已使用，请重新发送 /reset 获取新令牌",
                bot_id=bot_id,
                actor=actor,
            )
        if now >= float(record.get("expires_at", 0)):
            self._reset_tokens.pop(token, None)
            return self._receipt(
                ok=False,
                command=command,
                title="确认令牌已过期",
                message="确认令牌已过期，请重新发送 /reset 获取新令牌",
                bot_id=bot_id,
                actor=actor,
            )
        if record.get("bot_id") != resolved_id or record.get("user_id") != user_id:
            return self._receipt(
                ok=False,
                command=command,
                title="确认令牌无效",
                message="确认令牌与当前 Bot 或用户不匹配",
                bot_id=bot_id,
                actor=actor,
            )
        if actor is None:
            return self._receipt(
                ok=False,
                command=command,
                title="重置失败",
                message="当前 Bot 未在线，无法执行重置",
                bot_id=bot_id,
                actor=actor,
            )
        store = getattr(actor, "store", None)
        workspace = getattr(actor, "workspace", None)
        if store is None or not hasattr(store, "soft_reset_session"):
            return self._receipt(
                ok=False,
                command=command,
                title="重置失败",
                message="当前会话存储不支持软重置",
                bot_id=bot_id,
                actor=actor,
            )
        self._reset_tokens.pop(token, None)
        turn_lock = getattr(actor, "_turn_lock", None)

        async def _perform_soft_reset() -> tuple[int, dict[str, Any]]:
            cancelled_jobs = await self._cancel_actor_jobs_for_reset(actor)
            zone_a = PromptBuilder.build_zone_a(
                workspace, getattr(actor, "skill_manager", None)
            )
            reset_result = store.soft_reset_session(
                zone_a,
                reason="admin_slash_reset",
                actor_meta={
                    "bot_id": resolved_id,
                    "user_id": user_id,
                    "user_role": context.get("user_role", "admin"),
                    "sender_name": context.get("sender_name", ""),
                    "conv_id": context.get("conv_id"),
                },
            )
            return cancelled_jobs, reset_result

        try:
            if turn_lock is not None and hasattr(turn_lock, "__aenter__"):
                async with turn_lock:
                    cancelled_jobs, reset_result = await _perform_soft_reset()
            else:
                cancelled_jobs, reset_result = await _perform_soft_reset()
        except Exception as exc:  # noqa: BLE001
            return self._receipt(
                ok=False,
                command=command,
                title="重置失败",
                message=str(exc),
                bot_id=bot_id,
                actor=actor,
            )
        try:
            actor.current_turn_context = None
        except Exception:  # noqa: BLE001, S110
            pass
        new_epoch = int(reset_result.get("newEpoch", 0))
        previous_epoch = int(reset_result.get("previousEpoch", 0))
        watermark = int(reset_result.get("clearedEventsWatermark", 0))
        return self._receipt(
            ok=True,
            command=command,
            title="对话上下文已重置",
            message=(
                f"已为 {display} 开启新 Epoch #{new_epoch}，"
                "对话上下文已清空；SOUL / AGENT / MEMORY / USER / skills "
                "文件均未改动。"
            ),
            bot_id=bot_id,
            actor=actor,
            data={
                "previousEpoch": previous_epoch,
                "newEpoch": new_epoch,
                "clearedEventsWatermark": watermark,
                "cancelledJobs": cancelled_jobs,
            },
        )


__all__ = [
    "SlashCommandEngine",
    "build_slash_commands_catalog",
]
