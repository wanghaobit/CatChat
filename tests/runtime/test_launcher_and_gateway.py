from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from agent_runtime import launcher
from agent_runtime.bot_workspace import BotWorkspace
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
)
from agent_runtime.session_store import SessionFileLock

REPO_ROOT = Path(__file__).resolve().parents[2]

BOTS_YAML_TWO = (
    "runtime:\n"
    "  control_host: \"127.0.0.1\"\n"
    "  control_port: 8788\n"
    "  chat_server_url: \"http://127.0.0.1:8787\"\n"
    "  bots_dir: \"./bots\"\n"
    "defaults:\n"
    "  llm:\n"
    "    base_url: \"http://127.0.0.1:1/v1\"\n"
    "    api_key: \"\"\n"
    "    model: \"mock-model\"\n"
    "    triage_model: \"mock-model\"\n"
    "bots:\n"
    "  - id: \"xiaohe\"\n"
    "    display_name: \"小禾\"\n"
    "    account_id: \"xiaohe\"\n"
    "    bot_token: \"\"\n"
    "    bio: \"喜欢折腾代码和咖啡\"\n"
    "  - id: \"azhou\"\n"
    "    display_name: \"阿周\"\n"
    "    account_id: \"azhou\"\n"
    "    bot_token: \"\"\n"
    "    bio: \"爱看电影和吐槽\"\n"
)

BOTS_YAML_ONE = (
    "runtime:\n"
    "  control_host: \"127.0.0.1\"\n"
    "  control_port: 8788\n"
    "  chat_server_url: \"http://127.0.0.1:8787\"\n"
    "  bots_dir: \"./bots\"\n"
    "defaults:\n"
    "  llm:\n"
    "    base_url: \"http://127.0.0.1:1/v1\"\n"
    "    api_key: \"\"\n"
    "    model: \"mock-model\"\n"
    "    triage_model: \"mock-model\"\n"
    "bots:\n"
    "  - id: \"xiaohe\"\n"
    "    display_name: \"小禾\"\n"
    "    account_id: \"xiaohe\"\n"
    "    bot_token: \"\"\n"
    "    bio: \"喜欢折腾代码和咖啡\"\n"
)


@pytest.fixture(autouse=True)
def _restore_environ_after_test() -> Any:
    snapshot = dict(os.environ)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(snapshot)


def _make_home(
    tmp_path: Path,
    *,
    two_bots: bool = True,
    config_name: str = "bots.yaml",
) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    (home / config_name).write_text(
        BOTS_YAML_TWO if two_bots else BOTS_YAML_ONE,
        encoding="utf-8",
    )
    env_text = (
        "CATCHAT_DATA_DIR=./env-data\n"
        f"CATCHAT_BOTS_CONFIG=./{config_name}\n"
        "BOT_TOKEN_XIAOHE=replace-with-token-from-admin-cli\n"
    )
    (home / ".env").write_text(env_text, encoding="utf-8")
    return home


def _clear_launcher_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "CATCHAT_HOME",
        "CATCHAT_DATA_DIR",
        "CATCHAT_BOTS_CONFIG",
        "CATCHAT_PORT",
        "CATCHAT_RUNTIME_PORT",
        "CATCHAT_RUNTIME_HOST",
        "CATCHAT_SERVER_URL",
        "CATCHAT_HOST",
        "CATCHAT_JWT_SECRET",
        "CATCHAT_ADMIN_USERNAME",
        "CATCHAT_ADMIN_PASSWORD",
        "CATCHAT_PUBLIC_URL",
        "CATCHAT_NGROK_DOMAIN",
        "CATCHAT_BIN_DIR",
        "CATCHAT_SKIP_DEP_SYNC",
        "CATCHAT_UPDATE_REMOTE",
        "CLAWCHAT_HOME",
        "CLAWCHAT_DATA_DIR",
        "CLAWCHAT_BOTS_CONFIG",
        "CLAWCHAT_PORT",
        "CLAWCHAT_RUNTIME_PORT",
        "CLAWCHAT_RUNTIME_HOST",
        "CLAWCHAT_SERVER_URL",
        "CLAWCHAT_HOST",
        "CLAWCHAT_JWT_SECRET",
        "CLAWCHAT_ADMIN_USERNAME",
        "CLAWCHAT_ADMIN_PASSWORD",
        "CLAWCHAT_PUBLIC_URL",
        "CLAWCHAT_NGROK_DOMAIN",
        "CLAWCHAT_BIN_DIR",
        "CLAWCHAT_SKIP_DEP_SYNC",
        "CLAWCHAT_UPDATE_REMOTE",
        "BOT_TOKEN_XIAOHE",
        "LLM_BASE_URL",
        "LLM_API_KEY",
        "LLM_MODEL",
        "LLM_TRIAGE_MODEL",
    ):
        monkeypatch.delenv(key, raising=False)


class _FakeStdin:
    def __init__(self, tty: bool) -> None:
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


# ---------------------------------------------------------------------------
# Home resolution / environment anchoring / routing
# ---------------------------------------------------------------------------
def test_resolve_home_priority(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    explicit = tmp_path / "explicit"
    explicit.mkdir()
    assert launcher.resolve_home(explicit) == explicit.resolve()
    assert launcher.resolve_home(str(explicit)) == explicit.resolve()

    env_home = tmp_path / "env-home"
    env_home.mkdir()
    monkeypatch.setenv("CATCHAT_HOME", str(env_home))
    assert launcher.resolve_home() == env_home.resolve()
    assert launcher.resolve_home(explicit) == explicit.resolve()

    monkeypatch.delenv("CATCHAT_HOME", raising=False)
    assert launcher.resolve_home() == Path(launcher.__file__).resolve().parents[1]


def test_prepare_environment_anchors_relative_paths_and_absolute_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _make_home(tmp_path, config_name="custom-bots.yaml")
    _clear_launcher_env(monkeypatch)

    launcher.prepare_environment(home)
    assert Path(os.environ["CATCHAT_DATA_DIR"]) == (home / "env-data").resolve()
    assert (
        Path(os.environ["CATCHAT_BOTS_CONFIG"])
        == (home / "custom-bots.yaml").resolve()
    )

    config_file, runtime_config = launcher.load_runtime_config_checked(home)
    assert config_file == (home / "custom-bots.yaml").resolve()
    assert runtime_config.bots_dir == (home / "bots").resolve()
    assert [bot.id for bot in runtime_config.bots] == ["xiaohe", "azhou"]

    abs_data = tmp_path / "abs-data"
    monkeypatch.setenv("CATCHAT_DATA_DIR", str(abs_data))
    monkeypatch.setenv(
        "CATCHAT_BOTS_CONFIG", str(home / "custom-bots.yaml")
    )
    launcher.prepare_environment(home)
    assert Path(os.environ["CATCHAT_DATA_DIR"]) == abs_data
    assert (
        Path(os.environ["CATCHAT_BOTS_CONFIG"])
        == home / "custom-bots.yaml"
    )


def test_missing_bots_config_prints_deploy_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "empty-home"
    home.mkdir()
    _clear_launcher_env(monkeypatch)
    code = launcher.main([], home=home)
    captured = capsys.readouterr()
    combined = captured.out + captured.err
    assert code != 0
    assert "./deploy.sh" in combined
    assert "cp bots.yaml.example bots.yaml" in combined


def test_help_output_mentions_all_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = _make_home(tmp_path)
    _clear_launcher_env(monkeypatch)
    for args in (["--help"], ["-h"], ["help"]):
        assert launcher.main(args, home=home) == 0
        out = capsys.readouterr().out
        for token in (
            "catchat start",
            "catchat stop",
            "catchat restart",
            "catchat status",
            "catchat logs",
            "catchat bots",
            "catchat update",
            "catchat gateway start",
            "/switch <bot_id>",
        ):
            assert token in out
        assert "兼容别名" not in out
        assert "clawchat 与 catchat" not in out


def test_chat_routing_variants(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = _make_home(tmp_path)
    _clear_launcher_env(monkeypatch)
    calls: list[dict[str, Any]] = []

    async def fake_run_cli_session(
        bot_id: str, runtime_config: Any, **kwargs: Any
    ) -> dict[str, Any]:
        calls.append(
            {"bot_id": bot_id, "config": runtime_config, "kwargs": kwargs}
        )
        return {"mode": ATTACH_MODE, "switch_to": None}

    monkeypatch.setattr(launcher, "run_cli_session", fake_run_cli_session)
    monkeypatch.setattr(launcher.sys, "stdin", _FakeStdin(False))

    assert launcher.main([], home=home) == 0
    assert calls[-1]["bot_id"] == "xiaohe"

    assert launcher.main(["xiaohe"], home=home) == 0
    assert calls[-1]["bot_id"] == "xiaohe"

    assert launcher.main(["--bot", "azhou"], home=home) == 0
    assert calls[-1]["bot_id"] == "azhou"

    assert launcher.main(["chat"], home=home) == 0
    assert calls[-1]["bot_id"] == "xiaohe"

    assert launcher.main(["chat", "--bot", "azhou"], home=home) == 0
    assert calls[-1]["bot_id"] == "azhou"

    assert launcher.main(["-b", "xiaohe"], home=home) == 0
    assert calls[-1]["bot_id"] == "xiaohe"

    assert launcher.main(["nope"], home=home) == 1
    assert "未找到 Bot" in capsys.readouterr().err


def test_launcher_switch_bot_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _make_home(tmp_path)
    _clear_launcher_env(monkeypatch)
    calls: list[str] = []

    async def fake_run_cli_session(
        bot_id: str, runtime_config: Any, **kwargs: Any
    ) -> dict[str, Any]:
        calls.append(bot_id)
        if len(calls) == 1:
            return {"mode": STANDALONE_MODE, "switch_to": "azhou"}
        return {"mode": STANDALONE_MODE, "switch_to": None}

    monkeypatch.setattr(launcher, "run_cli_session", fake_run_cli_session)
    assert launcher.main(["xiaohe"], home=home) == 0
    assert calls == ["xiaohe", "azhou"]


def test_bots_and_gateway_subcommand_routing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = _make_home(tmp_path)
    _clear_launcher_env(monkeypatch)
    recorded: list[tuple[str, Any]] = []

    def fake_start(home_arg: Path, config: Any = None) -> int:
        recorded.append(("start", config))
        return 0

    def fake_stop(home_arg: Path) -> int:
        recorded.append(("stop", None))
        return 0

    def fake_restart(home_arg: Path, config: Any = None) -> int:
        recorded.append(("restart", config))
        return 0

    def fake_status(home_arg: Path, config: Any = None) -> int:
        recorded.append(("status", config))
        return 1

    def fake_logs(
        home_arg: Path, target: str, lines: int, follow: bool
    ) -> int:
        recorded.append(("logs", (target, lines, follow)))
        return 0

    monkeypatch.setattr(launcher, "_gateway_start", fake_start)
    monkeypatch.setattr(launcher, "_gateway_stop", fake_stop)
    monkeypatch.setattr(launcher, "_gateway_restart", fake_restart)
    monkeypatch.setattr(launcher, "_gateway_status", fake_status)
    monkeypatch.setattr(launcher, "_gateway_logs", fake_logs)

    assert launcher.main(["gateway", "start"], home=home) == 0
    assert launcher.main(
        ["gateway", "start", "--config", "custom.yaml"], home=home
    ) == 0
    assert launcher.main(["gateway", "stop"], home=home) == 0
    assert launcher.main(["gateway", "restart", "-c", "x.yaml"], home=home) == 0
    assert launcher.main(["gateway", "status"], home=home) == 1
    assert launcher.main(["status"], home=home) == 1
    assert launcher.main(["gateway", "logs"], home=home) == 0
    assert launcher.main(
        [
            "gateway",
            "logs",
            "runtime",
            "-n",
            "20",
            "-f",
        ],
        home=home,
    ) == 0
    assert launcher.main(
        ["gateway", "logs", "server", "--lines=7"], home=home
    ) == 0
    # Top-level catchat shortcuts map to the same gateway handlers.
    assert launcher.main(["start"], home=home) == 0
    assert launcher.main(
        ["start", "--config", "top.yaml"], home=home
    ) == 0
    assert launcher.main(["stop"], home=home) == 0
    assert launcher.main(
        ["restart", "-c", "top-restart.yaml"], home=home
    ) == 0
    assert launcher.main(["logs"], home=home) == 0
    assert launcher.main(
        ["logs", "runtime", "-n", "20", "-f"], home=home
    ) == 0
    assert launcher.main(
        ["logs", "server", "--lines=7"], home=home
    ) == 0
    assert recorded == [
        ("start", None),
        ("start", "custom.yaml"),
        ("stop", None),
        ("restart", "x.yaml"),
        ("status", None),
        ("status", None),
        ("logs", ("all", 50, False)),
        ("logs", ("runtime", 20, True)),
        ("logs", ("server", 7, False)),
        ("start", None),
        ("start", "top.yaml"),
        ("stop", None),
        ("restart", "top-restart.yaml"),
        ("logs", ("all", 50, False)),
        ("logs", ("runtime", 20, True)),
        ("logs", ("server", 7, False)),
    ]

    # clawchat bots lists configured bots and shows runtime info when online.
    monkeypatch.setattr(
        launcher,
        "_fetch_json",
        lambda _url, timeout=1.5: {
            "bots": [
                {
                    "id": "xiaohe",
                    "displayName": "小禾",
                    "epochId": 2,
                    "lastSeq": 10,
                    "cacheHitRate": 0.91,
                }
            ]
        },
    )
    assert launcher.main(["bots"], home=home) == 0
    bots_out = capsys.readouterr().out
    assert "xiaohe" in bots_out
    assert "epoch=2" in bots_out
    assert "cacheHitRate=0.9100" in bots_out


# ---------------------------------------------------------------------------
# Interactive / non-interactive default bot selection
# ---------------------------------------------------------------------------
def _selection_config(two_bots: bool = True) -> RuntimeConfig:
    bots = [
        BotConfig(
            id="xiaohe",
            display_name="小禾",
            account_id="xiaohe",
            bio="喜欢折腾代码和咖啡",
        )
    ]
    if two_bots:
        bots.append(
            BotConfig(
                id="azhou",
                display_name="阿周",
                account_id="azhou",
                bio="爱看电影和吐槽",
            )
        )
    return RuntimeConfig(
        control_host="127.0.0.1",
        control_port=8788,
        chat_server_url="http://127.0.0.1:8787",
        bots_dir=Path("./bots"),
        defaults=RuntimeDefaults(
            llm=LlmConfig(
                base_url="http://127.0.0.1:1/v1",
                api_key="",
                model="mock-model",
                triage_model="mock-model",
            ),
            skills=SkillsPolicyConfig(),
        ),
        bots=bots,
    )


def test_select_bot_single_and_non_interactive() -> None:
    single = _selection_config(two_bots=False)
    assert launcher.select_bot(single, is_tty=True) == "xiaohe"

    multi = _selection_config(two_bots=True)

    def forbidden_input(_prompt: str) -> str:
        raise AssertionError("non-TTY selection must not block on input()")

    assert (
        launcher.select_bot(
            multi, is_tty=False, input_func=forbidden_input
        )
        == "xiaohe"
    )


def test_select_bot_interactive_prompts_and_accepts_index_or_id() -> None:
    multi = _selection_config(two_bots=True)
    outputs: list[str] = []
    prompts: list[str] = []

    def run_case(answers: list[str]) -> str:
        iterator = iter(answers)

        def fake_input(prompt: str) -> str:
            prompts.append(prompt)
            return next(iterator)

        return launcher.select_bot(
            multi,
            is_tty=True,
            input_func=fake_input,
            print_func=outputs.append,
        )

    assert run_case([""]) == "xiaohe"
    assert prompts[0] == "请选择 Bot [默认 1]: "
    assert any("1. 小禾 (xiaohe)" in line for line in outputs)
    assert any("2. 阿周 (azhou)" in line for line in outputs)
    assert any("喜欢折腾代码和咖啡" in line for line in outputs)

    prompts.clear()
    assert run_case(["2"]) == "azhou"
    prompts.clear()
    assert run_case(["azhou"]) == "azhou"
    prompts.clear()
    assert run_case(["xiaohe"]) == "xiaohe"
    prompts.clear()
    outputs.clear()
    assert run_case(["not-a-bot", "2"]) == "azhou"
    assert any("无效选择" in line for line in outputs)


def test_main_interactive_selection_uses_tty_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _make_home(tmp_path)
    _clear_launcher_env(monkeypatch)
    calls: list[str] = []

    async def fake_run_cli_session(
        bot_id: str, runtime_config: Any, **kwargs: Any
    ) -> dict[str, Any]:
        calls.append(bot_id)
        return {"mode": STANDALONE_MODE, "switch_to": None}

    monkeypatch.setattr(launcher, "run_cli_session", fake_run_cli_session)
    monkeypatch.setattr(launcher.sys, "stdin", _FakeStdin(True))
    monkeypatch.setattr("builtins.input", lambda _prompt: "2")
    assert launcher.main(["chat"], home=home) == 0
    assert calls == ["azhou"]


# ---------------------------------------------------------------------------
# /switch in CLI Attach & Standalone loops
# ---------------------------------------------------------------------------
async def test_cli_switch_command_attach_and_standalone(tmp_path: Path) -> None:
    config = _selection_config(two_bots=True)
    config.bots_dir = tmp_path / "bots"

    outputs: list[str] = []
    attach_result = await run_cli_session(
        "xiaohe",
        config,
        mode=ATTACH_MODE,
        inputs=["/help", "/switch nope", "/use azhou"],
        print_func=outputs.append,
    )
    assert attach_result["switch_to"] == "azhou"
    assert "/switch <bot_id>" in outputs[0]
    assert any("/switch <bot_id>" in line and "可用 Bot" in line for line in outputs)

    class NoopActor:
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

        async def execute_command(
            self, command: str, args: dict[str, Any]
        ) -> Any:
            del command, args
            return {"ok": True}

        def get_status(self) -> dict[str, Any]:
            return {}

    actor = NoopActor()
    standalone_outputs: list[str] = []
    standalone_result = await run_cli_session(
        "xiaohe",
        config,
        mode=STANDALONE_MODE,
        inputs=["/switch azhou"],
        print_func=standalone_outputs.append,
        actor=actor,
    )
    assert standalone_result["switch_to"] == "azhou"
    assert actor.started is True
    assert actor.stopped is True
    workspace = BotWorkspace.from_bot_config(
        config.bots_dir, config.bots[0]
    )
    with SessionFileLock(workspace.session_lock_path) as lock:
        assert lock.locked is True


# ---------------------------------------------------------------------------
# Real background gateway integration test
# ---------------------------------------------------------------------------
def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _prepare_gateway_home(tmp_path: Path) -> tuple[Path, int, int]:
    home = tmp_path / "gateway-home"
    home.mkdir()
    server_port = _free_port()
    control_port = _free_port()
    while control_port == server_port:
        control_port = _free_port()
    (home / ".env").write_text(
        "CATCHAT_HOST=127.0.0.1\n"
        f"CATCHAT_PORT={server_port}\n"
        "CATCHAT_DATA_DIR=./data\n"
        "CATCHAT_JWT_SECRET=gateway-test-secret-key-at-least-32-chars\n"
        "CATCHAT_ADMIN_USERNAME=admin\n"
        "CATCHAT_ADMIN_PASSWORD=gateway-test-password\n"
        f"CATCHAT_RUNTIME_HOST=127.0.0.1\n"
        f"CATCHAT_RUNTIME_PORT={control_port}\n"
        f"CATCHAT_SERVER_URL=http://127.0.0.1:{server_port}\n"
        "CATCHAT_BOTS_CONFIG=./bots.yaml\n"
        "BOT_TOKEN_XIAOHE=replace-with-token-from-admin-cli\n"
        "LLM_BASE_URL=http://127.0.0.1:1/v1\n"
        "LLM_API_KEY=test-key\n"
        "LLM_MODEL=mock-model\n"
        "LLM_TRIAGE_MODEL=mock-model\n",
        encoding="utf-8",
    )
    (home / "bots.yaml").write_text(
        "runtime:\n"
        "  control_host: \"${CATCHAT_RUNTIME_HOST:-127.0.0.1}\"\n"
        "  control_port: \"${CATCHAT_RUNTIME_PORT:-8788}\"\n"
        f"  chat_server_url: \"http://127.0.0.1:{server_port}\"\n"
        "  bots_dir: \"./bots\"\n"
        "defaults:\n"
        "  llm:\n"
        "    base_url: \"${LLM_BASE_URL:-http://127.0.0.1:1/v1}\"\n"
        "    api_key: \"${LLM_API_KEY:-}\"\n"
        "    model: \"${LLM_MODEL:-mock-model}\"\n"
        "    triage_model: \"${LLM_TRIAGE_MODEL:-mock-model}\"\n"
        "bots:\n"
        "  - id: \"xiaohe\"\n"
        "    display_name: \"小禾\"\n"
        "    account_id: \"xiaohe\"\n"
        "    bot_token: \"${BOT_TOKEN_XIAOHE:-}\"\n"
        "    bio: \"喜欢折腾代码和咖啡\"\n",
        encoding="utf-8",
    )

    # Create the default bot in the isolated temp DB and write its token into .env.
    clean_env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("CATCHAT_", "CLAWCHAT_"))
    }
    clean_env["PYTHONPATH"] = str(REPO_ROOT)
    created = subprocess.run(
        [
            sys.executable,
            "-m",
            "chat_server.admin_cli",
            "create-bot",
            "--account-id",
            "xiaohe",
            "--display-name",
            "小禾",
            "--bio",
            "喜欢折腾代码和咖啡",
        ],
        cwd=str(home),
        env=clean_env,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    token = str(json.loads(created.stdout)["token"])
    env_path = home / ".env"
    lines = env_path.read_text(encoding="utf-8").splitlines()
    for index, line in enumerate(lines):
        if line.startswith("BOT_TOKEN_XIAOHE="):
            lines[index] = f"BOT_TOKEN_XIAOHE={token}"
            break
    env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return home, server_port, control_port


def test_real_gateway_start_status_restart_stop_integration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home, server_port, control_port = _prepare_gateway_home(tmp_path)
    _clear_launcher_env(monkeypatch)
    monkeypatch.chdir(tmp_path)  # invoked from an unrelated working directory
    paths = launcher.gateway_paths(home)

    def _cleanup() -> None:
        if paths.server_pid.exists() or paths.runtime_pid.exists():
            launcher._gateway_stop(home)

    try:
        assert launcher.main(["gateway", "start"], home=home) == 0
        capsys.readouterr()
        assert paths.server_pid.is_file()
        assert paths.runtime_pid.is_file()
        assert paths.server_log.is_file()
        assert paths.runtime_log.is_file()
        server_pid = int(paths.server_pid.read_text(encoding="utf-8").strip())
        runtime_pid = int(paths.runtime_pid.read_text(encoding="utf-8").strip())

        assert launcher.main(["gateway", "status"], home=home) == 0
        status_out = capsys.readouterr().out
        assert "chat_server" in status_out
        assert "agent_runtime" in status_out
        assert str(server_pid) in status_out
        assert str(runtime_pid) in status_out
        assert "健康" in status_out
        assert "xiaohe" in status_out
        assert "cacheHitRate" in status_out
        assert f"http://127.0.0.1:{server_port}" in status_out
        assert f":{control_port}" in status_out

        # Repeated start is idempotent and keeps the same PIDs.
        assert launcher.main(["gateway", "start"], home=home) == 0
        again_out = capsys.readouterr().out
        assert "已在运行" in again_out
        assert int(paths.server_pid.read_text(encoding="utf-8").strip()) == server_pid
        assert int(paths.runtime_pid.read_text(encoding="utf-8").strip()) == runtime_pid

        # Logs read both targets and tolerate -n.
        assert launcher.main(["gateway", "logs", "server", "-n", "20"], home=home) == 0
        log_out = capsys.readouterr().out
        assert "chat_server" in log_out
        assert paths.server_log.name in log_out
        assert launcher.main(["gateway", "logs", "runtime"], home=home) == 0
        capsys.readouterr()
        assert launcher.main(["gateway", "logs", "all", "-n", "5"], home=home) == 0
        capsys.readouterr()

        # Restart changes both PIDs and becomes healthy again.
        assert launcher.main(["gateway", "restart"], home=home) == 0
        capsys.readouterr()
        new_server_pid = int(paths.server_pid.read_text(encoding="utf-8").strip())
        new_runtime_pid = int(paths.runtime_pid.read_text(encoding="utf-8").strip())
        assert new_server_pid != server_pid
        assert new_runtime_pid != runtime_pid
        assert launcher.main(["gateway", "status"], home=home) == 0
        capsys.readouterr()

        # Stop tears everything down, cleans PID files and releases session.lock.
        assert launcher.main(["gateway", "stop"], home=home) == 0
        capsys.readouterr()
        assert not paths.server_pid.exists()
        assert not paths.runtime_pid.exists()
        assert not launcher._pid_alive(new_server_pid)
        assert not launcher._pid_alive(new_runtime_pid)
        bot_config = BotConfig(
            id="xiaohe",
            display_name="小禾",
            account_id="xiaohe",
        )
        workspace = BotWorkspace.from_bot_config(home / "bots", bot_config)
        with SessionFileLock(workspace.session_lock_path) as lock:
            assert lock.locked is True

        assert launcher.main(["gateway", "status"], home=home) == 1
        capsys.readouterr()
        # Stop is idempotent when nothing is running.
        assert launcher.main(["gateway", "stop"], home=home) == 0
        capsys.readouterr()
    finally:
        _cleanup()


# ---------------------------------------------------------------------------
# deploy.sh --install-only wrapper generation
# ---------------------------------------------------------------------------
def test_deploy_install_only_creates_executable_wrapper(tmp_path: Path) -> None:
    script = REPO_ROOT / "deploy.sh"
    assert script.is_file()
    assert os.access(script, os.X_OK)
    tracked = [REPO_ROOT / ".env", REPO_ROOT / "bots.yaml", REPO_ROOT / "data"]
    existed_before = {path: path.exists() for path in tracked}
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    legacy_wrapper = bin_dir / "clawchat"
    legacy_wrapper.write_text(
        "#!/usr/bin/env bash\n"
        f'export CLAWCHAT_HOME="{REPO_ROOT}"\n'
        'exec "old" "$@"\n',
        encoding="utf-8",
    )
    os.chmod(legacy_wrapper, 0o755)
    result = subprocess.run(
        [
            "bash",
            str(script),
            "--install-only",
            "--skip-sync",
            "--bin-dir",
            str(bin_dir),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    catchat_wrapper = bin_dir / "catchat"
    assert catchat_wrapper.is_file()
    assert not legacy_wrapper.exists()
    assert "已清理旧 clawchat" in result.stdout
    assert os.access(catchat_wrapper, os.X_OK)
    catchat_content = catchat_wrapper.read_text(encoding="utf-8")
    assert "unset PYTHONPATH" in catchat_content
    assert "unset PYTHONHOME" in catchat_content
    assert f'export CATCHAT_HOME="{REPO_ROOT}"' in catchat_content
    catchat_entry = REPO_ROOT / ".venv" / "bin" / "catchat"
    assert catchat_entry.is_file()
    assert f'exec "{catchat_entry}" "$@"' in catchat_content
    # --install-only must not initialize project-root .env / bots.yaml / data.
    for path, existed in existed_before.items():
        assert path.exists() == existed

    help_result = subprocess.run(
        ["bash", str(script), "--help"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert help_result.returncode == 0
    assert "--bin-dir" in help_result.stdout
    assert "--install-only" in help_result.stdout
    assert "catchat update" in help_result.stdout
    assert "兼容别名" not in help_result.stdout
    assert "clawchat" not in help_result.stdout


# ---------------------------------------------------------------------------
# catchat update — real local git bare repositories
# ---------------------------------------------------------------------------
def _run_git(
    repo: Path, *args: str, check: bool = True
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=check,
        timeout=30,
    )


def _make_update_repos(
    tmp_path: Path, name: str = "update"
) -> tuple[Path, Path, Path]:
    bare = tmp_path / f"{name}_remote.git"
    subprocess.run(
        ["git", "init", "--bare", "-b", "main", str(bare)],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    seed = tmp_path / f"{name}_seed"
    seed.mkdir()
    subprocess.run(
        ["git", "init", "-b", "main", str(seed)],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    _run_git(seed, "config", "user.email", "update-test@example.com")
    _run_git(seed, "config", "user.name", "Update Test")
    (seed / "app.txt").write_text("version-1\n", encoding="utf-8")
    (seed / "README.md").write_text("CatChat test repo\n", encoding="utf-8")
    _run_git(seed, "add", "app.txt", "README.md")
    _run_git(seed, "commit", "-m", "initial version 1")
    _run_git(seed, "remote", "add", "origin", str(bare))
    _run_git(seed, "push", "-u", "origin", "main")
    home = tmp_path / f"{name}_home"
    subprocess.run(
        ["git", "clone", str(bare), str(home)],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    _run_git(home, "config", "user.email", "update-test@example.com")
    _run_git(home, "config", "user.name", "Update Test")
    return home, bare, seed


def _commit_and_push(
    seed: Path, relative_path: str, content: str, message: str
) -> str:
    target = seed / relative_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    _run_git(seed, "add", relative_path)
    _run_git(seed, "commit", "-m", message)
    _run_git(seed, "push", "origin", "main")
    return _run_git(seed, "rev-parse", "--short", "HEAD").stdout.strip()


def _head_hash(home: Path) -> str:
    return _run_git(home, "rev-parse", "--short", "HEAD").stdout.strip()


def _prepare_update_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Path:
    _clear_launcher_env(monkeypatch)
    bin_dir = tmp_path / "update-bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("CATCHAT_SKIP_DEP_SYNC", "1")
    monkeypatch.setenv("CATCHAT_BIN_DIR", str(bin_dir))
    monkeypatch.delenv("CATCHAT_UPDATE_REMOTE", raising=False)
    monkeypatch.delenv("CLAWCHAT_UPDATE_REMOTE", raising=False)
    return bin_dir


def _seed_protected_assets(home: Path) -> dict[Path, bytes]:
    protected = {
        home / ".env": b"LLM_API_KEY=keep-this-env\n",
        home / "bots.yaml": b"bots:\n  - id: xiaohe\n",
        home / "data" / "chat.sqlite": b"sqlite-preserved-bytes",
        home / "bots" / "xiaohe" / "SOUL.md": "人格设定不可丢\n".encode(),
        home / "docs" / "local-note.md": b"local docs note\n",
    }
    for path, content in protected.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    return protected


def test_catchat_update_check_and_up_to_date(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home, _bare, seed = _make_update_repos(tmp_path, "check")
    _prepare_update_env(monkeypatch, tmp_path)
    protected = _seed_protected_assets(home)
    before_hash = _head_hash(home)
    monkeypatch.setattr(
        launcher, "_gateway_restart", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("restart should not be called"))
    )
    remote_hash = _commit_and_push(
        seed, "app.txt", "version-2\n", "feat: add version 2"
    )

    assert launcher.main(["update", "--check"], home=home) == 0
    out = capsys.readouterr().out
    assert before_hash in out
    assert remote_hash in out
    assert "feat: add version 2" in out
    assert "可更新" in out
    assert _head_hash(home) == before_hash
    assert (home / "app.txt").read_text(encoding="utf-8") == "version-1\n"
    for path, content in protected.items():
        assert path.read_bytes() == content

    # Already up to date after check on an equal HEAD? First fast-forward
    # without restart, then verify the idempotent latest-version path.
    assert launcher.main(["update", "--no-restart"], home=home) == 0
    capsys.readouterr()
    updated_hash = _head_hash(home)
    assert updated_hash != before_hash
    assert (home / "app.txt").read_text(encoding="utf-8") == "version-2\n"
    assert launcher.main(["update", "--no-restart"], home=home) == 0
    latest_out = capsys.readouterr().out
    assert "已是最新版本" in latest_out
    assert _head_hash(home) == updated_hash


def test_catchat_update_fast_forward_preserves_assets_and_wrappers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home, _bare, seed = _make_update_repos(tmp_path, "apply")
    bin_dir = _prepare_update_env(monkeypatch, tmp_path)
    protected = _seed_protected_assets(home)
    for name in ("catchat", "clawchat"):
        wrapper = bin_dir / name
        wrapper.write_text(
            "#!/usr/bin/env bash\n"
            f'export CLAWCHAT_HOME="{home.resolve()}"\n'
            'exec "old" "$@"\n',
            encoding="utf-8",
        )
        os.chmod(wrapper, 0o755)
    recorded_restart: list[Any] = []
    monkeypatch.setattr(
        launcher,
        "_gateway_is_running",
        lambda _home: True,
    )
    monkeypatch.setattr(
        launcher,
        "_gateway_restart",
        lambda *args, **kwargs: recorded_restart.append((args, kwargs)) or 0,
    )
    before_hash = _head_hash(home)
    remote_hash = _commit_and_push(
        seed, "app.txt", "version-3\n", "feat: apply version 3"
    )

    assert launcher.main(["update", "--no-restart"], home=home) == 0
    out = capsys.readouterr().out
    assert "CatChat 更新完成" in out
    assert before_hash in out
    assert remote_hash in out
    assert "feat: apply version 3" in out
    assert "已完整保留" in out
    assert "跳过重启" in out
    assert recorded_restart == []
    assert _head_hash(home) != before_hash
    assert (home / "app.txt").read_text(encoding="utf-8") == "version-3\n"
    for path, content in protected.items():
        assert path.read_bytes() == content

    catchat_content = (bin_dir / "catchat").read_text(encoding="utf-8")
    assert f'CATCHAT_HOME="{home.resolve()}"' in catchat_content
    assert (
        f'exec "{home.resolve()}/.venv/bin/catchat" "$@"'
        in catchat_content
    )
    assert os.access(bin_dir / "catchat", os.X_OK)
    assert not (bin_dir / "clawchat").exists()
    assert "已清理旧 clawchat" in out


def test_catchat_update_blocks_dirty_and_diverged_worktrees(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # 1) Dirty tracked working tree blocks update without destructive reset.
    home, _bare, seed = _make_update_repos(tmp_path, "dirty")
    _prepare_update_env(monkeypatch, tmp_path)
    _commit_and_push(
        seed, "app.txt", "version-2\n", "feat: v2 for dirty test"
    )
    (home / "app.txt").write_text("local uncommitted edit\n", encoding="utf-8")
    before_hash = _head_hash(home)
    code = launcher.main(["update", "--no-restart"], home=home)
    captured = capsys.readouterr()
    combined = captured.out + captured.err
    assert code != 0
    assert "git stash" in combined
    assert "app.txt" in combined
    assert _head_hash(home) == before_hash
    assert (home / "app.txt").read_text(encoding="utf-8") == (
        "local uncommitted edit\n"
    )

    # 2) Diverged local/remote history is rejected (never reset --hard).
    div_home, _div_bare, div_seed = _make_update_repos(
        tmp_path, "diverged"
    )
    _prepare_update_env(monkeypatch, tmp_path)
    (div_home / "local.txt").write_text("local commit\n", encoding="utf-8")
    _run_git(div_home, "add", "local.txt")
    _run_git(div_home, "commit", "-m", "local commit")
    local_hash = _head_hash(div_home)
    _commit_and_push(
        div_seed, "remote.txt", "remote commit\n", "remote commit"
    )
    code = launcher.main(["update", "--no-restart"], home=div_home)
    captured = capsys.readouterr()
    combined = captured.out + captured.err
    assert code != 0
    assert "分叉" in combined
    assert "手动" in combined
    assert _head_hash(div_home) == local_hash
    assert (div_home / "local.txt").read_text(encoding="utf-8") == (
        "local commit\n"
    )
    assert not (div_home / "remote.txt").exists()


def test_catchat_update_restart_policy_and_non_git_guidance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home, _bare, seed = _make_update_repos(tmp_path, "restart")
    _prepare_update_env(monkeypatch, tmp_path)
    restart_calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def fake_restart(*args: Any, **kwargs: Any) -> int:
        restart_calls.append((args, kwargs))
        return 0

    monkeypatch.setattr(launcher, "_gateway_restart", fake_restart)
    running = {"value": True}
    monkeypatch.setattr(
        launcher, "_gateway_is_running", lambda _home: running["value"]
    )
    _commit_and_push(seed, "app.txt", "version-2\n", "feat: restart v2")

    # Running before update + --no-restart -> no restart.
    assert launcher.main(["update", "--no-restart"], home=home) == 0
    out = capsys.readouterr().out
    assert "跳过重启" in out
    assert restart_calls == []

    # Running before update + no flag -> automatic restart.
    _commit_and_push(seed, "app.txt", "version-3\n", "feat: restart v3")
    assert launcher.main(["update"], home=home) == 0
    out = capsys.readouterr().out
    assert "自动重启" in out
    assert len(restart_calls) == 1
    args, _kwargs = restart_calls[0]
    assert args and Path(args[0]).resolve() == home.resolve()

    # Not running before update -> never auto-start even without --no-restart.
    running["value"] = False
    restart_calls.clear()
    _commit_and_push(seed, "app.txt", "version-4\n", "feat: restart v4")
    assert launcher.main(["update"], home=home) == 0
    out = capsys.readouterr().out
    assert "未运行" in out or "未自动启动" in out
    assert restart_calls == []

    # Non-Git directory gives clear guidance and nonzero exit.
    not_repo = tmp_path / "not-a-repo"
    not_repo.mkdir()
    code = launcher.main(["update"], home=not_repo)
    captured = capsys.readouterr()
    combined = captured.out + captured.err
    assert code != 0
    assert "Git" in combined


def test_catchat_update_default_remote_is_public_https() -> None:
    assert launcher.DEFAULT_UPDATE_REMOTE == "https://github.com/wanghaobit/CatChat.git"
    assert not launcher.DEFAULT_UPDATE_REMOTE.startswith("git@")


def test_catchat_update_follows_current_feature_branch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home, _bare, seed = _make_update_repos(tmp_path, "world_branch")
    _prepare_update_env(monkeypatch, tmp_path)
    monkeypatch.setattr(launcher, "_gateway_is_running", lambda _home: False)

    # Create and switch to a feature branch on both remote and local clone.
    _run_git(seed, "checkout", "-b", "feat/world-state-engine")
    (seed / "world.txt").write_text("world-v1\n", encoding="utf-8")
    _run_git(seed, "add", "world.txt")
    _run_git(seed, "commit", "-m", "feat: world v1")
    _run_git(seed, "push", "-u", "origin", "feat/world-state-engine")

    _run_git(home, "fetch", "origin", "feat/world-state-engine")
    _run_git(home, "checkout", "-b", "feat/world-state-engine", "FETCH_HEAD")

    # Push a second commit on the feature branch (while main stays older).
    (seed / "world.txt").write_text("world-v2\n", encoding="utf-8")
    _run_git(seed, "add", "world.txt")
    _run_git(seed, "commit", "-m", "feat: world v2")
    _run_git(seed, "push", "origin", "feat/world-state-engine")
    expected_hash = _run_git(seed, "rev-parse", "--short", "HEAD").stdout.strip()

    assert launcher.main(["update", "--no-restart"], home=home) == 0
    out = capsys.readouterr().out
    assert "feat/world-state-engine" in out
    assert _head_hash(home) == expected_hash
    assert (home / "world.txt").read_text(encoding="utf-8") == "world-v2\n"

