# encoding:utf-8

"""Sending: humanized typing, proof on the page, and the cross-thread contract.

The typing tests were CowAgent's; the ``send_text`` tests are new with
douyin4u, which is the first place a send can be withdrawn for certain rather
than "may still go out once the loop recovers".
"""

import threading
import time

import pytest

from douyin4u import (
    LINE_NOT_SENT,
    LINE_SENT,
    LINE_UNCONFIRMED,
    STATUS_EMPTY,
    STATUS_FAILED,
    STATUS_NOT_RUNNING,
    STATUS_OK,
    STATUS_PARTIAL,
    STATUS_TIMEOUT,
    STATUS_UNCONFIRMED,
)
from douyin4u.outbound import LineOutcome, composer_holds
from fakes import ClickablePage, FakePage, FakeSendPage, confirmed, msg_rows, panel, reported, row


# -------------------------------------------------------- tab to the front
def test_send_now_brings_the_tab_to_front_even_when_already_active(client):
    """Confirmed live 2026-09-16: reads keep succeeding on a background tab,
    but a real click fails with "element is not visible" the moment the
    operator switches to another tab in the same window -- and that can happen
    to a conversation that was already open, which _open_conversation never
    touches."""
    client._page = FakePage(roster=[row("fan1", index=0, is_active=True)])
    client._open_conversation = lambda index, sec_uid: pytest.fail("must not click an active row")
    client._type_and_send_line = confirmed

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
    client._page = FakePage(roster=[row("fan1", index=0, is_active=True)])
    client._page.bring_to_front = lambda: (_ for _ in ()).throw(RuntimeError("tab gone"))
    client._type_and_send_line = confirmed

    assert client._send_now("fan1", "hi").sent == 1


def test_a_fan_not_on_screen_is_not_searched_for(client):
    client._page = FakePage(roster=[row("fan2", index=0)])

    result = client._send_now("fan1", "hi").result()

    assert (result.status, result.sent, result.reason) == (STATUS_FAILED, 0, "row_not_on_screen")
    assert result.lines == ()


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

    assert client._type_and_send_line("你好呀") == ("你好呀", LINE_SENT, "", True)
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


@pytest.mark.xfail(strict=True, reason="S27/F32: the first keystroke follows the composer click by milliseconds")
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
    # Once in _send_now, then once per line.
    assert client._page.brought_to_front == 3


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

    assert (result.status, result.sent) == (STATUS_PARTIAL, 1)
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

    assert (result.status, result.sent, result.reason) == (STATUS_FAILED, 0, "commit_hook_failed")
    assert [(o.outcome, o.entered) for o in result.lines] == [(LINE_NOT_SENT, False)]
    assert page.delivered == [] and page.composer == ""


def test_send_text_hands_its_hook_to_the_page_thread(client):
    client._running = True
    seen = []
    client._send_now = lambda sec_uid, text, before_enter=None: seen.append(before_enter) or reported(text, 1)

    def hook(sec_uid, index, line):
        pass

    threading.Timer(0.05, client._run_sends).start()
    client.send_text("你好", "fan1", timeout=5, before_enter=hook)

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
    threading.Timer(0.05, client._run_sends).start()

    result = client.send_text("一\n二\n三", "fan1", timeout=5)

    assert result[:3] == (STATUS_PARTIAL, 2, 3)
    assert [(o.outcome, o.reason) for o in result.lines] == [
        (LINE_SENT, ""), (LINE_SENT, ""), (LINE_NOT_SENT, "raised")]


def test_a_line_whose_send_raised_after_its_enter_is_unconfirmed(client):
    client._page = FakePage(roster=[row("fan1", index=0, is_active=True)])
    client._type_and_send_line = _raising_on("二", after_enter=True)

    report = client._send_now("fan1", "一\n二\n三")

    assert (report.sent, len(report.lines)) == (1, 3)
    assert report.outcomes[1] == ("二", LINE_UNCONFIRMED, "error_after_enter", True)


# ------------------------------------------------- Enter, and no bubble yet
def test_a_line_entered_with_no_bubble_is_unconfirmed_not_failed(client):
    """A negative status promises nothing went out, and a caller retries on
    it. Enter was pressed: the line may be on the fan's screen."""
    client._running = True
    client._page = FakeSendPage(roster=[row("fan1", index=0, is_active=True)], enter_behaviour="empty_only")
    threading.Timer(0.05, client._run_sends).start()

    result = client.send_text("你好呀", "fan1", timeout=5)

    assert result.status >= 0 and result.status not in (STATUS_OK, STATUS_PARTIAL)
    assert result.status == STATUS_UNCONFIRMED
    assert (result.sent, result.reason) == (0, "confirm_timeout")


def test_an_unconfirmed_line_after_sent_ones_is_not_a_plain_partial(client):
    """PARTIAL says where the reply stopped for certain; after an unconfirmed
    line nobody knows."""
    client._page = FakePage(roster=[row("fan1", index=0, is_active=True)])
    outcomes = iter([confirmed("一"), LineOutcome("二", LINE_UNCONFIRMED, "confirm_timeout", True)])
    client._type_and_send_line = lambda text, before_enter=None, guard=None: next(outcomes)

    result = client._send_now("fan1", "一\n二\n三").result()

    assert result.status >= 0 and result.status not in (STATUS_OK, STATUS_PARTIAL)
    assert result.status == STATUS_UNCONFIRMED
    assert (result.sent, result.total) == (1, 3)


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
    assert page.waits == []


def test_a_conversation_whose_panel_is_slow_is_still_opened(client):
    """A slower panel used to fail the first drain, and the message waited
    out another tick (and, once opened by the scan, the reopen cooldown)."""
    page = ClickablePage(roster=[row("fan1", index=0), row("fan2", index=1)], panel=panel(msg_rows(5)),
                         switch_after_ms=1200)
    client._page = page

    assert client._open_conversation(1, "fan2") is True
    assert sum(page.waits) >= 1200 and max(page.waits) <= 100


def test_a_click_that_opened_another_conversation_is_refused(client):
    """The roster reordered between the read and the click: row 1 is now
    someone else. The panel names who opened, and that is not the target."""
    page = ClickablePage(roster=[row("fan1", index=0), row("fan2", index=1)], panel=panel(msg_rows(5)))
    client._page = page

    assert client._open_conversation(1, "fan3") is False
    assert page.clicked == ["fan2"]


# --------------------------------------------------------------- send_text
def _serve(client, sent_lines, delay=0.0):
    """Run the page thread's send pass once a command is queued."""
    client._send_now = lambda sec_uid, text, before_enter=None: (time.sleep(delay), reported(text, sent_lines))[1]

    def _pump():
        deadline = time.monotonic() + 5
        while client._commands.empty() and time.monotonic() < deadline:
            time.sleep(0.01)
        client._run_sends()

    thread = threading.Thread(target=_pump, daemon=True)
    thread.start()
    return thread


def test_send_text_waits_for_the_page_thread_and_reports_in_full(client):
    client._running = True
    _serve(client, 2)

    result = client.send_text("一\n二", "fan1", timeout=5)

    assert result[:3] == (STATUS_OK, 2, 2)


def test_a_send_that_stopped_partway_says_how_far_it_got(client):
    client._running = True
    _serve(client, 1)

    result = client.send_text("一\n二\n三", "fan1", timeout=5)

    assert result[:3] == (STATUS_PARTIAL, 1, 3)
    assert [line.outcome for line in result.lines] == [LINE_SENT, LINE_NOT_SENT]
    assert result.reason == "composer_click_failed"


def test_a_send_where_nothing_went_out_is_failed(client):
    client._running = True
    _serve(client, 0)

    assert client.send_text("一", "fan1", timeout=5).status == STATUS_FAILED


def test_a_send_nobody_picked_up_is_withdrawn_and_never_goes_out_later(client):
    """The old queue could only warn that a timed-out send "may still go out
    once the loop recovers". A withdrawn command is skipped for certain."""
    client._running = True
    client._send_now = lambda sec_uid, text, before_enter=None: pytest.fail("a withdrawn send must never run")

    result = client.send_text("你好", "fan1", timeout=0.05)
    client._run_sends()  # the page recovers after the caller gave up

    assert result[:3] == (STATUS_TIMEOUT, 0, 1)


def test_a_send_already_typing_is_waited_out_rather_than_cut_off(client):
    client._running = True
    _serve(client, 1, delay=0.3)

    result = client.send_text("你好", "fan1", timeout=0.1)

    assert result.status == STATUS_OK


def test_a_stopped_client_refuses_rather_than_hanging(client):
    assert client.send_text("你好", "fan1", timeout=5).status == STATUS_NOT_RUNNING


@pytest.mark.parametrize("text, receiver", [("", "fan1"), ("  \n ", "fan1"), ("你好", ""), ("你好", "  ")])
def test_an_empty_message_or_receiver_is_refused(client, text, receiver):
    client._running = True
    assert client.send_text(text, receiver, timeout=5).status == STATUS_EMPTY
    assert client._commands.empty()


def test_a_send_that_raised_still_answers_its_caller(client):
    client._running = True
    client._send_now = lambda sec_uid, text, before_enter=None: (_ for _ in ()).throw(RuntimeError("page gone"))
    threading.Timer(0.05, client._run_sends).start()

    assert client.send_text("你好", "fan1", timeout=5).status == STATUS_FAILED


def test_sends_still_queued_when_the_loop_ends_are_answered(client):
    client._running = True
    threading.Timer(0.05, client._fail_pending_sends).start()

    assert client.send_text("你好", "fan1", timeout=5).status == STATUS_NOT_RUNNING


def test_a_client_that_stops_while_a_send_waits_answers_it(client):
    """Even with no timeout: a send nobody will ever run must not block forever."""
    client._running = True
    threading.Timer(0.05, client.cleanup).start()

    assert client.send_text("你好", "fan1").status == STATUS_NOT_RUNNING


def test_several_queued_sends_go_out_in_order_in_one_pass(client):
    client._running = True
    order = []
    client._send_now = lambda sec_uid, text, before_enter=None: order.append(text) or reported(text, 1)
    results = []
    threads = [
        threading.Thread(target=lambda t=t: results.append(client.send_text(t, "fan1", timeout=5)))
        for t in ("一", "二", "三")
    ]
    for thread in threads:
        thread.start()
        time.sleep(0.02)
    client._run_sends()
    for thread in threads:
        thread.join(2)

    assert order == ["一", "二", "三"]
    assert [r.status for r in results] == [STATUS_OK] * 3


# ------------------------------------------------ the send-file dialog (G-12)
class _DialogChat:
    """``send_image_line``'s view of the page: a file input that opens the
    send-file dialog, which stays open until its 取消 or 发送 is clicked.
    ``set_file_raises``: the dialog opens and then the call raises."""

    def __init__(self, open_with=None, set_file_raises=False):
        self.files = [open_with] if open_with else []
        self.cancelled, self.sent, self.sets_with_dialog_open = 0, [], 0
        self.set_file_raises = set_file_raises

    def bring_to_front(self):
        pass

    def read_panel(self):
        from douyin4u.page.chat_page import Read
        return Read(True, {"items": []})

    def set_file(self, path):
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
        self.cancelled += 1
        self.files = []

    def send_file_modal(self, timeout_ms):
        self.sent.append(list(self.files))
        self.files = []


IMAGE = "/data/uploads/abc.jpg"


def test_an_image_line_closes_a_send_file_dialog_left_open_before_it_sets_its_file():
    """A send stopped on a page that was not ready left its dialog up: the
    retry never sets the file a second time into it (review 7, G-12)."""
    from douyin4u.outbound import ImageLine, send_image_line

    chat = _DialogChat(open_with=ImageLine(IMAGE))
    line = ImageLine(IMAGE)

    send_image_line(chat, line, "小明", guard=lambda: "")

    assert (chat.cancelled, chat.sets_with_dialog_open) == (1, 0) and chat.sent == [[line]]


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
