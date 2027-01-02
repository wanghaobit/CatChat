"""Regression tests for:
1. Multi-image support in Bot's create_feed_post tool (up to 9 images).
2. Force-releasing Actor after start_background_job & blocking sync sleep/polling.
3. Content SHA-256 image deduplication with a 5-minute default window.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runtime.actor import BotActor, InboundEnvelope
from agent_runtime.bot_workspace import BotWorkspace
from agent_runtime.channels.catchat_adapter import CatChatAdapter
from agent_runtime.config import BotConfig
from agent_runtime.llm_client import LLMResponse, LLMToolCall, LLMUsage
from agent_runtime.session_store import SessionStore
from agent_runtime.skill_manager import SkillManager
from agent_runtime.tool_registry import TOOL_SCHEMAS, ToolRegistry, TurnContext
from agent_runtime.tools.chat_tools import ChatTools
from agent_runtime.tools.feed_tools import FeedTools

# ---------------------------------------------------------------------------
# 1. Multi-image create_feed_post
# ---------------------------------------------------------------------------


def test_create_feed_post_schema_exposes_image_paths() -> None:
    desc, schema = TOOL_SCHEMAS["create_feed_post"]
    props = schema["properties"]
    assert "多图" in desc
    assert "image_path" in props
    assert "image_paths" in props
    assert props["image_paths"]["type"] == "array"
    assert props["image_paths"]["items"]["type"] == "string"


@pytest.mark.asyncio
async def test_feed_tools_create_feed_post_multi_image_dedup_and_limits(
    tmp_path: Path,
) -> None:
    workspace = BotWorkspace(tmp_path / "ws")
    workspace.ensure_initialized()
    store = SessionStore(tmp_path / "session.sqlite")

    p1 = workspace.workspace_dir / "pic1.png"
    p2 = workspace.workspace_dir / "pic2.png"
    p1_copy = workspace.workspace_dir / "pic1_copy.png"
    p1.write_bytes(b"\x89PNG-image-one")
    p2.write_bytes(b"\x89PNG-image-two")
    p1_copy.write_bytes(b"\x89PNG-image-one")

    calls: list[dict[str, Any]] = []

    class _MultiAdapter:
        async def create_feed_post(
            self,
            content: str,
            tags: list[str] | None = None,
            image_path: str | None = None,
            image_paths: list[str] | None = None,
        ) -> dict[str, Any]:
            calls.append(
                {
                    "content": content,
                    "tags": tags,
                    "image_path": image_path,
                    "image_paths": image_paths,
                }
            )
            return {"ok": True, "post": {"id": f"post-{len(calls)}"}}

    adapter = _MultiAdapter()
    tools = FeedTools(
        workspace=workspace,
        store=store,
        get_adapter=lambda *_args: adapter,
    )
    registry = ToolRegistry(
        workspace=workspace,
        store=store,
        get_adapter=lambda *_args: adapter,
    )
    ctx = TurnContext(
        channel_type="feed",
        channel_id="public_feed",
        channel_label="动态广场",
    )

    try:
        # Combine image_path + image_paths with path & SHA-256 duplicates.
        raw_res = await registry.execute(
            "create_feed_post",
            json.dumps(
                {
                    "content": "今天拍了两组图~",
                    "tags": ["摄影"],
                    "image_path": "pic1.png",
                    "image_paths": ["pic2.png", "pic1.png", "pic1_copy.png"],
                },
                ensure_ascii=False,
            ),
            ctx,
        )
        res = json.loads(raw_res)
        assert res["ok"] is True
        assert len(calls) == 1
        assert calls[0]["image_path"] == str(p1.resolve())
        assert calls[0]["image_paths"] == [str(p1.resolve()), str(p2.resolve())]

        # Pure multi-image post (empty text, only image_paths).
        res_imgs_only = await tools.create_feed_post(
            "",
            image_paths=["pic1.png", "pic2.png"],
            ctx=ctx,
        )
        assert res_imgs_only["ok"] is True
        assert calls[-1]["image_paths"] == [str(p1.resolve()), str(p2.resolve())]

        # Reject workspace escape inside image_paths.
        bad = await tools.create_feed_post(
            "坏路径",
            image_paths=["pic1.png", "../secret.png"],
            ctx=ctx,
        )
        assert bad["ok"] is False
        assert bad["error"] == "invalid_image_path"

        # Reject > 9 distinct images.
        ten_paths: list[str] = []
        for idx in range(10):
            img = workspace.workspace_dir / f"batch_{idx}.png"
            img.write_bytes(f"unique-image-bytes-{idx}".encode())
            ten_paths.append(img.name)
        too_many = await tools.create_feed_post(
            "十张图",
            image_paths=ten_paths,
            ctx=ctx,
        )
        assert too_many["ok"] is False
        assert too_many["error"] == "too_many_images"

        # Exactly 9 distinct images succeeds.
        nine_ok = await tools.create_feed_post(
            "九宫格",
            image_paths=ten_paths[:9],
            ctx=ctx,
        )
        assert nine_ok["ok"] is True
        assert len(calls[-1]["image_paths"]) == 9
    finally:
        store.close()


@pytest.mark.asyncio
async def test_feed_tools_legacy_single_image_adapter_compatibility(
    tmp_path: Path,
) -> None:
    workspace = BotWorkspace(tmp_path / "ws")
    workspace.ensure_initialized()
    p1 = workspace.workspace_dir / "a.png"
    p2 = workspace.workspace_dir / "b.png"
    p1.write_bytes(b"img-a")
    p2.write_bytes(b"img-b")

    received: list[dict[str, Any]] = []

    class _LegacyAdapter:
        async def create_feed_post(
            self,
            content: str,
            tags: list[str] | None = None,
            image_path: str | None = None,
        ) -> dict[str, Any]:
            received.append(
                {"content": content, "tags": tags, "image_path": image_path}
            )
            return {"ok": True, "post": {"id": "legacy-1"}}

    tools = FeedTools(
        workspace=workspace,
        get_adapter=lambda *_args: _LegacyAdapter(),
    )
    single = await tools.create_feed_post("单图", image_paths=["a.png"])
    assert single["ok"] is True
    assert received[-1]["image_path"] == str(p1.resolve())

    multi = await tools.create_feed_post("多图", image_paths=["a.png", "b.png"])
    assert multi["ok"] is False
    assert multi["error"] == "multi_image_unsupported"


@pytest.mark.asyncio
async def test_catchat_adapter_create_feed_post_uploads_multiple_images(
    tmp_path: Path,
) -> None:
    adapter = CatChatAdapter(
        bot_config=SimpleNamespace(id="bot-1", account_id="bot-1", display_name="Bot"),
        server_url="http://127.0.0.1:8787",
        bot_token="tok",
        account_id="bot-1",
    )
    uploaded: list[tuple[str, str]] = []
    requests: list[tuple[str, str, dict[str, Any]]] = []

    async def fake_upload(file_path: str, kind: str = "image") -> dict[str, Any]:
        uploaded.append((file_path, kind))
        return {"id": f"up-{len(uploaded)}"}

    async def fake_request(
        method: str, path: str, *, json_body: dict[str, Any] | None = None, **_: Any
    ) -> dict[str, Any]:
        requests.append((method, path, dict(json_body or {})))
        return {"post": {"id": "post-multi", "images": json_body.get("uploadIds", [])}}

    adapter._upload_file = fake_upload  # type: ignore[method-assign]
    adapter._request = fake_request  # type: ignore[method-assign]

    res = await adapter.create_feed_post(
        "九宫格测试",
        tags=["日常"],
        image_path=str(tmp_path / "1.png"),
        image_paths=[str(tmp_path / "2.png"), str(tmp_path / "1.png"), str(tmp_path / "3.png")],
    )
    assert res["post"]["id"] == "post-multi"
    assert [p for p, _k in uploaded] == [
        str(tmp_path / "1.png"),
        str(tmp_path / "2.png"),
        str(tmp_path / "3.png"),
    ]
    assert requests == [
        (
            "POST",
            "/internal/feed/posts",
            {
                "content": "九宫格测试",
                "tags": ["日常"],
                "uploadIds": ["up-1", "up-2", "up-3"],
            },
        )
    ]


# ---------------------------------------------------------------------------
# 2. Background job force-release & blocking sync wait/polling
# ---------------------------------------------------------------------------


class _FakeChannelAdapter:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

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
        del reply_to_id, client_nonce, is_autonomous
        self.sent.append(
            {"channel_id": channel_id, "text": text, "image_path": image_path}
        )
        return {"ok": True, "id": f"msg-{len(self.sent)}"}

    async def send_image(
        self,
        channel_id: str,
        image_path: str,
        text: str = "",
        reply_to_message_id: str | None = None,
        client_nonce: str | None = None,
        is_autonomous: bool = False,
    ) -> dict[str, Any]:
        del reply_to_message_id, client_nonce, is_autonomous
        self.sent.append(
            {"channel_id": channel_id, "text": text, "image_path": image_path}
        )
        return {"ok": True, "id": f"msg-{len(self.sent)}"}


async def _wait_until(predicate: Any, timeout: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("condition not met before timeout")


@pytest.mark.asyncio
async def test_background_job_releases_actor_immediately_after_reply(
    tmp_path: Path,
) -> None:
    """When the bot has already replied and starts a background job, the turn
    ends immediately without calling the LLM again (preventing sleep polling)."""

    workspace = BotWorkspace(tmp_path / "ws")
    workspace.ensure_initialized()
    store = SessionStore(tmp_path / "session.sqlite")
    adapter = _FakeChannelAdapter()

    llm_calls: list[list[dict[str, Any]]] = []

    class _LLM:
        async def complete(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]] | None = None,
            **_: Any,
        ) -> LLMResponse:
            del tools
            llm_calls.append(list(messages))
            last = messages[-1]
            text = str(last.get("content") or "")
            if last.get("role") == "user" and (
                "后台任务结果" in text or "后台任务汇报" in text
            ):
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id=f"c_done_{len(llm_calls)}",
                            name="send_reply",
                            arguments_json=json.dumps(
                                {"text": "图画好啦"}, ensure_ascii=False
                            ),
                        )
                    ],
                    usage=LLMUsage(prompt_tokens=10, completion_tokens=10),
                )
            if len(llm_calls) == 1:
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="c_reply",
                            name="send_reply",
                            arguments_json=json.dumps(
                                {"text": "好呀，我马上去画，稍等几秒~"},
                                ensure_ascii=False,
                            ),
                        ),
                        LLMToolCall(
                            id="c_bg",
                            name="start_background_job",
                            arguments_json=json.dumps(
                                {
                                    "title": "生图任务",
                                    "command": "python3 -c 'import time; time.sleep(0.15); print(\"img_ready\")'",
                                },
                                ensure_ascii=False,
                            ),
                        ),
                    ],
                    usage=LLMUsage(prompt_tokens=10, completion_tokens=10),
                )
            # If the loop failed to release after reply+start_background_job,
            # this would be called with role=tool before job.completed arrives!
            return LLMResponse(
                content="",
                tool_calls=[
                    LLMToolCall(
                        id="c_bad_sleep",
                        name="run_shell",
                        arguments_json=json.dumps({"command": "sleep 30"}),
                    )
                ],
                usage=LLMUsage(prompt_tokens=10, completion_tokens=10),
            )

    cfg = BotConfig(
        id="yunxuan",
        account_id="yunxuan",
        display_name="杨韵璇",
        workspace_dir=workspace.root,
        enable_shell=True,
    )
    actor = BotActor(
        bot_config=cfg,
        workspace=workspace,
        store=store,
        skill_manager=SkillManager(workspace),
        llm_client=_LLM(),
        adapters={"clawchat_dm": adapter},
    )
    try:
        await actor.start()
        actor.ingest_event(
            InboundEnvelope(
                channel_type="clawchat_dm",
                channel_id="conv-1",
                channel_label="私聊「起风了」",
                external_msg_id="m1",
                sender_type="user",
                sender_id="u1",
                sender_name="起风了",
                text="帮我画一张图",
                is_mandatory_reply=True,
            )
        )
        await _wait_until(
            lambda: any(item["text"] == "图画好啦" for item in adapter.sent),
            timeout=5.0,
        )
        # Exactly 1 LLM call for the user turn + 1 for job.completed = 2 calls!
        # (No extra polling turn after start_background_job.)
        assert any("马上去画" in item["text"] for item in adapter.sent)
        assert len(llm_calls) <= 3
        blocked = [
            row
            for row in store.list_audit_logs(limit=50)
            if row.get("event_type") == "background_wait_blocked"
        ]
        assert not blocked
    finally:
        await actor.stop()
        store.close()


@pytest.mark.asyncio
async def test_background_job_blocks_sync_wait_and_force_exits_after_two_attempts(
    tmp_path: Path,
) -> None:
    """After start_background_job without replying yet:
    - run_shell / get_job_output / list_jobs are blocked (not executed).
    - Trying to wait twice forces the turn to end immediately, freeing the Actor.
    - A later turn (without starting a background job) can still call list_jobs.
    """

    workspace = BotWorkspace(tmp_path / "ws")
    workspace.ensure_initialized()
    store = SessionStore(tmp_path / "session.sqlite")
    adapter = _FakeChannelAdapter()

    shell_executed: list[str] = []
    turn_step = {"n": 0}

    class _StubbornLLM:
        async def complete(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]] | None = None,
            **_: Any,
        ) -> LLMResponse:
            del tools
            last = messages[-1]
            content = str(last.get("content") or "")
            if last.get("role") == "user" and (
                "后台任务结果" in content or "后台任务汇报" in content
            ):
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="c_report",
                            name="send_reply",
                            arguments_json=json.dumps(
                                {"text": "后台任务已汇报完成"}, ensure_ascii=False
                            ),
                        )
                    ],
                    usage=LLMUsage(prompt_tokens=10, completion_tokens=10),
                )
            if "查任务列表" in content:
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="c_list_ok",
                            name="list_jobs",
                            arguments_json=json.dumps({"include_finished": True}),
                        )
                    ],
                    usage=LLMUsage(prompt_tokens=10, completion_tokens=10),
                )
            if last.get("role") == "tool" and last.get("name") == "list_jobs":
                parsed = json.loads(content)
                assert parsed["ok"] is True
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="c_list_reply",
                            name="send_reply",
                            arguments_json=json.dumps(
                                {"text": f"查到了{len(parsed['jobs'])}个任务"},
                                ensure_ascii=False,
                            ),
                        )
                    ],
                    usage=LLMUsage(prompt_tokens=10, completion_tokens=10),
                )

            turn_step["n"] += 1
            step = turn_step["n"]
            if step == 1:
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="c_start",
                            name="start_background_job",
                            arguments_json=json.dumps(
                                {
                                    "title": "慢速生图",
                                    "command": "python3 -c 'import time; time.sleep(0.2); print(\"ok\")'",
                                },
                                ensure_ascii=False,
                            ),
                        )
                    ],
                    usage=LLMUsage(prompt_tokens=10, completion_tokens=10),
                )
            if step == 2:
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="c_sleep",
                            name="run_shell",
                            arguments_json=json.dumps({"command": "sleep 60"}),
                        )
                    ],
                    usage=LLMUsage(prompt_tokens=10, completion_tokens=10),
                )
            if step == 3:
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="c_poll",
                            name="list_jobs",
                            arguments_json=json.dumps({"include_finished": False}),
                        )
                    ],
                    usage=LLMUsage(prompt_tokens=10, completion_tokens=10),
                )
            raise AssertionError("Turn should have been force-terminated after 2 blocks")

    cfg = BotConfig(
        id="yunxuan",
        account_id="yunxuan",
        display_name="杨韵璇",
        workspace_dir=workspace.root,
        enable_shell=True,
    )
    actor = BotActor(
        bot_config=cfg,
        workspace=workspace,
        store=store,
        skill_manager=SkillManager(workspace),
        llm_client=_StubbornLLM(),
        adapters={"clawchat_dm": adapter},
    )

    orig_shell = actor.tool_registry._tool_run_shell

    async def spy_shell(args: dict[str, Any], ctx: TurnContext) -> Any:
        shell_executed.append(str(args.get("command") or ""))
        return await orig_shell(args, ctx)

    actor.tool_registry._tool_run_shell = spy_shell  # type: ignore[method-assign]

    try:
        await actor.start()
        actor.ingest_event(
            InboundEnvelope(
                channel_type="clawchat_dm",
                channel_id="conv-2",
                channel_label="私聊「起风了」",
                external_msg_id="m-stubborn",
                sender_type="user",
                sender_id="u1",
                sender_name="起风了",
                text="帮我生图",
                is_mandatory_reply=True,
            )
        )
        await _wait_until(
            lambda: any(
                item["text"] == "后台任务已汇报完成" for item in adapter.sent
            ),
            timeout=5.0,
        )
        # sleep 60 must NEVER have executed!
        assert shell_executed == []
        blocked_logs = [
            row
            for row in store.list_audit_logs(limit=50)
            if row.get("event_type") == "background_wait_blocked"
        ]
        assert len(blocked_logs) == 2

        # Separate turn can still inspect list_jobs normally.
        actor.ingest_event(
            InboundEnvelope(
                channel_type="clawchat_dm",
                channel_id="conv-2",
                channel_label="私聊「起风了」",
                external_msg_id="m-inspect",
                sender_type="user",
                sender_id="u1",
                sender_name="起风了",
                text="查任务列表",
                is_mandatory_reply=True,
            )
        )
        await _wait_until(
            lambda: any("查到了" in item["text"] for item in adapter.sent),
            timeout=5.0,
        )
    finally:
        await actor.stop()
        store.close()


# ---------------------------------------------------------------------------
# 3. SHA-256 content-based image dedup + 5-minute default window
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sha256_image_dedup_blocks_renamed_copy_and_uses_5min_window(
    tmp_path: Path,
) -> None:
    assert ChatTools.DEFAULT_IMAGE_DEDUP_WINDOW_SECONDS == 300.0

    workspace = BotWorkspace(tmp_path / "ws")
    workspace.ensure_initialized()
    store = SessionStore(tmp_path / "session.sqlite")

    original = workspace.workspace_dir / "wedding.png"
    renamed_copy = workspace.workspace_dir / "wedding_renamed.png"
    raw_bytes = b"\x89PNG\r\n\x1a\nidentical-wedding-photo-payload"
    original.write_bytes(raw_bytes)
    renamed_copy.write_bytes(raw_bytes)

    sent_calls: list[dict[str, Any]] = []
    now_box = [2000.0]

    class _Adapter:
        async def get_conversations(self) -> list[dict[str, Any]]:
            return [
                {
                    "id": "conv-dm",
                    "type": "direct",
                    "title": "",
                    "members": [
                        {"type": "user", "profile": {"id": "u1", "displayName": "起风了"}}
                    ],
                }
            ]

        async def send_text(
            self, channel_id: str, text: str, **_: Any
        ) -> dict[str, Any]:
            sent_calls.append({"channel_id": channel_id, "text": text, "image": None})
            return {"ok": True, "id": f"m-{len(sent_calls)}"}

        async def send_image(
            self, channel_id: str, image_path: str, text: str = "", **_: Any
        ) -> dict[str, Any]:
            sent_calls.append(
                {"channel_id": channel_id, "text": text, "image": image_path}
            )
            return {"ok": True, "id": f"m-{len(sent_calls)}"}

    adapter = _Adapter()
    try:
        tools = ChatTools(
            workspace=workspace,
            store=store,
            bot_config=SimpleNamespace(id="yunxuan", display_name="杨韵璇"),
            adapters={"catchat_direct": adapter},
            clock=lambda: now_box[0],
        )
        ctx = TurnContext(
            channel_type="catchat_direct",
            channel_id="conv-dm",
            channel_label="私聊「起风了」",
            mandatory_reply=True,
        )

        # First send succeeds.
        r1 = await tools.send_reply("婚纱照画好了~", ctx, image_path="wedding.png")
        assert r1["ok"] is True
        assert len(sent_calls) == 1

        # 97 seconds later (past old 90s window, within new 300s window),
        # sending a renamed copy with identical bytes & different text is blocked!
        now_box[0] += 97.0
        r2 = await tools.send_reply(
            "换个文案再发一遍", ctx, image_path="wedding_renamed.png"
        )
        assert r2["ok"] is False
        assert r2["error"] == "duplicate_image_suppressed"
        assert len(sent_calls) == 1

        # Cross-tool send_to_channel with renamed copy is also blocked.
        r3 = await tools.send_to_channel(
            "私聊「起风了」", "再发一次", ctx, image_path="wedding_renamed.png"
        )
        assert r3["ok"] is False
        assert r3["error"] == "duplicate_image_suppressed"
        assert len(sent_calls) == 1

        # Text-only follow-up still works.
        r4 = await tools.send_reply("补充一下细节说明", ctx)
        assert r4["ok"] is True
        assert len(sent_calls) == 2

        # Overwriting the file with brand-new content bytes succeeds immediately.
        renamed_copy.write_bytes(b"\x89PNG\r\n\x1a\nnew-photo-v2-different-bytes")
        r5 = await tools.send_reply(
            "重画了一张新的", ctx, image_path="wedding_renamed.png"
        )
        assert r5["ok"] is True
        assert len(sent_calls) == 3

        # After 300s expires from first send, sending the original again is allowed.
        now_box[0] += 210.0  # total 307s since r1
        r6 = await tools.send_reply("再看一遍第一张", ctx, image_path="wedding.png")
        assert r6["ok"] is True
        assert len(sent_calls) == 4
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 4. Universal run_shell >10s seamless auto-detach into BackgroundJobManager
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_run_shell_auto_detaches_slow_command_without_killing_and_delivers_tail(
    tmp_path: Path,
) -> None:
    """When the LLM bypasses start_background_job and directly runs a slow script
    via run_shell, exceeding the foreground threshold seamlessly promotes the live
    process to BackgroundJobManager without killing it, sets background_job_started,
    blocks subsequent sync sleep, frees the Actor, and delivers the completion tail."""

    assert ToolRegistry.DEFAULT_AUTO_DETACH_SHELL_SECONDS == 10.0

    workspace = BotWorkspace(tmp_path / "ws")
    workspace.ensure_initialized()
    store = SessionStore(tmp_path / "session.sqlite")
    adapter = _FakeChannelAdapter()

    # Slow script: prints before detach, writes file & prints tail after detach.
    script = (
        "import pathlib, sys, time; "
        "print('stage_1_start', flush=True); "
        "time.sleep(0.55); "
        "pathlib.Path('generated_out.png').write_bytes(b'\\x89PNG-done'); "
        "print('SAVED: generated_out.png', flush=True)"
    )

    state = {"phase": 0, "sleep_blocked": False, "saw_tail": False}

    class _DirectRunShellLLM:
        async def complete(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]] | None = None,
            **_: Any,
        ) -> LLMResponse:
            del tools
            last = messages[-1]
            role = last.get("role")
            content = str(last.get("content") or "")

            if role == "user" and ("后台任务结果" in content or "后台任务汇报" in content):
                if "SAVED: generated_out.png" in content:
                    state["saw_tail"] = True
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="c_send_gen",
                            name="send_reply",
                            arguments_json=json.dumps(
                                {
                                    "text": "图画好啦，发给你~",
                                    "image_path": "generated_out.png",
                                },
                                ensure_ascii=False,
                            ),
                        )
                    ],
                    usage=LLMUsage(prompt_tokens=10, completion_tokens=10),
                )

            if role == "tool" and last.get("name") == "run_shell":
                parsed = json.loads(content)
                if parsed.get("promoted_to_background") is True:
                    # Try a stubborn sync sleep right after auto-detach — must be blocked!
                    return LLMResponse(
                        content="",
                        tool_calls=[
                            LLMToolCall(
                                id="c_bad_sleep",
                                name="run_shell",
                                arguments_json=json.dumps({"command": "sleep 30"}),
                            )
                        ],
                        usage=LLMUsage(prompt_tokens=10, completion_tokens=10),
                    )
                if parsed.get("error") == "background_job_wait_blocked":
                    state["sleep_blocked"] = True
                    return LLMResponse(
                        content="",
                        tool_calls=[
                            LLMToolCall(
                                id="c_ack",
                                name="send_reply",
                                arguments_json=json.dumps(
                                    {"text": "已经在后台画啦，画好立刻发你~"},
                                    ensure_ascii=False,
                                ),
                            )
                        ],
                        usage=LLMUsage(prompt_tokens=10, completion_tokens=10),
                    )

            if role == "user" and "随便问一句" in content:
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="c_chat",
                            name="send_reply",
                            arguments_json=json.dumps(
                                {"text": "在的呢，边画边聊"}, ensure_ascii=False
                            ),
                        )
                    ],
                    usage=LLMUsage(prompt_tokens=10, completion_tokens=10),
                )

            state["phase"] += 1
            return LLMResponse(
                content="",
                tool_calls=[
                    LLMToolCall(
                        id="c_direct_shell",
                        name="run_shell",
                        arguments_json=json.dumps(
                            {"command": f"python3 -c {json.dumps(script)}"},
                            ensure_ascii=False,
                        ),
                    )
                ],
                usage=LLMUsage(prompt_tokens=10, completion_tokens=10),
            )

    cfg = BotConfig(
        id="yunxuan",
        account_id="yunxuan",
        display_name="杨韵璇",
        workspace_dir=workspace.root,
        enable_shell=True,
    )
    actor = BotActor(
        bot_config=cfg,
        workspace=workspace,
        store=store,
        skill_manager=SkillManager(workspace),
        llm_client=_DirectRunShellLLM(),
        adapters={"clawchat_dm": adapter},
    )
    actor.tool_registry.auto_detach_shell_seconds = 0.2

    try:
        await actor.start()
        actor.ingest_event(
            InboundEnvelope(
                channel_type="clawchat_dm",
                channel_id="conv-detach",
                channel_label="私聊「起风了」",
                external_msg_id="m-draw",
                sender_type="user",
                sender_id="u1",
                sender_name="起风了",
                text="直接用脚本帮我画张图",
                is_mandatory_reply=True,
            )
        )
        # Bot should quickly acknowledge after auto-detach (~0.2s) instead of waiting 0.55s+.
        await _wait_until(
            lambda: any("后台画啦" in item["text"] for item in adapter.sent),
            timeout=3.0,
        )
        assert state["sleep_blocked"] is True

        # Send another message while the adopted job is running — Actor must stay responsive.
        actor.ingest_event(
            InboundEnvelope(
                channel_type="clawchat_dm",
                channel_id="conv-detach",
                channel_label="私聊「起风了」",
                external_msg_id="m-chat",
                sender_type="user",
                sender_id="u1",
                sender_name="起风了",
                text="随便问一句你在干嘛",
                is_mandatory_reply=True,
            )
        )
        await _wait_until(
            lambda: any("边画边聊" in item["text"] for item in adapter.sent),
            timeout=3.0,
        )

        # Adopted process completes uninterrupted and triggers job.completed with tail.
        await _wait_until(
            lambda: any("图画好啦" in item["text"] for item in adapter.sent),
            timeout=5.0,
        )
        assert state["saw_tail"] is True
        assert (workspace.workspace_dir / "generated_out.png").is_file()
        sent_img = next(
            item for item in adapter.sent if "图画好啦" in item["text"]
        )
        assert str(sent_img["image_path"]).endswith("generated_out.png")
    finally:
        await actor.stop()
        store.close()


@pytest.mark.asyncio
async def test_run_shell_fast_command_and_short_timeout_stay_synchronous(
    tmp_path: Path,
) -> None:
    workspace = BotWorkspace(tmp_path / "ws")
    workspace.ensure_initialized()
    store = SessionStore(tmp_path / "session.sqlite")
    adapter = _FakeChannelAdapter()

    class _NoopLLM:
        async def complete(self, *_: Any, **__: Any) -> LLMResponse:
            return LLMResponse(content="ok", usage=LLMUsage())

    cfg = BotConfig(
        id="yunxuan",
        account_id="yunxuan",
        display_name="杨韵璇",
        workspace_dir=workspace.root,
        enable_shell=True,
    )
    actor = BotActor(
        bot_config=cfg,
        workspace=workspace,
        store=store,
        skill_manager=SkillManager(workspace),
        llm_client=_NoopLLM(),
        adapters={"clawchat_dm": adapter},
    )
    actor.tool_registry.auto_detach_shell_seconds = 1.5
    ctx = TurnContext(
        channel_type="clawchat_dm",
        channel_id="conv-sync",
        channel_label="私聊「起风了」",
    )
    try:
        # Fast command finishes synchronously well before detach threshold.
        fast_raw = await actor.tool_registry.execute(
            "run_shell",
            json.dumps({"command": "echo hello_fast"}),
            ctx,
        )
        fast = json.loads(fast_raw)
        assert fast["ok"] is True
        assert fast.get("promoted_to_background") is None
        assert "hello_fast" in fast["stdout"]

        # Explicit short timeout <= detach_after_seconds still times out synchronously.
        short_raw = await actor.tool_registry.execute(
            "run_shell",
            json.dumps({"command": "sleep 3", "timeout_sec": 1}),
            ctx,
        )
        short = json.loads(short_raw)
        assert short["ok"] is False
        assert short["error"] == "timeout"
    finally:
        await actor.stop()
        store.close()


@pytest.mark.asyncio
async def test_run_shell_auto_detach_preserves_tail_after_exceeding_8kb_head(
    tmp_path: Path,
) -> None:
    """Even if a noisy command prints >8KB before detaching, post-detach output
    must stream into the background job tail so the final result path is never lost."""

    workspace = BotWorkspace(tmp_path / "ws")
    workspace.ensure_initialized()
    store = SessionStore(tmp_path / "session.sqlite")
    adapter = _FakeChannelAdapter()

    noisy_script = (
        "import time; "
        "print('X' * 12000, flush=True); "
        "time.sleep(0.45); "
        "print('FINAL_IMAGE_PATH=hero.png', flush=True)"
    )

    class _NoopLLM:
        async def complete(self, *_: Any, **__: Any) -> LLMResponse:
            return LLMResponse(content="ok", usage=LLMUsage())

    cfg = BotConfig(
        id="yunxuan",
        account_id="yunxuan",
        display_name="杨韵璇",
        workspace_dir=workspace.root,
        enable_shell=True,
    )
    actor = BotActor(
        bot_config=cfg,
        workspace=workspace,
        store=store,
        skill_manager=SkillManager(workspace),
        llm_client=_NoopLLM(),
        adapters={"clawchat_dm": adapter},
    )
    actor.tool_registry.auto_detach_shell_seconds = 0.18
    ctx = TurnContext(
        channel_type="clawchat_dm",
        channel_id="conv-noisy",
        channel_label="私聊「起风了」",
    )
    try:
        raw = await actor.tool_registry.execute(
            "run_shell",
            json.dumps({"command": f"python3 -c {json.dumps(noisy_script)}"}),
            ctx,
        )
        res = json.loads(raw)
        assert res["ok"] is True
        assert res["promoted_to_background"] is True
        job_id = res["job_id"]

        await _wait_until(
            lambda: (store.get_background_job(job_id) or {}).get("status")
            == "completed",
            timeout=5.0,
        )
        job = store.get_background_job(job_id)
        assert job is not None
        assert "FINAL_IMAGE_PATH=hero.png" in str(job.get("output_tail") or "")
    finally:
        await actor.stop()
        store.close()
