# encoding:utf-8

"""The page side the service runs on: ``port.Channel`` over the library's ``Douyin``.

The service and the library were written to meet at ``port.py``, each with
its own words; this module is the translation, and holds no policy of its
own beyond the one rule it has to decide: what a line the page thread
reports means for a job.

* **The sink, both ways.** The library calls ``position()`` for every roster
  row every scan tick, so the positions are read from the service once, at
  start, and then kept as ``on_messages`` committed them: a raise moves
  nothing, and the library offers the same messages again. Roster rows
  become ``RosterRow``, each ``DyMsg`` a ``PageMessage`` (image and
  ``gap_before`` included).
* **The repair budgets.** The client spends them (one reload an hour, 5 Chrome restarts in 600 s) and has no store:
  it is made with the times the index kept and reports each spend back (``on_repair_times``), so a restart of the
  service does not begin them again.
* **A send.** The service splits a reply into lines; the library is handed
  them joined, and refuses nothing it would split otherwise (``submit_text``
  checks that it splits them back the same). The library's handle tells
  this adapter of each change (``on_change``), which drives the port's
  ``started`` and ``done`` events. A send the page thread gives back unstarted
  -- a logout or a challenge before its first key -- is withdrawn from the
  library's queue and reported "suspended": the service puts the job back in
  its own queue and hands it over anew, so it can never run twice.
* **The outcome table** (``line_result``, ``send_outcome``): the library's
  line outcomes and reasons in the port's vocabulary, one row each. Once a
  line's Enter was pressed, anything but a confirmed bubble or a composer
  that kept the line is "unconfirmed": it may be on the fan's screen, so it is
  never "not_sent".
* **The ledger.** Every line the page thread reports entered goes to
  ``on_line_sent`` with its index in its send, an image as an image line.
* **The page.** ``page_status`` is the library's ``status()`` field for field,
  with the client's ``last_error`` as the detail when its page thread is not
  running (None without one: never the last reading of a stopped thread); every
  page-state event, a repair's repeated ``starting`` included, goes to the
  page history.
"""

import dataclasses
import logging
import threading
from typing import Callable, Optional, Sequence

from douyin4u.client import Douyin
from douyin4u.outbound import (
    LINE_NOT_SENT,
    LINE_SENT,
    REASON_ENTER_FAILED,
    REASON_ERROR_AFTER_ENTER,
    REASON_NOT_RUNNING,
    REASON_OPEN_FAILED,
    REASON_PAGE_NOT_READY,
    REASON_RAISED,
    REASON_READBACK_MISMATCH,
    REASON_REFUSED,
    REASON_ROW_NOT_ON_SCREEN,
    REASON_WRONG_CONVERSATION,
    ImageLine,
    LineOutcome,
    SendResult,
    reply_lines,
)
from douyin4u.service.port import (
    BrowserStatus,
    IngestSink,
    LineResult,
    PageImage,
    PageMessage,
    PageStatus,
    RepairTimes,
    RosterRow,
    SelectorHealth,
    SendOutcome,
    SentLine,
)

logger = logging.getLogger(__name__)

# How long stop() waits for the page thread before it stops Chrome itself:
# compose gives the container 30 s, and Chrome's own stop may take 15 of them
# (SIGTERM, 10 s, SIGKILL, 5 s).
STOP_WAIT_SECONDS = 5.0
# How long the page thread waits after claiming a send for the job executor
# to persist ``running`` (and its started_at) before typing begins: normally a
# few milliseconds, bounded so a failing disk never stalls the page thread.
_RUNNING_ACK_WAIT_S = 0.5

# ============================================================ the outcome table
# Why a line never reached its Enter, in the library's words -> the port's.
NOT_SENT_REASONS = {
    REASON_PAGE_NOT_READY: "suspended",            # a logout, a challenge, the tab gone
    REASON_NOT_RUNNING: "suspended",               # the page thread ended with it still waiting: nothing was typed
    REASON_WRONG_CONVERSATION: "target_mismatch",  # the open conversation (or the dialog) is someone else's
    REASON_OPEN_FAILED: "target_mismatch",         # the clicked row's panel never showed the target
    REASON_ROW_NOT_ON_SCREEN: "target_unverifiable",
    REASON_READBACK_MISMATCH: "readback_mismatch",
}
# Every other reason before an Enter: a roster, composer or panel that could
# not be read, a click, the typing or the file dialog that failed, a raise.
NOT_SENT_OTHERWISE = "ui_step"
# A send stopped by one of these raised: once a line was entered, the job's
# cause is adapter_error_after_commit rather than confirm_timeout.
RAISED_REASONS = (REASON_RAISED, REASON_ERROR_AFTER_ENTER, REASON_ENTER_FAILED)


def line_result(index: int, line: LineOutcome) -> LineResult:
    """One line's outcome in the port's vocabulary (``port.LineResult``)."""
    timings = {
        "first_key_at_ms": line.first_key_at_ms,
        "enter_at_ms": line.enter_at_ms,
        "confirmed_at_ms": line.confirmed_at_ms,
    }
    if line.entered:
        if line.outcome == LINE_SENT:
            return LineResult(index, "sent", **timings)
        if line.outcome == LINE_NOT_SENT and line.reason == REASON_REFUSED:
            return LineResult(index, "rejected", **timings)
        # Enter was pressed and nothing says the line stayed: it may be on
        # the fan's screen.
        return LineResult(index, "unconfirmed", **timings)
    if line.outcome == LINE_NOT_SENT:
        return LineResult(index, "not_sent", NOT_SENT_REASONS.get(line.reason, NOT_SENT_OTHERWISE), **timings)
    # "sent" or "unconfirmed" with no Enter is a claim the library never
    # makes; read it the safe way.
    return LineResult(index, "unconfirmed", **timings)


def _given_back(total: int) -> SendOutcome:
    """Nothing of the send reached an Enter and the page stopped it: the
    service queues the job again (not an attempt)."""
    return SendOutcome(lines_total=total, lines=(LineResult(0, "not_sent", "suspended"),))


def send_outcome(result: SendResult, total: int, entered: int = 0) -> SendOutcome:
    """A finished send's ``SendOutcome``: each line it reached, in order, and
    whether it raised. A send that stopped before its first line reports
    line 0 as not sent, for the reason it stopped -- only when the page
    thread reported no line *entered*: one that lost the lines it did enter
    reports none, and the ledger's lines then count as unconfirmed."""
    lines = tuple(line_result(index, line) for index, line in enumerate(result.lines))
    if not lines and not entered:
        lines = (LineResult(0, "not_sent", NOT_SENT_REASONS.get(result.reason, NOT_SENT_OTHERWISE)),)
    reasons = [result.reason] + [line.reason for line in result.lines]
    raised = next((reason for reason in reasons if reason in RAISED_REASONS), None)
    return SendOutcome(lines_total=total, lines=lines, raised=raised)


# ================================================================ the sink
def roster_row(contact: dict) -> RosterRow:
    return RosterRow(conversation_id=contact["sec_uid"], nickname=contact.get("nickname") or "",
                     stranger=bool(contact.get("is_stranger")),
                     last_message_at_ms=contact.get("last_message_at_ms"), last_seq=contact.get("last_seq"))


def page_message(msg) -> PageMessage:
    """A ``DyMsg`` as the port's ``PageMessage``."""
    image = None
    if msg.image is not None:
        image = PageImage(skey=msg.image.skey, urls=dict(msg.image.urls), data_size=msg.image.data_size)
    return PageMessage(server_id=msg.id, seq=msg.seq, is_self=msg.is_self, type=msg.type, text=msg.content,
                       raw_type=msg.raw_type, created_at_ms=msg.created_at_ms, self_only=msg.self_only,
                       image=image, gap_before=msg.gap_before, seen_at_ms=msg.seen_at_ms)


class LibrarySink:
    """The library's ``douyin4u.ingest.Sink`` over the service's ``IngestSink``.

    Page thread only. ``position`` answers from what this sink saw
    committed: the service's positions at start, then each ``on_messages``
    that returned. One that raised committed nothing, by the sink's own
    promise, so the position stays and the same messages come again.
    """

    def __init__(self, sink: IngestSink):
        self._sink = sink
        self._positions = dict(sink.positions())

    def position(self, sec_uid: str) -> Optional[int]:
        return self._positions.get(sec_uid)

    def on_roster(self, contacts: Sequence[dict]) -> None:
        self._sink.on_roster([roster_row(contact) for contact in contacts])

    def on_messages(self, sec_uid: str, messages: Sequence, position: int) -> None:
        self._sink.on_messages(sec_uid, [page_message(msg) for msg in messages], position)
        self._positions[sec_uid] = position


# =============================================================== a send
class _Send:
    """The port's ``SendHandle`` over one of the library's.

    ``started`` and ``done`` follow the library's handle through its
    ``on_change``; ``outcome`` is set before ``done``. ``entered`` counts the
    lines the page thread reported entered, which is each one's index.
    """

    def __init__(self, conversation_id: str, total: int, *, wait_running: bool = False):
        self.conversation_id = conversation_id
        self.total = total
        self.started = threading.Event()
        self.done = threading.Event()
        self.outcome: Optional[SendOutcome] = None
        self.handed_at_ms: Optional[int] = None
        self.entered = 0
        self.library = None
        self._given_back = False
        self._wait_running = wait_running
        self._running_ack = threading.Event()

    def cancel(self) -> bool:
        """True: withdrawn, it will never run. False once the page thread has it."""
        return self.library.cancel()

    def changed(self, library) -> None:
        """The library handle moved (on the thread that moved it)."""
        if library.done:
            if self.started.is_set():
                self.outcome = (_given_back(self.total) if self._given_back
                                else send_outcome(library.result, self.total, self.entered))
            self.done.set()
            self._running_ack.set()
        elif library.started:
            if self.handed_at_ms is None and library.handed_at_ms is not None:
                self.handed_at_ms = library.handed_at_ms
            self.started.set()
            if self._wait_running:
                self._running_ack.wait(_RUNNING_ACK_WAIT_S)
        elif self.started.is_set():
            # Given back unstarted: withdrawn here, so only the service's own
            # queue holds it. The cancel ends it, and comes back through this
            # with ``done``.
            self._given_back = True
            library.cancel()


# ============================================================ the channel
class DouyinChannel:
    """``port.Channel`` over ``douyin4u.client.Douyin``, made at ``start``.

    ``cdp_url`` and ``options`` are the client's (``chat_url``,
    ``browser_path``, ``browser_flags``, ``profile_dir``, ``active_hours``,
    ...); ``first_start_ms``, the repair times and the sink come from the service at start.
    ``client`` makes it: ``Douyin`` unless a test names a stand-in.
    """

    def __init__(self, cdp_url: str, *, client: Callable[..., Douyin] = Douyin, **options):
        self._cdp_url = cdp_url
        self._make = client
        self._options = options
        self._client = None
        self._sink: Optional[IngestSink] = None
        # The send the page thread holds (set when it takes one), whose
        # entered lines the sent listener counts. Page thread only.
        self._in_flight: Optional[_Send] = None
        self._lock = threading.Lock()
        self._unfinished = set()

    # -------------------------------------------------------- lifecycle
    def start(self, sink: IngestSink) -> None:
        self._sink = sink
        spent = sink.repair_times()
        client = self._make(self._cdp_url, sink=LibrarySink(sink), first_start_ms=sink.first_start_ms(),
                            last_reload_ms=spent.last_reload_ms, restart_times_ms=spent.restart_ms,
                            on_repair_times=lambda reload, restarts: sink.on_repair_times(
                                RepairTimes(last_reload_ms=reload, restart_ms=tuple(restarts))),
                            **self._options)
        client.add_sent_listener(self._on_sent)
        client.add_page_state_listener(sink.on_page_state)
        self._client = client
        if not client.start():
            logger.error(f"[douyin4u.adapter] the first attach failed: {client.last_error}")

    def stop(self) -> None:
        """Withdraw every send not started, then stop the client: its page
        thread, and the Chrome it started, within ``STOP_WAIT_SECONDS``
        plus Chrome's own stop."""
        with self._lock:
            unfinished = list(self._unfinished)
        for send in unfinished:
            send._running_ack.set()
            send.cancel()
        if self._client is not None:
            self._client.cleanup(wait_seconds=STOP_WAIT_SECONDS)

    # ------------------------------------------------------------ state
    def page_status(self) -> PageStatus:
        client = self._client
        if client is None:
            return PageStatus()
        status = client.status()
        fields = {f.name: getattr(status, f.name) for f in dataclasses.fields(PageStatus)}
        fields["selector_health"] = SelectorHealth(**dataclasses.asdict(status.selector_health))
        fields["browser"] = BrowserStatus(**dataclasses.asdict(status.browser))
        if not status.thread_running:
            # Why it is not running (the launch refused, the repairs spent), or
            # nothing: never the last reading of a thread that no longer reads.
            fields["detail"] = client.last_error or None
        return PageStatus(**fields)

    # ------------------------------------------------------------ sends
    def refresh_roster(self, timeout_s: float = 2.0) -> bool:
        """Ask the page thread for one immediate read-only roster read."""
        client = self._client
        if client is None:
            return False
        return bool(client.refresh_roster(timeout_s=timeout_s))

    def submit_text(self, conversation_id: str, lines: Sequence[str]) -> _Send:
        lines = list(lines)
        text = "\n".join(lines)
        if not lines or reply_lines(text) != lines:
            # The service splits a reply with the library's reply_lines; lines
            # the library would split otherwise would be a different send.
            raise ValueError("the lines are not ones the library sends as given (one stripped, non-empty line each)")
        wait_running = bool(getattr(self._sink, "has_job_executor", False))
        send = self._track(_Send(conversation_id, len(lines), wait_running=wait_running))
        send.library = self._client.submit_text(text, conversation_id, on_change=self._changed(send))
        return send

    def submit_image(self, conversation_id: str, path: str) -> _Send:
        wait_running = bool(getattr(self._sink, "has_job_executor", False))
        send = self._track(_Send(conversation_id, 1, wait_running=wait_running))
        send.library = self._client.submit_image(conversation_id, path, on_change=self._changed(send))
        return send

    def _track(self, send: _Send) -> _Send:
        with self._lock:
            self._unfinished.add(send)
        return send

    def _changed(self, send: _Send):
        def on_change(library) -> None:
            if library.started and not library.done:
                self._in_flight = send  # the page thread has it: its lines are counted from 0
            send.changed(library)
            if library.done:
                with self._lock:
                    self._unfinished.discard(send)
        return on_change

    def _on_sent(self, sec_uid: str, line: str) -> None:
        """A line the page thread just entered (page thread): the ledger's."""
        send = self._in_flight
        if send is not None and send.conversation_id == sec_uid:
            index = send.entered
            send.entered += 1
        else:
            # Not this adapter's send (it cannot happen while the library
            # runs one send at a time): an index no line has, so the job's
            # outcome cannot account for it and ends unknown, never failed.
            logger.error(f"[douyin4u.adapter] a line entered for {sec_uid} with no send of it in flight")
            index = -1
        image = isinstance(line, ImageLine)
        self._sink.on_line_sent(SentLine(conversation_id=sec_uid, line_index=index, text="" if image else str(line),
                                         image=image))
