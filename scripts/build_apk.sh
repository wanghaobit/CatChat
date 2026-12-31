#!/usr/bin/env bash
# CatChat v2 本机原生构建：JDK 21 + Android SDK，运行单测、打包 APK 并验签
# 用法：
#   ./scripts/build_apk.sh                          本地 Debug（默认地址自动读取 .env 公网地址）
#   ./scripts/build_apk.sh --offline                透传 Gradle 参数（如 --offline / -Pcatchat.appIdSuffix=.mac）
#   ./scripts/build_apk.sh --generic                纯净通用包：跳过 .env，强制默认服务器地址留空
#   ./scripts/build_apk.sh --generic --release      纯净通用 Release 包（需配置签名环境变量）
set -euo pipefail
shopt -s nullglob

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$ROOT_DIR"

# ---------------------------------------------------------------------------
# 0. 解析脚本参数（--generic / --release 由脚本消费，其余透传给 Gradle）
# ---------------------------------------------------------------------------
GENERIC_BUILD=0
RELEASE_BUILD=0
GRADLE_USER_ARGS=()
for arg in "$@"; do
  case "$arg" in
    --generic)
      GENERIC_BUILD=1
      ;;
    --release)
      RELEASE_BUILD=1
      ;;
    *)
      GRADLE_USER_ARGS+=("$arg")
      ;;
  esac
done

# ---------------------------------------------------------------------------
# 1. 自动探测 JDK 21
# ---------------------------------------------------------------------------
is_java_21() {
  local home="${1:-}"
  [[ -n "$home" && -x "$home/bin/java" ]] || return 1
  local version
  version="$("$home/bin/java" -version 2>&1 | awk -F'"' '/version/ {print $2; exit}')"
  [[ "$version" == "21" || "$version" == 21.* ]]
}

DETECTED_JAVA_HOME=""
if is_java_21 "${JAVA_HOME:-}"; then
  DETECTED_JAVA_HOME="$JAVA_HOME"
else
  for candidate in \
    "$HOME"/Library/Java/JavaVirtualMachines/jdk-21*/Contents/Home \
    /Library/Java/JavaVirtualMachines/*21*/Contents/Home; do
    if is_java_21 "$candidate"; then
      DETECTED_JAVA_HOME="$candidate"
      break
    fi
  done
  if [[ -z "$DETECTED_JAVA_HOME" && -x /usr/libexec/java_home ]]; then
    candidate="$(/usr/libexec/java_home -v 21 2>/dev/null || true)"
    if is_java_21 "$candidate"; then
      DETECTED_JAVA_HOME="$candidate"
    fi
  fi
fi

if [[ -z "$DETECTED_JAVA_HOME" ]]; then
  echo "错误：未找到 JDK 21。请先安装 JDK 21（例如：brew install openjdk@21），" >&2
  echo "或设置 JAVA_HOME 指向 JDK 21 后重试。" >&2
  exit 1
fi

export JAVA_HOME="$DETECTED_JAVA_HOME"
export PATH="$JAVA_HOME/bin:$PATH"
echo "[build_apk] JAVA_HOME=$JAVA_HOME"

# ---------------------------------------------------------------------------
# 2. 自动探测 Android SDK
# ---------------------------------------------------------------------------
SDK_DIR=""
if [[ -n "${ANDROID_HOME:-}" && -d "${ANDROID_HOME}" ]]; then
  SDK_DIR="$ANDROID_HOME"
elif [[ -n "${ANDROID_SDK_ROOT:-}" && -d "${ANDROID_SDK_ROOT}" ]]; then
  SDK_DIR="$ANDROID_SDK_ROOT"
fi

if [[ -z "$SDK_DIR" && -f "$ROOT_DIR/android_app/local.properties" ]]; then
  sdk_line="$(grep -E '^sdk\.dir=' "$ROOT_DIR/android_app/local.properties" | head -n 1 | cut -d= -f2- || true)"
  sdk_line="${sdk_line//\\:/:}"
  sdk_line="${sdk_line%$'\r'}"
  sdk_line="$(printf '%s' "$sdk_line" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')"
  if [[ -n "$sdk_line" ]]; then
    if [[ "$sdk_line" == "~"* ]]; then
      sdk_line="$HOME${sdk_line#\~}"
    fi
    if [[ -d "$sdk_line" ]]; then
      SDK_DIR="$sdk_line"
    fi
  fi
fi

if [[ -z "$SDK_DIR" ]]; then
  for candidate in "/Applications/renpy-8.5.0-sdk/rapt/Sdk" "$HOME/Library/Android/sdk"; do
    if [[ -d "$candidate" ]]; then
      SDK_DIR="$candidate"
      break
    fi
  done
fi

if [[ -z "$SDK_DIR" ]]; then
  echo "错误：未找到 Android SDK。请设置 ANDROID_HOME 或在 android_app/local.properties 中配置 sdk.dir。" >&2
  exit 1
fi

export ANDROID_HOME="$SDK_DIR"
export ANDROID_SDK_ROOT="$SDK_DIR"
echo "[build_apk] ANDROID_HOME=$ANDROID_HOME"

# ---------------------------------------------------------------------------
# 3. 读取默认服务器地址（仅本地便捷模式）并构建 APK
# ---------------------------------------------------------------------------
DEFAULT_SERVER_URL=""
GRADLE_EXTRA_ARGS=()
if [[ "$GENERIC_BUILD" -eq 1 ]]; then
  # 纯净通用模式：完全不读取 .env / 公网地址环境变量，强制默认地址为空，
  # 并清除透传参数中可能覆盖默认地址的 -P 属性。
  FILTERED_USER_ARGS=()
  for arg in "${GRADLE_USER_ARGS[@]+"${GRADLE_USER_ARGS[@]}"}"; do
    case "$arg" in
      -Pcatchat.defaultServerUrl=*|-Pclawchat.defaultServerUrl=*)
        ;;
      *)
        FILTERED_USER_ARGS+=("$arg")
        ;;
    esac
  done
  GRADLE_USER_ARGS=("${FILTERED_USER_ARGS[@]+"${FILTERED_USER_ARGS[@]}"}")
  GRADLE_EXTRA_ARGS+=("-Pcatchat.defaultServerUrl=")
  echo "[build_apk] 纯净通用模式：默认服务器地址留空（已跳过 .env 读取）"
else
  DEFAULT_SERVER_URL="${CATCHAT_PUBLIC_URL:-${CLAWCHAT_PUBLIC_URL:-}}"
  if [[ -z "$DEFAULT_SERVER_URL" && -f "$ROOT_DIR/.env" ]]; then
    env_public_url="$(grep -E '^[[:space:]]*(export[[:space:]]+)?CATCHAT_PUBLIC_URL=' "$ROOT_DIR/.env" | tail -n 1 | cut -d= -f2- | tr -d '\r' || true)"
    if [[ -z "$env_public_url" ]]; then
      env_public_url="$(grep -E '^[[:space:]]*(export[[:space:]]+)?CLAWCHAT_PUBLIC_URL=' "$ROOT_DIR/.env" | tail -n 1 | cut -d= -f2- | tr -d '\r' || true)"
    fi
    env_public_url="$(printf '%s' "$env_public_url" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//")"
    if [[ -n "$env_public_url" ]]; then
      DEFAULT_SERVER_URL="$env_public_url"
    else
      env_ngrok_domain="$(grep -E '^[[:space:]]*(export[[:space:]]+)?CATCHAT_NGROK_DOMAIN=' "$ROOT_DIR/.env" | tail -n 1 | cut -d= -f2- | tr -d '\r' || true)"
      if [[ -z "$env_ngrok_domain" ]]; then
        env_ngrok_domain="$(grep -E '^[[:space:]]*(export[[:space:]]+)?CLAWCHAT_NGROK_DOMAIN=' "$ROOT_DIR/.env" | tail -n 1 | cut -d= -f2- | tr -d '\r' || true)"
      fi
      env_ngrok_domain="$(printf '%s' "$env_ngrok_domain" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//")"
      if [[ -n "$env_ngrok_domain" ]]; then
        if [[ "$env_ngrok_domain" == http://* || "$env_ngrok_domain" == https://* ]]; then
          DEFAULT_SERVER_URL="$env_ngrok_domain"
        else
          DEFAULT_SERVER_URL="https://$env_ngrok_domain"
        fi
      fi
    fi
  fi

  if [[ -n "$DEFAULT_SERVER_URL" ]]; then
    echo "[build_apk] 预置默认服务器地址：$DEFAULT_SERVER_URL"
    GRADLE_EXTRA_ARGS+=("-Pcatchat.defaultServerUrl=$DEFAULT_SERVER_URL")
  fi
fi

GRADLE_TASKS=("testDebugUnitTest" "assembleDebug")
if [[ "$RELEASE_BUILD" -eq 1 ]]; then
  GRADLE_TASKS=("testDebugUnitTest" "assembleRelease")
fi

echo "[build_apk] 运行 ./gradlew ${GRADLE_TASKS[*]} --console=plain ${GRADLE_EXTRA_ARGS[*]+${GRADLE_EXTRA_ARGS[*]}} ${GRADLE_USER_ARGS[*]+${GRADLE_USER_ARGS[*]}}"
(
  cd "$ROOT_DIR/android_app"
  ./gradlew "${GRADLE_TASKS[@]}" --console=plain \
    "${GRADLE_EXTRA_ARGS[@]+"${GRADLE_EXTRA_ARGS[@]}"}" \
    "${GRADLE_USER_ARGS[@]+"${GRADLE_USER_ARGS[@]}"}"
)

if [[ "$RELEASE_BUILD" -eq 1 ]]; then
  APK_PATH="$ROOT_DIR/android_app/app/build/outputs/apk/release/app-release.apk"
else
  APK_PATH="$ROOT_DIR/android_app/app/build/outputs/apk/debug/app-debug.apk"
fi
if [[ ! -f "$APK_PATH" ]]; then
  echo "错误：构建完成但未找到 APK：$APK_PATH" >&2
  exit 1
fi

# ---------------------------------------------------------------------------
# 4. 查找最新版 apksigner 并验签
# ---------------------------------------------------------------------------
BUILD_TOOLS_ROOT="$ANDROID_HOME/build-tools"
if [[ ! -d "$BUILD_TOOLS_ROOT" ]]; then
  echo "错误：未找到 build-tools 目录：$BUILD_TOOLS_ROOT" >&2
  exit 1
fi

LATEST_BUILD_TOOLS="$(ls -1 "$BUILD_TOOLS_ROOT" | sort -t. -k1,1n -k2,2n -k3,3n | tail -n 1)"
APKSIGNER="$BUILD_TOOLS_ROOT/$LATEST_BUILD_TOOLS/apksigner"
if [[ ! -f "$APKSIGNER" ]]; then
  APKSIGNER="$(find "$BUILD_TOOLS_ROOT" -maxdepth 2 -name apksigner -type f | sort | tail -n 1 || true)"
fi
if [[ -z "$APKSIGNER" || ! -f "$APKSIGNER" ]]; then
  echo "错误：未找到 apksigner，请确认 Android SDK build-tools 安装完整。" >&2
  exit 1
fi
if [[ ! -x "$APKSIGNER" ]]; then
  chmod +x "$APKSIGNER" 2>/dev/null || true
fi

echo "[build_apk] 使用 apksigner 验证 APK 签名：$APKSIGNER"
if [[ -x "$APKSIGNER" ]]; then
  "$APKSIGNER" verify --verbose "$APK_PATH"
else
  bash "$APKSIGNER" verify --verbose "$APK_PATH"
fi

# ---------------------------------------------------------------------------
# 5. 输出产物信息
# ---------------------------------------------------------------------------
APK_SIZE_BYTES="$(wc -c < "$APK_PATH" | tr -d ' ')"
APK_SIZE_HUMAN="$(du -h "$APK_PATH" | cut -f1 | tr -d ' ')"
if command -v shasum >/dev/null 2>&1; then
  APK_SHA256="$(shasum -a 256 "$APK_PATH" | awk '{print $1}')"
else
  APK_SHA256="$(sha256sum "$APK_PATH" | awk '{print $1}')"
fi

echo ""
echo "[build_apk] 构建与验签完成"
if [[ "$GENERIC_BUILD" -eq 1 ]]; then
  echo "构建模式     : 纯净通用包（默认服务器地址留空）"
else
  echo "构建模式     : 本地便捷包"
fi
if [[ "$RELEASE_BUILD" -eq 1 ]]; then
  echo "构建类型     : Release"
else
  echo "构建类型     : Debug"
fi
echo "APK 绝对路径 : $APK_PATH"
echo "文件大小     : ${APK_SIZE_BYTES} 字节 (${APK_SIZE_HUMAN})"
echo "SHA-256      : ${APK_SHA256}"
