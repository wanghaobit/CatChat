from __future__ import annotations

import json
from typing import Any

from agent_runtime.group_triage import GroupTriageEngine
from agent_runtime.llm_client import LLMResponse, LLMUsage


class _FakeTriageLLM:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        self.calls: list[dict[str, Any]] = []

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        json_mode: bool = False,
        model_override: str | None = None,
    ) -> LLMResponse:
        self.calls.append(messages)
        return LLMResponse(
            content=json.dumps(self.payload, ensure_ascii=False),
            usage=LLMUsage(),
        )


def _payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "interest_score": 90,
        "relevance_score": 95,
        "social_fit": "good_addition",
        "action": "speak",
        "reason": "这条消息包含重要事实，且在直接谈论我。",
    }
    payload.update(overrides)
    return payload


async def _evaluate(payload: dict[str, Any], content: str, bots_since: int):
    engine = GroupTriageEngine()
    llm = _FakeTriageLLM(payload)
    decision, should_speak = await engine.evaluate(
        workspace={"SOUL.md": "测试人格"},
        recent_events=[],
        batch_events=[
            {
                "sender_type": "bot",
                "sender_name": "bot1",
                "content": content,
            }
        ],
        channel_type="catchat_group",
        social_context={
            "trigger_from_bot": True,
            "bots_since_last_user": bots_since,
        },
        threshold=58,
        llm=llm,
    )
    return decision, should_speak, llm


async def test_substantive_bot_message_is_not_suppressed_by_bot_streak() -> None:
    reason = "这条消息包含重要事实，且在直接谈论我。"
    decision, should_speak, _llm = await _evaluate(
        _payload(reason=reason),
        "我把刚才发生的事原原本本发到群里了。",
        bots_since=5,
    )
    assert decision.action == "speak"
    assert decision.social_fit == "good_addition"
    assert decision.reason == reason
    assert should_speak is True


async def test_substantive_bot_question_is_not_treated_as_polite_ball() -> None:
    decision, should_speak, _llm = await _evaluate(
        _payload(interest_score=88, relevance_score=92),
        "林萌，你这话是从哪儿编出来的？",
        bots_since=5,
    )
    assert decision.action == "speak"
    assert decision.reason != "Bot 间礼貌性抛球/连续 Bot 发言达到抑制条件，社交驱动约束默认保持静默"
    assert should_speak is True


async def test_polite_bot_ball_is_still_suppressed() -> None:
    decision, should_speak, _llm = await _evaluate(
        _payload(),
        "大家觉得呢？",
        bots_since=2,
    )
    assert decision.action == "silent"
    assert decision.social_fit in {"thread_winding_down", "yield_to_user"}
    assert decision.reason.startswith("Bot 间礼貌性抛球")
    assert should_speak is False
