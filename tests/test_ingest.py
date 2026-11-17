# encoding:utf-8

"""Telling a new Douyin message from an old one, by message id.

See douyin4u/ingest.py's module docstring for the incidents
behind every rule tested here. Pure logic: no page, no channel, no store.
"""

import pytest

from douyin4u.ingest import (
    PanelMessage,
    first_sight_position,
    is_history,
    messages_after,
    panel_is_behind,
    read_panel_messages,
)

SHORT = "7000000000000000001"  # synthetic conversationShortId


def _row(seq, kind="text", is_me=False, text="t", short_id=SHORT, server_id=None, created=None):
    return {
        "raw_type": {"text": 7, "voice": 17, "image": 27}.get(kind),
        "is_me": is_me,
        "text": text if kind == "text" else None,
        "transcript": text if kind == "voice" else "",
        "server_id": server_id if server_id is not None else f"sid{seq}",
        "seq": str(seq),
        "created_at_ms": created if created is not None else 1_000_000 + seq,
        "short_id": short_id,
    }


def _bubble(seq, **kw):
    """A message as the page renders it: one row, for its bubble."""
    return [_row(seq, **kw)]


# ------------------------------------------------------------ read_panel_messages
def test_each_bubble_becomes_one_message():
    read = read_panel_messages(_bubble(59, text="hi") + _bubble(60, text="yo"), SHORT)

    assert [m.seq for m in read.messages] == [59, 60]
    assert [m.text for m in read.messages] == ["hi", "yo"]
    assert read.complete is True
    assert read.foreign is False


def test_a_message_the_page_renders_twice_is_kept_once():
    read = read_panel_messages(_bubble(59, text="hi") + _bubble(59, text="hi") + _bubble(60), SHORT)

    assert [m.seq for m in read.messages] == [59, 60]


def test_rows_left_over_from_another_conversation_make_the_whole_read_foreign():
    """Right after a switch the roster highlight has moved but the list can
    still hold the previous fan's rows. Filing those under this fan -- or
    advancing this fan's mark past them -- is exactly what must not happen."""
    rows = _bubble(59) + _bubble(3, short_id="someone_else")

    read = read_panel_messages(rows, SHORT)

    assert read.foreign is True
    assert read.messages == []


def test_no_active_conversation_id_reads_as_foreign():
    assert read_panel_messages(_bubble(59), "").foreign is True


def test_an_unacknowledged_bubble_stops_the_read_there():
    """A bubble that has just been sent has no server id or sequence yet.
    Nothing after it is trusted this tick: taking a later message now would
    move the mark past the pending one, and it would never be seen again once
    its id arrives."""
    rows = _bubble(59) + [_row(0, server_id="0", is_me=True)] + _bubble(61)

    read = read_panel_messages(rows, SHORT)

    assert [m.seq for m in read.messages] == [59]
    assert read.complete is False


def test_a_row_without_readable_ids_stops_the_read_too():
    rows = _bubble(59) + [dict(_row(60), seq="")]

    read = read_panel_messages(rows, SHORT)

    assert [m.seq for m in read.messages] == [59]
    assert read.complete is False


def _failed_bubble():
    """The account's own bubble Douyin marked 发送失败: it never gets ids."""
    return dict(_row(0, is_me=True), server_id="", seq="", created_at_ms=None, marker="failed")


@pytest.mark.xfail(strict=True, reason="G-09: a bubble that never gets ids holds back every message after it")
def test_an_own_bubble_marked_failed_is_skipped_and_counted_not_waited_for():
    """It will never have ids, so stopping at it would hold back every message after it for as long as it stays on
    the panel (review 7, G-09)."""
    rows = _bubble(59) + [_failed_bubble()] + _bubble(61) + _bubble(62)

    read = read_panel_messages(rows, SHORT)

    assert [m.seq for m in read.messages] == [59, 61, 62]
    assert read.complete is True
    assert read.failed_own == 1


@pytest.mark.parametrize("change", [
    {"marker": "sending"},                   # still uploading: its ids are on the way
    {"marker": ""},                          # no marker: a page shape this code no longer reads
    {"is_me": False},                        # a failed marker on the fan's own row means nothing
], ids=["sending", "no_marker", "a_fans_row"])
def test_every_other_row_without_ids_still_stops_the_read(change):
    rows = _bubble(59) + [dict(_failed_bubble(), **change)] + _bubble(61)

    read = read_panel_messages(rows, SHORT)

    assert [m.seq for m in read.messages] == [59]
    assert read.complete is False


def test_an_empty_list_is_complete_and_empty():
    read = read_panel_messages([], SHORT)
    assert read.messages == [] and read.complete is True and read.foreign is False


def _read(*seqs):
    return read_panel_messages([row for seq in seqs for row in _bubble(seq)], SHORT).messages


def test_a_panel_scrolled_up_past_the_newest_message_is_behind():
    """The list renders only the window on screen: scrolled up, the newest
    messages are not on the page, and reading it proves nothing about them."""
    assert panel_is_behind(_read(33, 34, 63), "86", 1400) is True


def test_a_panel_at_its_newest_end_is_never_behind():
    """A newest message that never renders as a bubble must not wedge a
    conversation the channel just clicked open (it always opens at the end)."""
    assert panel_is_behind(_read(33, 63), "86", 0) is False


def test_a_panel_scrolled_up_that_still_renders_the_newest_message_is_not_behind():
    assert panel_is_behind(_read(84, 85, 86), "86", 200) is False


@pytest.mark.parametrize("last_seq, scrolled_px", [("", 1400), (None, 1400), ("86", None), ("x", 1400)])
def test_an_unknown_newest_message_or_scroll_position_is_not_behind(last_seq, scrolled_px):
    """What the channel did before this check existed -- not a new way to stall."""
    assert panel_is_behind(_read(33, 63), last_seq, scrolled_px) is False


def test_a_message_douyin_kept_to_its_sender_says_so():
    """The only sign a message never reached the other side (2026-09-21)."""
    rows = _bubble(59, is_me=True) + [dict(_row(60, is_me=True), self_only=True, callback_code="8101")]

    read = read_panel_messages(rows, SHORT)

    assert [(m.seq, m.self_only, m.callback_code) for m in read.messages] == [
        (59, False, ""), (60, True, "8101"),
    ]


def test_messages_come_back_in_sequence_order_whatever_the_row_order():
    read = read_panel_messages(_bubble(61) + _bubble(59) + _bubble(60), SHORT)
    assert [m.seq for m in read.messages] == [59, 60, 61]


def test_a_non_text_bubble_is_kept_with_its_kind():
    read = read_panel_messages(_bubble(59, kind="image", text=""), SHORT)
    assert read.messages[0].kind == "image"


# ------------------------------------------------------------------ messages_after
def _msgs(*seqs):
    return [PanelMessage(server_id=f"sid{s}", seq=s, created_at_ms=s, is_me=False, kind="text", text="t")
            for s in seqs]


def test_only_messages_past_the_mark_are_new():
    assert [m.seq for m in messages_after(_msgs(59, 60, 61), 60)] == [61]


def test_the_2026_09_17_replay_cannot_happen():
    """06:52:42: a read of a still-loading (empty) list dropped the old
    position cursor to 0, and the next read replayed seq 59-78 -- the whole
    rendered window -- as brand-new messages. A mark is a sequence number, so
    an empty read has nothing to lower it with, and the full window after it
    is all at or below the mark."""
    mark = 78
    assert messages_after(_msgs(), mark) == []
    assert messages_after(_msgs(*range(59, 79)), mark) == []


def test_older_history_loaded_by_scrolling_up_is_never_new():
    assert messages_after(_msgs(*range(20, 79)), 78) == []


# ------------------------------------------------------------------ first sight
def _timed(*pairs):
    return [PanelMessage(server_id=f"sid{seq}", seq=seq, created_at_ms=at, is_me=False, kind="text", text="t")
            for seq, at in pairs]


def test_with_no_first_start_everything_on_screen_is_history():
    messages = _timed((59, 100), (60, 200))
    assert all(is_history(m, None) for m in messages)
    assert first_sight_position(messages, None) == 60


def test_a_fan_starts_just_before_their_first_message_since_the_first_start():
    assert first_sight_position(_timed((59, 99), (60, 100), (61, 150)), 100) == 59


def test_a_fan_whose_every_message_is_new_starts_before_the_oldest_on_screen():
    assert first_sight_position(_timed((59, 100), (60, 101)), 100) == 58


def test_a_message_without_a_time_is_history():
    (untimed,) = _timed((60, None))
    assert is_history(untimed, 100) is True

