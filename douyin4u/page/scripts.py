# encoding:utf-8

"""The browser-side half of douyin4u: JS evaluated in the page.

Kept apart from ``client.py`` because it is a different language with
different constraints, and because keeping it inline pushed that file past
this project's 800-line ceiling. Nothing here executes in Python; each
constant is a string handed to ``page.evaluate()``, always with
``script_arg()`` as its one argument.

The page is Douyin's main-site chat, ``www.douyin.com/chat?isPopup=1`` (the
message window opened from the right-hand sidebar of ``www.douyin.com/user/self``).
It was the creator-center chat (``creator.douyin.com``) until 2026-09-21, when
every message sent from there turned out to be stored as visible only to the
sender -- see ``JS_READ_PANEL``'s ``self_only``.

Three conventions hold across the scripts, and all are load-bearing:

1. **Each returns a JSON string, never an object.** React fiber nodes are
   full of back-references (``.return``, ``coreInfo.parent``), and letting
   Playwright transport a live object graph across the CDP boundary once
   produced a "circular reference detected" failure in Python. Stringifying
   inside the browser means only inert text ever crosses that boundary.
2. **No selector is written here.** Every hook, class name and fiber prop
   comes from ``selectors.SELECTORS``, which each script receives as
   ``arg.sel``, so a page change is fixed in that one table. (A table spliced
   into the JS text instead would turn every literal brace here into an
   escape.)
3. **Identity comes from the objects React renders, not from the DOM.** The
   fan's ``secUid``, each message's ``serverId`` and sequence reach no DOM
   attribute; they sit on the conversation and message objects in the fiber
   props one level above a row. Those objects are class instances whose
   fields are prototype getters, so ``Object.keys`` shows almost nothing --
   read the fields by name.

See ``client.py``'s module docstring for why the fiber tree has to be
walked at all.
"""

from douyin4u.page.selectors import SELECTORS


def script_arg(**extra) -> dict:
    """The one argument every script here takes: the selector table, plus
    whatever that script reads beside it (``serverId`` for JS_VOICE_NOTE)."""
    return {"sel": SELECTORS, **extra}


# What every script starts with: the table, and the helpers more than one of
# them needs, so a reading of the page's objects is written once.
_PRELUDE = r"""
  const S = arg.sel;
  const norm = (s) => String(s || '').replace(/\s+/g, ' ').trim();
  const idText = (v) => (v === null || v === undefined) ? '' : String(v);
  // A protobuf Long (indexInConversationV2) as decimal text, or ''.
  const longText = (v) => {
    if (v === null || v === undefined) return '';
    if (typeof v !== 'object') return String(v);
    const s = String(v);
    if (/^\d+$/.test(s)) return s;
    // A Long whose toString is not decimal: only a small non-negative value
    // can be read without guessing at the high word's sign.
    if (v.high === 0 && typeof v.low === 'number') return String(v.low >>> 0);
    return '';
  };
  // The one fiber walk. `which` names an entry of S.fiber: the object held
  // under that prop on the element's fiber or one of the next few above it,
  // and only one that has the entry's required field as a string. null when
  // there is none -- every caller fails closed on that.
  const fiberObject = (el, which) => {
    const spec = S.fiber[which];
    const key = Object.keys(el).find((k) => k.startsWith('__reactFiber$'));
    let fiber = key ? el[key] : null;
    for (let i = 0; i < spec.depth && fiber; i++) {
      const props = fiber.memoizedProps;
      const value = props && typeof props === 'object' ? props[spec.prop] : null;
      if (value && typeof value === 'object'
          && (!spec.requires || typeof value[spec.requires] === 'string')) return value;
      fiber = fiber.return;
    }
    return null;
  };
  // The conversation the page has open: the message list's own
  // curConversation prop, else the highlighted roster row's. null when
  // neither can be read -- no conversation open, or the page changed.
  const openConversation = () => {
    const listEl = document.querySelector(S.list_wrapper);
    const current = listEl ? fiberObject(listEl, 'cur_conversation') : null;
    if (current) return current;
    const activeRow = document.querySelector(S.row + '.' + S.row_active_token);
    return activeRow ? fiberObject(activeRow, 'conversation') : null;
  };
  // A message's own text, from its content JSON; null when it has none.
  const contentText = (msg) => {
    try {
      const parsed = JSON.parse((msg && msg.content) || '{}');
      return typeof parsed.text === 'string' ? parsed.text : null;
    } catch (e) {
      return null;
    }
  };
  // What every reader of a message object needs of it: its ids, its type
  // number, its text, and -- for a message with no text, such as an image --
  // the content JSON itself, which Python reads (ingest.py). A missing object
  // reads as no ids, which every caller stops at.
  const messageFields = (msg) => {
    const ext = (msg && msg.ext) || {};
    const created = msg ? new Date(msg.createdAt).getTime() : NaN;
    const text = contentText(msg);
    return {
      server_id: msg ? idText(msg.serverId) : '',
      seq: msg ? longText(msg.indexInConversationV2) : '',
      created_at_ms: Number.isFinite(created) ? created : null,
      short_id: msg ? idText(msg.conversationShortId) : '',
      is_me: Boolean(msg && msg.isFromMe),
      raw_type: msg && typeof msg.type === 'number' ? msg.type : null,
      text: text === null ? null : norm(text),
      content: text === null && msg && typeof msg.content === 'string' ? msg.content : null,
      self_only: Boolean(ext['s:visible']) || String(ext['visible_code'] || '') === '1',
    };
  };
"""


def _script(body: str, is_async: bool = False) -> str:
    """One script: ``(arg) => {`` the prelude, then *body*, ``}``."""
    return ("async " if is_async else "") + "(arg) => {" + _PRELUDE + body + "}\n"


# Read the visible conversation roster: `{found, rows}`, where `found` counts
# the row elements and `rows` the ones whose conversation could be read, so a
# page that changed under the selectors shows as rows found, none read.
#
# Each row's conversation object sits
# one fiber level above its `data-e2e="conversation-item"` element (found by a
# read-only probe, 2026-09-21; searched over a few levels here so a shallow
# future refactor does not silently break this). `index` is the row's position
# among every match, which is what the channel's click targets with nth().
#
# `last` is the conversation's newest message, read with the same fields as a
# panel row (the prelude's messageFields): the roster carries it with no
# conversation open, 0.3-1.0 s after Douyin's createdAt (measured 2026-11-16).
# Its number is what tells "this fan said something" from "this fan said the
# same thing again", and, one past the fan's position, a message that can be
# indexed with nothing opened (ingest.roster_step). `type` 1 is a one-to-one
# chat; anything else is treated as a group and never opened (fail closed).
JS_READ_ROSTER = _script(r"""
  const results = [];
  let found = 0;
  document.querySelectorAll(S.row).forEach((row, index) => {
    // A row with no layout cannot be clicked. The creator-center page had
    // zero-area phantom duplicates of real rows (2026-09-16); none have been
    // seen here, but a click aimed at one fails the same way, so skip it.
    const rect = row.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    found += 1;
    const convo = fiberObject(row, 'conversation');
    if (!convo) return; // shape not found -- fail closed, skip this entry
    const last = convo.lastMessage || null;
    const title = row.querySelector(S.row_title);
    results.push({
      index,
      sec_uid: convo.toParticipantSecUserId || '',
      is_group: convo.type !== 1,
      is_stranger: Boolean(convo.isStrangerConversation),
      nickname: title ? String(title.innerText || '').trim() : '',
      is_active: row.classList.contains(S.row_active_token),
      last: last ? messageFields(last) : null,
    });
  });
  return JSON.stringify({ found, rows: results });
""")

# Read the currently-open panel: which conversation it shows and every message
# on it, oldest first. What each message is (text, voice, image) is its own
# type number, never a bubble's class (ingest.py names it).
#
# Every row carries the real message's identity, read off the message object
# React keeps one fiber level above the row: `serverId`, the server-assigned
# per-conversation sequence `indexInConversationV2` (a protobuf Long, not a
# number), `createdAt`, and `conversationShortId`. These -- not a row's
# position -- are what tell a new message from an old one (see
# ingest.py). They are the same ids the creator-center page exposed,
# so marks saved before the move stayed valid.
#
# The list is virtualized and reversed: DOM order is newest first. Rows are
# put back in on-screen order (top to bottom = oldest to newest), because the
# read stops at the first row without ids -- in DOM order that would be the
# bubble still being sent, and nothing behind it would ever be read.
#
# `self_only` is why this page is used at all. Douyin can store a message as
# visible to its sender only -- the message object's `ext` then names the
# sender's uid in `s:visible` and sets `visible_code` 1, with
# `im_callback_status_code` 8101. The sender's own clients, phone included,
# show it as sent; the recipient never receives it. Every message sent from
# the creator-center chat on 2026-09-21 came back like this, while the same
# account's phone messages in the same thread did not.
JS_READ_PANEL = _script(r"""

  // Which conversation these rows actually belong to, resolved in the *same*
  // evaluate() as the rows themselves, from the message list's own
  // `curConversation` prop. The operator shares this browser and can switch
  // conversations at any moment; an id read separately (a beat earlier, in
  // the roster call) could already be stale by the time these rows are
  // collected, which would file one fan's messages under another fan's id.
  // The roster's highlighted row is only the fallback.
  const current = openConversation();
  const activeSecUid = current ? current.toParticipantSecUserId : '';
  const activeShortId = current ? idText(current.shortId) : '';

  // A voice note's transcript exists only on screen, once 转文字 has been
  // clicked (JS_TRANSCRIBE_ITEM): the message's own `ai_audio_text` stays empty
  // either way (checked live 2026-10-07). '' on every other bubble.
  const transcriptOf = (el) => {
    const textEl = el.querySelector(S.voice_text);
    return textEl ? norm(textEl.textContent) : '';
  };

  const boxes = Array.from(document.querySelectorAll(S.message_box))
    .map((el) => ({ el, top: el.getBoundingClientRect().top }))
    .sort((a, b) => a.top - b.top);

  // The word a sent image's bubble wears while it uploads or after it failed
  // (S.marker_*), read from the bubble's own text; '' on a bubble with neither.
  const markerOf = (el) => {
    const text = norm(el.innerText);
    return text.includes(S.marker_failed) ? 'failed' : text.includes(S.marker_sending) ? 'sending' : '';
  };

  const items = boxes.map(({ el }, index) => ({
    index,
    ...messageFields(fiberObject(el, 'message')),
    transcript: transcriptOf(el),
    marker: markerOf(el),
  }));

  // How far the list is scrolled from its newest end. The scroller is
  // rotated 180deg, so scrollTop 0 is the newest message (at the visual
  // bottom) and anything more is the operator reading history -- in which
  // case the newest messages are not rendered at all.
  const scroller = document.querySelector(S.list_scroller);
  const scrolledPx = scroller ? Math.abs(scroller.scrollTop) : null;

  const headerEl = document.querySelector(S.header_title);
  return JSON.stringify({
    header_text: headerEl ? norm(headerEl.textContent) : null,
    active_sec_uid: activeSecUid,
    active_short_id: activeShortId,
    scrolled_px: scrolledPx,
    items,
  });
""")

# Scroll the open conversation back to its newest message.
#
# The list is virtualized, so while it sits scrolled up the newest messages
# are not on the page at all and nothing new can be read (see
# ingest.panel_is_behind). On 2026-09-21 an open thread was found
# scrolled up several times, and what arrived meanwhile reached the console
# only once someone scrolled it back by hand. Setting scrollTop is a client-side
# change the server never sees. The scroller is rotated 180deg, so 0 is the
# newest end (see JS_READ_PANEL's scrolled_px).
JS_SCROLL_TO_NEWEST = _script(r"""
  const scroller = document.querySelector(S.list_scroller);
  if (!scroller) return JSON.stringify({ scrolled_back: false, before: null });
  const before = Math.abs(scroller.scrollTop);
  scroller.scrollTop = 0;
  return JSON.stringify({ scrolled_back: true, before: before });
""")

# One voice note's bubble, by its message's serverId (``arg.serverId``), as
# the right click that asks for its transcript needs it: `status` is 'ok',
# or why there is nothing to click -- 'not_on_screen', 'own' (the account's
# own note: never transcribed), 'already' (its transcript is on screen),
# 'not_voice' -- and with 'ok' the `rect` of the part of the audio box the
# message list shows. With `arg.x` and `arg.y`, also whether that point is
# on the audio box (`hit`): asked once the pointer is there and before the
# button goes down, so the click never lands on what lies over it.
#
# The web page has no button for a transcript; 转文字 is an item of the menu
# a right click on the bubble opens (点赞 / 回复 / 转文字 / 撤回 / 删除).
# Clicking it posts /aweme/v1/web/im/message/audio/recognition/ and the
# transcript appears under the bubble about a second later, where
# JS_READ_PANEL reads it. That request is signed by the page; calling it
# directly would mean forging the signature, so the client does what a person
# does instead, with the browser's own input (verified live 2026-10-07 with
# scripted events, which carry isTrusted: false; review 2026-11-16, M2).
JS_VOICE_NOTE = _script(r"""
  const done = (answer) => JSON.stringify(answer);
  const box = Array.from(document.querySelectorAll(S.message_box)).find((el) => {
    const msg = fiberObject(el, 'message');
    return msg && String(msg.serverId) === arg.serverId;
  });
  if (!box) return done({ status: 'not_on_screen' });
  if (fiberObject(box, 'message').isFromMe) return done({ status: 'own' });
  if (box.querySelector(S.voice_text)) return done({ status: 'already' });
  const target = box.querySelector(S.voice_box);
  if (!target) return done({ status: 'not_voice' });
  // Only the part the list shows: a bubble half scrolled away is clicked on
  // its visible half, and one scrolled out of the list not at all.
  let { left, top, right, bottom } = target.getBoundingClientRect();
  const list = document.querySelector(S.list_scroller);
  const clip = list ? list.getBoundingClientRect()
    : { left: 0, top: 0, right: window.innerWidth, bottom: window.innerHeight };
  left = Math.max(left, clip.left, 0);
  top = Math.max(top, clip.top, 0);
  right = Math.min(right, clip.right, window.innerWidth);
  bottom = Math.min(bottom, clip.bottom, window.innerHeight);
  if (right - left < 4 || bottom - top < 4) return done({ status: 'not_on_screen' });
  let hit = null;
  if (typeof arg.x === 'number') {
    const at = document.elementFromPoint(arg.x, arg.y);
    hit = Boolean(at) && (at === target || target.contains(at));
  }
  return done({ status: 'ok', rect: { x: left, y: top, width: right - left, height: bottom - top }, hit });
""")

# The open menu's 转文字 item: `count` is how many items read exactly
# 转文字 -- only one is ever clicked, as 撤回 and 删除 sit in the same menu --
# and with one its `rect`. With `arg.x` and `arg.y`, also whether that point
# is on the item (`hit`), as JS_VOICE_NOTE's.
JS_TRANSCRIBE_ITEM = _script(r"""
  const items = Array.from(document.querySelectorAll(S.menu_label))
    .filter((n) => n.textContent.trim() === S.menu_transcribe_text);
  if (items.length !== 1) return JSON.stringify({ count: items.length });
  const item = items[0].closest(S.menu_item) || items[0];
  const r = item.getBoundingClientRect();
  if (r.width <= 0 || r.height <= 0) return JSON.stringify({ count: 0 });
  let hit = null;
  if (typeof arg.x === 'number') {
    const at = document.elementFromPoint(arg.x, arg.y);
    hit = Boolean(at) && (at === item || item.contains(at));
  }
  return JSON.stringify({ count: 1, rect: { x: r.x, y: r.y, width: r.width, height: r.height }, hit });
""")

# Is the point (arg.x, arg.y) on the element this runs on? Run through
# Locator.evaluate, so the element comes first. What elementFromPoint finds
# there must be the element or inside it: asked once the pointer has arrived
# and before the button goes down, so a click never lands on whatever lies
# over the element (a dialog, a menu), the check Playwright's own click made.
JS_HITS = r"""(el, arg) => {
  const hit = document.elementFromPoint(arg.x, arg.y);
  return JSON.stringify(Boolean(hit) && (hit === el || el.contains(hit)));
}
"""

# The viewport's size: where a pointer whose position is not known yet is
# taken to be (ChatPage).
JS_VIEWPORT = _script(r"""
  return JSON.stringify({ width: window.innerWidth, height: window.innerHeight });
""")

# What the composer holds, and whether it still owns the caret.
#
# Both in one read because they are needed at the same moments (before typing,
# and again after), and because a read costs nothing this channel has to
# budget for: page.evaluate() runs entirely inside the browser and is the one
# thing here with no server-visible signature at all.
#
# The composer is a Slate editor (`data-slate-editor`). Empty, it still holds
# one line containing a single zero-width space, so innerText is never ""; that
# character is stripped, or every send would read as "Enter left text behind".
#
# `focused` is the part that matters. Typing goes wherever the caret is, so a
# composer that lost it mid-reply sends the rest of the line somewhere else --
# on 2026-09-17 a fan received only the tail of a reply for what looks like
# exactly this reason, while the operator was on the same page. activeElement
# is the authority (the contenteditable itself takes focus, but a child node is
# tolerated too). The window's own focus (document.hasFocus()) is deliberately
# not read: a browser window that is merely behind another one still types
# fine, so it must never gate a send.
JS_COMPOSER_STATE = _script(r"""
  const el = document.querySelector(S.composer);
  if (!el) return JSON.stringify({ text: '', focused: false });
  const active = document.activeElement;
  return JSON.stringify({
    text: String(el.innerText || '').replace(/[​-‍﻿]/g, ''),
    focused: Boolean(active && (active === el || el.contains(active))),
  });
""")

# Count what the page offers of every handle the other scripts rely on
# (``arg.checks``, selectors.HEALTH_CHECKS): per check how many elements match
# its selector (`found`) and how many of those carry the fiber object it needs
# (`read`), and how many rows are highlighted as the open conversation. Judged
# in Python (page/health.py); read-only, like every script here.
JS_CHECK_SELECTORS = _script(r"""
  const found = {};
  const read = {};
  for (const check of arg.checks) {
    const els = Array.from(document.querySelectorAll(S[check.name]));
    found[check.name] = els.length;
    if (check.fiber) read[check.name] = els.filter((el) => fiberObject(el, check.fiber)).length;
  }
  return JSON.stringify({
    found,
    read,
    active_row: document.querySelectorAll(S.row + '.' + S.row_active_token).length,
  });
""")

# The send-file dialog an image send opens, and what it says: `open`, its
# title with 「发送给」 taken off (the nickname it names; null when no line of it
# starts with that), and whether it has a button to send with. Read at the
# moments the send must be sure it is the right dialog (outbound.send_image_line).
JS_READ_FILE_MODAL = _script(r"""
  const box = Array.from(document.querySelectorAll(S.file_modal)).find((el) => {
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  });
  if (!box) return JSON.stringify({ open: false, title: null, can_send: false });
  const line = String(box.innerText || '').split('\n').map(norm)
    .find((l) => l.startsWith(S.file_modal_title_prefix));
  return JSON.stringify({
    open: true,
    title: line === undefined ? null : line.slice(S.file_modal_title_prefix.length).trim(),
    can_send: Array.from(box.querySelectorAll(S.file_modal_button))
      .some((b) => norm(b.innerText).includes(S.file_modal_send_text)),
  });
""")

# Is the attached tab still a usable chat page?
#
# This exists because of a real incident: on 2026-09-15 the account was
# logged out mid-session by risk control. Nothing detected it. The roster
# selectors simply stopped matching, _scan_inbound returned early on an empty
# roster every tick, and the channel spun silently forever -- while queued
# replies failed with "not in the currently visible conversation list", which
# blamed the fan instead of naming the logout.
#
# Presence is deliberately NOT the visibility test. `#nocaptcha-container` is
# in the DOM of an ordinary, logged-in chat page as a 0x0 iframe with no
# challenge on screen (seen on both the creator-center page and this one), so
# a presence-only check would report a challenge on every tick forever. An
# element counts only if it occupies real space AND passes checkVisibility();
# checkVisibility is used ahead of an offsetParent test on purpose, because
# offsetParent is null for position:fixed elements and a challenge overlay is
# very plausibly fixed.
#
# The logged-out marker is a class found on the creator-center page, and this
# page's login dialog carries it too (recorded live 2026-11-17; selectors.py).
# A logout it does not recognise would still stop the channel -- no roster and
# no composer reads as `chat_not_rendered` -- it is just named less precisely.
# So is an inbox with no conversations at all.
#
# Two more answers keep a page the client cannot use from reading as ready:
#
# - `rows_found` / `rows_parsed`: roster rows on screen, and how many of them
#   hold a readable conversation object. Rows found and none read is the page
#   changing under the selectors (a renamed fiber prop), which otherwise
#   leaves a "ready" client reading nothing at all.
# - `covered`: whether something lies on top of the composer or the first
#   row, asked with elementFromPoint at their centres, so it needs no
#   selector for what covers them. The main site's login dialog is a modal
#   over the chat page (measured 2026-11-16; its markers recorded 2026-11-17),
#   and a challenge whose markup the selectors miss may lie over it as well:
#   a chat rendered under either would otherwise read as ready. A centre
#   outside the viewport is not evidence of anything and does not count.
#
# `open_sec_uid` is the conversation the page has open, read the way the
# panel reads it, so the guard before every keystroke and Enter checks the
# page and the target in one evaluate().
JS_DETECT_STATE = _script(r"""
  const visible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return false;
    if (typeof el.checkVisibility === 'function') {
      return el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true });
    }
    const style = getComputedStyle(el);
    return style.display !== 'none' && style.visibility !== 'hidden'
        && Number(style.opacity) > 0.01;
  };

  const challenge = Array.from(document.querySelectorAll(S.challenge)).some(visible);

  const loggedOut = document.querySelectorAll(S.logged_out).length > 0;

  const chatReady = document.querySelectorAll(S.row).length > 0
    || document.querySelectorAll(S.composer_hook).length > 0;

  const hasLayout = (el) => {
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  const rows = Array.from(document.querySelectorAll(S.row)).filter(hasLayout);
  const rowsParsed = rows.filter((row) => fiberObject(row, 'conversation')).length;

  const coveredAt = (el) => {
    if (!el || !hasLayout(el)) return false;
    const rect = el.getBoundingClientRect();
    const x = rect.left + rect.width / 2;
    const y = rect.top + rect.height / 2;
    if (x < 0 || y < 0 || x >= window.innerWidth || y >= window.innerHeight) return false;
    const hit = document.elementFromPoint(x, y);
    // An ancestor on top means the element lets clicks through to it
    // (pointer-events), not that something lies over it.
    return Boolean(hit) && !el.contains(hit) && !hit.contains(el);
  };
  // The send-file dialog of an image send lies over the whole page, and it is
  // this client's own: while it is open nothing is "covered".
  const fileDialog = Array.from(document.querySelectorAll(S.file_modal)).some(hasLayout);
  const covered = !fileDialog
    && (coveredAt(document.querySelector(S.composer_hook)) || coveredAt(rows[0] || null));

  return JSON.stringify({
    challenge: challenge,
    logged_out: loggedOut,
    chat_ready: chatReady,
    ready_state: document.readyState,
    rows_found: rows.length,
    rows_parsed: rowsParsed,
    covered: covered,
    open_sec_uid: (openConversation() || {}).toParticipantSecUserId || '',
  });
""")
