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

from dataclasses import dataclass, field
from typing import Optional, Tuple

# Before the page thread has classified the tab even once, and while it
# repairs a lost browser or tab (supervisor.py).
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
class BrowserStatus:
    """The browser as the page side sees it.

    ``process`` is wechat-heron's client-process vocabulary: ``starting``,
    ``running``, ``exited`` (it died; a restart may follow), ``backoff``
    (waiting to restart it), ``failed`` (the restarts are spent), ``stopped``
    (stopped with the client, or never started). ``pid`` and
    ``started_at_ms`` belong to a Chrome this client started, None for one it
    found running. ``restart_count`` and ``reload_count`` count the repairs
    since the client was made. ``debug_port_answers``: DevTools answered at
    the last look, None before any.
    """

    name: str = "Google Chrome"
    version: Optional[str] = None
    process: str = STATE_STARTING
    pid: Optional[int] = None
    started_at_ms: Optional[int] = None
    restart_count: int = 0
    reload_count: int = 0
    debug_port_answers: Optional[bool] = None


@dataclass(frozen=True)
class Status:
    """A snapshot of the page side.

    ``state`` is one of ``loop.PAGE_STATES``, or ``"starting"`` before the
    first check and during a repair; ``detail`` what the tab shows for it
    (where it went, the read error, the repair under way), or None.
    ``checked_at_ms`` is the heartbeat above (epoch ms, the client's clock),
    None before the first check. ``thread_running``: the page thread is alive
    and has not been asked to stop. ``selector_health`` is the last scheduled
    check of the page's selectors.

    ``lost``: the browser or the chat tab is gone; ``repairing``: the page
    thread is re-attaching, reopening or restarting it (both False once a
    repair has given up: ``lost`` alone then). ``reload_available``: the
    hourly reload of the owner's repair rule is unspent, there is a tab to
    reload, and the tab's state is one this client reloads (never
    ``chat_not_rendered`` by default: supervisor.py). ``returns_spent``: the
    last returns of a tab off the chat page did not bring it back, and no
    more are made until it is back on the chat page (loop.py).
    ``browser`` is the browser block.
    """

    state: str = STATE_STARTING
    detail: Optional[str] = None
    checked_at_ms: Optional[int] = None
    thread_running: bool = False
    lost: bool = False
    repairing: bool = False
    reload_available: bool = False
    returns_spent: bool = False
    selector_health: SelectorHealth = SelectorHealth()
    browser: BrowserStatus = field(default_factory=BrowserStatus)
