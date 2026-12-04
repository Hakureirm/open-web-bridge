#!/usr/bin/env bash
# One-command idempotent Linux x86_64/arm64 seat installer for Camoufox + Open Web Bridge.
#
# Example (drop-in replacement on default port 43917 with Xvfb virtual display):
#   bash install-seat-camoufox.sh \
#     --profile pw-desk-01 \
#     --port 43917 \
#     --proxy socks5://127.0.0.1:2080 \
#     --geoip \
#     --mirror https://gh-proxy.com/ \
#     --install-systemd
set -euo pipefail

PROFILE="default-seat"
PORT="43917"
PROXY=""
GEOIP="false"
HEADLESS="virtual"
LOCALE="en-US"
WINDOW="1440x900"
MIRROR="${OWB_GITHUB_MIRROR:-https://gh-proxy.com/}"
INSTALL_PROXY="${OWB_INSTALL_PROXY:-}"
INSTALL_ROOT="$HOME/.local/share/owb-camoufox-app"
DATA_DIR="$HOME/.owb-camoufox"
CONFIG_PATH="$HOME/.owb-camoufox/seat.json"
INSTALL_SYSTEMD="false"
SKIP_VERIFY="false"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --profile) PROFILE="$2"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    --proxy) PROXY="$2"; shift 2 ;;
    --geoip) GEOIP="true"; shift ;;
    --headless) HEADLESS="$2"; shift 2 ;;
    --locale) LOCALE="$2"; shift 2 ;;
    --window) WINDOW="$2"; shift 2 ;;
    --mirror) MIRROR="$2"; shift 2 ;;
    --install-proxy) INSTALL_PROXY="$2"; shift 2 ;;
    --install-root) INSTALL_ROOT="$2"; shift 2 ;;
    --data-dir) DATA_DIR="$2"; shift 2 ;;
    --config) CONFIG_PATH="$2"; shift 2 ;;
    --install-systemd) INSTALL_SYSTEMD="true"; shift ;;
    --skip-verify) SKIP_VERIFY="true"; shift ;;
    *) shift ;;
  esac
done

[[ -n "$PROXY" && "$GEOIP" == "false" ]] && GEOIP="true"

REPO_SOURCE="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
echo "==> [1/6] Staging Open Web Bridge (Camoufox Edition) into $INSTALL_ROOT..."
mkdir -p "$INSTALL_ROOT" "$DATA_DIR" "$(dirname "$CONFIG_PATH")"

if [[ "$(cd "$INSTALL_ROOT" && pwd)" != "$REPO_SOURCE" ]]; then
  for item in package.json package-lock.json owb-daemon owb-camoufox owb-extension owb-skills scripts deploy node_modules; do
    if [[ -e "$REPO_SOURCE/$item" ]]; then
      rm -rf "$INSTALL_ROOT/$item"
      cp -a "$REPO_SOURCE/$item" "$INSTALL_ROOT/$item"
    fi
  done
fi

echo "==> [2/6] Installing Linux Xvfb/GTK deps, Camoufox binary, fpgen & GeoIP..."
INSTALL_ARGS=()
[[ -n "$MIRROR" ]] && INSTALL_ARGS+=(--mirror "$MIRROR")
[[ -n "$INSTALL_PROXY" ]] && INSTALL_ARGS+=(--proxy "$INSTALL_PROXY")
bash "$INSTALL_ROOT/scripts/install-camoufox.sh" "${INSTALL_ARGS[@]}"

echo "==> [3/6] Installing local user CLI wrappers (~/.local/bin/owb & ~/.local/bin/owb-cfx)..."
mkdir -p "$HOME/.local/bin"
cat > "$HOME/.local/bin/owb" <<EOF
#!/usr/bin/env bash
exec node "$INSTALL_ROOT/owb-daemon/src/cli.js" "\$@"
EOF
cat > "$HOME/.local/bin/owb-cfx" <<EOF
#!/usr/bin/env bash
exec node "$INSTALL_ROOT/owb-daemon/src/cli.js" --cfx "\$@"
EOF
chmod +x "$HOME/.local/bin/owb" "$HOME/.local/bin/owb-cfx"
export PATH="$HOME/.local/bin:$PATH"

echo "==> [4/6] Writing declarative seat config to $CONFIG_PATH..."
node "$INSTALL_ROOT/owb-daemon/src/cli.js" camoufox init-config \
  --out "$CONFIG_PATH" \
  --force true \
  --profile "$PROFILE" \
  --port "$PORT" \
  --data-dir "$DATA_DIR" \
  --headless "$HEADLESS" \
  --locale "$LOCALE" \
  --window "$WINDOW" \
  --mirror "$MIRROR" \
  ${PROXY:+--proxy "$PROXY"} \
  --geoip "$GEOIP" \
  ${INSTALL_PROXY:+--install-proxy "$INSTALL_PROXY"} >/dev/null

echo "==> [5/6] Installing updated agent skill & optional systemd user service..."
node "$INSTALL_ROOT/owb-daemon/src/cli.js" skill install >/dev/null 2>&1 || true

if [[ "$INSTALL_SYSTEMD" == "true" ]]; then
  UNIT_DIR="$HOME/.config/systemd/user"
  mkdir -p "$UNIT_DIR"
  sed \
    -e "s|__OWB_BIN__|$HOME/.local/bin/owb|g" \
    -e "s|__SEAT_CONFIG__|$CONFIG_PATH|g" \
    -e "s|__HOME__|$HOME|g" \
    "$(dirname "${BASH_SOURCE[0]}")/owb-camoufox-seat.service" > "$UNIT_DIR/owb-camoufox-seat.service"
  systemctl --user daemon-reload || true
  systemctl --user enable --now owb-camoufox-seat.service || true
  echo "    Installed systemd user service: $UNIT_DIR/owb-camoufox-seat.service"
fi

if [[ "$SKIP_VERIFY" != "true" ]]; then
  echo "==> [6/6] Verifying stealth boot & health on port $PORT..."
  "$HOME/.local/bin/owb" camoufox ensure --config "$CONFIG_PATH"
  "$HOME/.local/bin/owb" camoufox health --config "$CONFIG_PATH" --verify-stealth true
  if [[ "$INSTALL_SYSTEMD" != "true" ]]; then
    "$HOME/.local/bin/owb" camoufox stop --config "$CONFIG_PATH" --stop-daemon true >/dev/null
  fi
fi

echo ""
echo "OK: Linux seat Camoufox + Open Web Bridge installed!"
echo "  Config:  $CONFIG_PATH"
echo "  Ensure:  owb camoufox ensure --config \"$CONFIG_PATH\""
echo "  Health:  owb camoufox health --config \"$CONFIG_PATH\" --verify-stealth true"
