"""Unified CatChat launcher: terminal wake-up and background gateway."""

from __future__ import annotations

import asyncio
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from . import backup as backup_module
from . import (
    bot_cli,
    cli_utils,
    onboarding,
    world_cli,
)
from . import doctor as doctor_module
from .channels.cli_client import run_cli_session
from .cli_i18n import cli_t, resolve_cli_language
from .config import RuntimeConfig, load_config, load_dotenv_if_present
from .trash_manager import list_trashed_bots, purge_expired_trash

DEFAULT_UPDATE_REMOTE = "https://github.com/wanghaobit/CatChat.git"
DEFAULT_UPDATE_BRANCH = "main"


def env_first(
    env: Mapping[str, str] | None,
    primary: str,
    legacy: str,
    default: str = "",
) -> str:
    source = os.environ if env is None else env
    for name in (primary, legacy):
        value = source.get(name)
        if value is not None and str(value) != "":
            return str(value)
    return default


def _launcher_language(home: Path | None = None) -> str:
    try:
        merged = cli_utils.home_env(home or resolve_home())
        return resolve_cli_language(env=merged)
    except Exception:  # noqa: BLE001
        return resolve_cli_language()


def _help_text(language: str) -> str:
    if language == "zh-TW":
        return (
            HELP_TEXT_ZH_TW_BASE
            + cli_t("zh-TW", "launcher.help_new_commands")
        )
    if language == "en":
        return (
            HELP_TEXT_EN_BASE
            + cli_t("en", "launcher.help_new_commands")
        )
    return HELP_TEXT


def _purge_trash_before_start(home: Path) -> None:
    try:
        purge_expired_trash(home)
    except Exception:  # noqa: BLE001, S110 - cleanup must not block startup
        pass


def run_init(
    home: Path, args: Sequence[str] | None = None
) -> int:
    return onboarding.run_init(home, args=args)


def run_bot_command(
    home: Path,
    command: str,
    args: Sequence[str] | None = None,
) -> int:
    return bot_cli.run_bot_command(command, args, home=home)


def run_doctor(
    home: Path, args: Sequence[str] | None = None
) -> int:
    return doctor_module.run_doctor(home, args=args)


def run_backup(
    home: Path, args: Sequence[str] | None = None
) -> int:
    return backup_module.run_backup(home, args=args)


def run_world(
    home: Path, args: Sequence[str] | None = None
) -> int:
    return world_cli.run_world_command(home, args=args)


def _handle_init(home: Path, args: Sequence[str]) -> int:
    if any(arg in {"-h", "--help"} for arg in args):
        print(INIT_HELP_TEXT)
        return 0
    try:
        return run_init(home, args)
    except ValueError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"错误：{exc}", file=sys.stderr)
        return 1


def _handle_bot_lifecycle(
    home: Path, command: str, args: Sequence[str]
) -> int:
    try:
        return run_bot_command(home, command, args)
    except Exception as exc:  # noqa: BLE001
        print(f"错误：{exc}", file=sys.stderr)
        return 1


def _handle_doctor(home: Path, args: Sequence[str]) -> int:
    try:
        return run_doctor(home, args)
    except Exception as exc:  # noqa: BLE001
        print(f"错误：{exc}", file=sys.stderr)
        return 1


def _handle_backup(home: Path, args: Sequence[str]) -> int:
    try:
        return run_backup(home, args)
    except Exception as exc:  # noqa: BLE001
        print(f"错误：{exc}", file=sys.stderr)
        return 1


def _handle_world(home: Path, args: Sequence[str]) -> int:
    try:
        return run_world(home, args)
    except Exception as exc:  # noqa: BLE001
        print(f"错误：{exc}", file=sys.stderr)
        return 1


RESERVED_COMMANDS = {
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

HELP_TEXT = (
    "CatChat v2 统一命令行工具（唯一命令 catchat）\n"
    "\n"
    "用法：\n"
    "  catchat                                 唤醒终端版（默认选择 Bot）\n"
    "  catchat <bot_id>                        直接进入指定 Bot 对话\n"
    "  catchat chat [--bot|-b <id>] [--config|-c <path>]\n"
    "                                          唤醒终端版（自动识别 Attach/Standalone）\n"
    "  catchat start [--config|-c <path>]      后台启动 chat_server + agent_runtime\n"
    "  catchat stop                            优雅停止后台网关\n"
    "  catchat restart [--config|-c <path>]    重启后台网关\n"
    "  catchat status [--config|-c <path>]     查看网关状态、健康探测与在线 Bot\n"
    "  catchat logs [server|runtime|ngrok|all] [-n|--lines 50] [-f|--follow]\n"
    "                                          查看或跟踪网关日志\n"
    "  catchat bots [--config|-c <path>]       列出配置的 Bot（在线时显示运行态）\n"
    "  catchat update [--check] [--no-restart] [--branch <branch>] [--remote <url>]\n"
    "                                          无损快进更新代码并按需优雅重启\n"
    "  catchat world inspect [--bot <name_or_id>] [--json] [--home <dir>]\n"
    "                                          查看世界状态诊断（活跃场景、成员态、提案、变迁）\n"
    "  catchat gateway start|stop|restart|status|logs\n"
    "                                          兼容旧网关子命令（等价于顶层命令）\n"
    "  catchat --help | -h | help              显示本帮助\n"
    "\n"
    "环境变量：\n"
    "  CATCHAT_HOME             项目根目录（默认自动推断）\n"
    "  CATCHAT_DATA_DIR         数据目录（相对路径基于项目根目录）\n"
    "  CATCHAT_BOTS_CONFIG      Bot 配置文件（相对路径基于项目根目录）\n"
    "  CATCHAT_BIN_DIR          自更新时刷新包装脚本的目录（默认 ~/.local/bin）\n"
    "  CATCHAT_SKIP_DEP_SYNC=1  自更新时跳过 uv sync（测试/离线场景）\n"
    "\n"
    "终端版内置命令：\n"
    "  /status /memory /skills /compact /switch <bot_id> /help /exit\n"
    "\n"
    + cli_t("zh-CN", "launcher.help_new_commands")
)

INIT_HELP_TEXT = (
    "catchat init [--lang zh-CN|zh-TW|en] [--reconfigure] "
    "[--non-interactive] [--no-start]\n"
    "  多语言首次部署引导：管理员/时区/LLM/服务地址/首批 Bot/启动"
)

HELP_TEXT_EN_BASE = (
    "CatChat v2 unified CLI (single command: catchat)\n\n"
    "Usage:\n"
    "  catchat                                 Wake terminal chat (pick a Bot)\n"
    "  catchat <bot_id>                        Chat directly with a Bot\n"
    "  catchat chat [--bot|-b <id>] [--config|-c <path>]\n"
    "                                          Terminal chat (Attach/Standalone)\n"
    "  catchat start [--config|-c <path>]      Start chat_server + agent_runtime\n"
    "  catchat stop                            Stop background gateway\n"
    "  catchat restart [--config|-c <path>]    Restart gateway\n"
    "  catchat status [--config|-c <path>]     Show status, health and online Bots\n"
    "  catchat logs [server|runtime|ngrok|all] [-n|--lines 50] [-f|--follow]\n"
    "  catchat bots [--config|-c <path>]       List configured Bots and runtime state\n"
    "  catchat update [--check] [--no-restart] [--branch <branch>] [--remote <url>]\n"
    "                                          Lossless fast-forward self-update\n"
    "  catchat world inspect [--bot <name_or_id>] [--json] [--home <dir>]\n"
    "                                          Inspect world state diagnostics\n"
    "  catchat gateway start|stop|restart|status|logs\n"
    "  catchat --help | -h | help              Show this help\n\n"
)

HELP_TEXT_ZH_TW_BASE = (
    "CatChat v2 統一命令列工具（唯一命令 catchat）\n\n"
    "用法：\n"
    "  catchat                                 喚醒終端版（預設選擇 Bot）\n"
    "  catchat <bot_id>                        直接進入指定 Bot 對話\n"
    "  catchat chat [--bot|-b <id>] [--config|-c <path>]\n"
    "                                          喚醒終端版（Attach/Standalone）\n"
    "  catchat start [--config|-c <path>]      背景啟動 chat_server + agent_runtime\n"
    "  catchat stop                            優雅停止背景閘道\n"
    "  catchat restart [--config|-c <path>]    重啟背景閘道\n"
    "  catchat status [--config|-c <path>]     查看閘道狀態、健康探測與線上 Bot\n"
    "  catchat logs [server|runtime|ngrok|all] [-n|--lines 50] [-f|--follow]\n"
    "  catchat bots [--config|-c <path>]       列出設定的 Bot（在線顯示執行狀態）\n"
    "  catchat update [--check] [--no-restart] [--branch <branch>] [--remote <url>]\n"
    "                                          無損快轉更新程式碼並視需要重啟\n"
    "  catchat world inspect [--bot <name_or_id>] [--json] [--home <dir>]\n"
    "                                          檢視世界狀態診斷（活躍場景、成員態、提案、變遷）\n"
    "  catchat gateway start|stop|restart|status|logs\n"
    "  catchat --help | -h | help              顯示本說明\n\n"
)

GATEWAY_HELP_TEXT = (
    "CatChat 网关命令：\n"
    "  catchat start [--config|-c <path>]    （= catchat gateway start）\n"
    "  catchat stop                          （= catchat gateway stop）\n"
    "  catchat restart [--config|-c <path>]  （= catchat gateway restart）\n"
    "  catchat status [--config|-c <path>]   （= catchat gateway status）\n"
    "  catchat logs [server|runtime|ngrok|all] [-n|--lines 50] [-f|--follow]\n"
    "  catchat gateway start|stop|restart|status|logs 同样可用"
)

UPDATE_HELP_TEXT = (
    "CatChat 无损自更新命令：\n"
    "  catchat update [--check] [--no-restart] [--branch <branch>] [--remote <url>]\n"
    "\n"
    "说明：\n"
    "  --check        仅拉取并展示可更新提交，不修改仓库、不重启服务\n"
    "  --no-restart   更新后不自动重启网关（即使更新前网关正在运行）\n"
    "  --branch       跟踪分支，默认 main\n"
    "  --remote       远端 URL 或 remote 名，默认优先 origin，否则 "
    + DEFAULT_UPDATE_REMOTE
    + "\n"
    "  保护 .env / bots.yaml / data/ / bots/ 零丢失；仅快进合并，"
    "绝不强制覆盖或清理。"
)


class LauncherError(RuntimeError):
    """Expected user-facing launcher error."""


@dataclass(frozen=True)
class GatewayPaths:
    home: Path
    data_dir: Path
    run_dir: Path
    logs_dir: Path
    server_pid: Path
    runtime_pid: Path
    ngrok_pid: Path
    server_log: Path
    runtime_log: Path
    ngrok_log: Path


# ---------------------------------------------------------------------------
# Home / environment anchoring
# ---------------------------------------------------------------------------
def resolve_home(home: Path | str | None = None) -> Path:
    if home is not None:
        return Path(home).expanduser().resolve()
    configured = env_first(None, "CATCHAT_HOME", "CLAWCHAT_HOME", "")
    if configured:
        return Path(configured).expanduser().resolve()
    return Path(__file__).resolve().parents[1]


def _resolve_under_home(home: Path, raw: str | Path) -> Path:
    path = Path(raw).expanduser()
    if path.is_absolute():
        return path
    return (home / path).resolve()


def prepare_environment(home: Path) -> None:
    """Load ``home/.env`` and anchor relative data/config paths to ``home``."""

    load_dotenv_if_present(home / ".env")
    data_raw = env_first(
        None, "CATCHAT_DATA_DIR", "CLAWCHAT_DATA_DIR", "./data"
    ).strip() or "./data"
    os.environ["CATCHAT_DATA_DIR"] = str(_resolve_under_home(home, data_raw))
    config_raw = env_first(
        None, "CATCHAT_BOTS_CONFIG", "CLAWCHAT_BOTS_CONFIG", "./bots.yaml"
    ).strip() or "./bots.yaml"
    os.environ["CATCHAT_BOTS_CONFIG"] = str(
        _resolve_under_home(home, config_raw)
    )


def resolve_config_path(
    home: Path, config: str | Path | None = None
) -> Path:
    if config is not None and str(config).strip():
        return _resolve_under_home(home, str(config).strip())
    raw = env_first(
        None, "CATCHAT_BOTS_CONFIG", "CLAWCHAT_BOTS_CONFIG", "./bots.yaml"
    ).strip() or "./bots.yaml"
    return _resolve_under_home(home, raw)


def load_runtime_config_checked(
    home: Path, config: str | Path | None = None
) -> tuple[Path, RuntimeConfig]:
    config_file = resolve_config_path(home, config)
    if not config_file.is_file():
        raise LauncherError(
            f"未找到 Bot 配置文件：{config_file}\n"
            "请先执行 ./deploy.sh 初始化，或执行 "
            "cp bots.yaml.example bots.yaml"
        )
    try:
        runtime_config = load_config(config_file)
    except Exception as exc:
        raise LauncherError(
            f"加载 Bot 配置文件失败（{config_file}）：{exc}"
        ) from exc
    bots_dir = Path(runtime_config.bots_dir).expanduser()
    if not bots_dir.is_absolute():
        bots_dir = (home / bots_dir).resolve()
    runtime_config = runtime_config.model_copy(update={"bots_dir": bots_dir})
    return config_file, runtime_config


# ---------------------------------------------------------------------------
# Terminal wake-up
# ---------------------------------------------------------------------------
def select_bot(
    runtime_config: RuntimeConfig,
    *,
    is_tty: bool | None = None,
    input_func: Callable[[str], str] | None = None,
    print_func: Callable[[str], Any] | None = None,
) -> str | None:
    bots = list(runtime_config.bots)
    if not bots:
        return None
    if len(bots) == 1:
        return bots[0].id
    interactive = bool(sys.stdin.isatty()) if is_tty is None else bool(is_tty)
    if not interactive:
        return bots[0].id
    out = print_func or print
    out("检测到多个可用 Bot：")
    for index, bot in enumerate(bots, 1):
        bio = bot.bio.strip() or "（无签名）"
        out(f"  {index}. {bot.display_name} ({bot.id}) - {bio}")
    read = input_func or input
    while True:
        try:
            raw = str(read("请选择 Bot [默认 1]: ")).strip()
        except (EOFError, KeyboardInterrupt):
            return bots[0].id
        if not raw:
            return bots[0].id
        if raw.isdigit():
            index = int(raw)
            if 1 <= index <= len(bots):
                return bots[index - 1].id
        else:
            for bot in bots:
                if raw in {bot.id, bot.account_id, bot.display_name}:
                    return bot.id
        available = ", ".join(bot.id for bot in bots)
        out(f"无效选择：{raw}。请输入序号或 Bot ID（可用：{available}）")


def run_chat(
    home: Path,
    bot_id: str | None,
    config_path: str | Path | None,
) -> int:
    config_file, runtime_config = load_runtime_config_checked(home, config_path)
    bots = list(runtime_config.bots)
    if not bots:
        print(
            "错误：配置文件中没有任何 Bot，请先在 bots.yaml 中添加 Bot。",
            file=sys.stderr,
        )
        return 1
    available = {bot.id for bot in bots}
    if bot_id:
        if bot_id not in available:
            print(
                f"错误：未找到 Bot：{bot_id}。可用 Bot："
                + ", ".join(sorted(available)),
                file=sys.stderr,
            )
            return 1
        current = bot_id
    else:
        current = select_bot(runtime_config)
        if current is None:
            print("错误：未找到可用的 Bot。", file=sys.stderr)
            return 1
    while True:
        try:
            result = asyncio.run(
                run_cli_session(current, runtime_config, mode=None, inputs=None)
            )
        except KeyboardInterrupt:
            print("\nbye")
            return 0
        except Exception as exc:  # noqa: BLE001 - clean CLI error
            print(f"错误：{exc}", file=sys.stderr)
            return 1
        switch_to = result.get("switch_to") if isinstance(result, dict) else None
        if switch_to:
            if switch_to not in available:
                print(
                    f"错误：无法切换到未配置的 Bot：{switch_to}",
                    file=sys.stderr,
                )
                return 1
            print(f"[catchat] 正在切换到 Bot：{switch_to} ({config_file})")
            current = switch_to
            continue
        return 0


# ---------------------------------------------------------------------------
# Gateway paths / helpers
# ---------------------------------------------------------------------------
def gateway_paths(home: Path) -> GatewayPaths:
    data_raw = env_first(
        None, "CATCHAT_DATA_DIR", "CLAWCHAT_DATA_DIR", "./data"
    ).strip() or "./data"
    data_dir = _resolve_under_home(home, data_raw)
    run_dir = data_dir / "run"
    logs_dir = data_dir / "logs"
    return GatewayPaths(
        home=home,
        data_dir=data_dir,
        run_dir=run_dir,
        logs_dir=logs_dir,
        server_pid=run_dir / "chat_server.pid",
        runtime_pid=run_dir / "agent_runtime.pid",
        ngrok_pid=run_dir / "ngrok.pid",
        server_log=logs_dir / "chat_server.log",
        runtime_log=logs_dir / "agent_runtime.log",
        ngrok_log=logs_dir / "ngrok.log",
    )


def _ngrok_domain() -> str:
    raw = env_first(
        None, "CATCHAT_NGROK_DOMAIN", "CLAWCHAT_NGROK_DOMAIN", ""
    ).strip()
    if not raw:
        return ""
    for prefix in ("https://", "http://"):
        if raw.lower().startswith(prefix):
            raw = raw[len(prefix) :]
    return raw.strip().strip("/")


def _explicit_public_url() -> str | None:
    raw = env_first(
        None, "CATCHAT_PUBLIC_URL", "CLAWCHAT_PUBLIC_URL", ""
    ).strip().rstrip("/")
    return raw or None


def _public_url() -> str | None:
    raw = _explicit_public_url()
    if raw:
        return raw
    domain = _ngrok_domain()
    return f"https://{domain}" if domain else None


def _configured_lan_url(
    server_port: int, home: Path | None = None
) -> str:
    source: Mapping[str, str] | None = None
    if home is not None:
        try:
            source = cli_utils.home_env(home)
        except Exception:  # noqa: BLE001
            source = None
    raw = env_first(
        source, "CATCHAT_LAN_URL", "CLAWCHAT_LAN_URL", ""
    ).strip().rstrip("/")
    if raw:
        return raw
    return f"http://{_detect_lan_ip()}:{server_port}"


def _find_ngrok_binary() -> str | None:
    configured = env_first(
        None, "CATCHAT_NGROK_BIN", "CLAWCHAT_NGROK_BIN", ""
    ).strip()
    if configured:
        candidate = Path(configured).expanduser()
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    found = shutil.which("ngrok")
    if found:
        return found
    for path in (
        Path.home() / "bin" / "ngrok",
        Path.home() / ".local" / "bin" / "ngrok",
        Path("/usr/local/bin/ngrok"),
        Path("/opt/homebrew/bin/ngrok"),
    ):
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return None


def _check_ngrok_ready(public_url: str, domain: str) -> bool:
    tunnels = _fetch_json("http://127.0.0.1:4040/api/tunnels", timeout=0.8)
    if isinstance(tunnels, dict):
        items = tunnels.get("tunnels")
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict):
                    url = str(item.get("public_url") or "")
                    if domain and domain in url:
                        return True
    try:
        with httpx.Client(timeout=2.0) as client:
            resp = client.get(
                f"{public_url.rstrip('/')}/health",
                headers={"ngrok-skip-browser-warning": "true"},
            )
            return resp.status_code == 200
    except Exception:  # noqa: BLE001 - best-effort tunnel check
        return False


def _wait_ngrok_ready(
    proc: subprocess.Popen[Any],
    public_url: str,
    domain: str,
    timeout: float = 15.0,
) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        if _check_ngrok_ready(public_url, domain):
            return True
        time.sleep(0.35)
    return False


def _chat_port() -> int:
    raw = env_first(None, "CATCHAT_PORT", "CLAWCHAT_PORT", "8787").strip() or "8787"
    try:
        return int(raw)
    except ValueError as exc:
        raise LauncherError(f"CATCHAT_PORT 必须为整数：{raw}") from exc


def _runtime_probe_endpoint(runtime_config: RuntimeConfig | None) -> str:
    if runtime_config is not None:
        host = str(runtime_config.control_host or "127.0.0.1").strip()
        if host in {"", "0.0.0.0", "::"}:
            host = "127.0.0.1"
        port = int(runtime_config.control_port or 8788)
    else:
        host = "127.0.0.1"
        raw = env_first(
            None, "CATCHAT_RUNTIME_PORT", "CLAWCHAT_RUNTIME_PORT", "8788"
        ).strip() or "8788"
        try:
            port = int(raw)
        except ValueError as exc:
            raise LauncherError(
                f"CATCHAT_RUNTIME_PORT 必须为整数：{raw}"
            ) from exc
    return f"http://{host}:{port}"


def _check_health(url: str, timeout: float = 1.0) -> bool:
    try:
        with httpx.Client(timeout=timeout, trust_env=False) as client:
            response = client.get(url)
            return response.status_code == 200
    except Exception:  # noqa: BLE001 - probe failure means unhealthy
        return False


def _health_response_is_compatible(health: Any) -> bool:
    """Reject an older unrelated v2.3 local bus that may occupy the port."""

    if not isinstance(health, Mapping):
        return False
    if "stoppedBots" in health or "botCount" in health:
        return True
    return not ("ok" in health and "pid" in health)


def _probe_runtime_health(url: str) -> bool:
    payload = _fetch_json(url)
    if isinstance(payload, Mapping):
        if not _health_response_is_compatible(payload):
            return False
        return bool(payload.get("ok", True))
    return _check_health(url)


def _fetch_json(url: str, timeout: float = 1.5) -> Any | None:
    try:
        with httpx.Client(timeout=timeout, trust_env=False) as client:
            response = client.get(url)
            if response.status_code != 200:
                return None
            return response.json()
    except Exception:  # noqa: BLE001 - optional status enhancement
        return None


def _wait_health(
    url: str, proc: subprocess.Popen[Any], timeout: float = 20.0
) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        if _check_health(url, timeout=1.0):
            return True
        time.sleep(0.25)
    return False


def _is_usable_lan_ip(ip: str) -> bool:
    return bool(ip) and not ip.startswith(
        ("127.", "169.254.", "198.18.", "198.19.")
    )


def _detect_lan_ip() -> str:
    # Prefer macOS Wi-Fi / Ethernet interface before routing table probes, so
    # TUN proxies (e.g. Clash/Surge 198.18.0.1) do not mask the real LAN IP.
    for iface in ("en0", "en1"):
        try:
            completed = subprocess.run(
                ["ipconfig", "getifaddr", iface],
                capture_output=True,
                text=True,
                check=False,
                timeout=1,
            )
            if completed.returncode == 0:
                ip = completed.stdout.strip()
                if _is_usable_lan_ip(ip):
                    return ip
        except (OSError, subprocess.SubprocessError):
            break
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(0.2)
            sock.connect(("8.8.8.8", 80))
            ip = str(sock.getsockname()[0])
            if _is_usable_lan_ip(ip):
                return ip
    except OSError:
        pass
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if _is_usable_lan_ip(ip):
            return ip
    except OSError:
        pass
    return "127.0.0.1"


def _read_pid(path: Path) -> int | None:
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not text:
        return None
    try:
        pid = int(text.split()[0])
    except (ValueError, IndexError):
        return None
    return pid if pid > 0 else None


def _write_pid(path: Path, pid: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{pid}\n", encoding="utf-8")


def _remove_pid(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _ps_command_fallback(pid: int) -> str:
    proc_cmdline = Path(f"/proc/{pid}/cmdline")
    if proc_cmdline.is_file():
        try:
            raw = proc_cmdline.read_bytes().replace(b"\x00", b" ")
            command = raw.decode("utf-8", errors="replace").strip()
            if command:
                return command
        except OSError:
            pass
    try:
        completed = subprocess.run(
            ["pgrep", "-fl", "."],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    prefix = f"{pid} "
    for line in completed.stdout.splitlines():
        if line.startswith(prefix):
            return line[len(prefix) :].strip()
    return ""


def _ps_command(pid: int) -> str:
    try:
        completed = subprocess.run(
            ["ps", "-p", str(pid), "-o", "command="],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return _ps_command_fallback(pid)
    if completed.returncode != 0:
        return ""
    return completed.stdout.strip() or _ps_command_fallback(pid)


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    try:
        completed = subprocess.run(
            ["ps", "-p", str(pid), "-o", "stat="],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return True
    if completed.returncode == 0:
        stat = completed.stdout.strip()
        if not stat or stat.startswith("Z"):
            return False
    return True


def _command_matches_kind(command: str, kind: str) -> bool:
    lowered = command.lower()
    if kind == "agent_runtime":
        markers = ("agent_runtime", "python")
    elif kind == "chat_server":
        markers = ("chat_server", "python")
    elif kind == "ngrok":
        markers = ("ngrok",)
    else:
        markers = ("agent_runtime", "chat_server", "ngrok", "python")
    return any(marker in lowered for marker in markers)


def _pid_matches(pid_file: Path, kind: str) -> int | None:
    pid = _read_pid(pid_file)
    if pid is None or not _pid_alive(pid):
        return None
    command = _ps_command(pid)
    if not command:
        return None
    if not _command_matches_kind(command, kind):
        return None
    return pid


def _terminate_pid(pid: int, timeout: float = 10.0) -> bool:
    if not _pid_alive(pid):
        return True
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return True
        time.sleep(0.1)
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        return True
    except OSError:
        pass
    kill_deadline = time.monotonic() + 2.0
    while time.monotonic() < kill_deadline:
        if not _pid_alive(pid):
            return True
        time.sleep(0.1)
    return not _pid_alive(pid)


def _try_reap_pid(pid: int) -> None:
    try:
        os.waitpid(pid, os.WNOHANG)
    except (ChildProcessError, OSError):
        pass


def _reap(proc: subprocess.Popen[Any]) -> None:
    try:
        proc.wait(timeout=2.0)
    except Exception:  # noqa: BLE001, S110 - best effort reap
        pass


def _stop_service(pid_file: Path, kind: str, label: str) -> bool:
    pid = _read_pid(pid_file)
    if pid is None:
        if pid_file.exists():
            _remove_pid(pid_file)
            print(f"[gateway] 清理无效 PID 文件：{pid_file}")
        print(f"[gateway] {label} 未在运行")
        return False
    if not _pid_alive(pid):
        _remove_pid(pid_file)
        print(f"[gateway] {label} 未在运行（已清理残留 PID 文件）")
        return False
    command = _ps_command(pid)
    if not command or not _command_matches_kind(command, kind):
        _remove_pid(pid_file)
        print(
            f"[gateway] {label} PID {pid} 命令行不匹配，"
            "跳过终止并清理残留 PID 文件"
        )
        return False
    print(f"[gateway] 正在停止 {label} (PID {pid}) ...")
    stopped = _terminate_pid(pid)
    _try_reap_pid(pid)
    _remove_pid(pid_file)
    if stopped:
        print(f"[gateway] {label} 已停止")
    else:
        print(
            f"[gateway] 警告：{label} (PID {pid}) 未能完全退出",
            file=sys.stderr,
        )
    return stopped


def _tail_lines(path: Path, count: int) -> list[str]:
    if count <= 0 or not path.is_file():
        return []
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            position = handle.tell()
            chunks: list[bytes] = []
            newlines = 0
            while position > 0 and newlines <= count:
                step = min(8192, position)
                position -= step
                handle.seek(position)
                chunk = handle.read(step)
                chunks.append(chunk)
                newlines += chunk.count(b"\n")
            data = b"".join(reversed(chunks))
    except OSError:
        return []
    return data.decode("utf-8", errors="replace").splitlines()[-count:]


def _print_log_tail(path: Path, count: int = 25) -> None:
    print(f"--- {path.name} 最后 {count} 行（{path}） ---")
    lines = _tail_lines(path, count)
    if lines:
        print("\n".join(lines))
    else:
        print("（日志为空或文件不存在）")


def _spawn_service(
    command: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    log_path: Path,
) -> subprocess.Popen[Any]:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("ab") as log_file:
        return subprocess.Popen(
            command,
            cwd=str(cwd),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )


def _print_gateway_summary(
    paths: GatewayPaths,
    server_pid: int,
    runtime_pid: int,
    server_port: int,
    control_url: str,
    *,
    public_url: str | None = None,
    ngrok_pid: int | None = None,
) -> None:
    lang = _launcher_language(paths.home)
    merged_display_env = cli_utils.home_env(paths.home)
    lan_url = _configured_lan_url(server_port, home=paths.home)
    raw_domain = env_first(
        merged_display_env,
        "CATCHAT_NGROK_DOMAIN",
        "CLAWCHAT_NGROK_DOMAIN",
        "",
    ).strip()
    for prefix in ("https://", "http://"):
        if raw_domain.lower().startswith(prefix):
            raw_domain = raw_domain[len(prefix) :]
    ngrok_domain = raw_domain.strip().strip("/")
    ngrok_url = f"https://{ngrok_domain}" if ngrok_domain else None
    explicit_public = (
        env_first(
            merged_display_env,
            "CATCHAT_PUBLIC_URL",
            "CLAWCHAT_PUBLIC_URL",
            "",
        )
        .strip()
        .rstrip("/")
        or None
    )
    if not public_url:
        public_url = explicit_public or ngrok_url
    print()
    print("==============================================================")
    print(" CatChat v2 网关运行摘要")
    print(f"  本机 API 地址     : http://127.0.0.1:{server_port}")
    print(f"  {cli_t(lang, 'launcher.status.lan', url=lan_url).strip()}")
    if ngrok_url:
        print(
            f"  {cli_t(lang, 'launcher.status.ngrok', url=ngrok_url).strip()}"
        )
    if public_url and (
        not ngrok_url
        or public_url.rstrip("/") != ngrok_url.rstrip("/")
    ):
        print(f"  公网穿透地址     : {public_url}")
    if explicit_public and explicit_public != public_url:
        print(f"  公网地址         : {explicit_public}")
    print(f"  控制总线地址     : {control_url}")
    print(f"  chat_server PID  : {server_pid}")
    print(f"  agent_runtime PID: {runtime_pid}")
    if ngrok_pid is not None:
        print(f"  ngrok PID        : {ngrok_pid}")
    print(f"  chat_server 日志 : {paths.server_log}")
    print(f"  agent_runtime日志: {paths.runtime_log}")
    if ngrok_pid is not None:
        print(f"  ngrok 日志       : {paths.ngrok_log}")
    print("  常用命令         : catchat status | catchat stop")
    print("  提示：输入 `catchat` 随时唤醒终端版（热附着共享单 Session）")
    print("==============================================================")


def _start_ngrok_if_configured(
    home: Path,
    paths: GatewayPaths,
    server_port: int,
    child_env: dict[str, str],
) -> int | None:
    domain = _ngrok_domain()
    if not domain:
        return None
    existing_ngrok = _pid_matches(paths.ngrok_pid, "ngrok")
    if existing_ngrok is not None:
        return existing_ngrok
    ngrok_bin = _find_ngrok_binary()
    if not ngrok_bin:
        print(
            f"[gateway] 警告：已配置 CATCHAT_NGROK_DOMAIN={domain}，"
            "但未找到 ngrok 可执行文件，跳过内网穿透启动。",
            file=sys.stderr,
        )
        return None
    public_url = f"https://{domain}"
    print(f"[gateway] 启动 ngrok 内网穿透（{public_url} -> 127.0.0.1:{server_port}）...")
    try:
        ngrok_proc = _spawn_service(
            [
                ngrok_bin,
                "http",
                str(server_port),
                "--url",
                public_url,
                "--log",
                "stdout",
            ],
            cwd=home,
            env=child_env,
            log_path=paths.ngrok_log,
        )
    except OSError as exc:
        print(f"[gateway] 警告：无法启动 ngrok：{exc}", file=sys.stderr)
        return None
    _write_pid(paths.ngrok_pid, ngrok_proc.pid)
    if not _wait_ngrok_ready(ngrok_proc, public_url, domain, timeout=15.0):
        exited = ngrok_proc.poll() is not None
        print(
            "[gateway] 警告：ngrok 隧道"
            + ("提前退出" if exited else "暂未就绪（本地网关仍可正常使用）")
            + "。",
            file=sys.stderr,
        )
        _print_log_tail(paths.ngrok_log, count=15)
        if exited:
            _reap(ngrok_proc)
            _remove_pid(paths.ngrok_pid)
            return None
    return ngrok_proc.pid


# ---------------------------------------------------------------------------
# Gateway commands
# ---------------------------------------------------------------------------
def _gateway_start(
    home: Path, config_path: str | Path | None = None
) -> int:
    config_file, runtime_config = load_runtime_config_checked(home, config_path)
    paths = gateway_paths(home)
    paths.run_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    server_port = _chat_port()
    server_health = f"http://127.0.0.1:{server_port}/health"
    control_url = _runtime_probe_endpoint(runtime_config)
    runtime_health = f"{control_url}/local/health"

    existing_server = _pid_matches(paths.server_pid, "chat_server")
    existing_runtime = _pid_matches(paths.runtime_pid, "agent_runtime")
    existing_ngrok = _pid_matches(paths.ngrok_pid, "ngrok")
    server_healthy = _check_health(server_health)
    runtime_healthy = _probe_runtime_health(runtime_health)
    public_url = _public_url()
    if (
        existing_server is not None
        and existing_runtime is not None
        and server_healthy
        and runtime_healthy
    ):
        child_env = os.environ.copy()
        ngrok_pid = existing_ngrok
        if _ngrok_domain() and ngrok_pid is None:
            ngrok_pid = _start_ngrok_if_configured(
                home, paths, server_port, child_env
            )
        print("[gateway] CatChat 网关已在运行。")
        _print_gateway_summary(
            paths,
            existing_server,
            existing_runtime,
            server_port,
            control_url,
            public_url=public_url,
            ngrok_pid=ngrok_pid,
        )
        return 0

    if (
        existing_server is not None
        or existing_runtime is not None
        or existing_ngrok is not None
        or paths.server_pid.exists()
        or paths.runtime_pid.exists()
        or paths.ngrok_pid.exists()
    ):
        print("[gateway] 检测到残留进程或 PID 文件，先清理后重新启动...")
        _gateway_stop(home)

    child_env = os.environ.copy()
    child_env["CATCHAT_DATA_DIR"] = str(paths.data_dir)
    child_env["CATCHAT_BOTS_CONFIG"] = str(config_file)
    child_env.setdefault("PYTHONUNBUFFERED", "1")

    print(f"[gateway] 启动 chat_server（端口 {server_port}）...")
    try:
        server_proc = _spawn_service(
            [sys.executable, "-m", "chat_server"],
            cwd=home,
            env=child_env,
            log_path=paths.server_log,
        )
    except OSError as exc:
        print(f"错误：无法启动 chat_server：{exc}", file=sys.stderr)
        return 1
    _write_pid(paths.server_pid, server_proc.pid)
    if not _wait_health(server_health, server_proc, timeout=20.0):
        exited_early = server_proc.poll() is not None
        if not exited_early:
            _terminate_pid(server_proc.pid, timeout=5.0)
        _reap(server_proc)
        _remove_pid(paths.server_pid)
        reason = "提前退出" if exited_early else "健康检查超时（20 秒）"
        print(f"错误：chat_server {reason}。", file=sys.stderr)
        _print_log_tail(paths.server_log)
        return 1

    print(f"[gateway] 启动 agent_runtime（配置：{config_file}）...")
    try:
        runtime_proc = _spawn_service(
            [
                sys.executable,
                "-m",
                "agent_runtime",
                "--config",
                str(config_file),
            ],
            cwd=home,
            env=child_env,
            log_path=paths.runtime_log,
        )
    except OSError as exc:
        print(f"错误：无法启动 agent_runtime：{exc}", file=sys.stderr)
        _stop_service(paths.server_pid, "chat_server", "chat_server")
        _reap(server_proc)
        return 1
    _write_pid(paths.runtime_pid, runtime_proc.pid)
    if not _wait_health(runtime_health, runtime_proc, timeout=20.0):
        exited_early = runtime_proc.poll() is not None
        if not exited_early:
            _terminate_pid(runtime_proc.pid, timeout=5.0)
        _reap(runtime_proc)
        _remove_pid(paths.runtime_pid)
        print(
            "错误：agent_runtime 启动失败或健康检查超时（20 秒）。",
            file=sys.stderr,
        )
        if exited_early:
            print(
                "提示：可能是 session.lock 被终端独立直启占用或配置有误。",
                file=sys.stderr,
            )
        _print_log_tail(paths.runtime_log)
        print("[gateway] 正在回滚停止刚启动的 chat_server ...")
        _stop_service(paths.server_pid, "chat_server", "chat_server")
        _reap(server_proc)
        return 1

    ngrok_pid = _start_ngrok_if_configured(home, paths, server_port, child_env)
    print("[gateway] CatChat 网关启动成功。")
    _print_gateway_summary(
        paths,
        server_proc.pid,
        runtime_proc.pid,
        server_port,
        control_url,
        public_url=public_url,
        ngrok_pid=ngrok_pid,
    )
    return 0


def _gateway_stop(home: Path) -> int:
    paths = gateway_paths(home)
    ngrok_stopped = False
    if paths.ngrok_pid.exists() or _ngrok_domain():
        ngrok_stopped = _stop_service(paths.ngrok_pid, "ngrok", "ngrok 隧道")
    runtime_stopped = _stop_service(
        paths.runtime_pid, "agent_runtime", "agent_runtime"
    )
    server_stopped = _stop_service(
        paths.server_pid, "chat_server", "chat_server"
    )
    if not ngrok_stopped and not runtime_stopped and not server_stopped:
        print("[gateway] CatChat 网关当前未在运行。")
    return 0


def _gateway_restart(
    home: Path, config_path: str | Path | None = None
) -> int:
    _purge_trash_before_start(home)
    print("[gateway] 重启 CatChat 网关...")
    _gateway_stop(home)
    return _gateway_start(home, config_path)


def _gateway_status(
    home: Path, config_path: str | Path | None = None
) -> int:
    runtime_config: RuntimeConfig | None = None
    config_file = resolve_config_path(home, config_path)
    if config_path is not None:
        _, runtime_config = load_runtime_config_checked(home, config_path)
    elif config_file.is_file():
        try:
            _, runtime_config = load_runtime_config_checked(home, None)
        except LauncherError as exc:
            print(f"警告：{exc}", file=sys.stderr)
    paths = gateway_paths(home)
    server_port = _chat_port()
    control_url = _runtime_probe_endpoint(runtime_config)
    server_health_url = f"http://127.0.0.1:{server_port}/health"
    runtime_health_url = f"{control_url}/local/health"
    server_pid = _pid_matches(paths.server_pid, "chat_server")
    runtime_pid = _pid_matches(paths.runtime_pid, "agent_runtime")
    ngrok_pid = _pid_matches(paths.ngrok_pid, "ngrok")
    server_healthy = _check_health(server_health_url)
    runtime_healthy = _probe_runtime_health(runtime_health_url)
    merged_display_env = cli_utils.home_env(home)
    ngrok_domain = (
        env_first(
            merged_display_env,
            "CATCHAT_NGROK_DOMAIN",
            "CLAWCHAT_NGROK_DOMAIN",
            "",
        )
        .strip()
    )
    for prefix in ("https://", "http://"):
        if ngrok_domain.lower().startswith(prefix):
            ngrok_domain = ngrok_domain[len(prefix) :]
    ngrok_domain = ngrok_domain.strip().strip("/")
    ngrok_url = f"https://{ngrok_domain}" if ngrok_domain else None
    explicit_public = (
        env_first(
            merged_display_env,
            "CATCHAT_PUBLIC_URL",
            "CLAWCHAT_PUBLIC_URL",
            "",
        )
        .strip()
        .rstrip("/")
        or None
    )
    public_url = explicit_public or ngrok_url
    lan_url = _configured_lan_url(server_port, home=home)
    lang = _launcher_language(home)

    print("CatChat v2 网关状态：")
    print(
        "  chat_server   : "
        + ("运行中" if server_pid else "未运行")
        + (f" (PID {server_pid})" if server_pid else "")
    )
    print(
        "    健康探测    : "
        + ("健康" if server_healthy else "不可用")
        + f" ({server_health_url})"
    )
    print(
        "  agent_runtime : "
        + ("运行中" if runtime_pid else "未运行")
        + (f" (PID {runtime_pid})" if runtime_pid else "")
    )
    print(
        "    健康探测    : "
        + ("健康" if runtime_healthy else "不可用")
        + f" ({runtime_health_url})"
    )
    if ngrok_domain or ngrok_pid is not None:
        print(
            "  ngrok 隧道    : "
            + ("运行中" if ngrok_pid else "未运行")
            + (f" (PID {ngrok_pid})" if ngrok_pid else "")
        )
    print(f"  本机 API 地址 : http://127.0.0.1:{server_port}")
    print(
        f"  {cli_t(lang, 'launcher.status.lan', url=lan_url).strip()}"
    )
    if ngrok_url:
        print(
            f"  {cli_t(lang, 'launcher.status.ngrok', url=ngrok_url).strip()}"
        )
    if public_url and (
        not ngrok_url
        or public_url.rstrip("/") != ngrok_url.rstrip("/")
    ):
        print(f"  公网穿透地址 : {public_url}")
    if explicit_public and explicit_public != public_url:
        print(f"  公网地址     : {explicit_public}")
    print(f"  控制总线     : {control_url}")
    print("  在线 Bot：")
    bots_list: list[Any] = []
    if runtime_healthy:
        online = _fetch_json(f"{control_url}/local/bots")
        if isinstance(online, dict) and isinstance(online.get("bots"), list):
            bots_list = online["bots"]
    if bots_list:
        for item in bots_list:
            if not isinstance(item, dict):
                continue
            bot_id = item.get("id") or item.get("botId") or ""
            name = item.get("displayName") or bot_id
            epoch = item.get("epochId", 0)
            try:
                rate = float(item.get("cacheHitRate", 0.0) or 0.0)
            except (TypeError, ValueError):
                rate = 0.0
            print(
                f"    - {bot_id} ({name}) epoch={epoch} "
                f"cacheHitRate={rate:.4f}"
            )
    else:
        print("    （暂无运行中的 Bot）")
    print("  日志路径：")
    print(f"    chat_server  : {paths.server_log}")
    print(f"    agent_runtime: {paths.runtime_log}")
    if ngrok_domain or ngrok_pid is not None or paths.ngrok_log.is_file():
        print(f"    ngrok        : {paths.ngrok_log}")
    ok = bool(
        server_pid and runtime_pid and server_healthy and runtime_healthy
    )
    return 0 if ok else 1


def _gateway_logs(
    home: Path,
    target: str,
    lines: int,
    follow: bool,
) -> int:
    paths = gateway_paths(home)
    if target == "server":
        selected = [("chat_server", paths.server_log)]
    elif target == "runtime":
        selected = [("agent_runtime", paths.runtime_log)]
    elif target == "ngrok":
        selected = [("ngrok", paths.ngrok_log)]
    elif target == "all":
        selected = [
            ("chat_server", paths.server_log),
            ("agent_runtime", paths.runtime_log),
        ]
        if _ngrok_domain() or paths.ngrok_log.is_file():
            selected.append(("ngrok", paths.ngrok_log))
    else:
        raise LauncherError(
            f"未知日志目标：{target}（可选：server、runtime、ngrok、all）"
        )
    if not follow:
        for label, path in selected:
            print(f"==> {label} ({path}) <==")
            if not path.is_file():
                print("（日志文件不存在）")
                continue
            tail = _tail_lines(path, lines)
            if tail:
                print("\n".join(tail))
            else:
                print("（日志为空）")
        return 0
    existing: list[tuple[str, Path]] = []
    for label, path in selected:
        if path.is_file():
            existing.append((label, path))
        else:
            print(f"日志文件不存在：{path}")
    if not existing:
        return 1
    for label, path in existing:
        print(f"==> {label} ({path}) <==", flush=True)
        tail = _tail_lines(path, lines)
        if tail:
            print("\n".join(tail), flush=True)
    offsets = {path: path.stat().st_size for _, path in existing}
    try:
        while True:
            for _, path in existing:
                try:
                    size = path.stat().st_size
                except OSError:
                    continue
                last = offsets.get(path, 0)
                if size < last:
                    last = 0
                if size <= last:
                    continue
                try:
                    with path.open("rb") as handle:
                        handle.seek(last)
                        data = handle.read()
                        offsets[path] = handle.tell()
                except OSError:
                    continue
                if data:
                    sys.stdout.write(
                        data.decode("utf-8", errors="replace")
                    )
                    sys.stdout.flush()
            time.sleep(0.25)
    except KeyboardInterrupt:
        print("\n已停止跟踪日志。")
        return 0


def _gateway_bots(
    home: Path, config_path: str | Path | None = None
) -> int:
    config_file, runtime_config = load_runtime_config_checked(home, config_path)
    control_url = _runtime_probe_endpoint(runtime_config)
    health_payload = _fetch_json(f"{control_url}/local/health")
    incompatible = (
        isinstance(health_payload, Mapping)
        and not _health_response_is_compatible(health_payload)
    )
    online = (
        None
        if incompatible
        else _fetch_json(f"{control_url}/local/bots")
    )
    runtime_by_id: dict[str, dict[str, Any]] = {}
    if isinstance(online, dict) and isinstance(online.get("bots"), list):
        for item in online["bots"]:
            if isinstance(item, dict) and item.get("id"):
                runtime_by_id[str(item["id"])] = item
    stopped_ids: set[str] = set()
    lang = _launcher_language(home)
    print(f"配置的 Bot（{config_file}）：")
    trash_entries = list_trashed_bots(home)
    if not runtime_config.bots:
        print("  （暂无配置的 Bot）")
        if trash_entries:
            print(
                cli_t(
                    lang,
                    "launcher.bots.trash_count",
                    count=len(trash_entries),
                )
            )
        return 0
    for bot in runtime_config.bots:
        info = runtime_by_id.get(bot.id)
        suffix = ""
        if info is not None:
            epoch = info.get("epochId", 0)
            try:
                rate = float(info.get("cacheHitRate", 0.0) or 0.0)
            except (TypeError, ValueError):
                rate = 0.0
            suffix = (
                f" | 运行中 epoch={epoch} cacheHitRate={rate:.4f}"
            )
        elif not bool(getattr(bot, "enabled", True)) or bot.id in stopped_ids:
            suffix = cli_t(lang, "launcher.bots.stopped")
        bio = bot.bio.strip() or "（无签名）"
        print(f"- {bot.display_name} ({bot.id}) - {bio}{suffix}")
    if trash_entries:
        print(
            cli_t(
                lang,
                "launcher.bots.trash_count",
                count=len(trash_entries),
            )
        )
    return 0


# ---------------------------------------------------------------------------
# catchat update — lossless fast-forward self-update
# ---------------------------------------------------------------------------
def _git(
    home: Path, *args: str, timeout: float = 120.0
) -> subprocess.CompletedProcess[str]:
    command = ["git", "-C", str(home), *args]
    try:
        return subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except FileNotFoundError:
        return subprocess.CompletedProcess(
            command, 127, "", "未找到 git 可执行文件"
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return subprocess.CompletedProcess(command, 1, "", str(exc))


def _is_git_repo_root(home: Path) -> bool:
    probe = _git(home, "rev-parse", "--is-inside-work-tree")
    if probe.returncode != 0 or probe.stdout.strip().lower() != "true":
        return False
    top = _git(home, "rev-parse", "--show-toplevel")
    if top.returncode == 0 and top.stdout.strip():
        try:
            return Path(top.stdout.strip()).resolve() == home.resolve()
        except OSError:
            return True
    return True


def _gateway_is_running(home: Path) -> bool:
    paths = gateway_paths(home)
    if _pid_matches(paths.server_pid, "chat_server") or _pid_matches(
        paths.runtime_pid, "agent_runtime"
    ):
        return True
    for pid_file in (paths.server_pid, paths.runtime_pid):
        pid = _read_pid(pid_file)
        if pid is not None and _pid_alive(pid):
            return True
    return False


def _parse_update_args(args: Sequence[str]) -> dict[str, Any]:
    options: dict[str, Any] = {
        "check": False,
        "no_restart": False,
        "branch": None,
        "remote": None,
        "help": False,
    }
    branch_explicit = False
    index = 0
    while index < len(args):
        arg = args[index]
        if arg in {"-h", "--help"}:
            options["help"] = True
            return options
        if arg == "--check":
            options["check"] = True
            index += 1
            continue
        if arg == "--no-restart":
            options["no_restart"] = True
            index += 1
            continue
        if arg in {"--branch", "-b"}:
            if index + 1 >= len(args):
                raise LauncherError("--branch 需要一个分支名")
            options["branch"] = args[index + 1].strip()
            branch_explicit = True
            index += 2
            continue
        if arg.startswith("--branch="):
            options["branch"] = arg.split("=", 1)[1].strip()
            branch_explicit = True
            index += 1
            continue
        if arg == "--remote":
            if index + 1 >= len(args):
                raise LauncherError("--remote 需要一个 URL 或远端名")
            options["remote"] = args[index + 1].strip()
            index += 2
            continue
        if arg.startswith("--remote="):
            options["remote"] = arg.split("=", 1)[1].strip()
            index += 1
            continue
        raise LauncherError(
            f"未知参数：{arg}\n"
            "用法：catchat update [--check] [--no-restart] "
            "[--branch <branch>] [--remote <url>]"
        )
    if branch_explicit and not options["branch"]:
        raise LauncherError("--branch 不能为空")
    return options


def _wrapper_script(home: Path, entry: Path | str) -> str:
    lines = [
        "#!/usr/bin/env bash",
        "set -euo pipefail",
        "unset PYTHONPATH",
        "unset PYTHONHOME",
        f'export CATCHAT_HOME="{home.resolve()}"',
        f'exec "{entry}" "$@"',
    ]
    return "\n".join(lines) + "\n"


def _wrapper_points_to_home(content: str, home_text: str) -> bool:
    return any(
        marker in content
        for marker in (
            f'export CATCHAT_HOME="{home_text}"',
            f"export CATCHAT_HOME='{home_text}'",
            f"export CATCHAT_HOME={home_text}",
            f'CATCHAT_HOME="{home_text}"',
            f'export CLAWCHAT_HOME="{home_text}"',
            f"export CLAWCHAT_HOME='{home_text}'",
            f"export CLAWCHAT_HOME={home_text}",
            f'CLAWCHAT_HOME="{home_text}"',
        )
    )


def _refresh_bin_wrappers(home: Path) -> list[str]:
    raw_bin_dir = env_first(
        None, "CATCHAT_BIN_DIR", "CLAWCHAT_BIN_DIR", ""
    ).strip()
    bin_dir = (
        Path(raw_bin_dir).expanduser()
        if raw_bin_dir
        else Path.home() / ".local" / "bin"
    )
    home_path = home.resolve()
    home_text = str(home_path)
    legacy_wrapper = bin_dir / "clawchat"
    if legacy_wrapper.is_file():
        try:
            legacy_content = legacy_wrapper.read_text(encoding="utf-8")
        except OSError:
            legacy_content = None
        if legacy_content is not None and _wrapper_points_to_home(
            legacy_content, home_text
        ):
            try:
                legacy_wrapper.unlink()
                print(
                    "[update] 已清理旧 clawchat 兼容别名包装脚本："
                    f"{legacy_wrapper}"
                )
            except OSError:
                pass

    catchat_wrapper = bin_dir / "catchat"
    if not catchat_wrapper.is_file():
        return []
    try:
        existing = catchat_wrapper.read_text(encoding="utf-8")
    except OSError:
        return []
    if not _wrapper_points_to_home(existing, home_text):
        return []
    catchat_entry = home_path / ".venv" / "bin" / "catchat"
    if not catchat_entry.is_file():
        legacy_entry = home_path / ".venv" / "bin" / "clawchat"
        if legacy_entry.is_file():
            catchat_entry = legacy_entry
    try:
        bin_dir.mkdir(parents=True, exist_ok=True)
        mode = catchat_wrapper.stat().st_mode | 0o111
        catchat_wrapper.write_text(
            _wrapper_script(home, catchat_entry),
            encoding="utf-8",
        )
        os.chmod(catchat_wrapper, mode)
    except OSError:
        return []
    return [str(catchat_wrapper)]


# Backwards-compatible private alias for older callers.
_refresh_update_wrappers = _refresh_bin_wrappers


def _sync_update_dependencies(home: Path) -> None:
    skip = env_first(
        None, "CATCHAT_SKIP_DEP_SYNC", "CLAWCHAT_SKIP_DEP_SYNC", ""
    ).strip().lower()
    if skip in {"1", "true", "yes", "on"}:
        print("[update] 已跳过依赖同步（CATCHAT_SKIP_DEP_SYNC）")
        return
    if not (home / "pyproject.toml").is_file():
        print("[update] 提示：未找到 pyproject.toml，跳过依赖同步")
        return
    uv_bin = shutil.which("uv")
    if not uv_bin:
        print(
            "[update] 提示：未找到 uv，跳过依赖同步；"
            "请稍后手动执行 uv sync --extra dev"
        )
        return
    print("[update] 同步 Python 依赖（uv sync --extra dev）...")
    try:
        result = subprocess.run(
            [uv_bin, "sync", "--extra", "dev"],
            cwd=str(home),
            capture_output=True,
            text=True,
            check=False,
            timeout=300,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(
            f"[update] 警告：依赖同步无法执行：{exc}；"
            "请稍后手动执行 uv sync --extra dev",
            file=sys.stderr,
        )
        return
    if result.returncode != 0:
        print(
            "[update] 警告：依赖同步失败，"
            "请稍后手动执行 uv sync --extra dev",
            file=sys.stderr,
        )
        tail_lines = (result.stderr or result.stdout or "").strip().splitlines()
        for line in tail_lines[-5:]:
            print(f"  {line}", file=sys.stderr)
        return
    print("[update] 依赖已同步")


def _handle_update(home: Path, args: Sequence[str]) -> int:
    options = _parse_update_args(args)
    if options["help"]:
        print(UPDATE_HELP_TEXT)
        return 0
    if shutil.which("git") is None:
        print(
            "错误：未找到 git，无法执行 catchat update；"
            "请先安装 Git 后重试。",
            file=sys.stderr,
        )
        return 1
    if not _is_git_repo_root(home):
        print(
            f"错误：{home} 不是合法的 Git 仓库根目录 "
            "(git rev-parse --is-inside-work-tree 校验失败)。\n"
            "请确认已通过 git clone 获取 CatChat 源码，或改从项目仓库目录执行。",
            file=sys.stderr,
        )
        return 1

    dirty = _git(home, "status", "--porcelain", "--untracked-files=no")
    if dirty.returncode != 0:
        print(
            "错误：无法检查 Git 工作区状态："
            f"{dirty.stderr.strip() or dirty.stdout.strip()}",
            file=sys.stderr,
        )
        return 1
    if dirty.stdout.strip():
        print(
            "错误：检测到已跟踪源码文件存在未提交本地修改，"
            "为避免覆盖已安全中止更新：",
            file=sys.stderr,
        )
        for line in dirty.stdout.strip().splitlines():
            print(f"  {line}", file=sys.stderr)
        print(
            "请先执行 git stash 或 git commit 提交本地修改后，"
            "再重新运行 catchat update。",
            file=sys.stderr,
        )
        return 1

    if not options["check"]:
        head_ref = _git(home, "symbolic-ref", "-q", "HEAD")
        if head_ref.returncode != 0 or not head_ref.stdout.strip():
            print(
                "错误：当前仓库处于 detached HEAD（游离 HEAD）状态，"
                "无法安全执行 catchat update。",
                file=sys.stderr,
            )
            print(
                "请先执行 git checkout main（或目标分支）后再重新运行 "
                "catchat update。",
                file=sys.stderr,
            )
            return 1

    remote = options["remote"]
    if not remote:
        origin = _git(home, "remote", "get-url", "origin")
        if origin.returncode == 0 and origin.stdout.strip():
            remote = origin.stdout.strip()
        else:
            remote = (
                env_first(
                    None,
                    "CATCHAT_UPDATE_REMOTE",
                    "CLAWCHAT_UPDATE_REMOTE",
                    "",
                ).strip()
                or DEFAULT_UPDATE_REMOTE
            )
    branch = str(options["branch"] or "").strip()
    if not branch:
        current_branch = _git(home, "symbolic-ref", "--short", "-q", "HEAD")
        if current_branch.returncode == 0 and current_branch.stdout.strip():
            branch = current_branch.stdout.strip()
        else:
            branch = DEFAULT_UPDATE_BRANCH
    was_running = _gateway_is_running(home)
    old_head = _git(home, "rev-parse", "--short", "HEAD")
    if old_head.returncode != 0 or not old_head.stdout.strip():
        print(
            "错误：无法读取当前 Git 版本："
            f"{old_head.stderr.strip() or old_head.stdout.strip()}",
            file=sys.stderr,
        )
        return 1
    old_hash = old_head.stdout.strip()

    print(f"[update] 正在从 {remote} 拉取分支 {branch}...")
    fetched = _git(home, "fetch", remote, branch, timeout=180.0)
    if fetched.returncode != 0:
        detail = fetched.stderr.strip() or fetched.stdout.strip()
        print(
            f"错误：git fetch {remote} {branch} 失败：{detail}",
            file=sys.stderr,
        )
        return 1
    remote_head = _git(home, "rev-parse", "--short", "FETCH_HEAD")
    if remote_head.returncode != 0 or not remote_head.stdout.strip():
        print("错误：无法读取远端 FETCH_HEAD 版本", file=sys.stderr)
        return 1
    remote_hash = remote_head.stdout.strip()
    divergence = _git(
        home, "rev-list", "--left-right", "--count", "HEAD...FETCH_HEAD"
    )
    if divergence.returncode != 0:
        print(
            "错误：无法比较本地与远端提交："
            f"{divergence.stderr.strip() or divergence.stdout.strip()}",
            file=sys.stderr,
        )
        return 1
    parts = divergence.stdout.split()
    try:
        ahead = int(parts[0]) if len(parts) >= 1 else 0
        behind = int(parts[1]) if len(parts) >= 2 else 0
    except ValueError:
        print(
            f"错误：无法解析提交差异输出：{divergence.stdout.strip()}",
            file=sys.stderr,
        )
        return 1
    log_result = _git(home, "log", "--oneline", "HEAD..FETCH_HEAD")
    commits = [
        line.strip()
        for line in (log_result.stdout or "").splitlines()
        if line.strip()
    ]

    if behind == 0:
        print(f"[update] 当前版本：{old_hash}")
        print("[update] 已是最新版本，无需更新。")
        return 0
    if options["check"]:
        print(f"[update] 当前版本：{old_hash}")
        print(f"[update] 远端版本：{remote_hash}")
        print(f"[update] 可更新提交（{len(commits)} 个）：")
        for line in commits:
            print(f"  {line}")
        print(
            "[update] --check 模式：仅检查更新，不修改仓库、不重启服务。"
        )
        return 0
    if ahead > 0 and behind > 0:
        print(
            "错误：本地分支与远端已分叉 "
            f"（ahead={ahead}, behind={behind}），无法安全快进合并。",
            file=sys.stderr,
        )
        print(
            "请手动处理本地提交与远端差异（例如 git pull --rebase "
            "或手动合并）后再运行 catchat update。",
            file=sys.stderr,
        )
        return 1

    print(
        f"[update] 正在无损快进合并：{old_hash} -> {remote_hash} "
        f"（{len(commits)} 个提交）..."
    )
    merged = _git(home, "merge", "--ff-only", "FETCH_HEAD", timeout=180.0)
    if merged.returncode != 0:
        detail = merged.stderr.strip() or merged.stdout.strip()
        print(
            f"错误：git merge --ff-only FETCH_HEAD 失败：{detail}",
            file=sys.stderr,
        )
        print(
            "已安全中止，未执行任何破坏性操作；请手动检查仓库状态。",
            file=sys.stderr,
        )
        return 1
    new_head = _git(home, "rev-parse", "--short", "HEAD")
    new_hash = (
        new_head.stdout.strip()
        if new_head.returncode == 0 and new_head.stdout.strip()
        else remote_hash
    )

    _sync_update_dependencies(home)
    refreshed = _refresh_bin_wrappers(home)
    if refreshed:
        print("[update] 已刷新包装脚本：" + "、".join(refreshed))

    restart_failed = False
    if was_running and not options["no_restart"]:
        print("[update] 更新前网关正在运行，正在自动优雅重启...")
        restart_code = _gateway_restart(home)
        if restart_code == 0:
            restart_note = "已自动重启并通过健康检查"
        else:
            restart_failed = True
            restart_note = (
                f"自动重启失败（退出码 {restart_code}），"
                "请检查日志并手动执行 catchat restart"
            )
            print(f"[update] 警告：{restart_note}", file=sys.stderr)
    elif was_running and options["no_restart"]:
        restart_note = (
            "更新前网关正在运行；已按 --no-restart 跳过重启，"
            "当前服务仍为旧版本，请稍后手动执行 catchat restart"
        )
        print(f"[update] {restart_note}")
    else:
        restart_note = "更新前网关未运行，未自动启动；可执行 catchat start 启动"
        print(f"[update] {restart_note}")

    print()
    print("==============================================================")
    print(" CatChat 更新完成")
    print(f" 更新前版本 : {old_hash}")
    print(f" 更新后版本 : {new_hash}")
    print(f" 更新提交数 : {len(commits)} 个")
    if commits:
        print(" 更新提交   :")
        for line in commits:
            print(f"   - {line}")
    print(" 数据配置   : .env / bots.yaml / data/ / bots/ 已完整保留（零丢失）")
    print(f" 服务状态   : {restart_note}")
    print("==============================================================")
    return 1 if restart_failed else 0


# ---------------------------------------------------------------------------
# Argument parsing / routing
# ---------------------------------------------------------------------------
def _parse_config_only_args(
    args: Sequence[str], usage: str
) -> tuple[str | None, bool]:
    config_path: str | None = None
    index = 0
    while index < len(args):
        arg = args[index]
        if arg in {"-h", "--help"}:
            return None, True
        if arg in {"--config", "-c"}:
            if index + 1 >= len(args):
                raise LauncherError(f"{usage} 缺少 --config 参数值")
            config_path = args[index + 1]
            index += 2
            continue
        if arg.startswith(("--config=", "-c=")):
            config_path = arg.split("=", 1)[1]
            index += 1
            continue
        raise LauncherError(f"未知参数：{arg}\n用法：{usage}")
    return config_path, False


def _parse_chat_args(
    args: Sequence[str], preset_bot: str | None = None
) -> tuple[str | None, str | None, bool]:
    bot_id = preset_bot
    config_path: str | None = None
    index = 0
    while index < len(args):
        arg = args[index]
        if arg in {"-h", "--help"}:
            return None, None, True
        if arg in {"--bot", "-b"}:
            if index + 1 >= len(args):
                raise LauncherError("--bot 需要一个 Bot ID")
            bot_id = args[index + 1]
            index += 2
            continue
        if arg.startswith(("--bot=", "-b=")):
            bot_id = arg.split("=", 1)[1]
            index += 1
            continue
        if arg in {"--config", "-c"}:
            if index + 1 >= len(args):
                raise LauncherError("--config 需要一个配置文件路径")
            config_path = args[index + 1]
            index += 2
            continue
        if arg.startswith(("--config=", "-c=")):
            config_path = arg.split("=", 1)[1]
            index += 1
            continue
        if arg.startswith("-"):
            raise LauncherError(f"未知参数：{arg}")
        if bot_id is None:
            bot_id = arg
        else:
            raise LauncherError(f"多余的参数：{arg}")
        index += 1
    return bot_id, config_path, False


def _parse_logs_args(
    args: Sequence[str],
) -> tuple[str, int, bool, bool]:
    target = "all"
    lines = 50
    follow = False
    target_set = False
    index = 0
    while index < len(args):
        arg = args[index]
        if arg in {"-h", "--help"}:
            return "all", 50, False, True
        if arg in {"-n", "--lines"}:
            if index + 1 >= len(args):
                raise LauncherError("--lines 需要一个正整数")
            raw = args[index + 1]
            index += 2
            try:
                lines = int(raw)
            except ValueError as exc:
                raise LauncherError(f"--lines 必须为整数：{raw}") from exc
            if lines <= 0:
                raise LauncherError("--lines 必须大于 0")
            continue
        if arg.startswith("--lines=") or (
            arg.startswith("-n") and len(arg) > 2
        ):
            raw = arg.split("=", 1)[1] if "=" in arg else arg[2:]
            index += 1
            try:
                lines = int(raw)
            except ValueError as exc:
                raise LauncherError(f"--lines 必须为整数：{raw}") from exc
            if lines <= 0:
                raise LauncherError("--lines 必须大于 0")
            continue
        if arg in {"-f", "--follow"}:
            follow = True
            index += 1
            continue
        if arg.startswith("-"):
            raise LauncherError(f"未知参数：{arg}")
        if arg not in {"server", "runtime", "ngrok", "all"}:
            raise LauncherError(
                f"未知日志目标：{arg}（可选：server、runtime、ngrok、all）"
            )
        if target_set:
            raise LauncherError("只能指定一个日志目标")
        target = arg
        target_set = True
        index += 1
    return target, lines, follow, False


def _handle_gateway(home: Path, args: Sequence[str]) -> int:
    if not args or args[0] in {"-h", "--help", "help"}:
        print(GATEWAY_HELP_TEXT)
        return 0
    subcommand = args[0]
    rest = args[1:]
    if subcommand == "start":
        config_path, help_requested = _parse_config_only_args(
            rest, "catchat gateway start [--config <path>]"
        )
        if help_requested:
            print(GATEWAY_HELP_TEXT)
            return 0
        _purge_trash_before_start(home)
        return _gateway_start(home, config_path)
    if subcommand == "stop":
        _config_path, help_requested = _parse_config_only_args(
            rest, "catchat gateway stop"
        )
        if help_requested:
            print(GATEWAY_HELP_TEXT)
            return 0
        return _gateway_stop(home)
    if subcommand == "restart":
        config_path, help_requested = _parse_config_only_args(
            rest, "catchat gateway restart [--config <path>]"
        )
        if help_requested:
            print(GATEWAY_HELP_TEXT)
            return 0
        return _gateway_restart(home, config_path)
    if subcommand == "status":
        config_path, help_requested = _parse_config_only_args(
            rest, "catchat gateway status [--config <path>]"
        )
        if help_requested:
            print(GATEWAY_HELP_TEXT)
            return 0
        return _gateway_status(home, config_path)
    if subcommand == "logs":
        target, lines, follow, help_requested = _parse_logs_args(rest)
        if help_requested:
            print(GATEWAY_HELP_TEXT)
            return 0
        return _gateway_logs(home, target, lines, follow)
    raise LauncherError(
        f"未知 gateway 子命令：{subcommand}\n"
        "用法：catchat gateway start|stop|restart|status|logs"
    )


def main(
    argv: Sequence[str] | None = None,
    *,
    home: Path | str | None = None,
) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    resolved_home = resolve_home(home)
    try:
        if args and args[0] == "world":
            world_args = args[1:]
            explicit_home = world_cli.extract_home_argument(world_args)
            world_home = explicit_home or resolved_home
            prepare_environment(world_home)
            return _handle_world(world_home, world_args)
        prepare_environment(resolved_home)
        if not args:
            return run_chat(resolved_home, None, None)
        first = args[0]
        if first in {"-h", "--help", "help"}:
            print(_help_text(_launcher_language(resolved_home)))
            return 0
        if first == "init":
            return _handle_init(resolved_home, args[1:])
        if first in {
            "addbot",
            "stopbot",
            "startbot",
            "delbot",
            "revivebot",
            "trash",
        }:
            return _handle_bot_lifecycle(
                resolved_home, first, args[1:]
            )
        if first == "doctor":
            return _handle_doctor(resolved_home, args[1:])
        if first == "backup":
            return _handle_backup(resolved_home, args[1:])
        if first == "start":
            config_path, help_requested = _parse_config_only_args(
                args[1:], "catchat start [--config <path>]"
            )
            if help_requested:
                print(GATEWAY_HELP_TEXT)
                return 0
            _purge_trash_before_start(resolved_home)
            return _gateway_start(resolved_home, config_path)
        if first == "stop":
            _config_path, help_requested = _parse_config_only_args(
                args[1:], "catchat stop"
            )
            if help_requested:
                print(GATEWAY_HELP_TEXT)
                return 0
            return _gateway_stop(resolved_home)
        if first == "restart":
            config_path, help_requested = _parse_config_only_args(
                args[1:], "catchat restart [--config <path>]"
            )
            if help_requested:
                print(GATEWAY_HELP_TEXT)
                return 0
            return _gateway_restart(resolved_home, config_path)
        if first == "logs":
            target, lines, follow, help_requested = _parse_logs_args(
                args[1:]
            )
            if help_requested:
                print(GATEWAY_HELP_TEXT)
                return 0
            return _gateway_logs(resolved_home, target, lines, follow)
        if first == "update":
            return _handle_update(resolved_home, args[1:])
        if first == "gateway":
            return _handle_gateway(resolved_home, args[1:])
        if first == "chat":
            bot_id, config_path, help_requested = _parse_chat_args(args[1:])
            if help_requested:
                print(_help_text(_launcher_language(resolved_home)))
                return 0
            return run_chat(resolved_home, bot_id, config_path)
        if first == "bots":
            config_path, help_requested = _parse_config_only_args(
                args[1:], "catchat bots [--config <path>]"
            )
            if help_requested:
                print(_help_text(_launcher_language(resolved_home)))
                return 0
            return _gateway_bots(resolved_home, config_path)
        if first == "status":
            config_path, help_requested = _parse_config_only_args(
                args[1:], "catchat status [--config <path>]"
            )
            if help_requested:
                print(_help_text(_launcher_language(resolved_home)))
                return 0
            return _gateway_status(resolved_home, config_path)
        if first.startswith("-"):
            bot_id, config_path, help_requested = _parse_chat_args(args)
            if help_requested:
                print(_help_text(_launcher_language(resolved_home)))
                return 0
            return run_chat(resolved_home, bot_id, config_path)
        # Any non-reserved, non-flag first token is treated as the target bot id.
        bot_id, config_path, help_requested = _parse_chat_args(
            args[1:], preset_bot=first
        )
        if help_requested:
            print(_help_text(_launcher_language(resolved_home)))
            return 0
        return run_chat(resolved_home, bot_id, config_path)
    except LauncherError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\n已取消。")
        return 130
    except BrokenPipeError:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
