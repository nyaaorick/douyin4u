# encoding:utf-8

"""No click and no scroll on a page that shows a challenge, from any step of a tick (review 7, G-13).

The owner's rule: no reload, no navigation, no keystroke and no click during a logout or a challenge. ``_guard`` is
the one check before a step that acts on the page; the scan's clicks on 转文字 and the scroll back of a panel left
scrolled up did not ask it, and ``_tick`` ran the scan after a send whose guard had just found the challenge.
"""

import time

import pytest

from douyin4u import Douyin
from douyin4u.client import SendHandle
from douyin4u.inbound import _SCROLL_BACK_AFTER_SECONDS
from douyin4u.page.scripts import JS_DETECT_STATE
from fakes import CDP_URL, FakePage, msg_rows, panel, row, tracked

CHALLENGE = {"challenge": True, "logged_out": False, "chat_ready": True, "ready_state": "complete"}


class ChallengeOnSecondRead(FakePage):
    """The page reads ready the first time a tick classifies it, and shows a challenge from the second read on."""

    def evaluate(self, js, *args, **kwargs):
        if js is JS_DETECT_STATE:
            self.reads = getattr(self, "reads", 0) + 1
            if self.reads >= 2:
                self.state = dict(CHALLENGE)
        return super().evaluate(js, *args, **kwargs)


@pytest.mark.xfail(strict=True, reason="G-13: the scan runs after a send whose guard found a challenge")
def test_a_tick_whose_send_found_a_challenge_does_not_scan_and_click_a_voice_note():
    """The page reads ready, the queued send's guard then finds a challenge and stops, and the scan that followed in
    the same tick clicked 转文字 on a new voice note with the status reading ``challenge``."""
    page = ChallengeOnSecondRead(
        roster=[row("fan1", last_seq=61, last_kind="voice", index=0, is_active=True)],
        panel=panel(msg_rows(60, "在吗"), msg_rows(61, "", kind="voice")))
    dy = Douyin(CDP_URL)
    dy._marks.advance("fan1", tracked(60))
    dy._page = page
    dy._running = True
    dy.enable_receiving_msg()
    dy._commands.put(SendHandle("fan1", "你好", 1))

    dy._tick()

    assert dy._page_state == "challenge"
    assert page.voice_converts == []
    assert page.evaluated.count(JS_DETECT_STATE) == 2  # the tick's own read and the send's guard, nothing after


@pytest.mark.xfail(strict=True, reason="G-13: 转文字 is clicked without asking the guard")
def test_a_voice_note_is_not_clicked_when_a_challenge_came_up_since_the_tick_read_the_page():
    """Between ticks the same click can come up to one tick after the challenge appeared."""
    dy = Douyin(CDP_URL)
    dy._marks.advance("fan1", tracked(60))
    dy._page = FakePage(state=dict(CHALLENGE), panel=panel(msg_rows(60, "在吗"), msg_rows(61, "", kind="voice")))

    dy._drain_open_panel("fan1", [row("fan1", last_seq=61, last_kind="voice")])

    assert dy._page.voice_converts == []
    assert dy._page_state == "challenge"  # the guard's read is published like any tick's
    assert "sid61" not in dy._voice_waits  # its wait has not begun: nothing was asked of Douyin


@pytest.mark.xfail(strict=True, reason="G-13: the scroll back is done without asking the guard")
def test_a_panel_left_scrolled_up_is_not_scrolled_back_on_a_challenge_and_is_when_it_clears():
    dy = Douyin(CDP_URL)
    dy._marks.advance("fan1", tracked(60))
    dy._page = FakePage(state=dict(CHALLENGE), panel=dict(panel(msg_rows(61)), scrolled_px=1400))
    roster = [row("fan1", last_seq="86")]
    dy._drain_open_panel("fan1", roster)
    dy._behind_since["fan1"] = time.time() - _SCROLL_BACK_AFTER_SECONDS - 1

    dy._drain_open_panel("fan1", roster)

    assert dy._page.scrolled_back == 0
    assert "fan1" in dy._behind_since  # the episode is still open: it is scrolled once the page is ready again

    dy._page.state = {"challenge": False, "logged_out": False, "chat_ready": True, "ready_state": "complete"}
    dy._drain_open_panel("fan1", roster)

    assert dy._page.scrolled_back == 1
