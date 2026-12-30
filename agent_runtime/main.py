"""Multi-bot runtime manager, local control bus and ``catchat-runtime`` entry."""

from __future__ import annotations

import argparse
import asyncio
import inspect
import os
import signal
from collections.abc import Callable
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .actor import BotActor
from .bot_workspace import BotWorkspace
from .channels.base import (
    CHANNEL_DIRECT,
    CHANNEL_GROUP,
    CLIChannelAdapter,
)
from .channels.catchat_adapter import CatChatAdapter
from .config import RuntimeConfig, load_config, load_dotenv_if_present
from .llm_client import OpenAICompatibleClient
from .runtime_overrides import (
    apply_overrides_to_config,
    build_public_config_view,
    load_runtime_overrides,
    test_llm_connectivity,
    update_bot_runtime_config,
    update_global_runtime_config,
)
from .session_store import SessionFileLock, SessionLockError, SessionStore
from .skill_manager import SkillManager
from .slash_commands import (
    SlashCommandEngine,
    build_slash_commands_catalog,
)


def _error_json(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message, "details": None}},
    )


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


class AgentRuntimeManager:
    """Owns one BotActor per configured bot and the localhost control bus."""

    def __init__(
        self,
        config: RuntimeConfig | str | Path | None = None,
        *,
        llm_factory: Callable[..., Any] | None = None,
        llm_client_factory: Callable[..., Any] | None = None,
        adapter_factory: Callable[..., Any] | None = None,
        read_delay_range: Any = None,
        in_flight_wait_sec: float | None = None,
        feed_read_delay_range: Any = None,
        actor_kwargs: dict[str, Any] | None = None,
        start_control_bus: bool = True,
    ) -> None:
        if config is None:
            runtime_config = load_config()
        elif isinstance(config, (str, Path)):
            runtime_config = load_config(config)
        else:
            runtime_config = config
        self.config = runtime_config
        self.runtime_overrides = load_runtime_overrides(
            self.config.bots_dir
        )
        if self.runtime_overrides:
            apply_overrides_to_config(self.config, self.runtime_overrides)
        self.slash_engine = SlashCommandEngine(self)
        self.llm_factory = llm_factory or llm_client_factory
        self.adapter_factory = adapter_factory
        self.read_delay_range = read_delay_range
        self.in_flight_wait_sec = in_flight_wait_sec
        self.feed_read_delay_range = feed_read_delay_range
        self.actor_kwargs = dict(actor_kwargs or {})
        self.start_control_bus = start_control_bus
        self.actors: dict[str, BotActor] = {}
        self.adapters: dict[str, Any] = {}
        self.cli_adapters: dict[str, CLIChannelAdapter] = {}
        self.locks: dict[str, SessionFileLock] = {}
        self.stores: dict[str, SessionStore] = {}
        self.llm_clients: dict[str, Any] = {}
        self.workspaces: dict[str, BotWorkspace] = {}
        self.skill_managers: dict[str, SkillManager] = {}
        self.reminder_schedulers: dict[str, Any] = {}
        self.job_managers: dict[str, Any] = {}
        self.heartbeat_engines: dict[str, Any] = {}
        self.memory_curators: dict[str, Any] = {}
        self.local_app: FastAPI = self.create_local_app()
        self.app = self.local_app
        self.control_port = int(self.config.control_port)
        self._control_server: uvicorn.Server | None = None
        self._control_task: asyncio.Task[Any] | None = None
        self._started = False

    # ------------------------------------------------------------------
    # Factory helpers
    # ------------------------------------------------------------------
    @staticmethod
    async def _call_factory(factory: Callable[..., Any], *args: Any) -> Any:
        last_error: TypeError | None = None
        result: Any = None
        for count in range(len(args), -1, -1):
            try:
                result = factory(*args[:count])
            except TypeError as exc:
                last_error = exc
                continue
            break
        else:
            if last_error is not None:
                raise last_error
            raise TypeError("factory invocation failed")
        return await _maybe_await(result)

    # ------------------------------------------------------------------
    # Start / stop
    # ------------------------------------------------------------------
    async def start(self) -> AgentRuntimeManager:
        if self._started:
            return self
        try:
            raw_overrides = load_runtime_overrides(self.config.bots_dir)
            if raw_overrides:
                apply_overrides_to_config(self.config, raw_overrides)
                self.runtime_overrides = raw_overrides
            for bot in self.config.bots:
                workspace = BotWorkspace.from_bot_config(
                    self.config.bots_dir, bot
                )
                lock = SessionFileLock(workspace.session_lock_path)
                try:
                    lock.acquire()
                except SessionLockError as exc:
                    raise SessionLockError(
                        f"Bot '{bot.id}' 正在终端独立运行或已被其他进程占用，"
                        f"无法启动运行时守护进程: {exc}"
                    ) from exc
                self.workspaces[bot.id] = workspace
                self.locks[bot.id] = lock
                store = SessionStore(workspace.root)
                self.stores[bot.id] = store
                skill_manager = SkillManager(
                    workspace,
                    policy=self.config.defaults.skills,
                    store=store,
                )
                self.skill_managers[bot.id] = skill_manager
                resolved_llm = bot.resolved_llm(self.config)
                if self.llm_factory is not None:
                    llm_client = await self._call_factory(
                        self.llm_factory, bot, resolved_llm
                    )
                else:
                    llm_client = OpenAICompatibleClient(resolved_llm)
                if llm_client is None:
                    llm_client = OpenAICompatibleClient(resolved_llm)
                self.llm_clients[bot.id] = llm_client
                actor_params: dict[str, Any] = {}
                if self.read_delay_range is not None:
                    actor_params["read_delay_range"] = self.read_delay_range
                if self.in_flight_wait_sec is not None:
                    actor_params["in_flight_wait_sec"] = self.in_flight_wait_sec
                if self.feed_read_delay_range is not None:
                    actor_params["feed_read_delay_range"] = (
                        self.feed_read_delay_range
                    )
                actor_params.setdefault("runtime_config", self.config)
                actor_params.setdefault(
                    "web_config", self.config.defaults.web
                )
                actor_params.setdefault(
                    "enable_web",
                    bool(getattr(bot, "enable_web", True)),
                )
                actor_params.update(self.actor_kwargs)
                actor = BotActor(
                    bot_config=bot,
                    workspace=workspace,
                    store=store,
                    skill_manager=skill_manager,
                    llm_client=llm_client,
                    adapters={},
                    **actor_params,
                )
                self.actors[bot.id] = actor
                for attr, registry in (
                    ("reminder_scheduler", self.reminder_schedulers),
                    ("job_manager", self.job_managers),
                    ("heartbeat_engine", self.heartbeat_engines),
                    ("memory_curator", self.memory_curators),
                ):
                    engine = getattr(actor, attr, None)
                    if engine is not None:
                        registry[bot.id] = engine
                cli_adapter = CLIChannelAdapter()
                self.cli_adapters[bot.id] = cli_adapter
                if self.adapter_factory is not None:
                    adapter = await self._call_factory(
                        self.adapter_factory, bot, actor, self.config
                    )
                else:
                    adapter = CatChatAdapter(
                        bot_config=bot,
                        chat_server_url=self.config.chat_server_url,
                        actor=actor,
                    )
                binder = getattr(adapter, "bind_actor", None)
                if callable(binder):
                    binder(actor)
                self.adapters[bot.id] = adapter
                actor.adapters.update(
                    {
                        "cli": cli_adapter,
                        CHANNEL_DIRECT: adapter,
                        CHANNEL_GROUP: adapter,
                        "catchat_direct": adapter,
                        "catchat_group": adapter,
                        "catchat": adapter,
                        "clawchat_dm": adapter,
                        "clawchat_direct": adapter,
                        "clawchat_group": adapter,
                        "clawchat": adapter,
                        "feed": adapter,
                    }
                )
                await actor.start()
            if self.start_control_bus:
                await self._start_control_bus()
            self._started = True
            return self
        except Exception:
            await self.stop()
            raise

    async def _start_control_bus(self) -> None:
        cfg = uvicorn.Config(
            self.local_app,
            host=str(self.config.control_host or "127.0.0.1"),
            port=int(self.config.control_port),
            log_level="warning",
            access_log=False,
            lifespan="off",
        )
        server = uvicorn.Server(cfg)
        task = asyncio.create_task(server.serve(), name="catchat-local-bus")
        self._control_server = server
        self._control_task = task
        deadline = asyncio.get_running_loop().time() + 5.0
        while not server.started:
            if task.done():
                await task
                break
            if asyncio.get_running_loop().time() >= deadline:
                break
            await asyncio.sleep(0.02)
        if server.started and server.servers:
            try:
                sockets = server.servers[0].sockets
                if sockets:
                    self.control_port = int(sockets[0].getsockname()[1])
                    self.config.control_port = self.control_port
            except Exception:  # noqa: BLE001, S110
                pass

    async def stop(self) -> None:
        server = self._control_server
        task = self._control_task
        self._control_server = None
        self._control_task = None
        if server is not None:
            server.should_exit = True
            if task is not None:
                try:
                    await asyncio.wait_for(asyncio.shield(task), timeout=5.0)
                except Exception:  # noqa: BLE001
                    if not task.done():
                        task.cancel()
                        try:
                            await task
                        except (asyncio.CancelledError, Exception):  # noqa: BLE001, S110
                            pass
        for actor in list(self.actors.values()):
            try:
                await actor.stop()
            except Exception:  # noqa: BLE001, S110
                pass
        for llm in list(self.llm_clients.values()):
            closer = getattr(llm, "aclose", None)
            if callable(closer):
                try:
                    await _maybe_await(closer())
                except Exception:  # noqa: BLE001, S110
                    pass
        for store in list(self.stores.values()):
            try:
                store.close()
            except Exception:  # noqa: BLE001, S110
                pass
        for lock in list(self.locks.values()):
            try:
                lock.release()
            except Exception:  # noqa: BLE001, S110
                pass
        self._started = False

    # ------------------------------------------------------------------
    # Local control bus app
    # ------------------------------------------------------------------
    def create_local_app(self) -> FastAPI:
        app = FastAPI(
            title="CatChat Agent Runtime Local Bus",
            version="2.2.0",
        )

        @app.get("/local/health")
        async def health() -> dict[str, Any]:
            return {
                "ok": True,
                "pid": os.getpid(),
                "bots": sorted(self.actors.keys())
                or [bot.id for bot in self.config.bots],
            }

        @app.get("/local/bots")
        async def list_bots() -> dict[str, Any]:
            bots: list[dict[str, Any]] = []
            for bot_id, actor in self.actors.items():
                status = actor.get_status()
                bots.append(
                    {
                        "id": bot_id,
                        "displayName": actor.display_name,
                        "epochId": status.get("epochId", 0),
                        "lastSeq": status.get("lastProcessedSeq", 0),
                        "cacheHitRate": status.get("cacheHitRate", 0.0),
                    }
                )
            return {"bots": bots}

        @app.get("/local/bots/{bot_id}/status")
        async def bot_status(bot_id: str) -> Any:
            actor = self.actors.get(bot_id)
            if actor is None:
                return _error_json(
                    404, "NOT_FOUND", f"bot not found or not running: {bot_id}"
                )
            return actor.get_status()

        @app.post("/local/bots/{bot_id}/turn")
        async def bot_turn(bot_id: str, request: Request) -> Any:
            actor = self.actors.get(bot_id)
            if actor is None:
                return _error_json(
                    404, "NOT_FOUND", f"bot not found or not running: {bot_id}"
                )
            try:
                payload = await request.json()
            except Exception:  # noqa: BLE001
                return _error_json(400, "VALIDATION_ERROR", "invalid JSON body")
            if not isinstance(payload, dict):
                return _error_json(400, "VALIDATION_ERROR", "body must be an object")
            text = payload.get("text")
            if not isinstance(text, str) or not text.strip():
                return _error_json(
                    400, "VALIDATION_ERROR", "text must be a non-empty string"
                )
            sender_name = str(
                payload.get("senderName")
                or payload.get("sender_name")
                or "owner"
            )
            return await actor.run_cli_turn(text, sender_name)

        @app.post("/local/bots/{bot_id}/command")
        async def bot_command(bot_id: str, request: Request) -> Any:
            actor = self.actors.get(bot_id)
            if actor is None:
                return _error_json(
                    404, "NOT_FOUND", f"bot not found or not running: {bot_id}"
                )
            try:
                payload = await request.json()
            except Exception:  # noqa: BLE001
                return _error_json(400, "VALIDATION_ERROR", "invalid JSON body")
            if not isinstance(payload, dict):
                return _error_json(400, "VALIDATION_ERROR", "body must be an object")
            command = str(payload.get("command") or "")
            args = payload.get("args")
            if not isinstance(args, dict):
                args = {}
            result = await actor.execute_command(command, args)
            return {
                "ok": bool(result.get("ok", True)),
                "result": result,
            }

        def _find_actor(bot_key: str) -> tuple[str, Any] | tuple[None, None]:
            if bot_key in self.actors:
                return bot_key, self.actors[bot_key]
            for registered_id, actor in self.actors.items():
                cfg = getattr(actor, "bot_config", None)
                if cfg is not None and (
                    str(getattr(cfg, "id", "")) == bot_key
                    or str(getattr(cfg, "account_id", "")) == bot_key
                ):
                    return registered_id, actor
            return None, None

        async def _read_object(request: Request) -> tuple[dict[str, Any] | None, Any]:
            try:
                payload = await request.json()
            except Exception:  # noqa: BLE001
                return None, _error_json(
                    400, "VALIDATION_ERROR", "invalid JSON body"
                )
            if not isinstance(payload, dict):
                return None, _error_json(
                    400, "VALIDATION_ERROR", "body must be an object"
                )
            return payload, None

        @app.get("/local/bots/{bot_id}/slash-commands")
        async def bot_slash_commands(
            bot_id: str, request: Request
        ) -> Any:
            _registered_id, actor = _find_actor(bot_id)
            if actor is None:
                return _error_json(
                    404,
                    "NOT_FOUND",
                    f"bot not found or not running: {bot_id}",
                )
            raw_admin = str(
                request.query_params.get(
                    "isAdmin",
                    request.query_params.get("is_admin", "false"),
                )
                or ""
            ).strip().lower()
            is_admin = raw_admin in {"1", "true", "yes", "on"}
            commands = build_slash_commands_catalog(
                actor, is_admin=is_admin
            )
            bot_config = getattr(actor, "bot_config", None)
            account = str(
                getattr(bot_config, "account_id", "")
                or getattr(actor, "bot_id", "")
                or _registered_id
                or bot_id
            )
            display = str(
                getattr(actor, "display_name", None)
                or getattr(bot_config, "display_name", None)
                or account
            )
            return {
                "botId": account,
                "botDisplayName": display,
                "fallback": False,
                "commands": commands,
            }

        @app.post("/local/bots/{bot_id}/curate")
        async def bot_curate(bot_id: str, request: Request) -> Any:
            _registered_id, actor = _find_actor(bot_id)
            if actor is None:
                return _error_json(
                    404,
                    "NOT_FOUND",
                    f"bot not found or not running: {bot_id}",
                )
            raw_body = await request.body()
            payload: dict[str, Any] = {}
            if raw_body.strip():
                try:
                    parsed = await request.json()
                except Exception:  # noqa: BLE001
                    return _error_json(
                        400, "VALIDATION_ERROR", "invalid JSON body"
                    )
                if not isinstance(parsed, dict):
                    return _error_json(
                        400, "VALIDATION_ERROR", "body must be an object"
                    )
                payload = parsed
            curator = getattr(actor, "memory_curator", None)
            if curator is None:
                from .memory_curator import MemoryCurator

                curator = MemoryCurator(actor=actor)
            try:
                return await curator.curate_date(
                    date=payload.get("date"),
                    force=bool(payload.get("force", False)),
                )
            except (ValueError, TypeError) as exc:
                return _error_json(
                    400, "VALIDATION_ERROR", str(exc)
                )

        @app.post("/local/bots/{bot_id}/slash")
        async def bot_slash(bot_id: str, request: Request) -> Any:
            _registered_id, actor = _find_actor(bot_id)
            if actor is None:
                return _error_json(
                    404, "NOT_FOUND", f"bot not found or not running: {bot_id}"
                )
            payload, error = await _read_object(request)
            if error is not None:
                return error
            assert payload is not None
            if "conversationId" in payload and "convId" not in payload:
                payload = {
                    **payload,
                    "convId": payload.get("conversationId"),
                }
            command = payload.get("command")
            if not isinstance(command, str):
                command = "" if command is None else str(command)
            payload = {**payload, "command": command}
            return await self.slash_engine.execute(
                bot_id, payload, actor=actor
            )

        @app.get("/local/config")
        async def get_local_config() -> dict[str, Any]:
            return build_public_config_view(self.config, self.actors)

        @app.put("/local/config/global")
        async def put_local_config_global(request: Request) -> Any:
            payload, error = await _read_object(request)
            if error is not None:
                return error
            assert payload is not None
            try:
                return await update_global_runtime_config(self, payload)
            except (ValueError, TypeError) as exc:
                return _error_json(400, "VALIDATION_ERROR", str(exc))

        @app.put("/local/config/bots/{bot_id}")
        async def put_local_config_bot(bot_id: str, request: Request) -> Any:
            existing = None
            for candidate in self.config.bots:
                if (
                    str(candidate.id) == bot_id
                    or str(candidate.account_id) == bot_id
                ):
                    existing = candidate
                    break
            if existing is None:
                _registered_id, actor = _find_actor(bot_id)
                if actor is not None:
                    existing = getattr(actor, "bot_config", None)
            if existing is None:
                return _error_json(
                    404, "NOT_FOUND", f"bot not found: {bot_id}"
                )
            payload, error = await _read_object(request)
            if error is not None:
                return error
            assert payload is not None
            try:
                return await update_bot_runtime_config(
                    self, str(existing.id), payload
                )
            except (ValueError, TypeError) as exc:
                return _error_json(400, "VALIDATION_ERROR", str(exc))

        @app.post("/local/config/llm/test")
        async def post_local_llm_test(request: Request) -> Any:
            payload, error = await _read_object(request)
            if error is not None:
                return error
            assert payload is not None
            return await test_llm_connectivity(self, payload)

        return app


async def _run_forever(manager: AgentRuntimeManager) -> None:
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except (NotImplementedError, RuntimeError):
            pass
    await manager.start()
    try:
        await stop_event.wait()
    finally:
        await manager.stop()


def cli_entry(argv: list[str] | None = None) -> None:
    """Entry point for ``catchat-runtime`` / ``python -m agent_runtime``."""

    parser = argparse.ArgumentParser(prog="catchat-runtime")
    parser.add_argument(
        "--config",
        "-c",
        default=None,
        help="bots.yaml path (default: CATCHAT_BOTS_CONFIG or ./bots.yaml)",
    )
    args = parser.parse_args(argv)
    load_dotenv_if_present()
    try:
        asyncio.run(_run_forever(AgentRuntimeManager(args.config)))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    cli_entry()


__all__ = ["AgentRuntimeManager", "cli_entry"]
