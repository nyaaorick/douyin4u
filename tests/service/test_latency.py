# encoding:utf-8

"""Chromium integration latency test for ROADMAP 11b (D4U-11b).

Contract (Latency, ruled 2026-11-29): a message shown on the page is read on
change rather than waiting for the next 2-5 s scan tick, and reaches the index
within 1 s of appearing on screen. This runs the real service, store, adapter
and Douyin client with its default scan tick cadence against the fake chat page
in headless Chrome, injects 20 single messages into a conversation that is not
open, and checks the median latency using 11a's ``timings`` along with ordering,
deduplication and the roster-first rule.
"""

import statistics
import time

import pytest

pytest.importorskip("mcp")

from conftest import TOKEN  # noqa: E402
from douyin4u.service.adapter import DouyinChannel  # noqa: E402
from douyin4u.service.app import Service, create_app  # noqa: E402
from douyin4u.service.config import Settings  # noqa: E402
from service.test_end_to_end import Agent, FAN, FakeTab, OTHER, _fake_state, _until  # noqa: E402


@pytest.fixture
def latency_agent(chrome_path, fake_site, tmp_path):
    """The whole service on the fake page with the production default scan tick
    (2-5 s), so meeting the 1 s bound proves fast between-tick reading."""
    page = FakeTab(chrome_path, f"{fake_site}/chat?isPopup=1", str(tmp_path / "profile"))
    settings = Settings(token=TOKEN, data_dir=str(tmp_path / "data"), chat_url=page.chat_url,
                        max_sends_per_hour=30, max_sends_per_day=200)
    assert settings.fake_page_mode
    channel = DouyinChannel(page.cdp_url, chat_url=page.chat_url, launch_browser=False,
                            active_hours="00:00-23:59")
    service = Service(settings, channel)
    running = Agent(create_app(service))
    try:
        yield running, page, service
    finally:
        running.close()
        service.store.close()
        page.close()


def test_unopened_conversation_messages_are_indexed_within_one_second(latency_agent):
    """D4U-11b acceptance: 20 single messages injected into an unopened
    conversation on the fake page in Chrome are indexed with median latency
    <= 1000 ms (timed by 11a's timings), with no duplicates, no reordering,
    and without ever clicking the conversation open."""
    agent, page, service = latency_agent
    agent.ready_with(FAN, OTHER)
    # Wait for the first scan to finish baselining OTHER (FAN's first sight
    # rechecks after 0.8 s before _read_from_roster runs).
    _until(lambda: service.store.positions().get(OTHER) is not None, 30, "OTHER to be baselined")
    assert _fake_state(page)["active"] == FAN
    cursor = agent.latest_cursor()

    latencies = []
    delivered = []
    expected_texts = [f"未打开消息-{i}" for i in range(1, 21)]
    for i, text in enumerate(expected_texts, 1):
        # Vary phase across the fast-read cycle instead of phase-locking to one offset.
        time.sleep(((i * 37) % 190) / 1000.0)
        shown_at = page.evaluate(
            "(a) => { const t = Date.now(); window.__fake.receive(a.fan, {text: a.text}); return t; }",
            {"fan": OTHER, "text": text},
        )
        res = agent.data("douyin_list_messages", cursor=cursor, conversation_id=OTHER, wait_ms=10000)
        msgs = res["messages"]
        assert len(msgs) == 1, f"iteration {i}: expected 1 message, got {msgs}"
        cursor = res["next_cursor"]
        msg = msgs[0]
        timings = msg["timings"]
        assert isinstance(timings["seen_at"], int) and isinstance(timings["indexed_at"], int)
        assert shown_at <= timings["indexed_at"]
        assert timings["seen_at"] <= timings["indexed_at"]
        latencies.append(timings["indexed_at"] - shown_at)
        delivered.append(msg)

    # Confirm no duplicate redelivery arrives on a subsequent read.
    time.sleep(0.4)
    trailing = agent.data("douyin_list_messages", cursor=cursor, conversation_id=OTHER, wait_ms=0)["messages"]
    assert trailing == []

    assert [m["text"] for m in delivered] == expected_texts
    assert len({m["message_id"] for m in delivered}) == 20
    assert len({m["source"]["source_message_id"] for m in delivered}) == 20
    assert _fake_state(page)["active"] == FAN  # roster-first: OTHER was never clicked open

    median_ms = statistics.median(latencies)
    assert median_ms <= 1000, f"median latency {median_ms:.1f} ms exceeded 1000 ms (latencies={latencies})"
