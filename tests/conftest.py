# encoding:utf-8

"""Shared fixtures: a client whose page is a fake, and a real Chromium only
when one is named.

Most of this suite starts no Playwright, dials no port and launches no
browser. The client's page thread is never started either -- tests call the
page-thread methods directly, on the test's own thread, which is exactly the
one-thread contract those methods assume.

The exception is the fake chat page (``tests/fake_douyin/``), which runs the
client's real page scripts in a real Chromium. That needs a browser binary,
named by ``DOUYIN4U_TEST_CHROME``; nothing is downloaded and nothing is
searched for, so without the variable those tests skip and say why. The
browser is started headless by Playwright over a pipe, with a profile
Playwright creates and deletes, and never reaches a real Douyin page.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

from douyin4u import Douyin  # noqa: E402
from fakes import CDP_URL, FakePage  # noqa: E402

CHROME_ENV = "DOUYIN4U_TEST_CHROME"


@pytest.fixture
def client():
    """A client mid-life: attached to a healthy fake chat page, receiving.

    Marks stay in memory (no ``marks_path``), so a test never writes a file
    it did not ask for.
    """
    dy = Douyin(CDP_URL)
    dy._page = FakePage()
    dy.enable_receiving_msg()
    return dy


@pytest.fixture
def no_voice_delay(monkeypatch):
    """A fan's voice note is right-clicked in the first read that may click it, with no human delay before it
    (inbound._hold_for_voice_text): for a test about holding and ordering, not about that delay."""
    import douyin4u.inbound as inbound

    monkeypatch.setattr(inbound, "sample_voice_delay_ms", lambda rng=None: 0)


@pytest.fixture(autouse=True)
def never_port_9222(monkeypatch):
    """No test ever reaches port 9222, where a developer's own browser
    listens: a client made with the default CDP URL that gets as far as the
    supervisor's probe (a repair, an attach) fails the test instead of
    dialling. A test that stands in for the probe replaces this guard."""
    from urllib.parse import urlparse

    from douyin4u import browser, supervisor

    def guarded(probe):
        def check(url, *args, **kwargs):
            try:
                port = urlparse(url or "").port
            except ValueError:
                port = None
            if port == 9222:
                pytest.fail(f"a test reached for the debug port 9222 ({url})")
            return probe(url, *args, **kwargs)
        return check

    for module in (browser, supervisor):
        monkeypatch.setattr(module, "debug_port_answers", guarded(module.debug_port_answers))
    monkeypatch.setattr(browser, "cdp_port_open", guarded(browser.cdp_port_open))


# ------------------------------------------------- a real Chromium, opt-in
@pytest.fixture(scope="session")
def chrome_path():
    """The browser binary to run the fake page in, or a skip that says how
    to get one. The path is used as given, like the client's own."""
    path = os.environ.get(CHROME_ENV, "").strip()
    if not path:
        pytest.skip(f"{CHROME_ENV} is not set: name a Chrome or Chromium binary to run "
                    "the page scripts against the fake chat page")
    if not os.access(path, os.X_OK):
        pytest.skip(f"{CHROME_ENV}={path!r} is not an executable file")
    return path


@pytest.fixture(scope="session")
def fake_site():
    """The fake chat page's server: ``http://127.0.0.1:<port>``, chat at /chat."""
    from fake_douyin.server import start

    server, base_url = start()
    yield base_url
    server.shutdown()
    server.server_close()


@pytest.fixture(scope="session")
def playwright_driver(chrome_path):
    """The test thread's own Playwright, for the whole session."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        yield p


@pytest.fixture(scope="session")
def chromium(playwright_driver, chrome_path):
    """One headless browser for the session, driven from the test thread."""
    browser = playwright_driver.chromium.launch(executable_path=chrome_path, headless=True)
    yield browser
    browser.close()


@pytest.fixture
def fake_page(chromium, fake_site):
    """A fresh tab on the fake chat page, nothing loaded into it yet."""
    context = chromium.new_context(viewport={"width": 1280, "height": 800})
    page = context.new_page()
    page.goto(f"{fake_site}/chat")
    yield page
    context.close()
