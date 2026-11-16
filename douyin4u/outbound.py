# encoding:utf-8

"""The client's outbound side: type a reply the way a person would, and
believe it went out only when the page shows it.

Functions, each handed what it needs: the ``ChatPage`` and, for a whole
reply, how to open a conversation, how to type one line and whom to tell a
line went out. Only the client's page thread calls them (``Douyin._run_sends``
reaches ``send_reply`` through ``_send_now``), because every step touches the
thread-bound page.

Two rules shape everything here:

* **Every keystroke is humanized** (``type_like_a_person``). A fixed 25ms
  interval preceded the 2026-09-15 logout; see humanize.py.
* **Only the page is proof.** An empty composer after Enter is not a send --
  Escape, a stray click or the operator clearing the box empties it just as
  well -- so a line counts as sent only when a new bubble of the account's own
  reading as that line appears on the panel (``confirm_sent``). This is the
  rule ``Wcf.send_text`` follows by returning spy.dll's own status code,
  applied to the only confirmation a page can give.
"""

import logging

from douyin4u.humanize import (
    sample_inter_line_ms,
    sample_keystroke_ms,
    sample_pre_enter_ms,
    sample_reading_ms,
    sample_thinking_pause_ms,
)
from douyin4u.tracker import alnum_only

logger = logging.getLogger(__name__)

# After Enter, how long to wait before looking a second time for the bubble
# that should now be on the panel. One re-check only: the first look happens
# after _POST_ENTER_SETTLE_MS already, and a bubble that has not rendered by
# then is far more likely to be a send that did not happen than a slow paint.
_SEND_CONFIRM_RETRY_MS = 1200
# How long Douyin is given to clear the composer and paint the new bubble.
_POST_ENTER_SETTLE_MS = 1500
# confirm_sent's answer for a panel that could not be read. Truthy, so it
# ends the wait at once.
_UNREADABLE = "unreadable"


def reply_lines(text: str) -> list:
    """The separate messages a reply goes out as: one per non-empty line."""
    return [ln.strip() for ln in (text or "").split("\n") if ln.strip()]


def composer_holds(typed, text: str) -> bool:
    """Did ``text`` actually land in the composer?

    Deliberately not equality: an emoji drops out of ``innerText`` entirely
    (see ``tracker.alnum_only``), which for a fan-facing persona is most
    replies. Compare only the characters the composer is known to keep as
    text, and treat an empty composer as the real failure.
    """
    typed = (typed or "").strip()
    if not typed:
        return False

    expected = alnum_only(text)
    if not expected:
        # Nothing but emoji/punctuation: a non-empty composer is all the
        # confirmation available.
        return True
    return alnum_only(typed) == expected


def send_reply(chat, sec_uid: str, text: str, *, open_conversation, type_line, notify_sent) -> int:
    """Type and send one reply. Returns how many messages actually went out.

    That count is what a host's quota should be charged for: a multi-line
    reply is several messages as far as Douyin is concerned, not one.
    ``open_conversation(index, sec_uid)`` clicks a roster row and verifies it,
    ``type_line(line)`` sends one line and says whether it was confirmed, and
    ``notify_sent(sec_uid, line)`` hears of each line that was.
    """
    read = chat.read_roster()
    if not read.ok:
        logger.error(f"[Douyin4u] cannot send to {sec_uid}: the conversation list could not be read")
        return 0
    row = next((r for r in read.value.rows if r.get("sec_uid") == sec_uid), None)
    if row is None:
        logger.error(
            f"[Douyin4u] cannot send to {sec_uid}: not in the currently visible "
            "conversation list (searching or scrolling for it is not supported)"
        )
        return 0

    # Reads (roster/panel/page-state, all plain evaluate()) work fine on a
    # background tab, but a real send does not: a click requires the
    # element to be visible in the foreground tab, and fails with "element
    # is not visible" on a tab the operator merely switched away from in
    # the same window -- confirmed live 2026-09-16. Raised unconditionally,
    # once per send, before either branch below: a conversation that is
    # already open still needs this if its tab is not the active one.
    chat.bring_to_front()

    opened = False
    if not row.get("is_active"):
        if not open_conversation(row["index"], sec_uid):
            logger.error(f"[Douyin4u] send to {sec_uid} aborted: could not open the right conversation")
            return 0
        opened = True

    # A multi-line reply is sent as separate messages, closer to how a
    # person chats than one message with embedded newlines (Enter sends;
    # there is no tested in-composer soft-newline path).
    lines = reply_lines(text)
    if not lines:
        return 0

    # Reading time. Nobody starts typing the instant a conversation opens.
    #
    # Only after a click this client just made. When the conversation was
    # already open -- the usual case, since a fan's message is read where
    # it arrived -- the last thing the page saw was that message, followed
    # by the host's seconds of thinking. The gap this pause creates is
    # already there, and pausing again only made every such reply wait
    # another 0.6-6s on top of it.
    if opened:
        chat.wait(sample_reading_ms(len(text or "")))

    sent = 0
    for position, line in enumerate(lines):
        if position:
            chat.wait(sample_inter_line_ms(len(line)))
        if not type_line(line):
            logger.error(
                f"[Douyin4u] send to {sec_uid} stopped partway through a "
                f"multi-line reply after a failed line: {line[:40]!r}"
            )
            break
        sent += 1
        # Before the next panel read can see this bubble come back as the
        # account's own message -- see Douyin.add_sent_listener.
        notify_sent(sec_uid, line)
    if sent:
        logger.info(f"[Douyin4u] sent {sent} line(s) to {sec_uid}")
    return sent


def send_line(chat, text: str) -> bool:
    # Raised per line, not once per reply: send_reply's own call happens
    # before a reading pause of up to 6s and, between lines, gaps of up to
    # 5s. The operator shares this browser, and a tab switched away during
    # either one leaves the click below failing on an invisible element.
    chat.bring_to_front()

    try:
        chat.click_composer(timeout_ms=8000)
        clear_composer(chat)
    except Exception as e:
        logger.error(f"[Douyin4u] could not focus the composer: {e}")
        clear_composer(chat)
        return False

    # Typing goes wherever the caret is. A composer that does not hold it
    # scatters the reply across the page instead of sending it, so this
    # stops before the first keystroke rather than finding out afterwards.
    state = chat.composer_state()
    if not (state.ok and state.value.get("focused")):
        logger.error(
            "[Douyin4u] the composer does not hold the caret after being clicked; "
            "aborting this line rather than typing into whatever does"
        )
        return False

    # Counted before the send so the confirmation below can tell this
    # line's own bubble from an identical one sent earlier in the same
    # conversation -- the text alone cannot.
    expected = alnum_only(text)
    baseline = own_bubble_count(chat, expected) if expected else None

    try:
        type_like_a_person(chat, text)
    except Exception as e:
        logger.error(f"[Douyin4u] could not type into composer: {e}")
        clear_composer(chat)
        return False

    state = chat.composer_state()
    typed = state.value if state.ok else {}
    if not composer_holds(typed.get("text"), text):
        lost_focus = "" if typed.get("focused") else " (the composer lost the caret while typing)"
        logger.error(
            f"[Douyin4u] composer content mismatch after typing "
            f"(got {typed.get('text') if state.ok else state.error!r}){lost_focus}; aborting this line"
        )
        clear_composer(chat)
        return False

    # The beat where a person re-reads what they just wrote.
    chat.wait(sample_pre_enter_ms())
    try:
        chat.press("Enter")
    except Exception as e:
        logger.error(f"[Douyin4u] Enter key press failed: {e}")
        return False
    chat.wait(_POST_ENTER_SETTLE_MS)

    after = chat.composer_state()
    # An unreadable composer is not taken as "kept the line": the panel below
    # is asked instead.
    if after.ok and after.value.get("text"):
        # Enter did not clear the composer, so something blocked the send
        # (length cap, rate limit, content filter). There is nothing else
        # to press: this page has no send button (probed 2026-09-21), and
        # pressing Enter again would only repeat whatever the page refused.
        logger.error(f"[Douyin4u] line was not sent (composer still holds text): {text[:40]!r}")
        clear_composer(chat)
        return False

    if not confirm_sent(chat, expected, baseline):
        logger.error(
            f"[Douyin4u] the composer emptied but no matching message appeared on the "
            f"panel, so this line did not reach the fan: {text[:40]!r}"
        )
        return False
    return True


def own_bubble_count(chat, expected: str):
    """How many of the account's own bubbles on the open panel read as
    *expected*. ``None`` when the panel could not be read at all.

    Counted off the raw rows rather than through ``read_panel_messages``:
    a bubble just sent carries no ``serverId`` yet, so the tracker
    deliberately stops before it (see tracker.py) and would never show the
    very message this is trying to find.
    """
    read = chat.read_panel()
    if not read.ok:
        return None
    return sum(
        1
        for item in (read.value.get("items") or [])
        if item.get("is_me") and alnum_only(item.get("text") or "") == expected
    )


def confirm_sent(chat, expected: str, baseline) -> bool:
    """Did a new bubble of our own actually appear for this line?

    An empty composer is not proof of a send, and treating it as one is
    how replies a fan never received came to read as delivered
    (2026-09-17). See the module docstring.

    Fails open, loudly, when the panel cannot be read. An unreadable read
    is this client's standing "change nothing" case everywhere else, and
    asserting a negative from it would drop the rest of a reply that may
    well have gone out.
    """
    if not expected or baseline is None:
        # Nothing the panel's own text extraction can match on (an
        # emoji-only line), or no baseline to compare against.
        return True

    def bubble_appeared():
        count = own_bubble_count(chat, expected)
        return _UNREADABLE if count is None else count > baseline

    # Looked at once now and once more after the retry wait.
    answer = chat.wait_until(bubble_appeared, _SEND_CONFIRM_RETRY_MS, _SEND_CONFIRM_RETRY_MS)
    if answer is _UNREADABLE:
        logger.warning(
            "[Douyin4u] could not read the panel back to confirm the line was sent; "
            "treating it as sent"
        )
        return True
    return answer


def type_like_a_person(chat, text: str):
    """Type *text* one character at a time, with sampled gaps.

    Playwright's own ``delay=`` applies one fixed interval to the entire
    string, and a fixed 25ms interval is exactly the signature that
    preceded the 2026-09-15 logout: perfectly even keystrokes, which the
    page's own input telemetry reports server-side. Driving the loop from
    here is what makes a per-character distribution -- and the occasional
    longer pause once a clause closes -- possible at all.

    The cost is real: a long reply takes seconds to type, and this is the
    same thread that scans for inbound messages, so the client is deaf
    while it types. That matches how a person behaves and is accepted
    deliberately.
    """
    for char in text:
        chat.type(char)
        chat.wait(sample_keystroke_ms())
        pause = sample_thinking_pause_ms(char)
        if pause:
            chat.wait(pause)


def clear_composer(chat):
    """Leave the composer empty, before typing and after any failure.

    Typing appends at the cursor, so text a failed line left behind would
    be prepended to the next one; ``composer_holds`` would then reject
    every subsequent line and sending would stay stuck until a human
    emptied the box by hand. Human-paced typing widens the window for a
    mid-line failure from milliseconds to seconds, which is what made this
    worth doing explicitly instead of trusting Enter to clear it.
    """
    try:
        state = chat.composer_state()
        # Nothing to clear, or nothing known: pressing keys at a composer
        # that cannot be read would be blind.
        if not (state.ok and state.value.get("text")):
            return
        chat.press("Control+A")
        chat.press("Backspace")
    except Exception as e:
        logger.warning(f"[Douyin4u] could not clear the composer: {e}")
