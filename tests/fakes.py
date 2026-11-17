# encoding:utf-8

"""Stand-ins for the Playwright page, and builders for what its scripts return.

Carried over from CowAgent's Douyin channel tests, where every one of these
knobs was added for a failure seen live; see each class for which.
"""

import json
import time

from douyin4u.outbound import LINE_NOT_SENT, LINE_SENT, LineOutcome, SendReport, reply_lines
from douyin4u.page.scripts import (
    JS_COMPOSER_STATE,
    JS_DETECT_STATE,
    JS_READ_PANEL,
    JS_READ_ROSTER,
    JS_SCROLL_TO_NEWEST,
    JS_TRANSCRIBE_ITEM,
    JS_VIEWPORT,
    JS_VOICE_NOTE,
)

CHAT_URL = "https://www.douyin.com/chat?isPopup=1"
# The debug port a test client names: the image's, never 9222 (the work
# browser's, which the never_port_9222 guard keeps every test away from).
# Nothing a test starts listens on it, and a test that dials it says so.
CDP_URL = "http://127.0.0.1:38917"
SHORT = "short1"
# Another page on the same site, where the operator may have clicked the tab to.
PROFILE_URL = "https://www.douyin.com/user/self"
# The chat page driven until 2026-09-21. See client.py's module docstring:
# nothing sent from it reached anyone.
CREATOR_CHAT_URL = "https://creator.douyin.com/creator-micro/data/following/chat"


class FakePage:
    """Stands in for a Playwright Page: mostly ``evaluate()``. Dispatches on
    which of the page scripts was passed, by identity: a substring of the
    script text would stop telling them apart as soon as they share code.

    ``active_sec_uid`` is what the real panel script reports as the
    conversation currently on screen; it defaults to the id the drain tests
    use so they read as "the expected conversation is open", and a test can
    set it to something else to simulate the operator switching
    conversations mid-read. The panel reports ``SHORT`` as that conversation's
    id, as every one of its message rows carries it.

    ``panels`` replays a sequence of panel reads, one per read, the last one
    repeating -- how a list that is still loading, or that fills in between
    two reads, is simulated.

    ``state`` and ``url`` default to a healthy, logged-in, fully loaded chat
    page so every test reads as "nothing is wrong with the browser" unless it
    says otherwise.
    """

    def __init__(self, roster=None, panel=None, active_sec_uid="fan1", panel_raises=False,
                 state=None, state_raises=False, url=CHAT_URL, goto_raises=False,
                 goto_lands_on=None, panels=None):
        self.roster = roster if roster is not None else []
        self.panel = panel if panel is not None else {"header_text": None, "items": []}
        self.panels = list(panels) if panels else None
        self.active_sec_uid = active_sec_uid
        self.panel_raises = panel_raises
        self.url = url
        # goto() lands on its target unless goto_lands_on names a redirect.
        self.goto_raises = goto_raises
        self.goto_lands_on = goto_lands_on
        self.gotos = []
        self.state = state if state is not None else {
            "challenge": False, "logged_out": False, "chat_ready": True, "ready_state": "complete",
        }
        self.state_raises = state_raises
        self.evaluated = []
        self.brought_to_front = 0
        # How often JS_SCROLL_TO_NEWEST ran; the fake list never moves.
        self.scrolled_back = 0
        # Every wait asked for, in order -- how the idle wait's own shape (one
        # long sleep vs. sliced) is asserted.
        self.waits = []
        # serverIds whose 转文字 was clicked: a right click on the note opened
        # its menu (``menu_for``), and the menu's item was clicked.
        self.voice_converts = []
        self.menu_for = None
        self.mouse = _FakeMouse(self)
        self.keyboard = _FakeKeyboard(self)
        # The click a hit test armed, landing when the mouse button comes up.
        self.armed = None

    def on_menu(self):
        """Called when a right click opens a voice note's menu: a test's hook."""

    def on_input(self):
        """Called on every key the keyboard is handed, before it acts: a test's hook."""

    def press_key(self, key):
        if key == "Escape":
            self.menu_for = None

    def _voice_note(self, arg):
        """JS_VOICE_NOTE on the panel as it stands (a sequence of panels is not moved on by it)."""
        current = self.panels[0] if self.panels else self.panel
        item = next((i for i in current.get("items") or [] if i.get("server_id") == arg["serverId"]), None)
        if item is None:
            return {"status": "not_on_screen"}
        if item.get("is_me"):
            return {"status": "own"}
        if item.get("transcript"):
            return {"status": "already"}
        if item.get("raw_type") != 17:
            return {"status": "not_voice"}
        if "x" in arg:
            self.armed = lambda button: button == "right" and self._open_menu(arg["serverId"])
        return {"status": "ok", "rect": {"x": 300.0, "y": 300.0, "width": 80.0, "height": 30.0}, "hit": True}

    def _open_menu(self, server_id):
        self.menu_for = server_id
        self.on_menu()

    def _transcribe_item(self, arg):
        if self.menu_for is None:
            return {"count": 0}
        if "x" in arg:
            def pick(button, server_id=self.menu_for):
                self.menu_for = None
                self.voice_converts.append(server_id)
            self.armed = pick
        return {"count": 1, "rect": {"x": 310.0, "y": 340.0, "width": 60.0, "height": 24.0}, "hit": True}

    def bring_to_front(self):
        self.brought_to_front += 1

    def is_closed(self):
        return False

    def wait_for_timeout(self, ms):
        self.waits.append(ms)

    def goto(self, url, wait_until=None, timeout=None):
        self.gotos.append((url, wait_until))
        if self.goto_raises:
            raise RuntimeError("net::ERR_TIMED_OUT")
        self.url = self.goto_lands_on or url

    def evaluate(self, js, *args, **kwargs):
        self.evaluated.append(js)
        if js is JS_VOICE_NOTE:
            return json.dumps(self._voice_note(args[0]))
        if js is JS_TRANSCRIBE_ITEM:
            return json.dumps(self._transcribe_item(args[0]))
        if js is JS_VIEWPORT:
            return json.dumps({"width": 1280, "height": 800})
        if js is JS_SCROLL_TO_NEWEST:
            self.scrolled_back += 1
            return json.dumps({"scrolled_back": True, "before": 1400})
        if js is JS_DETECT_STATE:
            if self.state_raises:
                raise RuntimeError("page went away mid-read")
            # The conversation the page has open, as the panel reports it.
            return json.dumps({"open_sec_uid": self.active_sec_uid, **self.state})
        if js is JS_READ_PANEL:
            if self.panel_raises:
                raise RuntimeError("page went away mid-read")
            if self.panels:
                current = self.panels.pop(0) if len(self.panels) > 1 else self.panels[0]
            else:
                current = self.panel
            payload = dict(current)
            payload.setdefault("active_sec_uid", self.active_sec_uid)
            payload.setdefault("active_short_id", SHORT)
            return json.dumps(payload)
        if js is JS_READ_ROSTER:
            return json.dumps({"found": len(self.roster), "rows": self.roster})
        raise AssertionError("evaluate() was given a script the fake does not know")


class ClickablePage(FakePage):
    """FakePage whose roster rows can be clicked open.

    A click on row *index* opens that row's conversation; the page shows it
    once ``switch_after_ms`` of waiting has passed since the click, which is
    how a panel slower than a fixed wait is simulated. The roster's
    ``is_active`` follows whichever conversation is open. ``clicked`` lists
    the conversations clicked, in order.
    """

    def __init__(self, *args, switch_after_ms=0, **kwargs):
        super().__init__(*args, **kwargs)
        self.switch_after_ms = switch_after_ms
        self.clicked = []
        self.waits_at_click = None
        self._switching = None  # [sec_uid, ms waited since its click]

    def locator(self, selector):
        return _FakeRows(self)

    def click_row(self, index):
        target = next(r for r in self.roster if r.get("index") == index)
        self.clicked.append(target["sec_uid"])
        # Where the waits stood when the click landed: the pointer's own come before it.
        self.waits_at_click = len(self.waits)
        self._switching = [target["sec_uid"], 0]
        self._switch_if_due()

    def wait_for_timeout(self, ms):
        super().wait_for_timeout(ms)
        if self._switching is not None:
            self._switching[1] += ms
            self._switch_if_due()

    def _switch_if_due(self):
        if self._switching is not None and self._switching[1] >= self.switch_after_ms:
            self.active_sec_uid = self._switching[0]
            self._switching = None

    def evaluate(self, js, *args, **kwargs):
        if js is JS_READ_ROSTER:
            self.evaluated.append(js)
            rows = [dict(r, is_active=r.get("sec_uid") == self.active_sec_uid) for r in self.roster]
            return json.dumps({"found": len(rows), "rows": rows})
        return super().evaluate(js, *args, **kwargs)


_MODIFIERS = ("Shift", "Control", "Meta", "Alt", "ControlOrMeta")


class _FakeKeyboard:
    """Playwright's keyboard, as far as the send path uses it. A key acts when it comes up, so the dwell between is
    the page's wait before it; one pressed with a modifier other than Shift is a chord (select-all) and types
    nothing."""

    def __init__(self, page):
        self._page = page
        self._held = set()

    def down(self, key):
        self._page.on_input()
        if key in _MODIFIERS:
            self._held.add(key)

    def up(self, key):
        if key in _MODIFIERS:
            self._held.discard(key)
        elif not self._held - {"Shift"}:
            self._page.press_key(key)

    def insert_text(self, text):
        self._page.on_input()
        self._page._type_char(text)


class _FakeInputSession:
    """The CDP session the IME's keys go through: a composition shows in the composer that holds the caret until
    a commit puts its text there for good."""

    def __init__(self, page):
        self._page = page

    def send(self, method, params=None):
        params = params or {}
        if method == "Input.dispatchKeyEvent" and params.get("type") == "rawKeyDown":
            self._page.on_input()
        elif method == "Input.imeSetComposition":
            self._page.preedit = params["text"] if self._page.focused else ""
        elif method == "Input.insertText":
            self._page.preedit = ""
            self._page._type_char(params["text"])


class _FakeContext:
    def __init__(self, page):
        self._page = page

    def new_cdp_session(self, page):
        return _FakeInputSession(self._page)


class _FakeLocator:
    """A locator the send path clicks: a box to aim at, and a hit test that passes and arms the click, which
    lands (``on_click()``) when the mouse button comes up. Which element it was is irrelevant here, only whether
    the click landed and where the caret ended up."""

    BOX = {"x": 100.0, "y": 100.0, "width": 200.0, "height": 40.0}

    def __init__(self, page, on_click):
        self._page = page
        self._on_click = on_click

    def nth(self, index):
        return self

    @property
    def first(self):
        return self

    def locator(self, selector):
        return self

    def filter(self, **kwargs):
        return self

    def wait_for(self, state=None, timeout=None):
        pass

    def scroll_into_view_if_needed(self, timeout=None):
        pass

    def bounding_box(self, timeout=None):
        return dict(self.BOX)

    def evaluate(self, js, arg=None):
        self._page.armed = lambda button: self._on_click()
        return "true"


class _FakeRows(_FakeLocator):
    """The roster's rows: row *index* opens its conversation when clicked (ClickablePage.click_row)."""

    def __init__(self, page):
        super().__init__(page, on_click=None)

    def nth(self, index):
        return _FakeLocator(self._page, on_click=lambda: self._page.click_row(index))


class _FakeMouse:
    """Playwright's mouse: where it moved, and each button that went down; a click lands on the locator whose hit
    test armed it as the button comes up."""

    def __init__(self, page):
        self._page = page
        self.moves = []
        self.presses = []

    def move(self, x, y):
        self.moves.append((x, y))

    def down(self, button="left"):
        self.presses.append(button)

    def up(self, button="left"):
        target, self._page.armed = self._page.armed, None
        if target is not None:
            target(button)


class FakeSendPage(FakePage):
    """FakePage plus the parts of the page the typing path touches: a composer
    that only accepts keystrokes while it holds the caret, and a panel that
    grows one of the account's own bubbles when Enter actually sends.

    Three knobs, one per failure mode the send path has to survive:

    ``focus_after_click=False`` -- the click lands but the caret goes
    somewhere else, so every keystroke would be typed into the page at large.
    ``steal_focus_after=N`` -- the caret is lost after N characters, leaving a
    half-typed box: what a reply truncated to its opening words looks like
    from this side (seen live 2026-09-17).
    ``enter_behaviour`` -- ``"send"`` delivers and clears; ``"empty_only"``
    clears the box without delivering anything, which is the case an
    empty-composer check alone cannot tell from success; ``"keep"`` leaves the
    text sitting there, the case of a send the page refused.

    ``ack=True`` gives a delivered bubble its ids at once (the next sequence),
    as the server does a moment later; by default it keeps none, like a
    bubble still sending.
    """

    def __init__(self, *args, focus_after_click=True, steal_focus_after=None,
                 enter_behaviour="send", ack=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.composer = ""
        self.focused = False
        self.focus_after_click = focus_after_click
        self.steal_focus_after = steal_focus_after
        self.enter_behaviour = enter_behaviour
        self.ack = ack
        self.typed = []
        self.delivered = []
        # A composition not committed yet: shown in the composer, not typed.
        self.preedit = ""
        self.keyboard = _FakeKeyboard(self)
        self.context = _FakeContext(self)

    def locator(self, selector):
        return _FakeLocator(self, on_click=lambda: self.click_element())

    def click_element(self):
        self.focused = self.focus_after_click

    def press_key(self, key):
        if key == "Escape":
            super().press_key(key)
        elif key == "Backspace":
            self.composer = ""
        elif key == "Enter":
            if self.enter_behaviour == "keep":
                return
            if self.enter_behaviour == "send":
                self.deliver(self.composer)
            self.composer = ""
        else:
            self._type_char(key)

    def _type_char(self, char):
        """Text a key typed or an IME committed (a whole chunk at once). Keystrokes go wherever the caret is; a
        composer that does not have it simply never sees them."""
        if not self.focused:
            return
        self.composer += char
        self.typed.append(char)
        if self.steal_focus_after is not None and len("".join(self.typed)) >= self.steal_focus_after:
            self.focused = False

    def deliver(self, text):
        """Put *text* on the panel as one of the account's own bubbles."""
        self.delivered.append(text)
        items = self.panel.setdefault("items", [])
        seq = self.next_seq() if self.ack else None
        items.append({
            "index": len(items), "raw_type": 7, "is_me": True, "text": text, "transcript": "",
            "server_id": f"own{seq}" if self.ack else "", "seq": str(seq) if self.ack else "",
            "created_at_ms": now_ms() if self.ack else None, "short_id": SHORT,
        })

    def next_seq(self):
        """The sequence the next message on the panel gets."""
        seqs = [int(i["seq"]) for i in self.panel.get("items", []) if str(i.get("seq") or "").isdigit()]
        return max(seqs, default=0) + 1

    def evaluate(self, js, *args, **kwargs):
        if js is JS_COMPOSER_STATE:
            self.evaluated.append(js)
            return json.dumps({"text": self.composer + self.preedit, "focused": self.focused})
        return super().evaluate(js, *args, **kwargs)


class RecordingSink:
    """A host's sink, in memory: what it was given, and the positions it keeps.

    ``delivered`` is every message it took, oldest first, until ``drained``
    takes them. A raise (``fail``) stores nothing and moves no position, as
    the sink's promise is."""

    def __init__(self, positions=None, fail=False):
        self.positions = dict(positions or {})
        self.fail = fail
        self.calls = []
        self.rosters = []
        self.delivered = []

    def position(self, sec_uid):
        return self.positions.get(sec_uid)

    def on_roster(self, contacts):
        self.calls.append(("roster", [c["sec_uid"] for c in contacts]))
        self.rosters.append(contacts)
        if self.fail == "roster":
            raise RuntimeError("the index cannot be written")

    def on_messages(self, sec_uid, messages, position):
        self.calls.append(("messages", sec_uid, [m.id for m in messages], position))
        if self.fail == "messages":
            raise RuntimeError("the index cannot be written")
        self.delivered.extend(messages)
        self.positions[sec_uid] = position


# ------------------------------------------------------------------ builders
def row(sec_uid, last_seq=None, last_text="t", last_kind="text", last_is_me=False, last_at_ms=None, **kw):
    """One roster row as JS_READ_ROSTER reports it. With *last_seq*, the row
    carries its newest message (``last``) the way a panel row carries one."""
    out = {"sec_uid": sec_uid, "is_group": False, "is_stranger": False, "nickname": "n"}
    if last_seq is not None and str(last_seq):
        (out["last"],) = msg_rows(int(last_seq), last_text, is_me=last_is_me, kind=last_kind,
                                  server_id=f"{sec_uid}-{last_seq}", created_at_ms=last_at_ms)
    out.update(kw)
    return out


def now_ms():
    return int(time.time() * 1000)


# Douyin's own number for each kind of message (measured 2026-11-16).
RAW_TYPES = {"text": 7, "voice": 17, "image": 27}


def msg_rows(seq, text="t", is_me=False, kind="text", short_id=SHORT, server_id=None, created_at_ms=None,
             content=None):
    """One message as JS_READ_PANEL reports it: a row per message bubble.
    A voice note's *text* is its transcript on screen."""
    ids = {
        "server_id": server_id or f"sid{seq}",
        "seq": str(seq),
        "created_at_ms": now_ms() if created_at_ms is None else created_at_ms,
        "short_id": short_id,
    }
    return [{"index": 0, "raw_type": RAW_TYPES.get(kind), "is_me": is_me,
             "text": text if kind == "text" else None,
             "transcript": text if kind == "voice" else "", "content": content, **ids}]


def panel(*messages):
    return {"header_text": "小明", "items": [r for message in messages for r in message]}


def confirmed(line, before_enter=None, guard=None):
    """A line the page confirmed: what a stand-in ``_type_and_send_line``
    answers when every line goes out."""
    return LineOutcome(line, LINE_SENT, entered=True)


def reported(text, sent):
    """A stand-in ``_send_now``'s report: the first *sent* lines of *text*
    confirmed, and the next one, if any, not sent."""
    report = SendReport(reply_lines(text))
    report.outcomes = [confirmed(line) for line in report.lines[:sent]]
    if sent < len(report.lines):
        report.outcomes.append(LineOutcome(report.lines[sent], LINE_NOT_SENT, "composer_click_failed"))
    return report


def outcomes(result) -> list:
    """Each attempted line's outcome in a send's result, in order."""
    return [line.outcome for line in result.lines]


def drained(client) -> list:
    """Every message the client has handed its sink since the last call, oldest first."""
    out, client._sink.delivered = client._sink.delivered, []
    return out


def drain(client, sec_uid="fan1"):
    """Drain *sec_uid*'s open panel once: ``(handed_out, trusted)``."""
    trusted = client._drain_open_panel(sec_uid, [row(sec_uid)])
    return drained(client), trusted
