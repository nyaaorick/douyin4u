# encoding:utf-8

"""The one place douyin4u calls a Playwright page.

Everything the client does to the chat page -- run a script, click a row or
the composer, type, press a key, wait, navigate -- goes through a
``ChatPage``. That keeps three things true that used to depend on every module
remembering them:

* only the page thread touches the page: a ChatPage is built around the page
  that thread attached to, and nothing else holds that page;
* every script gets the selector table as its argument (``script_arg``) and
  answers JSON text that is parsed here, so callers deal in dicts and lists;
* a test can stand in for the page with an object shaped like Playwright's
  (tests/fakes.py), or run the real one on the fake chat page.

What a failed read *means* (skip this tick, abort a line) stays with the
caller; this module only reports it. Connecting over CDP and choosing the tab
are not page calls and stay with the client until the browser supervisor
takes them (plan step S20).
"""

import json
import logging

from douyin4u.page.scripts import (
    JS_COMPOSER_STATE,
    JS_CONVERT_VOICE,
    JS_DETECT_STATE,
    JS_READ_PANEL,
    JS_READ_ROSTER,
    JS_SCROLL_TO_NEWEST,
    script_arg,
)
from douyin4u.page.selectors import SELECTORS

logger = logging.getLogger(__name__)


class ChatPage:
    """A Playwright page, seen as Douyin's chat page. See the module docstring."""

    def __init__(self, page):
        self.raw = page

    # ------------------------------------------------------------- reads
    @property
    def url(self) -> str:
        """Where the tab is. Raises when the tab cannot be read at all."""
        return self.raw.url or ""

    def _run(self, script: str, **extra):
        return json.loads(self.raw.evaluate(script, script_arg(**extra)))

    def detect_state(self) -> dict:
        """JS_DETECT_STATE's answer. Raises when the page cannot be read."""
        return self._run(JS_DETECT_STATE)

    def read_roster(self) -> list:
        try:
            raw = self.raw.evaluate(JS_READ_ROSTER, script_arg())
        except Exception as e:
            logger.error(f"[Douyin4u] roster read failed: {e}")
            return []
        try:
            return json.loads(raw)
        except Exception as e:
            logger.error(f"[Douyin4u] roster JSON malformed: {e}")
            return []

    def read_panel(self):
        """The open panel's rows, or None when the read itself failed.

        None and "an empty panel" must stay distinguishable: every caller
        treats None as "change nothing this tick", while an empty list is a
        real answer about the page.
        """
        try:
            raw = self.raw.evaluate(JS_READ_PANEL, script_arg())
        except Exception as e:
            logger.error(f"[Douyin4u] panel read failed: {e}")
            return None
        try:
            return json.loads(raw)
        except Exception as e:
            logger.error(f"[Douyin4u] panel JSON malformed: {e}")
            return None

    def composer_state(self) -> dict:
        """What the composer holds and whether it still owns the caret.

        A failed read answers "empty, unfocused" rather than raising: every
        caller treats that as "do not send", which is the safe direction.
        """
        try:
            return self._run(JS_COMPOSER_STATE)
        except Exception:
            return {"text": "", "focused": False}

    # ----------------------------------------------------------- actions
    def convert_voice(self, server_id: str) -> str:
        """Click one voice note's 转文字; JS_CONVERT_VOICE's status. Raises
        when the script could not run."""
        return self._run(JS_CONVERT_VOICE, serverId=server_id).get("voice_convert")

    def scroll_to_newest(self) -> dict:
        """JS_SCROLL_TO_NEWEST's answer. Raises when the script could not run."""
        return self._run(JS_SCROLL_TO_NEWEST)

    def bring_to_front(self) -> None:
        """Make this the window's active tab. Never raises: whatever click
        follows is the real test of whether it worked.

        Reads (``evaluate()``) work on a background tab, but a click does not:
        "element is not visible" the moment the operator has another tab
        active in the same window (live 2026-09-16).
        """
        try:
            self.raw.bring_to_front()
        except Exception as e:
            logger.warning(f"[Douyin4u] could not bring the tab to the front: {e}")

    def click_row(self, index: int, timeout_ms: int) -> None:
        """Click roster row *index*: JS_READ_ROSTER's ``index`` counts matches
        of the same selector, which is what makes nth() click the row it
        describes. Raises when the click did not land."""
        self.raw.locator(SELECTORS["row"]).nth(index).click(timeout=timeout_ms)

    def click_composer(self, timeout_ms: int) -> None:
        """Raises when the click did not land."""
        self.raw.locator(SELECTORS["composer"]).click(timeout=timeout_ms)

    def type(self, text: str) -> None:
        self.raw.keyboard.type(text)

    def press(self, key: str) -> None:
        self.raw.keyboard.press(key)

    def wait(self, ms: int) -> None:
        """Playwright's own wait, not ``time.sleep``, so its event pump keeps
        running. Raises when the page is gone."""
        self.raw.wait_for_timeout(ms)

    def goto(self, url: str, timeout_ms: int) -> None:
        """Waited on ``"load"``: the IM widget's open WebSocket means
        ``networkidle`` never arrives. Raises on a failed navigation."""
        self.raw.goto(url, wait_until="load", timeout=timeout_ms)
