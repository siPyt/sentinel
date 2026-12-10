#!/usr/bin/env bash
# install-wifi.sh - install the standalone Sentinel Wi-Fi page and 30 s monitor on the Pi.
#
# Works either from a repo checkout (`sudo bash scripts/install-wifi.sh`) or from a flat
# staged directory (`sudo bash ~/sentinel-wifi-bundle/install-wifi.sh`).
#
# Safe to re-run. Does NOT touch sentinel.service, config.yaml, eth0, eth1, or door logs.
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "Please run with sudo:  sudo bash $0" >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
TARGET_USER="${SENTINEL_DESKTOP_USER:-${SUDO_USER:-admin}}"
SERVICE_USER="sentinel-wifi"

say() { echo "[install-wifi] $*"; }

find_src() {
  local rel="$1"
  local name
  name="$(basename "$rel")"
  if [ -f "$SCRIPT_DIR/$name" ]; then
    echo "$SCRIPT_DIR/$name"
  elif [ -f "$REPO_ROOT/$rel" ]; then
    echo "$REPO_ROOT/$rel"
  else
    echo "Missing required file: $rel" >&2
    exit 1
  fi
}

install_unix() {
  local src="$1" dst="$2" mode="$3" owner="${4:-root}" group="${5:-root}"
  local tmp
  tmp="$(mktemp)"
  tr -d '\r' < "$src" > "$tmp"
  install -d -m 0755 "$(dirname "$dst")"
  install -m "$mode" -o "$owner" -g "$group" "$tmp" "$dst"
  rm -f "$tmp"
}

HELPER_SRC="$(find_src scripts/sentinel-wifi)"
PY_SRC="$(find_src scripts/sentinel_wifi.py)"
UI_SRC="$(find_src scripts/sentinel-wifi-ui.sh)"
DESKTOP_SRC="$(find_src scripts/sentinel-wifi.desktop)"
UNIT_SRC="$(find_src systemd/sentinel-wifi.service)"

say "syntax check"
python3 -m py_compile "$PY_SRC"

if ! id -u "$SERVICE_USER" >/dev/null 2>&1; then
  say "creating system user $SERVICE_USER"
  useradd --system --no-create-home --shell /usr/sbin/nologin "$SERVICE_USER"
fi

say "installing /usr/local/sbin/sentinel-wifi + narrow sudoers rule"
install_unix "$HELPER_SRC" /usr/local/sbin/sentinel-wifi 0755 root root
cat > /etc/sudoers.d/sentinel-wifi <<'EOF'
sentinel-wifi ALL=(root) NOPASSWD: /usr/local/sbin/sentinel-wifi
EOF
chmod 0440 /etc/sudoers.d/sentinel-wifi
visudo -cf /etc/sudoers.d/sentinel-wifi >/dev/null

say "installing /opt/sentinel/sentinel_wifi.py + CLI shortcut"
install_unix "$PY_SRC" /opt/sentinel/sentinel_wifi.py 0755 root root
install_unix "$UI_SRC" /opt/sentinel/sentinel-wifi-ui.sh 0755 root root
cat > /usr/local/bin/sentinel-wifi-status <<'EOF'
#!/bin/sh
exec /usr/bin/python3 /opt/sentinel/sentinel_wifi.py status "$@"
EOF
chmod 0755 /usr/local/bin/sentinel-wifi-status

if HOME_DIR="$(getent passwd "$TARGET_USER" | cut -d: -f6)" && [ -d "$HOME_DIR/Desktop" ]; then
  say "installing Desktop icon for $TARGET_USER"
  TARGET_GROUP="$(id -gn "$TARGET_USER")"
  install_unix "$DESKTOP_SRC" "$HOME_DIR/Desktop/Sentinel Wi-Fi.desktop" 0755 "$TARGET_USER" "$TARGET_GROUP"
fi

say "installing + starting sentinel-wifi.service"
install_unix "$UNIT_SRC" /etc/systemd/system/sentinel-wifi.service 0644 root root
systemctl daemon-reload
systemctl enable sentinel-wifi.service >/dev/null 2>&1
systemctl restart sentinel-wifi.service

say "waiting for http://127.0.0.1:8082/api/wifi"
ok=0
for _ in $(seq 1 20); do
  if curl -fsS --noproxy '*' --max-time 2 http://127.0.0.1:8082/api/wifi >/dev/null 2>&1; then
    ok=1
    break
  fi
  sleep 0.5
done

if [ "$ok" -ne 1 ]; then
  systemctl --no-pager --lines=20 status sentinel-wifi.service || true
  echo "[install-wifi] sentinel-wifi.service did not answer on 127.0.0.1:8082" >&2
  exit 1
fi

/usr/local/bin/sentinel-wifi-status || true
say "done (open 'Sentinel Wi-Fi' on the Pi desktop, or ssh -L 8082:127.0.0.1:8082 sentinel)"
