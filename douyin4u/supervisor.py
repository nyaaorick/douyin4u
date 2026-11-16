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
"""

import dataclasses
import logging
import threading
import time
from urllib.parse import urlparse

from douyin4u.browser import ChromeProcess, debug_port_answers, on_douyin_site
from douyin4u.browser import on_chat_page as _on_chat_page
from douyin4u.status import BrowserStatus

logger = logging.getLogger(__name__)

# How long a browser this client just started is given to put its first tab
# on the chat page. Only applied to a browser started here: one that was
# already running has had its whole lifetime to get there, and waiting on it
# would only delay an honest "no tab is on the chat page".
_LAUNCHED_TAB_WAIT_SECONDS = 20.0
_TAB_POLL_SECONDS = 0.5


def _sync_playwright():
    """Playwright's sync entry point. A function so tests can replace it."""
    from playwright.sync_api import sync_playwright
    return sync_playwright()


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
    browser: BrowserStatus = dataclasses.field(default_factory=BrowserStatus)


class BrowserSupervisor:
    """The page thread's hold on the browser, mixed into ``Douyin``. See the module docstring."""

    def _init_supervision(self) -> None:
        """The supervisor's own fields; called by ``Douyin.__init__``."""
        self._supervision = Supervision()
        # The Chrome this client started, once it has; None for a browser it
        # found already running.
        self._chrome = None
        # cleanup() and the page thread's exit decide together who stops
        # that Chrome: see _exit_supervision.
        self._exit_lock = threading.Lock()
        self._stopping = False
        self._exited = True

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
            self._browser = self._playwright.chromium.connect_over_cdp(self.cdp_url)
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

    def _supervision_fields(self) -> dict:
        """The status fields this module owns, for ``Douyin.status()``."""
        published = self._supervision
        return {"lost": published.lost, "repairing": published.repairing,
                "reload_available": False, "browser": published.browser}

    def _launch_chrome(self) -> str:
        """Start Chrome as this client's child and wait for its debug port:
        ``""``, or why there is no browser to attach to. A Chrome that started
        and never answered is stopped again: it would hold the profile, and
        the next start would find it locked."""
        port = _debug_port(self.cdp_url)
        if not port:
            return f"the CDP URL ({self.cdp_url!r}) names no port to start a browser on"
        if self._chrome is None:
            self._chrome = ChromeProcess(self.browser_path, self.browser_flags, self.profile_dir, port,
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

    def _stop_supervision(self) -> None:
        """cleanup()'s half, from any thread: the page thread stops Chrome on
        its way out, or, when that thread has already ended, this does."""
        with self._exit_lock:
            self._stopping = True
            self._running = False
            stop = self._exited
        if stop:
            self._stop_chrome()

    def _stop_chrome(self) -> None:
        chrome = self._chrome
        if chrome is not None:
            chrome.stop()
            self._publish_browser(process="stopped")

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
            page = self._first_douyin_page()
            if page is not None or time.monotonic() >= deadline:
                return page
            time.sleep(_TAB_POLL_SECONDS)

    def _first_douyin_page(self):
        """One pass over the attached browser's tabs. See _find_or_open_chat_page."""
        douyin_tab = None
        for ctx in self._browser.contexts:
            for pg in ctx.pages:
                try:
                    url = pg.url or ""
                except Exception as e:
                    logger.debug(f"[Douyin4u] skipping a tab whose URL could not be read: {e}")
                    continue
                if _on_chat_page(url, self.chat_url):
                    return pg
                if douyin_tab is None and on_douyin_site(url, self.chat_url):
                    douyin_tab = pg
        return douyin_tab

    def _teardown(self):
        """Close this process's Playwright connection, on the page thread."""
        try:
            if self._playwright is not None:
                # connect_over_cdp attached to a browser it did not launch;
                # stopping the driver closes only this process's connection,
                # never the operator's actual browser window.
                self._playwright.stop()
        except Exception as e:
            logger.debug(f"[Douyin4u] teardown: {e}")
        finally:
            self._playwright = None
            self._browser = None
            self._page = None
