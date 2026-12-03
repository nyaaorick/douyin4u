# Contract: douyin4u MCP

Status: 2026-11-17. The service is built: `python -m douyin4u.service`, on `main` of the `douyin4u` repo, in the
container that repo's `docker/` and `compose.yaml` make. This file and that code agree, as of douyin4u `a546d80`:
the rules marked "final review, 2026-11-16" and the start of the first-sight clock, written here ahead of the
code, are built, and the lines marked "as built, 2026-11-17" say what building them settled. Its tests run it
against a fake chat page (Fake-page mode and HTTP routes). It has been run once on a real account, a test one,
in its container (2026-11-17, douyin4u `effc26c`; `ROADMAP.md`, Decided): what that run settled is marked "live,
2026-11-17" where it stands, and what is still marked live only or not measured, it did not settle. The creator's
account has not been logged in. What that run surfaced is ruled on, each rule marked "ruled, 2026-11-17" where it
stands, and three of them are written here ahead of the code: the name the page sees of an image's file, an
image's own confirmation wait, and Douyin's second verification read as a challenge. What is left is in
`ROADMAP.md`, row 10. A change to this file comes before the change in the agent or in douyin4u, never after.

How it came to read as it does, from 2026-11-16 on. Corrected from a five-angle review of douyin4u, then to the
owner's answers to the review's six questions (each is in `ROADMAP.md`, Decided, in the owner's words). Then amended
with two path choices the review left to the implementer, each marked "implementer's choice" where it stands (the
screenshot's source and authentication), and with the latency of a line confirmed by polling and of the open
conversation read during a send. Then with what writing the service settled, each rule stated where it applies:
these are the implementer's choices too, and none changes an owner's decision. Then with how the endpoint is
reached from another host, the owner's choice of that day (Remote access). Then with what `douyin_fetch_media` will
fetch, the implementer's choice after a code review. Then with rules the build settled, the implementer's choices
again, each where it applies: what a fake-page service may fetch, that the tunnel never carries one, a gap in a
conversation that does not close (`gap_before`), and a hold-off that follows a failed read only. Then brought in
line with the service as it was built and merged, each rule where it applies: every variable it and its container
read (Configuration), the limits of its repair, and how it stops (`douyin_account_status`). None of that changes an
owner's decision either. Then, after a final review of the built service and before its first real login, with
that review's rulings, each marked "final review" where it stands: an index that belongs to one chat page, the
reload held back until the main site's markers are recorded, sends that fail closed on a conversation the index
has not read, the queue limit, an image's matching window, a line with no letter or digit, the image dialog and
the token's length. And with the owner's choice of when the first-sight clock starts (`douyin_list_messages`).
The rulings change no owner's decision; the clock refines one, on the owner's word. Then, on 2026-11-17, brought
in line with those rulings as they were built and merged, each line marked "as built" where it stands: when a
queued send may be handed over, how returns from another page are counted, where a send stops inside a line,
and the smaller matters the build settled. With them, two exposures the container leaves open, accepted and
stated, the implementer's choices: who can read the bearer token there (Configuration), and who can reach noVNC
(Operator access). None of it reverses an owner's decision; the noVNC line says how far the owner's "localhost
only" reaches. Then, the same day, brought in line with two pieces of code that were on douyin4u's `main` before
this file had them, each marked "as built" where it stands. One is the last of the final review's fixes: the
repair budgets kept across a restart (`douyin_account_status`, Repair), and the two parts of noVNC started again
in place (Operator access). The other is the input shape, milestone 10i's step S27: how a reply is typed
(`douyin_send_text`), how a voice note's transcript is asked for (`douyin_list_messages`), and every send time
that follows from them (Latency). Those times changed in the code first, against the rule above; the figures here
are that code's, and its next step, S28, keeps them within ±10 %. Neither piece reverses an owner's decision: the
budgets make the owner's "at most once an hour" hold across a restart. One narrows what the agent is given, and
the owner has not ruled on it: the account's own voice notes are no longer transcribed. Then, the same day, with
the results of the first live session, on a test account, each marked "live, 2026-11-17" where this file had
marked the matter live only or not measured, and the file changed where a result contradicted it: how a
logged-out page reads, what a login takes, and the "save login information" option, which this page does not
have. And with the rulings on what that session surfaced, the implementer's choices, each marked "ruled,
2026-11-17": the name the page sees of an image's file, an image's own confirmation wait, which reverses the
final review on that point, Douyin's second verification as a challenge, the reload that stays off, and what
the log may hold. None reverses an owner's decision. The MCP service is douyin4u's only surface (owner: "NO
NEED TO KEEP WCF API").

| | |
|---|---|
| Consumer | Agent Heron's agent, an MCP client. It reads this to know what to call. |
| Provider | The MCP service in the `douyin4u` repo, running in its Docker container. |
| Owner of this file | the `spec` repo |

The browser is Google Chrome Stable for Linux (amd64), its version pinned in the image (owner, 2026-11-16): today
157.0.8103.78, the package checked against its SHA-256 when the image is built. Chrome for Testing is not used: its
brand list reads "Chromium" with no "Google Chrome" (measured 2026-11-16). The container presents itself as UnionTech
UOS with China time (`Asia/Shanghai`) and Simplified Chinese (`zh_CN.UTF-8`), the environment wechat-heron's README
describes (§ "UOS identity, China time, and Simplified Chinese"). The base image is Debian 13, pinned by digest
(implementer's choice, 2026-11-16): of the two that README leaves open, not genuine UOS userspace but another base
carrying UOS metadata. The UOS identity is `/etc/os-release` and nothing else: the libraries and the kernel are not
UOS's, and no page can read that file. The browser itself is a Linux Chrome and claims no other platform. Traffic
leaves on the server's datacenter IP (owner: "NO NEED HOME BROADBAND LINE"). Read out in the image on 2026-11-16, on a
blank page before any login: a page sees Linux x86_64 and the "Google Chrome" brand at the pinned version, and
nothing that names UOS.

## Relation to wechat-heron's contract

One MCP client serves both channels, so this file does not restate what the two share. For these, the authority is
wechat-heron's `spec/03-contracts-mcp.md` and `04-contracts-http-auth.md`, as they stand:

- transport and the server `instructions` string (CON-MCP-TRANSPORT). Its Authentication row is the exception: a
  request carries a Bearer token here too, but where the token comes from differs and there are no scopes
  (Authentication, below)
- the result envelope `{ok, data, error, meta}` (CON-ENV) and every error code (CON-ERR). The output schema a tool
  publishes is the exception: here every tool publishes the generic envelope, with `data` any object, where
  wechat-heron publishes `Envelope<its data type>` for each tool. What a tool's `data` holds is written in this file
  and in wechat-heron's, and in no published schema
- common input conventions: `account_id`, `request_id`, `wait_ms`, `limit`, `page_token`, `inline`, `retain`
- cursor semantics of the message list (D-015) and page tokens
- the shared types: `Timestamp`, `NextAction`, `Evidence`, `Job`, `JobEvent`, `ImageRef`, `CaptureMeta`, `IndexStatus`
- the job state machine (CON-SM-JOB), with the differences under `douyin_send_text` (Jobs), and the rule that a send
  is an idempotent job keyed by `request_id`

How the endpoint is reached matches wechat-heron too, its D-060 (`02-architecture.md`): the host's loopback by
default, and an optional Cloudflare Tunnel for an agent that runs elsewhere (Remote access).

"Same as" below means that file's shape with the prefix changed from `wechat_` to `douyin_`. Where this file says
"differs", it wins for Douyin. Server name is `douyin4u`. There is one account, `account_id` defaults to `"default"`, and
one browser profile, kept on a volume of the container, belongs to exactly one account.

## Authentication

Differs from wechat-heron's CON-AUTH (implementer's choice, 2026-11-16; the review left it open): one bearer token
from the service's environment, where wechat-heron has a token store and scopes.

- The token is the value of `DOUYIN4U_MCP_TOKEN` in the service's environment. When it is unset or empty the service
  refuses to start (fail closed): it never runs without authentication. It refuses to start as well when the token
  holds a character outside ASCII: an HTTP header cannot be relied on to carry one unchanged, so a request with
  the right token might never pass. And it refuses to start when the token is shorter than 32 characters (final
  review, 2026-11-16): the token is the one gate douyin4u holds itself, and the only one wherever the Access
  policy in front of a tunnel is missing, so it has to be too long to guess. There is no token store, no token
  CLI, no expiry and no revocation; the token changes by changing the variable and restarting the service. Its
  value is a key and is never committed (`CLAUDE.md`, DONT 2). In the container the token is a secret file: it
  changes by changing that file and restarting. It is handed to the service process and to no other, which does
  not keep every other process there from reading it (Configuration, The token's way in).
- Every request carries `Authorization: Bearer <token>`, to `/mcp` and to the other HTTP routes alike, except
  `/healthz` and `/readyz`, as in wechat-heron. The service compares the credential with the token in constant time.
  This holds behind the Cloudflare Tunnel too: the Access policy at the edge is a second gate, never a replacement
  (Remote access).
- A missing or wrong token is HTTP 401 with `WWW-Authenticate: Bearer` and an error envelope body, `UNAUTHENTICATED`,
  as in wechat-heron (CON-AUTH; the realm reads `douyin4u`).
- There are no scopes: the one token may call every tool and use every route. So `FORBIDDEN` never occurs for a
  scope. It does not occur for an account either, because the token is not tied to accounts: an `account_id` other
  than the one account is `ACCOUNT_NOT_FOUND`. The order of checks for a tool call is wechat-heron's without its
  scope and account-permission steps: token, account, input, tool body. `DownloadRef.required_scope` is `null`.

## Remote access

How the agent reaches the endpoint is wechat-heron's way (owner, 2026-11-16: "I PICK THIS", of the option "same as
heron. Add the optional tunnel file, keep it off by default, and put Cloudflare Access in front"). It matches
wechat-heron's D-060 (`02-architecture.md`; the Port and Remote access rows of `06-contracts-runtime.md`) and is
written out here because the names differ. One rule is tighter here: the Access policy, which D-060 strongly
recommends, is part of the setup.

Without the tunnel, nothing is reachable from outside the server. The service listens on port 8080 of its container.
Compose publishes that port on the host's loopback only, as `127.0.0.1:${DOUYIN4U_PUBLISH_PORT:-8081}`: 8081, because
wechat-heron's service holds 8080 on the same host. A plain `docker compose up` exposes nothing beyond that. An agent
on the same server reaches the service there, or over the Compose network. `/mcp` checks `Host` and `Origin` against
allow-lists, always (DNS-rebinding protection, as in CON-MCP-TRANSPORT), and by default they hold loopback names
only: the name an agent uses on the Compose network has to be listed in `DOUYIN4U_ALLOWED_HOSTS`, or `/mcp` refuses
its requests.

The tunnel is an optional Compose override, `compose.tunnel.yaml` in the `douyin4u` repo, for an agent that runs
elsewhere (the owner's Mac, another host). It is off unless Compose is given the file. With it:

- a `cloudflared` service, its image pinned by digest, joins the service's Compose network and dials out to
  Cloudflare. The public host name's route is set on the Cloudflare side and points at the service's port 8080, and
  at nothing else. Nothing in the override enforces that: on the Compose network `cloudflared` reaches noVNC's
  port 6080 as well (Operator access), so one more route, to that port, would put the logged-in browser on the
  internet behind the VNC password alone. A route to port 6080 must never exist (implementer's choice,
  2026-11-17), and the Cloudflare side is the only place one could be added. The service's port is not published
  on the host at all, and no inbound port is opened;
- the tunnel token reaches `cloudflared` as a Compose secret built from `DOUYIN4U_TUNNEL_TOKEN` in the operator's
  environment. It is a key: it is never written into a file of the repo, into the image, or into the service's own
  environment;
- the public host name is configuration, `DOUYIN4U_TUNNEL_HOSTNAME`. The override mirrors it into
  `DOUYIN4U_PUBLIC_BASE_URL` (as `https://` and the name) and into `DOUYIN4U_ALLOWED_HOSTS` and
  `DOUYIN4U_ALLOWED_ORIGINS`, beside their loopback entries. `/mcp` refuses a request under any other name;
- a Cloudflare Access service-token policy sits in front, at Cloudflare's edge. It is part of setting the tunnel
  up, not optional advice. A client then sends the Access credential (the headers `CF-Access-Client-Id` and
  `CF-Access-Client-Secret`) and the bearer token. Whether the agent's MCP client can send those two headers is
  checked when the tunnel is set up. Rate limiting at Cloudflare's edge is recommended beside the policy, as in
  D-060;
- the bearer token is still required (Authentication). douyin4u never treats an edge header as authentication;
- `/healthz` and `/readyz` are reachable through the tunnel. They take no bearer token there either, and expose
  booleans and version only;
- a fake-page service, the test one (Fake-page mode and HTTP routes), is never put behind the tunnel, and the
  override enforces it: it sets `DOUYIN4U_CHAT_URL` to Douyin's real chat URL, as wechat-heron's override pins
  `HERON_ADAPTER=x11`. So a service behind the tunnel always drives the real page;
- Cloudflare terminates TLS. The public leg is HTTPS to its edge, and inside the tunnel and the Compose network the
  traffic is plain HTTP. Cloudflare sees all of it, the bearer token included: accepted with this choice, as for
  wechat-heron;
- noVNC is not carried by the tunnel: no route to it is ever set (the first point, above). Its published port
  stays on the host's loopback, behind SSH, and the override leaves it as it is (Operator access).

## Configuration

The service reads its settings from its environment and from nowhere else, and every variable it reads has the
`DOUYIN4U_` prefix. The image sets the ones that are fixed inside the container, and Compose passes the operator's
through. Compose reads more on the host, under the same prefix, which the service never sees. These are the ones
this file names; the rest of the host's (the image tag, the container's host name, noVNC's loopback port) are in
the header of douyin4u's `compose.yaml`. Each fails closed when it is missing, or defaults to something no wider
than the host's loopback. Where the service refuses to start, it writes one line to stderr saying why and exits
non-zero, before Chrome or anything else is started.

| Variable | Read by | Unset or invalid |
|---|---|---|
| `DOUYIN4U_MCP_TOKEN`: the bearer token, at least 32 characters | the service | unset or empty, shorter than 32 characters, or holding a character outside ASCII: the service refuses to start (Authentication). In the container neither the image nor Compose sets it: the entrypoint and the session script hand it to the service process and to no other (The token's way in, below, with who can still read it) |
| `DOUYIN4U_MCP_TOKEN_FILE`: the file that holds the bearer token, on its first line | Compose, as the secret file's path on the host; the container's entrypoint, as the path the secret is mounted at (the image sets `/run/secrets/mcp_token`) | unset on the host: Compose refuses to start. Missing, unreadable or empty in the container: the entrypoint stops the container before any browser starts. A first line shorter than 32 characters: the service refuses to start (the row above) |
| `DOUYIN4U_DATA_DIR`: the directory of the index, which holds every fan's position | the service | unset, or not an absolute path: the service refuses to start. A relative path is another directory when the service starts from somewhere else, and the positions would be gone with it. An index made for another chat page, or made before an index recorded its page: the service refuses to start (The index's page, below). The image sets `/data`, a volume |
| `DOUYIN4U_HOST` and `DOUYIN4U_PORT`: the address and the port the service listens on | the service | unset: `127.0.0.1` and 8080. A port that is not a whole number of 1 or more: the service refuses to start. The image sets the address to `0.0.0.0`, which is inside the container's own network namespace: Docker forwards a published port to the container's interface, not to its loopback. Compose publishes the port on the host's loopback only (Remote access) |
| `DOUYIN4U_MAX_SENDS_PER_HOUR` and `DOUYIN4U_MAX_SENDS_PER_DAY`: the send cap | the service | either one unset: no send is allowed at all, `UNSUPPORTED` (`douyin_send_text`). Not a whole number of 0 or more: the service refuses to start |
| `DOUYIN4U_ACTIVE_HOURS`: the creator's active hours, `HH:MM-HH:MM` in the service's local time, which in the container is China time. A window may run past midnight. Recommended: the creator's whole waking day (The active hours, below) | the service | unset or empty: no conversation is ever opened (`douyin_list_messages`). A window whose two ends are equal is empty, never the whole day, so it opens none either. A value that is not a window: the service refuses to start |
| `DOUYIN4U_DISPLAY`: the X display of the container's screen | the service | unset: the display counts as down, and no window manager is named (`douyin_account_status`, `douyin_get_screenshot`). The image sets `:99` |
| `DOUYIN4U_CHAT_URL`: the chat page the service drives | the service | unset: Douyin's real chat page, on `www.douyin.com`, so nothing but the CDN is a media source. Any other host is fake-page mode, where that host and its port are a media source too (Fake-page mode and HTTP routes, `douyin_fetch_media`). The tunnel override sets it to the real page (Remote access). Not an `http` or `https` URL with a host, or a host other than the one the index was made for (The index's page, below): the service refuses to start |
| `DOUYIN4U_CHROME`: Chrome's executable | the service | unset, or not an executable file: the service refuses to start. No installed browser is searched for. The image sets `/usr/bin/google-chrome-stable` |
| `DOUYIN4U_CHROME_FLAGS_FILE`: a file of Chrome's flags, one on a line; blank lines and lines that start with `#` are dropped | the service | unset: Chrome gets no flag but the two the service adds itself, for the profile and the debug port. A file that cannot be read, a line that is not a `--` flag, one of `--no-sandbox`, `--enable-automation` and `--headless`, or one of the two the service adds: the service refuses to start. The image sets `/etc/douyin4u/chrome-flags` |
| `DOUYIN4U_PROFILE_DIR`: Chrome's profile, which holds the logged-in session | the service | unset, or not an absolute path: the service refuses to start. It refuses as well while another live Chrome holds the profile, or the profile's lock names another host: two browsers on one profile corrupt it. The image sets `/profile`, a volume of its own |
| `DOUYIN4U_CDP_PORT`: Chrome's debug port. Chrome binds it to the container's loopback, and it is never published | the service | unset, not a port (1 to 65535), or 9222: the service refuses to start. 9222 is the default debug port: a page can probe for it, and any Chrome started with a debug port listens there, a developer's own browser among them. The image sets 38917 |
| `DOUYIN4U_ALLOWED_HOSTS` and `DOUYIN4U_ALLOWED_ORIGINS`: the `Host` and `Origin` headers `/mcp` accepts | the service | unset: loopback names only, wechat-heron's defaults, so `/mcp` refuses a request under any other name (Remote access) |
| `DOUYIN4U_PUBLIC_BASE_URL`: the origin a `DownloadRef.url` starts with | the service | unset: `DownloadRef.url` is `null`, and a client builds the address from `path` |
| `DOUYIN4U_PUBLISH_PORT`: the host loopback port the service is published on | Compose | unset: 8081. Not used under the tunnel override, which publishes no port for the service (Remote access) |
| `DOUYIN4U_VNC_PASSWORD_FILE`: the file that holds noVNC's password, on its first line | Compose, as the secret file's path on the host; the container's entrypoint, as the path the secret is mounted at (the image sets `/run/secrets/vnc_password`) | unset on the host: Compose refuses to start. Missing or unreadable in the container, or a password shorter than 8 characters: the entrypoint stops the container. VNC checks the first 8 characters only (Operator access, with where the password is held while the container runs) |
| `DOUYIN4U_TUNNEL_HOSTNAME`: the tunnel's public host name | Compose, the tunnel override only | unset: Compose refuses to start the override, as wechat-heron's does |
| `DOUYIN4U_TUNNEL_TOKEN`: the Cloudflare Tunnel token, a key that is never committed (`CLAUDE.md`, DONT 2) | Compose, the tunnel override only | unset: `cloudflared` has no token and no tunnel comes up |

The token's way in. The bearer token is handed to the service process and to no other. Compose mounts it as a secret
file, never as an environment value, so it is in neither the image nor `docker inspect`. The container's entrypoint
copies its first line to a private file; the session script reads that file into `DOUYIN4U_MCP_TOKEN` for the
service process alone and deletes it, so the display stack (the X server, the window manager, noVNC) is never
started with it. The service takes the variable out of its own environment once it has read it. And it starts
Chrome with an environment that leaves out every variable whose name holds `TOKEN`, `SECRET` or `PASSWORD`, so
neither Chrome nor anything Chrome starts inherits one.

That is how the token gets in, not who can read it once it is there (accepted, implementer's choice,
2026-11-17). The service, Chrome and the display stack all run as one user, uid 1000, and any process of that
user can read the token in two places. One is the service's `/proc/<pid>/environ`, which keeps the environment
a process was started with, whatever the process takes out of it later. The other is the mounted secret file,
which keeps the owner and the mode it has on the host: it is readable in the container whenever the host's file
is readable by uid 1000, so the operator keeps it `0600` and, where they can, owned by another user. The
processes that can read the token this way include Chrome's browser process, and do not include Chrome's
sandboxed renderers, where a page's code runs. This is accepted because Chrome's browser process already holds
the logged-in Douyin session, which is worth more than the token: whatever reads the token from there has the
account already.

The index's page (final review, 2026-11-16). An index belongs to the chat page it was made for. When the service
first opens an index it writes the host of its chat URL (`DOUYIN4U_CHAT_URL`) into the index's `meta`. At every
later start it compares the two, and on an index made for another host it refuses to start, as every refusal here
does: one line saying why, and a non-zero exit. An index whose `meta` names no host is told by the rest of its `meta`
(as built, 2026-11-17). With nothing there it is a new index, and the host is written. With anything there it was made
before this rule: it cannot say which page it was made for, and its clock is a process start, so it is refused like
one made for another host, and the line tells the operator to give the service a data directory of its own. An index
holds every fan's position, the ledger, the send count, the first-sight clock (`douyin_list_messages`) and the times
of the last repairs (`douyin_account_status`, Repair), and none of them means anything on another page. A real
service started on a fake run's index would list the fake fans, count the fake run's sends against the cap, and
deliver as new whatever the real fans had sent since the fake run's clock. For the same reason the fake-page setup,
`compose.fake.yaml`, runs on volumes of its own, one for Chrome's profile and one for the data, and never on the real
service's (Fake-page mode and HTTP routes).

The active hours (operator note; final review, 2026-11-16). Set `DOUYIN4U_ACTIVE_HOURS` to cover the creator's whole
waking day. A burst or a voice note that arrives outside the window is not read until the window opens again, and
with no window set it is never read. Until it is read, every send to that fan is refused (`douyin_send_text`, the
unread check). So outside the window the service can neither read such a fan nor answer them.

What grows on disk (as built, 2026-11-17). The data volume holds the index, the uploads and the captures, and
the last two are pruned: an expired upload's file goes when the next upload arrives, an expired capture's when
the service starts or the next capture is taken (Fake-page mode and HTTP routes, `douyin_get_screenshot`).
Compose rotates each container's log, the service's, `cloudflared`'s and the fake page's sidecar's alike: the
`json-file` driver with 3 files of 10 MB, so 30 MB a container at most.

What the log holds (ruled, 2026-11-17). The service's log names a fan by `secUid`: at first sight, and wherever
a line is about one conversation. That is accepted in the container's log. The `secUid` is the id every tool
call carries, and the log lies on the host beside the data volume, whose index holds every fan's id, name and
messages behind the same access: the log tells its reader nothing the index does not. The log may also hold a
nickname, or the first characters of a reply line of the service's own, where an error is about them. It never
holds what a fan wrote, a transcript, or a key. And it stops at the host: a `secUid` is a fan's data
(`CLAUDE.md`, DONT 2), so a log line copied anywhere else, into a repo, an issue or a chat, has its ids cut short.

## Tools

| Tool | vs `wechat_*` | Why |
|---|---|---|
| `douyin_account_status` | differs | the state comes from the page, not from a window tree |
| `douyin_list_chats` | differs | a conversation is a fan; sending is limited to what the page shows |
| `douyin_list_messages` | differs (fields added) | same cursor, same shape |
| `douyin_send_text` | differs | a reply goes out one line per message, and can stop partway |
| `douyin_fetch_media` | differs | an image is decrypted from a URL already in the message; no UI action, so no job |
| `douyin_send_media` | differs | images only, through the composer's own file input |
| `douyin_get_job`, `douyin_cancel_job` | same | the two tools are; how a job runs differs (`douyin_send_text`, Jobs) |
| `douyin_get_screenshot` | differs | always the container's whole screen: no window or region target |
| `douyin_get_diagnostics` | differs | page state history and selector health |
| all of them: authentication | differs | one bearer token from the service's environment and no scopes (Authentication) |
| all of them: output schema | differs | the generic envelope, not a schema of the tool's own `data` (Relation, above) |
| all of them: remote access | same | wechat-heron's D-060: the host's loopback by default, and an optional Cloudflare Tunnel override. The Access policy it recommends is required here (Remote access) |

Not provided:

- `list_media`, and any media other than images: a voice note is read as Douyin's own transcript, and video and files
  are not asked for.
- `get_ui_tree`, `list_windows`, `get_ui_snapshot`: a browser page has no accessibility tree to read, and the
  screenshot is always the whole screen, so it takes no window id.
- a login tool: login is the operator's act and douyin4u never owns it. When `state = logged_out`, the chat page itself
  shows the login dialog with its QR (seen 2026-11-16). The dialog is a modal over the chat page (a QR, an SMS
  code, or a password). Recorded live, 2026-11-17, on a new profile: the URL stays the chat page's; under the
  dialog the roster shows placeholders only, with no row and no composer; the dialog's markers are the ids
  `login-panel-new`, `douyin-login-new-id`, whose element carries the class `douyin_login_new_class`, and, for
  the QR, `douyin_login_comp_scan_code_container` (its other classes are hashed). That class is the marker the
  service already told a logout by, found on the creator-center page in 2026-09, and it matches this page's
  dialog too: `logged_out` is told by a marker recorded on this page. The page read `chat_not_rendered` for the
  4 s before the dialog showed and `logged_out` from then on, never `wrong_page`. The page replaces the QR with a
  new one every minute or two and shows nothing when it does, so a QR passed on as a picture has to be a fresh
  one. A first login from a new device or network is not over at the scan: Douyin then asks for a second
  verification (Operator access). The dialog has no "save login information" option, which the user's rule had
  the operator tick every time: there is nothing to tick, and the session outlived a restart of the container
  without it (Stopping, under `douyin_account_status`).

## Operator access

A person's hands reach the container's browser through noVNC on the container's screen. It listens on localhost only
and is reached through an SSH tunnel (owner, 2026-11-16): its port 6080 is published on the host's loopback and
nowhere else. It is not an MCP tool, not one of the HTTP routes, and has no public port, with the Cloudflare Tunnel or
without it (Remote access). It is for what a screenshot cannot do: typing the code of Douyin's second verification,
clearing a challenge. During `logged_out` and `challenge` the service does not touch the page (Repair, below), so
the page holds still under the person's hands. A challenge the service does not recognise can read
`chat_not_rendered`, and that page is not reloaded either. `douyin_get_screenshot` remains the agent's view: an
image of this same screen.

A first login, as it went (live, 2026-11-17: a test account, on a device and a network new to it). The QR needs
no noVNC: it was cut from a screenshot of the container's screen, shown on another screen and scanned with the
phone. After the scan Douyin asked for a second verification (身份验证), by face on the phone, by an SMS code
received or by an SMS sent, in a panel over the login dialog: a mask over the whole viewport
(`second_verify_mask-*`) around a panel (`second_verify_panel_new-*`) made of `uc_verification_component_*`
elements. The code, the way taken, is typed into the page, so this step takes a person at noVNC. The login
dialog's markers stay in the page under the panel, and none of the challenge selectors matched it, so the service
read `logged_out` until the page loaded again, logged in. Since the ruling of that day the panel reads `challenge`
(`douyin_account_status`). A server is a new device and a new network too: the creator's first login there is
expected to end the same way.

The parts that carry the screen (as built, 2026-11-17). Two parts of the container stand between the screen and a
person, and neither touches the page: x11vnc, the VNC server, and websockify, noVNC's web port. When one of them
exits it is started again in place and nothing else is stopped: Chrome, the chat page and the service stay as they
are. The pause before a start is 1 s and doubles, up to 30 s, for as long as the part dies again within 30 s of
its start; once it has run longer than that the pauses start over. There is no limit to how often: this is not
the page's repair, and nothing of it touches the page or Chrome (Repair). Before this the exit of either ended the
container, which Docker then started again, so Chrome was restarted and the chat page loaded again, at Docker's
restart backoff, for as long as the crash repeated. The other parts still end the container when they exit, and
Docker brings the whole stack back together: the X server, the window manager and the audio sink, which Chrome
depends on, and the service, which owns Chrome. While x11vnc or websockify is down a person cannot reach the
screen; the service works on, and `douyin_get_screenshot` still answers, since it grabs the display itself.
x11vnc deletes its password file once it has read it, so a start again has to put the file back. The password is
held for that by the one subshell that keeps x11vnc alive, in no environment and no argument, and is written for
each start to a file that only the container's user (uid 1000) can read.

How far "localhost only" reaches (accepted, implementer's choice, 2026-11-17). It holds on the host, and not
inside the Compose network. Docker forwards a published port to the container's interface, not to its loopback,
so inside the container noVNC's web port listens on every interface (the raw VNC port behind it listens on the
container's loopback only), and the container has no firewall to tell that forward from a peer. So every other
container on the service's Compose network reaches port 6080: `cloudflared` under the tunnel override, the fake
page's sidecar in a fake run. What stands between such a container and the logged-in browser is the VNC
password alone, of which VNC checks 8 characters (Configuration). So a Cloudflare route to the service's port
6080 must never exist: the tunnel's one route points at port 8080 (Remote access). The operator keeps that
password strong, and adds no container to that network that they do not trust.

## `douyin_account_status`

Same input, same `AccountStatus`, with these changes:

- `runtime.accessibility` is `"not_applicable"`. `runtime.display` is `"up"` when a display is configured
  (`DOUYIN4U_DISPLAY`) and `"down"` when none is. `runtime.window_manager` goes with it: `"openbox"`, the name of
  the container's window manager, when a display is configured, and `null` when none is, where wechat-heron reports
  `"up"` or `"down"`. The container does run one (Chrome's window is maximized on it), so `"not_applicable"` would
  be wrong. Neither field is probed. `"openbox"` is a fixed value, the window manager the container is built with,
  and does not say that one is running; a configured display that has died shows in `douyin_get_screenshot`, not
  here. `runtime.client_process` describes the browser process; `client` is replaced by
  `browser: { name: string, version: string | null }`.
- `evidence.source` is `"browser_page"` when what the page showed decided `state` (in the table below, the rows of a
  `page.state` and the `selector_health` row) and `"supervisor"` when the runtime did (the rows after those: the
  browser or the tab lost, the page thread stopped or hung, the index). `evidence.confidence` is `"verified"` in both.
  `evidence.observed_at` is the page thread's last check in a `browser_page` row, and the time of the call in a
  `supervisor` row: the supervisor's facts are read when they are asked for.
- a new field `page: { state: PageState, detail: string | null }`, where `PageState` is douyin4u's own list
  (`starting`, `ready`, `logged_out`, `challenge`, `wrong_page`, `loading`, `chat_not_rendered`, `page_unreadable`) and
  `detail` says what the tab shows (the URL it went to, the read error) or, in `starting`, the repair under way.
  A URL in it is written without its query string and its fragment (as built, 2026-11-17), which can hold a
  ticket or a token, as a login redirect's do. So is the URL a return that failed landed on, and so is every
  URL in the page history (`douyin_get_diagnostics`).
- `readiness`: `receive` and `send` are ready only in `ready`. `login` is never ready, with `reason_code`
  `UNSUPPORTED`: no tool logs in, a person does, at noVNC (Operator access). `media_fetch` is ready whatever the page
  shows, because the service fetches by itself and never through the page (`douyin_fetch_media`). `inspect` follows
  `runtime.display`, as in wechat-heron.
- `state` follows this table.

| `page.state` | `state` | `next_action` |
|---|---|---|
| `starting` | `starting` | `wait` |
| `ready` | `ready` | `none` |
| `logged_out` | `logged_out` | `scan_qr` |
| `challenge` | `restricted` (scope `all`) | `complete_security_verification` |
| `loading` | `disconnected` | `wait` |
| `wrong_page` | `disconnected`; after 20 s the tab is navigated back (Repair); `failed` once 3 returns have been made since the page last read `ready`, for as long as the tab stays away | `wait`; then `check_runtime` |
| `page_unreadable`: a read of the tab threw (a navigation, a crashed tab), or three passes of the page thread in a row failed, whatever the tab reads | `disconnected`; after 60 s the tab is reloaded, once an hour (Repair); `failed` once it has lasted 60 s with no reload to use (below) | `wait`; then `check_runtime` |
| `chat_not_rendered`: loaded, but no chat the service can use: no roster and no composer (a stuck render), rows none of which can be read (Douyin changed the page), or something lying over the chat (a dialog). A challenge the service does not recognise can read as this too, and a logged-out page does for the seconds before its login dialog shows (Repair) | `disconnected`; `failed` once it has lasted 60 s, with no reload to use (below): it is never reloaded (Repair) | `wait`; then `upgrade_adapter` (the selectors need updating) |
| any, while `selector_health.status = "stale"` | `failed` | `upgrade_adapter` |
| the browser or the chat tab is lost, or the page thread stopped or hung | `starting` while the page thread repairs it (Repair), which counts only while that thread is alive and checking (below); `failed` otherwise, and once the repair is used up; `stopped` while the service shuts down | `wait`; `check_runtime`; `none` |
| the index cannot be written | `failed` | `check_runtime` |

`ready` means the roster's rows were read, not only found, and that nothing lies over the chat. Rows on the page
none of which can be parsed (a renamed page property), and a dialog over the composer or the first row, both read
`chat_not_rendered`, never `ready`, with `page.detail` saying which. For rows that cannot be parsed, the scheduled
selector check reads `selector_health.status = "stale"` as well and names what the page no longer offers
(`douyin_get_diagnostics`), which is `failed` in the table. `state` is never older than the page thread's last
check, which is `evidence.observed_at` in the `browser_page` rows; in the `supervisor` rows `evidence.observed_at`
is the time of the call. A thread that stopped checking is never reported as the last state it saw. A page thread
whose last check is more than 90 s old counts as hung, whatever it last saw, and the row of a hung page thread
applies. One that has not made its first check counts as hung 90 s after the service started (as built,
2026-11-17). And a repair counts only while the page thread is alive and its last check is no more than 90 s
old: the page thread is the only one that repairs, so a thread that died or hung inside a repair reads `failed`,
and not `starting` for good. 90 s is three of the 30 s checks of a page that waits for a person (`logged_out` or
`challenge`, the slowest the checks ever are: Latency), so a slow check is not a hang. Nor is a long send: inside a
send's waits the page thread checks the tab once a second, so the heartbeat goes on while a reply is typed.

Nothing read as covering the chat on a healthy page, as far as it was tried (live, 2026-11-17): the page stayed
`ready` with the pointer resting on a row after a click, through a text send, and through the send-file dialog
and after it. A hover card, the emoji panel, a toast and the 转文字 menu were not tried.

No reload to use, in the two 60 s rows, means either that this hour's reload is already spent or that the page side
cannot reload the tab at all. The hour's reload may have been spent by an earlier run of the service: the budgets
outlive a restart (Repair). For `chat_not_rendered` it is always the second: the page side offers no reload for
it (Repair). In each case a page stuck for 60 s is `failed`, and the service does not wait for a reload that will
not come.

Repair (owner, 2026-11-16). The service repairs this much by itself, and no more:

- it re-attaches to the browser and reopens the chat tab whenever they are lost, and navigates a `wrong_page` tab
  back, at most 3 times until the page reads `ready` again;
- it reloads the tab at most once an hour, and only after `page_unreadable` has lasted 60 s. A `chat_not_rendered`
  page is not reloaded: it may be a challenge the selectors do not match (the reload, below);
- it restarts Chrome only when Chrome is dead: its process has exited, or its debug port does not answer;
- during `logged_out` and `challenge` it does not touch the page: no reload, no navigation, no click, no keystroke.

Once these limits are used up the state is `failed`, and the service waits for a person.

The owner's rule gives the limits no numbers. These are the implementer's (2026-11-16):

- re-attaching and reopening. One loss (the chat tab closed, or the connection to the browser dropped) is repaired
  in at most 6 steps, with waits of 1, 2, 4, 8 and 16 s between them: about half a minute. A step attaches over
  CDP again where the connection is gone, then finds the chat tab or opens the chat page in a new tab of the
  profile's own context. A repair has held once a pass of the page thread goes by with the tab in hand; a tab lost
  again before that makes it a failed step. With the 6 steps spent the page thread ends: the state is `failed`
  (`check_runtime`), and stays `failed` until a person restarts the service;
- the first attach. When the service starts and Chrome does not come up or cannot be attached to, or no chat tab
  can be found or opened, the same steps apply (implementer's choice, 2026-11-16): `starting` while they run,
  `failed` once they are spent, with the reason in `page.detail`. A launch that is refused before anything starts
  is not tried again, as in a restart (below): `failed` at once. The service serves through all of it: its tools
  answer from the index, and `douyin_account_status` says the state;
- the reload (final review, 2026-11-16; live, 2026-11-17). The final review held the reload back to
  `page_unreadable` until the main site's logged-out and challenge markers were recorded: a logout or a challenge
  the service could not tell would read `chat_not_rendered`, and a reload there would touch the page during a
  logout or a challenge, under the hands of the person at it. The first live session recorded half of that. A
  logged-out page is told now (Not provided, the login tool): a new profile read `chat_not_rendered` for 4 s and
  `logged_out` from then on, so it no longer reads `failed` while it waits for its login, as long as its dialog
  shows inside the 60 s. A challenge in a logged-in session was not seen on this page: the selectors are written
  for the creator-center page's widget of 2026-09-15, and whether this page's widget matches them is not known.
  So the tab is still reloaded for `page_unreadable` only. `chat_not_rendered` is never reloaded, whether
  something covers the chat or not: the page side reports `reload_available: false` for it, so it is `failed`
  once it has lasted 60 s (no reload to use, above) and waits for a person, and it is `ready` again as soon as
  the page reads so. The reload of a `chat_not_rendered` page that nothing covers is built and switched off (as
  built, 2026-11-17): a parameter of the page side, `reload_uncovered_not_rendered`, which is off and which no
  variable of the service sets. It stays off (ruled, 2026-11-17), and no longer waits on the first login. The
  half that is missing cannot be asked for: a challenge is recorded only when Douyin shows one. What the page
  side calls uncovered is less than it sounds: covering is tested on a rendered chat only, so a challenge that
  takes the chat's place, in markup the selectors miss, reads `chat_not_rendered` with nothing over it, and
  would be reloaded once an hour under the person clearing it. And the session showed no need of the reload: its
  two `chat_not_rendered` reads, 4 s before the login dialog and 13 s after a restart, cleared by themselves.
  The cost is the one already carried: a render that does stick reads `failed` after 60 s and waits for a
  person. The switch turns on with this file changed first, once a challenge has been seen on this page in a
  logged-in session and the selectors tell it;
- a `wrong_page` tab is navigated back once it has been away for 20 s, not sooner: a person at noVNC may have
  clicked over to another page for a moment. After a return that failed, or ended on another page (a redirect),
  the next one is not tried for 300 s. Returns are counted until the page reads `ready` again, not merely until
  the tab is on the chat page (final review; as built, 2026-11-17): a return that lands there counts as well, and
  holds nothing off. A logged-out chat page can load and then redirect to a login page, and with only the
  returns that did not land counted, that tab would be navigated back about every 20 s for as long as nobody
  logged in. After 3 returns the tab is not returned again. While it stays away the state is then `failed`
  (`check_runtime`), like any other limit used up: the page side reports its returns as spent (`returns_spent`),
  and the tab waits for a person. The count starts anew when the page reads `ready`, whether a return or a
  person's hand brought it there;
- restarting Chrome. Chrome is dead by two tests and no other: its process has exited; or, with the connection to
  it already lost, its debug port has not answered for 10 s while the process runs. A dead Chrome is restarted at
  most 5 times in 600 s, which is wechat-heron's client restart budget (`06-contracts-runtime.md`), and each later
  restart in that window waits longer after the one before it (2, 4, 8, 16 s). A restarted Chrome whose debug port
  does not answer within 20 s is stopped, and has used one of the 5. At the limit the state is `failed`. Two cases
  are never restarted. A Chrome the service did not start, one that already answered on the debug port when the
  service came up, is attached to and never started, restarted or stopped. And a restart that is refused before
  anything starts (the profile is held by another live Chrome, or its lock names another host) gives up at once:
  trying again would find the same;
- the two budgets outlive the service (as built, 2026-11-17). The time of the tab's last reload, and the times of
  the Chrome restarts still inside the 600 s window, are kept in the index's `meta` and seed the budgets at the
  next start. So a restart of the service, or of its container, does not begin them again: there is still one
  reload an hour and 5 restarts in 600 s, counted across it. Kept in memory alone, a restart within the hour had a
  fresh reload, and a crash loop that took the service down with Chrome had five more restarts each time it came
  back. Each time is written before the reload or the restart it counts, so a service that dies in the middle of
  one has still spent it. When the index cannot keep a time, that is logged and the repair goes on: the page is
  stuck or Chrome is dead now, and the budget still holds for that run. A kept time that lies ahead of the clock,
  which was set back since, counts as now. The Chrome the service launches when it starts is a first launch, not
  a restart: it is not counted and uses none of the 5;
- a hung renderer has no repair. A tab whose renderer hangs while Chrome's process runs and its debug port answers
  is not dead by those two tests, so nothing restarts it. The page thread's read of the tab does not return, its
  heartbeat stops, and 90 s later the state is `failed` (the row of a hung page thread), for a person.

Restarts and reloads are counted, and every repair action and its outcome is kept in the page history
(`douyin_get_diagnostics`). The counts there are of this run of the service; the budgets, above, are not.

Stopping. On SIGTERM the service ends within the 30 s that `docker compose stop` allows. It takes no new request
and gives the open ones a few seconds, starts no send, and stops the Chrome it started: Chrome is asked first, so
the profile's databases are flushed, and is killed only if it has not exited 10 s later. `state` reads `stopped`
meanwhile. A send that is being typed is waited for a few seconds and no longer; its job is found `running` at
the next start and ends `unknown` with cause `executor_interrupted` (`douyin_send_text`). In the container the
parts stop in the reverse of the order they started in, each one gone before the next is told (as built,
2026-11-17): the service first, which has up to 20 s and is then killed, and only after it has exited the
display parts (noVNC, the audio sink, the window manager, the X server), each with up to 2 s. Chrome flushes its
profile through the display, so a display stopped in the same instant as the service would leave the profile as
after a crash: the last cookie writes lost, and Chrome's restore bubble at the next start. Live, 2026-11-17:
after `docker compose restart` the account read `ready` 58 s later, still logged in, with one tab, an ordinary
window and no restore bubble; the entrypoint had removed the profile lock the stopped container left.

A `challenge` is a verification Douyin puts on the screen for a person to clear: its bot-verification widget, or
its second verification (身份验证), the panel a login from a new device ends in (Operator access). It is not a
restriction of the account, but it suspends all work until a person clears it, and `AccountState` is a closed
enum in wechat-heron's contract, so it maps to `restricted`. The second verification is one by ruling
(2026-11-17, after the live login, where it read `logged_out`): an element whose class holds `second_verify_` or
`uc_verification_component` reads `challenge` when it is visible, as the widget does, and never by being in the
page. In a login it outranks the dialog beneath it, so from the scan until the code is in the account reads
`restricted` with `complete_security_verification`, which is what is asked of the person then, and no longer
`scan_qr`. In a logged-in session, where it has not been seen, the same panel would lie over the chat and read
`chat_not_rendered`, then `failed` with `upgrade_adapter`: a page change, which it is not. The page is touched in
neither state. A bot-verification widget has still not been seen on this page: its selectors are written for
the creator-center page's (Repair, the reload).

## `douyin_list_chats`

Same input and output shape, with these meanings:

- `conversation_id` is the fan's `secUid`, the same in both directions. `kind` is always `"direct"`.
- `display_name` is the fan's nickname. `remark` is null.
- a new `stranger: boolean`: Douyin's own flag on the conversation (`isStrangerConversation`). Unverified (live only):
  whether stranger conversations render in the roster douyin4u reads. Measured 2026-11-16: no separate 陌生人 entry
  was visible, and all 10 conversations sat in the main list, each `stranger: false`. That is inconclusive: the
  account may simply have had no stranger conversations. The test account of 2026-11-17 showed the same: 10
  conversations, every one rendered in the roster, none a stranger's. A fan behind an entry the service does not
  open is neither read nor sendable.
- the index holds the conversations the page has rendered since the service began. Douyin has no address book behind
  the page, so a fan who never appeared on screen is unknown.
- `sendable` is true only while the fan's row was on screen at the last roster read, because douyin4u can open a
  conversation only through its visible row. A known fan scrolled off screen has `identity_status: "stale"`,
  `sendable: false`, `not_sendable_reason: "TARGET_UNVERIFIABLE"`. The roster is read every scan tick (2–5 s), and not
  during a send, which can take minutes (Latency), or while the page is not `ready`, when the last value stands.
  A caller never caches it, and a send checks the row again when it starts. The last roster read is one of this
  run: what an earlier run saw on screen does not carry over a restart. From the service's start until its first
  roster read no conversation is on screen, so every known fan is `stale` and not sendable, and a send to one is
  rejected with `TARGET_UNVERIFIABLE` (`douyin_send_text`). `sendable` says that the row is on screen, and no
  more: a send to a `sendable` fan is refused all the same while the conversation holds messages the index has
  not read (`douyin_send_text`, the unread check).
- `identity_status` is otherwise `"verified"`: the id is read from the row's own conversation object, not guessed from
  a name.

## `douyin_list_messages`

Same input, same cursor semantics, same `Message`, with these changes:

- a new input `wait_ms?: integer = 0` (0..30000): with `direction: "forward"`, the call returns as soon as a message past
  the cursor that matches the call's filters is indexed, or when the budget ends with an empty page. With
  `direction: "backward"` it is ignored. This is how the agent learns of a new message without a server push, which
  the stateless transport does not have. Measured 2026-11-16: the roster's last message changed 0.3–1.0 s after
  Douyin's `createdAt`, with no conversation open.
- reading is roster-first (owner, 2026-11-16). The roster's `lastMessage` carries `serverId`, `indexInConversationV2`,
  `createdAt`, `type`, `content` and `ext` with no conversation open, and `indexInConversationV2` rises by exactly 1
  per message (measured 2026-11-16 on 19 consecutive messages of one conversation, the account's own and the fan's;
  `indexInConversation` rose by 10000). Live, 2026-11-17: after a conversation's #221 the service's two lines and
  its image were #222, #223 and #224, so the account's own image counts one like a line. A recall, a like on a
  message, a system tip, a hello card and a new conversation's first number are still not seen. So a newest
  message whose number is the fan's position plus 1 has nothing before it, and is indexed from the roster with
  nothing opened. The service opens a conversation only for:
  - a burst: the number is more than 1 past the fan's position, so messages sit before it that the roster does not
    show. A fan with no position yet counts as one, unless the roster's message is itself history (first sight,
    below): then it becomes the fan's position and nothing is opened;
  - a voice note: a fan's transcript needs two clicks on its bubble (`type`, below). The roster rule does not ask
    whose note it is: the account's own opens its conversation as well, and is delivered there with no click.

  It opens one only during the creator's active hours, a window in the service's configuration
  (`DOUYIN4U_ACTIVE_HOURS`; unset: no conversation is opened, fail closed). Outside the window those messages wait:
  the roster's newest message is never indexed ahead of the ones before it, so a conversation keeps its order. The
  reason: opening a conversation within seconds at any hour is a tell, and may show the fan 已读 (unverified on the
  web page). While those messages wait, no send to that conversation is taken (`douyin_send_text`, the unread
  check), so the window should cover the creator's whole waking day (Configuration, The active hours). A read that
  succeeded holds nothing off: no wait stands between it and the next time the scan opens that conversation. After
  a read that failed (the click did not open the conversation, or the read did not bring it up to date) the scan
  leaves that conversation alone for 60 s, a backoff, so a failure does not turn into a click every tick. The
  conversation that is already open is read as before, and stays read while a send types into it (Latency). A
  fan's voice note that arrives there during a send waits for the send to end: its transcript needs the clicks on
  its bubble and on 转文字, and nothing is clicked in mid-send. Its wait before the right click starts when
  reading resumes after the send, not when it arrived, and its 10 s for the transcript at that right click
  (`type`, below). Until it is delivered nothing behind it in that conversation is.
- `IndexStatus.source_kind` is `"browser_page"` (extends the open `SourceKind` enum); `backfill` is `"unknown"` with a
  note: after downtime the service delivers what the page still shows beyond each fan's persisted position, and
  nothing older. The messages it could not show are counted, in `gap_before` (a gap, below).
- first sight (owner, 2026-11-16): for a fan with no persisted position, the service delivers every message whose
  Douyin `createdAt` is at or after the first-sight clock. The clock starts at the service's first logged-in read:
  the first time it reads the chat page as `ready` (owner, 2026-11-16: "First logged-in read", chosen over "First
  process start"). That time is stored once, as `first_start_ms` in the index's `meta`, and is never moved: not by
  a restart, a logout or a later login. So a new fan's first message is delivered, and so is what they sent while
  the service was down after that read. Until the clock exists nothing is delivered as new: what fans sent before
  the first login is history, however long the service had been running by then. Older messages, and any without a
  time, are history and are never delivered. The rule reaches as far as the panel shows: when the oldest message it
  shows is itself new, the ones before it were not checked, and `gap_before` says how many (a gap, below).
  Live, 2026-11-17: before the login the new index's `meta` held its chat host and nothing else, with no chat,
  message, job or position; after it, `first_start_ms` was the time of the first `ready` read, to the millisecond.
- a gap (implementer's choice, 2026-11-16). The panel of an open conversation renders a window of it, about 19
  messages (measured), not all of it. A gap is the oldest message the panel shows being more than one past the
  fan's position: messages sit between the two that the panel does not show. Usually the panel has not loaded yet,
  so the service waits the gap out, for at most two complete reads of that conversation (a complete read took in
  every row the panel showed). If the gap is still there, the service delivers the messages the panel shows and
  moves the position past them; what sat in the gap is behind the position from then on, and is not delivered
  later. The first message delivered that way carries a field added to `Message`, `gap_before: integer`, the
  number of messages before it that were not retrieved:
  - with a position it is exact: the number of the oldest message shown, minus the position, minus 1;
  - at first sight there is no position. When the oldest message the panel shows is itself new (first sight,
    above), the messages before it were not checked, and `gap_before` counts them: that message's number minus 1.
    This is an upper bound, since some of them may be history.

  `gap_before` is absent from every other message. The reason for the rule: a burst longer than the panel's window
  would otherwise stall its conversation for good, with nothing past the gap ever indexed and the conversation
  clicked open again every 60 s of the active hours.
- an inbound message is recorded when the page shows it, once, by Douyin's message id. A burst keeps its order.
  A row of the panel that has no ids yet, a bubble the server has not acknowledged, stops the read before it: the
  rows before it are read, and the position never moves past a message that could not be read. One such row is
  skipped instead (as built, 2026-11-17): a bubble of the account's own that the page marks 「发送失败」. It never
  gets ids, so waiting for it would hold back every message after it for as long as it stays on the panel. It is
  counted in the service's log, and it is no message in the index. What a failed bubble carries on the real
  page is live only (`ROADMAP.md`, 10k's gate): none was seen on 2026-11-17. A bubble still being sent was: a
  text line's had no ids when it confirmed its line and had them at the read 1.9 s later.
- the account's own messages are recorded too, as `direction: "outbound"`. Two more fields are added to `Message`:
  - `origin: "api" | "other_device" | "unknown" | null`: who put an outbound message there. An inbound message
    carries `origin: null`. The service keeps a ledger of what it sends through `douyin_send_text` and
    `douyin_send_media`: one ledger line for every line and every image it puts on the page, with the bubble's
    server id when the page already shows one. A text line's is written as soon as the line's confirmation has
    ended, whether its bubble showed or the 2.7 s ran out, and before the page thread reads the conversation again
    (Latency, Rules); an image's is written right after the click on 「发送（1）」. So a line whose Enter was pressed
    and whose bubble never showed, an unconfirmed line, is in the ledger too: when its message does show, it is
    matched like any other and reads `api`, not `other_device`. A line the page refused, which the composer kept,
    has no ledger line: it never left. An outbound message is:
    - `api` when a ledger line of its conversation matches it: by server id, or else by equal text once both are
      reduced to letters and digits (`alnum_only`, the comparison the composer check uses), with the ledger line
      written within 5 s of the message's time (`sent_at`), on either side of it. When the message has no time of
      its own (`sent_at` is null), the time the service ingested it stands in for it in that window. The window
      keeps another message with the same words, an older one or a later one, from passing for the line just sent,
      and one ledger line matches at most one message. Text that reduces to nothing never matches by text. No line
      of the service's own reduces to nothing: a line with no letter or digit (emoji only, 「？？？」) could never be
      matched to its message, so it is refused at submission (`douyin_send_text`; final review, 2026-11-16). An
      image is not compared as text, and its window is wider (final review, 2026-11-16). Its ledger line matches
      the conversation's oldest own image message (Douyin type 27) that no ledger line has matched yet and whose
      time, taken as above, is from 5 s before the click on 「发送（1）」 to 120 s after it. An upload takes its time
      (the live send of 2026-11-16 was still 「发送中」 at 6 s), and the message's time is not the click's: live,
      2026-11-17, over a network of 70–400 KB/s, a small image's `createdAt` was 11.5 s after the click, and the
      message read `api`. Held to 5 s, it would have read `other_device`, and the agent would have stood down on
      its own image. The cost is accepted: an image the creator sends that fan from their phone inside those
      120 s, while the service's own upload failed, reads `api`. Live, 2026-11-17, for text: `createdAt` is epoch
      milliseconds on panel and roster messages alike, and a plain line and a line with an emoji each read `api`,
      their `createdAt` 1.5 s and 1.9 s after the service saw the bubble by the container's clock, which ran
      about a second slow;
    - `other_device` when no ledger line matches and the message was made while this process was recording its
      sends, that is since it started. The service did not send it, so someone else did: the creator, from another
      device logged into the same account, such as the Douyin app on their phone; Douyin syncs it into the web
      conversation. A message a person types in the container's browser through noVNC is in no ledger either, so it
      reads `other_device` too, which is right: a person answered;
    - `unknown` otherwise: no ledger line matches, and the message was made before this process started or carries
      no time, so the service cannot tell who sent it.

    The agent stands down on `other_device` (v1's takeover rule): the creator answered that fan themselves. It
    stands down on `unknown` too, treating it as the creator having replied (owner, 2026-11-16; fail closed). The
    service backs the stand-down where the agent cannot see in time (final review, 2026-11-16): it takes no send
    to a conversation it has not read up to date, and it does not type a queued job once someone else has answered
    that fan (`douyin_send_text`: the unread check, and Jobs).
  - `self_only: boolean`: Douyin stored the message as visible to its sender alone, so the fan never received it. It
    can turn true after the send job finished; this is the only delivery signal there is. It only ever turns true:
    a later read of the page that shows the message without the flag does not clear it. The change is made in
    place. The message keeps its `seq`, so it does not move in cursor order; it is not delivered a second time;
    and the change wakes no call waiting in `wait_ms`. So a forward cursor never shows it: a caller sees it by
    reading that conversation backward. It turns true across a restart as well (as built, 2026-11-17): a message
    of the account's own that an earlier run indexed without the flag gets it when a read of its conversation
    shows it flagged, if the message was made at or after the first-sight clock (first sight, above). What is
    older is history, which the index does not hold, so there is nothing to flag; and a message with no time
    counts as history here, so its flag is not recorded after a restart.
- `type` is `"text"`, `"voice"` or another value of the open enum. For `"voice"`, `text` is Douyin's own 转文字
  transcript, or `null` when there is none, and `type` alone tells the agent the text came from speech. The audio
  is not exposed: it is fetchable (a signed CDN URL, M4A, seen 2026-11-16), but nothing asks for it (user: 「语音直接还沿用官方的转文字」,
  「mcp只需要知道这是由语音转的就可以」). The message's own `ai_audio_text` field stays empty until 转文字 is clicked on
  the bubble, and the page has no button for it: 转文字 is an item of the menu a right click on the bubble opens.
  So the service asks for a transcript as a person does (as built, 2026-11-17, douyin4u `a546d80`):
  - a fan's voice note is right-clicked 0.9–4 s after the first read that showed it on a page that may be
    clicked (the page `ready`, that conversation open, no send in progress). The menu is looked at for 0.2–1 s,
    and then 转文字 is clicked. Both clicks are the browser's own, each after a pointer's path and with the button
    held (`douyin_send_text`, the input shape), so the page's `contextmenu` and `click` read `isTrusted: true`.
    Before this both were dispatched from script, in the very read that first showed the note;
  - both clicks are guarded: the page must be `ready` and that conversation open before the right click, and
    again before the click on 转文字. When the second check fails nothing more is done, and the menu is left as
    it is. A menu that does not offer exactly one 转文字 within 1.5 s is closed with Escape and nothing in it is
    clicked: 撤回 and 删除 sit in the same menu. A click that failed is not tried again;
  - the note is held until its transcript shows under the bubble, and nothing behind it in that conversation is
    delivered before it. 10 s after the right click the wait gives up, and the note is delivered with
    `text: null`. Until this build the 10 s counted from the read that first showed the note;
  - the account's own voice note is never clicked (review 2026-11-16). It is delivered at once, with
    `text: null`, so what the creator said in one does not reach the agent. Until this build it was transcribed
    like a fan's.

  Whether the right click also brings up Chrome's own context menu on the container's screen is live only
  (`ROADMAP.md`, 10k's gate). `sender.source_id` is the fan's `secUid`, or null for the account itself. `sent_at`
  is null when the page gave no time.
- an image (Douyin type 27) is `type: "image"`, `text: null`, and one attachment
  `{ media_id, kind: "image", filename: null, original_availability: "referenced" }`. `media_id` names the message's
  image for `douyin_fetch_media`.
- each `Message` carries `timings: { seen_at, indexed_at }` (ruled 2026-11-29, `ROADMAP.md` row 11), epoch
  milliseconds by the service's clock: when the service first read the message on the page, and when it was stored.
  With Douyin's `createdAt` they time a message's way in, from Douyin to the page and from the page to the index. A
  message indexed before the field existed has both `null`.

## `douyin_fetch_media`

Input `{ account_id?, media_id: string, variant?: "original" | "large" | "thumbnail" = "large", inline?: "auto" | "never" = "auto" }`.
`data` is `{ media_id, variant, image: ImageRef }`; the image block is attached under the usual `inline` rule.
`ImageRef.mime_type` adds `"image/webp"` and `"image/gif"`. `ImageRef.download` is wechat-heron's media route,
`GET /v1/accounts/{account_id}/media/{media_id}/content?variant=`, with this tool's variants; it fetches and decrypts
per request and stores nothing. It does not support Range: a download is always the whole image (Fake-page mode and
HTTP routes).

Douyin stores an IM image encrypted. Each variant's URL (signed CDN, `p*-sign.douyinpic.com`) returns
`nonce(12) || ciphertext || tag(16)`, AES-256-GCM, and the key is the message's `resource_url.skey` read as hex
(verified 2026-11-16 on two images: every variant decrypted). On those two, `original` was the JPEG the sender sent,
exactly `data_size` bytes, and `large` (about 60 KB) and `thumbnail` were WebP. `large` is the default because it is
what a model needs to see the picture. The service decrypts and verifies the GCM tag, and never returns undecrypted
bytes. It does not hold a variant to a format: decrypted content is accepted when it is a JPEG, PNG, GIF or WebP
image, whichever variant was asked for, and `ImageRef.mime_type` says which it is. `original` must also be exactly
`data_size` bytes.

The URLs are signed and expire. Nothing is fetched until a caller asks, and nothing is archived. A fetch fails as
follows, from the tool and from the download route alike:

| What happened | Error |
|---|---|
| the URL is not from an allowed source (below: `https` on a host that ends in `.douyinpic.com`, and in fake-page mode the fake page's own host and port too, over `http` or `https`), or the answer is a redirect | `MEDIA_VERIFICATION_FAILED`, `check: "source"`: the service fetches from nowhere else |
| the source answers 4xx: the URL no longer answers | `MEDIA_EXPIRED` |
| the source answers 5xx, or the network fails | `RUNTIME_UNAVAILABLE`, `component: "media_cdn"`, `reason_code: "http_<status>"` for a 5xx and `"network_error"` otherwise, retryable: the image is neither expired nor damaged |
| the body ends before the `Content-Length` its answer declared: the connection closed early | `RUNTIME_UNAVAILABLE`, `component: "media_cdn"`, `reason_code: "network_error"`, retryable. A body cut short is a network failure, never a damaged image, however few bytes arrived |
| every fetch worker is taken by an earlier fetch (below) | `RUNTIME_UNAVAILABLE`, `component: "media_cdn"`, `reason_code: "workers_busy"`, retryable, answered at once |
| the body is longer than the cap for its variant (below) | `MEDIA_VERIFICATION_FAILED`, `check: "size"` |
| the body arrived whole and is shorter than 28 bytes: no room for the nonce and the tag | `MEDIA_VERIFICATION_FAILED`, `check: "incomplete"` (wechat-heron's vocabulary) |
| the GCM tag does not verify, or the key is not a usable one | `MEDIA_VERIFICATION_FAILED`, `check: "hash"` |
| the decrypted bytes are none of the four image formats, or `original` is not `data_size` bytes | `MEDIA_VERIFICATION_FAILED`, with wechat-heron's `check` for each (`content_type`, `size`) |
| the fetch has not ended within 15 s | `OPERATION_TIMEOUT`, retryable (Latency) |

`MEDIA_VERIFICATION_FAILED` is a job's error in wechat-heron and has no HTTP status there. Here a fetch is not a
job, so the tool returns it at once and the download route answers it with HTTP 502: the bytes came from upstream
and cannot be trusted. The other codes keep CON-ERR's statuses.

The service fetches the URL itself, outside the browser and with no cookies, so a fetch never touches the page or the
page thread. Measured 2026-11-16: the CDN answered a `urllib` GET with no cookies with 200 and the encrypted bytes, as
it had answered a fetch without credentials from the page.

Fetches run on 4 worker threads of their own, apart from the 2 a screen grab uses (`douyin_get_screenshot`), so a
hung fetch never holds up a grab, nor a hung grab a fetch. At most 4 fetches run at once. A worker stays taken
until its fetch returns, not until its caller stops waiting: a fetch that ran into the 15 s limit still holds its
worker until its thread gives up, which it does on the same budget. While all 4 are taken, by fetches in progress
or by ones that hung, a further fetch is refused at once, from the tool and from the download route alike:
`RUNTIME_UNAVAILABLE`, `component: "media_cdn"`, `reason_code: "workers_busy"`, retryable. It is not queued: in a
queue behind hung fetches it would only wait for its own `OPERATION_TIMEOUT`.

With the real chat URL it fetches from Douyin's image CDN and nowhere else, and in either mode it reads no more than
an image can be (implementer's choice, 2026-11-16). The URL and the key arrive inside a message, which its sender
composes, and the fetch runs inside the container, next to Chrome's debug port. A code review found that the fetch
opened whatever URL a message carried (`file://`, loopback, a redirect's target) and read the answer without a
limit. So:

- with the real chat URL, only an `https` URL whose host ends in `.douyinpic.com` is fetched. The suffix is a
  constant in the code, not configuration. Any other URL is refused, and nothing is requested (`check: "source"`).
  Live, 2026-11-17: every host the page's images came from ended so (`p3`, `p26`, `p3-pc-sign`);
- in fake-page mode (the chat URL, `DOUYIN4U_CHAT_URL`, is not on Douyin's `www.douyin.com`: Fake-page mode and HTTP
  routes) the chat URL's own host and port is a source too, and for that host alone plain `http` is accepted. The
  fake page serves its own encrypted test images, which is what lets ROADMAP row 10's image clause pass from a clean
  `docker compose up`. No setting names a media host: the one added source is the host the service is already told
  to drive, and a service behind the tunnel never has it (Remote access);
- a redirect is refused the same way, never followed, in both modes;
- the body is read up to a cap, in both modes: `data_size` + 28 bytes for `original` (the 12 of the nonce and the 16
  of the tag around exactly `data_size` bytes), and at most 8 MiB otherwise: for the other variants, and for an
  `original` whose message gives no `data_size`. A longer body is refused (`check: "size"`), and nothing of it is
  decrypted.

## `douyin_send_media`

Input as `douyin_send_text` with `text` replaced by `media_id: string` (a file uploaded through wechat-heron's upload
contract, `04-contracts-http-auth.md`; binary never travels in an MCP input), image types `.jpg`, `.jpeg`, `.png`,
`.gif` only: the upload route takes nothing else (Fake-page mode and HTTP routes). It is a job like a text send, the
image being its one line. Its `result` when `locally_confirmed` is a text send's plus `method_used: "file_input"`,
where wechat-heron's values are `"attachment_picker"` and `"clipboard_image"`. The composer has a hidden
`input[type=file]` (accept `.jpg,.jpeg,.png,.gif,.mp4`, seen 2026-11-16), so the file is set on it directly, never
through an OS file dialog.

The file is handed to Chrome by its path (as built, 2026-11-17). The driver attaches to the browser as a local
one (`is_local`: the debug port is on the container's own loopback, so the driver and Chrome share a file
system), and Chrome opens the file itself, so the page's `change` event is the browser's own
(`isTrusted: true`). Attached any other way, the driver reads the file, builds it in the page and dispatches
`input` and `change` from script (`isTrusted: false`), which a page can report. The driver also leaves Chrome's
defaults as they are (`no_defaults`): no focus emulation, no emulated media and no download interception on the
profile's own context. The file Chrome is handed is the upload's stored one, so the stored file's name is the
name the page sees, not the name it was uploaded under. This was read back on the fake page, and live on
2026-11-17 with the service attached: the file input's `change` read `isTrusted: true`. With no focus emulation
and nobody watching through noVNC, the page still read `document.hasFocus()` true and `visibilityState`
`visible`. And the name Douyin's uploader saw was the stored file's, which was `<sha256>.<ext>` then: the 64 hex
digits of the file's own SHA-256, for an upload that came named `gradient.png`.

The name the page sees (ruled, 2026-11-17, after that send). It is `image.jpg`, `image.png` or `image.gif`, by
what the content is, and never anything else. A name that is the hash of the file's own bytes is one no person's
file has, and one that whoever holds the bytes can check. So an upload is stored under that constant name, in a
directory named by its SHA-256, and Chrome is handed that file by its path, as before. The name the upload came
with (`X-Heron-Filename`) is not used either. The caller is a program, and its name for a file can say so (a
temporary name, a tool's name): a test of whether a name is plausible can catch a hash and cannot catch a word,
so no string of the caller's is put in front of Douyin (fail closed). A made-up camera or screenshot name was
the other choice, and it carries a made-up time, which the picture's own data can contradict: its EXIF time, and
the file's modification time, which Chrome gives the page as well. `image.<ext>` claims nothing. It is the name
Chrome gives a picture pasted from the clipboard (`image.png`), and an ordinary one anywhere. The cost is
accepted: every image the account sends from this browser has the same name. Nothing is sanitized, since nothing
of the caller's reaches the page or a path: the upload route's check of `X-Heron-Filename` stands as it is, and
that name stays in the upload's record and in the route's answer. An upload stored under the old name is not
sent: its `media_id` reads `MEDIA_EXPIRED` at submission. Live, 2026-11-17 (douyin4u `98b4531`, the test
account): uploaded as `agent-photo-0002.png`, a second, different image showed as `image.png` in the send-file
dialog, arrived like the first (`origin: "api"`, its own message after the burst's text lines) and was confirmed
12.7 s after its click, with no `unknown` on the way (the image's 30 s wait, Latency).

The upload must still be kept when the send is submitted. An upload past its `expires_at`, the time the upload
route's answer gave, or one whose file is gone, is rejected at submission with `MEDIA_EXPIRED`, and no job is made.

The page's flow, verified by one live send on 2026-11-16 (to a conversation the user picked) and walked by the
service itself on 2026-11-17:

1. The file is set on the image button's hidden input (the first `input[type=file]` in the composer; the second is
   the upload component's replace input).
2. A send-file dialog opens, titled 「发送给 <nickname>」 (the nickname as shown, emoji included), with the file, an
   optional caption box and 「取消」 / 「发送（1）」. Before the file is set, and again before 「发送（1）」 is clicked,
   the open conversation's `secUid` must equal the target; the dialog title is a second check, compared on letters and
   digits only. Either mismatch cancels the dialog and fails the job with `TARGET_VERIFICATION_FAILED`. The caption
   stays empty. An image send that stops before its click on 「发送（1）」, whatever stopped it, closes the send-file
   dialog it opened (final review, 2026-11-16). A dialog left open would fail every text send at the composer, on
   a page that still reads `ready`, and the file would be set a second time on the open dialog when the job ran
   again. One case waits: a send stopped because the page is no longer `ready`, a logout and a challenge among the
   reasons, clicks nothing at that moment, since such a page is not touched (Repair, Provider invariants). Its
   dialog is closed once the page reads `ready` again, before anything else is clicked or typed there. And an
   image send closes a send-file dialog it finds open before it sets its file (as built, 2026-11-17), so a file
   is never set a second time on an open dialog. Live, 2026-11-17: the title was 「发送给 」 and then the
   roster's title, for a name that ends in an emoji; a long name and a remark name were not on the account.
3. Clicking 「发送（1）」 puts an image bubble in the panel marked 「发送中」, with no server id yet. The click
   is a pointer's, like the one on 「取消」 and every other click (`douyin_send_text`, the input shape).
4. Within seconds the message has a server id, Douyin type 27 (an image message, not a file), and the marker is gone:
   that is `locally_confirmed`. A 「发送失败」 marker is `SEND_REJECTED_BY_CLIENT`; neither within the deadline is
   `OUTCOME_UNKNOWN`, reconciled from the index (`douyin_send_text`, Jobs). The deadline is an image's own: 30 s
   after the click (ruled, 2026-11-17), where a text line's is 2.7 s. The final review had kept it at 2.7 s,
   because only the page thread can read the page, and held for an upload it stops every read and every other
   send. The live send showed what that bought (2026-11-17, a small image over a network of 70–400 KB/s): the
   page showed no delivered bubble inside the wait, the job ended `unknown` (`OUTCOME_UNKNOWN`, cause
   `confirm_timeout`) about 4.5 s after the click, the message's `createdAt` was 11.5 s after the click, and
   reconciliation confirmed the job 9 s after it had ended, with no duplicate. So at 2.7 s the ordinary end of
   an image job was an error that is not retryable, which turned into success seconds later, and the agent would
   have had to learn to disbelieve it. An upload that failed after the 2.7 s was never told as failed: its job
   stayed `unknown`. And the page thread, let go in mid-upload, was free to open another conversation under the
   upload, or to type a line queued behind the image, which could then arrive ahead of it. 30 s is a bound, not
   a fixed wait: the job is confirmed the moment the bubble has its id, and refused the moment it is marked
   failed. At the most it holds the page thread about as long as a reply of two lines does (Latency), and it
   leaves room over the 11.5 s measured on a slow network. The wait is plain, as a line's is: nothing else is
   read during it and the tab is not checked, which stays well inside the 90 s after which a page thread counts
   as hung (`douyin_account_status`). A fan's line that arrives meanwhile comes after the image's bubble on the
   panel, and a read stops at a bubble without ids (`douyin_list_messages`), so reading during the wait would
   deliver nothing sooner. An upload that outlasts the 30 s ends `unknown` as before, and the matching still
   allows for it: the image's ledger line matches its message up to 120 s after the click (`origin`, under
   `douyin_list_messages`), and the job is confirmed whenever that message is indexed, after reconciliation has
   read `inconclusive` too (`douyin_send_text`, Jobs).

## `douyin_send_text`

Input as in `wechat_send_text`, except there is no `input_mode`: Douyin's composer takes key presses shaped and
timed as a person's, and a pasted whole reply would be a stronger automation signal than the typing it replaces.

The input shape (milestone 10i's step S27; as built, 2026-11-17, douyin4u `a546d80`). Every key and every click
is the browser's own input, sent over CDP, so the events the page sees read `isTrusted: true`, with the one
exception below. None is dispatched from script. Before this only the timing was a person's: a Chinese character
reached the page as a text insertion with no key or composition events, a key or a button came up in the
millisecond it went down, and a click landed on an element's exact centre after one pointer move (review
2026-11-16).

- Chinese is typed as a pinyin IME delivers it. Han characters go in 1 to 4 at a time, mostly 2, and each such
  chunk is one composition. Every pinyin letter is a key whose keydown the page reads as "Process" (keyCode 229)
  and whose keyup names the letter, and the composition grows with it (`compositionstart`, then a
  `compositionupdate` for each letter). A commit key ends it with the characters (`compositionend`): Space, or
  about one time in eight a digit, as for a candidate that is not the first. The pinyin comes from a fixed table,
  one reading for a character.
- A Chinese punctuation mark is one IME key, with Shift where the mark takes it.
- ASCII letters and punctuation are typed in the IME's English mode, which a tap of Shift switches to and back
  from. A capital holds Shift. A digit and a space go through in either mode.
- An emoji, like any character no key makes, is inserted without a key, as a picker inserts it.
- Every key is held for a sampled dwell (about 95 ms; 40–200 ms): Enter, Backspace and the select-all that
  empties the composer among them. Shift goes down a beat before its key and comes up a beat after it.
- A click follows a pointer path: from where the pointer last was, along a curved line at an eased speed (slow
  away, fast in the middle, slow in), to a sampled point inside the element, never its exact centre. The pointer
  settles there, and the button is held for a sampled dwell (about 105 ms; 50–250 ms). A roster row, the
  composer and the send-file dialog's buttons (`douyin_send_media`) are clicked this way, and so are a voice note
  and its 转文字 (`douyin_list_messages`). A point that something else lies over is never pressed: a row, the
  composer or a dialog button is aimed at again a beat later, three tries in all, and then the click fails.
- The composer is clicked only when it does not hold the caret. A line's Enter leaves the caret there, so the
  later lines of a reply are typed without a click. The first key follows such a click by 0.2–1 s.

The one event that is not trusted is `compositionend`: Chrome dispatches it itself, and it reads
`isTrusted: false`. A real IME's commit is believed to go through the same call in Chrome and so to read the same;
that is not verified (live only: `ROADMAP.md`, 10k's gate). The IME is emulated through CDP, not run. A
composition's text is the pinyin with an apostrophe between syllables ("ni'hao"), as the common Windows IMEs show
it, and a Linux IME may show it otherwise (live only, the same gate). All of this was read back on the fake page,
in Chromium, and on Douyin's page with the service attached (live, 2026-11-17, counted by a passive listener
over two Chinese lines and an image): every pointer, mouse and key event, every `compositionstart`,
`compositionupdate`, `beforeinput` and `input`, and the file input's `change` read trusted, and each of the 6
`compositionend` read untrusted, as above. Douyin's own editor takes these composition events (live, the same
day): both lines, one with an emoji, read back in the composer as written and were sent. Had it not taken
them, the composer would not have held the line, the read-back would have stopped it
(`CONTENT_READBACK_MISMATCH`, the table below) and nothing would have been sent. None of it makes the automation
undetectable (`ROADMAP.md`, What douyin4u learned). What the shape costs in time is under Latency.

The tool, point by point:

- `text` is split into lines and each line goes out as its own message, in order. `lines_total` is the number of lines.
- every line must hold a letter or a digit, in any script: a Han character is a letter (final review, 2026-11-16).
  A line with none, such as an emoji-only line, 「？？？」 or 「。。。」, is refused at submission, and the whole call
  with it: `INVALID_ARGUMENT`, `details.reason: "no_text_to_match"` on the field `text`, and no job is made. The
  service knows a line of its own by its letters and digits (`origin`, under `douyin_list_messages`), so such a
  line could never be matched to its message: the message would read `other_device`, the agent would stand down on
  its own line, and the job would stay `unknown`. A caller puts an emoji on a line that has words.
- the job's `result` when `locally_confirmed` is
  `{ lines_total: integer, lines_sent: integer, confirmation: { level: "ui_observed", evidence: Evidence[], message_id: string | null }, delivery: "not_observable" }`.
  A line counts as sent only when it is on the page (an empty composer is not proof). A line the page cannot confirm,
  such as one entered while the panel cannot be read, is unconfirmed, never sent. `confirmation.message_id` is the
  last line's: the `message_id` that line's message has in the index, `null` until that message is ingested and set
  on the job's result when it is. `delivery` stays `"not_observable"`; a later `self_only: true` on the outbound
  message is what says it did not reach the fan.
- the job carries `timings` (ruled 2026-11-29, `ROADMAP.md` row 11), epoch milliseconds by the service's clock, each
  `null` until its stage is reached and never changed after:
  `{ queued_at, handed_at, started_at, lines: [{ first_key_at, enter_at, confirmed_at }], ended_at }`. `handed_at`
  is when the page thread took the job, `started_at` when `running` was written, `confirmed_at` when the line's bubble
  was seen (`null` for a line the page did not confirm), and `ended_at` when the job came to rest. `douyin_get_job`
  returns them with the job, in every state.
- a line is confirmed by its bubble (review 2026-11-16). After Enter the page thread polls the panel until a new
  bubble of the account's own shows the line; no fixed wait follows Enter. At 2.7 s it gives up, and the line is one
  the page did not confirm (the table below). The bubble has no server id at first (live, 2026-11-17: both
  lines' bubbles showed inside the 2.7 s, the second before it carried ids). The service records the id when
  it appears, at the latest on its next read of the conversation, and neither the next line nor the job waits for it:
  `confirmation.message_id` can still be `null` when the job is `locally_confirmed`. The sampled gap between lines
  stays.
- the job's duration is several seconds to a few minutes, not milliseconds (see Latency: about 8 s for one short
  line, over two minutes for ten lines of 15 characters). Every key is pressed and held as a person's, and the
  gaps between keys, the pauses and the waits between lines are sampled from distributions. `wait_ms` is a
  long-poll budget as in wechat-heron, and a job still `running` when it ends is normal: a reply of five
  15-character lines already takes longer than the 60 s a `wait_ms` can be.
- before each line's first keystroke, and again before its Enter, the page must be `ready` and the open conversation's
  `secUid` must equal the target. The same two things are checked inside a line as well (final review; as
  built, 2026-11-17). Once a second of the send's waiting the page thread reads the tab, and when it finds the
  page not `ready`, or another conversation open, the send stops there: at the next keystroke at the latest. The
  second counts every wait on the page, a key held down and a pointer on its way among them; the read itself
  falls in the send's own pauses (the reading pause, the gap before a line, the pause after the click into the
  composer, the gap after each key, the beat before Enter). So a stop comes between two keys: the key that was
  down has come up, and no further one goes down. Nothing more is done to the page: no key, no Enter, and what
  was typed of the line is not cleared, because a page that is not `ready` is not touched and a composer that may
  now be another fan's is not the service's to empty. The line is not sent: its Enter was never pressed, since
  from a line's Enter to its confirmation the page thread waits plainly (Latency, Rules). What was typed stays in
  the composer, the letters of a composition left open among it, until the next line the service types, which
  empties the composer before its first keystroke.
- submission checks are wechat-heron's, in that order, except: step 1 also refuses a text with a line that holds no
  letter or digit (above); step 4 has no client version; step 5 reads "the conversation's row was on screen at the
  last roster read, else `TARGET_UNVERIFIABLE`", a roster read of this run, so before the run's first one a send to
  any known fan is rejected this way (`douyin_list_chats`), and it goes on to the unread check (below), which
  rejects with `TARGET_UNVERIFIABLE` too; step 6 rejects with `ACCOUNT_RESTRICTED` while a challenge is up, and
  jobs already queued then stay queued until their deadline; the send cap below is the last check.
- the unread check (final review, 2026-11-16; fail closed). A send never goes into a conversation the index has
  not read up to date. The roster row carries the conversation's newest message number to the service (`last_seq`:
  the `indexInConversationV2` of the row's `lastMessage`). While that number is past the fan's position in the
  index, messages sit in the conversation that the service has not read: a burst or a voice note it has not opened
  yet, or will not open outside the active hours (`douyin_list_messages`). A fan with no position yet counts the
  same. One of those messages may be the creator's own answer from their phone, the `origin` signal the agent
  stands down on, and the agent cannot have seen it. So a `douyin_send_text` or `douyin_send_media` to that
  conversation is rejected at submission with `TARGET_UNVERIFIABLE`, `details.reason: "unread_messages"`, and no
  job is made. With this reason the error is `retryable: true`: the same call is taken once the index has caught
  up. The check runs again when a queued job is handed to the page thread, because messages arrive while a job
  waits, and it then reads a roster no older than the page's last time away from `ready` (Jobs).

How a send's outcome maps to a job. The provider records, for each line, whether Enter was pressed and whether a new
bubble confirmed it. A raised error counts as a failed step, and does not lose the count of the lines already sent.

| What happened | Job |
|---|---|
| every line confirmed on the page | `locally_confirmed`, as above |
| a step failed before the first Enter | `failed`: `TARGET_UNVERIFIABLE` when the row left the screen, `TARGET_VERIFICATION_FAILED` when the open conversation is not the target or the clicked row's panel did not show it within 3 s, `CONTENT_READBACK_MISMATCH` when the composer does not hold the typed line, otherwise `UI_STEP_FAILED` (`retryable: true` is for the caller; the service does not try again: Jobs) |
| Enter was pressed for the first line and the composer kept it: the page refused the line | `failed`, `SEND_REJECTED_BY_CLIENT` |
| a later line failed before its Enter, or was refused | `failed`, error `SEND_PARTIAL`, `details: { lines_sent, lines_total }`, not retryable. The lines already sent are on the fan's screen, so `retry_of` is refused unless `accept_duplicate_risk` is true; the caller may instead send the remaining lines as a new job. |
| Enter was pressed for a line and no new bubble confirmed it | `unknown`, `OUTCOME_UNKNOWN`, cause `confirm_timeout` (`adapter_error_after_commit` when the send raised), `details: { lines_sent, lines_total }`; reconciled from the index (Jobs) |
| the send started and the page side reported no outcome for it, or an outcome that leaves out a line the ledger holds for the job | `unknown`, `OUTCOME_UNKNOWN`, cause `adapter_error_after_commit`, `details: { lines_sent, lines_total }`. A line left out counts as unconfirmed, never as not sent; reconciled from the index (Jobs) |
| a logout or a challenge appears | before the first line's Enter: the send stops, at the next keystroke at the latest, and the job is `queued` again with `blocked_reason`; that run does not count as an attempt. No line went out, though part of the first may sit typed in the composer (the checks inside a line, above). After a line went out: `SEND_PARTIAL`, the line being typed not sent |
| the page thread is not running, or the page is up but not `ready` | the job stays `queued` with `blocked_reason` until its deadline. A job is handed to the page thread only while `page.state = ready`, and after the page was anything else only once the roster has been read again (Jobs). One handed over but not started is taken back when the page stops being `ready`. |
| the conversation holds messages the index has not read: its roster row's newest message number is past the fan's position (the unread check, above) | rejected at submission, `TARGET_UNVERIFIABLE`, `details.reason: "unread_messages"`, `retryable: true`, and no job is made. Found when a queued job is handed over: `failed` with the same error, and nothing is typed |
| a queued job is handed over, and an outbound message of its conversation whose `origin` is not `api` was indexed after the job was created | `failed`, `TARGET_UNVERIFIABLE`, `details.reason: "answered_elsewhere"`, not retryable. Nothing is typed. This is looked for before the unread messages of the row above, so a job both are true of ends this way (Jobs) |
| not started before `ttl_seconds` | `failed`, `JOB_EXPIRED`. It is withdrawn and never goes out later. |
| empty text or receiver | rejected at submission, `INVALID_ARGUMENT` |
| a line of the text holds no letter or digit (emoji only, 「？？？」) | rejected at submission, `INVALID_ARGUMENT`, `details.reason: "no_text_to_match"`. No job is made and no line goes out |
| the service or browser dies while typing; at the next start, a job found `running`, or `queued` with ledger lines | `unknown`, `OUTCOME_UNKNOWN` with cause `executor_interrupted`; reconciled from the index (Jobs; evidence `ui_message_observed`) |

A new error code is added to wechat-heron's `CON-ERR` set (open set): `SEND_PARTIAL`, Job, not retryable.

Jobs. A send job runs by wechat-heron's state machine (CON-SM-JOB), with these differences:

- `running` and the commit marker (`commit_attempted`) are written together, when the page thread starts the send,
  not when the job is handed to it. So a `queued` job with no ledger line has entered no line, and a job found
  `running` after a restart may have entered one: it becomes `unknown` (the table's last row) and is not queued
  again, so no reply is typed twice. A job found `queued` after a restart with ledger lines of its own has
  entered one too: the process stopped after the page thread entered a line and before `running` was written. It ends
  the same way, `unknown` with cause `executor_interrupted`, and is not queued again.
- a send that has started never ends as if nothing had been sent. When the page side reports no outcome for it, or
  an outcome that leaves out a line the ledger holds for the job (a line the page thread had reported as entered),
  the job ends `unknown`, `OUTCOME_UNKNOWN` with cause `adapter_error_after_commit`, never `failed`. The line left
  out counts as unconfirmed: it may be on the fan's screen.
- a job handed to the page thread and not yet started is withdrawn at its deadline (`JOB_EXPIRED`), on
  `douyin_cancel_job` (`cancelled`), and when the page stops being `ready` (it stays `queued`, and is handed over
  again once the page is `ready` and its roster has been read: the next point). A send that has started is not
  withdrawn (Latency, Rules).
- a job is handed over only on a fresh roster (final review; as built, 2026-11-17). Each time the page thread
  reports a state other than `ready` (a challenge, a logout, a repair, `starting`), the service hands nothing
  over, that job or any other, until the page thread has read the roster once more and that read is stored. The
  gate is shut from the service's start as well, until the run's first roster read. The two checks below read
  the stored roster and the index, and a roster from before a challenge says nothing of what arrived during it:
  without the gate, a job that waited out a challenge would be checked against that roster and typed. On a
  `ready` page the wait is short, since the roster is read every scan tick (2–5 s), and the job stays `queued`
  through it.
- two checks stand at every hand-over, before the page thread gets the job (final review, 2026-11-16; fail
  closed). Each ends the job `failed` with `TARGET_UNVERIFIABLE` before the send starts: nothing is typed, and no
  commit marker is written. They are made in this order, so a job both are true of ends by the first, the one
  that is not retryable (as built, 2026-11-17). Ended by the second, it would invite the caller to send again
  once the index had caught up: in a new job, made after that answer was indexed, which nothing at hand-over
  would stop.
  - answered elsewhere: an outbound message of the job's conversation whose `origin` is not `api`, so
    `other_device` or `unknown`, was indexed after the job was created. Someone answered that fan while the job
    waited. A job held back by a challenge, which the creator cleared and then answered the fan from their phone,
    is the case. `details.reason: "answered_elsewhere"`, not retryable: the agent reads the conversation and
    stands down, as on any such message (`origin`, under `douyin_list_messages`);
  - the unread check of submission, again: the conversation's roster row shows messages past the fan's position.
    `details.reason: "unread_messages"`, `retryable: true`: the caller may send again (`retry_of`) once the index
    has caught up.
- a hand-over that raises, the page side refusing to take the send, leaves the job `queued`, and the service waits
  1 s before it hands a job over again. It waits the same 1 s after the page side gives a send back without
  starting it. Neither is an attempt.
- `max_attempts` is 1. The service retries nothing behind the caller's back, `UI_STEP_FAILED` included: the job ends
  `failed` with that error, and its `retryable: true` tells the caller that sending again may work (`retry_of`).
- a logout or a challenge found before the first line's Enter puts the job back in the queue, and that run does
  not count as an attempt: no line was entered, so `attempt` and the commit marker are as they were before it.
  Part of the first line may have been typed; it stays in the composer, and the next line the service types
  clears it (the checks inside a line, above). After such a run the service hands nothing to the page thread, that job
  or any other, until the page state changes or 5 s have passed, whichever comes first. The page thread saw the logout
  or the challenge before the state the service reads showed it, and without the hold the job would be handed straight
  back while that state still read `ready`.
- reconciliation never ends in `failed`. A job left `unknown`, by a restart for one, becomes `locally_confirmed`
  once every one of its lines that the page did not confirm is seen in the index as the account's own message: a
  message matched to the line's ledger line, the way `origin` matches one (`douyin_list_messages`). Short of that,
  with its scheduled checks spent, reconciliation reads `inconclusive`: the job is still `unknown`, with
  `next_action: reconcile_job` on its error. `inconclusive` is not the end (final review, 2026-11-16): a job is
  confirmed whenever its message is indexed, after `inconclusive` as before it. A message can be indexed long
  after it was sent, an image's above all: its upload can outlast its confirmation (`douyin_send_media`), and its
  conversation may then wait unread. wechat-heron's `not_sent` needs a source that can show a line was not sent
  (`backfill: "supported"`), and the page is not one (`"unknown"`).
- the queue limit is wechat-heron's `HERON_JOB_MAX_QUEUE` at its default, 200 jobs (`QUEUE_FULL` with
  `details.limit`; no variable sets it here). It counts the jobs that still hold a place: `queued`, `running`, and
  `unknown` while reconciliation is `pending`. An `unknown` job whose reconciliation reads `inconclusive` does not
  count (final review, 2026-11-16), where wechat-heron counts every `unknown` job. No tool here resolves such a
  job, so each would hold its place for good, and 200 of them over the service's life would refuse every send
  with `QUEUE_FULL` on an empty queue.

A hard cap backs the agent's own rhythm layer: the service refuses a send beyond `DOUYIN4U_MAX_SENDS_PER_HOUR` or
`DOUYIN4U_MAX_SENDS_PER_DAY`. The cap counts messages: each line is one and an image is one, those sent in the window
plus those of queued and running jobs, and the count survives a restart. Over it: `QUEUE_FULL`,
`details: { reason: "send_cap", window, limit }`, with `retry_after_ms`. The cap is a backstop against a runaway loop,
not the limiter; reply timing belongs to the agent. With either variable unset no send is allowed at all, text or
image (fail closed): `UNSUPPORTED` (`capability: "send.text"`), not retryable, and `readiness.send.ready` is false.

## `douyin_get_screenshot`

Input `{ account_id?, inline?, retain? }`, with no `target`, `window_id`, `region` or `format`: the capture is always
the whole screen, as PNG. `data` is `wechat_get_screenshot`'s for its `target: "desktop"`:
`{ capture: CaptureMeta, image: ImageRef, clipped: false, occlusion: "not_checked" }`, with
`capture.kind = "screenshot"`.

The image is the container's X display: the whole screen, on which Chrome's window is maximized, and the screen noVNC
shows a person (Operator access). It is not the browser tab (implementer's choice, 2026-11-16; the review left the
source open until the CDN probe). The service grabs the display's root window with Pillow
(`ImageGrab.grab(xdisplay=…)`), the way wechat-heron's `src/heron/adapters/x11/screen.py` does, on a thread of its
own, never the page thread, and with no CDP connection at all. The reasons:

- no side CDP connection exists for a screenshot to ride on. IM images are fetched from the CDN outside the browser
  (measured 2026-11-16, `douyin_fetch_media`), and Playwright's objects cannot be used off the page thread, so a tab
  screenshot would need a connection opened for it alone;
- a display grab still answers when the renderer is hung, and it shows what is wrong when that sits outside the page:
  Chrome's crash page, the profile-lock dialog, a native dialog. That is when the agent needs a screenshot;
- it adds no CDP traffic to the browser.

So the tool needs the display and nothing of the browser. It answers while a send is typing and in every
`page.state`, `logged_out` and `challenge` included, since it touches no page; with Chrome gone the image is the
screen without it. With the display down it fails as `wechat_get_screenshot` does: `RUNTIME_UNAVAILABLE`
(`component: "display"`). It fails the same way when no display is configured (`DOUYIN4U_DISPLAY` unset). A grab has
10 s, wechat-heron's deadline for an observation call; one that has not ended by then fails with `OPERATION_TIMEOUT`.

Grabs run on 2 worker threads of their own, apart from the 4 that fetch media (`douyin_fetch_media`). At most 2
grabs run at once. A worker stays taken until its grab returns, not until its caller stops waiting, and a grab
hung in the X server has no budget of its own: it holds its worker for as long as it hangs. While both are taken,
by grabs in progress or by ones that hung, a further screenshot is refused at once and not queued:
`RUNTIME_UNAVAILABLE`, `component: "display"`, `reason_code: "workers_busy"`, retryable.

A capture is kept as a file, for the capture download route that `image.download` names: for 15 minutes, or for
7 days when the call asked `retain: true` (`capture.retention` is `"ephemeral"` or `"retained"`; the times are
wechat-heron's defaults). An expired capture is not served, and its file is deleted when the service starts and
when the next capture is taken (as built, 2026-11-17). The route does not support Range: a download is always
the whole PNG (Fake-page mode and HTTP routes).

`capture.window` and `capture.region` are both `null`, and mean what they mean for wechat-heron's desktop capture: the
image is the whole screen, neither the bounds of one window nor a crop. Chrome's window is not named in `window`,
because the image is not cut to it. `capture.display` is the X display's name and `capture.screen` its size in
pixels, which is also the image's. Both are set in fake-page mode too, where the display is as real as in
production; wechat-heron's simulator has no display and reports `null`.

It is how the agent sees the page to work out a problem itself (a dialog in the way, a page the selectors no longer
read, a send that did not land) (user: 「mcp还要允许agent看到页面截图来解决问题」). The operator's own view and hands
are noVNC (Operator access). The image is attached inline by default so a model can look at it directly.

## `douyin_get_diagnostics`

Same input as `wechat_get_diagnostics`. `data` adds three blocks to what that tool returns. They are not sections:
they are always present, whatever `sections` asks for.

- `page_history`: the last page-state transitions with their times, so a logout can be compared with send activity (the
  evidence the Tier B decision waits for: `ROADMAP.md`, What douyin4u learned). A repair is in it too: each action
  and its outcome is an entry of state `starting`, with what was done in its `detail` (Repair, under
  `douyin_account_status`). A URL in an entry carries no query string and no fragment (`page.detail`, under
  `douyin_account_status`);
- `browser`: process state, the restart and reload counts of this run of the service, and whether the debug port
  answers. The budgets those repairs are held to count across runs (Repair, under `douyin_account_status`);
- `selector_health: { checked_at, status: "ok" | "stale" | "unknown", failing: string[] }`: the result of a read-only
  check of the page's selectors that runs on a schedule, so a page change shows up as a diagnosis and not as silence.
  Live, 2026-11-17: `ok` at every check, 60 s apart, with no conversation open and with one open; a conversation
  of images only and one of a hello card only were not on the account.

Some of wechat-heron's own blocks are not built here yet. Until they are, `events` is `[]`, `runtime.processes` is
`[]`, `environment` and `capabilities` are `null`, and the three `storage.limits` are `0`. A `0` there says that no
such limit exists yet, not that the limit is zero bytes.

## Fake-page mode and HTTP routes

ROADMAP row 10 runs the service against a fake Douyin page. Fake-page mode is the service with a chat URL
(`DOUYIN4U_CHAT_URL`) that is not on Douyin's `www.douyin.com`. In it the server `instructions` begin "FAKE PAGE
MODE: no real Douyin account is attached." and `meta.adapter` is `"simulator"`. The fake page serves its own
encrypted test images, so there the chat URL's own host and port is a media source too, over plain `http` as well
(`douyin_fetch_media`). The Latency figures cannot be checked there and stay live only, except the screenshot's: the
grab does not depend on what the page is, so the container can time it on the fake page. A fake-page service is
never put behind the Cloudflare Tunnel: the tunnel override sets the chat URL to Douyin's real one (Remote access).
And a fake-page run shares no state with a real one: `compose.fake.yaml` gives it volumes of its own for Chrome's
profile and for the data, and an index made for one host refuses to serve another (Configuration, The index's
page).

The HTTP routes are the ones of `04-contracts-http-auth.md` that this contract uses: `/healthz`, `/readyz`, `/mcp`,
the upload route (images only), and the capture and media downloads. Each but `/healthz` and `/readyz` needs the
token, and none needs a scope (Authentication). noVNC is not among them (Operator access). The Cloudflare Tunnel
carries these routes and no others (Remote access). Where they differ from that file:

- the upload route takes JPEG, PNG and GIF images only: what the composer's file input takes as an image
  (`douyin_send_media`). They are told by their content, and the content has to open as an image of one of the
  three kinds: a body that only starts like a JPEG is refused too, where wechat-heron detects the type from the
  leading bytes. Anything else is `UNSUPPORTED_MEDIA`, HTTP 415, and nothing of it is kept. The route takes no
  `Idempotency-Key`, so an upload sent twice is two uploads. An upload is kept until its `expires_at`, 24 hours
  after it arrived (wechat-heron's default; no variable sets it here). Its file is deleted when the next upload
  arrives after that (as built, 2026-11-17), unless a queued or running job names the upload, or another upload
  of the same picture is still in its time: uploads of one picture share one file, `image.<ext>` in a directory
  named by its SHA-256 (`douyin_send_media`). The upload's record stays, so its `media_id` answers
  `MEDIA_EXPIRED`, never an unknown id.
- the two download routes keep wechat-heron's response headers under wechat-heron's names (`X-Heron-SHA256`,
  `X-Heron-Media-Id`, `X-Heron-Variant`, `X-Heron-Capture-Id`), because one client reads both channels. They do not
  support Range, and that is settled (decided 2026-11-16: every download here is an image, and small). No
  `Accept-Ranges` header is sent, a `Range` header on a request is ignored, and the answer is always the whole
  body with 200, never 206.
- the media download answers `MEDIA_VERIFICATION_FAILED` with HTTP 502 (`douyin_fetch_media`). For the `media_id`
  of an upload it serves the kept file, which has an `original` only, and when that file is gone it answers
  `MEDIA_EXPIRED`, HTTP 410.

## Latency

Measured 2026-11-16 on the live page (work-browser, macOS) unless marked computed or not measured; computed times
come from the parameters of douyin4u's `humanize.py` and `ime.py` and from its scan constants (send times are
medians of 3,000 sampled runs). They describe the service as it is built: the roster-first read, the three polls
that took the place of fixed waits (for a queued send, for a panel after a click, for a bubble after Enter), the
reading of the open conversation during a send and the input shape (`douyin_send_text`) are all in the code. What
two of the polls wait for on the real page is not timed: click to panel was inside its 3 s at the one live open,
and Enter to bubble inside its 2.7 s on both live lines. A figure marked live, 2026-11-17 is the service's own,
in its container, on a test account, over a network of 70–400 KB/s.

The typing and send figures are as of S27, the input shape, at douyin4u `a546d80` (2026-11-17). It made typing
about six times slower for Chinese: about 0.84 s for a Han character and about 0.23 s for an ASCII one, where
either took about 0.137 s. S28, merged after it at douyin4u `25bbbfc`, makes the distributions these times are
sampled from less regular (a floor plus a log-normal excess, a session's speed of ×0.85–1.2, a rare hesitation of
several seconds) and keeps their means and the medians below within 5 % of what is written here (measured: 0.849 s
a Han character, 0.242 s an ASCII one).

Ruled 2026-11-29 (user), the contract ahead of the code (`ROADMAP.md`, row 11). The input shape types at a top
typist's pace: a Han character's median 0.30 s (about 200 a minute on a pinyin IME) and an ASCII character's 0.09 s,
with S28's shape kept (the floor, the log-normal excess, a session's speed, the rare hesitation, 1 to 4 characters to
a composition). What the platform must not tell from a person is the shape, not a slow pace. The pointer's paths,
the holds and the gaps between lines are not lengthened by this ruling. Every wait that is not the input shape is
cut to what the page needs. A message is read when the page shows it, not at the next scan tick: it is indexed within
1 s of showing on the page. A queued send is handed over on a roster read made for it, not at the next tick: on an
idle `ready` page it is `running` within 0.5 s. Each stage is timed: the job's `timings` (`douyin_send_text`) and a
message's `timings` (`douyin_list_messages`). The table below describes douyin4u at `73face6`; its send and read
figures are measured again when row 11's code is merged.

| Operation | Where the time goes | Time | Handling |
|---|---|---|---|
| `douyin_list_chats`, `douyin_list_messages`, `douyin_account_status`, `douyin_get_diagnostics`, `douyin_get_job` | the service's own index and state; the call never touches the page | milliseconds (page reads behind the index: roster 1 ms, panel 1 ms, median) | synchronous |
| a new message reaching the index | Douyin to the page's roster: 0.3–1.0 s. A single message, the next number, in a conversation that is not open: the next scan tick (0–5 s, mean 1.9 s) reads it from the roster, with no click. The open conversation: the next fast read, at most 1 s later. A burst or a voice note in a conversation that is not open, inside the active hours: the next scan tick, a click (the pointer's path first: about 0.8 s, at most about 2 s) and a poll until its panel shows (click to panel is not measured: live only; the poll gives up at 3 s, and that is a failed read); one conversation is opened per tick, so n waiting conversations take 4 to 5 s each. Outside the active hours it waits for them. A conversation whose read failed (the click did not open it, or the read did not bring it up to date) is not opened again for 60 s; a read that succeeded holds nothing off. A gap in a conversation (its panel starts more than one past the position) is waited out for at most two complete reads, and then what the panel shows is delivered, with `gap_before` (`douyin_list_messages`). A fan's voice note adds the wait before its right click (0.9–4 s), the two clicks with the look at the menu between them (about 2 s, computed) and 1–2 s for its transcript; 10 s after the right click it is delivered with `text: null`, and until then nothing behind it in that conversation is delivered and no other conversation is opened. The account's own voice note is delivered at once, with `text: null`. A fan's voice note that arrives during a send waits for the send to end, in the open conversation too: nothing is clicked on it in mid-send, and its wait before the right click starts when reading resumes after the send. During a send the open conversation, the one being sent to, is still read: inside the page thread's waits, once per second of them, and never between a line's Enter and the service's record of that line as sent (Rules). A key that is held, or a pointer on its way to a click, is finished before the read. Nothing else is read during a send or between queued sends: the roster is not, so a message in any other conversation waits for the queue to empty, which behind one reply of three 15-character lines is about 45 s and behind one of ten about two and a half minutes (`douyin_send_text`, below). A page that waits for a person (`logged_out`, `challenge`) is re-checked every 30 s. `loading`, `chat_not_rendered` and `page_unreadable`, read once after another state, are read again 1–2 s later and only the second read counts: one such read between two `ready` ones is a re-render, not a state. From then on they, and `wrong_page`, are re-checked on the scan tick (2–5 s). | computed: from the roster 0.3–6 s (typically 2.5 s); open conversation 0.3–2 s (typically 1.2 s), during a send to it as well, where a read also waits for a key to come up (under 0.6 s) or a click to end (about 0.8 s, once or twice a send), and a line that arrives while a bubble is being confirmed also waits for that (at most 2.7 s), and a fan's voice note, with whatever follows it in that conversation, waits for the rest of the send; a fan's voice note takes 4–9 s more (typically 6 s), and 11–16 s more when no transcript comes; an opened conversation 0.5–8 s (typically 3.3 s) plus the wait for its panel (not measured, at most 3 s); in the 60 s after a failed read of it, up to 68 s plus that wait; with a gap that does not close, the reads it is waited out for as well (at most two, not measured); outside the active hours until they start. For a conversation that is not open, add any send in progress or queued: about 45 s for a reply of three 15-character lines, about two and a half minutes for one of ten | `wait_ms` on `douyin_list_messages` returns the moment it is indexed |
| `douyin_fetch_media` | CDN fetch by the service itself, outside the browser, and AES-GCM decrypt | decrypt < 1 ms; the fetch from outside the browser answered 200 but was not timed | synchronous, 15 s limit, then `OPERATION_TIMEOUT` (retryable); 4 at once, and a further one is refused at once (`RUNTIME_UNAVAILABLE`, `workers_busy`) |
| `douyin_get_screenshot` | a grab of the container's X display with Pillow and a PNG encode, on a thread of its own; no CDP, nothing on the page thread | not measured in this container. wechat-heron grabs its display the same way, and neither its contract nor its code gives a time for it: its one number is the deadline of any observation call, 10 s by default (`HERON_OBSERVE_TIMEOUT_MS`, `06-contracts-runtime.md`), which is the limit here | synchronous, 10 s limit, then `OPERATION_TIMEOUT` (retryable); answers while a send is typing; 2 at once, and a further one is refused at once (`RUNTIME_UNAVAILABLE`, `workers_busy`) |
| `douyin_send_text` | pickup by the page thread under 0.1 s (it checks the queue before its first wait); when the conversation is not open, a click on its row (the pointer's path, a settle and the button held: about 0.8 s), a poll until its panel shows (click to panel is not measured: live only; at 3 s the poll gives up and the send fails before its first line, `TARGET_VERIFICATION_FAILED`) and a reading pause of 0.8 s + 18 ms per char of the reply, ±35 % (0.6–6 s), none of the three when it is already open; a click into the composer when it does not hold the caret (about 0.8 s), then 0.2–1 s before the first key; about 0.84 s per Han character (about 3 pinyin letters, each held about 95 ms and about 110 ms apart; for each chunk of 1–4 characters, 0.12–0.9 s on the candidates and then the commit key) and about 0.23 s per ASCII character (a capital adds about 0.13 s for Shift), with a 0.2–1.4 s pause after 5 % of commits and typed characters and 35 % of punctuation marks; 0.15–1.2 s before Enter, which is held like any key; after each Enter a poll for the line's bubble, which confirms the line when it shows and gives up at 2.7 s (Enter to bubble is not timed: inside the 2.7 s on both live lines, 2026-11-17); 0.9 s + 22 ms per char of the next line, ±30 % (0.7–5 s), between lines | computed median of the sampled parts, as of S27, conversation open / not open: one 8-char line 8.4 s / 10.2 s; three lines of 15 chars 41 s / 43.5 s; ten lines of 15 chars 137 s / 141 s. The lines are Chinese, the 15-char one with two punctuation marks; lines of ASCII letters take under half as long (ten of 15 chars: 52 s / 57 s). To these add what is not measured: Enter to bubble once a line, more than 0 and at most 2.7 s (with every line at 2.7 s: 11.1 s / 12.9 s, 49 s / 52 s, 164 s / 168 s), and click to panel once when the conversation is not open, at most 3 s. Live, 2026-11-17: a reply of two short Chinese lines, one with an emoji, to a conversation that was not open took 18.3 s | job; `wait_ms` up to 60 s, then `douyin_get_job` |
| `douyin_send_media` | open the conversation, the send-file dialog, the click on 「发送（1）」 (each click about 0.8 s, the pointer's path with it), the upload until a server id, waited for up to 30 s after the click (ruled, 2026-11-17) | seen once, before the pointer's paths: still sending at 6 s, done within a minute; not timed precisely. Live, 2026-11-17, a small image: `createdAt` 11.5 s after the click, the message in the index about 13 s after it. Computed: about 40 s at most to a conversation that is not open, when the upload takes the whole 30 s | job, as above. Past the 30 s the job is `unknown`, and is confirmed when its message is indexed |

Starting (live, 2026-11-17, over that network). A new profile's chat page took about 2 min 20 s to load, read as
`loading`, and about 25 s once logged in. After `docker compose restart` the account read `ready` 58 s later,
13 s of them `chat_not_rendered` while the roster rendered, which cleared by itself.

Rules:

- One page thread does every page action, so page actions run one at a time: sends run in arrival order with no scan
  tick between them. During a send the roster is not read and no conversation is opened to be read. The open
  conversation is read (review 2026-11-16): the page thread reads it inside its own waits, once per second of
  waiting on the page, and the read comes out of the wait, so the send's timing does not change. A key that is
  held, or a pointer on its way to a click, is finished first. It never reads between a line's Enter and the
  service's record of that line as sent, its ledger line (`origin`, under `douyin_list_messages`): a read there could
  index the line's own bubble before the service has marked it as its own, as `origin: "other_device"`, and the agent
  would stand down on its own reply. A read inside a send only reads. It clicks nothing, so a fan's voice note
  that arrives during a send waits: its wait before the right click starts when reading resumes after the send,
  its 10 s at that right click, and until it is delivered nothing behind it in that conversation is. A send
  waits for every send ahead of it, so `ttl_seconds` has to cover the queue or the job ends `JOB_EXPIRED`
  untried: ten lines of 15 chars ahead are about two and a half minutes (137 s of sampled parts as of S27, up to
  168 s with what is not measured), where they were 37 s to about a minute. After the page was not `ready`, a
  queued send waits for the next roster read as well (`douyin_send_text`, Jobs). A call is answered from the
  index and never waits on this; only how fresh the index is does, and `sendable` is as of the last scan tick
  (2–5 s; during sends, as old as they are long). The same holds for what a queued send is checked against when
  it is handed over (`douyin_send_text`, Jobs): behind sends to other conversations, the roster row and the
  messages of the conversation it is for can be as old as those sends are long. A message that reached that
  conversation meanwhile, the creator's own answer among them, is not seen by those checks, and the longer the
  replies queued ahead, the wider that gap: minutes behind a ten-line reply.
- A send not started before `ttl_seconds` is withdrawn and never goes out (`JOB_EXPIRED`). A send that has started
  typing is not cut by its deadline or by a cancel: half a reply would stay on the fan's screen. A logout or a
  challenge does stop it, and so does another conversation opened under it: at the next keystroke, the line
  being typed not sent (`douyin_send_text`), which is `SEND_PARTIAL` once a line had gone out. The service
  being stopped ends it too, wherever the send is (Stopping, under `douyin_account_status`): its job ends
  `unknown`.
- Timing has two owners and they do not stack. douyin4u owns the timing inside a send (the keys and how long each is
  held, the pointer's paths, pauses, the reading pause, the gaps between lines) and when it opens a conversation to
  read (the roster-first rule under `douyin_list_messages`). The agent's rhythm layer owns when a reply starts
  (active hours, sometimes late) and counts a send as taking the times above.
- Every MCP call ends within 60 s (`wait_ms` caps at 30 s for messages and 60 s for jobs), inside the 100 s a proxy
  such as Cloudflare allows one request.

## Provider invariants

These carry over from douyin4u's page code and are what this contract may not weaken:

- one thread touches the page; every send reaches it through one queue, and its job carries the outcome;
- "new" is decided by message id, never by position in a list that re-renders; positions survive a restart;
- a message is stored before its conversation's position moves, in one durable write; when the index cannot be
  written the service stops reading the page and reports `failed` (fail closed);
- a logout or a challenge (the bot-verification widget, or the second verification) suspends all work and waits for
  a person: the page state is checked before each queued send, before each line of a send and before its Enter, once
  a second inside a send's waits, and before each click that opens a conversation, before the right click on a voice
  note and again before the click on 转文字, and before each scroll of a panel;
- a page the service does not recognise is left alone (fail closed);
- the service reads inbound messages from its start to its stop, with no separate switch for receiving. A fan seen for
  the first time is read from the service's first logged-in read, never from the start of their history (first
  sight, under `douyin_list_messages`).

## For review (changes that reach beyond this file)

1. `meta.adapter` for Douyin is `"browser"`, which extends wechat-heron's `"simulator" | "x11"`. The agent treats it as
   information only, but the shared enum is wechat-heron's to change.
2. `SEND_PARTIAL` and the `browser_page` source kind extend wechat-heron's open sets and need its owner's agreement.
3. `challenge` is mapped onto `restricted`. A new `AccountState` would be cleaner, but it is a closed enum in the other
   contract.
4. `Message.origin`, `Message.self_only`, `Message.gap_before` and `Chat.stranger` exist only for Douyin. The agent
   must treat a missing field as not reported, which is what a wechat-heron message looks like. Neither a missing
   `origin` nor `origin: null` (every inbound Douyin message) is the value `"unknown"`: the stand-down on `unknown`
   applies only to that value. A missing `gap_before` is the usual case here too: only the first message delivered
   past a gap carries it.
5. `wait_ms` on `douyin_list_messages` is new; wechat-heron's `wechat_list_messages` has none. The agent's loop is
   simpler if both channels take it.
6. `ImageRef.mime_type` gains `"image/webp"` and `"image/gif"`; it is a closed enum in wechat-heron's contract.
7. `QUEUE_FULL` carries `details.reason = "send_cap"` and `window` beside wechat-heron's `limit`. The queue limit
   itself leaves out an `unknown` job whose reconciliation reads `inconclusive`, which wechat-heron's counts.
8. Authentication is one token from the environment with no scopes, where wechat-heron has a token store and scopes
   (Authentication). A client that serves both gives each service its own token, and never gets `FORBIDDEN` from
   this one. `DownloadRef.required_scope` is `null` here; it is a `string` in wechat-heron's contract.
9. In `AccountStatus`, `runtime.window_manager` is a name (`"openbox"`) or `null`, and `evidence.source` gains
   `"browser_page"`. Both are closed enums in wechat-heron's contract (`"up" | "down" | "not_applicable"`, and a
   list of sources).
10. `MEDIA_VERIFICATION_FAILED` is an immediate error here, with HTTP 502 on the media download; in wechat-heron's
    `CON-ERR` it is a job's error with no HTTP status. Its `check` gains `"source"`, beside wechat-heron's
    `incomplete`, `size`, `content_type`, `hash` and `source_link`. `RUNTIME_UNAVAILABLE` gains
    `component: "media_cdn"`, and its `reason_code`, an account reason code in wechat-heron's contract, takes values
    of its own here: `workers_busy`, `network_error` and `http_<status>`.
11. The job result of `douyin_send_media` has `method_used: "file_input"`, a third value beside wechat-heron's two.
12. What the shared client may not rely on here, though wechat-heron has it: a published schema of each tool's
    `data` (every tool publishes the generic envelope), Range on the download routes (not supported, and settled:
    Fake-page mode and HTTP routes), and `Idempotency-Key` on the upload route.
13. Remote access is wechat-heron's D-060 with one rule tighter: the Cloudflare Access policy is required here and
    strongly recommended there. So the shared client must be able to send `CF-Access-Client-Id` and
    `CF-Access-Client-Secret` beside the bearer token, to this service at least. On a host the two services share,
    port 8080 is wechat-heron's, and this one's default is 8081.
14. `TARGET_UNVERIFIABLE` carries `details.reason` here for two refusals of a send: `unread_messages`, which is
    `retryable: true`, and `answered_elsewhere`, which is not. In wechat-heron's `CON-ERR` the code has no `reason`
    and is never retryable. A client that serves both reads `retryable` from the error, never from the code.
15. A reply line with no letter or digit is refused here (`INVALID_ARGUMENT`, `reason: "no_text_to_match"`), where
    wechat-heron sends one. The agent keeps an emoji on a line that has words, for this channel at least.
