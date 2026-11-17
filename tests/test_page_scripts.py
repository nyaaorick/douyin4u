# encoding:utf-8

"""The page scripts themselves, run in a real Chromium against the fake page.

Every other test feeds the client what a script *would* return. These run
each script in douyin4u/page/scripts.py on tests/fake_douyin/page.html, which
carries the page's hooks, class names and fiber props, so a script that stops
matching the page it was written for fails here and not only on the live
account. They skip unless ``DOUYIN4U_TEST_CHROME`` names a browser binary.
"""

import json

import pytest

from douyin4u.client import Douyin
from fake_douyin import fake_image
from fakes import CDP_URL, RecordingSink
from douyin4u.ingest import read_panel_messages
from douyin4u.page.chat_page import ChatPage
from douyin4u.page.scripts import (
    JS_COMPOSER_STATE,
    JS_DETECT_STATE,
    JS_READ_FILE_MODAL,
    JS_READ_PANEL,
    JS_READ_ROSTER,
    JS_SCROLL_TO_NEWEST,
    JS_TRANSCRIBE_ITEM,
    JS_VOICE_NOTE,
    script_arg,
)

T0 = 1_789_000_000_000
COMPOSER = '[data-e2e="msg-input"] [contenteditable="true"]'

SCENARIO = {
    "conversations": [
        {
            "secUid": "MS4wfan1", "nickname": "小明", "shortId": "7001", "firstSeq": 59,
            "messages": [
                {"text": "在吗", "createdAt": T0},
                {"text": "我在的", "fromMe": True, "createdAt": T0 + 1000},
                {"type": 17, "transcript": "语音内容", "createdAt": T0 + 2000},
                {"type": 27, "createdAt": T0 + 3000},
            ],
        },
        {
            "secUid": "MS4wfan2", "nickname": "小红", "shortId": "7002", "stranger": True,
            "messages": [{"text": "hi", "createdAt": T0 + 5000}],
        },
        {
            "secUid": "group1", "nickname": "群", "shortId": "7003", "type": 2,
            "messages": [{"text": "群消息", "createdAt": T0 - 1000}],
        },
    ],
    "active": "MS4wfan1",
}


def run(page, script, **extra):
    return json.loads(page.evaluate(script, script_arg(**extra)))


def load(page, scenario=None, **config):
    for key, value in config.items():
        page.evaluate("([k, v]) => { window.__fake.config[k] = v; }", [key, value])
    page.evaluate("s => window.__fake.load(s)", scenario or SCENARIO)


def fake_state(page):
    return json.loads(page.evaluate("() => window.__fake.state()"))


# ------------------------------------------------------------------ roster
def test_the_roster_reads_every_conversation_off_its_fiber_props(fake_page):
    load(fake_page)

    roster = run(fake_page, JS_READ_ROSTER)
    rows = roster["rows"]

    # Newest conversation first, as the page orders them; index is the
    # position among the hooks, which is what a click with nth() targets.
    assert roster["found"] == 3
    assert [r["sec_uid"] for r in rows] == ["MS4wfan2", "MS4wfan1", "group1"]
    assert [r["index"] for r in rows] == [0, 1, 2]
    fan1 = rows[1]
    assert fan1["nickname"] == "小明"  # the exact title token, not its wrapper
    assert (fan1["is_group"], fan1["is_stranger"], fan1["is_active"]) == (False, False, True)
    # The newest message, read as a panel row would be: here an image.
    last = fan1["last"]
    assert (last["is_me"], last["raw_type"], last["text"]) == (False, 27, None)
    assert (last["created_at_ms"], last["seq"], last["short_id"]) == (T0 + 3000, "62", "7001")
    assert last["server_id"] and "resource_url" in last["content"]
    assert (rows[0]["is_stranger"], rows[0]["last"]["text"], rows[0]["is_active"]) == (True, "hi", False)
    assert rows[2]["is_group"] is True


def test_a_row_whose_conversation_prop_was_renamed_is_found_but_not_read(fake_page):
    load(fake_page, conversationProp="conversationModel")

    assert run(fake_page, JS_READ_ROSTER) == {"found": 3, "rows": []}


# ------------------------------------------------------------------- panel
def test_the_panel_reads_the_open_conversation_in_on_screen_order(fake_page):
    load(fake_page)

    panel = run(fake_page, JS_READ_PANEL)

    assert (panel["active_sec_uid"], panel["active_short_id"]) == ("MS4wfan1", "7001")
    assert (panel["header_text"], panel["scrolled_px"]) == ("小明", 0)
    items = panel["items"]
    assert [i["raw_type"] for i in items] == [7, 7, 17, 27]
    assert [i["is_me"] for i in items] == [False, True, False, False]
    assert [i["text"] for i in items] == ["在吗", "我在的", None, None]
    assert [i["transcript"] for i in items] == ["", "", "", ""]
    assert [bool(i["content"]) for i in items] == [False, False, True, True]
    assert [i["seq"] for i in items] == ["59", "60", "61", "62"]
    assert [i["marker"] for i in items] == ["", "", "", ""]
    assert all(i["server_id"] and i["short_id"] == "7001" for i in items)
    assert [i["created_at_ms"] for i in items] == [T0, T0 + 1000, T0 + 2000, T0 + 3000]
    assert not any(i["self_only"] for i in items)


def _messages(page):
    panel = run(page, JS_READ_PANEL)
    return read_panel_messages(panel["items"], panel["active_short_id"]).messages


def test_a_renamed_text_bubble_class_keeps_the_text(fake_page):
    """F18: the kind came from a DOM class and the text was read only for a
    text bubble, so a renamed class indexed every fan message as unknown and
    empty, for good. The message object's own type and content JSON say both."""
    load(fake_page, textBubbleClass="ChatBubbleTextcontainer", textInnerClass="ChatBubbleTextinner")

    first = _messages(fake_page)[0]

    assert (first.kind, first.text) == ("text", "在吗")


def test_an_images_key_and_urls_pass_through_the_panel_read(fake_page, fake_site):
    load(fake_page)

    image = _messages(fake_page)[3]

    assert (image.kind, image.text) == ("image", None)
    assert (image.image.skey, image.image.data_size) == (fake_image.KEY_HEX, len(fake_image.png()))
    assert set(image.image.urls) == {"original", "large", "thumbnail"}
    assert all(url.startswith(f"{fake_site}/") for url in image.image.urls.values())  # the page's own origin


def test_a_bubble_the_server_has_not_acknowledged_carries_no_ids(fake_page):
    load(fake_page, ackDelayMs=60000)
    fake_page.click(COMPOSER)
    fake_page.keyboard.type("收到")
    fake_page.keyboard.press("Enter")

    newest = run(fake_page, JS_READ_PANEL)["items"][-1]

    assert (newest["is_me"], newest["text"]) == (True, "收到")
    assert (newest["server_id"], newest["seq"]) == ("", "")


def test_a_message_kept_to_its_sender_is_flagged(fake_page):
    scenario = {"conversations": [{"secUid": "fan1", "shortId": "1", "messages": [
        {"text": "在的", "fromMe": True, "selfOnly": True}]}], "active": "fan1"}
    load(fake_page, scenario)

    (item,) = run(fake_page, JS_READ_PANEL)["items"]

    assert item["self_only"] is True


# ------------------------------------------------------------------- voice
def test_a_voice_note_is_transcribed_through_its_menu_and_nothing_else_in_it_is_clicked(fake_page):
    load(fake_page)
    voice = run(fake_page, JS_READ_PANEL)["items"][2]
    chat = ChatPage(fake_page)

    assert run(fake_page, JS_TRANSCRIBE_ITEM) == {"count": 0}
    assert chat.open_voice_menu(voice["server_id"]) == "menu"
    assert chat.click_transcribe() == "clicked"
    fake_page.wait_for_function("() => document.querySelector('.MessageItemAudiovoiceText')")

    assert run(fake_page, JS_READ_PANEL)["items"][2]["transcript"] == "语音内容"
    assert run(fake_page, JS_VOICE_NOTE, serverId=voice["server_id"]) == {"status": "already"}
    # 撤回 and 删除 share the menu; neither was ever clicked.
    assert fake_page.evaluate("() => window.__fake.log") == []


def test_the_voice_note_script_says_why_there_is_nothing_to_click(fake_page):
    load(fake_page)
    text, own = run(fake_page, JS_READ_PANEL)["items"][:2]

    assert run(fake_page, JS_VOICE_NOTE, serverId="no-such-id") == {"status": "not_on_screen"}
    assert run(fake_page, JS_VOICE_NOTE, serverId=text["server_id"]) == {"status": "not_voice"}
    assert run(fake_page, JS_VOICE_NOTE, serverId=own["server_id"]) == {"status": "own"}


# ------------------------------------------------------------------ scroll
def test_scroll_to_newest_brings_a_scrolled_up_list_back(fake_page):
    many = [{"text": f"第{n}条", "createdAt": T0 + n} for n in range(40)]
    load(fake_page, {"conversations": [{"secUid": "fan1", "shortId": "1", "messages": many}],
                     "active": "fan1"})
    fake_page.evaluate("() => window.__fake.scrollUp(300)")
    assert run(fake_page, JS_READ_PANEL)["scrolled_px"] == 300

    assert run(fake_page, JS_SCROLL_TO_NEWEST) == {"scrolled_back": True, "before": 300}
    assert run(fake_page, JS_READ_PANEL)["scrolled_px"] == 0


# ---------------------------------------------------------------- composer
def test_the_composer_state_reads_its_text_and_whether_it_holds_the_caret(fake_page):
    load(fake_page)
    assert run(fake_page, JS_COMPOSER_STATE) == {"text": "", "focused": False}

    fake_page.click(COMPOSER)
    fake_page.keyboard.type("你好")

    assert run(fake_page, JS_COMPOSER_STATE) == {"text": "你好", "focused": True}


# -------------------------------------------------------------- page state
def test_a_healthy_chat_page_reads_as_ready_despite_its_hidden_captcha_frame(fake_page):
    load(fake_page)

    state = run(fake_page, JS_DETECT_STATE)

    assert state == {"challenge": False, "logged_out": False, "chat_ready": True,
                     "ready_state": "complete", "rows_found": 3, "rows_parsed": 3,
                     "covered": False, "open_sec_uid": "MS4wfan1"}


@pytest.mark.parametrize("cover, field", [
    ("verifycenter-mask", "challenge"),
    ("second_verify_mask-x", "challenge"),          # Douyin's second verification: the mask over the viewport
    ("uc_verification_component_x", "challenge"),   # and the components its panel is made of
    ("douyin_login_new_class", "logged_out"),
])
def test_a_challenge_or_a_login_screen_is_seen(fake_page, cover, field):
    load(fake_page)
    fake_page.evaluate("c => window.__fake.cover(c)", cover)

    assert run(fake_page, JS_DETECT_STATE)[field] is True


@pytest.mark.parametrize("name", ["second_verify_mask-x", "uc_verification_component_x"])
@pytest.mark.parametrize("style", ["display: none", "width: 0; height: 0; overflow: hidden"], ids=["hidden", "0x0"])
def test_a_second_verification_that_is_hidden_or_has_no_size_is_not_a_challenge(fake_page, name, style):
    """Matched by visibility, as the bot-verification widget is: the markup may sit in the page unseen."""
    load(fake_page)
    fake_page.evaluate("""([name, style]) => {
        const el = document.createElement('div');
        el.className = name;
        el.style.cssText = style;
        document.body.appendChild(el);
    }""", [name, style])

    assert run(fake_page, JS_DETECT_STATE)["challenge"] is False


def test_a_second_verification_over_the_login_dialog_reads_as_a_challenge_not_a_logout(fake_page, fake_site):
    """A login from a new device ends in it, with the dialog's markers still in the page under the panel (live,
    2026-11-17: it read logged_out until the page loaded again, logged in)."""
    dy = Douyin(CDP_URL, sink=RecordingSink(), chat_url=f"{fake_site}/chat")
    dy._page = fake_page
    load(fake_page)
    fake_page.evaluate("""() => {
        const dialog = document.createElement('div');
        dialog.className = 'douyin_login_new_class';
        document.body.appendChild(dialog);
    }""")
    assert dy._detect_page_state() == "logged_out"

    fake_page.evaluate("c => window.__fake.cover(c)", "second_verify_mask-x")

    assert dy._detect_page_state() == "challenge"


def test_the_page_state_counts_rows_found_and_rows_read(fake_page):
    load(fake_page)
    healthy = run(fake_page, JS_DETECT_STATE)
    load(fake_page, conversationProp="conversationModel")
    renamed = run(fake_page, JS_DETECT_STATE)

    assert (healthy["rows_found"], healthy["rows_parsed"]) == (3, 3)
    assert (renamed["rows_found"], renamed["rows_parsed"]) == (3, 0)


def test_a_modal_of_unknown_markup_over_the_chat_reads_as_covered(fake_page):
    load(fake_page)
    assert run(fake_page, JS_DETECT_STATE)["covered"] is False

    fake_page.evaluate("() => window.__fake.cover('')")

    assert run(fake_page, JS_DETECT_STATE)["covered"] is True


def test_a_renamed_fiber_prop_is_not_ready_for_the_client(fake_page, fake_site):
    """The plan's red test for F04, on the real script: the conversation
    prop renamed by a front-end deploy."""
    dy = Douyin(CDP_URL, sink=RecordingSink(), chat_url=f"{fake_site}/chat")
    dy._page = fake_page
    load(fake_page)
    assert dy._detect_page_state() == "ready"

    load(fake_page, conversationProp="conversationModel")

    assert dy._detect_page_state() == "chat_not_rendered"


def test_the_page_state_names_the_open_conversation(fake_page):
    """What the guard before every keystroke and Enter compares with the
    target, read in the same evaluate() as the state itself."""
    load(fake_page)
    assert run(fake_page, JS_DETECT_STATE)["open_sec_uid"] == "MS4wfan1"

    fake_page.evaluate("() => window.__fake.open('MS4wfan2')")
    assert run(fake_page, JS_DETECT_STATE)["open_sec_uid"] == "MS4wfan2"

    load(fake_page, {"conversations": SCENARIO["conversations"], "active": None})
    assert run(fake_page, JS_DETECT_STATE)["open_sec_uid"] == ""


def test_a_page_with_no_roster_and_no_composer_is_not_chat_ready(fake_page):
    load(fake_page, {"conversations": [], "active": None})

    assert run(fake_page, JS_DETECT_STATE)["chat_ready"] is False


# ------------------------------------------------- the send-file dialog (S23)
def _set_file(page, tmp_path):
    """Hand a picture to the composer's image input, as the image send does."""
    picture = tmp_path / "pic.jpg"
    picture.write_bytes(b"\xff\xd8\xff\xd9")
    page.locator("input[type=file]").nth(0).set_input_files(str(picture))
    return picture


def test_a_file_set_on_the_image_input_opens_a_dialog_that_names_its_receiver(fake_page, tmp_path):
    load(fake_page)
    assert run(fake_page, JS_READ_FILE_MODAL) == {"open": False, "title": None, "can_send": False}

    _set_file(fake_page, tmp_path)

    assert run(fake_page, JS_READ_FILE_MODAL) == {"open": True, "title": "小明", "can_send": True}


def test_the_dialog_over_the_page_is_this_clients_own_and_does_not_read_as_covered(fake_page, tmp_path):
    """A mask over the whole chat, while the image send is between setting its
    file and clicking 发送: the guard before that click must still see a
    ready page."""
    load(fake_page)
    _set_file(fake_page, tmp_path)

    state = run(fake_page, JS_DETECT_STATE)

    assert (state["covered"], state["challenge"], state["open_sec_uid"]) == (False, False, "MS4wfan1")


def test_a_sent_images_bubble_wears_its_marker_until_it_has_ids(fake_page, tmp_path):
    load(fake_page, imageAckDelayMs=400)
    _set_file(fake_page, tmp_path)

    fake_page.locator(".MsgInputSendFileModalbox button").filter(has_text="发送").first.click()
    newest = run(fake_page, JS_READ_PANEL)["items"][-1]

    assert (newest["is_me"], newest["raw_type"], newest["marker"]) == (True, 27, "sending")
    assert (newest["server_id"], newest["seq"]) == ("", "")
    fake_page.wait_for_function("() => !document.querySelector('.MessageItemImagestatus')")
    done = run(fake_page, JS_READ_PANEL)["items"][-1]
    assert (done["marker"], bool(done["server_id"]), done["seq"]) == ("", True, "63")


def test_an_image_the_page_failed_to_send_wears_the_failed_marker(fake_page, tmp_path):
    load(fake_page, imageSend="fail", imageAckDelayMs=50)
    _set_file(fake_page, tmp_path)

    fake_page.locator(".MsgInputSendFileModalbox button").filter(has_text="发送").first.click()
    fake_page.wait_for_function("() => document.querySelector('.MessageItemImagestatus').textContent === '发送失败'")

    newest = run(fake_page, JS_READ_PANEL)["items"][-1]
    assert (newest["marker"], newest["server_id"]) == ("failed", "")
