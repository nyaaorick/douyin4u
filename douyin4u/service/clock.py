# encoding:utf-8

"""Time and identifiers, in the forms the contract uses.

Every time the service stores is epoch milliseconds; every time it returns
is a ``Timestamp`` (RFC 3339, UTC, millisecond precision, ``Z``). Ids are
prefixed ULIDs (``job_``, ``med_``, ...): sortable by creation, and of the
shape wechat-heron's HTTP routes accept in a path.
"""

import os
import time
from datetime import datetime, timezone

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def ms_to_timestamp(ms: int) -> str:
    moment = datetime.fromtimestamp(ms / 1000, tz=timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{ms % 1000:03d}Z"


def timestamp_to_ms(text: str) -> int:
    """Parse an RFC 3339 timestamp; ``ValueError`` when it is not one."""
    moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if moment.tzinfo is None:
        raise ValueError("timestamp has no offset")
    return int(moment.timestamp() * 1000)


def new_id(prefix: str, at_ms: int = None) -> str:
    """``<prefix>_<ULID>``: 48 bits of milliseconds, 80 random bits."""
    value = ((now_ms() if at_ms is None else at_ms) << 80) | int.from_bytes(os.urandom(10), "big")
    chars = []
    for _ in range(26):
        chars.append(_CROCKFORD[value & 31])
        value >>= 5
    return f"{prefix}_{''.join(reversed(chars))}"
