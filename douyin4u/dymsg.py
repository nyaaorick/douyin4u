# encoding:utf-8

"""One Douyin private message, as the inbound scan hands it out.

Plain fields, read off the open conversation:

* **The conversation is always known.** Every ``DyMsg`` is read off an open
  conversation, so ``peer`` is the fan's ``secUid`` in both directions and
  ``is_self`` says which side wrote it.
* **``type`` is a word, not a number.** The page classifies each bubble in the
  browser (``text``, ``voice``, ``image``, ...).
* **Delivery can silently fail.** ``self_only`` marks one of the account's own
  messages that Douyin stored as visible to the sender alone -- the fan never
  received it (see ``page.scripts.JS_READ_PANEL``).

It was shaped after ``wcferry.WxMsg`` for v1's host, with WxMsg's
``sender``/``roomid``/``ts`` and ``from_self()``/``from_group()``/``is_text()``
on top; those went with the owner's "NO NEED TO KEEP WCF API" (2026-11-16).
"""

from dataclasses import dataclass
from typing import Optional

TYPE_TEXT = "text"
# A voice note. ``content`` is Douyin's own transcript (its 转文字), or empty
# when none could be had in time (see inbound._VOICE_TEXT_WAIT_SECONDS).
TYPE_VOICE = "voice"


@dataclass(frozen=True)
class DyMsg:
    """A message past its conversation's mark -- handed out exactly once.

    ``id`` is Douyin's own ``serverId``; ``seq`` its server-assigned position
    in the conversation, which is what "new" is decided on (see tracker.py).
    ``created_at_ms`` is the send time as the page reports it, or None.
    """

    id: str
    seq: int
    type: str
    content: str
    peer: str
    peer_nickname: str = ""
    is_self: bool = False
    is_stranger: bool = False
    created_at_ms: Optional[int] = None
    self_only: bool = False
    callback_code: str = ""

    def __str__(self) -> str:
        who = "self" if self.is_self else self.peer
        return f"{who}->{self.peer}|{self.id}|#{self.seq}|{self.type}\n{self.content}"
