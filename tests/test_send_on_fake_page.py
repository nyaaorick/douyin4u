# encoding:utf-8

"""The send steps that press real keys, on the fake chat page in Chromium.

Key handling is the browser's, not the page's: what a chord does in a
contenteditable depends on the platform Chromium runs on, so a stand-in page
cannot say whether a step works. These skip unless ``DOUYIN4U_TEST_CHROME``
names a browser binary.
"""

import json

import pytest

from douyin4u.outbound import clear_composer
from douyin4u.page.chat_page import ChatPage

COMPOSER = '[data-e2e="msg-input"] [contenteditable="true"]'
SCENARIO = {"conversations": [{"secUid": "fan1", "shortId": "1", "messages": [{"text": "在吗"}]}],
            "active": "fan1"}


@pytest.fixture
def chat(fake_page):
    fake_page.evaluate("s => window.__fake.load(s)", SCENARIO)
    return ChatPage(fake_page)


def _composer(page):
    return json.loads(page.evaluate("() => window.__fake.state()"))["composer"]


@pytest.mark.xfail(strict=True, reason="red: Control+A is not select-all on macOS")
def test_clearing_the_composer_empties_it_whatever_the_platform(chat, fake_page):
    """Control+A selects all on Linux and Windows; on macOS it moves the caret
    to the start of the line, and the Backspace after it deletes nothing."""
    fake_page.click(COMPOSER)
    fake_page.keyboard.type("上一行没发出去")

    clear_composer(chat)

    assert _composer(fake_page) == ""
