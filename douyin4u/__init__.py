# encoding:utf-8

"""douyin4u -- Douyin private messages, driven through the web chat page.

The MCP service (``douyin4u.service``) is the one host of this client. It names
a sink that keeps what the page thread reads and each fan's position, says what
a new fan's history is and when a conversation may be opened, and queues sends:

    from douyin4u.client import Douyin

    dy = Douyin(cdp_url, sink=my_sink,       # ingest.Sink: position, on_roster, on_messages
                first_start_ms=stored_first_ready, active_hours="09:00-23:30")
    if dy.start():                           # the debug port is always yours
        handle = dy.submit_text("收到", sec_uid, on_change=on_send_change)
        # on_change(handle) hears it taken and ended; once handle.done:
        result = handle.result               # SendResult: status, sent, total, lines, reason

Nothing is re-exported here: a name is imported from the module that defines
it. See client.py for what the client does and why.
"""

__version__ = "0.1.0"
