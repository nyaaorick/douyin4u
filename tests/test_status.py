# encoding:utf-8

"""What the page side reports about itself (contract, douyin_account_status).

``status()`` is the snapshot the service's state table is computed from, and
``add_page_state_listener`` the page history behind ``douyin_get_diagnostics``.
These pin the clauses they serve: ``state`` is never older than the page
thread's last check, which is ``evidence.observed_at`` (the heartbeat,
``checked_at_ms``); every transition reaches the history with its time; and a
status read never touches the page.
"""

import logging

import pytest

from douyin4u import Douyin
from douyin4u.status import Status
from fakes import CDP_URL, PROFILE_URL, FakePage


class Clock:
    def __init__(self, ms=1_789_000_000_000):
        self.ms = ms

    def __call__(self):
        return self.ms


def _client(clock, **page):
    dy = Douyin(CDP_URL, clock=clock)
    dy._page = FakePage(**page)
    return dy


def _check(dy):
    dy._note_page_state(dy._detect_page_state())


def test_before_the_first_check_the_status_is_starting_with_no_heartbeat():
    assert Douyin(CDP_URL).status() == Status(state="starting", detail=None, checked_at_ms=None, thread_running=False)


def test_every_check_is_the_heartbeat_even_when_the_state_stays_the_same():
    """A page thread that stopped checking is told by a stale heartbeat, not
    by its last state: so a check that finds nothing new still moves it."""
    clock = Clock()
    dy = _client(clock)
    _check(dy)
    clock.ms += 4_000
    _check(dy)

    status = dy.status()

    assert (status.state, status.checked_at_ms) == ("ready", clock.ms)


def test_the_status_names_what_the_tab_shows_for_its_state():
    dy = _client(Clock(), url=PROFILE_URL, state={"chat_ready": True, "ready_state": "complete"})
    _check(dy)

    assert dy.status().state == "wrong_page"
    assert "/user/self" in dy.status().detail


def test_each_transition_reaches_the_listeners_once_with_its_detail_and_time():
    clock = Clock()
    dy = _client(clock)
    heard = []
    dy.add_page_state_listener(lambda *event: heard.append(event))

    _check(dy)
    clock.ms += 3_000
    _check(dy)                                    # still ready: not a transition
    dy._page.state_raises = True
    clock.ms += 3_000
    _check(dy)

    assert heard == [("ready", None, clock.ms - 6_000),
                     ("page_unreadable", "page went away mid-read", clock.ms)]


def test_a_listener_that_raises_is_logged_and_the_others_still_hear(caplog):
    dy = _client(Clock())
    heard = []
    dy.add_page_state_listener(lambda *event: 1 / 0)
    dy.add_page_state_listener(lambda *event: heard.append(event[0]))

    with caplog.at_level(logging.ERROR):
        _check(dy)

    assert heard == ["ready"]
    assert dy.status().state == "ready"
    assert "page-state listener" in caplog.text


def test_reading_the_status_never_touches_the_page():
    dy = _client(Clock())
    _check(dy)
    dy._page.evaluated.clear()

    dy.status()
    dy.get_status()

    assert dy._page.evaluated == []


def test_get_status_is_the_status_under_its_first_names():
    dy = _client(Clock(), url=PROFILE_URL, state={"chat_ready": True, "ready_state": "complete"})
    _check(dy)

    assert dy.get_status() == {"running": False, "page_state": "wrong_page",
                               "page_detail": dy.status().detail}


# ------------------------------------------------- the heartbeat during a send
def _typing_client(receiving):
    """A client mid-reply on a FakeSendPage whose waits move the clock: what
    the page thread's own time looks like while it types."""
    from fakes import FakeSendPage, RecordingSink, msg_rows, panel, row

    clock = Clock()
    page = FakeSendPage(roster=[row("fan1", index=0, is_active=True, nickname="小明")],
                        panel=panel(msg_rows(60, "在吗")))
    dy = Douyin(CDP_URL, clock=clock, sink=RecordingSink({"fan1": 60}) if receiving else None)
    dy._page = page
    dy._note_roster(page.roster)
    staleness = []
    wait = page.wait_for_timeout

    def wait_for_timeout(ms):
        wait(ms)
        clock.ms += ms
        staleness.append(clock.ms - (dy.status().checked_at_ms or 0))
    page.wait_for_timeout = wait_for_timeout
    return dy, staleness


@pytest.mark.parametrize("receiving", [True, False], ids=["with_a_sink", "receiving_off"])
def test_the_heartbeat_keeps_beating_while_a_long_line_is_typed(receiving):
    """Review finding F-10. The service counts a page thread whose last check
    is more than 90 s old as hung, and a send whose page thread is hung ends
    unknown. A 700-character line takes about 96 s to type, with no check
    between its first key and its Enter: the heartbeat must move inside the
    send's own waits, by a real classification of the tab."""
    dy, staleness = _typing_client(receiving)

    report = dy._send_now("fan1", "好" * 700)

    assert report.sent == 1
    assert max(staleness) <= 5_000, f"the heartbeat went {max(staleness) / 1000:.0f} s without a beat"
    assert dy.status().state == "ready"
