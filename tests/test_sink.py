# encoding:utf-8

"""A host's sink: where read messages go, and where positions come from.

``Douyin(sink=...)`` is how a host (the MCP service) keeps what the page
thread reads, and the only way: a client has no default sink. These pin
what ``ingest.Sink`` promises it: messages and the new position arrive in
one call, before any position moves; a raise moves nothing and the same
messages are offered again; positions are read back from the sink; every
scanned roster is handed over before anything on it is read.
"""

import pytest

from douyin4u.client import Douyin
from fakes import CDP_URL, FakePage, RecordingSink, msg_rows, panel, row


def _client(sink, **page):
    dy = Douyin(CDP_URL, sink=sink)
    dy._page = FakePage(**page)
    return dy


def test_a_drain_hands_the_sink_its_messages_and_the_new_position_in_one_call():
    sink = RecordingSink({"fan1": 60})
    dy = _client(sink, panel=panel(msg_rows(60), msg_rows(61, "在吗"), msg_rows(62, "人呢")))

    assert dy._drain_open_panel("fan1", [row("fan1")]) is True

    assert sink.calls == [("messages", "fan1", ["sid61", "sid62"], 62)]


def test_positions_are_read_from_the_sink():
    """Nothing at or below the sink's own position is offered again."""
    sink = RecordingSink({"fan1": 62})
    dy = _client(sink, panel=panel(msg_rows(61), msg_rows(62)))

    dy._drain_open_panel("fan1", [row("fan1")])

    assert sink.calls == []


def test_a_sink_that_raises_moves_nothing_and_is_offered_the_same_messages_again():
    sink = RecordingSink({"fan1": 60}, fail="messages")
    dy = _client(sink, panel=panel(msg_rows(61, "在吗")))

    assert dy._drain_open_panel("fan1", [row("fan1")]) is False
    assert dy._drain_open_panel("fan1", [row("fan1")]) is False

    assert sink.calls == [("messages", "fan1", ["sid61"], 61)] * 2
    assert sink.position("fan1") == 60


def test_the_scan_hands_the_sink_its_roster_before_reading_any_conversation():
    sink = RecordingSink({"fan1": 60})
    dy = _client(sink, roster=[row("fan1", index=0, is_active=True), row("group1", is_group=True)],
                 panel=panel(msg_rows(61)))
    dy._pick_candidate = lambda *a, **kw: None

    dy._scan_inbound()

    assert sink.calls == [("roster", ["fan1"]), ("messages", "fan1", ["sid61"], 61)]


def test_a_roster_the_sink_cannot_take_stops_the_scan_there():
    """The index cannot be written: nothing is read on, so nothing is read
    that would then have nowhere to go."""
    sink = RecordingSink({"fan1": 60}, fail="roster")
    dy = _client(sink, roster=[row("fan1", index=0, is_active=True)], panel=panel(msg_rows(61)))
    dy._open_conversation = lambda index, sec_uid: (_ for _ in ()).throw(AssertionError("no click"))

    dy._scan_inbound()

    assert sink.calls == [("roster", ["fan1"])]


def test_a_client_reads_from_its_first_tick_with_no_switch_for_receiving():
    """The service reads from its start to its stop (contract, Provider
    invariants)."""
    sink = RecordingSink({"fan1": 60})
    dy = _client(sink, roster=[row("fan1", index=0, is_active=True, last_seq=61)],
                 panel=panel(msg_rows(60), msg_rows(61, "在吗")))

    dy._tick()

    assert sink.calls == [("roster", ["fan1"]), ("messages", "fan1", ["sid61"], 61)]


def test_a_client_made_with_no_sink_is_refused():
    """With nowhere to put what it reads it would drop messages or move a
    fan's position past them: there is no default sink."""
    with pytest.raises(TypeError, match="sink"):
        Douyin(CDP_URL)
