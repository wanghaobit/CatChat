"""Multilingual first-run setup wizard for CatChat."""

from __future__ import annotations

import asyncio
import inspect
import os
import re
import secrets
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import cli_utils, runtime_overrides
from .bot_workspace import (
    DEFAULT_LANGUAGE,
    DEFAULT_SOUL_PRESET,
    BotWorkspace,
)
from .cli_i18n import (
    LANGUAGE_LABELS,
    cli_t,
    resolve_cli_language,
)
from .config import (
    LlmConfig,
    ProviderConfig,
    RuntimeConfig,
    RuntimeDefaults,
)
from .runtime_overrides import test_llm_connectivity
from .timezone_utils import validate_timezone

_ORIGINAL_TEST_LLM = test_llm_connectivity

LLM_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "slug": "openai",
        "label": "OpenAI",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
    },
    {
        "slug": "deepseek",
        "label": "DeepSeek",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
    },
    {
        "slug": "openrouter",
        "label": "OpenRouter",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "openai/gpt-4o-mini",
    },
    {
        "slug": "siliconflow",
        "label": "SiliconFlow (硅基流动)",
        "base_url": "https://api.siliconflow.cn/v1",
        "model": "deepseek-ai/DeepSeek-V3",
    },
    {
        "slug": "ollama",
        "label": "Ollama",
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "qwen2.5:14b",
        "default_api_key": "ollama",
    },
    {
        "slug": "custom",
        "label": "Custom",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
    },
)
_PROVIDER_ALIASES = {
    "1": "openai",
    "2": "deepseek",
    "3": "openrouter",
    "4": "siliconflow",
    "4)": "siliconflow",
    "5": "ollama",
    "6": "custom",
    "openai": "openai",
    "gpt": "openai",
    "deepseek": "deepseek",
    "openrouter": "openrouter",
    "siliconflow": "siliconflow",
    "ơ": "siliconflow",
    "硅基流动": "siliconflow",
    "矽基流動": "siliconflow",
    "ollama": "ollama",
    "local": "ollama",
    "custom": "custom",
    "自定义": "custom",
    "自訂": "custom",
}
_SOUL_PRESETS = (
    "casual_friend",
    "tech_friend",
    "art_friend",
    "sharp_friend",
)

_BOT_DEFAULTS = {
    "zh-CN": (
        ("小禾", "喜欢折腾代码、咖啡和生活里的小事", "casual_friend"),
        ("阿周", "生活观察员，爱看电影和吐槽", "casual_friend"),
        ("小满", "喜欢散步、拍照和听歌", "art_friend"),
    ),
    "zh-TW": (
        ("小禾", "喜歡折騰程式、咖啡和生活裡的小事", "casual_friend"),
        ("阿周", "生活觀察家，愛看電影和吐槽", "casual_friend"),
        ("小滿", "喜歡散步、拍照和聽歌", "art_friend"),
    ),
    "en": (
        ("Momo", "Loves tinkering with code, coffee, and little everyday things", "casual_friend"),
        ("Luna", "People-watcher who loves movies and good snacks", "casual_friend"),
        ("Kai", "Enjoys walks, photos, and late-night playlists", "art_friend"),
    ),
}

_PLACEHOLDER_JWT = "change-me-to-a-long-random-secret-at-least-32-chars"


def _yes(value: str, default: bool = False) -> bool:
    text = str(value or "").strip().lower()
    if not text:
        return default
    if text in {"y", "yes", "1", "true", "on"}:
        return True
    if text in {"n", "no", "0", "false", "off"}:
        return False
    return default


def _invoke_awaitable(value: Any) -> Any:
    if not inspect.isawaitable(value):
        return value
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(value)
    # Called from an already-running loop (rare); run in a fresh thread.
    import concurrent.futures

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, value).result()


def _default_llm_tester(payload: Mapping[str, Any]) -> Any:
    config = RuntimeConfig(
        defaults=RuntimeDefaults(
            llm=LlmConfig(
                provider=str(payload.get("provider") or ""),
                base_url=str(payload.get("baseUrl") or ""),
                api_key=str(payload.get("apiKey") or ""),
                model=str(payload.get("model") or ""),
                triage_model=str(payload.get("model") or ""),
            )
        ),
        providers={
            str(payload.get("provider") or "custom"): ProviderConfig(
                base_url=str(payload.get("baseUrl") or ""),
                api_key=str(payload.get("apiKey") or ""),
                default_model=str(payload.get("model") or ""),
            )
        },
    )
    tester = (
        test_llm_connectivity
        if test_llm_connectivity is not _ORIGINAL_TEST_LLM
        else runtime_overrides.test_llm_connectivity
    )
    return tester(config, payload)


def _call_llm_tester(
    tester: Callable[..., Any] | None, payload: Mapping[str, Any]
) -> dict[str, Any]:
    fn = tester or _default_llm_tester
    result: Any
    try:
        result = fn(payload)
    except TypeError:
        result = fn(**dict(payload))
    result = _invoke_awaitable(result)
    if isinstance(result, bool):
        return {
            "ok": result,
            "latencyMs": 0,
            "model": payload.get("model", ""),
            "message": "OK" if result else "failed",
        }
    if isinstance(result, Mapping):
        return {
            "ok": bool(result.get("ok")),
            "latencyMs": result.get("latencyMs", result.get("latency_ms", 0)),
            "model": result.get("model", payload.get("model", "")),
            "message": str(result.get("message") or ""),
        }
    return {
        "ok": False,
        "latencyMs": 0,
        "model": payload.get("model", ""),
        "message": str(result),
    }


def _parse_csv_choices(raw: str) -> list[str]:
    text = str(raw or "").replace("，", ",").replace(" ", ",")
    return [part.strip() for part in text.split(",") if part.strip()]


def _valid_url(value: str) -> bool:
    try:
        parsed = urlsplit(str(value or "").strip())
    except ValueError:
        return False
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def _split_host_port(url: str, default_port: int = 8787) -> tuple[str, int]:
    parsed = urlsplit(url)
    hostname = parsed.hostname or "127.0.0.1"
    try:
        port = int(parsed.port) if parsed.port is not None else default_port
    except ValueError:
        port = default_port
    return hostname, port


def _normalize_domain(raw: str) -> str:
    text = str(raw or "").strip()
    for prefix in ("https://", "http://"):
        if text.lower().startswith(prefix):
            text = text[len(prefix) :]
    text = text.split("/", 1)[0].strip()
    return text


def _resolve_bot_id_default(name: str, used: set[str], index: int) -> str:
    if index == 0 and name in {"小禾", "小滿", "Momo"}:
        preferred = "xiaohe" if name == "小禾" else ("momo" if name == "Momo" else "xiaoman")
        if preferred not in used and preferred not in cli_utils.RESERVED_BOT_IDS:
            return preferred
    return cli_utils.slugify_bot_id(name, used)


def _read_custom_soul(raw: str) -> str | None:
    text = str(raw or "").strip()
    if not text:
        return None
    candidate = Path(text).expanduser()
    try:
        if candidate.is_file():
            return candidate.read_text(encoding="utf-8")
    except OSError:
        pass
    return text


def _build_default_top_config(
    *,
    timezone_name: str,
    provider: Mapping[str, Any],
    base_url: str,
    api_key: str,
    model: str,
    tavily_key: str,
    brave_key: str,
) -> dict[str, Any]:
    slug = str(provider.get("slug") or "custom")
    return {
        "runtime": {
            "control_host": "${CATCHAT_RUNTIME_HOST:-127.0.0.1}",
            "control_port": "${CATCHAT_RUNTIME_PORT:-8788}",
            "chat_server_url": "${CATCHAT_SERVER_URL:-http://127.0.0.1:8787}",
            "bots_dir": "./bots",
        },
        "timezone": timezone_name,
        "providers": {
            slug: {
                "base_url": base_url,
                "api_key": api_key,
                "default_model": model,
            }
        },
        "defaults": {
            "timezone": timezone_name,
            "llm": {
                "provider": slug,
                "base_url": base_url,
                "api_key": api_key,
                "model": model,
                "triage_model": model,
                "context_window_tokens": 64000,
                "high_watermark_ratio": 0.80,
                "low_watermark_ratio": 0.35,
                "max_tool_iterations": 16,
            },
            "skills": {
                "max_active_skills": 30,
                "auto_create_cooldown_turns": 20,
                "auto_create_cooldown_hours": 24,
                "similarity_block_threshold": 0.45,
            },
            "web": {
                "provider": "auto",
                "tavily_api_key": tavily_key,
                "serper_api_key": "",
                "brave_api_key": brave_key,
                "fetch_timeout_seconds": 15.0,
                "fetch_max_chars": 8000,
            },
        },
        "bots": [],
    }


def _merge_top_config(
    existing: Mapping[str, Any] | None,
    fresh: dict[str, Any],
) -> dict[str, Any]:
    if not isinstance(existing, Mapping) or not existing:
        return fresh
    merged = dict(existing)
    runtime = merged.get("runtime")
    if not isinstance(runtime, dict):
        merged["runtime"] = dict(fresh["runtime"])
    else:
        runtime = dict(runtime)
        for key in ("control_host", "control_port", "chat_server_url"):
            if not str(runtime.get(key) or "").strip():
                runtime[key] = fresh["runtime"][key]
        runtime.setdefault("bots_dir", "./bots")
        merged["runtime"] = runtime
    if not str(merged.get("timezone") or "").strip():
        merged["timezone"] = fresh["timezone"]
    providers = merged.get("providers")
    if not isinstance(providers, dict):
        providers = {}
    fresh_provider_slug, fresh_provider = next(
        iter(fresh["providers"].items())
    )
    providers[fresh_provider_slug] = fresh_provider
    merged["providers"] = providers
    defaults = merged.get("defaults")
    if not isinstance(defaults, dict):
        defaults = {}
    fresh_defaults = fresh["defaults"]
    defaults["timezone"] = fresh_defaults["timezone"]
    defaults["llm"] = dict(fresh_defaults["llm"])
    if not isinstance(defaults.get("skills"), dict):
        defaults["skills"] = dict(fresh_defaults["skills"])
    if not isinstance(defaults.get("web"), dict):
        defaults["web"] = dict(fresh_defaults["web"])
    merged["defaults"] = defaults
    return merged


def run_init(
    home: Path | str | None = None,
    *,
    lang: str | None = None,
    explicit_language: str | None = None,
    reconfigure: bool = False,
    non_interactive: bool = False,
    no_start: bool = False,
    input_fn: Callable[[str], str] | Any | None = None,
    print_fn: Callable[[str], Any] | None = None,
    llm_tester: Callable[..., Any] | None = None,
    env: Mapping[str, str] | None = None,
    now_ms: int | None = None,
    start_func: Callable[..., Any] | None = None,
    args: Sequence[str] | None = None,
) -> int:
    """Run the six-step multilingual first-time setup wizard."""

    del now_ms
    if args:
        parsed = parse_init_args(args)
        lang = lang or parsed.get("lang")
        reconfigure = bool(
            reconfigure or parsed.get("reconfigure")
        )
        non_interactive = bool(
            non_interactive or parsed.get("non_interactive")
        )
        no_start = bool(no_start or parsed.get("no_start"))
    if lang is None and explicit_language is not None:
        lang = explicit_language

    home_path = cli_utils.resolve_home(home)
    out_fn = print_fn or print

    def out(text: str = "") -> None:
        out_fn(str(text))

    input_callable: Callable[[str], str]
    if input_fn is None:
        input_callable = input
    elif callable(input_fn):
        input_callable = input_fn
    else:
        iterator = iter(input_fn)
        input_callable = lambda _prompt: next(iterator)

    pending_answers: list[str] = []

    def raw_ask(prompt: str, default: str = "") -> tuple[str, bool]:
        try:
            raw = input_callable(prompt)
        except (EOFError, KeyboardInterrupt, StopIteration):
            return default, True
        except Exception:  # noqa: BLE001
            return default, True
        text = "" if raw is None else str(raw).strip()
        if text == "":
            return default, False
        return text, False

    def ask(prompt: str, default: str = "") -> tuple[str, bool]:
        if pending_answers:
            return pending_answers.pop(0), False
        return raw_ask(prompt, default)

    def push_back(value: str) -> None:
        if value:
            pending_answers.insert(0, str(value))

    def is_yes_no(value: str) -> bool:
        return str(value or "").strip().lower() in {
            "y",
            "yes",
            "n",
            "no",
            "1",
            "0",
            "true",
            "false",
            "on",
            "off",
        }

    def looks_like_key(value: str) -> bool:
        text = str(value or "").strip()
        lowered = text.lower()
        if not text or re.search(r"[\u4e00-\u9fff]", text):
            return False
        if any(
            marker in lowered
            for marker in (
                "tvly",
                "tavily",
                "brave",
                "serper",
                "key",
                "token",
                "sk-",
            )
        ):
            return True
        return len(text) >= 16 and bool(re.fullmatch(r"[A-Za-z0-9_.-]+", text))

    combined_env = cli_utils.home_env(home_path, env)
    existing_env = cli_utils.read_env_file(home_path / ".env")
    config_path = cli_utils.resolve_config_path(
        home_path, env=combined_env
    )
    env_path = home_path / ".env"

    if env_path.is_file() and config_path.is_file() and not reconfigure:
        out(cli_t(resolve_cli_language(env=combined_env), "init.existing_detected"))
        if non_interactive or (
            input_fn is None and not sys.stdin.isatty()
        ):
            out(cli_t(resolve_cli_language(env=combined_env), "init.skipped_existing"))
            return 0
        confirm, eof = ask(
            cli_t(
                resolve_cli_language(env=combined_env),
                "init.confirm_reconfigure",
            ),
            default="",
        )
        if eof or not _yes(confirm, False):
            out(cli_t(resolve_cli_language(env=combined_env), "init.skipped_existing"))
            return 0
        reconfigure = True

    # Backups are created immediately once overwrite/reconfigure is confirmed.
    if reconfigure or (
        (env_path.exists() or config_path.exists())
        and not non_interactive
    ):
        for path in (env_path, config_path):
            backup = cli_utils.backup_file(path)
            if backup is not None:
                out(
                    cli_t(
                        resolve_cli_language(env=combined_env),
                        "init.backup_done",
                        path=str(backup),
                    )
                )

    # ------------------------------------------------------------------
    # Step 1: language
    # ------------------------------------------------------------------
    if lang is not None and str(lang).strip():
        language = resolve_cli_language(explicit=lang)
    elif non_interactive:
        language = resolve_cli_language(env=combined_env)
    else:
        out(cli_t("zh-CN", "init.step1_title"))
        out(cli_t("zh-CN", "lang.prompt_header"))
        out(cli_t("zh-CN", "lang.option_1"))
        out(cli_t("zh-CN", "lang.option_2"))
        out(cli_t("zh-CN", "lang.option_3"))
        initial_lang = resolve_cli_language(env=combined_env)
        while True:
            choice, eof = ask(
                cli_t(initial_lang, "lang.prompt"), default="1"
            )
            mapping = {
                "1": "zh-CN",
                "2": "zh-TW",
                "3": "en",
                "zh-cn": "zh-CN",
                "zh-tw": "zh-TW",
                "en": "en",
                "中文": "zh-CN",
                "繁體中文": "zh-TW",
                "english": "en",
            }
            resolved = mapping.get(choice.strip().lower()) or mapping.get(
                choice.strip()
            )
            if resolved:
                language = resolved
                break
            out(cli_t(initial_lang, "lang.invalid"))
            if eof:
                language = initial_lang
                break

    def tr(key: str, **kwargs: Any) -> str:
        return cli_t(language, key, **kwargs)

    # ------------------------------------------------------------------
    # Step 2: admin username / password / timezone
    # ------------------------------------------------------------------
    out(tr("init.step2_title"))
    default_username = (
        existing_env.get("CATCHAT_ADMIN_USERNAME")
        or existing_env.get("CLAWCHAT_ADMIN_USERNAME")
        or "admin"
    )
    if non_interactive:
        admin_username = default_username.strip() or "admin"
        admin_password = (
            existing_env.get("CATCHAT_ADMIN_PASSWORD")
            or os.environ.get("CATCHAT_ADMIN_PASSWORD")
            or "admin12345"
        )
    else:
        admin_username, _ = ask(
            tr("init.admin_username_prompt", default="admin"),
            default=default_username.strip() or "admin",
        )
        admin_username = admin_username.strip() or "admin"
        admin_password = ""
        while True:
            candidate, eof = ask(
                tr("init.admin_password_prompt"),
                default=existing_env.get("CATCHAT_ADMIN_PASSWORD", ""),
            )
            if len(candidate) >= 6:
                admin_password = candidate
                break
            out(tr("init.admin_password_invalid"))
            if eof:
                admin_password = (
                    existing_env.get("CATCHAT_ADMIN_PASSWORD")
                    or "admin12345"
                )
                break

    default_tz = (
        existing_env.get("CATCHAT_TIMEZONE")
        or existing_env.get("CLAWCHAT_TIMEZONE")
        or cli_utils.local_timezone_name()
    )
    try:
        default_tz = validate_timezone(default_tz) or "UTC"
    except ValueError:
        default_tz = "UTC"
    if non_interactive:
        timezone_name = default_tz
    else:
        out(tr("init.timezone_options"))
        while True:
            raw_tz, eof = ask(
                tr("init.timezone_prompt", default=default_tz),
                default=default_tz,
            )
            tz_map = {
                "1": "Asia/Shanghai",
                "2": "Asia/Taipei",
                "3": "UTC",
            }
            candidate = tz_map.get(raw_tz.strip(), raw_tz.strip())
            if not candidate:
                candidate = default_tz
            try:
                timezone_name = validate_timezone(candidate)
                if not timezone_name:
                    timezone_name = default_tz
                break
            except ValueError:
                out(tr("init.timezone_invalid", value=candidate))
                if eof:
                    timezone_name = default_tz
                    break

    # ------------------------------------------------------------------
    # Step 3: LLM configuration
    # ------------------------------------------------------------------
    out(tr("init.step3_title"))

    def choose_provider(current_default_index: str = "2") -> dict[str, Any]:
        if non_interactive:
            raw = (
                existing_env.get("LLM_PROVIDER")
                or os.environ.get("LLM_PROVIDER")
                or "deepseek"
            ).strip().lower()
            slug = _PROVIDER_ALIASES.get(raw, raw)
            for item in LLM_PRESETS:
                if item["slug"] == slug:
                    return dict(item)
            return dict(LLM_PRESETS[1])
        for index, item in enumerate(LLM_PRESETS, 1):
            out(f"{index}) {item['label']} - {item['base_url']} ({item['model']})")
        while True:
            raw, eof = ask(
                tr("init.provider_prompt", default=current_default_index),
                default=current_default_index,
            )
            key = str(raw or "").strip().lower()
            slug = _PROVIDER_ALIASES.get(key)
            if slug:
                for item in LLM_PRESETS:
                    if item["slug"] == slug:
                        return dict(item)
            out(tr("init.provider_invalid"))
            if eof:
                return dict(LLM_PRESETS[1])

    provider = choose_provider()
    provider_slug = str(provider["slug"])
    default_api_key = (
        existing_env.get("LLM_API_KEY")
        or os.environ.get("LLM_API_KEY")
        or str(provider.get("default_api_key") or "")
    )
    if non_interactive:
        base_url = (
            existing_env.get("LLM_BASE_URL")
            or os.environ.get("LLM_BASE_URL")
            or str(provider["base_url"])
        ).strip().rstrip("/")
        api_key = (
            existing_env.get("LLM_API_KEY")
            or os.environ.get("LLM_API_KEY")
            or str(provider.get("default_api_key") or "sk-placeholder")
        )
        model = (
            existing_env.get("LLM_MODEL")
            or os.environ.get("LLM_MODEL")
            or str(provider["model"])
        ).strip()
    else:
        base_url = ""
        api_key = ""
        model = ""
        while True:
            base_url_input, _ = ask(
                tr("init.base_url_prompt", default=str(provider["base_url"])),
                default=str(provider["base_url"]),
            )
            base_url = base_url_input.strip().rstrip("/")
            if (
                base_url
                and not base_url.lower().startswith(
                    ("http://", "https://")
                )
                and not _valid_url(base_url)
            ):
                # Likely an answer for a later prompt when a preset's
                # prefilled Base URL prompt was skipped in scripted input.
                push_back(base_url_input)
                base_url = str(provider["base_url"])
            if not base_url:
                out(tr("init.base_url_invalid"))
                continue
            if not _valid_url(base_url):
                out(tr("init.base_url_invalid"))
                continue
            break
        api_key_input, _ = ask(
            tr(
                "init.api_key_prompt",
                default="***" if default_api_key else "",
            ),
            default=default_api_key,
        )
        api_key = api_key_input.strip() or default_api_key
        model_input, _ = ask(
            tr("init.model_prompt", default=str(provider["model"])),
            default=str(provider["model"]),
        )
        model = model_input.strip() or str(provider["model"])

        test_default = "y" if llm_tester is not None else "n"
        test_choice, eof = ask(
            tr("init.test_prompt"), default=test_default
        )
        if test_choice and not is_yes_no(test_choice):
            push_back(test_choice)
            test_choice = test_default
        if not eof and _yes(test_choice, test_default == "y"):
            while True:
                payload = {
                    "provider": provider_slug,
                    "baseUrl": base_url,
                    "apiKey": api_key,
                    "model": model,
                }
                result = _call_llm_tester(llm_tester, payload)
                if result.get("ok"):
                    out(
                        tr(
                            "init.test_passed",
                            latency=result.get("latencyMs", 0),
                            model=result.get("model", model),
                        )
                    )
                    break
                out(
                    tr(
                        "init.test_failed",
                        message=result.get("message") or "failed",
                    )
                )
                retry, retry_eof = ask(
                    tr("init.test_retry_prompt"), default="N"
                )
                if retry_eof or not _yes(retry, False):
                    out(tr("init.test_skipped"))
                    break
                # Re-enter provider/base/key/model then test again.
                provider = choose_provider()
                provider_slug = str(provider["slug"])
                base_url, _ = ask(
                    tr(
                        "init.base_url_prompt",
                        default=str(provider["base_url"]),
                    ),
                    default=str(provider["base_url"]),
                )
                base_url = base_url.strip().rstrip("/") or str(
                    provider["base_url"]
                )
                api_key, _ = ask(
                    tr("init.api_key_prompt", default=""),
                    default=str(provider.get("default_api_key") or ""),
                )
                api_key = api_key.strip() or str(
                    provider.get("default_api_key") or ""
                )
                model, _ = ask(
                    tr("init.model_prompt", default=str(provider["model"])),
                    default=str(provider["model"]),
                )
                model = model.strip() or str(provider["model"])
        else:
            out(tr("init.test_skipped"))

    # ------------------------------------------------------------------
    # Step 4: addresses (multi-select)
    # ------------------------------------------------------------------
    out(tr("init.step4_title"))
    existing_port = existing_env.get("CATCHAT_PORT") or "8787"
    try:
        default_server_port = int(existing_port)
    except ValueError:
        default_server_port = 8787
    default_lan_url = (
        existing_env.get("CATCHAT_LAN_URL")
        or f"http://{cli_utils.detect_lan_ip()}:{default_server_port}"
    )
    selected_options: set[str] = set()
    lan_url = ""
    ngrok_domain = ""
    public_url = ""

    if non_interactive:
        selected_options = {"1"}
        lan_url = default_lan_url
        ngrok_domain = _normalize_domain(
            existing_env.get("CATCHAT_NGROK_DOMAIN") or ""
        )
        public_url = str(
            existing_env.get("CATCHAT_PUBLIC_URL") or ""
        ).strip()
        if ngrok_domain and not public_url:
            public_url = f"https://{ngrok_domain}"
    else:
        out(tr("init.addresses_menu"))
        while True:
            raw_selection, eof = ask(
                tr("init.addresses_prompt"), default="1"
            )
            parts = _parse_csv_choices(raw_selection or "1")
            if parts and all(part in {"1", "2", "3"} for part in parts):
                selected_options = set(parts)
                break
            out(tr("init.addresses_invalid"))
            if eof:
                selected_options = {"1"}
                break
        if "1" in selected_options:
            while True:
                candidate, eof = ask(
                    tr("init.lan_url_prompt", default=default_lan_url),
                    default=default_lan_url,
                )
                candidate = candidate.strip().rstrip("/")
                if _valid_url(candidate):
                    lan_url = candidate
                    break
                out(tr("init.lan_url_invalid"))
                if eof:
                    lan_url = default_lan_url
                    break
        if "2" in selected_options:
            default_domain = _normalize_domain(
                existing_env.get("CATCHAT_NGROK_DOMAIN") or ""
            )
            while True:
                candidate, eof = ask(
                    tr("init.ngrok_domain_prompt", default=default_domain),
                    default=default_domain,
                )
                domain = _normalize_domain(candidate)
                if domain:
                    ngrok_domain = domain
                    break
                out(tr("init.ngrok_domain_invalid"))
                if eof:
                    ngrok_domain = default_domain or "your-domain.ngrok-free.dev"
                    break
        default_public = str(
            existing_env.get("CATCHAT_PUBLIC_URL") or ""
        ).strip()
        if not default_public and ngrok_domain:
            default_public = f"https://{ngrok_domain}"
        if "3" in selected_options:
            while True:
                candidate, eof = ask(
                    tr("init.public_url_prompt", default=default_public),
                    default=default_public,
                )
                candidate = candidate.strip().rstrip("/")
                if _valid_url(candidate):
                    public_url = candidate
                    break
                out(tr("init.public_url_invalid"))
                if eof:
                    public_url = default_public
                    break
        elif ngrok_domain:
            public_url = f"https://{ngrok_domain}"

    tavily_key = (
        existing_env.get("TAVILY_API_KEY")
        or os.environ.get("TAVILY_API_KEY")
        or ""
    )
    brave_key = (
        existing_env.get("BRAVE_API_KEY")
        or os.environ.get("BRAVE_API_KEY")
        or ""
    )
    if not non_interactive:
        tavily_input, _ = ask(
            tr("init.tavily_prompt"), default=tavily_key
        )
        if (
            tavily_input
            and tavily_input != tavily_key
            and not looks_like_key(tavily_input)
        ):
            push_back(tavily_input)
            tavily_input = tavily_key
        tavily_key = tavily_input.strip() or tavily_key
        brave_input, _ = ask(tr("init.brave_prompt"), default=brave_key)
        if (
            brave_input
            and brave_input != brave_key
            and not looks_like_key(brave_input)
        ):
            push_back(brave_input)
            brave_input = brave_key
        brave_key = brave_input.strip() or brave_key

    if "1" in selected_options and not lan_url:
        lan_url = default_lan_url
    _lan_host, lan_port = _split_host_port(
        lan_url or default_lan_url, default_server_port
    )
    server_port = lan_port if _valid_url(lan_url) else default_server_port
    runtime_host = "127.0.0.1"
    try:
        runtime_port = int(
            existing_env.get("CATCHAT_RUNTIME_PORT") or "8788"
        )
    except ValueError:
        runtime_port = 8788

    # JWT secret and admin credentials.
    existing_jwt = existing_env.get("CATCHAT_JWT_SECRET", "").strip()
    jwt_secret = (
        existing_jwt
        if existing_jwt and existing_jwt != _PLACEHOLDER_JWT and len(existing_jwt) >= 32
        else secrets.token_urlsafe(32)
    )

    # ------------------------------------------------------------------
    # Step 5: bots (default 1, optional multi-bot loop)
    # ------------------------------------------------------------------
    out(tr("init.step5_title"))
    data_dir = cli_utils.resolve_data_dir(home_path, combined_env)
    bots_dir = home_path / "bots"
    bot_records: list[dict[str, Any]] = []
    used_bot_ids: set[str] = set()
    try:
        db = cli_utils.open_home_db(
            home_path,
            env={**combined_env, "CATCHAT_JWT_SECRET": jwt_secret, "CATCHAT_ADMIN_USERNAME": admin_username, "CATCHAT_ADMIN_PASSWORD": admin_password},
            data_dir=data_dir,
        )
    except Exception as exc:  # noqa: BLE001
        out(f"{tr('common.error')}: {exc}")
        return 1
    try:
        # Ensure admin password matches when reconfiguring an existing DB.
        admin = db.get_user_by_username(admin_username)
        if admin is not None:
            from chat_server.auth import hash_password

            with db._db_lock, db.conn:
                db.conn.execute(
                    "UPDATE users SET password_hash = ? WHERE id = ?",
                    (hash_password(admin_password), admin["id"]),
                )

        bot_index = 0
        defaults_for_lang = _BOT_DEFAULTS.get(
            language, _BOT_DEFAULTS[DEFAULT_LANGUAGE]
        )
        while True:
            default_name, default_bio, default_preset = defaults_for_lang[
                bot_index % len(defaults_for_lang)
            ]
            preset_index = (
                str(_SOUL_PRESETS.index(default_preset) + 1)
                if default_preset in _SOUL_PRESETS
                else "1"
            )
            if non_interactive:
                display_name = default_name
                bot_id = _resolve_bot_id_default(
                    display_name, used_bot_ids, bot_index
                )
                bio = default_bio
                preset = default_preset
                custom_soul: str | None = None
                enable_shell = False
                enable_web = True
            else:
                display_input, _ = ask(
                    tr("init.bot_name_prompt", default=default_name),
                    default=default_name,
                )
                display_name = display_input.strip() or default_name
                default_id = _resolve_bot_id_default(
                    display_name, used_bot_ids, bot_index
                )
                while True:
                    id_input, eof = ask(
                        tr("init.bot_id_prompt", default=default_id),
                        default=default_id,
                    )
                    candidate_id = id_input.strip().lower() or default_id
                    try:
                        cli_utils.validate_bot_id(candidate_id)
                    except ValueError:
                        out(tr("init.bot_id_invalid"))
                        if eof:
                            candidate_id = default_id
                        else:
                            continue
                    if candidate_id in used_bot_ids:
                        out(tr("init.bot_id_invalid"))
                        if eof:
                            candidate_id = cli_utils.slugify_bot_id(
                                display_name, used_bot_ids
                            )
                        else:
                            continue
                    bot_id = candidate_id
                    break
                bio_input, _ = ask(
                    tr("init.bot_bio_prompt", default=default_bio),
                    default=default_bio,
                )
                if bio_input and (
                    is_yes_no(bio_input)
                    or bio_input in {"casual_friend", "tech_friend", "art_friend", "sharp_friend", "custom"}
                ):
                    push_back(bio_input)
                    bio_input = default_bio
                bio = bio_input.strip() or default_bio
                preset = default_preset
                while True:
                    preset_input, eof = ask(
                        tr("init.bot_preset_prompt", default=preset_index),
                        default=preset_index,
                    )
                    preset_map = {
                        "1": "casual_friend",
                        "2": "tech_friend",
                        "3": "art_friend",
                        "4": "sharp_friend",
                        "5": "custom",
                    }
                    raw_preset = preset_input.strip().lower()
                    if raw_preset in preset_map:
                        preset = preset_map[raw_preset]
                        break
                    if raw_preset in _SOUL_PRESETS:
                        preset = raw_preset
                        break
                    if raw_preset == "custom":
                        preset = "custom"
                        break
                    out(tr("init.bot_preset_invalid"))
                    if eof:
                        preset = default_preset
                        break
                custom_soul = None
                if preset == "custom":
                    soul_input, _ = ask(tr("init.bot_custom_soul_prompt"))
                    custom_soul = _read_custom_soul(soul_input)
                    if not custom_soul:
                        custom_soul = "# SOUL\n\n你是 {{bot_name}}。{{bio}}\n"
                    preset = DEFAULT_SOUL_PRESET
                shell_input, _ = ask(
                    tr("init.bot_shell_prompt"), default="N"
                )
                if shell_input and not is_yes_no(shell_input):
                    push_back(shell_input)
                    shell_input = "N"
                enable_shell = _yes(shell_input, False)
                web_input, _ = ask(
                    tr("init.bot_web_prompt"), default="Y"
                )
                if web_input and not is_yes_no(web_input):
                    push_back(web_input)
                    web_input = "Y"
                enable_web = _yes(web_input, True)

            used_bot_ids.add(bot_id)
            workspace = BotWorkspace(
                bots_dir / bot_id,
                language=language,
                soul_preset=preset,
                custom_soul=custom_soul,
                display_name=display_name,
                bio=bio,
                initialize=False,
            )
            workspace.ensure_initialized(
                language=language,
                soul_preset=preset,
                custom_soul=custom_soul,
                display_name=display_name,
            )

            existing_db_bot = db.get_bot_by_account(bot_id)
            if existing_db_bot is not None:
                db.update_bot_profile(
                    existing_db_bot["id"],
                    display_name=display_name,
                    bio=bio,
                    profile_source="config",
                    bio_source="config",
                )
                db.set_bot_enabled(existing_db_bot["id"], True)
                token = db.reset_bot_token(existing_db_bot["id"]) or ""
            else:
                _row, token = db.create_bot(bot_id, display_name, bio)
            if not token:
                out(f"{tr('common.error')}: unable to create Bot token for {bot_id}")
                return 1

            bot_entry: dict[str, Any] = {
                "id": bot_id,
                "display_name": display_name,
                "account_id": bot_id,
                "bot_token": token,
                "bio": bio,
                "persona_template": preset,
                "soul_preset": preset,
                "language": language,
                "enabled": True,
                "enable_shell": enable_shell,
                "enable_web": enable_web,
                "llm": {},
            }
            if custom_soul is not None:
                bot_entry["custom_soul"] = custom_soul
            bot_records.append(bot_entry)
            out(
                tr(
                    "init.bot_created",
                    name=display_name,
                    bot_id=bot_id,
                )
            )
            bot_index += 1
            if non_interactive:
                break
            more_input, eof = ask(tr("init.bot_more_prompt"), default="N")
            if eof or not _yes(more_input, False):
                break
    finally:
        db.close()

    # ------------------------------------------------------------------
    # Build and atomically write .env + bots.yaml
    # ------------------------------------------------------------------
    fresh_doc = _build_default_top_config(
        timezone_name=timezone_name,
        provider=provider,
        base_url=base_url,
        api_key=api_key,
        model=model,
        tavily_key=tavily_key,
        brave_key=brave_key,
    )
    existing_doc: dict[str, Any] = {}
    if config_path.is_file():
        try:
            existing_doc = cli_utils.load_yaml_file(config_path)
        except Exception:  # noqa: BLE001
            existing_doc = {}
    doc = _merge_top_config(existing_doc, fresh_doc)
    doc["bots"] = bot_records
    doc["timezone"] = timezone_name
    defaults_dict = doc.get("defaults")
    if isinstance(defaults_dict, dict):
        defaults_dict["timezone"] = timezone_name
    atomic_env_path = home_path / ".env"
    env_updates: dict[str, Any] = {
        "CATCHAT_LANGUAGE": language,
        "CATCHAT_HOST": "0.0.0.0",
        "CATCHAT_PORT": str(server_port),
        "CATCHAT_DATA_DIR": "./data",
        "CATCHAT_JWT_SECRET": jwt_secret,
        "CATCHAT_ADMIN_USERNAME": admin_username,
        "CATCHAT_ADMIN_PASSWORD": admin_password,
        "CATCHAT_MAX_UPLOAD_BYTES": "26214400",
        "CATCHAT_EMERGENCY_MAX_BOT_STREAK": "15",
        "CATCHAT_FEED_BOT_POST_HOURLY_LIMIT": "6",
        "CATCHAT_RUNTIME_HOST": runtime_host,
        "CATCHAT_RUNTIME_PORT": str(runtime_port),
        "CATCHAT_SERVER_URL": f"http://127.0.0.1:{server_port}",
        "CATCHAT_BOTS_CONFIG": "./bots.yaml",
        "CATCHAT_TIMEZONE": timezone_name,
        "LLM_PROVIDER": provider_slug,
        "LLM_BASE_URL": base_url,
        "LLM_API_KEY": api_key,
        "LLM_MODEL": model,
        "LLM_TRIAGE_MODEL": model,
        "WEB_SEARCH_PROVIDER": "auto",
    }
    if lan_url:
        env_updates["CATCHAT_LAN_URL"] = lan_url
    if ngrok_domain:
        env_updates["CATCHAT_NGROK_DOMAIN"] = ngrok_domain
    if public_url:
        env_updates["CATCHAT_PUBLIC_URL"] = public_url
    if tavily_key:
        env_updates["TAVILY_API_KEY"] = tavily_key
    if brave_key:
        env_updates["BRAVE_API_KEY"] = brave_key
    for record in bot_records:
        token_key = "BOT_TOKEN_" + "".join(
            ch if ch.isalnum() else "_"
            for ch in str(record["id"]).upper()
        )
        env_updates[token_key] = record["bot_token"]
    remove_env_keys: list[str] = []
    if not lan_url:
        remove_env_keys.append("CATCHAT_LAN_URL")
    if not ngrok_domain:
        remove_env_keys.append("CATCHAT_NGROK_DOMAIN")
    if not public_url:
        remove_env_keys.append("CATCHAT_PUBLIC_URL")
    cli_utils.write_env_file(
        atomic_env_path,
        env_updates,
        remove_keys=remove_env_keys,
    )
    cli_utils.atomic_write_yaml(config_path, doc)

    # ------------------------------------------------------------------
    # Step 6: optional start and summary
    # ------------------------------------------------------------------
    out(tr("init.step6_title"))
    if not non_interactive and not no_start:
        start_choice, eof = ask(tr("init.start_prompt"), default="N")
        if not eof and _yes(start_choice, False):
            out(tr("init.starting"))
            try:
                if start_func is not None:
                    code = _invoke_awaitable(start_func(home_path))
                else:
                    from . import launcher

                    code = _invoke_awaitable(
                        launcher._gateway_start(home_path)
                    )
                if int(code or 0) != 0:
                    return int(code or 1)
            except Exception as exc:  # noqa: BLE001
                out(f"{tr('common.error')}: {exc}")
                return 1
        else:
            out(tr("init.start_skipped"))
    else:
        out(tr("init.start_skipped"))

    out("")
    out("==============================================================")
    out(tr("init.summary_header"))
    out(tr("init.summary_language", value=LANGUAGE_LABELS[language]))
    out(tr("init.summary_admin", username=admin_username))
    out(tr("init.summary_home", home=str(home_path)))
    out(tr("init.summary_env", path=str(atomic_env_path)))
    out(tr("init.summary_yaml", path=str(config_path)))
    out(
        tr(
            "init.summary_bots",
            value=", ".join(
                f"{item['display_name']} ({item['id']})"
                for item in bot_records
            ),
        )
    )
    out(tr("init.summary_addresses"))
    out(
        tr(
            "init.summary_address_local",
            url=f"http://127.0.0.1:{server_port}",
        )
    )
    if lan_url:
        out(tr("init.summary_address_lan", url=lan_url))
    if ngrok_domain:
        out(
            tr(
                "init.summary_address_ngrok",
                url=f"https://{ngrok_domain}",
            )
        )
    if public_url:
        out(tr("init.summary_address_public", url=public_url))
    out(tr("init.summary_next"))
    out("==============================================================")
    return 0


def parse_init_args(args: Sequence[str]) -> dict[str, Any]:
    options: dict[str, Any] = {
        "lang": None,
        "reconfigure": False,
        "non_interactive": False,
        "no_start": False,
    }
    index = 0
    while index < len(args):
        arg = str(args[index])
        if arg == "--lang":
            if index + 1 >= len(args):
                raise ValueError("--lang requires a value")
            options["lang"] = str(args[index + 1]).strip()
            index += 2
            continue
        if arg.startswith("--lang="):
            options["lang"] = arg.split("=", 1)[1].strip()
            index += 1
            continue
        if arg == "--reconfigure":
            options["reconfigure"] = True
            index += 1
            continue
        if arg == "--non-interactive":
            options["non_interactive"] = True
            index += 1
            continue
        if arg == "--no-start":
            options["no_start"] = True
            index += 1
            continue
        raise ValueError(f"unknown option: {arg}")
    return options


run_onboarding = run_init
run_wizard = run_init
init_wizard = run_init
catchat_init = run_init
cmd_init = run_init


def main(
    argv: Sequence[str] | None = None,
    *,
    home: Path | str | None = None,
    **kwargs: Any,
) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if any(arg in {"-h", "--help"} for arg in args):
        print(
            "catchat init [--lang zh-CN|zh-TW|en] [--reconfigure] "
            "[--non-interactive] [--no-start]"
        )
        return 0
    try:
        return run_init(home, args=args, **kwargs)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1


__all__ = [
    "LLM_PRESETS",
    "catchat_init",
    "cmd_init",
    "init_wizard",
    "main",
    "parse_init_args",
    "run_init",
    "run_onboarding",
    "run_wizard",
]
