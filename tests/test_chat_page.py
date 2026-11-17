# encoding:utf-8

"""ChatPage's own logic: what it adds on top of the page it wraps.

The page calls themselves are run for real on the fake page in Chromium
(test_page_scripts.py); here the page is a stand-in, so what is under test is
only ChatPage's bookkeeping.
"""

import pytest

from douyin4u.page.chat_page import ChatPage
from fakes import FakePage, FakeSendPage


def test_wait_until_stops_at_the_first_truthy_answer():
    page = FakePage()
    answers = iter([False, False, "yes", "never asked"])

    assert ChatPage(page).wait_until(lambda: next(answers), 1000, 100) == "yes"
    assert page.waits == [100, 100]


def test_wait_until_returns_the_last_answer_once_the_budget_is_spent():
    page = FakePage()
    asked = []

    answer = ChatPage(page).wait_until(lambda: asked.append(1) or 0, 250, 100)

    # Asked at 0, 100, 200 and 250 of waiting; the last step is cut to fit.
    assert answer == 0
    assert (len(asked), page.waits) == (4, [100, 100, 50])


def test_wait_until_asks_once_with_no_budget():
    page = FakePage()

    assert ChatPage(page).wait_until(lambda: False, 0, 100) is False
    assert page.waits == []


# ------------------------------------------------- input that fails partway (S27)
SAFE = "S27: input left held, a dead IME session kept, or a covered click not tried again"


class _Covered:
    """A locator whose point is covered for its first *misses* hit tests."""

    def __init__(self, inner, misses):
        self._inner, self.misses, self.tests = inner, misses, 0

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def evaluate(self, js, arg=None):
        self.tests += 1
        if self.tests <= self.misses:
            return "false"
        return self._inner.evaluate(js, arg)


@pytest.mark.xfail(strict=True, reason=SAFE)
def test_a_pointer_already_on_its_target_is_not_moved():
    from douyin4u.humanize import plan_pointer_path

    assert plan_pointer_path((300, 200), (300, 200), 40) == []


@pytest.mark.xfail(strict=True, reason=SAFE)
def test_a_click_whose_point_is_covered_for_a_moment_is_tried_again_and_lands():
    """Playwright's own click waited out a covered element; this one aims again rather than failing at once."""
    page = FakeSendPage()
    covered = _Covered(page.locator("composer"), misses=1)
    page.locator = lambda selector: covered

    ChatPage(page).click_composer(timeout_ms=8000)

    assert page.focused is True and covered.tests == 2 and page.mouse.presses == ["left"]


def test_a_click_still_covered_after_its_tries_raises_with_no_button_pressed():
    page = FakeSendPage()
    page.locator = lambda selector, inner=page.locator("composer"): _Covered(inner, misses=99)

    with pytest.raises(RuntimeError, match="lies over"):
        ChatPage(page).click_composer(timeout_ms=8000)
    assert page.mouse.presses == [] and page.focused is False


@pytest.mark.xfail(strict=True, reason=SAFE)
def test_a_key_whose_ime_call_fails_is_still_released_and_shift_with_it():
    """A keydown the page saw with no keyup, or Shift left held for every key after, is no hand's."""
    from douyin4u import ime

    page = FakeSendPage(focus_after_click=True)
    page.focused = True
    sent = []

    class Failing:
        def send(self, method, params=None):
            sent.append((method, (params or {}).get("type")))
            if method == "Input.insertText":
                raise RuntimeError("Target closed")

    page.context.new_cdp_session = lambda target: Failing()
    chat = ChatPage(page)

    with pytest.raises(RuntimeError):
        chat.press_key(ime.Key(ime.KEY, "Slash", shift=True, ime=True, commit="？", dwell=90, lead=60, lag=60))

    assert sent[-1] == ("Input.dispatchKeyEvent", "keyUp")
    assert page.keyboard._held == set()


@pytest.mark.xfail(strict=True, reason=SAFE)
def test_an_ime_session_that_failed_is_opened_anew_for_the_next_key():
    from douyin4u import ime

    page = FakeSendPage()
    page.focused = True
    opened = []
    real = page.context.new_cdp_session

    def new_session(target):
        session = real(target)
        if not opened:
            session.send = lambda method, params=None: (_ for _ in ()).throw(RuntimeError("Session closed"))
        opened.append(session)
        return session

    page.context.new_cdp_session = new_session
    chat = ChatPage(page)
    letter = ime.Key(ime.LETTER, "KeyN", ime=True, preedit="n", dwell=90)

    with pytest.raises(RuntimeError):
        chat.press_key(letter)
    chat.press_key(letter)

    assert len(opened) == 2 and page.preedit == "n"


@pytest.mark.xfail(strict=True, reason=SAFE)
def test_a_mouse_button_is_released_even_when_its_hold_fails():
    page = FakeSendPage()
    released = []
    page.mouse.up = lambda button="left": released.append(button)

    def gone(ms):
        raise RuntimeError("Target closed")

    chat = ChatPage(page)
    page.wait_for_timeout = gone

    with pytest.raises(RuntimeError):
        chat._press_button("right")
    assert released == ["right"]
