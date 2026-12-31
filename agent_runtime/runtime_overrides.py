"""Runtime hot overrides, API-key masking and config proxy helpers."""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import inspect
import json
import logging
import os
import re
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from .config import (
    HeartbeatConfig,
    LlmConfig,
    ProviderConfig,
    RuntimeConfig,
    SocialDriveConfig,
    WebToolsConfig,
)
from .llm_client import OpenAICompatibleClient
from .timezone_utils import validate_timezone

logger = logging.getLogger("agent_runtime.runtime_overrides")

OVERRIDES_FILENAME = "_runtime_overrides.json"
UNSET = object()
_MIN_CONTEXT_WINDOW_TOKENS = 4096
_HHMM_PATTERN = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")

_SOCIAL_FIELDS = (
    "group_reply_threshold",
    "feed_reply_threshold",
    "turn_continuation_drive",
    "proactive_feed_post_drive",
    "proactive_dm_drive",
)
_HEARTBEAT_FIELDS = (
    "enabled",
    "min_interval_minutes",
    "max_interval_minutes",
    "quiet_hours_start",
    "quiet_hours_end",
    "max_daily_proactive_posts",
    "max_daily_proactive_dms",
)
_SOCIAL_ALIASES = {
    "group_reply_threshold": "group_reply_threshold",
    "groupReplyThreshold": "group_reply_threshold",
    "feed_reply_threshold": "feed_reply_threshold",
    "feedReplyThreshold": "feed_reply_threshold",
    "turn_continuation_drive": "turn_continuation_drive",
    "turnContinuationDrive": "turn_continuation_drive",
    "proactive_feed_post_drive": "proactive_feed_post_drive",
    "proactiveFeedPostDrive": "proactive_feed_post_drive",
    "proactive_dm_drive": "proactive_dm_drive",
    "proactiveDmDrive": "proactive_dm_drive",
}
_HEARTBEAT_ALIASES = {
    "enabled": "enabled",
    "min_interval_minutes": "min_interval_minutes",
    "minIntervalMinutes": "min_interval_minutes",
    "max_interval_minutes": "max_interval_minutes",
    "maxIntervalMinutes": "max_interval_minutes",
    "quiet_hours_start": "quiet_hours_start",
    "quietHoursStart": "quiet_hours_start",
    "quiet_hours_end": "quiet_hours_end",
    "quietHoursEnd": "quiet_hours_end",
    "max_daily_proactive_posts": "max_daily_proactive_posts",
    "maxDailyProactivePosts": "max_daily_proactive_posts",
    "max_daily_proactive_dms": "max_daily_proactive_dms",
    "maxDailyProactiveDms": "max_daily_proactive_dms",
}
_LLM_FIELD_ALIASES = {
    "provider": "provider",
    "base_url": "base_url",
    "baseUrl": "base_url",
    "api_key": "api_key",
    "apiKey": "api_key",
    "model": "model",
    "triage_model": "triage_model",
    "triageModel": "triage_model",
    "context_window_tokens": "context_window_tokens",
    "contextWindowTokens": "context_window_tokens",
    "high_watermark_ratio": "high_watermark_ratio",
    "highWatermarkRatio": "high_watermark_ratio",
    "low_watermark_ratio": "low_watermark_ratio",
    "lowWatermarkRatio": "low_watermark_ratio",
    "max_tool_iterations": "max_tool_iterations",
    "maxToolIterations": "max_tool_iterations",
}
_PROVIDER_FIELD_ALIASES = {
    "base_url": "base_url",
    "baseUrl": "base_url",
    "api_key": "api_key",
    "apiKey": "api_key",
    "default_model": "default_model",
    "defaultModel": "default_model",
}


def _pick(mapping: Any, *keys: str, default: Any = None) -> Any:
    if not isinstance(mapping, Mapping):
        return default
    for key in keys:
        if key in mapping:
            return mapping[key]
    return default


def _coerce_bool_flag(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value or "").strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    return default


def mask_api_key(api_key: str) -> str:
    """Mask an API key for safe API output; never returns the raw key."""

    if api_key is None:
        return ""
    text = str(api_key)
    if not text:
        return ""
    if len(text) <= 8:
        return "****"
    return f"{text[:3]}****{text[-4:]}"


def _overrides_path(bots_dir: str | Path) -> Path:
    return Path(bots_dir) / OVERRIDES_FILENAME


def load_runtime_overrides(bots_dir: str | Path) -> dict[str, Any]:
    path = _overrides_path(bots_dir)
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("failed to load runtime overrides %s: %s", path, exc)
        return {}
    return dict(raw) if isinstance(raw, Mapping) else {}


def _save_runtime_overrides(
    bots_dir: str | Path, overrides: Mapping[str, Any]
) -> Path:
    path = _overrides_path(bots_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(path.parent),
            prefix=".runtime_overrides.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            json.dump(
                overrides,
                handle,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        os.replace(tmp_path, path)
        tmp_path = None
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return path
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def save_runtime_overrides(
    bots_dir: str | Path, overrides: Mapping[str, Any]
) -> Path:
    return _save_runtime_overrides(bots_dir, overrides)


def _normalize_llm_raw(raw: Any) -> dict[str, Any]:
    if isinstance(raw, LlmConfig):
        return raw.model_dump()
    if not isinstance(raw, Mapping):
        return {}
    normalized: dict[str, Any] = {}
    for key, value in raw.items():
        field = _LLM_FIELD_ALIASES.get(str(key), str(key))
        if field in LlmConfig.model_fields:
            normalized[field] = value
    return normalized


def _merge_llm_config(existing: LlmConfig, raw: Any) -> LlmConfig:
    incoming = _normalize_llm_raw(raw)
    data = existing.model_dump()
    provider = incoming.get("provider")
    if provider is not None and str(provider).strip():
        data["provider"] = str(provider).strip()
    for key, value in incoming.items():
        if key == "provider" or value is None:
            continue
        if key == "api_key":
            if not str(value).strip():
                continue
            data[key] = str(value)
        elif key in {"base_url", "model", "triage_model"}:
            if not str(value).strip():
                continue
            data[key] = str(value).strip()
        elif key in LlmConfig.model_fields:
            data[key] = value
    if not data.get("triage_model"):
        data["triage_model"] = data.get("model")
    return LlmConfig.model_validate(data)


def _merge_provider_config(
    existing: ProviderConfig | None, raw: Any
) -> ProviderConfig:
    if isinstance(raw, ProviderConfig):
        incoming = raw
        base_url = incoming.base_url
        api_key = incoming.api_key
        default_model = incoming.default_model
    elif isinstance(raw, Mapping):
        base_url_raw = _pick(raw, "base_url", "baseUrl")
        api_key_raw = _pick(raw, "api_key", "apiKey")
        default_model_raw = _pick(raw, "default_model", "defaultModel")
        base_url = (
            ""
            if base_url_raw is None
            else str(base_url_raw).strip()
        )
        api_key = "" if api_key_raw is None else str(api_key_raw)
        default_model = (
            ""
            if default_model_raw is None
            else str(default_model_raw).strip()
        )
    else:
        raise TypeError("provider config must be an object")
    final_base = base_url
    final_key = api_key
    final_model = default_model
    if existing is not None:
        if not final_base:
            final_base = existing.base_url
        if not final_key.strip():
            final_key = existing.api_key
        if not final_model:
            final_model = existing.default_model
    return ProviderConfig(
        base_url=final_base,
        api_key=final_key,
        default_model=final_model,
    )


def _merge_bot_llm_override(
    existing: Mapping[str, Any], raw: Any
) -> dict[str, Any]:
    result = dict(existing)
    incoming = _normalize_llm_raw(raw)
    incoming_provider = str(incoming.get("provider") or "").strip()
    existing_provider = str(result.get("provider") or "").strip()
    if incoming_provider and incoming_provider != existing_provider:
        for key in ("base_url", "api_key", "triage_model"):
            if not str(incoming.get(key) or "").strip():
                result.pop(key, None)
    for key, value in incoming.items():
        if value is None:
            continue
        if key == "api_key":
            if not str(value).strip():
                continue
            result[key] = str(value)
        elif key in {"base_url", "model", "triage_model"}:
            if not str(value).strip():
                continue
            result[key] = str(value).strip()
        elif key == "provider":
            result[key] = str(value).strip()
        elif key in LlmConfig.model_fields:
            result[key] = value
    return result


def _normalize_social_raw(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        return {}
    normalized: dict[str, Any] = {}
    for key, value in raw.items():
        field = _SOCIAL_ALIASES.get(str(key))
        if field is not None:
            normalized[field] = value
    return normalized


def _validate_social_number(field: str, value: Any) -> int:
    if isinstance(value, bool):
        raise TypeError(f"{field} must be an integer between 0 and 100")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"{field} must be an integer between 0 and 100"
        ) from exc
    if isinstance(value, float) and not float(value).is_integer():
        raise ValueError(f"{field} must be an integer between 0 and 100")
    if number < 0 or number > 100:
        raise ValueError(f"{field} must be between 0 and 100")
    return number


def _merge_social(
    existing: SocialDriveConfig, raw: Any
) -> SocialDriveConfig:
    values = {
        field: getattr(existing, field) for field in _SOCIAL_FIELDS
    }
    for key, value in _normalize_social_raw(raw).items():
        if value is not None:
            values[key] = _validate_social_number(key, value)
    return SocialDriveConfig(**values)


def _normalize_heartbeat_raw(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        return {}
    normalized: dict[str, Any] = {}
    for key, value in raw.items():
        field = _HEARTBEAT_ALIASES.get(str(key))
        if field is not None:
            normalized[field] = value
    return normalized


def _merge_heartbeat(
    existing: HeartbeatConfig, raw: Any
) -> HeartbeatConfig:
    values = {
        field: getattr(existing, field) for field in _HEARTBEAT_FIELDS
    }
    for key, value in _normalize_heartbeat_raw(raw).items():
        if value is None:
            continue
        if key in {"quiet_hours_start", "quiet_hours_end"}:
            text = str(value).strip()
            if not _HHMM_PATTERN.fullmatch(text):
                raise ValueError(f"{key} must be HH:MM")
            values[key] = text
        else:
            values[key] = value
    return HeartbeatConfig(**values)


def _validate_context_window_tokens(raw: Any) -> None:
    normalized = _normalize_llm_raw(raw)
    value = normalized.get("context_window_tokens")
    if value is None:
        return
    try:
        tokens = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "context_window_tokens must be an integer"
        ) from exc
    if tokens < _MIN_CONTEXT_WINDOW_TOKENS:
        raise ValueError(
            f"context_window_tokens must be >= {_MIN_CONTEXT_WINDOW_TOKENS}"
        )


def _canonical_overrides(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        return {"global": {}, "bots": {}}
    global_section: dict[str, Any] = {}
    nested_global = raw.get("global")
    if isinstance(nested_global, Mapping):
        global_section.update(dict(nested_global))
    for key in ("timezone", "providers", "default_llm", "defaultLlm", "llm"):
        if key in raw and key not in global_section:
            global_section[key] = raw[key]
    if "defaultLlm" in global_section and "default_llm" not in global_section:
        global_section["default_llm"] = global_section.pop("defaultLlm")
    normalized_global: dict[str, Any] = {}
    if "timezone" in global_section:
        normalized_global["timezone"] = global_section["timezone"]
    for canonical, aliases, default in (
        (
            "world_state_enabled",
            ("world_state_enabled", "worldStateEnabled"),
            False,
        ),
        (
            "world_fallback_enabled",
            ("world_fallback_enabled", "worldFallbackEnabled"),
            False,
        ),
        (
            "world_event_extract_enabled",
            ("world_event_extract_enabled", "worldEventExtractEnabled"),
            True,
        ),
    ):
        raw_flag = _pick(global_section, *aliases)
        if raw_flag is not None:
            normalized_global[canonical] = _coerce_bool_flag(
                raw_flag, default
            )
    if isinstance(global_section.get("providers"), Mapping):
        providers: dict[str, Any] = {}
        for name, provider_raw in global_section["providers"].items():
            if isinstance(provider_raw, ProviderConfig):
                providers[str(name)] = {
                    "base_url": provider_raw.base_url,
                    "api_key": provider_raw.api_key,
                    "default_model": provider_raw.default_model,
                }
            elif isinstance(provider_raw, Mapping):
                provider_data = {
                    "base_url": _pick(
                        provider_raw, "base_url", "baseUrl", default=""
                    ),
                    "api_key": _pick(
                        provider_raw, "api_key", "apiKey", default=""
                    ),
                    "default_model": _pick(
                        provider_raw,
                        "default_model",
                        "defaultModel",
                        default="",
                    ),
                }
                providers[str(name)] = provider_data
        normalized_global["providers"] = providers
    default_raw = global_section.get(
        "default_llm", global_section.get("llm")
    )
    if isinstance(default_raw, Mapping):
        normalized_global["default_llm"] = _normalize_llm_raw(default_raw)
    elif isinstance(default_raw, LlmConfig):
        normalized_global["default_llm"] = default_raw.model_dump()

    bots_section: dict[str, Any] = {}
    raw_bots = raw.get("bots")
    if isinstance(raw_bots, Mapping):
        for bot_key, bot_raw in raw_bots.items():
            if not isinstance(bot_raw, Mapping):
                continue
            bot_data: dict[str, Any] = {}
            if any(
                key in bot_raw
                for key in ("use_custom_llm", "useCustomLlm")
            ):
                bot_data["use_custom_llm"] = bool(
                    _pick(
                        bot_raw, "use_custom_llm", "useCustomLlm"
                    )
                )
            llm_raw = _pick(
                bot_raw, "llm_override", "llmOverride", "llm"
            )
            if isinstance(llm_raw, Mapping):
                bot_data["llm_override"] = _normalize_llm_raw(llm_raw)
            if isinstance(bot_raw.get("social"), Mapping):
                bot_data["social"] = _normalize_social_raw(
                    bot_raw.get("social")
                )
            if isinstance(bot_raw.get("heartbeat"), Mapping):
                bot_data["heartbeat"] = _normalize_heartbeat_raw(
                    bot_raw.get("heartbeat")
                )
            if any(key in bot_raw for key in ("enable_shell", "enableShell")):
                bot_data["enable_shell"] = bool(
                    _pick(bot_raw, "enable_shell", "enableShell")
                )
            if any(key in bot_raw for key in ("enable_web", "enableWeb")):
                bot_data["enable_web"] = bool(
                    _pick(bot_raw, "enable_web", "enableWeb")
                )
            if "timezone" in bot_raw:
                bot_data["timezone"] = bot_raw["timezone"]
            bots_section[str(bot_key)] = bot_data
    return {"global": normalized_global, "bots": bots_section}


def _apply_global_section(
    config: RuntimeConfig, global_section: Mapping[str, Any]
) -> None:
    if not isinstance(global_section, Mapping):
        return
    if "timezone" in global_section:
        raw_tz = global_section.get("timezone")
        if raw_tz is not None:
            try:
                tz = validate_timezone(str(raw_tz))
            except ValueError:
                tz = ""
            if tz or str(raw_tz).strip() == "":
                config.timezone = tz
                if hasattr(config.defaults, "timezone"):
                    config.defaults.timezone = tz
    if any(
        key in global_section
        for key in (
            "world_state_enabled",
            "worldStateEnabled",
            "world_fallback_enabled",
            "worldFallbackEnabled",
            "world_event_extract_enabled",
            "worldEventExtractEnabled",
        )
    ):
        if "world_state_enabled" in global_section or "worldStateEnabled" in global_section:
            config.world_state_enabled = _coerce_bool_flag(
                _pick(global_section, "world_state_enabled", "worldStateEnabled"),
                False,
            )
        if "world_fallback_enabled" in global_section or "worldFallbackEnabled" in global_section:
            config.world_fallback_enabled = _coerce_bool_flag(
                _pick(global_section, "world_fallback_enabled", "worldFallbackEnabled"),
                False,
            )
        if "world_event_extract_enabled" in global_section or "worldEventExtractEnabled" in global_section:
            config.world_event_extract_enabled = _coerce_bool_flag(
                _pick(global_section, "world_event_extract_enabled", "worldEventExtractEnabled"),
                True,
            )
    providers_raw = global_section.get("providers")
    if isinstance(providers_raw, Mapping):
        for name, raw_provider in providers_raw.items():
            existing = config.providers.get(str(name))
            config.providers[str(name)] = _merge_provider_config(
                existing, raw_provider
            )
    default_raw = global_section.get(
        "default_llm", global_section.get("defaultLlm")
    )
    if isinstance(default_raw, Mapping):
        config.defaults.llm = _merge_llm_config(
            config.defaults.llm, default_raw
        )


def _find_bot(
    config: RuntimeConfig, bot_id: str
) -> Any | None:
    for bot in config.bots:
        if bot.id == bot_id or bot.account_id == bot_id:
            return bot
    return None


def _apply_bot_section(
    bot: Any, bot_section: Mapping[str, Any]
) -> None:
    if not isinstance(bot_section, Mapping):
        return
    use_custom_present = any(
        key in bot_section for key in ("use_custom_llm", "useCustomLlm")
    )
    use_custom = (
        bool(_pick(bot_section, "use_custom_llm", "useCustomLlm"))
        if use_custom_present
        else None
    )
    llm_raw = _pick(
        bot_section, "llm_override", "llmOverride", "llm"
    )
    if use_custom is not None:
        bot.use_custom_llm = bool(use_custom)
        if not bot.use_custom_llm:
            bot.llm = {}
    if isinstance(llm_raw, Mapping) and (
        use_custom is None or use_custom
    ):
        merged = _merge_bot_llm_override(bot.llm, llm_raw)
        bot.llm = merged
        if merged:
            bot.use_custom_llm = True
    if isinstance(bot_section.get("social"), Mapping):
        bot.social = _merge_social(bot.social, bot_section["social"])
        bot.group_interest_threshold = bot.social.group_reply_threshold
        bot.feed_interest_threshold = bot.social.feed_reply_threshold
    if isinstance(bot_section.get("heartbeat"), Mapping):
        bot.heartbeat = _merge_heartbeat(
            bot.heartbeat, bot_section["heartbeat"]
        )
    if any(key in bot_section for key in ("enable_shell", "enableShell")):
        bot.enable_shell = bool(
            _pick(bot_section, "enable_shell", "enableShell")
        )
    if any(key in bot_section for key in ("enable_web", "enableWeb")):
        bot.enable_web = bool(
            _pick(bot_section, "enable_web", "enableWeb")
        )
    if "timezone" in bot_section:
        bot.timezone = str(bot_section.get("timezone") or "").strip()


def apply_overrides_to_config(
    config: RuntimeConfig, overrides: Mapping[str, Any] | None
) -> RuntimeConfig:
    canonical = _canonical_overrides(overrides or {})
    _apply_global_section(config, canonical.get("global", {}))
    bots_section = canonical.get("bots", {})
    if isinstance(bots_section, Mapping):
        for bot_key, bot_section in bots_section.items():
            bot = _find_bot(config, str(bot_key))
            if bot is not None:
                _apply_bot_section(bot, bot_section)
    config.refresh_links()
    return config


def _masked_llm_view(config: LlmConfig) -> dict[str, Any]:
    return {
        "provider": str(config.provider or ""),
        "baseUrl": config.base_url,
        "model": config.model,
        "triageModel": config.triage_model,
        "contextWindowTokens": int(config.context_window_tokens),
        "apiKeyConfigured": bool(config.api_key),
        "apiKeyMasked": mask_api_key(config.api_key),
    }


def _masked_llm_override_view(bot: Any) -> dict[str, Any]:
    raw = getattr(bot, "llm", None)
    if not isinstance(raw, Mapping) or not raw:
        return {}
    normalized = _normalize_llm_raw(raw)
    view: dict[str, Any] = {}
    if normalized.get("provider"):
        view["provider"] = str(normalized["provider"])
    for key in (
        "base_url",
        "model",
        "triage_model",
        "context_window_tokens",
        "high_watermark_ratio",
        "low_watermark_ratio",
        "max_tool_iterations",
    ):
        if key in normalized and normalized[key] is not None:
            camel = {
                "base_url": "baseUrl",
                "triage_model": "triageModel",
                "context_window_tokens": "contextWindowTokens",
                "high_watermark_ratio": "highWatermarkRatio",
                "low_watermark_ratio": "lowWatermarkRatio",
                "max_tool_iterations": "maxToolIterations",
            }.get(key, key)
            view[camel] = normalized[key]
    api_key = str(normalized.get("api_key") or "")
    if api_key:
        view["apiKeyConfigured"] = True
        view["apiKeyMasked"] = mask_api_key(api_key)
    return view


def build_public_config_view(
    config: RuntimeConfig, actors: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    provider_view: dict[str, Any] = {}
    for name in sorted(config.providers):
        provider = config.providers[name]
        provider_view[name] = {
            "baseUrl": provider.base_url,
            "defaultModel": provider.default_model,
            "apiKeyConfigured": bool(provider.api_key),
            "apiKeyMasked": mask_api_key(provider.api_key),
        }
    bots_view: list[dict[str, Any]] = []
    for bot in config.bots:
        try:
            resolved = bot.resolved_llm(config)
        except Exception:  # noqa: BLE001 - view must stay available
            resolved = config.defaults.llm
        actor = None
        if isinstance(actors, Mapping):
            actor = actors.get(bot.id) or actors.get(bot.account_id)
        display_name = str(
            getattr(actor, "display_name", None)
            or bot.display_name
            or bot.id
        )
        bots_view.append(
            {
                "id": bot.id,
                "accountId": bot.account_id,
                "displayName": display_name,
                "enableShell": bool(bot.enable_shell),
                "enableWeb": bool(getattr(bot, "enable_web", True)),
                "useCustomLlm": bool(
                    getattr(bot, "use_custom_llm", False) or bool(bot.llm)
                ),
                "resolvedLlm": _masked_llm_view(resolved),
                "llmOverride": _masked_llm_override_view(bot),
                "social": {
                    "groupReplyThreshold": int(
                        bot.social.group_reply_threshold
                    ),
                    "feedReplyThreshold": int(
                        bot.social.feed_reply_threshold
                    ),
                    "turnContinuationDrive": int(
                        bot.social.turn_continuation_drive
                    ),
                    "proactiveFeedPostDrive": int(
                        bot.social.proactive_feed_post_drive
                    ),
                    "proactiveDmDrive": int(bot.social.proactive_dm_drive),
                },
                "heartbeat": {
                    "enabled": bool(bot.heartbeat.enabled),
                    "minIntervalMinutes": int(
                        bot.heartbeat.min_interval_minutes
                    ),
                    "maxIntervalMinutes": int(
                        bot.heartbeat.max_interval_minutes
                    ),
                    "quietHoursStart": bot.heartbeat.quiet_hours_start,
                    "quietHoursEnd": bot.heartbeat.quiet_hours_end,
                    "maxDailyProactivePosts": int(
                        bot.heartbeat.max_daily_proactive_posts
                    ),
                    "maxDailyProactiveDms": int(
                        bot.heartbeat.max_daily_proactive_dms
                    ),
                },
            }
        )
    web_config = getattr(config.defaults, "web", None)
    if not isinstance(web_config, WebToolsConfig):
        web_config = WebToolsConfig()
    return {
        "timezone": str(config.timezone or ""),
        "global": {
            "timezone": str(config.timezone or ""),
            "worldStateEnabled": bool(config.world_state_enabled),
            "worldFallbackEnabled": bool(config.world_fallback_enabled),
            "worldEventExtractEnabled": bool(
                getattr(config, "world_event_extract_enabled", True)
            ),
        },
        "providers": provider_view,
        "defaultLlm": _masked_llm_view(config.defaults.llm),
        "web": {
            "provider": str(web_config.provider or "auto"),
            "tavilyKeyConfigured": bool(web_config.tavily_api_key),
            "serperKeyConfigured": bool(web_config.serper_api_key),
            "braveKeyConfigured": bool(web_config.brave_api_key),
        },
        "bots": bots_view,
    }


def get_runtime_config_snapshot(manager: Any) -> dict[str, Any]:
    """Return the public config view including authoritative world flags."""
    config = _manager_config(manager)
    actors = _manager_actors(manager)
    return build_public_config_view(config, actors)


def _manager_config(manager: Any) -> RuntimeConfig:
    config = getattr(manager, "config", None)
    if isinstance(config, RuntimeConfig):
        return config
    if isinstance(manager, RuntimeConfig):
        return manager
    raise ValueError("runtime config is not available")


def _manager_actors(manager: Any) -> Mapping[str, Any]:
    actors = getattr(manager, "actors", None)
    return actors if isinstance(actors, Mapping) else {}


def _bot_uses_custom_llm(bot: Any) -> bool:
    return bool(
        getattr(bot, "use_custom_llm", False) or getattr(bot, "llm", None)
    )


async def _close_llm_client(client: Any) -> None:
    if client is None:
        return
    closer = getattr(client, "aclose", None)
    if not callable(closer):
        closer = getattr(client, "close", None)
    if callable(closer):
        try:
            result = closer()
            if inspect.isawaitable(result):
                await result
        except Exception as exc:  # noqa: BLE001 - closing old client is best-effort
            logger.debug("closing old llm client failed: %s", exc)


async def _make_llm_client(
    manager: Any, bot: Any, resolved: LlmConfig
) -> Any:
    factory = getattr(manager, "llm_factory", None)
    if factory is None:
        factory = getattr(manager, "llm_client_factory", None)
    client: Any = None
    if callable(factory):
        caller = getattr(manager, "_call_factory", None)
        if callable(caller):
            client = await caller(factory, bot, resolved)
        else:
            try:
                client = factory(bot, resolved)
            except TypeError:
                try:
                    client = factory(bot)
                except TypeError:
                    client = factory()
            if inspect.isawaitable(client):
                client = await client
    if client is None:
        client = OpenAICompatibleClient(resolved)
    return client


_RETIRED_LLM_CLOSE_TASKS: set[asyncio.Task[Any]] = set()


def _actor_has_active_turn(actor: Any) -> bool:
    if bool(getattr(actor, "_phase2_active", False)):
        return True
    if bool(getattr(actor, "_turn_active", False)):
        return True
    curator = getattr(actor, "memory_curator", None)
    if int(getattr(curator, "_active_llm_calls", 0) or 0) > 0:
        return True
    heartbeat = getattr(actor, "heartbeat_engine", None)
    if int(getattr(heartbeat, "_active_llm_calls", 0) or 0) > 0:
        return True
    lock = getattr(actor, "_turn_lock", None)
    locked = getattr(lock, "locked", None)
    if callable(locked):
        try:
            if locked():
                return True
        except Exception:  # noqa: BLE001, S110
            pass
    return False


def _schedule_deferred_llm_close(actor: Any, old_client: Any) -> None:
    async def _closer() -> None:
        try:
            deadline = time.monotonic() + 30.0
            while (
                _actor_has_active_turn(actor)
                and not getattr(actor, "_stopping", False)
                and time.monotonic() < deadline
            ):
                await asyncio.sleep(0.01)
            await _close_llm_client(old_client)
        except asyncio.CancelledError:
            await _close_llm_client(old_client)
            raise

    try:
        task = asyncio.create_task(
            _closer(), name="retired-llm-client-close"
        )
    except RuntimeError:
        # No running loop: avoid blocking config update, close on next loop
        # iteration if possible; otherwise let GC/resource cleanup handle it.
        logger.debug("no running loop to defer LLM client close")
        return
    _RETIRED_LLM_CLOSE_TASKS.add(task)
    task.add_done_callback(_RETIRED_LLM_CLOSE_TASKS.discard)


async def _replace_actor_llm(
    manager: Any,
    actor: Any,
    bot: Any,
    resolved: LlmConfig,
) -> None:
    new_client = await _make_llm_client(manager, bot, resolved)
    old_client = getattr(actor, "llm_client", None)
    actor.llm_client = new_client
    actor.llm_config = resolved
    if hasattr(actor, "max_tool_iterations"):
        try:
            actor.max_tool_iterations = max(
                1, int(resolved.max_tool_iterations)
            )
        except (TypeError, ValueError):
            pass
    triage = getattr(actor, "triage_engine", None)
    if triage is not None:
        try:
            triage.model_override = resolved.triage_model
        except Exception:  # noqa: BLE001, S110 - optional attribute
            pass
        if hasattr(triage, "social_config"):
            try:
                triage.social_config = getattr(bot, "social", None)
            except Exception:  # noqa: BLE001, S110 - optional attribute
                pass
        if hasattr(triage, "bot_config"):
            try:
                triage.bot_config = bot
            except Exception:  # noqa: BLE001, S110 - optional attribute
                pass
    clients = getattr(manager, "llm_clients", None)
    bot_id = str(getattr(bot, "id", getattr(actor, "bot_id", "")))
    if isinstance(clients, dict) and bot_id:
        clients[bot_id] = new_client
    if old_client is not None and old_client is not new_client:
        if _actor_has_active_turn(actor):
            # Do not interrupt an in-flight model call that still holds the
            # old instance; close it once the active turn releases it.
            _schedule_deferred_llm_close(actor, old_client)
        else:
            await _close_llm_client(old_client)


def _canonical_file_data(bots_dir: str | Path) -> dict[str, Any]:
    return _canonical_overrides(load_runtime_overrides(bots_dir))


def _persist_overrides(
    manager: Any, config: RuntimeConfig, data: dict[str, Any]
) -> None:
    path = _save_runtime_overrides(config.bots_dir, data)
    if hasattr(manager, "runtime_overrides"):
        try:
            manager.runtime_overrides = data
        except Exception:  # noqa: BLE001, S110 - optional attribute
            pass
    logger.debug("runtime overrides persisted to %s", path)


async def _hot_apply_global(manager: Any, config: RuntimeConfig) -> None:
    actors = _manager_actors(manager)
    for actor in list(actors.values()):
        if actor is None:
            continue
        world_enabled = bool(
            getattr(config, "world_state_enabled", False)
        )
        fallback_enabled = bool(
            getattr(config, "world_fallback_enabled", False)
        )
        event_extract_enabled = bool(
            getattr(config, "world_event_extract_enabled", True)
        )
        try:
            setter = getattr(actor, "set_world_state_enabled", None)
            if callable(setter):
                setter(world_enabled)
            else:
                actor.world_state_enabled = world_enabled
                registry = getattr(actor, "tool_registry", None)
                registry_setter = getattr(
                    registry, "set_enable_world_state", None
                )
                if callable(registry_setter):
                    registry_setter(world_enabled)
        except Exception:  # noqa: BLE001, S110 - optional attribute
            pass
        try:
            actor.world_fallback_enabled = fallback_enabled
            actor.world_event_extract_enabled = event_extract_enabled
            extractor = getattr(actor, "world_fallback_extractor", None)
            if extractor is not None:
                extractor.enabled = world_enabled
                extractor.fallback_enabled = fallback_enabled
                if hasattr(extractor, "event_extract_enabled"):
                    extractor.event_extract_enabled = event_extract_enabled
        except Exception:  # noqa: BLE001, S110 - optional attribute
            pass
        try:
            actor.timezone = config.timezone
        except Exception:  # noqa: BLE001, S110 - optional attribute
            pass
        bot = getattr(actor, "bot_config", None)
        if bot is None:
            bot_id = str(getattr(actor, "bot_id", ""))
            bot = _find_bot(config, bot_id)
            if bot is not None:
                try:
                    actor.bot_config = bot
                except Exception:  # noqa: BLE001, S110 - optional attribute
                    pass
        if bot is None or _bot_uses_custom_llm(bot):
            continue
        try:
            resolved = bot.resolved_llm(config)
        except Exception:  # noqa: BLE001, S112 - keep actor alive on bad config
            continue
        if (
            getattr(actor, "llm_client", None) is not None
            and getattr(actor, "llm_config", None) == resolved
        ):
            continue
        await _replace_actor_llm(manager, actor, bot, resolved)


async def update_global_runtime_config(
    manager: Any, payload: Mapping[str, Any]
) -> dict[str, Any]:
    config = _manager_config(manager)
    if not isinstance(payload, Mapping):
        raise TypeError("payload must be a JSON object")
    body = dict(payload)
    if isinstance(body.get("global"), Mapping):
        body = dict(body["global"])
    timezone_present = "timezone" in body
    providers_present = "providers" in body
    world_state_present = any(
        key in body for key in ("worldStateEnabled", "world_state_enabled")
    )
    world_fallback_present = any(
        key in body
        for key in ("worldFallbackEnabled", "world_fallback_enabled")
    )
    world_event_present = any(
        key in body
        for key in (
            "worldEventExtractEnabled",
            "world_event_extract_enabled",
        )
    )
    default_key = next(
        (
            key
            for key in ("defaultLlm", "default_llm", "llm")
            if key in body
        ),
        None,
    )
    if default_key is not None:
        preview_default = body.get(default_key)
        if isinstance(preview_default, (Mapping, LlmConfig)):
            _validate_context_window_tokens(
                _normalize_llm_raw(preview_default)
            )
    if timezone_present:
        raw_tz = body.get("timezone")
        tz = validate_timezone(
            None if raw_tz is None else str(raw_tz)
        )
        config.timezone = tz
        if hasattr(config.defaults, "timezone"):
            config.defaults.timezone = tz
    if world_state_present:
        config.world_state_enabled = _coerce_bool_flag(
            _pick(body, "worldStateEnabled", "world_state_enabled"),
            False,
        )
    if world_fallback_present:
        config.world_fallback_enabled = _coerce_bool_flag(
            _pick(body, "worldFallbackEnabled", "world_fallback_enabled"),
            False,
        )
    if world_event_present:
        config.world_event_extract_enabled = _coerce_bool_flag(
            _pick(
                body,
                "worldEventExtractEnabled",
                "world_event_extract_enabled",
            ),
            True,
        )
    if providers_present:
        raw_providers = body.get("providers")
        if not isinstance(raw_providers, Mapping):
            raise ValueError("providers must be an object")
        for name, raw_provider in raw_providers.items():
            existing = config.providers.get(str(name))
            if existing is None and not isinstance(
                raw_provider, (Mapping, ProviderConfig)
            ):
                raise TypeError(f"provider {name} must be an object")
            merged_provider = _merge_provider_config(
                existing, raw_provider
            )
            if not merged_provider.base_url:
                raise ValueError(
                    f"provider {name} requires baseUrl"
                )
            config.providers[str(name)] = merged_provider
    if default_key is not None:
        raw_default = body.get(default_key)
        if raw_default is not None:
            if not isinstance(raw_default, (Mapping, LlmConfig)):
                raise ValueError("defaultLlm must be an object")
            incoming_default = _normalize_llm_raw(raw_default)
            _validate_context_window_tokens(incoming_default)
            old_provider = str(
                config.defaults.llm.provider or ""
            ).strip()
            new_provider = str(
                incoming_default.get("provider") or old_provider
            ).strip()
            if (
                new_provider
                and new_provider != old_provider
                and new_provider in config.providers
            ):
                provider = config.providers[new_provider]
                if (
                    not str(incoming_default.get("base_url") or "").strip()
                    and provider.base_url
                ):
                    incoming_default["base_url"] = provider.base_url
                if (
                    not str(incoming_default.get("api_key") or "").strip()
                    and provider.api_key
                ):
                    incoming_default["api_key"] = provider.api_key
                if (
                    not str(incoming_default.get("model") or "").strip()
                    and provider.default_model
                ):
                    incoming_default["model"] = provider.default_model
                if (
                    not str(
                        incoming_default.get("triage_model") or ""
                    ).strip()
                    and provider.default_model
                ):
                    incoming_default["triage_model"] = (
                        provider.default_model
                    )
            config.defaults.llm = _merge_llm_config(
                config.defaults.llm, incoming_default
            )
    config.refresh_links()
    data = _canonical_file_data(config.bots_dir)
    global_section = data.setdefault("global", {})
    if timezone_present:
        global_section["timezone"] = config.timezone
    if world_state_present:
        global_section["world_state_enabled"] = bool(
            config.world_state_enabled
        )
    if world_fallback_present:
        global_section["world_fallback_enabled"] = bool(
            config.world_fallback_enabled
        )
    if world_event_present:
        global_section["world_event_extract_enabled"] = bool(
            getattr(config, "world_event_extract_enabled", True)
        )
    if providers_present:
        global_section["providers"] = {
            name: {
                "base_url": provider.base_url,
                "api_key": provider.api_key,
                "default_model": provider.default_model,
            }
            for name, provider in config.providers.items()
        }
    if default_key is not None:
        global_section["default_llm"] = config.defaults.llm.model_dump()
    _persist_overrides(manager, config, data)
    await _hot_apply_global(manager, config)
    return build_public_config_view(
        config, getattr(manager, "actors", None)
    )


async def update_bot_runtime_config(
    manager: Any, bot_id: str, payload: Mapping[str, Any]
) -> dict[str, Any]:
    config = _manager_config(manager)
    if not isinstance(payload, Mapping):
        raise TypeError("payload must be a JSON object")
    bot = _find_bot(config, str(bot_id))
    if bot is None:
        raise ValueError(f"bot not found: {bot_id}")
    body = dict(payload)

    # 1) Validate and mutate only a detached candidate copy first.
    previous_llm_config = bot.resolved_llm(config)
    previous_heartbeat = copy.deepcopy(bot.heartbeat)
    candidate = copy.deepcopy(bot)
    use_custom_present = any(
        key in body for key in ("useCustomLlm", "use_custom_llm")
    )
    use_custom = (
        bool(_pick(body, "useCustomLlm", "use_custom_llm"))
        if use_custom_present
        else None
    )
    llm_raw = _pick(body, "llmOverride", "llm_override", "llm")
    if llm_raw is not None:
        if not isinstance(llm_raw, Mapping):
            raise TypeError("llmOverride must be an object")
        _validate_context_window_tokens(llm_raw)
    if use_custom is not None:
        candidate.use_custom_llm = bool(use_custom)
        if not candidate.use_custom_llm:
            candidate.llm = {}
    if isinstance(llm_raw, Mapping) and (
        use_custom is None or use_custom
    ):
        merged = _merge_bot_llm_override(candidate.llm, llm_raw)
        candidate.llm = merged
        if merged:
            candidate.use_custom_llm = True
    social_raw = body.get("social")
    if isinstance(social_raw, Mapping):
        candidate.social = _merge_social(candidate.social, social_raw)
        candidate.group_interest_threshold = (
            candidate.social.group_reply_threshold
        )
        candidate.feed_interest_threshold = (
            candidate.social.feed_reply_threshold
        )
    heartbeat_raw = body.get("heartbeat")
    if heartbeat_raw is not None:
        if not isinstance(heartbeat_raw, Mapping):
            raise ValueError("heartbeat must be an object")
        candidate.heartbeat = _merge_heartbeat(
            candidate.heartbeat, heartbeat_raw
        )
    if any(key in body for key in ("enableShell", "enable_shell")):
        candidate.enable_shell = bool(
            _pick(body, "enableShell", "enable_shell")
        )
    if any(key in body for key in ("enableWeb", "enable_web")):
        candidate.enable_web = bool(
            _pick(body, "enableWeb", "enable_web")
        )
    if "timezone" in body:
        raw_tz = body.get("timezone")
        candidate.timezone = validate_timezone(
            None if raw_tz is None else str(raw_tz)
        )
    # Resolve the final effective LLM config on the candidate; this validates
    # all merged LLM fields (provider/baseUrl/model/keys/watermarks/etc.).
    resolved_candidate = candidate.resolved_llm(config)

    # 2) Atomically persist overrides; failure leaves live config untouched.
    data = _canonical_file_data(config.bots_dir)
    bots_section = data.setdefault("bots", {})
    bots_section[candidate.id] = {
        "use_custom_llm": bool(candidate.use_custom_llm),
        "llm_override": dict(candidate.llm),
        "social": dataclasses.asdict(candidate.social),
        "heartbeat": dataclasses.asdict(candidate.heartbeat),
        "enable_shell": bool(candidate.enable_shell),
        "enable_web": bool(getattr(candidate, "enable_web", True)),
    }
    if candidate.timezone:
        bots_section[candidate.id]["timezone"] = candidate.timezone
    _persist_overrides(manager, config, data)

    # 3) Publish all fields in one shot after disk persistence succeeded.
    if hasattr(bot.__class__, "model_fields"):
        for field_name in bot.__class__.model_fields:
            if hasattr(candidate, field_name):
                setattr(
                    bot,
                    field_name,
                    copy.deepcopy(getattr(candidate, field_name)),
                )
    else:
        for key, value in vars(candidate).items():
            setattr(bot, key, copy.deepcopy(value))
    config.refresh_links()

    actors = _manager_actors(manager)
    actor = actors.get(bot.id) or actors.get(bot.account_id)
    heartbeat_changed = candidate.heartbeat != previous_heartbeat
    if actor is not None:
        try:
            actor.bot_config = bot
        except Exception:  # noqa: BLE001, S110 - optional attribute
            pass
        try:
            actor.display_name = bot.display_name
        except Exception:  # noqa: BLE001, S110 - optional attribute
            pass
        resolved = resolved_candidate
        llm_changed = resolved != previous_llm_config
        if llm_changed or getattr(actor, "llm_client", None) is None:
            await _replace_actor_llm(manager, actor, bot, resolved)
        else:
            actor.llm_config = resolved
        triage = getattr(actor, "triage_engine", None)
        if triage is not None:
            for attr_name, attr_value in (
                ("model_override", resolved.triage_model),
                ("social_config", getattr(bot, "social", None)),
                ("bot_config", bot),
            ):
                if hasattr(triage, attr_name):
                    try:
                        setattr(triage, attr_name, attr_value)
                    except Exception:  # noqa: BLE001, S110
                        pass
        try:
            actor.enable_web = bool(getattr(bot, "enable_web", True))
        except Exception:  # noqa: BLE001, S110 - optional attribute
            pass
        registry = getattr(actor, "tool_registry", None)
        if registry is not None:
            shell_setter = getattr(registry, "set_enable_shell", None)
            try:
                if callable(shell_setter):
                    shell_setter(bool(bot.enable_shell))
                else:
                    registry.enable_shell = bool(bot.enable_shell)
            except Exception:  # noqa: BLE001, S110 - optional attribute
                pass
            web_setter = getattr(registry, "set_enable_web", None)
            try:
                if callable(web_setter):
                    web_setter(bool(getattr(bot, "enable_web", True)))
                else:
                    registry.enable_web = bool(
                        getattr(bot, "enable_web", True)
                    )
            except Exception:  # noqa: BLE001, S110 - optional attribute
                pass
    if heartbeat_changed:
        engines: list[Any] = []
        actor_engine = (
            getattr(actor, "heartbeat_engine", None)
            if actor is not None
            else None
        )
        if actor_engine is not None:
            engines.append(actor_engine)
        manager_engines = getattr(manager, "heartbeat_engines", None)
        if isinstance(manager_engines, Mapping):
            managed = manager_engines.get(bot.id)
            if managed is not None:
                engines.append(managed)
        seen_engines: set[int] = set()
        for engine in engines:
            if engine is None or isinstance(engine, bool):
                continue
            if id(engine) in seen_engines:
                continue
            seen_engines.add(id(engine))
            try:
                if getattr(engine, "bot_config", None) is not None:
                    engine.bot_config = bot
            except Exception:  # noqa: BLE001, S110 - optional attribute
                pass
            notifier = getattr(engine, "notify_config_updated", None)
            if callable(notifier):
                try:
                    notifier()
                except Exception:  # noqa: BLE001, S110
                    pass
    return build_public_config_view(
        config, getattr(manager, "actors", None)
    )


def _is_loopback_url(base_url: str) -> bool:
    try:
        host = (urlsplit(str(base_url)).hostname or "").strip().lower()
    except ValueError:
        return False
    return host in {"127.0.0.1", "localhost", "::1"} or host.startswith("127.")


def _redact_secret(message: str, api_key: str) -> str:
    if not api_key:
        return message
    return message.replace(api_key, mask_api_key(api_key) or "****")


async def test_llm_connectivity(
    manager: Any, payload: Mapping[str, Any]
) -> dict[str, Any]:
    body = dict(payload or {})
    config: RuntimeConfig | None = None
    try:
        config = _manager_config(manager)
    except ValueError:
        config = None
    provider_name = str(
        _pick(body, "provider", default="") or ""
    ).strip()
    if not provider_name and config is not None:
        provider_name = str(config.defaults.llm.provider or "").strip()
    provider = (
        config.providers.get(provider_name)
        if config is not None and provider_name
        else None
    )
    fallback_bot = None
    fallback_bot_id = str(
        _pick(body, "fallbackBotId", "fallback_bot_id", default="") or ""
    ).strip()
    if config is not None and fallback_bot_id:
        fallback_bot = _find_bot(config, fallback_bot_id)
    base_url = str(
        _pick(body, "baseUrl", "base_url", default="") or ""
    ).strip()
    if not base_url and provider is not None:
        base_url = provider.base_url
    if not base_url and fallback_bot is not None and config is not None:
        base_url = fallback_bot.resolved_llm(config).base_url
    if not base_url and config is not None:
        base_url = config.defaults.llm.base_url
    model = str(_pick(body, "model", default="") or "").strip()
    if not model and provider is not None:
        model = provider.default_model
    if not model and fallback_bot is not None and config is not None:
        model = fallback_bot.resolved_llm(config).model
    if not model and config is not None:
        model = config.defaults.llm.model
    api_key = str(_pick(body, "apiKey", "api_key", default="") or "")
    if not api_key.strip() and provider is not None:
        api_key = provider.api_key
    if (
        not api_key.strip()
        and fallback_bot is not None
        and config is not None
    ):
        api_key = fallback_bot.resolved_llm(config).api_key
    if not api_key.strip() and config is not None:
        api_key = config.defaults.llm.api_key
    if not base_url:
        return {
            "ok": False,
            "latencyMs": 0,
            "model": model,
            "message": "baseUrl 不能为空",
        }
    if not model:
        return {
            "ok": False,
            "latencyMs": 0,
            "model": model,
            "message": "model 不能为空",
        }
    if not api_key.strip():
        return {
            "ok": False,
            "latencyMs": 0,
            "model": model,
            "message": "apiKey 不能为空",
        }
    url = base_url.rstrip("/")
    if not url.endswith("/chat/completions"):
        url = f"{url}/chat/completions"
    request_payload = {
        "model": model,
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 8,
        "stream": False,
    }
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    }
    started = time.perf_counter()
    trust_env = not _is_loopback_url(base_url)
    try:
        async with httpx.AsyncClient(
            timeout=12.0, trust_env=trust_env
        ) as client:
            response = await client.post(
                url, headers=headers, json=request_payload
            )
        latency_ms = round((time.perf_counter() - started) * 1000)
        if response.status_code >= 400:
            detail = _redact_secret(response.text[:300], api_key)
            return {
                "ok": False,
                "latencyMs": latency_ms,
                "model": model,
                "message": f"HTTP {response.status_code}: {detail}",
            }
        return {
            "ok": True,
            "latencyMs": latency_ms,
            "model": model,
            "message": "连接成功",
        }
    except Exception as exc:  # noqa: BLE001 - connectivity errors returned as JSON
        latency_ms = round((time.perf_counter() - started) * 1000)
        message = _redact_secret(str(exc) or type(exc).__name__, api_key)
        return {
            "ok": False,
            "latencyMs": latency_ms,
            "model": model,
            "message": message,
        }


__all__ = [
    "apply_overrides_to_config",
    "build_public_config_view",
    "get_runtime_config_snapshot",
    "load_runtime_overrides",
    "mask_api_key",
    "save_runtime_overrides",
    "test_llm_connectivity",
    "update_bot_runtime_config",
    "update_global_runtime_config",
]
