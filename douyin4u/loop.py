# encoding:utf-8

"""The page thread's loop: what the attached tab shows, and what to do next.

``Douyin`` (client.py) owns the thread and the public surface; this mixin is
what that thread runs once attached: classify the tab every tick
(``_detect_page_state``), bring a wandered tab back, run queued sends, scan
for inbound messages (inbound.py), and wait out the gap to the next tick
while still taking sends and reading inbound changes. It relies on
what ``Douyin.__init__`` sets (``_chat``, ``_commands``, ``_running``,
the page-state fields, ``_sent_listeners``) and on the
supervisor's ``_teardown`` (supervisor.py).

Real work happens only in ``PAGE_READY``. A logged-out or challenged page is
left strictly alone, checked on a slow cadence and nothing more: the one
thing worse than an idle client is one that keeps clicking at a site which
has just asked it to prove it is human.
"""

import logging
import queue
import time
from typing import Optional

from douyin4u.browser import on_chat_page as _on_chat_page
from douyin4u.humanize import sample_tick_ms
from douyin4u.ingest import newest_at_ms, newest_seq, read_panel_messages
from douyin4u.status import STATE_STARTING
from douyin4u.outbound import (
    LINE_NOT_SENT,
    REASON_NOT_RUNNING,
    REASON_PAGE_NOT_READY,
    REASON_WRONG_CONVERSATION,
    LineOutcome,
    SendReport,
    SendResult,
    SendStopped,
    cancel_file_dialog,
    send_image,
    send_line,
    send_reply,
)
from douyin4u.page.health import STATUS_STALE, selector_health

logger = logging.getLogger(__name__)

# What the attached tab is currently showing. The client does real work only
# in PAGE_READY; every other state means "stop touching the page". There is
# deliberately no catch-all: each state names what is on screen, so a host can
# tell the operator what to fix instead of shrugging.
PAGE_READY = "ready"
PAGE_LOGGED_OUT = "logged_out"
PAGE_CHALLENGE = "challenge"
# The operator shares this browser, so clicking over to another page is normal.
PAGE_WRONG_PAGE = "wrong_page"
PAGE_LOADING = "loading"
# Right URL, fully loaded, and no chat this client can use: no roster and no
# composer (a stuck render), roster rows none of which can be read (Douyin
# changed the page; page/selectors.py needs updating), or something lying
# over the chat. _page_detail says which.
PAGE_CHAT_NOT_RENDERED = "chat_not_rendered"
PAGE_UNREADABLE = "page_unreadable"
PAGE_STATES = (
    PAGE_READY, PAGE_LOGGED_OUT, PAGE_CHALLENGE, PAGE_WRONG_PAGE,
    PAGE_LOADING, PAGE_CHAT_NOT_RENDERED, PAGE_UNREADABLE,
)

# Poll cadence while the page waits for a person: logged out or challenged.
# Deliberately slow: there is nothing to do but wait for a human, and a tight
# loop against a page that just challenged us is the last thing this client
# should be doing. Every other state that is not ready passes by itself, or
# is repaired, and is checked on the ready cadence.
_BLOCKED_TICK_SECONDS = 30.0
_WAITING_FOR_A_PERSON = (PAGE_LOGGED_OUT, PAGE_CHALLENGE)

# A read of one of these after another state is read again this soon, and
# only the second read counts: one "loading" between two ready reads is a
# re-render, not a state worth a history entry or a 30 s pause (plan S20).
_TRANSIENT_STATES = (PAGE_LOADING, PAGE_CHAT_NOT_RENDERED, PAGE_UNREADABLE)
_RECHECK_MIN_SECONDS = 1.0
_RECHECK_MAX_SECONDS = 2.0

# A pass of the loop that raises this many times in a row means a page the
# client cannot use, whatever its state reads: it is published as
# page_unreadable until a pass goes through, so the 60 s reload and then the
# service's `failed` follow, where it used to read ready with an error in the
# log every few seconds.
_FAILED_PASSES_UNREADABLE = 3

# How often the idle wait between ticks looks for a queued send or an
# on-demand roster read; it also looks once before its first wait. The scan's
# own cadence stays jittered and untouched (see _next_tick_ms); this only
# bounds how long a send already asked for sits before anything picks it up.
_COMMAND_POLL_MS = 20

# How often the idle wait checks the page (read-only) for inbound changes:
# the open conversation and every other conversation the roster alone can
# index. Far shorter than a tick so a message is indexed within 1 s of
# showing on the page (contract, Latency 2026-11-29): reading runs entirely
# inside the browser and leaves no server-visible trace, while every click
# stays on the jittered tick. See InboundScanMixin.catch_up_inbound.
_FAST_READ_MS = 200

# How often a send's waits check the page state (heartbeat / guard) and drain
# the open conversation being sent to (contract, Latency: once per second of
# waiting on the page during a send). Kept separate from _FAST_READ_MS so
# faster idle reads do not change the send heartbeat cadence.
_SEND_BEAT_MS = 1000

# How long a tab may sit off the chat page before it is navigated back: the
# return happens on the first check past it -- the operator shares this
# browser, and a glance at the follower list should not be yanked away
# mid-click.
_WRONG_PAGE_GRACE_SECONDS = 20.0
# After a return that failed or was redirected elsewhere, wait this long
# before trying again.
_RETURN_RETRY_SECONDS = 300.0
# Returns in a row that did not bring the tab back to a ready chat page, after
# which it is left for a person (final review, 2026-11-16): a logged-out chat
# page that redirects to a login page would otherwise be navigated for good.
_RETURNS_IN_A_ROW = 3
_NAVIGATE_TIMEOUT_MS = 20000
# The SPA keeps mounting after "load"; same settle time as the smoke test.
_SPA_SETTLE_MS = 1500

# A selector check that finds the page stale looks once more after this long
# before saying so: a conversation still loading has no message list yet.
_SELECTOR_RECHECK_MS = 1500

# After a click on a roster row, the panel is polled this often until it shows
# that conversation, for this long at most. Click-to-panel on the live page is
# not measured; a fixed 0.6 s used to stand in for it, and a slower panel
# failed the open.
_OPEN_POLL_MS = 25
_OPEN_BUDGET_MS = 3000


def _without_query(url: str) -> str:
    """A URL as the page history, the log and the status may carry it: no query string and no fragment, which can
    hold a ticket or a token (a login redirect's ``?ticket=...&next=...``)."""
    return (url or "").split("?", 1)[0].split("#", 1)[0]


class PageLoop:
    """The page thread's loop, mixed into ``Douyin``. See the module docstring."""

    # Passes in a row that raised, and the last one's error as the status
    # says it; returns from a wrong page since the tab last read ready; and
    # whether the last reading found something over the chat.
    _failed_passes = 0
    _failing_detail = ""
    _returns_in_a_row = 0
    _covered = False
    # An image send stopped on a page that was not ready may have left its
    # send-file dialog up: closed once the page reads ready (G-12).
    _dialog_left_open = False

    def _run_loop(self):
        """Own the page for the client's whole lifetime.

        One thread, one loop: confirm the page is still usable, run queued
        sends, scan for inbound messages, then yield. ``page.wait_for_timeout``
        (not ``time.sleep``) so Playwright's own event pump keeps running.

        Real work happens only in ``PAGE_READY``. A logged-out or challenged
        page is left strictly alone, checked on a slow cadence and nothing
        more: the one thing worse than an idle client is one that keeps
        clicking at a site which has just asked it to prove it is human.

        A tab or browser that is gone is repaired, one bounded step at a time
        (supervisor.py); a repair that gives up ends the loop.
        """
        while self._running:
            if self._check_lost():
                self._sleep_ms(self._repair_step())
                continue
            try:
                self._tick()
                self._pass_went_through()
            except Exception as e:
                self._pass_failed(e)
            if self._check_lost():
                continue
            try:
                self._idle(self._next_tick_ms())
            except Exception as e:
                # A wait fails only when the page is gone under it.
                self._note_lost(f"the attached tab is gone ({e})")
                continue
            self._pass_held()
        self._fail_pending_roster_reads()
        self._fail_pending_sends()
        self._teardown()

    def _pass_failed(self, error: Exception) -> None:
        """Count a pass that raised; from the third in a row on, a page that
        reads ready is published as page_unreadable (_note_page_state)."""
        self._failed_passes += 1
        logger.error(f"[Douyin4u] loop iteration failed ({self._failed_passes} in a row): {error}")
        logger.exception(error)
        if self._failed_passes >= _FAILED_PASSES_UNREADABLE:
            self._failing_detail = f"the last {self._failed_passes} passes of the page thread failed: {error}"
            if self._page_state in (PAGE_READY, PAGE_UNREADABLE):
                self._note_page_state(PAGE_READY)

    def _pass_went_through(self) -> None:
        if self._failed_passes >= _FAILED_PASSES_UNREADABLE:
            self._failed_passes = 0
            self._note_page_state(self._detect_page_state())
        self._failed_passes = 0

    def _idle(self, total_ms: int):
        """Wait out the gap between ticks -- but not past a send that is waiting.

        The queue is looked at before the first slice and after every one,
        so a queued send is taken at once. That runs sends and nothing else. It deliberately does not
        scan: scanning clicks conversations, and that cadence is jittered on
        purpose (see ``_next_tick_ms``), so no shortcut here is allowed to
        make the client click more often than it already does. The deadline
        is wall-clock, so the seconds a humanized send spends typing count
        against this wait instead of being added to it.

        While the page is not ``ready`` there is nothing to send and nothing
        worth re-checking every half second, so the wait stays a single sleep.
        """
        if self._page_state != PAGE_READY:
            self._fail_pending_roster_reads()
            self._chat.wait(total_ms)
            return
        deadline = time.monotonic() + total_ms / 1000.0
        next_read = time.monotonic() + _FAST_READ_MS / 1000.0
        while self._running:
            if self._has_roster_waiters():
                self._service_roster_reads()
                next_read = time.monotonic() + _FAST_READ_MS / 1000.0
                if self._page_state != PAGE_READY:
                    return
            if not self._commands.empty():
                try:
                    self._run_sends()
                except Exception as e:
                    # Out in _run_loop this call would sit where only "the tab
                    # is gone" is ever raised, and that handler stops for good.
                    logger.error(f"[Douyin4u] running queued sends failed: {e}")
                    logger.exception(e)
                # _run_sends checked the page before each send; one that is no
                # longer ready goes back to the slow cadence.
                if self._page_state != PAGE_READY:
                    return
            remaining_ms = int((deadline - time.monotonic()) * 1000)
            if remaining_ms <= 0:
                return
            self._chat.wait(min(_COMMAND_POLL_MS, remaining_ms))
            if (self._running and not self._has_roster_waiters() and self._commands.empty()
                    and time.monotonic() >= next_read):
                next_read = time.monotonic() + _FAST_READ_MS / 1000.0
                try:
                    self.catch_up_inbound()
                except Exception as e:
                    # Same reasoning: a failed read is not "the tab is gone".
                    logger.error(f"[Douyin4u] between-tick read failed: {e}")

    def _has_roster_waiters(self) -> bool:
        with self._roster_req_lock:
            return bool(self._roster_waiters)

    def _take_roster_waiters(self) -> list:
        with self._roster_req_lock:
            waiters = self._roster_waiters
            self._roster_waiters = []
            return waiters

    def _fail_pending_roster_reads(self) -> None:
        """Answer every caller waiting on an on-demand roster read: none will run."""
        for waiter in self._take_roster_waiters():
            waiter.resolve(False)

    def _service_roster_reads(self) -> None:
        """Run one read-only roster read for any caller waiting on ``refresh_roster``."""
        waiters = self._take_roster_waiters()
        if not waiters:
            return
        ok = False
        try:
            if not self._guard():
                ok = self.read_roster_now()
        except Exception as e:
            logger.error(f"[Douyin4u] on-demand roster read failed: {e}")
        finally:
            for waiter in waiters:
                waiter.resolve(ok)

    def _tick(self):
        """One pass: classify the page, repair what the owner's rule lets it
        repair, then work.

        A tab unreadable for 60 s is reloaded, once an hour (supervisor.py), and a
        wandered one is navigated back, 3 times in a row at most. A logout or a challenge needs a
        human, and touching the page at either would be the bot-shaped move
        this client avoids.
        """
        state = self._detect_page_state()
        if state in _TRANSIENT_STATES and state != self._page_state:
            self._chat.wait(sample_tick_ms(_RECHECK_MIN_SECONDS, _RECHECK_MAX_SECONDS))
            state = self._detect_page_state()
        if self._reload_if_stuck(self._note_page_state(state)):
            state = self._detect_page_state()
            self._note_page_state(state)
        elif state == PAGE_WRONG_PAGE and self._should_return_to_chat(time.time()):
            self._return_to_chat_page()
            state = self._detect_page_state()
            self._note_page_state(state)
        if state in (PAGE_READY, PAGE_CHAT_NOT_RENDERED):
            self._check_selectors()
        if state == PAGE_READY:
            self._close_dialog_left_open()
            if self._has_roster_waiters():
                self._service_roster_reads()
                if self._page_state != PAGE_READY:
                    return
            # A send's guard can find a challenge or a logout: nothing more is
            # touched in this tick (a scan clicks conversations and 转文字).
            if self._run_sends():
                self._scan_inbound()

    def _close_dialog_left_open(self) -> None:
        """Close the send-file dialog an image send left up on a page that was
        not ready, now that it is: before anything else is clicked or typed."""
        if self._dialog_left_open:
            self._dialog_left_open = False
            cancel_file_dialog(self._chat)

    def _check_selectors(self):
        """Every ``selector_check_seconds``, check that the page still offers
        what the scripts read, and publish it (``status().selector_health``).
        Only on a chat page -- a login page offers none of it and is not
        stale -- and read-only, like every check here. A check that finds the
        page stale is repeated once before it is believed."""
        if not self._selector_check_seconds or time.monotonic() < self._selector_check_due:
            return
        self._selector_check_due = time.monotonic() + self._selector_check_seconds
        health = self._read_selector_health()
        if health is not None and health.status == STATUS_STALE:
            self._chat.wait(_SELECTOR_RECHECK_MS)
            health = self._read_selector_health() or health
        if health is None:
            return
        previous, self._selector_health = self._selector_health, health
        if health.status == STATUS_STALE and health.failing != previous.failing:
            logger.error(
                f"[Douyin4u] the page no longer offers what the scripts read: {', '.join(health.failing)} "
                "-- page/selectors.py needs updating"
            )
        elif previous.status == STATUS_STALE and health.status != STATUS_STALE:
            logger.info("[Douyin4u] the page offers what the scripts read again")

    def _read_selector_health(self):
        """The check's judgement now, or None when the page could not be read."""
        read = self._chat.check_selectors()
        return selector_health(read.value, self._clock()) if read.ok else None

    def _run_sends(self):
        """Run every send queued so far, oldest first, on this thread.

        The page is checked before each one, not once per pass: a send can end
        in a challenge or a logout, and the next would run straight into it. A
        send not taken stays queued, unclaimed, so its caller can still
        withdraw it. So does one taken and then stopped before any of its
        lines reached Enter because the page stopped being ready: nothing of
        it reached the page, so it goes back to the front of the queue
        (contract, douyin_send_text: "before the first line nothing is typed
        and the job is queued again"). Every other command that is taken is
        finished whatever happens to it -- a caller waiting on its handle must
        never be left waiting on one that raised.

        False when it stopped because the page is not ready, True otherwise.
        """
        while not self._commands.empty():
            if self._guard():
                return False
            self._close_dialog_left_open()
            try:
                command = self._commands.get_nowait()
            except queue.Empty:
                return True
            if not command._claim(self._clock()):
                continue  # withdrawn by a caller that stopped waiting
            result = SendResult()
            blocked = ""
            try:
                try:
                    if command.image is None:
                        report = self._send_now(command.receiver, command.text, command.before_enter)
                    else:
                        report = self._send_image_now(command.receiver, command.image, command.before_enter)
                    result = report.result()
                except Exception as e:
                    logger.error(f"[Douyin4u] send to {command.receiver} failed: {e}")
                if not any(line.entered for line in result.lines):
                    blocked = self._guard()
            finally:
                if blocked:
                    command._release()
                    self._commands.put_back(command)
                else:
                    command._finish(result)
            if blocked:
                logger.info(f"[Douyin4u] send to {command.receiver} stays queued: the page is not ready "
                            "and nothing of it was sent")
                return False
        return True

    def _send_now(self, sec_uid: str, text: str, before_enter=None) -> SendReport:
        """Type one reply into *sec_uid*'s conversation; see outbound.send_reply."""
        return self._send_with(send_reply, sec_uid, text, before_enter, type_line=self._type_and_send_line)

    def _send_image_now(self, sec_uid: str, path: str, before_enter=None) -> SendReport:
        """Send one image to *sec_uid*'s conversation; see outbound.send_image.
        One the page stopped by not being ready may leave its dialog up."""
        report = self._send_with(send_image, sec_uid, path, before_enter)
        if any(o.outcome == LINE_NOT_SENT and o.reason == REASON_PAGE_NOT_READY for o in report.outcomes):
            self._dialog_left_open = True
        return report

    def _send_with(self, send, sec_uid: str, what: str, before_enter, **steps) -> SendReport:
        """Run *send* (``send_reply`` or ``send_image``) on this thread.
        *sec_uid*'s conversation is read in the send's waits (_send_pause)."""
        self._send_target, self._send_beat_at = sec_uid, self._chat.waited_ms
        try:
            return send(
                self._chat, sec_uid, what,
                open_conversation=self._open_conversation,
                notify_sent=self._notify_sent,
                before_enter=before_enter,
                guard=lambda: self._guard(sec_uid),
                pause=self._send_pause,
                clock=self._clock,
                **steps,
            )
        finally:
            self._send_target = None

    def _type_and_send_line(self, text: str, before_enter=None, guard=None) -> LineOutcome:
        """Type and send one line into the open conversation; see outbound.send_line."""
        return send_line(self._chat, text, before_enter, guard, pause=self._send_pause, clock=self._clock)

    def _send_pause(self, ms: int) -> None:
        """A wait inside a send: the heartbeat goes on, and the conversation
        being sent to is read in it.

        Once per ``_SEND_BEAT_MS`` of waiting on the page during the send --
        its pauses, a key's dwell, a pointer's path (ChatPage.waited_ms) --
        the tab is classified, as every tick classifies it, so
        ``status().checked_at_ms``
        keeps moving while a long line is typed (review finding F-10: one
        700-character line took 94 s between its two guards, and the service
        counts a page thread 90 s without a check as hung). And a fan who
        adds a line while a reply is typed is not left unread until the reply
        ends (contract, Latency rules): the conversation is read in the same
        beat. The beat's time comes out of the wait, so the send's timing
        does not change. Only that conversation, and only read: the roster is
        not, no conversation is opened, no 转文字 is clicked (a voice note
        waits for the send to end, inbound._hold_for_voice_text), nothing is
        scrolled.

        Never between a line's Enter and the moment its sent-listeners hear
        of it: send_line's confirmation waits plainly, and send_reply tells
        the listeners before its next pause. A read there could index the
        line's own bubble before the host had it in its ledger, as a message
        from another device. Outside a send this is a plain wait.

        A beat that finds the page not ready (a challenge, a logout) or
        another conversation open raises ``SendStopped``: the wait sits
        between two keystrokes, so not one more key reaches a page the
        owner's rule says nothing may touch, or another fan's composer
        (final review, G-08).
        """
        remaining = int(ms)
        while remaining > 0:
            sending = self._send_target is not None
            # Every wait on the page counts, the send's pauses and the page's
            # own -- a key held down, a pointer on its way (ChatPage.waited_ms).
            waited = self._chat.waited_ms - self._send_beat_at
            if sending and waited >= _SEND_BEAT_MS:
                self._send_beat_at = self._chat.waited_ms
                started = time.monotonic()
                stop = self._beat_while_sending(self._send_target)
                if stop:
                    raise SendStopped(stop)
                remaining -= int((time.monotonic() - started) * 1000)
                continue
            step = min(remaining, _SEND_BEAT_MS - waited) if sending else remaining
            self._chat.wait(step)
            remaining -= step

    def _beat_while_sending(self, sec_uid: str) -> str:
        """One beat inside a send's wait: classify the tab (the heartbeat, and
        the open conversation the guard compares), then read *sec_uid*'s
        panel. "" to go on, else why the send must stop: what the guard would
        answer. Read-only, and a failure is only logged: it never ends the
        send it sits in."""
        try:
            state = self._note_page_state(self._detect_page_state())
        except Exception as e:
            logger.error(f"[Douyin4u] checking the page during a send failed: {e}")
            state = self._page_state
        if state != PAGE_READY:
            return REASON_PAGE_NOT_READY
        if self._open_sec_uid != sec_uid:
            return REASON_WRONG_CONVERSATION
        self._read_while_sending(sec_uid)
        return ""

    def _read_while_sending(self, sec_uid: str) -> None:
        """Drain *sec_uid*'s open panel. The roster is not read during a send,
        so there is no row to give with it. A failure is only logged: it must
        never end the send it sits in."""
        try:
            self._drain_open_panel(sec_uid, [])
        except Exception as e:
            logger.error(f"[Douyin4u] reading {sec_uid}'s conversation during a send failed: {e}")

    def _guard(self, sec_uid: Optional[str] = None) -> str:
        """The one check before any step that acts on the page: each queued
        send, each line's first key and its Enter, and the scan's click.
        "" when the step may go ahead, else why not.

        The page must be ready -- a logout or a challenge suspends all work
        (live 2026-11-16 review: three more lines were typed after a
        challenge) -- and, when *sec_uid* is given, the open conversation must
        be that fan's: a reload or a click by the operator mid-reply would
        otherwise send the rest of it to whoever is open. The state read here
        is noted like any tick's, so a status reports it at once.
        """
        state = self._detect_page_state()
        self._note_page_state(state)
        if state != PAGE_READY:
            return REASON_PAGE_NOT_READY
        if sec_uid is not None and self._open_sec_uid != sec_uid:
            return REASON_WRONG_CONVERSATION
        return ""

    def _fail_pending_sends(self):
        """Answer every send still queued when the loop ends: none will run."""
        while True:
            try:
                command = self._commands.get_nowait()
            except queue.Empty:
                return
            if command._claim():
                command._finish(SendResult(reason=REASON_NOT_RUNNING))

    def _notify_sent(self, sec_uid: str, line: str):
        for callback in list(self._sent_listeners):
            # One listener's failure must not fail a line that did go out.
            try:
                callback(sec_uid, line)
            except Exception as e:
                logger.error(f"[Douyin4u] sent-listener {callback} failed: {e}")

    def _should_return_to_chat(self, now: float) -> bool:
        """Has the tab been away long enough, is a retry not on hold, and are
        the returns in a row not spent?"""
        if self._returns_spent() or now - self._wrong_page_since < _WRONG_PAGE_GRACE_SECONDS:
            return False
        return now >= self._return_blocked_until

    def _returns_spent(self) -> bool:
        return self._returns_in_a_row >= _RETURNS_IN_A_ROW

    def _return_to_chat_page(self, now: float = None):
        """Navigate the attached tab back to the chat page.

        A navigation that throws or ends up anywhere else (a redirect) puts
        retries on hold for
        ``_RETURN_RETRY_SECONDS``: forcing a navigation every tick at a page
        that keeps refusing it is a bot pattern of its own. Every return
        counts until the tab reads ready again (``_note_page_state``): a page
        that lands on the chat URL and is redirected away before its chat
        shows is not back. After ``_RETURNS_IN_A_ROW`` the tab is left alone.
        """
        now = time.time() if now is None else now
        number = self._returns_in_a_row = self._returns_in_a_row + 1
        self._note_repair(f"returning the tab to the chat page from {self._page_detail or 'another page'} "
                          f"(return {number} of {_RETURNS_IN_A_ROW})")
        why = ""
        try:
            self._chat.goto(self.chat_url, _NAVIGATE_TIMEOUT_MS)
            self._chat.wait(_SPA_SETTLE_MS)
            landed = self._chat.url
        except Exception as e:
            landed, why = "", f": {e}"
        if _on_chat_page(landed, self.chat_url):
            return
        self._return_blocked_until = now + _RETURN_RETRY_SECONDS
        then = ("that was the last return; the tab is left for a person" if self._returns_spent()
                else f"next attempt in {int(_RETURN_RETRY_SECONDS)}s at the earliest")
        self._note_repair(
            f"the tab is not on the chat page after {number} return{'s' if number > 1 else ''} "
            f"(now {_without_query(landed) or 'unreadable'}{why}); {then}"
        )

    def _next_tick_ms(self) -> int:
        """How long to wait before the next pass.

        Resampled every tick rather than fixed: polling on an exactly constant
        beat is a bot signature in its own right, independent of anything the
        client types. While the page waits for a person the cadence drops to
        a deliberately slow constant -- there is nothing to do but wait for a
        human, and precision buys nothing.
        """
        if self._page_state in _WAITING_FOR_A_PERSON:
            return int(_BLOCKED_TICK_SECONDS * 1000)
        return sample_tick_ms(self._tick_min_seconds, self._tick_max_seconds)

    def _detect_page_state(self) -> str:
        """Classify what the attached tab is currently showing.

        Every outcome is one of ``PAGE_STATES``, and only a fully rendered
        chat page is ``PAGE_READY``: anything else is a page this must not
        type into. A challenge outranks a logout because it is both the more
        urgent thing to stop for and the more informative thing to log; both
        outrank the URL, since a logout can happen on any route. Sets
        ``_page_detail`` alongside, for the states that need one.
        """
        self._covered = False
        try:
            url = self._chat.url
        except Exception as e:
            self._page_detail = str(e)
            return PAGE_UNREADABLE
        read = self._chat.detect_state()
        if not read.ok:
            self._page_detail = read.error
            self._open_sec_uid = ""
            return PAGE_UNREADABLE
        state = read.value
        self._open_sec_uid = state.get("open_sec_uid") or ""

        self._page_detail = ""
        if state.get("challenge"):
            return PAGE_CHALLENGE
        if state.get("logged_out"):
            return PAGE_LOGGED_OUT
        if not _on_chat_page(url, self.chat_url):
            self._page_detail = _without_query(url)
            return PAGE_WRONG_PAGE
        if state.get("chat_ready"):
            return self._ready_or_not(state)
        if state.get("ready_state") != "complete":
            return PAGE_LOADING
        return PAGE_CHAT_NOT_RENDERED

    def _ready_or_not(self, state: dict) -> str:
        """A rendered chat page is ready only if its rows can be read and
        nothing lies over it; otherwise it is chat_not_rendered, with
        ``_page_detail`` saying which. Neither needs a state of its own: both
        mean "the chat is on screen, and this client cannot use it"."""
        found, parsed = state.get("rows_found") or 0, state.get("rows_parsed") or 0
        if found and not parsed:
            self._page_detail = (
                f"{found} conversation row(s) on the page and none readable: the page "
                "changed under page/selectors.py"
            )
            return PAGE_CHAT_NOT_RENDERED
        if state.get("covered"):
            self._covered = True
            self._page_detail = "something covers the chat (a dialog, or the login screen)"
            return PAGE_CHAT_NOT_RENDERED
        return PAGE_READY

    def _note_page_state(self, state: str, event: bool = False):
        """Record a classification of the tab: every one is the heartbeat
        (``status().checked_at_ms``); a change is also logged once, by its
        name, and told to the page-state listeners. ``event``: a repair
        action or its outcome (supervisor.py), told even when the state stays
        ``starting``.

        A logout persists until a human fixes it, so logging it every tick
        would bury everything else in the log within minutes. Returns the
        state as published: a ready page reads page_unreadable while the
        loop's passes keep failing (_pass_failed).
        """
        if state == PAGE_READY and self._failed_passes >= _FAILED_PASSES_UNREADABLE:
            state, self._page_detail = PAGE_UNREADABLE, self._failing_detail
        at_ms = self._clock()
        if state == PAGE_READY:
            self._returns_in_a_row = 0  # back on the chat page: returns count anew
            if self._first_start_ms is None:
                # The first ready read starts the first-sight clock (owner,
                # 2026-11-16): nothing before it is new. The listeners hear
                # this read at the same time, which is how a host stores it.
                self._first_start_ms = at_ms
        self._reading = (state, self._page_detail, at_ms, self._reload_allowed(state))
        if state == self._page_state and not event:
            return state
        # Nothing about inbound tracking is reset here. Positions used to be,
        # every time the page left "ready" (even for one unreadable tick),
        # which re-baselined every fan and silently skipped whatever arrived
        # meanwhile. A mark is a server-assigned sequence, and a re-render
        # does not change it.
        if state == PAGE_WRONG_PAGE:
            self._wrong_page_since = time.time()
        self._page_state = state
        if state != PAGE_READY:
            self._fail_pending_roster_reads()
        prefix = f"[Douyin4u] page state {state}:"
        detail = self._page_detail
        if state == PAGE_READY:
            logger.info(f"{prefix} chat page is ready")
        elif state == PAGE_CHALLENGE:
            logger.error(
                f"{prefix} a verification is on screen (a bot check, or the face or SMS check after "
                "a login) -- sending is "
                "suspended. Solve it by hand in the attached browser; do not "
                "restart at it."
            )
        elif state == PAGE_LOGGED_OUT:
            logger.error(
                f"{prefix} the Douyin session is logged out -- sending is "
                "suspended until someone logs back in by hand in the attached "
                "browser."
            )
        elif state == PAGE_WRONG_PAGE:
            then = ("its returns are spent: a person brings it back" if self._returns_spent()
                    else f"returning it in about {int(_WRONG_PAGE_GRACE_SECONDS)}s")
            logger.warning(f"{prefix} the attached tab is on {detail or 'another page'}, not the chat page -- {then}")
        elif state == PAGE_LOADING:
            logger.info(f"{prefix} the chat page is still loading")
        elif state == STATE_STARTING:
            logger.warning(f"{prefix} {detail}")
        elif state == PAGE_CHAT_NOT_RENDERED:
            logger.warning(
                f"{prefix} {detail} -- nothing is read or sent until it clears" if detail else
                f"{prefix} the chat page loaded but shows no conversation list, tabs "
                "or composer -- reload the tab; if it persists, Douyin changed the "
                "page and page/selectors.py needs updating"
            )
        else:
            logger.error(f"{prefix} could not read the attached tab: {detail}")
        for callback in list(self._state_listeners):
            try:
                callback(state, detail or None, at_ms)
            except Exception as e:
                logger.error(f"[Douyin4u] page-state listener {callback} failed: {e}")
        return state

    # ----------------------------------------------------------- page reads
    def _one_to_one_rows(self, roster: list) -> list:
        """The one-to-one rows of this roster read: only what the roster
        currently renders, there being no address book behind the page to ask.
        ``last_message_at_ms`` and ``last_seq`` are the time and the number
        (``indexInConversationV2``) of the row's newest message, or None when
        the page gave none."""
        return [
            {
                "sec_uid": row["sec_uid"],
                "nickname": row.get("nickname") or "",
                "is_stranger": bool(row.get("is_stranger")),
                "last_message_at_ms": newest_at_ms(row),
                "last_seq": newest_seq(row),
            }
            for row in roster
            if row.get("sec_uid") and not row.get("is_group")
        ]

    def _open_conversation(self, index: int, sec_uid: str) -> bool:
        """Click roster row *index* and verify it is really *sec_uid* now.

        The verification is the panel itself, polled until it shows
        *sec_uid*'s own messages, rather than trusting that the row clicked
        is still the one at that position -- the list can reorder between
        reading it and clicking it as new messages arrive. A mismatch means
        "don't touch it", never "best guess and proceed": misrouting a reply
        to the wrong fan is the one mistake this client cannot silently make.

        The tab is brought to the front here because both directions click
        through this (see ChatPage.bring_to_front).
        """
        self._chat.bring_to_front()
        try:
            self._chat.click_row(index, timeout_ms=8000)
        except Exception as e:
            logger.warning(f"[Douyin4u] could not click conversation row {index}: {e}")
            return False
        shown = []

        def panel_shows_it():
            read = self._chat.read_panel()
            # An unreadable panel verifies nothing, so it is a mismatch too.
            panel = read.value if read.ok else {}
            shown[:] = [panel.get("active_sec_uid")]
            items = panel.get("items") or []
            # No roster row exists without a message, so an empty list is one
            # still loading, and rows of another conversation the previous one's.
            return (panel.get("active_sec_uid") == sec_uid and bool(items)
                    and not read_panel_messages(items, panel.get("active_short_id") or "").foreign)

        if self._chat.wait_until(panel_shows_it, _OPEN_BUDGET_MS, _OPEN_POLL_MS):
            return True
        logger.warning(
            f"[Douyin4u] opened conversation does not match expected sec_uid "
            f"(wanted {sec_uid!r}, the panel shows {shown[0] if shown else None!r}); skipping"
        )
        return False
