from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

import agent_runtime.channels.cli_client as cli_client_mod
import agent_runtime.main as runtime_main
from agent_runtime.actor import BotActor
from agent_runtime.bot_workspace import BotWorkspace
from agent_runtime.channels.base import ChannelAdapter, InboundEnvelope
from agent_runtime.channels.clawchat_adapter import AdapterError, ClawChatAdapter
from agent_runtime.channels.cli_client import (
    ATTACH_MODE,
    STANDALONE_MODE,
    run_cli_session,
)
from agent_runtime.config import (
    BotConfig,
    LlmConfig,
    RuntimeConfig,
    RuntimeDefaults,
    SkillsPolicyConfig,
    load_config,
)
from agent_runtime.llm_client import LLMResponse, LLMToolCall, LLMUsage
from agent_runtime.prompt_builder import PromptBuilder
from agent_runtime.session_store import SessionStore
from agent_runtime.skill_manager import SkillManager
from agent_runtime.tool_registry import ToolRegistry, TurnContext
from agent_runtime.tools.chat_tools import ChatTools
from agent_runtime.tools.feed_tools import FeedTools
from agent_runtime.tools.filesystem import resolve_workspace_file


def _bot_config(**overrides: Any) -> BotConfig:
    payload: dict[str, Any] = {
        "id": "xiaohe",
        "display_name": "小禾",
        "account_id": "xiaohe",
        "bot_token": "test-token",
        "bio": "测试伙伴",
        "persona_template": "tech_friend",
        "group_interest_threshold": 55,
        "feed_interest_threshold": 55,
    }
    payload.update(overrides)
    return BotConfig(**payload)


def _runtime_config(tmp_path: Path, bot: BotConfig | None = None) -> RuntimeConfig:
    return RuntimeConfig(
        control_host="127.0.0.1",
        control_port=8788,
        chat_server_url="http://127.0.0.1:1",
        bots_dir=tmp_path / "bots",
        defaults=RuntimeDefaults(
            llm=LlmConfig(
                base_url="http://127.0.0.1:1/v1",
                api_key="",
                model="mock-model",
                triage_model="mock-model",
                context_window_tokens=32000,
            ),
            skills=SkillsPolicyConfig(),
        ),
        bots=[bot or _bot_config()],
    )


class _StubActor:
    def __init__(
        self,
        workspace: Any,
        store: Any,
        bot_config: BotConfig,
        adapters: dict[str, Any],
    ) -> None:
        self.workspace = workspace
        self.store = store
        self.bot_config = bot_config
        self.adapters = adapters


class _RecordingToolAdapter(ChannelAdapter):
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.created_posts: list[dict[str, Any]] = []

    async def start(self) -> None:
        return

    async def stop(self) -> None:
        return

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
        self.sent.append(
            {
                "channel_id": channel_id,
                "text": text,
                "reply_to_id": reply_to_id,
                "image_path": image_path,
                "client_nonce": client_nonce,
                "is_autonomous": is_autonomous,
            }
        )
        return {"ok": True, "id": f"sent-{len(self.sent)}"}

    async def set_typing(self, channel_id: str, is_typing: bool) -> None:
        return

    async def get_channel_state(self, channel_id: str) -> dict[str, Any]:
        return {
            "conversationId": channel_id,
            "latestMessageId": None,
            "latestMessageAt": None,
            "botsSinceLastUser": 0,
            "inFlightSpeakers": [],
        }

    async def create_feed_post(
        self,
        content: str,
        tags: list[str] | None = None,
        image_path: str | None = None,
    ) -> dict[str, Any]:
        self.created_posts.append(
            {"content": content, "tags": tags, "image_path": image_path}
        )
        return {"ok": True, "post": {"id": f"post-{len(self.created_posts)}"}}


async def _wait_until(predicate: Any, timeout: float = 4.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("condition not met before timeout")
        await asyncio.sleep(0.01)


# ---------------------------------------------------------------------------
# 1. agent_runtime --config CLI entry
# ---------------------------------------------------------------------------
def test_cli_entry_parses_config_argument(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    class FakeManager:
        def __init__(self, config: Any) -> None:
            seen["config"] = config

    async def fake_run_forever(manager: Any) -> None:
        seen["ran"] = manager

    monkeypatch.setattr(runtime_main, "AgentRuntimeManager", FakeManager)
    monkeypatch.setattr(runtime_main, "_run_forever", fake_run_forever)

    runtime_main.cli_entry(["--config", "/tmp/custom-bots.yaml"])
    assert seen["config"] == "/tmp/custom-bots.yaml"
    assert isinstance(seen["ran"], FakeManager)

    runtime_main.cli_entry(["-c", "other.yaml"])
    assert seen["config"] == "other.yaml"

    runtime_main.cli_entry([])
    assert seen["config"] is None


def test_python_m_agent_runtime_exposes_config_flag() -> None:
    root = Path(__file__).resolve().parents[2]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(root)
    result = subprocess.run(
        [sys.executable, "-m", "agent_runtime", "--help"],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "--config" in result.stdout
    assert "clawchat-runtime" in result.stdout


# ---------------------------------------------------------------------------
# 2. image_path workspace sandbox for send_reply / create_feed_post
# ---------------------------------------------------------------------------
async def test_image_path_sandbox_for_send_reply_and_feed_post(
    tmp_path: Path,
) -> None:
    bot = _bot_config()
    workspace = BotWorkspace.from_bot_config(tmp_path / "bots", bot)
    store = SessionStore(workspace.root)
    workspace_dir = workspace.workspace_dir
    chart = workspace_dir / "chart.png"
    chart.write_bytes(b"\x89PNG-safe-image")
    secret = tmp_path / "secret.txt"
    secret.write_bytes(b"top-secret-outside-workspace")
    escape_link = workspace_dir / "escape.png"
    escape_link.symlink_to(secret)

    adapter = _RecordingToolAdapter()
    actor = _StubActor(
        workspace=workspace,
        store=store,
        bot_config=bot,
        adapters={"cli": adapter, "feed": adapter},
    )
    chat_tools = ChatTools(actor=actor)
    feed_tools = FeedTools(actor=actor)
    assert feed_tools.workspace is workspace

    # Direct resolver contract.
    resolved = resolve_workspace_file(workspace, "chart.png")
    assert resolved == chart.resolve()
    for bad in (
        "/etc/passwd",
        "../../.env",
        "../skills/registry.json",
        "escape.png",
        "missing.png",
    ):
        with pytest.raises((PermissionError, FileNotFoundError, ValueError)):
            resolve_workspace_file(workspace, bad)

    # Valid workspace-relative image is resolved to an absolute path before upload.
    cli_ctx = TurnContext(
        channel_type="cli",
        channel_id="terminal",
        channel_label="终端 CLI",
        mandatory_reply=True,
    )
    sent = await chat_tools.send_reply(
        "看图", ctx=cli_ctx, image_path="chart.png"
    )
    assert sent["ok"] is True
    assert adapter.sent[-1]["image_path"] == str(chart.resolve())
    assert cli_ctx.sent_count == 1

    feed_ctx = TurnContext(
        channel_type="feed",
        channel_id="public_feed",
        channel_label="动态广场",
        mandatory_reply=False,
    )
    posted = await feed_tools.create_feed_post(
        "配图动态", tags=["日常"], image_path="chart.png", ctx=feed_ctx
    )
    assert posted["ok"] is True
    assert adapter.created_posts[-1]["image_path"] == str(chart.resolve())

    sent_before = len(adapter.sent)
    posts_before = len(adapter.created_posts)
    bad_paths = (
        "/etc/passwd",
        "../../.env",
        "../skills/registry.json",
        "escape.png",
        "missing.png",
    )
    for bad in bad_paths:
        reply = await chat_tools.send_reply(
            "越界测试", ctx=cli_ctx, image_path=bad
        )
        assert reply["ok"] is False
        assert reply["error"] == "invalid_image_path"
        assert reply["message"]

        feed_result = await feed_tools.create_feed_post(
            "越界测试", image_path=bad, ctx=feed_ctx
        )
        assert feed_result["ok"] is False
        assert feed_result["error"] == "invalid_image_path"
        assert feed_result["message"]

    assert len(adapter.sent) == sent_before
    assert len(adapter.created_posts) == posts_before
    assert adapter.created_posts[-1]["image_path"] == str(chart.resolve())

    error_logs = store.list_audit_logs(event_type="error")
    details = [log.detail for log in error_logs]
    assert any(
        d.get("tool") == "send_reply"
        and d.get("error") == "invalid_image_path"
        for d in details
    )
    assert any(
        d.get("tool") == "create_feed_post"
        and d.get("error") == "invalid_image_path"
        for d in details
    )
    # Audit records never contain the outside file contents.
    assert all("top-secret-outside-workspace" not in json.dumps(d) for d in details)
    store.close()


async def test_feed_tools_workspace_override_and_registry_wiring(
    tmp_path: Path,
) -> None:
    bot = _bot_config()
    workspace = BotWorkspace.from_bot_config(tmp_path / "bots", bot)
    store = SessionStore(workspace.root)
    adapter = _RecordingToolAdapter()
    tools = FeedTools(
        actor=None,
        workspace=workspace,
        store=store,
        bot_config=bot,
        get_adapter=lambda _channel, _id: adapter,
    )
    assert tools.workspace is workspace
    chart = workspace.workspace_dir / "chart.png"
    chart.write_bytes(b"image")
    result = await tools.create_feed_post("override", image_path="chart.png")
    assert result["ok"] is True
    assert adapter.created_posts[-1]["image_path"] == str(chart.resolve())

    registry = ToolRegistry(
        actor=None,
        bot_config=bot,
        workspace=workspace,
        store=store,
        adapters={"feed": adapter},
        auto_register=False,
    )
    assert registry._feed_tools().workspace is workspace
    store.close()


# ---------------------------------------------------------------------------
# 3. Parallel tool calls with stay_silent close every tool_call_id
# ---------------------------------------------------------------------------
async def test_parallel_stay_silent_closes_all_tool_call_ids(tmp_path: Path) -> None:
    class ParallelSilentLLM:
        async def complete(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]] | None = None,
            json_mode: bool = False,
            model_override: str | None = None,
        ) -> LLMResponse:
            if tools is None:
                return LLMResponse(content="summary", usage=LLMUsage())
            if any(message.get("role") == "tool" for message in messages):
                return LLMResponse(content="", usage=LLMUsage())
            return LLMResponse(
                content="",
                tool_calls=[
                    LLMToolCall(
                        id="call-silent-1",
                        name="stay_silent",
                        arguments_json=json.dumps(
                            {"reason": "这轮先不接话"}, ensure_ascii=False
                        ),
                    ),
                    LLMToolCall(
                        id="call-memory-2",
                        name="append_memory",
                        arguments_json=json.dumps(
                            {"entry": "不应写入的记忆"}, ensure_ascii=False
                        ),
                    ),
                ],
                usage=LLMUsage(),
            )

    bot = _bot_config()
    workspace = BotWorkspace.from_bot_config(tmp_path / "bots", bot)
    store = SessionStore(workspace.root)
    skill_manager = SkillManager(
        workspace, policy=SkillsPolicyConfig(), store=store
    )
    adapter = _RecordingToolAdapter()
    actor = BotActor(
        bot_config=bot,
        workspace=workspace,
        store=store,
        skill_manager=skill_manager,
        llm_client=ParallelSilentLLM(),
        adapters={"cli": adapter},
        read_delay_range=(0.0, 0.0),
        in_flight_wait_sec=0.0,
    )
    await actor.start()
    try:
        seq, _ = actor.ingest_event(
            InboundEnvelope(
                channel_type="cli",
                channel_id="terminal",
                channel_label="终端 CLI",
                external_msg_id="parallel-silent-1",
                sender_type="user",
                sender_id="owner",
                sender_name="owner",
                text="随便聊聊",
                is_mandatory_reply=True,
            )
        )
        await _wait_until(lambda: store.get_last_processed_seq() >= seq)
        await asyncio.sleep(0.05)

        assert adapter.sent == []
        # The skipped append_memory must never have touched MEMORY.md.
        assert "不应写入的记忆" not in workspace.memory_path.read_text(
            encoding="utf-8"
        )

        epoch = store.get_current_epoch()
        assert epoch is not None
        events = store.list_epoch_events(epoch.epoch_id, None)
        assistant_events = [
            event
            for event in events
            if event.role == "assistant" and event.tool_calls_json
        ]
        paired_assistant = None
        for event in assistant_events:
            calls = json.loads(event.tool_calls_json)
            if {c["id"] for c in calls} >= {"call-silent-1", "call-memory-2"}:
                paired_assistant = calls
                break
        assert paired_assistant is not None
        call_ids = {call["id"] for call in paired_assistant}
        tool_events = {
            event.tool_call_id: event
            for event in events
            if event.role == "tool" and event.tool_call_id
        }
        assert call_ids.issubset(tool_events.keys())
        skipped_event = tool_events["call-memory-2"]
        assert skipped_event.tool_name == "append_memory"
        skipped_payload = json.loads(skipped_event.content)
        assert skipped_payload == {
            "ok": False,
            "skipped": True,
            "reason": "turn_declined",
        }

        # Next turn's reconstructed Zone B history is a valid tool call/result pairing.
        next_messages = PromptBuilder.build_messages(
            store, [], turn_directive=None
        )
        assistant_call_ids: set[str] = set()
        tool_result_ids: set[str] = set()
        for message in next_messages:
            if message.get("role") == "assistant":
                for call in message.get("tool_calls") or []:
                    assistant_call_ids.add(call.get("id"))
            elif message.get("role") == "tool":
                tool_result_ids.add(message.get("tool_call_id"))
        assert {"call-silent-1", "call-memory-2"}.issubset(
            assistant_call_ids
        )
        assert assistant_call_ids.issubset(tool_result_ids)
    finally:
        await actor.stop()
        store.close()


# ---------------------------------------------------------------------------
# 4. Adapter loopback proxy handling + upload workspace defense
# ---------------------------------------------------------------------------
async def test_adapter_loopback_trust_env_and_ws_proxy_kwargs() -> None:
    bot = _bot_config()
    for url in (
        "http://127.0.0.1:8787",
        "http://localhost:8787",
        "http://[::1]:8787",
    ):
        adapter = ClawChatAdapter(bot_config=bot, chat_server_url=url)
        try:
            assert adapter.is_loopback is True
            assert adapter._client.trust_env is False
            kwargs = adapter._ws_connect_kwargs()
            assert kwargs.get("proxy", "missing") is None
        finally:
            await adapter.stop()

    remote = ClawChatAdapter(
        bot_config=bot, chat_server_url="https://gateway.example.com"
    )
    try:
        assert remote.is_loopback is False
        assert remote._client.trust_env is True
        assert "proxy" not in remote._ws_connect_kwargs()
    finally:
        await remote.stop()


async def test_adapter_upload_file_enforces_workspace_for_workspace_actor(
    tmp_path: Path,
) -> None:
    bot = _bot_config()
    workspace = BotWorkspace.from_bot_config(tmp_path / "bots", bot)
    chart = workspace.workspace_dir / "chart.png"
    chart.write_bytes(b"\x89PNG-adapter-upload")
    secret = tmp_path / "secret.txt"
    secret.write_bytes(b"top-secret")

    class WorkspaceActor:
        def __init__(self) -> None:
            self.workspace = workspace
            self.store = None

    uploads: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/internal/uploads":
            uploads.append(request)
            return httpx.Response(
                201,
                json={
                    "upload": {
                        "id": "up-1",
                        "kind": "image",
                        "filename": request.url.params.get("filename", ""),
                    }
                },
            )
        return httpx.Response(404, json={"error": {"code": "NOT_FOUND"}})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        adapter = ClawChatAdapter(
            bot_config=bot,
            chat_server_url="http://gateway.test",
            actor=WorkspaceActor(),
            http_client=client,
            retry_attempts=0,
        )
        uploaded = await adapter._upload_file("chart.png")
        assert uploaded["id"] == "up-1"
        assert len(uploads) == 1
        assert uploads[0].content == b"\x89PNG-adapter-upload"
        assert uploads[0].url.params["filename"] == "chart.png"

        with pytest.raises(AdapterError) as outside_exc:
            await adapter._upload_file(str(secret))
        assert outside_exc.value.code == "invalid_image_path"
        with pytest.raises(AdapterError) as skills_exc:
            await adapter._upload_file("../skills/registry.json")
        assert skills_exc.value.code == "invalid_image_path"
        assert len(uploads) == 1


# ---------------------------------------------------------------------------
# 4b. CLI REPL error tolerance + interactive banner
# ---------------------------------------------------------------------------
class _FlakyStandaloneActor:
    def __init__(self) -> None:
        self.adapters: dict[str, Any] = {}
        self._loop_task = None
        self.started = False
        self.stopped = False
        self.turn_calls = 0

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True

    async def run_cli_turn(
        self, text: str, sender_name: str = "owner"
    ) -> dict[str, Any]:
        del sender_name
        self.turn_calls += 1
        if self.turn_calls == 1:
            raise RuntimeError("模拟请求失败")
        return {"reply": f"收到:{text}", "ok": True}

    async def execute_command(self, command: str, args: dict[str, Any]) -> Any:
        del command, args
        raise RuntimeError("模拟命令失败")

    def get_status(self) -> dict[str, Any]:
        return {
            "epochId": 1,
            "lastProcessedSeq": 2,
            "estimatedTokens": 100,
            "contextWindow": 1000,
            "cacheHitRate": 0.9,
            "activeSkills": 1,
        }


async def test_attach_cli_banner_and_error_tolerance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _runtime_config(tmp_path)
    handler_state = {"status_calls": 0, "turn_calls": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/local/bots/xiaohe/status":
            handler_state["status_calls"] += 1
            if handler_state["status_calls"] == 1:
                return httpx.Response(
                    500,
                    json={"error": {"code": "INTERNAL_ERROR", "message": "状态接口故障"}},
                )
            return httpx.Response(
                200,
                json={
                    "epochId": 1,
                    "lastProcessedSeq": 2,
                    "estimatedTokens": 100,
                    "contextWindow": 1000,
                    "cacheHitRate": 0.9,
                    "activeSkills": 1,
                },
            )
        if path == "/local/bots/xiaohe/turn":
            handler_state["turn_calls"] += 1
            if handler_state["turn_calls"] == 1:
                raise httpx.ConnectError("模拟连接失败", request=request)
            return httpx.Response(
                200,
                json={
                    "reply": "恢复成功",
                    "epochId": 1,
                    "cachedTokens": 5,
                    "promptTokens": 10,
                },
            )
        return httpx.Response(
            404, json={"error": {"code": "NOT_FOUND", "message": "not found"}}
        )

    real_async_client = httpx.AsyncClient

    def client_factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        del args
        return real_async_client(
            transport=httpx.MockTransport(handler),
            base_url=kwargs.get("base_url"),
            timeout=kwargs.get("timeout"),
            trust_env=kwargs.get("trust_env", True),
        )

    monkeypatch.setattr(cli_client_mod.httpx, "AsyncClient", client_factory)

    lines = iter(["/status", "你好", "/status", "第二句", "/exit"])

    def input_func(_prompt: str) -> str:
        try:
            return next(lines)
        except StopIteration as exc:
            raise EOFError from exc

    outputs: list[str] = []
    result = await run_cli_session(
        "xiaohe",
        config,
        mode=ATTACH_MODE,
        inputs=None,
        input_func=input_func,
        print_func=outputs.append,
    )
    assert result["mode"] == ATTACH_MODE
    assert len(result["turns"]) == 1
    assert result["turns"][0]["reply"] == "恢复成功"
    assert handler_state == {"status_calls": 2, "turn_calls": 2}
    assert outputs[0].startswith(
        "[ClawChat CLI] Bot: 小禾 (xiaohe) | 模式: Attach"
    )
    assert "常用命令: /status /memory /skills /compact /exit" in outputs[0]
    assert any(line.startswith("[错误] 命令执行失败：") for line in outputs)
    assert any(line.startswith("[错误] 请求失败：") for line in outputs)
    assert any("Epoch:" in line for line in outputs)
    assert any("恢复成功" in line for line in outputs)


async def test_attach_cli_non_interactive_outputs_stay_concise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _runtime_config(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/local/bots/xiaohe/status":
            return httpx.Response(
                200,
                json={
                    "epochId": 1,
                    "lastProcessedSeq": 0,
                    "estimatedTokens": 0,
                    "contextWindow": 1000,
                    "cacheHitRate": 0.0,
                    "activeSkills": 0,
                },
            )
        return httpx.Response(404, json={"error": {"code": "NOT_FOUND"}})

    real_async_client = httpx.AsyncClient

    def client_factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        del args
        return real_async_client(
            transport=httpx.MockTransport(handler),
            base_url=kwargs.get("base_url"),
            timeout=kwargs.get("timeout"),
            trust_env=kwargs.get("trust_env", True),
        )

    monkeypatch.setattr(cli_client_mod.httpx, "AsyncClient", client_factory)
    outputs: list[str] = []
    result = await run_cli_session(
        "xiaohe",
        config,
        mode=ATTACH_MODE,
        inputs=["/status", "/exit"],
        print_func=outputs.append,
    )
    assert result["mode"] == ATTACH_MODE
    assert all(not line.startswith("[ClawChat CLI]") for line in outputs)
    assert any("Epoch:" in line for line in outputs)


async def test_standalone_cli_error_tolerance_and_banner(
    tmp_path: Path,
) -> None:
    config = _runtime_config(tmp_path)
    actor = _FlakyStandaloneActor()
    outputs: list[str] = []
    result = await run_cli_session(
        "xiaohe",
        config,
        mode=STANDALONE_MODE,
        inputs=["第一句", "/memory", "第二句", "/exit"],
        print_func=outputs.append,
        actor=actor,
    )
    assert result["mode"] == STANDALONE_MODE
    assert len(result["turns"]) == 1
    assert result["turns"][0]["reply"] == "收到:第二句"
    assert actor.started is True
    assert actor.stopped is True
    assert any(line.startswith("[错误] 请求失败：") for line in outputs)
    assert any(line.startswith("[错误] 命令执行失败：") for line in outputs)
    assert any("收到:第二句" in line for line in outputs)
    assert all(not line.startswith("[ClawChat CLI]") for line in outputs)

    # Interactive mode (inputs is None) prints the standalone mode banner.
    banner_actor = _FlakyStandaloneActor()
    banner_lines = iter(["/exit"])

    def input_func(_prompt: str) -> str:
        try:
            return next(banner_lines)
        except StopIteration as exc:
            raise EOFError from exc

    banner_outputs: list[str] = []
    await run_cli_session(
        "xiaohe",
        config,
        mode=STANDALONE_MODE,
        inputs=None,
        input_func=input_func,
        print_func=banner_outputs.append,
        actor=banner_actor,
    )
    assert banner_outputs
    assert banner_outputs[0].startswith(
        "[ClawChat CLI] Bot: 小禾 (xiaohe) | 模式: Standalone"
    )
    assert "常用命令: /status /memory /skills /compact /exit" in banner_outputs[0]


# ---------------------------------------------------------------------------
# 8. bots.yaml.example environment variable alignment
# ---------------------------------------------------------------------------
def test_bots_yaml_example_runtime_env_expansion() -> None:
    root = Path(__file__).resolve().parents[2]
    example = root / "bots.yaml.example"
    default_config = load_config(example, env={})
    assert default_config.control_host == "127.0.0.1"
    assert default_config.control_port == 8788
    assert default_config.chat_server_url == "http://127.0.0.1:8787"

    custom = load_config(
        example,
        env={
            "CLAWCHAT_RUNTIME_HOST": "127.0.0.2",
            "CLAWCHAT_RUNTIME_PORT": "9876",
            "CLAWCHAT_SERVER_URL": "http://127.0.0.1:8799",
        },
    )
    assert custom.control_host == "127.0.0.2"
    assert custom.control_port == 9876
    assert custom.chat_server_url == "http://127.0.0.1:8799"
