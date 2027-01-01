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


async def test_soft_progressive_bot_streak_threshold_boost() -> None:
    from agent_runtime.config import SocialDriveConfig

    # Default turn_continuation_drive=25:
    # base_threshold=55 ->
    #   bots_since=1: +0.0 -> 55.0
    #   bots_since=2: +3.5 -> 58.5
    #   bots_since=3: +7.0 -> 62.0
    #   bots_since=4+: +10.5 -> 65.5
    default_engine = GroupTriageEngine(
        social_config=SocialDriveConfig(
            group_reply_threshold=55,
            turn_continuation_drive=25,
        )
    )
    # weighted = 0.45*60 + 0.55*60 = 60.0
    mild_payload = _payload(
        interest_score=60,
        relevance_score=60,
        social_fit="good_addition",
        reason="顺着搭一句轻闲聊",
    )
    bot_msg = [
        {"sender_type": "bot", "sender_name": "bot1", "content": "今天的晚霞颜色挺好看的。"}
    ]

    # 1st bot follow-up (bots_since=1) is untouched: 60 >= 55 -> speaks.
    _, speak_1 = await default_engine.evaluate(
        workspace={"SOUL.md": "测试人格"},
        recent_events=[],
        batch_events=bot_msg,
        channel_type="catchat_group",
        social_context={"trigger_from_bot": True, "bots_since_last_user": 1},
        llm=_FakeTriageLLM(mild_payload),
    )
    assert speak_1 is True

    # 2nd bot follow-up (bots_since=2): 60 >= 58.5 -> still speaks.
    _, speak_2 = await default_engine.evaluate(
        workspace={"SOUL.md": "测试人格"},
        recent_events=[],
        batch_events=bot_msg,
        channel_type="catchat_group",
        social_context={"trigger_from_bot": True, "bots_since_last_user": 2},
        llm=_FakeTriageLLM(mild_payload),
    )
    assert speak_2 is True

    # 3rd bot follow-up (bots_since=3): 60 < 62.0 -> gently yields silence.
    _, speak_3 = await default_engine.evaluate(
        workspace={"SOUL.md": "测试人格"},
        recent_events=[],
        batch_events=bot_msg,
        channel_type="catchat_group",
        social_context={"trigger_from_bot": True, "bots_since_last_user": 3},
        llm=_FakeTriageLLM(mild_payload),
    )
    assert speak_3 is False

    # High-score substantive/dramatic turn still speaks freely even at bots_since=5
    # (78 >= 65.5, no hard cutoff).
    dramatic_payload = _payload(
        interest_score=78,
        relevance_score=78,
        social_fit="good_addition",
        reason="发生了直接与我相关的反转",
    )
    _, speak_dramatic = await default_engine.evaluate(
        workspace={"SOUL.md": "测试人格"},
        recent_events=[],
        batch_events=bot_msg,
        channel_type="catchat_group",
        social_context={"trigger_from_bot": True, "bots_since_last_user": 5},
        llm=_FakeTriageLLM(dramatic_payload),
    )
    assert speak_dramatic is True

    # social_fit="essential" is never penalized by bot streak (60 >= 55).
    essential_payload = _payload(
        interest_score=50,
        relevance_score=60,
        social_fit="essential",
        reason="明确叫到我需要确认",
    )
    _, speak_essential = await default_engine.evaluate(
        workspace={"SOUL.md": "测试人格"},
        recent_events=[],
        batch_events=bot_msg,
        channel_type="catchat_group",
        social_context={"trigger_from_bot": True, "bots_since_last_user": 5},
        llm=_FakeTriageLLM(essential_payload),
    )
    assert speak_essential is True

    # Human message is completely untouched even if bots_since_last_user metadata is stale.
    user_msg = [
        {"sender_type": "user", "sender_name": "用户", "content": "你们刚才聊什么呢"}
    ]
    _, speak_user = await default_engine.evaluate(
        workspace={"SOUL.md": "测试人格"},
        recent_events=[],
        batch_events=user_msg,
        channel_type="catchat_group",
        social_context={"trigger_from_bot": False, "bots_since_last_user": 4},
        llm=_FakeTriageLLM(mild_payload),
    )
    assert speak_user is True

    # Raising turn_continuation_drive to >= 60 removes the streak boost (+0).
    lively_engine = GroupTriageEngine(
        social_config=SocialDriveConfig(
            group_reply_threshold=55,
            turn_continuation_drive=60,
        )
    )
    _, speak_lively = await lively_engine.evaluate(
        workspace={"SOUL.md": "测试人格"},
        recent_events=[],
        batch_events=bot_msg,
        channel_type="catchat_group",
        social_context={"trigger_from_bot": True, "bots_since_last_user": 4},
        llm=_FakeTriageLLM(mild_payload),
    )
    assert speak_lively is True
