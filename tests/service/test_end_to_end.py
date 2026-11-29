# encoding:utf-8

"""The whole service on the fake page: ROADMAP row 10's clauses, on the host.

The real app (bearer gate, MCP endpoint, tools, job executor, index), the
adapter, and the library's Douyin client on its own page thread, attached
over CDP to a headless Chromium whose one tab is the fake chat page
(tests/fake_douyin/). Every tool is called through ``/mcp`` with the bearer
token, by the MCP SDK's own client, over the ASGI transport: no socket, no
Docker. The app's event loop runs on a thread of its own, and so does the
Playwright that drives the fake page: the synchronous API leaves an event
loop running on the thread that started it, and the rest of the service's
tests call ``asyncio.run`` on the main one.

Clauses proven here:
- a message a fan writes on the page comes out of douyin_list_messages
  through its cursor (the open conversation, and one read from the roster
  alone); a conversation with no messages is listed by douyin_list_chats;
- a douyin_send_text job reaches locally_confirmed, and the line's own
  message comes back with origin "api";
- douyin_fetch_media decrypts an encrypted image the fake page serves
  (tests/fake_douyin/fake_image.py is its picture, server.py serves it);
- a douyin_send_media job walks the send-file dialog to locally_confirmed.

They skip unless DOUYIN4U_TEST_CHROME names a browser binary, bar the last test, which needs none: it is a
service whose browser never answers.
"""

import asyncio
import hashlib
import io
import json
import queue
import socket
import threading
import time
import uuid

import pytest

pytest.importorskip("mcp")

from conftest import TOKEN, envelope_of, http_client, mcp_client  # noqa: E402
from douyin4u.client import Douyin  # noqa: E402
from fake_chrome import Clock  # noqa: E402
from fake_douyin import fake_image  # noqa: E402
from douyin4u.service.adapter import DouyinChannel  # noqa: E402
from douyin4u.service.app import Service, create_app  # noqa: E402
from douyin4u.service.config import Settings  # noqa: E402

FAN = "MS4wLjABAAAA-e2e-fan"
OTHER = "MS4wLjABAAAA-e2e-other"
EMPTY = "MS4wLjABAAAA-e2e-empty"
SCENARIO = {
    "conversations": [
        {"secUid": FAN, "nickname": "小明", "shortId": "7101", "firstSeq": 59,
         "messages": [{"text": "在吗"}, {"text": "我在的", "fromMe": True}]},
        {"secUid": OTHER, "nickname": "小红", "shortId": "7102", "firstSeq": 10, "messages": [{"text": "hi"}]},
        {"secUid": EMPTY, "nickname": "新粉丝", "shortId": "7103", "messages": []},
    ],
    "active": FAN,
}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    assert port != 9222
    return port


def _until(predicate, seconds=30.0, what="the condition", every=0.2):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(every)
    pytest.fail(f"timed out after {seconds}s waiting for {what}")


def png(width=8, height=8) -> bytes:
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (width, height), (200, 30, 30)).save(out, format="PNG")
    return out.getvalue()


class FakeTab:
    """A headless Chromium on a free debug port, its one tab on the fake chat
    page with the scenario loaded, driven by a Playwright of its own on a
    thread of its own (see the module docstring). ``evaluate`` runs a script
    in the tab and answers its result."""

    def __init__(self, chrome_path: str, chat_url: str, profile: str):
        self.cdp_url = f"http://127.0.0.1:{_free_port()}"
        self.chat_url = chat_url
        self._calls = queue.Queue()
        self._ready = queue.Queue()
        self._thread = threading.Thread(target=self._run, args=(chrome_path, profile), name="e2e-fake-tab",
                                        daemon=True)
        self._thread.start()
        ok, error = self._ready.get(timeout=60)
        if not ok:
            raise error

    def _run(self, chrome_path: str, profile: str) -> None:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            try:
                context = p.chromium.launch_persistent_context(
                    profile, executable_path=chrome_path, headless=True,
                    args=[f"--remote-debugging-port={self.cdp_url.rsplit(':', 1)[1]}",
                          "--remote-debugging-address=127.0.0.1"],
                    viewport={"width": 1280, "height": 800})
                page = context.pages[0] if context.pages else context.new_page()
                page.goto(self.chat_url)
                page.evaluate("s => window.__fake.load(s)", SCENARIO)
            except Exception as e:
                self._ready.put((False, e))
                return
            self._ready.put((True, None))
            while True:
                call = self._calls.get()
                if call is None:
                    break
                js, arg, reply = call
                try:
                    reply.put((True, page.evaluate(js, arg)))
                except Exception as e:
                    reply.put((False, e))
            context.close()

    def evaluate(self, js: str, arg=None):
        reply = queue.Queue()
        self._calls.put((js, arg, reply))
        ok, value = reply.get(timeout=30)
        if not ok:
            raise value
        return value

    def close(self) -> None:
        self._calls.put(None)
        self._thread.join(30)


@pytest.fixture
def fake_tab(chrome_path, fake_site, tmp_path):
    """The fake chat page, loaded before the service's index exists, so all
    of it is history to the service."""
    tab = FakeTab(chrome_path, f"{fake_site}/chat?isPopup=1", str(tmp_path / "profile"))
    yield tab
    tab.close()


class Agent:
    """The agent's side: the app running on a loop thread of its own, and
    calls through /mcp with the bearer token."""

    def __init__(self, app):
        self.app = app
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, name="e2e-app", daemon=True)
        self.thread.start()
        self._up = threading.Event()
        self._down = asyncio.Event()
        # The lifespan is entered and left by one task, as a server does.
        self._serving = asyncio.run_coroutine_threadsafe(self._serve(), self.loop)
        while not self._up.wait(0.1):  # the service starts: the page thread attaches
            if self._serving.done():
                self._serving.result()

    async def _serve(self):
        async with self.app.starlette.router.lifespan_context(self.app.starlette):
            self._up.set()
            await self._down.wait()

    def _run(self, coro, timeout=90):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def close(self):
        self.loop.call_soon_threadsafe(self._down.set)
        self._serving.result(60)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(10)

    def call(self, tool, **arguments) -> dict:
        async def go():
            async with mcp_client(self.app, TOKEN) as client:
                return envelope_of(await client.call_tool(tool, arguments))
        return self._run(go())

    def send(self, tool, seconds=15.0, **arguments) -> dict:
        """A send, called again while it is refused as unread_messages, as an
        agent does: the index catches up within a scan or two of the page
        being ready (a fan first seen is read twice, 0.8 s apart)."""
        def accepted():
            env = self.call(tool, **arguments)
            unread = not env["ok"] and env["error"]["details"].get("reason") == "unread_messages"
            assert env["ok"] or unread, env["error"]
            return env["data"] if env["ok"] else None
        return _until(accepted, seconds, f"{tool} to be taken", every=0.3)

    def data(self, tool, **arguments) -> dict:
        env = self.call(tool, **arguments)
        assert env["ok"], env["error"]
        return env["data"]

    def upload(self, body: bytes, filename: str) -> dict:
        async def go():
            async with http_client(self.app, TOKEN) as hc:
                return await hc.post("/v1/accounts/default/uploads", content=body,
                                     headers={"X-Heron-Filename": filename})
        response = self._run(go())
        assert response.status_code == 201, response.text
        return response.json()["data"]

    def get(self, path: str):
        async def go():
            async with http_client(self.app, TOKEN) as hc:
                return await hc.get(path)
        return self._run(go())

    # ------------------------------------------------------ waiting on it
    def ready_with(self, *conversations, seconds=30.0):
        """Until the account is ready and each conversation is sendable."""
        def check():
            if self.data("douyin_account_status")["state"] != "ready":
                return False
            chats = {c["conversation_id"]: c for c in self.data("douyin_list_chats")["chats"]}
            return all(chats.get(c, {}).get("sendable") for c in conversations) and chats
        return _until(check, seconds, f"ready, with {conversations} sendable", every=0.3)

    def latest_cursor(self) -> str:
        return self.data("douyin_list_messages", cursor="latest", limit=1)["next_cursor"]

    def job_at_rest(self, job: dict) -> dict:
        while job["state"] in ("queued", "running"):
            job = self.data("douyin_get_job", job_id=job["job_id"], wait_ms=30000)["job"]
        return job

    def next_messages(self, cursor: str, *, until, seconds=20.0, **filters) -> list:
        """Every message from *cursor* on, long-polled through the cursor,
        until what was seen satisfies *until*."""
        seen = []
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            page = self.data("douyin_list_messages", cursor=cursor, wait_ms=5000, **filters)
            seen += page["messages"]
            cursor = page["next_cursor"]
            if until(seen):
                return seen
        pytest.fail(f"the messages never came within {seconds}s; saw {seen}")


@pytest.fixture
def agent(fake_tab, tmp_path):
    page = fake_tab
    cdp_url, chat_url = page.cdp_url, page.chat_url
    settings = Settings(token=TOKEN, data_dir=str(tmp_path / "data"), chat_url=chat_url,
                        max_sends_per_hour=30, max_sends_per_day=200)
    assert settings.fake_page_mode
    channel = DouyinChannel(cdp_url, chat_url=chat_url, launch_browser=False, active_hours="00:00-23:59",
                            tick_min_seconds=0.3, tick_max_seconds=0.6)
    service = Service(settings, channel)
    running = Agent(create_app(service))
    yield running, page
    running.close()
    service.store.close()


def _fake_state(page) -> dict:
    return json.loads(page.evaluate("() => window.__fake.state()"))


def _conversation(page, sec_uid) -> dict:
    return next(c for c in _fake_state(page)["conversations"] if c["secUid"] == sec_uid)


# ================================================================ the clauses
def test_a_fan_message_on_the_page_comes_out_through_the_cursor(agent):
    agent, page = agent
    chats = agent.ready_with(FAN, OTHER, EMPTY)
    assert chats[EMPTY]["display_name"] == "新粉丝" and chats[EMPTY]["last_message_at"] is None
    cursor = agent.latest_cursor()

    # The open conversation, and one read from the roster alone (no click).
    page.evaluate("f => window.__fake.receive(f, {text: '新消息'})", FAN)
    page.evaluate("f => window.__fake.receive(f, {text: '你好呀'})", OTHER)

    seen = agent.next_messages(cursor, until=lambda seen: len(seen) >= 2)
    got = {(m["conversation_id"], m["text"], m["direction"], m["origin"]) for m in seen}
    assert got == {(FAN, "新消息", "inbound", None), (OTHER, "你好呀", "inbound", None)}
    assert all("gap_before" not in m for m in seen)  # history before first sight is not a gap
    for message in seen:
        timings = message["timings"]
        assert isinstance(timings["seen_at"], int) and isinstance(timings["indexed_at"], int)
        assert timings["seen_at"] <= timings["indexed_at"]
    assert _fake_state(page)["active"] == FAN  # nothing was opened to read OTHER


def test_a_two_line_send_text_job_reports_ordered_write_once_timings(agent):
    """D4U-11a acceptance #1: a two-line reply on the fake page reports every stage timestamp
    in order and never overwrites them once written."""
    agent, page = agent
    agent.ready_with(FAN)
    cursor = agent.latest_cursor()

    sent = agent.send("douyin_send_text", conversation_id=FAN, request_id=f"e2e-2line-{uuid.uuid4().hex[:8]}",
                      text="第一行\n第二行", wait_ms=60000)
    job = agent.job_at_rest(sent["job"])

    assert job["state"] == "locally_confirmed", job
    assert (job["result"]["lines_total"], job["result"]["lines_sent"]) == (2, 2)
    got = agent.data("douyin_get_job", job_id=job["job_id"])["job"]
    t = got["timings"]
    assert len(t["lines"]) == 2
    l0, l1 = t["lines"]
    stamps = [
        t["queued_at"], t["handed_at"], t["started_at"],
        l0["first_key_at"], l0["enter_at"], l0["confirmed_at"],
        l1["first_key_at"], l1["enter_at"], l1["confirmed_at"],
        t["ended_at"],
    ]
    assert all(isinstance(v, int) for v in stamps), t
    assert stamps == sorted(stamps), t

    # Once the outbound messages are ingested (updating confirmation.message_id), timings stay identical.
    seen = agent.next_messages(cursor, conversation_id=FAN,
                               until=lambda msgs: sum(m["text"] in ("第一行", "第二行") for m in msgs) >= 2)
    assert all(isinstance(m["timings"]["seen_at"], int) and isinstance(m["timings"]["indexed_at"], int) for m in seen)
    later = agent.data("douyin_get_job", job_id=job["job_id"])["job"]
    assert later["timings"] == t


def test_a_send_text_job_is_locally_confirmed_and_its_message_reads_api(agent):
    agent, page = agent
    agent.ready_with(FAN)
    cursor = agent.latest_cursor()

    sent = agent.send("douyin_send_text", conversation_id=FAN, request_id=f"e2e-text-{uuid.uuid4().hex[:8]}",
                      text="收到，谢谢", wait_ms=60000)
    job = agent.job_at_rest(sent["job"])

    assert job["state"] == "locally_confirmed", job
    assert (job["result"]["lines_total"], job["result"]["lines_sent"]) == (1, 1)
    # Confirmed by its bubble, which the server gives its ids a moment later.
    delivered = _until(lambda: [m for m in _conversation(page, FAN)["messages"]
                                if m["fromMe"] and m["text"] == "收到，谢谢" and m["serverId"]], 5, "the ack")
    assert len(delivered) == 1

    seen = agent.next_messages(cursor, conversation_id=FAN,
                               until=lambda seen: any(m["text"] == "收到，谢谢" for m in seen))
    (own,) = [m for m in seen if m["text"] == "收到，谢谢"]
    assert own["direction"] == "outbound"
    assert own["origin"] == "api" and own["source"]["source_message_id"] == delivered[0]["serverId"]


def test_fetch_media_decrypts_an_encrypted_image_from_the_fake_page(agent):
    agent, page = agent
    agent.ready_with(FAN)
    plain = fake_image.png()
    cursor = agent.latest_cursor()

    # The image's URLs name the fake page's own origin, which a fake-page
    # service fetches from; its key is the page's default, the one the served
    # ciphertext opens with.
    page.evaluate("(a) => window.__fake.receive(a.fan, {type: 27, dataSize: a.size})",
                  {"fan": FAN, "size": len(plain)})
    seen = agent.next_messages(cursor, until=lambda seen: any(m["type"] == "image" for m in seen))

    (attachment,) = [m for m in seen if m["type"] == "image"][0]["attachments"]
    for variant in ("large", "original"):
        ref = agent.data("douyin_fetch_media", media_id=attachment["media_id"], variant=variant,
                         inline="never")["image"]
        assert ref["sha256"] == hashlib.sha256(plain).hexdigest() and ref["mime_type"] == "image/png"
        download = agent.get(ref["download"]["path"])
        assert download.status_code == 200 and download.content == plain


def test_a_send_media_job_walks_the_dialog_to_locally_confirmed(agent):
    agent, page = agent
    agent.ready_with(FAN)
    cursor = agent.latest_cursor()
    upload = agent.upload(png(), "e2e.png")

    sent = agent.send("douyin_send_media", conversation_id=FAN, request_id=f"e2e-media-{uuid.uuid4().hex[:8]}",
                      media_id=upload["media_id"], wait_ms=60000)
    job = agent.job_at_rest(sent["job"])

    assert job["state"] == "locally_confirmed", job
    assert job["result"]["method_used"] == "file_input"
    assert _fake_state(page)["modal"] is None  # the dialog it opened is closed again
    images = [m for m in _conversation(page, FAN)["messages"] if m["fromMe"] and m["type"] == 27]
    assert [m["status"] for m in images] == [""] and images[0]["serverId"]  # delivered, not 发送中 or 发送失败

    seen = agent.next_messages(cursor, conversation_id=FAN,
                               until=lambda seen: any(m["type"] == "image" for m in seen))
    (own,) = [m for m in seen if m["type"] == "image"]
    assert (own["direction"], own["origin"]) == ("outbound", "api")


def test_a_second_verification_over_the_login_dialog_reads_restricted_and_asks_for_the_verification(agent):
    """Live, 2026-11-17: after the QR scan the panel lay over the login dialog and the account read ``logged_out``,
    asking for a QR that had been scanned. It reads ``restricted`` now, and what is asked of the person is the
    verification (douyin-mcp.md, `douyin_account_status`)."""
    agent, page = agent
    agent.ready_with(FAN)
    page.evaluate("""() => {
        const dialog = document.createElement('div');
        dialog.className = 'douyin_login_new_class';
        document.body.appendChild(dialog);
        window.__fake.cover('second_verify_mask-x');
    }""")

    status = _until(lambda: (lambda s: s if s["state"] != "ready" else None)(agent.data("douyin_account_status")),
                    30, "the page to stop reading ready")

    assert (status["state"], status["next_action"]["code"]) == ("restricted", "complete_security_verification")


def test_a_slow_upload_keeps_its_job_running_to_locally_confirmed_and_never_unknown(agent):
    """An image gets up to 30 s after its click, a text line 2.7 s (douyin-mcp.md, ruled 2026-11-17): the ids come 4 s
    after the click here, past what the final review allowed, and the job is never told as unknown meanwhile."""
    agent, page = agent
    agent.ready_with(FAN)
    page.evaluate("() => { window.__fake.config.imageAckDelayMs = 4000; }")
    upload = agent.upload(png(), "slow.png")

    sent = agent.send("douyin_send_media", conversation_id=FAN, request_id=f"e2e-slow-{uuid.uuid4().hex[:8]}",
                      media_id=upload["media_id"], wait_ms=0)
    seen = [sent["job"]["state"]]
    while seen[-1] in ("queued", "running"):
        seen.append(agent.data("douyin_get_job", job_id=sent["job"]["job_id"], wait_ms=500)["job"]["state"])
    job = agent.data("douyin_get_job", job_id=sent["job"]["job_id"])["job"]

    assert "running" in seen and seen[-1] == "locally_confirmed", seen
    states = [e["to_state"] for e in job["events"]]
    assert "unknown" not in states and states[-2:] == ["running", "locally_confirmed"], states


def test_an_image_file_reaches_chrome_by_its_path_not_through_scripted_events(agent):
    """With ``is_local`` the driver hands Chrome the file's path (``DOM.setFileInputFiles``), and the page's
    ``change`` event is the browser's own. Without it the driver reads the file, builds a ``File`` in the page and
    dispatches ``input`` and ``change`` itself: ``isTrusted: false``, which the page can report (review 7, G-11)."""
    agent, page = agent
    agent.ready_with(FAN)
    page.evaluate("""() => {
        const input = document.querySelector('input[type="file"]');
        window.__uploads = [];
        input.addEventListener('change', (e) => window.__uploads.push({
            trusted: e.isTrusted, name: input.files[0] && input.files[0].name, size: input.files[0] && input.files[0].size}),
            true);
        return true;
    }""")
    upload = agent.upload(png(), "agent-out-0001.png")

    sent = agent.send("douyin_send_media", conversation_id=FAN, request_id=f"e2e-trust-{uuid.uuid4().hex[:8]}",
                      media_id=upload["media_id"], wait_ms=60000)
    job = agent.job_at_rest(sent["job"])

    assert job["state"] == "locally_confirmed", job
    (heard,) = page.evaluate("() => window.__uploads")
    assert heard["trusted"] is True
    # The page sees the constant name of the content's kind, never the caller's (douyin-mcp.md, the name the page sees).
    assert heard["name"] == "image.png" and heard["size"] == len(png())


def test_a_service_whose_first_attach_fails_repairs_it_then_reports_failed_and_keeps_serving(tmp_path, monkeypatch):
    """No browser ever answers. The first attach fails at start, and the service takes the lost connection's
    bounded steps (6, waiting 1, 2, 4, 8, 16 s), `starting` meanwhile; spent, the account is `failed` with the
    reason in the page detail, and the process serves on: no exit, so no container restart loop."""
    clock, waits, go = Clock(int(time.time() * 1000)), [], threading.Event()

    def sleep_ms(self, ms):  # the waits, held until the test has looked, then taken at once by the clock
        waits.append(ms)
        go.wait(30)
        clock.advance(ms)

    monkeypatch.setattr(Douyin, "_sleep_ms", sleep_ms)
    chat_url = f"http://127.0.0.1:{_free_port()}/chat"
    cdp_url = f"http://127.0.0.1:{_free_port()}"  # nothing listens there, and no browser is to be started
    settings = Settings(token=TOKEN, data_dir=str(tmp_path / "data"), chat_url=chat_url)
    channel = DouyinChannel(cdp_url, chat_url=chat_url, launch_browser=False, active_hours="00:00-23:59",
                            clock=clock)
    service = Service(settings, channel)
    agent = Agent(create_app(service))
    try:
        _until(lambda: waits, 10, "the first repair step to have failed")
        status = agent.data("douyin_account_status")
        assert (status["state"], status["next_action"]["code"]) == ("starting", "wait")

        go.set()
        failed = _until(lambda: (lambda s: s if s["state"] == "failed" else None)(
            agent.data("douyin_account_status")), 30, "the repairs to be spent")

        assert waits == [1000, 2000, 4000, 8000, 16000, 0]
        assert failed["next_action"]["code"] == "check_runtime"
        detail = failed["page"]["detail"]
        assert cdp_url in detail and "a person is needed" in detail
        assert agent.get("/healthz").status_code == 200
        assert agent.data("douyin_list_chats")["chats"] == []
    finally:
        go.set()
        agent.close()
        service.store.close()
