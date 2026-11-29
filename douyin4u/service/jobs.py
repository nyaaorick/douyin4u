# encoding:utf-8

"""Send jobs: wechat-heron's CON-SM-JOB, with douyin-mcp.md's outcome table.

A send is a job keyed by the caller's ``request_id``, persisted before the
call returns, run by one executor thread strictly one at a time, oldest
first, and handed to the page thread only while the account is ``ready``.
What the page thread reports per line decides the job's end, by the
contract's table (``_finish``); a raise never loses the count of lines sent.

Four things here exist so a reply is never sent twice, never mistaken, and never sent over someone's answer:

* **running is written when the page thread starts the send.** At a restart
  a job still ``running`` may have put lines on the fan's screen, so it
  becomes ``unknown`` (``executor_interrupted``), never ``queued`` again; so
  does a ``queued`` one with ledger lines. Once a send has started, a write
  that fails is tried again until it lands. A job handed over but not
  started is withdrawn (``SendHandle.cancel``) at its deadline, on a cancel,
  or when the page stops being ready.
* **the ledger (sent_lines).** Every line the page thread put on the page is
  recorded the moment it reports it, before the next panel read, so the
  account's own message that comes back is known to be the API's (origin
  ``api``). The same rows are the send cap's count, so the cap survives a
  restart.
* **nothing into a conversation the agent cannot have read.** A send is
  refused while the conversation's roster row shows messages past the fan's
  position (``unread_messages``), at submission and again at hand-over, and a
  queued job ends failed once someone else answered the fan after it was made
  (``answered_elsewhere``). The hand-over waits for a roster read after the
  page last left ready, so the check never reads a roster from before.
* **reconciliation.** An ``unknown`` job is confirmed once every line is
  seen on the page; Douyin offers no authoritative source to prove a line
  was not sent, so it never becomes ``failed`` by itself: after its checks it
  stays ``unknown``, ``inconclusive``, for a person.
"""

import asyncio
import hashlib
import json
import logging
import sqlite3
import threading
import unicodedata
from typing import Optional

from douyin4u.outbound import alnum_only, reply_lines
from douyin4u.service.clock import ms_to_timestamp, new_id
from douyin4u.service.errors import ServiceError
from douyin4u.service.notify import Signal
from douyin4u.service.port import LineResult, SendOutcome
from douyin4u.service.status import page_thread_hung

logger = logging.getLogger(__name__)

RESTING = ("locally_confirmed", "succeeded", "failed", "unknown", "cancelled")
IMAGE_TEXT = "[image]"  # an image's line in the ledger, and its own message's
HOUR_MS = 3_600_000
DAY_MS = 86_400_000
MAX_ATTEMPTS = 1  # a failed step is reported, not retried behind the caller's back
_POLL_S = 0.05
# How long a hand-over waits for the page thread's dedicated roster read.
ROSTER_REFRESH_TIMEOUT_S = 2.0
# A started send whose page thread is gone (stopped, or hung past the
# heartbeat limit) for this long will never report: it ends unknown.
PAGE_GONE_GRACE_MS = 10_000
# After the page side gave a send back unstarted, before handing it again.
HAND_BACK_PAUSE_S = 1.0
# The longest wait between two tries of a write a started send depends on.
WRITE_RETRY_MAX_S = 2.0
# After the page thread stopped a send for a logout or a challenge that the
# snapshot may not show yet: nothing is handed over until the page state
# changes, or this long has passed.
SUSPEND_PAUSE_MS = 5_000

# A line the page thread could not send, before its Enter: the job's error.
_NOT_SENT = {
    "target_unverifiable": "TARGET_UNVERIFIABLE",
    "target_mismatch": "TARGET_VERIFICATION_FAILED",
    "readback_mismatch": "CONTENT_READBACK_MISMATCH",
}
_MESSAGES = {
    "TARGET_UNVERIFIABLE": "The conversation's row left the screen; nothing was sent.",
    "TARGET_VERIFICATION_FAILED": "The open conversation is not the target; nothing was sent.",
    "CONTENT_READBACK_MISMATCH": "The composer did not hold the typed line; nothing was sent.",
    "UI_STEP_FAILED": "A step before the first Enter failed; nothing was sent.",
    "SEND_REJECTED_BY_CLIENT": "The page refused the first line; nothing was sent.",
    "SEND_PARTIAL": "The send stopped partway: the lines already sent are on the fan's screen.",
    "OUTCOME_UNKNOWN": "A line may have been sent but the page did not confirm it.",
    "JOB_EXPIRED": "The job did not start before its deadline; it was withdrawn and will never be sent.",
}


def _error(code: str, details: dict, **extra) -> dict:
    return ServiceError(code, _MESSAGES.get(code, code), details=details, **extra).to_object()


# The two refusals that keep a send out of a conversation the agent cannot
# have read up to date (douyin_send_text, the unread check; Jobs).
def _unread(conversation_id: str) -> dict:
    return {"code": "TARGET_UNVERIFIABLE", "retryable": True,
            "message": "The conversation holds messages the index has not read; nothing was sent.",
            "details": {"conversation_id": conversation_id, "reason": "unread_messages"}}


def _answered(conversation_id: str) -> dict:
    return {"code": "TARGET_UNVERIFIABLE", "retryable": False,
            "message": "Someone else answered this fan while the job waited; nothing was sent.",
            "details": {"conversation_id": conversation_id, "reason": "answered_elsewhere"}}


def normalize_text(text: str, max_chars: int) -> str:
    """wechat-heron's rule: CRLF to LF; no control characters but LF and tab; not blank."""
    text = text.replace("\r\n", "\n")
    for ch in text:
        if ch not in "\n\t" and unicodedata.category(ch) == "Cc":
            raise ServiceError("INVALID_ARGUMENT", "text contains a control character.",
                               details={"field": "text", "reason": "control_character"})
    if not reply_lines(text):
        raise ServiceError("INVALID_ARGUMENT", "text is empty.", details={"field": "text", "reason": "empty"})
    if len(text) > max_chars:
        raise ServiceError("INVALID_ARGUMENT", "text is too long.", details={"field": "text", "reason": "too_long"})
    return text


def _sha(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode("utf-8")).hexdigest()


def _empty_line_timings() -> dict:
    return {"first_key_at": None, "enter_at": None, "confirmed_at": None}


def _new_timings(queued_at: Optional[int], lines_total: int) -> dict:
    return {
        "queued_at": queued_at,
        "handed_at": None,
        "started_at": None,
        "lines": [_empty_line_timings() for _ in range(lines_total)],
        "ended_at": None,
    }


def _merge_timings(job: dict, *, handed_at: Optional[int] = None, started_at: Optional[int] = None,
                   lines=(), ended_at: Optional[int] = None) -> dict:
    """Merge stage timestamps into ``job['timings']`` with write-once semantics:
    every non-null field already written stays unchanged."""
    existing = job.get("timings")
    if existing is None:
        merged = _new_timings(None, job["lines_total"])
    else:
        merged = {
            "queued_at": existing.get("queued_at"),
            "handed_at": existing.get("handed_at"),
            "started_at": existing.get("started_at"),
            "lines": [dict(entry) for entry in (existing.get("lines") or [])],
            "ended_at": existing.get("ended_at"),
        }
        while len(merged["lines"]) < job["lines_total"]:
            merged["lines"].append(_empty_line_timings())
    if merged["handed_at"] is None and handed_at is not None:
        merged["handed_at"] = handed_at
    if merged["started_at"] is None and started_at is not None:
        merged["started_at"] = started_at
    for line in lines:
        if 0 <= line.index < len(merged["lines"]):
            slot = merged["lines"][line.index]
            if slot["first_key_at"] is None and line.first_key_at_ms is not None:
                slot["first_key_at"] = line.first_key_at_ms
            if slot["enter_at"] is None and line.enter_at_ms is not None:
                slot["enter_at"] = line.enter_at_ms
            if slot["confirmed_at"] is None and line.confirmed_at_ms is not None:
                slot["confirmed_at"] = line.confirmed_at_ms
    if merged["ended_at"] is None and ended_at is not None:
        merged["ended_at"] = ended_at
    return merged


def job_out(job: dict, account_id: str, events=None) -> dict:
    """The contract's ``Job``."""
    def stamp(ms):
        return None if ms is None else ms_to_timestamp(ms)

    timings = _merge_timings(job)
    return {
        "job_id": job["job_id"], "type": job["type"], "state": job["state"],
        "request_id": job["request_id"], "account_id": account_id,
        "conversation_id": job["conversation_id"], "media_id": job["media_id"],
        "created_at": stamp(job["created_ms"]), "updated_at": stamp(job["updated_ms"]),
        "started_at": stamp(job["started_ms"]), "finished_at": stamp(job["finished_ms"]),
        "deadline_at": stamp(job["deadline_ms"]),
        "attempt": job["attempt"], "max_attempts": job["max_attempts"], "step": job["step"],
        "commit_attempted": bool(job["commit_attempted"]),
        "blocked_reason": job["blocked_reason"], "result": job["result"], "error": job["error"],
        "reconciliation": job["reconciliation"],
        "retry_of": job["retry_of"], "retried_by": job["retried_by"],
        "timings": timings,
        "events": None if events is None else [
            {"seq": e["seq"], "at": ms_to_timestamp(e["at_ms"]), "from_state": e["from_state"],
             "to_state": e["to_state"], "step": e["step"], "detail": e["detail"], "capture_id": None}
            for e in events],
    }


class Jobs:
    """Submission, the executor thread, recovery and reconciliation."""

    def __init__(self, service):
        self._service = service
        self._store = service.store
        self._settings = service.settings
        self._clock = service.clock
        self.changed = Signal()
        # Guards the hand-over: which job the page thread holds, and the
        # cancel that may withdraw it. Never held while waiting.
        self._lock = threading.Lock()
        self._submit_lock = threading.Lock()
        self._current = None  # (job_id, conversation_id, handle)
        self._withdrawn = set()
        self._next_check = {}  # job_id -> when its next reconciliation check is due
        self._suspended_ms = None  # when the page thread last stopped a send as suspended
        # The roster reads the index had when the page last left ready: a job
        # is handed over only on a roster read after that (_roster_fresh).
        self._roster_mark = 0
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None

    # ============================================================ lifecycle
    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def recover(self) -> None:
        """At start, before the executor: a job ``running`` may have sent lines,
        and so may a ``queued`` one with ledger lines (its running write never
        landed before the process stopped)."""
        for job in self._store.jobs_in(("running",)):
            self._interrupted(job)
        for job in self._store.jobs_in(("queued",)):
            if self._store.sent_lines_of(job["job_id"]):
                self._interrupted(job)
        for job in self._store.jobs_in(("unknown",)):
            if (job["reconciliation"] or {}).get("status") == "pending":
                self._next_check[job["job_id"]] = self._clock()

    def _interrupted(self, job: dict) -> None:
        """A send that will never report: ``unknown``, ``executor_interrupted``, to reconcile."""
        seen = sum(1 for r in self._store.sent_lines_of(job["job_id"]) if r["confirmed"] or r["matched_message_id"])
        details = {"cause": "executor_interrupted", "lines_sent": seen, "lines_total": job["lines_total"]}
        now = self._clock()
        if self._store.transition(job["job_id"], (job["state"],), "unknown",
                                  {"error": _error("OUTCOME_UNKNOWN", details), "lines_sent": seen,
                                   "attempt": max(job["attempt"], 1), "commit_attempted": 1,
                                   "reconciliation": self._pending(),
                                   "timings": _merge_timings(job, ended_at=now)},
                                  detail={"cause": "executor_interrupted"}):
            self._next_check[job["job_id"]] = now
            self._notify()

    def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="douyin4u-jobs", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Start nothing new. A send the page thread already started is left to finish."""
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(5)

    def _notify(self) -> None:
        self.changed.bump()

    # =========================================================== submission
    def submit_text(self, inp) -> tuple:
        text = normalize_text(inp.text, self._settings.max_text_chars)
        lines = reply_lines(text)
        if not all(alnum_only(line) for line in lines):
            # Its bubble is matched on letters and digits: nothing could
            # confirm such a line, and the send would stop at it.
            raise ServiceError("INVALID_ARGUMENT", "A line has no letter or digit.",
                               details={"field": "text", "reason": "no_text_to_match"})
        return self._submit("send_text", inp, identity=_sha(text),
                            prepare=lambda: ({"lines": lines}, len(lines), _sha(text)))

    def submit_media(self, inp, resolve_media) -> tuple:
        """``resolve_media()`` returns the upload's media row or raises; called after the idempotency check."""
        def prepare():
            media = resolve_media()
            return {"path": media["path"]}, 1, media["sha256"]

        return self._submit("send_media", inp, identity=inp.media_id, prepare=prepare, media_id=inp.media_id)

    def _submit(self, kind: str, inp, *, identity: str, prepare, media_id: Optional[str] = None) -> tuple:
        """The submission checks, in order; ``prepare()`` -> (payload, lines, content hash) after idempotency."""
        request_hash = _sha(kind, inp.conversation_id, identity, inp.ttl_seconds, inp.retry_of,
                            inp.accept_duplicate_risk)
        with self._submit_lock:
            existing = self._store.job_by_request(inp.request_id)
            if existing is not None:
                if existing["request_hash"] != request_hash:
                    raise ServiceError("IDEMPOTENCY_CONFLICT", "request_id was used with other parameters.",
                                       details={"job_id": existing["job_id"]})
                return existing, True
            payload, lines_total, content_sha256 = prepare()
            chat = self._store.chat(inp.conversation_id)
            if chat is None:
                raise ServiceError("CONVERSATION_NOT_FOUND", "Unknown conversation.",
                                   details={"conversation_id": inp.conversation_id})
            if not chat["on_screen"]:
                raise ServiceError("TARGET_UNVERIFIABLE",
                                   "The conversation's row was not on screen at the last roster read.",
                                   details={"conversation_id": inp.conversation_id, "identity_status": "stale"})
            if self._store.unread(inp.conversation_id):
                raise ServiceError(**_unread(inp.conversation_id))
            state = self._service.evaluate()[1].state
            if state == "restricted":
                raise ServiceError("ACCOUNT_RESTRICTED", "A challenge is up; sending is suspended.",
                                   details={"scope": "all"})
            self._check_retry(kind, inp, content_sha256)
            self._check_prior_unknown(inp, content_sha256)
            # An unknown job counts only while it is being reconciled: one left
            # inconclusive stays unknown for good, and would fill the queue for good.
            active = [job for job in self._store.jobs_in(("queued", "running", "unknown"))
                      if job["state"] != "unknown" or (job["reconciliation"] or {}).get("status") == "pending"]
            if len(active) >= self._settings.job_max_queue:
                raise ServiceError("QUEUE_FULL", "Too many jobs are queued, running or being reconciled.",
                                   details={"limit": self._settings.job_max_queue})
            self._check_cap(lines_total)
            now = self._clock()
            ttl = inp.ttl_seconds if inp.ttl_seconds is not None else self._settings.job_default_ttl_s
            fields = {
                "job_id": new_id("job", now), "type": kind, "request_id": inp.request_id,
                "request_hash": request_hash, "state": "queued", "conversation_id": inp.conversation_id,
                "media_id": media_id, "content_sha256": content_sha256, "payload": payload,
                "lines_total": lines_total, "max_attempts": MAX_ATTEMPTS, "retry_of": inp.retry_of,
                "blocked_reason": self._blocked_reason(self._service.evaluate()[1]),
                "created_ms": now, "updated_ms": now, "deadline_ms": now + ttl * 1000,
                "timings": _new_timings(now, lines_total),
            }
            try:
                job = self._store.create_job(fields, retry_of=inp.retry_of)
            except sqlite3.IntegrityError:
                # The same request_id won a race with this call: answer as a repeat.
                return self._store.job_by_request(inp.request_id), True
        self._notify()
        self._wake.set()
        return job, False

    def _check_retry(self, kind: str, inp, content_sha256: str) -> None:
        if not inp.retry_of:
            return
        old = self._store.job(inp.retry_of)

        def refuse(reason, state=None):
            raise ServiceError("RETRY_NOT_ALLOWED", "retry_of names a job that may not be retried.",
                               details={"job_id": inp.retry_of, "state": state, "reason": reason})

        if old is None:
            refuse("not_found")
        if (old["type"], old["conversation_id"], old["content_sha256"]) != (kind, inp.conversation_id,
                                                                           content_sha256):
            refuse("different_send", old["state"])
        if self._store.retry_successor(old["job_id"]) is not None:
            refuse("already_retried", old["state"])
        if old["state"] == "failed":
            # The lines already sent are on the fan's screen.
            if (old["error"] or {}).get("code") == "SEND_PARTIAL" and not inp.accept_duplicate_risk:
                refuse("duplicate_risk_not_accepted", "failed")
            return
        if old["state"] == "unknown":
            status = (old["reconciliation"] or {}).get("status")
            if status == "pending":
                refuse("reconciliation_pending", "unknown")
            if not inp.accept_duplicate_risk:
                refuse("duplicate_risk_not_accepted", "unknown")
            return
        refuse("state", old["state"])

    def _check_prior_unknown(self, inp, content_sha256: str) -> None:
        for job in self._store.unknown_jobs_like(inp.conversation_id, content_sha256):
            if job["job_id"] == inp.retry_of or self._store.retry_successor(job["job_id"]) is not None:
                continue
            raise ServiceError("PRIOR_OUTCOME_UNKNOWN", "An unknown send of the same content to the same fan exists.",
                               details={"job_id": job["job_id"]})

    def _check_cap(self, lines: int) -> None:
        """The hard cap: messages sent in the window plus those queued and running."""
        hour, day = self._settings.max_sends_per_hour, self._settings.max_sends_per_day
        if hour is None or day is None:
            raise ServiceError("UNSUPPORTED", "No send cap is configured, so no send is allowed.",
                               details={"capability": "send.text", "status": "unsupported"})
        now = self._clock()
        active = self._store.jobs_in(("queued", "running"))
        pending = sum(j["lines_total"] for j in active)
        for window, span, limit in (("hour", HOUR_MS, hour), ("day", DAY_MS, day)):
            times = self._store.sent_times_since(now - span, [j["job_id"] for j in active])
            excess = len(times) + pending + lines - limit
            if excess > 0:
                retry_after = times[excess - 1] + span - now if excess <= len(times) else span
                raise ServiceError("QUEUE_FULL", "The send cap is reached.", retry_after_ms=max(0, retry_after),
                                   details={"reason": "send_cap", "window": window, "limit": limit})

    # =============================================================== queries
    def get(self, *, job_id=None, request_id=None) -> dict:
        job = self._store.job(job_id) if job_id else self._store.job_by_request(request_id)
        if job is None:
            details = {"job_id": job_id} if job_id else {"request_id": request_id}
            raise ServiceError("JOB_NOT_FOUND", "Unknown job.", details=details)
        return job

    async def wait(self, job_id: str, wait_ms: int) -> dict:
        """Until the job rests or ``wait_ms`` ends; the job as it then stands."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait_ms / 1000.0
        while True:
            seen = self.changed.version
            job = self._store.job(job_id)
            remaining = deadline - loop.time()
            if job["state"] in RESTING or remaining <= 0:
                return job
            await self.changed.wait(seen, remaining)

    def cancel(self, job_id: str, reason: Optional[str]) -> dict:
        job = self.get(job_id=job_id)
        if job["state"] == "cancelled":
            return job
        if job["state"] != "queued":
            raise ServiceError("JOB_NOT_CANCELLABLE", "Only a queued job can be cancelled.",
                               details={"state": job["state"]})
        with self._lock:
            current = self._current
            if current is not None and current[0] == job_id:
                if not current[2].cancel():
                    raise ServiceError("JOB_NOT_CANCELLABLE", "The send has started.", details={"state": "running"})
                self._withdrawn.add(job_id)
            now = self._clock()
            done = self._store.transition(job_id, ("queued",), "cancelled",
                                          {"finished_ms": now, "timings": _merge_timings(job, ended_at=now)},
                                          detail={"reason": reason} if reason else None)
        if done is None:
            job = self.get(job_id=job_id)
            if job["state"] != "cancelled":
                raise ServiceError("JOB_NOT_CANCELLABLE", "Only a queued job can be cancelled.",
                                   details={"state": job["state"]})
            return job
        self._notify()
        return done

    def diagnostics(self, limit: int, account_id: str) -> dict:
        return {
            "counts": self._store.job_counts(),
            "unresolved": [job_out(j, account_id) for j in self._store.jobs_in(("unknown",), limit=limit)],
            "recent": [job_out(j, account_id) for j in self._store.recent_jobs(limit)],
        }

    def wake(self) -> None:
        """Wake the executor loop immediately (e.g. after a roster read or page-state change)."""
        self._wake.set()

    # ======================================================== the executor
    def _loop(self) -> None:
        while not self._stop.is_set():
            self._wake.clear()
            try:
                busy = self._tick()
            except Exception:
                # A hand-over that raises (the page side refuses submit_*) is
                # not tried again before a pause, like a send given back.
                logger.exception("[douyin4u.jobs] executor tick failed")
                self._stop.wait(HAND_BACK_PAUSE_S)
                continue
            if not busy and not self._stop.is_set():
                self._wake.wait(0.2)

    def _tick(self) -> bool:
        now = self._clock()
        self._expire(now)
        self._reconcile_due(now)
        head = self._store.jobs_in(("queued",), limit=1)
        if not head:
            return False
        derived = self._service.evaluate()[1]
        if derived.state != "ready":
            self._block_all(derived)
            return False
        if self._suspended_ms is not None:
            changed = self._service.monitor.page_since() > self._suspended_ms
            if not changed and now - self._suspended_ms < SUSPEND_PAUSE_MS:
                return False
            self._suspended_ms = None
        # Dedicated read-only roster read made for this hand-over (contract,
        # Latency 2026-11-29): outside self._lock so we never block the page
        # thread or cancel(), ensuring answered_elsewhere and unread_messages
        # inspect the latest roster without waiting for the next scan tick.
        if not self._service.channel.refresh_roster(timeout_s=ROSTER_REFRESH_TIMEOUT_S):
            derived = self._service.evaluate()[1]
            if derived.state != "ready":
                self._block_all(derived)
            return False
        if self._stop.is_set():
            return False
        self._expire(self._clock())
        derived = self._service.evaluate()[1]
        if derived.state != "ready":
            self._block_all(derived)
            return False
        if not self._roster_fresh():
            return False
        self._run(head[0]["job_id"])
        return True

    # ===================================================== the hand-over checks
    def page_left_ready(self) -> None:
        """The page thread reported a state other than ready: until its next
        roster read, nothing is handed over (main session, 2026-11-16). The
        checks at hand-over read the roster, and one from before a challenge
        says nothing of what arrived during it. From page-thread events, so
        the gate is the page side's own word."""
        self._roster_mark = self._store.roster_reads

    def _roster_fresh(self) -> bool:
        """A roster read since the page last left ready, and since the start."""
        return self._store.roster_reads > self._roster_mark

    def _refusal(self, job: dict) -> Optional[dict]:
        """Why a queued job may not be handed over, or None: someone else
        answered the fan after it was made (not retryable: the agent stands
        down), or the conversation holds messages the index has not read."""
        conversation_id = job["conversation_id"]
        if self._store.answered_since(conversation_id, job["created_ms"]):
            return _answered(conversation_id)
        if self._store.unread(conversation_id):
            return _unread(conversation_id)
        return None

    @staticmethod
    def _blocked_reason(derived) -> Optional[dict]:
        if derived.state == "ready":
            return None
        if derived.state == "restricted":
            code = "ACCOUNT_RESTRICTED"
        elif derived.reason_code in ("PAGE_THREAD_STOPPED", "PAGE_THREAD_HUNG", "BROWSER_LOST"):
            code = "RUNTIME_UNAVAILABLE"
        else:
            code = "ACCOUNT_NOT_READY"
        return {"code": code, "account_state": derived.state}

    def _block_all(self, derived) -> None:
        reason = self._blocked_reason(derived)
        changed = False
        for job in self._store.jobs_in(("queued",)):
            if job["blocked_reason"] != reason:
                self._store.transition(job["job_id"], ("queued",), None, {"blocked_reason": reason})
                changed = True
        if changed:
            self._notify()

    def _expire(self, now: int) -> None:
        with self._lock:
            handed = self._current[0] if self._current else None
        for job in self._store.jobs_in(("queued",)):
            if job["deadline_ms"] <= now and job["job_id"] != handed:
                self._expire_one(job)

    def _expire_one(self, job: dict) -> None:
        error = _error("JOB_EXPIRED", {"deadline_at": ms_to_timestamp(job["deadline_ms"])})
        now = self._clock()
        if self._store.transition(job["job_id"], ("queued",), "failed",
                                  {"error": error, "finished_ms": now,
                                   "timings": _merge_timings(job, ended_at=now)}):
            self._notify()

    def _run(self, job_id: str) -> None:
        with self._lock:
            job = self._store.job(job_id)
            if job is None or job["state"] != "queued":
                return
            refusal = self._refusal(job)
            if refusal is not None:
                # Never running, no commit marker: nothing was typed.
                error = ServiceError(**refusal).to_object()
                now = self._clock()
                self._store.transition(job_id, ("queued",), "failed",
                                       {"error": error, "finished_ms": now,
                                        "timings": _merge_timings(job, ended_at=now)},
                                       detail={"code": error["code"], "reason": error["details"]["reason"]})
                self._notify()
                return
            self._store.transition(job_id, ("queued",), None, {"blocked_reason": None}, step="handed_to_page")
            channel = self._service.channel
            # Current before submit_*: the page thread may enter a line before
            # it returns, and on_line_sent reads this without the lock.
            self._current = (job_id, job["conversation_id"], None)
            try:
                if job["type"] == "send_media":
                    handle = channel.submit_image(job["conversation_id"], job["payload"]["path"])
                else:
                    handle = channel.submit_text(job["conversation_id"], job["payload"]["lines"])
            except BaseException:
                self._current = None
                raise
            self._current = (job_id, job["conversation_id"], handle)
        try:
            if not self._wait_for_start(job, handle):
                return
            # From here the page thread may be typing: the job never stays
            # queued (it would be handed over again) and never stays running
            # with its outcome unwritten, whatever the disk says.
            running_at = self._clock()
            handed_at = getattr(handle, "handed_at_ms", None)
            if handed_at is None:
                handed_at = running_at
            timings = _merge_timings(job, handed_at=handed_at, started_at=running_at)
            try:
                running = self._durably(f"{job_id}: the running write", lambda: self._store.transition(
                    job_id, ("queued",), "running",
                    {"started_ms": running_at, "attempt": job["attempt"] + 1, "commit_attempted": 1,
                     "timings": timings},
                    step="send_started"))
            finally:
                ack = getattr(handle, "_running_ack", None)
                if ack is not None:
                    ack.set()
            self._notify()
            if running is None:
                if not self._stop.is_set():
                    logger.error(f"[douyin4u.jobs] {job_id} started but was no longer queued")
                return
            if self._wait_for_done(running, handle):
                self._durably(f"{job_id}: the outcome write", lambda: self._finish(job_id, handle.outcome))
        finally:
            ack = getattr(handle, "_running_ack", None)
            if ack is not None:
                ack.set()
            with self._lock:
                # A send the page thread still holds, started and not ended (the
                # service is stopping, or gave it up as interrupted), stays
                # current until the next hand-over: a line it enters later is
                # still this job's.
                if not handle.started.is_set() or handle.done.is_set():
                    self._current = None
                self._withdrawn.discard(job_id)

    def _wait_for_done(self, job: dict, handle) -> bool:
        """True once the outcome is in. False when the service is stopping (recovery
        makes the job unknown at the next start) or the page thread is gone."""
        gone_since = None
        while not handle.done.wait(0.5):
            if self._stop.is_set():
                return False
            # The snapshot itself, not the account state: a state decided
            # before the page thread is looked at (the index not writable)
            # must not hide a dead one.
            page = self._service.page()
            if page.thread_running and not page_thread_hung(page, self._clock()):
                gone_since = None
                continue
            gone_since = gone_since or self._clock()
            if self._clock() - gone_since >= PAGE_GONE_GRACE_MS:
                logger.error(f"[douyin4u.jobs] {job['job_id']}: the page thread is gone mid-send")
                self._durably(f"{job['job_id']}: the interrupted write", lambda: self._interrupted(job))
                return False
        return True

    def _durably(self, what: str, write):
        """``write()``, tried again in place until it lands; None if the
        service stops first (recovery then finds the job at the next start)."""
        delay = 0.05
        while True:
            try:
                return write()
            except Exception:
                logger.exception(f"[douyin4u.jobs] {what} failed; trying again")
            if self._stop.wait(delay):
                return None
            delay = min(delay * 2, WRITE_RETRY_MAX_S)

    def _wait_for_start(self, job: dict, handle) -> bool:
        """True once the page thread started it; False when it was withdrawn."""
        job_id = job["job_id"]
        while True:
            if handle.started.wait(_POLL_S):
                return True
            with self._lock:
                if job_id in self._withdrawn:
                    return False  # cancelled by the caller; already recorded
            if handle.done.is_set():
                if handle.started.is_set():
                    return True  # it started and ended since the wait above: its outcome counts
                # The page side gave it back unstarted: it stays queued, and is
                # not handed again before a pause.
                self._stop.wait(HAND_BACK_PAUSE_S)
                return False
            if self._clock() >= job["deadline_ms"]:
                if handle.cancel():
                    self._expire_one(job)
                    return False
                continue
            derived = self._service.evaluate()[1]
            if self._stop.is_set() or derived.state != "ready":
                # Handed over only while ready: take it back until it is again.
                if handle.cancel():
                    reason = self._blocked_reason(derived) if derived.state != "ready" else None
                    self._store.transition(job_id, ("queued",), None, {"blocked_reason": reason})
                    self._notify()
                    return False

    # ============================================================ outcomes
    def _norm(self, job: dict, index: int, reported: str = "") -> str:
        """The ledger text of a job's line; what the page side reported when the job has no such line."""
        if job["type"] == "send_media":
            return IMAGE_TEXT
        lines = job["payload"]["lines"]
        return alnum_only(lines[index] if 0 <= index < len(lines) else reported)

    def _finish(self, job_id: str, outcome: Optional[SendOutcome]) -> None:
        job = self._store.job(job_id)
        if job is None or job["state"] != "running":
            return  # a write tried again after its transition landed
        total = job["lines_total"]
        # A started send that says nothing, or whose outcome leaves out a line
        # the page thread reported entered, broke SendOutcome's promise. Such a
        # line may be on the fan's screen: it is unconfirmed, and the job can
        # end unknown at best, never failed with "nothing was sent".
        broken = outcome is None
        if outcome is None:
            outcome = SendOutcome(lines_total=total, raised="the page side reported no outcome")
        listed = {line.index for line in outcome.lines}
        omitted = tuple(LineResult(index=row["line_index"], outcome="unconfirmed")
                        for row in self._store.sent_lines_of(job_id) if row["line_index"] not in listed)
        broken = broken or bool(omitted)
        lines = tuple(sorted(outcome.lines + omitted, key=lambda line: line.index))
        # The ledger follows the outcome: a line that may be on the page stays.
        for line in lines:
            if line.outcome in ("sent", "unconfirmed"):
                self._store.add_sent_line(job_id=job_id, conversation_id=job["conversation_id"],
                                          line_index=line.index, norm_text=self._norm(job, line.index),
                                          server_id=line.server_id, confirmed=line.outcome == "sent")
            else:
                self._store.drop_sent_line(job_id, line.index)
        sent = sum(1 for line in lines if line.outcome == "sent")
        counts = {"lines_sent": sent, "lines_total": total}
        now = self._clock()
        if broken or any(line.outcome == "unconfirmed" for line in lines):
            cause = "adapter_error_after_commit" if broken or outcome.raised else "confirm_timeout"
            timings = _merge_timings(job, lines=lines, ended_at=now)
            self._store.transition(job_id, ("running",), "unknown",
                                   {"error": _error("OUTCOME_UNKNOWN", {"cause": cause, **counts}),
                                    "lines_sent": sent, "reconciliation": self._pending(),
                                    "timings": timings},
                                   step="local_result_observed", detail={"cause": cause, **counts})
            self._next_check[job_id] = now
            self._reconcile(job_id, count=True)
        elif total and sent == total:
            timings = _merge_timings(job, lines=lines, ended_at=now)
            self._store.transition(job_id, ("running",), "locally_confirmed",
                                   {"result": self._result(job_id, total, sent), "lines_sent": sent,
                                    "finished_ms": now, "timings": timings},
                                   step="local_result_observed", detail=counts)
        elif sent == 0:
            first = lines[0] if lines else None
            if first is not None and first.outcome == "not_sent" and first.reason == "suspended":
                # A logout or a challenge before anything was typed: back in the
                # queue, and not an attempt, since nothing reached the page.
                # Held until the page state moves (_tick): the snapshot may
                # still say ready.
                self._suspended_ms = now
                derived = self._service.evaluate()[1]
                self._store.transition(job_id, ("running",), "queued",
                                       {"attempt": max(0, job["attempt"] - 1), "commit_attempted": 0,
                                        "started_ms": None, "blocked_reason": self._blocked_reason(derived)
                                        or {"code": "ACCOUNT_NOT_READY", "account_state": derived.state}},
                                       detail={"reason": "suspended"})
            else:
                self._fail(job_id, self._first_failure(job, first), now, counts,
                           _merge_timings(job, lines=lines, ended_at=now))
        else:
            self._fail(job_id, _error("SEND_PARTIAL", counts), now, counts,
                       _merge_timings(job, lines=lines, ended_at=now))
        self._notify()

    def _first_failure(self, job: dict, first) -> dict:
        if first is not None and first.outcome == "rejected":
            return _error("SEND_REJECTED_BY_CLIENT", {"line_index": first.index})
        reason = first.reason if first is not None else None
        code = _NOT_SENT.get(reason, "UI_STEP_FAILED")
        if code == "TARGET_UNVERIFIABLE":
            return _error(code, {"conversation_id": job["conversation_id"], "identity_status": "stale"})
        return _error(code, {"step": reason or "send", "line_index": first.index if first else 0})

    def _fail(self, job_id: str, error: dict, now: int, counts: dict, timings: dict) -> None:
        self._store.transition(job_id, ("running",), "failed",
                               {"error": error, "lines_sent": counts["lines_sent"], "finished_ms": now,
                                "timings": timings},
                               step="local_result_observed", detail={"code": error["code"], **counts})

    def _result(self, job_id: str, total: int, sent: int) -> dict:
        """``{lines_total, lines_sent, confirmation, delivery}`` of a confirmed send."""
        rows = self._store.sent_lines_of(job_id)
        evidence = [{"kind": "ui_message_observed", "strength": "strong" if r["matched_message_id"] else "medium",
                     "observed_at": ms_to_timestamp(r["at_ms"]), "message_id": r["matched_message_id"],
                     "capture_id": None} for r in rows]
        last = next((r for r in rows if r["line_index"] == total - 1), None)
        result = {"lines_total": total, "lines_sent": sent,
                  "confirmation": {"level": "ui_observed", "evidence": evidence,
                                   "message_id": last["matched_message_id"] if last else None},
                  "delivery": "not_observable"}
        if self._store.job(job_id)["type"] == "send_media":
            result["method_used"] = "file_input"  # the composer's own file input, never an OS dialog
        return result

    # ======================================================= reconciliation
    def _pending(self) -> dict:
        return {"status": "pending", "checked_at": None, "attempts": 0, "evidence": []}

    def _reconcile_due(self, now: int) -> None:
        for job_id, due in list(self._next_check.items()):
            if due <= now:
                self._reconcile(job_id, count=True)

    def _reconcile(self, job_id: str, *, count: bool) -> None:
        """Confirm an ``unknown`` send once every line is seen on the page.

        ``count``: a scheduled check, which uses one of the attempts; a check
        prompted by a new own message does not. Douyin has no source that
        proves a line was not sent, so the end of the attempts leaves the job
        ``unknown`` and ``inconclusive``.
        """
        job = self._store.job(job_id)
        if job is None or job["state"] != "unknown":
            self._next_check.pop(job_id, None)
            return
        rec = dict(job["reconciliation"] or self._pending())
        rows = self._store.sent_lines_of(job_id)
        seen = {r["line_index"] for r in rows if r["matched_message_id"] or r["confirmed"]}
        now = self._clock()
        if len(seen) >= job["lines_total"]:
            rec.update(status="confirmed", checked_at=ms_to_timestamp(now),
                       evidence=[{"kind": "ui_message_observed", "strength": "strong",
                                  "observed_at": ms_to_timestamp(r["at_ms"]),
                                  "message_id": r["matched_message_id"], "capture_id": None} for r in rows])
            total = job["lines_total"]
            self._store.transition(job_id, ("unknown",), "locally_confirmed",
                                   {"reconciliation": rec, "lines_sent": total, "finished_ms": now,
                                    "result": self._result(job_id, total, total), "error": None},
                                   detail={"reconciliation": "confirmed"})
            self._next_check.pop(job_id, None)
            self._notify()
            return
        if not count:
            return
        rec["attempts"] = rec.get("attempts", 0) + 1
        rec["checked_at"] = ms_to_timestamp(now)
        fields = {"reconciliation": rec, "lines_sent": len(seen)}
        if rec["attempts"] >= self._settings.reconcile_max_attempts:
            rec["status"] = "inconclusive"
            error = dict(job["error"] or {})
            error["next_action"] = {"code": "reconcile_job",
                                    "message": "Check the conversation; whether every line went out is unknown."}
            fields["error"] = error
            self._store.transition(job_id, ("unknown",), None, fields, step="reconciliation_inconclusive")
            self._next_check.pop(job_id, None)
            self._notify()
            return
        self._store.transition(job_id, ("unknown",), None, fields)
        self._next_check[job_id] = now + self._settings.reconcile_interval_s * 1000

    # ============================================ from the page thread (sink)
    def on_line_sent(self, line) -> None:
        """Ledger write for a line the page thread just entered. Fast; on the page thread.

        Reads the hand-over without ``_lock``: the executor holds it across
        ``submit_*``, which may wait on a lock the page thread holds here.
        """
        current = self._current  # one reference read
        job = None
        if current is not None and current[1] == line.conversation_id:
            job = self._store.job(current[0])
        if job is not None:
            norm = self._norm(job, line.line_index, line.text)
        else:
            norm = IMAGE_TEXT if line.image else alnum_only(line.text)
        self._store.add_sent_line(job_id=job["job_id"] if job else None, conversation_id=line.conversation_id,
                                  line_index=line.line_index, norm_text=norm, server_id=line.server_id)
        if job is not None:
            self._store.transition(job["job_id"], ("queued", "running"), None, {}, step="line_entered",
                                   detail={"line_index": line.line_index})

    def on_ingested(self, conversation_id: str, rows) -> None:
        """After an ingest commit: an own message may settle a job."""
        for row in rows:
            if row["direction"] != "outbound" or not row["job_id"]:
                continue
            job = self._store.job(row["job_id"])
            if job is None:
                continue
            if job["state"] == "unknown":
                self._reconcile(job["job_id"], count=False)
            elif job["state"] == "locally_confirmed":
                # The last line's id, recorded once it is seen.
                result = job["result"] or {}
                if (result.get("confirmation") or {}).get("message_id") is None:
                    result = self._result(job["job_id"], job["lines_total"], job["lines_sent"])
                    if result["confirmation"]["message_id"] is not None:
                        self._store.transition(job["job_id"], ("locally_confirmed",), None, {"result": result})
                        self._notify()
