#!/usr/bin/env bash
# CatChat v2 启动方式二：一键启动 chat_server + agent_runtime 全栈服务
# 供 Android APK 连接，也支持终端 CLI 通过本机控制总线热附着同一 Bot Session。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$ROOT_DIR"

# 安全加载 .env（若存在）
if [[ -f "$ROOT_DIR/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "$ROOT_DIR/.env"
  set +a
fi

SERVER_PORT="${CATCHAT_PORT:-${CLAWCHAT_PORT:-8787}}"
RUNTIME_PORT="${CATCHAT_RUNTIME_PORT:-${CLAWCHAT_RUNTIME_PORT:-8788}}"
BOTS_CONFIG="${CATCHAT_BOTS_CONFIG:-${CLAWCHAT_BOTS_CONFIG:-bots.yaml}}"

if ! command -v uv >/dev/null 2>&1; then
  echo "错误：未找到 uv。请先安装 uv（https://docs.astral.sh/uv/）并确认其在 PATH 中。" >&2
  exit 1
fi

if [[ ! -f "$BOTS_CONFIG" ]]; then
  echo "错误：未找到 Bot 配置文件：$BOTS_CONFIG" >&2
  echo "请先初始化配置：" >&2
  echo "  cp .env.example .env" >&2
  echo "  cp bots.yaml.example bots.yaml" >&2
  echo "然后创建 Bot 并把一次性 Token 写入 .env：" >&2
  echo "  uv run python -m chat_server.admin_cli create-bot --account-id xiaohe --display-name 小禾" >&2
  exit 1
fi

detect_lan_ip() {
  local ip=""
  if command -v ipconfig >/dev/null 2>&1; then
    ip="$(ipconfig getifaddr en0 2>/dev/null || true)"
    if [[ -z "$ip" ]]; then
      ip="$(ipconfig getifaddr en1 2>/dev/null || true)"
    fi
  fi
  if [[ -z "$ip" ]] && command -v ip >/dev/null 2>&1; then
    ip="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for (i = 1; i <= NF; i++) if ($i == "src") {print $(i + 1); exit}}' || true)"
  fi
  if [[ -z "$ip" ]] && command -v hostname >/dev/null 2>&1; then
    ip="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
  fi
  if [[ -z "$ip" ]]; then
    ip="127.0.0.1"
  fi
  printf '%s' "$ip"
}

health_ok() {
  local url="http://127.0.0.1:${SERVER_PORT}/health"
  if command -v curl >/dev/null 2>&1; then
    curl -fsS --max-time 1 "$url" >/dev/null 2>&1
  elif command -v python3 >/dev/null 2>&1; then
    python3 - "$url" <<'PY' >/dev/null 2>&1
import sys
import urllib.request

with urllib.request.urlopen(sys.argv[1], timeout=1) as response:
    sys.exit(0 if response.status == 200 else 1)
PY
  else
    uv run python - "$url" <<'PY' >/dev/null 2>&1
import sys
import urllib.request

with urllib.request.urlopen(sys.argv[1], timeout=1) as response:
    sys.exit(0 if response.status == 200 else 1)
PY
  fi
}

SERVER_PID=""
RUNTIME_PID=""

stop_process() {
  local pid="${1:-}"
  [[ -n "$pid" ]] || return 0
  if kill -0 "$pid" 2>/dev/null; then
    local child_pids=""
    if command -v pgrep >/dev/null 2>&1; then
      child_pids="$(pgrep -P "$pid" 2>/dev/null || true)"
    fi
    kill -TERM "$pid" 2>/dev/null || true
    local child
    for child in $child_pids; do
      kill -TERM "$child" 2>/dev/null || true
    done
    local waited=0
    while [[ "$waited" -lt 100 ]]; do
      local alive=0
      if kill -0 "$pid" 2>/dev/null; then
        alive=1
      fi
      for child in $child_pids; do
        if kill -0 "$child" 2>/dev/null; then
          alive=1
        fi
      done
      if [[ "$alive" -eq 0 ]]; then
        break
      fi
      sleep 0.1
      waited=$((waited + 1))
    done
    kill -KILL "$pid" 2>/dev/null || true
    for child in $child_pids; do
      kill -KILL "$child" 2>/dev/null || true
    done
    wait "$pid" 2>/dev/null || true
  fi
}

cleanup() {
  local exit_code=$?
  trap - INT TERM EXIT
  if [[ -n "${RUNTIME_PID:-}" ]] || [[ -n "${SERVER_PID:-}" ]]; then
    echo ""
    echo "[dev_up] 正在优雅停止服务（释放 session.lock 与 SQLite WAL）..."
  fi
  # 先停运行时，再停服务端，确保适配器与文件锁正常收尾
  stop_process "${RUNTIME_PID:-}"
  stop_process "${SERVER_PID:-}"
  exit "$exit_code"
}
trap cleanup INT TERM EXIT

echo "[dev_up] 仓库根目录: $ROOT_DIR"
echo "[dev_up] 启动 chat_server（端口 ${SERVER_PORT}）..."
uv run python -m chat_server &
SERVER_PID=$!

echo "[dev_up] 等待 chat_server 健康检查就绪（最多 20 秒）..."
READY=0
for _ in {1..40}; do
  if ! kill -0 "$SERVER_PID" 2>/dev/null; then
    echo "错误：chat_server 启动失败或提前退出。" >&2
    wait "$SERVER_PID" 2>/dev/null || true
    exit 1
  fi
  if health_ok; then
    READY=1
    break
  fi
  sleep 0.5
done
if [[ "$READY" -ne 1 ]]; then
  echo "错误：chat_server 在 20 秒内未就绪（http://127.0.0.1:${SERVER_PORT}/health）。" >&2
  exit 1
fi

export CATCHAT_BOTS_CONFIG="$BOTS_CONFIG"
echo "[dev_up] chat_server 已就绪，启动 agent_runtime（配置: ${BOTS_CONFIG}）..."
if [[ -f "$ROOT_DIR/agent_runtime/__main__.py" ]]; then
  uv run python -m agent_runtime --config "$BOTS_CONFIG" &
else
  # 当前仓库的 agent_runtime 未提供 __main__.py，使用 console/main 入口，
  # 配置文件通过 CATCHAT_BOTS_CONFIG 环境变量传入（与 --config 等价）。
  uv run python -m agent_runtime.main &
fi
RUNTIME_PID=$!

sleep 1
if ! kill -0 "$RUNTIME_PID" 2>/dev/null; then
  echo "错误：agent_runtime 启动失败或提前退出（可能是 session.lock 被占用或配置有误）。" >&2
  wait "$RUNTIME_PID" 2>/dev/null || true
  exit 1
fi

LAN_IP="$(detect_lan_ip)"
echo ""
echo "=============================================================="
echo " CatChat v2 全栈服务已启动"
echo " 本机 API 地址 : http://127.0.0.1:${SERVER_PORT}"
echo " 局域网地址   : http://${LAN_IP}:${SERVER_PORT}   （APK 登录填写）"
echo " 本机控制总线 : http://127.0.0.1:${RUNTIME_PORT}"
echo " 终端热附着   : ./scripts/cli.sh --bot xiaohe"
echo " 停止服务     : 按 Ctrl-C"
echo "=============================================================="
echo ""

# 兼容 macOS 自带 Bash 3.2（不使用 wait -n）
while kill -0 "$SERVER_PID" 2>/dev/null && kill -0 "$RUNTIME_PID" 2>/dev/null; do
  sleep 1
done

if ! kill -0 "$SERVER_PID" 2>/dev/null; then
  echo "[dev_up] 检测到 chat_server 已退出。" >&2
fi
if ! kill -0 "$RUNTIME_PID" 2>/dev/null; then
  echo "[dev_up] 检测到 agent_runtime 已退出。" >&2
fi
exit 1
