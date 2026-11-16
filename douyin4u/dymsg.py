# encoding:utf-8

"""One Douyin private message, as the inbound scan hands it out.

Plain fields, read off the open conversation:

* **The conversation is always known.** Every ``DyMsg`` is read off an open
  conversation, so ``peer`` is the fan's ``secUid`` in both directions and
  ``is_self`` says which side wrote it.
* **``type`` is a word, from Douyin's own number** (``raw_type``): ``text``,
  ``voice``, ``image``, else ``unknown``. ``content`` is the text: a voice
  note's transcript, and None for an image or a note with no transcript.
* **An image is fetched later**: ``image`` carries what that takes (its key
  and signed URLs), never the picture itself.
* **A burst can outrun the panel.** ``gap_before`` is set on the first message
  delivered past a gap -- the oldest message the open panel showed was more than
  one past the conversation's position, and still was after two complete reads
  (``inbound._drain_open_panel``): how many messages before it were not
  retrieved. Exact with a position; at a fan's first sight an upper bound, since
  some of them may be history. None on every other message.
* **Delivery can silently fail.** ``self_only`` marks one of the account's own
  messages that Douyin stored as visible to the sender alone -- the fan never
  received it (see ``page.scripts.JS_READ_PANEL``).

It was shaped after ``wcferry.WxMsg`` for v1's host, with WxMsg's
``sender``/``roomid``/``ts`` and ``from_self()``/``from_group()``/``is_text()``
on top; those went with the owner's "NO NEED TO KEEP WCF API" (2026-11-16).
"""

from dataclasses import dataclass
from typing import Mapping, Optional

TYPE_TEXT = "text"
# A voice note. ``content`` is Douyin's own transcript (its 转文字), or None
# when none could be had in time (see inbound._VOICE_TEXT_WAIT_SECONDS).
TYPE_VOICE = "voice"
# An image (Douyin type 27). ``content`` is None; ``image`` says how to get it.
TYPE_IMAGE = "image"
TYPE_UNKNOWN = "unknown"


@dataclass(frozen=True)
class DyImage:
    """How to fetch an image message's picture: Douyin stores it AES-256-GCM
    encrypted, keyed by ``skey`` (hex). ``urls`` maps a variant
    (``original``, ``large``, ``thumbnail``) to its signed CDN URL, which
    expires; ``data_size`` is the original's size in bytes, when given."""

    skey: str
    urls: Mapping[str, str]
    data_size: Optional[int] = None


@dataclass(frozen=True)
class DyMsg:
    """A message past its conversation's mark -- handed out exactly once.

    ``id`` is Douyin's own ``serverId``; ``seq`` its server-assigned position
    in the conversation, which is what "new" is decided on (see ingest.py).
    ``created_at_ms`` is the send time as the page reports it, or None.
    """

    id: str
    seq: int
    type: str
    content: Optional[str]
    peer: str
    peer_nickname: str = ""
    is_self: bool = False
    is_stranger: bool = False
    created_at_ms: Optional[int] = None
    self_only: bool = False
    callback_code: str = ""
    raw_type: Optional[int] = None
    image: Optional[DyImage] = None
    gap_before: Optional[int] = None

    def __str__(self) -> str:
        who = "self" if self.is_self else self.peer
        return f"{who}->{self.peer}|{self.id}|#{self.seq}|{self.type}\n{self.content or ''}"
