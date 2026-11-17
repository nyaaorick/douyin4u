# encoding:utf-8

"""The browser under the page thread: Chrome, the attach, and the tab.

``Douyin`` (client.py) owns the thread; this mixin is what that thread does
about the browser itself rather than the page in it: start Chrome when
nothing answers on the debug port, attach over CDP, choose the chat tab, and
let go of the connection on the way out. Every call here runs on the page
thread: Playwright's sync objects belong to the thread that made them. It
relies on what ``Douyin.__init__`` sets (``cdp_url``, ``chat_url``, the launch
settings, ``last_error``, ``_clock``).

A Chrome this client starts is its child (``browser.ChromeProcess``): it
knows the pid, keeps the stderr, reads the exit code, and stops it when the
client is stopped. A browser that already answered on the debug port is
someone else's: attached to, never started or stopped.

Repair is the owner's rule (Q5, 2026-11-16; contract, douyin_account_status,
Repair), and no more: when the chat tab or the connection is lost, re-attach
over CDP and find the chat tab again, or open one; restart Chrome only when
it is dead -- its process exited, or its debug port stopped answering -- and
only a Chrome this client started. Each attempt is one ``_repair_step`` on
the page thread, the waits between them grow, and once they are spent the
client reports itself lost and stops, for a person. A first attach that
fails is a loss like any other and gets the same steps (``_begin_running``),
unless Chrome's launch was refused, which no step can mend. A tab that is there and
stuck -- ``page_unreadable`` for 60 s -- is reloaded, at most once an hour
(``_reload_if_stuck``); a logged-out or challenged page is never touched, and
neither is ``chat_not_rendered``, which a challenge the selectors miss can read
as: that reload stays off until a main-site challenge has been seen in a
logged-in session and is recognised (``_reload_allowed``).
Both budgets outlive this client: a host that restarts (a crash loop included) must not hand a fresh one to the
next, so ``Douyin`` takes the time of the last reload and the times of the last restarts in at construction and
reports them out, through ``on_repair_times``, each time one is spent, before the page is touched or Chrome is
started again. The library keeps no store of its own (``_init_supervision``).
Every action and its outcome reaches the page-state listeners as the state
``starting`` (the contract's state while the service repairs) with what was
done in ``detail``; a repair that worked is followed by the tab's own state.
"""

import dataclasses
import logging
import threading
import time
from typing import Callable, Optional, Sequence, Tuple
from urllib.parse import urlparse

from douyin4u.browser import CHAT_URL, ChromeProcess, debug_port_answers, on_douyin_site
from douyin4u.browser import on_chat_page as _on_chat_page
from douyin4u.loop import _NAVIGATE_TIMEOUT_MS, _SPA_SETTLE_MS
from douyin4u.page.chat_page import ChatPage
from douyin4u.status import STATE_STARTING, BrowserStatus

logger = logging.getLogger(__name__)

# How long a browser this client just started is given to put its first tab
# on the chat page. Only applied to a browser started here: one that was
# already running has had its whole lifetime to get there, and waiting on it
# would only delay an honest "no tab is on the chat page".
_LAUNCHED_TAB_WAIT_SECONDS = 20.0
_TAB_POLL_SECONDS = 0.5

# The waits after each failed repair step of one loss (and after each repair
# that did not hold through a pass): about half a minute in all, then six
# steps are spent and a person is needed. The owner's rule numbers none of
# this; it only must end.
_REPAIR_WAITS_MS = (1000, 2000, 4000, 8000, 16000)
_REPAIR_STEPS = len(_REPAIR_WAITS_MS) + 1

# How many restarts of a dead Chrome the service makes by itself: wechat-
# heron's client restart budget, 5 in 600 s (its 06-contracts-runtime.md).
# The Douyin contract leaves the number open ("How many in a row use the
# limit up has no number yet"), so the one already in force on the other
# channel is used until the owner sets one.
RESTART_LIMIT = 5
RESTART_WINDOW_MS = 600_000
# The wait before the 1st..5th restart in the window, counted from the one
# before it: a Chrome that keeps dying is restarted more and more slowly.
_RESTART_WAITS_MS = (0, 2000, 4000, 8000, 16000)
# A Chrome that runs and whose debug port has not answered for this long is
# dead by the contract's second test ("its debug port does not answer").
_PORT_SILENT_MS = 10_000

# The owner's rule (Q5): reload the tab at most once an hour, and only after
# it has been stuck in one of these for 60 s. Never for logged_out or
# challenge: a person is at the page, and nothing touches it. Nor for
# chat_not_rendered unless the client is told to (_reload_allowed).
STUCK_STATES = ("chat_not_rendered", "page_unreadable")
RELOAD_AFTER_STUCK_MS = 60_000
RELOAD_INTERVAL_MS = 3_600_000


# (the time of the last reload or None, the times of the restarts still in RESTART_WINDOW_MS): what a host keeps so
# that a restart of its own does not reset the budgets.
RepairTimesListener = Callable[[Optional[int], Tuple[int, ...]], None]


def _sync_playwright():
    """Playwright's sync entry point. A function so tests can replace it."""
    from playwright.sync_api import sync_playwright
    return sync_playwright()


def first_douyin_tab(browser, chat_url: str = CHAT_URL):
    """The tab of a Playwright *browser* on the chat page, else the first on
    the chat page's site, else None: one pass over its tabs. The client's
    choice when it attaches, and tools/smoke_test.py's."""
    douyin_tab = None
    for ctx in browser.contexts:
        for pg in ctx.pages:
            try:
                url = pg.url or ""
            except Exception as e:
                logger.debug(f"[Douyin4u] skipping a tab whose URL could not be read: {e}")
                continue
            if _on_chat_page(url, chat_url):
                return pg
            if douyin_tab is None and on_douyin_site(url, chat_url):
                douyin_tab = pg
    return douyin_tab


_LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


def _debug_port(cdp_url: str):
    """The port written in *cdp_url*, or None when there is none."""
    try:
        return urlparse(cdp_url or "").port
    except ValueError:
        return None


@dataclasses.dataclass(frozen=True)
class Supervision:
    """What the page thread publishes about the browser and its repair: one
    frozen record, replaced whole, so ``status()`` on another thread reads
    one moment's facts and never touches the page or the process."""

    lost: bool = False
    repairing: bool = False
    last_reload_ms: Optional[int] = None
    browser: BrowserStatus = dataclasses.field(default_factory=BrowserStatus)


class BrowserSupervisor:
    """The page thread's hold on the browser, mixed into ``Douyin``. See the module docstring."""

    def _init_supervision(self, last_reload_ms: Optional[int] = None, restart_times_ms: Sequence[int] = (),
                          on_repair_times: Optional[RepairTimesListener] = None) -> None:
        """The supervisor's own fields; called by ``Douyin.__init__``, which has set ``_clock``.

        The budgets start from what the host kept (see the module docstring). A time ahead of the clock, which was
        set back since, counts as now: the budget is then spent for the hour or the window from now, not for as
        long as the clock stays behind."""
        now = self._clock()
        self._supervision = Supervision(last_reload_ms=None if last_reload_ms is None else min(last_reload_ms, now))
        self._on_repair_times = on_repair_times
        # Repair steps taken since the last pass that held, and when the
        # next may run (the client's clock).
        self._repair_steps = 0
        self._repair_due_ms = 0
        self._lost_why = ""
        # When this client restarted its Chrome, within RESTART_WINDOW_MS;
        # since when that Chrome's debug port has been silent; and whether
        # the next attach is to a Chrome that is still opening its first tab.
        self._restarts = sorted(min(at, now) for at in restart_times_ms)
        self._port_silent_since = None
        self._just_restarted = False
        # Since when the tab has been stuck (STUCK_STATES), by the client's clock.
        self._stuck_since_ms = None
        # The Chrome this client started, once it has; None for a browser it
        # found already running.
        self._chrome = None
        # cleanup() and the page thread's exit decide together who stops
        # that Chrome: see _exit_supervision.
        self._exit_lock = threading.Lock()
        self._stopping = False
        self._exited = True

    def _begin_running(self, attached: bool) -> bool:
        """Decide, as the first attach ends, whether the page thread goes on to its loop, and publish it:
        ``_running`` says so. It does when the attach worked and when it failed in a way another try can mend,
        which is then repaired as a lost connection is (the loop's steps, reported as ``starting``). It does
        not when the service is being stopped (a repair would only race the stop), nor when Chrome was never
        started because its path, a flag or the profile was refused (``browser.ChromeProcess.start``): every
        step would find the same, and a person has to look."""
        with self._exit_lock:
            going = not self._stopping and (attached or not self._launch_refused())
            self._running = going
        if going and not attached:
            self._note_lost(self.last_error)
        return going

    def _launch_refused(self) -> bool:
        return self._chrome is not None and self._chrome.pid is None

    def _attach(self) -> bool:
        """Launch-if-needed, attach, and find a Douyin tab. False says why in
        ``last_error``; every early return after Playwright started leaves
        the teardown to ``_main``, on this thread -- the driver is a node child
        of the host process, and nothing else would ever stop one a failed
        start abandoned."""
        launched = False
        if not debug_port_answers(self.cdp_url):
            if not self.launch_browser:
                self.last_error = (
                    f"no browser is listening at {self.cdp_url}, and starting one is "
                    "switched off - start it yourself with --remote-debugging-port on "
                    f"that port, open {self.chat_url} and log in."
                )
                logger.warning(f"[Douyin4u] {self.last_error}")
                return False
            detail = self._launch_chrome()
            if detail:
                self.last_error = detail
                logger.warning(f"[Douyin4u] {detail}")
                return False
            launched = True

        logger.info(f"[Douyin4u] connecting to the browser at {self.cdp_url}...")
        try:
            self._playwright = _sync_playwright().start()
            self._browser = self._connect()
        except Exception as e:
            self.last_error = str(e)
            logger.warning(f"[Douyin4u] could not attach to a browser at {self.cdp_url}: {e}")
            return False

        self._publish_browser(version=getattr(self._browser, "version", None), debug_port_answers=True,
                              **self._process_facts())
        self._page = self._find_or_open_chat_page(
            _LAUNCHED_TAB_WAIT_SECONDS if launched else 0.0
        )
        if self._page is None:
            self.last_error = (
                f"no browser tab is on a Douyin page; open {self.chat_url} "
                "and log in, then start again."
            )
            logger.warning(f"[Douyin4u] {self.last_error}")
            return False
        return True

    # ------------------------------------------------------------ status
    def _publish(self, **changes) -> None:
        """Replace the published record with *changes* applied. Page thread
        only, or cleanup() once that thread has ended: never two writers."""
        self._supervision = dataclasses.replace(self._supervision, **changes)

    def _publish_browser(self, **changes) -> None:
        self._publish(browser=dataclasses.replace(self._supervision.browser, **changes))

    def _process_facts(self) -> dict:
        """The browser block's process fields, from the Chrome this client
        started, or for a browser it found running (no pid of its own)."""
        chrome = self._chrome
        if chrome is None:
            return {"process": "running", "pid": None, "started_at_ms": None}
        if chrome.pid is None:
            process = "stopped"
        else:
            process = "running" if chrome.exit_code() is None else "exited"
        return {"process": process, "pid": chrome.pid, "started_at_ms": chrome.started_at_ms}

    def _supervision_fields(self, reload_allowed: bool = True) -> dict:
        """The status fields this module owns, for ``Douyin.status()``.
        ``reload_available`` is worked out at the read from the published
        time of the last reload, so an hour going by shows at once;
        ``reload_allowed`` is the last reading's (``_reload_allowed``)."""
        published = self._supervision
        can_reload = self._running and self._chat is not None and not published.lost and reload_allowed
        return {"lost": published.lost, "repairing": published.repairing,
                "reload_available": can_reload and self._reload_unspent(published, self._clock()),
                "browser": published.browser}

    def _reload_allowed(self, state: str) -> bool:
        """May a tab in *state*, the reading just taken, be reloaded?

        ``chat_not_rendered`` is not (final review, 2026-11-16; kept, ruled
        2026-11-17): a fresh profile with no chat and a challenge the selectors
        miss both read so, and a reload would be under the person at the page.
        The switch, ``reload_uncovered_not_rendered``, stays off until a
        challenge of the main site has been seen in a logged-in session and is
        recognised: the logged-out half of the matter is met, the challenge
        half is recorded only when Douyin shows one. With it on, an uncovered
        one is; a chat something covers never is. Every other state may be."""
        if state != "chat_not_rendered":
            return True
        return self._reload_uncovered_not_rendered and not self._covered

    @staticmethod
    def _reload_unspent(published: Supervision, now: int) -> bool:
        return published.last_reload_ms is None or now - published.last_reload_ms >= RELOAD_INTERVAL_MS

    def _report_repair_times(self) -> None:
        """Tell the host the budgets as they now stand. Called before the reload or the restart it counts: a crash in
        the middle of one must not leave it free. A host that cannot keep them is logged and does not stop the
        repair: the budget still holds in this process, and the page is stuck or Chrome dead now."""
        if self._on_repair_times is None:
            return
        try:
            self._on_repair_times(self._supervision.last_reload_ms, tuple(self._restarts))
        except Exception as e:
            logger.error(f"[Douyin4u] the host could not keep the repair times: {e}")

    def _launch_chrome(self) -> str:
        """Start Chrome as this client's child and wait for its debug port:
        ``""``, or why there is no browser to attach to. A Chrome that started
        and never answered is stopped again: it would hold the profile, and
        the next start would find it locked."""
        if self._chrome is None:
            # The client refuses a CDP URL without a port when it is made.
            self._chrome = ChromeProcess(self.browser_path, self.browser_flags, self.profile_dir,
                                         _debug_port(self.cdp_url),
                                         self.chat_url, clock=self._clock)
        detail = self._chrome.start() or self._chrome.wait_for_port()
        if detail:
            self._chrome.stop()
        self._publish_browser(**self._process_facts())
        return detail

    def _exit_supervision(self) -> None:
        """The page thread's last act: stop the Chrome it started if the
        client is being stopped. Under the lock cleanup() takes too, so that
        exactly one of the two stops it, whichever comes second."""
        with self._exit_lock:
            self._exited = True
            stop = self._stopping
        if stop:
            self._stop_chrome()

    def _stop_supervision(self, wait_seconds: Optional[float] = None) -> bool:
        """cleanup()'s half, from any thread: the page thread stops Chrome on
        its way out, or, when that thread has already ended, this does.
        True once the page thread has ended (or never ran).

        With ``wait_seconds``, the thread is waited for that long, and if it
        is still busy (typing a long reply, in a blocked page's 30 s wait, in
        a repair's) this stops the Chrome it started itself: a host's own
        stop has a deadline (compose's 30 s), and Chrome is asked first, so
        the profile is flushed. The page thread's next call on the page then
        fails, and it ends on its own; its own stop on the way out finds
        Chrome gone and does nothing. The browser block may then be written
        from two threads at once: at shutdown, a lost "stopped" costs
        nothing."""
        with self._exit_lock:
            self._stopping = True
            self._running = False
            stop = self._exited
        if stop:
            self._stop_chrome()
        thread = self._thread
        if thread is None or not thread.is_alive():
            return True
        if wait_seconds is None:
            return False
        thread.join(wait_seconds)
        if not thread.is_alive():
            return True
        logger.warning(f"[Douyin4u] the page thread is still busy after {wait_seconds:.0f}s; "
                       "stopping the Chrome it started without it")
        self._stop_chrome()
        return False

    def _stop_chrome(self) -> None:
        chrome = self._chrome
        if chrome is not None:
            chrome.stop()
            self._publish_browser(process="stopped")

    # ------------------------------------------------------------ repair
    def _tab_lost(self) -> str:
        """Why the tab or the browser is gone, or ``""`` while both are
        there. Cheap: Playwright's own bookkeeping and a poll of the Chrome
        this client started; nothing is asked of the page."""
        # Chrome's own exit first: the closed tab and the dropped connection
        # follow from it, and say less.
        chrome = self._chrome
        if chrome is not None and chrome.exit_code() is not None:
            return chrome.exit_detail()
        chat = self._chat
        if chat is None:
            return "no tab is attached"
        try:
            if chat.closed:
                return "the chat tab was closed"
            browser = self._browser
            if browser is not None and not browser.is_connected():
                return "the connection to the browser dropped"
        except Exception as e:
            return f"the tab cannot be checked ({e})"
        return ""

    def _check_lost(self) -> bool:
        """Is the tab or the browser lost (now, or still)? Notes a new loss."""
        if self._supervision.lost:
            return True
        why = self._tab_lost()
        if why:
            self._note_lost(why)
        return bool(why)

    def _note_lost(self, why: str) -> None:
        """The tab or the browser is gone: report it, and repair from now on."""
        if self._supervision.lost:
            return
        self._open_sec_uid = ""
        self._stuck_since_ms = None
        self._lost_why = why
        self._publish(lost=True, repairing=True)
        if self._chrome is not None:
            self._publish_browser(**self._process_facts())
        self._note_repair(f"lost: {why}; repairing")

    def _note_repair(self, detail: str) -> None:
        """A repair action or its outcome, told to the page-state listeners
        (see the module docstring)."""
        self._page_detail = detail
        self._note_page_state(STATE_STARTING, event=True)

    def _reload_if_stuck(self, state: str) -> bool:
        """Reload the tab if *state*, just published, has kept it stuck for
        RELOAD_AFTER_STUCK_MS and this hour's reload is unspent. True when
        it reloaded: the caller reads the tab again, and that read is the
        outcome."""
        now = self._clock()
        if state not in STUCK_STATES or not self._reload_allowed(state):
            self._stuck_since_ms = None
            return False
        if self._stuck_since_ms is None:
            self._stuck_since_ms = now
        stuck_ms = now - self._stuck_since_ms
        if stuck_ms < RELOAD_AFTER_STUCK_MS or not self._reload_unspent(self._supervision, now):
            return False
        detail = f" ({self._page_detail})" if self._page_detail else ""
        self._note_repair(f"reloading the tab: {state} for {stuck_ms / 1000:g} s{detail}; "
                          "the one reload of this hour")
        self._stuck_since_ms = None
        self._publish(last_reload_ms=now)
        self._report_repair_times()
        self._publish_browser(reload_count=self._supervision.browser.reload_count + 1)
        try:
            self._chat.reload(_NAVIGATE_TIMEOUT_MS)
            self._chat.wait(_SPA_SETTLE_MS)
        except Exception as e:
            self._note_repair(f"the reload failed: {e}")
        return True

    def _pass_held(self) -> None:
        """A pass of the loop went by with the tab in hand: the last repair
        held, and the next loss starts the count again (restarts keep
        theirs: RESTART_WINDOW_MS)."""
        self._repair_steps = 0
        self._repair_due_ms = 0
        self._port_silent_since = None

    def _repair_step(self) -> int:
        """One step of repairing a lost tab or browser. Returns how long to
        wait before the next step: 0 once it worked or has given up."""
        now = self._clock()
        if now < self._repair_due_ms:
            return self._repair_due_ms - now
        chrome = self._chrome
        if chrome is not None and chrome.exit_code() is not None:
            return self._restart_chrome(now, chrome.exit_detail())
        if self._repair_steps >= _REPAIR_STEPS:
            # Each step re-attached, and the tab was lost again before a
            # pass went by: that is no repair either.
            self._give_up(f"{self._lost_why}, again after each of {_REPAIR_STEPS} repairs")
            return 0
        self._repair_steps += 1
        if not debug_port_answers(self.cdp_url):
            self._publish_browser(debug_port_answers=False)
            if chrome is None:
                return self._retry_later(now, f"nothing answers on the debug port at {self.cdp_url}, and "
                                              "this client did not start that browser, so it does not restart it")
            if self._port_silent_since is None:
                self._port_silent_since = now
            silent_ms = now - self._port_silent_since
            if silent_ms >= _PORT_SILENT_MS:
                return self._restart_chrome(now, f"Chrome (pid {chrome.pid}) runs, but its debug port has not "
                                                 f"answered for {silent_ms / 1000:g} s")
            return self._retry_later(now, f"Chrome's debug port at {self.cdp_url} does not answer")
        self._port_silent_since = None
        self._publish_browser(debug_port_answers=True)
        error = self._reattach(_LAUNCHED_TAB_WAIT_SECONDS if self._just_restarted else 0.0)
        if error:
            return self._retry_later(now, error)
        self._just_restarted = False
        # Held only once a pass goes by (_pass_held); lost again before
        # that, the next step waits as after a failure.
        self._repair_due_ms = now + self._repair_wait_ms()
        self._publish(lost=False, repairing=False)
        self._publish_browser(**self._process_facts())
        logger.info("[Douyin4u] re-attached to the chat tab")
        return 0

    def _restart_chrome(self, now: int, why: str) -> int:
        """Restart the Chrome this client started, which is dead (*why*),
        within RESTART_LIMIT in RESTART_WINDOW_MS. Returns the wait before
        the next step."""
        self._restarts = [at for at in self._restarts if now - at < RESTART_WINDOW_MS]
        if len(self._restarts) >= RESTART_LIMIT:
            self._give_up(f"{why}; Chrome was restarted {RESTART_LIMIT} times in the last "
                          f"{RESTART_WINDOW_MS // 1000} s, the most the service does by itself", process="failed")
            return 0
        number = len(self._restarts) + 1
        if self._restarts:
            due = self._restarts[-1] + _RESTART_WAITS_MS[number - 1]
            if now < due:
                self._repair_due_ms = due
                self._publish_browser(process="backoff")
                self._note_repair(f"{why}; restarting it in {(due - now) / 1000:g} s "
                                  f"(restart {number} of {RESTART_LIMIT} in {RESTART_WINDOW_MS // 1000} s)")
                return due - now
        chrome = self._chrome
        self._note_repair(f"{why}; restarting it (restart {number} of {RESTART_LIMIT} "
                          f"in {RESTART_WINDOW_MS // 1000} s)")
        self._publish_browser(process=STATE_STARTING)
        chrome.stop()  # a wedged one does not go on SIGTERM; stop() kills it after the grace
        self._teardown()  # the connection was to the browser that died
        self._restarts.append(now)
        self._report_repair_times()
        self._publish_browser(restart_count=self._supervision.browser.restart_count + 1)
        refused = chrome.start()
        if refused:
            # Nothing started: a flag, the executable, or the profile held by
            # another live Chrome. A person has to look; trying again would
            # only find the same.
            self._give_up(refused, process="failed")
            return 0
        detail = chrome.wait_for_port()
        self._publish_browser(**self._process_facts())
        if detail:
            chrome.stop()  # never answered: dead too, and it holds the profile
            self._note_repair(f"the restarted Chrome is no use: {detail}")
            return 0
        self._repair_steps, self._port_silent_since, self._just_restarted = 0, None, True
        self._note_repair(f"Chrome restarted (pid {chrome.pid}); re-attaching")
        return 0

    def _repair_wait_ms(self) -> int:
        return _REPAIR_WAITS_MS[min(self._repair_steps, len(_REPAIR_WAITS_MS)) - 1]

    def _retry_later(self, now: int, why: str) -> int:
        if self._repair_steps >= _REPAIR_STEPS:
            self._give_up(f"{why} (repair step {self._repair_steps} of {_REPAIR_STEPS})")
            return 0
        wait = self._repair_wait_ms()
        self._repair_due_ms = now + wait
        self._note_repair(f"{why}; trying again in {wait / 1000:g} s "
                          f"(repair step {self._repair_steps} of {_REPAIR_STEPS})")
        return wait

    def _give_up(self, why: str, process: str = "") -> None:
        """The repairs the service may make by itself are spent: report it
        lost, stop, and wait for a person."""
        self.last_error = f"{why}: the repairs the service may make by itself are spent; a person is needed"
        logger.error(f"[Douyin4u] {self.last_error}")
        self._publish(repairing=False)
        if process:
            self._publish_browser(process=process)
        self._note_repair(self.last_error)
        self._running = False

    def _reattach(self, settle_seconds: float = 0.0) -> str:
        """Attach again where needed and find the chat tab, or open one:
        ``""``, or why not. ``settle_seconds``: see _find_or_open_chat_page."""
        browser = self._browser
        if browser is None or not browser.is_connected():
            try:
                if self._playwright is None:
                    self._playwright = _sync_playwright().start()
                self._browser = self._connect()
            except Exception as e:
                self._teardown()  # a fresh driver next time
                return f"could not attach over CDP: {e}"
            self._publish_browser(version=getattr(self._browser, "version", None))
        page = self._find_or_open_chat_page(settle_seconds)
        if page is None:
            try:
                page = self._open_chat_tab()
            except Exception as e:
                return f"could not open the chat page in a new tab: {e}"
        self._page = page
        return ""

    def _open_chat_tab(self):
        """A new tab on the chat page, in the browser's default context:
        the profile's own, with its login. Never a new context, which would
        be a fresh one with no cookies at all."""
        contexts = self._browser.contexts
        if not contexts:
            raise RuntimeError("the browser has no default context to open a tab in")
        page = contexts[0].new_page()
        tab = ChatPage(page)
        tab.goto(self.chat_url, _NAVIGATE_TIMEOUT_MS)
        tab.wait(_SPA_SETTLE_MS)
        logger.info("[Douyin4u] opened the chat page in a new tab")
        return page

    def _sleep_ms(self, ms: int) -> None:
        """A wait with no page to wait on, in slices so a stop cuts it short."""
        deadline = time.monotonic() + ms / 1000.0
        while self._running and time.monotonic() < deadline:
            time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))

    def _find_or_open_chat_page(self, settle_seconds: float = 0.0):
        """The tab on the chat page, else any Douyin tab.

        The fallback still attaches, so a tab that was merely clicked away
        reports ``wrong_page`` and is navigated back by ``_tick``, rather
        than failing the whole start.

        ``settle_seconds`` is for a browser this client has just started
        itself: the port answers as soon as the browser is up, seconds before
        its first tab has finished loading the chat page, and giving up in
        that window would report "no tab is on the chat page" about a tab that
        was on its way. It stays 0 for a browser that was already running.
        """
        deadline = time.monotonic() + settle_seconds
        while True:
            page = first_douyin_tab(self._browser, self.chat_url)
            if page is not None or time.monotonic() >= deadline:
                return page
            time.sleep(_TAB_POLL_SECONDS)


    def _connect(self):
        """Attach the driver to the browser at ``cdp_url``.

        ``is_local`` (a debug port on this machine: always, in the container): the driver and Chrome share a
        filesystem, so a file is handed to Chrome as a path (``DOM.setFileInputFiles``, the browser's own events).
        Without it the driver reads the file, builds a ``File`` in the page and dispatches ``input`` and ``change``
        itself (``isTrusted: false``), and refuses one over 50 MB. ``no_defaults``: the driver leaves the real
        profile's browser context as it is, with no focus emulation, no emulated media and no download interception.
        """
        local = (urlparse(self.cdp_url or "").hostname or "") in _LOOPBACK_HOSTS
        return self._playwright.chromium.connect_over_cdp(self.cdp_url, is_local=local, no_defaults=True)

    def _teardown(self):
        """Close this process's Playwright connection, on the page thread."""
        try:
            if self._playwright is not None:
                # Stopping the driver closes only this process's connection,
                # never the browser: a Chrome this client started is stopped
                # by cleanup() (_stop_chrome), and any other is left open.
                self._playwright.stop()
        except Exception as e:
            logger.debug(f"[Douyin4u] teardown: {e}")
        finally:
            self._playwright = None
            self._browser = None
            self._page = None
