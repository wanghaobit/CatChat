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


def _format_events(events: Any, *, numbered: bool = False) -> str:
    if not events:
        return "（无）"
    lines: list[str] = []
    try:
        iterable = list(events)
    except TypeError:
        return str(events)
    for index, event in enumerate(iterable, start=1):
        try:
            line = format_event_line(event, index=index if numbered else None)
        except Exception:  # noqa: BLE001 - tolerate malformed event mappings
            if isinstance(event, Mapping):
                line = str(event.get("content", event))
            else:
                line = str(event)
        lines.append(line)
    return "\n".join(lines)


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

    def __init__(self, *, model_override: str | None = None) -> None:
        self.model_override = model_override

    def _build_messages(
        self,
        *,
        workspace: Any,
        recent_events: Any,
        batch_events: Any,
        channel_type: str,
        social_context: Any,
        threshold: float = 55,
    ) -> list[dict[str, Any]]:
        soul = _read_soul(workspace).strip()
        soul_excerpt = soul if len(soul) <= 1800 else soul[:1800] + "…"
        threshold_display = round(float(threshold))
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
            "- reason: 不超过 160 字的内部判断理由（只写审计日志，绝不会外发）\n"
            f"放行门槛说明：当前发言门槛为 {threshold_display} 分（good_addition 按 0.45*interest + 0.55*relevance 计算；"
            "essential 只要 relevance 达标即可发言）。当你判断确实该自然开口（action='speak'）时，"
            "请给出与之匹配的分数，不要一边选 speak 一边打低分；决定不说话时请选 silent。\n"
            f"Schema: {json.dumps(TRIAGE_JSON_SCHEMA, ensure_ascii=False)}\n\n"
            f"[SOUL]\n{soul_excerpt or '（无人格设定，按自然好友直觉判断）'}"
        )
        user_prompt = (
            f"channel_type={channel_type}\n"
            f"[近期上下文]\n{_format_events(recent_events)}\n\n"
            f"[本轮累计新消息]\n{_format_events(batch_events, numbered=True)}\n\n"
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
        threshold: float,
        llm: Any,
    ) -> tuple[TriageDecision, bool]:
        try:
            messages = self._build_messages(
                workspace=workspace,
                recent_events=recent_events,
                batch_events=batch_events,
                channel_type=channel_type,
                social_context=social_context,
                threshold=threshold,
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

        should_speak = self._compute_should_speak(
            decision, channel_type=channel_type, threshold=threshold
        )
        return decision, should_speak

    @staticmethod
    def _compute_should_speak(
        decision: TriageDecision,
        *,
        channel_type: str,
        threshold: float,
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
        return decision.weighted_score >= minimum


__all__ = [
    "SILENT_SOCIAL_FITS",
    "TRIAGE_JSON_SCHEMA",
    "GroupTriageEngine",
    "SocialFit",
    "TriageAction",
    "TriageDecision",
]
