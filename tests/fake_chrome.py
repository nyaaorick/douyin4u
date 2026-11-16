# encoding:utf-8

"""Stand-ins for Chrome's process and for the clock, so supervision is tested
without starting anything and without waiting.

``ChromeLaunches`` replaces ``subprocess.Popen`` in douyin4u.browser: every
launch is a ``FakeChrome`` that records its command line and the signals it
got, and dies when a test says so. Its pids are far above any real pid
(Linux's ceiling is 4194304), so nothing real is ever signalled through one.
"""

import io
import subprocess

_FAKE_PID_BASE = 9_000_000


class FakeChrome:
    """``subprocess.Popen`` as Chrome, with no process behind it.

    ``exit_code`` set: it exited at once with that code. ``ignores_term``:
    SIGTERM does nothing, as with a wedged browser, so only SIGKILL ends it.
    """

    def __init__(self, args, *, pid, kwargs, exit_code=None, stderr=b"", ignores_term=False):
        self.args = list(args)
        self.kwargs = kwargs
        self.pid = pid
        self.returncode = exit_code
        self.stderr = io.BytesIO(stderr)
        self.ignores_term = ignores_term
        self.signals = []

    def poll(self):
        return self.returncode

    def die(self, code=-11):
        """Exit now, as a crash would (SIGSEGV by default)."""
        self.returncode = code

    def terminate(self):
        self.signals.append("TERM")
        if not self.ignores_term and self.returncode is None:
            self.returncode = -15

    def kill(self):
        self.signals.append("KILL")
        if self.returncode is None:
            self.returncode = -9

    def wait(self, timeout=None):
        if self.returncode is None:
            raise subprocess.TimeoutExpired(self.args, timeout)
        return self.returncode


class ChromeLaunches:
    """Every Chrome a test started, oldest first. ``then(**behaviour)`` sets
    what the following launches do (FakeChrome's keywords)."""

    def __init__(self):
        self.procs = []
        self._behaviour = {}

    def then(self, **behaviour):
        self._behaviour = behaviour
        return self

    def __call__(self, args, **kwargs):
        proc = FakeChrome(args, pid=_FAKE_PID_BASE + len(self.procs), kwargs=kwargs, **self._behaviour)
        self.procs.append(proc)
        return proc

    @property
    def last(self) -> FakeChrome:
        return self.procs[-1]


class Clock:
    """Epoch milliseconds that move only when a test moves them."""

    def __init__(self, ms=1_789_000_000_000):
        self.ms = ms

    def __call__(self):
        return self.ms

    def advance(self, ms):
        self.ms += int(ms)
