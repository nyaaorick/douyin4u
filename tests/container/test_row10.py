# encoding:utf-8

"""ROADMAP row 10's Done-when, one test per clause, against ``docker compose up`` of the fake-page setup.

    From a clean `docker compose up`, a message added to a fake Douyin page comes out of `douyin_list_messages`
    through its cursor, and a `douyin_send_text` job reaches `locally_confirmed` against the same fake page; an
    encrypted image on it comes out of `douyin_fetch_media` decrypted; a `douyin_send_media` job walks the send-file
    dialog to `locally_confirmed`.

The project is compose.yaml with compose.fake.yaml: the real image and service, Chrome driving a fake chat page
served by a sidecar, a throwaway bearer token, and a data volume that is removed with the project. The agent's side
is the MCP Streamable HTTP endpoint ``/mcp`` on the published loopback port with that token, through the ``mcp``
client library (the dev venv's ``[mcp]`` extra), plus the upload route. The fake page is driven from inside the
service container through Chrome's debug port, which is never published: a fan "writes" with the page's own test
API (``window.__fake``, tests/fake_douyin/page.html).

Opt-in and slow, like test_container_baseline.py: set DOUYIN4U_TEST_IMAGE to an image built by docker/build.sh;
without it every test here is skipped.

    docker/build.sh && DOUYIN4U_TEST_IMAGE=douyin4u:dev python -m pytest tests/container/test_row10.py -v
"""

import asyncio
import hashlib
import json
import struct
import time
import urllib.error
import urllib.request
import uuid
import zlib

import pytest

from container_support import ROOT, requires_image, running_stack

pytestmark = requires_image
pytest.importorskip("mcp")

FAN = "MS4wfan1"
NICKNAME = "小明"
AGENT_TIMEOUT_S = 120  # one MCP call, a long poll included
RESTING = ("locally_confirmed", "succeeded", "failed", "unknown", "cancelled")

# Runs inside the service container, as uid 1000, in the service's own venv: the debug port is on its loopback.
CDP_EVAL = """
import json, os, sys
from playwright.sync_api import sync_playwright

expression, argument = sys.argv[1], json.loads(sys.argv[2])
with sync_playwright() as p:
    browser = p.chromium.connect_over_cdp("http://127.0.0.1:%s" % os.environ["DOUYIN4U_CDP_PORT"])
    pages = [pg for ctx in browser.contexts for pg in ctx.pages if "/chat" in pg.url]
    if not pages:
        sys.exit("no fake chat page is open in Chrome")
    print(json.dumps(pages[0].evaluate(expression, argument)))
"""


def png(width=4, height=4):
    """A valid PNG, standard library only (the image a test uploads)."""
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    rows = b"".join(b"\x00" + b"\x20\x80\xe0" * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def until(predicate, seconds, what, on_timeout=None):
    """The predicate's first truthy value. One that raises is not yet true either (Chrome or the service is still
    starting); the last such error is in the failure."""
    deadline = time.monotonic() + seconds
    last = None
    while True:
        try:
            value = predicate()
            if value:
                return value
        except Exception as error:  # noqa: BLE001 - any failure of a probe means "not yet"
            last = f"{type(error).__name__}: {error}"
        if time.monotonic() > deadline:
            detail = on_timeout() if on_timeout else ""
            pytest.fail(f"{what} did not happen within {seconds} s (last error: {last})\n{detail}")
        time.sleep(1)


class FakePage:
    """The fake chat page in the service container's Chrome, driven through ``window.__fake``."""

    def __init__(self, stack):
        self._stack = stack

    def evaluate(self, expression, argument=None):
        run = self._stack.exec("python", "-c", CDP_EVAL, expression, json.dumps(argument))
        return json.loads(run.stdout)

    def load(self, spec):
        self.evaluate("(spec) => { window.__fake.load(spec); return true; }", spec)

    def receive(self, sec_uid, message):
        self.evaluate("(a) => { window.__fake.receive(a.sec_uid, a.message); return true; }",
                      {"sec_uid": sec_uid, "message": message})

    def state(self):
        return json.loads(self.evaluate("() => window.__fake.state()"))

    def conversation(self, sec_uid):
        return next(c for c in self.state()["conversations"] if c["secUid"] == sec_uid)


class Agent:
    """What the agent sees of the service: the MCP tools and the two HTTP routes, with the bearer token."""

    def __init__(self, stack):
        self._stack = stack
        self._headers = {"Authorization": f"Bearer {stack.token}"}

    def call(self, tool, **arguments):
        """The tool's result envelope ``{ok, data, error, meta}``."""
        return asyncio.run(self._call(tool, arguments))

    async def _call(self, tool, arguments):
        import httpx2
        from mcp import Client
        from mcp.client.streamable_http import streamable_http_client

        async with httpx2.AsyncClient(headers=self._headers, timeout=AGENT_TIMEOUT_S) as http, \
                Client(streamable_http_client(f"{self._stack.mcp_url}/mcp", http_client=http)) as client:
            result = await client.call_tool(tool, arguments)
        envelope = result.structured_content
        assert isinstance(envelope, dict) and set(envelope) == {"ok", "data", "error", "meta"}, result
        return envelope

    def data(self, tool, **arguments):
        envelope = self.call(tool, **arguments)
        assert envelope["ok"], envelope["error"]
        return envelope["data"]

    def http(self, method, path, body=None, headers=None, authorized=True):
        request = urllib.request.Request(self._stack.mcp_url + path, data=body, method=method,
                                         headers={**(self._headers if authorized else {}), **(headers or {})})
        try:
            with urllib.request.urlopen(request, timeout=AGENT_TIMEOUT_S) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.headers, error.read()

    def upload(self, data, filename):
        status, _, body = self.http("POST", "/v1/accounts/default/uploads", data,
                                    {"X-Heron-Filename": filename, "Content-Type": "application/octet-stream"})
        assert status == 201, body
        return json.loads(body)["data"]

    def settled_cursor(self):
        """The cursor past everything indexed, once the index has been quiet for a read: what a client that has
        'seen everything so far' holds."""
        cursor = "earliest"
        while True:
            page = self.data("douyin_list_messages", cursor=cursor, limit=200)
            cursor = page["next_cursor"]
            if not page["messages"]:
                return cursor
            time.sleep(3)

    def await_job(self, job):
        """The job once it rests: a send is a job, and the first call may return before it ends."""
        until(lambda: job["state"] in RESTING or self._poll(job), AGENT_TIMEOUT_S, f"job {job['job_id']} resting")
        return job

    def _poll(self, job):
        job.update(self.data("douyin_get_job", job_id=job["job_id"], wait_ms=30000)["job"])
        return job["state"] in RESTING

    def reached(self, job, state):
        events = self.data("douyin_get_job", job_id=job["job_id"], include_events=True)["job"]["events"]
        return state in [e["to_state"] for e in events]


@pytest.fixture(scope="module")
def stack():
    with running_stack(ROOT / "compose.yaml", ROOT / "compose.fake.yaml") as s:
        yield s


@pytest.fixture(scope="module")
def fake(stack):
    page = FakePage(stack)
    logs = lambda: stack.compose("logs", "--no-color", "--tail", "80", check=False).stdout  # noqa: E731
    until(lambda: page.evaluate("() => typeof window.__fake") == "object", 150,
          "Chrome, started by the service, on the fake page", on_timeout=logs)
    # One fan, no history: whatever the service delivers from here on is what the test added.
    page.load({"conversations": [{"secUid": FAN, "nickname": NICKNAME, "shortId": "7001", "messages": []}],
               "active": None})
    return page


@pytest.fixture(scope="module")
def agent(stack, fake):
    agent = Agent(stack)

    def ready_and_listed():
        status = agent.data("douyin_account_status")
        chats = agent.data("douyin_list_chats")["chats"]
        return status["state"] == "ready" and any(c["conversation_id"] == FAN for c in chats)

    until(ready_and_listed, 90, "the service ready, with the fake fan listed",
          on_timeout=lambda: stack.compose("logs", "--no-color", "--tail", "80", check=False).stdout)
    return agent


# ------------------------------------------------------------------------- the stack itself, before the clauses
def test_the_service_runs_in_fake_page_mode_behind_the_bearer_token(stack, agent):
    envelope = agent.call("douyin_account_status")
    assert envelope["meta"]["adapter"] == "simulator"  # fake-page mode: the chat URL is not Douyin's
    status, _, body = agent.http("GET", "/healthz", authorized=False)
    assert status == 200 and json.loads(body)["status"] == "ok"  # the health routes take no token
    status, headers, _ = agent.http("POST", "/mcp", b"{}", {"Content-Type": "application/json"}, authorized=False)
    assert status == 401 and "Bearer" in headers["WWW-Authenticate"]  # every other route does


# ---------------------------------------------------------------------------------------- the four clauses
def test_a_message_added_to_the_fake_page_comes_out_of_list_messages_through_its_cursor(agent, fake):
    before = agent.settled_cursor()

    fake.receive(FAN, {"text": "你好，在吗"})
    first = agent.data("douyin_list_messages", cursor=before, wait_ms=20000)

    assert [m["text"] for m in first["messages"]] == ["你好，在吗"]
    message = first["messages"][0]
    assert (message["direction"], message["conversation_id"]) == ("inbound", FAN)
    # The cursor it returned is the way on: nothing is waiting behind it until the next message, which comes out
    # of it and nothing before it does again.
    assert agent.data("douyin_list_messages", cursor=first["next_cursor"])["messages"] == []
    fake.receive(FAN, {"text": "第二条"})
    second = agent.data("douyin_list_messages", cursor=first["next_cursor"], wait_ms=20000)
    assert [m["text"] for m in second["messages"]] == ["第二条"]


def test_a_send_text_job_reaches_locally_confirmed_against_the_same_fake_page(agent, fake):
    chat = next(c for c in agent.data("douyin_list_chats")["chats"] if c["conversation_id"] == FAN)
    assert chat["sendable"], chat["not_sendable_reason"]

    sent = agent.data("douyin_send_text", conversation_id=FAN, request_id=f"row10-text-{uuid.uuid4().hex[:8]}",
                      text="收到，谢谢", wait_ms=60000)
    job = agent.await_job(sent["job"])

    assert agent.reached(job, "locally_confirmed"), job
    delivered = [m for m in fake.conversation(FAN)["messages"] if m["fromMe"] and m["type"] == 7]
    assert [(m["text"], m["status"]) for m in delivered] == [("收到，谢谢", "")]
    assert delivered[0]["serverId"]  # the fake server acknowledged it, as Douyin's would


def test_an_encrypted_image_on_the_fake_page_comes_out_of_fetch_media_decrypted(agent, fake):
    try:
        from fake_douyin import fake_image
    except ImportError:
        pytest.fail("the fake page cannot serve an encrypted image yet: tests/fake_douyin has no fake_image.py, no "
                    "`__fake.config.imageBase` and no /large/<id> route. ROADMAP row 10 says it does; see the report "
                    "of the build that wrote this test for the patch")
    plain = fake_image.png()
    before = agent.settled_cursor()

    # The image URLs name the fake page's own origin, which the service fetches from in fake-page mode and nowhere
    # but Douyin's CDN otherwise; the key is the page's default, the one the served bytes are encrypted under.
    fake.evaluate("(size) => { window.__fake.config.imageBase = location.origin;"
                  " window.__fake.receive('%s', {type: 27, dataSize: size}); return true; }" % FAN, len(plain))
    got = agent.data("douyin_list_messages", cursor=before, wait_ms=20000)

    (image_message,) = got["messages"]
    (attachment,) = image_message["attachments"]
    for variant in ("large", "original"):
        fetched = agent.data("douyin_fetch_media", media_id=attachment["media_id"], variant=variant, inline="never")
        ref = fetched["image"]
        assert (ref["mime_type"], ref["width"], ref["height"]) == ("image/png", 4, 4)
        assert ref["sha256"] == hashlib.sha256(plain).hexdigest()
        status, headers, body = agent.http("GET", ref["download"]["path"])
        assert status == 200 and body == plain  # the picture itself, not the ciphertext the page serves


def test_a_send_media_job_walks_the_send_file_dialog_to_locally_confirmed(agent, fake):
    upload = agent.upload(png(8, 8), "row10.png")

    sent = agent.data("douyin_send_media", conversation_id=FAN, request_id=f"row10-media-{uuid.uuid4().hex[:8]}",
                      media_id=upload["media_id"], wait_ms=60000)
    job = agent.await_job(sent["job"])

    assert agent.reached(job, "locally_confirmed"), job
    state = fake.state()
    assert state["modal"] is None  # the dialog it opened is closed again
    images = [m for m in fake.conversation(FAN)["messages"] if m["fromMe"] and m["type"] == 27]
    assert [m["status"] for m in images] == [""] and images[0]["serverId"]  # delivered, not 发送中 or 发送失败
