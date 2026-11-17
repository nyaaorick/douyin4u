# encoding:utf-8

"""The Douyin client: a real browser's chat page, driven the way its operator would.

There is no vendor SDK to wrap: Douyin's official private-message API requires
an authenticated enterprise/blue-V account and a review process, which a
personal-account digital avatar cannot get. This client instead drives the
same chat page a human operator would use, over Playwright attached to a
browser via Chrome DevTools Protocol (``connect_over_cdp``), and presents it
as a small client:

* ``start()`` attaches (starting the debug browser first if nothing listens),
* ``enable_receiving_msg()`` + ``get_msg()`` hand out each new message once,
  as a :class:`~douyin4u.dymsg.DyMsg` -- or a host names a sink
  (``Douyin(sink=...)``, see ``ingest.Sink``) that keeps the messages and
  each fan's position itself, with ``first_start_ms`` and ``active_hours``
  saying what a new fan's history is and when a conversation may be opened,
* ``submit_text()`` queues a reply from any thread and returns a handle;
  ``send_text()`` submits and waits for its ``SendResult``; ``submit_image()``
  queues a picture the same way,
* ``get_contacts()`` is the conversation roster last seen on screen,
* ``cleanup()`` detaches, and stops Chrome only if this client started it.

It starts the browser itself but never logs in: opening a browser is
mechanical and has one right answer, while authenticating a real account stays
an operator action performed once, out of band. A browser that comes up on
the login screen is reported as ``logged_out`` and waits for a human.

**The page is the main site's chat, ``www.douyin.com/chat?isPopup=1``** -- the
message window the right-hand sidebar of ``www.douyin.com/user/self`` opens.
Until 2026-09-21 it was the creator-center chat
(``creator.douyin.com/creator-micro/data/following/chat``), and that page must
not be driven again: every message sent from it that day, by automation and by
the operator's own hand alike, was stored by Douyin as visible to the sender
only (``ext["s:visible"]`` = the account's own uid,
``im_callback_status_code`` 8101). The account's phone showed each one as
sent; the fan never received any of them. ``_on_chat_page`` therefore accepts
only the main-site page, and a self-only message is flagged on its ``DyMsg``.

Two page facts drive nearly every design choice (see page/scripts.py for the
probe that established them):

1. **The fan's stable id (``secUid``) is not reachable through any DOM
   attribute.** It IS present in React's own component props, reachable by
   walking the fiber tree already attached to any mounted DOM node -- an
   internal implementation detail, not a public contract, that can break on
   any Douyin front-end deploy. Every read fails closed: an unrecognised shape
   means "skip this conversation", never a guess.
2. **The rows to click and type into carry ``data-e2e`` test hooks**
   (``conversation-item``, ``msg-input``), the most stable handle the page
   offers.

**Threading.** Playwright's sync API is bound to the thread that started it,
so this client runs one dedicated thread for its whole life and that thread is
the *only* one that ever touches ``self._page``. Everything public is safe
from any other thread: ``submit_text`` queues a send for the page thread, and
``send_text`` waits for its result.

**Pacing is not decoration.** On 2026-09-15 the test account was logged out
by risk control, a bot-verification widget having appeared first. The
automation's timing signature is the near-certain cause: every keystroke
exactly 25ms apart, and a poll loop on an exactly fixed interval -- both of
which the page reports server-side, unlike the fiber reads, which never leave
the browser. Every delay here is sampled from a distribution in
``humanize.py``. None of this makes the client undetectable; it removes the
specific tells there is evidence for, and nothing more.

The loop also checks every tick that the attached tab is still a usable chat
page (``_detect_page_state``). Before that check existed, the same logout left
the loop spinning silently forever -- the roster selectors simply stopped
matching -- while queued sends failed with an error that blamed the fan
instead of naming the logout. A logged-out or challenged page now suspends
all work, says so once, and waits for a human.
"""

import collections
import logging
import queue
import threading
import time
from typing import Callable, List, Optional, Sequence

from douyin4u.browser import CHAT_URL, valid_cdp_url, valid_chat_url
from douyin4u.humanize import parse_daily_window, start_session
from douyin4u.inbound import InboundScanMixin
from douyin4u.ingest import Sink
from douyin4u.loop import PageLoop
from douyin4u.marks import InboundMarks, QueueSink
from douyin4u.outbound import (
    STATUS_CANCELLED,
    STATUS_EMPTY,
    STATUS_NOT_RUNNING,
    STATUS_TIMEOUT,
    SendResult,
    reply_lines,
)
from douyin4u.page.chat_page import ChatPage
from douyin4u.status import STATE_STARTING, SelectorHealth, Status
from douyin4u.supervisor import BrowserSupervisor, RepairTimesListener

logger = logging.getLogger(__name__)

_DEFAULT_TICK_MIN_SECONDS = 2.0
_DEFAULT_TICK_MAX_SECONDS = 5.0
# How often the page thread checks that the page still offers every handle the
# scripts read (page/health.py): one read-only evaluate().
_DEFAULT_SELECTOR_CHECK_SECONDS = 60.0

# How often a caller blocked in send_text() looks up to check the page thread
# is still there to answer it.
_SEND_WAIT_SLICE_SECONDS = 0.5

SentListener = Callable[[str, str], None]
# (state, detail, at_ms): see Douyin.add_page_state_listener.
PageStateListener = Callable[[str, Optional[str], int], None]


def _wall_ms() -> int:
    """The default clock: epoch milliseconds."""
    return int(time.time() * 1000)


class SendHandle:
    """One submitted send, crossing from the caller's thread to the page's.

    What a caller holds after ``submit_text``: ``started`` once the page
    thread has taken it (keys may already be pressed), ``done`` once it has
    a ``result``, ``wait(timeout)`` to block for that, and ``cancel()`` to
    withdraw it before it starts.

    ``pending`` -> ``started`` is claimed by the page thread and ``pending``
    -> ``cancelled`` by the caller; the lock makes those two exclusive. That
    is what lets a send be withdrawn for certain rather than "maybe still
    sent later", which is what the old unguarded queue could only warn
    about. A send that has started is never cut short: half a reply would
    stay on the fan's screen and the rest in the composer.

    One way back: a send the page thread took and then could not begin --
    the page stopped being ready (a logout, a challenge) before any line's
    Enter -- returns to ``pending`` at the front of the queue, still
    withdrawable, with ``blocked_reason`` saying why (``page_not_ready``)
    until the page thread takes it again.

    ``on_change(handle)``, when given, hears each of these as it happens, on
    the thread that made it: taken (``started``), given back (``started``
    False again, ``blocked_reason`` set) and ended (``done``), a cancel
    included. So a host that owns sends (the MCP service's job queue) follows
    them without a thread polling each one. It must be quick; it may call
    ``cancel()`` on the handle, and nothing else of the client. One that
    raises is logged and changes nothing.
    """

    def __init__(self, receiver: str, text: str, total: int, before_enter=None, image: Optional[str] = None,
                 on_change: Optional[Callable[["SendHandle"], None]] = None):
        self.receiver = receiver
        self.text = text
        self.total = total
        self.before_enter = before_enter
        self._on_change = on_change
        # The image file's path for an image send (``text`` is empty then).
        self.image = image
        self.result: Optional[SendResult] = None
        self.blocked_reason = ""
        self._done = threading.Event()
        self._state = "pending"
        self._lock = threading.Lock()

    @property
    def started(self) -> bool:
        """The page thread has taken it; it can no longer be cancelled."""
        return self._state == "started"

    @property
    def done(self) -> bool:
        return self._done.is_set()

    def wait(self, timeout: Optional[float] = None) -> Optional[SendResult]:
        """The result, once there is one within *timeout* seconds; else None."""
        self._done.wait(timeout)
        return self.result

    def cancel(self) -> bool:
        """Withdraw it if it has not started: True, and ``result`` is
        ``STATUS_CANCELLED``. False once the page thread has it."""
        return self._withdraw(STATUS_CANCELLED)

    # Below: the client's side.
    def _withdraw(self, status: int) -> bool:
        with self._lock:
            if self._state != "pending":
                return False
            self._state = "cancelled"
        # The status says it all: nothing was pressed, and nothing will be.
        self._finish(SendResult(status, 0, self.total))
        return True

    def _claim(self) -> bool:
        with self._lock:
            if self._state != "pending":
                return False
            self._state = "started"
            self.blocked_reason = ""
        self._changed()
        return True

    def _release(self, reason: str) -> None:
        """Back to ``pending``: taken, and nothing of it reached an Enter."""
        with self._lock:
            if self._state != "started":
                return
            self._state = "pending"
            self.blocked_reason = reason
        self._changed()

    def _finish(self, result: SendResult) -> None:
        self.result = result
        self._done.set()
        self._changed()

    def _changed(self) -> None:
        """Tell the host's ``on_change``, outside the lock (it may cancel)."""
        if self._on_change is None:
            return
        try:
            self._on_change(self)
        except Exception as e:
            logger.error(f"[Douyin4u] a send handle's on_change listener failed: {e}")


class SendQueue:
    """Sends waiting for the page thread, oldest first: ``queue.Queue``'s
    ``put``, ``get_nowait`` and ``empty``, plus ``put_back``, which returns a
    send the page thread could not begin to the front, so it keeps its place
    ahead of every send queued after it."""

    def __init__(self):
        self._items = collections.deque()
        self._lock = threading.Lock()

    def put(self, handle: SendHandle) -> None:
        with self._lock:
            self._items.append(handle)

    def put_back(self, handle: SendHandle) -> None:
        with self._lock:
            self._items.appendleft(handle)

    def get_nowait(self) -> SendHandle:
        with self._lock:
            if not self._items:
                raise queue.Empty
            return self._items.popleft()

    def empty(self) -> bool:
        with self._lock:
            return not self._items


class Douyin(BrowserSupervisor, PageLoop, InboundScanMixin):
    """One attached Douyin account. See the module docstring."""

    def __init__(self, cdp_url: str, *, chat_url: str = CHAT_URL,
                 launch_browser: bool = True,
                 browser_path: str = "", browser_flags: Sequence[str] = (), profile_dir: str = "",
                 marks_path: Optional[str] = None,
                 tick_min_seconds: float = _DEFAULT_TICK_MIN_SECONDS,
                 tick_max_seconds: float = _DEFAULT_TICK_MAX_SECONDS,
                 sink: Optional[Sink] = None, first_start_ms: Optional[int] = None,
                 active_hours: Optional[str] = None, clock: Optional[Callable[[], int]] = None,
                 selector_check_seconds: float = _DEFAULT_SELECTOR_CHECK_SECONDS,
                 reload_uncovered_not_rendered: bool = False,
                 last_reload_ms: Optional[int] = None, restart_times_ms: Sequence[int] = (),
                 on_repair_times: Optional[RepairTimesListener] = None):
        """``cdp_url`` is the debug browser's address, ``http://host:port``,
        always the caller's: there is no default (browser.py), and one that
        names no browser raises ValueError here.

        ``sink`` is where read messages go and where each fan's position is
        read back from (``ingest.Sink``); a host that names one reads from
        start to stop with no switch for receiving. Without one, messages go
        to ``get_msg``'s queue, positions to the file at ``marks_path`` (or to
        memory), and nothing is read until ``enable_receiving_msg()``.

        ``first_start_ms`` is the first-sight clock, in epoch ms: the time of
        the page's first ready read ever (owner, 2026-11-16), which the host
        stores once and passes the same on every start. A fan seen for the
        first time has every message created at or after it handed out, and
        nothing older or without a time. None: no ready read yet. Until the
        first one nothing on screen is new, and that read starts the clock at
        its own time, the ``at_ms`` the page-state listeners hear it with.

        ``active_hours`` is the creator's active hours, ``"HH:MM-HH:MM"`` in
        this process's local time (a window may wrap past midnight), and the
        only time a conversation is opened to be read: for a burst or a voice
        note the roster cannot show (Q4). Unset: none is ever opened (fail
        closed); the roster and the open conversation are still read. A value
        that cannot be read raises ValueError here, not at 3am.

        ``clock`` answers the time in epoch milliseconds: the heartbeat, the
        page-state listeners' times, the repair timings. The wall clock by
        default; a test passes its own.

        ``selector_check_seconds`` is how often the page thread checks that
        the page still offers every hook and fiber prop the scripts read, and
        publishes it as ``status().selector_health``; 0 never checks.

        ``reload_uncovered_not_rendered`` lets the hourly reload of a stuck
        tab take a ``chat_not_rendered`` one that nothing covers, as well as
        ``page_unreadable``. Off until the main site's logged-out and
        challenge markers are recorded live (ROADMAP 10k): a logout or a
        challenge on this page can read ``chat_not_rendered`` until then, and
        a reload there would be under the person logging in. A chat that
        something covers is never reloaded.

        ``last_reload_ms`` and ``restart_times_ms`` are the times (epoch ms, the ``clock``'s) of the tab's last
        reload and of the restarts of Chrome this client made, as a host that outlives it kept them: the repair
        budgets (one reload an hour, 5 restarts in 600 s) start from them, so a host that restarts, a crash loop
        included, does not hand a fresh budget to each new client. ``on_repair_times(last_reload_ms,
        restart_times_ms)`` is called, on the page thread, each time one is spent, before the reload or the
        restart it counts; it must be quick, and a raise is logged and changes nothing.

        When nothing answers at ``cdp_url`` and ``launch_browser`` is on, the
        client starts Chrome itself, as its child: ``browser_path`` is the
        executable, ``browser_flags`` its flag list (the image's flags file,
        one flag per entry), ``profile_dir`` the profile, and the port is
        ``cdp_url``'s. Nothing is added but the profile, the port and
        ``chat_url`` as the first tab (browser.ChromeProcess), and this
        package reads none of them from the environment.
        """
        # The page this client drives: Douyin's chat unless a host points it
        # at another (the fake page in tests/fake_douyin/). A URL that cannot
        # name a page is refused here, because a client that silently never
        # recognised its own tab would only ever report wrong_page.
        if not valid_chat_url(chat_url):
            raise ValueError(f"chat_url must be an http(s) URL with a host, got {chat_url!r}")
        if not valid_cdp_url(cdp_url):
            raise ValueError(f"cdp_url must be an http(s) URL with a host and a port, got {cdp_url!r}")
        self.chat_url = chat_url
        self.cdp_url = cdp_url
        self._first_start_ms = first_start_ms
        self._active_hours = parse_daily_window(active_hours)
        self.launch_browser = launch_browser
        self.browser_path = browser_path
        self.browser_flags = tuple(browser_flags)
        self.profile_dir = profile_dir
        self._tick_min_seconds = tick_min_seconds
        self._tick_max_seconds = tick_max_seconds
        self._clock = clock or _wall_ms
        self._reload_uncovered_not_rendered = reload_uncovered_not_rendered
        self._init_supervision(last_reload_ms, restart_times_ms, on_repair_times)
        self._selector_check_seconds = selector_check_seconds
        self._selector_check_due = 0.0  # time.monotonic() of the next one
        self._selector_health = SelectorHealth()

        self._playwright = None
        self._browser = None
        # The attached tab, seen through the one module that calls it (see
        # the _page property).
        self._chat = None
        self._running = False
        self._attached = False
        self._thread = None
        self._started = threading.Event()
        # Why the client is not running: the attach that failed, or the tab
        # that went away. "" while healthy. A host shows it to the operator.
        self.last_error = ""

        # What the page was showing last tick, so a logout or a challenge is
        # logged once on the transition instead of every few seconds forever.
        self._page_state = None
        # What _page_state is about: where the tab went for wrong_page, the
        # read error for page_unreadable, "" otherwise.
        self._page_detail = ""
        # The last classification as status() reports it: (state, detail,
        # when, whether that state may be reloaded). One tuple, replaced
        # whole, so another thread never reads a state from one check with
        # the detail of the next.
        self._reading = (None, "", None, True)
        self._state_listeners: List[PageStateListener] = []
        # The conversation the page had open at that same read ("" for none).
        self._open_sec_uid = ""
        # When the tab last moved off the chat page, and until when a failed
        # return to it is on hold. See _should_return_to_chat.
        self._wrong_page_since = 0.0
        self._return_blocked_until = 0.0

        # Per-fan progress for the default sink: the last message handed out,
        # by server-assigned sequence -- the whole dedup mechanism, see
        # ingest.py and marks.py. Memory-only unless the host names a file,
        # so a client built in a test never touches real data.
        self._marks = InboundMarks(marks_path)
        # sec_uid -> time before which _scan_inbound will not click that
        # conversation open again, after a failed open or read (see
        # inbound._REOPEN_COOLDOWN_SECONDS).
        self._reopen_after = {}
        # Fans whose "message ids unreadable" warning was already logged, so
        # a page Douyin changed does not flood the log every tick.
        self._ids_unreadable_warned = set()
        # sec_uid -> how many of the account's own failed bubbles (no ids,
        # marked 发送失败) its open panel was last logged as showing (see
        # inbound._note_failed_bubbles).
        self._failed_bubbles = {}
        # sec_uid -> how many complete reads of its open panel have shown a gap
        # (messages before the oldest on screen that were never read) since it
        # last showed none (see inbound._gap_waited_out).
        self._gap_reads = {}
        # sec_uid -> when its open panel was first seen scrolled away from its
        # newest message this episode (see _note_behind).
        self._behind_since = {}
        # The account's own messages handed to the sink or offered again for a
        # flip, by server id, oldest first, with the self_only flag the sink
        # last had: what a later flip is offered again for (see
        # inbound._offer_flips).
        self._own_flags = {}
        # A voice note held for its transcript: serverId -> (sec_uid,
        # when 转文字 was clicked). See inbound._hold_for_voice_text.
        self._voice_waits = {}
        # A fan's voice note seen and not clicked yet: serverId -> (sec_uid,
        # when its human delay ends).
        self._voice_due = {}
        # The fan a send is typing to, while it does, and where the page's
        # waiting stood (ChatPage.waited_ms) when the send last read their
        # conversation (loop._send_pause).
        self._send_target = None
        self._send_beat_at = 0

        # Without a host's sink, off until the host asks: a client nobody
        # reads from must not advance any fan's mark past messages it never
        # handed out.
        self._receiving = sink is not None
        self._msg_queue = queue.Queue()
        # Where read messages go, and where positions are read back from.
        self._sink = sink if sink is not None else QueueSink(self._marks, self._msg_queue)
        self._commands = SendQueue()
        self._sent_listeners: List[SentListener] = []

        self._roster_lock = threading.Lock()
        self._contacts = []
        self._roster_version = 0

    @property
    def _page(self):
        """The Playwright page this client is attached to, or None.

        Setting it wraps it in a ChatPage (``self._chat``), which is all the
        client ever calls; the raw page is kept only for that and for tests,
        which put a stand-in here.
        """
        return self._chat.raw if self._chat is not None else None

    @_page.setter
    def _page(self, page):
        self._chat = ChatPage(page) if page is not None else None

    # ================================================================ public
    def start(self) -> bool:
        """Attach to the debug browser, starting it first if it is not up.

        Blocks until the first attach has either worked or failed, and never
        raises: a browser that cannot be started or attached to is reported
        through ``last_error`` and ``False``, and the host keeps running.
        ``True`` means the page thread is up and owns a Douyin tab -- not that
        the tab is logged in; that is what ``get_status()`` keeps reporting.

        ``False`` is not always the end: a first attach that failed is
        repaired by the bounded steps of a lost connection (supervisor.py),
        which ``status()`` reports as lost and repairing while they run, and
        as lost with ``last_error`` saying why once they are spent. Only a
        launch Chrome was refused, or a stop, ends the thread at once.
        """
        if self._thread is not None and self._thread.is_alive():
            return self._running
        self._started.clear()
        self._attached = False
        self._stopping = self._exited = False
        self._thread = threading.Thread(target=self._main, name="Douyin4uPage", daemon=True)
        self._thread.start()
        self._started.wait()
        # The attach's own answer, not ``_running``: a page thread that died
        # right after attaching still attached, and ``is_running`` / ``last_error``
        # are what report that it has since stopped.
        return self._attached

    @property
    def is_running(self) -> bool:
        return self._running

    def status(self) -> Status:
        """What the page side last saw, and whether it is still looking.

        Built from what the page thread published: it never touches the page,
        never waits on the page thread, and is safe from any thread. See
        status.py, and ``checked_at_ms`` there for telling a hung page thread
        from a page that stays the same.
        """
        state, detail, checked_at_ms, reload_allowed = self._reading
        thread = self._thread
        return Status(
            state=state or STATE_STARTING,
            detail=detail or None,
            checked_at_ms=checked_at_ms,
            thread_running=self._running and thread is not None and thread.is_alive(),
            returns_spent=self._returns_spent(),
            selector_health=self._selector_health,
            **self._supervision_fields(reload_allowed),
        )

    def get_status(self) -> dict:
        """``status()`` as the three keys a host of the first API reads:
        ``running``, ``page_state`` (one of ``PAGE_STATES``, or
        ``"starting"`` before the first check), ``page_detail``."""
        status = self.status()
        return {"running": self._running, "page_state": status.state, "page_detail": status.detail or ""}

    def add_page_state_listener(self, callback: PageStateListener) -> None:
        """Be told of every change of what the tab shows, as ``(state,
        detail, at_ms)``: one of ``PAGE_STATES``, what it shows for it (or
        None), and when the page thread saw it (the client's clock).

        A listener rather than part of the sink, like the sent-listeners: a
        host with no sink (``get_msg``) can hear it too. Called on the page
        thread at the transition, never for a check that found the same
        state -- the MCP service's page history. A listener must be quick
        and must not call back into the client; one that raises is logged
        and the others still hear it.
        """
        if callback not in self._state_listeners:
            self._state_listeners.append(callback)

    def enable_receiving_msg(self) -> bool:
        self._receiving = True
        return True

    def get_msg(self, block: bool = True) -> "DyMsg":
        """The next new message. Raises ``queue.Empty`` after a second of
        nothing, so a pump can read it like any queue."""
        return self._msg_queue.get(block, timeout=1)

    def get_contacts(self) -> list:
        """The one-to-one conversations on screen at the last inbound scan.

        Only what the roster currently renders -- there is no address book
        behind the page to ask. A host that wants a
        catalog accumulates these; ``roster_version`` says when to look again.
        """
        with self._roster_lock:
            return [dict(c) for c in self._contacts]

    @property
    def roster_version(self) -> int:
        return self._roster_version

    def add_sent_listener(self, callback: SentListener) -> None:
        """Be told of every line that reached the page, as ``(sec_uid, line)``.

        Called on the page thread right after a line's Enter (an image's
        click), once it is confirmed on screen or, when no bubble showed in
        time, unconfirmed: it may be on the fan's screen. Before the next
        panel read can see it come back as the account's own message -- which
        is what lets a host recognise that echo for what it is. An image's
        *line* is an ``ImageLine``. A line the page refused, or never reached
        its Enter, is not announced. A listener must be quick and must not
        call back into the client.
        """
        if callback not in self._sent_listeners:
            self._sent_listeners.append(callback)

    def submit_text(self, msg: str, receiver: str, *,
                    before_enter: Optional[Callable[[str, int, str], None]] = None,
                    on_change: Optional[Callable[[SendHandle], None]] = None) -> SendHandle:
        """Queue *msg* for *receiver*'s conversation and return at once.

        The send runs on the page thread like every other: one message per
        line, typed with humanized timing, each line confirmed on the page.
        The ``SendHandle`` says when it started and how it ended, and can
        withdraw it until it starts. Safe from any thread. No quota or
        quiet-hours rule is applied here -- which sends are autonomous is the
        host's knowledge, not this client's.

        An empty message or receiver (``STATUS_EMPTY``) and a client that is
        not running (``STATUS_NOT_RUNNING``) come back as a handle that is
        already done.

        ``before_enter(receiver, index, line)`` runs on the page thread right
        before each line's Enter: the last moment a caller can record that
        the line is about to go (a job's commit marker), so that a crash after
        it reads as "may have gone" rather than "never went". If it raises,
        that line is not sent and the send stops there. It must be quick and
        must not call back into the client.

        ``on_change(handle)`` hears the handle taken, given back and ended
        (see ``SendHandle``); a handle answered at once is already ended when
        this returns, and its host reads that from the handle.
        """
        receiver = (receiver or "").strip()
        total = len(reply_lines(msg))
        return self._queue(SendHandle(receiver, msg, total, before_enter, on_change=on_change),
                           bool(receiver and total))

    def submit_image(self, receiver: str, path: str, *,
                     before_enter: Optional[Callable[[str, int, str], None]] = None,
                     on_change: Optional[Callable[[SendHandle], None]] = None) -> SendHandle:
        """Queue the image file at *path* (jpg, png or gif) for *receiver*'s
        conversation and return at once: ``submit_text``'s handle, for a send
        of one line.

        The page thread sets the file on the composer's image input, checks
        the dialog that opens names *receiver*, clicks 「发送（1）」 and polls
        for the image's bubble to get its ids -- for as long as a text line's,
        no longer: an upload that takes more leaves the line unconfirmed, and
        what the index shows later settles it. The line is an ``ImageLine``
        wherever a line goes: ``before_enter(receiver, 0, line)`` right before
        the click, the sent listeners right after it, ``LineOutcome.line``.
        An empty receiver or path, and a client that is not running, come back
        as a handle that is already done, as for ``submit_text``.
        """
        receiver = (receiver or "").strip()
        path = path or ""
        return self._queue(SendHandle(receiver, "", 1, before_enter, image=path, on_change=on_change),
                           bool(receiver and path.strip()))

    def _queue(self, handle: SendHandle, valid: bool) -> SendHandle:
        """Hand *handle* to the page thread, or answer it at once when it is
        empty or the client is not running."""
        if not valid:
            handle._withdraw(STATUS_EMPTY)
        elif not self._running:
            handle._withdraw(STATUS_NOT_RUNNING)
        else:
            self._commands.put(handle)
        return handle

    def send_text(self, msg: str, receiver: str, timeout: Optional[float] = None, *,
                  before_enter: Optional[Callable[[str, int, str], None]] = None) -> SendResult:
        """``submit_text``, then wait for the outcome.

        After ``timeout`` seconds a send that has not started is withdrawn
        (``STATUS_TIMEOUT``: nothing went out, and nothing will). One that is
        already typing is waited out instead: cutting it off would leave half
        a reply on the fan's screen and a composer full of the rest.
        """
        handle = self.submit_text(msg, receiver, before_enter=before_enter)
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            slice_seconds = _SEND_WAIT_SLICE_SECONDS
            if deadline is not None:
                slice_seconds = max(0.0, min(slice_seconds, deadline - time.monotonic()))
            if handle.wait(slice_seconds) is not None:
                return handle.result
            # A page thread that stopped after the check in submit_text never
            # runs this send, and nothing else would ever answer it.
            if not self._running and handle._withdraw(STATUS_NOT_RUNNING):
                return handle.result
            if deadline is not None and time.monotonic() >= deadline:
                break
        if handle._withdraw(STATUS_TIMEOUT):
            logger.warning(
                f"[Douyin4u] send to {handle.receiver} withdrawn after {timeout:.0f}s waiting for "
                "the page -- it may be logged out or challenged; nothing was sent"
            )
            return handle.result
        # Already typing: the page thread finishes every send it takes.
        return handle.wait()

    def cleanup(self, wait_seconds: Optional[float] = None) -> bool:
        """Ask the page thread to stop, and stop the Chrome this client started.

        Every Playwright object here belongs to the page thread, so closing the
        connection from the caller's thread would be the exact cross-thread use
        this client's whole design avoids. Setting the flag is the only safe
        cross-thread action on the page; the loop tears its own connection
        down on the way out. A Chrome this client launched is its child and
        ends with it, asked first so the profile is flushed (supervisor.py); a
        browser it found already running stays open.

        ``wait_seconds`` bounds it, for a host whose own stop has a deadline:
        the page thread is waited for that long, and a Chrome this client
        started is stopped by this call if the thread is still busy then.
        True once the page thread has ended.
        """
        return self._stop_supervision(wait_seconds)

    # ============================================================ page thread
    def _main(self):
        # One session of this thread's, one speed: every wait it samples is scaled by it (humanize.start_session).
        start_session()
        try:
            self._attach_and_run()
        finally:
            self._exit_supervision()

    def _attach_and_run(self):
        try:
            attached = self._attach()
        except Exception as e:
            self.last_error = f"could not attach to the browser: {e}"
            logger.error(f"[Douyin4u] {self.last_error}")
            attached = False
        if attached:
            self.last_error = ""
        else:
            self._teardown()
        going = self._begin_running(attached)
        self._attached = attached
        self._started.set()
        if attached and going:
            logger.info("[Douyin4u] attached; watching the chat page")
        # A first attach that failed goes on to the loop too, which repairs it as it would a lost connection;
        # a loop that is not running only answers the queued sends and tears down.
        self._run_loop()
