"""Environment-backed configuration for the ClawChat chat server."""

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


def _env_str(source: Mapping[str, str], name: str, default: str) -> str:
    value = source.get(name)
    if value is None or value == "":
        return default
    return value


def _env_int(source: Mapping[str, str], name: str, default: int) -> int:
    value = source.get(name)
    if value is None or value.strip() == "":
        return default
    try:
        return int(value)
    except ValueError as exc:
        raise ValueError(f"Environment variable {name} must be an integer") from exc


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

    @property
    def db_path(self) -> Path:
        return self.data_dir / "chat.sqlite"

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> ServerConfig:
        source = os.environ if env is None else env
        runtime_host = _env_str(source, "CLAWCHAT_RUNTIME_HOST", "127.0.0.1")
        runtime_port = _env_int(source, "CLAWCHAT_RUNTIME_PORT", 8788)
        runtime_url_raw = source.get("CLAWCHAT_RUNTIME_URL")
        if runtime_url_raw is not None and str(runtime_url_raw).strip():
            runtime_bus_url = str(runtime_url_raw).strip()
        else:
            runtime_bus_url = f"http://{runtime_host}:{runtime_port}"
        return cls(
            host=_env_str(source, "CLAWCHAT_HOST", "0.0.0.0"),
            port=_env_int(source, "CLAWCHAT_PORT", 8787),
            data_dir=Path(_env_str(source, "CLAWCHAT_DATA_DIR", "./data")),
            jwt_secret=_env_str(
                source, "CLAWCHAT_JWT_SECRET", DEFAULT_JWT_SECRET
            ),
            admin_username=_env_str(
                source, "CLAWCHAT_ADMIN_USERNAME", DEFAULT_ADMIN_USERNAME
            ),
            admin_password=_env_str(
                source, "CLAWCHAT_ADMIN_PASSWORD", DEFAULT_ADMIN_PASSWORD
            ),
            max_upload_bytes=_env_int(
                source, "CLAWCHAT_MAX_UPLOAD_BYTES", DEFAULT_MAX_UPLOAD_BYTES
            ),
            emergency_max_bot_streak=_env_int(
                source,
                "CLAWCHAT_EMERGENCY_MAX_BOT_STREAK",
                DEFAULT_EMERGENCY_MAX_BOT_STREAK,
            ),
            feed_bot_post_hourly_limit=_env_int(
                source,
                "CLAWCHAT_FEED_BOT_POST_HOURLY_LIMIT",
                DEFAULT_FEED_BOT_POST_HOURLY_LIMIT,
            ),
            jwt_expire_seconds=_env_int(
                source,
                "CLAWCHAT_JWT_EXPIRE_SECONDS",
                DEFAULT_JWT_EXPIRE_SECONDS,
            ),
            runtime_bus_url=runtime_bus_url,
            default_timezone=_env_str(source, "CLAWCHAT_TIMEZONE", ""),
        )
