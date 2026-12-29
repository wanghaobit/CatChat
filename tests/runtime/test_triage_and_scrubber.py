from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_runtime.bot_workspace import BotWorkspace
from agent_runtime.group_triage import GroupTriageEngine, TriageDecision
from agent_runtime.llm_client import LLMResponse, LLMUsage
from agent_runtime.session_store import SessionStore
from agent_runtime.think_scrubber import ScrubResult, scrub_outbound_text


@pytest.mark.parametrize(
    ("raw", "expected_text", "expected_stripped"),
    [
        ("正常聊天：今晚火锅走起！", "正常聊天：今晚火锅走起！", False),
        ("好的呀，我也觉得这个方案靠谱", "好的呀，我也觉得这个方案靠谱", False),
        ("\n  有道理，我再想想  \n", "有道理，我再想想", False),
        (
            "<think>我需要先判断要不要说话。</think>这句话是说给大家听的。",
            "这句话是说给大家听的。",
            True,
        ),
        (
            "先想一下<thought>不要暴露内心</thought>然后正常回复",
            "先想一下然后正常回复",
            True,
        ),
        (
            "<reasoning>step by step analysis</reasoning>这个观点我同意。",
            "这个观点我同意。",
            True,
        ),
        (
            "【内心独白】这个人是在问我吗？【/内心独白】当然可以，周末见。",
            "当然可以，周末见。",
            True,
        ),
    ],
)
def test_scrub_outbound_text_keeps_normal_chat(
    raw: str, expected_text: str, expected_stripped: bool
) -> None:
    result = scrub_outbound_text(raw)
    assert isinstance(result, ScrubResult)
    assert result.clean_text == expected_text
    assert result.suppressed_reason is None
    assert result.stripped_think is expected_stripped


def test_scrub_unclosed_tail_keeps_safe_prefix() -> None:
    result = scrub_outbound_text("先想一下  <think>还没闭合就被截断了")
    assert result.clean_text == "先想一下"
    assert result.stripped_think is True
    assert result.suppressed_reason is None


@pytest.mark.parametrize(
    "raw",
    [
        "<think>这里全是思考，没有对外内容",
        "<thought>未闭合的 thought 内容",
        "<reasoning>未闭合的 reasoning 内容",
        "【内心独白】未闭合的内心独白内容",
        "reasoning_content: 我需要先分析一下",
        "NO_REPLY",
        "no_reply",
        "**NO_REPLY**",
        "SILENT",
        "SKIP",
        "PASS",
        "[不发言]",
        "【本轮我不该发言】",
        "【本轮无需回复】",
        "【保持沉默】",
        "本轮我决定不发言",
        "本轮无需回复",
        "我决定保持沉默",
        "我决定不发言",
        "作为AI我不适合插话",
        "作为 AI，我不应该插话。",
        "作为一个AI，我不能回复这个。",
        "As an AI, I should not chime in here.",
        "stay_silent(reason=\"不需要说话\")",
        "<thought>不该说</thought>NO_REPLY",
        "【内心独白】想完了【/内心独白】",
        "   ",
        "",
        None,
    ],
)
def test_zero_thought_leakage(raw: str | None) -> None:
    result = scrub_outbound_text(raw)
    assert result.clean_text is None, f"leaked: {result!r}"
    assert result.suppressed_reason is not None


def test_leak_sentinel_reason_code() -> None:
    for raw in (
        "NO_REPLY",
        "【本轮我不该发言】",
        "我决定保持沉默",
        "作为AI我不适合插话",
        "本轮我决定不发言",
        "[不发言]",
    ):
        result = scrub_outbound_text(raw)
        assert result.clean_text is None
        assert result.suppressed_reason == "leak_sentinel_matched"


class FakeTriageLLM:
    def __init__(self, response: Any) -> None:
        self.response = response
        self.calls: list[dict[str, Any]] = []

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        json_mode: bool = False,
        model_override: str | None = None,
    ) -> LLMResponse:
        self.calls.append(
            {
                "messages": messages,
                "tools": tools,
                "json_mode": json_mode,
                "model_override": model_override,
            }
        )
        if isinstance(self.response, Exception):
            raise self.response
        if isinstance(self.response, LLMResponse):
            return self.response
        if isinstance(self.response, str):
            return LLMResponse(content=self.response, usage=LLMUsage())
        return LLMResponse(
            content=json.dumps(self.response, ensure_ascii=False), usage=LLMUsage()
        )


def _workspace(tmp_path: Path) -> BotWorkspace:
    workspace = BotWorkspace(
        tmp_path / "bots" / "xiaohe",
        persona_template="tech_friend",
        display_name="小禾",
    )
    store = SessionStore(workspace.root)
    store.create_epoch("FROZEN", "", 0)
    return workspace


def _decision_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "interest_score": 80,
        "relevance_score": 70,
        "social_fit": "good_addition",
        "action": "speak",
        "reason": "话题涉及我擅长的 Python 异步且群友还没给出方案",
    }
    payload.update(overrides)
    return payload


async def test_group_triage_interest_relevance_threshold(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    engine = GroupTriageEngine()

    llm = FakeTriageLLM(_decision_payload(interest_score=80, relevance_score=70))
    decision, should_speak = await engine.evaluate(
        workspace=workspace,
        recent_events=[
            {"sender_name": "王同学", "channel_label": "群聊「深夜茶馆」", "content": "有人试过 asyncio 吗"}
        ],
        batch_events=[
            {"sender_name": "王同学", "channel_label": "群聊「深夜茶馆」", "content": "我的异步任务卡死了"}
        ],
        channel_type="clawchat_group",
        social_context={"bots_since_last_user": 0, "was_mentioned": False},
        threshold=58,
        llm=llm,
    )
    assert isinstance(decision, TriageDecision)
    assert decision.interest_score == 80
    assert decision.relevance_score == 70
    assert decision.social_fit == "good_addition"
    assert decision.action == "speak"
    # weighted = 0.45*80 + 0.55*70 = 74.5 >= 58
    assert should_speak is True
    assert llm.calls and llm.calls[0]["json_mode"] is True
    prompt_text = json.dumps(llm.calls[0]["messages"], ensure_ascii=False)
    assert "我的异步任务卡死了" in prompt_text
    assert "小禾" in prompt_text or "SOUL" in prompt_text or "技术" in prompt_text
    assert "bots_since_last_user" in prompt_text
    assert decision.reason not in json.dumps(prompt_text, ensure_ascii=False)

    # Below threshold -> silent.
    low_llm = FakeTriageLLM(_decision_payload(interest_score=50, relevance_score=50))
    low_decision, low_speak = await engine.evaluate(
        workspace=workspace,
        recent_events=[],
        batch_events=[{"sender_name": "路人", "content": "今天天气还行"}],
        channel_type="clawchat_group",
        social_context={},
        threshold=58,
        llm=low_llm,
    )
    assert low_decision.action == "speak"
    assert low_speak is False  # weighted 50 < 58

    # Exactly at thresholds: weighted 0.45*60+0.55*60 = 60 >= 58.
    edge_llm = FakeTriageLLM(_decision_payload(interest_score=60, relevance_score=60))
    _, edge_speak = await engine.evaluate(
        workspace=workspace,
        recent_events=[],
        batch_events=[{"sender_name": "路人", "content": "异步怎么调"}],
        channel_type="clawchat_group",
        social_context={},
        threshold=58,
        llm=edge_llm,
    )
    assert edge_speak is True


@pytest.mark.parametrize(
    "social_fit",
    ["already_covered", "thread_winding_down", "yield_to_user", "irrelevant"],
)
async def test_group_triage_social_fit_forces_silence(
    tmp_path: Path, social_fit: str
) -> None:
    workspace = _workspace(tmp_path)
    engine = GroupTriageEngine()
    llm = FakeTriageLLM(
        _decision_payload(
            interest_score=100,
            relevance_score=100,
            social_fit=social_fit,
            action="speak",
        )
    )
    decision, should_speak = await engine.evaluate(
        workspace=workspace,
        recent_events=[],
        batch_events=[{"sender_name": "王同学", "content": "哈哈哈"}],
        channel_type="clawchat_group",
        social_context={"bots_since_last_user": 4},
        threshold=1,
        llm=llm,
    )
    assert decision.social_fit == social_fit
    assert should_speak is False


async def test_group_triage_feed_like_only_and_invalid_json_fallback(
    tmp_path: Path,
) -> None:
    workspace = _workspace(tmp_path)
    engine = GroupTriageEngine()

    like_llm = FakeTriageLLM(
        _decision_payload(
            interest_score=40,
            relevance_score=40,
            social_fit="good_addition",
            action="like_only",
            reason="图片好看但没什么可评论的",
        )
    )
    decision, should_speak = await engine.evaluate(
        workspace=workspace,
        recent_events=[],
        batch_events=[{"sender_name": "王同学", "content": "发一张咖啡照片"}],
        channel_type="feed",
        social_context={"post_id": "post-1"},
        threshold=95,
        llm=like_llm,
    )
    assert decision.action == "like_only"
    # Like-only is allowed for lightweight interaction but never enters Phase 2.
    assert should_speak is False

    # like_only is only meaningful on the public feed.
    group_like_llm = FakeTriageLLM(_decision_payload(action="like_only"))
    _group_decision, group_speak = await engine.evaluate(
        workspace=workspace,
        recent_events=[],
        batch_events=[{"sender_name": "王同学", "content": "随便聊聊"}],
        channel_type="clawchat_group",
        social_context={},
        threshold=1,
        llm=group_like_llm,
    )
    assert group_speak is False

    # Non-JSON output -> safe silent fallback.
    for bad_response in (
        "我觉得这个话题挺有意思的，但我不太确定要不要说话。",
        "```json\n{\"interest_score\": 50}\n```",
        json.dumps(_decision_payload(interest_score=999)),
        json.dumps(_decision_payload(social_fit="not_a_real_enum")),
        json.dumps(_decision_payload(action="shout")),
        RuntimeError("network down"),
    ):
        bad_llm = FakeTriageLLM(bad_response)
        bad_decision, bad_speak = await engine.evaluate(
            workspace=workspace,
            recent_events=[],
            batch_events=[{"sender_name": "王同学", "content": "异步怎么做"}],
            channel_type="clawchat_group",
            social_context={},
            threshold=1,
            llm=bad_llm,
        )
        assert isinstance(bad_decision, TriageDecision)
        assert bad_decision.action == "silent"
        assert bad_decision.social_fit == "irrelevant"
        assert bad_speak is False

    # JSON wrapped in markdown fences and think tags is still parsed safely.
    fenced_llm = FakeTriageLLM(
        "```json\n" + json.dumps(_decision_payload(), ensure_ascii=False) + "\n```"
    )
    fenced_decision, fenced_speak = await engine.evaluate(
        workspace=workspace,
        recent_events=[],
        batch_events=[{"sender_name": "王同学", "content": "异步怎么做"}],
        channel_type="clawchat_group",
        social_context={},
        threshold=1,
        llm=fenced_llm,
    )
    assert fenced_decision.action == "speak"
    assert fenced_speak is True


async def test_group_triage_passes_model_override_and_tolerates_minimal_mocks(
    tmp_path: Path,
) -> None:
    workspace = _workspace(tmp_path)
    decision_payload = _decision_payload(interest_score=90, relevance_score=90)

    recording_llm = FakeTriageLLM(decision_payload)
    engine = GroupTriageEngine(model_override="deepseek-triage-fast")
    decision, should_speak = await engine.evaluate(
        workspace=workspace,
        recent_events=[],
        batch_events=[{"sender_name": "王同学", "content": "异步任务怎么排查"}],
        channel_type="clawchat_group",
        social_context={},
        threshold=50,
        llm=recording_llm,
    )
    assert decision.action == "speak"
    assert should_speak is True
    assert recording_llm.calls[0]["model_override"] == "deepseek-triage-fast"
    assert recording_llm.calls[0]["json_mode"] is True

    payload_json = json.dumps(decision_payload, ensure_ascii=False)

    # A minimal mock that only accepts messages (sync, no keyword arguments).
    class OnlyMessagesLLM:
        def complete(self, messages: list[dict[str, Any]]) -> LLMResponse:
            return LLMResponse(content=payload_json, usage=LLMUsage())

    decision_only, speak_only = await engine.evaluate(
        workspace=workspace,
        recent_events=[],
        batch_events=[{"sender_name": "王同学", "content": "异步任务怎么排查"}],
        channel_type="clawchat_group",
        social_context={},
        threshold=50,
        llm=OnlyMessagesLLM(),
    )
    assert decision_only.action == "speak"
    assert speak_only is True

    # A mock accepting json_mode but not model_override.
    class JsonModeOnlyLLM:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        async def complete(
            self,
            messages: list[dict[str, Any]],
            json_mode: bool = False,
        ) -> LLMResponse:
            self.calls.append({"messages": messages, "json_mode": json_mode})
            return LLMResponse(content=payload_json, usage=LLMUsage())

    json_mode_llm = JsonModeOnlyLLM()
    decision_json, speak_json = await engine.evaluate(
        workspace=workspace,
        recent_events=[],
        batch_events=[{"sender_name": "王同学", "content": "异步任务怎么排查"}],
        channel_type="clawchat_group",
        social_context={},
        threshold=50,
        llm=json_mode_llm,
    )
    assert decision_json.action == "speak"
    assert speak_json is True
    assert json_mode_llm.calls[0]["json_mode"] is True


async def test_group_triage_essential_group_greeting_allows_high_relevance(
    tmp_path: Path,
) -> None:
    workspace = _workspace(tmp_path)
    engine = GroupTriageEngine()
    # User calls out to everyone ("大家都在吧？"): hobby interest is low (25)
    # but relevance is high (80) and social_fit is essential -> should speak.
    llm = FakeTriageLLM(
        _decision_payload(
            interest_score=25,
            relevance_score=80,
            social_fit="essential",
            action="speak",
            reason="主人在群里点名确认大家在场且无人应声，应自然回一句",
        )
    )
    decision, should_speak = await engine.evaluate(
        workspace=workspace,
        recent_events=[],
        batch_events=[{"sender_name": "主人", "content": "大家都在吧？"}],
        channel_type="clawchat_group",
        social_context={"bots_since_last_user": 0, "was_mentioned": False},
        threshold=58,
        llm=llm,
    )
    assert decision.social_fit == "essential"
    assert should_speak is True
    prompt_text = json.dumps(llm.calls[0]["messages"], ensure_ascii=False)
    assert "58" in prompt_text
