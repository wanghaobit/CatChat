"""Environment-backed configuration for the CatChat chat server."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_JWT_SECRET = "change-me-to-a-long-random-secret-at-least-32-chars"
DEFAULT_ADMIN_USERNAME = "admin"
DEFAULT_ADMIN_PASSWORD = "change-me-strong-password"
DEFAULT_MAX_UPLOAD_BYTES = 25 * 1024 * 1024
DEFAULT_EMERGENCY_MAX_BOT_STREAK = 15
DEFAULT_FEED_BOT_POST_HOURLY_LIMIT = 6
DEFAULT_JWT_EXPIRE_SECONDS = 30 * 24 * 60 * 60
DEFAULT_WORLD_PROPOSAL_TTL_MINUTES = 20
DEFAULT_WORLD_USER_NOTE_COOLDOWN_SECONDS = 180
DEFAULT_WORLD_EVENT_ONGOING_TTL_SECONDS = 150
DEFAULT_WORLD_EN_ROUTE_DEFAULT_SECONDS = 25
DEFAULT_WORLD_CHAT_CLOSE_GRACE_SECONDS = 15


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


def load_dotenv_if_present(path: Path | str | None = None) -> bool:
    """Load simple ``KEY=VALUE`` entries from ``.env`` without overriding env.

    Existing process environment variables always take precedence via
    ``os.environ.setdefault``. Only executable entry points call this helper, so
    explicit ``ServerConfig.from_env(env=...)`` test isolation is unchanged.
    """

    dotenv_path = Path(path) if path is not None else Path(".env")
    if not dotenv_path.is_file():
        return False
    try:
        content = dotenv_path.read_text(encoding="utf-8")
    except OSError:
        return False
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export"):
            rest = line[len("export") :]
            if rest[:1].isspace():
                line = rest.lstrip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        value = value.strip()
        if (
            len(value) >= 2
            and value[0] == value[-1]
            and value[0] in {"'", '"'}
        ):
            value = value[1:-1]
        os.environ.setdefault(key, value)
    return True


def _env_str(
    source: Mapping[str, str],
    name: str,
    default: str,
    *,
    legacy: str | None = None,
) -> str:
    if legacy is not None:
        return env_first(source, name, legacy, default)
    value = source.get(name)
    if value is None or value == "":
        return default
    return value


def _env_int(
    source: Mapping[str, str],
    name: str,
    default: int,
    *,
    legacy: str | None = None,
) -> int:
    value = (
        env_first(source, name, legacy, "")
        if legacy is not None
        else source.get(name, "")
    )
    if value is None or str(value).strip() == "":
        return default
    try:
        return int(value)
    except ValueError as exc:
        raise ValueError(f"Environment variable {name} must be an integer") from exc


def _parse_bool(value: object, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off", ""}:
        return False
    return default


@dataclass
class ServerConfig:
    """Runtime configuration for one chat_server instance.

    All fields have sensible defaults so tests can build an isolated config with
    ``ServerConfig(data_dir=tmp_path)``.  Production deployments use
    :meth:`from_env`.
    """

    host: str = "0.0.0.0"
    port: int = 8787
    data_dir: Path = field(default_factory=lambda: Path("./data"))
    jwt_secret: str = DEFAULT_JWT_SECRET
    admin_username: str = DEFAULT_ADMIN_USERNAME
    admin_password: str = DEFAULT_ADMIN_PASSWORD
    max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES
    emergency_max_bot_streak: int = DEFAULT_EMERGENCY_MAX_BOT_STREAK
    feed_bot_post_hourly_limit: int = DEFAULT_FEED_BOT_POST_HOURLY_LIMIT
    jwt_expire_seconds: int = DEFAULT_JWT_EXPIRE_SECONDS
    runtime_bus_url: str = "http://127.0.0.1:8788"
    default_timezone: str = ""
    world_state_enabled: bool = False
    world_proposal_ttl_minutes: int = DEFAULT_WORLD_PROPOSAL_TTL_MINUTES
    world_user_note_cooldown_seconds: int = (
        DEFAULT_WORLD_USER_NOTE_COOLDOWN_SECONDS
    )
    world_event_ongoing_ttl_seconds: int = (
        DEFAULT_WORLD_EVENT_ONGOING_TTL_SECONDS
    )
    world_en_route_default_seconds: int = (
        DEFAULT_WORLD_EN_ROUTE_DEFAULT_SECONDS
    )
    world_chat_close_grace_seconds: int = (
        DEFAULT_WORLD_CHAT_CLOSE_GRACE_SECONDS
    )

    def __post_init__(self) -> None:
        self.host = str(self.host)
        self.port = int(self.port)
        self.data_dir = Path(self.data_dir)
        self.jwt_secret = str(self.jwt_secret)
        self.admin_username = str(self.admin_username)
        self.admin_password = str(self.admin_password)
        self.max_upload_bytes = int(self.max_upload_bytes)
        self.emergency_max_bot_streak = int(self.emergency_max_bot_streak)
        self.feed_bot_post_hourly_limit = int(self.feed_bot_post_hourly_limit)
        self.jwt_expire_seconds = int(self.jwt_expire_seconds)
        self.runtime_bus_url = (
            str(self.runtime_bus_url).strip().rstrip("/")
            or "http://127.0.0.1:8788"
        )
        self.default_timezone = str(self.default_timezone or "").strip()
        self.world_state_enabled = _parse_bool(self.world_state_enabled)
        self.world_proposal_ttl_minutes = max(
            1, min(120, int(self.world_proposal_ttl_minutes))
        )
        self.world_user_note_cooldown_seconds = max(
            0, int(self.world_user_note_cooldown_seconds)
        )
        self.world_event_ongoing_ttl_seconds = max(
            30, min(600, int(self.world_event_ongoing_ttl_seconds))
        )
        self.world_en_route_default_seconds = max(
            5, min(300, int(self.world_en_route_default_seconds))
        )
        self.world_chat_close_grace_seconds = max(
            0, min(60, int(self.world_chat_close_grace_seconds))
        )

    @property
    def db_path(self) -> Path:
        return self.data_dir / "chat.sqlite"

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> ServerConfig:
        source = os.environ if env is None else env
        runtime_host = _env_str(
            source,
            "CATCHAT_RUNTIME_HOST",
            "127.0.0.1",
            legacy="CLAWCHAT_RUNTIME_HOST",
        )
        runtime_port = _env_int(
            source,
            "CATCHAT_RUNTIME_PORT",
            8788,
            legacy="CLAWCHAT_RUNTIME_PORT",
        )
        runtime_url_raw = env_first(
            source,
            "CATCHAT_RUNTIME_URL",
            "CLAWCHAT_RUNTIME_URL",
            "",
        )
        if runtime_url_raw.strip():
            runtime_bus_url = runtime_url_raw.strip()
        else:
            runtime_bus_url = f"http://{runtime_host}:{runtime_port}"
        return cls(
            host=_env_str(
                source,
                "CATCHAT_HOST",
                "0.0.0.0",
                legacy="CLAWCHAT_HOST",
            ),
            port=_env_int(
                source,
                "CATCHAT_PORT",
                8787,
                legacy="CLAWCHAT_PORT",
            ),
            data_dir=Path(
                _env_str(
                    source,
                    "CATCHAT_DATA_DIR",
                    "./data",
                    legacy="CLAWCHAT_DATA_DIR",
                )
            ),
            jwt_secret=_env_str(
                source,
                "CATCHAT_JWT_SECRET",
                DEFAULT_JWT_SECRET,
                legacy="CLAWCHAT_JWT_SECRET",
            ),
            admin_username=_env_str(
                source,
                "CATCHAT_ADMIN_USERNAME",
                DEFAULT_ADMIN_USERNAME,
                legacy="CLAWCHAT_ADMIN_USERNAME",
            ),
            admin_password=_env_str(
                source,
                "CATCHAT_ADMIN_PASSWORD",
                DEFAULT_ADMIN_PASSWORD,
                legacy="CLAWCHAT_ADMIN_PASSWORD",
            ),
            max_upload_bytes=_env_int(
                source,
                "CATCHAT_MAX_UPLOAD_BYTES",
                DEFAULT_MAX_UPLOAD_BYTES,
                legacy="CLAWCHAT_MAX_UPLOAD_BYTES",
            ),
            emergency_max_bot_streak=_env_int(
                source,
                "CATCHAT_EMERGENCY_MAX_BOT_STREAK",
                DEFAULT_EMERGENCY_MAX_BOT_STREAK,
                legacy="CLAWCHAT_EMERGENCY_MAX_BOT_STREAK",
            ),
            feed_bot_post_hourly_limit=_env_int(
                source,
                "CATCHAT_FEED_BOT_POST_HOURLY_LIMIT",
                DEFAULT_FEED_BOT_POST_HOURLY_LIMIT,
                legacy="CLAWCHAT_FEED_BOT_POST_HOURLY_LIMIT",
            ),
            jwt_expire_seconds=_env_int(
                source,
                "CATCHAT_JWT_EXPIRE_SECONDS",
                DEFAULT_JWT_EXPIRE_SECONDS,
                legacy="CLAWCHAT_JWT_EXPIRE_SECONDS",
            ),
            runtime_bus_url=runtime_bus_url,
            default_timezone=_env_str(
                source,
                "CATCHAT_TIMEZONE",
                "",
                legacy="CLAWCHAT_TIMEZONE",
            ),
            world_state_enabled=_parse_bool(
                env_first(
                    source,
                    "CATCHAT_WORLD_STATE_ENABLED",
                    "CLAWCHAT_WORLD_STATE_ENABLED",
                    "",
                )
            ),
            world_proposal_ttl_minutes=_env_int(
                source,
                "CATCHAT_WORLD_PROPOSAL_TTL_MINUTES",
                DEFAULT_WORLD_PROPOSAL_TTL_MINUTES,
                legacy="CLAWCHAT_WORLD_PROPOSAL_TTL_MINUTES",
            ),
            world_user_note_cooldown_seconds=_env_int(
                source,
                "CATCHAT_WORLD_USER_NOTE_COOLDOWN_SECONDS",
                DEFAULT_WORLD_USER_NOTE_COOLDOWN_SECONDS,
                legacy="CLAWCHAT_WORLD_USER_NOTE_COOLDOWN_SECONDS",
            ),
            world_event_ongoing_ttl_seconds=_env_int(
                source,
                "CATCHAT_WORLD_EVENT_ONGOING_TTL_SECONDS",
                DEFAULT_WORLD_EVENT_ONGOING_TTL_SECONDS,
            ),
            world_en_route_default_seconds=_env_int(
                source,
                "CATCHAT_WORLD_EN_ROUTE_DEFAULT_SECONDS",
                DEFAULT_WORLD_EN_ROUTE_DEFAULT_SECONDS,
            ),
            world_chat_close_grace_seconds=_env_int(
                source,
                "CATCHAT_WORLD_CHAT_CLOSE_GRACE_SECONDS",
                DEFAULT_WORLD_CHAT_CLOSE_GRACE_SECONDS,
            ),
        )
