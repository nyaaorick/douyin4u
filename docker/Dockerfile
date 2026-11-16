# syntax=docker/dockerfile:1
# check=skip=InvalidDefaultArgInFrom
#
# douyin4u image: Google Chrome Stable on an X display a person can reach through noVNC, presented as a Chinese
# desktop (UOS identity, China time, Simplified Chinese, CJK and emoji fonts), and the MCP service
# (`python -m douyin4u.service`, the image's CMD) that launches and supervises that Chrome itself and is the only
# surface the agent sees.
#
# Build only through docker/build.sh: it reads docker/lock.env and passes every value as a build argument. Built
# without them, the FROM and ADD lines below are invalid and the build stops.

# Every value comes from docker/lock.env; there are deliberately no defaults (hence the skipped check above).
ARG BASE_IMAGE
ARG BASE_IMAGE_DIGEST
ARG TARGETARCH

########################################################################################################################
# The Chrome package, one stage per architecture so only the target's is fetched. ADD --checksum verifies the bytes
# before anything else sees them; an empty or wrong hash fails the build.
FROM scratch AS chrome-amd64
ARG CHROME_VERSION
ARG CHROME_AMD64_SHA256
ADD --checksum=sha256:${CHROME_AMD64_SHA256} \
    https://dl.google.com/linux/chrome/deb/pool/main/g/google-chrome-stable/google-chrome-stable_${CHROME_VERSION}_amd64.deb \
    /google-chrome-stable.deb

FROM scratch AS chrome-arm64
ARG CHROME_VERSION
ARG CHROME_ARM64_SHA256
ADD --checksum=sha256:${CHROME_ARM64_SHA256} \
    https://dl.google.com/linux/chrome/deb/pool/main/g/google-chrome-stable/google-chrome-stable_${CHROME_VERSION}_arm64.deb \
    /google-chrome-stable.deb

FROM chrome-${TARGETARCH} AS chrome-deb

# noVNC's web client: static files, the same for every architecture, verified like Chrome.
FROM scratch AS novnc-tarball
ARG NOVNC_VERSION
ARG NOVNC_SHA256
ADD --checksum=sha256:${NOVNC_SHA256} https://github.com/novnc/noVNC/archive/refs/tags/v${NOVNC_VERSION}.tar.gz \
    /novnc.tar.gz

########################################################################################################################
# The service's Python environment, built in a stage of its own so that pip, setuptools and the source tree never
# reach the image. Every dependency is installed from docker/requirements.txt with its hash checked (a rebuild gets
# the same bytes or fails); the package is then built from the checkout, with the pinned setuptools of
# docker/requirements-build.txt and no build isolation, so nothing is fetched while it builds. Only the douyin4u
# package, the `[mcp]` extra's dependencies and Playwright's pip driver go in: `playwright install` is never run (the
# service attaches to the Chrome below, it never launches a managed browser) and the fake page (tests/) is not in
# the build context at all.
FROM ${BASE_IMAGE}@${BASE_IMAGE_DIGEST} AS venv

ENV DEBIAN_FRONTEND=noninteractive \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 python3-venv \
 && rm -rf /var/lib/apt/lists/* \
 && python3 -m venv /opt/venv

COPY docker/requirements.txt docker/requirements-build.txt /tmp/requirements/
RUN /opt/venv/bin/pip install --require-hashes --no-deps -r /tmp/requirements/requirements-build.txt \
      -r /tmp/requirements/requirements.txt

COPY pyproject.toml README.md /src/
COPY douyin4u /src/douyin4u
RUN /opt/venv/bin/pip install --no-build-isolation --no-deps /src \
 && /opt/venv/bin/pip check \
# Nothing installs anything in a running container: no pip and no setuptools left in the environment.
 && /opt/venv/bin/pip uninstall -y pip setuptools \
 && /opt/venv/bin/python -c "import douyin4u.service, mcp, cryptography, PIL, playwright"

########################################################################################################################
FROM ${BASE_IMAGE}@${BASE_IMAGE_DIGEST} AS image

ARG TARGETARCH
ARG CHROME_VERSION

ENV DEBIAN_FRONTEND=noninteractive

RUN case "${TARGETARCH}" in \
      amd64) ;; \
      arm64) echo "douyin4u: arm64 is for development only; production is linux/amd64" ;; \
      *) echo "douyin4u: unsupported architecture '${TARGETARCH}'" >&2; exit 1 ;; \
    esac

# One reason per package; Chrome's own dependencies come with its .deb below.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
# tini: PID 1, forwards docker stop's SIGTERM and reaps orphans (Chrome leaves some).
      tini \
# python3: the interpreter of the service's environment (/opt/venv, built above), and what runs
# tools/fingerprint.py and the health check (standard library only).
      python3 \
# procps: ps/pgrep for an operator diagnosing the process tree with `docker exec`.
      procps \
# Xvfb: the X display Chrome renders on (no GPU, no monitor).
      xvfb \
# openbox: a window manager, so Chrome can maximise and the screen has a work area smaller than the screen
# (availHeight < height, as under any desktop's panel).
      openbox \
# pulseaudio: a null sink, so the page sees an audio output device instead of none.
      pulseaudio \
# x11vnc + websockify (it serves noVNC's web client, installed below): a person's hands and eyes on the display,
# through an SSH tunnel.
      x11vnc \
      python3-websockify \
# China time and Simplified Chinese.
      locales \
      tzdata \
# fonts-noto-cjk: Noto Sans/Serif CJK SC, the default UI faces of UOS/deepin; without CJK fonts Chinese renders as
# boxes and the font list says "not a Chinese desktop".
      fonts-noto-cjk \
# fonts-noto-color-emoji: emoji render as empty boxes without a colour-emoji font.
      fonts-noto-color-emoji \
 && rm -rf /var/lib/apt/lists/*

# Chrome from the locked .deb (bind-mounted, so the 140 MB package never becomes a layer). apt resolves the
# package's declared dependencies. The installed version must equal the lock.
RUN --mount=type=bind,from=chrome-deb,source=/google-chrome-stable.deb,target=/tmp/google-chrome-stable.deb \
    apt-get update \
 && apt-get install -y --no-install-recommends /tmp/google-chrome-stable.deb \
 && rm -rf /var/lib/apt/lists/* \
 && installed=$(dpkg-query -W -f='${Version}' google-chrome-stable) \
 && if [ "$installed" != "${CHROME_VERSION}" ]; then \
      echo "douyin4u: installed Chrome $installed, lock says ${CHROME_VERSION}" >&2; exit 1; \
    fi \
# The package's postinst adds Google's apt source; without it no `apt-get upgrade` in a derived image can move Chrome
# off the lock. (Its daily cron job never runs: there is no cron here.)
 && rm -f /etc/apt/sources.list.d/google-chrome.list /etc/apt/sources.list.d/google-chrome.sources \
 && test -x /opt/google/chrome/chrome

ARG NOVNC_VERSION
RUN --mount=type=bind,from=novnc-tarball,source=/novnc.tar.gz,target=/tmp/novnc.tar.gz \
    install -d -m 0755 /usr/share/novnc \
 && tar -xzf /tmp/novnc.tar.gz -C /usr/share/novnc --strip-components=1 --no-same-owner \
      "noVNC-${NOVNC_VERSION}/app" "noVNC-${NOVNC_VERSION}/core" "noVNC-${NOVNC_VERSION}/vendor" \
      "noVNC-${NOVNC_VERSION}/vnc.html" "noVNC-${NOVNC_VERSION}/package.json" "noVNC-${NOVNC_VERSION}/LICENSE.txt" \
 && grep -q "\"version\": \"${NOVNC_VERSION}\"" /usr/share/novnc/package.json

# Locale, timezone and the fonts they need, checked so a renamed package fails the build instead of the fingerprint.
# Also checked: Mesa's GLX and its gallium (llvmpipe) driver, which arrive with Xvfb's GL dependencies and are
# WebGL's renderer under --ignore-gpu-blocklist (docker/chrome-flags).
RUN sed -i 's/^# *\(zh_CN.UTF-8 UTF-8\)/\1/' /etc/locale.gen \
 && locale-gen \
 && ln -sf /usr/share/zoneinfo/Asia/Shanghai /etc/localtime \
 && echo "Asia/Shanghai" > /etc/timezone \
 && locale -a | grep -qx 'zh_CN.utf8' \
 && fc-list : family | grep -q 'Noto Sans CJK SC' \
 && fc-list : family | grep -q 'Noto Color Emoji' \
 && dpkg-query -W -f='${Status}\n' libglx-mesa0 mesa-libgallium | grep -c 'install ok installed' | grep -qx 2

ENV TZ=Asia/Shanghai \
    LANG=zh_CN.UTF-8 \
    LC_ALL=zh_CN.UTF-8 \
    LANGUAGE=zh_CN:zh

# OS identity: UOS. Metadata only (/etc/os-release); the kernel, glibc and packages stay Debian 13's, and no web page
# can read this file. The original is kept for an operator who needs to know what is really underneath.
COPY docker/os-release.uos /etc/douyin4u/os-release.uos
RUN cp --dereference /etc/os-release /etc/douyin4u/os-release.native \
 && rm /etc/os-release \
 && cp /etc/douyin4u/os-release.uos /etc/os-release \
 && chmod 0644 /etc/os-release \
 && grep -qx 'ID=uos' /etc/os-release

# Openbox's own default configuration with one change: a 40 px bottom margin, which openbox reports as the screen's
# work area (_NET_WORKAREA), so Chrome's screen.availHeight is 1040 on a 1080 screen, as under a desktop's panel.
# Keeping the package's file keeps its focus and mouse bindings, which a person on noVNC needs.
RUN install -d -m 0755 /etc/douyin4u /usr/local/lib/douyin4u \
 && sed '/<margins>/,/<\/margins>/ s|<bottom>[0-9]*</bottom>|<bottom>40</bottom>|' /etc/xdg/openbox/rc.xml \
      > /etc/douyin4u/openbox-rc.xml \
 && sed -n '/<margins>/,/<\/margins>/p' /etc/douyin4u/openbox-rc.xml | grep -q '<bottom>40</bottom>'

# Service user, uid/gid 1000. Volumes and runtime directories are prepared by the entrypoint on every start.
RUN groupadd --gid 1000 douyin4u \
 && useradd --uid 1000 --gid 1000 --create-home --home-dir /home/douyin4u --shell /bin/bash douyin4u \
 && install -d -m 0700 -o douyin4u -g douyin4u /data /profile

COPY docker/chrome-flags /etc/douyin4u/
COPY --chmod=0755 docker/entrypoint.sh /usr/local/bin/douyin4u-entrypoint
COPY --chmod=0755 docker/session.sh /usr/local/bin/douyin4u-session
COPY --chmod=0755 docker/healthcheck.sh /usr/local/bin/douyin4u-health
COPY --chmod=0644 tools/fingerprint.py /usr/local/lib/douyin4u/fingerprint.py
# Owned by root and read-only at run time (compose.yaml mounts the root filesystem read-only; uid 1000 cannot write
# here either).
COPY --from=venv /opt/venv /opt/venv

# The contract between the image and whoever launches Chrome (the MCP service, and tools/fingerprint.py):
#   DOUYIN4U_CHROME             the browser binary (no search for an installed browser: douyin4u fails closed)
#   DOUYIN4U_CHROME_FLAGS_FILE  the image's Chrome flags, one per line
#   DOUYIN4U_PROFILE_DIR        --user-data-dir: the logged-in session, a volume of its own
#   DOUYIN4U_CDP_PORT           --remote-debugging-port: not 9222 (a page can probe the default), bound to
#                               127.0.0.1 by Chrome, never published
#   DOUYIN4U_SCREEN             Xvfb's screen 0
# The service's own fixed settings (the operator's are in compose.yaml; the bearer token is in neither: the
# entrypoint reads it from the secret file DOUYIN4U_MCP_TOKEN_FILE and hands it to the service process alone):
#   DOUYIN4U_HOST               0.0.0.0, inside the container's own network namespace: Docker forwards a published
#                               port to the container's interface, not to its loopback. Compose publishes it on the
#                               host's 127.0.0.1 only
#   DOUYIN4U_DISPLAY            the X display of the screen, which the screenshot grabs
ENV PATH=/opt/venv/bin:$PATH \
    VIRTUAL_ENV=/opt/venv \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DISPLAY=:99 \
    XDG_RUNTIME_DIR=/run/user/1000 \
    DOUYIN4U_CHROME=/usr/bin/google-chrome-stable \
    DOUYIN4U_CHROME_FLAGS_FILE=/etc/douyin4u/chrome-flags \
    DOUYIN4U_PROFILE_DIR=/profile \
    DOUYIN4U_DATA_DIR=/data \
    DOUYIN4U_CDP_PORT=38917 \
    DOUYIN4U_SCREEN=1920x1080x24 \
    DOUYIN4U_VNC=on \
    DOUYIN4U_VNC_PASSWORD_FILE=/run/secrets/vnc_password \
    DOUYIN4U_MCP_TOKEN_FILE=/run/secrets/mcp_token \
    DOUYIN4U_HOST=0.0.0.0 \
    DOUYIN4U_PORT=8080 \
    DOUYIN4U_DISPLAY=:99

VOLUME ["/data", "/profile"]
# The MCP service and noVNC. Neither is published by the image: compose.yaml publishes both on the host's loopback.
# The CDP port is never exposed.
EXPOSE 8080 6080
WORKDIR /home/douyin4u

# Probes that fail in the first 60 s do not count (the service, and the Chrome it starts, are coming up); after that
# three misses in a row mark the container unhealthy.
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 CMD ["/usr/local/bin/douyin4u-health"]

# tini is PID 1; the entrypoint prepares volumes and runtime state as root, drops to uid 1000 and execs the session,
# which starts the display stack and then runs CMD (the service) as its child. The service launches Chrome as its own
# supervised child, and exits when it must: the session then stops the rest and the container restarts as a whole.
ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/douyin4u-entrypoint"]
CMD ["/opt/venv/bin/python", "-m", "douyin4u.service"]
