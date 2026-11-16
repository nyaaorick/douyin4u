#!/bin/sh
# Healthy while the X display's socket exists and, with noVNC on, noVNC's page answers on its port. The session
# exits (and the container with it) when any part of the stack dies; this catches one that hangs.
set -eu
display=${DISPLAY:-:99}
[ -S "/tmp/.X11-unix/X${display#:}" ] || { echo "no X display socket for $display"; exit 1; }
if [ "${DOUYIN4U_VNC:-on}" = "on" ]; then
  python3 -I -c 'import urllib.request; urllib.request.urlopen("http://127.0.0.1:6080/vnc.html", timeout=3).read(1)' \
    || { echo "noVNC does not answer on 6080"; exit 1; }
fi
