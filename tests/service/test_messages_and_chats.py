# encoding:utf-8

"""douyin_list_messages and douyin_list_chats (S17), answered from the index.

Contract clauses proven here:
- wechat-heron D-015 cursor semantics, as douyin-mcp.md adopts them: forward
  and backward order, default cursors, next_cursor always returned, filters
  advance the cursor past what was scanned, bound to one account, valid
  across restarts.
- douyin_list_messages: wait_ms returns as soon as a matching message past
  the cursor is indexed; ignored with direction "backward"; self_only turning
  true updates the message in place (seen backward, not by a forward cursor).
- douyin_list_chats: rows upserted on every roster read; sendable only while
  the row was on screen at the last read, else identity "stale" and
  TARGET_UNVERIFIABLE; stranger reported; conversation_id is the secUid.
"""

import asyncio
import dataclasses
import threading

import pytest

pytest.importorskip("pydantic")

from douyin4u.service.errors import ServiceError  # noqa: E402
from douyin4u.service.port import PageImage, PageMessage, RosterRow  # noqa: E402
from douyin4u.service.store import Store  # noqa: E402
from douyin4u.service.tools import ListChatsInput, ListMessagesInput, list_chats, list_messages  # noqa: E402

FAN = "MS4wLjABAAAA-fan-one"
OTHER = "MS4wLjABAAAA-fan-two"


class Ctx:
    """The slice of the service these two tools read."""

    def __init__(self, store, send_available=True):
        self.store = store
        self.account_id = "default"
        self.send_available = send_available

    def collecting(self):
        return True


def msg(server_id, seq, *, is_self=False, kind="text", body="hi", at=1_700_000_000_000):
    return PageMessage(server_id=server_id, seq=seq, is_self=is_self, type=kind,
                       text=None if kind == "image" else body, created_at_ms=at)


@pytest.fixture
def store(tmp_path):
    clock = iter(range(1_700_000_000_000, 1_800_000_000_000, 1000))
    return Store(str(tmp_path / "index.sqlite3"), clock=lambda: next(clock))


@pytest.fixture
def ctx(store):
    return Ctx(store)


def call_messages(ctx, **args):
    return asyncio.run(list_messages(ListMessagesInput(**args), ctx))


def call_chats(ctx, **args):
    return asyncio.run(list_chats(ListChatsInput(**args), ctx))


def ids(page):
    return [m["source"]["source_message_id"] for m in page["messages"]]


# ------------------------------------------------------------ the cursor
def test_forward_from_earliest_returns_in_index_order(ctx, store):
    store.on_messages(FAN, [msg("a", 1), msg("b", 2)], position=2)
    store.on_messages(OTHER, [msg("c", 1)], position=1)
    page = call_messages(ctx)
    assert ids(page) == ["a", "b", "c"]
    assert page["has_more"] is False


def test_next_cursor_returns_only_newer_messages_later(ctx, store):
    store.on_messages(FAN, [msg("a", 1)], position=1)
    first = call_messages(ctx)
    store.on_messages(FAN, [msg("b", 2)], position=2)
    later = call_messages(ctx, cursor=first["next_cursor"])
    assert ids(later) == ["b"]


def test_next_cursor_is_returned_on_an_empty_page(ctx, store):
    page = call_messages(ctx)
    assert page["messages"] == [] and page["next_cursor"]
    store.on_messages(FAN, [msg("a", 1)], position=1)
    assert ids(call_messages(ctx, cursor=page["next_cursor"])) == ["a"]


def test_latest_forward_follows_new_messages_from_now_on(ctx, store):
    store.on_messages(FAN, [msg("old", 1)], position=1)
    now = call_messages(ctx, cursor="latest")
    assert now["messages"] == []
    store.on_messages(FAN, [msg("new", 2)], position=2)
    assert ids(call_messages(ctx, cursor=now["next_cursor"])) == ["new"]


def test_limit_pages_forward_with_has_more(ctx, store):
    store.on_messages(FAN, [msg(f"m{i}", i) for i in range(1, 6)], position=5)
    first = call_messages(ctx, limit=2)
    assert ids(first) == ["m1", "m2"] and first["has_more"] is True
    second = call_messages(ctx, limit=2, cursor=first["next_cursor"])
    assert ids(second) == ["m3", "m4"]


def test_backward_defaults_to_latest_and_ends_at_the_beginning(ctx, store):
    store.on_messages(FAN, [msg(f"m{i}", i) for i in range(1, 4)], position=3)
    first = call_messages(ctx, direction="backward", limit=2)
    assert ids(first) == ["m3", "m2"] and first["has_more"] is True
    rest = call_messages(ctx, direction="backward", limit=2, cursor=first["next_cursor"])
    assert ids(rest) == ["m1"] and rest["has_more"] is False
    assert call_messages(ctx, direction="backward", cursor=rest["next_cursor"])["messages"] == []


def test_filters_advance_the_cursor_past_everything_scanned(ctx, store):
    store.on_messages(FAN, [msg("a", 1)], position=1)
    store.on_messages(OTHER, [msg("b", 1), msg("c", 2)], position=2)
    page = call_messages(ctx, conversation_id=FAN)
    assert ids(page) == ["a"]
    store.on_messages(FAN, [msg("d", 2)], position=2)
    # Without the filter the next page holds only what came after the scan:
    # b and c were scanned (and skipped) by the filtered call.
    assert ids(call_messages(ctx, cursor=page["next_cursor"])) == ["d"]


def test_type_filter(ctx, store):
    image = PageMessage(server_id="i", seq=2, is_self=False, type="image",
                        image=PageImage(skey="00" * 32, urls={"large": "https://cdn.invalid/x"}))
    store.on_messages(FAN, [msg("t", 1), image], position=2)
    page = call_messages(ctx, types=["image"])
    assert ids(page) == ["i"]
    (attachment,) = page["messages"][0]["attachments"]
    assert attachment["kind"] == "image" and attachment["media_id"].startswith("med_")
    assert attachment["original_availability"] == "referenced" and attachment["filename"] is None


def test_since_until_filter_on_observed_at_is_half_open(ctx, store):
    store.on_messages(FAN, [msg("a", 1)], position=1)
    (only,) = call_messages(ctx)["messages"]
    at = only["observed_at"]
    assert ids(call_messages(ctx, since=at)) == ["a"]
    assert call_messages(ctx, until=at)["messages"] == []


def test_since_not_before_until_is_invalid(ctx):
    with pytest.raises(ServiceError) as err:
        call_messages(ctx, since="2026-01-02T00:00:00.000Z", until="2026-01-01T00:00:00.000Z")
    assert err.value.code == "INVALID_ARGUMENT"


@pytest.mark.parametrize("cursor", ["garbage", "c1.!!!", ""])
def test_a_malformed_cursor_is_invalid_cursor(ctx, cursor):
    with pytest.raises(ServiceError) as err:
        call_messages(ctx, cursor=cursor)
    assert err.value.code == "INVALID_CURSOR" and err.value.details == {"kind": "cursor"}


def test_a_cursor_of_another_account_is_invalid_cursor(ctx, store):
    page = call_messages(ctx)
    ctx.account_id = "another"
    with pytest.raises(ServiceError) as err:
        call_messages(ctx, cursor=page["next_cursor"])
    assert err.value.code == "INVALID_CURSOR"


def test_an_unknown_conversation_is_not_found(ctx):
    with pytest.raises(ServiceError) as err:
        call_messages(ctx, conversation_id="nobody")
    assert err.value.code == "CONVERSATION_NOT_FOUND"


def test_the_cursor_survives_a_restart(tmp_path):
    path = str(tmp_path / "index.sqlite3")
    store = Store(path)
    store.on_messages(FAN, [msg("a", 1)], position=1)
    cursor = call_messages(Ctx(store))["next_cursor"]
    store.close()
    again = Store(path)
    again.on_messages(FAN, [msg("b", 2)], position=2)
    assert ids(call_messages(Ctx(again), cursor=cursor)) == ["b"]


# ------------------------------------------------------- the message shape
def test_an_inbound_message_names_the_fan_and_has_no_origin(ctx, store):
    store.on_roster([RosterRow(FAN, "Fan One")])
    store.on_messages(FAN, [msg("a", 1, body="你好")], position=1)
    (m,) = call_messages(ctx)["messages"]
    assert m["direction"] == "inbound" and m["text"] == "你好"
    assert m["sender"] == {"source_id": FAN, "display_name": "Fan One", "is_self": False}
    assert m["source"] == {"kind": "browser_page", "source_message_id": "a", "identity": "source_id"}
    assert m["account_id"] == "default" and m["conversation_id"] == FAN
    assert m["sent_at"] == "2023-11-14T22:13:20.000Z"
    assert m["origin"] is None and m["self_only"] is False


def test_an_own_message_has_no_sender_id_and_reports_self_only(ctx, store):
    own = PageMessage(server_id="o", seq=1, is_self=True, type="text", text="hey", self_only=True)
    store.on_messages(FAN, [own], position=1)
    (m,) = call_messages(ctx)["messages"]
    assert m["direction"] == "outbound"
    assert m["sender"] == {"source_id": None, "display_name": None, "is_self": True}
    assert m["sent_at"] is None and m["self_only"] is True


def test_self_only_turning_true_updates_the_message_in_place(ctx, store):
    store.on_messages(FAN, [msg("o", 1, is_self=True, body="在吗")], position=1)
    ahead = call_messages(ctx)["next_cursor"]
    flipped = PageMessage(server_id="o", seq=1, is_self=True, type="text", text="在吗",
                          created_at_ms=1_700_000_000_000, self_only=True)
    assert store.on_messages(FAN, [flipped], position=1) == []  # nothing new
    # Read backward, the message says the fan never received it ...
    (m,) = call_messages(ctx, conversation_id=FAN, direction="backward")["messages"]
    assert m["self_only"] is True and m["source"]["source_message_id"] == "o"
    # ... in place: no new seq, so a forward cursor never shows it again.
    assert call_messages(ctx, cursor=ahead)["messages"] == []
    assert store.max_seq() == 1
    # A later read that misses the flag does not take the signal back.
    store.on_messages(FAN, [msg("o", 1, is_self=True, body="在吗")], position=1)
    assert call_messages(ctx, direction="backward")["messages"][0]["self_only"] is True


def test_a_self_only_flip_of_a_message_the_index_never_held_is_not_delivered_late(ctx, store):
    """A gap that does not close leaves what sat in it behind the position, "not delivered later" (douyin-mcp.md,
    a gap). An own message there that the panel shows later flagged self_only is offered again, as a flip, and
    there is nothing in the index to update: it is not inserted."""
    store.on_messages(FAN, [msg("a", 3)], position=3)
    store.on_messages(FAN, [dataclasses.replace(msg("b", 40), gap_before=36)], position=40)
    ahead = call_messages(ctx)["next_cursor"]
    late = PageMessage(server_id="x", seq=20, is_self=True, type="text", text="好的",
                       created_at_ms=1_700_000_000_000, self_only=True)

    assert store.on_messages(FAN, [late], position=40) == []

    assert [m["server_id"] for m in store.messages_after(0, limit=10)] == ["a", "b"]
    assert call_messages(ctx, cursor=ahead)["messages"] == [] and store.max_seq() == 2
    assert store.positions() == {FAN: 40}


def test_an_own_message_first_seen_already_self_only_past_the_position_is_delivered_as_any_other(ctx, store):
    store.on_messages(FAN, [msg("a", 3)], position=3)
    new = PageMessage(server_id="o", seq=4, is_self=True, type="text", text="好的",
                      created_at_ms=1_700_000_000_000, self_only=True)

    assert [row["server_id"] for row in store.on_messages(FAN, [new], position=4)] == ["o"]

    assert call_messages(ctx, direction="backward")["messages"][0]["self_only"] is True


def test_gap_before_is_on_the_first_message_past_a_gap_and_absent_from_every_other(ctx, store):
    """douyin-mcp.md, a gap: the first message delivered past a gap carries
    gap_before, the number of messages before it that were not retrieved;
    the field is absent (not null) from every other message."""
    store.on_messages(FAN, [msg("a", 3)], position=3)
    store.on_messages(FAN, [dataclasses.replace(msg("b", 40), gap_before=36), msg("c", 41)], position=41)
    a, b, c = call_messages(ctx)["messages"]
    assert b["gap_before"] == 36
    assert "gap_before" not in a and "gap_before" not in c


def test_gap_before_survives_an_index_made_before_the_field(tmp_path):
    """An index file written before gap_before existed gains the column."""
    import sqlite3

    path = str(tmp_path / "index.sqlite3")
    Store(path).close()
    with sqlite3.connect(path) as db:
        db.execute("ALTER TABLE messages DROP COLUMN gap_before")
    store = Store(path)
    store.on_messages(FAN, [dataclasses.replace(msg("a", 9), gap_before=8)], position=9)
    (m,) = call_messages(Ctx(store))["messages"]
    assert m["gap_before"] == 8


def test_message_timings_reports_seen_at_and_indexed_at_and_nulls_for_pre_upgrade_rows(tmp_path):
    """douyin_list_messages (11a): epoch ms timings on new messages; both null for messages indexed before the field."""
    import sqlite3

    path = str(tmp_path / "index.sqlite3")
    first = Store(path, clock=lambda: 1_700_000_001_000)
    first.on_messages(FAN, [msg("before", 1)], position=1)
    first.close()
    with sqlite3.connect(path) as db:
        db.execute("ALTER TABLE messages DROP COLUMN seen_at_ms")
        db.execute("ALTER TABLE messages DROP COLUMN indexed_at_ms")

    again = Store(path, clock=lambda: 1_700_000_005_000)
    again.on_messages(
        FAN,
        [dataclasses.replace(msg("after", 2), seen_at_ms=1_700_000_004_700)],
        position=2,
    )
    old_msg, new_msg = call_messages(Ctx(again))["messages"]
    assert old_msg["timings"] == {"seen_at": None, "indexed_at": None}
    assert new_msg["timings"] == {"seen_at": 1_700_000_004_700, "indexed_at": 1_700_000_005_000}
    again.close()


def test_a_voice_note_without_transcript_has_null_text(ctx, store):
    store.on_messages(FAN, [PageMessage(server_id="v", seq=1, is_self=False, type="voice")], position=1)
    (m,) = call_messages(ctx)["messages"]
    assert m["type"] == "voice" and m["text"] is None


def test_the_index_status_names_the_browser_page(ctx):
    index = call_messages(ctx)["index"]
    assert index["source_kind"] == "browser_page"
    assert index["backfill"] == "unknown" and index["note"]
    assert index["collecting"] is True


# ---------------------------------------------------------------- wait_ms
def insert_soon(store, delay, *messages):
    def later():
        threading.Event().wait(delay)
        store.on_messages(FAN, list(messages), position=messages[-1].seq)
    threading.Thread(target=later, daemon=True).start()


def test_wait_ms_returns_the_moment_a_message_is_indexed(ctx, store):
    async def scenario():
        page = await list_messages(ListMessagesInput(cursor="latest"), ctx)
        insert_soon(store, 0.2, msg("late", 1))
        loop = asyncio.get_running_loop()
        started = loop.time()
        got = await list_messages(ListMessagesInput(cursor=page["next_cursor"], wait_ms=10_000), ctx)
        return got, loop.time() - started

    got, waited = asyncio.run(scenario())
    assert ids(got) == ["late"]
    assert 0.15 < waited < 2.0


def test_wait_ms_ends_with_an_empty_page_when_nothing_matches(ctx, store):
    async def scenario():
        insert_soon(store, 0.05, PageMessage(server_id="x", seq=1, is_self=False, type="voice"))
        return await list_messages(ListMessagesInput(types=["image"], wait_ms=400), ctx)

    page = asyncio.run(scenario())
    assert page["messages"] == [] and page["has_more"] is False


def test_wait_ms_is_ignored_backward(ctx):
    async def scenario():
        loop = asyncio.get_running_loop()
        started = loop.time()
        await list_messages(ListMessagesInput(direction="backward", wait_ms=5_000), ctx)
        return loop.time() - started

    assert asyncio.run(scenario()) < 1.0


# -------------------------------------------------------------- the chats
def test_roster_rows_are_upserted_on_every_read(ctx, store):
    store.on_roster([RosterRow(FAN, "Fan One", last_message_at_ms=1_700_000_000_000)])
    store.on_roster([RosterRow(FAN, "Fan Renamed", stranger=True), RosterRow(OTHER, "Fan Two")])
    chats = {c["conversation_id"]: c for c in call_chats(ctx)["chats"]}
    assert chats[FAN]["display_name"] == "Fan Renamed" and chats[FAN]["stranger"] is True
    assert chats[OTHER]["display_name"] == "Fan Two"
    assert chats[FAN]["kind"] == "direct" and chats[FAN]["remark"] is None


def test_a_fan_off_screen_at_the_last_read_is_stale_and_not_sendable(ctx, store):
    store.on_roster([RosterRow(FAN, "Fan One"), RosterRow(OTHER, "Fan Two")])
    store.on_roster([RosterRow(OTHER, "Fan Two")])
    chats = {c["conversation_id"]: c for c in call_chats(ctx)["chats"]}
    assert chats[FAN]["identity_status"] == "stale"
    assert chats[FAN]["sendable"] is False
    assert chats[FAN]["not_sendable_reason"] == "TARGET_UNVERIFIABLE"
    assert chats[OTHER]["identity_status"] == "verified" and chats[OTHER]["sendable"] is True
    assert chats[OTHER]["not_sendable_reason"] is None


def test_an_on_screen_fan_is_not_sendable_while_sending_is_unavailable(store):
    store.on_roster([RosterRow(FAN, "Fan One")])
    (chat,) = call_chats(Ctx(store, send_available=False))["chats"]
    assert chat["sendable"] is False and chat["not_sendable_reason"] == "UNSUPPORTED"


def test_chats_order_by_last_message_then_id_with_nulls_last(ctx, store):
    store.on_roster([RosterRow("c", "C"), RosterRow("b", "B", last_message_at_ms=1),
                     RosterRow("a", "A", last_message_at_ms=2)])
    assert [c["conversation_id"] for c in call_chats(ctx)["chats"]] == ["a", "b", "c"]


def test_chats_page_with_a_token_bound_to_the_filters(ctx, store):
    store.on_roster([RosterRow(f"fan{i}", f"Fan {i}", last_message_at_ms=i) for i in range(5)])
    first = call_chats(ctx, limit=2)
    assert len(first["chats"]) == 2 and first["next_page_token"]
    second = call_chats(ctx, limit=2, page_token=first["next_page_token"])
    assert [c["conversation_id"] for c in second["chats"]] == ["fan2", "fan1"]
    with pytest.raises(ServiceError) as err:
        call_chats(ctx, limit=2, query="fan", page_token=first["next_page_token"])
    assert err.value.code == "INVALID_CURSOR" and err.value.details == {"kind": "page_token"}


def test_chats_query_and_identity_filter(ctx, store):
    store.on_roster([RosterRow(FAN, "Alpha"), RosterRow(OTHER, "Beta")])
    store.on_roster([RosterRow(OTHER, "Beta")])
    assert [c["conversation_id"] for c in call_chats(ctx, query="alp")["chats"]] == [FAN]
    assert [c["conversation_id"] for c in call_chats(ctx, identity_status="verified")["chats"]] == [OTHER]


def test_duplicate_display_names_are_flagged(ctx, store):
    store.on_roster([RosterRow(FAN, "Same"), RosterRow(OTHER, "Same")])
    assert all(c["duplicate_display_name"] for c in call_chats(ctx)["chats"])


def test_a_page_token_whose_key_has_the_wrong_types_is_invalid_cursor(ctx, store):
    import base64
    import json

    from douyin4u.service.tools import _filters_fingerprint

    store.on_roster([RosterRow(f"fan{i}", f"Fan {i}", last_message_at_ms=i) for i in range(3)])
    body = json.dumps({"f": _filters_fingerprint(ListChatsInput()), "k": ["a", {}, 1]}).encode()
    with pytest.raises(ServiceError) as err:
        call_chats(ctx, page_token=base64.urlsafe_b64encode(body).decode().rstrip("="))
    assert err.value.code == "INVALID_CURSOR"
