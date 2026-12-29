"""Command-line administration tool for chat_server."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections.abc import Sequence

from .config import ServerConfig, load_dotenv_if_present
from .db import ChatDatabase
from .serializers import bot_profile, user_profile


def _print_json(payload: object) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m chat_server.admin_cli",
        description="ClawChat v2 administration CLI",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    create_user = subparsers.add_parser("create-user", help="Create a user")
    create_user.add_argument("positional_username", nargs="?", default=None)
    create_user.add_argument("--username", dest="username_flag", default=None)
    create_user.add_argument("--password", required=True)
    create_user.add_argument(
        "--display-name", "--displayName", dest="display_name", default=None
    )
    create_user.add_argument(
        "--role", choices=["user", "admin"], default="user"
    )

    create_bot = subparsers.add_parser("create-bot", help="Create a bot")
    create_bot.add_argument("positional_account", nargs="?", default=None)
    create_bot.add_argument(
        "--account-id", "--accountId", dest="account_flag", default=None
    )
    create_bot.add_argument(
        "--display-name", "--displayName", dest="display_name", default=None
    )
    create_bot.add_argument("--bio", default="")
    create_bot.add_argument(
        "--bot-id", "--botId", dest="bot_id_pos", default=None
    )

    reset = subparsers.add_parser(
        "reset-bot-token", help="Reset a bot token"
    )
    reset.add_argument("identifier", nargs="?", default=None)
    reset.add_argument(
        "--bot-id", "--botId", "--bot", dest="bot_id", default=None
    )
    reset.add_argument(
        "--account-id", "--accountId", dest="account_id", default=None
    )

    subparsers.add_parser("list-bots", help="List bots")
    subparsers.add_parser("list-users", help="List users")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    load_dotenv_if_present()
    config = ServerConfig.from_env()
    db = ChatDatabase(config)
    try:
        if args.command == "create-user":
            username = (args.username_flag or args.positional_username or "").strip()
            if not username:
                print("error: username is required", file=sys.stderr)
                return 2
            display_name = (args.display_name or username).strip() or username
            if db.get_user_by_username(username) is not None:
                print(
                    json.dumps(
                        {
                            "error": {
                                "code": "CONFLICT",
                                "message": "用户名已存在",
                            }
                        },
                        ensure_ascii=False,
                    ),
                    file=sys.stderr,
                )
                return 1
            try:
                user = db.create_user(
                    username,
                    display_name,
                    password=args.password,
                    role=args.role,
                )
            except sqlite3.IntegrityError:
                print(
                    json.dumps(
                        {
                            "error": {
                                "code": "CONFLICT",
                                "message": "用户名已存在",
                            }
                        },
                        ensure_ascii=False,
                    ),
                    file=sys.stderr,
                )
                return 1
            _print_json({"user": user_profile(user)})
            return 0

        if args.command == "create-bot":
            account_id = (
                args.account_flag or args.positional_account or ""
            ).strip()
            if not account_id:
                print("error: account-id is required", file=sys.stderr)
                return 2
            display_name = (
                args.display_name or account_id
            ).strip() or account_id
            if db.get_bot_by_account(account_id) is not None:
                print(
                    json.dumps(
                        {
                            "error": {
                                "code": "CONFLICT",
                                "message": "Bot 账号已存在",
                            }
                        },
                        ensure_ascii=False,
                    ),
                    file=sys.stderr,
                )
                return 1
            try:
                bot, token = db.create_bot(
                    account_id, display_name, args.bio or ""
                )
            except sqlite3.IntegrityError:
                print(
                    json.dumps(
                        {
                            "error": {
                                "code": "CONFLICT",
                                "message": "Bot 账号已存在",
                            }
                        },
                        ensure_ascii=False,
                    ),
                    file=sys.stderr,
                )
                return 1
            _print_json(
                {
                    "bot": bot_profile(bot, False),
                    "token": token,
                    "warning": "该明文 Token 仅显示这一次，请立即保存",
                }
            )
            return 0

        if args.command == "reset-bot-token":
            bot = None
            if args.bot_id:
                bot = db.get_bot(args.bot_id)
            elif args.account_id:
                bot = db.get_bot_by_account(args.account_id)
            elif args.identifier:
                bot = db.get_bot(args.identifier) or db.get_bot_by_account(
                    args.identifier
                )
            if bot is None:
                print(
                    json.dumps(
                        {
                            "error": {
                                "code": "NOT_FOUND",
                                "message": "Bot 不存在",
                            }
                        },
                        ensure_ascii=False,
                    ),
                    file=sys.stderr,
                )
                return 1
            token = db.reset_bot_token(bot["id"])
            if token is None:
                print("error: bot not found", file=sys.stderr)
                return 1
            _print_json(
                {
                    "botId": bot["id"],
                    "accountId": bot["account_id"],
                    "token": token,
                    "warning": "该明文 Token 仅显示这一次，请立即保存",
                }
            )
            return 0

        if args.command == "list-bots":
            bots = db.list_bots()
            _print_json(
                {"bots": [bot_profile(bot, False) for bot in bots]}
            )
            return 0

        if args.command == "list-users":
            users = db.list_users()
            _print_json(
                {"users": [user_profile(user) for user in users]}
            )
            return 0
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
