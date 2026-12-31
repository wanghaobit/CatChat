#!/usr/bin/env bash
# CatChat v2 一键部署脚本：同步依赖、安装全局 catchat 命令、初始化配置/默认 Bot
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

BIN_DIR="$HOME/.local/bin"
SKIP_SYNC=0
INSTALL_ONLY=0
NO_INIT=0
BUILD_APK=0
START_GATEWAY=0

usage() {
  cat <<'EOF'
CatChat v2 一键部署脚本

用法：
  ./deploy.sh [选项]

选项：
  --bin-dir <DIR>    全局命令安装目录（默认：$HOME/.local/bin）
  --skip-sync        跳过 uv sync
  --install-only     仅同步依赖并安装全局 catchat 命令，不初始化 .env/bots.yaml/data
  --no-init          首次安装时跳过交互式 catchat init，沿用静默默认初始化
  --build-apk        部署完成后顺带调用 ./scripts/build_apk.sh 构建并验签 APK
  --start            部署完成后立即执行 catchat start
  -h, --help         显示本帮助

说明：
  首次运行（无 .env 或 bots.yaml）且处于交互终端时，自动进入 catchat init
  多语言部署向导；非交互环境或传入 --no-init 时保持原有静默初始化。
  唯一全局命令为 catchat。
  常用：catchat start | stop | restart | status | logs
  生命周期：catchat init | addbot | stopbot | startbot | delbot | revivebot | trash
  运维：catchat doctor | backup
  自更新：catchat update [--check] [--no-restart]

示例：
  ./deploy.sh
  ./deploy.sh --start
  ./deploy.sh --build-apk --start
  ./deploy.sh --install-only --skip-sync --bin-dir /tmp/bin
EOF
}

while [[ "$#" -gt 0 ]]; do
  case "$1" in
    --bin-dir)
      if [[ "$#" -lt 2 ]]; then
        echo "错误：--bin-dir 需要一个目录参数" >&2
        exit 1
      fi
      BIN_DIR="$2"
      shift 2
      ;;
    --bin-dir=*)
      BIN_DIR="${1#*=}"
      shift
      ;;
    --skip-sync)
      SKIP_SYNC=1
      shift
      ;;
    --install-only)
      INSTALL_ONLY=1
      shift
      ;;
    --no-init)
      NO_INIT=1
      shift
      ;;
    --build-apk)
      BUILD_APK=1
      shift
      ;;
    --start)
      START_GATEWAY=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "错误：未知参数 $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

if ! command -v uv >/dev/null 2>&1; then
  echo "错误：未找到 uv。请先安装 uv（https://docs.astral.sh/uv/）并确认其在 PATH 中。" >&2
  exit 1
fi

CATCHAT_ENTRY="$ROOT_DIR/.venv/bin/catchat"
if [[ "$SKIP_SYNC" -eq 0 ]]; then
  echo "[deploy] 同步 Python 依赖 (uv sync --extra dev)..."
  uv sync --extra dev
  if [[ ! -x "$CATCHAT_ENTRY" ]]; then
    echo "错误：uv sync 后未生成全局入口 ${CATCHAT_ENTRY}" >&2
    exit 1
  fi
else
  echo "[deploy] 已跳过 uv sync"
fi
if [[ ! -x "$CATCHAT_ENTRY" ]]; then
  echo "错误：未找到全局入口 ${CATCHAT_ENTRY}，请先执行 uv sync --extra dev" >&2
  exit 1
fi

PY="$ROOT_DIR/.venv/bin/python"
if [[ ! -x "$PY" ]]; then
  if command -v python3 >/dev/null 2>&1; then
    PY="$(command -v python3)"
  else
    echo "错误：未找到可用的 Python 解释器（.venv/bin/python 或 python3）。" >&2
    exit 1
  fi
fi

# ---------------------------------------------------------------------------
# 安装唯一全局 catchat 启动脚本；清理指向当前项目的旧别名脚本
# ---------------------------------------------------------------------------
mkdir -p "$BIN_DIR"
install_wrapper() {
  local name="$1"
  local entry="$2"
  local wrapper="$BIN_DIR/$name"
  {
    printf '%s\n' '#!/usr/bin/env bash'
    printf '%s\n' 'set -euo pipefail'
    printf '%s\n' 'unset PYTHONPATH'
    printf '%s\n' 'unset PYTHONHOME'
    printf 'export CATCHAT_HOME="%s"\n' "$ROOT_DIR"
    printf 'exec "%s" "$@"\n' "$entry"
  } > "$wrapper"
  chmod +x "$wrapper"
}
CATCHAT_WRAPPER="$BIN_DIR/catchat"
CLAWCHAT_WRAPPER="$BIN_DIR/clawchat"
install_wrapper catchat "$CATCHAT_ENTRY"
if [[ -f "$CLAWCHAT_WRAPPER" ]] && { grep -Fq "CLAWCHAT_HOME=\"$ROOT_DIR\"" "$CLAWCHAT_WRAPPER" || grep -Fq "CATCHAT_HOME=\"$ROOT_DIR\"" "$CLAWCHAT_WRAPPER"; }; then
  rm -f "$CLAWCHAT_WRAPPER"
  echo "[deploy] 已清理旧 clawchat 兼容别名脚本：${CLAWCHAT_WRAPPER}"
fi
echo "[deploy] 已安装全局命令：${CATCHAT_WRAPPER}"

IN_PATH=0
case ":$PATH:" in
  *":$BIN_DIR:"*)
    IN_PATH=1
    ;;
esac
if [[ "$IN_PATH" -eq 0 ]]; then
  echo ""
  echo "[提示] $BIN_DIR 不在当前 PATH 中。请将以下内容添加到 ~/.zshrc 或 ~/.bashrc："
  echo "  export PATH=\"$BIN_DIR:\$PATH\""
  echo "然后执行 source ~/.zshrc 或重新打开终端。"
  echo ""
fi

if [[ "$INSTALL_ONLY" -eq 1 ]]; then
  echo "[deploy] --install-only：已仅同步依赖并安装 catchat 命令，未初始化 .env / bots.yaml / data。"
  echo "完成。可在任意目录执行：catchat --help"
  exit 0
fi

# ---------------------------------------------------------------------------
# 首次交互部署：进入多语言 catchat init 向导
# ---------------------------------------------------------------------------
INITIALIZED_BY_WIZARD=0
if [[ "$NO_INIT" -eq 0 && -t 0 && ( ! -f "$ROOT_DIR/.env" || ! -f "$ROOT_DIR/bots.yaml" ) ]]; then
  echo "[deploy] 首次运行：进入多语言部署向导（catchat init）..."
  if "$CATCHAT_ENTRY" init; then
    INITIALIZED_BY_WIZARD=1
  else
    echo "[deploy] catchat init 未完成，退出部署。" >&2
    exit 1
  fi
fi

if [[ "$INITIALIZED_BY_WIZARD" -eq 0 ]]; then
# ---------------------------------------------------------------------------
# 初始化 .env 与 JWT 密钥
# ---------------------------------------------------------------------------
if [[ ! -f "$ROOT_DIR/.env" ]]; then
  cp "$ROOT_DIR/.env.example" "$ROOT_DIR/.env"
  chmod 600 "$ROOT_DIR/.env" 2>/dev/null || true
  echo "[deploy] 已从 .env.example 创建 .env"
fi

"$PY" - "$ROOT_DIR/.env" <<'PY'
import os
import secrets
import sys
from pathlib import Path

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
placeholder = "change-me-to-a-long-random-secret-at-least-32-chars"
lines = text.splitlines()
found = False
changed = False
for index, line in enumerate(lines):
    stripped = line.strip()
    if not stripped or stripped.startswith("#") or "=" not in stripped:
        continue
    key, value = stripped.split("=", 1)
    key = key.strip()
    if key not in {"CATCHAT_JWT_SECRET", "CLAWCHAT_JWT_SECRET"}:
        continue
    found = True
    normalized = value.strip().strip('"').strip("'")
    if not normalized or normalized == placeholder:
        lines[index] = f"{key}={secrets.token_urlsafe(36)}"
        changed = True
    break
if not found:
    lines.append(f"CATCHAT_JWT_SECRET={secrets.token_urlsafe(36)}")
    changed = True
if changed:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)
    print("[deploy] 已为 .env 自动生成强随机 CATCHAT_JWT_SECRET")
PY

if [[ ! -f "$ROOT_DIR/bots.yaml" ]]; then
  cp "$ROOT_DIR/bots.yaml.example" "$ROOT_DIR/bots.yaml"
  echo "[deploy] 已从 bots.yaml.example 创建 bots.yaml"
fi

# ---------------------------------------------------------------------------
# 幂等自动初始化 bots.yaml 中声明的默认 Bot
# ---------------------------------------------------------------------------
"$PY" - "$ROOT_DIR" <<'PY'
import json
import os
import re
import subprocess
import sys
from pathlib import Path

root = Path(sys.argv[1])
env_path = root / ".env"
bots_yaml = root / "bots.yaml"
env_text = env_path.read_text(encoding="utf-8")
env_lines = env_text.splitlines()


def parse_env(lines):
    data = {}
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        if stripped.startswith("export"):
            rest = stripped[len("export"):]
            if rest[:1].isspace():
                stripped = rest.lstrip()
            if "=" not in stripped:
                continue
        key, value = stripped.split("=", 1)
        key = key.strip()
        if not key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        data[key] = value
    return data


try:
    import yaml
except Exception as exc:  # noqa: BLE001
    print(f"[deploy] 跳过自动初始化 Bot：无法导入 yaml（{exc}）", file=sys.stderr)
    raise SystemExit(0)
config = yaml.safe_load(bots_yaml.read_text(encoding="utf-8")) or {}
bots = config.get("bots") or []
if not isinstance(bots, list) or not bots:
    print("[deploy] bots.yaml 中未声明 Bot，跳过自动初始化")
    raise SystemExit(0)


def run_admin(args):
    return subprocess.run(
        [sys.executable, "-m", "chat_server.admin_cli", *args],
        cwd=str(root),
        capture_output=True,
        text=True,
        check=False,
    )


list_result = run_admin(["list-bots"])
existing_accounts = set()
if list_result.returncode == 0 and list_result.stdout.strip():
    try:
        payload = json.loads(list_result.stdout)
        for item in payload.get("bots", []):
            if isinstance(item, dict) and item.get("accountId"):
                existing_accounts.add(str(item["accountId"]))
    except ValueError:
        print("[deploy] 警告：无法解析 admin_cli list-bots 输出，将尝试按需创建 Bot")

changed = False
for bot in bots:
    if not isinstance(bot, dict):
        continue
    bot_id = str(bot.get("id") or "").strip()
    account_id = str(bot.get("account_id") or bot_id).strip()
    display_name = str(bot.get("display_name") or bot_id or account_id).strip()
    bio = str(bot.get("bio") or "")
    if not bot_id or not account_id:
        continue
    token_expr = str(bot.get("bot_token") or "")
    match = re.search(r"\$\{(BOT_TOKEN_[A-Za-z0-9_]+)", token_expr)
    token_key = (
        match.group(1)
        if match
        else "BOT_TOKEN_" + re.sub(r"[^A-Za-z0-9]", "_", bot_id).upper()
    )
    current_values = parse_env(env_lines)
    current = current_values.get(token_key, "").strip()
    placeholders = {"", "replace-with-token-from-admin-cli"}
    if current not in placeholders:
        print(f"[deploy] Bot {bot_id} 的 {token_key} 已配置，跳过")
        continue
    if account_id in existing_accounts:
        print(
            f"[deploy] Bot {account_id} 已存在，跳过创建并保留现有 .env Token"
        )
        continue
    created = run_admin(
        [
            "create-bot",
            "--account-id",
            account_id,
            "--display-name",
            display_name,
            "--bio",
            bio,
        ]
    )
    if created.returncode != 0:
        detail = created.stderr.strip() or created.stdout.strip()
        print(
            f"[deploy] 自动创建 Bot {account_id} 失败：{detail}",
            file=sys.stderr,
        )
        raise SystemExit(1)
    try:
        payload = json.loads(created.stdout)
        token = str(payload.get("token") or "").strip()
    except ValueError:
        token = ""
    if not token:
        print(
            f"[deploy] 警告：创建 Bot {account_id} 未返回 Token",
            file=sys.stderr,
        )
        continue
    existing_accounts.add(account_id)
    replaced = False
    for index, line in enumerate(env_lines):
        stripped = line.strip()
        if stripped.startswith("#") or "=" not in stripped:
            continue
        key = stripped.split("=", 1)[0].strip()
        if key == token_key:
            env_lines[index] = f"{token_key}={token}"
            replaced = True
            break
    if not replaced:
        env_lines.append(f"{token_key}={token}")
    changed = True
    print(f"[deploy] 已自动创建 Bot {account_id} 并写入 .env ({token_key})")

if changed:
    tmp = env_path.with_name(env_path.name + ".tmp")
    tmp.write_text("\n".join(env_lines) + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, env_path)
PY

fi  # INITIALIZED_BY_WIZARD == 0 (legacy silent initialization)

if [[ "$BUILD_APK" -eq 1 ]]; then
  echo "[deploy] 构建并验签 Debug APK..."
  bash "$ROOT_DIR/scripts/build_apk.sh"
fi

if [[ "$START_GATEWAY" -eq 1 ]]; then
  echo "[deploy] 启动后台网关..."
  "$CATCHAT_WRAPPER" start
fi

# ---------------------------------------------------------------------------
# 部署摘要与待办提醒
# ---------------------------------------------------------------------------
echo ""
echo "=============================================================="
echo " CatChat v2 部署完成"
echo " 项目目录 : $ROOT_DIR"
echo " 全局命令 : ${CATCHAT_WRAPPER}"
echo " 环境配置 : $ROOT_DIR/.env"
echo " Bot 配置 : $ROOT_DIR/bots.yaml"
echo " 后台数据 : $ROOT_DIR/data（由 .env 的 CATCHAT_DATA_DIR 决定）"
echo "=============================================================="

"$PY" - "$ROOT_DIR/.env" <<'PY'
import sys
from pathlib import Path

values = {}
for line in Path(sys.argv[1]).read_text(encoding="utf-8").splitlines():
    stripped = line.strip()
    if not stripped or stripped.startswith("#") or "=" not in stripped:
        continue
    key, value = stripped.split("=", 1)
    value = value.strip().strip('"').strip("'")
    values[key.strip()] = value
if values.get("LLM_API_KEY", "").strip() in {"", "sk-your-api-key"}:
    print("[提醒] 请编辑 .env 配置真实的 LLM_API_KEY（当前仍为占位值）")
admin_password = (
    values.get("CATCHAT_ADMIN_PASSWORD", "").strip()
    or values.get("CLAWCHAT_ADMIN_PASSWORD", "").strip()
)
jwt_secret = (
    values.get("CATCHAT_JWT_SECRET", "").strip()
    or values.get("CLAWCHAT_JWT_SECRET", "").strip()
)
if admin_password in {
    "",
    "change-me-strong-password",
}:
    print("[提醒] 请编辑 .env 修改 CATCHAT_ADMIN_PASSWORD（当前仍为默认占位值）")
if jwt_secret in {
    "",
    "change-me-to-a-long-random-secret-at-least-32-chars",
}:
    print("[提醒] 请编辑 .env 设置强随机 CATCHAT_JWT_SECRET")
PY

cat <<EOF

常用命令：
  catchat                               唤醒终端版（默认选择 Bot，自动 Attach/Standalone）
  catchat start | stop | restart | status | logs
                                        后台启停/重启/状态/日志
  catchat update [--check] [--no-restart]
                                        无损自更新代码（保护 .env / bots.yaml / data / bots）
  catchat bots                          查看配置的 Bot 与运行态
  catchat init | addbot | stopbot | startbot | delbot | revivebot | trash
                                        多语言引导与 Bot 生命周期管理
  catchat doctor | backup               环境自检与一致性热备份
  uv run python -m chat_server.admin_cli create-user --username <name> --display-name <昵称> --password <密码>
                                        创建登录用户
EOF
