#!/usr/bin/env bash
# Cross-platform installer for Open Web Bridge + Camoufox (macOS arm64/x86_64 & Linux x86_64/arm64)
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MIRROR="${OWB_GITHUB_MIRROR:-}"
PROXY="${OWB_INSTALL_PROXY:-}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --mirror)
      MIRROR="$2"
      shift 2
      ;;
    --proxy)
      PROXY="$2"
      shift 2
      ;;
    *)
      shift
      ;;
  esac
done

if [[ -n "$PROXY" ]]; then
  export HTTP_PROXY="$PROXY"
  export HTTPS_PROXY="$PROXY"
  export ALL_PROXY="$PROXY"
fi

echo "==> [1/4] Checking Linux shared libraries (if on Linux)..."
if [[ "$(uname -s)" == "Linux" ]]; then
  APT_PREFIX=""
  if command -v apt-get >/dev/null 2>&1; then
    if [[ "${EUID:-$(id -u)}" -eq 0 ]]; then
      APT_PREFIX=""
    elif command -v sudo >/dev/null 2>&1 && sudo -n true 2>/dev/null; then
      APT_PREFIX="sudo"
    fi
    if [[ -n "$APT_PREFIX" || "${EUID:-$(id -u)}" -eq 0 ]]; then
      $APT_PREFIX apt-get update -qq
      $APT_PREFIX apt-get install -y -qq xvfb libdbus-glib-1-2 libx11-xcb1 libxtst6 libxcomposite1 libxdamage1 libxrandr2 libgbm1 libpango-1.0-0 libcairo2 libnss3 libnspr4 >/dev/null || true
      $APT_PREFIX apt-get install -y -qq libgtk-3-0t64 >/dev/null 2>&1 || $APT_PREFIX apt-get install -y -qq libgtk-3-0 >/dev/null 2>&1 || true
      $APT_PREFIX apt-get install -y -qq libasound2t64 >/dev/null 2>&1 || $APT_PREFIX apt-get install -y -qq libasound2 >/dev/null 2>&1 || true
    fi
  fi
fi

if ! command -v node >/dev/null 2>&1; then
  echo "Error: Node.js >= 18 is required (not found in PATH)." >&2
  exit 1
fi

echo "==> [2/4] Ensuring uv is available..."
if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
fi

echo "==> [3/4] Installing camoufox[geoip] + websockets (Python 3.12 isolated tool env)..."
uv tool install --force --python 3.12 "camoufox[geoip]" --with websockets

CAMOU_PY="$HOME/.local/share/uv/tools/camoufox/bin/python"
if [[ ! -x "$CAMOU_PY" ]]; then
  echo "Error: expected Camoufox Python at $CAMOU_PY" >&2
  exit 1
fi

echo "==> [4/4] Fetching Camoufox anti-detect browser bundle, fpgen model & GeoIP DB..."
INSTALLER_ARGS=()
[[ -n "$MIRROR" ]] && INSTALLER_ARGS+=(--mirror "$MIRROR")
[[ -n "$PROXY" ]] && INSTALLER_ARGS+=(--proxy "$PROXY")
"$CAMOU_PY" "$REPO_ROOT/owb-camoufox/installer.py" "${INSTALLER_ARGS[@]}"

echo "==> Installing Node dependencies & linking owb / owb-cfx..."
cd "$REPO_ROOT"
npm install --no-audit --no-fund

echo ""
echo "✓ Open Web Bridge (Camoufox Edition) is ready!"
echo "  Start Camoufox:  ./owb-daemon/src/cli.js camoufox start --profile default"
echo "  Drive browser:   ./owb-daemon/src/cli.js --cfx open https://example.com"
