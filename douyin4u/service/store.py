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
from douyin4u.service.notify import Signal
from douyin4u.service.port import PageMessage, RosterRow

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
    deadline_ms      INTEGER NOT NULL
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
    "sent_at_ms, observed_at_ms, origin, self_only, media_id, job_id"
)
# A message as it is returned: its row plus the fan's name at read time.
_MESSAGE_SELECT = (
    "SELECT m.seq, m.message_id, m.conversation_id, m.server_id, m.source_seq, m.direction, m.type, "
    "m.raw_type, m.text, m.sent_at_ms, m.observed_at_ms, m.origin, m.self_only, m.media_id, m.job_id, "
    "c.display_name AS chat_name FROM messages m LEFT JOIN chats c ON c.conversation_id = m.conversation_id"
)


class Store:
    """The index. Safe from any thread; see the module docstring."""

    def __init__(self, path: str, *, clock: Callable[[], int] = now_ms):
        self._clock = clock
        self._lock = threading.RLock()
        # Bumped after every write that added a message (douyin_list_messages' wait_ms).
        self.messages_changed = Signal()
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=FULL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.executescript(SCHEMA)
        with self._write() as db:
            db.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('first_start_ms', ?)",
                       (str(self._clock()),))
        self._first_start_ms = int(self._scalar("SELECT value FROM meta WHERE key = 'first_start_ms'"))

    def close(self) -> None:
        with self._lock:
            self._conn.close()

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
    def first_start_ms(self) -> int:
        return self._first_start_ms

    def positions(self) -> Dict[str, int]:
        return {r["conversation_id"]: r["position"]
                for r in self._rows("SELECT conversation_id, position FROM positions")}

    def on_messages(self, conversation_id: str, messages: Sequence[PageMessage], position: int) -> List[dict]:
        """Store ``messages`` and set the conversation's position, in one write.

        A message already stored (same conversation, same Douyin id) is
        skipped, so a redelivery after a failed write changes nothing. Returns
        the rows inserted. Raises, with nothing written, when any part fails.
        """
        at = self._clock()
        inserted = []
        with self._write() as db:
            self._ensure_chat(db, conversation_id, at)
            for msg in messages:
                if db.execute("SELECT 1 FROM messages WHERE conversation_id = ? AND server_id = ?",
                              (conversation_id, msg.server_id)).fetchone():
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
                    "last_message_at_ms, first_seen_ms, updated_ms) VALUES (?, ?, ?, 1, ?, ?, ?) "
                    "ON CONFLICT (conversation_id) DO UPDATE SET display_name = excluded.display_name, "
                    "stranger = excluded.stranger, on_screen = 1, updated_ms = excluded.updated_ms, "
                    "last_message_at_ms = CASE WHEN excluded.last_message_at_ms IS NULL "
                    "THEN chats.last_message_at_ms ELSE MAX(COALESCE(chats.last_message_at_ms, 0), "
                    "excluded.last_message_at_ms) END",
                    (row.conversation_id, row.nickname or "", int(bool(row.stranger)),
                     row.last_message_at_ms, at, at),
                )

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
        cursor = db.execute(
            "INSERT INTO messages (message_id, conversation_id, server_id, source_seq, direction, type, "
            "raw_type, text, sent_at_ms, observed_at_ms, self_only, media_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (message_id, conversation_id, msg.server_id, msg.seq,
             "outbound" if msg.is_self else "inbound", msg.type, msg.raw_type, msg.text,
             msg.created_at_ms, at, int(bool(msg.self_only)), media_id),
        )
        if msg.created_at_ms is not None:
            db.execute("UPDATE chats SET last_message_at_ms = MAX(COALESCE(last_message_at_ms, 0), ?) "
                       "WHERE conversation_id = ?", (msg.created_at_ms, conversation_id))
        return dict(db.execute(f"SELECT {_MESSAGE_COLUMNS} FROM messages WHERE seq = ?",
                               (cursor.lastrowid,)).fetchone())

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

    def media(self, media_id: str) -> Optional[dict]:
        rows = self._rows("SELECT * FROM media WHERE media_id = ?", (media_id,))
        if not rows:
            return None
        row = rows[0]
        row["ref"] = json.loads(row["ref"]) if row["ref"] else None
        return row
