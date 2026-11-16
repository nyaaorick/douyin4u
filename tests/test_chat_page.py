# encoding:utf-8

"""ChatPage's own logic: what it adds on top of the page it wraps.

The page calls themselves are run for real on the fake page in Chromium
(test_page_scripts.py); here the page is a stand-in, so what is under test is
only ChatPage's bookkeeping.
"""

from douyin4u.page.chat_page import ChatPage
from fakes import FakePage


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
