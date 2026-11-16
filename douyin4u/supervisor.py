# encoding:utf-8

"""The browser under the page thread: attaching to it and choosing the tab.

``Douyin`` (client.py) owns the thread; this mixin is what that thread does
about the browser itself rather than the page in it: start Chrome when
nothing answers on the debug port, attach over CDP, choose the chat tab, and
let go of the connection on the way out. Every call here runs on the page
thread: Playwright's sync objects belong to the thread that made them. It
relies on what ``Douyin.__init__`` sets (``cdp_url``, ``chat_url``, the launch
settings, ``last_error``).
"""

import logging
import time

from douyin4u.browser import cdp_port_open, launch_debug_browser, on_douyin_site
from douyin4u.browser import on_chat_page as _on_chat_page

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


class BrowserSupervisor:
    """The page thread's hold on the browser, mixed into ``Douyin``. See the module docstring."""

    def _attach(self) -> bool:
        """Launch-if-needed, attach, and find a Douyin tab. False says why in
        ``last_error``; every early return after Playwright started leaves
        the teardown to ``_main``, on this thread -- the driver is a node child
        of the host process, and nothing else would ever stop one a failed
        start abandoned."""
        launched = False
        if not cdp_port_open(self.cdp_url):
            if not self.launch_browser:
                self.last_error = (
                    f"no browser is listening at {self.cdp_url}, and starting one is "
                    "switched off - start it yourself with --remote-debugging-port on "
                    f"that port, open {self.chat_url} and log in."
                )
                logger.warning(f"[Douyin4u] {self.last_error}")
                return False
            launched, detail = launch_debug_browser(
                self.cdp_url, self.browser_path, self.profile_dir, chat_url=self.chat_url
            )
            if not launched:
                self.last_error = detail
                logger.warning(f"[Douyin4u] {detail}")
                return False

        logger.info(f"[Douyin4u] connecting to the browser at {self.cdp_url}...")
        try:
            self._playwright = _sync_playwright().start()
            self._browser = self._playwright.chromium.connect_over_cdp(self.cdp_url)
        except Exception as e:
            self.last_error = str(e)
            logger.warning(f"[Douyin4u] could not attach to a browser at {self.cdp_url}: {e}")
            return False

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
