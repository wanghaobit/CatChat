"""Environment and service self-check for CatChat."""

from __future__ import annotations

import asyncio
import inspect
import os
import shutil
import socket
import sqlite3
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from . import cli_utils, runtime_overrides
from .cli_i18n import cli_t, resolve_cli_language
from .config import (
    LlmConfig,
    RuntimeConfig,
    RuntimeDefaults,
    load_config,
)
from .runtime_overrides import test_llm_connectivity

_PLACEHOLDER_JWT = "change-me-to-a-long-random-secret-at-least-32-chars"
_ORIGINAL_TEST_LLM = test_llm_connectivity


def _invoke_awaitable(value: Any) -> Any:
    if not inspect.isawaitable(value):
        return value
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(value)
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
        )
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


def _port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.35):
            return True
    except OSError:
        return False


def _probe_health(url: str, timeout: float = 0.45) -> bool:
    status, _body = cli_utils.local_bus_request("GET", url, timeout=timeout)
    return status == 200


def _find_ngrok() -> str | None:
    configured = (
        os.environ.get("CATCHAT_NGROK_BIN")
        or os.environ.get("CLAWCHAT_NGROK_BIN")
        or ""
    ).strip()
    if configured:
        candidate = Path(configured).expanduser()
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
        return None
    return shutil.which("ngrok")


def run_doctor(
    home: Path | str | None = None,
    args: Sequence[str] | None = None,
    *,
    skip_llm: bool = False,
    print_fn: Callable[[str], Any] | None = None,
    env: Mapping[str, str] | None = None,
    llm_tester: Callable[..., Any] | None = None,
    language: str | None = None,
    now_ms: int | None = None,
) -> int:
    del now_ms
    if args:
        for arg in args:
            if arg == "--skip-llm":
                skip_llm = True
            elif arg in {"-h", "--help"}:
                out = (
                    (lambda text="": print_fn(str(text)))
                    if print_fn
                    else print
                )
                out("catchat doctor [--skip-llm]")
                return 0
            else:
                print(f"unknown option: {arg}", file=sys.stderr)
                return 1
    home_path = cli_utils.resolve_home(home)
    merged = cli_utils.home_env(home_path, env)
    lang = resolve_cli_language(env=merged, explicit=language)
    out = (lambda text="": print_fn(str(text))) if print_fn else print
    tr = lambda key, **kw: cli_t(lang, key, **kw)
    ok_count = 0
    warn_count = 0
    fail_count = 0

    def report(status: str, label: str, detail: str, fix: str = "") -> None:
        nonlocal ok_count, warn_count, fail_count
        if status == "OK":
            ok_count += 1
        elif status == "WARN":
            warn_count += 1
        else:
            fail_count += 1
        out(f"[{status}] {label}: {detail}")
        if fix and status != "OK":
            out(f"       -> {fix}")

    out(tr("doctor.title"))

    # 1) Python
    py_ok = sys.version_info >= (3, 11)
    report(
        "OK" if py_ok else "FAIL",
        tr("doctor.python"),
        f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        "" if py_ok else tr("doctor.python_fix"),
    )

    # 2) uv
    uv_path = shutil.which("uv")
    report(
        "OK" if uv_path else "WARN",
        tr("doctor.uv"),
        uv_path or "not found",
        "" if uv_path else tr("doctor.uv_fix"),
    )

    # 3) .env
    env_path = home_path / ".env"
    env_values = cli_utils.read_env_file(env_path)
    if env_path.is_file() and env_values:
        report(
            "OK",
            tr("doctor.env"),
            str(env_path),
        )
        jwt_secret = (
            env_values.get("CATCHAT_JWT_SECRET")
            or env_values.get("CLAWCHAT_JWT_SECRET")
            or ""
        ).strip()
        if (
            jwt_secret in {"", _PLACEHOLDER_JWT}
            or len(jwt_secret) < 32
        ):
            report(
                "WARN",
                tr("doctor.env"),
                tr("doctor.env_secret_warn"),
            )
    else:
        report(
            "FAIL",
            tr("doctor.env"),
            str(env_path),
            tr("doctor.env_fix"),
        )

    # 4) bots.yaml
    config_path = cli_utils.resolve_config_path(home_path, env=merged)
    config_doc: dict[str, Any] = {}
    yaml_ok = False
    try:
        if config_path.is_file():
            config_doc = cli_utils.load_yaml_file(config_path)
            yaml_ok = isinstance(config_doc.get("bots"), list)
    except Exception:  # noqa: BLE001
        yaml_ok = False
    if not yaml_ok:
        report(
            "FAIL",
            tr("doctor.yaml"),
            str(config_path),
            tr("doctor.yaml_fix"),
        )
    else:
        bots = cli_utils.yaml_bot_entries(config_doc)
        if not bots:
            report(
                "WARN",
                tr("doctor.yaml"),
                tr("doctor.yaml_empty"),
            )
        else:
            report("OK", tr("doctor.yaml"), f"{len(bots)} Bot(s)")

    # 5) SQLite data dir
    data_dir = cli_utils.resolve_data_dir(home_path, merged)
    sqlite_ok = False
    sqlite_detail = str(data_dir)
    try:
        if data_dir.exists():
            if not data_dir.is_dir():
                raise OSError("data path is not a directory")
            probe = data_dir / f".doctor_probe_{os.getpid()}.tmp"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            db_path = data_dir / "chat.sqlite"
            if db_path.is_file():
                conn = sqlite3.connect(str(db_path))
                try:
                    conn.execute("SELECT 1").fetchone()
                finally:
                    conn.close()
            sqlite_ok = True
        elif data_dir.parent.is_dir() and os.access(data_dir.parent, os.W_OK):
            # Data dir may be created on first start; parent writable is OK.
            sqlite_ok = True
        elif not data_dir.exists() and home_path.is_dir() and os.access(home_path, os.W_OK):
            sqlite_ok = True
    except (OSError, sqlite3.Error) as exc:
        sqlite_detail = f"{data_dir} ({exc})"
        sqlite_ok = False
    report(
        "OK" if sqlite_ok else "FAIL",
        tr("doctor.sqlite"),
        sqlite_detail,
        "" if sqlite_ok else tr("doctor.sqlite_fix"),
    )

    # 6) ports 8787 / 8788
    try:
        server_port = int(
            cli_utils.env_first(merged, "CATCHAT_PORT", "CLAWCHAT_PORT", "8787")
            or "8787"
        )
    except ValueError:
        server_port = 8787
    try:
        runtime_port = int(
            cli_utils.env_first(
                merged,
                "CATCHAT_RUNTIME_PORT",
                "CLAWCHAT_RUNTIME_PORT",
                "8788",
            )
            or "8788"
        )
    except ValueError:
        runtime_port = 8788
    for port, health_url in (
        (server_port, f"http://127.0.0.1:{server_port}/health"),
        (runtime_port, f"http://127.0.0.1:{runtime_port}/local/health"),
    ):
        label = tr("doctor.port", port=port)
        if _probe_health(health_url):
            report("OK", label, "healthy")
        elif _port_open(port):
            report("WARN", label, tr("doctor.port_occupied"))
        else:
            report("WARN", label, tr("doctor.port_stopped"))

    # 7) LLM connectivity
    if skip_llm:
        report(
            "OK",
            tr("doctor.llm"),
            tr("doctor.llm_skipped"),
        )
    else:
        base_url = str(merged.get("LLM_BASE_URL") or "").strip()
        api_key = str(merged.get("LLM_API_KEY") or "").strip()
        model = str(merged.get("LLM_MODEL") or "").strip()
        provider = str(merged.get("LLM_PROVIDER") or "").strip()
        if not base_url or not api_key or not model:
            # Fall back to bots.yaml defaults/providers when possible.
            try:
                if config_path.is_file():
                    loaded = load_config(config_path, env=merged)
                    llm_view = loaded.defaults.llm
                    base_url = base_url or str(llm_view.base_url or "").strip()
                    api_key = api_key or str(llm_view.api_key or "").strip()
                    model = model or str(llm_view.model or "").strip()
                    provider = provider or str(llm_view.provider or "").strip()
            except Exception:  # noqa: BLE001, S110
                pass
        if not base_url or not api_key or not model:
            report(
                "FAIL",
                tr("doctor.llm"),
                tr("doctor.llm_not_configured"),
                tr("doctor.llm_fix"),
            )
        else:
            payload = {
                "provider": provider,
                "baseUrl": base_url,
                "apiKey": api_key,
                "model": model,
            }
            try:
                result = _call_llm_tester(llm_tester, payload)
            except Exception as exc:  # noqa: BLE001
                result = {
                    "ok": False,
                    "message": str(exc),
                    "latencyMs": 0,
                    "model": model,
                }
            if result.get("ok"):
                report(
                    "OK",
                    tr("doctor.llm"),
                    tr(
                        "doctor.llm_ok",
                        latency=result.get("latencyMs", 0),
                        model=result.get("model", model),
                    ),
                )
            else:
                report(
                    "FAIL",
                    tr("doctor.llm"),
                    tr(
                        "doctor.llm_failed",
                        message=result.get("message") or "failed",
                    ),
                    tr("doctor.llm_fix"),
                )

    # 8) Web search configuration
    provider = str(
        merged.get("WEB_SEARCH_PROVIDER") or ""
    ).strip().lower()
    if not provider:
        defaults = config_doc.get("defaults")
        if isinstance(defaults, Mapping):
            web = defaults.get("web")
            if isinstance(web, Mapping):
                provider = str(web.get("provider") or "").strip().lower()
    provider = provider or "auto"
    key_map = {
        "tavily": "TAVILY_API_KEY",
        "serper": "SERPER_API_KEY",
        "brave": "BRAVE_API_KEY",
    }
    if provider in key_map and not str(
        merged.get(key_map[provider]) or ""
    ).strip():
        report(
            "WARN",
            tr("doctor.search"),
            tr("doctor.search_missing_key", provider=provider),
        )
    else:
        has_any_key = any(
            str(merged.get(name) or "").strip() for name in key_map.values()
        )
        if provider == "auto" and not has_any_key:
            report(
                "OK",
                tr("doctor.search"),
                tr("doctor.search_zero_key"),
            )
        else:
            report("OK", tr("doctor.search"), provider)

    # 9) ngrok (only when configured)
    ngrok_domain = (
        merged.get("CATCHAT_NGROK_DOMAIN")
        or merged.get("CLAWCHAT_NGROK_DOMAIN")
        or ""
    ).strip()
    if ngrok_domain:
        ngrok_bin = _find_ngrok()
        if ngrok_bin:
            report("OK", tr("doctor.ngrok"), ngrok_bin)
        else:
            report(
                "WARN",
                tr("doctor.ngrok"),
                tr("doctor.ngrok_missing"),
                tr("doctor.ngrok_fix"),
            )

    out(
        tr(
            "doctor.summary",
            ok=ok_count,
            warn=warn_count,
            fail=fail_count,
        )
    )
    if fail_count == 0:
        out(tr("doctor.all_ok"))
        return 0
    return 1


def cmd_doctor(
    home: Path | str | None = None,
    args: Sequence[str] | None = None,
    **kwargs: Any,
) -> int:
    return run_doctor(home, args, **kwargs)


doctor = run_doctor
checkup = run_doctor


def main(
    argv: Sequence[str] | None = None,
    *,
    home: Path | str | None = None,
    **kwargs: Any,
) -> int:
    return run_doctor(
        home,
        args=list(sys.argv[1:] if argv is None else argv),
        **kwargs,
    )


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "checkup",
    "cmd_doctor",
    "doctor",
    "main",
    "run_doctor",
]
