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
    "from_me_token": "messageMessageBoxisFromMe",
    # What a bubble holds.
    "text_item": '[class*="MessageItemText"]',
    "text_inner": '[class*="TextMessageTexttextInnerContent"]',
    "image_item": '[class*="MessageItemImage"]',
    "voice_item": '[class*="MessageItemAudio"]',
    "voice_box": '[class*="MessageItemAudioaudioBox"]',
    # The transcript under a voice note; its divider shares the prefix.
    "voice_text": '[class*="MessageItemAudiovoiceText"]:not([class*="Divider"])',
    # The menu a right click on a bubble opens, and the one item read from it.
    "menu_label": '[class*="MessageOperatePopBodydesc"]',
    "menu_item": '[class*="MessageOperatePopBodybuttonItem"]',
    "menu_transcribe_text": "转文字",
    # Page state. The challenge list is matched by visibility, never presence:
    # #nocaptcha-container sits 0x0 on every healthy page.
    "challenge": (
        '[id*="verifycenter"], [class*="verifycenter"], [id*="nocaptcha"],'
        ' [class*="nocaptcha"], [class*="captcha"]'
    ),
    # The creator-center login markers; this page's own were never recorded.
    "logged_out": '.douyin_login_new_class, [class*="douyin-login-container-"]',
    "fiber": {
        # One level above a roster row (probe of 2026-09-21), searched over a
        # few so a shallow refactor of the page does not break it silently.
        "conversation": {"prop": "conversation", "depth": 6, "requires": "toParticipantSecUserId"},
        # The message list's own idea of which conversation it shows.
        "cur_conversation": {"prop": "curConversation", "depth": 6, "requires": "toParticipantSecUserId"},
        "message": {"prop": "message", "depth": 4, "requires": ""},
    },
}
