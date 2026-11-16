# encoding:utf-8

"""Threads of its own for each kind of blocking call a tool makes.

A screen grab (Pillow over XCB) and a CDN fetch can both hang, and a
``wait_for`` that gives up on one cannot stop its thread. On asyncio's one
default executor, a few hung grabs would leave every fetch queued behind
them, and the reverse. So each kind gets its own few threads, and a thread
counts as busy until its call returns, not until its caller stops waiting:
once every thread of a kind is held by a hung call, the next call of that
kind is refused at once (``RUNTIME_UNAVAILABLE``, ``workers_busy``) rather
than queued to time out. The threads are daemons, so a hung one never holds
up the process's exit.
"""

import asyncio
import threading

from douyin4u.service.errors import ServiceError


class Workers:
    def __init__(self, name: str, size: int, *, component: str):
        self._name = name
        self._slots = threading.BoundedSemaphore(size)
        self._component = component

    async def run(self, timeout_s: float, fn, *args):
        """``fn(*args)`` on a thread of this kind; ``asyncio.TimeoutError`` after ``timeout_s``."""
        if not self._slots.acquire(blocking=False):
            raise ServiceError("RUNTIME_UNAVAILABLE", "Every worker for this call is still busy with an earlier one.",
                               details={"component": self._component, "reason_code": "workers_busy"})
        loop = asyncio.get_running_loop()
        future = loop.create_future()

        def settle(result, error):
            if not future.done():  # the caller may have stopped waiting
                if error is None:
                    future.set_result(result)
                else:
                    future.set_exception(error)

        def work():
            try:
                result, error = fn(*args), None
            except Exception as e:
                result, error = None, e
            finally:
                self._slots.release()
            try:
                loop.call_soon_threadsafe(settle, result, error)
            except RuntimeError:
                pass  # the caller's loop has closed

        try:
            threading.Thread(target=work, name=self._name, daemon=True).start()
        except BaseException:
            self._slots.release()
            raise
        return await asyncio.wait_for(future, timeout_s)
