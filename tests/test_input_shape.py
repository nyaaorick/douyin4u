# encoding:utf-8

"""What a reply looks like to the page it is typed into (S27; review 2026-11-16, F15 and F32).

One two-line reply of Chinese and ASCII is sent through the real send path (``outbound.send_reply``, the real
``ChatPage``) into the fake chat page in Chromium, and every input event the page saw is read back from it: what
the page's own telemetry could collect. A risk-control system logged a test account out for a typing-timing
signature alone (2026-09-15), so the shape is asserted on what arrived, not on what the client meant to send.

The waits between keys go through the send's ``pause``, shortened here so the test is quick; the dwell of a key or
a button and the steps of a pointer path are the page's own and run at full length. Skips unless
``DOUYIN4U_TEST_CHROME`` names a browser binary.
"""

import json
import math
import random
import time

import pytest

from douyin4u.outbound import LINE_SENT, send_line, send_reply
from douyin4u.page.chat_page import ChatPage

FAN, OTHER = "fan1", "fan2"
LINES = ["在的，明天下午见", "OK呀，3点见 bye"]
SCENARIO = {
    "conversations": [
        {"secUid": FAN, "nickname": "小明", "shortId": "1", "messages": [{"text": "明天有空吗", "createdAt": 1000}]},
        {"secUid": OTHER, "nickname": "小红", "shortId": "2", "messages": [{"text": "hi", "createdAt": 2000}]},
    ],
    "active": OTHER,
}



def _is_han(char):
    return "一" <= char <= "鿿"


@pytest.fixture(scope="module")
def sent(chromium, fake_site):
    """The reply, sent once for the module: ``(report, events, boxes, messages)``. ``boxes`` are the rows' and
    the composer's boxes before the send, ``messages`` the target conversation's as the fake server holds them."""
    context = chromium.new_context(viewport={"width": 1280, "height": 800})
    page = context.new_page()
    page.goto(f"{fake_site}/chat")
    page.evaluate("s => window.__fake.load(s)", SCENARIO)
    page.evaluate("() => window.__fake.clearInputEvents()")
    chat = ChatPage(page)
    rows = chat.read_roster().value.rows
    boxes = {r["sec_uid"]: page.locator('[data-e2e="conversation-item"]').nth(r["index"]).bounding_box()
             for r in rows}
    boxes["composer"] = None

    def fast(ms):
        chat.wait(min(ms, 20))

    def open_conversation(index, sec_uid):
        chat.click_row(index, timeout_ms=8000)
        shown = chat.wait_until(lambda: chat.read_panel().value.get("active_sec_uid") == sec_uid, 3000, 100)
        boxes["composer"] = page.locator('[data-e2e="msg-input"] [contenteditable="true"]').bounding_box()
        return shown

    random.seed(27)  # the sampled points and paths, so an assertion about one never rests on a lucky draw
    report = send_reply(chat, FAN, "\n".join(LINES), open_conversation=open_conversation,
                        type_line=lambda line, commit, guard=None: send_line(chat, line, commit, guard, pause=fast),
                        notify_sent=lambda sec_uid, line: None, pause=fast)
    events = json.loads(page.evaluate("() => window.__fake.inputEvents()"))
    state = json.loads(page.evaluate("() => window.__fake.state()"))
    messages = next(c for c in state["conversations"] if c["secUid"] == FAN)["messages"]
    yield report, events, boxes, messages
    context.close()


def _of(events, *types):
    return [e for e in events if e["type"] in types]


def _compositions(events):
    """Each composition session: the events from the keydown that opened it to its compositionend."""
    sessions, current, opener = [], None, None
    for e in events:
        if e["type"] == "keydown":
            opener = e
        if e["type"] == "compositionstart":
            current = [opener] if opener is not None else []
        if current is not None:
            if e is not current[0]:
                current.append(e)
            if e["type"] == "compositionend":
                sessions.append(current)
                current = None
    return sessions


def _clicks(events):
    """Each mouse press: ``(moves since the last release, mousedown, mouseup, pointerdown)``."""
    out, moves, down, pointer = [], [], None, None
    for e in events:
        if e["type"] == "mousemove":
            moves.append(e)
        elif e["type"] == "pointerdown":
            pointer = e
        elif e["type"] == "mousedown":
            down = e
        elif e["type"] == "mouseup" and down is not None:
            out.append((moves, down, e, pointer))
            moves, down, pointer = [], None, None
    return out


def test_the_reply_goes_out_line_for_line_exactly_as_written(sent):
    report, _events, _boxes, messages = sent

    assert [o.outcome for o in report.outcomes] == [LINE_SENT, LINE_SENT]
    assert [m["text"] for m in messages if m["fromMe"]] == LINES


def test_every_input_event_is_trusted_but_the_compositionend_chrome_dispatches_itself(sent):
    """Chrome dispatches compositionend through its scoped event queue, which leaves it untrusted; Input.insertText
    commits through the same ImeCommitText call a real IME's commit takes, so a real IME's compositionend reads the
    same. Every other event is the browser's own input, never a script's."""
    _report, events, _boxes, _messages = sent

    assert events
    assert [e for e in events if not e["trusted"] and e["type"] != "compositionend"] == []


def test_each_han_character_arrives_with_pinyin_key_presses_and_a_composition(sent):
    """A pinyin IME: keydowns the page reads as "Process" (keyCode 229) for the letters and the key that commits,
    keyups with the letter itself, and compositionstart / compositionupdate / compositionend around 1-4
    characters at a time."""
    _report, events, _boxes, _messages = sent
    han = sum(1 for line in LINES for char in line if _is_han(char))
    sessions = _compositions(events)

    committed = "".join(s[-1]["data"] for s in sessions)
    assert committed == "".join(char for line in LINES for char in line if _is_han(char))
    for session in sessions:
        text = session[-1]["data"]
        assert 1 <= len(text) <= 4 and all(_is_han(c) for c in text)
        process = [e for e in session if e["type"] == "keydown" and (e["key"], e["key_code"]) == ("Process", 229)]
        letters = [e for e in session if e["type"] == "keyup" and len(e["key"] or "") == 1 and e["key"].isalpha()]
        # At least one pinyin letter per character, and the key that commits.
        assert len(process) >= len(text) + 1 and len(letters) >= len(text)
        assert [e["data"] for e in session if e["type"] == "compositionupdate"][-1] == text
    process_per_char = len([e for e in events if e["type"] == "keydown" and e["key_code"] == 229]) / han
    assert process_per_char >= 1.5
    assert len(_of(events, "compositionstart", "compositionupdate", "compositionend")) / han >= 1.5


def test_ascii_arrives_as_real_keys_and_a_capital_with_shift_held(sent):
    _report, events, _boxes, _messages = sent
    downs = [e for e in _of(events, "keydown") if e["key"] in ("O", "K", "b", "y", "e", "3", " ")]

    assert [e["key"] for e in downs] == ["O", "K", "3", " ", "b", "y", "e"]
    assert all(e["shift"] for e in downs if e["key"] in "OK") and not any(e["shift"] for e in downs if e["key"] in "bye")


def test_every_key_is_held_down_for_a_sampled_dwell(sent):
    _report, events, _boxes, _messages = sent
    held, pending = [], {}
    for e in _of(events, "keydown", "keyup"):
        if e["type"] == "keydown":
            pending.setdefault(e["code"], e["t"])
        elif e["code"] in pending:
            held.append(e["t"] - pending.pop(e["code"]))

    assert len(held) >= 20 and pending == {}
    assert min(held) >= 30
    assert len({round(ms) for ms in held}) > len(held) / 3


def test_a_click_lands_off_centre_in_whole_pixels_after_a_curved_pointer_path(sent):
    _report, events, boxes, _messages = sent
    clicks = _clicks(events)

    assert {down["on"] for _moves, down, _up, _pointer in clicks} == {"row", "composer"}
    for moves, down, _up, pointer in clicks:
        box = boxes[FAN] if down["on"] == "row" else boxes["composer"]
        assert len(moves) >= 3
        assert (moves[-1]["x"], moves[-1]["y"]) == (down["x"], down["y"])
        assert pointer["x"] == int(pointer["x"]) and pointer["y"] == int(pointer["y"])
        assert box["x"] <= down["x"] <= box["x"] + box["width"] and box["y"] <= down["y"] <= box["y"] + box["height"]
        centre = (box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        assert (down["x"], down["y"]) != centre
        # A hand's speed: the path takes its time, and no step jumps.
        assert down["t"] - moves[0]["t"] >= 100
        for a, b in zip(moves, moves[1:]):
            assert math.dist((a["x"], a["y"]), (b["x"], b["y"])) / max(b["t"] - a["t"], 1) < 8
        # Not a ruler line: some step sits off the straight line from the path's start to the click.
        (x0, y0), (x1, y1) = (moves[0]["x"], moves[0]["y"]), (down["x"], down["y"])
        chord = math.dist((x0, y0), (x1, y1))
        if chord > 80:
            off = max(abs((x1 - x0) * (y0 - m["y"]) - (x0 - m["x"]) * (y1 - y0)) / chord for m in moves)
            assert off >= 2


def test_a_mouse_button_is_held_down_for_a_sampled_dwell(sent):
    _report, events, _boxes, _messages = sent

    assert all(up["t"] - down["t"] >= 40 for _moves, down, up, _pointer in _clicks(events))


def test_the_pointer_starts_each_path_where_the_last_click_left_it(sent):
    _report, events, _boxes, _messages = sent
    (_, first, _, _), (moves, second, _, _) = _clicks(events)[:2]

    start = (moves[0]["x"], moves[0]["y"])
    assert math.dist(start, (first["x"], first["y"])) < math.dist((first["x"], first["y"]),
                                                                  (second["x"], second["y"])) / 2


def test_the_composer_is_clicked_once_for_a_two_line_reply(sent):
    """After Enter the caret stays in the composer, so a person types the next line without clicking it again."""
    _report, events, _boxes, _messages = sent

    assert [e["on"] for e in _of(events, "click")] == ["row", "composer"]


# ---------------------------------------------------------------- 转文字 (F33)
F33 = "S27/F33: 转文字 is a scripted contextmenu and a scripted click, at once, on the account's own notes too"
VOICE = {
    "conversations": [{"secUid": FAN, "nickname": "小明", "shortId": "1", "messages": [
        {"text": "在吗"},
        {"type": 17, "fromMe": True, "transcript": "我自己说的"},
        {"type": 17, "transcript": "听得到吗"},
    ]}],
    "active": FAN,
}


@pytest.mark.xfail(strict=True, reason=F33)
def test_a_fans_voice_note_is_transcribed_with_a_real_right_click_and_click_after_a_delay_never_an_own_one(
        fake_page, fake_site, monkeypatch):
    """The page thread reads the open conversation as it does between ticks; the fan's note is held for its
    transcript, which takes the bubble's menu: a right click a human delay after the note was first seen, a look
    at the menu, a click on 转文字. The account's own note is handed out at once, untouched."""
    import douyin4u.inbound as inbound
    from douyin4u import Douyin
    from fakes import CDP_URL, drained, tracked

    monkeypatch.setattr(inbound, "sample_voice_delay_ms", lambda rng=None: 600, raising=False)
    fake_page.evaluate("s => window.__fake.load(s)", VOICE)
    dy = Douyin(CDP_URL, chat_url=f"{fake_site}/chat")
    dy._page = fake_page
    dy.enable_receiving_msg()
    dy._marks.advance(FAN, tracked(1))
    roster = dy._chat.read_roster().value.rows
    fake_page.evaluate("() => window.__fake.clearInputEvents()")
    first_seen = fake_page.evaluate("() => performance.now()")

    out, deadline = [], time.monotonic() + 15
    while time.monotonic() < deadline and not any(m.type == "voice" and not m.is_self for m in out):
        dy._drain_open_panel(FAN, roster)
        out += drained(dy)
        fake_page.wait_for_timeout(100)
    events = json.loads(fake_page.evaluate("() => window.__fake.inputEvents()"))

    own = next(m for m in out if m.is_self)
    fan = next(m for m in out if not m.is_self)
    assert (own.type, own.content, fan.type, fan.content) == ("voice", None, "voice", "听得到吗")
    menus = _of(events, "contextmenu")
    picks = [e for e in _of(events, "click") if e["on"] == "menu:转文字"]
    assert [(e["on"], e["server_id"], e["trusted"]) for e in menus] == [("voice", fan.id, True)]
    assert [e["trusted"] for e in picks] == [True]
    assert menus[0]["t"] - first_seen >= 600
    assert picks[0]["t"] - menus[0]["t"] >= 200
    clicks = _clicks(events)
    assert [down["button"] for _moves, down, _up, _pointer in clicks] == [2, 0]
    assert all(len(moves) >= 3 and up["t"] - down["t"] >= 40 for moves, down, up, _pointer in clicks)
