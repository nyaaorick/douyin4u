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
from douyin4u.status import BrowserStatus
from fake_chrome import ChromeLaunches, Clock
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

    monkeypatch.setattr(browser, "debug_port_answers", answers)
    monkeypatch.setattr(supervisor_module, "debug_port_answers", answers)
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
def test_a_chrome_that_exits_at_launch_is_reported_with_its_exit_code_and_stderr(exe, tmp_path, chromes, driver):
    """Every failure used to read "a window already holds the profile"."""
    driver()
    chromes.then(exit_code=1, stderr=b"[1:1:FATAL:ozone_platform_x11.cc] Missing X server or $DISPLAY\n")
    dy = _client(exe, tmp_path)

    assert dy.start() is False
    assert "exited with code 1" in dy.last_error
    assert "Missing X server or $DISPLAY" in dy.last_error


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


def test_the_client_passes_the_callers_flags_to_chrome(exe, tmp_path, chromes, driver):
    """The service reads the image's flags file; the client passes it on as
    given, reading no environment of its own."""
    driver()
    flags = ["--no-first-run", "--password-store=basic", "--lang=zh-CN"]
    dy = _client(exe, tmp_path, browser_flags=flags)
    dy._run_loop = lambda: None

    assert dy.start() is True, dy.last_error
    assert chromes.last.args[1:4] == flags


def test_a_forbidden_flag_starts_nothing_and_says_which(exe, tmp_path, chromes, driver):
    fake = driver()
    dy = _client(exe, tmp_path, browser_flags=["--no-first-run", "--no-sandbox"])

    assert dy.start() is False
    assert "--no-sandbox" in dy.last_error
    assert chromes.procs == [] and fake.connects == 0


def test_a_chrome_whose_port_never_answers_is_stopped_again(exe, tmp_path, chromes, driver, monkeypatch):
    """It would hold the profile, and the next start would find it locked."""
    driver()
    monkeypatch.setattr(browser, "debug_port_answers", lambda url, **kw: False)
    monkeypatch.setattr(supervisor_module, "debug_port_answers", lambda url, **kw: False)
    monkeypatch.setattr(browser, "_PORT_WAIT_SECONDS", 0.05)
    dy = _client(exe, tmp_path)

    assert dy.start() is False
    assert "did not answer" in dy.last_error
    assert chromes.last.signals == ["TERM"]


def test_stopping_a_client_whose_page_thread_already_ended_still_stops_its_chrome(exe, tmp_path, chromes, driver):
    driver()
    dy = _client(exe, tmp_path)
    dy._run_loop = lambda: None
    assert dy.start() is True
    dy._thread.join(5)

    dy.cleanup()

    assert chromes.last.signals == ["TERM"]


def test_stopping_the_client_leaves_a_browser_it_found_running_alone(tmp_path, chromes, driver, monkeypatch):
    """The operator's browser, or one another process started: attached to,
    never launched, never stopped."""
    monkeypatch.setattr(supervisor_module, "debug_port_answers", lambda url, **kw: True)
    fake = driver()
    dy = Douyin(CDP_URL)
    _idle_loop(dy)
    assert dy.start() is True

    dy.cleanup()
    dy._thread.join(5)

    assert chromes.procs == [] and dy._chrome is None
    assert fake.stopped == 1  # only this process's own connection is closed


@pytest.mark.parametrize("cdp_url", ["http://127.0.0.1", "http://127.0.0.1:99999", "http://127.0.0.1:notaport"])
def test_a_cdp_url_with_no_port_to_start_chrome_on_is_refused_not_raised(exe, tmp_path, chromes, driver, cdp_url):
    """start() never raises: a host keeps running, and last_error names the
    fix instead of a bare "Port out of range 0-65535"."""
    driver()
    dy = Douyin(cdp_url, browser_path=exe, profile_dir=str(tmp_path / "p"))

    assert dy.start() is False
    assert "port" in dy.last_error and cdp_url in dy.last_error
    assert chromes.procs == []


# ------------------------------------------------- the browser in the status
def test_the_status_names_the_chrome_this_client_started(exe, tmp_path, chromes, driver):
    """douyin_account_status's runtime.client_* and browser fields, and
    douyin_get_diagnostics' browser block, read these."""
    driver()
    clock = Clock()
    dy = _client(exe, tmp_path, clock=clock)
    dy._run_loop = lambda: None

    assert dy.start() is True
    assert dy.status().browser == BrowserStatus(
        version="157.0.8103.78", process="running", pid=chromes.last.pid, started_at_ms=clock.ms,
        restart_count=0, reload_count=0, debug_port_answers=True)
    assert (dy.status().lost, dy.status().repairing) == (False, False)


def test_a_browser_found_running_has_no_pid_of_this_clients(tmp_path, chromes, driver, monkeypatch):
    monkeypatch.setattr(supervisor_module, "debug_port_answers", lambda url, **kw: True)
    driver()
    dy = Douyin(CDP_URL)
    dy._run_loop = lambda: None

    assert dy.start() is True
    browser_block = dy.status().browser
    assert (browser_block.process, browser_block.pid, browser_block.started_at_ms) == ("running", None, None)


def test_a_chrome_that_exited_at_launch_reads_exited_with_its_pid(exe, tmp_path, chromes, driver):
    driver()
    chromes.then(exit_code=1)
    dy = _client(exe, tmp_path)

    assert dy.start() is False
    assert (dy.status().browser.process, dy.status().browser.pid) == ("exited", chromes.last.pid)
    assert dy.status().thread_running is False


def test_a_chrome_stopped_with_the_client_reads_stopped(exe, tmp_path, chromes, driver):
    driver()
    dy = _client(exe, tmp_path)
    _idle_loop(dy)
    dy.start()

    dy.cleanup()
    dy._thread.join(5)

    assert dy.status().browser.process == "stopped"
