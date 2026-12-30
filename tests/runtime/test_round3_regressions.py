from __future__ import annotations

import importlib
import os
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from agent_runtime.channels.cli_client import (
    ATTACH_MODE,
    STANDALONE_MODE,
    _format_command_output,
    run_cli_session,
)
from agent_runtime.config import (
    BotConfig,
    LlmConfig,
    RuntimeConfig,
    RuntimeDefaults,
    SkillsPolicyConfig,
)


@pytest.fixture(autouse=True)
def _restore_environ_after_test() -> Any:
    """load_dotenv_if_present mutates os.environ; keep tests isolated."""

    snapshot = dict(os.environ)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(snapshot)


def _runtime_config(tmp_path: Path) -> RuntimeConfig:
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
        bots=[
            BotConfig(
                id="xiaohe",
                display_name="小禾",
                account_id="xiaohe",
                bot_token="",
                bio="测试伙伴",
                persona_template="tech_friend",
                group_interest_threshold=50,
                feed_interest_threshold=50,
            )
        ],
    )


# ---------------------------------------------------------------------------
# 1. .env auto-loading (shared helper + executable entry points)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("module_path", ["chat_server.config", "agent_runtime.config"])
def test_load_dotenv_if_present_parses_without_overriding_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, module_path: str
) -> None:
    module = importlib.import_module(module_path)
    keys = [
        "R3_PLAIN",
        "R3_EXPORT",
        "R3_DOUBLE",
        "R3_SINGLE",
        "R3_EXISTING",
        "R3_EMPTY",
        "R3_CWD_KEY",
    ]
    for key in keys:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("R3_EXISTING", "from-process-env")

    env_file = tmp_path / "custom.env"
    env_file.write_text(
        "# comment line\n"
        "\n"
        "R3_PLAIN=plain-value\n"
        "export R3_EXPORT=exported value\n"
        'R3_DOUBLE="double quoted value"\n'
        "R3_SINGLE='single quoted value'\n"
        "R3_EXISTING=from-file\n"
        "R3_EMPTY=\n"
        "MALFORMED_LINE_WITHOUT_EQUALS\n",
        encoding="utf-8",
    )

    assert module.load_dotenv_if_present(env_file) is True
    assert os.environ["R3_PLAIN"] == "plain-value"
    assert os.environ["R3_EXPORT"] == "exported value"
    assert os.environ["R3_DOUBLE"] == "double quoted value"
    assert os.environ["R3_SINGLE"] == "single quoted value"
    assert os.environ["R3_EXISTING"] == "from-process-env"
    assert os.environ["R3_EMPTY"] == ""
    assert "MALFORMED_LINE_WITHOUT_EQUALS" not in os.environ
    assert module.load_dotenv_if_present(tmp_path / "missing.env") is False

    # Default path resolves to .env in the current working directory.
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("R3_CWD_KEY=loaded\n", encoding="utf-8")
    assert module.load_dotenv_if_present() is True
    assert os.environ["R3_CWD_KEY"] == "loaded"


def test_admin_cli_main_loads_dotenv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text(
        "CATCHAT_DATA_DIR=./dotenv-admin-data\n"
        "CATCHAT_ADMIN_USERNAME=dotenv-admin\n"
        "CATCHAT_ADMIN_PASSWORD=dotenv-password\n"
        "CATCHAT_JWT_SECRET=dotenv-secret-key-at-least-32-chars\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    for key in (
        "CATCHAT_DATA_DIR",
        "CATCHAT_ADMIN_USERNAME",
        "CATCHAT_ADMIN_PASSWORD",
        "CATCHAT_JWT_SECRET",
        "CLAWCHAT_DATA_DIR",
        "CLAWCHAT_ADMIN_USERNAME",
        "CLAWCHAT_ADMIN_PASSWORD",
        "CLAWCHAT_JWT_SECRET",
    ):
        monkeypatch.delenv(key, raising=False)

    from chat_server import admin_cli

    assert admin_cli.main(["list-users"]) == 0
    db_path = tmp_path / "dotenv-admin-data" / "chat.sqlite"
    assert db_path.is_file()
    with sqlite3.connect(db_path) as conn:
        row = conn.execute("SELECT username FROM users").fetchone()
    assert row is not None and row[0] == "dotenv-admin"


def test_chat_server_main_loads_dotenv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text(
        "CATCHAT_DATA_DIR=./dotenv-server-data\n"
        "CATCHAT_PORT=9989\n"
        "CATCHAT_ADMIN_USERNAME=srv-admin\n"
        "CATCHAT_ADMIN_PASSWORD=srv-password\n"
        "CATCHAT_JWT_SECRET=dotenv-secret-key-at-least-32-chars\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    for key in (
        "CATCHAT_DATA_DIR",
        "CATCHAT_PORT",
        "CATCHAT_ADMIN_USERNAME",
        "CATCHAT_ADMIN_PASSWORD",
        "CATCHAT_JWT_SECRET",
        "CLAWCHAT_DATA_DIR",
        "CLAWCHAT_PORT",
        "CLAWCHAT_ADMIN_USERNAME",
        "CLAWCHAT_ADMIN_PASSWORD",
        "CLAWCHAT_JWT_SECRET",
    ):
        monkeypatch.delenv(key, raising=False)

    captured: dict[str, Any] = {}

    def fake_run(app: Any, host: Any = None, port: Any = None) -> None:
        captured["app"] = app
        captured["host"] = host
        captured["port"] = port

    import uvicorn

    monkeypatch.setattr(uvicorn, "run", fake_run)
    from chat_server.__main__ import main as server_main

    server_main()
    try:
        assert captured["port"] == 9989
        assert (tmp_path / "dotenv-server-data" / "chat.sqlite").is_file()
    finally:
        captured["app"].state.db.close()


def test_agent_runtime_cli_entry_loads_dotenv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text(
        "CATCHAT_BOTS_CONFIG=from-dotenv.yaml\nR3_RUNTIME_DOTENV_FLAG=42\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CATCHAT_BOTS_CONFIG", raising=False)
    monkeypatch.delenv("CLAWCHAT_BOTS_CONFIG", raising=False)
    monkeypatch.delenv("R3_RUNTIME_DOTENV_FLAG", raising=False)

    import agent_runtime.main as runtime_main

    seen: dict[str, Any] = {}

    class FakeManager:
        def __init__(self, config: Any) -> None:
            seen["config"] = config

    async def fake_run_forever(manager: Any) -> None:
        seen["manager"] = manager

    monkeypatch.setattr(runtime_main, "AgentRuntimeManager", FakeManager)
    monkeypatch.setattr(runtime_main, "_run_forever", fake_run_forever)

    runtime_main.cli_entry([])
    assert os.environ["CATCHAT_BOTS_CONFIG"] == "from-dotenv.yaml"
    assert os.environ["R3_RUNTIME_DOTENV_FLAG"] == "42"
    assert seen["config"] is None
    assert isinstance(seen["manager"], FakeManager)


def test_catchat_cli_main_loads_dotenv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text(
        "CATCHAT_BOTS_CONFIG=cli-from-dotenv.yaml\nR3_CLI_DOTENV_FLAG=yes\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CATCHAT_BOTS_CONFIG", raising=False)
    monkeypatch.delenv("CLAWCHAT_BOTS_CONFIG", raising=False)
    monkeypatch.delenv("R3_CLI_DOTENV_FLAG", raising=False)

    import agent_runtime.channels.cli_client as cli_mod

    captured: dict[str, Any] = {}

    async def fake_run_cli_session(
        bot_id: str, config: Any = None, **kwargs: Any
    ) -> dict[str, Any]:
        captured.update(bot_id=bot_id, config=config, kwargs=kwargs)
        return {"mode": ATTACH_MODE}

    monkeypatch.setattr(cli_mod, "run_cli_session", fake_run_cli_session)
    cli_mod.main(["--bot", "xiaohe"])
    assert os.environ["CATCHAT_BOTS_CONFIG"] == "cli-from-dotenv.yaml"
    assert os.environ["R3_CLI_DOTENV_FLAG"] == "yes"
    assert captured["bot_id"] == "xiaohe"
    assert captured["config"] is None


# ---------------------------------------------------------------------------
# 6. CLI /skills list formatting + /help command
# ---------------------------------------------------------------------------
def test_skills_list_command_output_formatting() -> None:
    assert _format_command_output({"ok": True, "skills": []}) == "（当前暂无活跃技能）"
    formatted = _format_command_output(
        {
            "ok": True,
            "skills": [
                {
                    "slug": "coffee-notes",
                    "version": 2,
                    "useCount": 4,
                    "summary": "记录咖啡配方与手冲参数",
                },
                {
                    "slug": "movie-club",
                    "version": 1,
                    "use_count": 0,
                    "summary": "周末电影清单",
                },
            ],
        }
    )
    assert formatted == (
        "- coffee-notes (v2, useCount=4): 记录咖啡配方与手冲参数\n"
        "- movie-club (v1, useCount=0): 周末电影清单"
    )


class _NoopStandaloneActor:
    def __init__(self) -> None:
        self.adapters: dict[str, Any] = {}
        self._loop_task = None
        self.started = False
        self.stopped = False

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True

    async def run_cli_turn(
        self, text: str, sender_name: str = "owner"
    ) -> dict[str, Any]:
        del text, sender_name
        return {"reply": "ok"}

    async def execute_command(self, command: str, args: dict[str, Any]) -> Any:
        del command, args
        return {"ok": True}

    def get_status(self) -> dict[str, Any]:
        return {
            "epochId": 1,
            "lastProcessedSeq": 0,
            "estimatedTokens": 0,
            "contextWindow": 1000,
            "cacheHitRate": 0.0,
            "activeSkills": 0,
        }


async def test_help_command_in_attach_and_standalone_repls(
    tmp_path: Path,
) -> None:
    config = _runtime_config(tmp_path)
    attach_outputs: list[str] = []
    attach_result = await run_cli_session(
        "xiaohe",
        config,
        mode=ATTACH_MODE,
        inputs=["/help", "/exit"],
        print_func=attach_outputs.append,
    )
    assert attach_result["mode"] == ATTACH_MODE
    assert len(attach_outputs) == 1
    for command in (
        "/bots",
        "/status",
        "/memory",
        "/skills",
        "/compact",
        "/help",
        "/exit",
    ):
        assert command in attach_outputs[0]

    standalone_outputs: list[str] = []
    actor = _NoopStandaloneActor()
    standalone_result = await run_cli_session(
        "xiaohe",
        config,
        mode=STANDALONE_MODE,
        inputs=["/help", "/exit"],
        print_func=standalone_outputs.append,
        actor=actor,
    )
    assert standalone_result["mode"] == STANDALONE_MODE
    assert actor.started is True
    assert actor.stopped is True
    assert len(standalone_outputs) == 1
    for command in (
        "/bots",
        "/status",
        "/memory",
        "/skills",
        "/compact",
        "/help",
        "/exit",
    ):
        assert command in standalone_outputs[0]
