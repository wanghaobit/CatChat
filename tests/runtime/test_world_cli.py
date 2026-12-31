from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_runtime import launcher, world_cli
from agent_runtime.cli_i18n import cli_t
from chat_server.config import ServerConfig
from chat_server.db import ChatDatabase
from chat_server.world_state import WorldStateArbitrator


@pytest.fixture(autouse=True)
def _clean_world_cli_env(monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    for key in list(os.environ):
        if key.startswith(("CATCHAT_", "CLAWCHAT_")):
            monkeypatch.delenv(key, raising=False)


def _seed_world_home(tmp_path: Path) -> dict[str, Any]:
    home = tmp_path / "home"
    data_dir = home / "data"
    home.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    config = ServerConfig(
        data_dir=data_dir,
        jwt_secret="world-cli-unit-test-secret-key-at-least-32",
        admin_username="admin",
        admin_password="admin-password",
        world_state_enabled=True,
        default_timezone="Asia/Shanghai",
    )
    db = ChatDatabase(config)
    try:
        owner = db.create_user("owner", "群主", "password")
        bot_a, _token_a = db.create_bot("xiaohe", "苏禾", "测试")
        bot_b, _token_b = db.create_bot("nanzhi", "南枝", "测试")
        bot_c, _token_c = db.create_bot("chengsha", "程飒", "测试")
        conv = db.create_group(
            owner["id"],
            "世界诊断测试群",
            [],
            [bot_a["id"], bot_b["id"], bot_c["id"]],
        )
        now_ms = 1_800_000_000_000
        arb = WorldStateArbitrator(
            db, config, clock=lambda: now_ms
        )
        arb.update_actor_presence(
            "bot",
            bot_a["id"],
            home_location="城南老小区单间",
            home_activity="宅家休息",
            routine_slots=[
                {
                    "start": "23:30",
                    "end": "07:30",
                    "location": "夜间网吧",
                    "activity": "通宵打游戏",
                },
                {
                    "start": "07:30",
                    "end": "23:30",
                    "location": "科技园工位",
                    "activity": "写代码上班",
                },
            ],
            timezone="Asia/Shanghai",
        )
        arb.update_actor_presence(
            "bot",
            bot_b["id"],
            location="南枝的秘密小屋",
            activity="听歌",
            tier="stable",
            ttl_minutes=240,
            home_location="南枝的秘密小屋",
            home_activity="听歌",
            timezone="Asia/Shanghai",
        )
        arb.update_actor_presence(
            "bot",
            bot_c["id"],
            location="程飒的书房",
            activity="读书",
            tier="stable",
            ttl_minutes=240,
            home_location="程飒的书房",
            home_activity="读书",
            timezone="Asia/Shanghai",
        )
        proposal = arb.create_or_coalesce_proposal(
            bot_a["id"],
            conv["id"],
            "msg-1",
            [{"actorType": "bot", "actorId": bot_b["id"]}],
            mode="physical",
            location="城西火锅店",
            activity="吃火锅",
            ttl_minutes=90,
            timezone="Asia/Shanghai",
        )
        arb.respond_to_proposal(
            bot_b["id"],
            proposal["proposal"]["id"],
            "accept",
            timezone="Asia/Shanghai",
        )
        arb.create_or_coalesce_proposal(
            bot_c["id"],
            conv["id"],
            "msg-2",
            [{"actorType": "bot", "actorId": bot_a["id"]}],
            mode="virtual",
            location="线上语音房",
            activity="连麦开黑",
            ttl_minutes=20,
            timezone="Asia/Shanghai",
        )
        return {
            "home": home,
            "data_dir": data_dir,
            "bot_a": bot_a,
            "bot_b": bot_b,
            "bot_c": bot_c,
            "conv": conv,
            "now_ms": now_ms,
        }
    finally:
        db.close()


def _write_env(home: Path, *, language: str = "zh-CN") -> None:
    (home / ".env").write_text(
        "CATCHAT_WORLD_STATE_ENABLED=true\n"
        "CATCHAT_DATA_DIR=./data\n"
        f"CATCHAT_LANGUAGE={language}\n",
        encoding="utf-8",
    )


def test_world_cli_disabled_and_missing_db_hints(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    lines: list[str] = []
    code = world_cli.run_world_command(
        home,
        ["inspect"],
        env={"CATCHAT_WORLD_STATE_ENABLED": "false"},
        print_fn=lines.append,
    )
    assert code != 0
    joined = "\n".join(lines)
    assert "CATCHAT_WORLD_STATE_ENABLED" in joined
    assert "未开启" in joined

    for lang, token in (
        ("zh-TW", "世界狀態引擎未開啟"),
        ("en", "disabled"),
    ):
        lines.clear()
        code = world_cli.run_world_command(
            home,
            ["inspect"],
            env={"CATCHAT_WORLD_STATE_ENABLED": "false"},
            print_fn=lines.append,
            language=lang,
        )
        assert code != 0
        assert token in "\n".join(lines)

    lines.clear()
    code = world_cli.run_world_command(
        home,
        ["inspect"],
        env={"CATCHAT_WORLD_STATE_ENABLED": "true"},
        print_fn=lines.append,
    )
    assert code != 0
    joined = "\n".join(lines)
    assert str((home / "data" / "chat.sqlite").resolve()) in joined
    assert "未找到" in joined


def test_world_cli_inspect_json_table_and_bot_filters(
    tmp_path: Path,
) -> None:
    seeded = _seed_world_home(tmp_path)
    home = seeded["home"]
    bot_a = seeded["bot_a"]
    env = {"CATCHAT_WORLD_STATE_ENABLED": "true"}

    json_lines: list[str] = []
    code = world_cli.run_world_command(
        home,
        ["inspect", "--json"],
        env=env,
        print_fn=json_lines.append,
        now_ms=seeded["now_ms"] + 60_000,
    )
    assert code == 0
    snapshot = json.loads("\n".join(json_lines))
    for key in ("enabled", "nowMs", "scenes", "actors", "proposals", "recentTransitions"):
        assert key in snapshot
    assert snapshot["scenes"]
    assert snapshot["scenes"][0]["location"] == "城西火锅店"
    assert snapshot["scenes"][0]["activity"] == "吃火锅"
    assert any(
        actor["actorId"] == bot_a["id"]
        and actor["homeLocation"] == "城南老小区单间"
        for actor in snapshot["actors"]
    )
    assert any(
        proposal["status"] == "proposed"
        for proposal in snapshot["proposals"]
    )
    assert snapshot["recentTransitions"]

    # Table output with all four sections.
    table_lines: list[str] = []
    code = world_cli.run_world_command(
        home,
        ["inspect"],
        env=env,
        print_fn=table_lines.append,
        now_ms=seeded["now_ms"] + 60_000,
    )
    assert code == 0
    table = "\n".join(table_lines)
    for token in (
        "活跃场景",
        "城西火锅店",
        "吃火锅",
        "成员当前态",
        "城南老小区单间",
        "夜间网吧",
        "未决与近期提案",
        "线上语音房",
        "最近状态变迁",
    ):
        assert token in table

    # --bot resolver supports account_id, bot_id and display_name.
    for query, expected_account in (
        ("xiaohe", "xiaohe"),
        (bot_a["id"], "xiaohe"),
        ("苏禾", "xiaohe"),
    ):
        lines: list[str] = []
        code = world_cli.run_world_command(
            home,
            ["inspect", "--bot", query],
            env=env,
            print_fn=lines.append,
            now_ms=seeded["now_ms"] + 60_000,
        )
        assert code == 0, "\n".join(lines)
        text = "\n".join(lines)
        assert "苏禾" in text
        assert "城南老小区单间" in text
        assert "夜间网吧" in text
        assert expected_account in text
        # Other actors' own rows are filtered out from the actors section.
        assert "南枝 [" not in text
        assert "程飒 [" not in text
        assert "南枝的秘密小屋" not in text.split("最近状态变迁")[0]
        assert "程飒的书房" not in text.split("最近状态变迁")[0]

    # Filtered JSON only contains the selected bot actor, with accountId.
    filtered_lines: list[str] = []
    code = world_cli.run_world_command(
        home,
        ["inspect", "--json", "--bot", "xiaohe"],
        env=env,
        print_fn=filtered_lines.append,
        now_ms=seeded["now_ms"] + 60_000,
    )
    assert code == 0
    filtered = json.loads("\n".join(filtered_lines))
    assert [actor["actorId"] for actor in filtered["actors"]] == [
        bot_a["id"]
    ]
    assert filtered["actors"][0]["accountId"] == "xiaohe"

    # Unknown bot -> non-zero + clear hint.
    lines = []
    code = world_cli.run_world_command(
        home,
        ["inspect", "--bot", "missing-bot"],
        env=env,
        print_fn=lines.append,
    )
    assert code != 0
    assert "未找到匹配的 Bot" in "\n".join(lines)


def test_world_cli_launcher_help_language_and_explicit_home(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seeded = _seed_world_home(tmp_path)
    home = seeded["home"]
    _write_env(home, language="en")
    monkeypatch.setenv("CATCHAT_WORLD_STATE_ENABLED", "true")
    monkeypatch.setenv("CATCHAT_DATA_DIR", str(home / "data"))

    # world --help does not require the feature switch or DB.
    assert launcher.main(["world", "--help"], home=home) == 0
    help_out = capsys.readouterr().out
    assert "catchat world inspect" in help_out
    assert "--bot" in help_out and "--json" in help_out and "--home" in help_out
    assert "world" in launcher.RESERVED_COMMANDS

    # Main help in all three languages mentions world inspect.
    for lang in ("zh-CN", "zh-TW", "en"):
        _write_env(home, language=lang)
        assert launcher.main(["help"], home=home) == 0
        out = capsys.readouterr().out
        assert "catchat world inspect" in out

    # Explicit --home argument works even when launcher home differs.
    other_home = tmp_path / "other-home"
    other_home.mkdir()
    assert (
        launcher.main(
            [
                "world",
                "inspect",
                "--json",
                "--home",
                str(home),
            ],
            home=other_home,
        )
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["enabled"] is True
    assert payload["scenes"]

    # Trilingual catalog keys are all present.
    for lang in ("zh-CN", "zh-TW", "en"):
        assert cli_t(lang, "world.title") != "world.title"
        assert "catchat world inspect" in cli_t(lang, "world.help")
        assert cli_t(lang, "world.sections.scenes") != "world.sections.scenes"


def test_world_state_example_configs_include_switches() -> None:
    root = Path(__file__).resolve().parents[2]
    env_example = (root / ".env.example").read_text(encoding="utf-8")
    for token in (
        "CATCHAT_WORLD_STATE_ENABLED=false",
        "CATCHAT_WORLD_FALLBACK_ENABLED=false",
        "CATCHAT_WORLD_PROPOSAL_TTL_MINUTES=20",
        "CATCHAT_WORLD_USER_NOTE_COOLDOWN_SECONDS=180",
    ):
        assert token in env_example
    yaml_example = (root / "bots.yaml.example").read_text(
        encoding="utf-8"
    )
    assert "world_state_enabled: false" in yaml_example
    assert "world_fallback_enabled: false" in yaml_example
