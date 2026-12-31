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
            visibility="private",
            home_location="程飒的书房",
            home_activity="读书",
            timezone="Asia/Shanghai",
        )
        # Bot A: physical dinner with B + orthogonal virtual co-play with C.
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
        physical_scene_id = arb.respond_to_proposal(
            bot_b["id"],
            proposal["proposal"]["id"],
            "accept",
            timezone="Asia/Shanghai",
        )["scene"]["id"]
        virtual_proposal = arb.create_or_coalesce_proposal(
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
        virtual_accept = arb.respond_to_proposal(
            bot_a["id"],
            virtual_proposal["proposal"]["id"],
            "accept",
            timezone="Asia/Shanghai",
        )
        assert virtual_accept["scene"] is not None
        virtual_scene_id = virtual_accept["scene"]["id"]
        # Independent transient action on A keeps both lower scenes intact.
        arb.update_actor_presence(
            "bot",
            bot_a["id"],
            location="走廊",
            activity="接电话",
            tier="transient",
            ttl_minutes=15,
            source="tool",
            timezone="Asia/Shanghai",
        )
        # Unrelated physical park scene between B and C (not referenced by A).
        park_proposal = arb.create_or_coalesce_proposal(
            bot_b["id"],
            conv["id"],
            "msg-3",
            [{"actorType": "bot", "actorId": bot_c["id"]}],
            mode="physical",
            location="城市公园",
            activity="散步",
            ttl_minutes=90,
            timezone="Asia/Shanghai",
        )
        park_accept = arb.respond_to_proposal(
            bot_c["id"],
            park_proposal["proposal"]["id"],
            "accept",
            timezone="Asia/Shanghai",
        )
        assert park_accept["scene"] is not None
        # Keep one proposed proposal for the proposals section assertion.
        arb.create_or_coalesce_proposal(
            bot_c["id"],
            conv["id"],
            "msg-4",
            [{"actorType": "user", "actorId": owner["id"]}],
            mode="physical",
            location="咖啡馆",
            activity="喝咖啡",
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
            "physical_scene_id": physical_scene_id,
            "virtual_scene_id": virtual_scene_id,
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
    for key in (
        "enabled",
        "nowMs",
        "scenes",
        "places",
        "actors",
        "proposals",
        "recentTransitions",
    ):
        assert key in snapshot
    assert snapshot["scenes"]
    assert any(
        scene["location"] == "城西火锅店"
        and scene["activity"] == "吃火锅"
        for scene in snapshot["scenes"]
    )
    assert any(
        scene["mode"] == "virtual"
        and scene["location"] == "线上语音房"
        for scene in snapshot["scenes"]
    )
    assert any(
        actor["actorId"] == bot_a["id"]
        and actor["homeLocation"] == "城南老小区单间"
        and actor.get("movementState") == "present"
        and actor.get("placeId")
        for actor in snapshot["actors"]
    )
    assert any(
        place.get("displayName") == "城西火锅店"
        and place.get("visibility") == "open"
        for place in snapshot["places"]
    )
    assert any(
        place.get("displayName") == "程飒的书房"
        and place.get("visibility") == "private"
        for place in snapshot["places"]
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
        "自动沉淀地点",
        "world_places",
        "可见性 (visibility): open",
        "程飒的书房",
        "可见性 (visibility): private",
        "成员当前态",
        "城南老小区单间",
        "夜间网吧",
        "地点 (placeId):",
        "移动状态 (movementState): present",
        "目的地 (destinationLocation):",
        "未决与近期提案",
        "线上语音房",
        "最近状态变迁",
    ):
        assert token in table
    # Dual pointers + active transient action are clearly rendered.
    assert seeded["physical_scene_id"] in table
    assert seeded["virtual_scene_id"] in table
    assert "线下场景 (physicalSceneId)" in table
    assert "线上场景 (virtualSceneId)" in table
    assert "临时状态" in table
    assert "临时位置 (transientLocation): 走廊" in table
    assert "临时动作 (transientActivity): 接电话" in table
    assert "临时到期倒计时 (transientExpiresAt): 14分" in table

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
        # Both physical + virtual scenes related to A appear; unrelated park
        # scene is excluded from this Bot's scenes section.
        assert "城西火锅店" in text
        assert "线上语音房" in text
        assert seeded["physical_scene_id"] in text
        assert seeded["virtual_scene_id"] in text
        assert "城市公园" not in text.split("成员当前态")[0]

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
    filtered_scene_ids = {scene["id"] for scene in filtered["scenes"]}
    assert filtered_scene_ids == {
        seeded["physical_scene_id"],
        seeded["virtual_scene_id"],
    }
    assert "城市公园" not in json.dumps(
        filtered["scenes"], ensure_ascii=False
    )
    assert [place["displayName"] for place in filtered["places"]] == [
        "城西火锅店"
    ]
    assert filtered["places"][0]["visibility"] == "open"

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
        for key in (
            "world.sections.places",
            "world.empty_places",
            "world.labels.place",
            "world.labels.visibility",
            "world.labels.owner",
            "world.labels.movement_state",
            "world.labels.destination_location",
            "world.labels.physical_scene",
            "world.labels.virtual_scene",
            "world.labels.transient",
            "world.labels.transient_location",
            "world.labels.transient_activity",
            "world.labels.transient_expires",
        ):
            assert cli_t(lang, key) != key
    # English / Traditional labels render for dual scene + transient rows.
    for lang, expected in (
        (
            "zh-TW",
            (
                "線下場景 (physicalSceneId)",
                "線上場景 (virtualSceneId)",
                "臨時位置 (transientLocation)",
                "自動沉澱地點",
                "可見性 (visibility): open",
                "地點 (placeId):",
                "移動狀態 (movementState): present",
                "目的地 (destinationLocation):",
            ),
        ),
        (
            "en",
            (
                "Offline scene (physicalSceneId)",
                "Online scene (virtualSceneId)",
                "Transient location (transientLocation)",
                "Auto-grown places",
                "Visibility (visibility): open",
                "Place (placeId):",
                "Movement state (movementState): present",
                "Destination (destinationLocation):",
            ),
        ),
    ):
        lines: list[str] = []
        code = world_cli.run_world_command(
            home,
            ["inspect", "--bot", "xiaohe"],
            env={"CATCHAT_WORLD_STATE_ENABLED": "true"},
            print_fn=lines.append,
            language=lang,
            now_ms=seeded["now_ms"] + 60_000,
        )
        assert code == 0, "\n".join(lines)
        text = "\n".join(lines)
        for token in expected:
            assert token in text
        assert seeded["physical_scene_id"] in text
        assert seeded["virtual_scene_id"] in text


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

def _seed_cli_world_activity(seeded: dict[str, Any]) -> None:
    config = ServerConfig(
        data_dir=seeded["data_dir"],
        jwt_secret="world-cli-unit-test-secret-key-at-least-32",
        admin_username="admin",
        admin_password="admin-password",
        world_state_enabled=True,
        default_timezone="Asia/Shanghai",
    )
    now_ms = int(seeded["now_ms"])
    db = ChatDatabase(config)
    try:
        owner_row = db.conn.execute(
            "SELECT id FROM users WHERE username = 'owner' LIMIT 1"
        ).fetchone()
        assert owner_row is not None
        owner_id = str(owner_row["id"])
        arb = WorldStateArbitrator(db, config, clock=lambda: now_ms)
        arb.update_user_presence_api(
            owner_id,
            action="present",
            location="CLI现场",
            activity="巡检",
            ttl_minutes=180,
            timezone="Asia/Shanghai",
        )
        arb.update_actor_presence(
            "bot",
            str(seeded["bot_a"]["id"]),
            location="CLI现场",
            activity="巡检",
            tier="stable",
            ttl_minutes=180,
            timezone="Asia/Shanghai",
        )
        report = arb.report_world_event(
            str(seeded["bot_a"]["id"]),
            occurred_at=now_ms,
            description="CLI现场巡检动作",
            kind="ongoing",
            duration_seconds=150,
        )
        assert report["ok"] is True
    finally:
        db.close()


def test_world_cli_db_persisted_true_overrides_env_false(
    tmp_path: Path,
) -> None:
    seeded = _seed_world_home(tmp_path)
    home = seeded["home"]
    _seed_cli_world_activity(seeded)
    config = ServerConfig(
        data_dir=seeded["data_dir"],
        jwt_secret="world-cli-unit-test-secret-key-at-least-32",
        admin_username="admin",
        admin_password="admin-password",
        world_state_enabled=True,
        default_timezone="Asia/Shanghai",
    )
    db = ChatDatabase(config)
    try:
        db.set_app_setting("world_state_enabled", "true")
    finally:
        db.close()
    (home / ".env").write_text(
        "CATCHAT_WORLD_STATE_ENABLED=false\n"
        "CATCHAT_DATA_DIR=./data\n"
        "CATCHAT_LANGUAGE=zh-CN\n",
        encoding="utf-8",
    )
    env = {"CATCHAT_WORLD_STATE_ENABLED": "false"}
    now_ms = int(seeded["now_ms"]) + 1_000
    json_lines: list[str] = []
    code = world_cli.run_world_command(
        home,
        ["inspect", "--json"],
        env=env,
        print_fn=json_lines.append,
        now_ms=now_ms,
    )
    assert code == 0, "\n".join(json_lines)
    snapshot = json.loads("\n".join(json_lines))
    for key in ("placesVersion", "worldChats", "worldEvents"):
        assert key in snapshot
    assert snapshot["worldChats"]
    assert snapshot["worldEvents"]
    assert any(
        chat.get("title") == "📍 CLI现场"
        for chat in snapshot["worldChats"]
    )
    assert any(
        event.get("description") == "CLI现场巡检动作"
        for event in snapshot["worldEvents"]
    )

    table_lines: list[str] = []
    code = world_cli.run_world_command(
        home,
        ["inspect"],
        env=env,
        print_fn=table_lines.append,
        now_ms=now_ms,
    )
    assert code == 0
    table = "\n".join(table_lines)
    assert "placesVersion" in table
    assert "worldChats" in table
    assert "worldEvents" in table
    assert "CLI现场巡检动作" in table


def test_world_cli_db_persisted_false_overrides_env_true(
    tmp_path: Path,
) -> None:
    seeded = _seed_world_home(tmp_path)
    home = seeded["home"]
    config = ServerConfig(
        data_dir=seeded["data_dir"],
        jwt_secret="world-cli-unit-test-secret-key-at-least-32",
        admin_username="admin",
        admin_password="admin-password",
        world_state_enabled=True,
        default_timezone="Asia/Shanghai",
    )
    db = ChatDatabase(config)
    try:
        db.set_app_setting("world_state_enabled", "false")
    finally:
        db.close()
    (home / ".env").write_text(
        "CATCHAT_WORLD_STATE_ENABLED=true\n"
        "CATCHAT_DATA_DIR=./data\n"
        "CATCHAT_LANGUAGE=zh-CN\n",
        encoding="utf-8",
    )
    lines: list[str] = []
    code = world_cli.run_world_command(
        home,
        ["inspect"],
        env={"CATCHAT_WORLD_STATE_ENABLED": "true"},
        print_fn=lines.append,
    )
    assert code == 1
    joined = "\n".join(lines)
    assert "未开启" in joined
    assert "CATCHAT_WORLD_STATE_ENABLED" in joined


def test_world_cli_old_db_without_app_settings_falls_back_to_env(
    tmp_path: Path,
) -> None:
    import sqlite3

    home = tmp_path / "legacy-home"
    data_dir = home / "data"
    data_dir.mkdir(parents=True)
    conn = sqlite3.connect(str(data_dir / "chat.sqlite"))
    try:
        conn.execute("CREATE TABLE legacy_marker (id INTEGER PRIMARY KEY)")
        conn.commit()
    finally:
        conn.close()
    lines: list[str] = []
    code = world_cli.run_world_command(
        home,
        ["inspect", "--json"],
        env={
            "CATCHAT_WORLD_STATE_ENABLED": "true",
            "CATCHAT_LANGUAGE": "zh-CN",
        },
        print_fn=lines.append,
    )
    assert code == 0, "\n".join(lines)
    assert "placesVersion" in json.loads("\n".join(lines))

    lines.clear()
    code = world_cli.run_world_command(
        home,
        ["inspect"],
        env={
            "CATCHAT_WORLD_STATE_ENABLED": "false",
            "CATCHAT_LANGUAGE": "zh-CN",
        },
        print_fn=lines.append,
    )
    assert code == 1
    assert "未开启" in "\n".join(lines)


def test_example_config_files_include_world_v2_options() -> None:
    root = Path(__file__).resolve().parents[2]
    env_example = (root / ".env.example").read_text(encoding="utf-8")
    assert "CATCHAT_WORLD_EVENT_EXTRACT_ENABLED=true" in env_example
    assert "CATCHAT_WORLD_EVENT_ONGOING_TTL_SECONDS=150" in env_example
    assert "旁路提取" in env_example
    assert "extraction" in env_example.lower()
    assert "TTL" in env_example

    bots_example = (root / "bots.yaml.example").read_text(
        encoding="utf-8"
    )
    assert "world_event_extract_enabled: true" in bots_example
    assert "旁路提取" in bots_example
    assert "extraction" in bots_example.lower()
