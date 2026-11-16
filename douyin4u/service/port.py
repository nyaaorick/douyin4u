# encoding:utf-8

"""The seam between the service and the page: everything one needs of the other.

The service never touches the page. The library's page thread does, and it
meets the service only through what is defined here: it hands the service
what it read (``IngestSink``), and it reads back the positions the service
persisted. Kept narrow on purpose -- each name here is a promise the library
has to keep, and a name nobody needs is a promise nobody can check.

Plain data only: nothing here imports Playwright or the service's storage.
"""

from dataclasses import dataclass, field
from typing import Mapping, Optional, Protocol, Sequence

# Douyin's own numeric message type for an IM image (measured 2026-11-16).
RAW_TYPE_IMAGE = 27


@dataclass(frozen=True)
class RosterRow:
    """One conversation row the roster rendered at a read.

    ``conversation_id`` is the fan's ``secUid``, read from the row's own
    conversation object. ``last_message_at_ms`` is the ``createdAt`` of the
    row's last message, or None when the page gave none.
    """

    conversation_id: str
    nickname: str
    stranger: bool = False
    last_message_at_ms: Optional[int] = None


@dataclass(frozen=True)
class PageImage:
    """What a type-27 message carries to fetch its picture later.

    ``skey`` is the AES-256 key as hex; ``urls`` maps a variant
    (``original``, ``large``, ``thumbnail``) to its signed CDN URL;
    ``data_size`` is the original's size in bytes, when given.
    """

    skey: str
    urls: Mapping[str, str]
    data_size: Optional[int] = None


@dataclass(frozen=True)
class PageMessage:
    """One message the page showed, past its conversation's position.

    ``server_id`` is Douyin's message id, the only thing "new" is decided
    on; ``seq`` is its ``indexInConversationV2``. ``type`` is the contract's
    word (``text``, ``voice``, ``image``, ...); ``raw_type`` Douyin's number.
    ``text`` is None for an image, and for a voice note whose transcript did
    not arrive in time.
    """

    server_id: str
    seq: int
    is_self: bool
    type: str
    text: Optional[str] = None
    raw_type: Optional[int] = None
    created_at_ms: Optional[int] = None
    self_only: bool = False
    image: Optional[PageImage] = field(default=None)


class IngestSink(Protocol):
    """What the service gives the page thread. Every call is a short write.

    ``on_messages`` stores the messages and moves the conversation's
    position in one transaction, and raises when it cannot: the page thread
    then keeps its own idea of what is new unchanged and reads the same
    messages again later. ``on_roster`` is called on every roster read.
    """

    def first_start_ms(self) -> int: ...

    def positions(self) -> Mapping[str, int]: ...

    def on_roster(self, rows: Sequence[RosterRow]) -> None: ...

    def on_messages(self, conversation_id: str, messages: Sequence[PageMessage], position: int) -> None: ...
