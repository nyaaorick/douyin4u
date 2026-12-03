# Agent Heron

## First principles: governs everything below

> First principles is our company's core value; think by it. You cannot always
> assume that I know exactly what I want and how to get it. Stay prudent and
> start from the original need and the problem — if the motive or the goal is
> unclear, stop and discuss it with me; do not fill in assumptions for me. If
> the goal is clear but the path is not the shortest one, tell me directly and
> give a better way.

The user's standing rule, translated literally. Where anything below seems to
differ, it wins.

The codebase is mine. The user, 2026-11-16: "what it's for and how it's built
are your call, and you'll keep building on it", which means "refactor
proactively; don't produce duplicate code; when you run into a nearby problem,
solve it instead of reporting it; proactively tidy and optimize the structure,
refactor, and make the code lighter and more agile." So lighter code is a
standing motive that needs no other source, and every path is my call. It does
not cover the goal of a request the user hands me: a gap there is asked.

### Nearby

The files a task touches, and what they call or are called by. Duplication,
dead code or a bug found there is fixed in the same task, each in a commit of
its own (a bug with a test that was red first); the task's own path stays the
shortest. Wider than nearby is a refactor of its own, taken up next, not folded
in. Only what needs the user is reported: a goal gap, or code whose stated need
may still be real.

### Modes

- **dev**: write only what the request asks for. Search the repo, then the
  standard library, then the `reference` repo, for code that does it or nearly
  does it: extend or merge it, never copy and tweak. Tests first, each naming
  what it proves.
- **refactor**: pick one measure before starting (duplicated paths merged, lines
  or files removed, files a typical change touches, a function made testable),
  not "cleaner". Lock behaviour with tests green first, one structural change per
  commit, tests green after each, a bug found on the way fixed in its own
  commit. Done when the measure is better and the locking tests are unchanged.
- **review**: take the goal from the user's words or the `ROADMAP.md` row,
  never from a commit message. Each requirement needs a hunk serving it and a
  test proving it; a hunk serving none is split out, unless it is a nearby fix
  in its own commit; a hunk across a DONT is flagged. Say how a smaller diff
  would meet the goal.
- **prune**: delete what no line asks for. Trace each item (source, who reaches
  it, including by name at run time), delete with searches empty and tests
  green, in batches that each revert alone. Code that names a need but is
  reached by nothing is kept, and the user asked whether the need is real.

Red flags: "the codebase is mine, so I can fill in what they meant" (the grant
covers paths, not a request's goal); "I'll mention the nearby bug for them to
decide" (fix it); "v1 had it, so the rewrite needs it" (`reference` is a
record, not a spec); "might need it later" (not asked for, not built).

Project docs live in douyin4u's `spec/`: this file, `ROADMAP.md` and, as they
are written, the contracts in `contracts/`. Add no notes or templates anywhere
else; besides them a code repo keeps only its own README. Direction, decisions and open work
are in `ROADMAP.md`.

## What this is

A digital avatar of one creator: it answers the creator's fans over WeChat and
Douyin as the creator, so that no fan can tell it from them, on a flash-level
model (GLM-5.3 Flash or DeepSeek V4 Flash class). Where the creator would have
to promise something (money, gifts, a meetup, another way to reach them, their
real schedule), it promises nothing, deflects, and alerts the real person.

The channels are MCP servers on a Linux server, each a standalone repo, never a
submodule of anything: wechat-heron (the official Linux WeChat client in a
container) and douyin4u (Google Chrome on Douyin's web chat page in a
container). The agent is their MCP client.

## Layout

`~/Developer/agent-heron/` is a collection of standalone repos, not a repo
itself. Its root holds folders only, each with its own `.git` and its own
remote; no submodules, no file shared between two of them by path.

| Folder | Is | Remote |
|---|---|---|
| `douyin4u/` | the Douyin channel: Google Chrome on Douyin's web chat page, driven by Playwright. Its `spec/` holds the docs: this file, `ROADMAP.md`, the contracts. Its only surface is the MCP service of `contracts/douyin-mcp.md`, built and run in its own container; what is left of it is `ROADMAP.md`, row 10 | `github.com/nyaaorick/douyin4u` |
| `reference/` | v1, read-only, for what it learned (below) | none |
| the agent | the MCP client and the avatar itself: its repo is created with its first code, beside these | |

wechat-heron, the other channel, is a local repo at `~/Developer/wechat-heron`,
not in this folder, committed locally only. Since 2026-11-29 (user) douyin4u is
developed through pworkflow's personal profile: its Issues, branches and pull
requests are on GitHub, pworkflow pushes the branches, opens the pull requests,
reviews them against `spec/` and merges them. A worker commits on its branch and never
pushes itself.

The `douyin4u` repo holds no browser profile. The logged-in Douyin session is
Chrome's profile on a volume of douyin4u's container on the server. It is a
credential: never committed, and never copied into a repo or an image
(DONT 2). douyin4u's RPA notes are gone from that repo too: what they taught
that is still true is in `ROADMAP.md`, § What douyin4u learned.

## A rewrite from an empty root

The agent is rewritten from an empty root; its history starts on 2026-11-16.
v1, a hard fork of `zhayujie/CowAgent` (MIT), was the CowAgent-Rev repo; it was
archived that day (read-only on GitHub as `nyaaorick/CowAgent-Rev`, still
checked out at `~/Developer/CowAgent-Rev`) to leave its development leftovers
behind:

- `reference/CowAgent-Rev/` is a copy of v1's `main`, minus WeChatFerry, the
  `wcf` channel (deleted: wechat-heron replaces them) and the douyin4u
  submodule (its own repo, now `douyin4u/`). Read it for what v1 learned
  (`ROADMAP.md` points at the parts worth reading). v1's history and its tag
  `v1`, the last state that ran, stay in the CowAgent-Rev repo: run v1 from
  there, never from `reference/`.
- `full-ext`, v1's Full edition (a branch of the CowAgent-Rev repo), is retired
  with it and never merged.
- Code ported from `reference/` keeps upstream's MIT notice
  (`reference/CowAgent-Rev/LICENSE`).
- v1's private data is in `reference/cowagent-v1-data/`: the persona workspace
  `cow/` (AGENT.md, USER.md, MEMORY.md, FALLBACK.md, the knowledge base, every
  fan's memory and conversations), `douyin/` (channel state), the old
  `config.json` (with its API keys) and the old `settings.local.json`. The
  `reference` repo's `.gitignore` keeps it out of git, and a clone does not have
  it. The rewrite takes the persona in when it needs it; the fan data is
  archived, not migrated.

The agent's repo does not exist yet. Its first commit carries a `.gitignore`
that keeps the persona, the creator's real chats, every fan's data and all keys
out of git (DONT 2).

## Style

For code in the agent's repo.

- `# encoding:utf-8`, then a module docstring saying what the module decides and
  why.
- Comments explain reasons and edge cases, not the next line.
- Fail closed: bad or missing input narrows what the agent may do (an empty
  white list means nobody).
- Standard library first; a new dependency goes in `requirements.txt` with a
  comment saying why.

## DONTs

1. Don't build on `reference`: no import from it, no path into it, no port
   without a stated requirement asking for what the ported code does.
2. Don't commit the creator's persona, their real chats, any fan's data or any
   key.
3. Don't start the `d4u` colima VM to run tests: it keeps douyin4u's live
   service, logged in to a real account, and starts it with the VM (seen
   2026-11-29). Tests use `d4u-test`; `d4u` starts only for a live session the
   user runs.

## Testing

`python3 -m pytest` from the agent repo's root once code exists: tests in
`tests/`, with `testpaths = tests` in `pytest.ini`. Tests write only to temp
dirs and reach a channel through a fake MCP server, never a live account.

### douyin4u

Three layers, cheapest first. A change runs the layers it touches and no more.
The environment is `.venv` in douyin4u's root
(`/opt/homebrew/bin/python3.12 -m venv .venv && .venv/bin/pip install -e '.[mcp,test]'`).

| Layer | How | When |
|---|---|---|
| Host | `env -u DOUYIN4U_TEST_CHROME .venv/bin/python -m pytest`: about 50 s, no browser, no VM | every change |
| Chromium | `.venv/bin/python -m pytest` with `DOUYIN4U_TEST_CHROME` set (on this Mac it is set in `~/.zshenv`: Chrome for Testing 157.0.8103.78, the image's version, under `~/.cache/douyin4u/`): the page scripts, real key presses and the whole service against the fake page in a headless Chrome; about 3.5 min for the whole suite, no VM | changes to the page scripts, input, sending or reading |
| Container | `colima start d4u-test`, then `DOCKER_CONTEXT=colima-d4u-test DOUYIN4U_TEST_IMAGE=douyin4u:dev-arm64 DOUYIN4U_TEST_TMPDIR=$HOME/.cache/douyin4u/test-tmp .venv/bin/python -m pytest tests/container`, then `colima stop d4u-test` | changes to `docker/`, `compose*.yaml`, how the service starts, supervises or repairs Chrome, or `tests/container/` |

- The container layer runs in the `d4u-test` VM only (DONT 3), and the VM is
  stopped when the run ends.
- `douyin4u:dev-arm64` runs natively, without Rosetta, and is for development:
  its fingerprint is not production's. A check of the fingerprint
  (`test_container_baseline.py`), or one recorded as a row's evidence in
  `ROADMAP.md`, runs on the production `linux/amd64` image (`docker/build.sh`,
  under Rosetta).
- Rebuild an image only when the code it carries changed: the image holds the
  service, not the tests. Serve the lock's Chrome package from the host, checked
  against the lock, from `~/.cache/douyin4u/chrome-deb-mirror` with
  `python3 -m http.server <port> --bind 127.0.0.1`, then
  `docker/build.sh --platform linux/arm64 --tag douyin4u:dev-arm64 --chrome-from http://host.lima.internal:<port>`.
  Fetched inside the VM, the package was lost after 48 min (2026-11-17); from
  the host the build took 3.5 min (2026-11-29). Never `--no-cache`.
- `docker image prune` in `d4u-test` now and then: its disk is 40 GB.
