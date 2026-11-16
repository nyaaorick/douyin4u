# encoding:utf-8

"""Is the page still shaped the way the scripts read it? (S24)

The scripts read Douyin's page through test hooks, class names and React fiber
props that can change on any front-end deploy. ``scripts.JS_CHECK_SELECTORS``
counts what the page offers of each handle (``selectors.HEALTH_CHECKS``) and
this judges the count, purely: ``ok``, ``stale`` with the names of what is
missing, or ``unknown`` when the page shows no chat to compare with. The page
thread runs the script on a schedule (``Douyin(selector_check_seconds=...)``) and
publishes the answer in ``status().selector_health``; ``tools/smoke_test.py``
prints it for a person.

A handle counts only where it can be expected: the roster's on any chat page,
the composer's and the message list's while a conversation is open. A page with
no conversation open says nothing about them, and a page with neither a roster
nor a composer is not a chat to judge (a login page, an inbox with no
conversations: the page state names those).
"""

from douyin4u.page.selectors import HEALTH_CHECKS
from douyin4u.status import SelectorHealth

STATUS_OK = "ok"
STATUS_STALE = "stale"
STATUS_UNKNOWN = "unknown"


def selector_health(result, at_ms: int) -> SelectorHealth:
    """Judge JS_CHECK_SELECTORS's answer, taken at *at_ms* (epoch ms)."""
    found = result.get("found") if isinstance(result, dict) else None
    if not isinstance(found, dict):
        return SelectorHealth(STATUS_UNKNOWN, at_ms, ())
    read = result.get("read") if isinstance(result.get("read"), dict) else {}

    open_hooks = any(found.get(c["name"]) for c in HEALTH_CHECKS if c["group"] == "open")
    # The highlighted row names an open conversation too, so its composer and
    # list are expected even when their own hooks are the ones that changed.
    is_open = open_hooks or bool(result.get("active_row"))
    if not (found.get("row") or open_hooks):
        return SelectorHealth(STATUS_UNKNOWN, at_ms, ())

    failing = []
    for check in HEALTH_CHECKS:
        if check["group"] == "open" and not is_open:
            continue
        if not found.get(check["name"]):
            failing.append(check["name"])
        elif check["fiber"] and not read.get(check["name"]):
            failing.append(f"fiber:{check['fiber']}")
    return SelectorHealth(STATUS_STALE if failing else STATUS_OK, at_ms, tuple(failing))
