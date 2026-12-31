from __future__ import annotations

import json
import os
import re
import sqlite3
import tarfile
from pathlib import Path
from typing import Any

import pytest
import yaml

from agent_runtime import (
    bot_cli,
    cli_i18n,
    cli_utils,
    launcher,
    onboarding,
)
from agent_runtime import doctor as doctor_module
from agent_runtime.config import load_config
from agent_runtime.session_store import SessionStore
from agent_runtime.trash_manager import (
    TRASH_META_FILENAME,
    list_trashed_bots,
    move_bot_to_trash,
)


@pytest.fixture(autouse=True)
def _clean_catchat_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith(
            (
                "CATCHAT_",
                "CLAWCHAT_",
                "LLM_",
                "WEB_",
                "BOT_TOKEN_",
                "TAVILY_",
                "SERPER_",
                "BRAVE_",
            )
        ):
            monkeypatch.delenv(key, raising=False)


def _read_env(home: Path) -> dict[str, str]:
    return cli_utils.read_env_file(home / ".env")


def _read_yaml(home: Path) -> dict[str, Any]:
    return yaml.safe_load((home / "bots.yaml").read_text(encoding="utf-8"))


def _scripted_input(answers: list[str]):
    iterator = iter(answers)

    def _input(_prompt: str) -> str:
        try:
            return next(iterator)
        except StopIteration as exc:
            raise EOFError from exc

    return _input


def test_cli_i18n_language_resolution_labels_and_formatting() -> None:
    assert cli_i18n.SUPPORTED_LANGUAGES == ("zh-CN", "zh-TW", "en")
    assert cli_i18n.LANGUAGE_LABELS == {
        "zh-CN": "中文",
        "zh-TW": "繁體中文",
        "en": "English",
    }
    assert cli_i18n.resolve_cli_language() == "zh-CN"
    assert (
        cli_i18n.resolve_cli_language(
            env={"CATCHAT_LANGUAGE": "zh-TW"}
        )
        == "zh-TW"
    )
    assert (
        cli_i18n.resolve_cli_language(
            env={"CATCHAT_LANGUAGE": "en"}, explicit="zh-CN"
        )
        == "zh-CN"
    )
    assert (
        cli_i18n.resolve_cli_language(env={"CATCHAT_LANGUAGE": "fr"})
        == "zh-CN"
    )
    assert cli_i18n.language_label("zh-TW") == "繁體中文"
    assert cli_i18n.cli_t("zh-CN", "lang.option_1") == "1) 中文 (默认)"
    assert cli_i18n.cli_t("zh-TW", "lang.option_2") == "2) 繁體中文"
    assert cli_i18n.cli_t("en", "lang.option_3") == "3) English"
    zh = cli_i18n.cli_t("zh-CN", "init.title")
    tw = cli_i18n.cli_t("zh-TW", "init.title")
    en = cli_i18n.cli_t("en", "init.title")
    assert len({zh, tw, en}) == 3
    assert "CatChat" in en and "引導" in tw
    formatted = cli_i18n.cli_t(
        "en", "init.test_passed", latency=12, model="m"
    )
    assert "12" in formatted and "m" in formatted
    assert cli_i18n.cli_t("en", "no.such.key") == "no.such.key"


def test_init_zh_cn_multibot_llm_and_coexisting_addresses(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home-zh"
    answers = [
        "1",  # language
        "rootadmin",  # admin username
        "secret123",  # admin password
        "Asia/Shanghai",  # timezone
        "2",  # DeepSeek
        "",  # base url default
        "sk-test-key",  # api key
        "",  # model default
        "y",  # test LLM
        "1,2,3",  # all address modes
        "http://192.168.50.10:9001",  # LAN URL
        "catchat-test.ngrok-free.dev",  # ngrok domain
        "https://chat.example.com",  # public URL
        "tvly-test",  # Tavily key
        "brave-test",  # Brave key
        "小禾",  # bot 1 name
        "",  # default id
        "",  # default bio
        "1",  # casual preset
        "n",  # shell off
        "y",  # web on
        "y",  # add another bot
        "阿周",  # bot 2 name
        "azhou",  # bot 2 id
        "电影爱好者",  # bot 2 bio
        "4",  # sharp preset
        "y",  # shell on
        "n",  # web off
        "n",  # stop adding
    ]
    outputs: list[str] = []
    tester_calls: list[dict[str, Any]] = []

    def fake_tester(payload: dict[str, Any]) -> dict[str, Any]:
        tester_calls.append(dict(payload))
        return {
            "ok": True,
            "latencyMs": 17,
            "model": payload["model"],
            "message": "ok",
        }

    code = onboarding.run_init(
        home,
        input_fn=_scripted_input(answers),
        print_fn=outputs.append,
        llm_tester=fake_tester,
        no_start=True,
    )
    assert code == 0
    assert tester_calls and tester_calls[0]["apiKey"] == "sk-test-key"
    assert tester_calls[0]["provider"] == "deepseek"
    joined = "\n".join(outputs)
    assert "LLM 连通性测试通过" in joined
    assert "http://192.168.50.10:9001" in joined
    assert "https://chat.example.com" in joined

    env = _read_env(home)
    assert env["CATCHAT_LANGUAGE"] == "zh-CN"
    assert env["CATCHAT_ADMIN_USERNAME"] == "rootadmin"
    assert env["CATCHAT_ADMIN_PASSWORD"] == "secret123"
    assert env["CATCHAT_TIMEZONE"] == "Asia/Shanghai"
    assert env["CATCHAT_HOST"] == "0.0.0.0"
    assert env["CATCHAT_PORT"] == "9001"
    assert env["CATCHAT_SERVER_URL"] == "http://127.0.0.1:9001"
    assert env["CATCHAT_LAN_URL"] == "http://192.168.50.10:9001"
    assert env["CATCHAT_NGROK_DOMAIN"] == "catchat-test.ngrok-free.dev"
    assert env["CATCHAT_PUBLIC_URL"] == "https://chat.example.com"
    assert env["TAVILY_API_KEY"] == "tvly-test"
    assert env["BRAVE_API_KEY"] == "brave-test"
    assert env["LLM_BASE_URL"] == "https://api.deepseek.com/v1"
    assert env["LLM_API_KEY"] == "sk-test-key"
    assert env["LLM_MODEL"] == "deepseek-chat"
    secret = env["CATCHAT_JWT_SECRET"]
    assert len(secret) >= 32
    assert secret != "change-me-to-a-long-random-secret-at-least-32-chars"
    assert (home / ".env").stat().st_mode & 0o777 == 0o600

    doc = _read_yaml(home)
    assert [bot["id"] for bot in doc["bots"]] == ["xiaohe", "azhou"]
    xiaohe, azhou = doc["bots"]
    assert xiaohe["display_name"] == "小禾"
    assert xiaohe["enabled"] is True
    assert xiaohe["language"] == "zh-CN"
    assert azhou["display_name"] == "阿周"
    assert azhou["bio"] == "电影爱好者"
    assert azhou["persona_template"] == "sharp_friend"
    assert azhou["enable_shell"] is True
    assert azhou["enable_web"] is False
    assert env["BOT_TOKEN_XIAOHE"] == xiaohe["bot_token"]
    assert env["BOT_TOKEN_AZHOU"] == azhou["bot_token"]
    loaded = load_config(home / "bots.yaml", env={})
    assert [bot.id for bot in loaded.bots] == ["xiaohe", "azhou"]
    assert loaded.bots[0].enabled is True

    # Workspaces generated in requested language.
    for bot_id in ("xiaohe", "azhou"):
        root = home / "bots" / bot_id
        for name in ("AGENT.md", "SOUL.md", "MEMORY.md", "USER.md"):
            assert (root / name).is_file()
            assert (root / name).read_text(encoding="utf-8").strip()
    assert "说话" in (home / "bots" / "xiaohe" / "AGENT.md").read_text(
        encoding="utf-8"
    )
    assert "小禾" in (home / "bots" / "xiaohe" / "SOUL.md").read_text(
        encoding="utf-8"
    )
    assert "阿周" in (home / "bots" / "azhou" / "SOUL.md").read_text(
        encoding="utf-8"
    )

    # SQLite initialized with admin and both bots/tokens.
    from chat_server.auth import verify_bot_token, verify_password

    conn = sqlite3.connect(str(home / "data" / "chat.sqlite"))
    conn.row_factory = sqlite3.Row
    admin = conn.execute(
        "SELECT * FROM users WHERE username = ?", ("rootadmin",)
    ).fetchone()
    assert admin is not None and admin["role"] == "admin"
    assert verify_password("secret123", admin["password_hash"])
    rows = {
        row["account_id"]: dict(row)
        for row in conn.execute("SELECT * FROM bots").fetchall()
    }
    conn.close()
    assert set(rows) == {"xiaohe", "azhou"}
    assert bool(rows["xiaohe"]["enabled"]) is True
    assert bool(rows["azhou"]["enabled"]) is True
    assert verify_bot_token(
        xiaohe["bot_token"], rows["xiaohe"]["token_hash"]
    )
    assert verify_bot_token(
        azhou["bot_token"], rows["azhou"]["token_hash"]
    )


def test_init_zh_tw_interactive_and_en_non_interactive(
    tmp_path: Path,
) -> None:
    home_tw = tmp_path / "home-tw"
    tw_answers = [
        "2",  # language zh-TW
        "",  # admin default
        "secret123",  # password
        "Asia/Taipei",  # timezone
        "",  # provider default deepseek
        "",  # base default
        "sk-tw-key",  # api key
        "",  # model default
        "n",  # skip LLM test
        "1",  # LAN only
        "",  # default detected LAN URL
        "",  # tavily blank
        "",  # brave blank
        "",  # default bot name
        "",  # default bot id
        "",  # default bio
        "",  # default preset
        "",  # shell default n
        "",  # web default y
        "",  # no more bots
    ]
    outputs_tw: list[str] = []
    code = onboarding.run_init(
        home_tw,
        input_fn=_scripted_input(tw_answers),
        print_fn=outputs_tw.append,
        no_start=True,
    )
    assert code == 0
    env_tw = _read_env(home_tw)
    assert env_tw["CATCHAT_LANGUAGE"] == "zh-TW"
    assert env_tw["CATCHAT_ADMIN_USERNAME"] == "admin"
    assert env_tw["CATCHAT_TIMEZONE"] == "Asia/Taipei"
    assert env_tw["CATCHAT_LAN_URL"].startswith("http://")
    assert "預設" in "\n".join(outputs_tw) or "設定完成" in "\n".join(
        outputs_tw
    )
    doc_tw = _read_yaml(home_tw)
    assert len(doc_tw["bots"]) == 1
    assert doc_tw["bots"][0]["language"] == "zh-TW"
    tw_agent = (home_tw / "bots" / "xiaohe" / "AGENT.md").read_text(
        encoding="utf-8"
    )
    assert "說話" in tw_agent and "記憶" in tw_agent
    assert "说话" not in tw_agent
    tw_soul = (home_tw / "bots" / "xiaohe" / "SOUL.md").read_text(
        encoding="utf-8"
    )
    assert "小禾" in tw_soul

    home_en = tmp_path / "home-en"
    no_input_called = {"called": False}

    def forbidden_input(_prompt: str) -> str:
        no_input_called["called"] = True
        raise AssertionError("non-interactive init must not prompt")

    en_outputs: list[str] = []
    code_en = onboarding.run_init(
        home_en,
        lang="en",
        non_interactive=True,
        no_start=True,
        input_fn=forbidden_input,
        print_fn=en_outputs.append,
    )
    assert code_en == 0
    assert no_input_called["called"] is False
    env_en = _read_env(home_en)
    assert env_en["CATCHAT_LANGUAGE"] == "en"
    doc_en = _read_yaml(home_en)
    assert len(doc_en["bots"]) == 1
    assert doc_en["bots"][0]["id"] == "momo"
    assert doc_en["bots"][0]["display_name"] == "Momo"
    assert doc_en["bots"][0]["language"] == "en"
    for name in ("AGENT.md", "SOUL.md", "MEMORY.md", "USER.md"):
        text = (home_en / "bots" / "momo" / name).read_text(
            encoding="utf-8"
        )
        assert text.strip()
        assert not re.search(r"[\u4e00-\u9fff]", text)
    assert "you" in (
        home_en / "bots" / "momo" / "SOUL.md"
    ).read_text(encoding="utf-8").lower()
    assert "CatChat setup complete" in "\n".join(en_outputs)


def test_init_existing_config_guard_and_reconfigure_backups(
    tmp_path: Path,
) -> None:
    home = tmp_path / "existing"
    home.mkdir()
    old_env = (
        "CATCHAT_LANGUAGE=zh-CN\n"
        "CUSTOM_KEEP=keep-me\n"
        "CATCHAT_JWT_SECRET=old-secret-value-at-least-32-characters\n"
    )
    old_yaml = (
        "runtime:\n"
        "  control_host: 127.0.0.1\n"
        "  control_port: 8788\n"
        "  chat_server_url: http://127.0.0.1:8787\n"
        "  bots_dir: ./bots\n"
        "timezone: Asia/Shanghai\n"
        "bots: []\n"
    )
    (home / ".env").write_text(old_env, encoding="utf-8")
    (home / "bots.yaml").write_text(old_yaml, encoding="utf-8")

    outputs: list[str] = []
    code = onboarding.run_init(
        home,
        input_fn=_scripted_input(["n"]),
        print_fn=outputs.append,
        no_start=True,
    )
    assert code == 0
    assert (home / ".env").read_text(encoding="utf-8") == old_env
    assert (home / "bots.yaml").read_text(encoding="utf-8") == old_yaml
    assert not (home / ".env.bak").exists()
    assert not (home / "bots.yaml.bak").exists()
    assert "检测到已有配置" in "\n".join(outputs)

    backup_outputs: list[str] = []
    code = onboarding.run_init(
        home,
        lang="en",
        reconfigure=True,
        non_interactive=True,
        no_start=True,
        print_fn=backup_outputs.append,
    )
    assert code == 0
    assert (home / ".env.bak").read_text(encoding="utf-8") == old_env
    assert (home / "bots.yaml.bak").read_text(encoding="utf-8") == old_yaml
    new_env = _read_env(home)
    assert new_env["CATCHAT_LANGUAGE"] == "en"
    assert new_env["CUSTOM_KEEP"] == "keep-me"
    doc = _read_yaml(home)
    assert len(doc["bots"]) == 1
    assert doc["bots"][0]["language"] == "en"
    assert "你" not in (
        home / "bots" / "momo" / "AGENT.md"
    ).read_text(encoding="utf-8")


def test_bot_cli_full_lifecycle_and_expired_trash_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bot_cli, "_local_bus_online", lambda _url: False)
    home = tmp_path / "lifecycle"
    init_answers = [
        "1",
        "admin",
        "secret123",
        "UTC",
        "2",
        "",
        "sk-lifecycle",
        "",
        "n",
        "1",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
    ]
    assert (
        onboarding.run_init(
            home,
            input_fn=_scripted_input(init_answers),
            print_fn=lambda _msg: None,
            no_start=True,
        )
        == 0
    )
    original_xiaohe_agent = (
        home / "bots" / "xiaohe" / "AGENT.md"
    ).read_text(encoding="utf-8")

    # addbot: non-interactive, template language zh-TW, custom flags.
    code = launcher.main(
        [
            "addbot",
            "Luna",
            "--id",
            "luna",
            "--bio",
            "探索者",
            "--preset",
            "art_friend",
            "--lang",
            "zh-TW",
            "--enable-shell",
            "--disable-web",
            "--non-interactive",
        ],
        home=home,
    )
    assert code == 0
    doc = _read_yaml(home)
    luna = next(bot for bot in doc["bots"] if bot["id"] == "luna")
    assert luna["display_name"] == "Luna"
    assert luna["bio"] == "探索者"
    assert luna["enabled"] is True
    assert luna["enable_shell"] is True
    assert luna["enable_web"] is False
    assert luna["language"] == "zh-TW"
    assert luna["persona_template"] == "art_friend"
    assert "說話" in (
        home / "bots" / "luna" / "AGENT.md"
    ).read_text(encoding="utf-8")
    assert "Luna" in (
        home / "bots" / "luna" / "SOUL.md"
    ).read_text(encoding="utf-8")
    assert (home / "bots.yaml.bak").is_file()
    env = _read_env(home)
    assert env["BOT_TOKEN_LUNA"] == luna["bot_token"]
    db = cli_utils.open_home_db(home)
    try:
        luna_row = db.get_bot_by_account("luna")
        assert luna_row is not None and bool(luna_row["enabled"]) is True
        from chat_server.auth import verify_bot_token

        assert verify_bot_token(luna["bot_token"], luna_row["token_hash"])
    finally:
        db.close()

    marker_file = home / "bots" / "luna" / "MEMORY.md"
    marker_file.write_text(
        "# MEMORY\n\n## 长期记忆\n- 复活后必须保留这段记忆\n",
        encoding="utf-8",
    )
    marker_bytes = marker_file.read_bytes()
    marker_sqlite = home / "bots" / "luna" / "session.sqlite"
    store = SessionStore(home / "bots" / "luna")
    try:
        store.set_state("revive_marker", "luna-memory-42")
    finally:
        store.close()
    assert marker_sqlite.is_file()

    # stopbot by display name; files stay untouched and DB/yaml disabled.
    assert launcher.main(["stopbot", "Luna"], home=home) == 0
    doc = _read_yaml(home)
    luna = next(bot for bot in doc["bots"] if bot["id"] == "luna")
    assert luna["enabled"] is False
    assert marker_file.read_bytes() == marker_bytes
    db = cli_utils.open_home_db(home)
    try:
        assert bool(db.get_bot_by_account("luna")["enabled"]) is False
    finally:
        db.close()
    assert (
        bot_cli.cmd_stopbot(home, ["luna"]) == 0
    )  # idempotent

    # startbot by account/id re-enables both YAML and DB.
    assert launcher.main(["startbot", "luna"], home=home) == 0
    doc = _read_yaml(home)
    luna = next(bot for bot in doc["bots"] if bot["id"] == "luna")
    assert luna["enabled"] is True
    db = cli_utils.open_home_db(home)
    try:
        assert bool(db.get_bot_by_account("luna")["enabled"]) is True
    finally:
        db.close()

    # Create an expired trash item to prove delbot/trash auto-purge it.
    expired_src = home / "bots" / "expiredbot"
    expired_src.mkdir(parents=True)
    (expired_src / "SOUL.md").write_text("expired", encoding="utf-8")
    expired_move = move_bot_to_trash(
        home,
        "expiredbot",
        bots_dir=home / "bots",
        display_name="过期Bot",
        now_ms=1_000_000,
    )
    expired_dir = Path(expired_move["trashDir"])
    assert expired_dir.is_dir()

    # delbot -y: removes config, disables DB, moves workspace to trash.
    del_out: list[str] = []
    code = bot_cli.run_bot_command(
        "delbot",
        ["luna", "-y"],
        home=home,
        print_fn=del_out.append,
    )
    assert code == 0
    assert "移入回收站" in "\n".join(del_out)
    assert not (home / "bots" / "luna").exists()
    assert not expired_dir.exists()
    assert all(bot["id"] != "luna" for bot in _read_yaml(home)["bots"])
    db = cli_utils.open_home_db(home)
    try:
        assert bool(db.get_bot_by_account("luna")["enabled"]) is False
    finally:
        db.close()
    entries = list_trashed_bots(home)
    assert len(entries) == 1
    luna_entry = entries[0]
    assert luna_entry["botId"] == "luna"
    assert luna_entry["remainingDays"] == 30
    assert (
        Path(luna_entry["trashDir"]) / TRASH_META_FILENAME
    ).stat().st_mode & 0o777 == 0o600
    assert json.loads(
        (
            Path(luna_entry["trashDir"]) / TRASH_META_FILENAME
        ).read_text(encoding="utf-8")
    )["botsYamlEntry"]["display_name"] == "Luna"

    # trash list command shows recoverable entry and remaining days.
    trash_out: list[str] = []
    code = bot_cli.run_bot_command(
        "trash", [], home=home, print_fn=trash_out.append
    )
    assert code == 0
    trash_text = "\n".join(trash_out)
    assert "luna" in trash_text
    assert "revivebot" in trash_text
    assert "30" in trash_text

    # revivebot restores files, memory, sqlite state, YAML and DB token.
    revive_out: list[str] = []
    code = bot_cli.run_bot_command(
        "revivebot", ["Luna"], home=home, print_fn=revive_out.append
    )
    assert code == 0
    assert "已复活" in "\n".join(revive_out)
    assert (home / "bots" / "luna").is_dir()
    assert marker_file.read_bytes() == marker_bytes
    assert not (
        home / "bots" / "luna" / TRASH_META_FILENAME
    ).exists()
    restored_store = SessionStore(home / "bots" / "luna")
    try:
        assert (
            restored_store.get_state("revive_marker")
            == "luna-memory-42"
        )
    finally:
        restored_store.close()
    doc = _read_yaml(home)
    luna = next(bot for bot in doc["bots"] if bot["id"] == "luna")
    assert luna["enabled"] is True
    db = cli_utils.open_home_db(home)
    try:
        row = db.get_bot_by_account("luna")
        assert row is not None and bool(row["enabled"]) is True
        from chat_server.auth import verify_bot_token

        assert verify_bot_token(luna["bot_token"], row["token_hash"])
    finally:
        db.close()
    # Unrelated xiaohe bot was never touched.
    assert (
        home / "bots" / "xiaohe" / "AGENT.md"
    ).read_text(encoding="utf-8") == original_xiaohe_agent

    # Localized English CLI output follows CATCHAT_LANGUAGE.
    env_path = home / ".env"
    cli_utils.write_env_file(env_path, {"CATCHAT_LANGUAGE": "en"})
    monkeypatch.delenv("CATCHAT_LANGUAGE", raising=False)
    en_out: list[str] = []
    assert (
        bot_cli.run_bot_command(
            "stopbot", ["luna"], home=home, print_fn=en_out.append
        )
        == 0
    )
    assert "Stopped Bot" in "\n".join(en_out)
    assert (
        bot_cli.cmd_startbot(home, ["luna"]) == 0
    )


def test_bot_cli_hot_lifecycle_calls_local_bus(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bot_cli, "_local_bus_online", lambda _url: True)
    calls: list[tuple[str, str, dict[str, Any] | None]] = []

    def fake_post(
        control_url: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        calls.append((control_url, path, payload))
        return 200, {"ok": True}

    monkeypatch.setattr(bot_cli, "_post_local_bus", fake_post)
    home = tmp_path / "hot"
    assert (
        onboarding.run_init(
            home,
            lang="en",
            non_interactive=True,
            no_start=True,
            print_fn=lambda _msg: None,
        )
        == 0
    )
    assert (
        bot_cli.cmd_addbot(
            home,
            [
                "Nova",
                "--id",
                "nova",
                "--preset",
                "tech_friend",
                "--non-interactive",
            ],
        )
        == 0
    )
    add_call = calls[-1]
    assert add_call[1] == "/local/bots/add"
    assert add_call[2] is not None
    assert add_call[2]["bot"]["id"] == "nova"
    assert add_call[2]["bot"]["account_id"] == "nova"
    assert add_call[2]["bot"]["token"]
    assert bot_cli.cmd_stopbot(home, ["nova"]) == 0
    assert calls[-1][1] == "/local/bots/nova/stop"
    assert bot_cli.cmd_startbot(home, ["nova"]) == 0
    assert calls[-1][1] == "/local/bots/nova/start"
    assert bot_cli.cmd_delbot(home, ["nova", "-y"]) == 0
    assert calls[-1][1] == "/local/bots/nova/remove"
    assert bot_cli.cmd_revivebot(home, ["nova"]) == 0
    revive_call = calls[-1]
    assert revive_call[1] == "/local/bots/add"
    assert revive_call[2]["bot"]["id"] == "nova"


def test_resolve_bot_identifier_matches_id_account_and_display(
    tmp_path: Path,
) -> None:
    home = tmp_path / "resolve"
    assert (
        onboarding.run_init(
            home,
            lang="zh-CN",
            non_interactive=True,
            no_start=True,
            print_fn=lambda _msg: None,
        )
        == 0
    )
    doc = _read_yaml(home)
    db = cli_utils.open_home_db(home)
    try:
        by_id = bot_cli.resolve_bot_identifier(
            "xiaohe", doc, db, print_fn=lambda _m: None
        )
        assert by_id is not None and by_id.id == "xiaohe"
        assert by_id.account_id == "xiaohe"
        assert by_id["display_name"] == "小禾"
        by_name = bot_cli.resolve_bot_identifier(
            "小禾", doc, db, print_fn=lambda _m: None
        )
        assert by_name is not None and by_name["id"] == "xiaohe"
        assert (
            bot_cli.resolve_bot_identifier(
                "missing", doc, db, print_fn=lambda _m: None
            )
            is None
        )
    finally:
        db.close()

    # Ambiguous display names: interactive selection works, non-interactive errors.
    doc["bots"].append(
        {
            "id": "xiaohe-2",
            "account_id": "xiaohe-2",
            "display_name": "小禾",
            "enabled": True,
        }
    )
    with pytest.raises(bot_cli.BotCliError):
        bot_cli.resolve_bot_identifier(
            "小禾",
            doc,
            None,
            interactive=False,
            print_fn=lambda _m: None,
        )
    chosen = bot_cli.resolve_bot_identifier(
        "小禾",
        doc,
        None,
        input_fn=_scripted_input(["2"]),
        print_fn=lambda _m: None,
    )
    assert chosen is not None and chosen["id"] == "xiaohe-2"


def test_doctor_checks_mocked_llm_ngrok_and_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        doctor_module,
        "_probe_health",
        lambda _url: False,
    )
    monkeypatch.setattr(
        doctor_module,
        "_port_open",
        lambda _port: False,
    )
    monkeypatch.setattr(
        doctor_module.shutil,
        "which",
        lambda name: "/usr/bin/uv" if name == "uv" else None,
    )
    home = tmp_path / "doctor"
    assert (
        onboarding.run_init(
            home,
            lang="en",
            non_interactive=True,
            no_start=True,
            print_fn=lambda _msg: None,
        )
        == 0
    )
    lines: list[str] = []
    code = doctor_module.run_doctor(
        home, skip_llm=True, print_fn=lines.append
    )
    assert code == 0
    text = "\n".join(lines)
    assert "CatChat environment & service self-check" in text
    assert "[OK]" in text
    assert "[FAIL]" not in text
    assert "skipped" in text.lower() or "skip-llm" in text.lower()

    # Mocked LLM success path.
    calls: list[dict[str, Any]] = []

    def ok_tester(payload: dict[str, Any]) -> dict[str, Any]:
        calls.append(dict(payload))
        return {
            "ok": True,
            "latencyMs": 23,
            "model": str(payload.get("model") or ""),
        }

    lines.clear()
    code = doctor_module.run_doctor(
        home, skip_llm=False, print_fn=lines.append, llm_tester=ok_tester
    )
    assert code == 0
    assert calls and calls[0]["apiKey"]
    assert "LLM connection OK" in "\n".join(lines)

    # Mocked LLM failure path returns 1 and emits [FAIL].
    lines.clear()
    code = doctor_module.run_doctor(
        home,
        skip_llm=False,
        print_fn=lines.append,
        llm_tester=lambda _payload: {
            "ok": False,
            "message": "boom",
        },
    )
    assert code == 1
    fail_text = "\n".join(lines)
    assert "[FAIL]" in fail_text
    assert "boom" in fail_text

    # Missing config home fails key checks.
    empty = tmp_path / "empty-doctor"
    empty.mkdir()
    empty_lines: list[str] = []
    code = doctor_module.run_doctor(
        empty, skip_llm=True, print_fn=empty_lines.append
    )
    assert code == 1
    assert "[FAIL]" in "\n".join(empty_lines)

    # Configured ngrok but missing binary -> WARN (and Chinese output).
    monkeypatch.setenv("CATCHAT_NGROK_DOMAIN", "example.ngrok-free.dev")
    monkeypatch.setenv("CATCHAT_NGROK_BIN", str(tmp_path / "missing-ngrok"))
    ngrok_lines: list[str] = []
    code = doctor_module.run_doctor(
        home,
        skip_llm=True,
        print_fn=ngrok_lines.append,
        language="zh-CN",
    )
    assert code == 0
    ngrok_text = "\n".join(ngrok_lines)
    assert "[WARN]" in ngrok_text
    assert "ngrok" in ngrok_text


def test_backup_consistency_archive_permissions_and_exclusions(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "backup-home"
    assert (
        onboarding.run_init(
            home,
            lang="zh-CN",
            non_interactive=True,
            no_start=True,
            print_fn=lambda _msg: None,
        )
        == 0
    )
    uploads = home / "data" / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    (uploads / "photo.txt").write_text("image-bytes", encoding="utf-8")
    (uploads / "temp.tmp").write_text("temp", encoding="utf-8")
    # Excluded logs / run / wal / shm / temp cache files.
    (home / "data" / "logs").mkdir(parents=True)
    (home / "data" / "logs" / "server.log").write_text(
        "log", encoding="utf-8"
    )
    (home / "data" / "run").mkdir(parents=True)
    (home / "data" / "run" / "runtime.pid").write_text(
        "123", encoding="utf-8"
    )
    for suffix in ("-wal", "-shm"):
        (home / "data" / f"chat.sqlite{suffix}").write_text(
            "ignored", encoding="utf-8"
        )
    bot_root = home / "bots" / "xiaohe"
    (bot_root / "logs").mkdir(parents=True)
    (bot_root / "logs" / "bot.log").write_text("log", encoding="utf-8")
    (bot_root / "run").mkdir(parents=True)
    (bot_root / "run" / "pid").write_text("1", encoding="utf-8")
    (bot_root / ".cache").mkdir(parents=True)
    (bot_root / ".cache" / "tmp.bin").write_text("x", encoding="utf-8")
    for suffix in ("-wal", "-shm"):
        (bot_root / f"session.sqlite{suffix}").write_text(
            "ignored", encoding="utf-8"
        )
    (bot_root / "session.lock").write_text("pid", encoding="utf-8")
    (bot_root / "memory").mkdir(parents=True, exist_ok=True)
    (bot_root / "memory" / "2026-01-01.md").write_text(
        "# diary\n", encoding="utf-8"
    )
    (bot_root / "skills" / "demo").mkdir(parents=True, exist_ok=True)
    (bot_root / "skills" / "demo" / "SKILL.md").write_text(
        "# skill\n", encoding="utf-8"
    )
    (bot_root / "MEMORY.md").write_text(
        "# MEMORY\n\n## 长期记忆\n- 备份保留记忆\n",
        encoding="utf-8",
    )
    store = SessionStore(bot_root)
    try:
        store.set_state("backup_mark", "session-42")
    finally:
        store.close()
    assert (bot_root / "session.sqlite").is_file()

    assert launcher.main(["backup"], home=home) == 0
    out = capsys.readouterr().out
    assert "备份完成" in out
    archives = sorted((home / "backups").glob("catchat-backup-*.tar.gz"))
    assert len(archives) == 1
    archive_path = archives[0]
    assert archive_path.stat().st_mode & 0o777 == 0o600
    assert str(archive_path) in out

    with tarfile.open(archive_path, "r:gz") as archive:
        names = archive.getnames()
        for required in (
            ".env",
            "bots.yaml",
            "data/chat.sqlite",
            "data/uploads/photo.txt",
            "bots/xiaohe/SOUL.md",
            "bots/xiaohe/AGENT.md",
            "bots/xiaohe/MEMORY.md",
            "bots/xiaohe/memory/2026-01-01.md",
            "bots/xiaohe/skills/demo/SKILL.md",
            "bots/xiaohe/session.sqlite",
        ):
            assert required in names
        for forbidden in (
            "data/logs/server.log",
            "data/run/runtime.pid",
            "data/chat.sqlite-wal",
            "data/chat.sqlite-shm",
            "data/uploads/temp.tmp",
            "bots/xiaohe/logs/bot.log",
            "bots/xiaohe/run/pid",
            "bots/xiaohe/.cache/tmp.bin",
            "bots/xiaohe/session.sqlite-wal",
            "bots/xiaohe/session.sqlite-shm",
            "bots/xiaohe/session.lock",
        ):
            assert forbidden not in names
        assert not any(
            name.endswith(("-wal", "-shm", ".tmp", ".lock"))
            or "/logs/" in name
            or "/run/" in name
            or "/.cache/" in name
            for name in names
        )
        data_sql = archive.extractfile("data/chat.sqlite").read()
        session_sql = archive.extractfile(
            "bots/xiaohe/session.sqlite"
        ).read()
    extract_dir = tmp_path / "extract"
    extract_dir.mkdir()
    chat_sqlite = extract_dir / "chat.sqlite"
    chat_sqlite.write_bytes(data_sql)
    session_sqlite = extract_dir / "session.sqlite"
    session_sqlite.write_bytes(session_sql)
    conn = sqlite3.connect(str(chat_sqlite))
    try:
        assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] >= 1
        assert conn.execute("SELECT COUNT(*) FROM bots").fetchone()[0] >= 1
    finally:
        conn.close()
    check = SessionStore(extract_dir)
    try:
        # SessionStore expects session.sqlite at its root.
        assert check.get_state("backup_mark") == "session-42"
    finally:
        check.close()

    custom_relative = Path("custom") / "manual-backup.tar.gz"
    assert (
        launcher.main(
            ["backup", "--output", str(custom_relative)], home=home
        )
        == 0
    )
    custom_path = home / custom_relative
    assert custom_path.is_file()
    assert custom_path.stat().st_mode & 0o777 == 0o600
    assert "备份完成" in capsys.readouterr().out


def test_launcher_stage2_dispatch_reserved_words_and_purge(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "dispatch"
    home.mkdir()
    assert launcher.RESERVED_COMMANDS == {
        "start",
        "stop",
        "restart",
        "logs",
        "update",
        "init",
        "addbot",
        "stopbot",
        "startbot",
        "delbot",
        "revivebot",
        "trash",
        "doctor",
        "backup",
        "world",
        "gateway",
        "chat",
        "bots",
        "status",
        "help",
    }
    recorded: dict[str, Any] = {}

    def fake_init(home_arg: Path, args: Any) -> int:
        recorded["init"] = (Path(home_arg), list(args))
        return 0

    def fake_bot(home_arg: Path, command: str, args: Any) -> int:
        recorded.setdefault("bots", []).append(
            (Path(home_arg), command, list(args))
        )
        return 0

    def fake_doctor(home_arg: Path, args: Any) -> int:
        recorded["doctor"] = (Path(home_arg), list(args))
        return 0

    def fake_backup(home_arg: Path, args: Any) -> int:
        recorded["backup"] = (Path(home_arg), list(args))
        return 0

    def fake_gateway_start(home_arg: Path, config: Any = None) -> int:
        recorded["gateway_start"] = (Path(home_arg), config)
        return 0

    purge_calls: list[Path] = []

    def fake_purge(home_arg: Path) -> Any:
        purge_calls.append(Path(home_arg))
        return []

    monkeypatch.setattr(launcher, "run_init", fake_init)
    monkeypatch.setattr(launcher, "run_bot_command", fake_bot)
    monkeypatch.setattr(launcher, "run_doctor", fake_doctor)
    monkeypatch.setattr(launcher, "run_backup", fake_backup)
    monkeypatch.setattr(
        launcher, "_gateway_start", fake_gateway_start
    )
    monkeypatch.setattr(
        launcher, "purge_expired_trash", fake_purge
    )

    assert launcher.main(["init", "--lang", "en"], home=home) == 0
    assert recorded["init"][1] == ["--lang", "en"]
    assert (
        launcher.main(
            ["addbot", "Momo", "--id", "momo", "--non-interactive"],
            home=home,
        )
        == 0
    )
    assert launcher.main(["stopbot", "momo"], home=home) == 0
    assert launcher.main(["startbot", "momo"], home=home) == 0
    assert launcher.main(["delbot", "momo", "-y"], home=home) == 0
    assert (
        launcher.main(
            ["revivebot", "momo", "--as-id", "momo2"], home=home
        )
        == 0
    )
    assert launcher.main(["trash", "--purge-expired"], home=home) == 0
    assert launcher.main(["doctor", "--skip-llm"], home=home) == 0
    assert (
        launcher.main(
            ["backup", "--output", "x.tgz"], home=home
        )
        == 0
    )
    assert [item[1] for item in recorded["bots"]] == [
        "addbot",
        "stopbot",
        "startbot",
        "delbot",
        "revivebot",
        "trash",
    ]
    assert recorded["doctor"][1] == ["--skip-llm"]
    assert recorded["backup"][1] == ["--output", "x.tgz"]

    assert launcher.main(["start", "--config", "custom.yaml"], home=home) == 0
    assert len(purge_calls) == 1 and purge_calls[0] == home
    assert recorded["gateway_start"] == (home, "custom.yaml")
    assert launcher.main(["gateway", "start"], home=home) == 0
    assert len(purge_calls) == 2

    # Localized help includes new command quick reference.
    (home / ".env").write_text(
        "CATCHAT_LANGUAGE=en\n", encoding="utf-8"
    )
    assert launcher.main(["help"], home=home) == 0
    help_out = capsys.readouterr().out
    assert "catchat init" in help_out
    assert "catchat addbot" in help_out
    assert "catchat doctor" in help_out
    assert "Setup & Bot lifecycle" in help_out
    assert launcher.main(["init", "--help"], home=home) == 0
    assert "catchat init" in capsys.readouterr().out


def test_stage2_repo_config_examples_and_deploy_script() -> None:
    root = Path(__file__).resolve().parents[2]
    gitignore = (root / ".gitignore").read_text(encoding="utf-8")
    for token in (".trash/", "backups/", "*.bak"):
        assert token in gitignore
    env_example = (root / ".env.example").read_text(encoding="utf-8")
    for token in (
        "CATCHAT_LANGUAGE=zh-CN",
        "CATCHAT_LAN_URL",
        "CATCHAT_NGROK_DOMAIN",
        "CATCHAT_PUBLIC_URL",
        "WEB_SEARCH_PROVIDER=auto",
        "TAVILY_API_KEY",
        "SERPER_API_KEY",
        "BRAVE_API_KEY",
        "Bilingual",
    ):
        assert token in env_example
    yaml_example_text = (root / "bots.yaml.example").read_text(
        encoding="utf-8"
    )
    for token in ("enabled: true", "language: \"zh-CN\"", "Bilingual"):
        assert token in yaml_example_text
    example_config = load_config(root / "bots.yaml.example", env={})
    assert [bot.id for bot in example_config.bots] == ["xiaohe", "azhou"]
    assert all(bot.enabled for bot in example_config.bots)
    deploy = (root / "deploy.sh").read_text(encoding="utf-8")
    assert "--no-init" in deploy
    assert "catchat init" in deploy
    assert "-t 0" in deploy
    assert "--install-only" in deploy
    assert "clawchat" not in deploy.split("usage()", 1)[1].split(
        "EOF", 1
    )[0]
    result = __import__("subprocess").run(
        ["bash", str(root / "deploy.sh"), "--help"],
        cwd=str(root),
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert result.returncode == 0
    assert "--no-init" in result.stdout
    assert "catchat init" in result.stdout
    assert "catchat update" in result.stdout
    assert "clawchat" not in result.stdout
