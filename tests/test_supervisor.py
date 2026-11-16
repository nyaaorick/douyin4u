# encoding:utf-8

"""The browser under the client: Chrome as a supervised child, and the
bounded self-repair of the owner's rule (Q5; contract, douyin_account_status,
Repair).

Nothing here starts a process or dials a port: ``subprocess.Popen`` is a
``ChromeLaunches`` (tests/fake_chrome.py), the debug-port probe answers while
a fake Chrome lives, and Playwright is a ``FakeDriver`` whose browsers hold
fake tabs. Time is a ``Clock`` the test moves.
"""

import time
from types import SimpleNamespace

import pytest

import douyin4u.supervisor as supervisor_module
from douyin4u import Douyin, browser
from fake_chrome import ChromeLaunches
from fakes import CHAT_URL

CDP_URL = "http://127.0.0.1:38917"


def _tab(url=CHAT_URL):
    return SimpleNamespace(url=url, is_closed=lambda: False)


class FakeBrowser:
    """A browser reached over CDP: its default context's tabs."""

    def __init__(self, *pages, version="157.0.8103.78"):
        self.contexts = [SimpleNamespace(pages=list(pages))]
        self.version = version
        self.connected = True

    def is_connected(self):
        return self.connected


class FakeDriver:
    """What ``sync_playwright().start()`` returns. Each connect answers the
    next of *browsers* (the last one repeating); an exception is raised."""

    def __init__(self, *browsers):
        self.chromium = self
        self.browsers = list(browsers)
        self.connects = 0
        self.stopped = 0

    def start(self):
        return self

    def connect_over_cdp(self, url):
        self.connects += 1
        answer = self.browsers.pop(0) if len(self.browsers) > 1 else self.browsers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def stop(self):
        self.stopped += 1


@pytest.fixture
def exe(tmp_path):
    path = tmp_path / "google-chrome-stable"
    path.write_text("")
    path.chmod(0o755)
    return str(path)


@pytest.fixture
def chromes(monkeypatch):
    """Popen is a ChromeLaunches; the debug port answers while the last fake
    Chrome launched is alive, and never before one is."""
    launches = ChromeLaunches()
    monkeypatch.setattr(browser.subprocess, "Popen", launches)
    monkeypatch.setattr(browser, "_PORT_POLL_SECONDS", 0.01)

    def answers(url, **kw):
        return bool(launches.procs) and launches.last.poll() is None

    for module in (browser, supervisor_module):
        for name in ("cdp_port_open", "debug_port_answers"):
            monkeypatch.setattr(module, name, answers, raising=False)
    return launches


@pytest.fixture
def driver(monkeypatch):
    def install(*browsers):
        fake = FakeDriver(*(browsers or (FakeBrowser(_tab()),)))
        monkeypatch.setattr(supervisor_module, "_sync_playwright", lambda: fake)
        return fake
    return install


def _client(exe, tmp_path, **kw):
    return Douyin(CDP_URL, browser_path=exe, profile_dir=str(tmp_path / "profile"), **kw)


def _idle_loop(dy):
    """Let the real loop run with nothing on the page to do."""
    dy._tick = lambda: None
    dy._idle = lambda ms: time.sleep(0.01)


# --------------------------------------------- Chrome as a supervised child
@pytest.mark.xfail(strict=True, reason="F12: stderr and the process handle are dropped at launch")
def test_a_chrome_that_exits_at_launch_is_reported_with_its_exit_code_and_stderr(exe, tmp_path, chromes, driver):
    """Every failure used to read "a window already holds the profile"."""
    driver()
    chromes.then(exit_code=1, stderr=b"[1:1:FATAL:ozone_platform_x11.cc] Missing X server or $DISPLAY\n")
    dy = _client(exe, tmp_path)

    assert dy.start() is False
    assert "exited with code 1" in dy.last_error
    assert "Missing X server or $DISPLAY" in dy.last_error


@pytest.mark.xfail(strict=True, reason="F12: the launch adds --remote-debugging-address")
def test_the_launch_adds_only_the_profile_the_port_and_the_chat_page(exe, tmp_path, chromes, driver):
    """docker/chrome-flags: whoever launches Chrome adds these three and
    nothing else, so the browser that runs is the one the fingerprint
    read-out measured."""
    driver()
    dy = _client(exe, tmp_path)
    dy._run_loop = lambda: None

    assert dy.start() is True, dy.last_error
    assert chromes.last.args == [exe, f"--user-data-dir={tmp_path / 'profile'}",
                                 "--remote-debugging-port=38917", CHAT_URL]


@pytest.mark.xfail(strict=True, reason="F12: no clean stop; the launched Chrome is left running")
def test_stopping_the_client_stops_the_chrome_it_started(exe, tmp_path, chromes, driver):
    """A supervised child ends with its supervisor, asked first (SIGTERM), so
    the profile's databases are flushed."""
    driver()
    dy = _client(exe, tmp_path)
    _idle_loop(dy)
    assert dy.start() is True, dy.last_error

    dy.cleanup()
    dy._thread.join(5)

    assert chromes.last.signals == ["TERM"]
