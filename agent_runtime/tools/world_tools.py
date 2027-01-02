"""Default-No world-state tools bound to a bot actor (Stage 2)."""

from __future__ import annotations

import inspect
import json
import re
from collections.abc import Mapping
from typing import Any

from ..channels.base import is_chat_channel
from ..ephemeral_runner import EphemeralContextRunner

_TIER_DEFAULT_TTL = {"transient": 15, "activity": 120, "stable": 240}
_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_USER_ALIASES = {
    "",
    "用户",
    "user",
    "current",
    "我",
    "me",
    "self",
    "主人",
    "owner",
}

_PRIVATE_GENERIC_LOCATIONS = frozenset(
    {
        "家里",
        "家",
        "自己家",
        "住处",
        "自己住处",
        "宿舍",
        "自己宿舍",
        "卧室",
        "自己卧室",
        "房间",
        "自己房间",
        "书桌",
        "床上",
        "浴室",
        "厕所",
        "洗手间",
        "卫生间",
        "公司",
        "办公室",
        "工位",
        "路上",
        "外面",
        "地铁",
        "公交",
        "车上",
        "unknown",
        "未知",
    }
)
_PLACE_PUNCT_RE = re.compile(
    r"[，,。.!！?？、：:；;\"'“”‘’()（）【】\[\]<>《》·—\-_~`]"
)


def _normalize_place_key(value: Any) -> str:
    text = str(value or "").strip().lower()
    text = re.sub(r"\s+", " ", text)
    text = _PLACE_PUNCT_RE.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


def _coerce_decision_bool(value: Any, default: bool = True) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value or "").strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    return default


def _field(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        if name in obj:
            return obj.get(name)
        camel = re.sub(r"_([a-z])", lambda m: m.group(1).upper(), name)
        return obj.get(camel, default)
    if hasattr(obj, name):
        return getattr(obj, name)
    return default


def _clean_text(value: Any) -> str:
    return " ".join(str(value or "").replace("\r", " ").replace("\n", " ").split())


def _with_snake_aliases(fields: dict[str, Any]) -> dict[str, Any]:
    """Keep camelCase canonical keys but also expose snake_case aliases.

    Adapters and test doubles disagree on which spelling they inspect; the
    CatChatAdapter normalizes both into the same wire camelCase body.
    """

    result = dict(fields)
    for key, value in list(fields.items()):
        if not any(ch.isupper() for ch in key):
            continue
        snake = re.sub(
            r"([A-Z])", lambda m: "_" + m.group(1).lower(), key
        )
        result.setdefault(snake, value)
    return result


class WorldTools:
    """Four Default-No world tools with alias resolution and audit logging."""

    def __init__(
        self,
        actor: Any | None = None,
        *,
        workspace: Any | None = None,
        store: Any | None = None,
        bot_config: Any | None = None,
        adapters: dict[str, Any] | None = None,
        get_adapter: Any | None = None,
        runtime_config: Any | None = None,
        chat_tools: Any | None = None,
        clock: Any | None = None,
        ephemeral_runner: Any | None = None,
    ) -> None:
        self.actor = actor
        self._workspace_override = workspace
        self._store_override = store
        self._bot_config_override = bot_config
        self._adapters_override = adapters
        self._get_adapter_cb = get_adapter
        self.runtime_config = runtime_config or getattr(
            actor, "runtime_config", None
        )
        self.chat_tools = chat_tools or getattr(actor, "chat_tools", None)
        self._clock = clock
        self._ephemeral_runner = ephemeral_runner

    # ------------------------------------------------------------------
    # Dependency helpers
    # ------------------------------------------------------------------
    @property
    def store(self) -> Any:
        if self.actor is not None and hasattr(self.actor, "store"):
            return self.actor.store
        return self._store_override

    @property
    def bot_config(self) -> Any:
        if self.actor is not None and hasattr(self.actor, "bot_config"):
            return self.actor.bot_config
        return self._bot_config_override

    @property
    def workspace(self) -> Any:
        if self.actor is not None and hasattr(self.actor, "workspace"):
            return self.actor.workspace
        return self._workspace_override

    def _display_name(self) -> str:
        cfg = self.bot_config
        return str(
            getattr(cfg, "display_name", None)
            or getattr(cfg, "id", None)
            or "Bot"
        )

    def _timezone(self, ctx: Any = None) -> str:
        actor_tz = ""
        if self.actor is not None:
            effective = getattr(self.actor, "effective_timezone", None)
            if callable(effective):
                try:
                    actor_tz = str(effective() or "").strip()
                except Exception:  # noqa: BLE001
                    actor_tz = ""
            if not actor_tz:
                actor_tz = str(
                    getattr(self.actor, "timezone", "") or ""
                ).strip()
        if actor_tz:
            return actor_tz
        if self.runtime_config is not None:
            tz = str(
                getattr(self.runtime_config, "timezone", "") or ""
            ).strip()
            if tz:
                return tz
        social = getattr(ctx, "social_context", None)
        if isinstance(social, Mapping):
            tz = str(social.get("timezone") or "").strip()
            if tz:
                return tz
        return ""

    def _all_adapters(self) -> list[Any]:
        found: list[Any] = []
        seen: set[int] = set()

        def add(adapter: Any) -> None:
            if adapter is not None and id(adapter) not in seen:
                seen.add(id(adapter))
                found.append(adapter)

        if self.actor is not None:
            for adapter in (getattr(self.actor, "adapters", None) or {}).values():
                add(adapter)
        if self._adapters_override:
            for adapter in self._adapters_override.values():
                add(adapter)
        if self._get_adapter_cb is not None:
            for key in ("catchat", "clawchat"):
                try:
                    add(self._get_adapter_cb(key, None))
                except Exception:  # noqa: BLE001, S112
                    continue
        if self.actor is not None and hasattr(self.actor, "get_adapter"):
            try:
                add(self.actor.get_adapter("catchat", None))
            except Exception:  # noqa: BLE001, S110
                pass
        return found

    def _adapter_for(self, channel_type: str, channel_id: str | None) -> Any:
        if self._get_adapter_cb is not None:
            try:
                adapter = self._get_adapter_cb(channel_type, channel_id)
                if adapter is not None:
                    return adapter
            except Exception:  # noqa: BLE001, S110
                pass
        if self.actor is not None and hasattr(self.actor, "get_adapter"):
            try:
                adapter = self.actor.get_adapter(channel_type, channel_id)
                if adapter is not None:
                    return adapter
            except Exception:  # noqa: BLE001, S110
                pass
        adapters = (
            getattr(self.actor, "adapters", None)
            if self.actor is not None
            else self._adapters_override
        ) or {}
        if channel_id and channel_id in adapters:
            return adapters[channel_id]
        if channel_type in adapters:
            return adapters[channel_type]
        if is_chat_channel(channel_type) or str(channel_type).startswith(
            ("catchat", "clawchat")
        ):
            for key in ("catchat", "clawchat"):
                if key in adapters:
                    return adapters[key]
        if channel_type == "feed":
            for key in ("feed", "catchat", "clawchat"):
                if key in adapters:
                    return adapters[key]
        if len(adapters) == 1:
            return next(iter(adapters.values()))
        return None

    @staticmethod
    def _ensure_ctx(ctx: Any, actor: Any = None) -> Any:
        if ctx is not None:
            return ctx
        if actor is not None:
            current = getattr(actor, "current_turn_context", None)
            if current is not None:
                return current
        from ..tool_registry import TurnContext

        return TurnContext(
            channel_type="cli",
            channel_id="terminal",
            channel_label="终端 CLI",
            mandatory_reply=True,
        )

    def _audit(
        self,
        ctx: Any,
        operation: str,
        ok: bool,
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        store = self.store
        if store is None:
            return
        payload: dict[str, Any] = {
            "operation": operation,
            "ok": bool(ok),
            "tool": operation,
        }
        if detail:
            payload.update(detail)
        try:
            store.record_audit(
                "world_op",
                channel_type=getattr(ctx, "channel_type", None),
                channel_id=getattr(ctx, "channel_id", None),
                detail=payload,
            )
        except Exception:  # noqa: BLE001, S110 - audit best effort
            pass

    @staticmethod
    def _is_success(result: Any) -> bool:
        if result is None:
            return False
        if isinstance(result, Mapping):
            if result.get("ok") is False:
                return False
            if "error" in result and result.get("ok") is not True:
                return False
        return True

    def _find_adapter(self, ctx: Any, method_name: str) -> Any:
        preferred = self._adapter_for(
            str(getattr(ctx, "channel_type", "") or ""),
            getattr(ctx, "channel_id", None),
        )
        if preferred is not None and callable(getattr(preferred, method_name, None)):
            return preferred
        for candidate in self._all_adapters():
            if callable(getattr(candidate, method_name, None)):
                return candidate
        return preferred

    async def _invoke_adapter(
        self,
        ctx: Any,
        method_name: str,
        fields: dict[str, Any],
        *,
        positional: tuple[Any, ...] | None = None,
    ) -> Any:
        adapter = self._find_adapter(ctx, method_name)
        method = getattr(adapter, method_name, None) if adapter is not None else None
        if not callable(method):
            return {
                "ok": False,
                "error": "world_state_unsupported",
                "message": "当前渠道不支持世界状态",
            }
        snake_fields = {
            re.sub(r"([A-Z])", lambda m: "_" + m.group(1).lower(), key): value
            for key, value in fields.items()
        }

        def compatible(candidate: dict[str, Any]) -> dict[str, Any]:
            try:
                signature = inspect.signature(method)
            except (TypeError, ValueError):
                return candidate
            params = signature.parameters
            if any(
                param.kind == inspect.Parameter.VAR_KEYWORD
                for param in params.values()
            ):
                return candidate
            accepted = set(params.keys())
            filtered: dict[str, Any] = {}
            for key, value in candidate.items():
                if key in accepted:
                    filtered[key] = value
                    continue
                snake_key = re.sub(
                    r"([A-Z])",
                    lambda m: "_" + m.group(1).lower(),
                    key,
                )
                if snake_key in accepted:
                    filtered[snake_key] = value
            return filtered

        attempts: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
        if positional is not None:
            pos_camel_rest = {
                key: value
                for key, value in fields.items()
                if key not in {"proposalId", "proposal_id", "decision"}
            }
            pos_snake_rest = {
                key: value
                for key, value in snake_fields.items()
                if key not in {"proposal_id", "decision"}
            }
            attempts.append(
                (positional, compatible(pos_camel_rest))
            )
            attempts.append(
                (positional, compatible(pos_snake_rest))
            )
            attempts.append(((), compatible(fields)))
            attempts.append(((), compatible(snake_fields)))
            attempts.append(((compatible(fields),), {}))
            attempts.append(((compatible(snake_fields),), {}))
            attempts.append(((pos_camel_rest,), {}))
            attempts.append(((pos_snake_rest,), {}))
        else:
            attempts.append(((), compatible(fields)))
            attempts.append(((), compatible(snake_fields)))
            attempts.append(((fields,), {}))
            attempts.append(((snake_fields,), {}))
        last_error: TypeError | None = None
        result: Any = None
        for args, kwargs in attempts:
            try:
                result = method(*args, **kwargs)
                if inspect.isawaitable(result):
                    result = await result
                break
            except TypeError as exc:
                last_error = exc
                continue
            except NotImplementedError:
                return {
                    "ok": False,
                    "error": "world_state_unsupported",
                    "message": "当前渠道不支持世界状态",
                }
            except Exception as exc:  # noqa: BLE001
                return {
                    "ok": False,
                    "error": getattr(exc, "code", "world_tool_failed"),
                    "message": str(exc),
                }
        else:
            return {
                "ok": False,
                "error": "world_tool_failed",
                "message": str(last_error or "adapter invocation failed"),
            }
        if result is None:
            return {
                "ok": False,
                "error": "WORLD_STATE_DISABLED",
                "message": "世界状态功能未开启或当前渠道不支持",
            }
        return result

    def _record_success(
        self,
        ctx: Any,
        operation: str,
        result: Any,
        detail: Mapping[str, Any] | None = None,
    ) -> Any:
        ctx_obj = self._ensure_ctx(ctx, self.actor)
        if self._is_success(result):
            try:
                ctx_obj.world_tool_called = True
                if operation == "note_user_presence":
                    ctx_obj.note_user_presence_called = True
            except Exception:  # noqa: BLE001, S110
                pass
            self._audit(ctx_obj, operation, True, detail)
            return result
        self._audit(
            ctx_obj,
            operation,
            False,
            {
                **(dict(detail or {})),
                "error": (
                    result.get("error")
                    if isinstance(result, Mapping)
                    else "world_tool_failed"
                ),
            },
        )
        return result

    # ------------------------------------------------------------------
    # Status label best-effort integration
    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # Target alias resolution
    # ------------------------------------------------------------------
    async def _conversation_members(
        self, adapter: Any, conversation_id: str
    ) -> list[dict[str, Any]]:
        members: list[dict[str, Any]] = []
        if adapter is not None:
            cache = getattr(adapter, "_conversation_members", None)
            if isinstance(cache, Mapping):
                raw = cache.get(conversation_id)
                if isinstance(raw, list):
                    members = [
                        dict(item)
                        for item in raw
                        if isinstance(item, Mapping)
                    ]
        if not members and adapter is not None:
            getter = getattr(adapter, "get_conversations", None)
            conversations: Any = None
            if callable(getter):
                try:
                    result = getter()
                    if inspect.isawaitable(result):
                        result = await result
                    if isinstance(result, Mapping) and isinstance(
                        result.get("conversations"), list
                    ):
                        result = result["conversations"]
                    if isinstance(result, list):
                        conversations = result
                except Exception:  # noqa: BLE001
                    conversations = None
            if not conversations:
                for attr_name in (
                    "conversations",
                    "members_cache",
                    "_members_cache",
                ):
                    attr = getattr(adapter, attr_name, None)
                    if isinstance(attr, Mapping):
                        if conversation_id in attr and isinstance(
                            attr.get(conversation_id), list
                        ):
                            members = [
                                dict(item)
                                for item in attr[conversation_id]
                                if isinstance(item, Mapping)
                            ]
                            if members:
                                return members
                        candidates = list(attr.values())
                    elif isinstance(attr, list):
                        candidates = attr
                    else:
                        continue
                    conversations = candidates
                    break
            if isinstance(conversations, list):
                for conv in conversations:
                    if (
                        isinstance(conv, Mapping)
                        and str(conv.get("id") or "")
                        == str(conversation_id)
                    ):
                        raw_members = conv.get("members")
                        if isinstance(raw_members, list):
                            members = [
                                dict(item)
                                for item in raw_members
                                if isinstance(item, Mapping)
                            ]
                        break
        return members

    @staticmethod
    def _parse_member(member: Mapping[str, Any]) -> dict[str, Any] | None:
        profile = member.get("profile")
        profile_map = profile if isinstance(profile, Mapping) else member
        actor_type = str(
            member.get("type")
            or member.get("memberType")
            or member.get("member_type")
            or member.get("actorType")
            or profile_map.get("type")
            or ""
        ).strip().lower()
        if actor_type not in {"user", "bot"}:
            if (
                profile_map.get("accountId")
                or profile_map.get("account_id")
                or member.get("member_type") == "bot"
            ):
                actor_type = "bot"
            else:
                actor_type = "user"
        actor_id = str(
            profile_map.get("id")
            or member.get("memberId")
            or member.get("member_id")
            or member.get("actorId")
            or profile_map.get("accountId")
            or profile_map.get("account_id")
            or ""
        ).strip()
        if not actor_id:
            return None
        names: list[str] = []
        for source in (profile_map, member):
            for key in (
                "displayName",
                "display_name",
                "name",
                "username",
                "accountId",
                "account_id",
                "id",
            ):
                value = source.get(key)
                if isinstance(value, str) and value.strip():
                    names.append(value.strip().lstrip("@").lower())
        return {
            "actorType": actor_type,
            "actorId": actor_id,
            "accountId": str(
                profile_map.get("accountId")
                or profile_map.get("account_id")
                or ""
            ).strip(),
            "names": names,
        }

    def _resolve_member_target(
        self,
        members: list[dict[str, Any]],
        raw_target: Any,
    ) -> dict[str, Any]:
        if isinstance(raw_target, Mapping):
            actor_type = str(
                raw_target.get("actorType")
                or raw_target.get("actor_type")
                or raw_target.get("type")
                or ""
            ).strip().lower()
            actor_id = str(
                raw_target.get("actorId")
                or raw_target.get("actor_id")
                or raw_target.get("id")
                or ""
            ).strip()
            if actor_type in {"user", "bot"} and actor_id:
                if actor_id.lower() in _USER_ALIASES and actor_type == "user":
                    return self._resolve_user_alias(members)
                return {"actorType": actor_type, "actorId": actor_id}
            if not actor_id:
                actor_id = str(
                    raw_target.get("name")
                    or raw_target.get("alias")
                    or ""
                ).strip()
        else:
            actor_id = str(raw_target or "").strip()
            actor_type = ""
        if not actor_id:
            return {"actorType": "bot", "actorId": ""}
        text = actor_id.lstrip("@").strip()
        lowered = text.lower()
        if lowered.startswith("user:"):
            inner = text[5:].strip()
            if inner.lower() in _USER_ALIASES:
                return self._resolve_user_alias(members)
            return {"actorType": "user", "actorId": inner}
        if lowered.startswith("bot:"):
            return {"actorType": "bot", "actorId": text[4:].strip()}
        if actor_type not in {"user", "bot"} and lowered in _USER_ALIASES:
            return self._resolve_user_alias(members)
        for member in members:
            if lowered in member["names"]:
                return {
                    "actorType": member["actorType"],
                    "actorId": member["actorId"],
                }
        if _UUID_RE.fullmatch(text):
            return {"actorType": actor_type or "bot", "actorId": text}
        return {"actorType": actor_type or "bot", "actorId": text}

    @staticmethod
    def _resolve_user_alias(
        members: list[dict[str, Any]]
    ) -> dict[str, Any]:
        humans = [
            member for member in members if member["actorType"] == "user"
        ]
        if humans:
            return {
                "actorType": "user",
                "actorId": humans[0]["actorId"],
            }
        return {"actorType": "user", "actorId": "current"}

    async def _resolve_targets(
        self, ctx: Any, targets: Any
    ) -> list[dict[str, Any]]:
        if targets is None:
            raw_list: list[Any] = []
        elif isinstance(targets, str):
            raw_list = [targets]
        elif isinstance(targets, (list, tuple, set)):
            raw_list = list(targets)
        else:
            raw_list = [targets]
        adapter = self._find_adapter(ctx, "propose_activity")
        conv_id = str(getattr(ctx, "channel_id", "") or "")
        members_raw = await self._conversation_members(adapter, conv_id)
        if not members_raw:
            social = getattr(ctx, "social_context", None)
            if isinstance(social, Mapping):
                for key in (
                    "members",
                    "conversation_members",
                    "group_members",
                    "channel_members",
                ):
                    candidate = social.get(key)
                    if isinstance(candidate, list):
                        members_raw = [
                            dict(item)
                            for item in candidate
                            if isinstance(item, Mapping)
                        ]
                        if members_raw:
                            break
        if not members_raw:
            events = getattr(ctx, "batch_events", None)
            if isinstance(events, list):
                for event in reversed(events):
                    meta = (
                        event.get("meta")
                        if isinstance(event, Mapping)
                        else getattr(event, "meta", None)
                    )
                    if isinstance(meta, Mapping):
                        conv = meta.get("conversation")
                        candidate = meta.get("members")
                        if isinstance(conv, Mapping):
                            candidate = conv.get("members") or candidate
                        if isinstance(candidate, list):
                            members_raw = [
                                dict(item)
                                for item in candidate
                                if isinstance(item, Mapping)
                            ]
                            if members_raw:
                                break
        members = [
            parsed
            for parsed in (
                self._parse_member(member) for member in members_raw
            )
            if parsed is not None
        ]
        resolved: list[dict[str, Any]] = []
        for item in raw_list:
            target = self._resolve_member_target(members, item)
            if target["actorId"] and target not in resolved:
                resolved.append(target)
        return resolved

    # ------------------------------------------------------------------
    # 4-layer place reuse resolver (Stage 1B)
    # ------------------------------------------------------------------
    @staticmethod
    def _clean_location_text(value: Any) -> str:
        return re.sub(r"\s+", " ", str(value or "").strip())[:80]

    @staticmethod
    def _recent_place_excerpts(ctx: Any, limit: int = 3) -> list[str]:
        events = getattr(ctx, "batch_events", None)
        if not isinstance(events, list):
            return []
        excerpts: list[str] = []
        for event in events:
            if isinstance(event, Mapping):
                raw = (
                    event.get("content")
                    or event.get("text")
                    or ""
                )
                sender_type = str(
                    event.get("sender_type")
                    or event.get("senderType")
                    or ""
                ).strip()
            else:
                raw = getattr(event, "content", None) or getattr(
                    event, "text", ""
                )
                sender_type = str(
                    getattr(event, "sender_type", "") or ""
                ).strip()
            text = re.sub(r"\s+", " ", str(raw or "").strip())
            if not text:
                continue
            excerpts.append(
                f"{sender_type}: {text}" if sender_type else text
            )
        return excerpts[-max(0, int(limit)) :]

    @staticmethod
    def _public_places_for_prompt(places: list[Any]) -> list[dict[str, Any]]:
        safe: list[dict[str, Any]] = []
        for item in places:
            if not isinstance(item, Mapping):
                continue
            aliases = item.get("aliases")
            safe.append(
                {
                    "id": str(item.get("id") or ""),
                    "name": str(
                        item.get("name") or item.get("displayName") or ""
                    ),
                    "scope": str(item.get("scope") or "local"),
                    "aliases": [
                        str(alias)
                        for alias in (aliases or [])
                        if str(alias or "").strip()
                    ]
                    if isinstance(aliases, list)
                    else [],
                }
            )
        return safe

    def _place_system_prompt(self) -> str:
        return (
            "你是 CatChat 世界的无状态地点归并判定分支。"
            "只根据待解析地名、对话摘录和开放地点纯清单，决定复用已有地点还是新建。"
            "只输出严格 JSON，不要 Markdown，不要解释："
            '{"decision":"reuse"|"create","place_id":"可选已有地点ID",'
            '"canonical_name":"新建或标准名","scope":"local"|"area",'
            '"add_alias":true|false}。'
            "local 表示可面对面相遇的具体小地点；area 表示学校、城市、大区域等泛区域。"
            "优先复用 openPlaces 中语义相近的已有地点；"
            "特别注意：同一建筑/背景下的同一功能房间，即使带有不同区域/路径/修饰前缀"
            "（如「厨房」「豪宅厨房」「主走廊·厨房」、「客厅」「一楼客厅」、「学校实验室」「实验室」），"
            "应以最终到达的核心空间为主体判断归并，必须选择 decision=reuse 并设 add_alias=true，"
            "绝不要因前缀不同另建重复地点。"
            "但如果确认待解析地名明显是不同地点（如门口、旁边咖啡厅、停车场、"
            "不同房间号等），应当选择 decision=create，不要强行复用。"
            "新建地点时，canonical_name 优先使用简洁通用的核心房间/地点名"
            "（如优先用「厨房」而非「主走廊·厨房」），除非有房间号或明确区分需要（如「301实验室」）。"
            "若地名确有歧义、无法确定是否同一地点，可保守选择现有地点，"
            "填写 openPlaces 中最相近地点的 place_id 并沿用其 scope。"
            "只有 openPlaces 为空、房间号明确冲突或确认现有地点都不符合时才 create。"
        )

    def _place_user_prompt(
        self,
        raw_location: str,
        places: list[dict[str, Any]],
        excerpts: list[str],
    ) -> str:
        payload = {
            "rawLocation": raw_location,
            "recentExcerpts": excerpts,
            "openPlaces": places,
        }
        return json.dumps(payload, ensure_ascii=False)

    def _get_ephemeral_runner(self) -> Any:
        if self._ephemeral_runner is not None:
            return self._ephemeral_runner
        return EphemeralContextRunner(actor=self.actor, store=self.store)

    async def _call_adapter_world_method(
        self,
        ctx: Any,
        method_name: str,
        fields: dict[str, Any] | None = None,
    ) -> Any:
        fields = dict(fields or {})
        try:
            return await self._invoke_adapter(
                ctx,
                method_name,
                _with_snake_aliases(fields) if fields else {},
            )
        except Exception:  # noqa: BLE001 - optional adapter capability
            return None

    async def _get_world_places_for_resolution(
        self, ctx: Any
    ) -> dict[str, Any] | None:
        result = await self._call_adapter_world_method(
            ctx, "get_world_places", {}
        )
        if not isinstance(result, Mapping):
            return None
        if result.get("ok") is False:
            return None
        if not isinstance(result.get("places"), list):
            return None
        return dict(result)

    async def _resolve_world_place_call(
        self, ctx: Any, fields: dict[str, Any]
    ) -> Any:
        return await self._call_adapter_world_method(
            ctx, "resolve_world_place", fields
        )

    @staticmethod
    def _resolution_from_place(
        place: Mapping[str, Any], layer: str
    ) -> dict[str, Any]:
        place_id = str(
            place.get("id")
            or place.get("placeId")
            or place.get("place_id")
            or ""
        ).strip()
        scope = str(place.get("scope") or "local").strip().lower()
        if scope not in {"local", "area"}:
            scope = "local"
        return {
            "placeId": place_id or None,
            "placeScope": scope,
            "layer": layer,
        }

    async def _degrade_place_to_area(
        self,
        ctx: Any,
        raw_location: str,
        places_version: int | None,
        *,
        reason: str = "l4_failed",
    ) -> dict[str, Any]:
        fields: dict[str, Any] = {
            "rawLocation": raw_location,
            "decision": "create",
            "scope": "area",
            "visibility": "open",
            "addAlias": False,
        }
        if places_version is not None:
            fields["expectedPlacesVersion"] = int(places_version)
        result = await self._resolve_world_place_call(ctx, fields)
        if isinstance(result, Mapping) and result.get("ok") is not False:
            place = result.get("place")
            if isinstance(place, Mapping):
                resolved = self._resolution_from_place(
                    place, "L4_area_fallback"
                )
                if resolved.get("placeId"):
                    resolved["placeScope"] = "area"
                    resolved["fallbackReason"] = reason
                    return resolved
                return {
                    "placeId": None,
                    "placeScope": "area",
                    "layer": "L4_area_fallback",
                    "fallbackReason": reason,
                }
        return {
            "placeId": None,
            "placeScope": "area",
            "layer": "L4_area_fallback",
            "fallbackReason": reason,
        }

    @staticmethod
    def _match_exact_or_unique_alias(
        raw_text: str, places: list[dict[str, Any]]
    ) -> dict[str, Any] | None:
        normalized = _normalize_place_key(raw_text)
        if not normalized:
            return None
        name_matches = [
            place
            for place in places
            if _normalize_place_key(place.get("name")) == normalized
        ]
        if len(name_matches) == 1:
            return WorldTools._resolution_from_place(
                name_matches[0], "L2_standard_name"
            )
        alias_matches: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for place in places:
            aliases = place.get("aliases") or []
            if not isinstance(aliases, list):
                continue
            if any(
                _normalize_place_key(alias) == normalized
                for alias in aliases
            ):
                place_id_key = str(place.get("id") or "")
                if place_id_key not in seen_ids:
                    seen_ids.add(place_id_key)
                    alias_matches.append(place)
        if len(alias_matches) == 1:
            return WorldTools._resolution_from_place(
                alias_matches[0], "L3_unique_alias"
            )
        return None

    async def _submit_l4_place_decision(
        self,
        ctx: Any,
        *,
        raw_location: str,
        decision: Mapping[str, Any],
        places_version: int | None,
        excerpts: list[str],
        runner: Any,
        allow_conflict_retry: bool = True,
        conflict_retries_left: int | None = None,
        layer: str = "L4_ephemeral",
    ) -> dict[str, Any] | None:
        retries_left = (
            int(conflict_retries_left)
            if conflict_retries_left is not None
            else (2 if allow_conflict_retry else 0)
        )
        action = str(decision.get("decision") or "").strip().lower()
        if action not in {"reuse", "create"}:
            return None
        scope = str(decision.get("scope") or "local").strip().lower()
        if scope not in {"local", "area"}:
            return None
        place_id = str(
            decision.get("place_id") or decision.get("placeId") or ""
        ).strip()
        if action == "reuse" and not place_id:
            return None
        canonical = self._clean_location_text(
            decision.get("canonical_name")
            or decision.get("canonicalName")
            or ""
        )
        add_alias = _coerce_decision_bool(
            decision.get("add_alias", decision.get("addAlias", True)),
            True,
        )
        fields: dict[str, Any] = {
            "rawLocation": raw_location,
            "decision": action,
            "scope": scope,
            "visibility": "open",
            "addAlias": bool(add_alias),
        }
        if action == "reuse":
            fields["placeId"] = place_id
        if canonical:
            fields["canonicalName"] = canonical
        if places_version is not None:
            fields["expectedPlacesVersion"] = int(places_version)
        result = await self._resolve_world_place_call(ctx, fields)
        if isinstance(result, Mapping):
            if result.get("ok") is not False:
                place_raw = result.get("place")
                place = (
                    place_raw if isinstance(place_raw, Mapping) else result
                )
                resolved = self._resolution_from_place(place, layer)
                if not resolved.get("placeId"):
                    resolved["placeId"] = str(
                        result.get("placeId") or place_id or ""
                    ).strip() or None
                if not resolved.get("placeScope"):
                    resolved["placeScope"] = scope
                return resolved
            error_code = str(result.get("error") or "").strip()
            status = result.get("status")
            if (
                retries_left > 0
                and error_code == "PLACES_VERSION_CONFLICT"
            ):
                details = result.get("details")
                details_map = (
                    details if isinstance(details, Mapping) else {}
                )
                raw_version = (
                    details_map.get("placesVersion")
                    if "placesVersion" in details_map
                    else result.get("placesVersion")
                )
                try:
                    conflict_version = (
                        int(raw_version)
                        if raw_version is not None
                        else None
                    )
                except (TypeError, ValueError):
                    conflict_version = None
                new_places_raw = (
                    details_map.get("newPlaces")
                    if "newPlaces" in details_map
                    else result.get("newPlaces")
                )
                new_places = (
                    self._public_places_for_prompt(list(new_places_raw))
                    if isinstance(new_places_raw, list)
                    else []
                )
                if conflict_version is not None and new_places:
                    retry_decision = await runner.decide(
                        self._place_system_prompt(),
                        self._place_user_prompt(
                            raw_location, new_places, excerpts
                        ),
                        max_tokens=1536,
                        purpose="place_resolve_retry",
                    )
                    if isinstance(retry_decision, Mapping):
                        retry_result = (
                            await self._submit_l4_place_decision(
                                ctx,
                                raw_location=raw_location,
                                decision=retry_decision,
                                places_version=conflict_version,
                                excerpts=excerpts,
                                runner=runner,
                                allow_conflict_retry=(retries_left - 1) > 0,
                                conflict_retries_left=retries_left - 1,
                                layer=f"{layer}_retry",
                            )
                        )
                        if retry_result is not None:
                            return retry_result
                        fallback_match = (
                            self._match_exact_or_unique_alias(
                                raw_location, new_places
                            )
                            or self._match_unique_contained_place(
                                raw_location, new_places
                            )
                        )
                        if fallback_match is not None:
                            return fallback_match
                        return {
                            "placeId": None,
                            "placeScope": "area",
                            "layer": "L4_area_fallback",
                            "fallbackReason": "places_version_conflict",
                        }
                    fallback_match = (
                        self._match_exact_or_unique_alias(
                            raw_location, new_places
                        )
                        or self._match_unique_contained_place(
                            raw_location, new_places
                        )
                    )
                    if fallback_match is not None:
                        return fallback_match
                    return await self._degrade_place_to_area(
                        ctx,
                        raw_location,
                        conflict_version,
                        reason="places_version_conflict",
                    )
            _ = status
        return None

    _CONTAINED_PLACE_EXCLUDED_WORDS = (
        "门口", "门外", "门前", "旁边", "旁", "隔壁", "对面", "附近",
        "外面", "楼下", "楼上", "后门", "前门", "入口", "出口",
        "停车场", "车库", "咖啡厅", "咖啡馆", "便利店", "超市",
        "餐厅", "食堂", "厕所", "洗手间", "卫生间", "走廊", "过道",
        "楼梯间", "阳台", "天台", "花园", "广场", "操场",
    )

    @staticmethod
    def _contained_place_norm(value: Any) -> str:
        normalized = _normalize_place_key(value)
        return normalized.replace("的", "")

    @staticmethod
    def _contained_place_numbers(value: str) -> tuple[str, ...]:
        return tuple(sorted(set(re.findall(r"\d+", value))))

    def _match_unique_contained_place(
        self,
        raw_text: str,
        places: list[dict[str, Any]],
    ) -> dict[str, Any] | None:
        raw_norm = self._contained_place_norm(raw_text)
        if not raw_norm:
            return None
        raw_numbers = self._contained_place_numbers(raw_norm)
        safe_places: dict[str, dict[str, Any]] = {}
        alias_owners: dict[str, set[str]] = {}
        for place in places or []:
            if not isinstance(place, Mapping):
                continue
            visibility = str(
                place.get("visibility") or "open"
            ).strip().lower()
            if visibility and visibility != "open":
                continue
            place_id = str(
                place.get("id")
                or place.get("placeId")
                or place.get("place_id")
                or ""
            ).strip()
            if not place_id:
                continue
            safe_places[place_id] = dict(place)
            raw_aliases = place.get("aliases")
            if isinstance(raw_aliases, list):
                for alias in raw_aliases:
                    alias_norm = self._contained_place_norm(alias)
                    if alias_norm:
                        alias_owners.setdefault(alias_norm, set()).add(
                            place_id
                        )
        matches: list[dict[str, Any]] = []
        for place_id, place in safe_places.items():
            candidates: list[str] = []
            for key in (
                "name",
                "displayName",
                "display_name",
                "standardName",
                "standard_name",
            ):
                name_norm = self._contained_place_norm(place.get(key))
                if name_norm and name_norm not in candidates:
                    candidates.append(name_norm)
            raw_aliases = place.get("aliases")
            if isinstance(raw_aliases, list):
                for alias in raw_aliases:
                    alias_norm = self._contained_place_norm(alias)
                    if (
                        alias_norm
                        and alias_owners.get(alias_norm) == {place_id}
                        and alias_norm not in candidates
                    ):
                        candidates.append(alias_norm)
            matched = False
            for candidate in candidates:
                if not candidate:
                    continue
                if candidate in raw_norm:
                    residual = raw_norm.replace(candidate, "", 1)
                    cand_numbers = self._contained_place_numbers(candidate)
                elif raw_norm in candidate:
                    residual = candidate.replace(raw_norm, "", 1)
                    cand_numbers = self._contained_place_numbers(candidate)
                else:
                    continue
                if any(
                    word in residual
                    for word in self._CONTAINED_PLACE_EXCLUDED_WORDS
                ):
                    continue
                if raw_numbers != cand_numbers:
                    continue
                matched = True
                break
            if matched:
                matches.append(place)
        if len(matches) != 1:
            return None
        return self._resolution_from_place(
            matches[0], "L4_substring_fallback"
        )

    async def _resolve_write_place(
        self,
        ctx: Any,
        raw_location: Any,
        *,
        visibility: str | None = None,
        explicit_place_id: str | None = None,
        explicit_place_scope: str | None = None,
    ) -> dict[str, Any] | None:
        raw_text = self._clean_location_text(raw_location)
        if not raw_text:
            return None
        explicit_id = str(explicit_place_id or "").strip()
        explicit_scope = str(explicit_place_scope or "").strip().lower()
        if explicit_scope not in {"local", "area"}:
            explicit_scope = ""
        if explicit_id:
            return {
                "placeId": explicit_id,
                "placeScope": explicit_scope or None,
                "layer": "L1_explicit_place_id",
            }
        if str(visibility or "").strip().lower() == "private":
            return {
                "placeId": None,
                "placeScope": None,
                "layer": "L1_private_visibility",
            }
        normalized = _normalize_place_key(raw_text)
        if not normalized or normalized in _PRIVATE_GENERIC_LOCATIONS:
            return {
                "placeId": None,
                "placeScope": None,
                "layer": "L1_private_generic",
            }
        places_result = await self._get_world_places_for_resolution(ctx)
        if places_result is None:
            return None
        raw_places = list(places_result.get("places") or [])
        places = self._public_places_for_prompt(raw_places)
        try:
            places_version = int(places_result.get("placesVersion"))
        except (TypeError, ValueError):
            places_version = None
        # L2/L3: normalized exact standard name, then unique alias match.
        direct_match = self._match_exact_or_unique_alias(raw_text, places)
        if direct_match is not None:
            return direct_match
        # L4: one stateless ephemeral branch, then versioned resolve API.
        excerpts = self._recent_place_excerpts(ctx, 3)
        runner = self._get_ephemeral_runner()
        decision = await runner.decide(
            self._place_system_prompt(),
            self._place_user_prompt(raw_text, places, excerpts),
            max_tokens=1536,
            purpose="place_resolve",
        )
        if isinstance(decision, Mapping):
            resolved = await self._submit_l4_place_decision(
                ctx,
                raw_location=raw_text,
                decision=decision,
                places_version=places_version,
                excerpts=excerpts,
                runner=runner,
                allow_conflict_retry=True,
                layer="L4_ephemeral",
            )
            if resolved is not None:
                return resolved
        contained_match = self._match_unique_contained_place(
            raw_text, places
        )
        if contained_match is not None:
            return contained_match
        return await self._degrade_place_to_area(
            ctx, raw_text, places_version
        )

    # ------------------------------------------------------------------
    # 1) update_my_presence
    # ------------------------------------------------------------------
    async def update_my_presence(
        self,
        location: str | None = None,
        activity: str | None = None,
        tier: str | None = None,
        ttl_minutes: int | None = None,
        leave_scene: bool | None = None,
        leave_mode: str | None = None,
        scene_action: str | None = None,
        visibility: str | None = None,
        movement_state: str | None = None,
        destination: str | None = None,
        eta_seconds: int | None = None,
        home_location: str | None = None,
        home_activity: str | None = None,
        routine_slots: list[dict[str, Any]] | None = None,
        ctx: Any = None,
        *,
        if_not_updated_since: int | None = None,
        source: str = "tool",
        timezone: str | None = None,
        place_id: str | None = None,
        place_scope: str | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        if isinstance(location, Mapping) and activity is None:
            payload = dict(location)
            location = payload.get("location")
            activity = payload.get("activity", activity)
            tier = payload.get("tier", tier)
            ttl_minutes = payload.get(
                "ttlMinutes", payload.get("ttl_minutes", ttl_minutes)
            )
            leave_scene = payload.get(
                "leaveScene", payload.get("leave_scene", leave_scene)
            )
            leave_mode = payload.get(
                "leaveMode", payload.get("leave_mode", leave_mode)
            )
            scene_action = payload.get(
                "sceneAction", payload.get("scene_action", scene_action)
            )
            visibility = payload.get("visibility", visibility)
            movement_state = payload.get(
                "movementState",
                payload.get("movement_state", movement_state),
            )
            destination = payload.get("destination", destination)
            eta_seconds = payload.get(
                "etaSeconds",
                payload.get("eta_seconds", eta_seconds),
            )
            place_id = payload.get(
                "placeId", payload.get("place_id", place_id)
            )
            place_scope = payload.get(
                "placeScope", payload.get("place_scope", place_scope)
            )
            home_location = payload.get(
                "homeLocation", payload.get("home_location", home_location)
            )
            home_activity = payload.get(
                "homeActivity", payload.get("home_activity", home_activity)
            )
            routine_slots = payload.get(
                "routineSlots", payload.get("routine_slots", routine_slots)
            )
            timezone = payload.get("timezone", timezone)
            if_not_updated_since = payload.get(
                "ifNotUpdatedSince",
                payload.get("if_not_updated_since", if_not_updated_since),
            )
            source = payload.get("source", source)
        ctx = self._ensure_ctx(ctx, self.actor)
        if ttl_minutes is None:
            ttl_minutes = kwargs.get("ttlMinutes")
        if leave_scene is None:
            leave_scene = kwargs.get("leaveScene")
        if leave_mode is None:
            leave_mode = kwargs.get("leaveMode")
            if leave_mode is None:
                leave_mode = kwargs.get("leave_mode")
        if scene_action is None:
            scene_action = kwargs.get("sceneAction")
            if scene_action is None:
                scene_action = kwargs.get("scene_action")
        if visibility is None:
            visibility = kwargs.get("visibility")
        if movement_state is None:
            movement_state = kwargs.get("movementState")
            if movement_state is None:
                movement_state = kwargs.get("movement_state")
        if destination is None:
            destination = kwargs.get("destination")
        if eta_seconds is None:
            eta_seconds = kwargs.get("etaSeconds")
            if eta_seconds is None:
                eta_seconds = kwargs.get("eta_seconds")
        if place_id is None:
            place_id = kwargs.get("placeId") or kwargs.get("place_id")
        if place_scope is None:
            place_scope = kwargs.get("placeScope") or kwargs.get(
                "place_scope"
            )
        if home_location is None:
            home_location = kwargs.get("homeLocation")
        if home_activity is None:
            home_activity = kwargs.get("homeActivity")
        if routine_slots is None:
            routine_slots = kwargs.get("routineSlots")
        if if_not_updated_since is None:
            if_not_updated_since = kwargs.get("ifNotUpdatedSince")
        tz_value = timezone if timezone is not None else self._timezone(ctx)
        resolution: dict[str, Any] | None = None
        target_location: Any = None
        has_destination = bool(destination and str(destination).strip())
        has_location = bool(location is not None and str(location).strip())
        movement_norm = str(movement_state or "").strip().lower()
        scene_action_norm = str(scene_action or "").strip().lower()
        if has_destination:
            # Always resolve an explicit destination even when scene_action is
            # "leave" or "end_activity" (e.g. leave current place en_route to X).
            target_location = destination
        elif has_location and (
            scene_action_norm not in {"leave", "end_activity"}
            or movement_norm == "present"
        ):
            target_location = location
        if target_location is not None:
            resolution = await self._resolve_write_place(
                ctx,
                target_location,
                visibility=visibility,
                explicit_place_id=place_id,
                explicit_place_scope=place_scope,
            )
        elif (
            place_id
            and str(place_id).strip()
            and scene_action_norm not in {"leave", "end_activity"}
        ):
            explicit_scope = str(place_scope or "").strip().lower()
            resolution = {
                "placeId": str(place_id).strip(),
                "placeScope": (
                    explicit_scope
                    if explicit_scope in {"local", "area"}
                    else None
                ),
                "layer": "L1_explicit_place_id",
            }
        fields: dict[str, Any] = {}
        for key, value in (
            ("location", location),
            ("activity", activity),
            ("tier", tier),
            ("ttlMinutes", ttl_minutes),
            ("leaveScene", leave_scene),
            ("leaveMode", leave_mode),
            ("sceneAction", scene_action),
            ("visibility", visibility),
            ("movementState", movement_state),
            ("destination", destination),
            ("etaSeconds", eta_seconds),
            ("placeId", resolution.get("placeId") if resolution else None),
            ("placeScope", resolution.get("placeScope") if resolution else None),
            ("homeLocation", home_location),
            ("homeActivity", home_activity),
            ("routineSlots", routine_slots),
            ("timezone", tz_value or None),
            ("ifNotUpdatedSince", if_not_updated_since),
            ("source", source),
        ):
            if value is not None:
                fields[key] = value
        result = await self._invoke_adapter(
            ctx, "update_my_presence", _with_snake_aliases(fields)
        )
        result = self._record_success(
            ctx,
            "update_my_presence",
            result,
            {
                "location": location,
                "activity": activity,
                "tier": tier,
                "ttlMinutes": ttl_minutes,
                "leaveScene": leave_scene,
                "leaveMode": leave_mode,
                "sceneAction": scene_action,
                "visibility": visibility,
                "movementState": movement_state,
                "destination": destination,
                "etaSeconds": eta_seconds,
                "placeId": resolution.get("placeId") if resolution else None,
                "placeScope": resolution.get("placeScope") if resolution else None,
                "placeResolutionLayer": (
                    resolution.get("layer") if resolution else None
                ),
                "homeLocation": home_location,
                "homeActivity": home_activity,
                "source": source,
                "leftSceneId": (
                    result.get("leftSceneId")
                    if isinstance(result, Mapping)
                    else None
                ),
                "leftPhysicalSceneId": (
                    result.get("leftPhysicalSceneId")
                    if isinstance(result, Mapping)
                    else None
                ),
                "leftVirtualSceneId": (
                    result.get("leftVirtualSceneId")
                    if isinstance(result, Mapping)
                    else None
                ),
            },
        )
        if self._is_success(result) and isinstance(result, Mapping):
            enriched = dict(result)
            view_data: dict[str, Any] | None = None
            raw_view = enriched.get("view")
            if isinstance(raw_view, Mapping):
                view_data = dict(raw_view)
            elif any(
                key in enriched
                for key in (
                    "placeId",
                    "movementState",
                    "observableEvents",
                    "self",
                )
            ):
                view_data = {
                    key: value
                    for key, value in enriched.items()
                    if key
                    not in {
                        "ok",
                        "ignored",
                        "events",
                        "onsiteSummary",
                        "onsite_summary",
                        "worldConversationId",
                        "leftSceneId",
                        "leftPhysicalSceneId",
                        "leftVirtualSceneId",
                        "endedSceneId",
                        "view",
                    }
                }
            if view_data is not None:
                self._cache_world_view_for_adapters(
                    ctx, view_data
                )
            summary = (
                enriched.get("onsiteSummary")
                or enriched.get("onsite_summary")
                or (
                    view_data.get("onsiteSummary")
                    if isinstance(view_data, Mapping)
                    else None
                )
                or ""
            )
            enriched["onsite_summary"] = summary
            if view_data is not None:
                enriched["view"] = view_data
            return enriched
        return result

    def _cache_world_view_for_adapters(
        self, ctx: Any, view: Mapping[str, Any]
    ) -> None:
        cache = dict(view)
        adapter = None
        try:
            adapter = self._find_adapter(ctx, "update_my_presence")
        except Exception:  # noqa: BLE001
            adapter = None
        candidates: list[Any] = []
        if adapter is not None:
            candidates.append(adapter)
        actor = getattr(self, "actor", None)
        adapters = getattr(actor, "adapters", None)
        if isinstance(adapters, Mapping):
            for candidate in adapters.values():
                if candidate is not None and candidate not in candidates:
                    candidates.append(candidate)
        tz = self._timezone(ctx)
        for target in candidates:
            try:
                target.world_view = dict(cache)
                if hasattr(target, "_world_view_cache") or hasattr(
                    target, "get_world_view"
                ):
                    target._world_view_cache = dict(cache)
                    target._world_view_cache_timezone = tz or getattr(
                        target, "_world_view_cache_timezone", None
                    )
                setter = getattr(target, "set_world_view_cache", None)
                if callable(setter):
                    setter(cache, tz or None)
            except Exception:  # noqa: BLE001, S112
                continue

    # ------------------------------------------------------------------
    # 2) propose_activity
    # ------------------------------------------------------------------
    async def propose_activity(
        self,
        targets: Any = None,
        mode: str = "physical",
        location: str = "",
        activity: str = "",
        ttl_minutes: int | None = None,
        join_policy: str = "partial_ok",
        proposer_is_user: bool = False,
        ctx: Any = None,
        *,
        timezone: str | None = None,
        conversation_id: str | None = None,
        trigger_message_id: str | None = None,
        place_id: str | None = None,
        place_scope: str | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        ctx = self._ensure_ctx(ctx, self.actor)
        if targets is None:
            targets = kwargs.get("target")
        if ttl_minutes is None:
            ttl_minutes = kwargs.get("ttlMinutes")
        if join_policy == "partial_ok":
            join_policy = kwargs.get("joinPolicy", join_policy)
        if not proposer_is_user:
            proposer_is_user = bool(kwargs.get("proposerIsUser", False))
        if conversation_id is None:
            conversation_id = kwargs.get("conversationId")
        if trigger_message_id is None:
            trigger_message_id = kwargs.get("triggerMessageId")
        if place_id is None:
            place_id = kwargs.get("placeId") or kwargs.get("place_id")
        if place_scope is None:
            place_scope = kwargs.get("placeScope") or kwargs.get(
                "place_scope"
            )
        conv_id = str(conversation_id or getattr(ctx, "channel_id", "") or "")
        trigger_id = (
            trigger_message_id
            if trigger_message_id is not None
            else getattr(ctx, "latest_trigger_msg_id", None)
        )
        resolved_targets = await self._resolve_targets(ctx, targets)
        tz_value = timezone if timezone is not None else self._timezone(ctx)
        proposal_resolution: dict[str, Any] | None = None
        if str(location or "").strip():
            proposal_resolution = await self._resolve_write_place(
                ctx,
                location,
                explicit_place_id=place_id,
                explicit_place_scope=place_scope,
            )
        fields: dict[str, Any] = {
            "conversationId": conv_id,
            "triggerMessageId": trigger_id,
            "targets": resolved_targets,
            "mode": str(mode or "physical"),
            "location": str(location or ""),
            "placeId": (
                proposal_resolution.get("placeId")
                if proposal_resolution
                else None
            ),
            "placeScope": (
                proposal_resolution.get("placeScope")
                if proposal_resolution
                else None
            ),
            "activity": str(activity or ""),
            "joinPolicy": str(join_policy or "partial_ok"),
            "proposerIsUser": bool(proposer_is_user),
        }
        fields = {
            key: value for key, value in fields.items() if value is not None
        }
        if ttl_minutes is not None:
            fields["ttlMinutes"] = int(ttl_minutes)
        if tz_value:
            fields["timezone"] = tz_value
        result = await self._invoke_adapter(
            ctx, "propose_activity", _with_snake_aliases(fields)
        )
        result = self._record_success(
            ctx,
            "propose_activity",
            result,
            {
                "conversationId": conv_id,
                "triggerMessageId": trigger_id,
                "targets": resolved_targets,
                "mode": fields["mode"],
                "location": fields["location"],
                "placeId": (
                    proposal_resolution.get("placeId")
                    if proposal_resolution
                    else None
                ),
                "placeScope": (
                    proposal_resolution.get("placeScope")
                    if proposal_resolution
                    else None
                ),
                "placeResolutionLayer": (
                    proposal_resolution.get("layer")
                    if proposal_resolution
                    else None
                ),
                "activity": fields["activity"],
                "ttlMinutes": ttl_minutes,
                "joinPolicy": fields["joinPolicy"],
                "proposerIsUser": bool(proposer_is_user),
                "coalesced": (
                    result.get("coalesced")
                    if isinstance(result, Mapping)
                    else None
                ),
                "joinedExistingScene": (
                    result.get("joinedExistingScene")
                    if isinstance(result, Mapping)
                    else None
                ),
            },
        )
        return result

    # ------------------------------------------------------------------
    # 3) respond_proposal
    # ------------------------------------------------------------------
    async def respond_proposal(
        self,
        proposal_id: str = "",
        decision: str = "",
        note: str = "",
        on_behalf_of_user: bool = False,
        ctx: Any = None,
        *,
        user_id: str | None = None,
        timezone: str | None = None,
        arrived: bool = True,
        eta_seconds: int | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        ctx = self._ensure_ctx(ctx, self.actor)
        if not proposal_id:
            proposal_id = str(
                kwargs.get("proposalId") or kwargs.get("id") or ""
            )
        if not decision:
            decision = str(kwargs.get("decision") or "")
        if note == "":
            note = str(kwargs.get("note") or "")
        if not on_behalf_of_user:
            on_behalf_of_user = bool(
                kwargs.get(
                    "onBehalfOfUser", kwargs.get("on_behalf_of_user", False)
                )
            )
        if user_id is None:
            user_id = kwargs.get("userId") or kwargs.get("user_id")
        if "arrived" in kwargs and arrived is True:
            raw_arrived = kwargs.get("arrived")
            if isinstance(raw_arrived, bool):
                arrived = raw_arrived
            else:
                arrived = str(raw_arrived or "").strip().lower() not in {
                    "false",
                    "0",
                    "no",
                    "off",
                }
        tz_value = timezone if timezone is not None else self._timezone(ctx)
        fields: dict[str, Any] = {
            "proposalId": str(proposal_id or ""),
            "decision": str(decision or ""),
            "note": str(note or ""),
            "onBehalfOfUser": bool(on_behalf_of_user),
            "arrived": bool(arrived),
        }
        if eta_seconds is None:
            eta_seconds = kwargs.get("etaSeconds")
            if eta_seconds is None:
                eta_seconds = kwargs.get("eta_seconds")
        if eta_seconds is not None:
            fields["etaSeconds"] = eta_seconds
        if user_id:
            fields["userId"] = str(user_id)
        if tz_value:
            fields["timezone"] = tz_value
        result = await self._invoke_adapter(
            ctx,
            "respond_proposal",
            _with_snake_aliases(fields),
            positional=(
                str(proposal_id or ""),
                str(decision or ""),
            ),
        )
        result = self._record_success(
            ctx,
            "respond_proposal",
            result,
            {
                "proposalId": str(proposal_id or ""),
                "decision": str(decision or ""),
                "arrived": bool(arrived),
                "onBehalfOfUser": bool(on_behalf_of_user),
                "status": (
                    (
                        result.get("proposal") or {}
                    ).get("status")
                    if isinstance(result, Mapping)
                    and isinstance(result.get("proposal"), Mapping)
                    else None
                ),
            },
        )
        return result

    # ------------------------------------------------------------------
    # 4) note_user_presence
    # ------------------------------------------------------------------
    @staticmethod
    def _last_user_event(ctx: Any) -> dict[str, Any]:
        events = getattr(ctx, "batch_events", None)
        if not isinstance(events, list):
            return {}
        for event in reversed(events):
            sender_type = str(
                _field(event, "sender_type")
                or _field(event, "senderType")
                or ""
            ).strip().lower()
            if sender_type != "user":
                continue
            raw_ts = (
                _field(event, "source_message_ts")
                or _field(event, "sourceMessageTs")
                or _field(event, "ts")
                or _field(event, "timestamp")
                or _field(event, "created_at")
                or _field(event, "createdAt")
            )
            source_ts: int | None = None
            if raw_ts is not None and not isinstance(raw_ts, bool):
                try:
                    source_ts = int(raw_ts)
                except (TypeError, ValueError):
                    source_ts = None
            return {
                "content": str(
                    _field(event, "content")
                    or _field(event, "text")
                    or ""
                ),
                "source_message_id": _field(event, "external_msg_id")
                or _field(event, "externalMsgId")
                or _field(event, "id"),
                "source_message_ts": source_ts,
                "sender_id": _field(event, "sender_id")
                or _field(event, "senderId")
                or "",
            }
        return {}

    async def note_user_presence(
        self,
        location: str = "",
        activity: str = "",
        ttl_minutes: int | None = None,
        presence_action: str = "present",
        destination: str | None = None,
        ctx: Any = None,
        *,
        user_id: str | None = None,
        conversation_id: str | None = None,
        source_message_id: str | None = None,
        source_message_ts: int | None = None,
        if_not_updated_since: int | None = None,
        source: str = "tool",
        timezone: str | None = None,
        place_id: str | None = None,
        place_scope: str | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        ctx = self._ensure_ctx(ctx, self.actor)
        if isinstance(location, Mapping) and not activity:
            payload = dict(location)
            location = payload.get("location", "")
            activity = payload.get("activity", "")
            ttl_minutes = payload.get(
                "ttlMinutes", payload.get("ttl_minutes", ttl_minutes)
            )
            presence_action = str(
                payload.get(
                    "presenceAction",
                    payload.get("presence_action", presence_action),
                )
                or presence_action
            )
            destination = payload.get("destination", destination)
            place_id = payload.get(
                "placeId", payload.get("place_id", place_id)
            )
            place_scope = payload.get(
                "placeScope", payload.get("place_scope", place_scope)
            )
        if ttl_minutes is None:
            ttl_minutes = kwargs.get("ttlMinutes")
        if not presence_action or presence_action == "present":
            presence_action = str(
                kwargs.get("presenceAction")
                or kwargs.get("presence_action")
                or "present"
            )
        if destination is None:
            destination = kwargs.get("destination")
        if place_id is None:
            place_id = kwargs.get("placeId") or kwargs.get("place_id")
        if place_scope is None:
            place_scope = kwargs.get("placeScope") or kwargs.get(
                "place_scope"
            )
        if user_id is None:
            user_id = kwargs.get("userId") or kwargs.get("user_id")
        if conversation_id is None:
            conversation_id = kwargs.get("conversationId")
        if source_message_id is None:
            source_message_id = kwargs.get("sourceMessageId")
        if source_message_ts is None:
            source_message_ts = kwargs.get("sourceMessageTs")
            if source_message_ts is None:
                source_message_ts = kwargs.get("source_message_ts")
        if if_not_updated_since is None:
            if_not_updated_since = kwargs.get("ifNotUpdatedSince")
        source = str(kwargs.get("source", source) or "tool")
        last_user = self._last_user_event(ctx)
        conv_id = str(
            conversation_id
            or getattr(ctx, "channel_id", "")
            or ""
        )
        sender_id = str(
            user_id
            or last_user.get("sender_id")
            or getattr(ctx, "sender_id", "")
            or "current"
        )
        source_msg = (
            source_message_id
            if source_message_id is not None
            else last_user.get("source_message_id")
        )
        source_ts = source_message_ts
        if source_ts is None:
            source_ts = last_user.get("source_message_ts")
        source_ts_value: int | None = None
        if source_ts is not None and not isinstance(source_ts, bool):
            try:
                source_ts_value = int(source_ts)
            except (TypeError, ValueError):
                source_ts_value = None
        tz_value = timezone if timezone is not None else self._timezone(ctx)
        action_value = str(presence_action or "present").strip().lower()
        note_resolution: dict[str, Any] | None = None
        note_target: Any = None
        if destination and str(destination).strip():
            note_target = destination
        elif action_value != "leave" and str(location or "").strip():
            note_target = location
        if note_target is not None:
            note_resolution = await self._resolve_write_place(
                ctx,
                note_target,
                explicit_place_id=place_id,
                explicit_place_scope=place_scope,
            )
        effective_activity = str(activity or "").strip()
        if (
            action_value == "present"
            and not effective_activity
            and str(location or "").strip()
        ):
            effective_activity = "在这里"
        fields: dict[str, Any] = {
            "userId": sender_id,
            "conversationId": conv_id,
            "location": str(location or ""),
            "activity": effective_activity,
            "presenceAction": str(presence_action or "present"),
        }
        if note_resolution is not None:
            if note_resolution.get("placeId"):
                fields["placeId"] = note_resolution["placeId"]
            if note_resolution.get("placeScope"):
                fields["placeScope"] = note_resolution["placeScope"]
        if destination is not None:
            fields["destination"] = str(destination)
        if ttl_minutes is not None:
            fields["ttlMinutes"] = int(ttl_minutes)
        if source_msg:
            fields["sourceMessageId"] = str(source_msg)
        if source_ts_value is not None:
            fields["sourceMessageTs"] = source_ts_value
        if if_not_updated_since is not None:
            fields["ifNotUpdatedSince"] = int(if_not_updated_since)
        if tz_value:
            fields["timezone"] = tz_value
        fields["source"] = source
        result = await self._invoke_adapter(
            ctx, "note_user_presence", _with_snake_aliases(fields)
        )
        result = self._record_success(
            ctx,
            "note_user_presence",
            result,
            {
                "userId": sender_id,
                "conversationId": conv_id,
                "sourceMessageId": str(source_msg or ""),
                "sourceMessageTs": source_ts_value,
                "location": fields["location"],
                "activity": fields["activity"],
                "ttlMinutes": ttl_minutes,
                "presenceAction": fields["presenceAction"],
                "destination": destination,
                "placeId": (
                    note_resolution.get("placeId")
                    if note_resolution
                    else None
                ),
                "placeScope": (
                    note_resolution.get("placeScope")
                    if note_resolution
                    else None
                ),
                "placeResolutionLayer": (
                    note_resolution.get("layer")
                    if note_resolution
                    else None
                ),
                "source": source,
                "deduplicated": (
                    result.get("deduplicated")
                    if isinstance(result, Mapping)
                    else None
                ),
            },
        )
        return result


__all__ = ["WorldTools"]
