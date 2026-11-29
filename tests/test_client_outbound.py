# encoding:utf-8

"""Sending: humanized typing, proof on the page, and the cross-thread contract.

The typing tests were CowAgent's; the queue tests are new with douyin4u, which
is the first place a send can be withdrawn for certain rather than "may still
go out once the loop recovers".
"""

import pytest

from douyin4u.outbound import (
    LINE_NOT_SENT,
    LINE_SENT,
    LINE_UNCONFIRMED,
    REASON_EMPTY,
    REASON_NOT_RUNNING,
    LineOutcome,
    SendResult,
    composer_holds,
)
from douyin4u.page.chat_page import ChatPage, Read
from fakes import ClickablePage, FakePage, FakeSendPage, confirmed, msg_rows, outcomes, panel, reported, row


# -------------------------------------------------------- tab to the front
def test_a_line_brings_the_tab_to_front_even_when_its_conversation_is_already_open(client):
    """Confirmed live 2026-09-16: reads keep succeeding on a background tab,
    but a real click fails with "element is not visible" the moment the
    operator switches to another tab in the same window -- and that can happen
    to a conversation that was already open, which _open_conversation never
    touches."""
    client._page = FakeSendPage(roster=[row("fan1", index=0, is_active=True)])
    client._open_conversation = lambda index, sec_uid: pytest.fail("must not click an active row")

    report = client._send_now("fan1", "hi")

    assert client._page.brought_to_front == 1
    assert report.sent == 1


def test_a_reply_in_the_conversation_already_open_does_not_sit_out_a_reading_pause(client):
    """The pause separates a click from the first keystroke. With no click,
    the gap already exists and the pause only added 0.6-6s to every reply."""
    client._page = FakePage(roster=[row("fan1", index=0, is_active=True)])
    client._type_and_send_line = confirmed

    client._send_now("fan1", "在呢，怎么了")

    assert client._page.waits == []


def test_a_reply_that_had_to_open_the_conversation_still_reads_first(client):
    client._page = FakePage(roster=[row("fan1", index=0, is_active=False)])
    client._open_conversation = lambda index, sec_uid: True
    client._type_and_send_line = confirmed

    client._send_now("fan1", "在呢，怎么了")

    # Waited out in slices: the conversation is read inside a send's waits.
    assert sum(client._page.waits) >= 600


def test_open_conversation_also_brings_the_tab_to_front(client):
    """The inbound side opens conversations without ever going through
    _send_now -- the gap the first fix missed (live 2026-09-16)."""
    client._page = FakePage()  # no locator() -- the click itself fails, which is fine here
    client._open_conversation(0, "fan1")
    assert client._page.brought_to_front == 1


def test_send_now_still_works_when_bring_to_front_itself_fails(client):
    """The click that follows is still the real signal of whether it worked."""
    client._page = FakeSendPage(roster=[row("fan1", index=0, is_active=True)])
    client._page.bring_to_front = lambda: (_ for _ in ()).throw(RuntimeError("tab gone"))

    assert client._send_now("fan1", "hi").sent == 1


def test_a_fan_not_on_screen_is_not_searched_for(client):
    client._page = FakePage(roster=[row("fan2", index=0)])

    result = client._send_now("fan1", "hi").result()

    assert result == SendResult((), "row_not_on_screen")


def test_every_sent_line_is_reported_to_sent_listeners(client):
    """How a host recognises its own echo: every line is announced the moment
    it is confirmed, before a panel read can bring it back."""
    heard = []
    client.add_sent_listener(lambda sec_uid, line: heard.append((sec_uid, line)))
    client._page = FakePage(roster=[row("fan1", index=0, is_active=True)])
    client._type_and_send_line = confirmed

    client._send_now("fan1", "line one\nline two")

    assert heard == [("fan1", "line one"), ("fan1", "line two")]


def test_a_line_entered_but_not_confirmed_is_reported_to_sent_listeners_too(client):
    """Contract, douyin_list_messages: a ledger line for every line put on the
    page, written right after its Enter. A line whose bubble the page did not
    show in time may be on the fan's screen, and its bubble, when it shows,
    must not read as typed on another device. A line the page refused, or one
    whose Enter was never pressed, was not put on the page."""
    heard = []
    client.add_sent_listener(lambda sec_uid, line: heard.append(line))
    client._page = FakePage(roster=[row("fan1", index=0, is_active=True)])
    outcomes = iter([confirmed("一"), LineOutcome("二", LINE_UNCONFIRMED, "confirm_timeout", True)])
    client._type_and_send_line = lambda line, before_enter=None, guard=None: next(outcomes)

    client._send_now("fan1", "一\n二\n三")

    assert heard == ["一", "二"]


def test_a_line_the_page_refused_is_not_reported_to_sent_listeners(client):
    heard = []
    client.add_sent_listener(lambda sec_uid, line: heard.append(line))
    client._page = FakePage(roster=[row("fan1", index=0, is_active=True)])
    client._type_and_send_line = lambda line, before_enter=None, guard=None: LineOutcome(
        line, LINE_NOT_SENT, "refused", True)

    client._send_now("fan1", "一")

    assert heard == []


def test_a_failing_listener_does_not_fail_a_line_that_went_out(client):
    client.add_sent_listener(lambda sec_uid, line: (_ for _ in ()).throw(RuntimeError("boom")))
    client._page = FakePage(roster=[row("fan1", index=0, is_active=True)])
    client._type_and_send_line = confirmed

    assert client._send_now("fan1", "a\nb").sent == 2


# ---------------------------------------------------------- composer check
def test_an_emoji_reply_counts_as_typed_even_though_innertext_drops_it():
    """The composer renders emoji as <img> and innerText omits them, so an
    exact comparison would abort every emoji-bearing reply."""
    assert composer_holds("你好呀", "你好呀 😊") is True


def test_an_empty_composer_is_still_treated_as_a_failure():
    assert composer_holds("", "你好呀") is False


def test_genuinely_different_composer_content_is_still_caught():
    assert composer_holds("完全不同的内容", "你好呀") is False


def test_a_reply_made_only_of_emoji_passes_on_presence_alone():
    assert composer_holds("🙂", "😊") is True


# ---------------------------------------------------- typing and confirming
def test_a_typed_line_confirmed_by_its_own_new_bubble_counts_as_sent(client):
    client._page = FakeSendPage()

    outcome = client._type_and_send_line("你好呀")

    assert (outcome.line, outcome.outcome, outcome.reason, outcome.entered) == ("你好呀", LINE_SENT, "", True)
    assert outcome.first_key_at_ms <= outcome.enter_at_ms <= outcome.confirmed_at_ms
    assert client._page.delivered == ["你好呀"]


def test_a_line_the_composer_dropped_but_never_delivered_is_not_counted_as_sent(client):
    """The 2026-09-17 case the old check could not see: Enter emptied the
    composer and nothing went out."""
    client._page = FakeSendPage(enter_behaviour="empty_only")

    outcome = client._type_and_send_line("你好呀")

    assert (outcome.outcome, outcome.reason, outcome.entered) == (LINE_UNCONFIRMED, "confirm_timeout", True)
    assert client._page.delivered == []


def test_a_line_enter_did_not_send_fails_and_leaves_the_composer_empty(client):
    """This page has no send button to fall back on, so text Enter left behind
    is a refused send. The box is cleared so the next line does not inherit it."""
    client._page = FakeSendPage(enter_behaviour="keep")

    outcome = client._type_and_send_line("你好呀")

    assert (outcome.outcome, outcome.reason, outcome.entered) == (LINE_NOT_SENT, "refused", True)
    assert client._page.delivered == []
    assert client._page.composer == ""


def test_an_identical_bubble_sent_earlier_does_not_confirm_a_new_line(client):
    """Confirmation counts matching bubbles rather than looking for one."""
    page = FakeSendPage(enter_behaviour="empty_only")
    page.deliver("你好呀")  # an identical reply from earlier in the conversation
    client._page = page

    assert client._type_and_send_line("你好呀").reason == "confirm_timeout"


def test_the_first_key_waits_a_sampled_pause_after_the_composer_click():
    """Nobody types the instant their click lands (review 2026-11-16, M1)."""
    from douyin4u.outbound import send_line
    from douyin4u.page.chat_page import ChatPage

    page = FakeSendPage()
    order = []
    click = page.click_element
    page.click_element = lambda: (order.append("click"), click())[1]
    page.on_input = lambda: order.append("key")

    def pause(ms):
        order.append(ms)
        page.wait_for_timeout(ms)

    assert send_line(ChatPage(page), "好的", pause=pause).outcome == LINE_SENT
    after = order[order.index("click") + 1:]
    assert isinstance(after[0], int) and after[0] >= 200


def test_typing_never_starts_when_the_composer_does_not_hold_the_caret(client):
    client._page = FakeSendPage(focus_after_click=False)

    outcome = client._type_and_send_line("你好呀")

    assert (outcome.outcome, outcome.reason, outcome.entered) == (LINE_NOT_SENT, "composer_unfocused", False)
    assert client._page.typed == []


def test_a_line_whose_caret_was_stolen_midway_is_aborted_not_sent(client):
    client._page = FakeSendPage(steal_focus_after=2)

    outcome = client._type_and_send_line("你好呀我在的")

    assert (outcome.outcome, outcome.reason) == (LINE_NOT_SENT, "readback_mismatch")
    assert client._page.delivered == []
    assert client._page.composer == ""


def test_every_line_raises_the_tab_not_only_the_first(client):
    client._page = FakeSendPage(roster=[row("fan1", index=0, is_active=True)])

    assert client._send_now("fan1", "第一行\n第二行").sent == 2
    # Once per line, right before its click; none for the send as a whole.
    assert client._page.brought_to_front == 2


# ------------------------------------------------ confirmation fails closed
def _panel_breaks_after_enter(page):
    """Make *page*'s panel unreadable from the moment Enter is pressed."""
    press = page.press_key

    def press_key(key):
        press(key)
        if key == "Enter":
            page.panel_raises = True
    page.press_key = press_key
    return page


def test_an_emoji_only_line_is_unconfirmed(client):
    """Nothing in it survives the comparison the panel is read with, so no
    bubble can confirm it -- and an empty composer is not proof."""
    client._page = FakeSendPage()

    outcome = client._type_and_send_line("😊")

    assert (outcome.outcome, outcome.reason, outcome.entered) == (LINE_UNCONFIRMED, "unconfirmable", True)


def test_a_panel_unreadable_after_enter_leaves_the_line_unconfirmed(client):
    client._page = _panel_breaks_after_enter(FakeSendPage(enter_behaviour="empty_only"))

    outcome = client._type_and_send_line("你好呀")

    assert (outcome.outcome, outcome.reason, outcome.entered) == (LINE_UNCONFIRMED, "panel_unreadable", True)


def test_a_panel_unreadable_before_typing_stops_the_line_untyped(client):
    """With no count of matching bubbles to compare against, nothing after
    Enter could confirm the line, so it is not typed at all."""
    page = FakeSendPage()
    page.panel_raises = True
    client._page = page

    outcome = client._type_and_send_line("你好呀")

    assert (outcome.outcome, outcome.reason, outcome.entered) == (LINE_NOT_SENT, "panel_unreadable", False)
    assert page.typed == [] and page.delivered == []


# ------------------------------------------- the guard before keys and Enter
CHALLENGE = {"challenge": True, "logged_out": False, "chat_ready": True, "ready_state": "complete"}


def _after_enter(page, change):
    """Run *change(page)* once, right after the first Enter."""
    press = page.press_key

    def press_key(key):
        press(key)
        if key == "Enter" and not getattr(page, "_changed", False):
            page._changed = True
            change(page)
    page.press_key = press_key
    return page


def test_a_challenge_mid_reply_stops_before_the_next_line_is_typed(client):
    """Live 2026-11-16 review: three more lines were typed after a challenge."""
    page = _after_enter(FakeSendPage(roster=[row("fan1", index=0, is_active=True)]),
                        lambda p: setattr(p, "state", CHALLENGE))
    client._page = page

    result = client._send_now("fan1", "一\n二\n三").result()

    assert [(o.outcome, o.reason) for o in result.lines] == [(LINE_SENT, ""), (LINE_NOT_SENT, "page_not_ready")]
    assert page.typed == ["一"] and page.delivered == ["一"]
    assert client._page_state == "challenge"


def test_a_reload_mid_reply_stops_before_typing_into_another_conversation(client):
    """After a reload no conversation is open, or another one is: typing on
    would send the rest of the reply to whoever that is."""
    page = _after_enter(FakeSendPage(roster=[row("fan1", index=0, is_active=True)]),
                        lambda p: setattr(p, "active_sec_uid", ""))
    client._page = page

    result = client._send_now("fan1", "一\n二").result()

    assert [(o.outcome, o.reason) for o in result.lines] == [(LINE_SENT, ""), (LINE_NOT_SENT, "wrong_conversation")]
    assert page.delivered == ["一"]


def test_a_challenge_while_a_line_is_typed_stops_it_before_enter(client):
    page = FakeSendPage(roster=[row("fan1", index=0, is_active=True)])
    type_char = page._type_char

    def challenge_midway(char):
        type_char(char)
        page.state = CHALLENGE
    page._type_char = challenge_midway
    client._page = page

    result = client._send_now("fan1", "你好").result()

    assert [(o.outcome, o.reason, o.entered) for o in result.lines] == [(LINE_NOT_SENT, "page_not_ready", False)]
    assert page.delivered == []


# ------------------------------------------------------- the hook before Enter
def test_the_hook_before_enter_runs_for_each_line_before_it_goes(client):
    page = FakeSendPage(roster=[row("fan1", index=0, is_active=True)])
    client._page = page
    calls = []

    def hook(sec_uid, index, line):
        # Called before Enter: the line is typed and not yet on the panel.
        calls.append((sec_uid, index, line, list(page.delivered)))

    report = client._send_now("fan1", "一\n二", before_enter=hook)

    assert report.sent == 2
    assert calls == [("fan1", 0, "一", []), ("fan1", 1, "二", ["一"])]


def test_a_line_whose_hook_raises_is_not_sent_and_the_send_stops(client):
    """A line the caller could not record must not go: it is the one a
    caller would later send again."""
    page = FakeSendPage(roster=[row("fan1", index=0, is_active=True)])
    client._page = page

    def hook(sec_uid, index, line):
        raise RuntimeError("the job store is gone")

    result = client._send_now("fan1", "一\n二", before_enter=hook).result()

    assert result.reason == "commit_hook_failed"
    assert [(o.outcome, o.entered) for o in result.lines] == [(LINE_NOT_SENT, False)]
    assert page.delivered == [] and page.composer == ""


def test_a_send_hands_its_hook_to_the_page_thread(client):
    client._running = True
    seen = []
    client._send_now = lambda sec_uid, text, before_enter=None: seen.append(before_enter) or reported(text, 1)

    def hook(sec_uid, index, line):
        pass

    _send(client, "你好", before_enter=hook)

    assert seen == [hook]


# ------------------------------------------------------- a send that raised
def _raising_on(line_to_raise, after_enter=False):
    """A stand-in line sender: every line confirmed until *line_to_raise*,
    which raises -- after its Enter when *after_enter*."""
    def type_line(text, before_enter=None, guard=None):
        if text == line_to_raise:
            if after_enter and before_enter is not None:
                before_enter()
            raise RuntimeError("Target page, context or browser has been closed")
        return confirmed(text)
    return type_line


def test_a_send_that_raised_after_two_of_three_lines_reports_the_two(client):
    """Reported as nothing sent, a retry would send the first two lines to
    the fan a second time."""
    client._running = True
    client._page = FakePage(roster=[row("fan1", index=0, is_active=True)])
    client._type_and_send_line = _raising_on("三")

    result = _send(client, "一\n二\n三")

    assert [(o.outcome, o.reason) for o in result.lines] == [
        (LINE_SENT, ""), (LINE_SENT, ""), (LINE_NOT_SENT, "raised")]


def test_a_line_whose_send_raised_after_its_enter_is_unconfirmed(client):
    client._page = FakePage(roster=[row("fan1", index=0, is_active=True)])
    client._type_and_send_line = _raising_on("二", after_enter=True)

    report = client._send_now("fan1", "一\n二\n三")

    assert (report.sent, len(report.lines)) == (1, 3)
    o = report.outcomes[1]
    assert (o.line, o.outcome, o.reason, o.entered) == ("二", LINE_UNCONFIRMED, "error_after_enter", True)


# ------------------------------------------------- Enter, and no bubble yet
def test_a_line_entered_with_no_bubble_is_unconfirmed_not_failed(client):
    """"Not sent" promises the line did not go out, and a caller retries on
    it. Enter was pressed: the line may be on the fan's screen."""
    client._running = True
    client._page = FakeSendPage(roster=[row("fan1", index=0, is_active=True)], enter_behaviour="empty_only")

    result = _send(client, "你好呀")

    assert [(o.outcome, o.entered) for o in result.lines] == [(LINE_UNCONFIRMED, True)]
    assert result.reason == "confirm_timeout"


def test_a_reply_stops_at_an_unconfirmed_line(client):
    """After an unconfirmed line nobody knows where the reply stands: the
    next line is not typed, and the result says how far it got."""
    client._page = FakePage(roster=[row("fan1", index=0, is_active=True)])
    outcomes = iter([confirmed("一"), LineOutcome("二", LINE_UNCONFIRMED, "confirm_timeout", True)])
    client._type_and_send_line = lambda text, before_enter=None, guard=None: next(outcomes)

    result = client._send_now("fan1", "一\n二\n三").result()

    # (this test's own "outcomes" is the stub's iterator, so the lines are read here)
    assert [(o.outcome, o.reason) for o in result.lines] == [(LINE_SENT, ""), (LINE_UNCONFIRMED, "confirm_timeout")]


# ------------------------------------------- polls, not fixed waits (S10)
def _waits_after_enter(page):
    """Note where *page*'s waits stood at each Enter; the list fills as it goes."""
    marks = []
    press = page.press_key

    def press_key(key):
        press(key)
        if key == "Enter":
            marks.append(len(page.waits))
    page.press_key = press_key
    return marks


def test_a_line_whose_bubble_shows_at_once_waits_for_nothing_after_enter(client):
    """The wait after Enter is the time until the bubble shows, not a fixed
    1.5 s: half of a one-line reply, 15 s of a ten-line one."""
    page = FakeSendPage()
    marks = _waits_after_enter(page)
    client._page = page

    assert client._type_and_send_line("你好呀").outcome == LINE_SENT
    assert page.waits[marks[0]:] == []


def test_a_line_with_no_bubble_is_polled_for_in_short_steps_up_to_2_7_s(client):
    page = FakeSendPage(enter_behaviour="empty_only")
    marks = _waits_after_enter(page)
    client._page = page

    assert client._type_and_send_line("你好呀").reason == "confirm_timeout"
    after = page.waits[marks[0]:]
    assert sum(after) == 2700 and max(after) <= 100


def test_a_conversation_whose_panel_shows_at_once_is_opened_without_a_fixed_wait(client):
    page = ClickablePage(roster=[row("fan1", index=0), row("fan2", index=1)], panel=panel(msg_rows(5)))
    client._page = page

    assert client._open_conversation(1, "fan2") is True
    assert page.waits[page.waits_at_click:] == []


def test_a_conversation_whose_panel_is_slow_is_still_opened(client):
    """A slower panel used to fail the first drain, and the message waited
    out another tick (and, once opened by the scan, the reopen cooldown)."""
    page = ClickablePage(roster=[row("fan1", index=0), row("fan2", index=1)], panel=panel(msg_rows(5)),
                         switch_after_ms=1200)
    client._page = page

    assert client._open_conversation(1, "fan2") is True
    after = page.waits[page.waits_at_click:]
    assert sum(after) >= 1200 and max(after) <= 100


def test_a_click_that_opened_another_conversation_is_refused(client):
    """The roster reordered between the read and the click: row 1 is now
    someone else. The panel names who opened, and that is not the target."""
    page = ClickablePage(roster=[row("fan1", index=0), row("fan2", index=1)], panel=panel(msg_rows(5)))
    client._page = page

    assert client._open_conversation(1, "fan3") is False
    assert page.clicked == ["fan2"]


# --------------------------------------------------------------- queued sends
def _send(client, text, receiver="fan1", **kw):
    """A send handed to the page thread and run by its send pass, here on the
    test's own thread: the handle's result."""
    client._running = True
    handle = client.submit_text(text, receiver, **kw)
    client._run_sends()
    return handle.result


def test_a_send_that_stopped_partway_says_how_far_it_got(client):
    client._send_now = lambda sec_uid, text, before_enter=None: reported(text, 1)

    result = _send(client, "一\n二\n三")

    assert [line.outcome for line in result.lines] == [LINE_SENT, LINE_NOT_SENT]
    assert result.reason == "composer_click_failed"


def test_a_send_where_nothing_went_out_reports_its_line_not_sent(client):
    client._send_now = lambda sec_uid, text, before_enter=None: reported(text, 0)

    assert outcomes(_send(client, "一")) == [LINE_NOT_SENT]


@pytest.mark.parametrize("text, receiver", [("", "fan1"), ("  \n ", "fan1"), ("你好", ""), ("你好", "  ")])
def test_an_empty_message_or_receiver_is_refused(client, text, receiver):
    client._running = True

    assert client.submit_text(text, receiver).result.reason == REASON_EMPTY
    assert client._commands.empty()


def test_a_send_that_raised_still_answers_its_caller(client):
    client._send_now = lambda sec_uid, text, before_enter=None: (_ for _ in ()).throw(RuntimeError("page gone"))

    assert _send(client, "你好") == SendResult()


def test_sends_still_queued_when_the_loop_ends_are_answered(client):
    client._running = True
    handle = client.submit_text("你好", "fan1")

    client._fail_pending_sends()

    assert handle.result.reason == REASON_NOT_RUNNING


def test_several_queued_sends_go_out_in_order_in_one_pass(client):
    client._running = True
    order = []
    client._send_now = lambda sec_uid, text, before_enter=None: order.append(text) or reported(text, 1)
    handles = [client.submit_text(text, "fan1") for text in ("一", "二", "三")]

    client._run_sends()

    assert order == ["一", "二", "三"]
    assert [outcomes(handle.result) for handle in handles] == [[LINE_SENT]] * 3


# ------------------------------------------------ the send-file dialog (G-12)
class _DialogChat:
    """``send_image_line``'s view of the page: a file input that opens the
    send-file dialog, which stays open until its 取消 or 发送 is clicked.
    ``set_file_raises``: the dialog opens and then the call raises.
    ``steps``: what the page was asked to do, in order (the tab raised, the
    file set, the dialog's two clicks)."""

    def __init__(self, open_with=None, set_file_raises=False):
        self.files = [open_with] if open_with else []
        self.cancelled, self.sent, self.sets_with_dialog_open = 0, [], 0
        self.set_file_raises = set_file_raises
        self.steps = []

    def bring_to_front(self):
        self.steps.append("bring_to_front")

    def read_panel(self):
        from douyin4u.page.chat_page import Read
        return Read(True, {"items": []})

    def set_file(self, path):
        self.steps.append("set_file")
        if self.files:
            self.sets_with_dialog_open += 1
        self.files.append(path)
        if self.set_file_raises:
            raise RuntimeError("Target closed")

    def read_file_modal(self):
        from douyin4u.page.chat_page import Read
        return Read(True, {"open": bool(self.files), "title": "小明" if self.files else None,
                           "can_send": bool(self.files)})

    def wait(self, ms):
        pass

    def wait_until(self, check, budget_ms, interval_ms):
        return check()

    def cancel_file_modal(self, timeout_ms):
        self.steps.append("cancel_file_modal")
        self.cancelled += 1
        self.files = []

    def send_file_modal(self, timeout_ms):
        self.steps.append("send_file_modal")
        self.sent.append(list(self.files))
        self.files = []


IMAGE = "/data/uploads/abc.jpg"


def test_an_image_line_closes_a_send_file_dialog_left_open_before_it_sets_its_file():
    """A send stopped on a page that was not ready left its dialog up: the
    retry never sets the file a second time into it (review 7, G-12). The tab
    is raised first, before the file is set and before the dialog's first
    click, which a tab a person switched away from would not take."""
    from douyin4u.outbound import ImageLine, send_image_line

    chat = _DialogChat(open_with=ImageLine(IMAGE))
    line = ImageLine(IMAGE)

    send_image_line(chat, line, "小明", guard=lambda: "")

    assert (chat.cancelled, chat.sets_with_dialog_open) == (1, 0) and chat.sent == [[line]]
    assert chat.steps == ["bring_to_front", "cancel_file_modal", "set_file", "send_file_modal"]


def test_an_image_the_beat_stops_for_another_conversation_closes_its_dialog_at_once():
    from douyin4u.outbound import REASON_WRONG_CONVERSATION, ImageLine, SendStopped, send_image_line

    def stopping(ms):
        raise SendStopped(REASON_WRONG_CONVERSATION)
    chat = _DialogChat()

    outcome = send_image_line(chat, ImageLine(IMAGE), "小明", guard=lambda: "", pause=stopping)

    assert (outcome.outcome, outcome.reason, outcome.entered) == (LINE_NOT_SENT, REASON_WRONG_CONVERSATION, False)
    assert (chat.cancelled, chat.files, chat.sent) == (1, [], [])


def test_an_image_whose_file_could_not_be_set_closes_the_dialog_it_may_have_opened():
    from douyin4u.outbound import REASON_FILE_DIALOG, ImageLine, send_image_line

    chat = _DialogChat(set_file_raises=True)

    outcome = send_image_line(chat, ImageLine(IMAGE), "小明", guard=lambda: "")

    assert (outcome.outcome, outcome.reason) == (LINE_NOT_SENT, REASON_FILE_DIALOG)
    assert (chat.cancelled, chat.files) == (1, [])


@pytest.mark.parametrize("stop", ["guard", "beat"])
def test_an_image_stopped_because_the_page_is_not_ready_clicks_nothing(stop):
    """A logout or a challenge: not even 取消 is clicked on that page."""
    from douyin4u.outbound import REASON_PAGE_NOT_READY, ImageLine, SendStopped, send_image_line

    answers = iter(["", REASON_PAGE_NOT_READY if stop == "guard" else ""])

    def pause(ms):
        if stop == "beat":
            raise SendStopped(REASON_PAGE_NOT_READY)
    chat = _DialogChat()

    outcome = send_image_line(chat, ImageLine(IMAGE), "小明", guard=lambda: next(answers), pause=pause)

    assert (outcome.outcome, outcome.reason, outcome.entered) == (LINE_NOT_SENT, REASON_PAGE_NOT_READY, False)
    assert (chat.cancelled, chat.sent, len(chat.files)) == (0, [], 1)


# ------------------------------------ how long a click is waited on (douyin-mcp.md, ruled 2026-11-17)
class _TimedPanel(_DialogChat):
    """The panel after a click, on a clock only the waits move, so a budget of 30 s costs the test nothing.
    ``bubbles(ms)`` says what the panel holds ``ms`` after the click (after the start, for a text line, which clicks
    nothing). ``waited_ms``: how long the page thread has waited since the click."""

    wait_until = ChatPage.wait_until  # the page thread's own, counted as it counts

    def __init__(self, bubbles):
        super().__init__()
        self.bubbles, self.clock_ms, self.clicked_at = bubbles, 0, 0

    @property
    def waited_ms(self):
        return self.clock_ms - self.clicked_at

    def wait(self, ms):
        self.clock_ms += ms

    def send_file_modal(self, timeout_ms):
        super().send_file_modal(timeout_ms)
        self.clicked_at = self.clock_ms

    def read_panel(self):
        return Read(True, {"items": self.bubbles(self.waited_ms)})

    def composer_state(self):
        return Read(True, {"text": ""})


def _image_bubble(marker, server_id=""):
    return [{"is_me": True, "raw_type": 27, "marker": marker, "server_id": server_id}]


def _send_the_image(chat):
    from douyin4u.outbound import ImageLine, send_image_line

    return send_image_line(chat, ImageLine(IMAGE), "小明", guard=lambda: "")


def test_an_image_whose_ids_come_after_11_s_of_waiting_is_sent():
    """Live, 2026-11-17: a small image's message was made 11.5 s after the click."""
    chat = _TimedPanel(lambda ms: _image_bubble("" if ms >= 11_500 else "sending", "img-1" if ms >= 11_500 else ""))

    outcome = _send_the_image(chat)

    assert (outcome.outcome, outcome.reason, outcome.entered) == (LINE_SENT, "", True)
    assert chat.waited_ms == 11_500  # confirmed the moment the ids came, not at the end of the budget


def test_an_image_marked_failed_after_10_s_is_refused_at_that_moment():
    from douyin4u.outbound import REASON_REFUSED

    chat = _TimedPanel(lambda ms: _image_bubble("failed" if ms >= 10_000 else "sending"))

    outcome = _send_the_image(chat)

    assert (outcome.outcome, outcome.reason, outcome.entered) == (LINE_NOT_SENT, REASON_REFUSED, True)
    assert chat.waited_ms == 10_000


def test_an_image_with_nothing_in_30_s_is_unconfirmed_after_exactly_30_s():
    chat = _TimedPanel(lambda ms: _image_bubble("sending"))

    outcome = _send_the_image(chat)

    assert (outcome.outcome, outcome.reason, outcome.entered) == (LINE_UNCONFIRMED, "confirm_timeout", True)
    assert chat.waited_ms == 30_000


def test_a_text_line_still_gives_up_at_2_7_s():
    from douyin4u.outbound import confirm_sent

    chat = _TimedPanel(lambda ms: [])

    outcome = confirm_sent(chat, "你好呀", "你好呀", 0)

    assert (outcome.outcome, outcome.reason, outcome.entered) == (LINE_UNCONFIRMED, "confirm_timeout", True)
    assert chat.waited_ms == 2_700


# ------------------------------------------------------- stage timings (11a)
def test_send_line_records_first_key_enter_and_confirmed_timestamps():
    from douyin4u.outbound import send_line

    ticks = iter([1000, 1500, 1800])
    page = FakeSendPage()
    outcome = send_line(ChatPage(page), "你好", clock=lambda: next(ticks))

    assert outcome.outcome == LINE_SENT
    assert (outcome.first_key_at_ms, outcome.enter_at_ms, outcome.confirmed_at_ms) == (1000, 1500, 1800)


def test_send_line_leaves_confirmed_at_null_when_unconfirmed_or_refused():
    from douyin4u.outbound import send_line

    for behaviour, expected_outcome in (("empty_only", LINE_UNCONFIRMED), ("keep", LINE_NOT_SENT)):
        ticks = iter([2000, 2400])
        page = FakeSendPage(enter_behaviour=behaviour)
        outcome = send_line(ChatPage(page), "你好", clock=lambda: next(ticks))
        assert outcome.outcome == expected_outcome
        assert (outcome.first_key_at_ms, outcome.enter_at_ms, outcome.confirmed_at_ms) == (2000, 2400, None)


def test_send_line_leaves_timings_null_when_stopped_before_first_key():
    from douyin4u.outbound import send_line

    page = FakeSendPage(focus_after_click=False)
    outcome = send_line(ChatPage(page), "你好", clock=lambda: 9999)

    assert outcome.outcome == LINE_NOT_SENT
    assert (outcome.first_key_at_ms, outcome.enter_at_ms, outcome.confirmed_at_ms) == (None, None, None)


def test_send_image_line_records_click_and_confirmed_timestamps():
    from douyin4u.outbound import ImageLine, send_image_line

    chat = _TimedPanel(lambda ms: _image_bubble("" if ms >= 500 else "sending", "img-1" if ms >= 500 else ""))
    outcome = send_image_line(chat, ImageLine(IMAGE), "小明", guard=lambda: "", clock=lambda: 5000 + chat.clock_ms)

    assert outcome.outcome == LINE_SENT
    assert outcome.first_key_at_ms is None
    assert outcome.enter_at_ms == 5000 + chat.clicked_at
    assert outcome.confirmed_at_ms == outcome.enter_at_ms + 500


def test_send_handle_records_handed_at_once():
    from douyin4u.client import SendHandle

    handle = SendHandle("fan1", "你好")
    assert handle.handed_at_ms is None
    assert handle._claim(1100) is True
    assert handle.handed_at_ms == 1100
    handle._release()
    assert handle._claim(2200) is True
    assert handle.handed_at_ms == 1100  # write-once: release and re-claim keeps first value
