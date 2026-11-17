# encoding:utf-8

"""Which Douyin messages are new: decided by message id, never by position.

WCF never had this problem. Its hook pushes each message once, with an id
(``wcf_msg.id``), and ``WcfChannel._is_duplicate`` drops a repeat. The Douyin
channel instead polls a React list that re-renders, and until 2026-09-17 it
remembered "how many rows this fan's panel had" and treated anything past
that count as new. The list broke that assumption four separate ways, all
seen live the same day:

1. **Right after a conversation switch the list is empty while it loads.** A
   read in that moment dropped the count to 0, and the next read replayed the
   entire rendered window (seq 59-78 at 06:52:42) -- old fan messages were
   answered a second time on the real account, and the account's own old
   replies were filed as messages typed by hand.
2. **Right after a switch the list can still hold the previous fan's rows**,
   while the roster highlight has already moved on.
3. **Scrolling up loads older history at the top**, shifting every position.
4. **Every restart, and every moment the page was not "ready", forgot every
   count**, so each fan was re-baselined -- silently skipping whatever had
   arrived meanwhile.

The page does carry what WCF has: each row's React props hold the real
message object, with a ``serverId``, a server-assigned per-conversation
sequence (``indexInConversationV2``), ``createdAt``, and the conversation's
``conversationShortId`` (found by a read-only probe; see page/scripts.py's
JS_READ_PANEL). So the rules here are:

- A message belongs to the open fan only if its own conversation id says so;
  one foreign row voids the whole read (``read_panel_messages``).
- A message is new only if its sequence is past the fan's mark
  (``messages_after``). An empty or partial read has nothing to lower the
  mark with, and scrolled-in history is below it.
- The mark is kept across a restart (marks.py), so a restart resumes where
  it stopped instead of re-baselining.
- A just-sent bubble has no ids yet; the read stops before it rather than
  letting the mark jump past it. One Douyin marked 发送失败 never will, so
  it is skipped (and counted): stopping there would hold back every message
  after it for as long as it stays on the panel.

Everything here is pure and fails closed toward *not* processing: an
unreadable read is skipped.
"""

import json
from dataclasses import dataclass
from typing import List, NamedTuple, Optional, Protocol, Sequence

from douyin4u.dymsg import TYPE_IMAGE, TYPE_TEXT, TYPE_UNKNOWN, TYPE_VOICE, DyImage
from douyin4u.page.selectors import IMAGE_URL_LISTS, MESSAGE_KINDS

# How far from its newest end the message list may sit and still count as
# showing it: a sub-pixel scroll offset is not the operator scrolling away.
_NEWEST_EDGE_PX = 4


@dataclass(frozen=True)
class PanelMessage:
    """One message on the open panel, identified the way Douyin identifies it.

    ``kind`` is the word for Douyin's type number ``raw_type``; ``text`` the
    message's text, a voice note's transcript, or None (an image, a note not
    transcribed, any other type); ``image`` how to fetch an image's picture.
    ``self_only``: Douyin stored it as visible to its sender alone, so the
    other side never received it (see JS_READ_PANEL); ``callback_code`` is
    the status Douyin recorded with it. Both only mean something on the
    account's own messages.
    """

    server_id: str
    seq: int
    created_at_ms: Optional[int]
    is_me: bool
    kind: str
    text: Optional[str]
    self_only: bool = False
    callback_code: str = ""
    raw_type: Optional[int] = None
    image: Optional[DyImage] = None


class PanelRead(NamedTuple):
    """The messages a panel read could vouch for.

    ``foreign``: a row belonged to another conversation -- use nothing.
    ``complete``: False when the read stopped early at a row without ids (a
    bubble not yet acknowledged by the server, or a page shape this code no
    longer recognises); the messages before that row are still good.
    ``failed_own``: how many of the account's own bubbles wearing the failed
    marker were skipped; they have no ids and never will.
    """

    messages: List[PanelMessage]
    complete: bool
    foreign: bool
    failed_own: int = 0


def parse_seq(value) -> Optional[int]:
    try:
        seq = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return seq if seq >= 0 else None


def _parse_ms(value) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def image_of(content) -> Optional[DyImage]:
    """An image message's key and URLs from its content JSON (see
    selectors.IMAGE_URL_LISTS); None when they cannot be read. The first URL
    of each list is taken: the rest are the same picture on other hosts."""
    try:
        resource = json.loads(content or "{}").get("resource_url") or {}
        skey = str(resource.get("skey") or "")
        urls = {}
        for variant, key in IMAGE_URL_LISTS.items():
            listed = resource.get(key) or []
            if listed and isinstance(listed[0], str):
                urls[variant] = listed[0]
        size = resource.get("data_size")
    except (AttributeError, TypeError, ValueError):
        return None
    if not skey or not urls:
        return None
    return DyImage(skey=skey, urls=urls, data_size=size if isinstance(size, int) else None)


def parse_message(item: dict) -> Optional[PanelMessage]:
    """One message as a page script reports it (the prelude's
    ``messageFields``), or None when it lacks its ids: a bubble the server
    has not acknowledged yet, or a page shape this code no longer reads.

    What it is comes from its type number; its text from its content JSON,
    or, for a voice note, from the transcript shown under it.
    """
    server_id = str(item.get("server_id") or "")
    seq = parse_seq(item.get("seq"))
    if not item.get("short_id") or not server_id or server_id == "0" or seq is None:
        return None
    raw_type = item.get("raw_type") if isinstance(item.get("raw_type"), int) else None
    kind = MESSAGE_KINDS.get(raw_type, TYPE_UNKNOWN)
    text = None
    if kind == TYPE_TEXT:
        text = str(item.get("text") or "")
    elif kind == TYPE_VOICE:
        text = str(item.get("transcript") or "") or None
    return PanelMessage(
        server_id=server_id,
        seq=seq,
        created_at_ms=_parse_ms(item.get("created_at_ms")),
        is_me=bool(item.get("is_me")),
        kind=kind,
        text=text,
        self_only=bool(item.get("self_only")),
        callback_code=str(item.get("callback_code") or ""),
        raw_type=raw_type,
        image=image_of(item.get("content")) if kind == TYPE_IMAGE else None,
    )


def read_panel_messages(items: list, active_short_id: str) -> PanelRead:
    """Turn JS_READ_PANEL's rows into this conversation's messages, in order.

    A message whose server id already appeared is kept once.
    """
    if not active_short_id:
        return PanelRead([], complete=False, foreign=True)

    messages = []
    seen = set()
    complete = True
    failed_own = 0
    for item in items or []:
        short_id = str(item.get("short_id") or "")
        if short_id and short_id != active_short_id:
            return PanelRead([], complete=False, foreign=True)
        message = parse_message(item)
        if message is None:
            if item.get("is_me") and item.get("marker") == "failed":
                failed_own += 1
                continue
            complete = False
            break
        if message.server_id in seen:
            continue
        seen.add(message.server_id)
        messages.append(message)
    messages.sort(key=lambda m: m.seq)
    return PanelRead(messages, complete=complete, foreign=False, failed_own=failed_own)


def messages_after(messages: List[PanelMessage], mark_seq: int) -> List[PanelMessage]:
    """The messages strictly past a fan's mark, oldest first."""
    return [m for m in messages if m.seq > mark_seq]


def is_history(message: PanelMessage, first_start_ms: Optional[int]) -> bool:
    """Is *message* history to a fan seen for the first time (Q3, owner,
    2026-11-16)? What was created before the first-sight clock (the page's
    first ready read) is, and so is a message with no time, and everything
    before the clock exists: history is never handed out. What was created
    at or after it is new, including what arrived while the service was down."""
    return first_start_ms is None or message.created_at_ms is None or message.created_at_ms < first_start_ms


def first_sight_position(messages: List[PanelMessage], first_start_ms: Optional[int]) -> int:
    """Where a fan seen for the first time starts, from a read of their
    conversation (oldest first, not empty): just before the first message
    that is not history, or at the newest message when all of it is. The
    messages past the answer are the ones to hand out."""
    first_new = next((m for m in messages if not is_history(m, first_start_ms)), None)
    return messages[-1].seq if first_new is None else first_new.seq - 1


def newest_message(row: dict) -> Optional[PanelMessage]:
    """A roster row's newest message (JS_READ_ROSTER's ``last``), or None
    when it has none or its ids cannot be read."""
    last = row.get("last")
    return parse_message(last) if isinstance(last, dict) else None


def newest_seq(row: dict) -> Optional[int]:
    """The number of a roster row's newest message, or None."""
    last = row.get("last")
    return parse_seq(last.get("seq")) if isinstance(last, dict) else None


def newest_at_ms(row: dict) -> Optional[int]:
    """When a roster row's newest message was created, in epoch ms, or None."""
    last = row.get("last")
    return _parse_ms(last.get("created_at_ms")) if isinstance(last, dict) else None


# What the roster alone says to do with one conversation (roster_step).
STEP_QUIET = "quiet"        # nothing past the position, or nothing readable
STEP_DELIVER = "deliver"    # the newest message is the next one: index it from the roster
STEP_BASELINE = "baseline"  # a fan never stored, whose newest message is history
STEP_OPEN = "open"          # messages the roster does not show: open the conversation


class RosterStep(NamedTuple):
    action: str
    message: Optional[PanelMessage] = None


def roster_step(row: dict, position: Optional[int], first_start_ms: Optional[int]) -> RosterStep:
    """Read from the roster, open a conversation only when it must be (Q4,
    owner, 2026-11-16).

    The roster carries each conversation's newest message with nothing
    opened, and its number rises by exactly 1 per message (measured on 19).
    So a newest message one past the fan's position has nothing before it
    and is indexed from the roster (``deliver``); a fan never stored whose
    newest message is history under the first-sight rule (``is_history``)
    starts there with nothing opened (``baseline``). A conversation is
    opened (``open``) only for what the roster cannot show: a burst -- the
    newest message is more than one past the position, or a fan never
    stored has written since the first start -- or a voice note, whose
    transcript needs a click on its bubble. The roster's newest message is
    never indexed ahead of the ones before it: only a read of the open panel
    gives a gap up, after waiting it out (``inbound._gap_waited_out``). A
    newest message whose ids cannot be read says nothing (``quiet``): a click
    is not made on a guess.
    """
    message = newest_message(row)
    if message is None:
        return RosterStep(STEP_QUIET)
    if position is None:
        if is_history(message, first_start_ms):
            return RosterStep(STEP_BASELINE, message)
        return RosterStep(STEP_OPEN, message)
    if message.seq <= position:
        return RosterStep(STEP_QUIET, message)
    if message.seq == position + 1 and message.kind != TYPE_VOICE:
        return RosterStep(STEP_DELIVER, message)
    return RosterStep(STEP_OPEN, message)


def panel_is_behind(messages: List[PanelMessage], last_seq, scrolled_px) -> bool:
    """Is the panel scrolled back to an older window that leaves out the
    conversation's newest message?

    The message list is virtualized: scrolled up, it renders only the older
    window on screen, and the newest messages are not on the page at all. A
    read of that window finds nothing past the mark, and without this check
    the drain records the conversation as up to date anyway -- after which
    ``InboundScanMixin._changed`` never looks at those messages again.

    Both signals are required, so neither alone can wedge a conversation:
    scrolled away but with the newest message still rendered is fine, and so
    is a newest message that never renders as a bubble while the list sits at
    its newest end (a freshly clicked conversation always does). An unknown
    sequence or scroll position reads as "not behind", as before this check.
    """
    newest = parse_seq(last_seq) if last_seq not in (None, "") else None
    if newest is None or not isinstance(scrolled_px, (int, float)) or scrolled_px <= _NEWEST_EDGE_PX:
        return False
    shown = max((m.seq for m in messages), default=None)
    return shown is None or shown < newest


class Sink(Protocol):
    """Where the page thread puts what it reads, and where it reads each
    fan's position back from. ``Douyin(sink=...)``; without one, marks.py's
    ``QueueSink`` (``get_msg``'s queue and a marks file).

    Every call runs on the page thread, must be quick, and must not call back
    into the client.
    """

    def position(self, sec_uid: str) -> Optional[int]:
        """The fan's position: the sequence (``indexInConversationV2``) of the
        last message stored for them, or None for a fan never stored. Only
        messages past it are offered."""

    def on_roster(self, contacts: Sequence[dict]) -> None:
        """Every roster the inbound scan reads, as ``get_contacts`` rows,
        before anything on it is read further. A raise stops that scan."""

    def on_messages(self, sec_uid: str, messages: Sequence, position: int) -> None:
        """Store *messages* (``DyMsg``, oldest first; possibly none) and make
        *position* the fan's position: both, or neither. Called before any
        position moves. A raise means neither happened: the page thread
        counts nothing as delivered and offers the same messages again on a
        later read, so a sink deduplicates a redelivery by the message's
        ``id`` (Douyin's server id).

        A message already handed out can come again, once, with ``self_only``
        now True (Douyin kept it to its sender): the same ``id``, the same
        ``seq``, and the fan's *current* position, which has not moved. The
        sink updates the stored message in place, and stores none it does not
        hold: what sat below the position was never delivered, and is not
        later."""

