# encoding:utf-8

"""The client's outbound side: type a reply the way a person would, and
believe it went out only when the page shows it.

Functions, each handed what it needs: the ``ChatPage`` and, for a whole
reply, how to open a conversation, how to type one line and whom to tell a
line went out. Only the client's page thread calls them (``Douyin._run_sends``
reaches ``send_reply`` through ``_send_now``), because every step touches the
thread-bound page.

Two rules shape everything here:

* **Every keystroke is humanized** (``type_like_a_person``). A fixed 25ms
  interval preceded the 2026-09-15 logout; see humanize.py.
* **Only the page is proof.** An empty composer after Enter is not a send --
  Escape, a stray click or the operator clearing the box empties it just as
  well -- so a line counts as sent only when a new bubble of the account's own
  reading as that line appears on the panel (``confirm_sent``).
"""

import logging
from typing import NamedTuple, Optional

from douyin4u.dymsg import TYPE_IMAGE
from douyin4u.humanize import (
    sample_click_to_type_ms,
    sample_inter_line_ms,
    sample_pre_enter_ms,
    sample_reading_ms,
    time_keys,
)
from douyin4u.ime import plan_line
from douyin4u.page.selectors import MESSAGE_KINDS

logger = logging.getLogger(__name__)

# After Enter, the panel is polled for the line's own new bubble this often,
# and for this long at most. The line is confirmed the moment the bubble
# shows, so the wait is the time until it does, not a fixed one (the same
# 2.7 s budget the old fixed 1.5 s + 1.2 s added up to). A bubble that has not
# shown by then is far more likely a send that did not happen than a slow
# paint. Enter-to-bubble on the live page is not measured yet.
_CONFIRM_POLL_MS = 100
_CONFIRM_BUDGET_MS = 2700
# An image's bubble is polled the same way after the click, but for this long
# (douyin-mcp.md, ruled 2026-11-17): the bubble waits on an upload, not a paint.
# Live, a small image got its ids 11.5 s after the click, so 2.7 s ended the
# ordinary image job as an error that turned into success seconds later. Still
# a bound: confirmed the moment the ids show, refused the moment the bubble is
# marked failed. The page thread reads nothing else meanwhile, and 30 s stays
# well inside the 90 s after which it counts as hung.
_IMAGE_CONFIRM_BUDGET_MS = 30_000

# An image's send-file dialog, polled for after the file is set, this often and
# for this long at most.
_DIALOG_POLL_MS = 100
_DIALOG_BUDGET_MS = 3000
# How long a click on one of the dialog's buttons is given to land.
_DIALOG_CLICK_MS = 3000


def alnum_only(value: str) -> str:
    """Keep only the characters Douyin's composer and panel reliably render
    as text. CJK counts as alphanumeric to ``str.isalnum``, so Chinese is kept
    in full; an emoji can render as an ``<img>`` and drop out of ``innerText``
    (the composer does this), so it is dropped on both sides of a comparison.
    Used wherever typed, sent, stored and on-screen text have to be matched:
    the composer check, the echo filter, and "is this own message a reply
    already in history".
    """
    return "".join(ch for ch in (value or "") if ch.isalnum())


def reply_lines(text: str) -> list:
    """The separate messages a reply goes out as: one per non-empty line."""
    return [ln.strip() for ln in (text or "").split("\n") if ln.strip()]


class ImageLine(str):
    """The one line of an image send: the file's path. A ``str``, so it goes
    wherever a line does -- ``LineOutcome.line``, ``before_enter``, the sent
    listeners -- and ``isinstance(line, ImageLine)`` tells it from typed text
    (a reply that reads like a path is still a ``str``)."""


def composer_holds(typed, text: str) -> bool:
    """Did ``text`` actually land in the composer?

    Deliberately not equality: an emoji drops out of ``innerText`` entirely
    (see ``alnum_only``), which for a fan-facing persona is most
    replies. Compare only the characters the composer is known to keep as
    text, and treat an empty composer as the real failure.
    """
    typed = (typed or "").strip()
    if not typed:
        return False

    expected = alnum_only(text)
    if not expected:
        # Nothing but emoji/punctuation: a non-empty composer is all the
        # confirmation available.
        return True
    return alnum_only(typed) == expected


# What one line came to. A line is sent only when its own new bubble is on
# the panel. Not sent: Enter was never pressed, or the page refused the line
# (the composer kept it). Unconfirmed: Enter was pressed and nothing on the
# page says whether the line left -- it may be on the fan's screen.
LINE_SENT = "sent"
LINE_NOT_SENT = "not_sent"
LINE_UNCONFIRMED = "unconfirmed"

# Why a send stopped, or why a line was not sent. Words, not numbers, so a
# caller maps them to its own errors (the contract's TARGET_UNVERIFIABLE,
# SEND_REJECTED_BY_CLIENT, ...) without parsing a log.
REASON_ROSTER_UNREADABLE = "roster_unreadable"      # before any line
REASON_ROW_NOT_ON_SCREEN = "row_not_on_screen"      # before any line
REASON_OPEN_FAILED = "open_failed"                  # before any line
REASON_COMPOSER_CLICK_FAILED = "composer_click_failed"
REASON_FILE_DIALOG = "file_dialog"                  # the file was set and no usable send-file dialog came up
REASON_COMPOSER_UNREADABLE = "composer_unreadable"
REASON_COMPOSER_UNFOCUSED = "composer_unfocused"
REASON_TYPING_FAILED = "typing_failed"
REASON_READBACK_MISMATCH = "readback_mismatch"
REASON_COMMIT_HOOK_FAILED = "commit_hook_failed"    # the caller's before_enter raised
REASON_PAGE_NOT_READY = "page_not_ready"            # a logout, a challenge, the tab gone
REASON_WRONG_CONVERSATION = "wrong_conversation"    # the open conversation is not the target
REASON_RAISED = "raised"                            # an error, before this line's Enter
REASON_ERROR_AFTER_ENTER = "error_after_enter"      # an error, after this line's Enter
REASON_ENTER_FAILED = "enter_failed"                # the key press, or an image's send click, raised
REASON_REFUSED = "refused"                          # Enter, and the composer kept the line
REASON_CONFIRM_TIMEOUT = "confirm_timeout"          # Enter, and no new bubble
REASON_PANEL_UNREADABLE = "panel_unreadable"        # no panel to count bubbles on
REASON_UNCONFIRMABLE = "unconfirmable"              # nothing in the line a bubble can match
# A send the client answered without the page thread: no key was pressed, and none will be.
REASON_NOT_RUNNING = "not_running"                  # the page thread is not running, or ended with it queued
REASON_EMPTY = "empty"                              # no line to send, or nobody to send it to
REASON_CANCELLED = "cancelled"                      # withdrawn by its caller before it started


class SendStopped(Exception):
    """What a send's ``pause`` raises when the page it waits on may no longer
    be touched: the beat inside the wait found it not ready, or another
    conversation open (loop._send_pause). The send stops there, between two
    keystrokes at the latest, and nothing more is done to the page, not even
    clearing what was typed: a line it stops is not sent, its Enter never
    pressed. ``reason`` is the guard's."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason
        self.first_key_at_ms: Optional[int] = None


class LineOutcome(NamedTuple):
    """One line's fate: ``outcome`` is LINE_SENT, LINE_NOT_SENT or
    LINE_UNCONFIRMED, ``reason`` why it is not sent, ``entered`` whether
    Enter was pressed for it, and optional stage timestamps (epoch ms)."""

    line: str
    outcome: str
    reason: str = ""
    entered: bool = False
    first_key_at_ms: Optional[int] = None
    enter_at_ms: Optional[int] = None
    confirmed_at_ms: Optional[int] = None


class SendResult(NamedTuple):
    """What one send came to.

    ``lines`` holds each attempted line's ``LineOutcome`` in order: a Douyin
    reply is sent one line per message and can stop partway. ``reason`` says
    why the send stopped short (empty when it did not). A send the client
    answered without the page thread has no lines, and its reason says which:
    ``not_running``, ``empty`` or ``cancelled``. The last promises more than
    "no answer": the send was withdrawn before a single key was pressed, so it
    will never go out later.
    """

    lines: tuple = ()
    reason: str = ""


class SendReport:
    """One reply in progress, line by line, as the page thread sends it.

    Kept outside the steps that fill it, so an error in the middle of a
    reply cannot take the record of the lines already sent with it: a reply
    reported as "nothing went out" is one a caller sends again.
    """

    def __init__(self, lines):
        self.lines = list(lines)
        self.outcomes = []
        # Why the send stopped other than at a line: before the first one
        # (the row, the click), or between two.
        self.reason = ""
        self._current = None
        self._entered = False

    def begin(self, line: str) -> None:
        self._current, self._entered = line, False

    def entering(self) -> None:
        """The line in progress is about to have its Enter pressed."""
        self._entered = True

    def finish(self, outcome: LineOutcome) -> None:
        self.outcomes.append(outcome)
        self._current = None

    def interrupt(self, reason: str = REASON_RAISED, *, first_key_at_ms: Optional[int] = None) -> None:
        """An error, or a stop (``SendStopped``, *reason*), ended the send.
        The line in progress, if any, ends unconfirmed when its Enter was
        reached, else not sent."""
        if self._current is None:
            self.reason = self.reason or reason
        elif self._entered:
            self.finish(LineOutcome(self._current, LINE_UNCONFIRMED, REASON_ERROR_AFTER_ENTER, True,
                                    first_key_at_ms=first_key_at_ms))
        else:
            self.finish(LineOutcome(self._current, LINE_NOT_SENT, reason,
                                    first_key_at_ms=first_key_at_ms))

    @property
    def sent(self) -> int:
        return sum(1 for o in self.outcomes if o.outcome == LINE_SENT)

    def result(self) -> SendResult:
        stopped = next((o.reason for o in self.outcomes if o.outcome != LINE_SENT), "")
        return SendResult(tuple(self.outcomes), self.reason or stopped)


def send_reply(chat, sec_uid: str, text: str, *, open_conversation, type_line,
               notify_sent, before_enter=None, guard=None, pause=None, clock=None) -> SendReport:
    """Type and send one reply, a line per message; the ``SendReport``.

    How many lines went out is what a host's quota should be charged for: a
    multi-line reply is several messages as far as Douyin is concerned.
    ``open_conversation(index, sec_uid)`` clicks a roster row and verifies it,
    ``type_line(line, before_enter)`` sends one line and answers its
    ``LineOutcome``, and ``notify_sent(sec_uid, line)`` hears of each line
    that was sent. ``before_enter(sec_uid, index, line)``, when given, runs
    right before each line's Enter (see Douyin.submit_text). ``guard()``, when
    given, is asked before each line's first key and again before its Enter
    (see send_line). ``pause(ms)``, when given, waits out the reading pause
    and the gaps between lines (the client's, which reads the conversation
    in them); ``notify_sent`` runs before the next one, so a line's own
    bubble is never read before its caller heard it was sent.
    """
    # A multi-line reply is sent as separate messages, closer to how a
    # person chats than one message with embedded newlines (Enter sends;
    # there is no tested in-composer soft-newline path).
    report = SendReport(reply_lines(text))
    if not report.lines:
        return report
    try:
        _send_lines(chat, sec_uid, text, report, open_conversation=open_conversation,
                    type_line=type_line, notify_sent=notify_sent, before_enter=before_enter,
                    guard=guard, pause=pause or chat.wait)
    except SendStopped as e:
        logger.error(f"[Douyin4u] send to {sec_uid} stopped where it was: {e.reason}")
        report.interrupt(e.reason, first_key_at_ms=e.first_key_at_ms)
    except Exception as e:
        logger.error(f"[Douyin4u] send to {sec_uid} failed partway: {e}")
        report.interrupt()
    if report.sent:
        logger.info(f"[Douyin4u] sent {report.sent} line(s) to {sec_uid}")
    return report


def _reach_conversation(chat, sec_uid, report, *, open_conversation, pause, reading_chars):
    """The first steps of any send: *sec_uid*'s roster row, with its
    conversation open and read. The row, or None with ``report.reason`` saying
    why the send cannot start. ``reading_chars`` sizes the reading pause that
    follows a click this send made (a reply's length; an image has no text)."""
    read = chat.read_roster()
    if not read.ok:
        logger.error(f"[Douyin4u] cannot send to {sec_uid}: the conversation list could not be read")
        report.reason = REASON_ROSTER_UNREADABLE
        return None
    row = next((r for r in read.value.rows if r.get("sec_uid") == sec_uid), None)
    if row is None:
        logger.error(
            f"[Douyin4u] cannot send to {sec_uid}: not in the currently visible "
            "conversation list (searching or scrolling for it is not supported)"
        )
        report.reason = REASON_ROW_NOT_ON_SCREEN
        return None

    # No bring_to_front here: reads work on a background tab, and the clicks
    # that follow raise the tab themselves, right before them (the row's click
    # in open_conversation, the composer's in send_line); the dialog's clicks
    # in send_image_line do not, so that function raises the tab once itself,
    # before it sets its file.
    if not row.get("is_active"):
        if not open_conversation(row["index"], sec_uid):
            logger.error(f"[Douyin4u] send to {sec_uid} aborted: could not open the right conversation")
            report.reason = REASON_OPEN_FAILED
            return None
        # Reading time. Nobody starts typing the instant a conversation opens.
        #
        # Only after a click this client just made. When the conversation was
        # already open -- the usual case, since a fan's message is read where
        # it arrived -- the last thing the page saw was that message, followed
        # by the host's seconds of thinking. The gap this pause creates is
        # already there, and pausing again only made every such reply wait
        # another 0.6-6s on top of it.
        pause(sample_reading_ms(reading_chars))
    return row


def _send_lines(chat, sec_uid, text, report, *, open_conversation, type_line, notify_sent,
                before_enter, guard, pause) -> None:
    """send_reply's steps, filling *report* as they go."""
    if _reach_conversation(chat, sec_uid, report, open_conversation=open_conversation, pause=pause,
                           reading_chars=len(text or "")) is None:
        return

    for position, line in enumerate(report.lines):
        # The gap before a line is that line's: a stop in it leaves the line not sent.
        report.begin(line)
        if position:
            pause(sample_inter_line_ms(len(line)))

        def commit(index=position, line=line):
            if before_enter is not None:
                before_enter(sec_uid, index, line)
            report.entering()

        outcome = type_line(line, commit, guard=guard)
        report.finish(outcome)
        if outcome.outcome in (LINE_SENT, LINE_UNCONFIRMED):
            # Before the next panel read can see this bubble come back as the
            # account's own message -- see Douyin.add_sent_listener. A line
            # whose bubble was not seen in time may be on the fan's screen, and
            # its bubble, when it shows, is the account's own as well.
            notify_sent(sec_uid, line)
        if outcome.outcome != LINE_SENT:
            logger.error(
                f"[Douyin4u] send to {sec_uid} stopped at line {position + 1} of "
                f"{len(report.lines)} ({outcome.outcome}: {outcome.reason}): {line[:40]!r}"
            )
            break


def _guard_stop(guard, when: str, line: str) -> str:
    """Ask the caller's guard before a step that acts on the page: "" when it
    may go ahead, else the reason it may not, logged. Nothing more is done to
    the page then, not even clearing what was typed: a page that is not ready
    is left alone, and a composer that may now be another fan's is not ours to
    touch."""
    reason = guard() if guard is not None else ""
    if reason:
        logger.error(f"[Douyin4u] line stopped {when}: {reason}: {line[:40]!r}")
    return reason


def send_line(chat, text: str, before_enter=None, guard=None, pause=None, clock=None) -> LineOutcome:
    """Type one line into the open conversation and send it; its outcome.

    ``guard()``, when given, answers "" when the page may be touched and a
    reason when it may not; it is asked before the line's first key (the
    composer's clear counts) and again right before Enter, because a
    challenge, a logout or a reload can arrive at any point of a reply that
    takes seconds per line. ``before_enter()``, when given, runs right before
    Enter is pressed. If it raises, Enter is not pressed and the line is not
    sent. ``pause(ms)``, when given, waits out the keystrokes and the beat
    before Enter; from Enter on, every wait is a plain one (see
    confirm_sent). A ``SendStopped`` it raises goes to the caller, with
    nothing more done to the page.
    """
    pause = pause or chat.wait
    now = clock or (lambda: None)
    first_key_at = None
    enter_at = None

    def not_sent(reason, entered=False):
        return LineOutcome(text, LINE_NOT_SENT, reason, entered,
                           first_key_at_ms=first_key_at, enter_at_ms=enter_at)

    reason = _guard_stop(guard, "before its first key", text)
    if reason:
        return not_sent(reason)

    # Reads work on a background tab, but a click requires the element to be
    # visible in the foreground tab and fails with "element is not visible" on
    # one a person merely switched away from in the same window (confirmed
    # live 2026-09-16) -- a conversation that is already open included. So the
    # tab is raised for every line, right before its click, not once per
    # reply: the reading pause of up to 6s and the gaps of up to 5s between
    # lines come before it, and a tab switched away during either one leaves
    # the click failing on an invisible element.
    chat.bring_to_front()

    # A caret already in the composer -- the line before left it there, Enter
    # does not move it -- is typed on without a click, as a person does: a
    # click before every line would be a pattern of its own (review
    # 2026-11-16, M1). Otherwise the click, and the beat before the first key.
    state = chat.composer_state()
    if not (state.ok and state.value.get("focused")):
        try:
            chat.click_composer(timeout_ms=8000)
        except Exception as e:
            logger.error(f"[Douyin4u] could not focus the composer: {e}")
            clear_composer(chat)
            return not_sent(REASON_COMPOSER_CLICK_FAILED)
        pause(sample_click_to_type_ms())
    clear_composer(chat)

    # Typing goes wherever the caret is. A composer that does not hold it
    # scatters the reply across the page instead of sending it, so this
    # stops before the first keystroke rather than finding out afterwards.
    state = chat.composer_state()
    if not (state.ok and state.value.get("focused")):
        logger.error(
            "[Douyin4u] the composer does not hold the caret after being clicked; "
            "aborting this line rather than typing into whatever does"
        )
        return not_sent(REASON_COMPOSER_UNFOCUSED if state.ok else REASON_COMPOSER_UNREADABLE)

    # Counted before the send so the confirmation below can tell this
    # line's own bubble from an identical one sent earlier in the same
    # conversation -- the text alone cannot.
    expected = alnum_only(text)
    baseline = None
    if expected:
        baseline = own_bubble_count(chat, expected)
        if baseline is None:
            # Nothing after Enter could confirm the line, so it is not sent:
            # a panel that cannot be read now is a page going wrong, and a
            # line pressed into it would only come back unconfirmed.
            logger.error("[Douyin4u] the panel cannot be read, so this line could not be confirmed; not typing it")
            return not_sent(REASON_PANEL_UNREADABLE)

    first_key_at = now()
    try:
        type_like_a_person(chat, text, pause)
    except SendStopped as e:
        e.first_key_at_ms = first_key_at
        raise  # the page may not be touched: what was typed stays
    except Exception as e:
        logger.error(f"[Douyin4u] could not type into composer: {e}")
        clear_composer(chat)
        return not_sent(REASON_TYPING_FAILED)

    state = chat.composer_state()
    typed = state.value if state.ok else {}
    if not composer_holds(typed.get("text"), text):
        lost_focus = "" if typed.get("focused") else " (the composer lost the caret while typing)"
        logger.error(
            f"[Douyin4u] composer content mismatch after typing "
            f"(got {typed.get('text') if state.ok else state.error!r}){lost_focus}; aborting this line"
        )
        clear_composer(chat)
        return not_sent(REASON_READBACK_MISMATCH if state.ok else REASON_COMPOSER_UNREADABLE)

    # The beat where a person re-reads what they just wrote.
    try:
        pause(sample_pre_enter_ms())
    except SendStopped as e:
        e.first_key_at_ms = first_key_at
        raise
    reason = _guard_stop(guard, "before its Enter", text)
    if reason:
        return not_sent(reason)
    if before_enter is not None:
        try:
            before_enter()
        except Exception as e:
            # The caller could not record that this line is about to go, so
            # it does not go: a line sent without its record is the one the
            # caller could later send twice.
            logger.error(f"[Douyin4u] the hook before Enter failed, so the line was not sent: {e}")
            clear_composer(chat)
            return not_sent(REASON_COMMIT_HOOK_FAILED)
    enter_at = now()
    try:
        chat.press("Enter")
    except Exception as e:
        logger.error(f"[Douyin4u] Enter key press failed: {e}")
        # Whether the key reached the page is not known.
        return LineOutcome(text, LINE_UNCONFIRMED, REASON_ENTER_FAILED, entered=True,
                           first_key_at_ms=first_key_at, enter_at_ms=enter_at)
    return confirm_sent(chat, text, expected, baseline,
                        clock=clock, first_key_at_ms=first_key_at, enter_at_ms=enter_at)


def own_bubble_count(chat, expected: str):
    """How many of the account's own bubbles on the open panel read as
    *expected*. ``None`` when the panel could not be read at all.

    Counted off the raw rows rather than through ``read_panel_messages``:
    a bubble just sent carries no ``serverId`` yet, so ingest.py
    deliberately stops before it and would never show the
    very message this is trying to find.
    """
    read = chat.read_panel()
    if not read.ok:
        return None
    return sum(
        1
        for item in (read.value.get("items") or [])
        if item.get("is_me") and alnum_only(item.get("text") or "") == expected
    )


def confirm_sent(chat, text: str, expected: str, baseline, *,
                 clock=None, first_key_at_ms: Optional[int] = None,
                 enter_at_ms: Optional[int] = None) -> LineOutcome:
    """After Enter: what the page says became of the line.

    The panel is polled until a new bubble of the account's own reads as the
    line (sent), for ``_CONFIRM_BUDGET_MS`` at most. An empty composer is not
    proof of a send, and treating it as one is how replies a fan never
    received came to read as delivered (2026-09-17). See the module
    docstring.

    Without a bubble: a composer that still holds the line was refused by
    the page (not sent: there is no send button to fall back on, probed
    2026-09-21, and pressing Enter again would only repeat whatever the page
    refused); otherwise the line is unconfirmed. Fails closed: a line nothing
    can confirm -- an emoji-only line, whose text the comparison drops
    entirely, or a panel that cannot be read -- is unconfirmed, never sent. A
    caller can act on "unconfirmed" (look at the conversation, stand down); a
    "sent" that was a guess it cannot.
    """
    def settled():
        if not expected:
            # No bubble can be matched: only the composer emptying is waited for.
            state = chat.composer_state()
            return state.ok and not state.value.get("text")
        count = own_bubble_count(chat, expected)
        # The reason is truthy, so an unreadable panel ends the wait at once.
        return REASON_PANEL_UNREADABLE if count is None else count > baseline

    answer = chat.wait_until(settled, _CONFIRM_BUDGET_MS, _CONFIRM_POLL_MS)
    if answer is True and expected:
        confirmed_at = clock() if clock is not None else None
        return LineOutcome(text, LINE_SENT, entered=True,
                           first_key_at_ms=first_key_at_ms, enter_at_ms=enter_at_ms,
                           confirmed_at_ms=confirmed_at)

    after = chat.composer_state()
    # An unreadable composer is not taken as "kept the line".
    if after.ok and after.value.get("text"):
        # Something blocked the send: a length cap, a rate limit, a filter.
        logger.error(f"[Douyin4u] line was not sent (composer still holds text): {text[:40]!r}")
        clear_composer(chat)
        return LineOutcome(text, LINE_NOT_SENT, REASON_REFUSED, entered=True,
                           first_key_at_ms=first_key_at_ms, enter_at_ms=enter_at_ms)
    reason = REASON_UNCONFIRMABLE if not expected else (
        answer if answer == REASON_PANEL_UNREADABLE else REASON_CONFIRM_TIMEOUT)
    logger.error(
        f"[Douyin4u] no bubble of this line confirmed it ({reason}), so whether "
        f"it reached the fan is not known: {text[:40]!r}"
    )
    return LineOutcome(text, LINE_UNCONFIRMED, reason, entered=True,
                       first_key_at_ms=first_key_at_ms, enter_at_ms=enter_at_ms)


def type_like_a_person(chat, text: str, pause=None):
    """Type *text* key by key: the presses ime.plan_line plans from the IME's
    mode (pinyin compositions for Han characters, the US keyboard for the
    rest), held and spaced as humanize.time_keys samples them.

    Typing one character at a time with sampled gaps replaced a fixed 25ms
    interval, exactly the signature that preceded the 2026-09-15 logout:
    perfectly even keystrokes, which the page's own input telemetry reports
    server-side. The keys replaced bare text insertions for every Han
    character (review 2026-11-16, F15): a shape no keyboard produces.

    The cost is real: a long reply takes seconds to type, and this is the
    same thread that scans for inbound messages, so the client reads nothing
    else while it types, except for what ``pause`` reads in its waits (the
    client's reads the conversation being typed into). A key's own dwell is
    the page's wait; the gap after it is ``pause``'s, so a stop comes between
    two keys.
    """
    pause = pause or chat.wait
    keys, _mode = plan_line(text, chat.ime_mode)
    for key in time_keys(keys):
        chat.press_key(key)
        pause(key.after)


def clear_composer(chat):
    """Leave the composer empty, before typing and after any failure.

    Typing appends at the cursor, so text a failed line left behind would
    be prepended to the next one; ``composer_holds`` would then reject
    every subsequent line and sending would stay stuck until a human
    emptied the box by hand. Human-paced typing widens the window for a
    mid-line failure from milliseconds to seconds, which is what made this
    worth doing explicitly instead of trusting Enter to clear it.
    """
    try:
        state = chat.composer_state()
        # Nothing to clear, or nothing known: pressing keys at a composer
        # that cannot be read would be blind.
        if not (state.ok and state.value.get("text")):
            return
        # Playwright's ControlOrMeta is Meta on macOS and Control elsewhere:
        # Control+A on macOS only moves the caret to the line's start.
        chat.press("ControlOrMeta+KeyA")
        chat.press("Backspace")
    except Exception as e:
        logger.warning(f"[Douyin4u] could not clear the composer: {e}")


# ================================================================ an image
def send_image(chat, sec_uid: str, path: str, *, open_conversation, notify_sent,
               before_enter=None, guard=None, pause=None, clock=None) -> SendReport:
    """Send the image file at *path* to *sec_uid*'s conversation; the
    ``SendReport`` of its one line (an ``ImageLine``).

    The way to the conversation is a text send's (``_reach_conversation``);
    the line itself is ``send_image_line``. ``notify_sent(sec_uid, line)``
    hears of the image right after the click on 「发送（1）」 and
    ``before_enter(sec_uid, 0, line)`` runs right before it, as for a typed
    line.
    """
    line = ImageLine(path)
    report = SendReport([line])
    try:
        row = _reach_conversation(chat, sec_uid, report, open_conversation=open_conversation,
                                  pause=pause or chat.wait, reading_chars=0)
        if row is None:
            return report
        report.begin(line)

        def commit():
            if before_enter is not None:
                before_enter(sec_uid, 0, line)
            report.entering()

        outcome = send_image_line(chat, line, row.get("nickname") or "", commit, guard, pause,
                                  on_click=lambda: notify_sent(sec_uid, line), clock=clock)
        report.finish(outcome)
        if outcome.outcome != LINE_SENT:
            logger.error(f"[Douyin4u] image to {sec_uid} not confirmed ({outcome.outcome}: {outcome.reason})")
    except SendStopped as e:
        logger.error(f"[Douyin4u] image to {sec_uid} stopped where it was: {e.reason}")
        report.interrupt(e.reason)
    except Exception as e:
        logger.error(f"[Douyin4u] image to {sec_uid} failed partway: {e}")
        report.interrupt()
    if report.sent:
        logger.info(f"[Douyin4u] sent an image to {sec_uid}")
    return report


def send_image_line(chat, line: ImageLine, nickname: str, before_enter=None, guard=None,
                    pause=None, on_click=None, clock=None) -> LineOutcome:
    """Send the image *line* names into the open conversation, through the
    composer's file input and the dialog it opens; its outcome.

    The walk (measured live 2026-11-16): set the file; the dialog opens titled
    「发送给<nickname>」, which is checked against *nickname* on letters and
    digits only (a nickname with none cannot tell anyone apart: the secUid
    guard alone stands then); click 「发送（1）」; the bubble shows 发送中 with
    no ids, then gets them. ``guard()`` is asked before the file is set and
    again before the click, as a text line's is before its first key and its
    Enter; a guard (or a stop from ``pause``) that finds another conversation
    open, a title that names someone else, or any other stop before the click
    cancels the dialog at once, while a page that is not ready is left alone:
    its dialog is closed once the page reads ready again (the page thread's
    ``_close_dialog_left_open``), and one found open when the file is about to
    be set is closed first. ``before_enter()`` runs right before the click
    and, if it raises, the dialog is cancelled and nothing is sent.
    ``on_click()`` runs right after the click, before anything is read (the
    service's ledger line).

    After the click the panel is polled like a text line's, but for an
    image's own budget, ``_IMAGE_CONFIRM_BUDGET_MS``: a new image of the
    account's own with its ids and no marker is sent; a new one marked 发送失败
    is refused; neither in time is unconfirmed. The thread is not held for the
    upload beyond that: what the index shows later settles the job (contract,
    ``douyin_send_media``).
    """
    pause = pause or chat.wait

    def not_sent(reason):
        return LineOutcome(line, LINE_NOT_SENT, reason, False)

    reason = _guard_stop(guard, "before its file is set", line)
    if reason:
        return not_sent(reason)
    chat.bring_to_front()
    # One left up by a send stopped on a page that was not ready: the file is
    # never set a second time into an open dialog.
    cancel_file_dialog(chat)

    before = own_images(chat)
    if before is None:
        # Nothing after the click could confirm it: a panel that cannot be
        # read now is a page going wrong.
        logger.error("[Douyin4u] the panel cannot be read, so this image could not be confirmed; not sending it")
        return not_sent(REASON_PANEL_UNREADABLE)

    try:
        chat.set_file(str(line))
    except Exception as e:
        logger.error(f"[Douyin4u] could not hand the image to the composer: {e}")
        cancel_file_dialog(chat)  # it may have opened all the same
        return not_sent(REASON_FILE_DIALOG)
    dialog = chat.wait_until(lambda: _file_dialog(chat), _DIALOG_BUDGET_MS, _DIALOG_POLL_MS)
    if not dialog:
        logger.error("[Douyin4u] no send-file dialog with a title and a send button came up for the image")
        cancel_file_dialog(chat)
        return not_sent(REASON_FILE_DIALOG)
    if alnum_only(dialog["title"]) != alnum_only(nickname):
        logger.error(f"[Douyin4u] the send-file dialog names {dialog['title']!r}, not {nickname!r}; cancelled")
        cancel_file_dialog(chat)
        return not_sent(REASON_WRONG_CONVERSATION)

    # The beat where a person looks at the dialog before confirming it.
    try:
        pause(sample_pre_enter_ms())
        reason = _guard_stop(guard, "before its send click", line)
    except SendStopped as stop:
        reason = stop.reason
    if reason:
        # Nothing is clicked on a page that is not ready, not even 取消: the
        # page thread closes the dialog once it reads ready again.
        if reason != REASON_PAGE_NOT_READY:
            cancel_file_dialog(chat)
        return not_sent(reason)
    if before_enter is not None:
        try:
            before_enter()
        except Exception as e:
            logger.error(f"[Douyin4u] the hook before the click failed, so the image was not sent: {e}")
            cancel_file_dialog(chat)
            return not_sent(REASON_COMMIT_HOOK_FAILED)

    now = clock or (lambda: None)
    enter_at = now()
    clicked = None
    try:
        chat.send_file_modal(_DIALOG_CLICK_MS)
    except Exception as e:
        clicked = e
    if on_click is not None:
        on_click()
    if clicked is not None:
        logger.error(f"[Douyin4u] the click on the dialog's send button raised: {clicked}")
        # Whether it reached the page is not known.
        return LineOutcome(line, LINE_UNCONFIRMED, REASON_ENTER_FAILED, entered=True, enter_at_ms=enter_at)

    def settled():
        now = own_images(chat)
        if now is None:
            return REASON_PANEL_UNREADABLE
        if now[1] > before[1]:
            return REASON_REFUSED
        return bool(now[0] - before[0])

    answer = chat.wait_until(settled, _IMAGE_CONFIRM_BUDGET_MS, _CONFIRM_POLL_MS)
    if answer is True:
        return LineOutcome(line, LINE_SENT, entered=True, enter_at_ms=enter_at, confirmed_at_ms=now())
    if answer == REASON_REFUSED:
        logger.error("[Douyin4u] the page marked the image as not sent")
        return LineOutcome(line, LINE_NOT_SENT, REASON_REFUSED, entered=True, enter_at_ms=enter_at)
    reason = REASON_PANEL_UNREADABLE if answer == REASON_PANEL_UNREADABLE else REASON_CONFIRM_TIMEOUT
    logger.error(f"[Douyin4u] no delivered image bubble confirmed the send ({reason}), so whether it reached the fan is not known")
    return LineOutcome(line, LINE_UNCONFIRMED, reason, entered=True, enter_at_ms=enter_at)


def own_images(chat):
    """The account's own image bubbles on the open panel, as ``(delivered,
    failed)``: the server ids of those that have one and wear no marker, and
    how many wear the failed marker. ``None`` when the panel could not be read.

    Counted off the raw rows, like ``own_bubble_count``: a bubble still
    sending has no ids, and ingest.py stops before it.
    """
    read = chat.read_panel()
    if not read.ok:
        return None
    delivered, failed = set(), 0
    for item in read.value.get("items") or []:
        if not item.get("is_me") or MESSAGE_KINDS.get(item.get("raw_type")) != TYPE_IMAGE:
            continue
        if item.get("marker") == "failed":
            failed += 1
        elif not item.get("marker") and item.get("server_id") not in (None, "", "0"):
            delivered.add(item["server_id"])
    return frozenset(delivered), failed


def _file_dialog(chat):
    """The send-file dialog's read once it is open, titled and has its send
    button; else None."""
    read = chat.read_file_modal()
    dialog = read.value if read.ok else {}
    return dialog if dialog.get("open") and dialog.get("title") is not None and dialog.get("can_send") else None


def cancel_file_dialog(chat) -> None:
    """Click 取消 on the send-file dialog, if one is open. A failure is only
    logged: the send has already ended without one."""
    try:
        read = chat.read_file_modal()
        if read.ok and read.value.get("open"):
            chat.cancel_file_modal(_DIALOG_CLICK_MS)
    except Exception as e:
        logger.warning(f"[Douyin4u] could not cancel the send-file dialog: {e}")
