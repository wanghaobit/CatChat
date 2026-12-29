"""``clawchat-cli``: terminal client with Attach and Standalone dual modes."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import httpx

from ..actor import BotActor
from ..bot_workspace import BotWorkspace
from ..config import RuntimeConfig, load_config, load_dotenv_if_present
from ..llm_client import OpenAICompatibleClient
from ..session_store import SessionFileLock, SessionLockError, SessionStore
from ..skill_manager import SkillManager
from ..slash_commands import SlashCommandEngine
from .base import CLIChannelAdapter

ATTACH_MODE = "attach"
STANDALONE_MODE = "standalone"

HELP_TEXT = (
    "ClawChat CLI 内置命令：\n"
    "  /bots                    列出可用 Bot\n"
    "  /status                  查看当前 Epoch、水位线与 KV Cache 命中率\n"
    "  /memory                  查看 MEMORY.md 与 USER.md\n"
    "  /skills list             列出活跃技能\n"
    "  /skills show <slug>      查看技能全文\n"
    "  /skills audit            巡检技能冲突与僵尸技能\n"
    "  /skills archive <slug>   归档技能\n"
    "  /skills delete <slug>    删除技能\n"
    "  /compact                 手动触发一次上下文压缩\n"
    "  /model [default|<model>|<provider>/<model>]  查看/切换模型（管理员）\n"
    "  /jobs [cancel <job_id>]  查看或取消后台任务\n"
    "  /reminders [cancel <id>] 查看或取消定时提醒\n"
    "  /reset [confirm <code>]  重置对话上下文（管理员，60 秒确认码）\n"
    "  /switch <bot_id>         切换 Bot（别名 /use）\n"
    "  /help                    显示本帮助\n"
    "  /exit 或 /quit           退出终端会话\n"
    "直接输入文本即可与当前 Bot 对话。"
)


def _control_base_url(
    runtime_config: RuntimeConfig, control_url: str | None = None
) -> str:
    if control_url:
        return control_url.rstrip("/")
    host = str(runtime_config.control_host or "127.0.0.1")
    if host in {"0.0.0.0", "::"}:
        host = "127.0.0.1"
    port = int(runtime_config.control_port or 8788)
    return f"http://{host}:{port}"


def detect_launch_mode(
    control_host: str | RuntimeConfig = "127.0.0.1",
    control_port: int = 8788,
    *,
    runtime_config: RuntimeConfig | None = None,
    config: RuntimeConfig | None = None,
    control_url: str | None = None,
    timeout: float = 0.5,
) -> str:
    """Probe ``GET /local/health`` with a short timeout."""

    cfg = runtime_config or config
    host = control_host
    port = control_port
    if isinstance(control_host, RuntimeConfig):
        cfg = control_host
    if cfg is not None:
        host = cfg.control_host
        port = cfg.control_port
        base_url = _control_base_url(cfg, control_url)
    elif isinstance(host, str) and host.startswith(("http://", "https://")):
        base_url = host.rstrip("/")
    else:
        base_url = f"http://{host}:{int(port)}"
    try:
        with httpx.Client(timeout=timeout, trust_env=False) as client:
            response = client.get(f"{base_url}/local/health")
            if response.status_code == 200:
                data = response.json()
                if isinstance(data, dict) and data.get("ok") is True:
                    return ATTACH_MODE
    except Exception:  # noqa: BLE001, S110 - offline means standalone mode
        pass
    return STANDALONE_MODE


def _parse_skills_command(args: list[str]) -> tuple[str, dict[str, Any]]:
    if not args or args[0] in {"list", "ls"}:
        return "skills_list", {}
    sub = args[0].lower()
    rest = args[1:]
    if sub == "show":
        return "skills_show", {"slug": rest[0] if rest else ""}
    if sub == "audit":
        return "skills_audit", {}
    if sub == "archive":
        return "skills_archive", {
            "slug": rest[0] if rest else "",
            "reason": " ".join(rest[1:]) if len(rest) > 1 else "",
        }
    if sub == "delete":
        return "skills_delete", {"slug": rest[0] if rest else ""}
    return "skills_list", {}


def _format_command_output(result: Any) -> str:
    if isinstance(result, dict):
        if "memory" in result or "user" in result:
            return (
                f"[MEMORY.md]\n{result.get('memory', '')}\n"
                f"[USER.md]\n{result.get('user', '')}"
            )
        skills = result.get("skills")
        if isinstance(skills, list):
            if not skills:
                return "（当前暂无活跃技能）"
            lines: list[str] = []
            for item in skills:
                if not isinstance(item, dict):
                    continue
                slug = str(item.get("slug") or item.get("name") or "").strip()
                if not slug:
                    continue
                version = item.get("version", 1)
                use_count = item.get("useCount", item.get("use_count", 0))
                summary = str(item.get("summary") or "").strip()
                lines.append(
                    f"- {slug} (v{version}, useCount={use_count}): {summary}"
                )
            return "\n".join(lines) if lines else "（当前暂无活跃技能）"
        if "content" in result and "slug" in result and result.get("ok"):
            return str(result.get("content") or "")
        if result.get("ok") is False:
            return json.dumps(result, ensure_ascii=False)
    return json.dumps(result, ensure_ascii=False, indent=2, default=str)


def _format_slash_receipt(result: Any) -> str:
    if not isinstance(result, dict):
        return str(result)
    title = str(result.get("title") or "").strip()
    message = str(result.get("message") or "").strip()
    parts: list[str] = []
    if title:
        parts.append(title)
    if message:
        parts.append(message)
    confirm_command = result.get("confirmCommand")
    if (
        result.get("requiresConfirmation")
        and confirm_command
        and str(confirm_command) not in message
    ):
        parts.append(f"确认指令：{confirm_command}")
    if not parts:
        return json.dumps(result, ensure_ascii=False, default=str)
    return "\n".join(parts)


def _format_status(status: dict[str, Any]) -> str:
    try:
        hit_rate = float(status.get("cacheHitRate", 0.0))
    except (TypeError, ValueError):
        hit_rate = 0.0
    return (
        f"Epoch: {status.get('epochId', 0)} | "
        f"lastProcessedSeq: {status.get('lastProcessedSeq', 0)} | "
        f"estimatedTokens: {status.get('estimatedTokens', 0)}/"
        f"{status.get('contextWindow', 0)} | "
        f"cacheHitRate: {hit_rate:.4f} | "
        f"activeSkills: {status.get('activeSkills', 0)}"
    )


def _format_bots(bots: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for bot in bots:
        bot_id = bot.get("id") or bot.get("botId") or ""
        name = bot.get("displayName") or bot_id
        if bot.get("epochId") is not None:
            lines.append(
                f"- {bot_id} ({name}) epoch={bot.get('epochId')} "
                f"lastSeq={bot.get('lastSeq', 0)} "
                f"cacheHitRate={float(bot.get('cacheHitRate', 0.0) or 0.0):.4f}"
            )
        else:
            lines.append(f"- {bot_id} ({name})")
    return "\n".join(lines) if lines else "（没有可用的 Bot）"


class _InputFeeder:
    def __init__(
        self,
        inputs: Iterable[str] | None,
        input_func: Callable[[str], str] | None = None,
    ) -> None:
        self._iterator = iter(inputs) if inputs is not None else None
        self._input_func = input_func

    @property
    def is_interactive(self) -> bool:
        return self._iterator is None

    async def next_line(self) -> str | None:
        if self._iterator is not None:
            try:
                return next(self._iterator)
            except StopIteration:
                return None
        try:
            if self._input_func is not None:
                return await asyncio.to_thread(self._input_func, f"[{''}]> ")
            return await asyncio.to_thread(input, "> ")
        except (EOFError, KeyboardInterrupt):
            return None


async def _run_attach_session(
    bot_id: str,
    runtime_config: RuntimeConfig,
    feeder: _InputFeeder,
    emit: Callable[[str], None],
) -> dict[str, Any]:
    base_url = _control_base_url(runtime_config)
    outputs: list[str] = []
    turns: list[dict[str, Any]] = []
    switch_to: str | None = None

    def print_out(text: str) -> None:
        outputs.append(text)
        emit(text)

    if feeder.is_interactive:
        bot_config = next(
            (
                bot
                for bot in getattr(runtime_config, "bots", [])
                if getattr(bot, "id", None) == bot_id
            ),
            None,
        )
        display_name = str(
            getattr(bot_config, "display_name", None) or bot_id
        )
        print_out(
            f"[ClawChat CLI] Bot: {display_name} ({bot_id}) | "
            "模式: Attach（热附着运行中服务，共享单 Session） | "
            "常用命令: /status /memory /skills /compact /exit"
        )

    async with httpx.AsyncClient(
        base_url=base_url, timeout=180.0, trust_env=False
    ) as client:

        async def run_command(command: str, args: dict[str, Any]) -> Any:
            response = await client.post(
                f"/local/bots/{bot_id}/command",
                json={"command": command, "args": args},
            )
            response.raise_for_status()
            data = response.json()
            return data.get("result", data)

        while True:
            raw = await feeder.next_line()
            if raw is None:
                break
            line = raw.strip()
            if not line:
                continue
            if line.startswith("/"):
                parts = line.split()
                cmd = parts[0].lower()
                rest = parts[1:]
                if cmd in {"/exit", "/quit"}:
                    break
                if cmd == "/help":
                    print_out(HELP_TEXT)
                    continue
                if cmd in {"/switch", "/use"}:
                    target = rest[0].strip() if rest else ""
                    available = [bot.id for bot in runtime_config.bots]
                    available_text = ", ".join(available) if available else "（无）"
                    if not target:
                        print_out(
                            f"用法：/switch <bot_id>。可用 Bot：{available_text}"
                        )
                    elif target not in available:
                        print_out(
                            f"未知 Bot：{target}。可用 Bot：{available_text}"
                        )
                    else:
                        switch_to = target
                        print_out(f"正在切换到 Bot：{target}")
                        break
                    continue
                if cmd in {"/model", "/jobs", "/reminders", "/reset"}:
                    try:
                        response = await client.post(
                            f"/local/bots/{bot_id}/slash",
                            json={
                                "command": line,
                                "convId": "terminal",
                                "conversationType": "cli",
                                "userId": "owner",
                                "userRole": "admin",
                                "senderName": "owner",
                            },
                        )
                        response.raise_for_status()
                        print_out(
                            _format_slash_receipt(response.json())
                        )
                    except Exception as exc:  # noqa: BLE001 - keep REPL alive
                        print_out(f"[错误] 斜杠指令执行失败：{exc}")
                    continue
                try:
                    if cmd == "/bots":
                        response = await client.get("/local/bots")
                        response.raise_for_status()
                        data = response.json()
                        print_out(_format_bots(list(data.get("bots") or [])))
                    elif cmd == "/status":
                        response = await client.get(
                            f"/local/bots/{bot_id}/status"
                        )
                        response.raise_for_status()
                        print_out(_format_status(response.json()))
                    elif cmd == "/memory":
                        result = await run_command("memory", {})
                        print_out(_format_command_output(result))
                    elif cmd == "/skills":
                        command, args = _parse_skills_command(rest)
                        result = await run_command(command, args)
                        print_out(_format_command_output(result))
                    elif cmd == "/compact":
                        result = await run_command("compact", {})
                        print_out(_format_command_output(result))
                    else:
                        print_out(f"未知命令：{cmd}")
                # CancelledError / KeyboardInterrupt are BaseException and propagate.
                except Exception as exc:  # noqa: BLE001 - keep REPL alive
                    print_out(f"[错误] 命令执行失败：{exc}")
                continue
            try:
                response = await client.post(
                    f"/local/bots/{bot_id}/turn",
                    json={"text": line, "senderName": "owner"},
                )
                response.raise_for_status()
                data = response.json()
                turns.append(data)
                print_out(str(data.get("reply") or ""))
            except Exception as exc:  # noqa: BLE001 - keep REPL alive
                print_out(f"[错误] 请求失败：{exc}")
    return {
        "mode": ATTACH_MODE,
        "outputs": outputs,
        "turns": turns,
        "last_turn": turns[-1] if turns else None,
        "switch_to": switch_to,
    }


async def _run_standalone_session(
    bot_id: str,
    runtime_config: RuntimeConfig,
    bot_config: Any,
    feeder: _InputFeeder,
    emit: Callable[[str], None],
    *,
    llm_client: Any | None = None,
    actor: BotActor | None = None,
    adapters: dict[str, Any] | None = None,
    read_delay_range: Any = (0.0, 0.0),
    in_flight_wait_sec: float = 0.0,
) -> dict[str, Any]:
    workspace = BotWorkspace.from_bot_config(runtime_config.bots_dir, bot_config)
    lock = SessionFileLock(workspace.session_lock_path)
    try:
        lock.acquire()
    except SessionLockError as exc:
        raise SessionLockError(
            f"Bot '{bot_id}' 正在终端独立运行或已被占用，无法重复启动 Standalone: {exc}"
        ) from exc

    outputs: list[str] = []
    turns: list[dict[str, Any]] = []
    switch_to: str | None = None

    def print_out(text: str) -> None:
        outputs.append(text)
        emit(text)

    own_store: SessionStore | None = None
    own_llm: Any | None = None
    own_actor = actor is None
    started_actor = False
    try:
        if actor is None:
            own_store = SessionStore(workspace.root)
            skill_manager = SkillManager(
                workspace, policy=runtime_config.defaults.skills, store=own_store
            )
            if llm_client is None:
                own_llm = OpenAICompatibleClient(bot_config.resolved_llm())
                llm = own_llm
            else:
                llm = llm_client
            cli_adapter = CLIChannelAdapter()
            adapter_map: dict[str, Any] = {"cli": cli_adapter}
            if adapters:
                adapter_map.update(adapters)
            actor = BotActor(
                bot_config=bot_config,
                workspace=workspace,
                store=own_store,
                skill_manager=skill_manager,
                llm_client=llm,
                adapters=adapter_map,
                read_delay_range=read_delay_range,
                in_flight_wait_sec=in_flight_wait_sec,
                runtime_config=runtime_config,
            )
            await actor.start()
            started_actor = True
        else:
            if llm_client is not None:
                actor.llm_client = llm_client
            if "cli" not in actor.adapters:
                actor.adapters["cli"] = CLIChannelAdapter()
            if getattr(actor, "runtime_config", None) is None:
                try:
                    actor.runtime_config = runtime_config
                    actor.timezone = str(runtime_config.timezone or "")
                except Exception:  # noqa: BLE001, S110
                    pass
            if actor._loop_task is None or actor._loop_task.done():
                await actor.start()
                started_actor = True
        slash_engine = SlashCommandEngine(actor=actor)

        if feeder.is_interactive:
            display_name = str(
                getattr(bot_config, "display_name", None) or bot_id
            )
            print_out(
                f"[ClawChat CLI] Bot: {display_name} ({bot_id}) | "
                "模式: Standalone（独立直启，已持有 session.lock） | "
                "常用命令: /status /memory /skills /compact /exit"
            )

        while True:
            raw = await feeder.next_line()
            if raw is None:
                break
            line = raw.strip()
            if not line:
                continue
            if line.startswith("/"):
                parts = line.split()
                cmd = parts[0].lower()
                rest = parts[1:]
                if cmd in {"/exit", "/quit"}:
                    break
                if cmd == "/help":
                    print_out(HELP_TEXT)
                    continue
                if cmd in {"/switch", "/use"}:
                    target = rest[0].strip() if rest else ""
                    available = [bot.id for bot in runtime_config.bots]
                    available_text = ", ".join(available) if available else "（无）"
                    if not target:
                        print_out(
                            f"用法：/switch <bot_id>。可用 Bot：{available_text}"
                        )
                    elif target not in available:
                        print_out(
                            f"未知 Bot：{target}。可用 Bot：{available_text}"
                        )
                    else:
                        switch_to = target
                        print_out(f"正在切换到 Bot：{target}")
                        break
                    continue
                if cmd in {"/model", "/jobs", "/reminders", "/reset"}:
                    try:
                        receipt = await slash_engine.execute(
                            bot_id,
                            line,
                            user_id="owner",
                            user_role="admin",
                            sender_name="owner",
                            conversation_type="cli",
                            conv_id="terminal",
                            actor=actor,
                        )
                        print_out(_format_slash_receipt(receipt))
                    except Exception as exc:  # noqa: BLE001 - keep REPL alive
                        print_out(f"[错误] 斜杠指令执行失败：{exc}")
                    continue
                try:
                    if cmd == "/bots":
                        print_out(
                            _format_bots(
                                [
                                    {
                                        "id": bot.id,
                                        "displayName": bot.display_name,
                                    }
                                    for bot in runtime_config.bots
                                ]
                            )
                        )
                    elif cmd == "/status":
                        print_out(_format_status(actor.get_status()))
                    elif cmd == "/memory":
                        result = await actor.execute_command("memory", {})
                        print_out(_format_command_output(result))
                    elif cmd == "/skills":
                        command, args = _parse_skills_command(rest)
                        result = await actor.execute_command(command, args)
                        print_out(_format_command_output(result))
                    elif cmd == "/compact":
                        result = await actor.execute_command("compact", {})
                        print_out(_format_command_output(result))
                    else:
                        print_out(f"未知命令：{cmd}")
                # CancelledError / KeyboardInterrupt are BaseException and propagate.
                except Exception as exc:  # noqa: BLE001 - keep REPL alive
                    print_out(f"[错误] 命令执行失败：{exc}")
                continue
            try:
                result = await actor.run_cli_turn(line, "owner")
                turns.append(result)
                print_out(str(result.get("reply") or ""))
            except Exception as exc:  # noqa: BLE001 - keep REPL alive
                print_out(f"[错误] 请求失败：{exc}")
    finally:
        try:
            if actor is not None and (own_actor or started_actor):
                await actor.stop()
        finally:
            if own_llm is not None:
                try:
                    await own_llm.aclose()
                except Exception:  # noqa: BLE001, S110
                    pass
            if own_store is not None:
                own_store.close()
            lock.release()
    return {
        "mode": STANDALONE_MODE,
        "outputs": outputs,
        "turns": turns,
        "last_turn": turns[-1] if turns else None,
        "switch_to": switch_to,
    }


async def run_cli_session(
    bot_id: str,
    config: RuntimeConfig | str | Path | None = None,
    *,
    mode: str | None = None,
    inputs: Iterable[str] | None = None,
    print_func: Callable[[str], None] | None = None,
    input_func: Callable[[str], str] | None = None,
    llm_client: Any | None = None,
    actor: BotActor | None = None,
    adapters: dict[str, Any] | None = None,
    read_delay_range: Any = (0.0, 0.0),
    in_flight_wait_sec: float = 0.0,
) -> dict[str, Any]:
    """Run one CLI session in Attach or Standalone mode (testable core)."""

    if config is None:
        runtime_config = load_config()
    elif isinstance(config, (str, Path)):
        runtime_config = load_config(config)
    else:
        runtime_config = config
    bot_config = next(
        (bot for bot in runtime_config.bots if bot.id == bot_id), None
    )
    if bot_config is None:
        raise ValueError(f"bot not found in config: {bot_id}")
    emit = print_func or print
    resolved_mode = (
        mode.lower()
        if isinstance(mode, str) and mode
        else await asyncio.to_thread(
            detect_launch_mode, runtime_config=runtime_config
        )
    )
    if resolved_mode not in {ATTACH_MODE, STANDALONE_MODE}:
        raise ValueError(f"unknown CLI launch mode: {mode}")
    feeder = _InputFeeder(inputs, input_func)
    if resolved_mode == ATTACH_MODE:
        return await _run_attach_session(
            bot_id, runtime_config, feeder, emit
        )
    return await _run_standalone_session(
        bot_id,
        runtime_config,
        bot_config,
        feeder,
        emit,
        llm_client=llm_client,
        actor=actor,
        adapters=adapters,
        read_delay_range=read_delay_range,
        in_flight_wait_sec=in_flight_wait_sec,
    )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="clawchat-cli")
    parser.add_argument("--bot", "-b", required=True, help="bot id")
    parser.add_argument(
        "--config",
        "-c",
        default=None,
        help="bots.yaml path (default: CLAWCHAT_BOTS_CONFIG or ./bots.yaml)",
    )
    args = parser.parse_args(argv)
    load_dotenv_if_present()
    try:
        asyncio.run(
            run_cli_session(args.bot, args.config, mode=None, inputs=None)
        )
    except KeyboardInterrupt:
        print("\nbye")
    except Exception as exc:
        print(f"clawchat-cli error: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()


__all__ = [
    "ATTACH_MODE",
    "STANDALONE_MODE",
    "detect_launch_mode",
    "main",
    "run_cli_session",
]
