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
  letting the mark jump past it.

Everything here is pure and fails closed toward *not* processing: an
unreadable read is skipped.
"""

from dataclasses import dataclass
from typing import List, NamedTuple, Optional, Protocol, Sequence

# How far from its newest end the message list may sit and still count as
# showing it: a sub-pixel scroll offset is not the operator scrolling away.
_NEWEST_EDGE_PX = 4


@dataclass(frozen=True)
class PanelMessage:
    """One message on the open panel, identified the way Douyin identifies it.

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
    text: str
    self_only: bool = False
    callback_code: str = ""


class PanelRead(NamedTuple):
    """The messages a panel read could vouch for.

    ``foreign``: a row belonged to another conversation -- use nothing.
    ``complete``: False when the read stopped early at a row without ids (a
    bubble not yet acknowledged by the server, or a page shape this code no
    longer recognises); the messages before that row are still good.
    """

    messages: List[PanelMessage]
    complete: bool
    foreign: bool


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


def read_panel_messages(items: list, active_short_id: str) -> PanelRead:
    """Turn JS_READ_PANEL's rows into this conversation's messages, in order.

    A message whose server id already appeared is kept once.
    """
    if not active_short_id:
        return PanelRead([], complete=False, foreign=True)

    messages = []
    seen = set()
    complete = True
    for item in items or []:
        short_id = str(item.get("short_id") or "")
        if short_id and short_id != active_short_id:
            return PanelRead([], complete=False, foreign=True)
        server_id = str(item.get("server_id") or "")
        seq = parse_seq(item.get("seq"))
        if not short_id or not server_id or server_id == "0" or seq is None:
            complete = False
            break
        if server_id in seen:
            continue
        seen.add(server_id)
        messages.append(PanelMessage(
            server_id=server_id,
            seq=seq,
            created_at_ms=_parse_ms(item.get("created_at_ms")),
            is_me=bool(item.get("is_me")),
            kind=str(item.get("kind") or ""),
            text=str(item.get("text") or ""),
            self_only=bool(item.get("self_only")),
            callback_code=str(item.get("callback_code") or ""),
        ))
    messages.sort(key=lambda m: m.seq)
    return PanelRead(messages, complete=complete, foreign=False)


def messages_after(messages: List[PanelMessage], mark_seq: int) -> List[PanelMessage]:
    """The messages strictly past a fan's mark, oldest first."""
    return [m for m in messages if m.seq > mark_seq]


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
        ``id`` (Douyin's server id)."""

