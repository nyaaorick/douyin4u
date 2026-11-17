# encoding:utf-8

"""douyin4u -- Douyin private messages, driven through the web chat page.

    from douyin4u import Douyin

    dy = Douyin("http://127.0.0.1:38917", marks_path="inbound_marks.json")   # the debug port is always yours
    if dy.start():
        dy.enable_receiving_msg()
        msg = dy.get_msg()                  # a DyMsg (queue.Empty after a second of nothing)
        handle = dy.submit_text("收到", msg.peer)
        result = handle.wait()              # SendResult: status, sent, total, lines, reason

A host that keeps what is read itself (the MCP service) names a sink instead
of reading get_msg, and says what a new fan's history is and when a
conversation may be opened:

    dy = Douyin(cdp_url, sink=my_sink,       # ingest.Sink: position, on_roster, on_messages
                first_start_ms=stored_first_ready, active_hours="09:00-23:30")

See client.py for what the client does and why, and docs/RPA_NOTES.md for the
page research behind it.
"""

from douyin4u.browser import CHAT_URL, focus_chat_tab
from douyin4u.client import Douyin, SendHandle
from douyin4u.loop import (
    PAGE_CHALLENGE,
    PAGE_CHAT_NOT_RENDERED,
    PAGE_LOADING,
    PAGE_LOGGED_OUT,
    PAGE_READY,
    PAGE_STATES,
    PAGE_UNREADABLE,
    PAGE_WRONG_PAGE,
)
from douyin4u.dymsg import TYPE_IMAGE, TYPE_TEXT, TYPE_UNKNOWN, TYPE_VOICE, DyImage, DyMsg
from douyin4u.humanize import SendBudget, estimate_send_ms, in_daily_window, parse_daily_window
from douyin4u.ingest import Sink
from douyin4u.status import Status
from douyin4u.outbound import (
    alnum_only,
    LINE_NOT_SENT,
    LINE_SENT,
    LINE_UNCONFIRMED,
    STATUS_EMPTY,
    STATUS_FAILED,
    STATUS_NOT_RUNNING,
    STATUS_OK,
    STATUS_PARTIAL,
    STATUS_CANCELLED,
    STATUS_TIMEOUT,
    STATUS_UNCONFIRMED,
    ImageLine,
    LineOutcome,
    SendResult,
    reply_lines,
)

__version__ = "0.1.0"

__all__ = [
    "CHAT_URL", "focus_chat_tab",
    "Douyin", "Sink", "Status", "DyMsg", "DyImage", "SendHandle", "SendResult", "LineOutcome", "ImageLine",
    "TYPE_TEXT", "TYPE_VOICE", "TYPE_IMAGE", "TYPE_UNKNOWN",
    "LINE_SENT", "LINE_NOT_SENT", "LINE_UNCONFIRMED",
    "PAGE_STATES", "PAGE_READY", "PAGE_LOGGED_OUT", "PAGE_CHALLENGE", "PAGE_WRONG_PAGE",
    "PAGE_LOADING", "PAGE_CHAT_NOT_RENDERED", "PAGE_UNREADABLE",
    "STATUS_OK", "STATUS_PARTIAL", "STATUS_UNCONFIRMED", "STATUS_FAILED", "STATUS_NOT_RUNNING",
    "STATUS_TIMEOUT", "STATUS_CANCELLED",
    "STATUS_EMPTY",
    "SendBudget", "estimate_send_ms", "parse_daily_window", "in_daily_window",
    "alnum_only", "reply_lines",
]
