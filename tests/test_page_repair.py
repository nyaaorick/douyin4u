# encoding:utf-8

"""The page side of the repair rule: what a tab that is not ready costs, and
what the page thread does about it (owner, Q5; contract,
douyin_account_status, Repair).

The page thread's methods run on the test's thread against a FakePage, with
a Clock the test moves, as in the rest of the suite.
"""

import pytest

from douyin4u import Douyin
from douyin4u.page.scripts import JS_DETECT_STATE
from fake_chrome import Clock
from fakes import FakePage

READY = {"challenge": False, "logged_out": False, "chat_ready": True, "ready_state": "complete"}
LOADING = dict(READY, chat_ready=False, ready_state="interactive")
NOT_RENDERED = dict(READY, chat_ready=False)


class ChangingPage(FakePage):
    """A FakePage whose page-state reads answer *states* in turn, the last
    one repeating."""

    def __init__(self, *states, **kw):
        super().__init__(**kw)
        self.states = list(states)
        self.reads = 0

    def evaluate(self, js, *args, **kwargs):
        if js is JS_DETECT_STATE:
            self.reads += 1
            self.state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        return super().evaluate(js, *args, **kwargs)


def _client(page, clock=None):
    dy = Douyin(clock=clock or Clock())
    dy._page = page
    heard = []
    dy.add_page_state_listener(lambda *event: heard.append(event[:2]))
    return dy, heard


# ------------------------------------------------ transient states (F31)
@pytest.mark.parametrize("state", ["loading", "chat_not_rendered", "page_unreadable", "wrong_page"])
def test_a_page_that_is_not_ready_for_a_reason_that_passes_is_checked_again_within_seconds(state):
    """30 s is for logged_out and challenge, where only a person can help."""
    dy, _ = _client(FakePage())
    dy._page_state = state

    assert dy._next_tick_ms() <= 5000


def test_one_transient_read_does_not_count_until_a_recheck_after_one_to_two_seconds_confirms_it():
    page = ChangingPage(READY, LOADING, READY)
    dy, heard = _client(page)
    dy._tick()          # ready
    page.waits.clear()

    dy._tick()          # loading, then ready again at the re-check

    assert heard == [("ready", None)]
    assert dy.status().state == "ready"
    assert len(page.waits) == 1 and 1000 <= page.waits[0] <= 2000


def test_a_transient_state_the_recheck_confirms_counts():
    page = ChangingPage(READY, NOT_RENDERED)
    dy, heard = _client(page)
    dy._tick()
    page.waits.clear()

    dy._tick()

    assert heard == [("ready", None), ("chat_not_rendered", None)]
    assert len(page.waits) == 1 and 1000 <= page.waits[0] <= 2000


@pytest.mark.parametrize("state", [READY | {"logged_out": True}, READY | {"challenge": True}])
def test_a_logout_or_a_challenge_counts_at_once_and_is_checked_every_30_s(state):
    """Fail closed: all work stops at the first read, and the page is left
    alone for a person."""
    page = ChangingPage(READY, state)
    dy, heard = _client(page)
    dy._tick()
    page.waits.clear()

    dy._tick()

    assert heard[-1][0] in ("logged_out", "challenge") and page.waits == []
    assert dy._next_tick_ms() == 30_000
