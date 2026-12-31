"""Shared helpers for CatChat deployment and Bot lifecycle CLIs."""

from __future__ import annotations

import os
import re
import shutil
import socket
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import httpx
import yaml

from .config import expand_env_vars
from .timezone_utils import resolve_timezone

_TRUE_VALUES = {"1", "true", "yes", "y", "on"}
_FALSE_VALUES = {"0", "false", "no", "n", "off"}
_BOT_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
ENV_KEY_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

RESERVED_BOT_IDS = {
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
    "gateway",
    "chat",
    "bots",
    "status",
    "help",
}


def project_root() -> Path:
    return Path(__file__).resolve().parents[1]


def resolve_home(home: Path | str | None = None) -> Path:
    if home is not None:
        return Path(home).expanduser().resolve()
    for key in ("CATCHAT_HOME", "CLAWCHAT_HOME"):
        value = os.environ.get(key, "").strip()
        if value:
            return Path(value).expanduser().resolve()
    return project_root()


def parse_env_text(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export"):
            rest = line[len("export") :]
            if rest[:1].isspace():
                line = rest.lstrip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not ENV_KEY_PATTERN.fullmatch(key):
            continue
        value = value.strip()
        if (
            len(value) >= 2
            and value[0] == value[-1]
            and value[0] in {"'", '"'}
        ):
            value = value[1:-1]
        values[key] = value
    return values


def read_env_file(path: Path | str) -> dict[str, str]:
    env_path = Path(path)
    if not env_path.is_file():
        return {}
    try:
        return parse_env_text(env_path.read_text(encoding="utf-8"))
    except OSError:
        return {}


def _home_env_overlay(home: Path) -> tuple[dict[str, str], dict[str, str]]:
    file_env = read_env_file(home / ".env")
    merged = dict(file_env)
    for key, value in os.environ.items():
        if key.startswith(
            (
                "CATCHAT_",
                "CLAWCHAT_",
                "LLM_",
                "WEB_",
                "BOT_TOKEN_",
                "TAVILY_",
                "SERPER_",
                "BRAVE_",
            )
        ):
            merged[key] = value
    return file_env, merged


def home_env(home: Path | str, extra_env: Mapping[str, str] | None = None) -> dict[str, str]:
    home_path = resolve_home(home)
    _file_env, merged = _home_env_overlay(home_path)
    if extra_env:
        merged.update({str(k): str(v) for k, v in extra_env.items()})
    return merged


def resolve_home_language(
    home: Path | str,
    explicit: str | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    from .cli_i18n import resolve_cli_language

    merged = home_env(home, env)
    return resolve_cli_language(env=merged, explicit=explicit)


def env_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    text = str(value).strip().lower()
    if text in _TRUE_VALUES:
        return True
    if text in _FALSE_VALUES:
        return False
    return default


def env_first(
    env: Mapping[str, str] | None,
    primary: str,
    legacy: str = "",
    default: str = "",
) -> str:
    source = os.environ if env is None else env
    for key in (primary, legacy):
        if not key:
            continue
        value = source.get(key)
        if value is not None and str(value) != "":
            return str(value)
    return default


def atomic_write_text(
    path: Path | str,
    text: str,
    *,
    mode: int | None = None,
) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(target.parent),
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(text)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        if mode is not None:
            try:
                os.chmod(tmp_path, mode)
            except OSError:
                pass
        os.replace(tmp_path, target)
        tmp_path = None
        if mode is not None:
            try:
                os.chmod(target, mode)
            except OSError:
                pass
        return target
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def backup_file(path: Path | str) -> Path | None:
    source = Path(path)
    if not source.is_file():
        return None
    backup = source.with_name(source.name + ".bak")
    backup.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, backup)
    try:
        os.chmod(backup, source.stat().st_mode & 0o777)
    except OSError:
        pass
    return backup


def _format_env_value(value: str) -> str:
    if value == "":
        return ""
    if any(ch.isspace() for ch in value) or "#" in value:
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return value


def write_env_file(
    path: Path | str,
    updates: Mapping[str, Any],
    *,
    remove_keys: tuple[str, ...] | list[str] = (),
    base_values: Mapping[str, Any] | None = None,
    mode: int = 0o600,
) -> Path:
    target = Path(path)
    remove = {str(key) for key in remove_keys}
    normalized: dict[str, str] = {}
    for key, value in updates.items():
        if value is None:
            remove.add(str(key))
            continue
        if not ENV_KEY_PATTERN.fullmatch(str(key)):
            continue
        normalized[str(key)] = str(value)

    lines: list[str] = []
    if target.is_file():
        try:
            lines = target.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
    if not lines:
        lines = [
            "# CatChat configuration (generated by catchat init)",
            "# CatChat 配置文件（由 catchat init 生成）",
        ]
    if base_values:
        for key, value in base_values.items():
            key_text = str(key)
            if key_text in normalized or key_text in remove:
                continue
            if not any(
                line.strip().split("=", 1)[0].strip() == key_text
                for line in lines
                if "=" in line and not line.strip().startswith("#")
            ):
                lines.append(f"{key_text}={_format_env_value(str(value))}")

    seen: set[str] = set()
    output: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            output.append(line)
            continue
        key = stripped.split("=", 1)[0].strip()
        if key in remove:
            continue
        if key in normalized:
            if key in seen:
                continue
            seen.add(key)
            output.append(f"{key}={_format_env_value(normalized[key])}")
        else:
            output.append(line)
    for key, value in normalized.items():
        if key not in seen:
            output.append(f"{key}={_format_env_value(value)}")
    return atomic_write_text(
        target, "\n".join(output) + "\n", mode=mode
    )


def load_yaml_file(path: Path | str) -> dict[str, Any]:
    source = Path(path)
    if not source.is_file():
        return {}
    raw = yaml.safe_load(source.read_text(encoding="utf-8"))
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(  # noqa: TRY004
            f"YAML root must be a mapping: {source}"
        )
    return raw


def atomic_write_yaml(path: Path | str, data: Mapping[str, Any]) -> Path:
    target = Path(path)
    backup_file(target)
    text = yaml.safe_dump(
        dict(data),
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    )
    return atomic_write_text(target, text)


def resolve_config_path(
    home: Path | str,
    config_path: str | Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    home_path = resolve_home(home)
    if config_path is not None and str(config_path).strip():
        raw = str(config_path).strip()
    else:
        merged = home_env(home_path, env)
        raw = env_first(
            merged,
            "CATCHAT_BOTS_CONFIG",
            "CLAWCHAT_BOTS_CONFIG",
            "./bots.yaml",
        ).strip() or "./bots.yaml"
    path = Path(raw).expanduser()
    return path if path.is_absolute() else (home_path / path).resolve()


def resolve_data_dir(
    home: Path | str,
    env: Mapping[str, str] | None = None,
) -> Path:
    home_path = resolve_home(home)
    merged = home_env(home_path, env)
    raw = env_first(
        merged,
        "CATCHAT_DATA_DIR",
        "CLAWCHAT_DATA_DIR",
        "./data",
    ).strip() or "./data"
    path = Path(raw).expanduser()
    return path if path.is_absolute() else (home_path / path).resolve()


def resolve_bots_dir(
    home: Path | str,
    config: Mapping[str, Any] | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    home_path = resolve_home(home)
    raw = ""
    if isinstance(config, Mapping):
        runtime = config.get("runtime")
        if isinstance(runtime, Mapping):
            raw = str(runtime.get("bots_dir") or "").strip()
        if not raw:
            raw = str(config.get("bots_dir") or "").strip()
    if not raw:
        raw = "./bots"
    merged = home_env(home_path, env)
    expanded = expand_env_vars(raw, merged)
    path = Path(str(expanded)).expanduser()
    return path if path.is_absolute() else (home_path / path).resolve()


def server_config_from_home(
    home: Path | str,
    *,
    env: Mapping[str, str] | None = None,
    data_dir: Path | None = None,
) -> Any:
    from chat_server.config import ServerConfig

    home_path = resolve_home(home)
    merged = home_env(home_path, env)
    resolved_data = data_dir or resolve_data_dir(home_path, merged)
    jwt_secret = env_first(
        merged,
        "CATCHAT_JWT_SECRET",
        "CLAWCHAT_JWT_SECRET",
        "catcat-local-jwt-secret-change-me-32chars",
    )
    admin_username = env_first(
        merged,
        "CATCHAT_ADMIN_USERNAME",
        "CLAWCHAT_ADMIN_USERNAME",
        "admin",
    )
    admin_password = env_first(
        merged,
        "CATCHAT_ADMIN_PASSWORD",
        "CLAWCHAT_ADMIN_PASSWORD",
        "admin12345",
    )
    try:
        runtime_port = int(
            env_first(
                merged,
                "CATCHAT_RUNTIME_PORT",
                "CLAWCHAT_RUNTIME_PORT",
                "8788",
            )
            or "8788"
        )
    except ValueError:
        runtime_port = 8788
    return ServerConfig(
        data_dir=resolved_data,
        jwt_secret=jwt_secret,
        admin_username=admin_username,
        admin_password=admin_password,
        runtime_bus_url=f"http://127.0.0.1:{runtime_port}",
        default_timezone=str(
            env_first(
                merged,
                "CATCHAT_TIMEZONE",
                "CLAWCHAT_TIMEZONE",
                "",
            )
        ).strip(),
    )


def open_home_db(
    home: Path | str,
    *,
    env: Mapping[str, str] | None = None,
    data_dir: Path | None = None,
) -> Any:
    from chat_server.db import ChatDatabase

    return ChatDatabase(
        server_config_from_home(home, env=env, data_dir=data_dir)
    )


def runtime_control_url(
    home: Path | str,
    *,
    config: Mapping[str, Any] | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    home_path = resolve_home(home)
    merged = home_env(home_path, env)
    raw_host = env_first(merged, "CATCHAT_RUNTIME_HOST", "CLAWCHAT_RUNTIME_HOST", "").strip()
    raw_port = env_first(merged, "CATCHAT_RUNTIME_PORT", "CLAWCHAT_RUNTIME_PORT", "").strip()
    if config is None:
        try:
            config = load_yaml_file(resolve_config_path(home_path, env=merged))
        except Exception:  # noqa: BLE001
            config = {}
    runtime = config.get("runtime") if isinstance(config, Mapping) else None
    if not raw_host and isinstance(runtime, Mapping):
        expanded = expand_env_vars(runtime.get("control_host") or "", merged)
        raw_host = str(expanded or "").strip()
    if not raw_port and isinstance(runtime, Mapping):
        expanded = expand_env_vars(runtime.get("control_port") or "", merged)
        raw_port = str(expanded or "").strip()
    host = raw_host or "127.0.0.1"
    if host in {"0.0.0.0", "::", "[::]"}:
        host = "127.0.0.1"
    try:
        port = int(raw_port or "8788")
    except ValueError:
        port = 8788
    return f"http://{host}:{port}"


def local_bus_request(
    method: str,
    url: str,
    *,
    payload: Mapping[str, Any] | None = None,
    timeout: float = 1.0,
) -> tuple[int | None, Any]:
    try:
        with httpx.Client(timeout=timeout, trust_env=False) as client:
            if method.upper() == "GET":
                response = client.get(url)
            else:
                response = client.request(
                    method.upper(), url, json=dict(payload or {})
                )
        try:
            body = response.json()
        except ValueError:
            body = response.text
        return response.status_code, body
    except Exception:  # noqa: BLE001 - gateway may be offline
        return None, None


def local_bus_online(control_url: str, timeout: float = 0.6) -> bool:
    status, body = local_bus_request(
        "GET", f"{control_url.rstrip('/')}/local/health", timeout=timeout
    )
    if status != 200 or not isinstance(body, Mapping):
        return False
    # Only the v2.4 hot-lifecycle control bus exposes these fields; this also
    # avoids accidentally talking to an unrelated/older service on the port.
    return "stoppedBots" in body or "botCount" in body


def detect_lan_ip() -> str:
    for iface in ("en0", "en1"):
        try:
            import subprocess

            completed = subprocess.run(
                ["ipconfig", "getifaddr", iface],
                capture_output=True,
                text=True,
                check=False,
                timeout=1,
            )
            if completed.returncode == 0:
                ip = completed.stdout.strip()
                if ip and not ip.startswith(("127.", "169.254.")):
                    return ip
        except Exception:  # noqa: BLE001
            break
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(0.2)
            sock.connect(("8.8.8.8", 80))
            ip = str(sock.getsockname()[0])
            if ip and not ip.startswith(("127.", "169.254.")):
                return ip
    except OSError:
        pass
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip and not ip.startswith(("127.", "169.254.")):
            return ip
    except OSError:
        pass
    return "127.0.0.1"


def local_timezone_name() -> str:
    try:
        tz = resolve_timezone(None)
        name = getattr(tz, "key", None)
        if name:
            return str(name)
    except Exception:  # noqa: BLE001
        return "UTC"
    return "UTC"


def slugify_bot_id(name: str, existing: set[str] | None = None) -> str:
    used = existing or set()
    raw = str(name or "").strip().lower()
    ascii_text = re.sub(r"[^a-z0-9_-]+", "-", raw).strip("-")
    ascii_text = re.sub(r"-{2,}", "-", ascii_text)
    if not ascii_text or not _BOT_ID_PATTERN.fullmatch(ascii_text):
        base = "bot"
    else:
        base = ascii_text
    if base not in RESERVED_BOT_IDS and base not in used:
        return base
    candidate = base
    index = 2
    while candidate in RESERVED_BOT_IDS or candidate in used:
        suffix = f"-{index}" if len(base) < 28 else f"{index}"
        candidate = f"{base[: 32 - len(suffix)]}{suffix}"
        index += 1
    return candidate


def validate_bot_id(value: str) -> str:
    cleaned = str(value or "").strip()
    if not cleaned or not _BOT_ID_PATTERN.fullmatch(cleaned):
        raise ValueError("invalid bot_id")
    if cleaned in RESERVED_BOT_IDS:
        raise ValueError("reserved bot_id")
    return cleaned


def validate_bot_id_for_trash(value: str) -> str:
    cleaned = str(value or "").strip()
    if not cleaned or not _BOT_ID_PATTERN.fullmatch(cleaned):
        raise ValueError("invalid bot_id")
    return cleaned


def yaml_bot_entries(config: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(config, Mapping):
        return []
    raw_bots = config.get("bots")
    if not isinstance(raw_bots, list):
        return []
    return [dict(item) for item in raw_bots if isinstance(item, Mapping)]


def bot_entry_lookup_values(entry: Mapping[str, Any]) -> list[str]:
    values: list[str] = []
    for key in ("id", "account_id", "display_name"):
        value = str(entry.get(key) or "").strip()
        if value:
            values.append(value.lower())
    return values


__all__ = [
    "ENV_KEY_PATTERN",
    "RESERVED_BOT_IDS",
    "atomic_write_text",
    "atomic_write_yaml",
    "backup_file",
    "bot_entry_lookup_values",
    "detect_lan_ip",
    "env_bool",
    "env_first",
    "home_env",
    "load_yaml_file",
    "local_bus_online",
    "local_bus_request",
    "local_timezone_name",
    "open_home_db",
    "parse_env_text",
    "project_root",
    "read_env_file",
    "resolve_bots_dir",
    "resolve_config_path",
    "resolve_data_dir",
    "resolve_home",
    "resolve_home_language",
    "runtime_control_url",
    "server_config_from_home",
    "slugify_bot_id",
    "validate_bot_id",
    "validate_bot_id_for_trash",
    "write_env_file",
    "yaml_bot_entries",
]
