"""Bot lifecycle CLI: addbot / stopbot / startbot / delbot / revivebot / trash."""

from __future__ import annotations

import shutil
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from . import cli_utils
from .bot_workspace import BotWorkspace, normalize_language
from .cli_i18n import cli_t, resolve_cli_language
from .config import RuntimeConfig
from .trash_manager import (
    TrashConflictError,
    TrashNotFoundError,
    find_trashed_bot,
    list_trashed_bots,
    move_bot_to_trash,
    purge_expired_trash,
    revive_bot_from_trash,
)

_SOUL_PRESETS = (
    "casual_friend",
    "tech_friend",
    "art_friend",
    "sharp_friend",
)
_PROVIDER_DEFAULTS = {
    "provider": "deepseek",
    "base_url": "https://api.deepseek.com/v1",
    "model": "deepseek-chat",
}


class BotCliError(RuntimeError, ValueError):
    """User-facing Bot lifecycle CLI error."""


class ResolvedBot(dict):
    """Dict with attribute access for resolver results."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc


def _out_fn(print_fn: Callable[[str], Any] | None) -> Callable[[str], None]:
    if print_fn is None:
        return lambda text="": print(text)
    return lambda text="": print_fn(str(text))


def _input_callable(
    input_fn: Callable[[str], str] | Any | None,
) -> tuple[Callable[[str], str], bool]:
    if input_fn is None:
        return input, False
    if callable(input_fn):
        return input_fn, True
    iterator = iter(input_fn)
    return (lambda _prompt: next(iterator)), True


def _make_ask(
    input_fn: Callable[[str], str] | Any | None,
) -> tuple[Callable[[str, str], tuple[str, bool]], bool]:
    callable_fn, injected = _input_callable(input_fn)

    def ask(prompt: str, default: str = "") -> tuple[str, bool]:
        try:
            raw = callable_fn(prompt)
        except (EOFError, KeyboardInterrupt, StopIteration):
            return default, True
        except Exception:  # noqa: BLE001
            return default, True
        text = "" if raw is None else str(raw).strip()
        if text == "":
            return default, False
        return text, False

    return ask, injected


def _yes(value: str, default: bool = False) -> bool:
    text = str(value or "").strip().lower()
    if not text:
        return default
    if text in {"y", "yes", "1", "true", "on"}:
        return True
    if text in {"n", "no", "0", "false", "off"}:
        return False
    return default


def _local_bus_online(control_url: str) -> bool:
    return cli_utils.local_bus_online(control_url)


def _post_local_bus(
    control_url: str,
    path: str,
    payload: Mapping[str, Any] | None = None,
) -> tuple[int | None, Any]:
    return cli_utils.local_bus_request(
        "POST",
        f"{control_url.rstrip('/')}{path}",
        payload=payload,
        timeout=1.5,
    )


def _load_doc(
    home: Path, config_path: Path, env: Mapping[str, str]
) -> dict[str, Any]:
    if config_path.is_file():
        try:
            doc = cli_utils.load_yaml_file(config_path)
        except Exception as exc:
            raise BotCliError(f"invalid bots.yaml: {exc}") from exc
    else:
        doc = {}
    if not isinstance(doc.get("bots"), list):
        doc["bots"] = []
    if not isinstance(doc.get("runtime"), dict):
        doc["runtime"] = {
            "control_host": "${CATCHAT_RUNTIME_HOST:-127.0.0.1}",
            "control_port": "${CATCHAT_RUNTIME_PORT:-8788}",
            "chat_server_url": "${CATCHAT_SERVER_URL:-http://127.0.0.1:8787}",
            "bots_dir": "./bots",
        }
    if not isinstance(doc.get("providers"), dict):
        doc["providers"] = {
            "deepseek": {
                "base_url": env.get("LLM_BASE_URL")
                or _PROVIDER_DEFAULTS["base_url"],
                "api_key": env.get("LLM_API_KEY", ""),
                "default_model": env.get("LLM_MODEL")
                or _PROVIDER_DEFAULTS["model"],
            }
        }
    if not isinstance(doc.get("defaults"), dict):
        doc["defaults"] = {
            "timezone": env.get("CATCHAT_TIMEZONE", "UTC"),
            "llm": {
                "provider": env.get("LLM_PROVIDER", "deepseek"),
                "base_url": env.get("LLM_BASE_URL")
                or _PROVIDER_DEFAULTS["base_url"],
                "api_key": env.get("LLM_API_KEY", ""),
                "model": env.get("LLM_MODEL")
                or _PROVIDER_DEFAULTS["model"],
                "triage_model": env.get("LLM_TRIAGE_MODEL")
                or env.get("LLM_MODEL")
                or _PROVIDER_DEFAULTS["model"],
            },
            "skills": {},
            "web": {"provider": "auto"},
        }
    if not str(doc.get("timezone") or "").strip():
        doc["timezone"] = env.get("CATCHAT_TIMEZONE", "UTC")
    return doc


def _as_config_bots(config: Any) -> list[dict[str, Any]]:
    if isinstance(config, RuntimeConfig):
        result: list[dict[str, Any]] = []
        for bot in config.bots:
            data = bot.model_dump()
            data["id"] = bot.id
            data["account_id"] = bot.account_id
            data["display_name"] = bot.display_name
            result.append(data)
        return result
    if isinstance(config, Mapping):
        raw_bots = config.get("bots")
        if isinstance(raw_bots, list):
            return [dict(item) for item in raw_bots if isinstance(item, Mapping)]
    return []


def resolve_bot_identifier(
    query: str,
    config: Any,
    db: Any = None,
    *,
    input_fn: Callable[[str], str] | Any | None = None,
    print_fn: Callable[[str], Any] | None = None,
    interactive: bool | None = None,
    language: str = "zh-CN",
) -> ResolvedBot | None:
    """Resolve a Bot by id, account_id or display_name."""

    wanted = str(query or "").strip().lower()
    if not wanted:
        return None
    out = _out_fn(print_fn)
    ask, injected = _make_ask(input_fn)
    is_interactive = (
        bool(interactive)
        if interactive is not None
        else (injected or sys.stdin.isatty())
    )
    candidates: list[ResolvedBot] = []

    def add_candidate(
        raw: Mapping[str, Any] | None, db_row: Mapping[str, Any] | None
    ) -> None:
        base = dict(raw) if isinstance(raw, Mapping) else {}
        row = dict(db_row) if isinstance(db_row, Mapping) else None
        canonical_id = str(
            base.get("id")
            or (row or {}).get("account_id")
            or (row or {}).get("id")
            or ""
        ).strip()
        account_id = str(
            base.get("account_id")
            or (row or {}).get("account_id")
            or canonical_id
        ).strip()
        display_name = str(
            base.get("display_name")
            or (row or {}).get("display_name")
            or canonical_id
        ).strip()
        if not canonical_id:
            return
        # Merge with existing logical candidate.
        for existing in candidates:
            if (
                str(existing.get("id") or "").lower()
                == canonical_id.lower()
                or (
                    account_id
                    and str(existing.get("account_id") or "").lower()
                    == account_id.lower()
                )
            ):
                if row is not None:
                    existing["db"] = row
                    existing["dbId"] = row.get("id")
                    if not existing.get("raw"):
                        existing["raw"] = base if raw is not None else None
                        existing["id"] = canonical_id
                        existing["account_id"] = account_id
                        existing["display_name"] = display_name
                return
        entry = ResolvedBot(
            {
                **base,
                "id": canonical_id,
                "account_id": account_id,
                "display_name": display_name,
                "raw": dict(raw) if isinstance(raw, Mapping) else None,
                "db": row,
                "dbId": row.get("id") if row else None,
                "enabled": base.get(
                    "enabled",
                    bool(row.get("enabled")) if row else True,
                ),
            }
        )
        candidates.append(entry)

    for raw_entry in _as_config_bots(config):
        add_candidate(raw_entry, None)
    if db is not None:
        try:
            db_bots = db.list_bots()
        except Exception:  # noqa: BLE001
            db_bots = []
        for db_row in db_bots:
            if not isinstance(db_row, Mapping):
                continue
            matched: dict[str, Any] | None = None
            for raw_entry in _as_config_bots(config):
                raw_id = str(raw_entry.get("id") or "").lower()
                raw_account = str(
                    raw_entry.get("account_id") or raw_id
                ).lower()
                if (
                    raw_id == str(db_row.get("account_id") or "").lower()
                    or raw_account == str(db_row.get("account_id") or "").lower()
                    or raw_id == str(db_row.get("id") or "").lower()
                ):
                    matched = raw_entry
                    break
            add_candidate(matched, db_row)

    matches = [
        candidate
        for candidate in candidates
        if wanted
        in {
            str(candidate.get("id") or "").strip().lower(),
            str(candidate.get("account_id") or "").strip().lower(),
            str(candidate.get("display_name") or "").strip().lower(),
        }
    ]
    if not matches:
        return None
    if len(matches) > 1:
        if not is_interactive:
            raise BotCliError(
                cli_t(
                    language,
                    "bot_cli.common.multiple",
                    ids=", ".join(str(c.get("id")) for c in matches),
                )
            )
        for index, candidate in enumerate(matches, 1):
            out(
                f"  {index}. {candidate.get('display_name')} "
                f"({candidate.get('id')})"
            )
        while True:
            choice, eof = ask(
                cli_t(language, "bot_cli.revivebot.select_prompt"),
                default="1",
            )
            if choice.isdigit():
                number = int(choice)
                if 1 <= number <= len(matches):
                    return matches[number - 1]
            for candidate in matches:
                if choice.lower() in {
                    str(candidate.get("id") or "").lower(),
                    str(candidate.get("account_id") or "").lower(),
                    str(candidate.get("display_name") or "").lower(),
                }:
                    return candidate
            if eof:
                return matches[0]
            out(cli_t(language, "common.invalid_input"))
    return matches[0]


def _normalize_args(args: Any) -> list[str]:
    if args is None:
        return []
    if isinstance(args, str):
        return [args]
    return [str(item) for item in args]


def _parse_options(
    args: Sequence[str],
    *,
    value_options: Mapping[str, str],
    flag_options: Mapping[str, str] | None = None,
) -> tuple[list[str], dict[str, Any]]:
    flags = dict(flag_options or {})
    options: dict[str, Any] = {value: None for value in value_options.values()}
    for value in flags.values():
        options[value] = False
    positionals: list[str] = []
    index = 0
    while index < len(args):
        arg = str(args[index])
        if arg in {"-h", "--help"}:
            options["help"] = True
            index += 1
            continue
        if arg in flags:
            options[flags[arg]] = True
            index += 1
            continue
        matched = False
        for name, key in value_options.items():
            if arg == name:
                if index + 1 >= len(args):
                    raise BotCliError(f"{name} requires a value")
                options[key] = str(args[index + 1]).strip()
                index += 2
                matched = True
                break
            if arg.startswith(f"{name}="):
                options[key] = arg.split("=", 1)[1].strip()
                index += 1
                matched = True
                break
        if matched:
            continue
        if arg.startswith("-"):
            raise BotCliError(f"unknown option: {arg}")
        positionals.append(arg)
        index += 1
    return positionals, options


def _default_bot_values(language: str, index: int = 0) -> tuple[str, str, str, str, str]:
    defaults = {
        "zh-CN": ("小禾", "喜欢折腾代码、咖啡和生活里的小事", "xiaohe", "casual_friend"),
        "zh-TW": ("小禾", "喜歡折騰程式、咖啡和生活裡的小事", "xiaohe", "casual_friend"),
        "en": ("Momo", "Loves tinkering with code, coffee, and little everyday things", "momo", "casual_friend"),
    }
    name, bio, default_id, preset = defaults.get(
        normalize_language(language), defaults["zh-CN"]
    )
    return name, bio, default_id, preset, "1"


def _read_soul_value(raw: str) -> str | None:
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


def _hot_bot_payload(entry: Mapping[str, Any]) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": str(entry.get("id") or ""),
        "account_id": str(
            entry.get("account_id") or entry.get("id") or ""
        ),
        "display_name": str(
            entry.get("display_name") or entry.get("id") or ""
        ),
        "bio": str(entry.get("bio") or ""),
        "token": str(
            entry.get("bot_token")
            or entry.get("token")
            or ""
        ),
        "enabled": True,
        "enable_shell": bool(entry.get("enable_shell", False)),
        "enable_web": bool(entry.get("enable_web", True)),
    }
    for key in (
        "language",
        "soul_preset",
        "persona_template",
        "custom_soul",
        "social",
        "heartbeat",
        "memory_curator",
        "llm",
        "use_custom_llm",
    ):
        if key in entry and entry.get(key) not in (None, {}):
            payload[key] = entry[key]
    return payload


def _hot_add(
    out: Callable[[str], None],
    tr: Callable[..., str],
    control_url: str,
    entry: Mapping[str, Any],
) -> None:
    if not _local_bus_online(control_url):
        out(tr("bot_cli.addbot.offline"))
        return
    status, body = _post_local_bus(
        control_url,
        "/local/bots/add",
        {"bot": _hot_bot_payload(entry)},
    )
    if status == 200:
        out(tr("bot_cli.addbot.hot_started", bot_id=entry.get("id")))
        return
    if status == 404 and isinstance(body, Mapping):
        message = str(body.get("error", {}).get("message") or body)
    elif isinstance(body, Mapping):
        error = body.get("error")
        message = (
            str(error.get("message"))
            if isinstance(error, Mapping)
            else str(body)
        )
    else:
        message = str(body or "")
    out(
        tr(
            "bot_cli.addbot.hot_failed",
            status=status if status is not None else "offline",
            message=message,
        )
    )


def _context(
    home: Path | str | None,
    *,
    config_path: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    input_fn: Callable[[str], str] | Any | None = None,
    print_fn: Callable[[str], Any] | None = None,
    language: str | None = None,
) -> dict[str, Any]:
    home_path = cli_utils.resolve_home(home)
    merged = cli_utils.home_env(home_path, env)
    config_file = cli_utils.resolve_config_path(
        home_path, config_path, env=merged
    )
    doc = _load_doc(home_path, config_file, merged)
    resolved_lang = resolve_cli_language(env=merged, explicit=language)
    out = _out_fn(print_fn)
    ask, injected = _make_ask(input_fn)
    return {
        "home": home_path,
        "env": merged,
        "config_path": config_file,
        "doc": doc,
        "language": resolved_lang,
        "out": out,
        "ask": ask,
        "injected_input": injected,
        "bots_dir": cli_utils.resolve_bots_dir(home_path, doc, merged),
        "control_url": cli_utils.runtime_control_url(
            home_path, config=doc, env=merged
        ),
    }


def _tr(ctx: Mapping[str, Any], key: str, **kwargs: Any) -> str:
    return cli_t(str(ctx["language"]), key, **kwargs)


def _open_db_ctx(ctx: Mapping[str, Any]) -> Any:
    return cli_utils.open_home_db(ctx["home"], env=ctx["env"])


def _find_db_bot(
    db: Any, resolved: Mapping[str, Any]
) -> dict[str, Any] | None:
    if isinstance(resolved.get("db"), Mapping):
        # Refresh row from DB to reflect current state.
        row_id = resolved.get("dbId")
        if row_id:
            row = db.get_bot(str(row_id))
            if row is not None:
                return row
    for key in (resolved.get("id"), resolved.get("account_id")):
        if not key:
            continue
        row = db.get_bot(str(key)) or db.get_bot_by_account(str(key))
        if row is not None:
            return row
    return None


def cmd_addbot(
    home: Path | str | None = None,
    args: Sequence[str] | None = None,
    *,
    config_path: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    input_fn: Callable[[str], str] | Any | None = None,
    print_fn: Callable[[str], Any] | None = None,
    language: str | None = None,
    now_ms: int | None = None,
) -> int:
    del now_ms
    try:
        positionals, opts = _parse_options(
            _normalize_args(args),
            value_options={
                "--id": "id",
                "--bio": "bio",
                "--preset": "preset",
                "--soul": "soul",
                "--lang": "lang",
                "--config": "config",
                "-c": "config",
            },
            flag_options={
                "--enable-shell": "enable_shell",
                "--disable-web": "disable_web",
                "--non-interactive": "non_interactive",
            },
        )
    except BotCliError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if opts.get("help"):
        print(
            "catchat addbot [name] [--id <bot_id>] [--bio <text>] "
            "[--preset casual_friend|tech_friend|art_friend|sharp_friend] "
            "[--soul <text-or-file>] [--lang zh-CN|zh-TW|en] "
            "[--enable-shell] [--disable-web] [--non-interactive]"
        )
        return 0
    try:
        ctx = _context(
            home,
            config_path=opts.get("config") or config_path,
            env=env,
            input_fn=input_fn,
            print_fn=print_fn,
            language=language,
        )
    except Exception as exc:  # noqa: BLE001
        print(str(exc), file=sys.stderr)
        return 1
    out = ctx["out"]
    tr = lambda key, **kw: _tr(ctx, key, **kw)
    interactive = (
        not bool(opts.get("non_interactive"))
        and (bool(ctx["injected_input"]) or sys.stdin.isatty())
    )
    ask = ctx["ask"]
    cli_language = str(ctx["language"])
    default_name, default_bio, default_id, default_preset, _preset_no = (
        _default_bot_values(cli_language)
    )
    name = positionals[0].strip() if positionals else ""
    if not name:
        if interactive:
            name_input, _ = ask(
                tr("init.bot_name_prompt", default=default_name),
                default=default_name,
            )
            name = name_input.strip() or default_name
        else:
            name = default_name
    template_language = normalize_language(
        resolve_cli_language(
            env=ctx["env"], explicit=opts.get("lang") or None
        )
    )
    doc = ctx["doc"]
    config_entries = cli_utils.yaml_bot_entries(doc)
    used_ids = {
        str(entry.get("id") or "").strip().lower()
        for entry in config_entries
    } | {
        str(entry.get("account_id") or "").strip().lower()
        for entry in config_entries
    }
    bot_id = str(opts.get("id") or "").strip()
    if not bot_id:
        if interactive:
            suggested_id = (
                default_id
                if name.lower() == default_name.lower()
                and default_id not in used_ids
                else cli_utils.slugify_bot_id(name, used_ids)
            )
            while True:
                candidate, eof = ask(
                    tr("init.bot_id_prompt", default=suggested_id),
                    default=suggested_id,
                )
                bot_id = candidate.strip().lower() or suggested_id
                try:
                    cli_utils.validate_bot_id(bot_id)
                except ValueError:
                    out(
                        tr(
                            "bot_cli.addbot.invalid_id",
                            value=bot_id,
                        )
                    )
                    if eof:
                        bot_id = cli_utils.slugify_bot_id(name, used_ids)
                        break
                    continue
                if bot_id in used_ids or bot_id in cli_utils.RESERVED_BOT_IDS:
                    out(tr("bot_cli.addbot.exists", bot_id=bot_id))
                    if eof:
                        bot_id = cli_utils.slugify_bot_id(name, used_ids)
                        break
                    continue
                break
        else:
            suggested = (
                default_id
                if name.lower() == default_name.lower()
                and default_id not in used_ids
                else cli_utils.slugify_bot_id(name, used_ids)
            )
            bot_id = suggested
    try:
        bot_id = cli_utils.validate_bot_id(bot_id)
    except ValueError:
        out(tr("bot_cli.addbot.invalid_id", value=bot_id))
        return 1
    if bot_id.lower() in used_ids:
        out(tr("bot_cli.addbot.exists", bot_id=bot_id))
        return 1

    bio = opts.get("bio")
    if bio is None:
        if interactive:
            bio_input, _ = ask(
                tr("init.bot_bio_prompt", default=default_bio),
                default=default_bio,
            )
            bio = bio_input.strip() or default_bio
        else:
            bio = default_bio
    bio = str(bio or "")

    preset_raw = str(opts.get("preset") or default_preset).strip()
    preset_aliases = {
        "1": "casual_friend",
        "2": "tech_friend",
        "3": "art_friend",
        "4": "sharp_friend",
        "casual": "casual_friend",
        "tech": "tech_friend",
        "art": "art_friend",
        "sharp": "sharp_friend",
        "custom": "casual_friend",
    }
    preset = preset_aliases.get(preset_raw.lower(), preset_raw.lower())
    if preset not in _SOUL_PRESETS:
        out(tr("init.bot_preset_invalid"))
        return 1
    custom_soul = _read_soul_value(str(opts.get("soul") or ""))
    if interactive and opts.get("soul") is None and not opts.get("non_interactive"):
        # Keep interactive addbot lightweight: ask shell/web only when not
        # explicitly supplied via flags.
        pass
    enable_shell = bool(opts.get("enable_shell"))
    enable_web = not bool(opts.get("disable_web"))
    if interactive and "--enable-shell" not in _normalize_args(args):
        shell_input, _ = ask(tr("init.bot_shell_prompt"), default="N")
        enable_shell = _yes(shell_input, False)
    if interactive and "--disable-web" not in _normalize_args(args):
        web_input, _ = ask(tr("init.bot_web_prompt"), default="Y")
        enable_web = _yes(web_input, True)

    bots_dir = ctx["bots_dir"]
    workspace_path = bots_dir / bot_id
    if workspace_path.exists() and any(workspace_path.iterdir()):
        out(tr("bot_cli.addbot.workspace_exists", path=str(workspace_path)))
        return 1

    db = None
    try:
        db = _open_db_ctx(ctx)
        existing_db = db.get_bot_by_account(bot_id) or db.get_bot(bot_id)
        if existing_db is not None:
            out(tr("bot_cli.addbot.exists", bot_id=bot_id))
            return 1
        workspace = BotWorkspace(
            workspace_path,
            language=template_language,
            soul_preset=preset,
            custom_soul=custom_soul,
            display_name=name,
            bio=bio,
            initialize=False,
        )
        workspace.ensure_initialized(
            language=template_language,
            soul_preset=preset,
            custom_soul=custom_soul,
            display_name=name,
        )
        _bot_row, token = db.create_bot(bot_id, name, bio)
    except Exception as exc:  # noqa: BLE001
        out(f"{tr('common.error')}: {exc}")
        if workspace_path.exists() and not any(
            entry.get("id") == bot_id for entry in config_entries
        ):
            try:
                shutil.rmtree(workspace_path)
            except OSError:
                pass
        return 1
    finally:
        if db is not None:
            try:
                db.close()
            except Exception:  # noqa: BLE001, S110
                pass

    entry: dict[str, Any] = {
        "id": bot_id,
        "display_name": name,
        "account_id": bot_id,
        "bot_token": token,
        "bio": bio,
        "persona_template": preset,
        "soul_preset": preset,
        "language": template_language,
        "enabled": True,
        "enable_shell": enable_shell,
        "enable_web": enable_web,
        "llm": {},
    }
    if custom_soul is not None:
        entry["custom_soul"] = custom_soul
    doc = ctx["doc"]
    doc["bots"] = [
        *cli_utils.yaml_bot_entries(doc),
        entry,
    ]
    try:
        cli_utils.atomic_write_yaml(ctx["config_path"], doc)
    except Exception as exc:  # noqa: BLE001
        out(f"{tr('common.error')}: {exc}")
        return 1
    env_path = ctx["home"] / ".env"
    if env_path.is_file():
        token_key = "BOT_TOKEN_" + "".join(
            ch if ch.isalnum() else "_" for ch in bot_id.upper()
        )
        cli_utils.write_env_file(env_path, {token_key: token})
    out(tr("bot_cli.addbot.created", name=name, bot_id=bot_id))
    _hot_add(out, tr, ctx["control_url"], entry)
    return 0


def _resolve_for_config_command(
    ctx: Mapping[str, Any],
    query: str,
) -> tuple[ResolvedBot | None, dict[str, Any] | None]:
    db = None
    try:
        db = _open_db_ctx(ctx)
        resolved = resolve_bot_identifier(
            query,
            ctx["doc"],
            db,
            input_fn=None,
            print_fn=ctx["out"],
            interactive=bool(ctx["injected_input"])
            or sys.stdin.isatty(),
            language=ctx["language"],
        )
        if resolved is None:
            return None, None
        row = _find_db_bot(db, resolved)
        return resolved, row
    finally:
        if db is not None:
            db.close()


def _single_name_arg(args: Sequence[str]) -> tuple[str | None, dict[str, Any]]:
    positionals, opts = _parse_options(
        list(args),
        value_options={"--config": "config", "-c": "config"},
        flag_options={},
    )
    name = " ".join(positionals).strip() or None
    return name, opts


def cmd_stopbot(
    home: Path | str | None = None,
    args: Sequence[str] | None = None,
    *,
    config_path: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    input_fn: Callable[[str], str] | Any | None = None,
    print_fn: Callable[[str], Any] | None = None,
    language: str | None = None,
    now_ms: int | None = None,
) -> int:
    del now_ms
    try:
        name, opts = _single_name_arg(_normalize_args(args))
        if opts.get("help"):
            print("catchat stopbot <name>")
            return 0
        if not name:
            print("usage: catchat stopbot <name>", file=sys.stderr)
            return 1
        ctx = _context(
            home,
            config_path=opts.get("config") or config_path,
            env=env,
            input_fn=input_fn,
            print_fn=print_fn,
            language=language,
        )
        resolved, db_row = _resolve_for_config_command(ctx, name)
        out = ctx["out"]
        tr = lambda key, **kw: _tr(ctx, key, **kw)
        if resolved is None or resolved.get("raw") is None:
            out(tr("bot_cli.common.not_found", query=name))
            return 1
        raw = dict(resolved["raw"])
        bot_id = str(raw.get("id") or resolved["id"])
        display_name = str(
            raw.get("display_name") or resolved.get("display_name") or bot_id
        )
        current_yaml_enabled = raw.get("enabled", True) is not False
        db_enabled = bool(db_row.get("enabled")) if db_row else False
        if not current_yaml_enabled and (db_row is None or not db_enabled):
            out(
                tr(
                    "bot_cli.stopbot.already",
                    name=display_name,
                    bot_id=bot_id,
                )
            )
            return 0
        if _local_bus_online(ctx["control_url"]):
            status, _body = _post_local_bus(
                ctx["control_url"], f"/local/bots/{bot_id}/stop"
            )
            if status not in {None, 200, 404}:
                out(tr("common.warn") + f": hot stop HTTP {status}")
        db = _open_db_ctx(ctx)
        try:
            if db_row is not None:
                db.set_bot_enabled(str(db_row["id"]), False)
            else:
                db.set_bot_enabled(bot_id, False)
        finally:
            db.close()
        raw["enabled"] = False
        ctx["doc"]["bots"] = [
            raw
            if (
                str(entry.get("id") or "") == str(resolved["raw"].get("id") or "")
                and str(entry.get("account_id") or "")
                == str(resolved["raw"].get("account_id") or "")
            )
            else entry
            for entry in cli_utils.yaml_bot_entries(ctx["doc"])
        ]
        cli_utils.atomic_write_yaml(ctx["config_path"], ctx["doc"])
        out(
            tr(
                "bot_cli.stopbot.done",
                name=display_name,
                bot_id=bot_id,
            )
        )
        return 0
    except BotCliError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(str(exc), file=sys.stderr)
        return 1


def cmd_startbot(
    home: Path | str | None = None,
    args: Sequence[str] | None = None,
    *,
    config_path: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    input_fn: Callable[[str], str] | Any | None = None,
    print_fn: Callable[[str], Any] | None = None,
    language: str | None = None,
    now_ms: int | None = None,
) -> int:
    del now_ms
    try:
        name, opts = _single_name_arg(_normalize_args(args))
        if opts.get("help"):
            print("catchat startbot <name>")
            return 0
        if not name:
            print("usage: catchat startbot <name>", file=sys.stderr)
            return 1
        ctx = _context(
            home,
            config_path=opts.get("config") or config_path,
            env=env,
            input_fn=input_fn,
            print_fn=print_fn,
            language=language,
        )
        resolved, db_row = _resolve_for_config_command(ctx, name)
        out = ctx["out"]
        tr = lambda key, **kw: _tr(ctx, key, **kw)
        if resolved is None or resolved.get("raw") is None:
            out(tr("bot_cli.common.not_found", query=name))
            return 1
        raw = dict(resolved["raw"])
        bot_id = str(raw.get("id") or resolved["id"])
        display_name = str(
            raw.get("display_name") or resolved.get("display_name") or bot_id
        )
        current_enabled = raw.get("enabled", True) is not False
        db_enabled = bool(db_row.get("enabled")) if db_row else True
        if current_enabled and db_enabled:
            out(
                tr(
                    "bot_cli.startbot.already",
                    name=display_name,
                    bot_id=bot_id,
                )
            )
            return 0
        db = _open_db_ctx(ctx)
        try:
            if db_row is not None:
                db.set_bot_enabled(str(db_row["id"]), True)
            else:
                db.set_bot_enabled(bot_id, True)
        finally:
            db.close()
        raw["enabled"] = True
        ctx["doc"]["bots"] = [
            raw
            if (
                str(entry.get("id") or "") == str(resolved["raw"].get("id") or "")
                and str(entry.get("account_id") or "")
                == str(resolved["raw"].get("account_id") or "")
            )
            else entry
            for entry in cli_utils.yaml_bot_entries(ctx["doc"])
        ]
        cli_utils.atomic_write_yaml(ctx["config_path"], ctx["doc"])
        out(
            tr(
                "bot_cli.startbot.done",
                name=display_name,
                bot_id=bot_id,
            )
        )
        if _local_bus_online(ctx["control_url"]):
            status, _body = _post_local_bus(
                ctx["control_url"], f"/local/bots/{bot_id}/start"
            )
            if status == 200:
                out(tr("bot_cli.startbot.hot_started", bot_id=bot_id))
            elif status is not None:
                out(tr("common.warn") + f": hot start HTTP {status}")
            else:
                out(tr("bot_cli.addbot.offline"))
        return 0
    except BotCliError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(str(exc), file=sys.stderr)
        return 1


def cmd_delbot(
    home: Path | str | None = None,
    args: Sequence[str] | None = None,
    *,
    config_path: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    input_fn: Callable[[str], str] | Any | None = None,
    print_fn: Callable[[str], Any] | None = None,
    language: str | None = None,
    now_ms: int | None = None,
) -> int:
    try:
        positionals, opts = _parse_options(
            _normalize_args(args),
            value_options={
                "--now-ms": "now_ms",
                "--config": "config",
                "-c": "config",
            },
            flag_options={
                "-y": "yes",
                "--yes": "yes",
                "--force": "yes",
            },
        )
        if opts.get("help"):
            print("catchat delbot <name> [-y|--yes]")
            return 0
        name = " ".join(positionals).strip()
        if not name:
            print("usage: catchat delbot <name> [-y|--yes]", file=sys.stderr)
            return 1
        ctx = _context(
            home,
            config_path=opts.get("config") or config_path,
            env=env,
            input_fn=input_fn,
            print_fn=print_fn,
            language=language,
        )
        out = ctx["out"]
        tr = lambda key, **kw: _tr(ctx, key, **kw)
        effective_now = now_ms
        if opts.get("now_ms") is not None:
            try:
                effective_now = int(opts["now_ms"])
            except ValueError:
                print("--now-ms must be an integer", file=sys.stderr)
                return 1
        purge_expired_trash(ctx["home"], now_ms=effective_now)
        resolved, db_row = _resolve_for_config_command(ctx, name)
        if resolved is None or resolved.get("raw") is None:
            out(tr("bot_cli.common.not_found", query=name))
            return 1
        raw = dict(resolved["raw"])
        bot_id = str(raw.get("id") or resolved["id"])
        account_id = str(raw.get("account_id") or bot_id)
        display_name = str(
            raw.get("display_name") or resolved.get("display_name") or bot_id
        )
        if not opts.get("yes"):
            if ctx["injected_input"] or sys.stdin.isatty():
                confirm, eof = ctx["ask"](
                    tr(
                        "bot_cli.delbot.confirm",
                        name=display_name,
                        bot_id=bot_id,
                    ),
                    default="N",
                )
                if eof or not _yes(confirm, False):
                    out(tr("bot_cli.delbot.cancelled"))
                    return 0
            else:
                out(tr("bot_cli.delbot.cancelled"))
                return 0
        if _local_bus_online(ctx["control_url"]):
            status, body = _post_local_bus(
                ctx["control_url"], f"/local/bots/{bot_id}/remove"
            )
            if status not in {None, 200, 404}:
                out(tr("common.warn") + f": hot remove HTTP {status}: {body}")
        db = _open_db_ctx(ctx)
        try:
            if db_row is not None:
                db.set_bot_enabled(str(db_row["id"]), False)
            else:
                db.set_bot_enabled(bot_id, False)
        finally:
            db.close()
        try:
            moved = move_bot_to_trash(
                ctx["home"],
                bot_id,
                bots_dir=ctx["bots_dir"],
                account_id=account_id,
                display_name=display_name,
                bots_yaml_entry=raw,
                now_ms=effective_now,
            )
        except Exception as exc:  # noqa: BLE001
            # Best effort rollback of DB enabled flag on move failure.
            try:
                db = _open_db_ctx(ctx)
                try:
                    db.set_bot_enabled(bot_id, True)
                finally:
                    db.close()
            except Exception:  # noqa: BLE001, S110
                pass
            out(f"{tr('common.error')}: {exc}")
            return 1
        ctx["doc"]["bots"] = [
            entry
            for entry in cli_utils.yaml_bot_entries(ctx["doc"])
            if not (
                str(entry.get("id") or "") == str(raw.get("id") or "")
                and str(entry.get("account_id") or "")
                == str(raw.get("account_id") or "")
            )
        ]
        cli_utils.atomic_write_yaml(ctx["config_path"], ctx["doc"])
        out(
            tr(
                "bot_cli.delbot.done",
                name=display_name,
                bot_id=bot_id,
                path=str(moved.get("trashDir") or moved.get("path") or ""),
            )
        )
        return 0
    except BotCliError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(str(exc), file=sys.stderr)
        return 1


def cmd_revivebot(
    home: Path | str | None = None,
    args: Sequence[str] | None = None,
    *,
    config_path: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    input_fn: Callable[[str], str] | Any | None = None,
    print_fn: Callable[[str], Any] | None = None,
    language: str | None = None,
    now_ms: int | None = None,
) -> int:
    try:
        positionals, opts = _parse_options(
            _normalize_args(args),
            value_options={
                "--as-id": "as_id",
                "--now-ms": "now_ms",
                "--config": "config",
                "-c": "config",
            },
            flag_options={"--non-interactive": "non_interactive"},
        )
        if opts.get("help"):
            print("catchat revivebot <name> [--as-id <new_id>]")
            return 0
        query = " ".join(positionals).strip()
        if not query:
            print("usage: catchat revivebot <name> [--as-id <new_id>]", file=sys.stderr)
            return 1
        ctx = _context(
            home,
            config_path=opts.get("config") or config_path,
            env=env,
            input_fn=input_fn,
            print_fn=print_fn,
            language=language,
        )
        out = ctx["out"]
        tr = lambda key, **kw: _tr(ctx, key, **kw)
        effective_now = now_ms
        if opts.get("now_ms") is not None:
            try:
                effective_now = int(opts["now_ms"])
            except ValueError:
                print("--now-ms must be an integer", file=sys.stderr)
                return 1
        purge_expired_trash(ctx["home"], now_ms=effective_now)
        matches = find_trashed_bot(
            ctx["home"], query, now_ms=effective_now
        )
        if not matches:
            out(tr("bot_cli.revivebot.no_match", query=query))
            return 1
        selected = matches[0]
        if len(matches) > 1 and (
            ctx["injected_input"] or sys.stdin.isatty()
        ):
            for index, item in enumerate(matches, 1):
                out(
                    f"  {index}. {item.get('displayName') or item.get('botId')} "
                    f"({item.get('botId')}) deletedAt={item.get('deletedAt')}"
                )
            while True:
                choice, eof = ctx["ask"](
                    tr("bot_cli.revivebot.select_prompt"), default="1"
                )
                if choice.isdigit():
                    number = int(choice)
                    if 1 <= number <= len(matches):
                        selected = matches[number - 1]
                        break
                if eof:
                    selected = matches[0]
                    break
                out(tr("common.invalid_input"))
        as_id = str(opts.get("as_id") or "").strip() or None
        if as_id:
            try:
                as_id = cli_utils.validate_bot_id(as_id)
            except ValueError:
                out(tr("bot_cli.addbot.invalid_id", value=as_id))
                return 1
        try:
            revived = revive_bot_from_trash(
                ctx["home"],
                selected,
                bots_dir=ctx["bots_dir"],
                as_id=as_id,
                now_ms=effective_now,
            )
        except TrashConflictError:
            target_id = as_id or str(selected.get("botId") or query)
            out(
                tr(
                    "bot_cli.revivebot.conflict",
                    path=str(ctx["bots_dir"] / target_id),
                )
            )
            return 1
        except (TrashNotFoundError, ValueError) as exc:
            out(f"{tr('common.error')}: {exc}")
            return 1
        meta = dict(revived.get("meta") or {})
        snapshot_raw = meta.get("botsYamlEntry")
        snapshot = (
            dict(snapshot_raw) if isinstance(snapshot_raw, Mapping) else {}
        )
        original_id = str(meta.get("botId") or selected.get("botId") or query)
        target_id = str(revived.get("botId") or as_id or original_id)
        account_id = str(
            snapshot.get("account_id")
            or meta.get("accountId")
            or original_id
        )
        display_name = str(
            snapshot.get("display_name")
            or meta.get("displayName")
            or original_id
        )
        bio = str(snapshot.get("bio") or "")
        db = _open_db_ctx(ctx)
        token = ""
        try:
            db_row = (
                db.get_bot_by_account(account_id)
                or db.get_bot(original_id)
                or db.get_bot(target_id)
                or db.get_bot_by_account(target_id)
            )
            snapshot_token = str(
                snapshot.get("bot_token")
                or snapshot.get("token")
                or ""
            )
            if db_row is not None:
                from chat_server.auth import verify_bot_token

                if snapshot_token and verify_bot_token(
                    snapshot_token, str(db_row.get("token_hash") or "")
                ):
                    token = snapshot_token
                else:
                    token = db.reset_bot_token(str(db_row["id"])) or ""
                db.update_bot_profile(
                    str(db_row["id"]),
                    display_name=display_name,
                    bio=bio,
                )
                db.set_bot_enabled(str(db_row["id"]), True)
            else:
                _bot_row, token = db.create_bot(
                    account_id, display_name, bio
                )
        finally:
            db.close()
        if not token:
            out(f"{tr('common.error')}: unable to restore Bot token")
            return 1
        restored_entry = {
            **snapshot,
            "id": target_id,
            "account_id": account_id,
            "display_name": display_name,
            "bot_token": token,
            "bio": bio,
            "enabled": True,
        }
        restored_entry.pop("token", None)
        if "persona_template" not in restored_entry:
            restored_entry["persona_template"] = restored_entry.get(
                "soul_preset", "casual_friend"
            )
        if "soul_preset" not in restored_entry:
            restored_entry["soul_preset"] = restored_entry.get(
                "persona_template", "casual_friend"
            )
        doc = ctx["doc"]
        others = [
            entry
            for entry in cli_utils.yaml_bot_entries(doc)
            if not (
                
                    str(entry.get("id") or "") == target_id
                    or str(entry.get("account_id") or "") == account_id
                
            )
        ]
        doc["bots"] = [*others, restored_entry]
        cli_utils.atomic_write_yaml(ctx["config_path"], doc)
        env_path = ctx["home"] / ".env"
        if env_path.is_file():
            token_key = "BOT_TOKEN_" + "".join(
                ch if ch.isalnum() else "_" for ch in target_id.upper()
            )
            cli_utils.write_env_file(env_path, {token_key: token})
        out(
            tr(
                "bot_cli.revivebot.done",
                name=display_name,
                bot_id=target_id,
                path=str(revived.get("path") or ""),
            )
        )
        if _local_bus_online(ctx["control_url"]):
            status, body = _post_local_bus(
                ctx["control_url"],
                "/local/bots/add",
                {"bot": _hot_bot_payload(restored_entry)},
            )
            if status == 200:
                out(
                    tr(
                        "bot_cli.revivebot.hot_started",
                        bot_id=target_id,
                    )
                )
            else:
                out(
                    tr(
                        "bot_cli.addbot.hot_failed",
                        status=status if status is not None else "offline",
                        message=str(body),
                    )
                )
        else:
            out(tr("bot_cli.addbot.offline"))
        return 0
    except BotCliError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(str(exc), file=sys.stderr)
        return 1


def cmd_trash(
    home: Path | str | None = None,
    args: Sequence[str] | None = None,
    *,
    config_path: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    input_fn: Callable[[str], str] | Any | None = None,
    print_fn: Callable[[str], Any] | None = None,
    language: str | None = None,
    now_ms: int | None = None,
) -> int:
    try:
        _positionals, opts = _parse_options(
            _normalize_args(args),
            value_options={
                "--now-ms": "now_ms",
                "--config": "config",
                "-c": "config",
            },
            flag_options={"--purge-expired": "purge_expired"},
        )
        if opts.get("help"):
            print("catchat trash [--purge-expired]")
            return 0
        ctx = _context(
            home,
            config_path=opts.get("config") or config_path,
            env=env,
            input_fn=input_fn,
            print_fn=print_fn,
            language=language,
        )
        out = ctx["out"]
        tr = lambda key, **kw: _tr(ctx, key, **kw)
        effective_now = now_ms
        if opts.get("now_ms") is not None:
            try:
                effective_now = int(opts["now_ms"])
            except ValueError:
                print("--now-ms must be an integer", file=sys.stderr)
                return 1
        cleaned = purge_expired_trash(ctx["home"], now_ms=effective_now)
        if cleaned or opts.get("purge_expired"):
            out(tr("bot_cli.trash.purged", count=len(cleaned)))
        entries = list_trashed_bots(ctx["home"], now_ms=effective_now)
        out(tr("bot_cli.trash.title"))
        if not entries:
            out(tr("bot_cli.trash.empty"))
            return 0
        for item in entries:
            deleted_at = int(item.get("deletedAt") or 0)
            try:
                deleted_text = datetime.fromtimestamp(
                    deleted_at / 1000
                ).strftime("%Y-%m-%d %H:%M:%S")
            except (OSError, OverflowError, ValueError):
                deleted_text = str(deleted_at)
            out(
                tr(
                    "bot_cli.trash.item",
                    name=item.get("displayName")
                    or item.get("botId")
                    or "",
                    bot_id=item.get("botId") or "",
                    deleted=deleted_text,
                    remaining=item.get("remainingDays", 0),
                )
            )
        return 0
    except Exception as exc:  # noqa: BLE001
        print(str(exc), file=sys.stderr)
        return 1


def run_bot_command(
    command: str,
    args: Sequence[str] | None = None,
    *,
    home: Path | str | None = None,
    config_path: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    input_fn: Callable[[str], str] | Any | None = None,
    print_fn: Callable[[str], bool] | None = None,
    language: str | None = None,
    now_ms: int | None = None,
) -> int:
    handlers = {
        "addbot": cmd_addbot,
        "stopbot": cmd_stopbot,
        "startbot": cmd_startbot,
        "delbot": cmd_delbot,
        "revivebot": cmd_revivebot,
        "trash": cmd_trash,
    }
    handler = handlers.get(str(command))
    if handler is None:
        print(f"unknown bot command: {command}", file=sys.stderr)
        return 1
    return handler(
        home,
        args,
        config_path=config_path,
        env=env,
        input_fn=input_fn,
        print_fn=print_fn,  # type: ignore[arg-type]
        language=language,
        now_ms=now_ms,
    )


def main(
    argv: Sequence[str] | None = None,
    *,
    home: Path | str | None = None,
    **kwargs: Any,
) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print(
            "usage: catchat {addbot|stopbot|startbot|delbot|revivebot|trash} ...",
            file=sys.stderr,
        )
        return 1
    return run_bot_command(args[0], args[1:], home=home, **kwargs)


addbot = cmd_addbot
stopbot = cmd_stopbot
startbot = cmd_startbot
delbot = cmd_delbot
revivebot = cmd_revivebot
trash = cmd_trash
run_command = run_bot_command


__all__ = [
    "BotCliError",
    "ResolvedBot",
    "addbot",
    "cmd_addbot",
    "cmd_delbot",
    "cmd_revivebot",
    "cmd_startbot",
    "cmd_stopbot",
    "cmd_trash",
    "delbot",
    "main",
    "resolve_bot_identifier",
    "revivebot",
    "run_bot_command",
    "run_command",
    "startbot",
    "stopbot",
    "trash",
]
