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

Every read answers a ``Read``: ``ok``, the ``value`` or the ``error``. A read
that failed never comes back as an empty answer -- an empty roster, an empty
unfocused composer -- that a caller could take for a fact about the page.
What a failed read *means* (skip this tick, abort a line) stays with the
caller; this module only reports it. Connecting over CDP and choosing the tab
are not page calls: they are the supervisor's (supervisor.py).
"""

import json
import logging
from typing import Any, NamedTuple

from douyin4u import ime
from douyin4u.humanize import (
    plan_pointer_path,
    sample_click_dwell_ms,
    sample_key_dwell_ms,
    sample_modifier_ms,
    sample_point_in,
    sample_settle_ms,
)
from douyin4u.page.scripts import (
    JS_CHECK_SELECTORS,
    JS_COMPOSER_STATE,
    JS_DETECT_STATE,
    JS_HITS,
    JS_READ_FILE_MODAL,
    JS_READ_PANEL,
    JS_READ_ROSTER,
    JS_SCROLL_TO_NEWEST,
    JS_TRANSCRIBE_ITEM,
    JS_VIEWPORT,
    JS_VOICE_NOTE,
    script_arg,
)
from douyin4u.page.selectors import HEALTH_CHECKS, SELECTORS

logger = logging.getLogger(__name__)

# After the right click on a voice note, its menu is polled for 转文字 this often, and for this long at most.
_MENU_POLL_MS = 100
_MENU_BUDGET_MS = 1500
# How often a click whose point something else lies over aims again, and the beat before it does: what
# Playwright's own click waited out (an element still animating in, a tooltip fading).
_CLICK_TRIES = 3
_CLICK_RETRY_MS = 250


class Read(NamedTuple):
    """One read of the page. ``ok`` False: the read itself failed (the script
    threw, the tab went away, the answer was not JSON), ``error`` says how,
    and ``value`` is None rather than a stand-in."""

    ok: bool
    value: Any = None
    error: str = ""


class Roster(NamedTuple):
    """JS_READ_ROSTER's answer. ``found`` counts the row elements with a
    layout; ``rows`` holds the ones whose conversation object could be read.
    The two differ when the page changed under the selectors: rows on screen,
    nothing readable in them."""

    rows: list
    found: int

    @property
    def parsed(self) -> int:
        return len(self.rows)


class ChatPage:
    """A Playwright page, seen as Douyin's chat page. See the module docstring."""

    def __init__(self, page):
        self.raw = page
        # The IME's mode as the keys pressed here left it (ime.plan_line plans each line from it).
        self.ime_mode = ime.MODE_ZH
        # The CDP session the IME's keys go through, opened on the first one.
        self._input = None
        # Where the pointer was last moved to; None until the first move, which then starts somewhere on screen.
        self._pointer = None
        # Every ms waited on this page, a send's pause and a key's dwell alike: what loop._send_pause times the
        # reads inside a send by.
        self.waited_ms = 0

    # ------------------------------------------------------------- reads
    @property
    def url(self) -> str:
        """Where the tab is. Raises when the tab cannot be read at all."""
        return self.raw.url or ""

    @property
    def closed(self) -> bool:
        """The tab is gone: closed, or its browser with it."""
        return bool(self.raw.is_closed())

    def _run(self, script: str, **extra):
        return json.loads(self.raw.evaluate(script, script_arg(**extra)))

    def _read(self, script: str, what: str) -> Read:
        try:
            raw = self.raw.evaluate(script, script_arg())
        except Exception as e:
            return Read(False, error=str(e))
        try:
            return Read(True, json.loads(raw))
        except ValueError as e:
            return Read(False, error=f"{what} answered something that is not JSON: {e}")

    def detect_state(self) -> Read:
        """JS_DETECT_STATE's answer, a dict."""
        return self._read(JS_DETECT_STATE, "the page-state script")

    def read_roster(self) -> Read:
        """The conversation list, as a ``Roster``."""
        read = self._read(JS_READ_ROSTER, "the roster script")
        if not read.ok:
            logger.error(f"[Douyin4u] roster read failed: {read.error}")
            return read
        answer = read.value if isinstance(read.value, dict) else {}
        return Read(True, Roster(list(answer.get("rows") or []), int(answer.get("found") or 0)))

    def read_panel(self) -> Read:
        """The open conversation's rows, a dict (see JS_READ_PANEL)."""
        read = self._read(JS_READ_PANEL, "the panel script")
        if not read.ok:
            logger.error(f"[Douyin4u] panel read failed: {read.error}")
        return read

    def composer_state(self) -> Read:
        """What the composer holds and whether it owns the caret, a dict."""
        return self._read(JS_COMPOSER_STATE, "the composer script")

    def check_selectors(self) -> Read:
        """JS_CHECK_SELECTORS's answer, a dict: what ``health.selector_health``
        judges."""
        try:
            raw = self.raw.evaluate(JS_CHECK_SELECTORS, script_arg(checks=HEALTH_CHECKS))
            return Read(True, json.loads(raw))
        except Exception as e:
            return Read(False, error=str(e))

    def read_file_modal(self) -> Read:
        """The send-file dialog, a dict (see JS_READ_FILE_MODAL)."""
        return self._read(JS_READ_FILE_MODAL, "the send-file dialog script")

    # ----------------------------------------------------------- actions
    def open_voice_menu(self, server_id: str) -> str:
        """Right-click the voice note *server_id* as a hand does (``_point_at``, the right button held) and wait
        for its menu to offer 转文字. The status: "menu" when it does, once; "no_menu_item" when it did not, the
        menu then closed with Escape; or, nothing pressed, why there was nothing to click (JS_VOICE_NOTE: "own",
        "already", "not_voice", "not_on_screen") or "missed" (something else lay over the point). The right click
        is the browser's own, so its contextmenu is trusted, where a scripted one was not (review 2026-11-16,
        M2). Raises when the page could not be read or pressed."""
        note = self._run(JS_VOICE_NOTE, serverId=server_id)
        if note.get("status") != "ok":
            return note.get("status") or "not_on_screen"
        rect = note["rect"]
        x, y = sample_point_in(rect)
        self._point_at(x, y, min(rect["width"], rect["height"]))
        if not self._run(JS_VOICE_NOTE, serverId=server_id, x=x, y=y).get("hit"):
            return "missed"
        self._press_button("right")
        if self.wait_until(self._transcribe_item, _MENU_BUDGET_MS, _MENU_POLL_MS):
            return "menu"
        self.press("Escape")  # no menu left open over the conversation
        return "no_menu_item"

    def click_transcribe(self) -> str:
        """Click 转文字 in the open menu, as a hand does: "clicked"; "no_menu_item" when the menu offers no single
        转文字 (撤回 and 删除 sit in the same menu); "missed" when something else lay over the point, the menu
        then closed with Escape. Raises when the page could not be read or pressed."""
        item = self._transcribe_item()
        if not item:
            return "no_menu_item"
        rect = item["rect"]
        x, y = sample_point_in(rect)
        self._point_at(x, y, min(rect["width"], rect["height"]))
        if not self._run(JS_TRANSCRIBE_ITEM, x=x, y=y).get("hit"):
            self.press("Escape")
            return "missed"
        self._press_button("left")
        return "clicked"

    def _transcribe_item(self):
        item = self._run(JS_TRANSCRIBE_ITEM)
        return item if item.get("count") == 1 else None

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
        self._click(self.raw.locator(SELECTORS["row"]).nth(index), timeout_ms)

    def click_composer(self, timeout_ms: int) -> None:
        """Raises when the click did not land."""
        self._click(self.raw.locator(SELECTORS["composer"]), timeout_ms)

    def set_file(self, path: str) -> None:
        """Hand the file at *path* to the composer's image input (the first
        file input of the page; it is hidden, so this is not a click and no
        file dialog of the system opens). Raises when it could not be set."""
        self.raw.locator(SELECTORS["file_input"]).nth(0).set_input_files(path)

    def send_file_modal(self, timeout_ms: int) -> None:
        """Click 「发送（1）」 in the send-file dialog. Raises when the click
        did not land."""
        self._click_in_file_modal(SELECTORS["file_modal_send_text"], timeout_ms)

    def cancel_file_modal(self, timeout_ms: int) -> None:
        """Click 取消 in the send-file dialog. Raises when the click did not land."""
        self._click_in_file_modal(SELECTORS["file_modal_cancel_text"], timeout_ms)

    def _click_in_file_modal(self, text: str, timeout_ms: int) -> None:
        buttons = self.raw.locator(SELECTORS["file_modal"]).locator(SELECTORS["file_modal_button"])
        self._click(buttons.filter(has_text=text).first, timeout_ms)

    # ----------------------------------------------------------- pointer
    def _click(self, locator, timeout_ms: int, button: str = "left") -> None:
        """Click *locator*'s element as a hand does (review 2026-11-16, M1): the pointer moves there from where
        it last was, along a path (humanize.plan_pointer_path), to a sampled point inside the element, settles,
        and the button is held for a sampled dwell. Playwright's own click jumped to the exact centre (a half
        pixel, in a box of odd size) and released the button the moment it was down. A point something else
        lies over (JS_HITS) is aimed at again, a beat later, ``_CLICK_TRIES`` times in all, the button never
        pressed on it. Raises when the element is not visible within *timeout_ms*, or still covered."""
        locator.wait_for(state="visible", timeout=timeout_ms)
        locator.scroll_into_view_if_needed(timeout=timeout_ms)
        for attempt in range(_CLICK_TRIES):
            if attempt:
                self.wait(_CLICK_RETRY_MS)
            box = locator.bounding_box(timeout=timeout_ms)
            if not box:
                raise RuntimeError("the element to click has no box on screen")
            x, y = sample_point_in(box)
            self._point_at(x, y, min(box["width"], box["height"]))
            if json.loads(locator.evaluate(JS_HITS, {"x": x, "y": y})):
                self._press_button(button)
                return
        raise RuntimeError(f"something else lies over the element to click at ({x}, {y})")

    def _point_at(self, x: int, y: int, size: float) -> None:
        """Move the pointer to (x, y), a target *size* px across, and let it settle there."""
        start = self._pointer or self._somewhere_on_screen()
        for wait, px, py in plan_pointer_path(start, (x, y), size):
            self.wait(wait)
            self.raw.mouse.move(px, py)
            self._pointer = (px, py)
        self.wait(sample_settle_ms())

    def _press_button(self, button: str) -> None:
        """Hold *button* down for a sampled dwell. It comes up whatever happens in between: a button the page
        saw go down and never come up would stay pressed for every move after."""
        self.raw.mouse.down(button=button)
        try:
            self.wait(sample_click_dwell_ms())
        finally:
            self.raw.mouse.up(button=button)

    def _somewhere_on_screen(self):
        """Where a pointer never moved here is taken to start: a sampled point of the viewport. The page may
        have seen it elsewhere before this tab was attached; nothing tells where."""
        try:
            size = self._run(JS_VIEWPORT)
            return sample_point_in({"x": 0, "y": 0, "width": size["width"], "height": size["height"]})
        except Exception:
            return (0, 0)

    def press(self, keys: str) -> None:
        """Press *keys* -- "Enter", or a chord such as "ControlOrMeta+KeyA" -- as a hand does: each modifier down
        a beat before the key, the key held for a sampled dwell, the modifiers up a beat after it. Playwright's
        own press releases a key the moment it is down (review 2026-11-16, M1)."""
        *modifiers, key = keys.split("+")
        keyboard = self.raw.keyboard
        held = []
        try:
            for modifier in modifiers:
                keyboard.down(modifier)
                held.append(modifier)
                self.wait(sample_modifier_ms())
            self._hold(key, sample_key_dwell_ms())
            for modifier in reversed(modifiers):
                self.wait(sample_modifier_ms())
                keyboard.up(held.pop())
        finally:
            for modifier in reversed(held):
                keyboard.up(modifier)

    def _hold(self, name: str, dwell: int) -> None:
        """Press the key *name* through Playwright and hold it *dwell* ms. It comes up whatever happens in between,
        as every key and button here does: a keydown with no keyup is no hand's."""
        self.raw.keyboard.down(name)
        try:
            self.wait(dwell)
        finally:
            self.raw.keyboard.up(name)

    def press_key(self, key: "ime.Key") -> None:
        """Press one planned key (ime.Key) with the waits humanize.time_keys gave it, all but ``after``, which is
        the caller's (the send's pause). Every event is the browser's own input, never a script's.

        A key the IME takes goes through CDP: a raw keydown the page reads as "Process" (keyCode 229) with the
        physical key's code, the composition it grows (``Input.imeSetComposition``) or the text it commits
        (``Input.insertText``, the call a real IME's commit reaches too), and after the dwell a keyup naming the
        key. Any other key is Playwright's, which names it on both. Read back on the fake page in Chrome 156:
        compositionstart at the first letter, compositionupdate, beforeinput and input (insertCompositionText)
        at each, and at the commit compositionend with the committed text. That one is untrusted: Chrome
        dispatches it from its scoped event queue, and ``Input.insertText`` commits through the same
        ImeCommitText a real IME's commit reaches (tests/test_input_shape.py).
        """
        keyboard = self.raw.keyboard
        if key.kind == ime.INSERT:
            keyboard.insert_text(key.commit)
            return
        if key.shift:
            keyboard.down("Shift")
        try:
            if key.shift:
                self.wait(key.lead)
            if key.ime:
                self._ime_key(key)
            else:
                self._hold("Shift" if key.kind == ime.TOGGLE else key.commit, key.dwell)
            if key.shift:
                self.wait(key.lag)
        finally:
            if key.shift:
                keyboard.up("Shift")
        if key.kind == ime.TOGGLE:
            self.ime_mode = ime.MODE_EN if self.ime_mode == ime.MODE_ZH else ime.MODE_ZH

    def _ime_key(self, key) -> None:
        if self._input is None:
            self._input = self.raw.context.new_cdp_session(self.raw)
        session = self._input
        name, shifted, key_code = ime.US_KEYS[key.code]
        modifiers = 8 if key.shift else 0  # CDP's Shift bit; Playwright holds the key itself
        try:
            session.send("Input.dispatchKeyEvent", {
                "type": "rawKeyDown", "key": "Process", "code": key.code, "windowsVirtualKeyCode": 229,
                "modifiers": modifiers,
            })
            try:
                if key.preedit is not None:
                    end = len(key.preedit)
                    session.send("Input.imeSetComposition", {"text": key.preedit, "selectionStart": end,
                                                             "selectionEnd": end})
                if key.commit:
                    session.send("Input.insertText", {"text": key.commit})
                self.wait(key.dwell)
            finally:
                session.send("Input.dispatchKeyEvent", {
                    "type": "keyUp", "key": shifted if key.shift else name, "code": key.code,
                    "windowsVirtualKeyCode": key_code, "modifiers": modifiers,
                })
        except Exception:
            # A session that failed (its target swapped, its connection gone) is not kept: the next key opens one.
            self._input = None
            raise

    def wait(self, ms: int) -> None:
        """Every wait on the page thread comes here: Playwright's own wait,
        not ``time.sleep``, so its event pump keeps running. Raises when the
        page is gone."""
        self.raw.wait_for_timeout(ms)
        self.waited_ms += ms

    def wait_until(self, check, budget_ms: int, interval_ms: int):
        """Ask ``check()`` now, then after every ``interval_ms`` of waiting,
        until it answers something truthy or ``budget_ms`` of waiting is
        spent. Returns its last answer.

        The budget counts the waits, not the wall clock: a check costs a
        millisecond or two against the page, and a clock that a stand-in
        page's instant waits never advance would spin a test forever.
        """
        waited = 0
        while True:
            answer = check()
            if answer or waited >= budget_ms:
                return answer
            step = min(interval_ms, budget_ms - waited)
            self.wait(step)
            waited += step

    def reload(self, timeout_ms: int) -> None:
        """Reload the tab, waited on ``"load"`` as ``goto`` is. Raises on a
        failed navigation."""
        self.raw.reload(wait_until="load", timeout=timeout_ms)

    def goto(self, url: str, timeout_ms: int) -> None:
        """Waited on ``"load"``: the IM widget's open WebSocket means
        ``networkidle`` never arrives. Raises on a failed navigation."""
        self.raw.goto(url, wait_until="load", timeout=timeout_ms)
