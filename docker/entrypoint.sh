#!/bin/sh
# douyin4u container entrypoint. Runs under tini (PID 1) as root, only to prepare what needs root, then drops to
# uid/gid 1000 with no capabilities and execs the session (docker/session.sh), which starts the display stack and
# runs the command (CMD: the service).
#
# Fails closed: a missing or short noVNC password, a missing MCP bearer token, or a profile locked by another host,
# stops the container here, before any browser can start.
set -eu

log() { echo "douyin4u-entrypoint: $*" >&2; }
die() { log "$*"; exit 1; }

USER_ID=1000
GROUP_ID=1000
home=/home/douyin4u
data_dir=${DOUYIN4U_DATA_DIR:-/data}
profile_dir=${DOUYIN4U_PROFILE_DIR:-/profile}
runtime_dir=${XDG_RUNTIME_DIR:-/run/user/$USER_ID}
private_dir=/run/douyin4u

if [ "$(id -u)" != "0" ]; then
  # Started with --user: nothing that needs root can be prepared, so neither can noVNC's password.
  log "not running as root (uid $(id -u)); skipping preparation"
  exec /usr/local/bin/douyin4u-session "$@"
fi

# Directories owned by the service user, mode 0700. Contents are never touched: the profile is a logged-in session.
# Only top-level ownership is corrected (a fresh named volume, or a tmpfs mounted as root).
for d in "$data_dir" "$profile_dir" "$home"; do
  install -d -m 0700 -o "$USER_ID" -g "$GROUP_ID" "$d"
  chown "$USER_ID:$GROUP_ID" "$d"
  chmod 0700 "$d"
done

# A fresh XDG runtime directory (pulseaudio's socket lives there) and a private one for this script's hand-offs.
install -d -m 0755 -o root -g root /run/user
for d in "$runtime_dir" "$private_dir"; do
  if [ -d "$d" ]; then find "$d" -mindepth 1 -delete; fi
  install -d -m 0700 -o "$USER_ID" -g "$GROUP_ID" "$d"
done

# Stale X server state from an earlier run of this container (docker restart keeps a writable filesystem).
rm -f /tmp/.X*-lock
install -d -m 1777 -o root -g root /tmp/.X11-unix
rm -f /tmp/.X11-unix/X*

# Chrome's profile lock. SingletonLock is a symlink to "<hostname>-<pid>". Nothing runs in this container yet, so a
# lock naming this hostname is left over from its last run; after a restart the pid may belong to some other
# process, and Chrome would then refuse the profile as "in use". A lock naming another host means another machine or
# container may have this profile open: two browsers on one profile corrupt it, so refuse to start.
lock="$profile_dir/SingletonLock"
if [ -L "$lock" ]; then
  holder=$(readlink "$lock")
  holder_host=${holder%-*}
  if [ "$holder_host" != "$(uname -n)" ]; then
    die "the profile in $profile_dir is locked by host '$holder_host', not this container ('$(uname -n)'). If no \
other browser uses it, remove $lock and the Singleton* files beside it, and keep the container hostname fixed."
  fi
  rm -f "$profile_dir/SingletonLock" "$profile_dir/SingletonSocket" "$profile_dir/SingletonCookie"
  log "removed this container's stale profile lock ($holder)"
fi

# noVNC's password: read from a secret file, never from the image or the environment (both show in docker inspect).
# x11vnc gets a private copy and deletes it once read.
if [ "${DOUYIN4U_VNC:-on}" = "on" ]; then
  src=${DOUYIN4U_VNC_PASSWORD_FILE:-/run/secrets/vnc_password}
  [ -f "$src" ] && [ -r "$src" ] || die "noVNC is on but its password file $src is missing or unreadable. Mount \
one (compose: DOUYIN4U_VNC_PASSWORD_FILE), or set DOUYIN4U_VNC=off to run without human access."
  password=$(head -n 1 "$src" | tr -d '\r')
  # VNC authentication uses the first 8 characters only (RFB DES challenge); fewer is a weak password.
  [ "${#password}" -ge 8 ] || die "the noVNC password in $src is shorter than 8 characters"
  if [ "${#password}" -gt 8 ]; then log "note: VNC authentication uses only the first 8 characters of the password"; fi
  ( umask 077; printf '%s\n' "$password" > "$private_dir/vnc-password" )
  chown "$USER_ID:$GROUP_ID" "$private_dir/vnc-password"
  unset password
elif [ "${DOUYIN4U_VNC}" != "off" ]; then
  die "DOUYIN4U_VNC must be 'on' or 'off', not '${DOUYIN4U_VNC}'"
fi

# The MCP bearer token, from a secret file for the same reason as the password: the environment and the image both show
# in docker inspect. The service reads it from DOUYIN4U_MCP_TOKEN only, so the session hands it to that one process
# (docker/session.sh) from a private copy, which it deletes once read. Nothing else in the container, and nothing in
# the image or the Compose file, ever holds it. The service itself refuses a token it cannot use (blank, non-ASCII).
token_src=${DOUYIN4U_MCP_TOKEN_FILE:-/run/secrets/mcp_token}
[ -f "$token_src" ] && [ -r "$token_src" ] || die "the MCP bearer token file $token_src is missing or unreadable. \
Mount one (compose: DOUYIN4U_MCP_TOKEN_FILE): the service never runs without authentication."
token=$(head -n 1 "$token_src" | tr -d '\r')
[ -n "$token" ] || die "the MCP bearer token file $token_src is empty"
( umask 077; printf '%s\n' "$token" > "$private_dir/mcp-token" )
chown "$USER_ID:$GROUP_ID" "$private_dir/mcp-token"
unset token

export HOME="$home" USER=douyin4u LOGNAME=douyin4u XDG_RUNTIME_DIR="$runtime_dir"
exec setpriv --reuid="$USER_ID" --regid="$GROUP_ID" --init-groups --inh-caps=-all \
  -- /usr/local/bin/douyin4u-session "$@"
