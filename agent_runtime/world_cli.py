"""Local administrator diagnostics CLI for CatChat World State (Stage 3)."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from . import cli_utils
from .cli_i18n import cli_t, resolve_cli_language
from .timezone_utils import resolve_timezone


def extract_home_argument(args: Sequence[str] | None) -> Path | None:
    """Return the value of ``--home <dir>`` if present in raw arguments."""

    items = list(args or [])
    index = 0
    while index < len(items):
        arg = str(items[index])
        if arg == "--home":
            if index + 1 >= len(items):
                return None
            raw = str(items[index + 1]).strip()
            return Path(raw).expanduser().resolve() if raw else None
        if arg.startswith("--home="):
            raw = arg.split("=", 1)[1].strip()
            return Path(raw).expanduser().resolve() if raw else None
        index += 1
    return None


def _translate(lang: str, key: str, **kwargs: Any) -> str:
    return cli_t(lang, key, **kwargs)


def _format_duration(
    delta_ms: int | None, lang: str
) -> str:
    if delta_ms is None:
        return _translate(lang, "world.no_expiry")
    if delta_ms <= 0:
        return _translate(lang, "world.expired")
    seconds = max(1, int(delta_ms / 1000))
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours > 0:
        return _translate(
            lang,
            "world.duration.hours",
            hours=hours,
            minutes=minutes,
        )
    if minutes > 0:
        return _translate(
            lang,
            "world.duration.minutes",
            minutes=minutes,
            seconds=secs,
        )
    return _translate(lang, "world.duration.seconds", seconds=secs)


def _format_timestamp(ts_ms: Any, tz_name: str) -> str:
    try:
        stamp = float(ts_ms) / 1000.0
        zone = resolve_timezone(tz_name or None)
        return datetime.fromtimestamp(stamp, tz=zone).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
    except (TypeError, ValueError, OverflowError, OSError):
        return str(ts_ms)


def _resolve_bot_id(
    db: Any, query: str
) -> tuple[str | None, dict[str, Any] | None]:
    key = str(query or "").strip()
    if not key:
        return None, None
    try:
        rows = db.conn.execute(
            "SELECT id, account_id, display_name FROM bots"
        ).fetchall()
    except Exception:  # noqa: BLE001
        rows = []
    bots = [dict(row) for row in rows]
    lowered = key.lower()
    for field in ("id", "account_id", "display_name"):
        for bot in bots:
            if str(bot.get(field) or "").strip().lower() == lowered:
                return str(bot["id"]), bot
    return None, None


def _actor_scene_ids(actor: Mapping[str, Any] | None) -> set[str]:
    if not isinstance(actor, Mapping):
        return set()
    ids: set[str] = set()
    for key in (
        "physicalSceneId",
        "physical_scene_id",
        "virtualSceneId",
        "virtual_scene_id",
    ):
        value = actor.get(key)
        if value is not None and str(value).strip():
            ids.add(str(value).strip())
    if not ids:
        legacy = actor.get("sceneId", actor.get("scene_id"))
        if legacy is not None and str(legacy).strip():
            ids.add(str(legacy).strip())
    return ids


def _bot_related_scenes(
    scenes: Sequence[Mapping[str, Any]],
    actor: Mapping[str, Any] | None,
    bot_id: str,
) -> list[Mapping[str, Any]]:
    related_ids = _actor_scene_ids(actor)
    for scene in scenes:
        for member in scene.get("members") or []:
            if (
                isinstance(member, Mapping)
                and str(member.get("actorType") or "") == "bot"
                and str(member.get("actorId") or "") == bot_id
            ):
                scene_id = scene.get("id")
                if scene_id is not None:
                    related_ids.add(str(scene_id))
                break
    return [
        scene
        for scene in scenes
        if str(scene.get("id") or "") in related_ids
    ]


def _bot_related_place_ids(
    actor: Mapping[str, Any] | None,
    scenes: Sequence[Mapping[str, Any]],
) -> set[str]:
    ids: set[str] = set()
    if isinstance(actor, Mapping):
        for key in (
            "placeId",
            "place_id",
            "destinationPlaceId",
            "destination_place_id",
        ):
            value = actor.get(key)
            if value is not None and str(value).strip():
                ids.add(str(value).strip())
    for scene in scenes:
        for key in ("placeId", "place_id"):
            value = scene.get(key)
            if value is not None and str(value).strip():
                ids.add(str(value).strip())
    return ids


def _filter_snapshot_for_bot(
    snapshot: Mapping[str, Any], bot_id: str, bot_row: Mapping[str, Any] | None
) -> dict[str, Any]:
    filtered = dict(snapshot)
    actors: list[dict[str, Any]] = []
    selected_actor: Mapping[str, Any] | None = None
    for actor in snapshot.get("actors", []) or []:
        if not isinstance(actor, Mapping):
            continue
        if (
            str(actor.get("actorType") or "") == "bot"
            and str(actor.get("actorId") or "") == bot_id
        ):
            item = dict(actor)
            if bot_row is not None and bot_row.get("account_id"):
                item.setdefault("accountId", str(bot_row["account_id"]))
            actors.append(item)
            if selected_actor is None:
                selected_actor = item
    filtered["actors"] = actors
    scenes = [
        scene
        for scene in (snapshot.get("scenes") or [])
        if isinstance(scene, Mapping)
    ]
    related_scenes = _bot_related_scenes(
        scenes, selected_actor, bot_id
    )
    filtered["scenes"] = related_scenes
    places = [
        place
        for place in (snapshot.get("places") or [])
        if isinstance(place, Mapping)
    ]
    related_place_ids = _bot_related_place_ids(
        selected_actor, related_scenes
    )
    filtered["places"] = [
        place
        for place in places
        if str(place.get("id") or "") in related_place_ids
    ]
    if isinstance(snapshot.get("worldChats"), list):
        filtered["worldChats"] = [
            chat
            for chat in snapshot.get("worldChats") or []
            if isinstance(chat, Mapping)
            and str(
                chat.get("worldPlaceId")
                or chat.get("world_place_id")
                or ""
            ) in related_place_ids
        ]
    if isinstance(snapshot.get("worldEvents"), list):
        filtered["worldEvents"] = [
            event
            for event in snapshot.get("worldEvents") or []
            if isinstance(event, Mapping)
            and str(event.get("placeId") or event.get("place_id") or "")
            in related_place_ids
        ]
    return filtered


def _find_bot_record(
    db: Any, bot_id: str
) -> dict[str, Any] | None:
    try:
        row = db.conn.execute(
            "SELECT id, account_id, display_name FROM bots WHERE id = ?",
            (bot_id,),
        ).fetchone()
    except Exception:  # noqa: BLE001
        return None
    return dict(row) if row is not None else None


def _print_table(
    snapshot: Mapping[str, Any],
    *,
    lang: str,
    out: Callable[[str], Any],
    bot_filter: str | None = None,
    bot_id: str | None = None,
    account_map: Mapping[str, str] | None = None,
    tz_name: str = "",
) -> None:
    tr = lambda key, **kw: _translate(lang, key, **kw)
    now_ms = int(snapshot.get("nowMs") or 0)
    out(tr("world.title"))
    out(
        f"  {tr('world.labels.time')}: "
        f"{_format_timestamp(now_ms, tz_name)}"
    )
    out(
        f"  {tr('world.labels.places_version')} (placesVersion): "
        f"{snapshot.get('placesVersion', 0)}"
    )
    out("")

    def mode_label(mode: Any) -> str:
        key = f"world.mode.{mode or 'physical'}"
        translated = tr(key)
        return translated if translated != key else str(mode or "physical")

    scenarios = [
        scene
        for scene in (snapshot.get("scenes") or [])
        if isinstance(scene, Mapping)
    ]
    if bot_filter and bot_id:
        selected_actor: Mapping[str, Any] | None = None
        for actor in snapshot.get("actors") or []:
            if (
                isinstance(actor, Mapping)
                and str(actor.get("actorType") or "") == "bot"
                and str(actor.get("actorId") or "") == bot_id
            ):
                selected_actor = actor
                break
        scenarios = _bot_related_scenes(
            scenarios, selected_actor, bot_id
        )
    out(tr("world.sections.scenes"))
    if not scenarios:
        out(f"  {tr('world.empty_scenes')}")
    for scene in scenarios:
        members = [
            member
            for member in (scene.get("members") or [])
            if isinstance(member, Mapping)
        ]
        member_names = ", ".join(
            str(
                member.get("displayName")
                or member.get("actorId")
                or member.get("actor_id")
                or "?"
            )
            for member in members
        ) or tr("world.none")
        expires_at = scene.get("expiresAt", scene.get("expires_at"))
        try:
            remaining = (
                int(expires_at) - now_ms
                if expires_at is not None
                else None
            )
        except (TypeError, ValueError):
            remaining = None
        out(
            f"  - [{mode_label(scene.get('mode'))}] "
            f"{scene.get('location') or tr('world.unknown')}｜"
            f"{scene.get('activity') or tr('world.unknown')} | "
            f"{tr('world.labels.members')}: {member_names} | "
            f"{tr('world.labels.expires')}: "
            f"{_format_duration(remaining, lang)}"
        )
        out(
            f"      id={scene.get('id')} | "
            f"{tr('world.labels.status')}: {scene.get('status') or '-'} | "
            f"version={scene.get('version')}"
        )
    out("")

    places = [
        place
        for place in (snapshot.get("places") or [])
        if isinstance(place, Mapping)
    ]
    if bot_filter and bot_id:
        selected_actor_for_places: Mapping[str, Any] | None = None
        for actor in snapshot.get("actors") or []:
            if (
                isinstance(actor, Mapping)
                and str(actor.get("actorType") or "") == "bot"
                and str(actor.get("actorId") or "") == bot_id
            ):
                selected_actor_for_places = actor
                break
        related_place_ids = _bot_related_place_ids(
            selected_actor_for_places, scenarios
        )
        places = [
            place
            for place in places
            if str(place.get("id") or "") in related_place_ids
        ]
    out(tr("world.sections.places"))
    if not places:
        out(f"  {tr('world.empty_places')}")
    for place in places:
        place_name = str(
            place.get("displayName")
            or place.get("display_name")
            or place.get("normalizedName")
            or place.get("normalized_name")
            or place.get("id")
            or "?"
        )
        visibility = str(place.get("visibility") or "open")
        owner = (
            place.get("ownerActorKey")
            or place.get("owner_actor_key")
            or tr("world.none")
        )
        scope = str(place.get("scope") or "local")
        raw_aliases = place.get("aliases")
        aliases = (
            ", ".join(str(item) for item in raw_aliases)
            if isinstance(raw_aliases, list) and raw_aliases
            else tr("world.none")
        )
        out(
            f"  - {place_name} | "
            f"{tr('world.labels.place')} id={place.get('id') or '-'} | "
            f"{tr('world.labels.scope')} (scope): {scope} | "
            f"{tr('world.labels.aliases')} (aliases): {aliases} | "
            f"{tr('world.labels.visibility')} (visibility): {visibility} | "
            f"{tr('world.labels.owner')} (ownerActorKey): {owner}"
        )
    out("")

    actors = [
        actor
        for actor in (snapshot.get("actors") or [])
        if isinstance(actor, Mapping)
    ]
    if bot_filter and bot_id:
        actors = [
            actor
            for actor in actors
            if str(actor.get("actorType") or "") == "bot"
            and str(actor.get("actorId") or "") == bot_id
        ]
    out(tr("world.sections.actors"))
    if not actors:
        out(f"  {tr('world.empty_actors')}")
    for actor in actors:
        actor_type = str(actor.get("actorType") or "")
        actor_id = str(actor.get("actorId") or "")
        display_name = str(
            actor.get("displayName") or actor_id or "?"
        )
        account = str(actor.get("accountId") or "")
        if not account and account_map:
            account = str(account_map.get(actor_id) or "")
        identity = f"{actor_type}:{actor_id}"
        if account:
            identity += f" ({tr('world.account')}: {account})"
        scene_id = actor.get("sceneId", actor.get("scene_id"))
        expires_at = actor.get("expiresAt", actor.get("expires_at"))
        try:
            remaining = (
                int(expires_at) - now_ms
                if expires_at is not None
                else None
            )
        except (TypeError, ValueError):
            remaining = None
        physical_scene_id = actor.get(
            "physicalSceneId", actor.get("physical_scene_id")
        )
        virtual_scene_id = actor.get(
            "virtualSceneId", actor.get("virtual_scene_id")
        )
        transient_location = actor.get(
            "transientLocation", actor.get("transient_location")
        )
        transient_activity = actor.get(
            "transientActivity", actor.get("transient_activity")
        )
        transient_expires_at = actor.get(
            "transientExpiresAt", actor.get("transient_expires_at")
        )
        out(
            f"  - {display_name} [{identity}] | "
            f"{tr('world.labels.location')}: "
            f"{actor.get('personalLocation') or actor.get('personal_location') or tr('world.unknown')}｜"
            f"{tr('world.labels.activity')}: "
            f"{actor.get('personalActivity') or actor.get('personal_activity') or tr('world.unknown')} | "
            f"{tr('world.labels.tier')}: {actor.get('tier') or 'unknown'} | "
            f"{tr('world.labels.confidence')}: {actor.get('confidence') or 'unknown'} | "
            f"{tr('world.labels.scene')}: {scene_id or tr('world.none')} | "
            f"{tr('world.labels.expires')}: {_format_duration(remaining, lang)}"
        )
        out(
            f"      {tr('world.labels.physical_scene')} (physicalSceneId): "
            f"{physical_scene_id or tr('world.none')} | "
            f"{tr('world.labels.virtual_scene')} (virtualSceneId): "
            f"{virtual_scene_id or tr('world.none')}"
        )
        place_id = actor.get("placeId", actor.get("place_id"))
        movement_state = (
            actor.get("movementState", actor.get("movement_state"))
            or "present"
        )
        destination_location = actor.get(
            "destinationLocation", actor.get("destination_location")
        )
        out(
            f"      {tr('world.labels.place')} (placeId): "
            f"{place_id or tr('world.none')} | "
            f"{tr('world.labels.movement_state')} (movementState): "
            f"{movement_state} | "
            f"{tr('world.labels.destination_location')} (destinationLocation): "
            f"{destination_location or tr('world.none')}"
        )
        transient_present = bool(
            transient_location
            or transient_activity
            or transient_expires_at is not None
            or str(actor.get("tier") or "").lower() == "transient"
        )
        if transient_present:
            try:
                transient_remaining = (
                    int(transient_expires_at) - now_ms
                    if transient_expires_at is not None
                    else None
                )
            except (TypeError, ValueError):
                transient_remaining = None
            out(
                f"      {tr('world.labels.transient')}: "
                f"{tr('world.labels.transient_location')} (transientLocation): "
                f"{transient_location or tr('world.unknown')}｜"
                f"{tr('world.labels.transient_activity')} (transientActivity): "
                f"{transient_activity or tr('world.unknown')} | "
                f"{tr('world.labels.transient_expires')} (transientExpiresAt): "
                f"{_format_duration(transient_remaining, lang)}"
            )
        slots = actor.get("routineSlots")
        slot_texts: list[str] = []
        if isinstance(slots, list):
            for slot in slots:
                if not isinstance(slot, Mapping):
                    continue
                slot_texts.append(
                    f"{slot.get('start')}-{slot.get('end')} "
                    f"{slot.get('location')}｜{slot.get('activity')}"
                )
        out(
            f"      {tr('world.labels.home_location')}: "
            f"{actor.get('homeLocation') or actor.get('home_location') or tr('world.none')}｜"
            f"{tr('world.labels.home_activity')}: "
            f"{actor.get('homeActivity') or actor.get('home_activity') or tr('world.none')}"
        )
        out(
            f"      {tr('world.labels.routine')}: "
            f"{' ; '.join(slot_texts) if slot_texts else tr('world.none')}"
        )
        note = actor.get("lastTransitionNote") or actor.get(
            "last_transition_note"
        )
        if note:
            out(
                f"      {tr('world.labels.transition')}: {note}"
            )
    out("")

    world_chats = [
        chat
        for chat in (snapshot.get("worldChats") or [])
        if isinstance(chat, Mapping)
    ]
    out(tr("world.sections.world_chats"))
    if not world_chats:
        out(f"  {tr('world.empty_world_chats')}")
    for chat in world_chats:
        chat_members = [
            member
            for member in (chat.get("members") or [])
            if isinstance(member, Mapping)
        ]
        member_text = ", ".join(
            str(
                member.get("displayName")
                or member.get("actorId")
                or "?"
            )
            for member in chat_members
        ) or tr("world.none")
        created_at = chat.get("createdAt", chat.get("created_at"))
        out(
            f"  - {chat.get('title') or tr('world.unknown')} | "
            f"id={chat.get('id') or '-'} | "
            f"{tr('world.labels.place')} (worldPlaceId): "
            f"{chat.get('worldPlaceId') or chat.get('world_place_id') or tr('world.none')} | "
            f"{tr('world.labels.members')}: {member_text} | "
            f"{tr('world.labels.time')}: "
            f"{_format_timestamp(created_at, tz_name)}"
        )
    out("")

    world_events = [
        event
        for event in (snapshot.get("worldEvents") or [])
        if isinstance(event, Mapping)
    ]
    out(tr("world.sections.world_events"))
    if not world_events:
        out(f"  {tr('world.empty_world_events')}")
    for event in world_events:
        kind_raw = str(event.get("kind") or "ongoing")
        kind_key = f"world.kind.{kind_raw}"
        kind_label = tr(kind_key)
        if kind_label == kind_key:
            kind_label = kind_raw
        target_names = ", ".join(
            str(
                target.get("displayName")
                or target.get("actorId")
                or "?"
            )
            for target in (event.get("targets") or [])
            if isinstance(target, Mapping)
        ) or tr("world.none")
        expires_at = event.get("expiresAt", event.get("expires_at"))
        try:
            remaining = (
                int(expires_at) - now_ms
                if expires_at is not None
                else None
            )
        except (TypeError, ValueError):
            remaining = None
        out(
            f"  - {event.get('id') or '-'} | "
            f"{tr('world.labels.kind')}: {kind_label} | "
            f"{tr('world.labels.actor')}: "
            f"{event.get('actorName') or event.get('actorId') or '?'} | "
            f"{tr('world.labels.targets')}: {target_names} | "
            f"{tr('world.labels.place')}: "
            f"{event.get('placeId') or event.get('place_id') or tr('world.none')} | "
            f"{tr('world.labels.description')}: "
            f"{event.get('description') or ''} | "
            f"{tr('world.labels.expires')}: "
            f"{_format_duration(remaining, lang)}"
        )
    out("")

    proposals = [
        proposal
        for proposal in (snapshot.get("proposals") or [])
        if isinstance(proposal, Mapping)
    ]
    out(tr("world.sections.proposals"))
    if not proposals:
        out(f"  {tr('world.empty_proposals')}")
    for proposal in proposals:
        expires_at = proposal.get(
            "expiresAt", proposal.get("expires_at")
        )
        try:
            remaining = (
                int(expires_at) - now_ms
                if expires_at is not None
                else None
            )
        except (TypeError, ValueError):
            remaining = None
        proposer = (
            proposal.get("proposerName")
            or proposal.get("proposer_name")
            or proposal.get("proposerId")
            or proposal.get("proposer_id")
            or "?"
        )
        targets = proposal.get("targets")
        target_text = (
            ", ".join(str(item) for item in targets)
            if isinstance(targets, list) and targets
            else tr("world.none")
        )
        out(
            f"  - {proposal.get('id')} "
            f"[{proposal.get('status') or 'proposed'}] "
            f"[{mode_label(proposal.get('mode'))}] "
            f"{proposal.get('location') or tr('world.unknown')}｜"
            f"{proposal.get('activity') or tr('world.unknown')} | "
            f"{tr('world.labels.proposer')}: {proposer} | "
            f"{tr('world.labels.join_policy')}: "
            f"{proposal.get('joinPolicy') or proposal.get('join_policy') or '-'} | "
            f"{tr('world.labels.expires')}: {_format_duration(remaining, lang)}"
        )
        out(
            f"      {tr('world.labels.targets')}: {target_text} | "
            f"ttl={proposal.get('ttlMinutes', proposal.get('ttl_minutes', '-'))}m | "
            f"scene={proposal.get('committedSceneId') or tr('world.none')}"
        )
    out("")

    transitions = [
        transition
        for transition in (snapshot.get("recentTransitions") or [])
        if isinstance(transition, Mapping)
    ]
    out(tr("world.sections.transitions"))
    if not transitions:
        out(f"  {tr('world.empty_transitions')}")
    for transition in transitions:
        out(
            f"  - {_format_timestamp(transition.get('ts'), tz_name)} | "
            f"{transition.get('actorType')}:{transition.get('actorId')} | "
            f"{transition.get('eventKind')} | "
            f"{transition.get('summary') or ''}"
        )
    out("")


def world_help(lang: str = "zh-CN") -> str:
    return _translate(lang, "world.help")


def _read_persisted_world_enabled(db_path: Path) -> bool | None:
    """Read persisted ``world_state_enabled`` from SQLite (read-only)."""

    if not db_path.is_file():
        return None
    try:
        import sqlite3

        conn = sqlite3.connect(
            f"file:{db_path}?mode=ro", uri=True, timeout=2.0
        )
    except Exception:  # noqa: BLE001 - missing/unreadable DB falls back
        return None
    try:
        try:
            row = conn.execute(
                "SELECT value FROM app_settings WHERE key = ?",
                ("world_state_enabled",),
            ).fetchone()
        except Exception:  # noqa: BLE001 - old DB without app_settings
            return None
    finally:
        conn.close()
    if row is None:
        return None
    raw = str(row[0] if row[0] is not None else "").strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    return None


def run_world_command(
    home: Path | str | None = None,
    args: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    print_fn: Callable[[str], Any] | None = None,
    language: str | None = None,
    now_ms: int | None = None,
) -> int:
    """Run ``catchat world inspect`` against the local authoritative DB."""

    raw_args = [str(item) for item in (args or [])]
    explicit_home = extract_home_argument(raw_args)
    home_path = cli_utils.resolve_home(explicit_home or home)
    merged_env = cli_utils.home_env(home_path, env)
    lang = resolve_cli_language(env=merged_env, explicit=language)
    out = (lambda text="": print_fn(str(text))) if print_fn else print

    if not raw_args or raw_args[0] in {"-h", "--help", "help"}:
        out(world_help(lang))
        return 0
    subcommand = raw_args[0]
    if subcommand != "inspect":
        out(world_help(lang))
        print(
            _translate(lang, "world.unknown_command", command=subcommand),
            file=sys.stderr,
        )
        return 1

    as_json = False
    bot_query: str | None = None
    inspect_home = explicit_home
    index = 1
    while index < len(raw_args):
        arg = raw_args[index]
        if arg in {"-h", "--help"}:
            out(world_help(lang))
            return 0
        if arg == "--json":
            as_json = True
            index += 1
            continue
        if arg in {"--bot", "-b"}:
            if index + 1 >= len(raw_args):
                out(_translate(lang, "world.missing_bot_value"))
                return 1
            bot_query = raw_args[index + 1].strip()
            index += 2
            continue
        if arg.startswith("--bot="):
            bot_query = arg.split("=", 1)[1].strip()
            index += 1
            continue
        if arg == "--home":
            if index + 1 >= len(raw_args):
                out(_translate(lang, "world.missing_home_value"))
                return 1
            raw_home = raw_args[index + 1].strip()
            inspect_home = (
                Path(raw_home).expanduser().resolve() if raw_home else None
            )
            index += 2
            continue
        if arg.startswith("--home="):
            raw_home = arg.split("=", 1)[1].strip()
            inspect_home = (
                Path(raw_home).expanduser().resolve() if raw_home else None
            )
            index += 1
            continue
        if (
            arg in {"--lang", "--language"}
            and index + 1 < len(raw_args)
        ):
            lang = resolve_cli_language(
                env=merged_env, explicit=raw_args[index + 1]
            )
            index += 2
            continue
        if arg.startswith("--lang="):
            lang = resolve_cli_language(
                env=merged_env, explicit=arg.split("=", 1)[1]
            )
            index += 1
            continue
        out(_translate(lang, "world.unknown_option", option=arg))
        return 1

    if inspect_home is not None:
        home_path = cli_utils.resolve_home(inspect_home)
        merged_env = cli_utils.home_env(home_path, env)
        lang = resolve_cli_language(env=merged_env, explicit=language)
        out = (lambda text="": print_fn(str(text))) if print_fn else print

    default_data_dir = home_path / "data"
    resolved_data_dir = cli_utils.resolve_data_dir(home_path, env)
    if (default_data_dir / "chat.sqlite").is_file():
        data_dir = default_data_dir
    else:
        data_dir = resolved_data_dir
    db_path = data_dir / "chat.sqlite"
    persisted_enabled = _read_persisted_world_enabled(db_path)
    if persisted_enabled is not None:
        enabled = persisted_enabled
    else:
        enabled = cli_utils.env_bool(
            cli_utils.env_first(
                merged_env,
                "CATCHAT_WORLD_STATE_ENABLED",
                "CLAWCHAT_WORLD_STATE_ENABLED",
                "",
            ),
            False,
        )
    if not enabled:
        out(_translate(lang, "world.disabled"))
        return 1

    if not db_path.is_file():
        default_db_path = default_data_dir / "chat.sqlite"
        shown_path = str(default_db_path)
        if db_path != default_db_path:
            shown_path = f"{default_db_path}（CATCHAT_DATA_DIR={db_path}）"
        out(_translate(lang, "world.db_missing", path=shown_path))
        return 1

    from chat_server.db import ChatDatabase
    from chat_server.world_state import WorldStateArbitrator

    db: Any = None
    try:
        server_config = cli_utils.server_config_from_home(
            home_path, env=env, data_dir=data_dir
        )
        server_config.world_state_enabled = True
        db = ChatDatabase(server_config)
        world = WorldStateArbitrator(
            db,
            server_config,
            clock=(lambda: int(now_ms)) if now_ms is not None else None,
        )
        snapshot = world.inspect_world(
            int(now_ms) if now_ms is not None else None
        )
        filtered_bot_id: str | None = None
        filtered_bot_row: dict[str, Any] | None = None
        if bot_query:
            filtered_bot_id, filtered_bot_row = _resolve_bot_id(
                db, bot_query
            )
            if not filtered_bot_id:
                lowered_query = str(bot_query).strip().lower()
                for actor in snapshot.get("actors", []) or []:
                    if (
                        isinstance(actor, Mapping)
                        and str(actor.get("actorType") or "")
                        == "bot"
                        and str(actor.get("displayName") or "")
                        .strip()
                        .lower()
                        == lowered_query
                    ):
                        filtered_bot_id = str(
                            actor.get("actorId") or ""
                        )
                        break
            if not filtered_bot_id:
                out(
                    _translate(
                        lang, "world.bot_not_found", query=bot_query
                    )
                )
                return 1
        account_map: dict[str, str] = {}
        try:
            for row in db.conn.execute(
                "SELECT id, account_id FROM bots"
            ).fetchall():
                account_map[str(row["id"])] = str(row["account_id"])
        except Exception:  # noqa: BLE001
            account_map = {}

        if as_json:
            output_snapshot: dict[str, Any]
            if filtered_bot_id:
                output_snapshot = _filter_snapshot_for_bot(
                    snapshot, filtered_bot_id, filtered_bot_row
                )
            else:
                output_snapshot = snapshot
            out(
                json.dumps(
                    output_snapshot, ensure_ascii=False, indent=2
                )
            )
            return 0

        tz_name = str(
            cli_utils.env_first(
                merged_env,
                "CATCHAT_TIMEZONE",
                "CLAWCHAT_TIMEZONE",
                "",
            )
        ).strip()
        _print_table(
            snapshot,
            lang=lang,
            out=out,
            bot_filter=bot_query,
            bot_id=filtered_bot_id,
            account_map=account_map,
            tz_name=tz_name,
        )
        return 0
    except Exception as exc:  # noqa: BLE001 - CLI must fail gracefully
        out(_translate(lang, "world.error", message=str(exc)))
        return 1
    finally:
        if db is not None:
            try:
                db.close()
            except Exception:  # noqa: BLE001, S110
                pass


run_world = run_world_command
world_inspect = run_world_command
run_world_inspect = run_world_command
main = run_world_command


__all__ = [
    "extract_home_argument",
    "main",
    "run_world",
    "run_world_command",
    "run_world_inspect",
    "world_help",
    "world_inspect",
]
