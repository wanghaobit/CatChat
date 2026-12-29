from __future__ import annotations

import asyncio
import json
import re
import socket
from pathlib import Path
from typing import Any

import pytest

from agent_runtime.bot_workspace import BotWorkspace
from agent_runtime.channels.base import ChannelAdapter, InboundEnvelope
from agent_runtime.channels.cli_client import (
    ATTACH_MODE,
    STANDALONE_MODE,
    detect_launch_mode,
    run_cli_session,
)
from agent_runtime.config import (
    BotConfig,
    LlmConfig,
    RuntimeConfig,
    RuntimeDefaults,
    SkillsPolicyConfig,
)
from agent_runtime.llm_client import LLMResponse, LLMUsage
from agent_runtime.main import AgentRuntimeManager
from agent_runtime.session_store import SessionFileLock, SessionLockError, SessionStore


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class MemoryLLM:
    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        json_mode: bool = False,
        model_override: str | None = None,
    ) -> LLMResponse:
        text = json.dumps(messages, ensure_ascii=False)
        if json_mode:
            payload = {
                "interest_score": 80,
                "relevance_score": 80,
                "social_fit": "good_addition",
                "action": "speak",
                "reason": "ok",
            }
            return LLMResponse(
                content=json.dumps(payload, ensure_ascii=False),
                usage=LLMUsage(prompt_tokens=30, cached_tokens=20, completion_tokens=5),
            )
        if tools is not None:
            match = re.search(r"暗号是([^，。\s\\\"']+)", text)
            if match and ("暗号是什么" in text or "暗号" in text):
                reply = f"你之前说过，暗号是{match.group(1)}。"
            elif "暗号是" in text:
                phrase = text.split("暗号是", 1)[1]
                reply = "记住了：" + phrase[:12]
            else:
                reply = "好的。"
            return LLMResponse(
                content=reply,
                usage=LLMUsage(prompt_tokens=120, cached_tokens=90, completion_tokens=20),
            )
        return LLMResponse(content="summary", usage=LLMUsage())


class InMemoryAdapter(ChannelAdapter):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.actor = args[1] if len(args) > 1 else kwargs.get("actor")
        self.sent: list[dict[str, Any]] = []
        self.started = False

    def bind_actor(self, actor: Any) -> None:
        self.actor = actor

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.started = False

    async def send_text(
        self,
        channel_id: str,
        text: str,
        *,
        reply_to_id: str | None = None,
        image_path: str | None = None,
        client_nonce: str | None = None,
        is_autonomous: bool | None = None,
    ) -> dict[str, Any]:
        message_id = f"sent-{len(self.sent) + 1}"
        self.sent.append(
            {
                "id": message_id,
                "channel_id": channel_id,
                "text": text,
                "reply_to_id": reply_to_id,
            }
        )
        return {"ok": True, "id": message_id, "message": {"id": message_id}}

    async def set_typing(self, channel_id: str, is_typing: bool) -> None:
        return

    async def get_channel_state(self, channel_id: str) -> dict[str, Any]:
        latest = self.sent[-1]["id"] if self.sent else None
        return {
            "conversationId": channel_id,
            "latestMessageId": latest,
            "latestMessageAt": None,
            "botsSinceLastUser": 0,
            "inFlightSpeakers": [],
        }


def _config(tmp_path: Path, control_port: int) -> RuntimeConfig:
    return RuntimeConfig(
        control_host="127.0.0.1",
        control_port=control_port,
        chat_server_url="http://127.0.0.1:1",
        bots_dir=tmp_path / "bots",
        defaults=RuntimeDefaults(
            llm=LlmConfig(
                base_url="http://127.0.0.1:1/v1",
                api_key="",
                model="mock-model",
                triage_model="mock-triage",
                context_window_tokens=32000,
            ),
            skills=SkillsPolicyConfig(),
        ),
        bots=[
            BotConfig(
                id="xiaohe",
                display_name="小禾",
                account_id="xiaohe",
                bot_token="",
                bio="喜欢折腾代码和咖啡",
                persona_template="tech_friend",
                group_interest_threshold=50,
                feed_interest_threshold=50,
            )
        ],
    )


async def _wait_until(predicate: Any, timeout: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("condition not met before timeout")
        await asyncio.sleep(0.02)


async def test_single_session_and_dual_launch(tmp_path: Path) -> None:
    closed_port = _free_port()
    config = _config(tmp_path, closed_port)
    workspace = BotWorkspace.from_bot_config(config.bots_dir, config.bots[0])
    assert detect_launch_mode(runtime_config=config) == STANDALONE_MODE

    # 1) Standalone CLI records the secret in the singleton session timeline.
    standalone = await run_cli_session(
        "xiaohe",
        config,
        mode=STANDALONE_MODE,
        inputs=["暗号是螃蟹七号", "/status", "/memory", "/exit"],
        print_func=lambda _line: None,
        llm_client=MemoryLLM(),
    )
    assert standalone["mode"] == STANDALONE_MODE
    assert standalone["outputs"]
    assert "螃蟹七号" in standalone["outputs"][0]
    assert any("Epoch:" in line for line in standalone["outputs"])
    assert standalone["turns"] and "螃蟹七号" in standalone["turns"][0]["reply"]
    # Lock is released after CLI exits.
    with SessionFileLock(workspace.session_lock_path) as lock:
        assert lock.locked is True

    # 2) Manager (full-stack mode) shares the same session.sqlite and control bus.
    attach_port = _free_port()
    config.control_port = attach_port
    manager = AgentRuntimeManager(
        config,
        llm_factory=lambda _bot, _llm: MemoryLLM(),
        adapter_factory=lambda bot, actor, _cfg: InMemoryAdapter(bot, actor),
        read_delay_range=(0.0, 0.0),
        in_flight_wait_sec=0.0,
        start_control_bus=True,
    )
    await manager.start()
    try:
        assert (
            await asyncio.to_thread(detect_launch_mode, runtime_config=config)
        ) == ATTACH_MODE
        # Illegal second standalone process is blocked by the file lock.
        with pytest.raises(SessionLockError):
            SessionFileLock(workspace.session_lock_path).acquire()
        with pytest.raises(SessionLockError):
            await run_cli_session(
                "xiaohe",
                config,
                mode=STANDALONE_MODE,
                inputs=["抢锁"],
                print_func=lambda _line: None,
                llm_client=MemoryLLM(),
            )

        # 3) CLI Attach shares the same running actor and remembers the secret.
        attached = await run_cli_session(
            "xiaohe",
            config,
            mode=ATTACH_MODE,
            inputs=[
                "刚才说的暗号是什么",
                "/status",
                "/skills list",
                "/memory",
                "/exit",
            ],
            print_func=lambda _line: None,
        )
        assert attached["mode"] == ATTACH_MODE
        assert attached["turns"]
        assert "螃蟹七号" in attached["turns"][0]["reply"]
        assert "epochId" in attached["turns"][0]
        assert "cachedTokens" in attached["turns"][0]
        assert "promptTokens" in attached["turns"][0]
        assert any("Epoch:" in line for line in attached["outputs"])

        # 4) Simulated DM and @mention group messages read the same timeline.
        actor = manager.actors["xiaohe"]
        adapter = manager.adapters["xiaohe"]
        dm_seq, _ = actor.ingest_event(
            InboundEnvelope(
                channel_type="clawchat_dm",
                channel_id="dm-1",
                channel_label="私聊「王同学」",
                external_msg_id="dm-msg-1",
                sender_type="user",
                sender_id="u-1",
                sender_name="王同学",
                text="刚才的暗号是什么",
                is_mandatory_reply=True,
            )
        )
        group_seq, _ = actor.ingest_event(
            InboundEnvelope(
                channel_type="clawchat_group",
                channel_id="group-1",
                channel_label="群聊「技术闲聊」",
                external_msg_id="group-msg-1",
                sender_type="user",
                sender_id="u-1",
                sender_name="王同学",
                text="@小禾 暗号是什么",
                was_mentioned=True,
                is_mandatory_reply=True,
            )
        )
        await _wait_until(
            lambda: any(item["channel_id"] == "dm-1" for item in adapter.sent)
            and any(item["channel_id"] == "group-1" for item in adapter.sent)
        )
        dm_reply = next(item for item in adapter.sent if item["channel_id"] == "dm-1")
        group_reply = next(
            item for item in adapter.sent if item["channel_id"] == "group-1"
        )
        assert "螃蟹七号" in dm_reply["text"]
        assert "螃蟹七号" in group_reply["text"]
        status = await actor.execute_command("memory", {})
        assert status["ok"] is True
        assert actor.get_status()["botId"] == "xiaohe"
        assert actor.get_status()["lastProcessedSeq"] >= max(dm_seq, group_seq)

        # 5) Exactly one continuous timeline across channels in one DB file.
        store = SessionStore(workspace.root)
        try:
            events = store.fetch_unprocessed(0)
            seqs = [event.seq for event in events]
            assert seqs == sorted(seqs)
            assert len(seqs) == len(set(seqs))
            channels = {event.channel_type for event in events}
            assert {"cli", "clawchat_dm", "clawchat_group"} <= channels
            assert any("螃蟹七号" in event.content for event in events)
            assert store.get_last_processed_seq() >= max(seqs)
            assert store.count_events() > 0
        finally:
            store.close()
        db_files = list((tmp_path / "bots").glob("*/session.sqlite"))
        assert len(db_files) == 1
    finally:
        await manager.stop()

    # Stopping the manager releases every lock so standalone can take over.
    with SessionFileLock(workspace.session_lock_path):
        pass
    assert detect_launch_mode(runtime_config=config) == STANDALONE_MODE
