"""Consistent hot backup for CatChat config, memory and SQLite databases."""

from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import tarfile
import tempfile
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from . import cli_utils
from .cli_i18n import cli_t, resolve_cli_language

_EXCLUDED_DIR_NAMES = {"logs", "run", ".cache", "__pycache__", ".trash"}


def _excluded_file(name: str) -> bool:
    lowered = name.lower()
    if lowered.endswith(("-wal", "-shm", ".tmp", ".lock")):
        return True
    return bool(lowered.endswith((".tmp", ".part")))


def _format_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.2f} MB"


def _snapshot_sqlite(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        src_conn = sqlite3.connect(str(source))
        try:
            dst_conn = sqlite3.connect(str(target))
            try:
                src_conn.backup(dst_conn)
                dst_conn.commit()
            finally:
                dst_conn.close()
        finally:
            src_conn.close()
    except sqlite3.Error:
        shutil.copyfile(source, target)


def _arcname(path: Path, home: Path) -> str:
    try:
        return path.resolve().relative_to(home.resolve()).as_posix()
    except ValueError:
        return path.name


def create_backup(
    home: Path | str | None = None,
    *,
    output: Path | str | None = None,
    now_ms: int | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Create a consistent tar.gz backup and return its metadata dict."""

    home_path = cli_utils.resolve_home(home)
    merged = cli_utils.home_env(home_path, env)
    timestamp_ms = (
        int(now_ms)
        if now_ms is not None
        else int(datetime.now().timestamp() * 1000)
    )
    stamp = datetime.fromtimestamp(timestamp_ms / 1000).strftime(
        "%Y%m%d_%H%M%S"
    )
    if output is None or not str(output).strip():
        output_path = (
            home_path
            / "backups"
            / f"catchat-backup-{stamp}.tar.gz"
        )
    else:
        raw_output = Path(str(output)).expanduser()
        output_path = (
            raw_output
            if raw_output.is_absolute()
            else (home_path / raw_output).resolve()
        )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    data_dir = cli_utils.resolve_data_dir(home_path, merged)
    try:
        config_doc = cli_utils.load_yaml_file(
            cli_utils.resolve_config_path(home_path, env=merged)
        )
    except Exception:  # noqa: BLE001
        config_doc = {}
    bots_dir = cli_utils.resolve_bots_dir(home_path, config_doc, merged)

    collected: list[tuple[Path, str, bool]] = []

    def add_file(path: Path) -> None:
        if not path.is_file() or path.is_symlink():
            return
        if _excluded_file(path.name):
            return
        arc = _arcname(path, home_path)
        is_db = path.name in {"chat.sqlite", "session.sqlite"}
        collected.append((path, arc, is_db))

    env_path = home_path / ".env"
    if env_path.is_file():
        collected.append((env_path, ".env", False))
    config_path = cli_utils.resolve_config_path(home_path, env=merged)
    if config_path.is_file():
        collected.append((config_path, _arcname(config_path, home_path), False))
    elif (home_path / "bots.yaml").is_file():
        collected.append((home_path / "bots.yaml", "bots.yaml", False))

    if data_dir.is_dir():
        for path in sorted(data_dir.rglob("*")):
            if not path.is_file():
                continue
            try:
                rel = path.relative_to(data_dir)
            except ValueError:
                continue
            if any(part in _EXCLUDED_DIR_NAMES for part in rel.parts):
                continue
            if path.name == ".env":
                continue
            add_file(path)

    if bots_dir.is_dir():
        for path in sorted(bots_dir.rglob("*")):
            if not path.is_file():
                continue
            try:
                rel = path.relative_to(bots_dir)
            except ValueError:
                continue
            if any(part in _EXCLUDED_DIR_NAMES for part in rel.parts):
                continue
            add_file(path)

    seen_arcnames: set[str] = set()
    deduped: list[tuple[Path, str, bool]] = []
    for source, arc, is_db in collected:
        if arc in seen_arcnames:
            continue
        seen_arcnames.add(arc)
        deduped.append((source, arc, is_db))

    temp_tar: Path | None = None
    files_added: list[str] = []
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=str(output_path.parent),
            prefix=f".{output_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_handle:
            temp_tar = Path(tmp_handle.name)
        with tempfile.TemporaryDirectory() as snapshot_dir:
            snapshot_root = Path(snapshot_dir)
            with tarfile.open(temp_tar, "w:gz") as archive:
                for index, (source, arc, is_db) in enumerate(deduped):
                    if is_db:
                        snap = snapshot_root / f"{index}_{source.name}"
                        _snapshot_sqlite(source, snap)
                        archive.add(snap, arcname=arc)
                    else:
                        archive.add(source, arcname=arc)
                    files_added.append(arc)
        try:
            os.chmod(temp_tar, 0o600)
        except OSError:
            pass
        os.replace(temp_tar, output_path)
        temp_tar = None
        try:
            os.chmod(output_path, 0o600)
        except OSError:
            pass
    finally:
        if temp_tar is not None:
            try:
                temp_tar.unlink(missing_ok=True)
            except OSError:
                pass
    size = output_path.stat().st_size
    return {
        "ok": True,
        "path": str(output_path),
        "output": str(output_path),
        "archive": str(output_path),
        "sizeBytes": size,
        "size": size,
        "files": files_added,
        "createdAt": timestamp_ms,
    }


def run_backup(
    home: Path | str | None = None,
    args: Sequence[str] | None = None,
    *,
    output: Path | str | None = None,
    env: Mapping[str, str] | None = None,
    print_fn: Callable[[str], Any] | None = None,
    language: str | None = None,
    now_ms: int | None = None,
) -> int:
    out = (lambda text="": print_fn(str(text))) if print_fn else print
    try:
        args_list = list(args or [])
        index = 0
        while index < len(args_list):
            arg = str(args_list[index])
            if arg in {"-h", "--help"}:
                out("catchat backup [--output <path.tar.gz>]")
                return 0
            if arg == "--output":
                if index + 1 >= len(args_list):
                    out("--output requires a path")
                    return 1
                output = str(args_list[index + 1])
                index += 2
                continue
            if arg.startswith("--output="):
                output = arg.split("=", 1)[1]
                index += 1
                continue
            out(f"unknown option: {arg}")
            return 1
        home_path = cli_utils.resolve_home(home)
        merged = cli_utils.home_env(home_path, env)
        lang = resolve_cli_language(env=merged, explicit=language)
        result = create_backup(
            home_path, output=output, env=merged, now_ms=now_ms
        )
        out(
            cli_t(
                lang,
                "backup.done",
                path=result["path"],
                size=_format_size(int(result["sizeBytes"])),
            )
        )
        return 0
    except Exception as exc:  # noqa: BLE001
        try:
            home_path = cli_utils.resolve_home(home)
            lang = resolve_cli_language(
                env=cli_utils.home_env(home_path, env), explicit=language
            )
        except Exception:  # noqa: BLE001
            lang = "zh-CN"
        out(cli_t(lang, "backup.failed", message=str(exc)))
        return 1


cmd_backup = run_backup


def main(
    argv: Sequence[str] | None = None,
    *,
    home: Path | str | None = None,
    **kwargs: Any,
) -> int:
    return run_backup(
        home,
        list(sys.argv[1:] if argv is None else argv),
        **kwargs,
    )


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "cmd_backup",
    "create_backup",
    "main",
    "run_backup",
]
