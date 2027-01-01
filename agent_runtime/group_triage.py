"""Phase 1 structured triage: interest × relevance × social context.

The triage output is strictly internal: only the boolean permission to enter
Phase 2 ever leaves this module.  ``reason`` is for audit logs and is never
included in any outbound chat payload.  Any transport or parsing failure
degrades safely to silence.
"""

from __future__ import annotations

import inspect
import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .channels.base import is_group_channel
from .llm_client import LLMResponse
from .prompt_builder import format_event_line

SocialFit = Literal[
    "essential",
    "good_addition",
    "already_covered",
    "thread_winding_down",
    "yield_to_user",
    "irrelevant",
]
TriageAction = Literal["speak", "like_only", "silent"]

SILENT_SOCIAL_FITS = frozenset(
    {
        "already_covered",
        "thread_winding_down",
        "yield_to_user",
        "irrelevant",
    }
)

TRIAGE_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "interest_score",
        "relevance_score",
        "social_fit",
        "action",
        "reason",
    ],
    "properties": {
        "interest_score": {"type": "integer", "minimum": 0, "maximum": 100},
        "relevance_score": {"type": "integer", "minimum": 0, "maximum": 100},
        "social_fit": {
            "type": "string",
            "enum": [
                "essential",
                "good_addition",
                "already_covered",
                "thread_winding_down",
                "yield_to_user",
                "irrelevant",
            ],
        },
        "action": {
            "type": "string",
            "enum": ["speak", "like_only", "silent"],
        },
        "reason": {"type": "string", "maxLength": 160},
        "target_post_id": {
            "type": "string",
            "description": (
                "可选：动态广场 action=like_only 时，从本批可见帖子 ID 中"
                "明确选出要轻点赞的那一条帖子 ID"
            ),
        },
    },
}


class TriageDecision(BaseModel):
    """Structured Phase 1 decision (contract: 接口设计文档 §7.1)."""

    model_config = ConfigDict(extra="ignore")

    interest_score: int = Field(ge=0, le=100)
    relevance_score: int = Field(ge=0, le=100)
    social_fit: SocialFit
    action: TriageAction
    reason: str = Field(max_length=160)
    target_post_id: str | None = None

    @field_validator("target_post_id", mode="before")
    @classmethod
    def _clean_target_post_id(cls, value: Any) -> Any:
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    @field_validator("interest_score", "relevance_score", mode="before")
    @classmethod
    def _coerce_score(cls, value: Any) -> Any:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            stripped = value.strip()
            try:
                return int(stripped)
            except ValueError:
                return value
        if isinstance(value, float) and value.is_integer():
            return int(value)
        return value

    @field_validator("reason")
    @classmethod
    def _clean_reason(cls, value: str) -> str:
        return str(value).strip()

    @property
    def weighted_score(self) -> float:
        return 0.45 * self.interest_score + 0.55 * self.relevance_score


def _read_soul(workspace: Any) -> str:
    if workspace is None:
        return ""
    reader = getattr(workspace, "read_soul_md", None)
    if callable(reader):
        try:
            return str(reader() or "")
        except Exception:  # noqa: BLE001 - workspace reader failures degrade safely
            return ""
    if isinstance(workspace, Mapping):
        return str(workspace.get("SOUL.md", workspace.get("soul", "")) or "")
    if isinstance(workspace, (str, Path)):
        path = Path(workspace)
        if path.is_dir():
            soul = path / "SOUL.md"
            try:
                return soul.read_text(encoding="utf-8") if soul.is_file() else ""
            except OSError:
                return ""
        if path.is_file():
            try:
                return path.read_text(encoding="utf-8")
            except OSError:
                return ""
        return str(workspace)
    return str(workspace)


def _event_field(event: Any, name: str, default: Any = None) -> Any:
    if isinstance(event, Mapping):
        if name in event:
            return event.get(name)
        camel = "".join(
            part.capitalize() if index else part
            for index, part in enumerate(name.split("_"))
        )
        return event.get(camel, default)
    return getattr(event, name, default)


def _format_events(
    events: Any, *, numbered: bool = False, timezone: str = ""
) -> str:
    if not events:
        return "（无）"
    lines: list[str] = []
    try:
        iterable = list(events)
    except TypeError:
        return str(events)
    for index, event in enumerate(iterable, start=1):
        try:
            line = format_event_line(
                event,
                index=index if numbered else None,
                timezone=timezone,
            )
        except Exception:  # noqa: BLE001 - tolerate malformed event mappings
            if isinstance(event, Mapping):
                line = str(event.get("content", event))
            else:
                line = str(event)
        lines.append(line)
    return "\n".join(lines)


def _batch_post_ids(batch_events: Any) -> list[str]:
    post_ids: list[str] = []
    try:
        events = list(batch_events or [])
    except TypeError:
        events = []
    for event in events:
        meta = _event_field(event, "meta", {})
        if not isinstance(meta, Mapping):
            raw_meta = _event_field(event, "meta_json", None)
            if isinstance(raw_meta, str):
                try:
                    parsed_meta = json.loads(raw_meta)
                except (TypeError, ValueError):
                    parsed_meta = {}
                meta = parsed_meta if isinstance(parsed_meta, Mapping) else {}
            else:
                meta = {}
        post_id = meta.get("post_id") or _event_field(event, "post_id")
        if not post_id:
            post = meta.get("post")
            if isinstance(post, Mapping):
                post_id = post.get("id")
        if post_id is not None and str(post_id).strip():
            text = str(post_id).strip()
            if text not in post_ids:
                post_ids.append(text)
    return post_ids


def _format_social_context(social_context: Any) -> str:
    if social_context is None:
        return "{}"
    if isinstance(social_context, str):
        return social_context
    try:
        return json.dumps(
            social_context, ensure_ascii=False, sort_keys=True, default=str
        )
    except (TypeError, ValueError):
        return str(social_context)


def _fallback_decision(message: str = "triage fallback: invalid or unavailable output") -> TriageDecision:
    return TriageDecision(
        interest_score=0,
        relevance_score=0,
        social_fit="irrelevant",
        action="silent",
        reason=message[:160],
    )


def _strip_json_noise(content: str) -> str:
    text = content.strip()
    # Drop any accidental private reasoning tags before locating the JSON.
    text = re.sub(
        r"<(?:think|thought|reasoning)\b[^>]*>.*?</(?:think|thought|reasoning)\s*>",
        "",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    text = re.sub(
        r"<(?:think|thought|reasoning)\b[^>]*>.*$",
        "",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    text = text.strip()
    if not text.startswith("{"):
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            text = text[start : end + 1]
    return text


def _extract_response_data(result: Any) -> Any:
    if isinstance(result, TriageDecision):
        return result
    if isinstance(result, LLMResponse):
        content = result.content
    elif isinstance(result, str):
        return {"__raw_text__": result}
    elif isinstance(result, Mapping):
        if "content" in result and not any(
            key in result
            for key in ("interest_score", "relevance_score", "social_fit", "action")
        ):
            content = result.get("content")
        else:
            return dict(result)
    else:
        content = getattr(result, "content", None)
        if content is None:
            return {"__raw_text__": str(result)}
    if content is None:
        return None
    if isinstance(content, Mapping):
        return dict(content)
    if isinstance(content, list):
        # Rare content-part arrays.
        parts = []
        for part in content:
            if isinstance(part, Mapping) and "text" in part:
                parts.append(str(part.get("text", "")))
            elif isinstance(part, str):
                parts.append(part)
        content = "".join(parts)
    if isinstance(content, str):
        return {"__raw_text__": content}
    return {"__raw_text__": str(content)}


class GroupTriageEngine:
    """Phase 1 evaluator shared by group chat and the public feed."""

    def __init__(
        self,
        *,
        model_override: str | None = None,
        social_config: Any = None,
        bot_config: Any = None,
    ) -> None:
        self.model_override = model_override
        self.social_config = social_config
        self.bot_config = bot_config

    def _social_source(self) -> Any:
        cfg = self.bot_config
        if cfg is not None:
            social = getattr(cfg, "social", None)
            if social is not None:
                return social
        return self.social_config

    def _social_int(self, name: str, default: int) -> int:
        source = self._social_source()
        if source is None:
            return default
        raw: Any
        if isinstance(source, Mapping):
            camel = "".join(
                part.capitalize() if index else part
                for index, part in enumerate(name.split("_"))
            )
            raw = source.get(name, source.get(camel))
        else:
            raw = getattr(source, name, None)
        if raw is None:
            return default
        try:
            return max(0, min(100, int(raw)))
        except (TypeError, ValueError):
            return default

    def resolve_threshold(self, channel_type: str) -> float:
        if channel_type == "feed":
            return float(self._social_int("feed_reply_threshold", 60))
        return float(self._social_int("group_reply_threshold", 55))

    @staticmethod
    def _context_value(
        social_context: Any, *keys: str, default: Any = None
    ) -> Any:
        if not isinstance(social_context, Mapping):
            return default
        for key in keys:
            if key in social_context and social_context[key] is not None:
                return social_context[key]
        return default

    def _context_flags(
        self, batch_events: Any, social_context: Any
    ) -> tuple[bool, int, int, str]:
        events: list[Any] = []
        try:
            events = list(batch_events or [])
        except TypeError:
            events = []
        latest = events[-1] if events else None
        sender_type = str(
            _event_field(latest, "sender_type", "") or ""
        ).lower() if latest is not None else ""
        trigger_from_bot = sender_type == "bot"
        context_flag = self._context_value(
            social_context, "trigger_from_bot", "triggerFromBot"
        )
        if context_flag is not None:
            trigger_from_bot = bool(context_flag) or trigger_from_bot
        raw_bots_since = self._context_value(
            social_context,
            "bots_since_last_user",
            "botsSinceLastUser",
            default=0,
        )
        try:
            bots_since = int(raw_bots_since or 0)
        except (TypeError, ValueError):
            bots_since = 0
        drive = self._social_int("turn_continuation_drive", 25)
        latest_content = (
            str(_event_field(latest, "content", "") or "")
            if latest is not None
            else ""
        )
        return trigger_from_bot, bots_since, drive, latest_content

    @staticmethod
    def _looks_like_polite_ball(content: str) -> bool:
        text = str(content or "").strip()
        if not text:
            return False
        # Only explicit "polite ball" phrasing qualifies. A substantive
        # message that merely contains a question mark or @-mention must not
        # be suppressed just because several bots have spoken in a row.
        ball_markers = (
            "怎么看",
            "觉得呢",
            "你们说呢",
            "大家说呢",
            "谁来说说",
            "有没有想法",
        )
        return any(marker in text for marker in ball_markers)

    def _should_suppress_bot_ball(
        self,
        *,
        channel_type: str,
        batch_events: Any,
        social_context: Any,
    ) -> bool:
        if not is_group_channel(channel_type) and channel_type != "onebot":
            return False
        trigger_from_bot, _bots_since, drive, content = (
            self._context_flags(batch_events, social_context)
        )
        if not trigger_from_bot or drive > 40:
            return False
        # A high bot streak alone must not mute a substantive message. Only
        # suppress when the latest bot message is itself a polite group ball.
        return self._looks_like_polite_ball(content)

    def _effective_bot_streak_threshold(
        self,
        base_threshold: float,
        *,
        channel_type: str,
        batch_events: Any,
        social_context: Any,
    ) -> float:
        """Gently raise the good_addition threshold on consecutive bot turns.

        Only applies to group channels when the latest message came from a bot
        and at least 2 consecutive bot messages have occurred since the last
        human message. Controlled by ``turn_continuation_drive`` (0..100,
        default 25):
        - drive >= 60: +0 boost
        - drive == 25: +3.5 / +7.0 / +10.5 for bots_since = 2 / 3 / 4+
        - drive == 0:  +6.0 / +12.0 / +18.0
        Never applies to ``social_fit == "essential"`` and never hard-mutes.
        """
        if not is_group_channel(channel_type) and channel_type != "onebot":
            return float(base_threshold)
        trigger_from_bot, bots_since, drive, _content = self._context_flags(
            batch_events, social_context
        )
        if not trigger_from_bot or bots_since < 2:
            return float(base_threshold)
        restraint = max(0.0, (60 - drive) / 60.0)
        if restraint <= 0.0:
            return float(base_threshold)
        streak_steps = min(3, bots_since - 1)
        boost = round(streak_steps * 6.0 * restraint, 1)
        return min(92.0, float(base_threshold) + boost)

    def _build_messages(
        self,
        *,
        workspace: Any,
        recent_events: Any,
        batch_events: Any,
        channel_type: str,
        social_context: Any,
        threshold: float | None = None,
        timezone: str = "",
    ) -> list[dict[str, Any]]:
        soul = _read_soul(workspace).strip()
        soul_excerpt = soul if len(soul) <= 1800 else soul[:1800] + "…"
        if threshold is None:
            threshold = self.resolve_threshold(channel_type)
        threshold_display = round(float(threshold))
        group_threshold = self._social_int("group_reply_threshold", 55)
        feed_threshold = self._social_int("feed_reply_threshold", 60)
        trigger_from_bot, bots_since, drive, _content = self._context_flags(
            batch_events, social_context
        )
        resolved_timezone = timezone or str(
            self._context_value(social_context, "timezone", default="")
            or ""
        )
        anti_ball_rule = (
            "防客套接力规则（Default-No）：若本轮最新消息来自其他 Bot "
            f"（trigger_from_bot={'true' if trigger_from_bot else 'false'}）"
            "且只是礼貌性句尾反问/抛球（如“大家觉得呢？”“xx你怎么看？”），"
            "而人类并未继续说话时，默认判定为 stay_silent"
            "（social_fit=thread_winding_down 或 yield_to_user, action=silent）。"
            "注意：只有当消息本身确实只是客套抛球时才套用；如果消息包含实质信息、"
            "情绪冲击、明确的事实推进或直接点到了你，即使 bots_since_last_user "
            "较大，也要按兴趣和相关度正常判断，不要只凭连续 Bot 发言次数就沉默。"
            f"（当前 bots_since_last_user={bots_since}, "
            f"turn_continuation_drive={drive}）\n"
        )
        non_repeat_rule = (
            "【发言非重复性硬性原则】先仔细核对当前批次与近期上下文里"
            "前面刚发言的群友是否已经回答了核心问题或表达了相近观点。"
            "如果意思已经说得差不多，且你没有真正的新视角或增量信息，"
            "必须直接判 social_fit = \"already_covered\"、"
            "action = \"silent\"，绝不复述！"
            "只有确实能带来不同的新角度、事实补充或必要修正时才可发言。\n"
        )
        system_prompt = (
            "你是一个真实聊天社群成员的内部直觉评估器，负责判断“我现在要不要说话”。\n"
            "你要结合下面的 SOUL 人格设定、最近聊天上下文、本轮新消息和社交态势，"
            "像真人一样判断兴趣与相关度，不要做机械计数。\n"
            "只输出一个严格 JSON 对象，不要输出解释、markdown 或额外文字。字段必须为：\n"
            "- interest_score: 0-100 整数，话题与 SOUL 兴趣的契合度，或此刻主动参与聊天的意愿强度\n"
            "- relevance_score: 0-100 整数，是否涉及自己擅长领域、刚参与的话题、有人 cue 自己；"
            "注意：当人类/主人在群里向全员打招呼、点名确认在场（如“大家都在吧”“怎么没人说话”）、"
            "求助或抛开放问题且目前无人回应时，属于直接呼唤全体成员，relevance_score 应给 75-95\n"
            "- social_fit: essential|good_addition|already_covered|thread_winding_down|yield_to_user|irrelevant\n"
            "  * essential: 必要自然回应（如主人喊全员/群里冷场无人应声/明确求助或问到自己擅长话题）\n"
            "  * good_addition: 有意思的自然接话、补充或调侃\n"
            "  * already_covered: 别人已经把我可能想说的意思说完了，自然闭嘴不复读\n"
            "  * thread_winding_down: 只是寒暄收尾（好的/哈哈/收到/+1），不强行续话\n"
            "  * yield_to_user: 几个 Bot 聊了好几轮，该留空间给主人插话\n"
            "  * irrelevant: 话题与我无关或我不感兴趣\n"
            "- action: speak|like_only|silent；like_only 仅适用于动态广场的轻点赞\n"
            "- target_post_id: 可选；当 action=like_only 且是动态广场时，必须从本批可见帖子 ID 中"
            "明确选出要赞的那一条帖子 ID（例如 post-123）；本批有多条不同帖子时不得省略，"
            "未指定目标的 like_only 不会点赞\n"
            "- reason: 不超过 160 字的内部判断理由（只写审计日志，绝不会外发）\n"
            f"放行门槛说明：当前发言门槛为 {threshold_display} 分（good_addition 按 0.45*interest + 0.55*relevance 计算；"
            "essential 只要 relevance 达标即可发言）。当你判断确实该自然开口（action='speak'）时，"
            "请给出与之匹配的分数，不要一边选 speak 一边打低分；决定不说话时请选 silent。\n"
            f"当前社交驱动：group_reply_threshold={group_threshold}，"
            f"feed_reply_threshold={feed_threshold}，"
            f"turn_continuation_drive={drive}。\n"
            f"{anti_ball_rule}"
            f"{non_repeat_rule}"
            f"Schema: {json.dumps(TRIAGE_JSON_SCHEMA, ensure_ascii=False)}\n\n"
            f"[SOUL]\n{soul_excerpt or '（无人格设定，按自然好友直觉判断）'}"
        )
        candidate_post_ids = _batch_post_ids(batch_events)
        post_hint = (
            f"[本批可见帖子ID] {', '.join(candidate_post_ids)}\n"
            if candidate_post_ids
            else ""
        )
        user_prompt = (
            f"channel_type={channel_type}\n"
            f"trigger_from_bot={'true' if trigger_from_bot else 'false'} | "
            f"bots_since_last_user={bots_since} | "
            f"turn_continuation_drive={drive}\n"
            f"{post_hint}"
            f"[近期上下文]\n{_format_events(recent_events, timezone=resolved_timezone)}\n\n"
            f"[本轮累计新消息]\n{_format_events(batch_events, numbered=True, timezone=resolved_timezone)}\n\n"
            f"[社交态势]\n{_format_social_context(social_context)}\n\n"
            "请输出 JSON 裁决。"
        )
        return [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

    async def evaluate(
        self,
        workspace: Any,
        recent_events: Any,
        batch_events: Any,
        channel_type: str,
        social_context: Any,
        threshold: float | None = None,
        llm: Any = None,
        *,
        timezone: str = "",
    ) -> tuple[TriageDecision, bool]:
        if threshold is None:
            threshold = self.resolve_threshold(channel_type)
        try:
            messages = self._build_messages(
                workspace=workspace,
                recent_events=recent_events,
                batch_events=batch_events,
                channel_type=channel_type,
                social_context=social_context,
                threshold=threshold,
                timezone=timezone,
            )
        except Exception:  # noqa: BLE001 - safe silence on prompt assembly failure
            return _fallback_decision(), False

        attempts: list[dict[str, Any]] = [
            {"json_mode": True, "model_override": self.model_override},
            {"json_mode": True},
            {},
        ]
        result: Any = None
        last_type_error: TypeError | None = None
        for kwargs in attempts:
            try:
                result = llm.complete(messages, **kwargs)
                if inspect.isawaitable(result):
                    result = await result
            except TypeError as exc:
                # Tolerate minimal test doubles that only accept messages,
                # messages+json_mode, or do not know model_override.
                last_type_error = exc
                continue
            except Exception:  # noqa: BLE001 - safe silence on provider failure
                return _fallback_decision(), False
            last_type_error = None
            break
        if last_type_error is not None:
            return _fallback_decision(), False

        try:
            extracted = _extract_response_data(result)
            if isinstance(extracted, TriageDecision):
                decision = extracted
            else:
                if not isinstance(extracted, dict):
                    return _fallback_decision(), False
                if "__raw_text__" in extracted:
                    raw_text = str(extracted["__raw_text__"] or "")
                    cleaned = _strip_json_noise(raw_text)
                    data = json.loads(cleaned)
                else:
                    data = extracted
                if not isinstance(data, dict):
                    return _fallback_decision(), False
                if "reason" in data and isinstance(data["reason"], str):
                    data = dict(data)
                    data["reason"] = data["reason"].strip()[:160]
                decision = TriageDecision.model_validate(data)
        except Exception:  # noqa: BLE001 - invalid JSON/schema degrades to silence
            return _fallback_decision(), False

        if self._should_suppress_bot_ball(
            channel_type=channel_type,
            batch_events=batch_events,
            social_context=social_context,
        ):
            decision = TriageDecision(
                interest_score=decision.interest_score,
                relevance_score=decision.relevance_score,
                social_fit="thread_winding_down",
                action="silent",
                reason=(
                    "Bot 间礼貌性抛球/连续 Bot 发言达到抑制条件，"
                    "社交驱动约束默认保持静默"
                )[:160],
            )
            return decision, False
        good_addition_threshold = self._effective_bot_streak_threshold(
            threshold,
            channel_type=channel_type,
            batch_events=batch_events,
            social_context=social_context,
        )
        should_speak = self._compute_should_speak(
            decision,
            channel_type=channel_type,
            threshold=threshold,
            good_addition_threshold=good_addition_threshold,
        )
        return decision, should_speak

    @staticmethod
    def _compute_should_speak(
        decision: TriageDecision,
        *,
        channel_type: str,
        threshold: float,
        good_addition_threshold: float | None = None,
    ) -> bool:
        if decision.action == "silent":
            return False
        if decision.social_fit in SILENT_SOCIAL_FITS:
            return False
        if decision.action == "like_only":
            # Feed like_only is a lightweight allowed action, but it must never
            # enter the Phase 2 reply loop.  Non-feed like_only is also silent.
            return False
        if decision.action != "speak":
            return False
        try:
            minimum = float(threshold)
        except (TypeError, ValueError):
            return False
        if decision.social_fit == "essential":
            return (
                max(decision.weighted_score, float(decision.relevance_score))
                >= minimum
            )
        effective_min = (
            float(good_addition_threshold)
            if good_addition_threshold is not None
            else minimum
        )
        return decision.weighted_score >= effective_min


__all__ = [
    "SILENT_SOCIAL_FITS",
    "TRIAGE_JSON_SCHEMA",
    "GroupTriageEngine",
    "SocialFit",
    "TriageAction",
    "TriageDecision",
]
