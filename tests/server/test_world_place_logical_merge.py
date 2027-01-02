"""Server tests for logical place merge (merged_into_place_id) and alias learning."""

from __future__ import annotations

from pathlib import Path

from chat_server.config import ServerConfig
from chat_server.db import ChatDatabase
from chat_server.world_state import WorldStateArbitrator


def _make_world(tmp_path: Path) -> tuple[ChatDatabase, WorldStateArbitrator]:
    db = ChatDatabase(tmp_path / "chat.sqlite")
    cfg = ServerConfig(
        data_dir=tmp_path,
        jwt_secret="world-place-logical-merge-secret-key-at-least-32",
        world_state_enabled=True,
    )
    world = WorldStateArbitrator(db, cfg)
    return db, world


def test_logical_merge_preserves_history_redirects_id_and_stops_shadowing(
    tmp_path: Path,
) -> None:
    db, world = _make_world(tmp_path)
    try:
        now = 1_700_000_000_000
        with db._db_lock, db.conn:
            p_target = world.resolve_or_create_place_tx(
                db.conn, "user:u1", "厨房", now, visibility_hint="open", scope_hint="local"
            )
            p_source = world.resolve_or_create_place_tx(
                db.conn, "bot:b1", "豪宅厨房", now + 1000, visibility_hint="open", scope_hint="local"
            )
            assert p_target is not None and p_source is not None
            # Insert a historical world_events row referencing source place_id.
            db.conn.execute(
                "INSERT INTO world_events("
                "id, place_id, actor_type, actor_id, description, kind, "
                "target_keys_json, occurred_at, created_at, expires_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "ev-hist-1",
                    p_source["id"],
                    "bot",
                    "b1",
                    "在找人",
                    "instant",
                    "[]",
                    now + 2000,
                    now + 2000,
                    now + 60_000,
                ),
            )
            # Also attach an existing alias on source to verify alias migration.
            db.conn.execute(
                "INSERT INTO world_place_aliases("
                "normalized_alias, place_id, raw_alias, created_at"
                ") VALUES (?, ?, ?, ?)",
                ("大厨房", p_source["id"], "大厨房", now + 2000),
            )

        version_before = db.get_world_places_version()
        res = world.merge_place_as_alias(
            actor_key="bot:b1",
            source_place_id=p_source["id"],
            target_place_id=p_target["id"],
            now_ms=now + 5000,
        )
        assert res["ok"] is True
        assert res["merged"] is True
        assert res["placesVersion"] > version_before
        assert "豪宅厨房" in res["place"]["aliases"]
        assert "大厨房" in res["place"]["aliases"]

        # 1. Source row is logically merged (NOT deleted), so historical event survives!
        with db._db_lock:
            ev_row = db.conn.execute(
                "SELECT id, place_id FROM world_events WHERE id = 'ev-hist-1'"
            ).fetchone()
            assert ev_row is not None
            raw_src = db.conn.execute(
                "SELECT id, merged_into_place_id FROM world_places WHERE id = ?",
                (p_source["id"],),
            ).fetchone()
            assert raw_src is not None
            assert raw_src["merged_into_place_id"] == p_target["id"]

        # 2. Merged place no longer appears in open places list (cannot shadow alias).
        open_places = world.list_open_places()["places"]
        open_ids = [item["id"] for item in open_places]
        assert p_target["id"] in open_ids
        assert p_source["id"] not in open_ids

        # 3. Both old place_id and old display name resolve transparently to target!
        with db._db_lock, db.conn:
            by_id = world._place_row_by_id(db.conn, p_source["id"])
            assert by_id is not None
            assert by_id["id"] == p_target["id"]

            by_old_name = world.resolve_or_create_place_tx(
                db.conn, "bot:b2", "豪宅厨房", now + 10_000
            )
            assert by_old_name is not None
            assert by_old_name["id"] == p_target["id"]

            by_migrated_alias = world.resolve_or_create_place_tx(
                db.conn, "bot:b3", "大厨房", now + 11_000
            )
            assert by_migrated_alias is not None
            assert by_migrated_alias["id"] == p_target["id"]

        # 4. Calling merge again is idempotent.
        again = world.merge_place_as_alias(
            actor_key="bot:b1",
            source_place_id=p_source["id"],
            target_place_id=p_target["id"],
            now_ms=now + 12_000,
        )
        assert again["ok"] is True
        assert again["merged"] is False
        assert again["alreadyMerged"] is True
    finally:
        db.close()


def test_logical_merge_guards_occupied_numbers_subspace_and_area(
    tmp_path: Path,
) -> None:
    db, world = _make_world(tmp_path)
    try:
        now = 1_700_000_000_000
        with db._db_lock, db.conn:
            p_k = world.resolve_or_create_place_tx(
                db.conn, "user:u1", "厨房", now, visibility_hint="open", scope_hint="local"
            )
            p_hk = world.resolve_or_create_place_tx(
                db.conn, "bot:b1", "豪宅厨房", now + 1, visibility_hint="open", scope_hint="local"
            )
            p_f1 = world.resolve_or_create_place_tx(
                db.conn, "bot:b1", "一楼厨房", now + 2, visibility_hint="open", scope_hint="local"
            )
            p_f2 = world.resolve_or_create_place_tx(
                db.conn, "bot:b2", "二楼厨房", now + 3, visibility_hint="open", scope_hint="local"
            )
            p_lab = world.resolve_or_create_place_tx(
                db.conn, "user:u1", "实验室", now + 4, visibility_hint="open", scope_hint="local"
            )
            p_door = world.resolve_or_create_place_tx(
                db.conn, "bot:b1", "实验室门口", now + 5, visibility_hint="open", scope_hint="local"
            )
            p_area = world.resolve_or_create_place_tx(
                db.conn, "bot:b1", "商业区", now + 6, visibility_hint="open", scope_hint="area"
            )
            # Occupy 豪宅厨房 with another bot.
            db.conn.execute(
                "INSERT INTO world_actors("
                "actor_type, actor_id, personal_location, personal_activity, "
                "tier, confidence, place_id, movement_state, updated_at, expires_at"
                ") VALUES ('bot', 'b_other', '豪宅厨房', '做饭', 'activity', "
                "'authoritative', ?, 'present', ?, ?)",
                (p_hk["id"], now + 10, now + 3_600_000),
            )

        # Occupied -> refused safely.
        occ = world.merge_place_as_alias(
            actor_key="bot:b1",
            source_place_id=p_hk["id"],
            target_place_id=p_k["id"],
            now_ms=now + 20,
        )
        assert occ["ok"] is True
        assert occ["merged"] is False
        assert occ["reason"] == "source_place_occupied"

        # Floor number conflict -> refused.
        num = world.merge_place_as_alias(
            actor_key="bot:b1",
            source_place_id=p_f1["id"],
            target_place_id=p_f2["id"],
            now_ms=now + 20,
        )
        assert num["merged"] is False
        assert num["reason"] == "number_conflict"

        # Attached sub-space mismatch -> refused.
        sub = world.merge_place_as_alias(
            actor_key="bot:b1",
            source_place_id=p_door["id"],
            target_place_id=p_lab["id"],
            now_ms=now + 20,
        )
        assert sub["merged"] is False
        assert sub["reason"] == "subspace_mismatch"

        # Area target -> refused.
        area = world.merge_place_as_alias(
            actor_key="bot:b1",
            source_place_id=p_lab["id"],
            target_place_id=p_area["id"],
            now_ms=now + 20,
        )
        assert area["merged"] is False
        assert area["reason"] == "target_not_local"
    finally:
        db.close()
