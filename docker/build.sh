#!/usr/bin/env bash
# Builds the douyin4u image from docker/lock.env: the one way to build docker/Dockerfile, so every build gets the
# same base image and the same Chrome bytes. compose.yaml has no `build:` section for the same reason.
#
# Usage: docker/build.sh [--platform linux/amd64|linux/arm64] [--tag T]... [--chrome-from URL] [--dry-run]
#                        [-- extra buildx args]
#   --platform     default linux/amd64, the production platform (owner, 2026-11-16). linux/arm64 is for native
#                  development on an arm64 host only; its fingerprint is not the production one.
#   --tag          default douyin4u:dev (repeatable)
#   --chrome-from  fetch the Chrome package from this base URL (a mirror of CHROME_BASE_URL's files, e.g. one served
#                  from the host when the build VM's network is too slow) instead of the lock's; the lock's SHA-256
#                  still decides whether the bytes are taken
#   --dry-run      validate the lock and print the command without running it
set -euo pipefail

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
lock_file="$repo_root/docker/lock.env"
platform=linux/amd64
tags=()
dry_run=0
chrome_from=""
extra=()

die() { echo "build.sh: $*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --platform) platform=${2:?--platform needs a value}; shift 2 ;;
    --tag) tags+=("${2:?--tag needs a value}"); shift 2 ;;
    --chrome-from)
      [ $# -ge 2 ] || die "--chrome-from needs a value"
      [[ "$2" =~ ^https?://[^/[:space:]]+(/[^[:space:]]*[^/[:space:]])?$ ]] \
        || die "--chrome-from must be an http(s) base URL without a trailing slash, got '$2'"
      chrome_from=$2; shift 2 ;;
    --dry-run) dry_run=1; shift ;;
    -h|--help) sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed -e '$d' -e 's/^# \{0,1\}//'; exit 0 ;;
    --) shift; extra=("$@"); break ;;
    *) die "unknown option '$1' (see --help)" ;;
  esac
done
[ ${#tags[@]} -gt 0 ] || tags=(douyin4u:dev)
case "$platform" in linux/amd64|linux/arm64) ;; *) die "unsupported platform '$platform'" ;; esac

# Read the lock as data, never as shell: KEY=VALUE lines into variables named lock__KEY (bash 3.2 has no maps).
[ -f "$lock_file" ] || die "lock file not found: $lock_file"
lineno=0
while IFS= read -r line || [ -n "$line" ]; do
  lineno=$((lineno + 1))
  case "$line" in ''|'#'*) continue ;; esac
  [[ "$line" =~ ^([A-Z][A-Z0-9_]*)=([^[:space:]]+)$ ]] || die "$lock_file:$lineno: expected KEY=VALUE, got: $line"
  var="lock__${BASH_REMATCH[1]}"
  [ -z "${!var+x}" ] || die "$lock_file:$lineno: duplicate key ${BASH_REMATCH[1]}"
  printf -v "$var" '%s' "${BASH_REMATCH[2]}"
done < "$lock_file"
lock() { local v="lock__$1"; [ -n "${!v:-}" ] || die "$lock_file: $1 is missing"; printf '%s' "${!v}"; }

keys=(BASE_IMAGE BASE_IMAGE_DIGEST CHROME_VERSION CHROME_AMD64_SHA256 CHROME_ARM64_SHA256 CHROME_BASE_URL
      NOVNC_VERSION NOVNC_SHA256)
for key in "${keys[@]}"; do lock "$key" >/dev/null; done
[[ "$(lock BASE_IMAGE_DIGEST)" =~ ^sha256:[0-9a-f]{64}$ ]] || die "BASE_IMAGE_DIGEST is not sha256:<64 hex>"
[[ "$(lock CHROME_VERSION)" =~ ^[0-9]+(\.[0-9]+){3}-[0-9]+$ ]] || die "CHROME_VERSION is not <a.b.c.d>-<rev>"
[[ "$(lock NOVNC_VERSION)" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "NOVNC_VERSION is not <a.b.c>"
for key in CHROME_AMD64_SHA256 CHROME_ARM64_SHA256 NOVNC_SHA256; do
  [[ "$(lock "$key")" =~ ^[0-9a-f]{64}$ ]] || die "$key is not 64 lowercase hex digits"
done

cmd=(docker buildx build --file "$repo_root/docker/Dockerfile" --platform "$platform" --load)
for t in "${tags[@]}"; do cmd+=(--tag "$t"); done
[[ "$(lock CHROME_BASE_URL)" =~ ^https://[^/[:space:]]+(/[^[:space:]]*[^/[:space:]])?$ ]] \
  || die "CHROME_BASE_URL is not an https base URL without a trailing slash"
for key in "${keys[@]}"; do
  value=$(lock "$key")
  if [ "$key" = CHROME_BASE_URL ] && [ -n "$chrome_from" ]; then value=$chrome_from; fi
  cmd+=(--build-arg "$key=$value")
done
cmd+=(--label "org.opencontainers.image.title=douyin4u"
      --label "org.opencontainers.image.base.name=$(lock BASE_IMAGE)@$(lock BASE_IMAGE_DIGEST)"
      --label "io.douyin4u.chrome.version=$(lock CHROME_VERSION)")
if [ ${#extra[@]} -gt 0 ]; then cmd+=("${extra[@]}"); fi
cmd+=("$repo_root")

echo "build.sh: $platform, base $(lock BASE_IMAGE)@$(lock BASE_IMAGE_DIGEST), Chrome $(lock CHROME_VERSION)" >&2
if [ "$dry_run" = 1 ]; then printf '%q ' "${cmd[@]}"; echo; exit 0; fi
exec "${cmd[@]}"
