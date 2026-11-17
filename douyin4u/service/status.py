# encoding:utf-8

"""Account state from the page side's report: douyin-mcp.md's state table.

``derive_state`` is the table itself, first match wins, as a pure function
so one parametrized test can hold every row. ``PageMonitor`` keeps what the
table needs across calls: since when the tab has shown its state (the 60 s
rules), the page history, whether the index can still be written, and the
account's own transitions (``state_since``, ``last_transition``).

Two rules shape it beyond the table:

* a page thread that stopped checking is never reported as the last state it
  saw. Its heartbeat (``PageStatus.checked_at_ms``) older than
  ``HEARTBEAT_STALE_MS`` counts as hung -- and so does one that never made
  its first check, ``HEARTBEAT_STALE_MS`` after the service started -- which
  the table puts with a stopped thread. ``starting`` while the page side
  repairs it, ``failed`` otherwise: the page thread is the only one that
  repairs, so a repair counts only while that thread is alive and checking;
* the 60 s rules need the hourly reload of Repair to have been spent. A page
  side that cannot reload at all reports it as not available, so those
  states turn ``failed`` after 60 s rather than waiting forever.
"""

import logging
import threading
from typing import Callable, NamedTuple, Optional

from douyin4u.service.clock import ms_to_timestamp
from douyin4u.service.port import PageStatus

logger = logging.getLogger(__name__)

# The page thread re-checks a blocked page every 30 s and a ready one every
# few seconds; three blocked ticks without a check is not a slow tick.
HEARTBEAT_STALE_MS = 90_000
# How long chat_not_rendered and page_unreadable may last before the reload.
REPAIR_AFTER_MS = 60_000
# The container's window manager (Chrome's window is maximized on it).
WINDOW_MANAGER = "openbox"

NEXT_ACTION_MESSAGES = {
    "none": "Nothing to do.",
    "wait": "Wait; the service is starting or recovering by itself.",
    "scan_qr": "Douyin is logged out: a person logs in on the chat page through noVNC (QR code).",
    "complete_security_verification": ("Douyin shows a verification (a bot check, or the face or SMS check "
                                       "after a login): a person clears it through noVNC."),
    "check_runtime": "The browser, the page thread or the index needs a person: see douyin_get_diagnostics.",
    "upgrade_adapter": "Douyin's page no longer reads as expected: the selectors need updating.",
}


class Derived(NamedTuple):
    state: str
    next_action: str
    reason_code: str
    from_page: bool  # True: the page's own state decided; False: the runtime did


def page_thread_hung(page: PageStatus, now_ms: int, started_ms: Optional[int] = None) -> bool:
    """A running page thread whose last check is older than ``HEARTBEAT_STALE_MS``;
    one that has not checked at all counts from ``started_ms``, when the service started."""
    last = page.checked_at_ms if page.checked_at_ms is not None else started_ms
    return page.thread_running and last is not None and now_ms - last > HEARTBEAT_STALE_MS


def derive_state(page: PageStatus, *, now_ms: int, page_since_ms: int, started_ms: Optional[int] = None,
                 shutting_down: bool = False, index_writable: bool = True) -> Derived:
    if shutting_down:
        return Derived("stopped", "none", "SERVICE_STOPPING", False)
    if not index_writable:
        return Derived("failed", "check_runtime", "INDEX_NOT_WRITABLE", False)
    hung = page_thread_hung(page, now_ms, started_ms)
    if page.lost or not page.thread_running or hung:
        reason = "PAGE_THREAD_HUNG" if hung else ("BROWSER_LOST" if page.lost else "PAGE_THREAD_STOPPED")
        if page.repairing and page.thread_running and not hung:
            return Derived("starting", "wait", reason, False)
        return Derived("failed", "check_runtime", reason, False)
    if page.selector_health.status == "stale":
        return Derived("failed", "upgrade_adapter", "SELECTORS_STALE", True)
    state = page.state
    if state == "starting":
        return Derived("starting", "wait", "PAGE_STARTING", True)
    if state == "ready":
        return Derived("ready", "none", "PAGE_READY", True)
    if state == "logged_out":
        return Derived("logged_out", "scan_qr", "PAGE_LOGGED_OUT", True)
    if state == "challenge":
        return Derived("restricted", "complete_security_verification", "PAGE_CHALLENGE", True)
    if state == "wrong_page" and page.returns_spent:
        # The page side returns it no more: a person brings it back.
        return Derived("failed", "check_runtime", "PAGE_WRONG_PAGE", True)
    if state in ("wrong_page", "loading"):
        return Derived("disconnected", "wait", f"PAGE_{state.upper()}", True)
    if state in ("page_unreadable", "chat_not_rendered"):
        spent = now_ms - page_since_ms >= REPAIR_AFTER_MS and not page.reload_available
        if spent:
            action = "check_runtime" if state == "page_unreadable" else "upgrade_adapter"
            return Derived("failed", action, f"PAGE_{state.upper()}", True)
        return Derived("disconnected", "wait", f"PAGE_{state.upper()}", True)
    # A state this table does not know is a page the service does not
    # recognise: left alone, and reported as such (fail closed).
    return Derived("unknown", "check_runtime", "PAGE_STATE_UNKNOWN", True)


class PageMonitor:
    """What the state table needs to remember between calls. Thread-safe."""

    def __init__(self, store, clock: Callable[[], int]):
        self._store = store
        self._clock = clock
        self._lock = threading.Lock()
        started = clock()
        self._started = started
        self._page_state: Optional[str] = None
        self._page_since = started
        # The last history row written, so the page thread's report of a
        # reading a snapshot already recorded is not written twice.
        self._last_event = None
        self._account_state: Optional[str] = None
        self._account_since = started
        self._last_transition = None
        self.index_writable = True
        self.shutting_down = False

    # ------------------------------------------------- from the page thread
    def on_page_state(self, state: str, detail: Optional[str], at_ms: int) -> None:
        """Every event the page thread reports is history: a transition, or a
        repair action or its outcome, which comes as a repeated ``starting``
        with what was done in ``detail``. Only a change of state moves since
        when the tab has shown it (the 60 s rules)."""
        self._record(state, detail, at_ms, changes_only=False)

    def _record(self, state: str, detail: Optional[str], at_ms: int, *, changes_only: bool) -> None:
        with self._lock:
            changed = state != self._page_state
            if changes_only and not changed or self._last_event == (state, detail, at_ms):
                return
            if changed:
                self._page_state = state
                self._page_since = at_ms
            self._last_event = (state, detail, at_ms)
        try:
            self._store.record_page_event(at_ms, state, detail)
        except Exception:
            # The history is evidence, not the index: losing one row must not
            # stop the page thread. A store that cannot be written shows up
            # on the next message write, which does stop it.
            logger.exception(f"[douyin4u.status] a page history write failed ({state})")

    def page_since(self) -> int:
        with self._lock:
            return self._page_since

    # ------------------------------------------------------- for the tools
    def evaluate(self, page: PageStatus) -> tuple:
        """``(derived, state_since_ms, last_transition)`` for this snapshot."""
        now = self._clock()
        # A change the page thread has not reported (or not yet) is still a
        # change: recorded at the snapshot's own check time. The same reading
        # reported by the page thread afterwards is not recorded again.
        self._record(page.state, page.detail, page.checked_at_ms or now, changes_only=True)
        derived = derive_state(page, now_ms=now, page_since_ms=self.page_since(), started_ms=self._started,
                               shutting_down=self.shutting_down, index_writable=self.index_writable)
        with self._lock:
            if derived.state != self._account_state:
                if self._account_state is not None:
                    self._last_transition = {"from": self._account_state, "to": derived.state,
                                             "at": ms_to_timestamp(now), "reason_code": derived.reason_code}
                self._account_state = derived.state
                self._account_since = now
            return derived, self._account_since, self._last_transition


def _ready(ok: bool, reason: str) -> dict:
    return {"ready": True, "reason_code": None} if ok else {"ready": False, "reason_code": reason}


def readiness(state: str, *, display_set: bool, send_cap_set: bool, executor_running: bool,
              media_available: bool) -> dict:
    """``AccountStatus.readiness``: receive and send only in ``ready``."""
    if not send_cap_set:
        send = _ready(False, "UNSUPPORTED")
    elif state == "restricted":
        send = _ready(False, "ACCOUNT_RESTRICTED")
    elif state != "ready":
        send = _ready(False, "ACCOUNT_NOT_READY")
    else:
        send = _ready(executor_running, "RUNTIME_UNAVAILABLE")
    return {
        "inspect": _ready(display_set, "RUNTIME_UNAVAILABLE"),
        # Login is the operator's act through noVNC; no tool performs it.
        "login": _ready(False, "UNSUPPORTED"),
        "receive": _ready(state == "ready", "ACCOUNT_NOT_READY"),
        "send": send,
        # A fetch goes to the CDN outside the browser, so the page state does not gate it.
        "media_fetch": _ready(media_available, "UNSUPPORTED"),
    }


def account_status(*, account_id: str, page: PageStatus, derived: Derived, state_since_ms: int,
                   last_transition, page_since_ms: int, now_ms: int, readiness_block: dict,
                   job_counts: dict, detector: str) -> dict:
    """The contract's ``AccountStatus`` for one snapshot."""
    observed = page.checked_at_ms if derived.from_page and page.checked_at_ms is not None else now_ms
    detail = page.detail
    if derived.reason_code == "PAGE_THREAD_HUNG" or derived.reason_code == "PAGE_THREAD_STOPPED" and not detail:
        # The page block is the last thing the thread saw; say it is stale. A
        # stopped thread's detail is why it stopped (PageStatus.detail).
        seen = ms_to_timestamp(page.checked_at_ms) if page.checked_at_ms else "never"
        detail = f"the page thread is not checking the page (last check: {seen})"
    browser = page.browser
    display_up = readiness_block["inspect"]["ready"]  # configured, not probed (douyin-mcp.md)
    restriction = None
    if derived.state == "restricted":
        restriction = {"scope": "all", "detected_at": ms_to_timestamp(page_since_ms),
                       "message": None, "capture_id": None}
    return {
        "account_id": account_id,
        "state": derived.state,
        "state_since": ms_to_timestamp(state_since_ms),
        "evidence": {
            "source": "browser_page" if derived.from_page else "supervisor",
            "confidence": "verified",
            "detector": detector,
            "candidate_state": None,
            "observed_at": ms_to_timestamp(observed),
        },
        "next_action": {"code": derived.next_action, "message": NEXT_ACTION_MESSAGES[derived.next_action]},
        "readiness": readiness_block,
        "runtime": {
            "managed": True,
            "display": "up" if display_up else "down",
            "accessibility": "not_applicable",
            "window_manager": WINDOW_MANAGER if display_up else None,
            "client_process": browser.process,
            "client_pid": browser.pid,
            "client_started_at": None if browser.started_at_ms is None else ms_to_timestamp(browser.started_at_ms),
            "client_restart_count": browser.restart_count,
        },
        "browser": {"name": browser.name, "version": browser.version},
        "profile": {"self_display_name": None, "self_source_id": None},
        "restriction": restriction,
        "jobs": {"queued": job_counts.get("queued", 0), "running": job_counts.get("running", 0),
                 "unknown": job_counts.get("unknown", 0)},
        "last_transition": last_transition,
        "page": {"state": page.state, "detail": detail},
    }
