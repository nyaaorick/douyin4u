# encoding:utf-8

"""Every handle douyin4u has on Douyin's chat page, in one table.

A front-end deploy that renames a hook, a class or a fiber prop is fixed here
and nowhere else. The JS in scripts.py receives this table as its argument
(``page.evaluate(script, {"sel": SELECTORS, ...})``) instead of carrying
literals, and the Python side builds its locators from it.

Three kinds of handle, in the order of how far to trust them:

1. **``data-e2e`` test hooks** (``row``, ``composer``): the page ships them for
   its own tests and they have outlived every other handle.
2. **CSS-module class names**, which on this page are *unhashed* component
   paths (``messageMessageBoxmessageBox``). Matched as whole class tokens where
   a token is named (a substring would also catch siblings:
   ``conversationConversationItemtitleWrapper`` contains ``...title``), and as
   ``[class*=...]`` substrings inside a bubble, where the component path is
   followed by a part name.
3. **React fiber props** (``fiber``): the conversation and message objects
   React renders a row from, which carry the ids no DOM attribute does. Each
   entry names the prop, how many fiber levels up from the element it is
   searched for, and a field the object must have as a string to count --
   so a prop of the same name holding something else is not mistaken for it.

What a message *is* comes from those objects too, never from a bubble's
class: Douyin's numeric ``type`` (``MESSAGE_KINDS``) and its ``content`` JSON
(text, or an image's key and URLs, ``IMAGE_URL_LISTS``). The DOM is read for
one thing a message object lacks: a voice note's transcript, which shows only
under the bubble once 转文字 was clicked.
"""

SELECTORS = {
    # A roster row; its index among these is what a click's nth() targets.
    "row": '[data-e2e="conversation-item"]',
    "row_title": ".conversationConversationItemtitle",
    "row_active_token": "conversationConversationItemcurConversation",
    # The composer: the hook, and the Slate editor inside it.
    "composer_hook": '[data-e2e="msg-input"]',
    "composer": '[data-e2e="msg-input"] [contenteditable="true"]',
    # The open conversation.
    "header_title": ".RightPanelHeadertitle",
    "list_wrapper": ".messageMessageListwrapper",
    "list_scroller": ".messageMessageListlist",
    "message_box": ".messageMessageBoxmessageBox",
    # A voice note's bubble: what 转文字 is asked of.
    "voice_box": '[class*="MessageItemAudioaudioBox"]',
    # The transcript under a voice note; its divider shares the prefix.
    "voice_text": '[class*="MessageItemAudiovoiceText"]:not([class*="Divider"])',
    # The menu a right click on a bubble opens, and the one item read from it.
    "menu_label": '[class*="MessageOperatePopBodydesc"]',
    "menu_item": '[class*="MessageOperatePopBodybuttonItem"]',
    "menu_transcribe_text": "转文字",
    # Page state. The challenge list is matched by visibility, never presence:
    # #nocaptcha-container sits 0x0 on every healthy page. The first five are
    # for the bot-verification widget seen on the creator-center page (none has
    # been seen on this page); the last two are Douyin's second verification,
    # recorded on this page 2026-11-17.
    "challenge": (
        '[id*="verifycenter"], [class*="verifycenter"], [id*="nocaptcha"],'
        ' [class*="nocaptcha"], [class*="captcha"],'
        ' [class*="second_verify_"], [class*="uc_verification_component"]'
    ),
    # The login dialog. `.douyin_login_new_class` was found on the
    # creator-center page (2026-09) and is on this page's dialog too, on
    # `#douyin-login-new-id` (recorded live 2026-11-17: a new profile read
    # logged_out by it). `douyin-login-container-` is the creator-center page's
    # and was not seen here.
    "logged_out": '.douyin_login_new_class, [class*="douyin-login-container-"]',
    # An image is sent through the composer's own file input: the first of the
    # page's (the image button's; the second is the upload component's replace
    # input), which opens a dialog titled 「发送给<nick>」 with 取消 and
    # 「发送（1）」 (measured live 2026-11-16). The dialog's box is matched by
    # its component path; its buttons by their text.
    "file_input": 'input[type="file"]',
    "file_modal": '[class*="MsgInputSendFileModalbox"]',
    "file_modal_button": 'button, [role="button"], [class*="btnSure"]',
    "file_modal_title_prefix": "发送给",
    "file_modal_send_text": "发送",
    "file_modal_cancel_text": "取消",
    # A sent image's bubble is marked while it uploads and when it failed. Read
    # from the bubble's own text: which element carries the two words has not
    # been recorded (live only).
    "marker_sending": "发送中",
    "marker_failed": "发送失败",
    "fiber": {
        # One level above a roster row (probe of 2026-09-21), searched over a
        # few so a shallow refactor of the page does not break it silently.
        "conversation": {"prop": "conversation", "depth": 6, "requires": "toParticipantSecUserId"},
        # The message list's own idea of which conversation it shows.
        "cur_conversation": {"prop": "curConversation", "depth": 6, "requires": "toParticipantSecUserId"},
        "message": {"prop": "message", "depth": 4, "requires": ""},
    },
}

# What the selector-health check looks for (scripts.JS_CHECK_SELECTORS counts
# it, health.selector_health judges it), in the order failures are listed.
# ``name`` is the key in SELECTORS and what a failure is called; ``fiber``,
# when given, the fiber prop (SELECTORS["fiber"]) the matched elements must
# carry, reported as ``fiber:<fiber>``. The ``roster`` group exists on any chat
# page that has conversations; the ``open`` group only while one is open.
HEALTH_CHECKS = [
    {"name": "row", "fiber": "conversation", "group": "roster"},
    {"name": "row_title", "fiber": None, "group": "roster"},
    {"name": "composer_hook", "fiber": None, "group": "open"},
    {"name": "composer", "fiber": None, "group": "open"},
    {"name": "list_wrapper", "fiber": "cur_conversation", "group": "open"},
    {"name": "list_scroller", "fiber": None, "group": "open"},
    {"name": "message_box", "fiber": "message", "group": "open"},
]

# Douyin's numeric message type -> the word a message is handed out with
# (measured 2026-11-16; 15, a stranger's hello card, and 1, a system tip, were
# seen too). Any other number is "unknown", with its number kept.
MESSAGE_KINDS = {7: "text", 17: "voice", 27: "image"}

# An image message's content JSON: under ``resource_url``, its AES key
# (``skey``, hex), the original's size (``data_size``) and, per variant, a list
# of signed CDN URLs (seen 2026-11-16). Variant -> the list's key.
IMAGE_URL_LISTS = {"original": "origin_url_list", "large": "large_url_list", "thumbnail": "thumb_url_list"}
