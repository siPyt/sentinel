#!/bin/bash
# Sentinel Wi-Fi launcher (desktop icon "Sentinel Wi-Fi").
#
# Opens the Sentinel Wi-Fi control page (http://127.0.0.1:8082/) in a dedicated
# Chromium app window on the Pi's screen / VNC desktop.

URL="http://127.0.0.1:8082/"

if ! curl -fsS --noproxy '*' --max-time 2 "${URL}api/wifi" >/dev/null 2>&1; then
  msg="Sentinel Wi-Fi service is not running (expected $URL). Start it with: sudo systemctl start sentinel-wifi"
  echo "$msg" >&2
  command -v zenity >/dev/null 2>&1 && zenity --error --title="Sentinel Wi-Fi" --text="$msg" 2>/dev/null || true
  exit 1
fi

exec chromium --app="$URL" --start-maximized --user-data-dir="$HOME/.config/sentinel-wifi" \
  --no-first-run --ozone-platform=wayland >/dev/null 2>&1
