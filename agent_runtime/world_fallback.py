"""Two-stage missed-presence fallback extractor (Stage 2).

Stage 1 is a sub-millisecond pure local regex gate; Stage 2 runs an
independent, stateless triage LLM call in a background asyncio task and can
only record single-actor presence (self or user) -- never multi-person
proposals.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import re
import time
from collections.abc import Mapping
from typing import Any

from .channels.base import is_group_channel
from .ephemeral_runner import EphemeralContextRunner
from .tools.world_tools import WorldTools, _with_snake_aliases

_EXCLUSION_RE = re.compile(
    r"(上次|上回|昨天|昨晚|前天|前几天|以前|之前|小时候|曾经|改天|下次|"
    r"回头|哪天|以后|将来|明天|周末|下周末|明年|真想|好想|要是|如果|"
    r"假如|假设|梦见|梦到|记得|回忆|那时候|当时|有一次|那次|过去|"
    r"本来想|原计划|打算以后)"
)

_POSITIVE_RE = re.compile(
    r"我(?:现在|刚刚|刚|已经|正在|正|在|准备|马上|这就要|要|去|先|又|再|也)*"
    r"(?:"
    r"去?上(?:个)?(?:厕所|卫生间)|去厕所|去洗手间|"
    r"洗个?澡|冲个?澡|淋浴|沐浴|洗个?手|倒杯?水|倒个?水|"
    r"拿(?:个|一下)?(?:快递|外卖)|"
    r"(?:去)?睡(?:觉|了|一会|会儿)|"
    r"出门|回家|回屋|到(?:家|了|楼下)|下班|起床|起来|到了|"
    r"吃饭|吃早饭|吃午饭|吃晚饭|吃夜宵|买(?:杯)?咖啡|买(?:点)?东西|"
    r"看电影|逛街|散步|开黑|打游戏|连麦|开会|上班|锻炼|健身|跑步|"
    r"打车|上车|坐车|"
    r"在(?:外面|路上|厕所|洗手间|卫生间|浴室|公司|学校|"
    r"超市|商场|咖啡店|咖啡馆|餐厅|电影院|健身房|地铁|公交|车上)"
    r")"
)

_IMPLIED_FIRST_RE = re.compile(
    r"^(?:我)?"
    r"(?:"
    r"刚(?:刚)?(?:到(?:家|了|楼下)?|回(?:家|屋|来了)?|下(?:班|楼|车)?|"
    r"起(?:床|来)?|出门|回来)(?!吗|么|没|没有)"
    r"|"
    r"正在(?:洗澡|冲澡|吃饭|看电影|开黑|打游戏|跑步|健身|工作|学习|"
    r"看书|睡觉|休息|逛街|散步|做饭|开会|外面|路上)"
    r"|"
    r"在(?:外面|路上)"
    r"|"
    r"去(?:洗澡|睡觉|吃饭|出门|上班|买咖啡)"
    r"|"
    r"(?:开黑|吃饭|洗澡|看电影|在路上|在外面)(?![？?吗么没])"
    r")"
)


def matches_world_change_gate(
    bot_text: Any, user_text: Any = ""
) -> bool:
    """Fast local gate for missed real-time presence changes."""

    combined = f"{bot_text or ''}\n{user_text or ''}".strip()
    if not combined:
        return False
    for raw_clause in re.split(r"[，,。！？!?；;\n]+", combined):
        clause = raw_clause.strip()
        if not clause:
            continue
        if _EXCLUSION_RE.search(clause):
            continue
        if _POSITIVE_RE.search(clause) or _IMPLIED_FIRST_RE.search(clause):
            # A bare "到了吗" / "出门吗" question is not a state assertion.
            if re.search(r"(?:吗|么|没|没有)\s*[？?]?$", clause):
                continue
            return True
    return False


_SCENE_PAREN_RE = re.compile(r"[（(]\s*([^（）()\n]{1,40}?)\s*[）)]")
_SCENE_ACTION_VERB_RE = re.compile(
    r"(抱|拥|搂|亲|吻|摸|拍|推|拉|牵|握|靠|蹭|戳|敲|递|拿|端|喂|"
    r"擦|揉|抚|抓|扶|背|扛|举|扔|踢|打|捏|掐|挠|整理|脱|穿|戴|"
    r"坐|站|蹲|走|跑|跳|转身|低头|抬头|笑|哭|眨眼|盯|凑|贴|拽|"
    r"拖|按|压|依偎|松|躲|藏|探|伸手|挥手|招手|比划|接|抱紧|"
    r"推开|拥抱|靠近|轻吻|揉揉|摸摸|拍拍|牵住|抱住|按住|"
    r"关|合|打开|放下|举起|拿出|晃|摇|扯|伸直|弯|躺|趴|"
    r"hug|kiss|pat|hold|push|pull|wave|smile|nod|lean)"
)


def matches_scene_action_gate(text: Any) -> bool:
    """Strict gate for explicit parenthetical physical scene actions."""

    raw = str(text or "")
    if not raw:
        return False
    for match in _SCENE_PAREN_RE.finditer(raw):
        inner = str(match.group(1) or "").strip()
        if not inner:
            continue
        if _SCENE_ACTION_VERB_RE.search(inner.lower()):
            return True
    return False


_USER_PRESENCE_TRIGGER_RE = re.compile(
    r"(?:(?:我|俺|咱)(?:现在|目前|刚刚|刚|已经|这才|正?要|准备|马上|正)?"
    r"|^(?:现在|目前|刚刚|刚|已经|这才)?)"
    r"(?:在|到(?:了)?|来到|到达|去了|去|前往|赶往|动身去|动身到|"
    r"出发去|出发到|离开(?:了)?|回到(?:了)?|回)"
    r"\s*"
    r"(?P<loc>[\u4e00-\u9fffA-Za-z0-9]{1,20}"
    r"(?:\s+[\u4e00-\u9fffA-Za-z0-9]{1,20})?)"
)

# Invitation-style statements such as "来会客厅找我" / "到会客厅等我"
# also reveal where the user currently is.
_USER_PRESENCE_INVITE_RE = re.compile(
    r"(?:来|到|回)\s*"
    r"(?P<loc>[\u4e00-\u9fffA-Za-z0-9]{1,20}?)\s*"
    r"(?:来找我|找我|来等我|等我|接我)"
)

_USER_PRESENCE_PLACE_HINT_RE = re.compile(
    r"(楼|层|室|馆|店|场|厅|房|园|区|市|县|镇|村|站|路|街|号|"
    r"岛|山|湖|海|港|城|中心|校区|学院|公司|学校|实验室|图书馆|"
    r"食堂|教室|办公室|宿舍|家|里面|外面|路上|这边|那边|这里|那里|"
    r"楼下|楼上|门口|咖啡馆|咖啡店|餐厅|超市|商场|公园|电影院|"
    r"健身房|地铁|车站|机场|医院|酒店|网吧|书店|操场|篮球场|寝室)"
)

_USER_PRESENCE_NON_LOCATION_PREFIXES = (
    "想", "觉得", "猜", "看", "听", "说", "问", "聊", "吃", "喝",
    "玩", "睡", "做", "写", "忙", "干", "等", "找", "买", "要",
    "会", "能", "不", "没", "干嘛", "什么", "准备", "打算", "希望",
    "记得", "知道", "上班", "下班", "工作", "学习", "加班", "休息",
    "看书", "洗", "泡", "跑", "散", "逛", "开", "打", "上", "下",
    "拿", "取", "扔", "抽", "去", "来", "回", "躺", "起", "穿",
    "脱", "换", "收", "整", "弄", "搞", "练", "运动", "健身",
)


def _valid_user_presence_location(value: Any) -> bool:
    loc = str(value or "").strip()
    loc = re.sub(
        r"(?:了|啦|呢|啊|吧|呀|哦)+$", "", loc
    ).strip()
    if not loc:
        return False
    if loc in {"哪", "哪儿", "哪里", "这", "那", "这边", "那边"}:
        return False
    hinted = bool(_USER_PRESENCE_PLACE_HINT_RE.search(loc))
    if (
        loc.startswith(_USER_PRESENCE_NON_LOCATION_PREFIXES)
        and not hinted
    ):
        return False
    # A place suffix such as 厅/室 overrides the verb-like prefix filter:
    # "会客厅" starts with "会" but is clearly a place.
    return hinted or len(loc) <= 8


def matches_user_presence_gate(user_text: Any) -> bool:
    """Fast local gate for explicit user location/presence statements."""

    raw = str(user_text or "").strip()
    if not raw:
        return False
    for clause in re.split(r"[，,。！？!?；;\n]+", raw):
        part = clause.strip()
        if not part or _EXCLUSION_RE.search(part):
            continue
        for pattern in (
            _USER_PRESENCE_TRIGGER_RE,
            _USER_PRESENCE_INVITE_RE,
        ):
            for match in pattern.finditer(part):
                if _valid_user_presence_location(match.group("loc")):
                    return True
    return False


_ONSITE_LEAVE_EXCLUDE_RE = re.compile(
    r"(?:(?:别|不要|不许|不用|先别|先不要|千万别|不要再)\s*(?:再)?\s*"
    r"(?:走|离开|回去|回家|出门|撤|出去))"
    r"|(?:等(?:一?会|会儿|下|一下|待会)?\s*(?:我|咱们|我们)?\s*再?\s*"
    r"(?:走|离开|回去|回家|出门|撤|出去))"
    r"|(?:(?:刚才|刚刚|昨天|昨晚|前天|上次|之前|以前|那时|当时)"
    r".{0,8}(?:走|离开|回去|回家|出门|撤|出去))"
    r"|(?:(?:他|她|它|他们|她们|大家|别人|对方|你|你们)\s*"
    r"(?:先|已经|刚刚|刚才|要)?\s*(?:走|离开|回去|回家|出门|撤|出去))"
    r"|(?:(?:走了|离开|撤了|回去了|回家了|出门了)\s*(?:吗|么|没|没有|呢))"
    r"|(?:走的时候|走之前|还没走|还没离开|没走|没有走)"
)

_ONSITE_LEAVE_POSITIVE_RE = re.compile(
    r"(?:"
    r"(?:我|俺|咱)?(?:先|这就|现在|马上|那|那就|那我)?"
    r"(?:走|撤|回去|回宿舍|回办公室|回家|回房间|出门|离开)"
    r"(?:了|啦|吧|咯|呀|喽)"
    r"|(?:我|俺|咱)?(?:先|这就|现在|马上)?"
    r"(?:出去|回宿舍|回办公室|回家|回房间|离开)"
    r"|(?:先|这就)(?:走|撤|回去|出门|出去)"
    r"|(?:离开|撤离|撤出)(?:这里|这儿|现场|这个地方|这)"
    r"|(?:去外面(?:转转|走走|透透气|一下)?)"
    r"|(?:往外走|往外去了?)"
    r"|(?:起身|站起来|转身|推门|开门|抬脚|迈步)"
    r".{0,6}(?:走|离开|出去|出门|往外)"
    r"|(?:回宿舍|回办公室|回家|回房间)(?:了|啦)?"
    r")"
)


def matches_onsite_leave_gate(
    bot_text: Any, scene_action: Any = ""
) -> bool:
    """Fast local gate for explicit self-leaving onsite expressions."""

    combined = f"{bot_text or ''}\n{scene_action or ''}".strip()
    if not combined:
        return False
    for raw_clause in re.split(r"[，,。！!；;\n]+", combined):
        clause = raw_clause.strip()
        if not clause:
            continue
        if "？" in clause or "?" in clause:
            continue
        if _ONSITE_LEAVE_EXCLUDE_RE.search(clause):
            continue
        if _ONSITE_LEAVE_POSITIVE_RE.search(clause):
            return True
    return False


def _extract_content(result: Any) -> str:
    if isinstance(result, str):
        return result
    if isinstance(result, Mapping):
        content = result.get("content")
        if content is not None:
            return str(content)
        message = result.get("message")
        if isinstance(message, Mapping) and message.get("content") is not None:
            return str(message["content"])
        return ""
    content = getattr(result, "content", None)
    if content is not None:
        return str(content)
    return ""


def _parse_json_payload(text: Any) -> dict[str, Any]:
    cleaned = str(text or "").strip()
    if not cleaned:
        return {}
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    parsed: Any = None
    try:
        parsed = json.loads(cleaned)
    except (TypeError, ValueError):
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            try:
                parsed = json.loads(cleaned[start : end + 1])
            except (TypeError, ValueError):
                parsed = None
    if not isinstance(parsed, Mapping):
        return {}
    return dict(parsed)


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value or "").strip().lower()
    return text in {"1", "true", "yes", "on"}


class WorldFallbackExtractor:
    """Regex-gated asynchronous triage fallback for missed world changes."""

    def __init__(
        self,
        actor: Any | None = None,
        *,
        store: Any | None = None,
        world_tools: Any | None = None,
        triage_llm: Any | None = None,
        runtime_config: Any | None = None,
        config: Any | None = None,
        enabled: bool | None = None,
        fallback_enabled: bool | None = None,
        clock: Any | None = None,
    ) -> None:
        self.actor = actor
        self.store = store if store is not None else getattr(
            actor, "store", None
        )
        self.runtime_config = (
            runtime_config
            or config
            or getattr(actor, "runtime_config", None)
        )
        self.world_tools = world_tools
        self.triage_llm = triage_llm
        if enabled is None:
            if self.runtime_config is not None and hasattr(
                self.runtime_config, "world_state_enabled"
            ):
                enabled = bool(
                    getattr(self.runtime_config, "world_state_enabled", False)
                )
            else:
                enabled = bool(
                    getattr(actor, "world_state_enabled", False)
                )
        if fallback_enabled is None:
            if self.runtime_config is not None and hasattr(
                self.runtime_config, "world_fallback_enabled"
            ):
                fallback_enabled = bool(
                    getattr(self.runtime_config, "world_fallback_enabled", False)
                )
            else:
                fallback_enabled = bool(
                    getattr(actor, "world_fallback_enabled", False)
                )
        self.enabled = bool(enabled)
        self.fallback_enabled = bool(fallback_enabled)
        event_extract = getattr(
            self.runtime_config, "world_event_extract_enabled", True
        ) if self.runtime_config is not None else getattr(
            actor, "world_event_extract_enabled", True
        )
        self.event_extract_enabled = bool(event_extract)
        if self.runtime_config is not None and hasattr(
            self.runtime_config,
            "world_user_presence_fallback_enabled",
        ):
            user_presence_fallback = getattr(
                self.runtime_config,
                "world_user_presence_fallback_enabled",
                True,
            )
        else:
            user_presence_fallback = getattr(
                actor,
                "world_user_presence_fallback_enabled",
                True,
            )
        self.user_presence_fallback_enabled = bool(
            user_presence_fallback
        )
        if self.runtime_config is not None and hasattr(
            self.runtime_config,
            "world_onsite_leave_fallback_enabled",
        ):
            onsite_leave_fallback = getattr(
                self.runtime_config,
                "world_onsite_leave_fallback_enabled",
                True,
            )
        else:
            onsite_leave_fallback = getattr(
                actor,
                "world_onsite_leave_fallback_enabled",
                True,
            )
        self.onsite_leave_fallback_enabled = bool(
            onsite_leave_fallback
        )
        self._clock = clock
        self._tasks: set[asyncio.Task[Any]] = set()
        self._task_results: dict[asyncio.Task[Any], Any] = {}
        self.last_task: asyncio.Task[Any] | None = None
        self.last_task_result: Any = None

    @property
    def pending_tasks(self) -> list[asyncio.Task[Any]]:
        return list(self._tasks)

    @property
    def tasks(self) -> list[asyncio.Task[Any]]:
        return list(self._tasks)

    @property
    def background_tasks(self) -> list[asyncio.Task[Any]]:
        return list(self._tasks)

    def _now_ms(self) -> int:
        if callable(self._clock):
            return int(self._clock())
        if isinstance(self._clock, (int, float)):
            return int(self._clock)
        return int(time.time() * 1000)

    def _resolve_triage_llm(self) -> Any:
        if self.triage_llm is not None:
            return self.triage_llm
        if self.actor is not None:
            candidate = getattr(self.actor, "triage_llm", None)
            if candidate is not None:
                return candidate
            candidate = getattr(self.actor, "llm_client", None)
            if candidate is not None:
                return candidate
        return None

    def _resolve_world_tools(self) -> Any:
        if self.world_tools is not None:
            return self.world_tools
        if self.actor is not None:
            candidate = getattr(self.actor, "world_tools", None)
            if candidate is not None:
                self.world_tools = candidate
                return candidate
            self.world_tools = WorldTools(
                self.actor,
                get_adapter=getattr(self.actor, "get_adapter", None),
            )
            return self.world_tools
        return None

    def _audit(
        self,
        detail: Mapping[str, Any],
        *,
        channel_type: str | None = None,
        channel_id: str | None = None,
    ) -> None:
        if self.store is None:
            return
        try:
            self.store.record_audit(
                "world_fallback",
                channel_type=channel_type,
                channel_id=channel_id,
                detail=dict(detail),
            )
        except Exception:  # noqa: BLE001, S110
            pass

    @staticmethod
    def _last_user_event(ctx: Any) -> dict[str, Any]:
        events = getattr(ctx, "batch_events", None)
        if not isinstance(events, list):
            return {}
        for event in reversed(events):
            sender_type = ""
            if isinstance(event, Mapping):
                sender_type = str(
                    event.get("sender_type")
                    or event.get("senderType")
                    or ""
                )
            else:
                sender_type = str(
                    getattr(event, "sender_type", "")
                    or getattr(event, "senderType", "")
                    or ""
                )
            if sender_type.strip().lower() != "user":
                continue
            if isinstance(event, Mapping):
                return {
                    "text": str(
                        event.get("content")
                        or event.get("text")
                        or ""
                    ),
                    "sender_id": str(
                        event.get("sender_id")
                        or event.get("senderId")
                        or ""
                    ),
                    "source_message_id": event.get("external_msg_id")
                    or event.get("externalMsgId")
                    or event.get("id"),
                }
            return {
                "text": str(
                    getattr(event, "content", "")
                    or getattr(event, "text", "")
                    or ""
                ),
                "sender_id": str(
                    getattr(event, "sender_id", "")
                    or getattr(event, "senderId", "")
                    or ""
                ),
                "source_message_id": getattr(event, "external_msg_id", None)
                or getattr(event, "externalMsgId", None),
            }
        return {}

    @staticmethod
    def _build_triage_messages(
        bot_text: str, user_text: str, actor: Any = None
    ) -> list[dict[str, Any]]:
        system_prompt = (
            "你是世界状态漏报判别器。只输出严格 JSON，不要解释或 markdown。"
            "只判断本轮是否发生了『此刻真实状态变化』：仅限第一人称即时自述"
            "或用户亲口说出的当前近况；回忆、假设、远期计划、第三人称不算。"
            "输出 schema：{"
            "\"has_real_state_change\": bool, "
            "\"subject\": \"self\"|\"user\"|\"none\", "
            "\"location\": str, \"activity\": str, "
            "\"tier\": \"transient\"|\"activity\"|\"stable\", "
            "\"ttl_minutes\": int, \"reason\": str"
            "}。没有真实变化时 subject 填 none、数组/地点留空。"
        )
        user_prompt = (
            f"Bot 刚发出的回复：{str(bot_text or '')[:1200]}\n"
            f"用户最近的消息：{str(user_text or '')[:1200]}\n"
            "请只输出 JSON 判别结果。"
        )
        _ = actor
        return [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

    async def _call_triage_llm(
        self, llm: Any, messages: list[dict[str, Any]]
    ) -> Any:
        model_override = ""
        if self.actor is not None:
            llm_config = getattr(self.actor, "llm_config", None)
            model_override = str(
                getattr(llm_config, "triage_model", "") or ""
            ).strip()
        if not model_override:
            model_override = str(
                getattr(llm, "triage_model", "") or ""
            ).strip()
        desired: dict[str, Any] = {
            "json_mode": True,
            "max_tokens": 1536,
        }
        if model_override:
            desired["model_override"] = model_override
        complete = getattr(llm, "complete", None)
        if not callable(complete):
            return None
        call_kwargs: dict[str, Any] = dict(desired)
        try:
            signature = inspect.signature(complete)
            has_varkw = any(
                param.kind == inspect.Parameter.VAR_KEYWORD
                for param in signature.parameters.values()
            )
            if not has_varkw:
                accepted = set(signature.parameters.keys())
                call_kwargs = {
                    key: value
                    for key, value in desired.items()
                    if key in accepted
                }
        except (TypeError, ValueError):
            call_kwargs = dict(desired)
        attempts: list[dict[str, Any]] = [call_kwargs]
        fallback_kwargs = {
            key: value
            for key, value in call_kwargs.items()
            if key != "max_tokens"
        }
        if fallback_kwargs != call_kwargs:
            attempts.append(fallback_kwargs)
        if "model_override" in fallback_kwargs:
            attempts.append(
                {
                    key: value
                    for key, value in fallback_kwargs.items()
                    if key != "model_override"
                }
            )
        attempts.append({})
        last_type_error: TypeError | None = None
        for kwargs in attempts:
            try:
                result = complete(messages, **kwargs)
                if inspect.isawaitable(result):
                    result = await result
                return result
            except TypeError as exc:
                last_type_error = exc
                continue
        if last_type_error is not None:
            raise last_type_error
        return None

    @staticmethod
    def _validate_triage_payload(
        payload: Mapping[str, Any],
    ) -> dict[str, Any] | None:
        if not _as_bool(payload.get("has_real_state_change")):
            return None
        subject = str(payload.get("subject") or "none").strip().lower()
        if subject not in {"self", "user"}:
            return None
        location = " ".join(
            str(payload.get("location") or "").split()
        ).strip()
        activity = " ".join(
            str(payload.get("activity") or "").split()
        ).strip()
        if not location or not activity:
            return None
        tier = str(payload.get("tier") or "activity").strip().lower()
        if tier not in {"transient", "activity", "stable"}:
            tier = "activity"
        ttl_raw = payload.get("ttl_minutes", payload.get("ttlMinutes"))
        ttl: int | None = None
        if ttl_raw is not None and not isinstance(ttl_raw, bool):
            try:
                ttl = int(ttl_raw)
            except (TypeError, ValueError):
                ttl = None
        if ttl is not None and ttl <= 0:
            ttl = None
        return {
            "subject": subject,
            "location": location,
            "activity": activity,
            "tier": tier,
            "ttl_minutes": ttl,
            "reason": str(payload.get("reason") or "")[:200],
        }

    @staticmethod
    def _filter_kwargs_for_callable(
        method: Any, kwargs: dict[str, Any]
    ) -> dict[str, Any]:
        try:
            signature = inspect.signature(method)
        except (TypeError, ValueError):
            return kwargs
        params = signature.parameters
        if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
            return kwargs
        filtered: dict[str, Any] = {}
        accepted = set(params.keys())
        for key, value in kwargs.items():
            if key in accepted:
                filtered[key] = value
                continue
            snake = re.sub(r"([A-Z])", lambda m: "_" + m.group(1).lower(), key)
            if snake in accepted:
                filtered[snake] = value
        return filtered

    async def _invoke_world_tool(
        self,
        world_tools: Any,
        method_name: str,
        kwargs: dict[str, Any],
    ) -> Any:
        method = getattr(world_tools, method_name, None)
        if not callable(method):
            return None
        filtered = self._filter_kwargs_for_callable(method, kwargs)
        try:
            result = method(**filtered)
            if inspect.isawaitable(result):
                result = await result
            return result
        except TypeError:
            try:
                result = method(**kwargs)
                if inspect.isawaitable(result):
                    result = await result
                return result
            except Exception:  # noqa: BLE001
                return None
        except Exception:  # noqa: BLE001
            return None

    def _fallback_ctx(
        self,
        captured: Mapping[str, Any],
        original_ctx: Any = None,
    ) -> Any:
        try:
            from .tool_registry import TurnContext

            return TurnContext(
                channel_type=str(
                    captured.get("channel_type")
                    or getattr(original_ctx, "channel_type", "")
                    or "cli"
                ),
                channel_id=str(
                    captured.get("conversation_id")
                    or getattr(original_ctx, "channel_id", "")
                    or "terminal"
                ),
                channel_label=str(
                    getattr(original_ctx, "channel_label", "") or "世界状态补录"
                ),
                batch_events=list(
                    getattr(original_ctx, "batch_events", []) or []
                ),
                social_context=dict(
                    getattr(original_ctx, "social_context", {}) or {}
                ),
                mandatory_reply=False,
            )
        except Exception:  # noqa: BLE001
            return original_ctx

    def _find_chat_adapter(self) -> Any:
        actor = self.actor
        if actor is None:
            return None
        adapters = getattr(actor, "adapters", None) or {}
        if isinstance(adapters, Mapping):
            for key in ("catchat", "clawchat"):
                if adapters.get(key) is not None:
                    return adapters[key]
            if len(adapters) == 1:
                return next(iter(adapters.values()))
        getter = getattr(actor, "get_adapter", None)
        if callable(getter):
            try:
                return getter("catchat", None)
            except Exception:  # noqa: BLE001
                return None
        return None

    def _is_world_chat_context(
        self, ctx: Any, explicit_kind: str | None = None
    ) -> bool:
        if str(explicit_kind or "").strip().lower() == "world":
            return True
        if ctx is None:
            return False
        for attr in ("conversation_kind", "conversationKind", "channel_kind"):
            value = getattr(ctx, attr, None)
            if str(value or "").strip().lower() == "world":
                return True
        social = getattr(ctx, "social_context", None)
        if isinstance(social, Mapping):
            for key in (
                "conversation_kind",
                "conversationKind",
                "channel_kind",
            ):
                if str(social.get(key) or "").strip().lower() == "world":
                    return True
        events = getattr(ctx, "batch_events", None)
        if isinstance(events, list):
            for event in events:
                meta: Mapping[str, Any] = {}
                if isinstance(event, Mapping):
                    raw_meta = event.get("meta") or event.get("meta_json")
                else:
                    raw_meta = getattr(event, "meta", None) or getattr(
                        event, "meta_json", None
                    )
                if isinstance(raw_meta, Mapping):
                    meta = raw_meta
                elif isinstance(raw_meta, str) and raw_meta.strip():
                    try:
                        parsed = json.loads(raw_meta)
                        if isinstance(parsed, Mapping):
                            meta = parsed
                    except (TypeError, ValueError):
                        meta = {}
                for key in (
                    "conversation_kind",
                    "conversationKind",
                ):
                    if str(meta.get(key) or "").strip().lower() == "world":
                        return True
        adapter = self._find_chat_adapter()
        conv_id = str(getattr(ctx, "channel_id", "") or "")
        if adapter is not None and conv_id:
            kinds = getattr(adapter, "_conversation_kinds", None)
            if isinstance(kinds, Mapping) and str(
                kinds.get(conv_id) or ""
            ).strip().lower() == "world":
                return True
            if str(
                getattr(adapter, "conversation_kind", "") or ""
            ).strip().lower() == "world":
                return True
        label = str(getattr(ctx, "channel_label", "") or "")
        return bool("现场临时群" in label or "群聊「📍" in label)

    def _is_ordinary_group_context(
        self, ctx: Any, explicit_kind: str | None = None
    ) -> bool:
        if self._is_world_chat_context(ctx, explicit_kind):
            return False
        channel_type = (
            str(getattr(ctx, "channel_type", "") or "")
            if ctx is not None
            else ""
        )
        # A group that is not explicitly a world chat is an ordinary group.
        return is_group_channel(channel_type)

    @staticmethod
    def _member_identity_values(member: Any) -> tuple[str, str]:
        if not isinstance(member, Mapping):
            return "", ""
        profile = member.get("profile")
        profile_map = profile if isinstance(profile, Mapping) else member
        actor_id = str(
            profile_map.get("id")
            or member.get("actorId")
            or member.get("actor_id")
            or member.get("memberId")
            or member.get("member_id")
            or ""
        ).strip()
        actor_name = str(
            profile_map.get("displayName")
            or profile_map.get("display_name")
            or profile_map.get("name")
            or member.get("displayName")
            or member.get("display_name")
            or ""
        ).strip()
        return actor_id, actor_name

    def _is_physical_copresence_context(
        self, ctx: Any, world_view: Any = None
    ) -> bool:
        view: Mapping[str, Any] | None = None
        if isinstance(world_view, Mapping):
            view = world_view
        else:
            social = (
                getattr(ctx, "social_context", None) if ctx is not None else None
            )
            if isinstance(social, Mapping):
                for key in ("world_view", "worldView"):
                    if isinstance(social.get(key), Mapping):
                        view = social[key]
                        break
            if view is None:
                adapter = self._find_chat_adapter()
                for attr in ("world_view", "_world_view_cache"):
                    candidate = getattr(adapter, attr, None)
                    if isinstance(candidate, Mapping):
                        view = candidate
                        break
            if view is None and self.actor is not None:
                for attr in ("world_view", "_world_view_cache"):
                    candidate = getattr(self.actor, attr, None)
                    if isinstance(candidate, Mapping):
                        view = candidate
                        break
        if not isinstance(view, Mapping) or not view:
            return False
        physical_scene = view.get("physicalScene", view.get("physical_scene"))
        if not isinstance(physical_scene, Mapping):
            compat = view.get("scene")
            if isinstance(compat, Mapping) and str(
                compat.get("mode") or "physical"
            ).strip().lower() != "virtual":
                physical_scene = compat
        view_self = view.get("self")
        view_self_id = ""
        if isinstance(view_self, Mapping):
            view_self_id = str(
                view_self.get("actorId")
                or view_self.get("actor_id")
                or view_self.get("id")
                or ""
            ).strip()
        self_bot_id = ""
        if self.actor is not None:
            self_bot_id = str(
                getattr(self.actor, "bot_id", "")
                or getattr(
                    getattr(self.actor, "bot_config", None), "id", ""
                )
                or ""
            ).strip()
        companions: list[Any] = []
        if isinstance(physical_scene, Mapping):
            raw = physical_scene.get("companions")
            if isinstance(raw, list):
                companions.extend(raw)
            members = physical_scene.get("members")
            if isinstance(members, list):
                companions.extend(members)
        for key in ("physicalCompanions", "physical_companions"):
            raw = view.get(key)
            if isinstance(raw, list):
                companions.extend(raw)
        companion_ids: set[str] = set()
        companion_names: set[str] = set()
        for item in companions:
            if isinstance(item, Mapping):
                cid = str(
                    item.get("actorId")
                    or item.get("actor_id")
                    or item.get("id")
                    or ""
                ).strip()
                cname = str(
                    item.get("displayName")
                    or item.get("display_name")
                    or item.get("name")
                    or ""
                ).strip()
            else:
                cid = ""
                cname = str(item or "").strip()
            if cid and (
                cid == view_self_id or (self_bot_id and cid == self_bot_id)
            ):
                continue
            if cid:
                companion_ids.add(cid)
            if cname:
                companion_names.add(cname)
        if not companion_ids and not companion_names:
            return False
        conv_id = str(getattr(ctx, "channel_id", "") or "")
        members: list[Any] = []
        if ctx is not None:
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
                        members = list(candidate)
                        break
            if not members:
                events = getattr(ctx, "batch_events", None)
                if isinstance(events, list):
                    for event in reversed(events):
                        meta: Mapping[str, Any] = {}
                        if isinstance(event, Mapping):
                            raw_meta = event.get("meta") or event.get(
                                "meta_json"
                            )
                        else:
                            raw_meta = getattr(event, "meta", None) or getattr(
                                event, "meta_json", None
                            )
                        if isinstance(raw_meta, Mapping):
                            meta = raw_meta
                        elif isinstance(raw_meta, str) and raw_meta.strip():
                            try:
                                parsed = json.loads(raw_meta)
                                if isinstance(parsed, Mapping):
                                    meta = parsed
                            except (TypeError, ValueError):
                                meta = {}
                        candidate = meta.get("members")
                        conv = meta.get("conversation")
                        if isinstance(conv, Mapping):
                            candidate = conv.get("members") or candidate
                        if isinstance(candidate, list):
                            members = list(candidate)
                            break
        adapter = self._find_chat_adapter()
        if not members and adapter is not None and conv_id:
            cache = getattr(adapter, "_conversation_members", None)
            if isinstance(cache, Mapping) and isinstance(
                cache.get(conv_id), list
            ):
                members = list(cache[conv_id] or [])
        matched = False
        for member in members:
            mid, mname = self._member_identity_values(member)
            if mid and (
                mid == view_self_id
                or (self_bot_id and mid == self_bot_id)
            ):
                continue
            if mid and mid in companion_ids:
                matched = True
                break
            if mname and mname in companion_names:
                matched = True
                break
        if not matched and ctx is not None:
            last_user = self._last_user_event(ctx)
            sender_id = str(last_user.get("sender_id") or "").strip()
            if sender_id and sender_id in companion_ids:
                matched = True
        return matched

    @staticmethod
    def _scene_target_values(value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            return [value.strip()] if value.strip() else []
        if isinstance(value, (list, tuple, set)):
            return [
                str(item).strip()
                for item in value
                if str(item or "").strip()
            ]
        return [str(value).strip()] if str(value or "").strip() else []

    async def _resolve_scene_targets(
        self, world_tools: Any, ctx: Any, raw_targets: Any
    ) -> list[str]:
        targets = self._scene_target_values(raw_targets)
        if not targets:
            return []
        resolver = getattr(world_tools, "_resolve_targets", None)
        resolved: Any = []
        if callable(resolver):
            try:
                resolved = resolver(ctx, targets)
                if inspect.isawaitable(resolved):
                    resolved = await resolved
            except Exception:  # noqa: BLE001
                resolved = []
        keys: list[str] = []
        if isinstance(resolved, list):
            for item in resolved:
                if not isinstance(item, Mapping):
                    continue
                actor_type = str(
                    item.get("actorType")
                    or item.get("actor_type")
                    or ""
                ).strip().lower()
                actor_id = str(
                    item.get("actorId")
                    or item.get("actor_id")
                    or ""
                ).strip()
                if actor_type in {"user", "bot"} and actor_id:
                    key = f"{actor_type}:{actor_id}"
                    if key not in keys:
                        keys.append(key)
        if not keys:
            for text in targets:
                if ":" not in text:
                    continue
                actor_type, actor_id = text.split(":", 1)
                actor_type = actor_type.strip().lower()
                actor_id = actor_id.strip()
                if actor_type in {"user", "bot"} and actor_id:
                    key = f"{actor_type}:{actor_id}"
                    if key not in keys:
                        keys.append(key)
        return keys

    @staticmethod
    def _build_scene_action_messages(
        bot_text: str,
        user_text: str,
        channel_label: str = "",
        include_leave: bool = False,
        current_self_action: str = "",
        participant_names: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        leave_schema = (
            ", \"is_leaving\": bool, \"leave_destination\": str"
            if include_leave
            else ""
        )
        leave_hint = (
            "同时判断 Bot 是否明确要离开当前现场（is_leaving）；"
            "若提到明确去处则写入 leave_destination，否则留空。"
            if include_leave
            else ""
        )
        system = (
            "你是现场可观察动作提取器。只输出严格 JSON，不要解释或 markdown。"
            "只提取 Bot 自己在当前物理现场发起、可被同地他人亲眼看见的客观动作、神态或互动状态；"
            "【客观简短格式】将任何第一/第二/第三人称叙事转写为简洁客观短语，"
            "严禁出现任何代词（「我」「你」「您」「他」「她」「他们」「她们」「你们」「对方」），"
            "严禁故事性/抒情式长句"
            "（例如把「放下筷子，捏了颗草莓递到他嘴边」改写为「放下筷子，捏了颗草莓递到王同学嘴边」，"
            "把「头靠在他肩上」改写为「头靠在王同学肩上」）；"
            "涉及对象时必须使用在场人物真实名字并写入 targets（系统会自动在前面加上 Bot 自己的名字）。"
            "【单状态可追加】每人只维持一条当前现场状态：如果提供了 Bot 当前已有现场状态，"
            "且本轮只是在原动作上追加细节、动作或神态（如原状态「坐在椅子上」→「坐在椅子上看着手机」→"
            "「坐在椅子上看着手机，伤心的表情」），请输出追加合并后的完整简洁状态；"
            "若已彻底切换为新姿势/新动作（如站起身去倒水），则直接输出新状态。"
            "严禁写入自己或他人的心理活动、内心独白、情绪想法（如“心里一紧”“暗想”“觉得”），"
            "严禁把说出口的对话台词写进 description，不替别人写反应，不编造未发生动作。"
            "普通网聊、比喻或没有明确可观察身体动作时填 false。"
            f"{leave_hint}"
            "输出 schema：{"
            "\"has_scene_action\": bool, \"description\": str, "
            "\"targets\": [str], \"kind\": \"ongoing\"|\"instant\", "
            "\"duration_seconds\": int, \"reason\": str"
            f"{leave_schema}"
            "}。"
        )
        extra_lines: list[str] = []
        clean_current = " ".join(str(current_self_action or "").split()).strip()
        if clean_current:
            extra_lines.append(f"Bot 当前已有现场状态：{clean_current}")
        names = [
            str(n).strip()
            for n in (participant_names or [])
            if str(n or "").strip()
        ]
        if names:
            extra_lines.append(f"在场人物名字：{'、'.join(names[:8])}")
        extra_block = ("\n".join(extra_lines) + "\n") if extra_lines else ""
        user = (
            f"Bot 刚发出的消息：{str(bot_text or '')[:1200]}\n"
            f"对方最近的消息：{str(user_text or '')[:1200]}\n"
            f"所在会话：{channel_label or '现场'}\n"
            f"{extra_block}"
            "只输出 JSON 提取结果。"
        )
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]

    @staticmethod
    def _extract_onsite_leave_payload(
        payload: Mapping[str, Any],
    ) -> tuple[bool, str | None]:
        is_leaving = _as_bool(
            payload.get(
                "is_leaving",
                payload.get("isLeaving", False),
            )
        )
        destination = " ".join(
            str(
                payload.get("leave_destination")
                or payload.get("leaveDestination")
                or ""
            ).split()
        ).strip()[:40]
        if not is_leaving:
            return False, None
        return True, destination or None

    @staticmethod
    def _build_onsite_leave_messages(
        bot_text: str,
        user_text: str,
        scene_action: str,
        channel_label: str = "",
    ) -> list[dict[str, Any]]:
        system = (
            "你是现场群离场判定器。只输出严格 JSON，不要解释或 markdown。"
            "只判断 Bot 本人此刻是否明确要离开当前现场；"
            "若已说明目的地，提取简短 leave_destination，否则留空。"
            "反讽、转述他人、回忆、假设、安抚对方别走都不算离场。"
            "输出 schema：{\"is_leaving\": bool, "
            "\"leave_destination\": str, \"reason\": str}。"
        )
        user = (
            f"Bot 刚发出的消息：{str(bot_text or '')[:1200]}\n"
            f"Bot 的现场动作：{str(scene_action or '')[:400]}\n"
            f"对方最近的消息：{str(user_text or '')[:800]}\n"
            f"所在会话：{channel_label or '现场'}\n"
            "只输出 JSON 提取结果。"
        )
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]

    @staticmethod
    def _validate_scene_action_payload(
        payload: Mapping[str, Any],
    ) -> dict[str, Any] | None:
        has_flag = payload.get(
            "has_scene_action",
            payload.get("hasSceneAction", payload.get("has_action")),
        )
        description = ""
        for key in (
            "description",
            "action",
            "scene_action",
            "sceneAction",
            "text",
        ):
            value = payload.get(key)
            if value is not None and str(value).strip():
                description = " ".join(str(value).split()).strip()
                break
        if has_flag is False:
            return None
        if has_flag is None and not description:
            return None
        if has_flag is not None and not _as_bool(has_flag):
            return None
        if not description:
            return None
        raw_targets: Any = None
        for key in (
            "targets",
            "target_names",
            "targetNames",
            "scene_action_targets",
            "sceneActionTargets",
            "target_ids",
        ):
            if payload.get(key) is not None:
                raw_targets = payload.get(key)
                break
        targets = (
            [str(item).strip() for item in raw_targets if str(item or "").strip()]
            if isinstance(raw_targets, (list, tuple, set))
            else (
                [str(raw_targets).strip()]
                if isinstance(raw_targets, str) and raw_targets.strip()
                else []
            )
        )
        kind = str(payload.get("kind") or "ongoing").strip().lower()
        if kind not in {"ongoing", "instant"}:
            kind = "ongoing"
        duration: int | None = None
        raw_duration = payload.get(
            "duration_seconds", payload.get("durationSeconds")
        )
        if raw_duration is not None and not isinstance(raw_duration, bool):
            try:
                duration = int(raw_duration)
            except (TypeError, ValueError):
                duration = None
        return {
            "description": description[:80],
            "targets": targets,
            "kind": kind,
            "duration_seconds": duration,
            "reason": str(payload.get("reason") or "")[:200],
        }

    async def _apply_onsite_leave_update(
        self,
        captured: Mapping[str, Any],
        world_tools: Any,
        fallback_ctx: Any,
        destination: str | None,
    ) -> dict[str, Any]:
        channel_type = captured.get("channel_type")
        channel_id = captured.get("conversation_id")
        turn_start_ms = captured.get("turn_start_ms")
        kwargs: dict[str, Any] = {
            "if_not_updated_since": turn_start_ms,
            "source": "fallback",
            "ctx": fallback_ctx,
        }
        if destination:
            kwargs["movement_state"] = "en_route"
            kwargs["destination"] = destination
        else:
            kwargs["scene_action"] = "leave"
        result = await self._invoke_world_tool(
            world_tools, "update_my_presence", kwargs
        )
        ignored = bool(
            isinstance(result, Mapping) and result.get("ignored")
        )
        applied = bool(
            isinstance(result, Mapping)
            and result.get("ok") is not False
            and not ignored
        )
        detail = {
            "status": (
                "ignored"
                if ignored
                else ("applied" if applied else "not_applied")
            ),
            "action": "onsite_leave_fallback",
            "destination": destination or None,
            "if_not_updated_since": turn_start_ms,
            "source": "fallback",
            "gate": True,
            "applied": applied,
            "ignored": ignored,
            "result": (
                dict(result) if isinstance(result, Mapping) else result
            ),
        }
        self._audit(
            detail,
            channel_type=channel_type,
            channel_id=channel_id,
        )
        return detail

    @staticmethod
    def _include_leave_in_schema(captured: Mapping[str, Any]) -> bool:
        return bool(captured.get("include_onsite_leave"))

    async def _run_onsite_leave_fallback(
        self, captured: dict[str, Any]
    ) -> dict[str, Any]:
        channel_type = captured.get("channel_type")
        channel_id = captured.get("conversation_id")
        llm = self._resolve_triage_llm()
        if llm is None:
            detail = {
                "status": "skipped_no_llm",
                "action": "onsite_leave_fallback",
                "gate": True,
                "applied": False,
            }
            self._audit(
                detail,
                channel_type=channel_type,
                channel_id=channel_id,
            )
            return detail
        runner = EphemeralContextRunner(
            actor=self.actor,
            store=self.store,
            triage_llm=llm,
            timeout_seconds=15.0,
        )
        messages = self._build_onsite_leave_messages(
            str(captured.get("bot_text") or ""),
            str(captured.get("user_text") or ""),
            str(captured.get("last_scene_action") or ""),
            str(captured.get("channel_label") or ""),
        )
        try:
            raw = await runner.decide(
                messages[0]["content"],
                messages[1]["content"],
                max_tokens=1536,
                purpose="onsite_leave_fallback",
            )
        except Exception as exc:  # noqa: BLE001
            detail = {
                "status": "error",
                "stage": "onsite_leave_llm",
                "action": "onsite_leave_fallback",
                "error": str(exc),
                "error_type": type(exc).__name__,
                "gate": True,
                "applied": False,
            }
            self._audit(
                detail,
                channel_type=channel_type,
                channel_id=channel_id,
            )
            return detail
        parsed = dict(raw) if isinstance(raw, Mapping) else {}
        is_leaving, destination = (
            self._extract_onsite_leave_payload(parsed)
        )
        if not is_leaving:
            detail = {
                "status": "no_leave",
                "action": "onsite_leave_fallback",
                "gate": True,
                "applied": False,
                "reason": str(parsed.get("reason") or "")[:200],
            }
            self._audit(
                detail,
                channel_type=channel_type,
                channel_id=channel_id,
            )
            return detail
        world_tools = self._resolve_world_tools()
        if world_tools is None:
            detail = {
                "status": "skipped_no_world_tools",
                "action": "onsite_leave_fallback",
                "gate": True,
                "applied": False,
            }
            self._audit(
                detail,
                channel_type=channel_type,
                channel_id=channel_id,
            )
            return detail
        fallback_ctx = self._fallback_ctx(
            captured, captured.get("ctx")
        )
        return await self._apply_onsite_leave_update(
            captured, world_tools, fallback_ctx, destination
        )

    async def _run_scene_action_extraction(
        self, captured: dict[str, Any]
    ) -> dict[str, Any]:
        channel_type = captured.get("channel_type")
        channel_id = captured.get("conversation_id")
        llm = self._resolve_triage_llm()
        if llm is None:
            detail = {
                "status": "skipped_no_llm",
                "action": "extract_scene_action",
                "gate": True,
            }
            self._audit(
                detail,
                channel_type=channel_type,
                channel_id=channel_id,
            )
            return detail
        include_leave = self._include_leave_in_schema(captured)
        runner = EphemeralContextRunner(
            actor=self.actor,
            store=self.store,
            triage_llm=llm,
            timeout_seconds=15.0,
        )
        messages = self._build_scene_action_messages(
            str(captured.get("bot_text") or ""),
            str(captured.get("user_text") or ""),
            str(captured.get("channel_label") or ""),
            include_leave=include_leave,
            current_self_action=str(
                captured.get("current_self_scene_action") or ""
            ),
            participant_names=list(
                captured.get("participant_names") or []
            ),
        )
        try:
            raw = await runner.decide(
                messages[0]["content"],
                messages[1]["content"],
                max_tokens=1536,
                purpose="scene_action_extract",
            )
        except Exception as exc:  # noqa: BLE001
            detail = {
                "status": "error",
                "stage": "scene_action_llm",
                "action": "extract_scene_action",
                "error": str(exc),
                "error_type": type(exc).__name__,
                "gate": True,
            }
            self._audit(
                detail,
                channel_type=channel_type,
                channel_id=channel_id,
            )
            return detail
        parsed = dict(raw) if isinstance(raw, Mapping) else {}
        is_leaving, leave_destination = (
            self._extract_onsite_leave_payload(parsed)
            if include_leave
            else (False, None)
        )
        validated = self._validate_scene_action_payload(parsed)
        if validated is None and not is_leaving:
            detail = {
                "status": "no_scene_action",
                "action": "extract_scene_action",
                "gate": True,
                "applied": False,
            }
            self._audit(
                detail,
                channel_type=channel_type,
                channel_id=channel_id,
            )
            return detail
        world_tools = self._resolve_world_tools()
        if world_tools is None:
            detail = {
                "status": "skipped_no_world_tools",
                "action": "extract_scene_action",
                "gate": True,
                "applied": False,
            }
            self._audit(
                detail,
                channel_type=channel_type,
                channel_id=channel_id,
            )
            return detail
        fallback_ctx = self._fallback_ctx(
            captured, captured.get("ctx")
        )
        if validated is not None:
            target_keys = await self._resolve_scene_targets(
                world_tools, fallback_ctx, validated["targets"]
            )
            occurred_value = int(
                captured.get("occurred_at")
                or captured.get("turn_start_ms")
                or self._now_ms()
            )
            source_message_id = (
                captured.get("event_source_message_id") or None
            )
            fields: dict[str, Any] = {
                "conversationId": str(
                    captured.get("conversation_id") or ""
                ),
                "occurredAt": occurred_value,
                "description": validated["description"],
                "targetIds": target_keys,
                "kind": validated["kind"],
                "source": "fallback",
            }
            if source_message_id:
                fields["sourceMessageId"] = str(source_message_id)
            if validated["duration_seconds"] is not None:
                fields["durationSeconds"] = int(
                    validated["duration_seconds"]
                )
            invoke = getattr(world_tools, "_invoke_adapter", None)
            result: Any = None
            if callable(invoke):
                try:
                    result = invoke(
                        fallback_ctx,
                        "report_world_event",
                        _with_snake_aliases(fields),
                    )
                    if inspect.isawaitable(result):
                        result = await result
                except Exception as exc:  # noqa: BLE001
                    result = {"ok": False, "error": str(exc)}
            applied = bool(
                isinstance(result, Mapping)
                and result.get("ok") is not False
                and not result.get("ignored")
            )
            detail = {
                "status": "applied" if applied else "not_applied",
                "action": "extract_scene_action",
                "description": validated["description"],
                "targets": target_keys,
                "kind": validated["kind"],
                "occurred_at": occurred_value,
                "source_message_id": source_message_id,
                "reason": validated["reason"],
                "gate": True,
                "applied": applied,
                "result": (
                    dict(result) if isinstance(result, Mapping) else result
                ),
            }
        else:
            detail = {
                "status": "no_scene_action",
                "action": "extract_scene_action",
                "gate": True,
                "applied": False,
            }
        if is_leaving:
            leave_detail = await self._apply_onsite_leave_update(
                captured,
                world_tools,
                fallback_ctx,
                leave_destination,
            )
            detail["is_leaving"] = True
            detail["leave"] = leave_detail
            if leave_detail.get("applied"):
                detail["status"] = "applied"
                detail["applied"] = True
            elif validated is None and detail.get("status") == (
                "no_scene_action"
            ):
                detail["status"] = str(
                    leave_detail.get("status") or "not_applied"
                )
        self._audit(
            detail,
            channel_type=channel_type,
            channel_id=channel_id,
        )
        return detail

    async def _run_user_presence_fallback(
        self, captured: dict[str, Any]
    ) -> dict[str, Any]:
        channel_type = captured.get("channel_type")
        channel_id = captured.get("conversation_id")
        llm = self._resolve_triage_llm()
        if llm is None:
            detail = {
                "status": "skipped_no_llm",
                "action": "user_presence_fallback",
                "gate": True,
            }
            self._audit(
                detail,
                channel_type=channel_type,
                channel_id=channel_id,
            )
            return detail
        runner = EphemeralContextRunner(
            actor=self.actor,
            store=self.store,
            triage_llm=llm,
        )
        system = (
            "你是用户位置同步提取器。只输出严格 JSON，不要解释或 markdown。"
            "只根据用户本人明确说出的此刻所在地点、刚到哪、正要去哪或离开哪，"
            "以及“来 X 找我 / 到 X 等我 / 回 X 找我”这类表明用户此刻就在 X 的表达，"
            "提取用户当前位置变化；普通闲聊、回忆、假设或计划不算。"
            "若用户只说了地点没说具体动作，activity 可填“在这里”或“等人”。"
            "输出 schema：{"
            "\"has_user_presence\": bool, "
            "\"presence_action\": \"present\"|\"depart\"|\"leave\", "
            "\"location\": str, \"activity\": str, "
            "\"destination\": str, \"reason\": str"
            "}。"
        )
        user = (
            f"用户消息：{str(captured.get('user_text') or '')[:1200]}\n"
            f"Bot 回复：{str(captured.get('bot_text') or '')[:600]}\n"
            "只输出 JSON 提取结果。"
        )
        try:
            payload = await runner.decide(
                system,
                user,
                max_tokens=1536,
                purpose="world_user_presence_fallback",
            )
        except Exception as exc:  # noqa: BLE001 - background fallback
            detail = {
                "status": "error",
                "action": "user_presence_fallback",
                "error": str(exc),
                "error_type": type(exc).__name__,
                "gate": True,
            }
            self._audit(
                detail,
                channel_type=channel_type,
                channel_id=channel_id,
            )
            return detail
        if not isinstance(payload, Mapping):
            detail = {
                "status": "no_user_presence",
                "action": "user_presence_fallback",
                "gate": True,
                "applied": False,
            }
            self._audit(
                detail,
                channel_type=channel_type,
                channel_id=channel_id,
            )
            return detail
        has_flag = payload.get(
            "has_user_presence",
            payload.get(
                "hasUserPresence",
                payload.get(
                    "has_real_state_change",
                    payload.get("hasRealStateChange"),
                ),
            ),
        )
        if has_flag is not None and not _as_bool(has_flag):
            detail = {
                "status": "no_user_presence",
                "action": "user_presence_fallback",
                "gate": True,
                "applied": False,
            }
            self._audit(
                detail,
                channel_type=channel_type,
                channel_id=channel_id,
            )
            return detail
        subject = str(payload.get("subject") or "").strip().lower()
        if subject and subject not in {"user", "none"}:
            detail = {
                "status": "no_user_presence",
                "action": "user_presence_fallback",
                "gate": True,
                "applied": False,
            }
            self._audit(
                detail,
                channel_type=channel_type,
                channel_id=channel_id,
            )
            return detail
        action_raw = str(
            payload.get("presence_action")
            or payload.get("presenceAction")
            or payload.get("action")
            or "present"
        ).strip().lower()
        if action_raw in {"arrive", "arrived", "present"}:
            action_value = "present"
        elif action_raw in {"depart", "departing", "en_route", "leave_for"}:
            action_value = "depart"
        elif action_raw == "leave":
            action_value = "leave"
        else:
            action_value = "present"
        location = " ".join(
            str(payload.get("location") or "").split()
        ).strip()
        activity = " ".join(
            str(payload.get("activity") or "").split()
        ).strip()
        destination = " ".join(
            str(payload.get("destination") or "").split()
        ).strip()
        if action_value == "present":
            if not location:
                location = destination
            if not location:
                detail = {
                    "status": "no_user_presence",
                    "action": "user_presence_fallback",
                    "gate": True,
                    "applied": False,
                }
                self._audit(
                    detail,
                    channel_type=channel_type,
                    channel_id=channel_id,
                )
                return detail
            if not activity:
                activity = "在场"
        elif action_value == "depart":
            if not destination:
                destination = location
            if not location:
                location = destination
            if not location and not destination:
                detail = {
                    "status": "no_user_presence",
                    "action": "user_presence_fallback",
                    "gate": True,
                    "applied": False,
                }
                self._audit(
                    detail,
                    channel_type=channel_type,
                    channel_id=channel_id,
                )
                return detail
            if not activity:
                activity = "在路上"
        world_tools = self._resolve_world_tools()
        if world_tools is None:
            detail = {
                "status": "skipped_no_world_tools",
                "action": "user_presence_fallback",
                "gate": True,
                "applied": False,
            }
            self._audit(
                detail,
                channel_type=channel_type,
                channel_id=channel_id,
            )
            return detail
        fallback_ctx = self._fallback_ctx(
            captured, captured.get("ctx")
        )
        kwargs: dict[str, Any] = {
            "user_id": str(captured.get("user_id") or "current"),
            "conversation_id": str(
                captured.get("conversation_id") or ""
            ),
            "location": location,
            "activity": activity,
            "presence_action": action_value,
            "if_not_updated_since": captured.get("turn_start_ms"),
            "source": "fallback",
            "ctx": fallback_ctx,
        }
        if destination:
            kwargs["destination"] = destination
        if captured.get("source_message_id"):
            kwargs["source_message_id"] = str(
                captured.get("source_message_id")
            )
        if captured.get("timezone"):
            kwargs["timezone"] = captured.get("timezone")
        result = await self._invoke_world_tool(
            world_tools, "note_user_presence", kwargs
        )
        applied = bool(
            isinstance(result, Mapping)
            and result.get("ok") is not False
            and not result.get("ignored")
            and not result.get("deduplicated")
        )
        detail = {
            "status": "applied" if applied else "not_applied",
            "action": "user_presence_fallback",
            "presence_action": action_value,
            "location": location,
            "activity": activity,
            "destination": destination or None,
            "reason": str(payload.get("reason") or "")[:200],
            "gate": True,
            "applied": applied,
            "result": (
                dict(result) if isinstance(result, Mapping) else result
            ),
        }
        self._audit(
            detail,
            channel_type=channel_type,
            channel_id=channel_id,
        )
        return detail

    async def _run_triage(self, captured: dict[str, Any]) -> dict[str, Any]:
        llm = self._resolve_triage_llm()
        channel_type = captured.get("channel_type")
        channel_id = captured.get("conversation_id")
        if llm is None:
            detail = {
                "status": "skipped_no_llm",
                "gate": True,
                "bot_text": captured.get("bot_text", "")[:500],
                "user_text": captured.get("user_text", "")[:500],
            }
            self._audit(
                detail,
                channel_type=channel_type,
                channel_id=channel_id,
            )
            return detail
        messages = self._build_triage_messages(
            str(captured.get("bot_text") or ""),
            str(captured.get("user_text") or ""),
            self.actor,
        )
        try:
            raw = await self._call_triage_llm(llm, messages)
        except Exception as exc:  # noqa: BLE001 - background fallback never raises
            detail = {
                "status": "error",
                "stage": "triage_llm",
                "error": str(exc),
                "error_type": type(exc).__name__,
                "gate": True,
            }
            self._audit(
                detail,
                channel_type=channel_type,
                channel_id=channel_id,
            )
            return detail
        payload = _parse_json_payload(_extract_content(raw))
        has_change = _as_bool(
            payload.get(
                "has_real_state_change",
                payload.get("hasRealStateChange"),
            )
        )
        subject = str(payload.get("subject") or "none").strip().lower()
        if not has_change or subject not in {"self", "user"}:
            detail = {
                "status": "no_change",
                "has_real_state_change": False,
                "subject": "none",
                "reason": str(payload.get("reason") or "")[:200],
                "gate": True,
                "applied": False,
            }
            self._audit(
                detail,
                channel_type=channel_type,
                channel_id=channel_id,
            )
            return detail
        validated = self._validate_triage_payload(payload)
        if validated is None:
            detail = {
                "status": "invalid_payload",
                "has_real_state_change": True,
                "subject": subject,
                "gate": True,
                "applied": False,
            }
            self._audit(
                detail,
                channel_type=channel_type,
                channel_id=channel_id,
            )
            return detail
        world_tools = self._resolve_world_tools()
        if world_tools is None:
            detail = {
                "status": "skipped_no_world_tools",
                "has_real_state_change": True,
                "subject": validated["subject"],
                "gate": True,
                "applied": False,
            }
            self._audit(
                detail,
                channel_type=channel_type,
                channel_id=channel_id,
            )
            return detail
        fallback_ctx = self._fallback_ctx(captured, captured.get("ctx"))
        if_not_updated_since = captured.get("turn_start_ms")
        source = "fallback"
        subject_value = validated["subject"]
        action = (
            "update_my_presence"
            if subject_value == "self"
            else "note_user_presence"
        )
        if subject_value == "self":
            kwargs: dict[str, Any] = {
                "location": validated["location"],
                "activity": validated["activity"],
                "tier": validated["tier"],
                "if_not_updated_since": if_not_updated_since,
                "source": source,
                "ctx": fallback_ctx,
            }
            if validated["ttl_minutes"] is not None:
                kwargs["ttl_minutes"] = validated["ttl_minutes"]
            kwargs["timezone"] = captured.get("timezone") or None
            result = await self._invoke_world_tool(
                world_tools, "update_my_presence", kwargs
            )
        else:
            kwargs = {
                "location": validated["location"],
                "activity": validated["activity"],
                "user_id": str(captured.get("user_id") or "current"),
                "conversation_id": str(
                    captured.get("conversation_id") or ""
                ),
                "if_not_updated_since": if_not_updated_since,
                "source": source,
                "ctx": fallback_ctx,
            }
            if validated["ttl_minutes"] is not None:
                kwargs["ttl_minutes"] = validated["ttl_minutes"]
            if captured.get("source_message_id"):
                kwargs["source_message_id"] = str(
                    captured.get("source_message_id")
                )
            kwargs["timezone"] = captured.get("timezone") or None
            result = await self._invoke_world_tool(
                world_tools, "note_user_presence", kwargs
            )
        applied = bool(
            isinstance(result, Mapping)
            and result.get("ok") is not False
            and not result.get("ignored")
            and not result.get("deduplicated")
        )
        detail = {
            "status": "applied" if applied else "not_applied",
            "has_real_state_change": True,
            "subject": subject_value,
            "action": action,
            "location": validated["location"],
            "activity": validated["activity"],
            "tier": validated["tier"],
            "ttl_minutes": validated["ttl_minutes"],
            "reason": validated["reason"],
            "gate": True,
            "applied": applied,
            "if_not_updated_since": if_not_updated_since,
            "source": source,
            "result": (
                dict(result) if isinstance(result, Mapping) else result
            ),
        }
        self._audit(
            detail,
            channel_type=channel_type,
            channel_id=channel_id,
        )
        return detail

    def _on_task_done(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if task.cancelled():
            return
        try:
            exc = task.exception()
        except Exception:  # noqa: BLE001
            exc = None
        if exc is not None:
            self._audit(
                {
                    "status": "error",
                    "stage": "task",
                    "error": str(exc),
                    "error_type": type(exc).__name__,
                }
            )

    def maybe_schedule(
        self,
        *args: Any,
        ctx: Any = None,
        bot_text: str | None = None,
        user_text: str | None = None,
        turn_start_ms: int | None = None,
        user_id: str | None = None,
        source_message_id: str | None = None,
        conversation_id: str | None = None,
        channel_type: str | None = None,
        channel_id: str | None = None,
        **kwargs: Any,
    ) -> asyncio.Task[Any] | None:
        for arg in args:
            if isinstance(arg, str):
                if bot_text is None:
                    bot_text = arg
                elif user_text is None:
                    user_text = arg
            elif ctx is None:
                ctx = arg
        if ctx is None:
            ctx = kwargs.get("turn_context") or kwargs.get("context")
        if bot_text is None and ctx is not None:
            bot_text = str(
                getattr(ctx, "last_sent_text", "")
                or kwargs.get("outbound_text")
                or kwargs.get("bot_reply")
                or kwargs.get("assistant_text")
                or ""
            )
        last_user = self._last_user_event(ctx) if ctx is not None else {}
        if user_text is None:
            user_text = str(
                last_user.get("text")
                or kwargs.get("latest_user_text")
                or kwargs.get("user_message")
                or ""
            )
        # Stage 0: zero-overhead fast exits.
        if not self.enabled:
            return None
        has_bot_text = bool(str(bot_text or "").strip())
        scene_action_reported = bool(
            kwargs.get("scene_action_reported")
            or (
                getattr(ctx, "scene_action_reported", False)
                if ctx is not None
                else False
            )
        )
        world_tool_called = bool(
            getattr(ctx, "world_tool_called", False)
        ) if ctx is not None else False
        conversation_kind = (
            kwargs.get("conversation_kind")
            or kwargs.get("conversationKind")
        )
        world_view = kwargs.get("world_view") or kwargs.get(
            "worldView"
        )
        is_world_chat_context = self._is_world_chat_context(
            ctx, conversation_kind
        )
        is_ordinary_group_context = self._is_ordinary_group_context(
            ctx, conversation_kind
        )
        last_scene_action = str(
            getattr(ctx, "last_scene_action", "")
            or kwargs.get("last_scene_action")
            or kwargs.get("scene_action")
            or ""
        ).strip()
        can_extract_scene_action = bool(
            self.event_extract_enabled
            and not scene_action_reported
            and not is_ordinary_group_context
            and matches_scene_action_gate(bot_text)
            and (
                is_world_chat_context
                or self._is_physical_copresence_context(ctx, world_view)
            )
        )
        can_presence_fallback = bool(
            has_bot_text
            and self.fallback_enabled
            and not world_tool_called
            and matches_world_change_gate(bot_text, user_text)
        )
        note_user_presence_called = bool(
            getattr(ctx, "note_user_presence_called", False)
            if ctx is not None
            else False
        )
        can_user_presence_fallback = bool(
            self.user_presence_fallback_enabled
            and not can_presence_fallback
            and not note_user_presence_called
            and str(user_text or "").strip()
            and matches_user_presence_gate(user_text)
        )
        include_onsite_leave = bool(
            can_extract_scene_action
            and is_world_chat_context
            and not world_tool_called
            and self.onsite_leave_fallback_enabled
        )
        onsite_leave_gate = bool(
            self.onsite_leave_fallback_enabled
            and is_world_chat_context
            and not world_tool_called
            and matches_onsite_leave_gate(
                bot_text, last_scene_action
            )
        )
        can_onsite_leave_standalone = bool(
            onsite_leave_gate and not include_onsite_leave
        )
        if (
            not has_bot_text
            and not can_user_presence_fallback
            and not can_onsite_leave_standalone
        ):
            return None
        if (
            not can_extract_scene_action
            and not can_presence_fallback
            and not can_user_presence_fallback
            and not can_onsite_leave_standalone
        ):
            return None
        llm = self._resolve_triage_llm()
        if llm is None:
            return None
        if source_message_id is None:
            source_message_id = last_user.get("source_message_id")
        if user_id is None:
            user_id = last_user.get("sender_id")
        if conversation_id is None:
            conversation_id = getattr(ctx, "channel_id", None)
        if channel_id is None:
            channel_id = conversation_id
        if channel_type is None:
            channel_type = getattr(ctx, "channel_type", None)
        if turn_start_ms is None:
            turn_start_ms = self._now_ms()
        occurred_at_raw = kwargs.get("occurred_at") or kwargs.get(
            "occurredAt"
        )
        try:
            occurred_at_value = (
                int(occurred_at_raw)
                if occurred_at_raw is not None
                else int(turn_start_ms)
            )
        except (TypeError, ValueError):
            occurred_at_value = int(turn_start_ms)
        event_source_message_id = (
            kwargs.get("event_source_message_id")
            or kwargs.get("eventSourceMessageId")
            or (
                getattr(ctx, "last_sent_message_id", None)
                if ctx is not None
                else None
            )
        )
        if not event_source_message_id:
            event_source_message_id = None
        timezone = ""
        if self.actor is not None:
            effective = getattr(self.actor, "effective_timezone", None)
            if callable(effective):
                try:
                    timezone = str(effective() or "").strip()
                except Exception:  # noqa: BLE001
                    timezone = ""
            if not timezone:
                timezone = str(
                    getattr(self.actor, "timezone", "") or ""
                ).strip()
        current_self_scene_action = ""
        participant_names: list[str] = []
        last_user_name = str(last_user.get("sender_name") or "").strip()
        if last_user_name:
            participant_names.append(last_user_name)
        if isinstance(world_view, Mapping):
            self_map = world_view.get("self")
            self_bot_id = str(
                (self_map.get("actorId") if isinstance(self_map, Mapping) else None)
                or getattr(self.actor, "bot_id", "")
                or ""
            ).strip()
            raw_obs = world_view.get("observableEvents") or world_view.get(
                "observable_events"
            )
            if isinstance(raw_obs, list) and self_bot_id:
                for ev in raw_obs:
                    if not isinstance(ev, Mapping):
                        continue
                    ev_type = str(
                        ev.get("actorType") or ev.get("actor_type") or ""
                    ).strip().lower()
                    ev_id = str(
                        ev.get("actorId") or ev.get("actor_id") or ""
                    ).strip()
                    if ev_type == "bot" and ev_id == self_bot_id:
                        desc = " ".join(
                            str(ev.get("description") or "").split()
                        ).strip()
                        if desc:
                            current_self_scene_action = desc
                            break
            for key in ("physicalCompanions", "nearbyActors"):
                items = world_view.get(key)
                if not isinstance(items, list):
                    continue
                for item in items:
                    if not isinstance(item, Mapping):
                        continue
                    name = str(
                        item.get("displayName")
                        or item.get("display_name")
                        or item.get("name")
                        or ""
                    ).strip()
                    if name and name not in participant_names:
                        participant_names.append(name)
        captured = {
            "ctx": ctx,
            "bot_text": str(bot_text or ""),
            "user_text": str(user_text or ""),
            "turn_start_ms": int(turn_start_ms),
            "occurred_at": occurred_at_value,
            "user_id": user_id,
            "source_message_id": source_message_id,
            "event_source_message_id": event_source_message_id,
            "conversation_id": conversation_id,
            "channel_type": channel_type,
            "channel_label": str(
                getattr(ctx, "channel_label", "") or ""
            ),
            "timezone": timezone,
            "include_onsite_leave": include_onsite_leave,
            "last_scene_action": last_scene_action,
            "current_self_scene_action": current_self_scene_action,
            "participant_names": participant_names,
        }
        last_task: asyncio.Task[Any] | None = None
        if can_presence_fallback:
            self._audit(
                {
                    "status": "scheduled",
                    "gate": True,
                    "bot_text": captured["bot_text"][:500],
                    "user_text": captured["user_text"][:500],
                    "turn_start_ms": captured["turn_start_ms"],
                },
                channel_type=channel_type,
                channel_id=conversation_id,
            )
            task = asyncio.create_task(
                self._run_triage(captured),
                name="world-fallback-triage",
            )
            self._tasks.add(task)
            task.add_done_callback(self._on_task_done)
            last_task = task
        if can_extract_scene_action:
            self._audit(
                {
                    "status": "scheduled",
                    "action": "extract_scene_action",
                    "gate": True,
                    "bot_text": captured["bot_text"][:500],
                    "user_text": captured["user_text"][:500],
                    "turn_start_ms": captured["turn_start_ms"],
                    "occurred_at": occurred_at_value,
                    "conversation_kind": str(
                        conversation_kind or ""
                    ).strip().lower()
                    or None,
                    "world_chat": self._is_world_chat_context(
                        ctx, conversation_kind
                    ),
                    "physical_copresence": (
                        self._is_physical_copresence_context(
                            ctx, world_view
                        )
                    ),
                },
                channel_type=channel_type,
                channel_id=conversation_id,
            )
            event_task = asyncio.create_task(
                self._run_scene_action_extraction(captured),
                name="world-scene-action-extract",
            )
            self._tasks.add(event_task)
            event_task.add_done_callback(self._on_task_done)
            last_task = event_task
        if can_onsite_leave_standalone:
            self._audit(
                {
                    "status": "scheduled",
                    "action": "onsite_leave_fallback",
                    "gate": True,
                    "bot_text": captured["bot_text"][:500],
                    "user_text": captured["user_text"][:300],
                    "last_scene_action": captured[
                        "last_scene_action"
                    ][:200],
                    "turn_start_ms": captured["turn_start_ms"],
                },
                channel_type=channel_type,
                channel_id=conversation_id,
            )
            onsite_leave_task = asyncio.create_task(
                self._run_onsite_leave_fallback(captured),
                name="world-onsite-leave-fallback",
            )
            self._tasks.add(onsite_leave_task)
            onsite_leave_task.add_done_callback(self._on_task_done)
            last_task = onsite_leave_task
        if can_user_presence_fallback:
            self._audit(
                {
                    "status": "scheduled",
                    "action": "user_presence_fallback",
                    "gate": True,
                    "bot_text": captured["bot_text"][:500],
                    "user_text": captured["user_text"][:300],
                    "turn_start_ms": captured["turn_start_ms"],
                },
                channel_type=channel_type,
                channel_id=conversation_id,
            )
            user_presence_task = asyncio.create_task(
                self._run_user_presence_fallback(captured),
                name="world-user-presence-fallback",
            )
            self._tasks.add(user_presence_task)
            user_presence_task.add_done_callback(self._on_task_done)
            last_task = user_presence_task
        self.last_task = last_task
        return last_task

    schedule = maybe_schedule

    async def wait_for_pending(
        self, timeout: float | None = None
    ) -> list[Any]:
        results: list[Any] = []
        while self._tasks:
            tasks = list(self._tasks)
            if timeout is None:
                gathered = await asyncio.gather(
                    *tasks, return_exceptions=True
                )
            else:
                gathered = await asyncio.wait_for(
                    asyncio.gather(*tasks, return_exceptions=True),
                    timeout=timeout,
                )
            results.extend(gathered)
            self._tasks.difference_update(tasks)
        if self.last_task is not None and self.last_task.done():
            try:
                self.last_task_result = self.last_task.result()
            except Exception:  # noqa: BLE001
                self.last_task_result = None
        return results

    wait_pending = wait_for_pending
    wait_for_tasks = wait_for_pending
    drain = wait_for_pending
    flush = wait_for_pending


_LOCATION_MISMATCH_THIRD_PERSON_RE = re.compile(
    r"(?:他|她|它|他们|她们)(?:现在|目前)?(?:人)?(?:在|去|到|没|找)"
)
_LOCATION_MISMATCH_PROBE_RE = re.compile(
    r"(?:"
    r"(?:你|你们)(?:现在|目前|如今|这会|这会儿)?(?:人)?在(?:哪|哪里|哪儿|哪边|哪个地方|什么地方|哪个位置)"
    r"|(?:你|你们)?人呢(?:啊|呀)?$"
    r"|怎么没(?:看|见|找)?(?:到|见|着)(?:你|你们)"
    r"|(?:没|没有|看不|找不|见不)(?:看|见|找)?(?:到|见|着)(?:你|你们)"
    r"|^(?:怎么|为啥|为什么)?(?:这儿|这里|这边)?(?:都)?(?:没人|没有人|空荡荡)(?:啊|呀|呢|吗|嘛|吧)?$"
    r"|(?:你|你们)(?:怎么)?不在(?:这|这里|这儿|这边)"
    r"|^(?:你|你们)?(?:已经)?(?:到了吗|到了没|到哪了|到哪儿了|到哪里了|怎么还没(?:到|来|过来))(?:啊|呀|呢)?$"
    r"|(?:你|你们)(?:已经)?(?:到了吗|到了没|到哪了|到哪儿了|到哪里了|怎么还没(?:到|来|过来))"
    r"|(?:我|咱)(?:已经|都|早就)?(?:到了|在这|在这里|在这儿)[^，,。！？!?；;\n]{0,8}(?:等你|没看到|没人$|你在哪|人呢)"
    r"|\bwhere\s+are\s+you\b"
    r"|\b(?:can'?t|cannot|don'?t)\s+(?:see|find)\s+you\b"
    r"|\bare\s+you\s+(?:here|there)\b"
    r"|\bhave\s+you\s+arrived\b"
    r"|\bwhere\s+did\s+you\s+go\b"
    r")",
    re.IGNORECASE,
)


def matches_location_mismatch_probe(user_text: Any) -> bool:
    """Fast local gate for user asking where the bot is / not seeing the bot."""

    raw = str(user_text or "").strip()
    if not raw:
        return False
    for raw_clause in re.split(r"[，,。！？!?；;\n]+", raw):
        clause = raw_clause.strip()
        if not clause:
            continue
        if _EXCLUSION_RE.search(clause):
            continue
        if _LOCATION_MISMATCH_THIRD_PERSON_RE.search(clause) and not re.search(
            r"(?:你|你们|you)", clause, re.IGNORECASE
        ):
            continue
        if _LOCATION_MISMATCH_PROBE_RE.search(clause):
            return True
    return False


def _world_meaningful_str(value: Any) -> str:
    text = str(value or "").strip()
    if not text or text.lower() in {"unknown", "none", "null", "n/a"}:
        return ""
    return text


def is_user_colocated_in_world_view(
    world_view: Any,
    *,
    user_id: str | None = None,
    conversation_kind: str | None = None,
) -> bool:
    """Return True when the user is confirmed co-located with the bot."""

    if str(conversation_kind or "").strip().lower() == "world":
        return True
    if not isinstance(world_view, Mapping):
        return False
    target_uid = str(user_id or "").strip()

    def _contains_user(items: Any) -> bool:
        if not isinstance(items, list):
            return False
        for item in items:
            if not isinstance(item, Mapping):
                continue
            actor_type = str(
                item.get("actorType")
                or item.get("actor_type")
                or item.get("type")
                or ""
            ).strip().lower()
            if actor_type != "user":
                continue
            actor_id = str(
                item.get("actorId")
                or item.get("actor_id")
                or item.get("id")
                or ""
            ).strip()
            if not target_uid or not actor_id or actor_id == target_uid:
                return True
        return False

    if _contains_user(
        world_view.get("physicalCompanions")
        or world_view.get("physical_companions")
    ):
        return True
    physical_scene = (
        world_view.get("physicalScene") or world_view.get("physical_scene")
    )
    if isinstance(physical_scene, Mapping) and _contains_user(
        physical_scene.get("members")
    ):
        return True
    if _contains_user(
        world_view.get("nearbyActors") or world_view.get("nearby_actors")
    ):
        return True
    nearby_scenes = (
        world_view.get("nearbyScenes") or world_view.get("nearby_scenes")
    )
    if isinstance(nearby_scenes, list):
        for scene in nearby_scenes:
            if isinstance(scene, Mapping) and _contains_user(
                scene.get("members")
            ):
                return True
    return False


def is_bot_arrived_without_user(
    world_view: Any,
    *,
    user_id: str | None = None,
    conversation_kind: str | None = None,
) -> bool:
    """Return True when the bot has arrived at a concrete place, yet the user
    is not co-located in the bot's current physical scene or nearby view."""

    if str(conversation_kind or "").strip().lower() == "world":
        return False
    if not isinstance(world_view, Mapping):
        return False
    self_raw = world_view.get("self")
    self_view = self_raw if isinstance(self_raw, Mapping) else {}
    movement_state = str(
        world_view.get("movementState")
        or world_view.get("movement_state")
        or self_view.get("movementState")
        or self_view.get("movement_state")
        or ""
    ).strip().lower()
    if movement_state in {"en_route", "unknown"}:
        return False
    confidence = str(
        self_view.get("confidence") or world_view.get("confidence") or ""
    ).strip().lower()
    if confidence in {"routine", "home", "baseline", "unknown"}:
        return False
    tier = str(self_view.get("tier") or "").strip().lower()
    if tier == "unknown":
        return False
    bot_location = _world_meaningful_str(self_view.get("location"))
    bot_place_id = _world_meaningful_str(
        world_view.get("placeId")
        or world_view.get("place_id")
        or self_view.get("placeId")
        or self_view.get("place_id")
    )
    if not bot_location and not bot_place_id:
        return False
    return not is_user_colocated_in_world_view(
        world_view,
        user_id=user_id,
        conversation_kind=conversation_kind,
    )


_ALIAS_SUBSPACE_TOKENS = (
    "门口",
    "门外",
    "门前",
    "旁边",
    "对面",
    "外面",
    "外边",
    "楼下",
    "楼上",
    "停车场",
    "咖啡厅",
    "咖啡馆",
    "楼梯间",
    "楼梯口",
    "电梯口",
    "卫生间",
    "洗手间",
    "厕所",
    "阳台",
    "天台",
)
_ALIAS_CN_FLOOR_MAP = {
    "一": "1",
    "二": "2",
    "两": "2",
    "三": "3",
    "四": "4",
    "五": "5",
    "六": "6",
    "七": "7",
    "八": "8",
    "九": "9",
    "十": "10",
    "负一": "-1",
    "地下一": "-1",
    "地下二": "-2",
}


def _place_number_signature(text: Any) -> set[str]:
    raw = str(text or "")
    tokens: set[str] = set(re.findall(r"\d+", raw))
    for match in re.finditer(
        r"(负一|地下一|地下二|[一二两三四五六七八九十])(?:楼|层|号|室|区|栋|座|馆)",
        raw,
    ):
        mapped = _ALIAS_CN_FLOOR_MAP.get(match.group(1))
        if mapped:
            tokens.add(f"f:{mapped}")
    for match in re.finditer(r"(\d+)(?:楼|层|f|F)", raw):
        tokens.add(f"f:{match.group(1)}")
    return tokens


def can_consider_place_alias_merge(
    source_place_id: Any,
    source_name: Any,
    target_place_id: Any,
    target_name: Any,
) -> bool:
    """Fast local pre-guard before asking the ephemeral branch to judge alias merge."""

    src_id = str(source_place_id or "").strip()
    tgt_id = str(target_place_id or "").strip()
    src_label = str(source_name or "").strip()
    tgt_label = str(target_name or "").strip()
    if not src_id or not tgt_id or src_id == tgt_id:
        return False
    if src_id.startswith("private:") or tgt_id.startswith("private:"):
        return False
    if not src_label or not tgt_label:
        return False
    src_nums = _place_number_signature(src_label)
    tgt_nums = _place_number_signature(tgt_label)
    if src_nums and tgt_nums and src_nums != tgt_nums:
        return False
    for token in _ALIAS_SUBSPACE_TOKENS:
        if (token in src_label) != (token in tgt_label):
            return False
    return True


__all__ = [
    "WorldFallbackExtractor",
    "can_consider_place_alias_merge",
    "is_bot_arrived_without_user",
    "is_user_colocated_in_world_view",
    "matches_location_mismatch_probe",
    "matches_onsite_leave_gate",
    "matches_scene_action_gate",
    "matches_user_presence_gate",
    "matches_world_change_gate",
]
