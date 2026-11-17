# encoding:utf-8

"""The image send (S23), on the fake chat page in Chromium.

The walk measured live on 2026-11-16 and written into the contract's
``douyin_send_media``: the file is set on the composer's image input, a dialog
opens titled 「发送给<nick>」, 「发送（1）」 is clicked, a 发送中 bubble with no ids
appears and then gets its ids. These run that walk through the whole send
(``Douyin._send_image_now``) against the page the scripts were written for, and
skip unless ``DOUYIN4U_TEST_CHROME`` names a browser binary. The handle side
(``submit_image``, dispatch on the page thread) needs none: test_submit_image.py.
"""

import json

import pytest

from douyin4u import STATUS_FAILED, STATUS_OK, STATUS_UNCONFIRMED, Douyin, ImageLine
from douyin4u import outbound
from fakes import CDP_URL
from douyin4u.outbound import (
    LINE_NOT_SENT,
    LINE_SENT,
    LINE_UNCONFIRMED,
    REASON_COMMIT_HOOK_FAILED,
    REASON_CONFIRM_TIMEOUT,
    REASON_FILE_DIALOG,
    REASON_PAGE_NOT_READY,
    REASON_REFUSED,
    REASON_WRONG_CONVERSATION,
)

FAN, FAN2 = "MS4wfan1", "MS4wfan2"
SCENARIO = {
    "conversations": [
        {"secUid": FAN, "nickname": "小明", "shortId": "7001", "firstSeq": 59,
         "messages": [{"text": "在吗", "createdAt": 1_789_000_000_000}]},
        {"secUid": FAN2, "nickname": "小红", "shortId": "7002",
         "messages": [{"text": "hi", "createdAt": 1_789_000_005_000}]},
    ],
    "active": FAN,
}


def _state(page):
    return json.loads(page.evaluate("() => window.__fake.state()"))


def _messages(page, sec_uid=FAN):
    return next(c for c in _state(page)["conversations"] if c["secUid"] == sec_uid)["messages"]


def _images(page, sec_uid=FAN):
    return [m for m in _messages(page, sec_uid) if m["type"] == 27]


def _configure(page, **config):
    for key, value in config.items():
        page.evaluate("([k, v]) => { window.__fake.config[k] = v; }", [key, value])


def _after_the_dialog_opens(page, body):
    """Make the page change the moment the dialog is up."""
    page.evaluate("src => { window.__fake.config.afterModalOpen = new Function(src); }", body)


@pytest.fixture
def picture(tmp_path):
    path = tmp_path / "pic.jpg"
    path.write_bytes(b"\xff\xd8\xff\xd9")
    return str(path)


@pytest.fixture
def dy(fake_page, fake_site, monkeypatch):
    """A client on the fake page, with the human pauses cut to a blink and the
    waits for the dialog and for a bubble short enough to time out in a test."""
    monkeypatch.setattr(outbound, "sample_pre_enter_ms", lambda: 10)
    monkeypatch.setattr(outbound, "sample_reading_ms", lambda chars: 10)
    monkeypatch.setattr(outbound, "_DIALOG_BUDGET_MS", 600)
    monkeypatch.setattr(outbound, "_CONFIRM_BUDGET_MS", 600)
    fake_page.evaluate("s => window.__fake.load(s)", SCENARIO)
    client = Douyin(CDP_URL, chat_url=f"{fake_site}/chat")
    client._page = fake_page
    client.heard = []
    client.add_sent_listener(lambda sec_uid, line: client.heard.append((sec_uid, line)))
    return client


def test_an_image_goes_through_the_dialog_and_is_confirmed_by_its_ids(dy, fake_page, picture):
    result = dy._send_image_now(FAN, picture).result()

    assert (result.status, result.sent, result.total) == (STATUS_OK, 1, 1)
    (line,) = result.lines
    assert (line.outcome, line.entered, line.reason) == (LINE_SENT, True, "")
    (image,) = _images(fake_page)
    assert (image["fromMe"], image["status"], bool(image["serverId"])) == (True, "", True)
    assert _state(fake_page)["modal"] is None


def test_the_sent_listener_hears_the_image_right_after_the_click_not_after_its_ids(dy, fake_page, picture):
    """The service records the image's ledger line there. With the ids 800 ms
    away, the bubble the listener finds is still 发送中."""
    _configure(fake_page, imageAckDelayMs=800)
    at_click = []
    dy.add_sent_listener(lambda sec_uid, line: at_click.append(_images(fake_page)))

    dy._send_image_now(FAN, picture)

    assert dy.heard == [(FAN, picture)]
    assert isinstance(dy.heard[0][1], ImageLine)
    (pending,) = at_click[0]
    assert (pending["status"], pending["serverId"]) == ("sending", "")


def test_an_image_for_a_conversation_that_is_not_open_opens_it_first(dy, fake_page, picture):
    fake_page.evaluate("s => window.__fake.open(s)", FAN2)

    result = dy._send_image_now(FAN, picture).result()

    assert result.status == STATUS_OK
    assert (len(_images(fake_page, FAN)), len(_images(fake_page, FAN2))) == (1, 0)


def test_a_dialog_titled_for_someone_else_is_cancelled_and_nothing_is_sent(dy, fake_page, picture):
    _configure(fake_page, modalNick="别人")
    hooked = []

    report = dy._send_image_now(FAN, picture, lambda *args: hooked.append(args))

    (line,) = report.outcomes
    assert (line.outcome, line.reason, line.entered) == (LINE_NOT_SENT, REASON_WRONG_CONVERSATION, False)
    assert (hooked, dy.heard) == ([], [])
    assert _images(fake_page) == [] and _state(fake_page)["modal"] is None


def test_a_title_compares_on_letters_and_digits_only(dy, fake_page, picture):
    """The nickname as shown has emoji and spacing the dialog may render
    differently; only letters and digits are compared."""
    fake_page.evaluate("s => window.__fake.load(s)", {
        "conversations": [{"secUid": FAN, "nickname": "小明 ✨ 2", "shortId": "7001",
                           "messages": [{"text": "在吗"}]}], "active": FAN})
    _configure(fake_page, modalNick="小明2")

    assert dy._send_image_now(FAN, picture).result().status == STATUS_OK


def test_a_conversation_that_changes_under_the_dialog_cancels_it_before_the_click(dy, fake_page, picture):
    """The open conversation's secUid is checked again right before 发送（1）."""
    _after_the_dialog_opens(fake_page, f"window.__fake.open('{FAN2}')")

    report = dy._send_image_now(FAN, picture)

    (line,) = report.outcomes
    assert (line.outcome, line.reason, line.entered) == (LINE_NOT_SENT, REASON_WRONG_CONVERSATION, False)
    assert _images(fake_page, FAN) == [] and _images(fake_page, FAN2) == []
    assert _state(fake_page)["modal"] is None


def test_a_challenge_under_the_dialog_stops_the_send_and_leaves_the_page_alone(dy, fake_page, picture):
    """Nothing is clicked on a page that is not ready, not even 取消."""
    _after_the_dialog_opens(fake_page, "window.__fake.cover('verifycenter-mask')")

    report = dy._send_image_now(FAN, picture)

    (line,) = report.outcomes
    assert (line.outcome, line.reason, line.entered) == (LINE_NOT_SENT, REASON_PAGE_NOT_READY, False)
    assert _images(fake_page) == [] and _state(fake_page)["modal"] is not None


@pytest.mark.xfail(strict=True, reason="G-12: a dialog left up by a challenge blocks every send after it")
def test_the_dialog_a_challenge_left_up_is_closed_once_the_page_reads_ready_before_anything_else(
        dy, fake_page, picture):
    """G-12: the dialog a send left on a challenged page is not touched there;
    once the page reads ready again it is closed before anything else is
    clicked or typed, so the next send is not stuck behind it."""
    from douyin4u.client import SendHandle

    _after_the_dialog_opens(fake_page, "window.__fake.cover('verifycenter-mask')")
    dy._send_image_now(FAN, picture)
    assert _state(fake_page)["modal"] is not None
    _configure(fake_page, afterModalOpen=None)
    fake_page.evaluate("() => window.__fake.uncover()")      # a person cleared it
    handle = SendHandle(FAN, "收到", 1)
    dy._commands.put(handle)
    dy._running = True

    dy._tick()

    assert _state(fake_page)["modal"] is None
    assert handle.result.status == STATUS_OK and [m["text"] for m in _messages(fake_page)][-1] == "收到"


def test_a_page_that_is_not_ready_is_not_handed_the_file_at_all(dy, fake_page, picture):
    fake_page.evaluate("() => window.__fake.cover('verifycenter-mask')")

    report = dy._send_image_now(FAN, picture)

    (line,) = report.outcomes
    assert (line.outcome, line.reason) == (LINE_NOT_SENT, REASON_PAGE_NOT_READY)
    assert _state(fake_page)["modal"] is None


def test_a_page_that_ignores_the_file_is_not_sent_to(dy, fake_page, picture):
    _configure(fake_page, fileDialog="none")

    report = dy._send_image_now(FAN, picture)

    (line,) = report.outcomes
    assert (line.outcome, line.reason, line.entered) == (LINE_NOT_SENT, REASON_FILE_DIALOG, False)
    assert dy.heard == []


def test_the_hook_before_the_click_runs_once_with_the_image_line_and_can_stop_the_send(dy, fake_page, picture):
    seen = []

    def hook(sec_uid, index, line):
        seen.append((sec_uid, index, str(line), _images(fake_page)))
        raise RuntimeError("the job cannot be marked")

    report = dy._send_image_now(FAN, picture, hook)

    assert seen == [(FAN, 0, picture, [])]
    (line,) = report.outcomes
    assert (line.outcome, line.reason, line.entered) == (LINE_NOT_SENT, REASON_COMMIT_HOOK_FAILED, False)
    assert _images(fake_page) == [] and _state(fake_page)["modal"] is None and dy.heard == []


def test_an_image_the_page_marks_as_failed_is_refused(dy, fake_page, picture):
    _configure(fake_page, imageSend="fail", imageAckDelayMs=50)

    result = dy._send_image_now(FAN, picture).result()

    assert (result.status, result.sent) == (STATUS_FAILED, 0)
    (line,) = result.lines
    assert (line.outcome, line.reason, line.entered) == (LINE_NOT_SENT, REASON_REFUSED, True)
    assert dy.heard == [(FAN, picture)]  # it was clicked: the bubble is on the fan's side of the page


def test_an_image_that_has_no_ids_within_the_budget_is_unconfirmed_never_sent(dy, fake_page, picture):
    """The upload may take a minute: the page thread waits the text budget and
    lets go, and the job is reconciled from the index (contract, Jobs)."""
    _configure(fake_page, imageSend="hang")

    result = dy._send_image_now(FAN, picture).result()

    assert (result.status, result.sent) == (STATUS_UNCONFIRMED, 0)
    (line,) = result.lines
    assert (line.outcome, line.reason, line.entered) == (LINE_UNCONFIRMED, REASON_CONFIRM_TIMEOUT, True)
    assert dy.heard == [(FAN, picture)]
    (pending,) = _images(fake_page)
    assert pending["status"] == "sending"


def test_an_old_image_is_not_taken_for_the_new_one(dy, fake_page, picture):
    """Confirmation is a new delivered image bubble, not any: the conversation
    already holds one."""
    fake_page.evaluate("s => window.__fake.load(s)", {
        "conversations": [{"secUid": FAN, "nickname": "小明", "shortId": "7001", "messages": [
            {"type": 27, "fromMe": True}]}], "active": FAN})
    _configure(fake_page, imageSend="hang")

    assert dy._send_image_now(FAN, picture).result().status == STATUS_UNCONFIRMED
