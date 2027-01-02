# ruff: noqa: B008
"""Stage 1 World State internal API and admin inspection routes."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fastapi import APIRouter, Depends, Query, Request

from .auth import verify_bot_token
from .config import ServerConfig
from .db import ChatDatabase
from .deps import (
    get_current_user,
    get_db,
    get_hub,
    require_admin,
)
from .errors import ApiError, unauthorized
from .schemas import (
    WorldEventReportRequest,
    WorldPlaceMergeAliasRequest,
    WorldPlaceResolveRequest,
    WorldPresenceUpdateRequest,
    WorldProposalCreateRequest,
    WorldProposalRespondRequest,
    WorldUserNoteRequest,
    WorldUserPresenceUpdateRequest,
)
from .world_state import WorldStateArbitrator

router = APIRouter()


def _world(request: Request) -> WorldStateArbitrator:
    return request.app.state.world


def _ensure_enabled(request: Request) -> ServerConfig:
    config: ServerConfig = request.app.state.config
    if not config.world_state_enabled:
        raise ApiError(
            "WORLD_STATE_DISABLED",
            "世界状态功能未开启",
            404,
        )
    return config


def _authenticate_world_bot(request: Request) -> dict[str, Any]:
    """Authenticate Bot caller without checking the world feature switch."""

    db: ChatDatabase = request.app.state.db
    account_id = str(
        request.headers.get("x-bot-account") or ""
    ).strip()
    header = request.headers.get("authorization")
    bearer: str | None = None
    if header:
        parts = header.split(" ", 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            bearer = parts[1].strip() or None
    bot_token_header = str(
        request.headers.get("x-bot-token") or ""
    ).strip() or None
    if account_id:
        bot = db.get_bot_by_account(account_id)
        token = bearer or bot_token_header
        if (
            bot is None
            or not bool(bot.get("enabled"))
            or not token
            or not verify_bot_token(token, bot.get("token_hash", ""))
        ):
            raise unauthorized("Bot 鉴权失败")
        return bot
    token = bot_token_header or bearer
    if token:
        for bot in db.list_bots():
            if not bool(bot.get("enabled")):
                continue
            if verify_bot_token(token, bot.get("token_hash", "")):
                return bot
    raise unauthorized("Bot 鉴权失败")


def get_world_bot(request: Request) -> dict[str, Any]:
    """Authenticate Bot caller; world endpoints 404 when disabled."""

    _ensure_enabled(request)
    return _authenticate_world_bot(request)


def require_world_admin(request: Request) -> dict[str, Any]:
    _ensure_enabled(request)
    return require_admin(request)


async def _dispatch_events(
    hub: Any, events: list[dict[str, Any]] | None
) -> None:
    for event in events or []:
        if not isinstance(event, Mapping):
            continue
        bot_recipients = (
            event.get("botIds") or event.get("recipientBotIds") or []
        )
        if isinstance(bot_recipients, str):
            bot_recipients = [bot_recipients]
        user_recipients = (
            event.get("userIds") or event.get("recipientUserIds") or []
        )
        if isinstance(user_recipients, str):
            user_recipients = [user_recipients]
        payload = {
            key: value
            for key, value in event.items()
            if key
            not in {
                "botIds",
                "recipientBotIds",
                "userIds",
                "recipientUserIds",
            }
        }
        for bot_id in bot_recipients:
            bot_key = str(bot_id or "").strip()
            if bot_key:
                await hub.send_to_bot(bot_key, payload)
        sender = getattr(hub, "send_to_user", None)
        if callable(sender):
            for user_id in user_recipients:
                user_key = str(user_id or "").strip()
                if user_key:
                    await sender(user_key, payload)


@router.get("/internal/world/config")
async def world_config(
    request: Request,
    _bot: dict[str, Any] = Depends(_authenticate_world_bot),
) -> dict[str, Any]:
    config: ServerConfig = request.app.state.config
    return {"worldStateEnabled": bool(config.world_state_enabled)}


@router.get("/internal/world/places")
async def world_places(
    bot: dict[str, Any] = Depends(get_world_bot),
    db: ChatDatabase = Depends(get_db),
    world: WorldStateArbitrator = Depends(_world),
) -> dict[str, Any]:
    del bot
    return await db.write_transaction(world.list_open_places)


@router.post("/internal/world/places/resolve")
async def world_place_resolve(
    payload: WorldPlaceResolveRequest,
    bot: dict[str, Any] = Depends(get_world_bot),
    db: ChatDatabase = Depends(get_db),
    world: WorldStateArbitrator = Depends(_world),
) -> dict[str, Any]:
    return await db.write_transaction(
        world.resolve_place,
        actor_key=f"bot:{bot['id']}",
        raw_location=payload.raw_location,
        decision=payload.decision,
        place_id=payload.place_id,
        canonical_name=payload.canonical_name,
        scope=payload.scope,
        visibility=payload.visibility,
        add_alias=payload.add_alias,
        expected_places_version=payload.expected_places_version,
    )


@router.post("/internal/world/places/merge-alias")
async def world_place_merge_alias(
    payload: WorldPlaceMergeAliasRequest,
    bot: dict[str, Any] = Depends(get_world_bot),
    db: ChatDatabase = Depends(get_db),
    world: WorldStateArbitrator = Depends(_world),
) -> dict[str, Any]:
    return await db.write_transaction(
        world.merge_place_as_alias,
        actor_key=f"bot:{bot['id']}",
        source_place_id=payload.source_place_id,
        target_place_id=payload.target_place_id,
    )


@router.get("/internal/world/view")
async def world_view(
    timezone: str | None = Query(default=None),
    bot: dict[str, Any] = Depends(get_world_bot),
    db: ChatDatabase = Depends(get_db),
    hub: Any = Depends(get_hub),
    world: WorldStateArbitrator = Depends(_world),
) -> dict[str, Any]:
    view, events = await db.write_transaction(
        world.project_view_with_events,
        "bot",
        str(bot["id"]),
        None,
        timezone,
    )
    world.schedule_world_timers()
    await _dispatch_events(hub, events)
    return view


@router.put("/internal/world/me")
async def world_update_me(
    payload: WorldPresenceUpdateRequest,
    bot: dict[str, Any] = Depends(get_world_bot),
    db: ChatDatabase = Depends(get_db),
    hub: Any = Depends(get_hub),
    world: WorldStateArbitrator = Depends(_world),
) -> dict[str, Any]:
    result = await db.write_transaction(
        world.update_actor_presence,
        "bot",
        str(bot["id"]),
        location=payload.location,
        place_id=payload.place_id,
        place_scope=payload.place_scope,
        activity=payload.activity,
        tier=payload.tier,
        ttl_minutes=payload.ttl_minutes,
        leave_scene=payload.leave_scene,
        leave_mode=payload.leave_mode,
        scene_action=payload.scene_action,
        visibility=payload.visibility,
        movement_state=payload.movement_state,
        destination=payload.destination,
        eta_seconds=payload.eta_seconds,
        home_location=payload.home_location,
        home_activity=payload.home_activity,
        routine_slots=payload.routine_slots,
        timezone=payload.timezone,
        if_not_updated_since=payload.if_not_updated_since,
        source=payload.source,
    )
    world.schedule_world_timers()
    if isinstance(result, Mapping):
        await _dispatch_events(
            hub, list(result.get("events") or [])
        )
        response = dict(result)
        response.pop("events", None)
        return response
    return dict(result)


@router.post("/internal/world/proposals")
async def world_create_proposal(
    payload: WorldProposalCreateRequest,
    bot: dict[str, Any] = Depends(get_world_bot),
    db: ChatDatabase = Depends(get_db),
    hub: Any = Depends(get_hub),
    world: WorldStateArbitrator = Depends(_world),
) -> dict[str, Any]:
    result = await db.write_transaction(
        world.create_or_coalesce_proposal,
        str(bot["id"]),
        payload.conversation_id,
        payload.trigger_message_id,
        payload.targets,
        mode=payload.mode,
        location=payload.location,
        place_id=payload.place_id,
        place_scope=payload.place_scope,
        activity=payload.activity,
        ttl_minutes=payload.ttl_minutes,
        join_policy=payload.join_policy,
        proposer_is_user=payload.proposer_is_user,
        timezone=payload.timezone,
    )
    world.schedule_world_timers()
    if isinstance(result, Mapping):
        await _dispatch_events(
            hub, list(result.get("events") or [])
        )
        response = dict(result)
        response.pop("events", None)
        return response
    return dict(result)


@router.post("/internal/world/proposals/{proposal_id}/respond")
async def world_respond_proposal(
    proposal_id: str,
    payload: WorldProposalRespondRequest,
    bot: dict[str, Any] = Depends(get_world_bot),
    db: ChatDatabase = Depends(get_db),
    hub: Any = Depends(get_hub),
    world: WorldStateArbitrator = Depends(_world),
) -> dict[str, Any]:
    result = await db.write_transaction(
        world.respond_to_proposal,
        str(bot["id"]),
        proposal_id,
        payload.decision,
        note=payload.note,
        on_behalf_of_user=payload.on_behalf_of_user,
        user_id=payload.user_id,
        timezone=payload.timezone,
        arrived=payload.arrived,
        eta_seconds=payload.eta_seconds,
    )
    world.schedule_world_timers()
    if isinstance(result, Mapping):
        await _dispatch_events(
            hub, list(result.get("events") or [])
        )
        response = dict(result)
        response.pop("events", None)
        return response
    return dict(result)


@router.post("/internal/world/user-note")
async def world_user_note(
    payload: WorldUserNoteRequest,
    bot: dict[str, Any] = Depends(get_world_bot),
    db: ChatDatabase = Depends(get_db),
    hub: Any = Depends(get_hub),
    world: WorldStateArbitrator = Depends(_world),
) -> dict[str, Any]:
    result = await db.write_transaction(
        world.note_user_presence,
        str(bot["id"]),
        user_id=payload.user_id,
        conversation_id=payload.conversation_id,
        location=payload.location,
        place_id=payload.place_id,
        place_scope=payload.place_scope,
        activity=payload.activity,
        ttl_minutes=payload.ttl_minutes,
        source_message_id=payload.source_message_id,
        source_message_ts=payload.source_message_ts,
        if_not_updated_since=payload.if_not_updated_since,
        source=payload.source,
        presence_action=payload.presence_action,
        destination=payload.destination,
        eta_seconds=payload.eta_seconds,
    )
    world.schedule_world_timers()
    if isinstance(result, Mapping):
        await _dispatch_events(
            hub, list(result.get("events") or [])
        )
        response = dict(result)
        response.pop("events", None)
        return response
    return dict(result)


@router.post("/internal/world/events")
async def world_report_event(
    payload: WorldEventReportRequest,
    bot: dict[str, Any] = Depends(get_world_bot),
    db: ChatDatabase = Depends(get_db),
    hub: Any = Depends(get_hub),
    world: WorldStateArbitrator = Depends(_world),
) -> dict[str, Any]:
    result = await db.write_transaction(
        world.report_world_event,
        str(bot["id"]),
        conversation_id=payload.conversation_id,
        place_id=payload.place_id,
        source_message_id=payload.source_message_id,
        occurred_at=payload.occurred_at,
        description=payload.description,
        target_ids=payload.target_ids,
        kind=payload.kind,
        duration_seconds=payload.duration_seconds,
        end_event_ids=payload.end_event_ids,
        source=payload.source,
    )
    world.schedule_world_timers()
    if isinstance(result, Mapping):
        await _dispatch_events(
            hub, list(result.get("events") or [])
        )
        response = dict(result)
        response.pop("events", None)
        return response
    return dict(result)


@router.post("/internal/world/events/{event_id}/end")
async def world_end_event(
    event_id: str,
    bot: dict[str, Any] = Depends(get_world_bot),
    db: ChatDatabase = Depends(get_db),
    hub: Any = Depends(get_hub),
    world: WorldStateArbitrator = Depends(_world),
) -> dict[str, Any]:
    result = await db.write_transaction(
        world.end_world_event,
        str(bot["id"]),
        event_id,
    )
    world.schedule_world_timers()
    if isinstance(result, Mapping):
        await _dispatch_events(
            hub, list(result.get("events") or [])
        )
        response = dict(result)
        response.pop("events", None)
        return response
    return dict(result)


@router.get("/api/world/me")
async def user_world_me(
    request: Request,
    timezone: str | None = Query(default=None),
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
    hub: Any = Depends(get_hub),
    world: WorldStateArbitrator = Depends(_world),
) -> dict[str, Any]:
    config: ServerConfig = request.app.state.config
    if not config.world_state_enabled:
        return {"enabled": False}
    view, events = await db.write_transaction(
        world.project_user_view_with_events,
        str(user["id"]),
        None,
        timezone,
    )
    world.schedule_world_timers()
    await _dispatch_events(hub, events)
    response = dict(view)
    response.pop("events", None)
    return response


@router.put("/api/world/me")
async def user_world_update_me(
    request: Request,
    payload: WorldUserPresenceUpdateRequest,
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
    hub: Any = Depends(get_hub),
    world: WorldStateArbitrator = Depends(_world),
) -> dict[str, Any]:
    config: ServerConfig = request.app.state.config
    if not config.world_state_enabled:
        raise ApiError(
            "WORLD_STATE_DISABLED",
            "世界状态功能未开启",
            404,
        )
    result = await db.write_transaction(
        world.update_user_presence_api,
        str(user["id"]),
        action=payload.action,
        location=payload.location,
        activity=payload.activity,
        destination=payload.destination,
        eta_seconds=payload.eta_seconds,
        ttl_minutes=payload.ttl_minutes,
        timezone=payload.timezone,
    )
    world.schedule_world_timers()
    if isinstance(result, Mapping):
        await _dispatch_events(
            hub, list(result.get("events") or [])
        )
        response = dict(result)
        response.pop("events", None)
        return response
    return dict(result)


@router.get("/api/admin/world/inspect")
async def admin_world_inspect(
    admin: dict[str, Any] = Depends(require_world_admin),
    db: ChatDatabase = Depends(get_db),
    world: WorldStateArbitrator = Depends(_world),
) -> dict[str, Any]:
    del admin
    result = await db.write_transaction(world.inspect_world)
    world.schedule_world_timers()
    return result
