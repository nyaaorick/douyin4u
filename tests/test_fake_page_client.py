# encoding:utf-8

"""The whole client, on its own page thread, attached over CDP to the fake page.

Everything else in the suite calls the page-thread methods on a stand-in for
Playwright's page. These start a headless Chromium with a debug port on a free
port (never 9222, which belongs to whatever else runs on this machine), open
the fake chat page in it, and let ``Douyin(chat_url=...)`` find it, read it
and type into it exactly as it would the real one. They skip unless
``DOUYIN4U_TEST_CHROME`` names a browser binary.
"""

import json
import socket
import time

import pytest

from douyin4u.client import Douyin
from douyin4u.outbound import STATUS_OK
from fakes import RecordingSink

FAN = "MS4wfan1"
SCENARIO = {
    "conversations": [
        {"secUid": FAN, "nickname": "小明", "shortId": "7001", "firstSeq": 59,
         "messages": [{"text": "在吗"}, {"text": "我在的", "fromMe": True}]},
        {"secUid": "MS4wfan2", "nickname": "小红", "shortId": "7002", "messages": [{"text": "hi"}]},
    ],
    "active": FAN,
}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    assert port != 9222
    return port


def _until(predicate, seconds=15.0, what="the condition"):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    pytest.fail(f"timed out after {seconds}s waiting for {what}")


@pytest.fixture
def debug_browser(playwright_driver, chrome_path, fake_site, tmp_path):
    """A headless browser on a free debug port, its one tab on the fake chat
    page. ``(cdp_url, chat_url, page)``; ``page`` is the test thread's own
    handle on the tab, for driving the fake."""
    port = _free_port()
    context = playwright_driver.chromium.launch_persistent_context(
        str(tmp_path / "profile"), executable_path=chrome_path, headless=True,
        args=[f"--remote-debugging-port={port}", "--remote-debugging-address=127.0.0.1"],
        viewport={"width": 1280, "height": 800},
    )
    page = context.pages[0] if context.pages else context.new_page()
    chat_url = f"{fake_site}/chat"
    page.goto(chat_url)
    page.evaluate("s => window.__fake.load(s)", SCENARIO)
    yield f"http://127.0.0.1:{port}", chat_url, page
    context.close()


@pytest.fixture
def attached(debug_browser):
    cdp_url, chat_url, page = debug_browser
    dy = Douyin(cdp_url, sink=RecordingSink(), chat_url=chat_url, launch_browser=False,
                tick_min_seconds=0.2, tick_max_seconds=0.4)
    assert dy.start() is True, dy.last_error
    yield dy, page
    dy.cleanup()
    dy._thread.join(10)


def _fake_state(page):
    return json.loads(page.evaluate("() => window.__fake.state()"))


def test_the_client_attaches_to_the_configured_chat_page_and_reads_it_as_ready(attached):
    dy, _ = attached

    _until(lambda: dy.status().state == "ready", what="page_state ready")
    _until(lambda: any(call[0] == "roster" and set(call[1]) == {FAN, "MS4wfan2"} for call in dy._sink.calls),
           what="the roster")


def test_the_status_of_a_running_page_thread_is_live_and_stops_with_it(attached):
    """The heartbeat behind evidence.observed_at moves while the thread runs,
    and a stopped thread says so rather than keeping its last state."""
    dy, _ = attached
    first = _until(lambda: dy.status().checked_at_ms, what="a first check")
    _until(lambda: (dy.status().checked_at_ms or 0) > first, what="a later check")
    assert dy.status().thread_running is True

    dy.cleanup()
    dy._thread.join(10)

    assert dy.status().thread_running is False


def test_a_fan_message_written_after_first_sight_is_handed_out(attached):
    dy, page = attached
    # First sight of the open conversation starts after its newest message.
    _until(lambda: dy._sink.position(FAN) == 60, what="the first-sight baseline")

    page.evaluate("f => window.__fake.receive(f, {text: '新消息'})", FAN)

    (msg,) = _until(lambda: dy._sink.delivered, what="the new message")
    assert (msg.content, msg.seq, msg.is_self) == ("新消息", 61, False)
    assert ("messages", FAN, [msg.id], 61) in dy._sink.calls


def test_a_reply_is_typed_into_the_fake_page_and_confirmed(attached):
    dy, page = attached
    _until(lambda: dy.status().state == "ready", what="page_state ready")

    handle = dy.submit_text("收到", FAN)
    _until(lambda: handle.done, seconds=30, what="the send's end")
    result = handle.result

    assert result.status == STATUS_OK and (result.sent, result.total) == (1, 1)
    sent = [m["text"] for m in _fake_state(page)["conversations"][0]["messages"] if m["fromMe"]]
    assert sent[-1] == "收到"
