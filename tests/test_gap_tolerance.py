# encoding:utf-8

"""A gap in an open conversation is tolerated, not waited on for good (S15b's
rule, bounded).

Contract, ``douyin_list_messages`` (a gap): the panel renders a window of a
conversation, about 19 messages (measured), not all of it. A gap is the oldest
message the panel shows being more than one past the fan's position. It is
waited out for at most two complete reads of that conversation -- a complete
read took in every row the panel showed, and the panel was at its newest
message -- and then the messages the panel shows are delivered, the position
moves past them, and the first one carries ``gap_before``, how many messages
before it were not retrieved: exact with a position (its number minus the
position minus 1), an upper bound at first sight (its number minus 1). Before
this a burst longer than the window stalled its conversation for good, which
the scan then clicked open again every 60 s.

The first two complete reads that show the gap are the ones waited out; the
third delivers.
"""

import pytest

from douyin4u import Douyin
from fakes import ClickablePage, FakePage, drain, drained, msg_rows, now_ms, panel, row, tracked

RED = pytest.mark.xfail(strict=True, reason="a gap is waited on for good and gap_before does not exist")

FIRST_START = 1_789_000_000_000


def window(first, last, **kw):
    """A panel showing messages #first..#last."""
    return panel(*[msg_rows(seq, f"第{seq}条", **kw) for seq in range(first, last + 1)])


@RED
def test_a_message_carries_no_gap_unless_it_was_delivered_past_one(client):
    client._marks.advance("fan1", tracked(60))
    client._page = FakePage(panel=window(61, 62))

    out, _ = drain(client)

    assert [m.gap_before for m in out] == [None, None]


@RED
def test_a_gap_that_does_not_close_is_waited_out_for_two_complete_reads_and_then_delivered(client):
    client._marks.advance("fan1", tracked(60))
    client._page = FakePage(panel=window(70, 72))

    first = drain(client)
    second = drain(client)
    assert (first, second) == (([], False), ([], False))
    assert client._marks.seq("fan1") == 60

    out, trusted = drain(client)

    assert ([m.seq for m in out], trusted) == ([70, 71, 72], True)
    assert [m.gap_before for m in out] == [9, None, None]  # 70 - 60 - 1: #61..#69 were not retrieved
    assert client._marks.seq("fan1") == 72
    assert drain(client) == ([], True)  # what sat in the gap is not delivered later


@RED
def test_a_gap_that_closes_while_it_is_waited_out_is_delivered_whole_and_the_wait_starts_over(client):
    client._marks.advance("fan1", tracked(60))
    client._page = FakePage(panels=[window(70, 72), window(60, 72)])

    assert drain(client) == ([], False)
    out, trusted = drain(client)
    assert ([m.seq for m in out], trusted) == (list(range(61, 73)), True)
    assert [m.gap_before for m in out] == [None] * 12

    # A new gap is a new wait: the one that closed counts for nothing.
    client._page.panels = [window(80, 81)]
    assert drain(client) == ([], False)
    assert drain(client) == ([], False)
    out, _ = drain(client)
    assert [(m.seq, m.gap_before) for m in out] == [(80, 7), (81, None)]  # 80 - 72 - 1


def test_a_read_that_stopped_at_an_unacknowledged_bubble_is_not_a_complete_read(client):
    """A bubble still sending has no ids: what the read took in is not the
    whole panel, so it says nothing about a gap. Nothing is delivered however
    often it is read."""
    client._marks.advance("fan1", tracked(60))
    pending = [{"index": 9, "raw_type": 7, "is_me": True, "text": "好", "transcript": "", "server_id": "",
                "seq": "", "created_at_ms": None, "short_id": "short1"}]
    client._page = FakePage(panel=dict(window(70, 72), items=window(70, 72)["items"] + pending))

    results = [drain(client) for _ in range(4)]

    assert results == [([], False)] * 4
    assert client._marks.seq("fan1") == 60


def test_a_panel_scrolled_away_from_its_newest_message_is_not_a_complete_read_either(client):
    client._marks.advance("fan1", tracked(60))
    client._page = FakePage(panel=dict(window(70, 72), scrolled_px=1400))

    results = [client._drain_open_panel("fan1", [row("fan1", last_seq=95)]) for _ in range(4)]

    assert results == [False] * 4
    assert drained(client) == [] and client._marks.seq("fan1") == 60


# ----------------------------------------------------------------- first sight
def _first_start_client(**page):
    dy = Douyin(first_start_ms=FIRST_START)
    dy.enable_receiving_msg()
    dy._page = FakePage(**page)
    return dy


def _new(first, last):
    """A panel of messages #first..#last, all sent since the first start."""
    return panel(*[msg_rows(seq, f"第{seq}条", created_at_ms=FIRST_START + seq) for seq in range(first, last + 1)])


@RED
def test_a_new_fan_whose_oldest_shown_message_is_already_new_is_waited_out_and_delivered_with_the_upper_bound():
    """The first-start rule reaches as far as the panel shows: the messages
    before #30 were not checked, and #1..#29 is the most they can be."""
    dy = _first_start_client(panel=_new(30, 32))

    assert drain(dy) == ([], False)
    assert drain(dy) == ([], False)
    assert dy._marks.seq("fan1") is None

    out, trusted = drain(dy)

    assert ([m.seq for m in out], trusted) == ([30, 31, 32], True)
    assert [m.gap_before for m in out] == [29, None, None]
    assert dy._marks.seq("fan1") == 32


@RED
def test_a_new_fan_whose_whole_conversation_is_on_screen_has_no_gap():
    dy = _first_start_client(panel=_new(1, 3))

    out, trusted = drain(dy)

    assert ([m.seq for m in out], trusted) == ([1, 2, 3], True)
    assert [m.gap_before for m in out] == [None, None, None]


@RED
def test_a_new_fan_whose_oldest_shown_message_is_history_has_no_gap():
    """Everything before a history message is older still."""
    dy = _first_start_client(panel=panel(
        msg_rows(30, "以前", created_at_ms=FIRST_START - 1_000),
        msg_rows(31, "在吗", created_at_ms=FIRST_START + 1),
        msg_rows(32, "人呢", created_at_ms=FIRST_START + 2)))

    out, trusted = drain(dy)

    assert ([m.seq for m in out], trusted) == ([31, 32], True)
    assert [m.gap_before for m in out] == [None, None]


# ------------------------------------------------------- the scan, end to end
@RED
def test_a_burst_longer_than_the_panels_window_is_read_in_the_end_and_clicked_open_once():
    """The contract's reason for the rule: the panel shows #70..#88 of a
    burst that began after #60. Today nothing past the gap is ever indexed and
    the conversation is clicked open again every 60 s of the active hours."""
    dy = Douyin()
    dy.enable_receiving_msg()
    dy._marks.advance("fan1", tracked(60))
    dy._active_hours = (0, 1439)
    dy._local_minutes = lambda: 600
    dy._page = ClickablePage(roster=[row("fan1", index=0, last_seq=88)], panel=window(70, 88),
                             active_sec_uid="nobody")

    for _ in range(3):
        dy._scan_inbound()

    out = drained(dy)
    assert [m.seq for m in out] == list(range(70, 89))
    assert out[0].gap_before == 9 and all(m.gap_before is None for m in out[1:])
    assert dy._marks.seq("fan1") == 88
    # One click opened it; the read that succeeded holds nothing off.
    assert dy._page.clicked == ["fan1"]
    assert "fan1" not in dy._reopen_after
    dy._scan_inbound()
    assert dy._page.clicked == ["fan1"] and drained(dy) == []
