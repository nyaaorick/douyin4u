# encoding:utf-8

"""A message the page later flags self_only is offered to the sink again (S25).

Contract, ``douyin_list_messages``: Douyin can store the account's own message
as visible to its sender alone, so the fan never received it, and that "can
turn true after the send job finished; this is the only delivery signal there
is". A message already handed to the sink sits below its conversation's
position, so no read offered it again and the flip was never seen. Now the
next read of its conversation offers it once more, with the new value, in a
call that leaves the position where it is; the sink updates the stored message
in place by its id (``ingest.Sink``).
"""

import pytest

from douyin4u import Douyin
from fakes import CDP_URL, FakePage, RecordingSink, msg_rows, panel, row


class RecordingMessagesSink(RecordingSink):
    """RecordingSink that also keeps the messages themselves."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.messages = []

    def on_messages(self, sec_uid, messages, position):
        super().on_messages(sec_uid, messages, position)
        self.messages.append([(m.id, m.self_only) for m in messages])


def _flag(page, seq):
    """The page now shows message #*seq* as kept to its sender."""
    for item in page.panel["items"]:
        if item["seq"] == str(seq):
            item["self_only"] = True


def _own(seq, text="好的"):
    return msg_rows(seq, text, is_me=True)


def _client(sink, *messages, **page):
    dy = Douyin(CDP_URL, sink=sink)
    dy._page = FakePage(panel=panel(*messages), **page)
    return dy


def _drain(dy):
    dy._drain_open_panel("fan1", [row("fan1")])


def test_an_own_message_that_flips_self_only_is_offered_again_with_the_new_value_and_the_same_position():
    sink = RecordingMessagesSink({"fan1": 60})
    dy = _client(sink, msg_rows(60), _own(61))
    _drain(dy)
    assert sink.messages == [[("sid61", False)]]

    _flag(dy._page, 61)
    _drain(dy)

    assert sink.messages == [[("sid61", False)], [("sid61", True)]]
    assert sink.calls[-1] == ("messages", "fan1", ["sid61"], 61)
    assert sink.positions["fan1"] == 61


def test_a_flip_is_offered_once_not_on_every_read_after_it():
    sink = RecordingMessagesSink({"fan1": 60})
    dy = _client(sink, msg_rows(60), _own(61))
    _drain(dy)
    _flag(dy._page, 61)

    _drain(dy)
    _drain(dy)
    _drain(dy)

    assert [m for m in sink.messages if m == [("sid61", True)]] == [[("sid61", True)]]


def test_a_message_handed_out_already_flagged_is_not_offered_again():
    sink = RecordingMessagesSink({"fan1": 60})
    dy = _client(sink, msg_rows(60), _own(61))
    _flag(dy._page, 61)

    _drain(dy)
    _drain(dy)

    assert sink.messages == [[("sid61", True)]]


def test_a_message_the_sink_never_got_is_not_offered_however_it_reads():
    """History a fan's first sight skipped, or what lies below the position
    from before this process: the sink holds no such message to update."""
    sink = RecordingMessagesSink({"fan1": 61})
    dy = _client(sink, msg_rows(60), _own(61))
    _flag(dy._page, 61)

    _drain(dy)

    assert sink.messages == []


def test_a_fans_own_flag_means_nothing_and_is_never_offered():
    sink = RecordingMessagesSink({"fan1": 60})
    dy = _client(sink, msg_rows(60), msg_rows(61, "在吗"))
    _drain(dy)
    dy._page.panel["items"][-1]["self_only"] = True

    _drain(dy)

    assert sink.messages == [[("sid61", False)]]


def test_a_sink_that_cannot_take_the_flip_is_offered_it_again_on_the_next_read():
    sink = RecordingMessagesSink({"fan1": 60})
    dy = _client(sink, msg_rows(60), _own(61))
    _drain(dy)
    _flag(dy._page, 61)
    sink.fail = "messages"

    _drain(dy)  # refused
    sink.fail = False
    _drain(dy)

    assert sink.messages == [[("sid61", False)], [("sid61", True)]]
    assert len(sink.calls) == 3


def test_a_flip_in_a_conversation_that_is_not_open_is_read_from_the_roster_with_nothing_opened():
    """The newest message of a conversation is on the roster whether or not
    it is open: after a reply the creator's tab often moves on."""
    sink = RecordingMessagesSink({"fan2": 69})
    dy = Douyin(CDP_URL, sink=sink)
    dy._open_conversation = lambda index, sec_uid: (_ for _ in ()).throw(AssertionError("no click"))
    sent = row("fan2", index=1, last_seq=70, last_is_me=True, last_text="好的")
    dy._page = FakePage(roster=[row("fan1", index=0, is_active=True), sent])
    dy._read_from_roster(dy._page.roster, skip_sec_uid="fan1")
    assert sink.messages == [[("fan2-70", False)]]

    sent["last"]["self_only"] = True
    dy._read_from_roster(dy._page.roster, skip_sec_uid="fan1")

    assert sink.messages == [[("fan2-70", False)], [("fan2-70", True)]]
    assert sink.calls[-1] == ("messages", "fan2", ["fan2-70"], 70)


# ------------------------------------------- after a restart (review 7, G-15)
FIRST_START = 1_789_000_000_000


def _restarted(sink, *messages, **page):
    """A client of a run that did not hand out the messages below: the host's first start is behind them."""
    dy = Douyin(CDP_URL, sink=sink, first_start_ms=FIRST_START)
    dy._page = FakePage(panel=panel(*messages), **page)
    return dy


def _after_the_first_start(seq):
    return msg_rows(seq, "好的", is_me=True, created_at_ms=FIRST_START + seq * 1000)


@pytest.mark.xfail(strict=True, reason="G-15: only a message this process handed out is offered when it flips")
def test_a_flip_seen_after_a_restart_is_offered_once_in_a_call_that_leaves_the_position():
    """The reply was indexed unflagged, the service restarted, and Douyin's flag shows on the next read: the message
    is at the position, and the store would take the update -- it is the only delivery signal there is."""
    sink = RecordingMessagesSink({"fan1": 61})
    dy = _restarted(sink, msg_rows(60, created_at_ms=FIRST_START + 60_000), _after_the_first_start(61))
    _flag(dy._page, 61)

    _drain(dy)
    _drain(dy)
    _drain(dy)

    assert sink.messages == [[("sid61", True)]]
    assert sink.calls == [("messages", "fan1", ["sid61"], 61)]


@pytest.mark.xfail(strict=True, reason="G-15: only a message this process handed out is offered when it flips")
def test_a_flip_seen_after_a_restart_on_the_roster_of_a_conversation_that_is_not_open_is_offered_too():
    sink = RecordingMessagesSink({"fan2": 70})
    dy = Douyin(CDP_URL, sink=sink, first_start_ms=FIRST_START)
    dy._open_conversation = lambda index, sec_uid: (_ for _ in ()).throw(AssertionError("no click"))
    sent = row("fan2", index=1, last_seq=70, last_is_me=True, last_text="好的", last_at_ms=FIRST_START + 70_000)
    sent["last"]["self_only"] = True
    dy._page = FakePage(roster=[row("fan1", index=0, is_active=True), sent])

    dy._read_from_roster(dy._page.roster, skip_sec_uid="fan1")
    dy._read_from_roster(dy._page.roster, skip_sec_uid="fan1")

    assert sink.messages == [[("fan2-70", True)]]


def test_a_flagged_message_from_before_the_first_start_is_history_the_index_never_held():
    """Offering it would store history (and the first-sight rule says history is never handed out)."""
    sink = RecordingMessagesSink({"fan1": 61})
    dy = _restarted(sink, msg_rows(60, created_at_ms=FIRST_START - 2000),
                    msg_rows(61, "好的", is_me=True, created_at_ms=FIRST_START - 1000))
    _flag(dy._page, 61)

    _drain(dy)

    assert sink.messages == []


def test_a_message_handed_out_already_flagged_is_not_offered_again_after_the_first_start_too():
    sink = RecordingMessagesSink({"fan1": 60})
    dy = _restarted(sink, msg_rows(60, created_at_ms=FIRST_START + 60_000), _after_the_first_start(61))
    _flag(dy._page, 61)

    _drain(dy)
    _drain(dy)

    assert sink.messages == [[("sid61", True)]]


def test_a_fans_flag_is_never_offered_after_a_restart_either():
    sink = RecordingMessagesSink({"fan1": 61})
    dy = _restarted(sink, msg_rows(60, created_at_ms=FIRST_START + 60_000),
                    msg_rows(61, "在吗", created_at_ms=FIRST_START + 61_000))
    _flag(dy._page, 61)

    _drain(dy)

    assert sink.messages == []
