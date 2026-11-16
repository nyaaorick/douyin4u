# encoding:utf-8

"""A page side for the service's tests: the port of douyin4u/service/port.py,
with nothing behind it.

``FakeChannel`` reports whatever page state a test sets, answers with a fresh
heartbeat while its "page thread" runs, and records the sink the service
hands it, so a test can play the page thread by calling the sink itself.
"""

import dataclasses

from douyin4u.service.clock import now_ms
from douyin4u.service.port import BrowserStatus, PageStatus


class FakeChannel:
    def __init__(self, **status):
        base = dict(state="ready", thread_running=True, browser=BrowserStatus(process="running", pid=4242))
        base.update(status)
        self.status = PageStatus(**base)
        # While True, every snapshot carries a heartbeat of "just now".
        self.heartbeat = True
        self.sink = None
        self.started = False
        self.stopped = False

    # -------------------------------------------------------------- the port
    def start(self, sink) -> None:
        self.sink = sink
        self.started = True

    def stop(self) -> None:
        self.stopped = True

    def page_status(self) -> PageStatus:
        if self.heartbeat and self.status.thread_running:
            return dataclasses.replace(self.status, checked_at_ms=now_ms())
        return self.status

    # ----------------------------------------------------------- test knobs
    def set(self, **changes) -> None:
        self.status = dataclasses.replace(self.status, **changes)
