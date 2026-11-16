# encoding:utf-8

"""douyin4u -- Douyin private messages, driven through the web chat page.

    from douyin4u import Douyin

    dy = Douyin("http://127.0.0.1:9222", marks_path="inbound_marks.json")
    if dy.start():
        dy.enable_receiving_msg()
        msg = dy.get_msg()                  # a DyMsg (queue.Empty after a second of nothing)
        handle = dy.submit_text("收到", msg.peer)
        result = handle.wait()              # SendResult: status, sent, total, lines, reason

See client.py for what the client does and why, and docs/RPA_NOTES.md for the
page research behind it.
"""

from douyin4u.browser import CHAT_URL, DEFAULT_CDP_URL, focus_chat_tab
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
from douyin4u.dymsg import TYPE_TEXT, TYPE_VOICE, DyMsg
from douyin4u.humanize import SendBudget, in_daily_window, parse_daily_window
from douyin4u.ingest import Sink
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
    LineOutcome,
    SendResult,
    reply_lines,
)

__version__ = "0.1.0"

__all__ = [
    "CHAT_URL", "DEFAULT_CDP_URL", "focus_chat_tab",
    "Douyin", "DyMsg", "SendHandle", "Sink", "SendResult", "LineOutcome", "TYPE_TEXT", "TYPE_VOICE",
    "LINE_SENT", "LINE_NOT_SENT", "LINE_UNCONFIRMED",
    "PAGE_STATES", "PAGE_READY", "PAGE_LOGGED_OUT", "PAGE_CHALLENGE", "PAGE_WRONG_PAGE",
    "PAGE_LOADING", "PAGE_CHAT_NOT_RENDERED", "PAGE_UNREADABLE",
    "STATUS_OK", "STATUS_PARTIAL", "STATUS_UNCONFIRMED", "STATUS_FAILED", "STATUS_NOT_RUNNING",
    "STATUS_TIMEOUT", "STATUS_CANCELLED",
    "STATUS_EMPTY",
    "SendBudget", "parse_daily_window", "in_daily_window",
    "alnum_only", "reply_lines",
]
