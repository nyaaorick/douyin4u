# douyin4u

Douyin private messages as an MCP server. It reads and sends them by driving
Douyin's own web chat page (`www.douyin.com/chat`) in a headed Google Chrome,
on an X display inside a container, and exposes the result as the tools of
`contracts/douyin-mcp.md` in the sibling `spec` repo. That contract is the
authority on every tool's input, output, errors, states and timing. This
README says how to run the service and how to work on it.

> **Not for use in mainland China.** It is published for research and education; you are solely responsible for how you use it, and the authors accept no liability.

It is the Douyin channel of Agent Heron: the agent is its MCP client, and
decides whom to answer and what to say. douyin4u is a standalone repo, never a
submodule. It serves one Douyin account from one browser profile.

There is no vendor API to use instead. Douyin's private-message API needs an
enterprise (blue-V) account and a review, which a personal creator cannot get.

**Where it stands.** The service is built and tested against a fake chat page.
It has not yet been run on a real account from the container: the first login
is still ahead (`spec/ROADMAP.md`, row 10, says what is left).

## Tools

| Tool | What it does |
|---|---|
| `douyin_account_status` | The account's state (`ready`, `logged_out`, `restricted`, `failed`, ...), what the page shows, and what to do next |
| `douyin_list_chats` | The conversations (fans) the page has shown since the service began, and whether each can be sent to now |
| `douyin_list_messages` | Indexed messages through a durable cursor; `wait_ms` long-polls for the next one |
| `douyin_send_text` | Queues a reply as a job: one message per line, typed by the page thread, each line confirmed on the page |
| `douyin_send_media` | Queues an uploaded image as a job, sent through the composer's own file input |
| `douyin_fetch_media` | An image message's picture, fetched from Douyin's CDN and decrypted on request; nothing is stored |
| `douyin_get_job` | A send job by `job_id` or `request_id`; `wait_ms` long-polls until it rests |
| `douyin_cancel_job` | Withdraws a job that has not started |
| `douyin_get_screenshot` | The container's whole screen as PNG; answers in every page state |
| `douyin_get_diagnostics` | Runtime health, the page-state history, the browser and the selector check |

Every result is an envelope `{ok, data, error, meta}`. Beside `/mcp` the
service has a few HTTP routes: `/healthz` and `/readyz` (no token), the
downloads a media or screenshot result points at, and an upload route for the
images `douyin_send_media` sends, with the file as the body and its name in
`X-Heron-Filename`:

```
POST /v1/accounts/default/uploads
```

## Running it

It needs Docker with Compose on a Linux server. Production is `linux/amd64`.

**1. Build the image.** There is one way: `docker/build.sh`, which reads
`docker/lock.env` (the base image by digest, Google Chrome Stable and noVNC by
SHA-256) and tags `douyin4u:dev`. `compose.yaml` has no `build:` section, so
nothing can build around the lock.

```bash
docker/build.sh
```

**2. Write two secret files, outside the repo.**

- the MCP bearer token: one line of ASCII, at least 32 characters
  (`openssl rand -hex 16` makes one). The agent sends it as
  `Authorization: Bearer <token>`. Nothing starts without it.
- the noVNC password: at least 8 characters (VNC checks the first 8).

Both files are mounted as they are, with their host owner and mode: make them
`0600`, and not owned by uid 1000 where you can, which is the container's
service user. Otherwise the browser and the display stack, which run as that
user, can read the token straight from the mount.

**3. Start it.**

```bash
export DOUYIN4U_MCP_TOKEN_FILE=$HOME/.config/douyin4u/mcp_token
export DOUYIN4U_VNC_PASSWORD_FILE=$HOME/.config/douyin4u/vnc_password
docker compose up -d
```

Three more settings are yours to choose, in the same environment. Each fails
closed while it is unset:

- `DOUYIN4U_MAX_SENDS_PER_HOUR` and `DOUYIN4U_MAX_SENDS_PER_DAY`, the send
  cap. Without both, every send is refused.
- `DOUYIN4U_ACTIVE_HOURS`, the creator's active hours, as `HH:MM-HH:MM` in
  China time. Without it the service reads what the conversation list shows
  and never opens a conversation, so a burst or a voice note waits.

A setting the service cannot use stops it with one line saying why
(`docker compose logs douyin4u`), and the container restarts until it is
fixed.

Two ports are published, both on the host's loopback only:

- `127.0.0.1:8081`: the service. The MCP endpoint is
  `http://127.0.0.1:8081/mcp` (Streamable HTTP). By default `/mcp` accepts
  loopback `Host` and `Origin` names only.
- `127.0.0.1:6080`: noVNC, a person's eyes and hands on the container's
  screen.

Chrome's debug port is never published. What survives the container is on two
named volumes: the browser profile, which is the logged-in session and so a
credential, and the data (the message index with every fan's position, the
uploads, kept screenshots). Keep the container's host name fixed
(`DOUYIN4U_HOSTNAME`): Chrome's profile lock names it.

**4. Before the account ever logs in, read what a page can see of this
browser,** and again after any change to the image or to Chrome's flags:

```bash
docker compose exec --user 1000 douyin4u python3 /usr/local/lib/douyin4u/fingerprint.py
```

**5. Log in, by hand.** The service never logs in. From your own
machine, open an SSH tunnel to noVNC and use the browser on the container's
screen:

```bash
ssh -N -L 6080:127.0.0.1:6080 <server>
# then open http://127.0.0.1:6080/vnc.html and enter the noVNC password
```

Scan the QR code on the chat page with the Douyin app. The main site's login
dialog has no "save login information" option to tick, and the session
survives a restart of the container without it. The QR is replaced every
minute or two, silently, so one passed on as a picture has to be a fresh
screenshot. A new device or network is then asked for Douyin's second
verification, by face on the phone or by an SMS code, which you complete
through noVNC. `douyin_account_status` reads `logged_out` until the scan,
`restricted` (next action `complete_security_verification`) during that
verification, and `ready` once it is done. The same way in is for clearing a
challenge.

### From another host: `compose.tunnel.yaml`

Optional, and off unless Compose is given the file. It adds `cloudflared`
(pinned by digest), removes the service's host port, and leaves noVNC on
loopback behind SSH. A Cloudflare Access service-token policy in front of the
host name is part of the setup, not advice, and the bearer token is still
required behind it. It needs Compose 2.24 or later. List the file last:

```bash
export DOUYIN4U_TUNNEL_HOSTNAME=<the tunnel's public host name>
export DOUYIN4U_TUNNEL_TOKEN=<tunnel token>   # a key: never commit or log it
docker compose -f compose.yaml -f compose.tunnel.yaml up -d
```

The file's header has the rest: the route on the Cloudflare side, the two
Access headers the agent's client sends, rate limiting at the edge.

### Against a fake page: `compose.fake.yaml`

No Douyin account, no login. A sidecar serves the fake chat page of
`tests/fake_douyin/`, and the service drives it as if it were Douyin's. It is
the setup the container tests run. The two secret files are needed as above.

```bash
docker compose -f compose.yaml -f compose.fake.yaml up -d
```

The file's header shows how to make a fan "write" on the fake page. A
fake-page service is never tunnelled: the tunnel override pins the real chat
page. It runs on volumes of its own (`douyin4u-fake-profile`,
`douyin4u-fake-data`), so what a fake run leaves in the index, and in Chrome's
profile, never reaches the real service; `down --volumes` with both files
removes only those.

### Running natively on macOS (development)

For local development you can run `python -m douyin4u.service` directly on
macOS without Docker, driving a local Chrome binary (such as Chrome for
Testing) on your desktop.

**1. Install the dev environment** (see [Development and tests](#development-and-tests)
below):

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[mcp,test]'
```

**2. Keep the profile and data directories outside the repo.** Both
`DOUYIN4U_PROFILE_DIR` and `DOUYIN4U_DATA_DIR` must be absolute paths and
must live outside the git checkout, for example under
`$HOME/.local/share/douyin4u/`:

- `$HOME/.local/share/douyin4u/profile` (`DOUYIN4U_PROFILE_DIR`): Chrome's
  dedicated profile holding the logged-in Douyin session. Treat it as a
  credential — never place it inside the repo or commit it to git, and do not
  point it at your everyday Chrome profile.
- `$HOME/.local/share/douyin4u/data` (`DOUYIN4U_DATA_DIR`): the SQLite
  message index, uploads and captures. Each index is bound to the host of its
  `DOUYIN4U_CHAT_URL`; use separate directories (for example under `/tmp` or
  `$HOME/.cache/douyin4u/fake/`) when testing against `tests/fake_douyin/server.py`
  so fake data never mixes with a real account.

**3. Set the environment variables and start the service.** Pass
`docker/chrome-flags` via `DOUYIN4U_CHROME_FLAGS_FILE` so Chrome starts with
the same flags as in the container (leaving it unset is also supported: the
launcher adds only `--user-data-dir`, `--remote-debugging-port` and the chat
URL, and initializes Chrome's `First Run` sentinel in the profile so no
`chrome://intro/welcome` tab opens). Leave `DOUYIN4U_DISPLAY` unset on macOS:
without an X display, `douyin_get_screenshot` returns `RUNTIME_UNAVAILABLE`
(`component: "display"`) by contract while the account still reaches `ready`.

| Variable | Required | Notes |
|---|---|---|
| `DOUYIN4U_MCP_TOKEN` | Yes | Bearer token, ASCII, at least 32 characters (e.g. `openssl rand -hex 16`) |
| `DOUYIN4U_CHROME` | Yes | Full path to the browser executable inside the `.app` bundle (not the `.app` folder itself) |
| `DOUYIN4U_PROFILE_DIR` | Yes | Absolute path outside the repo for the dedicated Chrome profile |
| `DOUYIN4U_DATA_DIR` | Yes | Absolute path outside the repo for the SQLite index and media state |
| `DOUYIN4U_CDP_PORT` | Yes | Loopback debug port, `1`–`65535`, never `9222` (e.g. `38917`) |
| `DOUYIN4U_CHROME_FLAGS_FILE` | Recommended | Path to `docker/chrome-flags` to match container launch flags |
| `DOUYIN4U_ACTIVE_HOURS` | Recommended | Creator's active window, `HH:MM-HH:MM` in local time; unset never opens conversations |
| `DOUYIN4U_MAX_SENDS_PER_HOUR`, `DOUYIN4U_MAX_SENDS_PER_DAY` | Recommended | Hard send caps; if either is unset, all sends are refused (`UNSUPPORTED`) |
| `DOUYIN4U_HOST`, `DOUYIN4U_PORT` | Optional | Listen address and port (default `127.0.0.1` and `8080`) |
| `DOUYIN4U_CHAT_URL` | Optional | Defaults to `https://www.douyin.com/chat?isPopup=1`; set to `http://127.0.0.1:<port>/chat?isPopup=1` for the fake page |

```bash
export DOUYIN4U_MCP_TOKEN=$(openssl rand -hex 16)
export DOUYIN4U_CHROME="/path/to/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"
export DOUYIN4U_CHROME_FLAGS_FILE="$(pwd)/docker/chrome-flags"
export DOUYIN4U_PROFILE_DIR="$HOME/.local/share/douyin4u/profile"
export DOUYIN4U_DATA_DIR="$HOME/.local/share/douyin4u/data"
export DOUYIN4U_CDP_PORT=38917
export DOUYIN4U_ACTIVE_HOURS="09:00-23:30"
export DOUYIN4U_MAX_SENDS_PER_HOUR=10
export DOUYIN4U_MAX_SENDS_PER_DAY=50
# Optional: set DOUYIN4U_CHAT_URL="http://127.0.0.1:8765/chat?isPopup=1" to drive tests/fake_douyin/server.py
# Leave DOUYIN4U_DISPLAY unset on macOS (no X server).

.venv/bin/python -m douyin4u.service
```

**4. Log in with your own account.** The service starts Chrome on your desktop
directly on the chat page tab and never logs in on its own. Scan the QR code
in that browser window with the Douyin app, and complete any second
verification (face or SMS code) directly in the window — no noVNC or SSH
tunnel is needed natively. `douyin_account_status` reads `logged_out` until
the scan, `restricted` (`complete_security_verification`) during second
verification, and `ready` once complete. The session stays in
`DOUYIN4U_PROFILE_DIR` across restarts; stop the service with `Ctrl+C` (or
`SIGTERM`) so Chrome flushes the profile cleanly before exiting.

## Configuration

The service reads its settings from its environment, all under the
`DOUYIN4U_` prefix. They are listed once, with what each does when unset or
invalid, in the contract's Configuration table (`spec/contracts/douyin-mcp.md`).
The host-side ones (ports, the image tag, the host name, the secret files) are
also in the header of `compose.yaml`.

## What it guarantees

- **It fails closed.** A logout or a bot-verification challenge it recognises
  suspends all work and waits for a person: nothing is typed, clicked,
  reloaded or navigated. A page it cannot read is never typed into. Missing
  settings mean no sends and no opened conversations, not defaults.
- **Its self-repair is bounded.** It re-attaches and reopens a lost chat tab,
  reloads a stuck tab at most once an hour, and restarts Chrome only when
  Chrome is dead, each within a limit. With the limits used up it reports
  `failed` and waits for a person.
- **A send is confirmed by the page.** A line counts as sent only when its
  bubble shows; an empty composer is not proof. A line the page did not
  confirm is reported as unknown, never as sent.
- **No reply is typed twice.** A send is a job keyed by the caller's
  `request_id`. The service retries nothing by itself, a job that may have
  typed is never queued again, and a job not started by its deadline is
  withdrawn for good.
- **Reads keep their place.** New means new by Douyin's message id, never by
  position on screen. A message is stored before its conversation's position
  moves, so a failed write loses nothing. What the page could not show is
  counted on the next message (`gap_before`), not passed over in silence.
- **Input is a hand's.** Every key and click is the browser's own input,
  never a script's event. Chinese is typed the way a pinyin IME delivers it
  (each character's pinyin as key presses, a composition per word, committed
  with Space); keys and mouse buttons are held down for a moment; the pointer
  travels a curved path to a point inside what it clicks; 转文字 on a fan's
  voice note is a right click and a click, a moment after the note shows, and
  never on the account's own notes. Pauses and the scan tick are sampled from
  distributions, and a hard send cap backs the agent's own pacing.
- **It keeps to itself.** One bearer token, loopback ports only unless you add
  the tunnel, Chrome inside its own sandbox, and the token kept out of
  Chrome's environment.

## What it does not do

- **Log in.** That is a person's act, through noVNC.
- **Decide whom to answer, or what to say.** That is the agent's. douyin4u
  tells it who sent each outbound message (`origin`), so it can stand down
  where the creator answered from their phone.
- **Make the automation undetectable.** It removes the tells there is evidence
  for, and no more. The IME is emulated through CDP, not run: its pinyin comes
  from a fixed table with one reading per character, and an emoji is inserted
  with no key. Driving the site this way is outside Douyin's terms of service.
- **More than one-to-one text and images.** It reads text, voice notes (as
  Douyin's own transcript) and images, and sends text and images. No group
  chats, no video, no files.

## Development and tests

Python 3.10 or later (the image runs 3.13).

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[mcp,test]'
.venv/bin/python -m pytest
```

That run needs no browser, no Docker and no network beyond loopback: the page
is a stand-in, and where Chrome's process or the clock matter, so are they.
`playwright install` is never needed: the service starts the Chrome it is
given, and Playwright only attaches to it. Two groups of tests are opt-in and
skip otherwise:

- **Chromium-backed.** `DOUYIN4U_TEST_CHROME=/path/to/chrome` runs the real
  page scripts, the real key presses and the whole service against the fake
  chat page in a headless Chromium. Nothing is downloaded, and no real Douyin
  page is opened.
- **Container.** `DOUYIN4U_TEST_IMAGE` names an image built by
  `docker/build.sh`, and the tests then run it: what a page can read of the
  browser, the ports, the secrets, and the service against the fake page from
  a clean start. If your Docker VM shares only your home folder, set
  `DOUYIN4U_TEST_TMPDIR` to a directory under it, and run the tests from a
  checkout under it too: `compose.fake.yaml` bind-mounts the fake page from
  the repo, and a mount the VM cannot see makes `docker compose up` fail
  before anything starts. The tests of what the
  Compose files render need only the Compose CLI.

  ```bash
  docker/build.sh
  DOUYIN4U_TEST_IMAGE=douyin4u:dev .venv/bin/python -m pytest tests/container -v
  ```

On a development Mac, build and run the image on a Docker VM of its own, never
on one that hosts other live services: a build writes many layers and much
cache to the VM's disk, and a full disk breaks whatever else writes there. On
Apple Silicon, run the amd64 image under Rosetta: under QEMU emulation amd64
Chrome aborted when it was tried (2026-11-16). With `--platform linux/arm64`,
`docker/build.sh` builds a native image for development only, whose
fingerprint is not production's.

`tools/smoke_test.py` is a read-only diagnostic for a live page: it attaches
to a browser you name (`--cdp-url`, never a default) and prints what the
service would see, without clicking, typing or sending.

## Layout

| Path | Is |
|---|---|
| `douyin4u/page/` | Everything that knows what Douyin's page looks like: the selector table, the scripts run in the page, the one module that calls Playwright, the selector check |
| `douyin4u/` (the other modules) | The page side: one thread that owns the tab (`client.py`, `loop.py`), Chrome and its repair (`browser.py`, `supervisor.py`), reading (`inbound.py`, `ingest.py`), sending (`outbound.py`), the keys a line is typed with (`ime.py`, its pinyin in `pinyin_table.py`), timing (`humanize.py`) |
| `douyin4u/service/` | The MCP service, `python -m douyin4u.service`: configuration, the SQLite index, jobs, media, the screenshot, the HTTP app, and `adapter.py`, which joins it to the page side through `port.py` |
| `docker/`, `compose*.yaml` | The image and how it runs: the version lock, the entrypoint and session scripts, Chrome's flags, the seccomp profile, and the fake-page and tunnel overrides |
| `tests/` | The suite; `tests/fake_douyin/` is the fake chat page, `tests/container/` the container tests |
| `tools/` | `fingerprint.py` (what a page can read, run in the container) and `smoke_test.py` |

Design notes, decisions and open work are not kept here. They are in the
`spec` repo: `ROADMAP.md` and `contracts/douyin-mcp.md`.

## License

MIT. See `LICENSE`.
