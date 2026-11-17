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

import time

import pytest

from douyin4u import Douyin
from fakes import CDP_URL, FakeSendPage, msg_rows, panel, row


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
    dy = Douyin(CDP_URL, sink=sink)
    dy._page = page
    dy._note_roster(page.roster)  # the last scan's roster
    return dy, page, clock, sink


def test_a_fan_line_written_during_a_reply_is_read_within_two_seconds():
    """The plan's measure: seen in at most 2 s, not after the whole reply."""
    dy, page, clock, sink = _replying()
    clock.at[400] = lambda: page.panel["items"].extend(msg_rows(61, "人呢"))

    report = dy._send_now("fan1", "一二三四\n五六七八\n九十十一")
    reply_ms = clock.ms

    assert report.sent == 3
    (fan_line,) = [g for g in sink.got if not g[1]]
    assert fan_line[0] == "人呢" and fan_line[2] - 400 <= 2000 and fan_line[2] < reply_ms


def test_no_read_comes_between_a_lines_enter_and_the_host_hearing_it_was_sent():
    """With bubbles acknowledged at once, a read anywhere after a line's
    Enter would index it; the host must have heard of the line first."""
    dy, page, clock, sink = _replying(ack=True)
    events = []
    dy.add_sent_listener(lambda sec_uid, line: events.append(("heard", line)))
    on_messages = sink.on_messages

    def noting(sec_uid, messages, position):
        events.extend(("indexed", m.content) for m in messages if m.is_self)
        on_messages(sec_uid, messages, position)
    sink.on_messages = noting

    assert dy._send_now("fan1", "一二三四五六\n七八九十").sent == 2

    assert ("indexed", "一二三四五六") in events  # read during the reply, not vacuous
    for line in ("一二三四五六", "七八九十"):
        if ("indexed", line) in events:
            assert events.index(("heard", line)) < events.index(("indexed", line))


def test_a_voice_note_that_arrives_during_a_reply_waits_unclicked_for_the_reply_to_end(no_voice_delay):
    """Owner, 2026-11-16: 转文字 is never clicked mid-send; the note waits,
    nothing behind it goes first, and its 10 s clock starts when reading
    resumes."""
    dy, page, clock, sink = _replying()
    clock.at[300] = lambda: page.panel["items"].extend(msg_rows(61, "", kind="voice") + msg_rows(62, "后面的"))

    dy._send_now("fan1", "一二三四\n五六七八")

    assert (page.voice_converts, dy._voice_waits) == ([], {})
    assert [g for g in sink.got if not g[1]] == []
    dy._drain_open_panel("fan1", [row("fan1")])
    assert page.voice_converts == ["sid61"]
    assert time.time() - dy._voice_waits["sid61"][1] < 1


@pytest.mark.xfail(strict=True, reason="S27: the beat inside a send counts only the send's pauses, not a key's "
                   "dwell or a pointer's path, so the conversation is read late (the two-second test above "
                   "failed 2 runs in 6 at 8d328a3)")
def test_the_beat_inside_a_send_counts_every_wait_on_the_page_a_keys_dwell_and_a_pointers_path_included():
    """A key held down and a pointer on its way are waits on the page like the send's pauses; the conversation is
    read once per second of all of them (contract, Latency: the same fast read during a send)."""
    dy, page, clock, sink = _replying()
    beats = []
    detect = dy._detect_page_state
    dy._detect_page_state = lambda: (beats.append(clock.ms), detect())[1]

    def send(chat, sec_uid, what, *, pause, **_steps):
        chat.wait(900)  # a pointer's path and a key's dwell: the page's own waits, inside a send
        pause(300)

    dy._send_with(send, "fan1", "一", None)

    assert beats == [1000]


def test_outside_a_send_a_wait_is_one_plain_wait():
    dy, page, clock, sink = _replying()

    dy._send_pause(2500)

    assert page.waits == [2500]



# -------------------------------------- what the beat inside a send sees (G-08)
LINE = "一二三四五六七八九十" * 4


def _keys(page) -> list:
    """Every key the page is sent, as it goes down: a pinyin letter, a commit, typed text and Backspace alike."""
    keys = []
    page.on_input = lambda: keys.append("key")
    return keys


def test_a_challenge_the_beat_sees_inside_a_line_stops_its_typing_at_the_next_key():
    """G-08, the owner's rule: no keystroke during a challenge. It appears
    5 s into a 40-character line (the click into the composer and the beat
    after it take the first second or two); the beat inside the send's waits
    sees it, and not one more key reaches the page: the line is not sent, its
    Enter never pressed, and nothing typed is cleared on that page either."""
    dy, page, clock, sink = _replying()
    keys = _keys(page)
    seen = {}
    dy.add_page_state_listener(lambda state, detail, at: seen.setdefault(state, len(keys)))
    clock.at[5000] = lambda: page.state.update(challenge=True)

    report = dy._send_now("fan1", LINE)

    assert [(o.outcome, o.reason, o.entered) for o in report.outcomes] == [("not_sent", "page_not_ready", False)]
    assert len(keys) == seen["challenge"] and 0 < len(page.typed) < len(LINE)
    assert page.delivered == []


def test_a_conversation_switched_inside_a_line_stops_its_typing_at_the_next_key():
    """The operator opens another fan mid-line: the rest would be typed into
    that fan's composer and left there."""
    dy, page, clock, sink = _replying()
    keys = _keys(page)
    detect, seen = dy._detect_page_state, {}

    def noting():
        state = detect()
        if dy._open_sec_uid == "fan2":
            seen.setdefault("typed", len(keys))
        return state
    dy._detect_page_state = noting
    clock.at[5000] = lambda: setattr(page, "active_sec_uid", "fan2")

    report = dy._send_now("fan1", LINE)

    assert [(o.outcome, o.reason, o.entered) for o in report.outcomes] == [
        ("not_sent", "wrong_conversation", False)]
    assert len(keys) == seen["typed"] and page.delivered == []
