# encoding:utf-8

"""submit_image: an image send handed to the page thread, and its handle.

The same handle as ``submit_text`` (test_submit_text.py): an answer at once,
``started`` and ``done`` while it runs, ``cancel()`` before it starts. The walk
itself is test_send_image.py's, on the fake page.
"""

from douyin4u.client import SendHandle
from douyin4u.outbound import STATUS_EMPTY, STATUS_NOT_RUNNING, STATUS_OK
from fakes import reported


def test_an_image_is_queued_and_the_page_thread_sends_it_as_an_image_not_as_text(client):
    client._running = True
    calls = []
    client._send_now = lambda *a, **kw: calls.append(("text", a)) or reported("x", 1)

    def send_image_now(sec_uid, path, before_enter=None):
        calls.append(("image", sec_uid, path, before_enter))
        return reported(path, 1)
    client._send_image_now = send_image_now
    hook = lambda sec_uid, index, line: None

    handle = client.submit_image("fan1", "/data/pic.jpg", before_enter=hook)

    assert isinstance(handle, SendHandle)
    assert (handle.started, handle.done, handle.total) == (False, False, 1)
    client._run_sends()
    assert calls == [("image", "fan1", "/data/pic.jpg", hook)]
    assert handle.done and handle.wait(0).status == STATUS_OK


def test_an_image_send_can_be_withdrawn_before_it_starts(client):
    client._running = True
    handle = client.submit_image("fan1", "/data/pic.jpg")

    assert handle.cancel() is True
    client._run_sends()

    assert handle.done and client._commands.empty()


def test_an_empty_receiver_or_path_or_a_stopped_client_answers_a_handle_that_is_already_done(client):
    assert client.submit_image("", "/data/pic.jpg").result.status == STATUS_EMPTY
    assert client.submit_image("fan1", "  ").result.status == STATUS_EMPTY
    assert client.submit_image("fan1", "/data/pic.jpg").result.status == STATUS_NOT_RUNNING  # not running
    assert client._commands.empty()
