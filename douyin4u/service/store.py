# encoding:utf-8

"""The service's index: one SQLite file, WAL, one writer.

Why SQLite and one transaction per ingest: the contract's invariant is that
a message is stored before its conversation's position moves, in one durable
write. A crash between two separate writes (the old in-memory queue, then a
JSON marks file) either loses a message or delivers it twice; a single
transaction can do neither. A write that fails raises to the caller -- the
page thread -- and leaves both the messages and the position as they were.

"One writer": every statement runs under one lock on one connection, so the
page thread, the job executor and the request handlers never interleave a
transaction. Each holds it for milliseconds.

``synchronous=FULL`` because a position must not survive a power cut that the
message it covers did not.
"""

import json
import sqlite3
import threading
from contextlib import contextmanager
from typing import Callable, Dict, List, Mapping, Optional, Sequence

from douyin4u.service.clock import new_id, now_ms
from douyin4u.outbound import alnum_only
from douyin4u.service.notify import Signal
from douyin4u.service.port import PageMessage, RepairTimes, RosterRow

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chats (
    conversation_id    TEXT PRIMARY KEY,
    display_name       TEXT NOT NULL,
    stranger           INTEGER NOT NULL DEFAULT 0,
    on_screen          INTEGER NOT NULL DEFAULT 0,
    last_message_at_ms INTEGER,
    last_seq           INTEGER,
    first_seen_ms      INTEGER NOT NULL,
    updated_ms         INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS positions (
    conversation_id TEXT PRIMARY KEY,
    position        INTEGER NOT NULL,
    updated_ms      INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    seq             INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id      TEXT NOT NULL UNIQUE,
    conversation_id TEXT NOT NULL,
    server_id       TEXT NOT NULL CHECK (server_id <> ''),
    source_seq      INTEGER,
    direction       TEXT NOT NULL CHECK (direction IN ('inbound', 'outbound')),
    type            TEXT NOT NULL,
    raw_type        INTEGER,
    text            TEXT,
    sent_at_ms      INTEGER,
    observed_at_ms  INTEGER NOT NULL,
    origin          TEXT CHECK (origin IN ('api', 'other_device', 'unknown')),
    self_only       INTEGER NOT NULL DEFAULT 0,
    media_id        TEXT,
    job_id          TEXT,
    gap_before      INTEGER,
    seen_at_ms      INTEGER,
    indexed_at_ms   INTEGER,
    UNIQUE (conversation_id, server_id)
);
CREATE INDEX IF NOT EXISTS messages_by_conversation ON messages (conversation_id, seq);
CREATE TABLE IF NOT EXISTS media (
    media_id        TEXT PRIMARY KEY,
    origin          TEXT NOT NULL CHECK (origin IN ('message', 'upload')),
    message_id      TEXT,
    conversation_id TEXT,
    ref             TEXT,
    path            TEXT,
    filename        TEXT,
    mime_type       TEXT,
    size_bytes      INTEGER,
    sha256          TEXT,
    created_ms      INTEGER NOT NULL,
    expires_at_ms   INTEGER
);
CREATE TABLE IF NOT EXISTS jobs (
    job_id           TEXT PRIMARY KEY,
    type             TEXT NOT NULL,
    request_id       TEXT NOT NULL UNIQUE,
    request_hash     TEXT NOT NULL,
    state            TEXT NOT NULL,
    conversation_id  TEXT,
    media_id         TEXT,
    content_sha256   TEXT,
    payload          TEXT NOT NULL,
    lines_total      INTEGER NOT NULL,
    lines_sent       INTEGER NOT NULL DEFAULT 0,
    attempt          INTEGER NOT NULL DEFAULT 0,
    max_attempts     INTEGER NOT NULL,
    step             TEXT,
    commit_attempted INTEGER NOT NULL DEFAULT 0,
    blocked_reason   TEXT,
    result           TEXT,
    error            TEXT,
    reconciliation   TEXT,
    retry_of         TEXT,
    retried_by       TEXT,
    created_ms       INTEGER NOT NULL,
    updated_ms       INTEGER NOT NULL,
    started_ms       INTEGER,
    finished_ms      INTEGER,
    deadline_ms      INTEGER NOT NULL,
    timings          TEXT
);
CREATE TABLE IF NOT EXISTS job_events (
    seq        INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id     TEXT NOT NULL,
    at_ms      INTEGER NOT NULL,
    from_state TEXT,
    to_state   TEXT NOT NULL,
    step       TEXT,
    detail     TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS job_events_by_job ON job_events (job_id, seq);
CREATE TABLE IF NOT EXISTS sent_lines (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id             TEXT,
    conversation_id    TEXT NOT NULL,
    line_index         INTEGER NOT NULL,
    norm_text          TEXT NOT NULL,
    server_id          TEXT,
    at_ms              INTEGER NOT NULL,
    confirmed          INTEGER NOT NULL DEFAULT 0,
    matched_message_id TEXT UNIQUE
);
CREATE TABLE IF NOT EXISTS page_events (
    seq    INTEGER PRIMARY KEY AUTOINCREMENT,
    at_ms  INTEGER NOT NULL,
    state  TEXT NOT NULL,
    detail TEXT
);
"""

_MESSAGE_COLUMNS = (
    "seq, message_id, conversation_id, server_id, source_seq, direction, type, raw_type, text, "
    "sent_at_ms, observed_at_ms, origin, self_only, media_id, job_id, gap_before, seen_at_ms, indexed_at_ms"
)
# Columns added after the first schema, with their type: an index written
# before them gains them when it is opened.
_ADDED_COLUMNS = {
    "messages": (("gap_before", "INTEGER"), ("seen_at_ms", "INTEGER"), ("indexed_at_ms", "INTEGER")),
    "chats": (("last_seq", "INTEGER"),),
    "jobs": (("timings", "TEXT"),),
}
_JOB_JSON = ("payload", "blocked_reason", "result", "error", "reconciliation", "timings")
# An own message may claim, by text, a ledger line written within this long of
# the message's own time, either side (clock skew, a late listener). Later:
# an old message with the same words is not this send's line. Earlier: a line
# that never went out is not the creator's reply typed hours later.
_LEDGER_SKEW_MS = 5_000
# An image's own message is stamped by Douyin, which may be when the upload
# completes: long after the click that put the line on the ledger, and the
# service stops waiting for it at 30 s. So an image's line claims the message
# stamped from ``_LEDGER_SKEW_MS`` before the click to this long after it.
# The cost: the creator's own image to the same fan within these 120 s, while
# the service's upload fails, reads ``api``.
_LEDGER_IMAGE_LATE_MS = 120_000

# A message as it is returned: its row plus the fan's name at read time.
_MESSAGE_SELECT = (
    "SELECT m.seq, m.message_id, m.conversation_id, m.server_id, m.source_seq, m.direction, m.type, "
    "m.raw_type, m.text, m.sent_at_ms, m.observed_at_ms, m.origin, m.self_only, m.media_id, m.job_id, "
    "m.gap_before, m.seen_at_ms, m.indexed_at_ms, c.display_name AS chat_name "
    "FROM messages m LEFT JOIN chats c ON c.conversation_id = m.conversation_id"
)


class IndexMadeElsewhere(ValueError):
    """The index was made for another chat page's host (douyin-mcp.md, The index's page)."""


class Store:
    """The index. Safe from any thread; see the module docstring."""

    def __init__(self, path: str, *, clock: Callable[[], int] = now_ms, chat_host: Optional[str] = None):
        """``chat_host``: the host of the chat page the service drives. The
        first open writes it into ``meta``, and an index made for another
        host, or before the host was recorded, raises ``IndexMadeElsewhere``:
        its fans, ledger and first-sight clock mean nothing on this page.
        None checks nothing (a test's index)."""
        self._clock = clock
        self._lock = threading.RLock()
        # Bumped after every write that added a message (douyin_list_messages' wait_ms).
        self.messages_changed = Signal()
        # Roster reads written since the index was opened (the hand-over's freshness).
        self.roster_reads = 0
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=FULL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.executescript(SCHEMA)
        try:
            with self._write() as db:
                if chat_host is not None:
                    self._bind_chat_host(db, chat_host)
                for table, columns in _ADDED_COLUMNS.items():
                    have = {r["name"] for r in db.execute(f"PRAGMA table_info({table})")}
                    for name, kind in columns:
                        if name not in have:
                            db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
                # On screen means at a roster read of this run: the last run's does not count.
                db.execute("UPDATE chats SET on_screen = 0 WHERE on_screen = 1")
        except IndexMadeElsewhere:
            self._conn.close()
            raise
        first_start = self._scalar("SELECT value FROM meta WHERE key = 'first_start_ms'")
        self._first_start_ms = None if first_start is None else int(first_start)
        # Since when this process has been recording every line it sends: an
        # own message from before then cannot be told apart (origin unknown).
        self._opened_ms = self._clock()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @staticmethod
    def _bind_chat_host(db, chat_host: str) -> None:
        made_for = db.execute("SELECT value FROM meta WHERE key = 'chat_host'").fetchone()
        if made_for is not None and made_for["value"] == chat_host:
            return
        if made_for is not None:
            why = f"was made for the chat page on {made_for['value']}, and DOUYIN4U_CHAT_URL is on {chat_host}"
        elif db.execute("SELECT 1 FROM meta").fetchone() is not None:
            # Made before the host was recorded: it cannot say which page it
            # was made for, and its first start is a process start.
            why = "was made before an index recorded its chat page"
        else:
            db.execute("INSERT INTO meta (key, value) VALUES ('chat_host', ?)", (chat_host,))
            return
        raise IndexMadeElsewhere(f"{why}: give this service a data directory of its own")

    # ------------------------------------------------------------ plumbing
    @contextmanager
    def _write(self):
        """One transaction, taken for writing up front, rolled back on any error."""
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    def _scalar(self, sql: str, args: Sequence = ()):
        with self._lock:
            row = self._conn.execute(sql, args).fetchone()
        return None if row is None else row[0]

    def _rows(self, sql: str, args: Sequence = ()) -> List[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, args).fetchall()]

    # -------------------------------------------------------- the ingest side
    def first_start_ms(self) -> Optional[int]:
        """The first-sight clock: the first ready read of the chat page, or None before it."""
        return self._first_start_ms

    def note_ready(self, at_ms: int) -> None:
        """A ready read of the chat page at ``at_ms``: the first one starts the
        first-sight clock, stored once and never moved (douyin_list_messages,
        first sight)."""
        if self._first_start_ms is not None:
            return
        with self._write() as db:
            db.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('first_start_ms', ?)", (str(int(at_ms)),))
            self._first_start_ms = int(db.execute("SELECT value FROM meta WHERE key = 'first_start_ms'").fetchone()[0])

    def repair_times(self) -> RepairTimes:
        """The repair budgets the last run left (``RepairTimes()`` for an index that has none)."""
        raw = self._scalar("SELECT value FROM meta WHERE key = 'repair_times'")
        if raw is None:
            return RepairTimes()
        kept = json.loads(raw)
        return RepairTimes(last_reload_ms=kept["last_reload_ms"], restart_ms=tuple(kept["restart_ms"]))

    def set_repair_times(self, times: RepairTimes) -> None:
        """Keep ``times`` in ``meta``, replacing what was kept: one value, so the two halves never disagree."""
        kept = json.dumps({"last_reload_ms": times.last_reload_ms, "restart_ms": list(times.restart_ms)})
        with self._write() as db:
            db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('repair_times', ?)", (kept,))

    def positions(self) -> Dict[str, int]:
        return {r["conversation_id"]: r["position"]
                for r in self._rows("SELECT conversation_id, position FROM positions")}

    def on_messages(self, conversation_id: str, messages: Sequence[PageMessage], position: int) -> List[dict]:
        """Store ``messages`` and set the conversation's position, in one write.

        A message already stored (same conversation, same Douyin id) is
        skipped, so a redelivery after a failed write changes nothing -- except
        ``self_only`` turning true, the one delivery signal there is, which is
        recorded in place: no new seq, so a forward cursor does not show it
        again; a backward read does. It never turns false again. A message
        not held that is at or below the position is not inserted: it is
        history, or sat in a gap that was given up, and that is "not delivered
        later" (douyin-mcp.md, a gap) -- which is all a ``self_only`` flip of
        one is, offered again by the page side. Returns the rows inserted.
        Raises, with nothing written, when any part fails.
        """
        at = self._clock()
        inserted = []
        with self._write() as db:
            self._ensure_chat(db, conversation_id, at)
            kept = db.execute("SELECT position FROM positions WHERE conversation_id = ?",
                              (conversation_id,)).fetchone()
            behind = kept["position"] if kept else None
            for msg in messages:
                if db.execute("SELECT 1 FROM messages WHERE conversation_id = ? AND server_id = ?",
                              (conversation_id, msg.server_id)).fetchone():
                    if msg.self_only:
                        db.execute("UPDATE messages SET self_only = 1 WHERE conversation_id = ? AND server_id = ?",
                                   (conversation_id, msg.server_id))
                    continue
                if behind is not None and msg.seq <= behind:
                    continue
                inserted.append(self._insert_message(db, conversation_id, msg, at))
            db.execute(
                "INSERT INTO positions (conversation_id, position, updated_ms) VALUES (?, ?, ?) "
                "ON CONFLICT (conversation_id) DO UPDATE SET position = excluded.position, "
                "updated_ms = excluded.updated_ms",
                (conversation_id, int(position), at),
            )
        if inserted:
            self.messages_changed.bump()
        return inserted

    def on_roster(self, rows: Sequence[RosterRow]) -> None:
        """Upsert every row of one roster read; only these are on screen now."""
        at = self._clock()
        with self._write() as db:
            db.execute("UPDATE chats SET on_screen = 0 WHERE on_screen = 1")
            for row in rows:
                db.execute(
                    "INSERT INTO chats (conversation_id, display_name, stranger, on_screen, "
                    "last_message_at_ms, last_seq, first_seen_ms, updated_ms) VALUES (?, ?, ?, 1, ?, ?, ?, ?) "
                    "ON CONFLICT (conversation_id) DO UPDATE SET display_name = excluded.display_name, "
                    "stranger = excluded.stranger, on_screen = 1, updated_ms = excluded.updated_ms, "
                    "last_seq = COALESCE(excluded.last_seq, chats.last_seq), "
                    "last_message_at_ms = CASE WHEN excluded.last_message_at_ms IS NULL "
                    "THEN chats.last_message_at_ms ELSE MAX(COALESCE(chats.last_message_at_ms, 0), "
                    "excluded.last_message_at_ms) END",
                    (row.conversation_id, row.nickname or "", int(bool(row.stranger)),
                     row.last_message_at_ms, row.last_seq, at, at),
                )
        self.roster_reads += 1

    def unread(self, conversation_id: str) -> bool:
        """Does the conversation's roster row show messages past its position,
        a fan with no position counting so (douyin_send_text, the unread
        check)? A row whose newest message had no number shows nothing."""
        rows = self._rows("SELECT c.last_seq, p.position FROM chats c LEFT JOIN positions p "
                          "ON p.conversation_id = c.conversation_id WHERE c.conversation_id = ?", (conversation_id,))
        if not rows or rows[0]["last_seq"] is None:
            return False
        return rows[0]["position"] is None or rows[0]["last_seq"] > rows[0]["position"]

    def answered_since(self, conversation_id: str, since_ms: int) -> bool:
        """Was an outbound message of the conversation that the service did
        not send (origin other_device or unknown) indexed at or after ``since_ms``?"""
        return self._scalar("SELECT 1 FROM messages WHERE conversation_id = ? AND direction = 'outbound' "
                            "AND origin <> 'api' AND observed_at_ms >= ? LIMIT 1",
                            (conversation_id, since_ms)) is not None

    def _ensure_chat(self, db, conversation_id: str, at: int) -> None:
        # A message can arrive for a fan the roster has not been recorded for
        # yet; the row exists so the conversation is never "not found".
        db.execute("INSERT OR IGNORE INTO chats (conversation_id, display_name, first_seen_ms, updated_ms) "
                   "VALUES (?, '', ?, ?)", (conversation_id, at, at))

    def _insert_message(self, db, conversation_id: str, msg: PageMessage, at: int) -> dict:
        message_id = new_id("msg", at)
        media_id = None
        if msg.image is not None:
            media_id = new_id("med", at)
            ref = {"skey": msg.image.skey, "urls": dict(msg.image.urls), "data_size": msg.image.data_size}
            db.execute("INSERT INTO media (media_id, origin, message_id, conversation_id, ref, created_ms) "
                       "VALUES (?, 'message', ?, ?, ?, ?)",
                       (media_id, message_id, conversation_id, json.dumps(ref), at))
        origin, job_id = (self._claim_origin(db, conversation_id, msg, message_id, at)
                          if msg.is_self else (None, None))
        cursor = db.execute(
            "INSERT INTO messages (message_id, conversation_id, server_id, source_seq, direction, type, "
            "raw_type, text, sent_at_ms, observed_at_ms, origin, self_only, media_id, job_id, gap_before, "
            "seen_at_ms, indexed_at_ms) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (message_id, conversation_id, msg.server_id, msg.seq,
             "outbound" if msg.is_self else "inbound", msg.type, msg.raw_type, msg.text,
             msg.created_at_ms, at, origin, int(bool(msg.self_only)), media_id, job_id, msg.gap_before,
             msg.seen_at_ms, at),
        )
        if msg.created_at_ms is not None:
            db.execute("UPDATE chats SET last_message_at_ms = MAX(COALESCE(last_message_at_ms, 0), ?) "
                       "WHERE conversation_id = ?", (msg.created_at_ms, conversation_id))
        return dict(db.execute(f"SELECT {_MESSAGE_COLUMNS} FROM messages WHERE seq = ?",
                               (cursor.lastrowid,)).fetchone())

    def _claim_origin(self, db, conversation_id: str, msg: PageMessage, message_id: str, at: int):
        """``(origin, job_id)`` of one of the account's own messages.

        ``api``: the ledger holds the line the service put on the page -- by
        server id when the send saw it, else the oldest unmatched line of the
        conversation with the same normalized text written within
        ``_LEDGER_SKEW_MS`` of the message's time (an image: up to
        ``_LEDGER_IMAGE_LATE_MS`` before it); a text that reduces to nothing
        (emoji only) matches nothing. ``other_device``: no line
        matches and the message was made while this process was recording
        every line it sent. ``unknown``: the service cannot tell (no time, or
        from before this process began).
        """
        line = None
        if msg.server_id:
            line = db.execute("SELECT id, job_id FROM sent_lines WHERE conversation_id = ? AND server_id = ? "
                              "AND matched_message_id IS NULL ORDER BY id LIMIT 1",
                              (conversation_id, msg.server_id)).fetchone()
        when = msg.created_at_ms if msg.created_at_ms is not None else at
        text = "[image]" if msg.type == "image" else alnum_only(msg.text or "")
        if line is None and text:
            late = _LEDGER_IMAGE_LATE_MS if msg.type == "image" else _LEDGER_SKEW_MS
            line = db.execute("SELECT id, job_id FROM sent_lines WHERE conversation_id = ? AND norm_text = ? "
                              "AND matched_message_id IS NULL AND at_ms BETWEEN ? AND ? ORDER BY id LIMIT 1",
                              (conversation_id, text, when - late, when + _LEDGER_SKEW_MS)).fetchone()
        if line is not None:
            db.execute("UPDATE sent_lines SET matched_message_id = ?, server_id = COALESCE(server_id, ?) "
                       "WHERE id = ?", (message_id, msg.server_id, line["id"]))
            return "api", line["job_id"]
        if msg.created_at_ms is not None and msg.created_at_ms >= self._opened_ms:
            return "other_device", None
        return "unknown", None

    # ------------------------------------------------------------------ jobs
    def _job_row(self, row) -> Optional[dict]:
        if row is None:
            return None
        job = dict(row)
        for key in _JOB_JSON:
            job[key] = json.loads(job[key]) if job[key] else None
        return job

    def _encode_job(self, fields: Mapping) -> dict:
        return {k: (json.dumps(v, ensure_ascii=False) if k in _JOB_JSON and v is not None else v)
                for k, v in fields.items()}

    def _event(self, db, job_id: str, at: int, from_state, to_state: str, step=None, detail=None) -> None:
        db.execute("INSERT INTO job_events (job_id, at_ms, from_state, to_state, step, detail) "
                   "VALUES (?, ?, ?, ?, ?, ?)",
                   (job_id, at, from_state, to_state, step, json.dumps(detail or {}, ensure_ascii=False)))

    def create_job(self, fields: Mapping, *, retry_of: Optional[str] = None) -> dict:
        """Insert a ``queued`` job and its first event; mark ``retry_of`` as retried by it."""
        row = self._encode_job(fields)
        with self._write() as db:
            names = ", ".join(row)
            db.execute(f"INSERT INTO jobs ({names}) VALUES ({', '.join('?' for _ in row)})", tuple(row.values()))
            self._event(db, row["job_id"], row["created_ms"], None, row["state"])
            if retry_of:
                db.execute("UPDATE jobs SET retried_by = ?, updated_ms = ? WHERE job_id = ?",
                           (row["job_id"], row["created_ms"], retry_of))
        return self.job(row["job_id"])

    def job(self, job_id: str) -> Optional[dict]:
        with self._lock:
            return self._job_row(self._conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone())

    def job_by_request(self, request_id: str) -> Optional[dict]:
        with self._lock:
            return self._job_row(self._conn.execute("SELECT * FROM jobs WHERE request_id = ?",
                                                    (request_id,)).fetchone())

    def jobs_in(self, states: Sequence[str], *, limit: int = 1000, newest_first: bool = False) -> List[dict]:
        order = "DESC" if newest_first else "ASC"
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM jobs WHERE state IN ({', '.join('?' for _ in states)}) "
                f"ORDER BY rowid {order} LIMIT ?", (*states, limit)).fetchall()  # insertion order
        return [self._job_row(r) for r in rows]

    def recent_jobs(self, limit: int) -> List[dict]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM jobs ORDER BY updated_ms DESC LIMIT ?", (limit,)).fetchall()
        return [self._job_row(r) for r in rows]

    def job_events(self, job_id: str) -> List[dict]:
        rows = self._rows("SELECT seq, at_ms, from_state, to_state, step, detail FROM job_events "
                          "WHERE job_id = ? ORDER BY seq", (job_id,))
        for r in rows:
            r["detail"] = json.loads(r["detail"]) if r["detail"] else {}
        return rows

    def transition(self, job_id: str, from_states: Sequence[str], to_state: Optional[str], fields: Mapping,
                   *, step: Optional[str] = None, detail: Optional[dict] = None) -> Optional[dict]:
        """Compare-and-set: change the job only while it is in ``from_states``.

        ``to_state`` None keeps the state (a step or a field change). A state
        or step change writes one job_events row. Returns the updated job, or
        None when the job was not in ``from_states`` (someone else moved it).
        """
        at = self._clock()
        row = self._encode_job(dict(fields, updated_ms=at, **({"state": to_state} if to_state else {}),
                                    **({"step": step} if step else {})))
        sets = ", ".join(f"{k} = ?" for k in row)
        with self._write() as db:
            current = db.execute("SELECT state FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            if current is None or current["state"] not in from_states:
                return None
            db.execute(f"UPDATE jobs SET {sets} WHERE job_id = ?", (*row.values(), job_id))
            if to_state and to_state != current["state"] or step:
                self._event(db, job_id, at, current["state"], to_state or current["state"], step, detail)
        return self.job(job_id)

    def unknown_jobs_like(self, conversation_id: str, content_sha256: str) -> List[dict]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM jobs WHERE state = 'unknown' AND conversation_id = ? "
                                      "AND content_sha256 = ?", (conversation_id, content_sha256)).fetchall()
        return [self._job_row(r) for r in rows]

    def retry_successor(self, job_id: str) -> Optional[dict]:
        """A live job naming ``job_id`` in retry_of: not cancelled, not expired."""
        with self._lock:
            rows = self._conn.execute("SELECT * FROM jobs WHERE retry_of = ?", (job_id,)).fetchall()
        for job in (self._job_row(r) for r in rows):
            if job["state"] == "cancelled" or (job["error"] or {}).get("code") == "JOB_EXPIRED":
                continue
            return job
        return None

    # ---------------------------------------------------------- the ledger
    def add_sent_line(self, *, job_id: Optional[str], conversation_id: str, line_index: int, norm_text: str,
                      server_id: Optional[str] = None, confirmed: bool = False) -> None:
        at = self._clock()
        with self._write() as db:
            if job_id and db.execute("SELECT 1 FROM sent_lines WHERE job_id = ? AND line_index = ?",
                                     (job_id, line_index)).fetchone():
                db.execute("UPDATE sent_lines SET server_id = COALESCE(server_id, ?), "
                           "confirmed = MAX(confirmed, ?) WHERE job_id = ? AND line_index = ?",
                           (server_id, int(confirmed), job_id, line_index))
                return
            db.execute("INSERT INTO sent_lines (job_id, conversation_id, line_index, norm_text, server_id, at_ms, "
                       "confirmed) VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (job_id, conversation_id, line_index, norm_text, server_id, at, int(confirmed)))

    def drop_sent_line(self, job_id: str, line_index: int) -> None:
        """Remove a line the outcome says never went out (unless a message already claimed it)."""
        with self._write() as db:
            db.execute("DELETE FROM sent_lines WHERE job_id = ? AND line_index = ? AND matched_message_id IS NULL",
                       (job_id, line_index))

    def sent_lines_of(self, job_id: str) -> List[dict]:
        return self._rows("SELECT * FROM sent_lines WHERE job_id = ? ORDER BY line_index", (job_id,))

    def sent_times_since(self, since_ms: int, exclude_jobs: Sequence[str]) -> List[int]:
        """When each ledger line of the window was sent, oldest first, minus the named jobs' lines."""
        rows = self._rows("SELECT job_id, at_ms FROM sent_lines WHERE at_ms > ? ORDER BY at_ms", (since_ms,))
        skip = set(exclude_jobs)
        return [r["at_ms"] for r in rows if r["job_id"] not in skip]

    def message(self, message_id: str) -> Optional[dict]:
        rows = self._rows(f"{_MESSAGE_SELECT} WHERE m.message_id = ?", (message_id,))
        return rows[0] if rows else None

    # ----------------------------------------------------------------- reads
    def messages_after(self, seq: int, *, limit: int) -> List[dict]:
        return self._rows(f"SELECT {_MESSAGE_COLUMNS} FROM messages WHERE seq > ? ORDER BY seq LIMIT ?",
                          (seq, limit))

    def max_seq(self) -> int:
        return self._scalar("SELECT COALESCE(MAX(seq), 0) FROM messages")

    def last_ingested_ms(self) -> Optional[int]:
        return self._scalar("SELECT MAX(observed_at_ms) FROM messages")

    def scan_messages(self, *, forward: bool, position: int, limit: int, conversation_id: str = None,
                      types: Sequence[str] = (), since_ms: int = None, until_ms: int = None):
        """One page of the cursor scan: ``(rows, top)``.

        Forward reads ``seq > position`` ascending, backward ``seq <= position``
        descending, ``limit + 1`` rows so the caller can tell ``has_more``.
        ``top`` is the highest seq when the page was read, taken under the
        same lock, so a forward cursor can move past everything scanned.
        """
        where, args = ["m.seq > ?" if forward else "m.seq <= ?"], [position]
        if conversation_id is not None:
            where.append("m.conversation_id = ?")
            args.append(conversation_id)
        if types:
            where.append(f"m.type IN ({', '.join('?' for _ in types)})")
            args.extend(types)
        if since_ms is not None:
            where.append("m.observed_at_ms >= ?")
            args.append(since_ms)
        if until_ms is not None:
            where.append("m.observed_at_ms < ?")
            args.append(until_ms)
        order = "ASC" if forward else "DESC"
        sql = f"{_MESSAGE_SELECT} WHERE {' AND '.join(where)} ORDER BY m.seq {order} LIMIT ?"
        with self._lock:
            top = self.max_seq()
            rows = self._rows(sql, args + [limit + 1])
        return rows, top

    def record_page_event(self, at_ms: int, state: str, detail: Optional[str]) -> None:
        with self._write() as db:
            db.execute("INSERT INTO page_events (at_ms, state, detail) VALUES (?, ?, ?)", (at_ms, state, detail))

    def page_history(self, limit: int) -> List[dict]:
        """The last ``limit`` page-state transitions, oldest first."""
        rows = self._rows("SELECT at_ms, state, detail FROM page_events ORDER BY seq DESC LIMIT ?", (limit,))
        return rows[::-1]

    def job_counts(self) -> Dict[str, int]:
        return {r["state"]: r["n"] for r in self._rows("SELECT state, COUNT(*) AS n FROM jobs GROUP BY state")}

    def chat(self, conversation_id: str) -> Optional[dict]:
        rows = self._rows("SELECT * FROM chats WHERE conversation_id = ?", (conversation_id,))
        return rows[0] if rows else None

    def chats(self) -> List[dict]:
        return self._rows("SELECT * FROM chats")

    def add_upload(self, *, media_id: str, path: str, filename: str, mime_type: str, size_bytes: int,
                   sha256: str, expires_at_ms: int) -> None:
        with self._write() as db:
            db.execute("INSERT INTO media (media_id, origin, path, filename, mime_type, size_bytes, sha256, "
                       "created_ms, expires_at_ms) VALUES (?, 'upload', ?, ?, ?, ?, ?, ?, ?)",
                       (media_id, path, filename, mime_type, size_bytes, sha256, self._clock(), expires_at_ms))

    def reclaimable_upload_paths(self, now_ms: int) -> List[str]:
        """Files of uploads that are past their expiry and wanted by nothing: no upload of the same picture (they
        share one file, in a directory named by its hash) still in its time, and no queued or running job naming
        one. The rows stay, so an expired upload is still ``MEDIA_EXPIRED`` and not an unknown id."""
        wanted = ("SELECT media_id FROM jobs WHERE media_id IS NOT NULL AND state IN ('queued', 'running')")
        return [r["path"] for r in self._rows(
            "SELECT DISTINCT path FROM media WHERE origin = 'upload' AND expires_at_ms <= ? AND path NOT IN "
            "(SELECT path FROM media WHERE origin = 'upload' AND "
            f"(expires_at_ms > ? OR media_id IN ({wanted})))", (now_ms, now_ms))]

    def media(self, media_id: str) -> Optional[dict]:
        rows = self._rows("SELECT * FROM media WHERE media_id = ?", (media_id,))
        if not rows:
            return None
        row = rows[0]
        row["ref"] = json.loads(row["ref"]) if row["ref"] else None
        return row
