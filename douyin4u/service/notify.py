# encoding:utf-8

"""A change counter that wakes async long-polls from any thread.

The page thread and the job executor write the index from their own threads;
a ``wait_ms`` long-poll waits on the event loop. ``bump()`` is called after a
commit and wakes every waiter through its own loop's ``call_soon_threadsafe``,
so a waiter returns the moment the write lands rather than on a poll tick.
"""

import asyncio
import threading


class Signal:
    def __init__(self):
        self._lock = threading.Lock()
        self._version = 0
        self._waiters = set()

    @property
    def version(self) -> int:
        return self._version

    def bump(self) -> None:
        with self._lock:
            self._version += 1
            waiters = list(self._waiters)
        for loop, event in waiters:
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:
                pass  # that waiter's loop has closed; it is not waiting any more

    async def wait(self, seen: int, timeout_s: float) -> bool:
        """Until the version moves past ``seen`` (True) or ``timeout_s`` ends (False)."""
        entry = (asyncio.get_running_loop(), asyncio.Event())
        with self._lock:
            if self._version != seen:
                return True
            self._waiters.add(entry)
        try:
            await asyncio.wait_for(entry[1].wait(), max(0.0, timeout_s))
            return True
        except asyncio.TimeoutError:
            return False
        finally:
            with self._lock:
                self._waiters.discard(entry)
