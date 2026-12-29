#!/usr/bin/env bash
# ClawChat v2 启动方式一：终端 CLI 直启 / 自动热附着指定 Bot
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$ROOT_DIR"

if [[ -f "$ROOT_DIR/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "$ROOT_DIR/.env"
  set +a
fi

if ! command -v uv >/dev/null 2>&1; then
  echo "错误：未找到 uv。请先安装 uv（https://docs.astral.sh/uv/）并确认其在 PATH 中。" >&2
  exit 1
fi

if [[ "$#" -eq 0 ]]; then
  cat <<'EOF'
ClawChat CLI 用法：
  ./scripts/cli.sh --bot <bot_id> [--config <bots.yaml>]
  ./scripts/cli.sh <bot_id>

示例：
  ./scripts/cli.sh --bot xiaohe
  ./scripts/cli.sh xiaohe
  ./scripts/cli.sh --bot azhou --config ./bots.yaml

说明：
  自动探测本机控制总线（默认 http://127.0.0.1:8788）：
  - 在线：热附着到全栈运行时中的同一个 BotActor / 单 Session；
  - 离线：独立直启该 Bot，并通过 session.lock 防止与守护进程同时写入。
EOF
  exit 1
fi

if [[ "${1:-}" != -* ]]; then
  bot_id="$1"
  shift
  set -- --bot "$bot_id" "$@"
fi

exec uv run clawchat-cli "$@"
