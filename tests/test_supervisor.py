# encoding:utf-8

"""The browser under the client: Chrome as a supervised child, and the
bounded self-repair of the owner's rule (Q5; contract, douyin_account_status,
Repair).

Nothing here starts a process or dials a port: ``subprocess.Popen`` is a
``ChromeLaunches`` (tests/fake_chrome.py), the debug-port probe answers while
a fake Chrome lives, and Playwright is a ``FakeDriver`` whose browsers hold
fake tabs. Time is a ``Clock`` the test moves.
"""

import threading
import time
from types import SimpleNamespace

import pytest

import douyin4u.supervisor as supervisor_module
from douyin4u import Douyin, browser
from douyin4u.status import BrowserStatus
from fake_chrome import ChromeLaunches, Clock
from fakes import CHAT_URL, FakePage

CDP_URL = "http://127.0.0.1:38917"
CLOSED = "Target page, context or browser has been closed"


def _tab(url=CHAT_URL):
    return SimpleNamespace(url=url, is_closed=lambda: False)


class Tab(FakePage):
    """A FakePage that can be closed: then every call on it raises, as
    Playwright's does, and it leaves its context's tabs."""

    def __init__(self, context=None, **kw):
        super().__init__(**kw)
        self.context = context
        self.closed = False

    def is_closed(self):
        return self.closed

    def close(self):
        self.closed = True
        self.context.pages.remove(self)

    def evaluate(self, js, *args, **kwargs):
        if self.closed:
            raise RuntimeError(CLOSED)
        return super().evaluate(js, *args, **kwargs)

    def wait_for_timeout(self, ms):
        if self.closed:
            raise RuntimeError(CLOSED)
        super().wait_for_timeout(ms)


class Context:
    """A browser's default context: its tabs, and a new one on request."""

    def __init__(self, *pages):
        self.pages = list(pages)
        for page in self.pages:
            page.context = self
        self.opened = []

    def new_page(self):
        tab = Tab(context=self, url="about:blank")
        self.pages.append(tab)
        self.opened.append(tab)
        return tab


class FakeBrowser:
    """A browser reached over CDP: its default context's tabs."""

    def __init__(self, *pages, version="157.0.8103.78"):
        self.contexts = [Context(*pages)]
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
        self.connect_options = []  # the keyword arguments of each connect
        self.stopped = 0

    def start(self):
        return self

    def connect_over_cdp(self, url, **options):
        self.connects += 1
        self.connect_options.append(options)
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


def _until(predicate, seconds=5.0, what="the condition"):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    pytest.fail(f"timed out after {seconds}s waiting for {what}")


@pytest.fixture
def running(monkeypatch, driver):
    """A client whose real page thread runs on a fake browser it found
    running, its one tab on the chat page; stopped after the test."""
    monkeypatch.setattr(supervisor_module, "debug_port_answers", lambda url, **kw: True)
    clients = []

    def run(*browsers):
        fake = driver(*(browsers or (FakeBrowser(Tab()),)))
        dy = Douyin(CDP_URL, tick_min_seconds=0.2, tick_max_seconds=0.3)
        heard = []
        dy.add_page_state_listener(lambda *event: heard.append(event[:2]))
        assert dy.start() is True, dy.last_error
        clients.append(dy)
        _until(lambda: dy.status().state == "ready", what="the first ready check")
        return dy, fake, heard

    yield run
    for dy in clients:
        dy.cleanup()
        dy._thread.join(5)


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
    dy._run_loop = lambda: None  # what the first attach says; the repair that follows it is tested below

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


def test_a_bounded_stop_stops_the_chrome_it_started_even_while_the_page_thread_is_busy(
        exe, tmp_path, chromes, driver):
    """SIGTERM: compose gives the container 30 s. A page thread typing a long
    reply, or in a blocked page's 30 s wait, would only stop Chrome on its
    way out, after that. ``cleanup(wait_seconds)`` waits that long for the
    thread, then stops Chrome itself (asked first): the profile is flushed,
    and the thread's next page call fails it out."""
    driver()
    dy = _client(exe, tmp_path)
    busy, release = threading.Event(), threading.Event()
    dy._tick = lambda: busy.set() or release.wait(30)
    dy._idle = lambda ms: time.sleep(0.01)
    assert dy.start() is True, dy.last_error
    assert busy.wait(5)

    began = time.monotonic()
    ended = dy.cleanup(wait_seconds=0.2)

    assert ended is False and time.monotonic() - began < 2
    assert chromes.last.signals == ["TERM"]
    assert dy.status().browser.process == "stopped"
    release.set()
    dy._thread.join(5)
    assert chromes.last.signals == ["TERM"]  # stopped once, not again on the thread's way out


def test_a_bounded_stop_of_an_idle_page_thread_waits_for_it_to_stop_chrome(exe, tmp_path, chromes, driver):
    driver()
    dy = _client(exe, tmp_path)
    _idle_loop(dy)
    assert dy.start() is True, dy.last_error

    assert dy.cleanup(wait_seconds=5) is True

    assert not dy._thread.is_alive() and chromes.last.signals == ["TERM"]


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
    dy._run_loop = lambda: None  # the first attach only; its repair is tested below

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
def test_a_cdp_url_with_no_port_to_start_chrome_on_is_refused_before_anything_starts(exe, tmp_path, chromes, cdp_url):
    """Refused where the client is made, like a chat URL that names no page,
    with the fix named instead of a bare "Port out of range 0-65535": no
    Chrome is started on a port nobody gave."""
    with pytest.raises(ValueError, match="port") as refused:
        Douyin(cdp_url, browser_path=exe, profile_dir=str(tmp_path / "p"))

    assert cdp_url in str(refused.value)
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
    dy._run_loop = lambda: None  # the first attach only; its repair is tested below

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


# ------------------------------------------- re-attach and reopen (F10)
def test_a_chat_tab_closed_under_the_client_is_reopened_and_the_thread_goes_on(running):
    dy, fake, heard = running()
    context = fake.browsers[0].contexts[0]

    context.pages[0].close()

    _until(lambda: context.opened and dy.status().state == "ready", what="a reopened chat tab")
    assert dy.is_running and context.opened[0].gotos == [(CHAT_URL, "load")]
    assert ("starting", ) == heard[-2][:1] and heard[-1] == ("ready", None)


def test_a_dropped_connection_to_the_browser_is_re_attached(running):
    first, second = FakeBrowser(Tab()), FakeBrowser(Tab())
    dy, fake, heard = running(first, second)

    first.connected = False

    _until(lambda: fake.connects == 2 and dy._page is second.contexts[0].pages[0], what="a re-attach")
    _until(lambda: dy.status().state == "ready", what="the re-attached tab read ready")
    assert dy.is_running and second.contexts[0].opened == []  # its chat tab was found, none opened


def _attached(monkeypatch, clock, browser=None, answers=lambda: True):
    """A client mid-life on the test's thread: attached to *browser* (one
    chat tab by default) through a FakeDriver, its loop not running."""
    monkeypatch.setattr(supervisor_module, "debug_port_answers", lambda url, **kw: answers())
    browser = browser or FakeBrowser(Tab())
    dy = Douyin(CDP_URL, clock=clock)
    dy._running = True
    dy._playwright = FakeDriver(browser)
    dy._browser = browser
    dy._page = browser.contexts[0].pages[0]
    heard = []
    dy.add_page_state_listener(lambda *event: heard.append(event))
    return dy, heard


def _repair(dy, clock):
    """Step the repair until it worked or gave up; the waits it asked for."""
    waits = []
    while dy._supervision.lost and dy._running:
        wait = dy._repair_step()
        waits.append(wait)
        clock.advance(wait)
    return waits


def test_while_the_tab_is_lost_the_status_reads_lost_repairing_and_starting(monkeypatch):
    """The contract's row: the browser or the chat tab lost is `starting`
    while the service repairs it."""
    clock = Clock()
    dy, heard = _attached(monkeypatch, clock)
    dy._chat.raw.close()

    assert dy._check_lost() is True

    status = dy.status()
    assert (status.lost, status.repairing, status.state) == (True, True, "starting")
    assert "the chat tab was closed" in status.detail
    assert heard == [("starting", status.detail, clock.ms)]


def test_a_reopened_tab_is_opened_in_the_profiles_own_context(monkeypatch):
    """A new context has none of the profile's cookies: it would be logged out."""
    clock = Clock()
    browser = FakeBrowser(Tab())
    browser.new_context = lambda **kw: pytest.fail("a new context has no login")
    dy, _ = _attached(monkeypatch, clock, browser)
    dy._chat.raw.close()
    dy._check_lost()

    assert _repair(dy, clock) == [0]

    reopened = browser.contexts[0].opened[0]
    assert dy._page is reopened and reopened.url == CHAT_URL
    assert (dy.status().lost, dy.status().repairing) == (False, False)


def test_a_browser_that_never_answers_again_is_given_up_after_the_bounded_steps(monkeypatch):
    """Once the repairs are spent the client stops and says a person is
    needed: lost, and no longer repairing (the contract's `failed`)."""
    clock = Clock()
    dy, heard = _attached(monkeypatch, clock, answers=lambda: False)
    dy._browser.connected = False
    dy._check_lost()

    waits = _repair(dy, clock)

    assert waits == [1000, 2000, 4000, 8000, 16000, 0]
    assert dy.is_running is False
    status = dy.status()
    assert (status.lost, status.repairing, status.browser.debug_port_answers) == (True, False, False)
    assert "a person is needed" in dy.last_error and "a person is needed" in status.detail
    # The loss, each failed step and the giving up: every one was told.
    assert [state for state, _, _ in heard] == ["starting"] * 7
    assert "trying again in 1 s" in heard[1][1] and "debug port" in heard[1][1]


def test_a_repair_that_does_not_hold_through_a_pass_counts_against_the_bound(monkeypatch):
    """A tab that is lost again right after each re-attach is not repaired
    forever in a tight loop: the next step waits, and the steps run out."""
    clock = Clock()
    dy, _ = _attached(monkeypatch, clock)
    waits = []
    while dy._running:
        dy._chat.raw.close()   # lost again before a pass went by
        dy._check_lost()
        waits.extend(_repair(dy, clock))

    assert dy.is_running is False
    assert sum(waits) >= 1000 + 2000 + 4000 + 8000 + 16000


def test_a_pass_that_held_starts_the_count_again(monkeypatch):
    clock = Clock()
    dy, _ = _attached(monkeypatch, clock)
    for _ in range(10):
        dy._chat.raw.close()
        dy._check_lost()
        assert _repair(dy, clock) == [0]
        dy._pass_held()

    assert dy.is_running is True


def test_a_failed_attach_over_cdp_is_retried_on_a_fresh_driver(monkeypatch):
    clock = Clock()
    good = FakeBrowser(Tab())
    dy, heard = _attached(monkeypatch, clock)
    dy._browser.connected = False
    stale = dy._playwright
    stale.browsers = [RuntimeError("connect ECONNREFUSED"), good]
    monkeypatch.setattr(supervisor_module, "_sync_playwright", lambda: FakeDriver(good))
    dy._check_lost()

    assert _repair(dy, clock) == [1000, 0]
    assert stale.stopped == 1 and dy._browser is good
    assert "could not attach over CDP: connect ECONNREFUSED" in heard[1][1]


# ------------------------------------------- what Playwright is told about this Chrome (review 7, G-11)
def test_every_attach_tells_the_driver_chrome_is_local_and_keeps_its_own_defaults(monkeypatch):
    """Without ``is_local`` a file is not handed to Chrome as a path: the driver reads it, builds a ``File`` in the page
    and dispatches scripted events (``isTrusted: false``), and refuses a file over 50 MB. Without ``no_defaults`` it
    turns on focus emulation, emulated media and download interception for the real profile. Both on the first attach
    and on every re-attach."""
    clock = Clock()
    good = FakeBrowser(Tab())
    dy, _ = _attached(monkeypatch, clock)
    dy._browser.connected = False
    stale = dy._playwright
    stale.browsers = [RuntimeError("connect ECONNREFUSED")]
    fresh = FakeDriver(good)
    monkeypatch.setattr(supervisor_module, "_sync_playwright", lambda: fresh)
    dy._check_lost()

    _repair(dy, clock)

    expected = {"is_local": True, "no_defaults": True}
    assert stale.connect_options == [expected] and fresh.connect_options == [expected]


def test_a_debug_port_on_another_machine_is_not_called_local():
    """A path on this machine means nothing to a Chrome elsewhere: the driver must send it the file's bytes."""
    dy = Douyin("http://192.0.2.7:9333")
    dy._playwright = FakeDriver(FakeBrowser(Tab()))

    dy._connect()

    assert dy._playwright.connect_options == [{"is_local": False, "no_defaults": True}]


# ---------------------------------------- restart Chrome only when it is dead
def _managed(monkeypatch, tmp_path, exe, clock, **options):
    """A client mid-life on the test's thread, attached to a Chrome it
    started itself (a FakeChrome), through a driver whose every connect
    finds a fresh browser with the chat tab, as a restarted Chrome has."""
    dy = _client(exe, tmp_path, clock=clock, **options)
    assert dy._launch_chrome() == ""
    driver = FakeDriver(FakeBrowser(Tab()))
    driver.connect_over_cdp = lambda url, **options: driver.browsers.append(FakeBrowser(Tab())) or driver.browsers[-1]
    monkeypatch.setattr(supervisor_module, "_sync_playwright", lambda: driver)
    dy._running = True
    dy._playwright, dy._browser = driver, driver.browsers[0]
    dy._page = dy._browser.contexts[0].pages[0]
    heard = []
    dy.add_page_state_listener(lambda *event: heard.append(event))
    return dy, heard


@pytest.fixture
def managed(monkeypatch, tmp_path, exe, chromes):
    clock = Clock()
    dy, heard = _managed(monkeypatch, tmp_path, exe, clock)
    return dy, clock, heard


def _dies(dy, chromes, code=-11):
    chromes.last.die(code)
    dy._browser.connected = False
    assert dy._check_lost()


def test_a_chrome_whose_process_exited_is_restarted_and_re_attached(managed, chromes):
    dy, clock, heard = managed
    first = chromes.last
    _dies(dy, chromes, code=-11)
    assert dy.status().browser.process == "exited"

    assert _repair(dy, clock) == [0, 0]  # the restart, then the attach

    assert len(chromes.procs) == 2 and chromes.last.args == first.args
    status = dy.status()
    assert (status.lost, status.repairing) == (False, False)
    assert (status.browser.process, status.browser.pid, status.browser.restart_count) == \
        ("running", chromes.last.pid, 1)
    assert dy._page is dy._browser.contexts[0].pages[0]
    told = [detail for _, detail, _ in heard]
    assert "exited with code -11" in told[0]
    assert any("restarting it (restart 1 of 5 in 600 s)" in d for d in told)
    assert any("Chrome restarted (pid" in d for d in told)


def test_a_chrome_that_runs_with_a_silent_debug_port_is_killed_and_restarted(managed, chromes, monkeypatch):
    """Dead by the contract's second test: its debug port does not answer.
    Not at the first silent probe, though: only once it has been silent for
    ten seconds."""
    dy, clock, _ = managed
    wedged = chromes.last
    wedged.ignores_term = True
    answers = lambda url, **kw: chromes.last is not wedged  # noqa: E731
    monkeypatch.setattr(browser, "debug_port_answers", answers)
    monkeypatch.setattr(supervisor_module, "debug_port_answers", answers)
    dy._browser.connected = False
    dy._check_lost()

    waits = _repair(dy, clock)

    assert waits[:3] == [1000, 2000, 4000] and sum(waits) >= 10_000
    assert wedged.signals == ["TERM", "KILL"]
    assert len(chromes.procs) == 2 and dy.status().browser.restart_count == 1
    assert dy.status().lost is False


def test_after_five_restarts_in_600_s_chrome_is_left_dead_and_a_person_is_needed(managed, chromes):
    """wechat-heron's restart budget, 5 in 600 s; each restart in a crash
    loop waits longer than the one before."""
    dy, clock, heard = managed
    waits = []
    for _ in range(5):
        _dies(dy, chromes)
        waits.append(_repair(dy, clock))
        dy._pass_held()
    assert [sum(w) for w in waits] == [0, 2000, 4000, 8000, 16000]
    assert dy.status().browser.restart_count == 5

    _dies(dy, chromes)
    _repair(dy, clock)

    assert len(chromes.procs) == 6  # the first launch and five restarts
    status = dy.status()
    assert dy.is_running is False
    assert (status.lost, status.repairing, status.browser.process) == (True, False, "failed")
    assert "restarted 5 times in the last 600 s" in dy.last_error and "a person is needed" in dy.last_error
    assert "a person is needed" in heard[-1][1]


def test_restarts_older_than_600_s_no_longer_count(managed, chromes):
    dy, clock, _ = managed
    for _ in range(5):
        _dies(dy, chromes)
        _repair(dy, clock)
        dy._pass_held()
        clock.advance(130_000)  # five restarts over ~10 minutes

    _dies(dy, chromes)
    _repair(dy, clock)

    assert dy.is_running is True and dy.status().browser.restart_count == 6


# ---------------------- the restart budget survives a restart of the service (G-17, final review 7)
@pytest.mark.xfail(strict=True, reason="G-17: the restarts of the window are kept in memory")
def test_restarts_made_before_the_service_restarted_still_count(monkeypatch, tmp_path, exe, chromes):
    """A crash loop that takes the service down with it must not get five more restarts every time it comes back:
    the host hands over the times of the last restarts, and with five of them inside 600 s Chrome is left dead."""
    clock = Clock()
    before = [clock.ms - ago for ago in (500_000, 400_000, 300_000, 200_000, 100_000)]
    dy, _ = _managed(monkeypatch, tmp_path, exe, clock, restart_times_ms=before)
    _dies(dy, chromes)

    _repair(dy, clock)

    assert len(chromes.procs) == 1 and dy.is_running is False
    assert dy.status().browser.process == "failed"
    assert "restarted 5 times in the last 600 s" in dy.last_error


@pytest.mark.xfail(strict=True, reason="G-17: the restarts of the window are kept in memory")
def test_restarts_that_are_older_than_the_window_when_the_service_comes_back_do_not_count(monkeypatch, tmp_path, exe,
                                                                                         chromes):
    clock = Clock()
    before = [clock.ms - 700_000 - 1000 * n for n in range(5)]
    dy, _ = _managed(monkeypatch, tmp_path, exe, clock, restart_times_ms=before)
    _dies(dy, chromes)

    _repair(dy, clock)

    assert len(chromes.procs) == 2 and dy.is_running is True


@pytest.mark.xfail(strict=True, reason="G-17: a restart is not reported to the host, so nothing keeps its time")
def test_each_restart_tells_the_host_the_restarts_of_the_window_before_chrome_is_started_again(monkeypatch, tmp_path,
                                                                                                exe, chromes):
    clock = Clock()
    told = []
    dy, _ = _managed(monkeypatch, tmp_path, exe, clock,
                     on_repair_times=lambda reload, restarts: told.append((reload, restarts, len(chromes.procs))))
    first = clock.ms
    _dies(dy, chromes)
    _repair(dy, clock)
    dy._pass_held()
    clock.advance(10_000)
    second = clock.ms
    _dies(dy, chromes)
    _repair(dy, clock)

    # (the reload time, the restart times, the Chromes started so far): the restart's time is out before its Chrome
    assert told == [(None, (first,), 1), (None, (first, second), 2)]


@pytest.mark.xfail(strict=True, reason="G-17: the restarts of the window are kept in memory")
def test_restart_times_ahead_of_the_clock_count_as_now(monkeypatch, tmp_path, exe, chromes):
    """A clock set back: five restarts 'in the future' hold the budget spent for 600 s from now, not for as long as the
    clock stays behind them."""
    clock = Clock()
    dy, _ = _managed(monkeypatch, tmp_path, exe, clock, restart_times_ms=[clock.ms + 7 * 3_600_000] * 5)
    _dies(dy, chromes)
    _repair(dy, clock)
    assert len(chromes.procs) == 1 and dy.is_running is False


def test_a_restart_the_profile_lock_refuses_gives_up_at_once_and_keeps_the_lock(managed, chromes, tmp_path):
    """Another live Chrome took the profile meanwhile: fail closed, never
    delete the lock of a live process."""
    import os
    import socket

    dy, clock, _ = managed
    _dies(dy, chromes)
    lock = tmp_path / "profile" / "SingletonLock"
    os.symlink(f"{socket.gethostname()}-{os.getpid()}", lock)

    _repair(dy, clock)

    assert len(chromes.procs) == 1 and dy.is_running is False
    assert "another Chrome" in dy.last_error and os.path.islink(lock)
    assert dy.status().browser.process == "failed"


def test_a_browser_this_client_did_not_start_is_never_restarted(monkeypatch, chromes):
    clock = Clock()
    dy, heard = _attached(monkeypatch, clock, answers=lambda: False)
    dy._browser.connected = False
    dy._check_lost()

    _repair(dy, clock)

    assert chromes.procs == [] and dy.is_running is False
    assert "did not start that browser" in dy.last_error


# ---------------------------------- the first attach gets the same bounded repair
@pytest.fixture
def stepped(monkeypatch):
    """The page thread's waits between repair steps, held until the test lets them go and then taken at once by
    a clock the test owns: ``(clock, waits, release)``. ``waits`` is every wait the repair asked for, in order."""
    clock, waits, release = Clock(), [], threading.Event()

    def sleep_ms(self, ms):
        waits.append(ms)
        release.wait(5)
        clock.advance(ms)

    monkeypatch.setattr(Douyin, "_sleep_ms", sleep_ms)
    return clock, waits, release


@pytest.fixture
def answering(monkeypatch):
    """A browser that is up: its debug port answers."""
    monkeypatch.setattr(supervisor_module, "debug_port_answers", lambda url, **kw: True)


def _refused(why="connect ECONNREFUSED 127.0.0.1:38917"):
    return RuntimeError(why)


@pytest.fixture
def started_late(stepped, answering, driver):
    """A client whose browser answers the port but refuses the first three CDP attaches (the first attach and
    two repair steps) and then lets one in; and what it told its listeners. Its page thread is stopped
    after the test."""
    clock, waits, release = stepped
    fake = driver(_refused(), _refused(), _refused(), FakeBrowser(Tab()))
    dy = Douyin(CDP_URL, clock=clock, tick_min_seconds=0.2, tick_max_seconds=0.3)
    heard = []
    dy.add_page_state_listener(lambda *event: heard.append(event[:2]))
    yield dy, fake, heard, waits, release
    release.set()
    dy.cleanup()
    dy._thread.join(5)


def test_a_first_attach_that_fails_is_reported_as_starting_and_repaired_by_the_same_bounded_steps(started_late):
    dy, fake, heard, waits, release = started_late

    assert dy.start() is False  # the first attach did not work, and start() says so
    status = dy.status()
    assert (status.state, status.lost, status.repairing, status.thread_running) == ("starting", True, True, True)
    assert "ECONNREFUSED" in status.detail
    assert heard[0][0] == "starting" and "lost: connect ECONNREFUSED" in heard[0][1] and "repairing" in heard[0][1]

    release.set()
    _until(lambda: dy.status().state == "ready", what="the repaired attach reading ready")
    assert waits == [1000, 2000, 0]  # the lost-connection steps: 1 s and 2 s waited after two failed steps
    assert fake.connects == 4 and dy.is_running
    assert (dy.status().lost, dy.status().repairing) == (False, False)
    assert [state for state, _ in heard][:3] == ["starting"] * 3 and heard[-1] == ("ready", None)
    assert "trying again in 1 s (repair step 1 of 6)" in heard[1][1]


def test_a_first_attach_that_is_never_repaired_ends_failed_with_the_reason_after_the_bounded_steps(
        stepped, answering, driver):
    clock, waits, release = stepped
    fake = driver(_refused())
    release.set()
    dy = Douyin(CDP_URL, clock=clock)
    heard = []
    dy.add_page_state_listener(lambda *event: heard.append(event[:2]))

    assert dy.start() is False
    dy._thread.join(5)

    assert not dy._thread.is_alive() and dy.is_running is False
    assert waits == [1000, 2000, 4000, 8000, 16000, 0]  # six steps, as for a lost connection
    status = dy.status()
    assert (status.lost, status.repairing, status.thread_running) == (True, False, False)  # the contract's `failed`
    assert "ECONNREFUSED" in dy.last_error and "a person is needed" in dy.last_error
    assert status.detail == dy.last_error
    # The loss, five failed steps with their waits, and the giving up: each was told, as `starting`.
    assert [state for state, _ in heard] == ["starting"] * 7
    assert fake.stopped >= 1 and dy._playwright is None  # no driver is left running


def test_a_chrome_that_exited_at_the_first_attach_is_restarted_and_attached_by_the_repair(
        exe, tmp_path, chromes, driver, stepped, monkeypatch):
    clock, waits, release = stepped
    release.set()
    driver(FakeBrowser(Tab()))

    def popen(args, **kwargs):  # the first Chrome crashes at launch; the one after it runs
        chromes.then(**({"exit_code": 1, "stderr": b"Missing X server or $DISPLAY\n"} if not chromes.procs else {}))
        return chromes(args, **kwargs)

    monkeypatch.setattr(browser.subprocess, "Popen", popen)
    monkeypatch.setattr(supervisor_module, "debug_port_answers", lambda url, **kw: bool(chromes.procs)
                        and chromes.last.poll() is None)
    dy = _client(exe, tmp_path, clock=clock, tick_min_seconds=0.2, tick_max_seconds=0.3)
    heard = []
    dy.add_page_state_listener(lambda *event: heard.append(event[:2]))

    assert dy.start() is False
    assert "exited with code 1" in dy.last_error
    try:
        _until(lambda: dy.status().state == "ready", what="the restarted Chrome's tab reading ready")
        assert len(chromes.procs) == 2 and dy.status().browser.restart_count == 1
        assert "Missing X server or $DISPLAY" in heard[0][1]
    finally:
        dy.cleanup()
        dy._thread.join(5)


def test_a_stop_during_the_first_attach_ends_the_thread_without_repairing(stepped, answering, driver):
    clock, waits, release = stepped
    release.set()
    driver(_refused())
    dy = Douyin(CDP_URL, clock=clock)
    heard = []
    dy.add_page_state_listener(lambda *event: heard.append(event[:2]))
    attach = dy._attach

    def stopped_while_attaching():
        dy.cleanup()  # the service is being stopped as the attach runs
        return attach()

    dy._attach = stopped_while_attaching

    assert dy.start() is False
    dy._thread.join(5)

    assert not dy._thread.is_alive() and waits == [] and heard == []  # no repair against a stopping service
    assert dy.status().lost is False


def test_a_launch_that_was_refused_is_not_repaired_for_a_person_has_to_look(exe, tmp_path, chromes, driver, stepped):
    """A flag, the browser path or the profile that cannot be used is found again by every try: it ends the
    first attach for good, at once, as before."""
    clock, waits, release = stepped
    driver()
    dy = _client(exe, tmp_path, clock=clock, browser_flags=["--no-sandbox"])

    assert dy.start() is False
    dy._thread.join(5)

    assert "--no-sandbox" in dy.last_error
    assert not dy._thread.is_alive() and waits == [] and chromes.procs == []
    assert (dy.status().lost, dy.status().repairing, dy.status().thread_running) == (False, False, False)
