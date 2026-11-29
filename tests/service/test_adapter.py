# encoding:utf-8

"""The adapter: port.Channel over the library's Douyin client.

Clauses proven here:
- the sink, both ways: positions read once from the service and kept as
  on_messages committed them (a raise moves nothing); roster rows to
  RosterRow; DyMsg to PageMessage, image and gap_before included;
- each of the library's line outcomes maps to the port's vocabulary by one
  table, one test per row, and anything ambiguous once a line's Enter was
  pressed is "unconfirmed", never "not_sent";
- a send handle: started and done driven by the library's handle as it
  changes; a send the page thread gives back unstarted (a logout or a
  challenge before the first key) is withdrawn and reported as "suspended",
  so the service puts the job back in the queue (douyin_send_text, Jobs);
- every line the page thread enters reaches the ledger with its index, an
  image as an image line;
- the library sends exactly the lines the service split;
- page_status is the library's status field for field; every page-state
  event reaches the page history.

The client is a stand-in that hands out the library's real SendHandle, so
the test plays the page thread through the handle's own transitions.
"""

import dataclasses
import time

import pytest

pytest.importorskip("mcp")

from douyin4u.client import SendHandle as LibraryHandle  # noqa: E402
from douyin4u.dymsg import DyImage, DyMsg  # noqa: E402
from douyin4u.outbound import (LINE_NOT_SENT, LINE_SENT, LINE_UNCONFIRMED, REASON_CANCELLED,  # noqa: E402
                               ImageLine, LineOutcome, SendResult, reply_lines)
from douyin4u.service import adapter  # noqa: E402
from douyin4u.service.adapter import DouyinChannel, LibrarySink, line_result, send_outcome  # noqa: E402
from douyin4u.service.app import Service, ToolCtx  # noqa: E402
from douyin4u.service.clock import now_ms  # noqa: E402
from douyin4u.service.jobs import normalize_text  # noqa: E402
from douyin4u.service.port import (BrowserStatus, LineResult, PageImage, PageMessage, PageStatus,  # noqa: E402
                                   RepairTimes, RosterRow, SelectorHealth, SentLine)
from douyin4u.service.tools import SendTextInput, send_text  # noqa: E402
from douyin4u.status import BrowserStatus as LibraryBrowser  # noqa: E402
from douyin4u.status import SelectorHealth as LibraryHealth  # noqa: E402
from douyin4u.status import Status  # noqa: E402

FAN = "MS4wLjABAAAA-fan-one"
CDP = "http://127.0.0.1:38917"


class FakeDouyin:
    """The surface of douyin4u.client.Douyin the adapter uses, and nothing behind it."""

    made = []

    def __init__(self, cdp_url, *, sink, first_start_ms, last_reload_ms, restart_times_ms, on_repair_times,
                 **options):
        self.cdp_url, self.sink, self.first_start_ms, self.options = cdp_url, sink, first_start_ms, options
        self.last_reload_ms, self.restart_times_ms, self.on_repair_times = (
            last_reload_ms, restart_times_ms, on_repair_times)
        self.sent_listeners, self.state_listeners, self.handles = [], [], []
        self.start_answer, self.last_error, self.cleaned = True, "", []
        self.state = "ready"
        self.roster_refreshes = []
        self.refresh_roster_answer = True
        FakeDouyin.made.append(self)

    def add_sent_listener(self, callback):
        self.sent_listeners.append(callback)

    def add_page_state_listener(self, callback):
        self.state_listeners.append(callback)

    def start(self):
        return self.start_answer

    def status(self):
        return Status(state=self.state, checked_at_ms=now_ms(), thread_running=self.start_answer)

    def refresh_roster(self, timeout_s=2.0):
        self.roster_refreshes.append(timeout_s)
        return self.refresh_roster_answer

    def submit_text(self, msg, receiver, *, before_enter=None, on_change=None):
        return self._queued(LibraryHandle(receiver, msg, on_change=on_change))

    def submit_image(self, receiver, path, *, before_enter=None, on_change=None):
        return self._queued(LibraryHandle(receiver, "", image=path, on_change=on_change))

    def _queued(self, handle):
        self.handles.append(handle)
        return handle

    def cleanup(self, wait_seconds=None):
        self.cleaned.append(wait_seconds)
        return True

    # the page thread's moves
    def enter(self, handle, line):
        for callback in self.sent_listeners:
            callback(handle.receiver, line)


class RecordingIngest:
    """The service's IngestSink, in memory."""

    def __init__(self, positions=None, fail=False, repair_times=RepairTimes()):
        self._positions = dict(positions or {})
        self.fail = fail
        self._repair_times = repair_times
        self.calls = []
        self.position_reads = 0

    def first_start_ms(self):
        return 1_700_000_000_000

    def positions(self):
        self.position_reads += 1
        return dict(self._positions)

    def repair_times(self):
        return self._repair_times

    def on_repair_times(self, times):
        self.calls.append(("repair", times))

    def on_roster(self, rows):
        self.calls.append(("roster", list(rows)))

    def on_messages(self, conversation_id, messages, position):
        self.calls.append(("messages", conversation_id, list(messages), position))
        if self.fail:
            raise RuntimeError("the index cannot be written")
        self._positions[conversation_id] = position

    def on_page_state(self, state, detail, at_ms):
        self.calls.append(("page", state, detail, at_ms))

    def on_line_sent(self, line):
        self.calls.append(("line", line))


@pytest.fixture
def started():
    """A started channel over a FakeDouyin: ``(channel, client, ingest)``."""
    ingest = RecordingIngest({FAN: 60})
    channel = DouyinChannel(CDP, client=FakeDouyin, chat_url="http://127.0.0.1:8765/chat", active_hours="09:00-23:00")
    channel.start(ingest)
    return channel, FakeDouyin.made[-1], ingest


def _until(predicate, seconds=5.0, what="the condition"):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.01)
    pytest.fail(f"timed out after {seconds}s waiting for {what}")


# ===================================================== the mapping table
# (the library's LineOutcome) -> (the port's outcome, reason). One row each.
LINE_ROWS = [
    (LineOutcome("x", LINE_SENT, "", True), "sent", None),
    (LineOutcome("x", LINE_NOT_SENT, "refused", True), "rejected", None),
    (LineOutcome("x", LINE_UNCONFIRMED, "confirm_timeout", True), "unconfirmed", None),
    (LineOutcome("x", LINE_UNCONFIRMED, "panel_unreadable", True), "unconfirmed", None),
    (LineOutcome("x", LINE_UNCONFIRMED, "unconfirmable", True), "unconfirmed", None),
    (LineOutcome("x", LINE_UNCONFIRMED, "enter_failed", True), "unconfirmed", None),
    (LineOutcome("x", LINE_UNCONFIRMED, "error_after_enter", True), "unconfirmed", None),
    # Ambiguous once Enter was pressed: fail safe, never "not_sent".
    (LineOutcome("x", LINE_NOT_SENT, "page_not_ready", True), "unconfirmed", None),
    (LineOutcome("x", LINE_NOT_SENT, "", True), "unconfirmed", None),
    (LineOutcome("x", "something new", "", True), "unconfirmed", None),
    # Before the line's Enter.
    (LineOutcome("x", LINE_NOT_SENT, "page_not_ready"), "not_sent", "suspended"),
    (LineOutcome("x", LINE_NOT_SENT, "wrong_conversation"), "not_sent", "target_mismatch"),
    (LineOutcome("x", LINE_NOT_SENT, "readback_mismatch"), "not_sent", "readback_mismatch"),
    (LineOutcome("x", LINE_NOT_SENT, "composer_click_failed"), "not_sent", "ui_step"),
    (LineOutcome("x", LINE_NOT_SENT, "composer_unfocused"), "not_sent", "ui_step"),
    (LineOutcome("x", LINE_NOT_SENT, "composer_unreadable"), "not_sent", "ui_step"),
    (LineOutcome("x", LINE_NOT_SENT, "typing_failed"), "not_sent", "ui_step"),
    (LineOutcome("x", LINE_NOT_SENT, "panel_unreadable"), "not_sent", "ui_step"),
    (LineOutcome("x", LINE_NOT_SENT, "commit_hook_failed"), "not_sent", "ui_step"),
    (LineOutcome("x", LINE_NOT_SENT, "file_dialog"), "not_sent", "ui_step"),
    (LineOutcome("x", LINE_NOT_SENT, "raised"), "not_sent", "ui_step"),
    (LineOutcome("x", LINE_NOT_SENT, "a reason nobody wrote yet"), "not_sent", "ui_step"),
    # A claim the library never makes without its Enter: still fail safe.
    (LineOutcome("x", LINE_SENT, ""), "unconfirmed", None),
    (LineOutcome("x", LINE_UNCONFIRMED, "confirm_timeout"), "unconfirmed", None),
]


@pytest.mark.parametrize("library, outcome, reason", LINE_ROWS,
                         ids=[f"{o.outcome}-{o.reason or 'none'}-{'entered' if o.entered else 'before_enter'}"
                              for o, _, _ in LINE_ROWS])
def test_each_library_line_outcome_maps_to_one_port_outcome(library, outcome, reason):
    assert line_result(3, library) == LineResult(index=3, outcome=outcome, reason=reason)


# A send that stopped before its first line: SendResult.reason -> line 0's.
SEND_ROWS = [
    ("row_not_on_screen", "target_unverifiable", None),
    ("open_failed", "target_mismatch", None),
    ("roster_unreadable", "ui_step", None),
    ("raised", "ui_step", "raised"),
    ("", "ui_step", None),
    # The page thread ended with the send still queued: nothing was typed, so
    # it goes back in the queue like a logout before the first key.
    ("not_running", "suspended", None),
]


@pytest.mark.parametrize("reason, port_reason, raised", SEND_ROWS, ids=[r or "none" for r, _, _ in SEND_ROWS])
def test_a_send_that_stopped_before_its_first_line_reports_line_zero(reason, port_reason, raised):
    out = send_outcome(SendResult((), reason), 2)
    assert out.lines == (LineResult(0, "not_sent", port_reason),) and out.lines_total == 2
    assert out.raised == raised


def test_a_send_that_lost_the_lines_it_entered_claims_none_of_them():
    """The library's own send raised outside its report: no line outcomes,
    though the page thread had reported a line entered. Line 0 is not made
    up as "not sent": the outcome lists nothing, and the service counts the
    ledger's line as unconfirmed."""
    out = send_outcome(SendResult(), 2, entered=1)
    assert out.lines == ()


@pytest.mark.parametrize("stopped, raised", [
    (LineOutcome("二", LINE_UNCONFIRMED, "error_after_enter", True), "error_after_enter"),
    (LineOutcome("二", LINE_UNCONFIRMED, "enter_failed", True), "enter_failed"),
    (LineOutcome("二", LINE_UNCONFIRMED, "confirm_timeout", True), None),
], ids=["error_after_enter", "enter_failed", "confirm_timeout"])
def test_a_send_that_raised_after_an_enter_says_so(stopped, raised):
    """The job's cause: adapter_error_after_commit when the send raised,
    confirm_timeout when the page simply showed no bubble."""
    result = SendResult((LineOutcome("一", LINE_SENT, "", True), stopped), stopped.reason)
    out = send_outcome(result, 2)
    assert [line.outcome for line in out.lines] == ["sent", "unconfirmed"] and out.raised == raised


def test_a_raise_between_lines_keeps_the_lines_already_sent():
    result = SendResult((LineOutcome("一", LINE_SENT, "", True),), "raised")
    out = send_outcome(result, 3)
    assert out.lines == (LineResult(0, "sent"),) and out.raised == "raised" and out.lines_total == 3


# ================================================================ the sink
def test_positions_are_read_once_and_kept_as_committed():
    ingest = RecordingIngest({FAN: 60})
    sink = LibrarySink(ingest)
    assert [sink.position(FAN) for _ in range(50)] == [60] * 50 and ingest.position_reads == 1
    assert sink.position("nobody") is None

    sink.on_messages(FAN, [DyMsg(id="s61", seq=61, type="text", content="在吗")], 61)
    assert sink.position(FAN) == 61

    ingest.fail = True
    with pytest.raises(RuntimeError):
        sink.on_messages(FAN, [DyMsg(id="s62", seq=62, type="text", content="人呢")], 62)
    assert sink.position(FAN) == 61  # nothing moved: the same messages come again
    assert ingest.position_reads == 1


def test_roster_rows_map_to_the_port():
    ingest = RecordingIngest()
    LibrarySink(ingest).on_roster([
        {"sec_uid": FAN, "nickname": "小明", "is_stranger": True, "last_message_at_ms": 1_700_000_000_123},
        {"sec_uid": "empty", "nickname": "", "is_stranger": False, "last_message_at_ms": None},
    ])
    assert ingest.calls == [("roster", [RosterRow(FAN, "小明", True, 1_700_000_000_123),
                                        RosterRow("empty", "", False, None)])]


def test_a_message_maps_to_the_port_image_and_gap_included():
    ingest = RecordingIngest()
    image = DyImage(skey="ab" * 32, urls={"large": "https://p3-sign.douyinpic.com/l"}, data_size=1234)
    msgs = [
        DyMsg(id="s40", seq=40, type="image", content=None, is_self=False, created_at_ms=5,
              raw_type=27, image=image, gap_before=36, seen_at_ms=50),
        DyMsg(id="s41", seq=41, type="text", content="我的", is_self=True, created_at_ms=6,
              self_only=True, raw_type=7, seen_at_ms=60),
    ]
    LibrarySink(ingest).on_messages(FAN, msgs, 41)
    (_, conversation, page_messages, position), = ingest.calls
    assert (conversation, position) == (FAN, 41)
    assert page_messages == [
        PageMessage(server_id="s40", seq=40, is_self=False, type="image", text=None, raw_type=27,
                    created_at_ms=5, image=PageImage(skey="ab" * 32, urls={"large": "https://p3-sign.douyinpic.com/l"},
                                                     data_size=1234), gap_before=36, seen_at_ms=50),
        PageMessage(server_id="s41", seq=41, is_self=True, type="text", text="我的", raw_type=7,
                    created_at_ms=6, self_only=True, seen_at_ms=60),
    ]


def test_line_result_and_send_handle_carry_stage_timings(started):
    channel, client, ingest = started
    handle = channel.submit_text(FAN, ["一", "二"])
    library = client.handles[0]

    library._claim(1000)
    assert handle.handed_at_ms == 1000
    library._finish(SendResult((
        LineOutcome("一", LINE_SENT, "", True, first_key_at_ms=1100, enter_at_ms=1300, confirmed_at_ms=1400),
        LineOutcome("二", LINE_UNCONFIRMED, "confirm_timeout", True, first_key_at_ms=1500, enter_at_ms=1700),
    )))

    assert handle.outcome.lines == (
        LineResult(0, "sent", first_key_at_ms=1100, enter_at_ms=1300, confirmed_at_ms=1400),
        LineResult(1, "unconfirmed", first_key_at_ms=1500, enter_at_ms=1700, confirmed_at_ms=None),
    )


# ========================================================= the client's life
def test_start_makes_the_client_with_the_services_first_start_and_its_own_options(started):
    channel, client, ingest = started
    assert client.cdp_url == CDP and client.first_start_ms == 1_700_000_000_000
    assert client.options == {"chat_url": "http://127.0.0.1:8765/chat", "active_hours": "09:00-23:00"}
    assert isinstance(client.sink, LibrarySink)


def test_start_seeds_the_client_with_the_repair_times_the_index_kept_and_reports_each_spend_back():
    """Final review 7, G-17: the hour's reload and the restart budget outlive the service; the adapter is the way."""
    kept = RepairTimes(last_reload_ms=1_700_000_100_000, restart_ms=(1_700_000_200_000, 1_700_000_300_000))
    ingest = RecordingIngest({FAN: 60}, repair_times=kept)
    DouyinChannel(CDP, client=FakeDouyin, chat_url="http://127.0.0.1:8765/chat").start(ingest)
    client = FakeDouyin.made[-1]

    assert client.last_reload_ms == 1_700_000_100_000
    assert tuple(client.restart_times_ms) == (1_700_000_200_000, 1_700_000_300_000)
    client.on_repair_times(1_700_000_400_000, (1_700_000_200_000,))
    assert ingest.calls == [("repair", RepairTimes(last_reload_ms=1_700_000_400_000,
                                                   restart_ms=(1_700_000_200_000,)))]


def test_every_page_state_event_reaches_the_page_history(started):
    channel, client, ingest = started
    for event in (("starting", "the chat tab was closed", 1), ("starting", "reopened", 2), ("ready", None, 3)):
        for listener in client.state_listeners:
            listener(*event)
    assert [c[1:] for c in ingest.calls if c[0] == "page"] == [
        ("starting", "the chat tab was closed", 1), ("starting", "reopened", 2), ("ready", None, 3)]


def test_page_status_is_the_librarys_status_field_for_field(started):
    channel, client, ingest = started
    assert [f.name for f in dataclasses.fields(Status)] == [f.name for f in dataclasses.fields(PageStatus)]
    assert [f.name for f in dataclasses.fields(LibraryHealth)] == [f.name for f in dataclasses.fields(SelectorHealth)]
    assert [f.name for f in dataclasses.fields(LibraryBrowser)] == [f.name for f in dataclasses.fields(BrowserStatus)]
    client.status = lambda: Status(
        state="chat_not_rendered", detail="no roster", checked_at_ms=7, thread_running=True, lost=False,
        repairing=True, reload_available=True,
        selector_health=LibraryHealth(status="stale", checked_at_ms=5, failing=("roster",)),
        browser=LibraryBrowser(version="157", process="running", pid=42, started_at_ms=3, restart_count=1,
                               reload_count=2, debug_port_answers=True))
    assert channel.page_status() == PageStatus(
        state="chat_not_rendered", detail="no roster", checked_at_ms=7, thread_running=True, lost=False,
        repairing=True, reload_available=True,
        selector_health=SelectorHealth(status="stale", checked_at_ms=5, failing=("roster",)),
        browser=BrowserStatus(version="157", process="running", pid=42, started_at_ms=3, restart_count=1,
                              reload_count=2, debug_port_answers=True))


def test_a_roster_row_carries_its_newest_message_number_to_the_service():
    """G-03: what the unread check compares with the fan's position."""
    from douyin4u.client import Douyin
    from fakes import CDP_URL as LIBRARY_CDP, RecordingSink, row

    contacts = Douyin(LIBRARY_CDP, sink=RecordingSink())._one_to_one_rows([row("fan1", last_seq=63), row("fan2")])
    ingest = RecordingIngest()

    LibrarySink(ingest).on_roster(contacts)

    (_, rows), = [c for c in ingest.calls if c[0] == "roster"]
    assert [(r.conversation_id, r.last_seq) for r in rows] == [("fan1", 63), ("fan2", None)]


def test_a_client_that_could_not_start_says_why_in_the_page_detail():
    class Refusing(FakeDouyin):
        def start(self):
            self.start_answer, self.last_error = False, "could not start Chrome: '/x' is not an executable file"
            return False

    channel = DouyinChannel(CDP, client=Refusing)
    assert channel.page_status() == PageStatus()  # before start: starting, no thread
    channel.start(RecordingIngest())
    status = channel.page_status()
    assert status.thread_running is False and "/x" in status.detail


class _Stopped(FakeDouyin):
    """A client whose page thread is not running: ``why`` is its last_error,
    and its last reading still says what the tab showed before."""

    why = ""

    def start(self):
        self.start_answer, self.last_error = False, self.why
        return False

    def status(self):
        return Status(state="ready", detail="what the tab showed before", checked_at_ms=now_ms(),
                      thread_running=False)


def _account_status_over(settings, client) -> dict:
    service = Service(settings, DouyinChannel(CDP, client=client))
    try:
        service.start()
        return service.account_status()
    finally:
        service.stop()
        service.store.close()


def test_a_refused_chrome_launch_says_why_in_the_account_status(settings):
    class Refused(_Stopped):
        why = "could not start Chrome: '/x' is not an executable file"

    status = _account_status_over(settings, Refused)

    assert status["state"] == "failed" and status["next_action"]["code"] == "check_runtime"
    assert status["page"]["detail"] == "could not start Chrome: '/x' is not an executable file"


def test_a_page_thread_stopped_with_no_reason_is_never_reported_as_its_last_reading(settings):
    status = _account_status_over(settings, _Stopped)

    assert status["state"] == "failed"
    assert "not checking" in status["page"]["detail"] and "before" not in status["page"]["detail"]


def test_stop_withdraws_what_has_not_started_and_stops_the_client_within_a_bound(started):
    channel, client, ingest = started
    waiting = channel.submit_text(FAN, ["你好"])
    running = channel.submit_text(FAN, ["在的"])
    client.handles[1]._claim()

    channel.stop()

    assert client.handles[0].result.reason == REASON_CANCELLED and waiting.done.is_set()
    assert not running.done.is_set()
    assert client.cleaned == [adapter.STOP_WAIT_SECONDS]


# ================================================================== sends
@pytest.mark.parametrize("text", [
    "你好", "  第一行  \n\n第二行\t\n", "a\r\nb", "x y\nz", "　全角空格　\n  ", "emoji😀\n\n\n😀",
], ids=["one_line", "blanks_and_padding", "crlf", "line_separator", "ideographic_space", "emoji"])
def test_the_library_sends_exactly_the_lines_the_service_split(started, text):
    channel, client, ingest = started
    lines = reply_lines(normalize_text(text, 4000))

    handle = channel.submit_text(FAN, lines)

    sent = client.handles[-1]
    assert reply_lines(sent.text) == lines and sent.receiver == FAN
    assert handle.started.is_set() is False and handle.done.is_set() is False


@pytest.mark.parametrize("lines", [["a\nb"], [" a"], [""], []], ids=["embedded_newline", "padded", "blank", "none"])
def test_lines_the_library_would_split_otherwise_are_refused(started, lines):
    channel, client, ingest = started
    with pytest.raises(ValueError):
        channel.submit_text(FAN, lines)
    assert client.handles == []


def test_a_send_is_started_and_done_as_the_page_thread_moves_it(started):
    channel, client, ingest = started
    handle = channel.submit_text(FAN, ["一", "二"])
    library = client.handles[0]

    library._claim()
    assert handle.started.is_set() and not handle.done.is_set()
    client.enter(library, "一")
    client.enter(library, "二")
    library._finish(SendResult((LineOutcome("一", LINE_SENT, "", True), LineOutcome("二", LINE_SENT, "", True))))

    assert handle.done.is_set()
    assert handle.outcome.lines == (LineResult(0, "sent"), LineResult(1, "sent"))
    assert [c[1] for c in ingest.calls if c[0] == "line"] == [SentLine(FAN, 0, "一"), SentLine(FAN, 1, "二")]


def test_an_image_line_reaches_the_ledger_as_an_image(started):
    channel, client, ingest = started
    channel.submit_image(FAN, "/data/uploads/a.png")
    library = client.handles[0]
    assert library.image == "/data/uploads/a.png"

    library._claim()
    client.enter(library, ImageLine("/data/uploads/a.png"))

    assert [c[1] for c in ingest.calls if c[0] == "line"] == [SentLine(FAN, 0, "", image=True)]


def test_lines_are_counted_per_send(started):
    channel, client, ingest = started
    channel.submit_text(FAN, ["一", "二"])
    channel.submit_text(FAN, ["三"])
    first, second = client.handles
    first._claim()
    client.enter(first, "一")
    first._finish(SendResult((LineOutcome("一", LINE_UNCONFIRMED, "confirm_timeout", True),)))
    second._claim()
    client.enter(second, "三")
    assert [c[1].line_index for c in ingest.calls if c[0] == "line"] == [0, 0]


def test_a_cancel_withdraws_a_send_that_has_not_started(started):
    channel, client, ingest = started
    handle = channel.submit_text(FAN, ["你好"])

    assert handle.cancel() is True
    assert handle.done.is_set() and not handle.started.is_set() and handle.outcome is None
    assert client.handles[0]._claim() is False  # it will never run
    started_one = channel.submit_text(FAN, ["在的"])
    client.handles[1]._claim()
    assert started_one.cancel() is False


def test_a_send_given_back_unstarted_is_withdrawn_and_reported_suspended(started):
    """A logout or a challenge before the first key: the library puts the
    send back at the front of its queue (started turns False again). The
    adapter withdraws it there and tells the service it was suspended, so the
    job goes back to queued and is handed over anew when the page is ready:
    it never runs twice."""
    channel, client, ingest = started
    handle = channel.submit_text(FAN, ["你好"])
    library = client.handles[0]
    library._claim()

    library._release()

    assert handle.done.is_set()
    assert handle.outcome.lines == (LineResult(0, "not_sent", "suspended"),)
    assert library.result.reason == REASON_CANCELLED and library._claim() is False


# ============================================== with the service's job queue
@pytest.fixture
def service(tmp_path):
    from douyin4u.service.config import Settings

    settings = Settings(token="t", data_dir=str(tmp_path / "data"), max_sends_per_hour=30, max_sends_per_day=200)
    svc = Service(settings, DouyinChannel(CDP, client=FakeDouyin))
    svc.store.on_roster([RosterRow(FAN, "Fan One")])
    svc.start()
    yield svc, FakeDouyin.made[-1]
    svc.stop()
    svc.store.close()


def _job(svc, job_id):
    return svc.store.job(job_id)


def test_a_requeue_reaches_the_job_queue_and_the_send_goes_out_once_handed_over_again(service):
    """douyin_send_text, Jobs: "a logout or a challenge found before the
    first line puts the job back in the queue, and that run does not count as
    an attempt"."""
    import asyncio

    svc, client = service
    out = asyncio.run(send_text(SendTextInput(conversation_id=FAN, request_id="req-requeue-1", text="你好",
                                              wait_ms=0), ToolCtx(svc, "default")))
    job_id = out["job"]["job_id"]
    first = _until(lambda: client.handles and client.handles[0], what="the hand-over")
    first._claim()
    _until(lambda: _job(svc, job_id)["state"] == "running", what="running")

    client.state = "challenge"
    first._release()

    job = _until(lambda: _job(svc, job_id)["state"] == "queued" and _job(svc, job_id), what="queued again")
    assert (job["attempt"], job["commit_attempted"]) == (0, 0) and job["blocked_reason"]["code"]
    assert first.result.reason == REASON_CANCELLED  # withdrawn: the library will never run it

    client.state = "ready"
    time.sleep(0.01)
    for listener in client.state_listeners:  # the page state moved: the hold ends
        listener("challenge", None, now_ms())
        listener("ready", None, now_ms())
    client.sink.on_roster([{"sec_uid": FAN, "nickname": "Fan One"}])  # the next scan's roster: hand-overs resume
    second = _until(lambda: len(client.handles) > 1 and client.handles[1], seconds=8, what="the second hand-over")
    second._claim()
    client.enter(second, "你好")
    second._finish(SendResult((LineOutcome("你好", LINE_SENT, "", True),)))

    job = _until(lambda: _job(svc, job_id)["state"] == "locally_confirmed" and _job(svc, job_id), what="confirmed")
    assert job["attempt"] == 1 and len(client.handles) == 2
    (line,) = svc.store.sent_lines_of(job_id)
    assert (line["line_index"], line["norm_text"], line["confirmed"]) == (0, "你好", 1)


def test_a_line_left_out_of_the_outcome_is_unknown_never_failed(service):
    """An outcome that leaves out a line the ledger holds: the line may be on
    the fan's screen, so the job ends unknown (adapter_error_after_commit)."""
    import asyncio

    svc, client = service
    out = asyncio.run(send_text(SendTextInput(conversation_id=FAN, request_id="req-leftout-1", text="一\n二",
                                              wait_ms=0), ToolCtx(svc, "default")))
    library = _until(lambda: client.handles and client.handles[0], what="the hand-over")
    library._claim()
    client.enter(library, "一")
    library._finish(SendResult())

    job = _until(lambda: _job(svc, out["job"]["job_id"])["state"] == "unknown" and _job(svc, out["job"]["job_id"]),
                 what="unknown")
    assert job["error"]["details"]["cause"] == "adapter_error_after_commit"


def test_lines_the_service_splits_run_through_to_the_library(service):
    import asyncio

    svc, client = service
    asyncio.run(send_text(SendTextInput(conversation_id=FAN, request_id="req-lines-001", text=" 一 \n\n二\r\n三 ",
                                        wait_ms=0), ToolCtx(svc, "default")))
    library = _until(lambda: client.handles and client.handles[0], what="the hand-over")
    assert reply_lines(library.text) == ["一", "二", "三"]


def test_refresh_roster_delegates_to_the_client_and_is_false_before_start(started):
    channel, client, _ingest = started
    assert DouyinChannel(CDP, client=FakeDouyin).refresh_roster() is False

    assert channel.refresh_roster(timeout_s=1.25) is True
    assert client.roster_refreshes == [1.25]

    client.refresh_roster_answer = False
    assert channel.refresh_roster(timeout_s=0.5) is False
    assert client.roster_refreshes == [1.25, 0.5]
