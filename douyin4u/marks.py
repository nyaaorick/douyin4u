# encoding:utf-8

"""Where read messages go when the host names no sink: ``get_msg``'s queue,
and each fan's position -- the last message handed out -- kept across a
restart.

``QueueSink`` is that default sink (see ``ingest.Sink`` for what a sink
promises). Its positions are ``InboundMarks``, a JSON file the host names
(``Douyin(marks_path=...)``); without a path they live in memory only, which
is what every test (and a client that has not started) uses -- nothing then
ever touches the operator's real file. Fails closed toward not replaying: an
unreadable file means "no marks", and the next read of each fan starts from
first sight (ingest.py), a silent gap, never a replay.
"""

import json
import logging
import os
import tempfile
from typing import List, Optional, Sequence

from douyin4u.ingest import PanelMessage, parse_seq

logger = logging.getLogger(__name__)

_MARKS_VERSION = 1


class InboundMarks:
    """Per-fan progress: the last message handled, and the last roster preview.

    Owned by the channel's loop thread, like everything else that touches the
    page, so it takes no lock. ``path=None`` keeps it in memory only, which
    is what every test (and a channel that has not started) uses -- nothing
    then ever touches the operator's real file.

    The preview rides along so a restart does not have to open every fan to
    find out whether anything changed while it was down; only a fan whose
    roster preview differs from the saved one is opened.
    """

    def __init__(self, path: str = None):
        self.path = path
        self._fans = {}
        if path:
            self._load()

    # -------------------------------------------------------------- reads
    def seq(self, sec_uid: str) -> Optional[int]:
        entry = self._fans.get(sec_uid)
        return entry["seq"] if entry else None

    def preview(self, sec_uid: str):
        entry = self._fans.get(sec_uid)
        return entry.get("preview") if entry else None

    def activity(self, sec_uid: str):
        """The conversation's newest-message time, in epoch ms, as of the last
        successful drain. None for a fan never drained, or for a marks file
        written before this was recorded."""
        entry = self._fans.get(sec_uid)
        return entry.get("activity") if entry else None

    # ------------------------------------------------------------- writes
    def advance(self, sec_uid: str, message: PanelMessage) -> None:
        """Move the mark to *message*, never backwards."""
        self.advance_to(sec_uid, message.seq, message.server_id)

    def advance_to(self, sec_uid: str, seq: int, server_id: str = "") -> None:
        """Move the mark to *seq*, never backwards. ``server_id`` is the
        message at *seq*, when known: what ``rebase_if_renumbered`` follows.

        Raises when a file was named and could not be written, and then the
        mark has not moved, not even in memory: a mark that ran ahead of the
        file is what made a restart replay messages already handed out.
        """
        current = self.seq(sec_uid)
        if current is not None and seq <= current:
            return
        entry = dict(self._fans.get(sec_uid) or {})
        entry.update(seq=seq, server_id=server_id)
        fans = {**self._fans, sec_uid: entry}
        self._write(fans)
        self._fans = fans

    def rebase_if_renumbered(self, sec_uid: str, messages: List[PanelMessage]) -> bool:
        """Follow the mark's own message if the page now shows it at another seq.

        Never observed -- the sequence is server-assigned -- but if it ever
        happened, comparing against a stale number would silently swallow or
        replay everything between the two. Returns True when the mark moved.
        """
        entry = self._fans.get(sec_uid)
        if not entry or not entry.get("server_id"):
            return False
        anchor = next((m for m in messages if m.server_id == entry["server_id"]), None)
        if anchor is None or anchor.seq == entry["seq"]:
            return False
        logger.warning(
            f"[DouyinInbound] {sec_uid}: the marked message moved from seq {entry['seq']} "
            f"to {anchor.seq}; following it"
        )
        self._fans = {**self._fans, sec_uid: {**entry, "seq": anchor.seq}}
        self._save()
        return True

    def set_preview(self, sec_uid: str, preview, activity=None) -> None:
        """Record where this conversation stood at the last successful drain.

        ``activity`` is its newest message's time in epoch ms, which is what
        ``InboundScanMixin._changed`` compares on; the preview rides along as
        the fallback for a page that stops reporting a timestamp.
        """
        preview = [str(preview[0] or ""), bool(preview[1])]
        entry = self._fans.get(sec_uid)
        if (entry is not None and entry.get("preview") == tuple(preview)
                and entry.get("activity") == activity):
            return
        if entry is None:
            # A preview alone, before any message has been handled, still
            # has to be remembered -- without a mark, seq() stays None and
            # the next open baselines as usual.
            entry = {"seq": None, "server_id": ""}
        updated = {**entry, "preview": tuple(preview)}
        if activity is not None:
            updated["activity"] = activity
        self._fans = {**self._fans, sec_uid: updated}
        self._save()

    # -------------------------------------------------------- persistence
    def _load(self) -> None:
        if not os.path.exists(self.path):
            return
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            logger.error(f"[DouyinInbound] unreadable marks file, every fan will be re-baselined: {e}")
            return
        raw = data.get("fans") if isinstance(data, dict) else None
        if not isinstance(raw, dict):
            logger.error("[DouyinInbound] marks file has no fans map, every fan will be re-baselined")
            return
        fans = {}
        for sec_uid, entry in raw.items():
            if not isinstance(sec_uid, str) or not isinstance(entry, dict):
                continue
            seq = parse_seq(entry.get("seq")) if entry.get("seq") is not None else None
            if entry.get("seq") is not None and seq is None:
                continue
            preview = entry.get("preview")
            activity = entry.get("activity")
            fans[sec_uid] = {
                "seq": seq,
                "server_id": str(entry.get("server_id") or ""),
                **({"preview": (str(preview[0]), bool(preview[1]))}
                   if isinstance(preview, list) and len(preview) == 2 else {}),
                # Absent in a file written before timestamps were recorded;
                # the fan is simply compared on its preview until the next
                # drain writes one.
                **({"activity": activity} if isinstance(activity, int) else {}),
            }
        self._fans = fans
        logger.info(f"[DouyinInbound] loaded marks for {len(fans)} fans")

    def _save(self) -> None:
        """Best effort, for what only steers reading (a preview, a rebase):
        a failure is logged. A position goes through ``_write`` itself."""
        try:
            self._write(self._fans)
        except Exception as e:
            logger.error(f"[DouyinInbound] failed to save marks: {e}")

    def _write(self, fans: dict) -> None:
        """Write *fans* to the file, atomically and synced, or raise. A torn
        file would read as "no marks", which is safe, but still a silent gap
        for every fan."""
        if not self.path:
            return
        directory = os.path.dirname(self.path) or "."
        tmp_path = None
        try:
            os.makedirs(directory, exist_ok=True)
            payload = {
                "version": _MARKS_VERSION,
                "fans": {
                    sec_uid: {**entry, **({"preview": list(entry["preview"])} if "preview" in entry else {})}
                    for sec_uid, entry in fans.items()
                },
            }
            fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=".inbound_marks-", suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, self.path)
            tmp_path = None
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass


class QueueSink:
    """The sink a client uses when its host names none: each message goes on
    ``get_msg``'s queue, then the fan's position moves in ``InboundMarks``.

    Queue first, position second, so a position never runs ahead of what was
    handed out. A position that could not be saved raises and stays where it
    was, so the same messages come back on the next read; what was queued
    already is not queued again (by sequence, which only grows per fan).
    Only the default positions can follow a message the page renumbered
    (``rebase_if_renumbered``); a host's are plain numbers.
    """

    def __init__(self, marks: InboundMarks, handed_out):
        self.marks = marks
        self._queue = handed_out
        # sec_uid -> the highest sequence put on the queue.
        self._queued = {}

    def position(self, sec_uid: str) -> Optional[int]:
        return self.marks.seq(sec_uid)

    def on_roster(self, contacts: Sequence[dict]) -> None:
        """Nothing to keep: the client's own ``get_contacts`` has the roster."""

    def on_messages(self, sec_uid: str, messages: Sequence, position: int) -> None:
        queued = self._queued.get(sec_uid)
        for message in messages:
            if queued is None or message.seq > queued:
                self._queue.put(message)
                queued = message.seq
        if queued is not None:
            self._queued[sec_uid] = queued
        anchor = messages[-1].id if messages and messages[-1].seq == position else ""
        self.marks.advance_to(sec_uid, position, anchor)

    def rebase_if_renumbered(self, sec_uid: str, messages: List[PanelMessage]) -> bool:
        return self.marks.rebase_if_renumbered(sec_uid, messages)
