"""Multi-bot runtime manager, local control bus and ``catchat-runtime`` entry."""

from __future__ import annotations

import argparse
import asyncio
import inspect
import logging
import os
import signal
from collections.abc import Callable, Mapping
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
from .config import (
    BotConfig,
    RuntimeConfig,
    load_config,
    load_dotenv_if_present,
)
from .llm_client import OpenAICompatibleClient
from .runtime_overrides import (
    apply_overrides_to_config,
    get_runtime_config_snapshot,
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
from .trash_manager import purge_expired_trash

logger = logging.getLogger("agent_runtime.main")
TRASH_PURGE_INTERVAL_SECONDS = 24 * 60 * 60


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
        self._trash_purge_task: asyncio.Task[Any] | None = None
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
    async def _purge_expired_trash_once(self) -> Any:
        home = Path(self.config.bots_dir).parent
        result = purge_expired_trash(home)
        if inspect.isawaitable(result):
            result = await result
        return result

    async def _trash_cleanup_loop(self) -> None:
        while True:
            await asyncio.sleep(TRASH_PURGE_INTERVAL_SECONDS)
            try:
                await self._purge_expired_trash_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - periodic best effort
                logger.warning("trash purge failed: %s", exc)

    def _start_trash_purge_loop(self) -> None:
        task = self._trash_purge_task
        if task is not None and not task.done():
            return
        self._trash_purge_task = asyncio.create_task(
            self._trash_cleanup_loop(), name="catchat-trash-purge"
        )

    async def _stop_trash_purge_loop(self) -> None:
        task = self._trash_purge_task
        self._trash_purge_task = None
        if task is None:
            return
        if not task.done():
            task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001, S110
            pass

    async def _cleanup_bot_runtime(self, bot_id: str) -> BotActor | None:
        actor = self.actors.pop(bot_id, None)
        if actor is not None:
            try:
                await actor.stop()
            except Exception as exc:  # noqa: BLE001
                logger.debug("actor stop failed for %s: %s", bot_id, exc)
        for registry in (
            self.reminder_schedulers,
            self.job_managers,
            self.heartbeat_engines,
            self.memory_curators,
            self.adapters,
            self.cli_adapters,
            self.workspaces,
            self.skill_managers,
        ):
            registry.pop(bot_id, None)
        llm_client = self.llm_clients.pop(bot_id, None)
        if llm_client is not None and not any(
            other is llm_client for other in self.llm_clients.values()
        ):
            closer = getattr(llm_client, "aclose", None)
            if callable(closer):
                try:
                    await _maybe_await(closer())
                except Exception:  # noqa: BLE001, S110
                    pass
        store = self.stores.pop(bot_id, None)
        if store is not None:
            try:
                store.close()
            except Exception:  # noqa: BLE001, S110
                pass
        lock = self.locks.pop(bot_id, None)
        if lock is not None:
            try:
                lock.release()
            except Exception:  # noqa: BLE001, S110
                pass
        return actor

    async def _start_bot_actor(self, bot: BotConfig) -> BotActor:
        existing = self.actors.get(bot.id)
        if existing is not None:
            loop_task = getattr(existing, "_loop_task", None)
            if (
                getattr(existing, "_started", False)
                and loop_task is not None
                and not loop_task.done()
            ):
                return existing
            await self._cleanup_bot_runtime(bot.id)
        workspace = BotWorkspace.from_bot_config(self.config.bots_dir, bot)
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
        try:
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
            return actor
        except Exception:
            await self._cleanup_bot_runtime(bot.id)
            raise

    async def start(self) -> AgentRuntimeManager:
        if self._started:
            return self
        try:
            raw_overrides = load_runtime_overrides(self.config.bots_dir)
            if raw_overrides:
                apply_overrides_to_config(self.config, raw_overrides)
                self.runtime_overrides = raw_overrides
            try:
                await self._purge_expired_trash_once()
            except Exception as exc:  # noqa: BLE001 - cleanup is best effort
                logger.warning("initial trash purge failed: %s", exc)
            for bot in list(self.config.bots):
                if not bool(getattr(bot, "enabled", True)):
                    continue
                await self._start_bot_actor(bot)
            try:
                await self._sync_world_config_from_server()
            except Exception as exc:  # noqa: BLE001 - startup alignment best effort
                logger.warning(
                    "failed to align world config with chat_server: %s",
                    exc,
                )
            if self.start_control_bus:
                await self._start_control_bus()
            self._start_trash_purge_loop()
            self._started = True
            return self
        except Exception:
            await self.stop()
            raise

    async def _sync_world_config_from_server(self) -> None:
        seen: set[int] = set()
        for adapter in list(self.adapters.values()):
            if adapter is None or id(adapter) in seen:
                continue
            seen.add(id(adapter))
            getter = getattr(adapter, "get_world_config", None)
            if not callable(getter):
                continue
            try:
                result = await _maybe_await(getter())
            except Exception as exc:  # noqa: BLE001 - optional config endpoint
                logger.debug("world config align skipped: %s", exc)
                continue
            if not isinstance(result, Mapping):
                continue
            if result.get("ok") is False:
                continue
            if "worldStateEnabled" not in result:
                continue
            enabled = bool(result.get("worldStateEnabled"))
            if bool(self.config.world_state_enabled) == enabled:
                return
            try:
                await update_global_runtime_config(
                    self, {"worldStateEnabled": enabled}
                )
            except Exception:  # noqa: BLE001 - fallback direct mutation
                self.config.world_state_enabled = enabled
                for actor in list(self.actors.values()):
                    setter = getattr(
                        actor, "set_world_state_enabled", None
                    )
                    if callable(setter):
                        setter(enabled)
            return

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
        await self._stop_trash_purge_loop()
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
        for bot_id in list(self.actors.keys()):
            try:
                await self._cleanup_bot_runtime(bot_id)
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
        for registry in (
            self.actors,
            self.adapters,
            self.cli_adapters,
            self.locks,
            self.stores,
            self.llm_clients,
            self.workspaces,
            self.skill_managers,
            self.reminder_schedulers,
            self.job_managers,
            self.heartbeat_engines,
            self.memory_curators,
        ):
            registry.clear()
        self._started = False

    # ------------------------------------------------------------------
    # Hot bot lifecycle helpers
    # ------------------------------------------------------------------
    def find_bot_config(self, identifier: str) -> BotConfig | None:
        key = str(identifier or "").strip()
        if not key:
            return None
        for bot in self.config.bots:
            if bot.id == key:
                return bot
        for bot in self.config.bots:
            if bot.account_id == key:
                return bot
        return None

    def _resolve_bot_target(
        self, identifier: str
    ) -> tuple[str | None, BotConfig | None, BotActor | None]:
        key = str(identifier or "").strip()
        if not key:
            return None, None, None
        if key in self.actors:
            actor = self.actors[key]
            cfg = getattr(actor, "bot_config", None)
            if not isinstance(cfg, BotConfig):
                cfg = self.find_bot_config(key)
            return key, cfg, actor
        for registered_id, actor in self.actors.items():
            cfg = getattr(actor, "bot_config", None)
            if cfg is not None and (
                str(getattr(cfg, "id", "")) == key
                or str(getattr(cfg, "account_id", "")) == key
            ):
                return registered_id, cfg, actor
        cfg = self.find_bot_config(key)
        if cfg is not None:
            return cfg.id, cfg, self.actors.get(cfg.id)
        return None, None, None

    @staticmethod
    def _normalize_bot_payload(raw: Mapping[str, Any]) -> dict[str, Any]:
        data = dict(raw)
        aliases = {
            "botId": "id",
            "bot_id": "id",
            "accountId": "account_id",
            "displayName": "display_name",
            "token": "bot_token",
            "botToken": "bot_token",
            "enableShell": "enable_shell",
            "enableWeb": "enable_web",
            "useCustomLlm": "use_custom_llm",
            "soulPreset": "soul_preset",
            "customSoul": "custom_soul",
            "personaTemplate": "persona_template",
        }
        for source, target in aliases.items():
            if source in data and target not in data:
                data[target] = data.pop(source)
        if "id" not in data and "account_id" in data:
            data["id"] = data["account_id"]
        if "account_id" not in data and "id" in data:
            data["account_id"] = data["id"]
        if "display_name" not in data and "id" in data:
            data["display_name"] = data["id"]
        return data

    def _register_bot_config(self, bot: BotConfig) -> None:
        filtered: list[BotConfig] = []
        replaced = False
        for existing in self.config.bots:
            if existing.id == bot.id:
                if not replaced:
                    filtered.append(bot)
                    replaced = True
                continue
            if existing.account_id == bot.account_id:
                continue
            filtered.append(existing)
        if not replaced:
            filtered.append(bot)
        self.config.bots = filtered
        self.config.refresh_links()

    def _remove_bot_config(self, identifier: str) -> str | None:
        key = str(identifier or "").strip()
        removed_ids: set[str] = {key}
        target = self.find_bot_config(key)
        if target is not None:
            removed_ids.update({target.id, target.account_id})
        remaining: list[BotConfig] = []
        removed_primary: str | None = None
        for existing in self.config.bots:
            if existing.id in removed_ids or existing.account_id in removed_ids:
                if removed_primary is None:
                    removed_primary = existing.id
                removed_ids.update({existing.id, existing.account_id})
                continue
            remaining.append(existing)
        self.config.bots = remaining
        self.config.refresh_links()
        if removed_primary is None and target is not None:
            removed_primary = target.id
        if isinstance(self.runtime_overrides, dict):
            bots_section = self.runtime_overrides.get("bots")
            if isinstance(bots_section, Mapping):
                mutable = (
                    bots_section
                    if isinstance(bots_section, dict)
                    else dict(bots_section)
                )
                for candidate in list(mutable.keys()):
                    if str(candidate) in removed_ids:
                        mutable.pop(candidate, None)
                if mutable is not bots_section:
                    self.runtime_overrides["bots"] = mutable
        return removed_primary

    def _resolve_config_file_path(self) -> Path | None:
        source = getattr(self.config, "_source_path", None)
        if source is not None:
            source_path = Path(source)
            if source_path.is_file():
                return source_path
        candidate = Path(self.config.bots_dir).parent / "bots.yaml"
        if candidate.is_file():
            return candidate
        for env_key in ("CATCHAT_BOTS_CONFIG", "CLAWCHAT_BOTS_CONFIG"):
            raw = os.environ.get(env_key, "").strip()
            if raw:
                env_path = Path(raw)
                if env_path.is_file():
                    return env_path
        return None

    def _load_bot_from_disk(self, identifier: str) -> BotConfig | None:
        key = str(identifier or "").strip()
        if not key:
            return None
        path = self._resolve_config_file_path()
        if path is None:
            return None
        try:
            disk_config = RuntimeConfig.from_yaml(path)
        except Exception as exc:  # noqa: BLE001
            logger.warning("failed to reload bots config %s: %s", path, exc)
            return None
        for bot in disk_config.bots:
            if bot.id == key or bot.account_id == key:
                return bot
        return None

    # ------------------------------------------------------------------
    # Local control bus app
    # ------------------------------------------------------------------
    def create_local_app(self) -> FastAPI:
        app = FastAPI(
            title="CatChat Agent Runtime Local Bus",
            version="2.4.0",
        )

        @app.get("/local/health")
        async def health() -> dict[str, Any]:
            running = sorted(self.actors.keys())
            stopped = sorted(
                {
                    bot.id
                    for bot in self.config.bots
                    if bot.id not in self.actors
                }
            )
            return {
                "ok": True,
                "pid": os.getpid(),
                "bots": running,
                "stoppedBots": stopped,
                "botCount": len(running),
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

        @app.post("/local/bots/add")
        async def add_bot(request: Request) -> Any:
            payload, error = await _read_object(request)
            if error is not None:
                return error
            assert payload is not None
            reload_from_disk = bool(
                payload.get(
                    "reloadFromDisk",
                    payload.get("reload_from_disk", False),
                )
            )
            raw_bot = payload.get("bot")
            bot: BotConfig | None = None
            if reload_from_disk and raw_bot is None:
                bot_key = str(
                    payload.get("botId")
                    or payload.get("bot_id")
                    or payload.get("id")
                    or ""
                ).strip()
                if not bot_key:
                    return _error_json(
                        400, "VALIDATION_ERROR", "botId is required"
                    )
                bot = self._load_bot_from_disk(bot_key)
                if bot is None:
                    return _error_json(
                        404,
                        "NOT_FOUND",
                        f"bot not found in bots.yaml: {bot_key}",
                    )
            else:
                if isinstance(raw_bot, Mapping):
                    bot_payload = dict(raw_bot)
                elif raw_bot is None and any(
                    key in payload
                    for key in (
                        "id",
                        "botId",
                        "bot_id",
                        "accountId",
                        "account_id",
                    )
                ):
                    bot_payload = {
                        key: value
                        for key, value in payload.items()
                        if key not in {"reloadFromDisk", "reload_from_disk"}
                    }
                else:
                    return _error_json(
                        400,
                        "VALIDATION_ERROR",
                        "bot object is required",
                    )
                normalized = self._normalize_bot_payload(bot_payload)
                try:
                    bot = BotConfig.model_validate(normalized)
                except Exception as exc:  # noqa: BLE001
                    return _error_json(
                        400, "VALIDATION_ERROR", str(exc)
                    )
            if not isinstance(bot, BotConfig):
                return _error_json(
                    400, "VALIDATION_ERROR", "invalid bot config"
                )
            bot.enabled = True
            existing_cfg = self.find_bot_config(
                bot.id
            ) or self.find_bot_config(bot.account_id)
            old_key = (
                existing_cfg.id if existing_cfg is not None else bot.id
            )
            if old_key in self.actors:
                await self._cleanup_bot_runtime(old_key)
            self._register_bot_config(bot)
            try:
                await self._start_bot_actor(bot)
            except SessionLockError as exc:
                return _error_json(409, "CONFLICT", str(exc))
            except Exception as exc:
                logger.exception("hot add failed for bot %s", bot.id)
                return _error_json(500, "INTERNAL_ERROR", str(exc))
            return {"ok": True, "botId": bot.id, "status": "running"}

        @app.post("/local/bots/{bot_id}/stop")
        async def stop_bot(bot_id: str) -> Any:
            canonical, cfg, actor = self._resolve_bot_target(bot_id)
            if canonical is None and cfg is None and actor is None:
                return _error_json(
                    404, "NOT_FOUND", f"bot not found: {bot_id}"
                )
            canonical_id = (
                canonical
                or (cfg.id if cfg is not None else bot_id)
            )
            await self._cleanup_bot_runtime(canonical_id)
            if cfg is not None:
                cfg.enabled = False
            return {
                "ok": True,
                "botId": canonical_id,
                "status": "stopped",
            }

        @app.post("/local/bots/{bot_id}/start")
        async def start_bot(bot_id: str) -> Any:
            canonical, cfg, actor = self._resolve_bot_target(bot_id)
            if cfg is None:
                if actor is not None:
                    return {
                        "ok": True,
                        "botId": canonical or bot_id,
                        "status": "running",
                    }
                return _error_json(
                    404, "NOT_FOUND", f"bot not found: {bot_id}"
                )
            canonical_id = cfg.id
            cfg.enabled = True
            if actor is not None:
                loop_task = getattr(actor, "_loop_task", None)
                if (
                    getattr(actor, "_started", False)
                    and loop_task is not None
                    and not loop_task.done()
                ):
                    return {
                        "ok": True,
                        "botId": canonical_id,
                        "status": "running",
                    }
                await self._cleanup_bot_runtime(canonical_id)
            try:
                await self._start_bot_actor(cfg)
            except SessionLockError as exc:
                return _error_json(409, "CONFLICT", str(exc))
            except Exception as exc:
                logger.exception(
                    "hot start failed for bot %s", canonical_id
                )
                return _error_json(500, "INTERNAL_ERROR", str(exc))
            return {
                "ok": True,
                "botId": canonical_id,
                "status": "running",
            }

        @app.post("/local/bots/{bot_id}/remove")
        async def remove_bot(bot_id: str) -> Any:
            canonical, cfg, actor = self._resolve_bot_target(bot_id)
            if canonical is None and cfg is None and actor is None:
                return _error_json(
                    404, "NOT_FOUND", f"bot not found: {bot_id}"
                )
            canonical_id = (
                canonical
                or (cfg.id if cfg is not None else bot_id)
            )
            await self._cleanup_bot_runtime(canonical_id)
            removed_id = self._remove_bot_config(canonical_id)
            return {
                "ok": True,
                "botId": removed_id or canonical_id,
                "status": "removed",
            }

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
            return get_runtime_config_snapshot(self)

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
