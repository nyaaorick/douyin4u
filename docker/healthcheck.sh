#!/bin/sh
# Healthy while the X display's socket exists, with noVNC on its page answers on its port, and the MCP service
# answers /healthz (liveness only: no token, no Chrome; the page's own state is douyin_account_status's). The session
# exits (and the container with it) when Xvfb, openbox, pulseaudio or the service dies, and starts x11vnc and websockify
# again in place when they do; this catches one that hangs.
# DOUYIN4U_HEALTH_SERVICE=off is for a container whose command replaces the service (tests/container's idle stack).
set -eu
display=${DISPLAY:-:99}
[ -S "/tmp/.X11-unix/X${display#:}" ] || { echo "no X display socket for $display"; exit 1; }
if [ "${DOUYIN4U_VNC:-on}" = "on" ]; then
  python3 -I -c 'import urllib.request; urllib.request.urlopen("http://127.0.0.1:6080/vnc.html", timeout=3).read(1)' \
    || { echo "noVNC does not answer on 6080"; exit 1; }
fi
if [ "${DOUYIN4U_HEALTH_SERVICE:-on}" = "on" ]; then
  python3 -I -c 'import os, urllib.request; urllib.request.urlopen("http://127.0.0.1:%s/healthz" % os.environ.get("DOUYIN4U_PORT", "8080"), timeout=3).read(1)' \
    || { echo "the service does not answer /healthz on ${DOUYIN4U_PORT:-8080}"; exit 1; }
fi
