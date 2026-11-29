# encoding:utf-8

"""The index (S16): one SQLite file, one writer, message and position together.

Contract clauses proven here (spec/contracts/douyin-mcp.md):
- Provider invariants: "a message is stored before its conversation's
  position moves, in one durable write"; "'new' is decided by message id";
  "positions survive a restart".
- douyin_list_messages, first sight: the first-sight clock, the first ready
  read, is "stored once ... and is never moved".
"""

import sqlite3

import pytest

from douyin4u.service.port import PageImage, PageMessage
from douyin4u.service.store import Store

FAN = "MS4wLjABAAAA-fan-one"
OTHER = "MS4wLjABAAAA-fan-two"


def text(server_id, seq, body="hi", is_self=False, at=1_700_000_000_000):
    return PageMessage(server_id=server_id, seq=seq, is_self=is_self, type="text",
                       text=body, raw_type=7, created_at_ms=at)


@pytest.fixture
def db_path(tmp_path):
    return str(tmp_path / "index.sqlite3")


def test_the_index_has_every_table_of_the_data_model(db_path):
    Store(db_path, clock=lambda: 1).close()
    names = {r[0] for r in sqlite3.connect(db_path).execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"messages", "chats", "positions", "jobs", "job_events", "sent_lines",
            "media", "page_events", "meta"} <= names


def test_the_index_is_in_wal_mode(db_path):
    Store(db_path, clock=lambda: 1).close()
    mode = sqlite3.connect(db_path).execute("PRAGMA journal_mode").fetchone()[0]
    assert mode == "wal"


def test_first_start_is_the_first_ready_read_stored_once_and_kept_across_restarts(db_path):
    first = Store(db_path, clock=lambda: 1000)
    assert first.first_start_ms() is None
    first.note_ready(2000)
    first.note_ready(3000)
    assert first.first_start_ms() == 2000
    first.close()
    again = Store(db_path, clock=lambda: 9999)
    again.note_ready(4000)
    assert again.first_start_ms() == 2000


def test_the_times_of_the_last_reload_and_restarts_are_kept_across_restarts(db_path):
    """Final review 7, G-17: the hour's reload and the restart budget of 5 in 600 s must outlive the service."""
    from douyin4u.service.port import RepairTimes

    first = Store(db_path, clock=lambda: 1000)
    assert first.repair_times() == RepairTimes(last_reload_ms=None, restart_ms=())
    first.set_repair_times(RepairTimes(last_reload_ms=5000, restart_ms=(1000, 2000)))
    first.set_repair_times(RepairTimes(last_reload_ms=6000, restart_ms=(1000, 2000, 3000)))
    first.close()

    again = Store(db_path, clock=lambda: 9999)
    assert again.repair_times() == RepairTimes(last_reload_ms=6000, restart_ms=(1000, 2000, 3000))
    again.set_repair_times(RepairTimes(last_reload_ms=None, restart_ms=()))
    assert again.repair_times() == RepairTimes()


def test_the_repair_times_do_not_disturb_the_index_of_the_chat_page_they_are_kept_beside(db_path):
    from douyin4u.service.port import RepairTimes

    first = Store(db_path, clock=lambda: 1, chat_host="www.douyin.com")
    first.set_repair_times(RepairTimes(last_reload_ms=5, restart_ms=(4,)))
    first.close()

    again = Store(db_path, clock=lambda: 2, chat_host="www.douyin.com")   # not refused as made elsewhere
    assert again.repair_times() == RepairTimes(last_reload_ms=5, restart_ms=(4,))


def test_ingest_stores_messages_and_moves_the_position(db_path):
    store = Store(db_path, clock=lambda: 5)
    store.on_messages(FAN, [text("s1", 1), text("s2", 2)], position=2)
    assert store.positions() == {FAN: 2}
    assert [m["server_id"] for m in store.messages_after(0, limit=10)] == ["s1", "s2"]


def test_a_failed_write_raises_and_moves_no_position(db_path):
    store = Store(db_path, clock=lambda: 5)
    store.on_messages(FAN, [text("s1", 1)], position=1)
    # The second message breaks a constraint mid-batch: the first of the
    # batch must not stay behind, and the position must not move.
    broken = [text("s2", 2), PageMessage(server_id="", seq=3, is_self=False, type="text")]
    with pytest.raises(sqlite3.DatabaseError):
        store.on_messages(FAN, broken, position=3)
    assert store.positions() == {FAN: 1}
    assert [m["server_id"] for m in store.messages_after(0, limit=10)] == ["s1"]


def test_a_message_is_recorded_once_by_its_douyin_id(db_path):
    store = Store(db_path, clock=lambda: 5)
    store.on_messages(FAN, [text("s1", 1)], position=1)
    store.on_messages(FAN, [text("s1", 1), text("s2", 2)], position=2)
    assert [m["server_id"] for m in store.messages_after(0, limit=10)] == ["s1", "s2"]


def test_seq_is_account_wide_and_strictly_increasing(db_path):
    store = Store(db_path, clock=lambda: 5)
    store.on_messages(FAN, [text("a1", 1)], position=1)
    store.on_messages(OTHER, [text("b1", 1)], position=1)
    store.on_messages(FAN, [text("a2", 2)], position=2)
    seqs = [m["seq"] for m in store.messages_after(0, limit=10)]
    assert seqs == sorted(seqs) and len(set(seqs)) == 3


def test_positions_and_messages_survive_a_restart(db_path):
    store = Store(db_path, clock=lambda: 5)
    store.on_messages(FAN, [text("s1", 1)], position=4)
    store.close()
    again = Store(db_path, clock=lambda: 6)
    assert again.positions() == {FAN: 4}
    assert [m["server_id"] for m in again.messages_after(0, limit=10)] == ["s1"]


def test_an_image_message_gets_a_media_row_in_the_same_write(db_path):
    store = Store(db_path, clock=lambda: 5)
    image = PageImage(skey="00" * 32, urls={"large": "https://cdn.invalid/l"}, data_size=10)
    msg = PageMessage(server_id="img1", seq=1, is_self=False, type="image", raw_type=27, image=image)
    store.on_messages(FAN, [msg], position=1)
    (row,) = store.messages_after(0, limit=10)
    assert row["media_id"].startswith("med_")
    media = store.media(row["media_id"])
    assert media["message_id"] == row["message_id"]
    assert media["ref"]["skey"] == "00" * 32


def test_no_row_is_on_screen_before_this_run_reads_the_roster(db_path):
    from douyin4u.service.port import RosterRow

    store = Store(db_path, clock=lambda: 5)
    store.on_roster([RosterRow(FAN, "Fan One")])
    store.close()
    again = Store(db_path, clock=lambda: 6)
    assert again.chat(FAN)["on_screen"] == 0  # a send to it is TARGET_UNVERIFIABLE until the next read


def test_messages_record_seen_at_and_indexed_at_once_and_upgrade_leaves_old_rows_null(db_path):
    """D4U-11a: new messages store seen_at_ms and indexed_at_ms (never overwritten on redelivery
    or self_only flip); rows indexed before the columns existed stay NULL (never observed_at_ms)."""
    store = Store(db_path, clock=lambda: 1000)
    store.on_messages(FAN, [PageMessage(server_id="old", seq=1, is_self=False, type="text", text="旧消息")], position=1)
    store.close()
    with sqlite3.connect(db_path) as db:
        db.execute("ALTER TABLE messages DROP COLUMN seen_at_ms")
        db.execute("ALTER TABLE messages DROP COLUMN indexed_at_ms")
        db.execute("ALTER TABLE jobs DROP COLUMN timings")

    upgraded = Store(db_path, clock=lambda: 5000)
    upgraded.on_messages(
        FAN,
        [PageMessage(server_id="new", seq=2, is_self=True, type="text", text="新消息", seen_at_ms=4800)],
        position=2,
    )
    # Redelivery with self_only=True and a different clock/seen_at never overwrites timings.
    upgraded._clock = lambda: 9000
    upgraded.on_messages(
        FAN,
        [PageMessage(server_id="new", seq=2, is_self=True, type="text", text="新消息", self_only=True, seen_at_ms=8900)],
        position=2,
    )
    old_row, new_row = upgraded.messages_after(0, limit=10)
    assert old_row["observed_at_ms"] == 1000
    assert old_row["seen_at_ms"] is None and old_row["indexed_at_ms"] is None
    assert (new_row["seen_at_ms"], new_row["indexed_at_ms"], new_row["self_only"]) == (4800, 5000, 1)
    upgraded.close()
