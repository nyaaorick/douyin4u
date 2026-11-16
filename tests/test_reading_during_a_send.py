# encoding:utf-8

"""The open conversation is read while a reply is typed into it (S15a).

The page thread is the only one that touches the page, and it spends a send
mostly waiting: keystrokes, pauses, the gaps between lines. The conversation
being sent to is read inside those waits, so a fan who adds a line during a
three-line reply is not left unread for the ~15 s the reply takes. Never
between a line's Enter and the moment the host hears it was sent: a read
there would index the line's own bubble before the host has it in its
ledger, as a message from another device (contract, Latency rules).
"""

import pytest

from douyin4u import Douyin
from fakes import FakeSendPage, msg_rows, panel, row


class Clock:
    """The send's own waiting, in ms: the fake page's waits are instant."""

    def __init__(self, page):
        self.ms = 0
        self.at = {}  # ms of waiting -> what happens then
        wait = page.wait_for_timeout

        def wait_for_timeout(ms):
            wait(ms)
            self.ms += ms
            for due in sorted(t for t in self.at if t <= self.ms):
                self.at.pop(due)()
        page.wait_for_timeout = wait_for_timeout


class TimedSink:
    """A host's sink that notes when, in the send's waiting, each message came."""

    def __init__(self, clock, positions):
        self.clock = clock
        self.positions = dict(positions)
        self.got = []

    def position(self, sec_uid):
        return self.positions.get(sec_uid)

    def on_roster(self, contacts):
        pass

    def on_messages(self, sec_uid, messages, position):
        self.got += [(m.content, m.is_self, self.clock.ms) for m in messages]
        self.positions[sec_uid] = position


def _replying(**page_kw):
    page = FakeSendPage(roster=[row("fan1", index=0, is_active=True, nickname="小明")],
                        panel=panel(msg_rows(60, "在吗")), **page_kw)
    clock = Clock(page)
    sink = TimedSink(clock, {"fan1": 60})
    dy = Douyin(sink=sink)
    dy._page = page
    dy._note_roster(page.roster)  # the last scan's roster
    return dy, page, clock, sink


@pytest.mark.xfail(strict=True, reason="S15a: nothing is read while a send types")
def test_a_fan_line_written_during_a_reply_is_read_within_two_seconds():
    """The plan's measure: seen in at most 2 s, not after the whole reply."""
    dy, page, clock, sink = _replying()
    clock.at[400] = lambda: page.panel["items"].extend(msg_rows(61, "人呢"))

    report = dy._send_now("fan1", "一二三四\n五六七八\n九十十一")
    reply_ms = clock.ms

    assert report.sent == 3
    (fan_line,) = [g for g in sink.got if not g[1]]
    assert fan_line[0] == "人呢" and fan_line[2] - 400 <= 2000 and fan_line[2] < reply_ms
