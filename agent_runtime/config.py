"""Configuration loading for the CatChat agent runtime.

The runtime is configured through a YAML file (``bots.yaml`` by default).  It
supports ``${ENV_VAR}`` and ``${ENV_VAR:-default}`` interpolation in every
string value, mirroring the syntax used by the deployment templates.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    ValidationInfo,
    field_validator,
    model_validator,
)

_ENV_PATTERN = re.compile(
    r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}"
)
_BOT_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
_HHMM_PATTERN = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
_MAX_ENV_EXPANSION_DEPTH = 10

DEFAULT_BOTS_CONFIG_PATH = "bots.yaml"
DEFAULT_LLM_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_LLM_MODEL = "deepseek-chat"
DEFAULT_CONTEXT_WINDOW_TOKENS = 64_000
DEFAULT_HIGH_WATERMARK_RATIO = 0.80
DEFAULT_LOW_WATERMARK_RATIO = 0.35
DEFAULT_MAX_TOOL_ITERATIONS = 16
DEFAULT_MAX_ACTIVE_SKILLS = 30
DEFAULT_AUTO_CREATE_COOLDOWN_TURNS = 20
DEFAULT_AUTO_CREATE_COOLDOWN_HOURS = 24
DEFAULT_SIMILARITY_BLOCK_THRESHOLD = 0.45
WEB_SEARCH_PROVIDERS = frozenset(
    {"auto", "tavily", "serper", "brave", "duckduckgo", "bing"}
)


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


def _env_text(name: str, default: str) -> str:
    value = os.environ.get(name)
    if value is None or not str(value).strip():
        return default
    return str(value)


def _positive_float(value: Any, default: float) -> float:
    if value is None or isinstance(value, bool):
        return default
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return default
    return number if number > 0 else default


def _positive_int(value: Any, default: int) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        number = int(float(str(value).strip()))
    except (TypeError, ValueError):
        return default
    return number if number > 0 else default


def _parse_bool(value: Any, default: bool = False) -> bool:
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
class WebToolsConfig:
    provider: str = field(
        default_factory=lambda: _env_text("WEB_SEARCH_PROVIDER", "auto")
    )
    tavily_api_key: str = field(
        default_factory=lambda: _env_text("TAVILY_API_KEY", "")
    )
    serper_api_key: str = field(
        default_factory=lambda: _env_text("SERPER_API_KEY", "")
    )
    brave_api_key: str = field(
        default_factory=lambda: _env_text("BRAVE_API_KEY", "")
    )
    fetch_timeout_seconds: float = field(
        default_factory=lambda: _env_text(
            "WEB_FETCH_TIMEOUT_SECONDS", "15.0"
        )
    )
    fetch_max_chars: int = field(
        default_factory=lambda: _env_text("WEB_FETCH_MAX_CHARS", "8000")
    )
    allow_fake_ip_dns: bool = True

    def __post_init__(self) -> None:
        provider = (
            str(self.provider or "auto").strip().lower() or "auto"
        )
        if provider not in WEB_SEARCH_PROVIDERS:
            provider = "auto"
        self.provider = provider
        self.tavily_api_key = (
            "" if self.tavily_api_key is None else str(self.tavily_api_key).strip()
        )
        self.serper_api_key = (
            "" if self.serper_api_key is None else str(self.serper_api_key).strip()
        )
        self.brave_api_key = (
            "" if self.brave_api_key is None else str(self.brave_api_key).strip()
        )
        self.fetch_timeout_seconds = _positive_float(
            self.fetch_timeout_seconds, 15.0
        )
        self.fetch_max_chars = _positive_int(
            self.fetch_max_chars, 8000
        )
        raw_allow_fake = self.allow_fake_ip_dns
        if isinstance(raw_allow_fake, str):
            self.allow_fake_ip_dns = raw_allow_fake.strip().lower() not in {
                "",
                "0",
                "false",
                "no",
                "off",
            }
        else:
            self.allow_fake_ip_dns = bool(raw_allow_fake)


def _clamp_drive(value: Any) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("social drive values must be integers") from exc
    return max(0, min(100, number))


@dataclass
class ProviderConfig:
    base_url: str
    api_key: str = ""
    default_model: str = ""

    def __post_init__(self) -> None:
        self.base_url = str(self.base_url or "").strip()
        self.api_key = "" if self.api_key is None else str(self.api_key)
        self.default_model = str(self.default_model or "").strip()


@dataclass
class SocialDriveConfig:
    group_reply_threshold: int = 55
    feed_reply_threshold: int = 60
    turn_continuation_drive: int = 25
    proactive_feed_post_drive: int = 25
    proactive_dm_drive: int = 15

    def __post_init__(self) -> None:
        self.group_reply_threshold = _clamp_drive(self.group_reply_threshold)
        self.feed_reply_threshold = _clamp_drive(self.feed_reply_threshold)
        self.turn_continuation_drive = _clamp_drive(
            self.turn_continuation_drive
        )
        self.proactive_feed_post_drive = _clamp_drive(
            self.proactive_feed_post_drive
        )
        self.proactive_dm_drive = _clamp_drive(self.proactive_dm_drive)


@dataclass
class HeartbeatConfig:
    enabled: bool = True
    min_interval_minutes: int = 60
    max_interval_minutes: int = 240
    quiet_hours_start: str = "23:30"
    quiet_hours_end: str = "08:00"
    max_daily_proactive_posts: int = 3
    max_daily_proactive_dms: int = 1

    def __post_init__(self) -> None:
        self.enabled = bool(self.enabled)
        try:
            min_interval = int(self.min_interval_minutes)
            max_interval = int(self.max_interval_minutes)
            daily_posts = int(self.max_daily_proactive_posts)
            daily_dms = int(self.max_daily_proactive_dms)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "heartbeat intervals and daily limits must be integers"
            ) from exc
        if min_interval < 1:
            raise ValueError("min_interval_minutes must be >= 1")
        if max_interval < min_interval:
            raise ValueError(
                "max_interval_minutes must be >= min_interval_minutes"
            )
        if daily_posts < 0:
            raise ValueError(
                "max_daily_proactive_posts must be >= 0"
            )
        if daily_dms < 0:
            raise ValueError("max_daily_proactive_dms must be >= 0")
        start = str(self.quiet_hours_start or "23:30").strip()
        end = str(self.quiet_hours_end or "08:00").strip()
        if not _HHMM_PATTERN.fullmatch(start) or not _HHMM_PATTERN.fullmatch(
            end
        ):
            raise ValueError(
                "quiet_hours_start and quiet_hours_end must be HH:MM"
            )
        self.min_interval_minutes = min_interval
        self.max_interval_minutes = max_interval
        self.quiet_hours_start = start
        self.quiet_hours_end = end
        self.max_daily_proactive_posts = daily_posts
        self.max_daily_proactive_dms = daily_dms


@dataclass
class MemoryCuratorConfig:
    enabled: bool = True
    poll_interval_seconds: float = 600.0
    window_hours: float = 2.0

    def __post_init__(self) -> None:
        self.enabled = bool(self.enabled)
        self.poll_interval_seconds = max(
            0.01, _positive_float(self.poll_interval_seconds, 600.0)
        )
        self.window_hours = max(
            0.25, _positive_float(self.window_hours, 2.0)
        )


def load_dotenv_if_present(path: Path | str | None = None) -> bool:
    """Load simple ``KEY=VALUE`` entries from ``.env`` without overriding env.

    Uses ``os.environ.setdefault`` so explicit environment variables always win.
    Only executable entry points call this helper; ``load_config(path, env=...)``
    test isolation is unchanged.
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


def expand_env_vars(value: Any, env: Mapping[str, str] | None = None) -> Any:
    """Recursively expand ``${VAR}`` / ``${VAR:-default}`` placeholders.

    ``${VAR:-default}`` falls back to *default* when ``VAR`` is unset or empty
    (shell semantics).  Bare ``${VAR}`` expands to an empty string when unset.
    Expansion is repeated (bounded) so an environment value may itself contain
    another placeholder.
    """

    source = os.environ if env is None else env

    def _expand_string(text: str) -> str:
        current = text
        for _ in range(_MAX_ENV_EXPANSION_DEPTH):
            def _replace(match: re.Match[str]) -> str:
                name = match.group(1)
                default = match.group(2)
                env_value = source.get(name)
                if env_value is None or env_value == "":
                    alias = None
                    if name.startswith("CATCHAT_"):
                        alias = "CLAWCHAT_" + name[len("CATCHAT_") :]
                    elif name.startswith("CLAWCHAT_"):
                        alias = "CATCHAT_" + name[len("CLAWCHAT_") :]
                    if alias is not None:
                        alias_value = source.get(alias)
                        if alias_value is not None and alias_value != "":
                            env_value = alias_value
                if default is not None and (env_value is None or env_value == ""):
                    return default
                if env_value is None:
                    return ""
                return env_value

            replaced = _ENV_PATTERN.sub(_replace, current)
            if replaced == current:
                break
            current = replaced
        return current

    if isinstance(value, str):
        return _expand_string(value)
    if isinstance(value, list):
        return [expand_env_vars(item, source) for item in value]
    if isinstance(value, tuple):
        return tuple(expand_env_vars(item, source) for item in value)
    if isinstance(value, dict):
        return {
            key: expand_env_vars(item, source) for key, item in value.items()
        }
    return value


class LlmConfig(BaseModel):
    """OpenAI-compatible LLM endpoint and context policy."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    provider: str = ""
    base_url: str = DEFAULT_LLM_BASE_URL
    api_key: str = ""
    model: str = DEFAULT_LLM_MODEL
    triage_model: str = DEFAULT_LLM_MODEL
    context_window_tokens: int = DEFAULT_CONTEXT_WINDOW_TOKENS
    high_watermark_ratio: float = DEFAULT_HIGH_WATERMARK_RATIO
    low_watermark_ratio: float = DEFAULT_LOW_WATERMARK_RATIO
    max_tool_iterations: int = DEFAULT_MAX_TOOL_ITERATIONS

    @field_validator("provider", "base_url", "model", "triage_model")
    @classmethod
    def _strip_strings(cls, value: str) -> str:
        return str(value).strip()

    @field_validator("context_window_tokens")
    @classmethod
    def _positive_window(cls, value: int) -> int:
        if int(value) <= 0:
            raise ValueError("context_window_tokens must be positive")
        return int(value)

    @field_validator("max_tool_iterations")
    @classmethod
    def _positive_iterations(cls, value: int) -> int:
        if int(value) < 1:
            raise ValueError("max_tool_iterations must be >= 1")
        return int(value)

    @model_validator(mode="after")
    def _validate_watermarks(self) -> LlmConfig:
        if not (0.0 < self.low_watermark_ratio < self.high_watermark_ratio <= 1.0):
            raise ValueError(
                "watermark ratios must satisfy 0 < low_watermark_ratio < "
                "high_watermark_ratio <= 1"
            )
        return self

    def model_validate_overrides(self) -> LlmConfig:
        """Return a copy with an empty triage model falling back to ``model``."""

        copy = self.model_copy()
        if not copy.triage_model:
            copy.triage_model = copy.model
        return copy


class SkillsPolicyConfig(BaseModel):
    """Guardrails for the autonomous skill governance engine."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    max_active_skills: int = DEFAULT_MAX_ACTIVE_SKILLS
    auto_create_cooldown_turns: int = DEFAULT_AUTO_CREATE_COOLDOWN_TURNS
    auto_create_cooldown_hours: int = DEFAULT_AUTO_CREATE_COOLDOWN_HOURS
    similarity_block_threshold: float = DEFAULT_SIMILARITY_BLOCK_THRESHOLD

    @field_validator("max_active_skills")
    @classmethod
    def _positive_max_skills(cls, value: int) -> int:
        if int(value) < 1:
            raise ValueError("max_active_skills must be >= 1")
        return int(value)

    @field_validator(
        "auto_create_cooldown_turns", "auto_create_cooldown_hours"
    )
    @classmethod
    def _non_negative_cooldown(cls, value: int) -> int:
        if int(value) < 0:
            raise ValueError("cooldown values must be >= 0")
        return int(value)

    @field_validator("similarity_block_threshold")
    @classmethod
    def _validate_threshold(cls, value: float) -> float:
        if not (0.0 <= float(value) <= 1.0):
            raise ValueError("similarity_block_threshold must be within [0, 1]")
        return float(value)


def _normalize_provider_map(
    providers: Mapping[str, Any] | None,
) -> dict[str, ProviderConfig]:
    result: dict[str, ProviderConfig] = {}
    if not isinstance(providers, Mapping):
        return result
    for name, raw in providers.items():
        key = str(name).strip()
        if not key:
            continue
        if isinstance(raw, ProviderConfig):
            result[key] = raw
        elif isinstance(raw, Mapping):
            data = dict(raw)
            if "baseUrl" in data and "base_url" not in data:
                data["base_url"] = data.get("baseUrl")
            if "apiKey" in data and "api_key" not in data:
                data["api_key"] = data.get("apiKey")
            if "defaultModel" in data and "default_model" not in data:
                data["default_model"] = data.get("defaultModel")
            result[key] = ProviderConfig(**data)
    return result


def _provider_to_data(provider: ProviderConfig | None) -> dict[str, Any]:
    if provider is None:
        return {}
    data: dict[str, Any] = {}
    if provider.base_url:
        data["base_url"] = provider.base_url
    if provider.api_key:
        data["api_key"] = provider.api_key
    if provider.default_model:
        data["model"] = provider.default_model
    return data


def _normalize_llm_field(value: Any) -> Any:
    return value.strip() if isinstance(value, str) else value


def _overlay_llm_fields(
    data: dict[str, Any], fields: Mapping[str, Any]
) -> None:
    for key, value in fields.items():
        if value is None or key not in LlmConfig.model_fields:
            continue
        if key == "provider" and not str(value).strip():
            continue
        if key in {"base_url", "api_key", "model", "triage_model"} and (
            str(value).strip() == ""
        ):
            # Preserve provider/default values when an upper layer leaves a
            # field blank; explicit non-empty values still win.
            continue
        data[key] = value


class BotConfig(BaseModel):
    """One bot persona and its per-bot overrides."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    id: str
    display_name: str
    account_id: str
    bot_token: str = ""
    bio: str = ""
    persona_template: str = "tech_friend"
    enabled: bool = True
    language: str = "zh-CN"
    soul_preset: str = ""
    custom_soul: str | None = None
    group_interest_threshold: int = Field(default=55, ge=0, le=100)
    feed_interest_threshold: int = Field(default=58, ge=0, le=100)
    social: SocialDriveConfig = Field(default_factory=SocialDriveConfig)
    heartbeat: HeartbeatConfig = Field(default_factory=HeartbeatConfig)
    memory_curator: MemoryCuratorConfig = Field(
        default_factory=MemoryCuratorConfig
    )
    timezone: str = ""
    enable_shell: bool = False
    enable_web: bool = True
    use_custom_llm: bool = False
    llm: dict[str, Any] = Field(default_factory=dict)

    _llm_defaults: LlmConfig | None = PrivateAttr(default=None)
    _providers: dict[str, ProviderConfig] = PrivateAttr(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _normalize_runtime_blocks(cls, value: Any) -> Any:
        if not isinstance(value, Mapping):
            return value
        raw = dict(value)
        for camel, snake in (
            ("accountId", "account_id"),
            ("displayName", "display_name"),
            ("enableWeb", "enable_web"),
            ("enableShell", "enable_shell"),
            ("useCustomLlm", "use_custom_llm"),
            ("token", "bot_token"),
            ("botToken", "bot_token"),
            ("soulPreset", "soul_preset"),
            ("customSoul", "custom_soul"),
            ("personaTemplate", "persona_template"),
        ):
            if camel in raw and snake not in raw:
                raw[snake] = raw.pop(camel)
        old_group = raw.get("group_interest_threshold", 55)
        old_feed = raw.get("feed_interest_threshold", 58)
        for key, old_value in (
            ("group_interest_threshold", old_group),
            ("feed_interest_threshold", old_feed),
        ):
            if key in raw:
                try:
                    number = int(old_value)
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"{key} must be an integer") from exc
                if not 0 <= number <= 100:
                    raise ValueError(f"{key} must be between 0 and 100")
        social_raw = raw.get("social")
        if isinstance(social_raw, SocialDriveConfig):
            social_values: dict[str, Any] = {
                "group_reply_threshold": social_raw.group_reply_threshold,
                "feed_reply_threshold": social_raw.feed_reply_threshold,
                "turn_continuation_drive": social_raw.turn_continuation_drive,
                "proactive_feed_post_drive": (
                    social_raw.proactive_feed_post_drive
                ),
                "proactive_dm_drive": social_raw.proactive_dm_drive,
            }
        elif social_raw is None:
            social_values = {}
        elif isinstance(social_raw, Mapping):
            social_values = dict(social_raw)
        else:
            raise ValueError("social must be a mapping")
        if "group_reply_threshold" not in social_values:
            social_values["group_reply_threshold"] = old_group
        if "feed_reply_threshold" not in social_values:
            social_values["feed_reply_threshold"] = old_feed
        social = SocialDriveConfig(**social_values)
        raw["social"] = social
        raw["group_interest_threshold"] = social.group_reply_threshold
        raw["feed_interest_threshold"] = social.feed_reply_threshold

        heartbeat_raw = raw.get("heartbeat")
        if isinstance(heartbeat_raw, HeartbeatConfig):
            heartbeat = heartbeat_raw
        elif heartbeat_raw is None:
            heartbeat = HeartbeatConfig()
        elif isinstance(heartbeat_raw, Mapping):
            heartbeat = HeartbeatConfig(**dict(heartbeat_raw))
        else:
            raise ValueError("heartbeat must be a mapping")
        raw["heartbeat"] = heartbeat

        curator_raw = raw.get("memory_curator")
        if curator_raw is None:
            curator_raw = raw.get("memoryCurator")
        if isinstance(curator_raw, MemoryCuratorConfig):
            curator = curator_raw
        elif curator_raw is None:
            curator = MemoryCuratorConfig()
        elif isinstance(curator_raw, Mapping):
            curator = MemoryCuratorConfig(**dict(curator_raw))
        else:
            raise ValueError("memory_curator must be a mapping")
        raw["memory_curator"] = curator
        if raw.get("timezone") is None:
            raw["timezone"] = ""
        return raw

    @model_validator(mode="after")
    def _sync_legacy_thresholds(self) -> BotConfig:
        self.group_interest_threshold = int(
            self.social.group_reply_threshold
        )
        self.feed_interest_threshold = int(
            self.social.feed_reply_threshold
        )
        return self

    @property
    def llm_override(self) -> dict[str, Any]:
        return self.llm

    @llm_override.setter
    def llm_override(self, value: Mapping[str, Any] | None) -> None:
        self.llm = dict(value or {})

    @field_validator("id")
    @classmethod
    def _validate_bot_id(cls, value: str) -> str:
        cleaned = str(value).strip()
        if not cleaned or not _BOT_ID_PATTERN.fullmatch(cleaned):
            raise ValueError(
                "bot id must match ^[A-Za-z0-9][A-Za-z0-9_-]*$ and cannot "
                "contain path separators"
            )
        return cleaned

    @field_validator("display_name", "account_id", "persona_template")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        cleaned = str(value).strip()
        if not cleaned:
            raise ValueError("field must not be empty")
        return cleaned

    @field_validator("llm", mode="before")
    @classmethod
    def _coerce_llm_overrides(cls, value: Any) -> dict[str, Any]:
        if value is None:
            return {}
        if isinstance(value, LlmConfig):
            return value.model_dump()
        if isinstance(value, dict):
            return dict(value)
        raise ValueError("llm overrides must be a mapping")

    def resolved_llm(
        self,
        default_or_runtime: Any = None,
        providers: Mapping[str, Any] | None = None,
    ) -> LlmConfig:
        """Resolve provider pool → defaults → bot override → final LLM config.

        Backwards compatible with ``bot.resolved_llm()`` and
        ``bot.resolved_llm(default_llm)`` while also accepting a
        :class:`RuntimeConfig` or an explicit provider mapping.
        """

        default_llm: LlmConfig
        provider_map: dict[str, ProviderConfig] = dict(self._providers)
        if default_or_runtime is None:
            default_llm = self._llm_defaults or LlmConfig()
        elif isinstance(default_or_runtime, RuntimeConfig):
            default_llm = default_or_runtime.defaults.llm
            provider_map = _normalize_provider_map(
                default_or_runtime.providers
            )
        elif isinstance(default_or_runtime, RuntimeDefaults):
            default_llm = default_or_runtime.llm
        elif isinstance(default_or_runtime, LlmConfig):
            default_llm = default_or_runtime
        elif isinstance(default_or_runtime, Mapping):
            raw_mapping = dict(default_or_runtime)
            if "llm" in raw_mapping and isinstance(
                raw_mapping.get("llm"), Mapping
            ):
                default_llm = LlmConfig.model_validate(raw_mapping["llm"])
                raw_providers = raw_mapping.get("providers")
                if isinstance(raw_providers, Mapping):
                    provider_map = _normalize_provider_map(raw_providers)
            else:
                default_llm = LlmConfig.model_validate(raw_mapping)
        else:
            default_llm = self._llm_defaults or LlmConfig()
        if providers is not None:
            provider_map.update(_normalize_provider_map(providers))

        data = LlmConfig().model_dump()
        default_provider = str(default_llm.provider or "").strip()
        provider_triage_default = ""
        if default_provider:
            provider_source = provider_map.get(default_provider)
            data.update(_provider_to_data(provider_source))
            data["provider"] = default_provider
            if (
                provider_source is not None
                and provider_source.default_model
            ):
                provider_triage_default = provider_source.default_model
        explicit_defaults = {
            field: getattr(default_llm, field)
            for field in LlmConfig.model_fields
            if field in default_llm.model_fields_set
        }
        _overlay_llm_fields(data, explicit_defaults)

        override_data = self.llm if isinstance(self.llm, Mapping) else {}
        override_provider = str(
            override_data.get("provider") or ""
        ).strip()
        if override_provider:
            override_source = provider_map.get(override_provider)
            data.update(_provider_to_data(override_source))
            data["provider"] = override_provider
            if (
                override_source is not None
                and override_source.default_model
            ):
                provider_triage_default = override_source.default_model
        _overlay_llm_fields(data, override_data)
        explicit_triage = bool(
            str(explicit_defaults.get("triage_model") or "").strip()
        ) or bool(
            str(
                _normalize_llm_field(override_data.get("triage_model"))
                or ""
            ).strip()
        )
        if (
            not explicit_triage
            and provider_triage_default
        ):
            data["triage_model"] = provider_triage_default
        resolved = LlmConfig.model_validate(data)
        if not resolved.triage_model:
            resolved.triage_model = resolved.model
        return resolved


_WEB_CONFIG_ALIASES = {
    "provider": "provider",
    "tavily_api_key": "tavily_api_key",
    "tavilyApiKey": "tavily_api_key",
    "serper_api_key": "serper_api_key",
    "serperApiKey": "serper_api_key",
    "brave_api_key": "brave_api_key",
    "braveApiKey": "brave_api_key",
    "fetch_timeout_seconds": "fetch_timeout_seconds",
    "fetchTimeoutSeconds": "fetch_timeout_seconds",
    "fetch_max_chars": "fetch_max_chars",
    "fetchMaxChars": "fetch_max_chars",
}


class RuntimeDefaults(BaseModel):
    """Shared defaults applied to every bot unless overridden."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    llm: LlmConfig = Field(default_factory=LlmConfig)
    skills: SkillsPolicyConfig = Field(default_factory=SkillsPolicyConfig)
    web: WebToolsConfig = Field(default_factory=WebToolsConfig)
    timezone: str = ""

    @field_validator("llm", mode="before")
    @classmethod
    def _coerce_llm(cls, value: Any) -> Any:
        return {} if value is None else value

    @field_validator("skills", mode="before")
    @classmethod
    def _coerce_skills(cls, value: Any) -> Any:
        return {} if value is None else value

    @field_validator("web", mode="before")
    @classmethod
    def _coerce_web(cls, value: Any) -> Any:
        if value is None:
            return WebToolsConfig()
        if isinstance(value, WebToolsConfig):
            return value
        if isinstance(value, Mapping):
            data: dict[str, Any] = {}
            for key, item in value.items():
                mapped = _WEB_CONFIG_ALIASES.get(str(key))
                if mapped is not None:
                    data[mapped] = item
            return WebToolsConfig(**data)
        return value


# Alias matching the conceptual "DefaultsConfig" name.
DefaultsConfig = RuntimeDefaults


class RuntimeConfig(BaseModel):
    """Top-level ``bots.yaml`` configuration."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    control_host: str = "127.0.0.1"
    control_port: int = 8788
    chat_server_url: str = "http://127.0.0.1:8787"
    bots_dir: Path = Field(default_factory=lambda: Path("./bots"))
    timezone: str = ""
    world_state_enabled: bool = False
    world_fallback_enabled: bool = False
    world_event_extract_enabled: bool = True
    world_user_presence_fallback_enabled: bool = True
    world_onsite_leave_fallback_enabled: bool = True
    providers: dict[str, ProviderConfig] = Field(default_factory=dict)
    defaults: RuntimeDefaults = Field(default_factory=RuntimeDefaults)
    bots: list[BotConfig] = Field(default_factory=list)

    _source_path: Path | None = PrivateAttr(default=None)

    @field_validator(
        "world_state_enabled", "world_fallback_enabled", mode="before"
    )
    @classmethod
    def _coerce_world_bool(
        cls, value: Any, info: ValidationInfo
    ) -> bool:
        return _parse_bool(value, False)

    @field_validator("world_event_extract_enabled", mode="before")
    @classmethod
    def _coerce_world_event_extract_bool(
        cls, value: Any, info: ValidationInfo
    ) -> bool:
        return _parse_bool(value, True)

    @field_validator(
        "world_user_presence_fallback_enabled", mode="before"
    )
    @classmethod
    def _coerce_world_user_presence_fallback_bool(
        cls, value: Any, info: ValidationInfo
    ) -> bool:
        return _parse_bool(value, True)

    @field_validator(
        "world_onsite_leave_fallback_enabled", mode="before"
    )
    @classmethod
    def _coerce_world_onsite_leave_fallback_bool(
        cls, value: Any, info: ValidationInfo
    ) -> bool:
        return _parse_bool(value, True)

    @field_validator("bots_dir", mode="before")
    @classmethod
    def _coerce_bots_dir(cls, value: Any) -> Path:
        return Path(str(value))

    @field_validator("providers", mode="before")
    @classmethod
    def _coerce_providers(cls, value: Any) -> Any:
        if value is None:
            return {}
        if isinstance(value, Mapping):
            return _normalize_provider_map(value)
        return value

    @model_validator(mode="after")
    def _link_defaults(self) -> RuntimeConfig:
        if not str(self.timezone or "").strip() and str(
            self.defaults.timezone or ""
        ).strip():
            self.timezone = str(self.defaults.timezone).strip()
        elif not str(self.timezone or "").strip():
            self.timezone = env_first(
                None,
                "CATCHAT_TIMEZONE",
                "CLAWCHAT_TIMEZONE",
                "",
            ).strip()
        else:
            self.timezone = str(self.timezone or "").strip()
        for bot in self.bots:
            bot._llm_defaults = self.defaults.llm
            bot._providers = dict(self.providers)
        fields_set = set(self.model_fields_set)
        if "world_state_enabled" not in fields_set:
            raw_enabled = env_first(
                None,
                "CATCHAT_WORLD_STATE_ENABLED",
                "CLAWCHAT_WORLD_STATE_ENABLED",
                "",
            )
            if raw_enabled != "":
                self.world_state_enabled = _parse_bool(
                    raw_enabled, False
                )
        if "world_fallback_enabled" not in fields_set:
            raw_fallback = env_first(
                None,
                "CATCHAT_WORLD_FALLBACK_ENABLED",
                "CLAWCHAT_WORLD_FALLBACK_ENABLED",
                "",
            )
            if raw_fallback != "":
                self.world_fallback_enabled = _parse_bool(
                    raw_fallback, False
                )
        if "world_event_extract_enabled" not in fields_set:
            raw_event = env_first(
                None,
                "CATCHAT_WORLD_EVENT_EXTRACT_ENABLED",
                "CLAWCHAT_WORLD_EVENT_EXTRACT_ENABLED",
                "",
            )
            if raw_event != "":
                self.world_event_extract_enabled = _parse_bool(
                    raw_event, True
                )
        if "world_user_presence_fallback_enabled" not in fields_set:
            raw_user_presence = env_first(
                None,
                "CATCHAT_WORLD_USER_PRESENCE_FALLBACK_ENABLED",
                "CLAWCHAT_WORLD_USER_PRESENCE_FALLBACK_ENABLED",
                "",
            )
            if raw_user_presence != "":
                self.world_user_presence_fallback_enabled = _parse_bool(
                    raw_user_presence, True
                )
        if "world_onsite_leave_fallback_enabled" not in fields_set:
            raw_onsite_leave = env_first(
                None,
                "CATCHAT_WORLD_ONSITE_LEAVE_FALLBACK_ENABLED",
                "CLAWCHAT_WORLD_ONSITE_LEAVE_FALLBACK_ENABLED",
                "",
            )
            if raw_onsite_leave != "":
                self.world_onsite_leave_fallback_enabled = _parse_bool(
                    raw_onsite_leave, True
                )
        return self

    def refresh_links(self) -> RuntimeConfig:
        """Re-attach shared defaults/providers after runtime mutations."""

        self._link_defaults()
        for bot in self.bots:
            bot._llm_defaults = self.defaults.llm
            bot._providers = dict(self.providers)
        return self

    @property
    def llm(self) -> LlmConfig:
        return self.defaults.llm

    @property
    def skills(self) -> SkillsPolicyConfig:
        return self.defaults.skills

    @property
    def web(self) -> WebToolsConfig:
        return self.defaults.web

    @classmethod
    def from_yaml(
        cls,
        path: str | Path,
        env: Mapping[str, str] | None = None,
    ) -> RuntimeConfig:
        config_path = Path(path)
        if not config_path.is_file():
            raise FileNotFoundError(f"bots config file not found: {config_path}")
        raw_text = config_path.read_text(encoding="utf-8")
        data = yaml.safe_load(raw_text)
        if data is None:
            data = {}
        if not isinstance(data, dict):
            raise TypeError("bots config root must be a YAML mapping")
        expanded = expand_env_vars(data, env)
        source_env = os.environ if env is None else env
        runtime_section = expanded.get("runtime") or {}
        defaults_section = expanded.get("defaults") or {}
        bots_section = expanded.get("bots") or []
        providers_section = expanded.get("providers") or {}
        if not isinstance(runtime_section, dict):
            raise TypeError("runtime section must be a mapping")
        if not isinstance(defaults_section, dict):
            raise TypeError("defaults section must be a mapping")
        if not isinstance(bots_section, list):
            raise TypeError("bots section must be a list")
        if not isinstance(providers_section, dict):
            raise TypeError("providers section must be a mapping")

        merged: dict[str, Any] = dict(runtime_section)
        # Normalize camelCase aliases for the two world switches.
        if (
            "world_state_enabled" not in runtime_section
            and "worldStateEnabled" in runtime_section
        ):
            merged["world_state_enabled"] = runtime_section.get(
                "worldStateEnabled"
            )
        if (
            "world_fallback_enabled" not in runtime_section
            and "worldFallbackEnabled" in runtime_section
        ):
            merged["world_fallback_enabled"] = runtime_section.get(
                "worldFallbackEnabled"
            )
        if (
            "world_event_extract_enabled" not in runtime_section
            and "worldEventExtractEnabled" in runtime_section
        ):
            merged["world_event_extract_enabled"] = runtime_section.get(
                "worldEventExtractEnabled"
            )
        if (
            "world_user_presence_fallback_enabled"
            not in runtime_section
            and "worldUserPresenceFallbackEnabled"
            in runtime_section
        ):
            merged["world_user_presence_fallback_enabled"] = (
                runtime_section.get(
                    "worldUserPresenceFallbackEnabled"
                )
            )
        if (
            "world_onsite_leave_fallback_enabled"
            not in runtime_section
            and "worldOnsiteLeaveFallbackEnabled"
            in runtime_section
        ):
            merged["world_onsite_leave_fallback_enabled"] = (
                runtime_section.get(
                    "worldOnsiteLeaveFallbackEnabled"
                )
            )
        raw_state_yaml = merged.get("world_state_enabled")
        if "world_state_enabled" not in merged or raw_state_yaml is None:
            raw_state = env_first(
                source_env,
                "CATCHAT_WORLD_STATE_ENABLED",
                "CLAWCHAT_WORLD_STATE_ENABLED",
                "",
            )
            merged["world_state_enabled"] = _parse_bool(
                raw_state, False
            )
        else:
            merged["world_state_enabled"] = _parse_bool(
                raw_state_yaml, False
            )
        raw_fallback_yaml = merged.get("world_fallback_enabled")
        if (
            "world_fallback_enabled" not in merged
            or raw_fallback_yaml is None
        ):
            raw_fallback = env_first(
                source_env,
                "CATCHAT_WORLD_FALLBACK_ENABLED",
                "CLAWCHAT_WORLD_FALLBACK_ENABLED",
                "",
            )
            merged["world_fallback_enabled"] = (
                _parse_bool(raw_fallback, False)
                if raw_fallback != ""
                else False
            )
        else:
            merged["world_fallback_enabled"] = _parse_bool(
                raw_fallback_yaml, False
            )
        raw_event_yaml = merged.get("world_event_extract_enabled")
        if (
            "world_event_extract_enabled" not in merged
            or raw_event_yaml is None
        ):
            raw_event = env_first(
                source_env,
                "CATCHAT_WORLD_EVENT_EXTRACT_ENABLED",
                "CLAWCHAT_WORLD_EVENT_EXTRACT_ENABLED",
                "",
            )
            merged["world_event_extract_enabled"] = (
                _parse_bool(raw_event, True)
                if raw_event != ""
                else True
            )
        else:
            merged["world_event_extract_enabled"] = _parse_bool(
                raw_event_yaml, True
            )
        raw_user_presence_yaml = merged.get(
            "world_user_presence_fallback_enabled"
        )
        if (
            "world_user_presence_fallback_enabled" not in merged
            or raw_user_presence_yaml is None
        ):
            raw_user_presence = env_first(
                source_env,
                "CATCHAT_WORLD_USER_PRESENCE_FALLBACK_ENABLED",
                "CLAWCHAT_WORLD_USER_PRESENCE_FALLBACK_ENABLED",
                "",
            )
            merged["world_user_presence_fallback_enabled"] = (
                _parse_bool(raw_user_presence, True)
                if raw_user_presence != ""
                else True
            )
        else:
            merged["world_user_presence_fallback_enabled"] = _parse_bool(
                raw_user_presence_yaml, True
            )
        raw_onsite_leave_yaml = merged.get(
            "world_onsite_leave_fallback_enabled"
        )
        if (
            "world_onsite_leave_fallback_enabled" not in merged
            or raw_onsite_leave_yaml is None
        ):
            raw_onsite_leave = env_first(
                source_env,
                "CATCHAT_WORLD_ONSITE_LEAVE_FALLBACK_ENABLED",
                "CLAWCHAT_WORLD_ONSITE_LEAVE_FALLBACK_ENABLED",
                "",
            )
            merged["world_onsite_leave_fallback_enabled"] = (
                _parse_bool(raw_onsite_leave, True)
                if raw_onsite_leave != ""
                else True
            )
        else:
            merged["world_onsite_leave_fallback_enabled"] = _parse_bool(
                raw_onsite_leave_yaml, True
            )
        merged["defaults"] = defaults_section
        merged["bots"] = bots_section
        merged["providers"] = providers_section
        timezone_value = expanded.get("timezone")
        if timezone_value is None:
            timezone_value = defaults_section.get("timezone")
        if not str(timezone_value or "").strip():
            timezone_value = env_first(
                source_env,
                "CATCHAT_TIMEZONE",
                "CLAWCHAT_TIMEZONE",
                "",
            )
        merged["timezone"] = str(timezone_value or "").strip()
        config = cls.model_validate(merged)
        try:
            config._source_path = config_path.resolve()
        except OSError:
            config._source_path = config_path
        raw_web = defaults_section.get("web")
        explicit_web_fields: set[str] = set()
        if isinstance(raw_web, Mapping):
            for key in raw_web:
                mapped = _WEB_CONFIG_ALIASES.get(str(key))
                if mapped is not None:
                    explicit_web_fields.add(mapped)
        env_web_defaults = {
            "provider": source_env.get("WEB_SEARCH_PROVIDER", "auto"),
            "tavily_api_key": source_env.get("TAVILY_API_KEY", ""),
            "serper_api_key": source_env.get("SERPER_API_KEY", ""),
            "brave_api_key": source_env.get("BRAVE_API_KEY", ""),
            "fetch_timeout_seconds": source_env.get(
                "WEB_FETCH_TIMEOUT_SECONDS", "15.0"
            ),
            "fetch_max_chars": source_env.get(
                "WEB_FETCH_MAX_CHARS", "8000"
            ),
        }
        web_values: dict[str, Any] = {
            name: getattr(config.defaults.web, name)
            for name in env_web_defaults
        }
        for name, env_default in env_web_defaults.items():
            if name not in explicit_web_fields:
                web_values[name] = env_default
        config.defaults.web = WebToolsConfig(**web_values)
        # Pydantic may copy nested models during validation; ensure references
        # to the defaults/providers are always attached.
        for bot in config.bots:
            bot._llm_defaults = config.defaults.llm
            bot._providers = dict(config.providers)
        return config

    @classmethod
    def from_file(
        cls,
        path: str | Path,
        env: Mapping[str, str] | None = None,
    ) -> RuntimeConfig:
        return cls.from_yaml(path, env=env)


def load_config(
    path: str | Path | None = None,
    env: Mapping[str, str] | None = None,
) -> RuntimeConfig:
    """Load a :class:`RuntimeConfig` from YAML with environment expansion."""

    source = os.environ if env is None else env
    if path is None:
        configured = env_first(
            source,
            "CATCHAT_BOTS_CONFIG",
            "CLAWCHAT_BOTS_CONFIG",
            DEFAULT_BOTS_CONFIG_PATH,
        )
        path = configured
    return RuntimeConfig.from_yaml(path, env=env)


def load_bots_config(
    path: str | Path | None = None,
    env: Mapping[str, str] | None = None,
) -> RuntimeConfig:
    """Alias kept for callers that prefer an explicit name."""

    return load_config(path, env=env)


__all__ = [
    "WEB_SEARCH_PROVIDERS",
    "BotConfig",
    "DefaultsConfig",
    "HeartbeatConfig",
    "LlmConfig",
    "MemoryCuratorConfig",
    "ProviderConfig",
    "RuntimeConfig",
    "RuntimeDefaults",
    "SkillsPolicyConfig",
    "SocialDriveConfig",
    "WebToolsConfig",
    "env_first",
    "expand_env_vars",
    "load_bots_config",
    "load_config",
    "load_dotenv_if_present",
]
