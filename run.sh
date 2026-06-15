#!/usr/bin/env bash
set -euo pipefail

DISPLAY_NUM=:99
VNC_PORT=5900
WEB_PORT=6080

echo "[generac-refresher] starting virtual display + noVNC ..."

# Virtual display so Chromium runs headful and is visible over VNC.
Xvfb "${DISPLAY_NUM}" -screen 0 1280x900x24 -nolisten tcp &
export DISPLAY="${DISPLAY_NUM}"

# Give Xvfb a moment to come up before anything draws to it.
for _ in $(seq 1 30); do
  if xdpyinfo -display "${DISPLAY_NUM}" >/dev/null 2>&1; then break; fi
  sleep 0.2
done

fluxbox >/dev/null 2>&1 &

# Expose the display over VNC (localhost only; noVNC bridges it to the web).
x11vnc -display "${DISPLAY_NUM}" -forever -shared -nopw -rfbport "${VNC_PORT}" \
       -localhost -quiet -bg

# noVNC web UI. autoconnect so opening the page just shows the browser.
websockify --web=/usr/share/novnc "${WEB_PORT}" "localhost:${VNC_PORT}" >/dev/null 2>&1 &

echo "[generac-refresher] noVNC up on :${WEB_PORT} (open /vnc.html). launching refresher ..."

exec python3 /refresher.py
