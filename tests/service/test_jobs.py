# encoding:utf-8

"""Send jobs (S19): douyin_send_text, douyin_get_job, douyin_cancel_job.

Clauses proven here (douyin-mcp.md, douyin_send_text; wechat-heron CON-SM-JOB):
- one test per row of "How a send's outcome maps to a job";
- submission checks in wechat-heron's order with Douyin's changes, the send
  cap last: idempotency by request_id, CONVERSATION_NOT_FOUND,
  TARGET_UNVERIFIABLE (row off screen), ACCOUNT_RESTRICTED (challenge),
  RETRY_NOT_ALLOWED, PRIOR_OUTCOME_UNKNOWN, the cap (unset: UNSUPPORTED; over:
  QUEUE_FULL with reason, window, limit and retry_after_ms; counts queued and
  running jobs; survives a restart); a reply line with no letter or digit is
  INVALID_ARGUMENT (no_text_to_match); job_max_queue counts queued and running
  jobs and unknown ones still being reconciled, never an inconclusive one;
- the unread check: a conversation whose roster row's newest message is past
  the fan's position is TARGET_UNVERIFIABLE (unread_messages, retryable) at
  submission and at hand-over; a queued job ends failed at hand-over
  (answered_elsewhere) once a non-api outbound message of its conversation
  was indexed after it was made; after the page leaves ready, nothing is
  handed over before the next roster read;
- startup recovery: a job running at start becomes unknown
  (executor_interrupted), and is reconciled by reading the conversation;
- cancel withdraws only a job that has not started;
- Message.origin: api (server id, else the ledger's oldest unmatched line with
  equal normalized text written within 5 s of the message, either side; an
  image's line up to 120 s before it; a text that reduces to nothing never
  matches), other_device, unknown.
"""

import asyncio
import sqlite3
import threading
import time

import pytest

pytest.importorskip("mcp")

from conftest import envelope_of, mcp_client, running  # noqa: E402
from douyin4u.service.app import Service, ToolCtx, create_app  # noqa: E402
from douyin4u.service.clock import now_ms  # noqa: E402
from douyin4u.service.config import Settings  # noqa: E402
from douyin4u.service.errors import ServiceError  # noqa: E402
from douyin4u.service.port import PageImage, PageMessage, RosterRow, SentLine  # noqa: E402
from douyin4u.service.tools import (CancelJobInput, GetJobInput, SendTextInput, cancel_job,  # noqa: E402
                                    get_job, send_text)
from fake_channel import FakeChannel, lines_outcome  # noqa: E402

FAN = "MS4wLjABAAAA-fan-one"
GONE = "MS4wLjABAAAA-fan-gone"
_counter = iter(range(10_000))


def request_id():
    return f"req-{next(_counter):06d}"


class Clock:
    """The service's clock, movable by a test (deadlines, windows)."""

    def __init__(self):
        self.offset = 0

    def __call__(self):
        return now_ms() + self.offset


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def service(settings, channel, clock):
    svc = Service(settings, channel, clock=clock)
    svc.store.on_roster([RosterRow(FAN, "Fan One"), RosterRow(GONE, "Fan Gone")])
    svc.store.on_roster([RosterRow(FAN, "Fan One")])
    svc.start()
    yield svc
    svc.stop()
    svc.store.close()


def submit(service, text="你好", **kw):
    args = dict(conversation_id=FAN, request_id=request_id(), text=text, wait_ms=0)
    args.update(kw)
    return asyncio.run(send_text(SendTextInput(**args), ToolCtx(service, "default")))


def submit_error(service, text="你好", **kw) -> ServiceError:
    with pytest.raises(ServiceError) as err:
        submit(service, text, **kw)
    return err.value


def wait_for(service, job_id, *states, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = service.store.job(job_id)
        if job["state"] in states:
            return job
        time.sleep(0.02)
    raise AssertionError(f"job stayed {service.store.job(job_id)['state']}, wanted {states}")


def play_with(channel, outcome, **kw):
    channel.on_submit = lambda handle: channel.play(handle, outcome, **kw)


def own(server_id, text, *, at=None, seq=1):
    return PageMessage(server_id=server_id, seq=seq, is_self=True, type="text", text=text,
                       created_at_ms=now_ms() if at is None else at)


# ================================================== the outcome table, row by row
def test_every_line_confirmed_is_locally_confirmed(service, channel):
    play_with(channel, lines_outcome(2, ("sent",), ("sent",)))
    job = submit(service, "第一行\n第二行")["job"]
    done = wait_for(service, job["job_id"], "locally_confirmed")
    assert channel.submitted[0].lines == ["第一行", "第二行"]
    result = done["result"]
    assert result["lines_total"] == 2 and result["lines_sent"] == 2
    assert result["delivery"] == "not_observable"
    assert result["confirmation"]["level"] == "ui_observed"
    assert [e["kind"] for e in result["confirmation"]["evidence"]] == ["ui_message_observed"] * 2
    # The bubbles had no server id yet: the last line's id is null until seen.
    assert result["confirmation"]["message_id"] is None
    service.sink.on_messages(FAN, [own("s1", "第一行", seq=1), own("s2", "第二行", seq=2)], position=2)
    rows = service.store.messages_after(0, limit=10)
    assert [r["origin"] for r in rows] == ["api", "api"]
    later = service.store.job(job["job_id"])["result"]["confirmation"]
    assert later["message_id"] == rows[1]["message_id"]


@pytest.mark.parametrize("reason, code, retryable", [
    ("target_unverifiable", "TARGET_UNVERIFIABLE", False),
    ("target_mismatch", "TARGET_VERIFICATION_FAILED", False),
    ("readback_mismatch", "CONTENT_READBACK_MISMATCH", False),
    ("ui_step", "UI_STEP_FAILED", True),
])
def test_a_step_failed_before_the_first_enter(service, channel, reason, code, retryable):
    play_with(channel, lines_outcome(1, ("not_sent", reason)))
    job = submit(service)["job"]
    done = wait_for(service, job["job_id"], "failed")
    assert done["error"]["code"] == code and done["error"]["retryable"] is retryable
    assert service.store.sent_lines_of(job["job_id"]) == []


def test_a_send_that_raised_before_any_line_is_ui_step_failed(service, channel):
    play_with(channel, lines_outcome(2, raised="composer gone"))
    job = submit(service, "a\nb")["job"]
    assert wait_for(service, job["job_id"], "failed")["error"]["code"] == "UI_STEP_FAILED"


def test_the_page_refused_the_first_line(service, channel):
    play_with(channel, lines_outcome(1, ("rejected",)))
    job = submit(service)["job"]
    done = wait_for(service, job["job_id"], "failed")
    assert done["error"]["code"] == "SEND_REJECTED_BY_CLIENT"
    assert service.store.sent_lines_of(job["job_id"]) == []  # nothing counted, nothing to match


@pytest.mark.parametrize("second", [("not_sent", "ui_step"), ("rejected",)], ids=["failed_before_enter", "refused"])
def test_a_later_line_failed_is_send_partial(service, channel, second):
    play_with(channel, lines_outcome(3, ("sent",), second))
    job = submit(service, "一\n二\n三")["job"]
    done = wait_for(service, job["job_id"], "failed")
    assert done["error"]["code"] == "SEND_PARTIAL" and done["error"]["retryable"] is False
    assert done["error"]["details"] == {"lines_sent": 1, "lines_total": 3}
    # The first line is on the fan's screen: a retry needs the risk accepted.
    refused = submit_error(service, "一\n二\n三", retry_of=job["job_id"])
    assert refused.code == "RETRY_NOT_ALLOWED" and refused.details["reason"] == "duplicate_risk_not_accepted"
    channel.on_submit = None
    retry = submit(service, "一\n二\n三", retry_of=job["job_id"], accept_duplicate_risk=True)["job"]
    assert retry["retry_of"] == job["job_id"]
    assert service.store.job(job["job_id"])["retried_by"] == retry["job_id"]


@pytest.mark.parametrize("raised, cause", [(None, "confirm_timeout"), ("tab crashed", "adapter_error_after_commit")])
def test_enter_pressed_and_no_bubble_is_unknown_then_reconciled(service, channel, raised, cause):
    play_with(channel, lines_outcome(2, ("sent",), ("unconfirmed",), raised=raised))
    job = submit(service, "早\n晚安")["job"]
    unknown = wait_for(service, job["job_id"], "unknown")
    assert unknown["error"]["code"] == "OUTCOME_UNKNOWN"
    assert unknown["error"]["details"] == {"cause": cause, "lines_sent": 1, "lines_total": 2}
    assert unknown["reconciliation"]["status"] == "pending"
    # The second line shows up on the page after all: the job is confirmed.
    service.sink.on_messages(FAN, [own("s1", "早", seq=1), own("s2", "晚安", seq=2)], position=2)
    done = wait_for(service, job["job_id"], "locally_confirmed")
    assert done["reconciliation"]["status"] == "confirmed"
    assert done["result"]["lines_sent"] == 2


def started_then(channel, service, *, entered=(), outcome=None):
    """The page thread starts the send, reports the lines in ``entered`` as
    entered (on_line_sent), then finishes with ``outcome`` -- which may break
    SendOutcome's promise and omit them, or be None."""
    def run(handle):
        handle.begin()
        for index in entered:
            service.sink.on_line_sent(SentLine(FAN, index, handle.lines[index]))
        handle.finish(outcome)

    channel.on_submit = lambda handle: threading.Thread(target=run, args=(handle,), daemon=True).start()


@pytest.mark.parametrize("entered", [(0,), ()], ids=["a_line_entered", "nothing_reported"])
def test_a_started_send_that_reports_no_outcome_is_unknown_never_failed(service, channel, entered):
    started_then(channel, service, entered=entered, outcome=None)
    job = submit(service, "在吗\n吃了吗")["job"]
    done = wait_for(service, job["job_id"], "failed", "unknown", "locally_confirmed")
    assert done["state"] == "unknown" and done["commit_attempted"] == 1
    assert done["error"]["code"] == "OUTCOME_UNKNOWN"
    assert done["error"]["details"] == {"cause": "adapter_error_after_commit", "lines_sent": 0, "lines_total": 2}
    assert done["reconciliation"]["status"] == "pending"
    assert len(service.store.sent_lines_of(job["job_id"])) == len(entered)
    # Line 0 may be on the fan's screen: neither a plain retry nor a new send of it goes through.
    channel.on_submit = None
    refused = submit_error(service, "在吗\n吃了吗", retry_of=job["job_id"])
    assert refused.code == "RETRY_NOT_ALLOWED"
    assert submit_error(service, "在吗\n吃了吗").code == "PRIOR_OUTCOME_UNKNOWN"


def test_a_raise_whose_outcome_omits_an_entered_line_is_unknown(service, channel):
    started_then(channel, service, entered=(0,), outcome=lines_outcome(2, raised="tab crashed"))
    job = submit(service, "在吗\n吃了吗")["job"]
    done = wait_for(service, job["job_id"], "failed", "unknown", "locally_confirmed")
    assert done["state"] == "unknown"
    assert done["error"]["details"] == {"cause": "adapter_error_after_commit", "lines_sent": 0, "lines_total": 2}
    (row,) = service.store.sent_lines_of(job["job_id"])
    assert row["line_index"] == 0 and row["confirmed"] == 0
    # Line 0 shows up on the page; line 1 is never seen, so the job stays unknown.
    service.sink.on_messages(FAN, [own("s1", "在吗")], position=1)
    assert service.store.job(job["job_id"])["state"] == "unknown"


def test_a_logout_before_the_first_line_queues_the_job_again(service, channel):
    play_with(channel, lines_outcome(2, ("not_sent", "suspended")),
              before_finish=lambda: channel.set(state="logged_out"))
    job = submit(service, "a\nb")["job"]
    time.sleep(0.3)
    again = wait_for(service, job["job_id"], "queued")
    assert again["blocked_reason"] == {"code": "ACCOUNT_NOT_READY", "account_state": "logged_out"}
    assert again["commit_attempted"] == 0 and again["attempt"] == 0
    assert len(channel.submitted) == 1


def test_a_challenge_between_lines_is_send_partial(service, channel):
    play_with(channel, lines_outcome(2, ("sent",), ("not_sent", "suspended")))
    job = submit(service, "a\nb")["job"]
    done = wait_for(service, job["job_id"], "failed")
    assert done["error"]["code"] == "SEND_PARTIAL"


@pytest.mark.parametrize("status, code, account_state", [
    ({"state": "loading"}, "ACCOUNT_NOT_READY", "disconnected"),
    ({"thread_running": False}, "RUNTIME_UNAVAILABLE", "failed"),
], ids=["page_not_ready", "page_thread_not_running"])
def test_a_job_waits_queued_while_the_page_is_not_ready(service, channel, status, code, account_state):
    channel.set(**status)
    job = submit(service)["job"]
    time.sleep(0.5)
    queued = service.store.job(job["job_id"])
    assert queued["state"] == "queued"
    assert queued["blocked_reason"] == {"code": code, "account_state": account_state}
    assert channel.submitted == []  # never handed to the page thread


def test_not_started_before_the_ttl_expires_and_never_goes_out(service, channel, clock):
    channel.set(state="loading")
    job = submit(service, ttl_seconds=10)["job"]
    clock.offset += 11_000
    done = wait_for(service, job["job_id"], "failed")
    assert done["error"]["code"] == "JOB_EXPIRED" and channel.submitted == []
    channel.set(state="ready")
    time.sleep(0.3)
    assert channel.submitted == []


def test_a_handed_send_the_page_never_started_is_withdrawn_at_its_deadline(service, channel, clock):
    job = submit(service, ttl_seconds=10)["job"]
    deadline = time.monotonic() + 2
    while not channel.submitted and time.monotonic() < deadline:
        time.sleep(0.02)
    clock.offset += 11_000
    done = wait_for(service, job["job_id"], "failed")
    assert done["error"]["code"] == "JOB_EXPIRED"
    assert channel.submitted[0].begin() is False  # withdrawn: the page thread can never start it


@pytest.mark.parametrize("args, field", [
    ({"conversation_id": ""}, "conversation_id"),
    ({"text": "   \n  "}, "text"),
    ({"text": "hi\x07"}, "text"),
    ({"text": ""}, "text"),
], ids=["empty_receiver", "blank_text", "control_character", "empty_text"])
def test_empty_text_or_receiver_is_rejected_at_submission(service, args, field):
    app = create_app(service, manage_lifecycle=False)  # the fixture owns the service
    arguments = {"conversation_id": FAN, "request_id": request_id(), "text": "hi", "wait_ms": 0, **args}

    async def scenario():
        async with running(app), mcp_client(app) as client:
            return envelope_of(await client.call_tool("douyin_send_text", arguments))

    env = asyncio.run(scenario())
    assert env["error"]["code"] == "INVALID_ARGUMENT" and env["error"]["details"]["field"] == field
    assert service.store.jobs_in(("queued",)) == []


@pytest.mark.parametrize("text", ["😂", "？？？", "。。。", "好的\n😂\n你吃饭了吗"],
                         ids=["emoji_only", "question_marks", "ellipsis", "a_middle_line_of_emoji"])
def test_a_line_with_no_letter_or_digit_is_refused_at_submission(service, channel, text):
    """Nothing on the page can confirm such a line, and the send would stop at
    it: the rest of the reply would never be typed (review 7, G-07)."""
    error = submit_error(service, text)
    assert error.code == "INVALID_ARGUMENT" and error.retryable is False
    assert error.details == {"field": "text", "reason": "no_text_to_match"}
    assert service.store.job_counts() == {} and channel.submitted == []


def test_a_line_with_a_letter_beside_its_emoji_is_taken(service, channel):
    assert submit(service, "好的😂\nok👍")["job"]["state"] in ("queued", "running")


def test_the_service_dying_while_typing_is_unknown_then_reconciled(settings, tmp_path):
    first_channel = FakeChannel()
    first = Service(settings, first_channel)
    first.store.on_roster([RosterRow(FAN, "Fan One")])
    first.start()
    reported = threading.Event()

    def typing(handle):
        def run():
            handle.begin()
            from douyin4u.service.port import SentLine
            first.sink.on_line_sent(SentLine(FAN, 0, "在吗"))
            reported.set()  # ... and the process dies before the outcome
        threading.Thread(target=run, daemon=True).start()

    first_channel.on_submit = typing
    job = submit(first, "在吗\n在的")["job"]
    assert reported.wait(5)
    wait_for(first, job["job_id"], "running")
    first.stop()
    first.store.close()

    second = Service(settings, FakeChannel())
    second.start()
    try:
        recovered = second.store.job(job["job_id"])
        assert recovered["state"] == "unknown"
        assert recovered["error"]["details"]["cause"] == "executor_interrupted"
        # Reading the conversation finds both lines.
        second.sink.on_messages(FAN, [own("s1", "在吗", seq=1), own("s2", "在的", seq=2)], position=2)
        assert second.store.job(job["job_id"])["state"] == "unknown"  # line 2 never reached the ledger
        assert second.store.job(job["job_id"])["reconciliation"]["status"] == "pending"
    finally:
        second.stop()
        second.store.close()


def test_recovery_confirms_once_every_line_is_seen(settings):
    channel = FakeChannel()
    svc = Service(settings, channel)
    svc.store.on_roster([RosterRow(FAN, "Fan One")])
    svc.start()
    gate = threading.Event()
    play_with(channel, lines_outcome(1, ("sent",)), before_finish=gate.wait)
    job = submit(svc, "好的")["job"]
    wait_for(svc, job["job_id"], "running")
    svc.jobs._stop.set()  # the executor dies with the process; the outcome never lands
    svc.jobs._thread.join(5)
    svc.store.close()

    again = Service(settings, FakeChannel())
    again.start()
    try:
        assert again.store.job(job["job_id"])["state"] == "unknown"
        again.sink.on_messages(FAN, [own("s1", "好的")], position=1)
        assert again.store.job(job["job_id"])["state"] == "locally_confirmed"
        assert again.store.messages_after(0, limit=5)[0]["origin"] == "api"
    finally:
        gate.set()
        again.stop()
        again.store.close()


def failing_once(monkeypatch, store, to_state):
    """``store.transition`` to ``to_state`` raises once, as a locked or full disk would."""
    real = store.transition
    failed = []

    def flaky(job_id, from_states, state, fields, **kw):
        if state == to_state and not failed:
            failed.append(job_id)
            raise sqlite3.OperationalError("disk I/O error")
        return real(job_id, from_states, state, fields, **kw)

    monkeypatch.setattr(store, "transition", flaky)
    return failed


def test_a_failed_running_write_never_hands_the_started_send_again(service, channel, monkeypatch):
    failed = failing_once(monkeypatch, service.store, "running")
    play_with(channel, lines_outcome(1, ("sent",)))
    job = submit(service, "只发一次")["job"]
    done = wait_for(service, job["job_id"], "locally_confirmed")
    assert failed == [job["job_id"]]
    assert len(channel.submitted) == 1  # typed once
    assert done["attempt"] == 1 and len(service.store.sent_lines_of(job["job_id"])) == 1


def test_a_failed_outcome_write_is_written_again_until_it_lands(service, channel, monkeypatch):
    failed = failing_once(monkeypatch, service.store, "locally_confirmed")
    play_with(channel, lines_outcome(1, ("sent",)))
    job = submit(service, "好")["job"]
    wait_for(service, job["job_id"], "locally_confirmed", timeout=3)
    assert failed == [job["job_id"]]


def test_recovery_treats_a_queued_job_with_ledger_lines_as_interrupted(settings):
    first = Service(settings, FakeChannel(state="loading"))
    first.store.on_roster([RosterRow(FAN, "Fan One")])
    first.start()
    job = submit(first, "在吗")["job"]
    # The page thread entered the line, and the running write never landed.
    first.store.add_sent_line(job_id=job["job_id"], conversation_id=FAN, line_index=0, norm_text="在吗")
    first.stop()
    first.store.close()

    channel = FakeChannel()
    second = Service(settings, channel)
    second.start()
    try:
        recovered = second.store.job(job["job_id"])
        assert recovered["state"] == "unknown" and recovered["commit_attempted"] == 1
        assert recovered["error"]["details"]["cause"] == "executor_interrupted"
        time.sleep(0.3)
        assert channel.submitted == []  # never typed again
        second.sink.on_messages(FAN, [own("s1", "在吗")], position=1)
        assert second.store.job(job["job_id"])["state"] == "locally_confirmed"
    finally:
        second.stop()
        second.store.close()


# ======================================================== submission checks
def test_the_same_request_id_returns_the_same_job(service, channel):
    rid = request_id()
    channel.set(state="loading")
    first = submit(service, request_id=rid)
    again = submit(service, request_id=rid)
    assert again["deduplicated"] is True and again["job"]["job_id"] == first["job"]["job_id"]
    assert first["deduplicated"] is False
    conflict = submit_error(service, "something else", request_id=rid)
    assert conflict.code == "IDEMPOTENCY_CONFLICT" and conflict.details == {"job_id": first["job"]["job_id"]}


def test_an_unknown_conversation_is_not_found(service):
    assert submit_error(service, conversation_id="nobody").code == "CONVERSATION_NOT_FOUND"


def test_a_row_off_screen_is_target_unverifiable(service):
    error = submit_error(service, conversation_id=GONE)
    assert error.code == "TARGET_UNVERIFIABLE" and error.details["identity_status"] == "stale"


# ============================== the unread check and answered elsewhere (G-03)
def read_to(service, position, last_seq):
    """The index has read FAN up to *position*; the roster's newest message is #*last_seq*."""
    service.sink.on_messages(FAN, [], position=position)
    service.sink.on_roster([RosterRow(FAN, "Fan One", last_seq=last_seq)])


@pytest.mark.parametrize("position, last_seq", [(61, 63), (None, 5)], ids=["burst_unread", "no_position_yet"])
def test_a_send_to_a_conversation_with_messages_past_its_position_is_refused(service, channel, position, last_seq):
    """G-03 (a): the fan's #61 was delivered; the creator answered on the
    phone (#62) and the fan wrote again (#63), a burst the service has not
    opened. The agent cannot have seen the creator's answer."""
    if position is not None:
        service.sink.on_messages(FAN, [], position=position)
    service.sink.on_roster([RosterRow(FAN, "Fan One", last_seq=last_seq)])

    error = submit_error(service)

    assert error.code == "TARGET_UNVERIFIABLE" and error.retryable is True
    assert error.details == {"conversation_id": FAN, "reason": "unread_messages"}
    assert service.store.job_counts() == {}


@pytest.mark.parametrize("last_seq", [61, None], ids=["read_up_to_date", "no_number_on_the_row"])
def test_a_send_to_a_conversation_read_up_to_date_is_taken(service, channel, last_seq):
    read_to(service, 61, last_seq)
    assert submit(service)["job"]["state"] in ("queued", "running")


def test_a_queued_job_is_failed_at_hand_over_once_messages_arrived_past_the_position(service, channel):
    channel.set(state="loading")
    read_to(service, 61, 61)
    job = submit(service)["job"]
    service.sink.on_roster([RosterRow(FAN, "Fan One", last_seq=63)])   # a burst while it waits
    channel.set(state="ready")

    failed = wait_for(service, job["job_id"], "failed")

    assert channel.submitted == [] and failed["commit_attempted"] == 0
    assert failed["error"]["code"] == "TARGET_UNVERIFIABLE" and failed["error"]["retryable"] is True
    assert failed["error"]["details"] == {"conversation_id": FAN, "reason": "unread_messages"}


@pytest.mark.parametrize("sent_at_offset", [0, None], ids=["other_device", "unknown"])
def test_a_queued_job_is_failed_at_hand_over_when_someone_else_answered_meanwhile(service, channel, sent_at_offset):
    """G-03 (b): the job waits out a challenge; the creator clears it and
    answers the fan from the phone."""
    channel.set(state="loading")
    read_to(service, 61, 61)
    job = submit(service)["job"]
    answer = PageMessage(server_id="phone-1", seq=62, is_self=True, type="text", text="我来回",
                         created_at_ms=None if sent_at_offset is None else now_ms())
    service.sink.on_messages(FAN, [answer], position=62)
    service.sink.on_roster([RosterRow(FAN, "Fan One", last_seq=62)])
    channel.set(state="ready")

    failed = wait_for(service, job["job_id"], "failed")

    assert channel.submitted == []
    assert failed["error"]["code"] == "TARGET_UNVERIFIABLE" and failed["error"]["retryable"] is False
    assert failed["error"]["details"] == {"conversation_id": FAN, "reason": "answered_elsewhere"}


def test_an_answer_of_the_services_own_or_from_before_the_job_does_not_stop_it(service, channel, clock):
    channel.set(state="loading")
    service.sink.on_messages(FAN, [own("phone-0", "早先回的", seq=61)], position=61)   # before the job
    service.sink.on_roster([RosterRow(FAN, "Fan One", last_seq=61)])
    clock.offset += 10
    job = submit(service)["job"]
    clock.offset += 10
    service.sink.on_line_sent(SentLine(FAN, 0, "之前那句"))                          # a line of the service's
    service.sink.on_messages(FAN, [own("api-1", "之前那句", seq=62)], position=62)
    service.sink.on_roster([RosterRow(FAN, "Fan One", last_seq=62)])
    assert [r["origin"] for r in service.store.messages_after(0, limit=5)] == ["other_device", "api"]
    play_with(channel, lines_outcome(1, ("sent",)))
    channel.set(state="ready")

    assert wait_for(service, job["job_id"], "locally_confirmed", "failed")["state"] == "locally_confirmed"


def test_after_the_page_is_ready_again_nothing_is_handed_over_before_a_roster_read(service, channel):
    """Main session, 2026-11-16: the hand-over check is only as good as the
    roster it reads, and one from before a challenge says nothing of what
    arrived during it. So after any transition into ready, a roster read
    comes before the next hand-over."""
    channel.set(state="loading")
    read_to(service, 61, 61)
    job = submit(service)["job"]
    service.sink.on_page_state("challenge", None, now_ms())
    service.sink.on_page_state("ready", None, now_ms())
    channel.set(state="ready")
    time.sleep(0.6)
    assert channel.submitted == [] and service.store.job(job["job_id"])["state"] == "queued"

    service.sink.on_roster([RosterRow(FAN, "Fan One", last_seq=63)])     # what arrived meanwhile

    failed = wait_for(service, job["job_id"], "failed")
    assert channel.submitted == [] and failed["error"]["details"]["reason"] == "unread_messages"


def test_a_challenge_rejects_new_sends(service, channel):
    channel.set(state="challenge")
    assert submit_error(service).code == "ACCOUNT_RESTRICTED"


def test_a_prior_unknown_send_of_the_same_text_blocks_a_new_one(service, channel):
    play_with(channel, lines_outcome(1, ("unconfirmed",)))
    job = submit(service, "同样")["job"]
    wait_for(service, job["job_id"], "unknown")
    channel.on_submit = None
    error = submit_error(service, "同样")
    assert error.code == "PRIOR_OUTCOME_UNKNOWN" and error.details == {"job_id": job["job_id"]}
    pending = submit_error(service, "同样", retry_of=job["job_id"], accept_duplicate_risk=True)
    assert pending.code == "RETRY_NOT_ALLOWED" and pending.details["reason"] == "reconciliation_pending"


def test_an_unset_cap_allows_no_send(tmp_path, channel):
    settings = Settings(token="t", data_dir=str(tmp_path / "d"), max_sends_per_hour=10)
    svc = Service(settings, channel)
    svc.store.on_roster([RosterRow(FAN, "Fan One")])
    error = submit_error(svc)
    assert error.code == "UNSUPPORTED" and error.retryable is False
    assert error.details == {"capability": "send.text", "status": "unsupported"}
    assert svc.account_status()["readiness"]["send"] == {"ready": False, "reason_code": "UNSUPPORTED"}


def capped(tmp_path, channel, hour=3, day=100):
    settings = Settings(token="t", data_dir=str(tmp_path / "capped"), max_sends_per_hour=hour,
                        max_sends_per_day=day)
    svc = Service(settings, channel)
    svc.store.on_roster([RosterRow(FAN, "Fan One")])
    svc.start()
    return svc


def test_the_cap_counts_sent_lines_and_says_when_to_retry(tmp_path, channel):
    svc = capped(tmp_path, channel)
    try:
        play_with(channel, lines_outcome(2, ("sent",), ("sent",)))
        job = submit(svc, "a\nb")["job"]
        wait_for(svc, job["job_id"], "locally_confirmed")
        error = submit_error(svc, "c\nd")
        assert error.code == "QUEUE_FULL" and error.retryable is True
        assert error.details == {"reason": "send_cap", "window": "hour", "limit": 3}
        assert 0 < error.retry_after_ms <= 3_600_000
        play_with(channel, lines_outcome(1, ("sent",)))
        assert submit(svc, "c")["job"]["state"] in ("queued", "running", "locally_confirmed")
    finally:
        svc.stop()
        svc.store.close()


def test_the_cap_counts_queued_jobs_and_survives_a_restart(tmp_path, channel):
    channel.set(state="loading")
    svc = capped(tmp_path, channel)
    submit(svc, "a\nb")
    assert submit_error(svc, "c\nd").details["reason"] == "send_cap"
    svc.stop()
    svc.store.close()
    again = capped(tmp_path, FakeChannel(state="loading"))
    try:
        assert submit_error(again, "c\nd").details["reason"] == "send_cap"
    finally:
        again.stop()
        again.store.close()


def test_the_day_window_is_checked_too(tmp_path, channel):
    svc = capped(tmp_path, channel, hour=50, day=1)
    try:
        channel.set(state="loading")
        submit(svc, "a")
        assert submit_error(svc, "b").details == {"reason": "send_cap", "window": "day", "limit": 1}
    finally:
        svc.stop()
        svc.store.close()


def queue_of(tmp_path, channel, limit, attempts):
    settings = Settings(token="t", data_dir=str(tmp_path / "queue"), max_sends_per_hour=1000,
                        max_sends_per_day=1000, job_max_queue=limit, reconcile_max_attempts=attempts)
    svc = Service(settings, channel)
    svc.store.on_roster([RosterRow(FAN, "Fan One")])
    svc.start()
    return svc


def unknown_jobs(svc, channel, *texts, reconciliation):
    """One job per text, each ending unknown (Enter pressed, no bubble seen)
    with its reconciliation reading *reconciliation*."""
    play_with(channel, lines_outcome(1, ("unconfirmed",)))
    jobs = []
    for text in texts:
        job_id = submit(svc, text)["job"]["job_id"]
        deadline = time.monotonic() + 5
        while (svc.store.job(job_id)["reconciliation"] or {}).get("status") != reconciliation:
            assert time.monotonic() < deadline, svc.store.job(job_id)
            time.sleep(0.02)
        jobs.append(svc.store.job(job_id))
    channel.on_submit = None
    return jobs


def test_an_unknown_job_whose_reconciliation_ended_does_not_fill_the_queue(tmp_path, channel):
    """Nothing takes an inconclusive job out of `unknown`: counted, enough of
    them over the service's life refuse every send with an empty queue
    (review 7, G-04)."""
    svc = queue_of(tmp_path, channel, limit=2, attempts=1)
    try:
        jobs = unknown_jobs(svc, channel, "第一句", "第二句", reconciliation="inconclusive")
        assert [j["state"] for j in jobs] == ["unknown"] * 2
        assert submit(svc, "第三句")["job"]["state"] == "queued"
    finally:
        svc.stop()
        svc.store.close()


def test_an_unknown_job_still_being_reconciled_counts_against_the_queue(tmp_path, channel):
    svc = queue_of(tmp_path, channel, limit=2, attempts=10)
    try:
        jobs = unknown_jobs(svc, channel, "第一句", "第二句", reconciliation="pending")
        assert [j["state"] for j in jobs] == ["unknown"] * 2
        error = submit_error(svc, "第三句")
        assert error.code == "QUEUE_FULL" and error.details == {"limit": 2}
    finally:
        svc.stop()
        svc.store.close()


# ====================================================== get and cancel
def call(tool, model, service, **args):
    return asyncio.run(tool(model(**args), ToolCtx(service, "default")))


def test_get_job_by_request_id_with_its_events(service, channel):
    play_with(channel, lines_outcome(1, ("sent",)))
    rid = request_id()
    job = submit(service, request_id=rid)["job"]
    wait_for(service, job["job_id"], "locally_confirmed")
    got = call(get_job, GetJobInput, service, request_id=rid)["job"]
    assert got["job_id"] == job["job_id"] and got["state"] == "locally_confirmed"
    states = [e["to_state"] for e in got["events"] if e["step"] in (None, "send_started", "local_result_observed")]
    assert states[0] == "queued" and "running" in states and states[-1] == "locally_confirmed"


def test_get_job_wants_exactly_one_id_and_a_known_one(service):
    with pytest.raises(ServiceError) as err:
        call(get_job, GetJobInput, service)
    assert err.value.code == "INVALID_ARGUMENT"
    with pytest.raises(ServiceError) as err:
        call(get_job, GetJobInput, service, job_id="job_nope")
    assert err.value.code == "JOB_NOT_FOUND" and err.value.details == {"job_id": "job_nope"}


def test_get_job_wait_ms_returns_when_the_job_rests(service, channel):
    gate = threading.Event()
    play_with(channel, lines_outcome(1, ("sent",)), before_finish=gate.wait)
    job = submit(service)["job"]
    threading.Timer(0.3, gate.set).start()
    started = time.monotonic()
    got = call(get_job, GetJobInput, service, job_id=job["job_id"], wait_ms=5000)["job"]
    assert got["state"] == "locally_confirmed" and time.monotonic() - started < 3


def test_cancel_a_queued_job(service, channel):
    channel.set(state="loading")
    job = submit(service)["job"]
    done = call(cancel_job, CancelJobInput, service, job_id=job["job_id"], reason="changed my mind")["job"]
    assert done["state"] == "cancelled"
    assert call(cancel_job, CancelJobInput, service, job_id=job["job_id"])["job"]["state"] == "cancelled"
    channel.set(state="ready")
    time.sleep(0.3)
    assert channel.submitted == []


def test_cancel_withdraws_a_send_handed_over_but_not_started(service, channel):
    job = submit(service)["job"]
    deadline = time.monotonic() + 2
    while not channel.submitted and time.monotonic() < deadline:
        time.sleep(0.02)
    done = call(cancel_job, CancelJobInput, service, job_id=job["job_id"])["job"]
    assert done["state"] == "cancelled"
    assert channel.submitted[0].begin() is False


def test_a_started_send_cannot_be_cancelled(service, channel):
    gate = threading.Event()
    play_with(channel, lines_outcome(1, ("sent",)), before_finish=gate.wait)
    job = submit(service)["job"]
    wait_for(service, job["job_id"], "running")
    with pytest.raises(ServiceError) as err:
        call(cancel_job, CancelJobInput, service, job_id=job["job_id"])
    assert err.value.code == "JOB_NOT_CANCELLABLE" and err.value.details == {"state": "running"}
    gate.set()
    wait_for(service, job["job_id"], "locally_confirmed")


# ================================================================= origin
def test_origin_api_by_server_id_when_the_send_saw_it(service, channel):
    play_with(channel, lines_outcome(1, ("sent", None, "srv-9")))
    job = submit(service, "收到")["job"]
    wait_for(service, job["job_id"], "locally_confirmed")
    # Different text on the page (an emoji rendered away): the id still ties it.
    service.sink.on_messages(FAN, [own("srv-9", "收到!!")], position=1)
    assert service.store.messages_after(0, limit=5)[0]["origin"] == "api"


def test_an_image_line_reported_with_no_job_handed_over_is_an_image_ledger_line(service):
    """The page thread reports an image it put on the page as an image, not
    as text: even with no job of the service's to name it (one it gave up as
    interrupted, then the page thread went on), the account's own image that
    comes back is the API's, and a text line reading "image" is not."""
    service.sink.on_line_sent(SentLine(FAN, 0, "", image=True))
    service.sink.on_line_sent(SentLine(FAN, 0, "image"))
    picture = PageMessage(server_id="img-own", seq=1, is_self=True, type="image", raw_type=27,
                          image=PageImage(skey="00" * 32, urls={}), created_at_ms=now_ms())
    service.sink.on_messages(FAN, [picture, own("txt-own", "image", seq=2)], position=2)
    assert [m["origin"] for m in service.store.messages_after(0, limit=5)] == ["api", "api"]
    lines = sorted(r["norm_text"] for r in service.store._rows("SELECT norm_text FROM sent_lines"))
    assert lines == ["[image]", "image"]


def test_origin_other_device_when_no_line_matches(service):
    service.sink.on_messages(FAN, [own("p1", "我在手机上回的")], position=1)
    assert service.store.messages_after(0, limit=5)[0]["origin"] == "other_device"


def test_origin_unknown_for_an_own_message_from_before_this_start(service):
    service.sink.on_messages(FAN, [own("old", "很早以前", at=service.started_ms - 60_000)], position=1)
    assert service.store.messages_after(0, limit=5)[0]["origin"] == "unknown"


def test_one_ledger_line_claims_one_message(service, channel):
    play_with(channel, lines_outcome(1, ("sent",)))
    job = submit(service, "好")["job"]
    wait_for(service, job["job_id"], "locally_confirmed")
    service.sink.on_messages(FAN, [own("a", "好", seq=1), own("b", "好", seq=2)], position=2)
    assert [m["origin"] for m in service.store.messages_after(0, limit=5)] == ["api", "other_device"]


def test_an_old_unmatched_line_never_claims_a_later_message_with_the_same_words(service, channel, clock):
    # Enter was pressed and the line never showed: it stays on the ledger, unmatched.
    play_with(channel, lines_outcome(1, ("unconfirmed",)))
    job = submit(service, "好的")["job"]
    wait_for(service, job["job_id"], "unknown")
    clock.offset += 6 * 3_600_000  # six hours later the creator types the same words on the phone
    service.sink.on_messages(FAN, [own("phone-1", "好的", at=clock())], position=1)
    row = service.store.messages_after(0, limit=5)[0]
    assert row["origin"] == "other_device" and row["job_id"] is None  # the agent stands down
    assert service.store.job(job["job_id"])["state"] == "unknown"


def test_lines_that_reduce_to_nothing_never_match_by_text(service):
    # Never a job's line (refused at submission); a line the page side reports with no job.
    service.sink.on_line_sent(SentLine(FAN, 0, "😊"))
    service.sink.on_messages(FAN, [own("phone-2", "👍👍")], position=1)  # another message entirely
    row = service.store.messages_after(0, limit=5)[0]
    assert row["origin"] == "other_device" and row["job_id"] is None


def test_a_retrys_message_is_its_own_not_the_old_jobs(service, channel, clock):
    play_with(channel, lines_outcome(1, ("unconfirmed",)))
    old = submit(service, "收到")["job"]
    wait_for(service, old["job_id"], "unknown")
    for _ in range(service.settings.reconcile_max_attempts):
        service.jobs._reconcile(old["job_id"], count=True)
    assert service.store.job(old["job_id"])["reconciliation"]["status"] == "inconclusive"
    clock.offset += 60_000
    play_with(channel, lines_outcome(1, ("sent",)))
    new = submit(service, "收到", retry_of=old["job_id"], accept_duplicate_risk=True)["job"]
    wait_for(service, new["job_id"], "locally_confirmed")
    service.sink.on_messages(FAN, [own("srv-new", "收到", at=clock())], position=1)
    row = service.store.messages_after(0, limit=5)[0]
    assert row["origin"] == "api" and row["job_id"] == new["job_id"]
    assert service.store.job(old["job_id"])["state"] == "unknown"
    assert service.store.job(new["job_id"])["result"]["confirmation"]["message_id"] == row["message_id"]


def test_send_text_over_mcp(service, channel):
    play_with(channel, lines_outcome(1, ("sent",)))
    app = create_app(service, manage_lifecycle=False)  # the fixture owns the service

    async def scenario():
        async with running(app), mcp_client(app) as client:
            return envelope_of(await client.call_tool("douyin_send_text", {
                "conversation_id": FAN, "request_id": request_id(), "text": "hello", "wait_ms": 5000}))

    env = asyncio.run(scenario())
    assert env["ok"] is True and env["data"]["deduplicated"] is False
    assert env["data"]["job"]["state"] == "locally_confirmed"
    assert env["data"]["job"]["type"] == "send_text" and env["data"]["job"]["account_id"] == "default"


# ============================================== the executor never wedges
def test_a_send_handed_back_unstarted_is_not_handed_again_in_a_hot_loop(service, channel):
    channel.on_submit = lambda handle: handle.finish(None)  # the page side gives it straight back
    job = submit(service)["job"]
    time.sleep(1.0)
    assert service.store.job(job["job_id"])["state"] == "queued"
    assert len(channel.submitted) <= 4  # backs off like an idle tick, not 10 hand-offs a second


def test_a_suspended_send_is_not_handed_again_while_the_snapshot_still_says_ready(service, channel):
    # The page thread saw the login dialog; page_status() has not caught up yet.
    play_with(channel, lines_outcome(1, ("not_sent", "suspended")))
    job = submit(service, "a")["job"]
    time.sleep(1.0)
    assert service.store.job(job["job_id"])["state"] in ("queued", "running")
    assert len(channel.submitted) == 1
    assert len(service.store.job_events(job["job_id"])) <= 5


def test_the_hold_after_a_suspended_send_ends_when_the_page_state_moves(service, channel):
    outcomes = iter([lines_outcome(1, ("not_sent", "suspended")), lines_outcome(1, ("sent",))])
    channel.on_submit = lambda handle: channel.play(handle, next(outcomes))
    job = submit(service, "a")["job"]
    deadline = time.monotonic() + 2
    while not any(e["detail"].get("reason") == "suspended" for e in service.store.job_events(job["job_id"])):
        assert time.monotonic() < deadline
        time.sleep(0.02)
    channel.set(state="logged_out")  # the snapshot catches up ...
    time.sleep(0.4)
    channel.set(state="ready")  # ... and the person logs in again
    started = time.monotonic()
    wait_for(service, job["job_id"], "locally_confirmed")
    assert time.monotonic() - started < 2.0  # well inside the 5 s hold
    assert len(channel.submitted) == 2


def test_the_hold_after_a_suspended_send_is_bounded(service, channel, monkeypatch):
    from douyin4u.service import jobs as jobs_module

    monkeypatch.setattr(jobs_module, "SUSPEND_PAUSE_MS", 400)
    play_with(channel, lines_outcome(1, ("not_sent", "suspended")))
    submit(service, "a")
    time.sleep(1.2)
    assert 2 <= len(channel.submitted) <= 4  # handed again after the hold, not in a hot loop


def test_a_submit_that_raises_is_not_tried_again_in_a_hot_loop(service, channel):
    def refuse(handle):
        raise RuntimeError("the page side is not taking sends")

    channel.on_submit = refuse
    job = submit(service, "a")["job"]
    time.sleep(1.0)
    assert service.store.job(job["job_id"])["state"] == "queued"
    assert len(channel.submitted) <= 2


def test_a_page_thread_that_dies_mid_send_does_not_wedge_the_executor(service, channel, monkeypatch):
    from douyin4u.service import jobs as jobs_module

    monkeypatch.setattr(jobs_module, "PAGE_GONE_GRACE_MS", 300)
    started = threading.Event()

    def die_while_typing(handle):
        handle.begin()
        started.set()
        channel.set(thread_running=False)  # ... and the handle is never finished

    channel.on_submit = die_while_typing
    job = submit(service, "在吗")["job"]
    assert started.wait(5)
    lost = wait_for(service, job["job_id"], "unknown")
    assert lost["error"]["details"]["cause"] == "executor_interrupted"
    # The page side comes back: the next job runs.
    channel.set(thread_running=True)
    play_with(channel, lines_outcome(1, ("sent",)))
    later = submit(service, "还在吗")["job"]
    wait_for(service, later["job_id"], "locally_confirmed")


def test_a_dead_page_thread_is_seen_while_the_index_is_not_writable(service, channel, monkeypatch):
    from douyin4u.service import jobs as jobs_module

    monkeypatch.setattr(jobs_module, "PAGE_GONE_GRACE_MS", 300)
    started = threading.Event()

    def die_while_typing(handle):
        handle.begin()
        started.set()
        service.monitor.index_writable = False  # on_line_sent raised on the page thread ...
        channel.set(thread_running=False)  # ... which died with the handle unfinished

    channel.on_submit = die_while_typing
    job = submit(service, "在吗")["job"]
    assert started.wait(5)
    lost = wait_for(service, job["job_id"], "unknown", timeout=3)
    assert lost["error"]["details"]["cause"] == "executor_interrupted"
    assert service.evaluate()[1].reason_code == "INDEX_NOT_WRITABLE"


# ================================================================ small rules
def test_a_job_confirmed_by_reconciliation_carries_no_error(service, channel):
    play_with(channel, lines_outcome(1, ("unconfirmed",)))
    job = submit(service, "早")["job"]
    wait_for(service, job["job_id"], "unknown")
    service.sink.on_messages(FAN, [own("s1", "早")], position=1)
    done = wait_for(service, job["job_id"], "locally_confirmed")
    assert done["error"] is None  # the contract sets error for failed and unknown only


def test_jobs_created_in_the_same_millisecond_run_in_submission_order(tmp_path):
    settings = Settings(token="t", data_dir=str(tmp_path / "same-ms"), max_sends_per_hour=100,
                        max_sends_per_day=100)
    svc = Service(settings, FakeChannel(state="loading"), clock=lambda: 1_800_000_000_000)
    svc.store.on_roster([RosterRow(FAN, "Fan One")])
    try:
        made = [submit(svc, f"第{i}条")["job"]["job_id"] for i in range(20)]
        assert [j["job_id"] for j in svc.store.jobs_in(("queued",))] == made
    finally:
        svc.store.close()


# ========================================================== the hand-over
def test_a_line_entered_after_the_executor_stopped_is_still_its_jobs(settings):
    channel = FakeChannel()
    svc = Service(settings, channel)
    svc.store.on_roster([RosterRow(FAN, "Fan One")])
    svc.start()
    channel.on_submit = lambda handle: handle.begin()  # typing, and still typing at SIGTERM
    job = submit(svc, "一\n二")["job"]
    wait_for(svc, job["job_id"], "running")
    svc.sink.on_line_sent(SentLine(FAN, 0, "一"))
    svc.jobs.stop()  # the executor stops; the page thread finishes the send
    svc.sink.on_line_sent(SentLine(FAN, 1, "二"))
    assert [r["line_index"] for r in svc.store.sent_lines_of(job["job_id"])] == [0, 1]
    svc.store.close()
    again = Service(settings, FakeChannel())
    again.start()
    try:
        again.sink.on_messages(FAN, [own("s1", "一", seq=1), own("s2", "二", seq=2)], position=2)
        assert again.store.job(job["job_id"])["state"] == "locally_confirmed"
    finally:
        again.stop()
        again.store.close()


def test_the_sink_never_waits_on_the_hand_over(service, channel):
    page_lock, entered = threading.Lock(), threading.Event()
    real_submit = channel.submit_text

    def submit_text(conversation_id, lines):
        entered.set()
        with page_lock:  # the page side's own lock, which its submit takes
            return real_submit(conversation_id, lines)

    channel.submit_text = submit_text
    page_lock.acquire()  # held by the page thread ...
    try:
        submit(service, "a")
        assert entered.wait(2)
        reported = threading.Event()
        threading.Thread(target=lambda: (service.sink.on_line_sent(SentLine(FAN, 0, "x")), reported.set()),
                         daemon=True).start()
        assert reported.wait(1.0)  # ... while it reports a line: no deadlock
    finally:
        page_lock.release()


class _StartsInTheGap(threading.Event):
    """``started.wait`` times out just as the page thread starts and ends the send."""

    def __init__(self, handle, outcome):
        super().__init__()
        self._handle, self._outcome, self._raced = handle, outcome, False

    def wait(self, timeout=None):
        if self._raced:
            return super().wait(timeout)
        self._raced = True
        self._handle.outcome = self._outcome
        self.set()
        self._handle.done.set()
        return False


def test_a_send_that_starts_and_ends_between_two_polls_keeps_its_outcome(service, channel):
    def racy(handle):
        handle._state = "started"
        handle.started = _StartsInTheGap(handle, lines_outcome(1, ("not_sent", "target_mismatch")))

    channel.on_submit = racy
    job = submit(service, "a")["job"]
    done = wait_for(service, job["job_id"], "failed", timeout=3)
    assert done["error"]["code"] == "TARGET_VERIFICATION_FAILED"
    assert len(channel.submitted) == 1  # max_attempts 1: never handed again


# ======================================================== stage timings (11a)
def test_job_timings_track_two_line_stages_in_order_across_states(service, channel, clock):
    """douyin_send_text (11a): queued_at -> handed_at -> started_at -> per-line stages -> ended_at,
    null until reached, returned by douyin_get_job in every state."""
    from douyin4u.service.port import LineResult

    gate = threading.Event()
    started = threading.Event()

    def run(handle):
        def worker():
            clock.offset += 100
            handle.begin(clock())
            started.set()
            gate.wait(5)
            t = clock()
            line0 = LineResult(0, "sent", first_key_at_ms=t + 10, enter_at_ms=t + 20, confirmed_at_ms=t + 30)
            line1 = LineResult(1, "sent", first_key_at_ms=t + 40, enter_at_ms=t + 50, confirmed_at_ms=t + 60)
            clock.offset += 100
            for lr in (line0, line1):
                service.sink.on_line_sent(SentLine(handle.conversation_id, lr.index, handle.lines[lr.index]))
            handle.finish(lines_outcome(2, line0, line1))
        threading.Thread(target=worker, daemon=True).start()

    channel.set(state="loading")
    submitted = submit(service, "第一行\n第二行")["job"]
    assert submitted["state"] == "queued"
    qt = submitted["timings"]
    assert isinstance(qt["queued_at"], int)
    assert qt["handed_at"] is None and qt["started_at"] is None and qt["ended_at"] is None
    assert qt["lines"] == [
        {"first_key_at": None, "enter_at": None, "confirmed_at": None},
        {"first_key_at": None, "enter_at": None, "confirmed_at": None},
    ]

    channel.on_submit = run
    channel.set(state="ready")
    assert started.wait(5)
    wait_for(service, submitted["job_id"], "running")
    rt = call(get_job, GetJobInput, service, job_id=submitted["job_id"])["job"]["timings"]
    assert rt["queued_at"] == qt["queued_at"]
    assert rt["queued_at"] <= rt["handed_at"] <= rt["started_at"]
    assert rt["ended_at"] is None

    gate.set()
    wait_for(service, submitted["job_id"], "locally_confirmed")
    dt = call(get_job, GetJobInput, service, job_id=submitted["job_id"])["job"]["timings"]
    assert (dt["queued_at"], dt["handed_at"], dt["started_at"]) == (qt["queued_at"], rt["handed_at"], rt["started_at"])
    l0, l1 = dt["lines"]
    assert (dt["queued_at"] <= dt["handed_at"] <= dt["started_at"]
            <= l0["first_key_at"] <= l0["enter_at"] <= l0["confirmed_at"]
            <= l1["first_key_at"] <= l1["enter_at"] <= l1["confirmed_at"]
            <= dt["ended_at"])


def test_job_timings_are_write_once_across_suspend_requeue_and_reconciliation(service, channel, clock):
    """handed_at and started_at survive a suspended requeue unchanged; ended_at written on unknown
    is not overwritten when reconciliation later confirms the job."""
    from douyin4u.service.port import LineResult

    attempts = []

    def run(handle):
        def worker():
            attempts.append(handle)
            clock.offset += 100
            handle.begin(clock())
            if len(attempts) == 1:
                channel.set(state="logged_out")
                handle.finish(lines_outcome(1, ("not_sent", "suspended")))
            else:
                t = clock() + 50
                clock.offset += 100
                service.sink.on_line_sent(SentLine(handle.conversation_id, 0, handle.lines[0]))
                handle.finish(lines_outcome(1, LineResult(0, "unconfirmed", first_key_at_ms=t, enter_at_ms=t + 10)))
        threading.Thread(target=worker, daemon=True).start()

    channel.on_submit = run
    job_id = submit(service, "重排测试")["job"]["job_id"]
    # Wait until requeued after first attempt suspended.
    deadline = time.monotonic() + 5
    while True:
        current = service.store.job(job_id)
        if len(attempts) == 1 and current["state"] == "queued" and (current["timings"] or {}).get("started_at"):
            break
        assert time.monotonic() < deadline, current
        time.sleep(0.02)
    first_timings = current["timings"]
    assert first_timings["handed_at"] is not None and first_timings["started_at"] is not None
    assert first_timings["ended_at"] is None  # returning to queued is not coming to rest

    # Resume -> second attempt runs and ends unknown (unconfirmed line).
    clock.offset += 6000
    channel.set(state="ready")
    service.sink.on_page_state("logged_out", None, clock())
    service.sink.on_page_state("ready", None, clock())
    service.sink.on_roster([RosterRow(FAN, "Fan One")])

    unknown = wait_for(service, job_id, "unknown")
    ut = unknown["timings"]
    assert (ut["handed_at"], ut["started_at"]) == (first_timings["handed_at"], first_timings["started_at"])
    assert ut["lines"][0]["first_key_at"] is not None and ut["lines"][0]["enter_at"] is not None
    assert ut["lines"][0]["confirmed_at"] is None
    assert ut["ended_at"] is not None

    # Reconciliation confirms the job later: ended_at stays what it was when entering unknown.
    clock.offset += 1000
    service.sink.on_messages(FAN, [own("s1", "重排测试", at=clock())], position=1)
    confirmed = wait_for(service, job_id, "locally_confirmed")
    assert confirmed["timings"] == ut


def test_cancelled_and_legacy_null_timings_jobs(service, channel):
    channel.set(state="loading")
    job = submit(service, "一\n二")["job"]
    cancelled = call(cancel_job, CancelJobInput, service, job_id=job["job_id"])["job"]
    ct = cancelled["timings"]
    assert ct["queued_at"] is not None and ct["ended_at"] is not None and ct["queued_at"] <= ct["ended_at"]
    assert ct["handed_at"] is None and ct["started_at"] is None
    assert ct["lines"] == [
        {"first_key_at": None, "enter_at": None, "confirmed_at": None},
        {"first_key_at": None, "enter_at": None, "confirmed_at": None},
    ]

    # Simulate a historical job row from an index written before jobs.timings existed.
    with service.store._write() as db:
        db.execute("UPDATE jobs SET timings = NULL WHERE job_id = ?", (job["job_id"],))
    legacy = call(get_job, GetJobInput, service, job_id=job["job_id"])["job"]
    assert legacy["timings"] == {
        "queued_at": None,
        "handed_at": None,
        "started_at": None,
        "lines": [
            {"first_key_at": None, "enter_at": None, "confirmed_at": None},
            {"first_key_at": None, "enter_at": None, "confirmed_at": None},
        ],
        "ended_at": None,
    }


# ========================================== dedicated roster refresh (11c)
def test_handover_refreshes_roster_and_catches_unread_and_answered_elsewhere(service, channel):
    """D4U-11c: before handing a queued job to the page thread, the executor
    requests a dedicated roster read so unread_messages and answered_elsewhere
    always run on fresh page state without waiting for the next scan tick."""
    read_to(service, 61, 61)

    def push_burst(_timeout_s):
        service.sink.on_roster([RosterRow(FAN, "Fan One", last_seq=63)])
        return True

    channel.on_refresh_roster = push_burst
    job1 = submit(service, "先别发")["job"]
    failed1 = wait_for(service, job1["job_id"], "failed")
    assert channel.submitted == []
    assert failed1["error"]["details"] == {"conversation_id": FAN, "reason": "unread_messages"}

    # Bring index up to date, then have the dedicated read deliver a phone reply.
    read_to(service, 63, 63)

    def push_phone_answer(_timeout_s):
        service.sink.on_roster([RosterRow(FAN, "Fan One", last_seq=64)])
        service.sink.on_messages(FAN, [own("phone-64", "我来回", seq=64)], position=64)
        return True

    channel.on_refresh_roster = push_phone_answer
    job2 = submit(service, "也别发")["job"]
    failed2 = wait_for(service, job2["job_id"], "failed")
    assert channel.submitted == []
    assert failed2["error"]["details"] == {"conversation_id": FAN, "reason": "answered_elsewhere"}


def test_refresh_roster_runs_outside_lock_so_cancel_and_sink_never_deadlock(service, channel):
    """refresh_roster() must never hold Jobs._lock: cancel() and sink callbacks
    must proceed freely while the executor waits for the page thread's read."""
    entered = threading.Event()
    release = threading.Event()

    def slow_refresh(_timeout_s):
        entered.set()
        release.wait(5.0)
        return True

    channel.on_refresh_roster = slow_refresh
    job = submit(service, "取消我")["job"]
    assert entered.wait(2.0)

    cancelled = call(cancel_job, CancelJobInput, service, job_id=job["job_id"], reason="stop")["job"]
    assert cancelled["state"] == "cancelled"
    release.set()
    time.sleep(0.1)
    assert channel.submitted == []


def test_failed_refresh_roster_keeps_job_queued_without_a_hot_loop(service, channel):
    channel.on_refresh_roster = lambda _timeout_s: False
    job = submit(service, "等读取")["job"]
    time.sleep(0.5)
    assert service.store.job(job["job_id"])["state"] == "queued"
    assert channel.submitted == []
    assert 1 <= channel.roster_refreshes <= 6

    play_with(channel, lines_outcome(1, ("sent",)))
    channel.on_refresh_roster = lambda _timeout_s: True
    service.sink.on_roster([RosterRow(FAN, "Fan One")])  # wakes executor immediately
    wait_for(service, job["job_id"], "locally_confirmed")
