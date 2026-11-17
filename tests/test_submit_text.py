# encoding:utf-8

"""submit_text: a send handed to the page thread, and a handle to follow it.

The handle is what a job queue needs to own a send without a thread blocked on
each one: an answer at once, ``started`` and ``done`` while it runs, and
``cancel()`` before it starts. (What a send's outcome is for each way the page
thread can end it is test_client_outbound's queued-sends section.)
"""

from douyin4u.client import SendHandle
from douyin4u.outbound import LINE_SENT, REASON_CANCELLED, REASON_EMPTY, REASON_NOT_RUNNING, SendResult
from fakes import outcomes, reported


def test_submit_answers_at_once_with_a_handle_the_page_thread_completes(client):
    client._running = True
    client._send_now = lambda sec_uid, text, before_enter=None: reported(text, 2)

    handle = client.submit_text("一\n二", "fan1")

    assert isinstance(handle, SendHandle)
    assert (handle.started, handle.done, handle.result) == (False, False, None)
    client._run_sends()
    assert (handle.started, handle.done) == (True, True)
    assert outcomes(handle.result) == [LINE_SENT, LINE_SENT]


def test_a_handle_reads_started_and_not_done_while_its_send_runs(client):
    client._running = True
    seen = []
    handles = []

    def send_now(sec_uid, text, before_enter=None):
        seen.append((handles[0].started, handles[0].done))
        return reported(text, 1)
    client._send_now = send_now
    handles.append(client.submit_text("你好", "fan1"))

    client._run_sends()

    assert seen == [(True, False)]


def test_a_send_cancelled_before_it_starts_never_runs(client):
    client._running = True
    ran = []
    client._send_now = lambda sec_uid, text, before_enter=None: ran.append(text) or reported(text, 1)
    handle = client.submit_text("你好", "fan1")

    assert handle.cancel() is True
    client._run_sends()

    assert ran == []
    assert handle.done and handle.result == SendResult(reason=REASON_CANCELLED)


def test_a_send_that_has_started_cannot_be_cancelled_and_runs_to_its_end(client):
    """Half a reply would stay on the fan's screen and the rest in the composer."""
    client._running = True
    cancelled = []
    handles = []

    def send_now(sec_uid, text, before_enter=None):
        cancelled.append(handles[0].cancel())
        return reported(text, 1)
    client._send_now = send_now
    handles.append(client.submit_text("你好", "fan1"))

    client._run_sends()

    assert cancelled == [False]
    assert outcomes(handles[0].result) == [LINE_SENT]


def test_an_empty_send_or_a_stopped_client_answers_a_handle_that_is_already_done(client):
    empty = client.submit_text("  ", "fan1")
    stopped = client.submit_text("你好", "fan1")  # the fixture's client is not running

    assert empty.done and empty.result.reason == REASON_EMPTY
    assert stopped.done and stopped.result.reason == REASON_NOT_RUNNING
    assert client._commands.empty()
