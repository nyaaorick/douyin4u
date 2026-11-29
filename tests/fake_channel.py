# encoding:utf-8

"""A page side for the service's tests: the port of douyin4u/service/port.py,
with nothing behind it.

``FakeChannel`` reports whatever page state a test sets, answers with a fresh
heartbeat while its "page thread" runs, and records the sink the service
hands it, so a test can play the page thread by calling the sink itself.
"""

import dataclasses
import threading

from douyin4u.service.clock import now_ms
from douyin4u.service.port import BrowserStatus, LineResult, PageStatus, SendOutcome, SentLine


class FakeHandle:
    """A send the fake page thread holds: ``pending`` until a test starts it."""

    def __init__(self, conversation_id, lines, image_path=None):
        self.conversation_id = conversation_id
        self.lines = list(lines)
        self.image_path = image_path
        self.started = threading.Event()
        self.done = threading.Event()
        self.outcome = None
        self.handed_at_ms = None
        self._state = "pending"
        self._lock = threading.Lock()

    def cancel(self) -> bool:
        with self._lock:
            if self._state != "pending":
                return False
            self._state = "cancelled"
            self.done.set()
            return True

    # the fake page thread's side
    def begin(self, at_ms=None) -> bool:
        with self._lock:
            if self._state != "pending":
                return False
            self._state = "started"
            if self.handed_at_ms is None and at_ms is not None:
                self.handed_at_ms = at_ms
            self.started.set()
            return True

    def finish(self, outcome) -> None:
        self.outcome = outcome
        self.done.set()


def lines_outcome(total, *results, raised=None):
    """``SendOutcome`` from ``LineResult`` or ``(outcome, reason, server_id)`` per line, in order."""
    lines = []
    for index, item in enumerate(results):
        if isinstance(item, LineResult):
            lines.append(item)
            continue
        outcome, reason, server_id = (tuple(item) + (None, None))[:3]
        lines.append(LineResult(index=index, outcome=outcome, reason=reason, server_id=server_id))
    return SendOutcome(lines_total=total, lines=tuple(lines), raised=raised)


class FakeChannel:
    def __init__(self, **status):
        base = dict(state="ready", thread_running=True, browser=BrowserStatus(process="running", pid=4242))
        base.update(status)
        self.status = PageStatus(**base)
        # While True, every snapshot carries a heartbeat of "just now".
        self.heartbeat = True
        self.sink = None
        self.started = False
        self.stopped = False
        self.submitted = []
        # Called with each new handle, on the submitting thread; None leaves
        # the send pending for the test to play.
        self.on_submit = None
        # Called on each dedicated roster refresh request before a hand-over;
        # None accepts without pushing on_roster so tests control on_roster timing.
        self.roster_refreshes = 0
        self.on_refresh_roster = None

    # -------------------------------------------------------------- the port
    def start(self, sink) -> None:
        self.sink = sink
        self.started = True

    def stop(self) -> None:
        self.stopped = True

    def page_status(self) -> PageStatus:
        if self.heartbeat and self.status.thread_running:
            return dataclasses.replace(self.status, checked_at_ms=now_ms())
        return self.status

    def refresh_roster(self, timeout_s: float = 2.0) -> bool:
        self.roster_refreshes += 1
        if self.on_refresh_roster is not None:
            return bool(self.on_refresh_roster(timeout_s))
        return True

    def submit_text(self, conversation_id, lines):
        return self._queue(FakeHandle(conversation_id, lines))

    def submit_image(self, conversation_id, path):
        return self._queue(FakeHandle(conversation_id, [""], image_path=path))

    def _queue(self, handle):
        self.submitted.append(handle)
        if self.on_submit is not None:
            self.on_submit(handle)
        return handle

    # ----------------------------------------------------------- test knobs
    def play(self, handle, outcome, *, report_lines=True, before_finish=None):
        """Be the page thread for one send, on a thread of its own: start it,
        report each line whose Enter was pressed to the sink, then finish."""
        def run():
            if not handle.begin():
                return
            if report_lines:
                for line in outcome.lines:
                    if line.outcome in ("sent", "unconfirmed", "rejected"):
                        text = handle.lines[line.index] if line.index < len(handle.lines) else ""
                        self.sink.on_line_sent(SentLine(handle.conversation_id, line.index, text, line.server_id))
            if before_finish is not None:
                before_finish()
            handle.finish(outcome)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        return thread

    def set(self, **changes) -> None:
        self.status = dataclasses.replace(self.status, **changes)
