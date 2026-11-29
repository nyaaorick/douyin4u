# encoding:utf-8

"""The client's inbound side: find what is new on the page and hand it out.

A mixin rather than free functions because every step reads the live page
through the client's own thread-bound ``self._chat`` (see client.py's module
docstring on threading). It relies on attributes ``Douyin.__init__`` sets --
``_chat``, ``_sink``, ``_first_start_ms``, ``_active_hours``,
``_reopen_after``, ``_ids_unreadable_warned``, ``_failed_bubbles``, ``_gap_reads``, ``_own_flags``,
``_seen_at``, ``_last_roster``, ``_behind_since``, ``_voice_due``, ``_voice_waits``, ``_send_target`` -- and on the client's
``_open_conversation``, ``_one_to_one_rows`` and ``_guard``.

What counts as *new* is decided in ingest.py, by message id; this module is
the order of operations around it:

1. The conversation already open is drained every tick, and read again
   between ticks the moment it moves alongside every other conversation the
   roster alone can index (``catch_up_inbound``), with no clicks.
2. Every other conversation is read from the roster first (Q4): a newest
   message one past the fan's position is indexed from the roster with
   nothing opened (``ingest.roster_step``). At most one conversation is
   opened per tick, and only for what the roster cannot show -- a burst, a
   voice note. The one cursor is the fan's position, kept across a restart,
   so a restart does not re-open every fan -- each re-open used to be one
   more chance to replay history.
3. The messages past the fan's position become ``DyMsg``s, handed to the
   sink in one call that also moves the position (``ingest.Sink``). Both
   directions: the account's own messages are handed out too, flagged
   ``is_self``, because only the host knows which of them it sent and which
   a person typed on the real page or app.
   A panel that starts more than one past the position (a burst longer than
   its window) is a gap: two complete reads of it are waited out, then what it
   shows is handed out and the first message carries ``gap_before``
   (``_gap_waited_out``).
   An own message handed out that a later read shows flagged ``self_only``
   (Douyin kept it to its sender) is handed out once more with the flag, in a
   call that leaves the position where it is (``_offer_flips``): the open
   conversation's panel, or the roster's newest message of any other.
4. A fan's voice note is held until its transcript is on the page: a read
   a human delay after the one that first showed it right-clicks the note
   and clicks 转文字 in its menu, and a later read hands it out with the text
   (``_hold_for_voice_text``). The clicks per note are a person's action, not
   a read, but they need no conversation opened -- the note is already on
   screen. Never during a send: the note waits for it to end. The account's
   own notes are never clicked; they go out at once, without text.
5. While a send types into the open conversation, that conversation is read
   in the send's waits and nothing is touched (loop._send_pause).

What happens to a message after that -- who may be answered, whether it was
already stored, whether it is too old to answer -- is the host's business.
"""

import dataclasses
import logging
import time

from douyin4u.dymsg import TYPE_VOICE, DyMsg
from douyin4u.humanize import in_daily_window, sample_menu_pause_ms, sample_voice_delay_ms
from douyin4u.ingest import (
    STEP_BASELINE,
    STEP_DELIVER,
    STEP_OPEN,
    STEP_QUIET,
    first_sight_position,
    is_history,
    messages_after,
    newest_at_ms,
    newest_message,
    newest_seq,
    panel_is_behind,
    read_panel_messages,
    roster_step,
)

logger = logging.getLogger(__name__)

# After a click that failed to open a fan's conversation, or a read of it
# that did not get up to date, how long before it may be clicked open again:
# a backoff, so neither turns into a click every tick -- a bot pattern of its
# own. A good read leaves none: the position already says what was read, and
# a fan who wrote again was made to wait out the rest of a minute (F07).
_REOPEN_COOLDOWN_SECONDS = 60.0

# How long the open conversation may sit scrolled up, away from its newest
# message, before the client scrolls it back itself (see
# _scroll_back_if_left_too_long). Long enough for a person to glance back
# through history in the attached browser; short enough that a fan waits no
# longer than a slow human reply.
_SCROLL_BACK_AFTER_SECONDS = 20.0

# First sight of a fan: read, wait this long, read again, and decide where the
# fan starts only if both reads agree on the newest message. A list still
# rendering must not set where a fan's history "begins".
_BASELINE_RECHECK_MS = 800

# How long a fan's voice note is held for its transcript after the right click
# that asks for it. Live it took about a second (2026-10-07); past this the
# note is handed out without text rather than holding up every message
# behind it. The human delay before that click (humanize.sample_voice_delay_ms,
# 0.9-4 s) comes first.
_VOICE_TEXT_WAIT_SECONDS = 10.0

# How many complete reads of an open conversation that show a gap before what
# the panel has are waited out (usually the panel has not loaded yet), before
# what it shows is delivered and the gap given up (``_gap_waited_out``).
_GAP_READS_WAITED = 2

# How many of the account's own messages are remembered with the self_only
# flag the sink last had for them, the oldest dropped first: a flip comes
# within minutes of the send, and only a message the page still shows can be
# seen flipping.
_OWN_FLAGS_MAX = 1000
# How many messages' first-seen timestamps (``server_id -> epoch ms``) are
# kept, the oldest dropped first: enough to cover every message held for a
# voice transcript, a gap wait, or an unopened conversation on the roster.
_SEEN_AT_MAX = 4000


def _active_row(roster: list):
    return next(
        (r for r in roster if r.get("is_active") and r.get("sec_uid") and not r.get("is_group")),
        None,
    )


class InboundScanMixin:
    # ------------------------------------------------------------------ scan
    def _scan_inbound(self):
        read = self._chat.read_roster()
        # A failed read was logged where it failed; an empty list is a page
        # with no conversations. Either way there is nothing to scan.
        if not read.ok or not read.value.rows:
            return
        roster = read.value.rows

        # Every roster read the scan already makes is also handed to the sink,
        # so a host can build a fan catalog without asking the page for
        # anything extra -- there is nothing behind it to ask. A sink that
        # cannot take it stops the scan: what is read next would have nowhere
        # to go either.
        contacts = self._one_to_one_rows(roster)
        if not self._report_roster(contacts, always=True):
            return

        self._note_roster_seen(roster)
        active = _active_row(roster)
        if active is not None:
            self._drain_open_panel(active["sec_uid"], roster)
        if not self._read_from_roster(roster, skip_sec_uid=active["sec_uid"] if active else None):
            return

        # At most one other conversation opened per tick, and only inside
        # the creator's active hours -- a real click, kept rare and kept to
        # a person's day: opening a conversation within seconds at any hour
        # is a tell (Q4).
        if active is not None and self._waiting_for_voice_text(active["sec_uid"]):
            # Opening another conversation would take the note off screen
            # before its transcript arrives.
            return
        if not in_daily_window(self._local_minutes(), self._active_hours):
            return
        candidate = self._pick_candidate(roster, skip_sec_uid=active["sec_uid"] if active else None)
        if candidate is None:
            return
        # The page can have changed since the tick checked it -- the drain
        # above can wait out a baseline re-read -- and a click on a page that
        # is not ready is the one thing worse than doing nothing.
        if self._guard():
            return
        sec_uid = candidate["sec_uid"]
        # Held off first, so a click that raises is backed off too; a read that
        # brings the conversation up to date lifts it (_drain_open_panel).
        self._reopen_after[sec_uid] = time.time() + _REOPEN_COOLDOWN_SECONDS
        if self._open_conversation(candidate["index"], sec_uid):
            self._drain_open_panel(sec_uid, roster)

    def _local_minutes(self) -> int:
        """Minutes since local midnight: what the active hours are read against."""
        now = time.localtime()
        return now.tm_hour * 60 + now.tm_min

    def _report_roster(self, contacts: list, *, always: bool) -> bool:
        """Hand *contacts* to the sink; False when the sink refused it.
        When *always* is False, skip the write if nothing changed since the
        last accepted roster so fast between-tick reads do not flush the index
        while the page is idle."""
        if not always and contacts == self._last_roster:
            return True
        snapshot = [dict(row) for row in contacts]
        try:
            self._sink.on_roster(contacts)
        except Exception as e:
            logger.error(f"[Douyin4u] the sink did not take the roster, so nothing is read this tick: {e}")
            return False
        self._last_roster = snapshot
        return True

    def _read_from_roster(self, roster: list, skip_sec_uid) -> bool:
        """Index what the roster alone can say, with nothing opened (Q4):
        each conversation but the open one whose newest message is the next
        one, and each fan never stored whose newest message is history
        (``ingest.roster_step``). Both directions: the account's own message
        typed on another device is read the same way. False when the sink
        refused something, and nothing more is read this tick."""
        ok, _progressed = self._read_roster_rows(roster, skip_sec_uid)
        return ok

    def _read_roster_rows(self, roster: list, skip_sec_uid):
        """``(ok, progressed)``: ``_read_from_roster``'s work, also saying
        whether any conversation delivered a message, set a baseline or
        offered a ``self_only`` flip."""
        progressed = False
        for row in roster:
            sec_uid = row.get("sec_uid")
            if not sec_uid or row.get("is_group") or sec_uid == skip_sec_uid:
                continue
            step = roster_step(row, self._sink.position(sec_uid), self._first_start_ms)
            if step.message is not None:
                self._note_seen([step.message])
            if step.action == STEP_QUIET and step.message is not None:
                # Already past the position: only a self_only flip is news.
                was_flagged = self._own_flags.get(step.message.server_id) is True
                if not self._offer_flips(sec_uid, [step.message]):
                    return False, progressed
                if not was_flagged and self._own_flags.get(step.message.server_id) is True:
                    progressed = True
            elif step.action == STEP_DELIVER:
                if not self._hand_out(sec_uid, [step.message]):
                    return False, progressed
                progressed = True
            elif step.action == STEP_BASELINE:
                if not self._deliver(sec_uid, [], step.message.seq):
                    return False, progressed
                progressed = True
                logger.info(
                    f"[Douyin4u] first sight of {sec_uid} on the roster: starting after its message "
                    f"#{step.message.seq}, which is history; nothing is opened"
                )
        return True, progressed

    def _pick_candidate(self, roster: list, skip_sec_uid) -> dict:
        """Which not-currently-open conversation is worth a real click this
        tick, if any: one the roster cannot be read for -- a burst, a voice
        note (``ingest.roster_step``) -- and not held off by a failed open;
        of those, the one whose newest message is oldest, so the first to
        write is read first (the roster lists the newest first, F29).
        Direction does not matter: the account's own messages past the
        position are read like the fan's."""
        now = time.time()
        waiting = []
        for row in roster:
            sec_uid = row.get("sec_uid")
            if not sec_uid or row.get("is_group") or sec_uid == skip_sec_uid:
                continue
            if self._reopen_after.get(sec_uid, 0.0) > now:
                continue
            if roster_step(row, self._sink.position(sec_uid), self._first_start_ms).action == STEP_OPEN:
                waiting.append(row)
        if not waiting:
            return None
        # A row with no time goes last; the roster's order breaks a tie.
        return min(waiting, key=lambda r: (newest_at_ms(r) is None, newest_at_ms(r) or 0, r.get("index", 0)))

    def _changed(self, sec_uid: str, row: dict) -> bool:
        """Is there a message here past the fan's position?

        One cursor: the roster's own number for the conversation's newest
        message (``ingest.newest_seq``, Douyin's ``indexInConversationV2``) against the
        position the sink keeps. A number, not the preview text or the
        message time: a fan who sends "在" twice leaves the preview the same,
        and the conversation was then never opened again -- the message was
        not late, it was never read at all. A fan never stored has changed by
        definition. A row whose number cannot be read is not taken as a
        change: opening a conversation is a click, and that is not made on a
        guess (the open one is read every tick regardless).
        """
        position = self._sink.position(sec_uid)
        if position is None:
            return True
        newest = newest_seq(row)
        return newest is not None and newest > position

    # ------------------------------------------------------- between ticks
    def _read_only_sync(self, *, always_report_roster: bool):
        """``(ok, progressed)``: read the roster once, hand it to the sink
        (always, or only on change), and sync what the page already shows with
        no clicks: the open conversation if it moved (never clicking 转文字,
        never scrolling, never waiting on a first-sight recheck) and every
        other conversation the roster alone can read. ``ok`` is False when the
        roster could not be read or the sink refused it or a message write."""
        read = self._chat.read_roster()
        if not read.ok or not read.value.rows:
            return False, False
        roster = read.value.rows
        contacts = self._one_to_one_rows(roster)
        if not self._report_roster(contacts, always=always_report_roster):
            return False, False

        self._note_roster_seen(roster)
        active = _active_row(roster)
        active_sec_uid = active["sec_uid"] if active else None
        progressed = False
        if active is not None and self._changed(active_sec_uid, active):
            progressed = self._drain_open_panel(active_sec_uid, roster, read_only=True)
        roster_ok, roster_progressed = self._read_roster_rows(roster, skip_sec_uid=active_sec_uid)
        return roster_ok, (progressed or roster_progressed) and roster_ok

    def catch_up_inbound(self) -> bool:
        """Read what the page already shows between ticks, with no clicks.

        Called from the idle wait between ticks far more often than the tick
        itself, because every step here is a read-only ``evaluate()`` inside
        the browser that leaves no server-visible trace. Drains the open
        conversation when it has moved (read-only: never clicks 转文字 and
        never scrolls) and indexes every other conversation the roster alone
        can read (a single next message, a history baseline, a ``self_only``
        flip). Only real clicks -- opening another conversation for a burst or
        a voice note, or clicking 转文字 -- stay on the jittered tick (and
        inside ``active_hours``).

        The roster is handed to the sink only when it has changed since the
        last accepted read, so idle reads do not flush the index several times
        a second. Returns True when the open conversation was drained up to
        date or the roster indexed or updated another conversation.
        """
        _ok, progressed = self._read_only_sync(always_report_roster=False)
        return progressed

    def read_roster_now(self) -> bool:
        """One dedicated read-only roster read made for a queued send's
        hand-over (contract, Latency 2026-11-29). Always hands the roster to
        the sink so the host's freshness gate sees this read even when nothing
        changed, and syncs what can be read without clicking. True once the
        roster and any single-message updates were accepted by the sink."""
        ok, _progressed = self._read_only_sync(always_report_roster=True)
        return ok

    # ----------------------------------------------------------------- drain
    def _drain_open_panel(self, sec_uid: str, roster: list, *, read_only: bool = False) -> bool:
        """Hand out every message past *sec_uid*'s mark. True only when the
        conversation is now read up to date: the read could be trusted, it
        did not stop early at a row without ids (``complete``), and the panel
        was not scrolled away from the newest message (``behind``) -- whether
        or not anything was new. What was read before such a stop is still
        handed out; the rest is the next read's. A read that is up to date
        holds nothing off: the scan's backoff before it opens this
        conversation again (``_reopen_after``) is for a read that failed.

        Every way a read can be wrong ends in "do nothing this tick", never in
        moving the mark: the read failed; the panel shows another fan; its
        rows still belong to the previous conversation; or the list is empty
        -- which is a conversation still loading, since no roster row exists
        without a message.
        """
        up_to_date = self._drain(sec_uid, roster, read_only=read_only)
        if up_to_date:
            self._reopen_after.pop(sec_uid, None)
        return up_to_date

    def _drain(self, sec_uid: str, roster: list, *, read_only: bool = False) -> bool:
        panel_read = self._chat.read_panel()
        if not panel_read.ok:
            return False
        panel = panel_read.value
        if (panel.get("active_sec_uid") or "") != sec_uid:
            logger.debug(
                f"[Douyin4u] panel now shows {panel.get('active_sec_uid')!r}, not {sec_uid!r} "
                "(conversation switched mid-read); skipping"
            )
            return False

        read = read_panel_messages(panel.get("items") or [], panel.get("active_short_id") or "")
        if read.foreign:
            logger.debug(f"[Douyin4u] {sec_uid}'s panel still holds another conversation's rows; skipping")
            return False
        if not read.messages:
            if not read.complete:
                self._warn_ids_unreadable(sec_uid)
            return False

        self._note_seen(read.messages)
        self._note_failed_bubbles(sec_uid, read.failed_own)
        row = next((r for r in roster if r.get("sec_uid") == sec_uid), None) or {}
        if not self._offer_flips(sec_uid, read.messages):
            return False
        behind = panel_is_behind(read.messages, newest_seq(row), panel.get("scrolled_px"))
        self._note_behind(sec_uid, behind, newest_seq(row), read.messages[-1].seq)
        # A send typing into this conversation or a read-only fast read reads
        # it and touches nothing (no scroll, no 转文字 click).
        sending = self._send_target is not None
        interactive = not sending and not read_only
        if behind and interactive:
            self._scroll_back_if_left_too_long(sec_uid)

        up_to_date = read.complete and not behind
        position = self._sink.position(sec_uid)
        if position is None:
            # A start taken short of the real newest message -- from an
            # older window, or before a row without ids -- would later replay
            # everything between the two as new. First sight waits for a
            # full tick outside a send: it pauses to read twice.
            position = self._first_sight(sec_uid, read.messages) if up_to_date and interactive else None
            if position is None:
                return False
            if position == read.messages[-1].seq:
                # All of it is history: the fan starts after it.
                return self._deliver(sec_uid, [], position)
            # The first-start rule reaches as far as the panel shows: when the
            # oldest message on it is itself new, the ones before it were not
            # checked.
            oldest = read.messages[0]
            lost = 0 if is_history(oldest, self._first_start_ms) else max(0, oldest.seq - 1)
        else:
            lost = max(0, read.messages[0].seq - position - 1)
        if not lost:
            self._gap_reads.pop(sec_uid, None)
        elif not self._gap_waited_out(sec_uid, read.messages[0].seq, lost, up_to_date):
            return False
        new = messages_after(read.messages, position)
        if up_to_date:
            self._forget_voice_notes_gone(sec_uid, new)
        ready, holding = self._hold_for_voice_text(sec_uid, new, allow_click=interactive)
        if ready:
            if not self._hand_out(sec_uid, ready, gap_before=lost or None):
                return False
            self._gap_reads.pop(sec_uid, None)
        if holding:
            # Not read up to date: the conversation stays "changed" and the
            # next pass reads it again.
            return False
        return up_to_date

    def _gap_waited_out(self, sec_uid: str, oldest_seq: int, lost: int, up_to_date: bool) -> bool:
        """The panel's oldest message, #*oldest_seq*, is *lost* messages past
        what was read (a position, or at first sight the start of the
        conversation): True once the gap has been waited out and what the
        panel shows may be handed out (contract, ``douyin_list_messages``).

        Usually the panel has not loaded yet, so the first
        ``_GAP_READS_WAITED`` complete reads that show the gap are waited out
        and the next one gives it up: what sat in the gap is behind the
        position from then on and is not handed out later. A read that took in
        less than the panel, or sat scrolled away from its newest message,
        says nothing about a gap and is not counted. Before this a gap held
        its conversation for good, and the scan opened it again every 60 s.
        """
        if not up_to_date:
            return False
        waited = self._gap_reads.get(sec_uid, 0)
        if waited >= _GAP_READS_WAITED:
            logger.warning(
                f"[Douyin4u] {sec_uid}: {lost} message(s) before #{oldest_seq} were never on screen after "
                f"{_GAP_READS_WAITED} complete reads; handing out what the panel shows"
            )
            return True
        self._gap_reads[sec_uid] = waited + 1
        if not waited:
            logger.warning(
                f"[Douyin4u] {sec_uid}: the oldest message on screen is #{oldest_seq}, {lost} past what was "
                f"read; nothing is handed out for {_GAP_READS_WAITED} complete reads, in case the panel is "
                "still loading"
            )
        return False

    # ----------------------------------------------------------------- voice
    def _hold_for_voice_text(self, sec_uid: str, new: list, *, allow_click: bool = True):
        """``(ready, holding)``: the messages that may be handed out now, and
        whether a fan's voice note stopped the rest until its transcript is in.

        Order is kept: nothing behind a held note goes out ahead of it. A
        fan's note is transcribed the way a person asks for it: a human delay
        after the first read that showed it on a page that may be touched
        (``_voice_due``), then the right click and 转文字 (``_convert_voice``),
        and its wait for the transcript starts at that click
        (``_voice_waits``). The account's own notes are never clicked: they go
        out at once, without text (review 2026-11-16, M2).
        """
        ready = []
        for message in new:
            if message.kind != TYPE_VOICE or message.text or message.is_me:
                self._voice_waits.pop(message.server_id, None)
                self._voice_due.pop(message.server_id, None)
                ready.append(message)
                continue
            clicked = self._voice_waits.get(message.server_id)
            if clicked is None:
                if not allow_click or self._send_target is not None or self._guard(sec_uid):
                    # 转文字 is never clicked during a send or a read-only fast
                    # read, nor on a page that is not ready or shows another
                    # conversation (a challenge has come up since the tick read
                    # it): the note waits, and its delay starts once it may be
                    # clicked.
                    return ready, True
                now = time.time()
                _owner, due = self._voice_due.setdefault(
                    message.server_id, (sec_uid, now + sample_voice_delay_ms() / 1000.0))
                if now < due:
                    return ready, True
                del self._voice_due[message.server_id]
                self._voice_waits[message.server_id] = (sec_uid, now)
                self._convert_voice(sec_uid, message.server_id)
                return ready, True
            if time.time() - clicked[1] < _VOICE_TEXT_WAIT_SECONDS:
                return ready, True
            self._voice_waits.pop(message.server_id, None)
            logger.warning(
                f"[Douyin4u] no transcript for {sec_uid}'s voice note #{message.seq} after "
                f"{int(_VOICE_TEXT_WAIT_SECONDS)}s; handing it out without text"
            )
            ready.append(message)
        return ready, False

    def _forget_voice_notes_gone(self, sec_uid: str, new: list) -> None:
        """Drop *sec_uid*'s held notes that a complete read no longer shows
        past the position: recalled while they waited (addendum bug 3; an
        entry used to leave only when its note showed again). Only a complete
        read that reached the newest message can say a note is gone."""
        present = {message.server_id for message in new}
        for held in (self._voice_due, self._voice_waits):
            for server_id, (owner, _at) in list(held.items()):
                if owner == sec_uid and server_id not in present:
                    del held[server_id]

    def _waiting_for_voice_text(self, sec_uid: str) -> bool:
        """Is a note of *sec_uid*'s waiting for its click or its transcript, so that its conversation must stay
        on screen?"""
        now = time.time()
        return any(
            owner == sec_uid and now - at < _VOICE_TEXT_WAIT_SECONDS
            for held in (self._voice_due, self._voice_waits)
            for owner, at in held.values()
        )

    def _convert_voice(self, sec_uid: str, server_id: str):
        """Ask Douyin to transcribe *sec_uid*'s voice note as a person does:
        a right click on the note, a look at the menu it opens, a click on its
        转文字 (ChatPage.open_voice_menu and click_transcribe), each the
        browser's own input. The guard -- the page ready, this conversation
        open -- is asked again before the second click; the caller asked it
        before the first. A failure is only logged: the note is then handed
        out without text once its wait is over, like any note Douyin could
        not transcribe."""
        try:
            status = self._chat.open_voice_menu(server_id)
            if status == "menu":
                self._chat.wait(sample_menu_pause_ms())
                stop = self._guard(sec_uid)
                # Nothing more is done to a page that is not ready, or to
                # another fan's conversation: the menu is left where it is.
                status = f"stopped at the menu: {stop}" if stop else self._chat.click_transcribe()
        except Exception as e:
            logger.warning(f"[Douyin4u] could not ask Douyin to transcribe {sec_uid}'s voice note: {e}")
            return
        if status in ("clicked", "already"):
            logger.info(f"[Douyin4u] asked Douyin to transcribe {sec_uid}'s voice note ({status})")
        else:
            logger.warning(f"[Douyin4u] could not click 转文字 on {sec_uid}'s voice note: {status}")

    def _note_behind(self, sec_uid: str, behind: bool, last_seq, shown_seq: int):
        """Warn once per episode that a fan's newest messages are off screen,
        and remember when the episode began.

        Nothing is lost while it lasts -- the conversation stays "changed" and
        is read again every pass -- but nothing is handed out either, and from
        the host that looks like the fan being ignored.
        """
        if not behind:
            self._behind_since.pop(sec_uid, None)
            return
        if sec_uid in self._behind_since:
            return
        self._behind_since[sec_uid] = time.time()
        logger.warning(
            f"[Douyin4u] {sec_uid}'s open conversation is scrolled up, away from its newest "
            f"message (#{last_seq}; #{shown_seq} is the newest on screen). Nothing newer is "
            f"read until it is back at the bottom; it is scrolled back in "
            f"{int(_SCROLL_BACK_AFTER_SECONDS)}s if nobody does it first"
        )

    def _scroll_back_if_left_too_long(self, sec_uid: str):
        """Scroll the open conversation to its newest message once it has sat
        scrolled up for ``_SCROLL_BACK_AFTER_SECONDS``.

        The wait is for a person glancing back through history in the
        attached browser; past it, the need to read wins. A new episode starts
        after the scroll, so a person who keeps reading is interrupted at most
        once per wait, never on every pass.
        """
        since = self._behind_since.get(sec_uid)
        if since is None or time.time() - since < _SCROLL_BACK_AFTER_SECONDS:
            return
        if self._guard():
            return  # the page is not ready (a challenge): the episode stays open, nothing is scrolled
        self._behind_since.pop(sec_uid, None)
        try:
            result = self._chat.scroll_to_newest()
        except Exception as e:
            logger.warning(f"[Douyin4u] could not scroll {sec_uid}'s conversation back to its newest message: {e}")
            return
        if result.get("scrolled_back"):
            logger.info(
                f"[Douyin4u] scrolled {sec_uid}'s conversation back to its newest message "
                f"(it sat {result.get('before')}px up for over {int(_SCROLL_BACK_AFTER_SECONDS)}s)"
            )
        else:
            logger.warning(f"[Douyin4u] could not find {sec_uid}'s message list to scroll back")

    def _first_sight(self, sec_uid: str, messages: list):
        """First sight of a fan, ever: the position they start from, or None
        while their list is still changing.

        What they sent since the first-sight clock (the page's first ready
        read) is handed out, what arrived while it was down included;
        everything older is history and is not (``ingest.first_sight_position``;
        ``Douyin(first_start_ms=...)``, and before the clock everything on
        screen is history). Handing out the backlog of a fan never seen
        before would have a host answer history as if it were new.

        Confirmed by a second read first, so a list that was still filling
        in cannot set the starting point too early and have the rest of it
        replayed as new.
        """
        newest = messages[-1]
        self._chat.wait(_BASELINE_RECHECK_MS)
        read = self._chat.read_panel()
        if not read.ok or (read.value.get("active_sec_uid") or "") != sec_uid:
            return None
        again = read.value
        reread = read_panel_messages(again.get("items") or [], again.get("active_short_id") or "")
        if reread.foreign or not reread.messages or reread.messages[-1].seq != newest.seq:
            logger.debug(f"[Douyin4u] {sec_uid}'s panel is still changing; first sight next tick")
            return None
        position = first_sight_position(messages, self._first_start_ms)
        if position == newest.seq:
            logger.info(
                f"[Douyin4u] first sight of {sec_uid}: starting after its message #{newest.seq}; "
                "nothing already on screen is new"
            )
        else:
            logger.info(
                f"[Douyin4u] first sight of {sec_uid}: messages from #{position + 1} on were sent "
                "since the first start and are handed out; anything older is history"
            )
            if position + 1 == messages[0].seq:
                logger.warning(
                    f"[Douyin4u] the oldest message on {sec_uid}'s screen is already new; any "
                    "older one sent since the first start is not on screen and is not handed out"
                )
        return position

    def _note_failed_bubbles(self, sec_uid: str, failed: int):
        """Say, when it grows, how many of the account's own bubbles on
        *sec_uid*'s panel Douyin marked 发送失败: they are skipped (ingest.py),
        and nobody else would know a reply did not go out."""
        if failed <= self._failed_bubbles.get(sec_uid, 0):
            return
        self._failed_bubbles[sec_uid] = failed
        logger.warning(f"[Douyin4u] {failed} of the account's own bubbles in {sec_uid}'s open conversation are "
                       "marked 发送失败: they have no ids, so they are skipped, and the messages after them are "
                       "read as usual")

    def _warn_ids_unreadable(self, sec_uid: str):
        if sec_uid in self._ids_unreadable_warned:
            return
        self._ids_unreadable_warned.add(sec_uid)
        logger.warning(
            f"[Douyin4u] could not read message ids in {sec_uid}'s open conversation; nothing "
            "from it is handed out until they can be read. If this persists, Douyin changed "
            "the page and page/selectors.py needs updating"
        )

    def _note_seen(self, messages) -> None:
        """Record the first time each message's server id was read on the page
        (the client's clock), once per id."""
        if not messages:
            return
        at_ms = None
        for message in messages:
            if message.server_id not in self._seen_at:
                if at_ms is None:
                    at_ms = self._clock()
                self._seen_at[message.server_id] = at_ms
        while len(self._seen_at) > _SEEN_AT_MAX:
            del self._seen_at[next(iter(self._seen_at))]

    def _note_roster_seen(self, roster: list) -> None:
        messages = []
        for row in roster:
            if not row.get("sec_uid") or row.get("is_group"):
                continue
            message = newest_message(row)
            if message is not None:
                messages.append(message)
        self._note_seen(messages)

    @staticmethod
    def _dymsg(message, seen_at_ms=None) -> DyMsg:
        """One panel message as it is handed out. Whose conversation it is is the sink's ``sec_uid``."""
        return DyMsg(
            id=message.server_id,
            seq=message.seq,
            type=message.kind,
            content=message.text,
            is_self=message.is_me,
            created_at_ms=message.created_at_ms,
            self_only=message.self_only,
            raw_type=message.raw_type,
            image=message.image,
            seen_at_ms=seen_at_ms,
        )

    def _hand_out(self, sec_uid: str, new: list, gap_before=None) -> bool:
        """Hand the new messages to the sink, oldest first, and move the
        fan's position past them; False when the sink refused them.
        ``gap_before`` goes on the first one (see ``DyMsg``)."""
        messages = [self._dymsg(message, self._seen_at.get(message.server_id)) for message in new]
        if gap_before:
            messages[0] = dataclasses.replace(messages[0], gap_before=gap_before)
        if not self._deliver(sec_uid, messages, new[-1].seq):
            return False
        for message in new:
            if message.is_me:
                self._own_flags[message.server_id] = message.self_only
        while len(self._own_flags) > _OWN_FLAGS_MAX:
            del self._own_flags[next(iter(self._own_flags))]
        return True

    def _offer_flips(self, sec_uid: str, messages: list) -> bool:
        """Offer again each of the account's own messages that *messages* (a
        read of the conversation) now show as ``self_only`` and that the sink
        does not have so: Douyin kept it to its sender, so the fan never
        received it, and the sink updates the stored message in place by its
        id. In a call that leaves the position where it is, once per message.

        That is every message this process handed out unflagged -- and one it
        did not hand out, below the position, if it was made since the host's
        first start: the index holds it from before a restart, with whatever
        flag it had then (history before the first start was never stored, so
        it is not offered). Whether the sink holds it is the sink's to know: one
        that sat in a gap given up is offered too, and the sink stores nothing
        it does not hold. False when the sink refused it, and the same flip
        is offered again on a later read."""
        position = self._sink.position(sec_uid)
        if position is None:
            return True
        flipped = [m for m in messages
                   if m.is_me and m.self_only and m.seq <= position and self._own_flags.get(m.server_id) is not True
                   and (m.server_id in self._own_flags or not is_history(m, self._first_start_ms))]
        if not flipped:
            return True
        if not self._deliver(sec_uid, [self._dymsg(m, self._seen_at.get(m.server_id)) for m in flipped], position):
            return False
        for message in flipped:
            self._own_flags[message.server_id] = True
        return True

    def _deliver(self, sec_uid: str, messages: list, position: int) -> bool:
        """The one place a position moves: the sink stores *messages* and
        the position together (see ingest.Sink). A sink that raises leaves
        both where they were, and the same messages are offered again on a
        later read."""
        try:
            self._sink.on_messages(sec_uid, messages, position)
        except Exception as e:
            logger.error(f"[Douyin4u] the sink did not take {sec_uid}'s messages up to #{position}: {e}")
            return False
        return True
