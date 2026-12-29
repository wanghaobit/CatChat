"""Unified ``clawchat`` launcher: terminal wake-up and background gateway."""

from __future__ import annotations

import asyncio
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from .channels.cli_client import run_cli_session
from .config import RuntimeConfig, load_config, load_dotenv_if_present

RESERVED_COMMANDS = {"gateway", "chat", "bots", "status", "help"}

HELP_TEXT = (
    "ClawChat v2 统一命令行工具\n"
    "\n"
    "用法：\n"
    "  clawchat                                唤醒终端版（默认选择 Bot）\n"
    "  clawchat <bot_id>                       直接进入指定 Bot 对话\n"
    "  clawchat chat [--bot|-b <id>] [--config|-c <path>]\n"
    "                                          唤醒终端版（自动识别 Attach/Standalone）\n"
    "  clawchat bots [--config|-c <path>]      列出配置的 Bot（网关在线时显示运行态）\n"
    "  clawchat status [--config|-c <path>]    查看网关状态（gateway status 别名）\n"
    "  clawchat gateway start [--config|-c <path>]\n"
    "                                          后台启动 chat_server + agent_runtime\n"
    "  clawchat gateway stop                   优雅停止后台网关\n"
    "  clawchat gateway restart [--config|-c <path>]\n"
    "                                          重启后台网关\n"
    "  clawchat gateway status [--config|-c <path>]\n"
    "                                          查看运行状态、健康探测与在线 Bot\n"
    "  clawchat gateway logs [server|runtime|ngrok|all] [-n|--lines 50] [-f|--follow]\n"
    "                                          查看或跟踪网关日志\n"
    "  clawchat --help | -h | help             显示本帮助\n"
    "\n"
    "环境变量：\n"
    "  CLAWCHAT_HOME            项目根目录（默认自动推断）\n"
    "  CLAWCHAT_DATA_DIR        数据目录（相对路径基于项目根目录）\n"
    "  CLAWCHAT_BOTS_CONFIG     Bot 配置文件（相对路径基于项目根目录）\n"
    "\n"
    "终端版内置命令：\n"
    "  /status /memory /skills /compact /switch <bot_id> /help /exit"
)

GATEWAY_HELP_TEXT = (
    "ClawChat 网关命令：\n"
    "  clawchat gateway start [--config|-c <path>]\n"
    "  clawchat gateway stop\n"
    "  clawchat gateway restart [--config|-c <path>]\n"
    "  clawchat gateway status [--config|-c <path>]\n"
    "  clawchat gateway logs [server|runtime|ngrok|all] [-n|--lines 50] [-f|--follow]"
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
    configured = os.environ.get("CLAWCHAT_HOME")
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
    data_raw = os.environ.get("CLAWCHAT_DATA_DIR", "").strip() or "./data"
    os.environ["CLAWCHAT_DATA_DIR"] = str(_resolve_under_home(home, data_raw))
    config_raw = (
        os.environ.get("CLAWCHAT_BOTS_CONFIG", "").strip() or "./bots.yaml"
    )
    os.environ["CLAWCHAT_BOTS_CONFIG"] = str(
        _resolve_under_home(home, config_raw)
    )


def resolve_config_path(
    home: Path, config: str | Path | None = None
) -> Path:
    if config is not None and str(config).strip():
        return _resolve_under_home(home, str(config).strip())
    raw = (
        os.environ.get("CLAWCHAT_BOTS_CONFIG", "").strip() or "./bots.yaml"
    )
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
            print(f"[clawchat] 正在切换到 Bot：{switch_to} ({config_file})")
            current = switch_to
            continue
        return 0


# ---------------------------------------------------------------------------
# Gateway paths / helpers
# ---------------------------------------------------------------------------
def gateway_paths(home: Path) -> GatewayPaths:
    data_raw = os.environ.get("CLAWCHAT_DATA_DIR", "").strip() or "./data"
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
    raw = os.environ.get("CLAWCHAT_NGROK_DOMAIN", "").strip()
    if not raw:
        return ""
    for prefix in ("https://", "http://"):
        if raw.lower().startswith(prefix):
            raw = raw[len(prefix) :]
    return raw.strip().strip("/")


def _public_url() -> str | None:
    raw = os.environ.get("CLAWCHAT_PUBLIC_URL", "").strip().rstrip("/")
    if raw:
        return raw
    domain = _ngrok_domain()
    return f"https://{domain}" if domain else None


def _find_ngrok_binary() -> str | None:
    configured = os.environ.get("CLAWCHAT_NGROK_BIN", "").strip()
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
    raw = os.environ.get("CLAWCHAT_PORT", "8787").strip() or "8787"
    try:
        return int(raw)
    except ValueError as exc:
        raise LauncherError(f"CLAWCHAT_PORT 必须为整数：{raw}") from exc


def _runtime_probe_endpoint(runtime_config: RuntimeConfig | None) -> str:
    if runtime_config is not None:
        host = str(runtime_config.control_host or "127.0.0.1").strip()
        if host in {"", "0.0.0.0", "::"}:
            host = "127.0.0.1"
        port = int(runtime_config.control_port or 8788)
    else:
        host = "127.0.0.1"
        raw = os.environ.get("CLAWCHAT_RUNTIME_PORT", "8788").strip() or "8788"
        try:
            port = int(raw)
        except ValueError as exc:
            raise LauncherError(
                f"CLAWCHAT_RUNTIME_PORT 必须为整数：{raw}"
            ) from exc
    return f"http://{host}:{port}"


def _check_health(url: str, timeout: float = 1.0) -> bool:
    try:
        with httpx.Client(timeout=timeout, trust_env=False) as client:
            response = client.get(url)
            return response.status_code == 200
    except Exception:  # noqa: BLE001 - probe failure means unhealthy
        return False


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
    lan_ip = _detect_lan_ip()
    print()
    print("==============================================================")
    print(" ClawChat v2 网关运行摘要")
    print(f" 本机 API 地址     : http://127.0.0.1:{server_port}")
    print(f" 局域网地址       : http://{lan_ip}:{server_port}")
    if public_url:
        print(f" 公网穿透地址     : {public_url}")
    print(f" 控制总线地址     : {control_url}")
    print(f" chat_server PID  : {server_pid}")
    print(f" agent_runtime PID: {runtime_pid}")
    if ngrok_pid is not None:
        print(f" ngrok PID        : {ngrok_pid}")
    print(f" chat_server 日志 : {paths.server_log}")
    print(f" agent_runtime日志: {paths.runtime_log}")
    if ngrok_pid is not None:
        print(f" ngrok 日志       : {paths.ngrok_log}")
    print(" 常用命令         : clawchat status | clawchat gateway stop")
    print(" 提示：输入 `clawchat` 随时唤醒终端版（热附着共享单 Session）")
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
            f"[gateway] 警告：已配置 CLAWCHAT_NGROK_DOMAIN={domain}，"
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
    runtime_healthy = _check_health(runtime_health)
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
        print("[gateway] ClawChat 网关已在运行。")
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
    child_env["CLAWCHAT_DATA_DIR"] = str(paths.data_dir)
    child_env["CLAWCHAT_BOTS_CONFIG"] = str(config_file)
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
    print("[gateway] ClawChat 网关启动成功。")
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
        print("[gateway] ClawChat 网关当前未在运行。")
    return 0


def _gateway_restart(
    home: Path, config_path: str | Path | None = None
) -> int:
    print("[gateway] 重启 ClawChat 网关...")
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
    runtime_healthy = _check_health(runtime_health_url)
    public_url = _public_url()
    ngrok_domain = _ngrok_domain()
    lan_ip = _detect_lan_ip()

    print("ClawChat v2 网关状态：")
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
    print(f"  局域网地址   : http://{lan_ip}:{server_port}")
    if public_url:
        print(f"  公网穿透地址 : {public_url}")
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
    online = _fetch_json(f"{control_url}/local/bots")
    runtime_by_id: dict[str, dict[str, Any]] = {}
    if isinstance(online, dict) and isinstance(online.get("bots"), list):
        for item in online["bots"]:
            if isinstance(item, dict) and item.get("id"):
                runtime_by_id[str(item["id"])] = item
    print(f"配置的 Bot（{config_file}）：")
    if not runtime_config.bots:
        print("  （暂无配置的 Bot）")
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
        bio = bot.bio.strip() or "（无签名）"
        print(f"- {bot.display_name} ({bot.id}) - {bio}{suffix}")
    return 0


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
            rest, "clawchat gateway start [--config <path>]"
        )
        if help_requested:
            print(GATEWAY_HELP_TEXT)
            return 0
        return _gateway_start(home, config_path)
    if subcommand == "stop":
        _config_path, help_requested = _parse_config_only_args(
            rest, "clawchat gateway stop"
        )
        if help_requested:
            print(GATEWAY_HELP_TEXT)
            return 0
        return _gateway_stop(home)
    if subcommand == "restart":
        config_path, help_requested = _parse_config_only_args(
            rest, "clawchat gateway restart [--config <path>]"
        )
        if help_requested:
            print(GATEWAY_HELP_TEXT)
            return 0
        return _gateway_restart(home, config_path)
    if subcommand == "status":
        config_path, help_requested = _parse_config_only_args(
            rest, "clawchat gateway status [--config <path>]"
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
        "用法：clawchat gateway start|stop|restart|status|logs"
    )


def main(
    argv: Sequence[str] | None = None,
    *,
    home: Path | str | None = None,
) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    resolved_home = resolve_home(home)
    try:
        prepare_environment(resolved_home)
        if not args:
            return run_chat(resolved_home, None, None)
        first = args[0]
        if first in {"-h", "--help", "help"}:
            print(HELP_TEXT)
            return 0
        if first == "gateway":
            return _handle_gateway(resolved_home, args[1:])
        if first == "chat":
            bot_id, config_path, help_requested = _parse_chat_args(args[1:])
            if help_requested:
                print(HELP_TEXT)
                return 0
            return run_chat(resolved_home, bot_id, config_path)
        if first == "bots":
            config_path, help_requested = _parse_config_only_args(
                args[1:], "clawchat bots [--config <path>]"
            )
            if help_requested:
                print(HELP_TEXT)
                return 0
            return _gateway_bots(resolved_home, config_path)
        if first == "status":
            config_path, help_requested = _parse_config_only_args(
                args[1:], "clawchat status [--config <path>]"
            )
            if help_requested:
                print(HELP_TEXT)
                return 0
            return _gateway_status(resolved_home, config_path)
        if first.startswith("-"):
            bot_id, config_path, help_requested = _parse_chat_args(args)
            if help_requested:
                print(HELP_TEXT)
                return 0
            return run_chat(resolved_home, bot_id, config_path)
        # Any non-reserved, non-flag first token is treated as the target bot id.
        bot_id, config_path, help_requested = _parse_chat_args(
            args[1:], preset_bot=first
        )
        if help_requested:
            print(HELP_TEXT)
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
