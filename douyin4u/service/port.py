# encoding:utf-8

"""The seam between the service and the page: everything one needs of the other.

The service never touches the page. The library's page thread does, and it
meets the service only through what is defined here, in two directions:

* ``Channel`` is what the service asks of the page side: start and stop, a
  non-blocking ``page_status()`` snapshot (state, detail, heartbeat, selector
  health, browser), and ``submit_text`` / ``submit_image``, which queue a send
  for the page thread and return a ``SendHandle`` (``started``, ``cancel()``,
  ``done`` + ``outcome`` with each line's result and server id);
* ``IngestSink`` is what the page thread calls on the service: roster rows and
  new messages to store, the persisted positions, first-sight clock and repair
  times to read back, each page-state change (the page history), each repair
  budget it spends, and each line it just sent (the origin ledger).

Kept narrow on purpose -- each name here is a promise the library has to
keep, and a name nobody needs is a promise nobody can check.

Plain data only: nothing here imports Playwright or the service's storage.
"""

import threading
from dataclasses import dataclass, field
from typing import Mapping, Optional, Protocol, Sequence, Tuple


@dataclass(frozen=True)
class SelectorHealth:
    """The last read-only check of the page's selectors (``ok``/``stale``/``unknown``)."""

    status: str = "unknown"
    checked_at_ms: Optional[int] = None
    failing: Tuple[str, ...] = ()


@dataclass(frozen=True)
class RepairTimes:
    """What the page side has spent of its repair budgets, as the service keeps it across a restart (final review 7,
    G-17): when the tab was last reloaded (one reload an hour) and when Chrome was last restarted, the restarts still
    inside the window of the budget (5 in 600 s). Epoch milliseconds."""

    last_reload_ms: Optional[int] = None
    restart_ms: Tuple[int, ...] = ()


@dataclass(frozen=True)
class BrowserStatus:
    """The browser process as the page side sees it.

    ``process`` is wechat-heron's client-process vocabulary (``running``,
    ``starting``, ``stopped``, ``exited``, ``backoff``, ``failed``).
    """

    name: str = "Google Chrome"
    version: Optional[str] = None
    process: str = "starting"
    pid: Optional[int] = None
    started_at_ms: Optional[int] = None
    restart_count: int = 0
    reload_count: int = 0
    debug_port_answers: Optional[bool] = None


@dataclass(frozen=True)
class PageStatus:
    """A snapshot of the page side. Reading it never blocks and never touches the page.

    ``state`` is the contract's ``PageState``: what the attached tab shows.
    ``checked_at_ms`` is when the page thread last classified the tab: the
    heartbeat. ``detail`` is what the tab shows for ``state``; while the page
    thread is not running, why it stopped (a refused launch, the repairs
    spent), or None. ``lost`` says the browser or the chat tab is gone; ``repairing``
    that the page side is re-attaching, reopening or restarting it.
    ``reload_available`` is False once the hourly reload of Repair is spent,
    when nothing on the page side can reload, and for a state it never
    reloads (``chat_not_rendered``). ``returns_spent``: a ``wrong_page`` tab
    is not navigated back again until it is on the chat page once more.
    """

    state: str = "starting"
    detail: Optional[str] = None
    checked_at_ms: Optional[int] = None
    thread_running: bool = False
    lost: bool = False
    repairing: bool = False
    reload_available: bool = False
    returns_spent: bool = False
    selector_health: SelectorHealth = field(default_factory=SelectorHealth)
    browser: BrowserStatus = field(default_factory=BrowserStatus)


@dataclass(frozen=True)
class RosterRow:
    """One conversation row the roster rendered at a read.

    ``conversation_id`` is the fan's ``secUid``, read from the row's own
    conversation object. ``last_message_at_ms`` is the ``createdAt`` of the
    row's last message, ``last_seq`` its ``indexInConversationV2`` (past the
    fan's position: messages the index has not read), each None when the
    page gave none.
    """

    conversation_id: str
    nickname: str
    stranger: bool = False
    last_message_at_ms: Optional[int] = None
    last_seq: Optional[int] = None


@dataclass(frozen=True)
class PageImage:
    """What a type-27 message carries to fetch its picture later.

    ``skey`` is the AES-256 key as hex; ``urls`` maps a variant
    (``original``, ``large``, ``thumbnail``) to its signed CDN URL;
    ``data_size`` is the original's size in bytes, when given.
    """

    skey: str
    urls: Mapping[str, str]
    data_size: Optional[int] = None


@dataclass(frozen=True)
class PageMessage:
    """One message the page showed, past its conversation's position.

    ``server_id`` is Douyin's message id, the only thing "new" is decided
    on; ``seq`` is its ``indexInConversationV2``. ``type`` is the contract's
    word (``text``, ``voice``, ``image``, ...); ``raw_type`` Douyin's number.
    ``text`` is None for an image, and for a voice note whose transcript did
    not arrive in time. ``gap_before`` is set on the first message delivered
    past a gap that did not close: how many messages before it were not
    retrieved (douyin-mcp.md, a gap); None on every other message.
    """

    server_id: str
    seq: int
    is_self: bool
    type: str
    text: Optional[str] = None
    raw_type: Optional[int] = None
    created_at_ms: Optional[int] = None
    self_only: bool = False
    image: Optional[PageImage] = field(default=None)
    gap_before: Optional[int] = None
    seen_at_ms: Optional[int] = None


# ================================================================ sending
@dataclass(frozen=True)
class LineResult:
    """A line's outcome, as the page thread recorded it.

    ``outcome`` is ``sent`` (Enter was pressed and a new bubble of the
    account's own showed the line), ``unconfirmed`` (Enter was pressed and no
    bubble confirmed it; it may have gone out), ``rejected`` (Enter was
    pressed and the composer kept the line: the page refused it) or
    ``not_sent`` (Enter was never pressed for it). ``reason`` is why a line
    was not sent: ``target_unverifiable`` (its row left the screen),
    ``target_mismatch`` (the open conversation is not the target),
    ``readback_mismatch`` (the composer does not hold the typed line),
    ``ui_step`` (any other step) or ``suspended`` (a logout or challenge
    stopped the send before the line's first keystroke).
    """

    index: int
    outcome: str
    reason: Optional[str] = None
    server_id: Optional[str] = None
    first_key_at_ms: Optional[int] = None
    enter_at_ms: Optional[int] = None
    confirmed_at_ms: Optional[int] = None


@dataclass(frozen=True)
class SendOutcome:
    """What a send did, line by line, in order, up to where it stopped.

    ``raised`` is the error the send raised, if it did; the lines before it
    keep their outcomes (a raise never loses the count of lines sent). An
    image send is one line.
    """

    lines_total: int
    lines: Tuple[LineResult, ...] = ()
    raised: Optional[str] = None


class SendHandle(Protocol):
    """One queued send, from submission to its outcome.

    ``started`` is set by the page thread before the first keystroke;
    ``handed_at_ms`` is when the page thread claimed the send (epoch ms),
    or None before it did; ``cancel()`` withdraws a send that has not started
    (True: it will never run) and refuses one that has; ``done`` is set once
    ``outcome`` holds the result. Thread-safe.
    """

    started: threading.Event
    done: threading.Event
    outcome: Optional[SendOutcome]
    handed_at_ms: Optional[int]

    def cancel(self) -> bool: ...


@dataclass(frozen=True)
class SentLine:
    """A line (or an image) the page thread just put on the page.

    Reported right after its Enter (or the dialog's 发送), before the next
    read of the panel, so the account's own message that comes back can be
    told for what it is. ``server_id`` when the page already shows it.
    ``image``: the line is an image (``text`` is then not compared), so its
    ledger line matches the account's own image message.
    """

    conversation_id: str
    line_index: int
    text: str
    server_id: Optional[str] = None
    image: bool = False


class IngestSink(Protocol):
    """What the service gives the page thread. Every call is a short write.

    ``on_messages`` stores the messages and moves the conversation's
    position in one transaction, and raises when it cannot: the page thread
    then keeps its own idea of what is new unchanged, stops reading, and
    reads the same messages again later. A message already stored whose
    ``self_only`` the page now shows true is reported again through it, and
    the stored message is updated in place; one at or below the position
    that is not stored is not stored now. ``on_roster`` is called on every
    roster read; ``on_page_state`` on every page-state event -- each change of
    the tab's state, and each repair action and its outcome, which come as a
    repeated ``starting`` -- which is the page history.
    """

    def first_start_ms(self) -> Optional[int]:
        """The first-sight clock: the first ready read of the chat page ever,
        which the service stores from the ``ready`` event of ``on_page_state``;
        None before it, when nothing is new."""

    def positions(self) -> Mapping[str, int]: ...

    def repair_times(self) -> RepairTimes:
        """The repair budgets as the last run left them, read once at start: the page side's reload and Chrome
        restarts do not begin again because the service did."""

    def on_repair_times(self, times: RepairTimes) -> None:
        """The page side spent a budget (a reload, or a restart of Chrome): keep ``times``, before it acts. A raise
        is logged by the page side and changes nothing there."""

    def on_roster(self, rows: Sequence[RosterRow]) -> None: ...

    def on_messages(self, conversation_id: str, messages: Sequence[PageMessage], position: int) -> None: ...

    def on_page_state(self, state: str, detail: Optional[str], at_ms: int) -> None: ...

    def on_line_sent(self, line: SentLine) -> None: ...


class Channel(Protocol):
    """What the service needs of the library's page side."""

    def start(self, sink: IngestSink) -> None:
        """Begin: the page thread calls ``sink`` from now on."""

    def stop(self) -> None:
        """Ask the page thread to finish; never closes the operator's browser."""

    def page_status(self) -> PageStatus: ...

    def refresh_roster(self, timeout_s: float = 2.0) -> bool:
        """Ask the page thread for one immediate read-only roster read (and
        read-only inbound sync) before a send hand-over; True once it landed."""

    def submit_text(self, conversation_id: str, lines: Sequence[str]) -> SendHandle:
        """Queue ``lines`` for the conversation, each its own message, in order."""

    def submit_image(self, conversation_id: str, path: str) -> SendHandle:
        """Queue the image file at ``path`` (jpg, png or gif) for the conversation."""
