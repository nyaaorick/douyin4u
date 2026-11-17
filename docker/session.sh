#!/bin/bash
# douyin4u session, uid 1000: the display stack, then the command (CMD: the service) as a child. When Xvfb, openbox,
# pulseaudio or the service exits the rest are stopped and the container exits, so `restart: unless-stopped` brings
# the whole stack back together; a browser on a dead display, or a display nobody can reach, is not left running.
# x11vnc and websockify only carry the display to a person at noVNC and never touch the page: one that exits is
# started again in place (keep_alive) and nothing else is stopped. Taking the container down for it restarted Chrome
# and loaded the chat page again, at Docker's restart backoff, for as long as the crash repeated (review 7, G-17).
#
#   Xvfb        screen 0 at $DOUYIN4U_SCREEN (1920x1080x24), no TCP listener
#   openbox     window manager; its bottom margin makes the work area 40 px shorter than the screen
#   pulseaudio  one null sink, so the page sees an audio output device
#   x11vnc      VNC on 127.0.0.1:5900 inside the container only, password from the entrypoint (DOUYIN4U_VNC=on)
#   websockify  noVNC's web client and WebSocket bridge on port 6080 (published to host loopback by Compose)
#   service     the command (the MCP service, on port 8080, also published to host loopback only), last: it starts
#               Chrome itself, on this display
set -euo pipefail

log() { echo "douyin4u-session: $*" >&2; }

display=${DISPLAY:-:99}
screen=${DOUYIN4U_SCREEN:-1920x1080x24}
socket=/tmp/.X11-unix/X${display#:}
novnc_port=6080
vnc_port=5900

[[ "$display" =~ ^:[0-9]+$ ]] || { log "DISPLAY must be :<n>, not '$display'"; exit 1; }
[[ "$screen" =~ ^[0-9]+x[0-9]+x24$ ]] || { log "DOUYIN4U_SCREEN must be <w>x<h>x24, not '$screen'"; exit 1; }
[ $# -gt 0 ] || { log "no command to run"; exit 1; }

pids=()
names=()
start() {
  local name=$1
  shift
  "$@" &
  pids+=("$!")
  names+=("$name")
  log "started $name (pid $!)"
}

# Stop in reverse order, each part gone before the next is told: the service (and the Chrome it owns) while the
# display still exists. The service asks Chrome to close first (10 s, then a kill) and Chrome flushes its profile
# through the X display, so an Xvfb stopped in the same instant leaves the profile as after a crash (the last
# cookie writes lost, Chrome's restore bubble on the next start). Compose allows 30 s in all (stop_grace_period):
# the service's own stop takes about 15 s at most, and the display parts leave at once.
service_stop_s=20
part_stop_s=2

# Wait up to $2 seconds for process $1 to be gone, then kill it: one that will not stop must not hold the rest.
await_exit() {
  local pid=$1 limit=$(($2 * 10)) waited=0
  while kill -0 "$pid" 2>/dev/null; do
    if [ "$waited" -ge "$limit" ]; then kill -KILL "$pid" 2>/dev/null || true; break; fi
    sleep 0.1
    waited=$((waited + 1))
  done
}

stop_all() {
  local i grace
  for ((i = ${#pids[@]} - 1; i >= 0; i--)); do
    kill -TERM "${pids[$i]}" 2>/dev/null || continue
    grace=$part_stop_s
    [ "$i" -eq $((${#pids[@]} - 1)) ] && grace=$service_stop_s  # the last one started is the service
    await_exit "${pids[$i]}" "$grace"
  done
  wait || true
}
trap 'log "stopping"; stop_all; exit 0' TERM INT

# keep_alive NAME COMMAND...: run COMMAND, and again each time it exits. A part that dies again within keep_stable_s of
# its start waits twice as long as the time before (keep_pause_s, doubling to keep_pause_max_s); one that ran for
# longer starts the pauses over. It is the one process the session tracks for the part, so the TERM of stop_all ends
# the loop and the command with it, in the middle of a pause too (the pause is waited on, not slept through).
keep_pause_s=1
keep_pause_max_s=30
keep_stable_s=30
keep_alive() {
  local name=$1 pause=$keep_pause_s began lived status job=
  shift
  trap '[ -z "$job" ] || kill -TERM "$job" 2>/dev/null || true; exit 0' TERM INT
  while :; do
    began=$SECONDS
    "$@" &
    job=$!
    status=0
    wait "$job" || status=$?
    lived=$((SECONDS - began))
    if [ "$lived" -ge "$keep_stable_s" ]; then pause=$keep_pause_s; fi
    log "$name exited with status $status after ${lived}s; starting it again in ${pause}s, nothing else is stopped"
    sleep "$pause" &
    job=$!
    wait "$job" || true
    pause=$((pause * 2))
    if [ "$pause" -gt "$keep_pause_max_s" ]; then pause=$keep_pause_max_s; fi
  done
}
start_kept() { local name=$1; shift; start "$name" keep_alive "$name" "$@"; }

# Wait up to 10 s for a socket to appear, or stop everything: a later part must not start against a missing one.
await_socket() {
  local path=$1 what=$2
  for _ in $(seq 100); do [ -S "$path" ] && return 0; sleep 0.1; done
  log "$what did not open $path within 10 s"
  stop_all
  exit 1
}

start Xvfb Xvfb "$display" -screen 0 "$screen" -nolisten tcp -dpi 96
await_socket "$socket" Xvfb

start openbox openbox --config-file /etc/douyin4u/openbox-rc.xml

# No realtime scheduling (it asks rtkit on a system bus that does not exist here), no default.pa: one null sink and
# the local socket Chrome connects to. Chrome looks for it when it starts, so the service waits for it.
start pulseaudio pulseaudio --daemonize=no --use-pid-file=no --exit-idle-time=-1 --log-target=stderr \
  --realtime=no --high-priority=no -n --load=module-native-protocol-unix --load=module-null-sink
await_socket "${XDG_RUNTIME_DIR:?}/pulse/native" pulseaudio

if [ "${DOUYIN4U_VNC:-on}" = "on" ]; then
  # -localhost: the raw VNC port is reachable from inside the container only; websockify is the way in.
  # x11vnc deletes its password file once it has read it (rm:), so a start again needs the file again: the password is
  # read here, before the first start, and held by the one subshell that keeps x11vnc alive (this shell lets go of it
  # at once), which writes the file back, private to this uid, for each start. It is in no environment and no argument.
  vnc_password_file=/run/douyin4u/vnc-password
  vnc_password=$(head -n 1 "$vnc_password_file")
  run_x11vnc() {
    (umask 077; printf '%s\n' "$vnc_password" > "$vnc_password_file")
    exec x11vnc -display "$display" -localhost -rfbport "$vnc_port" -forever -shared -xkb -quiet \
      -passwdfile "rm:$vnc_password_file"
  }
  start_kept x11vnc run_x11vnc
  unset vnc_password
  # 0.0.0.0 inside the container's own network namespace: Docker forwards the published port to the container's
  # interface, not to its loopback. Compose publishes it on the host's 127.0.0.1 only (an SSH tunnel's end).
  # What that leaves open (review 7, G-19): every other container on the Compose network reaches this port too
  # (cloudflared under the tunnel override, the fake page's sidecar), because binding to the interface would not
  # tell a published-port forward from a peer, and there is no firewall here to tell them apart (no NET_ADMIN).
  # What stands between them and the browser is the VNC password (8 characters, entrypoint.sh). So a route set on
  # the Cloudflare side must point at port 8080 and nothing else (compose.tunnel.yaml).
  start_kept websockify websockify --web /usr/share/novnc "0.0.0.0:$novnc_port" "127.0.0.1:$vnc_port"
else
  log "noVNC is off (DOUYIN4U_VNC=off): nobody can see or touch this display"
fi

# The service alone gets the MCP bearer token, which the entrypoint left in a private file: read once, deleted at
# once, exported inside this subshell only. The display stack above never saw it.
# What that does not do (review 7, G-14): the environment a process was started with stays readable in
# /proc/<pid>/environ whatever the process unsets later (proc(5)), by every process of the same uid, and Chrome, the
# service's child, is one, as are x11vnc, websockify and an operator's `docker exec --user 1000 ps eww`. So the token
# is kept from the display stack's own environment and from Chrome's (the service filters it out), not from a
# process that is already running as uid 1000 and looks. Closing that means the service reading the token from the
# private file itself (the contract's Configuration, DOUYIN4U_MCP_TOKEN_FILE, would then have a second reader). And
# the mounted secret file keeps its host owner and mode: keep it 0600 and not owned by uid 1000, or the processes
# above read /run/secrets/mcp_token directly.
run_service() {
  local token_file=/run/douyin4u/mcp-token
  if [ -f "$token_file" ]; then
    DOUYIN4U_MCP_TOKEN=$(head -n 1 "$token_file")
    export DOUYIN4U_MCP_TOKEN
    rm -f "$token_file"
  fi
  exec "$@"
}
start service run_service "$@"

set +e
wait -n -p exited_pid
status=$?
set -e
for i in "${!pids[@]}"; do
  if [ "${pids[$i]}" = "${exited_pid:-}" ]; then log "${names[$i]} exited with status $status; stopping the rest"; fi
done
stop_all
# A component that exits 0 still leaves the stack incomplete: report failure so the container is restarted.
if [ "$status" -eq 0 ]; then exit 1; fi
exit "$status"
