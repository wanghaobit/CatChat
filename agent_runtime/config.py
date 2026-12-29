"""Configuration loading for the ClawChat agent runtime.

The runtime is configured through a YAML file (``bots.yaml`` by default).  It
supports ``${ENV_VAR}`` and ``${ENV_VAR:-default}`` interpolation in every
string value, mirroring the syntax used by the deployment templates.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    field_validator,
    model_validator,
)

_ENV_PATTERN = re.compile(
    r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}"
)
_BOT_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
_MAX_ENV_EXPANSION_DEPTH = 10

DEFAULT_BOTS_CONFIG_PATH = "bots.yaml"
DEFAULT_LLM_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_LLM_MODEL = "deepseek-chat"
DEFAULT_CONTEXT_WINDOW_TOKENS = 64_000
DEFAULT_HIGH_WATERMARK_RATIO = 0.80
DEFAULT_LOW_WATERMARK_RATIO = 0.35
DEFAULT_MAX_TOOL_ITERATIONS = 8
DEFAULT_MAX_ACTIVE_SKILLS = 30
DEFAULT_AUTO_CREATE_COOLDOWN_TURNS = 20
DEFAULT_AUTO_CREATE_COOLDOWN_HOURS = 24
DEFAULT_SIMILARITY_BLOCK_THRESHOLD = 0.45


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

    base_url: str = DEFAULT_LLM_BASE_URL
    api_key: str = ""
    model: str = DEFAULT_LLM_MODEL
    triage_model: str = DEFAULT_LLM_MODEL
    context_window_tokens: int = DEFAULT_CONTEXT_WINDOW_TOKENS
    high_watermark_ratio: float = DEFAULT_HIGH_WATERMARK_RATIO
    low_watermark_ratio: float = DEFAULT_LOW_WATERMARK_RATIO
    max_tool_iterations: int = DEFAULT_MAX_TOOL_ITERATIONS

    @field_validator("base_url", "model", "triage_model")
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


class BotConfig(BaseModel):
    """One bot persona and its per-bot overrides."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    id: str
    display_name: str
    account_id: str
    bot_token: str = ""
    bio: str = ""
    persona_template: str = "tech_friend"
    group_interest_threshold: int = Field(default=55, ge=0, le=100)
    feed_interest_threshold: int = Field(default=58, ge=0, le=100)
    enable_shell: bool = False
    llm: dict[str, Any] = Field(default_factory=dict)

    _llm_defaults: LlmConfig | None = PrivateAttr(default=None)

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

    def resolved_llm(self) -> LlmConfig:
        """Merge this bot's ``llm`` overrides onto the runtime defaults."""

        base = self._llm_defaults or LlmConfig()
        data = base.model_dump()
        for key, value in self.llm.items():
            if value is None:
                continue
            if key in LlmConfig.model_fields:
                data[key] = value
        resolved = LlmConfig.model_validate(data)
        if not resolved.triage_model:
            resolved.triage_model = resolved.model
        return resolved


class RuntimeDefaults(BaseModel):
    """Shared defaults applied to every bot unless overridden."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    llm: LlmConfig = Field(default_factory=LlmConfig)
    skills: SkillsPolicyConfig = Field(default_factory=SkillsPolicyConfig)

    @field_validator("llm", mode="before")
    @classmethod
    def _coerce_llm(cls, value: Any) -> Any:
        return {} if value is None else value

    @field_validator("skills", mode="before")
    @classmethod
    def _coerce_skills(cls, value: Any) -> Any:
        return {} if value is None else value


class RuntimeConfig(BaseModel):
    """Top-level ``bots.yaml`` configuration."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    control_host: str = "127.0.0.1"
    control_port: int = 8788
    chat_server_url: str = "http://127.0.0.1:8787"
    bots_dir: Path = Field(default_factory=lambda: Path("./bots"))
    defaults: RuntimeDefaults = Field(default_factory=RuntimeDefaults)
    bots: list[BotConfig] = Field(default_factory=list)

    @field_validator("bots_dir", mode="before")
    @classmethod
    def _coerce_bots_dir(cls, value: Any) -> Path:
        return Path(str(value))

    @model_validator(mode="after")
    def _link_defaults(self) -> RuntimeConfig:
        for bot in self.bots:
            bot._llm_defaults = self.defaults.llm
        return self

    @property
    def llm(self) -> LlmConfig:
        return self.defaults.llm

    @property
    def skills(self) -> SkillsPolicyConfig:
        return self.defaults.skills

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
        runtime_section = expanded.get("runtime") or {}
        defaults_section = expanded.get("defaults") or {}
        bots_section = expanded.get("bots") or []
        if not isinstance(runtime_section, dict):
            raise TypeError("runtime section must be a mapping")
        if not isinstance(defaults_section, dict):
            raise TypeError("defaults section must be a mapping")
        if not isinstance(bots_section, list):
            raise TypeError("bots section must be a list")

        merged: dict[str, Any] = dict(runtime_section)
        merged["defaults"] = defaults_section
        merged["bots"] = bots_section
        config = cls.model_validate(merged)
        # Pydantic may copy nested models during validation; ensure references
        # to the defaults are always attached.
        for bot in config.bots:
            bot._llm_defaults = config.defaults.llm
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
        configured = source.get("CLAWCHAT_BOTS_CONFIG") or DEFAULT_BOTS_CONFIG_PATH
        path = configured
    return RuntimeConfig.from_yaml(path, env=env)


def load_bots_config(
    path: str | Path | None = None,
    env: Mapping[str, str] | None = None,
) -> RuntimeConfig:
    """Alias kept for callers that prefer an explicit name."""

    return load_config(path, env=env)


__all__ = [
    "BotConfig",
    "LlmConfig",
    "RuntimeConfig",
    "RuntimeDefaults",
    "SkillsPolicyConfig",
    "expand_env_vars",
    "load_bots_config",
    "load_config",
    "load_dotenv_if_present",
]
