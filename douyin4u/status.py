# encoding:utf-8

"""What the page side says about itself, read from any thread.

``Douyin.status()`` answers a ``Status``: plain, frozen data that the page
thread published, never a read of the page. A host asks it as often as it
likes (the MCP service's ``douyin_account_status``), and the answer comes
back at once even while the page thread is typing a minute-long reply, is
waiting out a reload, or has hung -- which is what ``checked_at_ms`` is for:
the time of the page thread's last classification of the tab, its heartbeat.
A thread that stopped checking is told apart from one whose page stays the
same by that time going stale, not by the state it last saw.

The field names are the MCP service's (``douyin4u/service/port.py``'s
``PageStatus``), so the service's adapter copies them across one for one.
"""

from dataclasses import dataclass
from typing import Optional, Tuple

# Before the page thread has classified the tab even once.
STATE_STARTING = "starting"


@dataclass(frozen=True)
class SelectorHealth:
    """The last check of the page's selectors (page/health.py): ``status`` is
    ``ok``, ``stale`` (``failing`` names what the page no longer offers) or
    ``unknown`` (never checked, or a page with no chat to compare); the time is
    the client's clock, epoch ms."""

    status: str = "unknown"
    checked_at_ms: Optional[int] = None
    failing: Tuple[str, ...] = ()


@dataclass(frozen=True)
class Status:
    """A snapshot of the page side.

    ``state`` is one of ``loop.PAGE_STATES``, or ``"starting"`` before the
    first check; ``detail`` what the tab shows for it (where it went, the read
    error), or None. ``checked_at_ms`` is the heartbeat above (epoch ms, the
    client's clock), None before the first check. ``thread_running``: the page
    thread is alive and has not been asked to stop. ``selector_health`` is
    the last scheduled check of the page's selectors.
    """

    state: str = STATE_STARTING
    detail: Optional[str] = None
    checked_at_ms: Optional[int] = None
    thread_running: bool = False
    selector_health: SelectorHealth = SelectorHealth()
