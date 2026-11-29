# encoding:utf-8

"""Chromium integration latency tests for ROADMAP 11b and 11c (D4U-11b, D4U-11c).

Contract (Latency, ruled 2026-11-29):
- 11b: a message shown on the page is read on change rather than waiting for
  the next 2-5 s scan tick, and reaches the index within 1 s of appearing on
  screen.
- 11c: a queued send is handed over on a dedicated roster read made for it,
  not at the next tick; on an idle ``ready`` page it reaches ``running`` within
  0.5 s (median of 20, timed by 11a's ``timings``), while the hand-over checks
  (``answered_elsewhere`` and ``unread_messages``) still run on that fresh
  roster.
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


def _make_agent(chrome_path, fake_site, tmp_path, **channel_kwargs):
    page = FakeTab(chrome_path, f"{fake_site}/chat?isPopup=1", str(tmp_path / "profile"))
    settings = Settings(token=TOKEN, data_dir=str(tmp_path / "data"), chat_url=page.chat_url,
                        max_sends_per_hour=30, max_sends_per_day=200)
    assert settings.fake_page_mode
    channel = DouyinChannel(page.cdp_url, chat_url=page.chat_url, launch_browser=False, **channel_kwargs)
    service = Service(settings, channel)
    running = Agent(create_app(service))
    return running, page, service


@pytest.fixture
def latency_agent(chrome_path, fake_site, tmp_path):
    """The whole service on the fake page with the production default scan tick
    (2-5 s), so meeting the 1 s / 0.5 s bounds proves fast reading and
    dedicated hand-over roster reads."""
    running, page, service = _make_agent(chrome_path, fake_site, tmp_path, active_hours="00:00-23:59")
    try:
        yield running, page, service
    finally:
        running.close()
        service.store.close()
        page.close()


@pytest.fixture
def handover_check_agent(chrome_path, fake_site, tmp_path):
    """Real service on the fake page with a 30 s scan tick and active hours
    closed (so a burst in an unopened conversation stays unread rather than
    being opened by a scan tick): proves the hand-over checks evaluate against
    the dedicated roster read made for the queued send."""
    running, page, service = _make_agent(chrome_path, fake_site, tmp_path, active_hours=None,
                                         tick_min_seconds=30.0, tick_max_seconds=30.0)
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


def test_idle_ready_send_starts_within_half_a_second(latency_agent):
    """D4U-11c acceptance: 20 sends queued on an idle ready fake page in Chrome
    (with default 2-5 s scan tick) reach running with median latency
    (started_at - queued_at) <= 500 ms, timed by 11a's timings."""
    agent, page, service = latency_agent
    agent.ready_with(FAN, OTHER)
    _until(lambda: service.store.positions().get(FAN) is not None and service.store.positions().get(OTHER) is not None,
           30, "FAN and OTHER to be baselined")
    assert _fake_state(page)["active"] == FAN

    latencies = []
    for i in range(1, 21):
        # Vary phase across the idle poll / fast-read cycle instead of locking to one offset.
        time.sleep(((i * 37) % 190) / 1000.0)
        pos_before = service.store.positions()[FAN]
        res = agent.data("douyin_send_text", conversation_id=FAN, request_id=f"req-11c-lat-{i}",
                         text=f"k{i}", wait_ms=0)
        job = agent.job_at_rest(res["job"])
        assert job["state"] == "locally_confirmed", job
        timings = job["timings"]
        assert isinstance(timings["queued_at"], int)
        assert isinstance(timings["handed_at"], int)
        assert isinstance(timings["started_at"], int)
        assert timings["queued_at"] <= timings["handed_at"] <= timings["started_at"]
        latencies.append(timings["started_at"] - timings["queued_at"])
        # Wait for the sent echo to be indexed so the page is idle and up to date before the next send.
        _until(lambda expected=pos_before + 1: service.store.positions().get(FAN, 0) >= expected,
               10, f"echo #{i} to be indexed", every=0.05)

    median_ms = statistics.median(latencies)
    assert median_ms <= 500, f"median handover latency {median_ms:.1f} ms exceeded 500 ms (latencies={latencies})"


def test_handover_checks_run_on_dedicated_roster_read_in_chrome(handover_check_agent):
    """D4U-11c acceptance: answered_elsewhere and unread_messages are evaluated
    against the dedicated roster read made for a queued send even when the
    changes arrived during a preceding send (while the roster is not read),
    without waiting for the next 30 s scan tick and without clicking OTHER open."""
    agent, page, service = handover_check_agent
    agent.ready_with(FAN, OTHER)
    _until(lambda: service.store.positions().get(FAN) is not None and service.store.positions().get(OTHER) is not None,
           30, "FAN and OTHER to be baselined")
    assert _fake_state(page)["active"] == FAN

    # Case 1: creator answers OTHER on another device while a send to FAN is running.
    pos_fan = service.store.positions()[FAN]
    first = agent.data("douyin_send_text", conversation_id=FAN, request_id="req-11c-check-1a",
                       text="我在打字中请稍等一下", wait_ms=0)["job"]
    _until(lambda: service.store.job(first["job_id"])["state"] == "running", 10, "first send running", every=0.05)
    queued_answered = agent.data("douyin_send_text", conversation_id=OTHER, request_id="req-11c-check-1b",
                                 text="不应发出1", wait_ms=0)["job"]
    time.sleep(0.02)
    page.evaluate("(f) => window.__fake.receive(f, {text: '手机已经回了', fromMe: true})", OTHER)

    first_done = agent.job_at_rest(first)
    assert first_done["state"] == "locally_confirmed", first_done
    second_done = agent.job_at_rest(queued_answered)
    assert second_done["state"] == "failed", second_done
    assert second_done["error"]["code"] == "TARGET_UNVERIFIABLE"
    assert second_done["error"]["retryable"] is False
    assert second_done["error"]["details"] == {"conversation_id": OTHER, "reason": "answered_elsewhere"}
    assert second_done["timings"]["ended_at"] - first_done["timings"]["ended_at"] < 2000
    assert _fake_state(page)["active"] == FAN

    # Wait for FAN's echo before Case 2.
    _until(lambda: service.store.positions().get(FAN, 0) >= pos_fan + 1, 10, "FAN echo 1", every=0.05)

    # Case 2: a burst of unread fan messages arrives in OTHER while a send to FAN is running.
    third = agent.data("douyin_send_text", conversation_id=FAN, request_id="req-11c-check-2a",
                       text="继续打字中请稍等一下", wait_ms=0)["job"]
    _until(lambda: service.store.job(third["job_id"])["state"] == "running", 10, "third send running", every=0.05)
    queued_unread = agent.data("douyin_send_text", conversation_id=OTHER, request_id="req-11c-check-2b",
                               text="不应发出2", wait_ms=0)["job"]
    time.sleep(0.02)
    page.evaluate(
        "(f) => { window.__fake.receive(f, {text: '连发一'}); window.__fake.receive(f, {text: '连发二'}); }",
        OTHER,
    )

    third_done = agent.job_at_rest(third)
    assert third_done["state"] == "locally_confirmed", third_done
    fourth_done = agent.job_at_rest(queued_unread)
    assert fourth_done["state"] == "failed", fourth_done
    assert fourth_done["error"]["code"] == "TARGET_UNVERIFIABLE"
    assert fourth_done["error"]["retryable"] is True
    assert fourth_done["error"]["details"] == {"conversation_id": OTHER, "reason": "unread_messages"}
    assert fourth_done["timings"]["ended_at"] - third_done["timings"]["ended_at"] < 2000
    assert _fake_state(page)["active"] == FAN
