# encoding:utf-8

"""The page side of the repair rule: what a tab that is not ready costs, and
what the page thread does about it (owner, Q5; contract,
douyin_account_status, Repair).

The page thread's methods run on the test's thread against a FakePage, with
a Clock the test moves, as in the rest of the suite.
"""

import pytest

from douyin4u import Douyin
from douyin4u.page.scripts import JS_DETECT_STATE
from fake_chrome import Clock
from fakes import CDP_URL, CHAT_URL, FakePage

READY = {"challenge": False, "logged_out": False, "chat_ready": True, "ready_state": "complete"}
LOADING = dict(READY, chat_ready=False, ready_state="interactive")
NOT_RENDERED = dict(READY, chat_ready=False)
# What the main site's login dialog over a rendered chat reads as (review 7, G-02).
COVERED = dict(READY, rows_found=3, rows_parsed=3, covered=True)
UNPARSED = dict(READY, rows_found=3, rows_parsed=0)
# The reload of an uncovered chat_not_rendered tab, off until the main site's
# markers are recorded (ROADMAP 10k): the tests of the reload itself use it.
RELOAD_UNCOVERED = {"reload_uncovered_not_rendered": True}


class ChangingPage(FakePage):
    """A FakePage whose page-state reads answer *states* in turn, the last
    one repeating. A reload is recorded, and its tab then reads
    *after_reload*, when given."""

    def __init__(self, *states, after_reload=None, **kw):
        super().__init__(**kw)
        self.states = list(states)
        self.reads = 0
        self.reloads = []
        self.after_reload = after_reload

    def reload(self, wait_until=None, timeout=None):
        self.reloads.append(wait_until)
        if self.after_reload is not None:
            self.states = [self.after_reload]

    def evaluate(self, js, *args, **kwargs):
        if js is JS_DETECT_STATE:
            self.reads += 1
            self.state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        return super().evaluate(js, *args, **kwargs)


def _client(page, clock=None, **options):
    dy = Douyin(CDP_URL, clock=clock or Clock(), **options)
    dy._page = page
    heard = []
    dy.add_page_state_listener(lambda *event: heard.append(event[:2]))
    return dy, heard


# ------------------------------------------------ transient states (F31)
@pytest.mark.parametrize("state", ["loading", "chat_not_rendered", "page_unreadable", "wrong_page"])
def test_a_page_that_is_not_ready_for_a_reason_that_passes_is_checked_again_within_seconds(state):
    """30 s is for logged_out and challenge, where only a person can help."""
    dy, _ = _client(FakePage())
    dy._page_state = state

    assert dy._next_tick_ms() <= 5000


def test_one_transient_read_does_not_count_until_a_recheck_after_one_to_two_seconds_confirms_it():
    page = ChangingPage(READY, LOADING, READY)
    dy, heard = _client(page)
    dy._tick()          # ready
    page.waits.clear()

    dy._tick()          # loading, then ready again at the re-check

    assert heard == [("ready", None)]
    assert dy.status().state == "ready"
    assert len(page.waits) == 1 and 1000 <= page.waits[0] <= 2000


def test_a_transient_state_the_recheck_confirms_counts():
    page = ChangingPage(READY, NOT_RENDERED)
    dy, heard = _client(page)
    dy._tick()
    page.waits.clear()

    dy._tick()

    assert heard == [("ready", None), ("chat_not_rendered", None)]
    assert len(page.waits) == 1 and 1000 <= page.waits[0] <= 2000


@pytest.mark.parametrize("state", [READY | {"logged_out": True}, READY | {"challenge": True}])
def test_a_logout_or_a_challenge_counts_at_once_and_is_checked_every_30_s(state):
    """Fail closed: all work stops at the first read, and the page is left
    alone for a person."""
    page = ChangingPage(READY, state)
    dy, heard = _client(page)
    dy._tick()
    page.waits.clear()

    dy._tick()

    assert heard[-1][0] in ("logged_out", "challenge") and page.waits == []
    assert dy._next_tick_ms() == 30_000



# ------------------------------------------ the hourly reload of a stuck tab
def _stuck(clock, state=NOT_RENDERED, options=None, **kw):
    page = ChangingPage(READY, state, **kw)
    dy, heard = _client(page, clock, **(options or {}))
    dy._running = True
    dy._tick()   # ready
    dy._tick()   # stuck, from now
    return dy, page, heard


def _tick_at(dy, clock, seconds):
    clock.advance(seconds * 1000)
    dy._tick()


def test_a_tab_stuck_for_60_s_is_reloaded_once():
    """An uncovered chat_not_rendered for 60 s, with its reload switched on:
    the one reload of the hour, told to the listeners, then the tab's own
    state. Not at 59 s."""
    clock = Clock()
    dy, page, heard = _stuck(clock, after_reload=READY, options=RELOAD_UNCOVERED)

    _tick_at(dy, clock, 59)
    assert page.reloads == []
    _tick_at(dy, clock, 1)

    assert page.reloads == ["load"]
    assert dy.status().state == "ready" and dy.status().browser.reload_count == 1
    assert [s for s, _ in heard] == ["ready", "chat_not_rendered", "starting", "ready"]
    assert "reloading the tab: chat_not_rendered for 60 s" in heard[2][1]


def test_an_unreadable_tab_is_reloaded_after_60_s_too():
    clock = Clock()
    page = ChangingPage(READY)
    dy, heard = _client(page, clock)
    dy._running = True
    dy._tick()
    page.state_raises = True
    dy._tick()
    assert dy.status().state == "page_unreadable"

    _tick_at(dy, clock, 60)

    assert page.reloads == ["load"] and dy.status().browser.reload_count == 1


def test_the_reload_of_the_hour_once_spent_is_not_available_and_not_repeated():
    """The service turns a stuck page `failed` 60 s on when no reload is
    left (contract: "no reload to use")."""
    clock = Clock()
    dy, page, _ = _stuck(clock, after_reload=NOT_RENDERED, options=RELOAD_UNCOVERED)
    assert dy.status().reload_available is True

    _tick_at(dy, clock, 60)
    assert page.reloads == ["load"] and dy.status().state == "chat_not_rendered"
    assert dy.status().reload_available is False

    for _ in range(59):          # stuck for the rest of the hour
        _tick_at(dy, clock, 60)
    assert page.reloads == ["load"] and dy.status().reload_available is False

    _tick_at(dy, clock, 60)      # an hour after the reload, and still stuck
    assert page.reloads == ["load", "load"]


@pytest.mark.parametrize("state", [READY | {"logged_out": True}, READY | {"challenge": True}])
def test_a_logged_out_or_challenged_page_is_never_reloaded_or_navigated_however_long_it_lasts(state):
    """A person is at the page: no reload, no navigation."""
    clock = Clock()
    page = ChangingPage(READY, state)
    dy, _ = _client(page, clock)
    dy._running = True
    dy._tick()
    for _ in range(240):         # two hours of 30 s checks
        _tick_at(dy, clock, 30)

    assert page.reloads == [] and page.gotos == []


def test_a_tab_that_recovers_before_60_s_starts_the_count_again():
    clock = Clock()
    page = ChangingPage(READY, NOT_RENDERED)
    dy, _ = _client(page, clock)
    dy._running = True
    dy._tick()
    dy._tick()
    _tick_at(dy, clock, 40)
    page.states = [READY]
    _tick_at(dy, clock, 5)
    page.states = [NOT_RENDERED]
    _tick_at(dy, clock, 5)
    _tick_at(dy, clock, 40)

    assert page.reloads == []


def test_a_reload_that_fails_is_told_and_the_tab_read_again():
    clock = Clock()
    dy, page, heard = _stuck(clock, options=RELOAD_UNCOVERED)

    def refuse(wait_until=None, timeout=None):
        raise RuntimeError("net::ERR_ABORTED")
    page.reload = refuse
    _tick_at(dy, clock, 60)

    assert any("the reload failed: net::ERR_ABORTED" in (d or "") for _, d in heard)
    assert dy.status().state == "chat_not_rendered" and dy.status().browser.reload_count == 1


@pytest.mark.parametrize("state", [NOT_RENDERED, COVERED, UNPARSED], ids=["no_chat", "covered", "rows_unreadable"])
def test_a_chat_not_rendered_tab_is_never_reloaded_and_offers_no_reload(state):
    """G-02 (final review, 2026-11-16): until the main site's logged-out and
    challenge markers are recorded live, a logout or a challenge on this page
    can read chat_not_rendered -- the login dialog over the chat, a fresh
    profile with no roster and no composer. A reload there is under the
    person scanning the QR. With no reload offered the service reads it
    `failed` 60 s on."""
    clock = Clock()
    dy, page, _ = _stuck(clock, state)
    assert dy.status().reload_available is False
    for _ in range(3 * 60):          # three hours of checks a minute apart
        _tick_at(dy, clock, 60)
        assert dy.status().reload_available is False

    assert page.reloads == [] and dy.status().state == "chat_not_rendered"


def test_with_its_switch_on_an_uncovered_chat_not_rendered_tab_is_reloaded_and_a_covered_one_never():
    """The reload kept for after the markers are recorded (ROADMAP 10k): off
    by default, and even on it never reloads a chat something covers."""
    clock = Clock()
    for state, reloaded in ((NOT_RENDERED, ["load"]), (UNPARSED, ["load"]), (COVERED, [])):
        page = ChangingPage(READY, state)
        dy = Douyin(CDP_URL, clock=clock, reload_uncovered_not_rendered=True)
        dy._page = page
        dy._running = True
        dy._tick()
        dy._tick()
        assert dy.status().reload_available is (state is not COVERED)
        _tick_at(dy, clock, 60)
        assert page.reloads == reloaded


# ------------------------------- the reload budget survives a restart (G-17, final review 7)
def _unreadable(clock, page=None, **options):
    """A client whose tab has just turned page_unreadable, as the page thread reads it."""
    page = page or ChangingPage(READY)
    dy, heard = _client(page, clock, **options)
    dy._running = True
    dy._tick()
    page.state_raises = True
    dy._tick()
    assert dy.status().state == "page_unreadable"
    return dy, page, heard


@pytest.mark.xfail(strict=True, reason="G-17: the hour's reload is kept in memory, so a restart resets it")
def test_a_restart_within_the_hour_does_not_get_a_fresh_reload():
    """The service restarts (a crash loop, a container restart) ten minutes after the last reload and its host hands
    that time back: the stuck tab is not reloaded until an hour after it, and until then no reload is available."""
    clock = Clock()
    dy, page, _ = _unreadable(clock, last_reload_ms=clock.ms - 600_000)

    _tick_at(dy, clock, 60)
    assert page.reloads == [] and dy.status().reload_available is False

    _tick_at(dy, clock, 2999)    # 3659 s after the last reload
    assert page.reloads == []
    _tick_at(dy, clock, 1)       # an hour after it
    assert page.reloads == ["load"]


@pytest.mark.xfail(strict=True, reason="G-17: a reload is not reported to the host, so nothing keeps its time")
def test_a_reload_tells_the_host_when_it_was_made_before_it_is_done():
    clock = Clock()
    page = ChangingPage(READY)
    told = []
    dy, _, _ = _unreadable(clock, page=page, on_repair_times=lambda reload, restarts: told.append(
        (reload, restarts, list(page.reloads))))

    _tick_at(dy, clock, 60)

    assert told == [(clock.ms, (), [])]    # the time is out before the page is touched
    assert page.reloads == ["load"]


@pytest.mark.xfail(strict=True, reason="G-17: no hook for the host to hear the budget from")
def test_a_host_that_cannot_keep_the_time_does_not_stop_the_reload():
    clock = Clock()

    def cannot(reload, restarts):
        raise RuntimeError("the index cannot be written")
    dy, page, _ = _unreadable(clock, on_repair_times=cannot)

    _tick_at(dy, clock, 60)

    assert page.reloads == ["load"] and dy.status().browser.reload_count == 1


@pytest.mark.xfail(strict=True, reason="G-17: the hour's reload is kept in memory")
def test_a_recorded_reload_time_ahead_of_the_clock_counts_as_now():
    """A clock set back must not hold the reload off for as long as it stays behind."""
    clock = Clock()
    dy, page, _ = _unreadable(clock, last_reload_ms=clock.ms + 10 * 3_600_000)

    _tick_at(dy, clock, 60)
    assert page.reloads == []
    _tick_at(dy, clock, 3600)
    assert page.reloads == ["load"]


def test_nothing_to_reload_is_no_reload_available():
    """The page side cannot reload without a page thread and a tab."""
    assert Douyin(CDP_URL).status().reload_available is False


# ------------------------------------- persistent failures escalate (F28)
def _passes(dy, n):
    """Run the real loop for *n* passes on this thread, once: the loop lets
    go of the page when it ends. The state after each pass."""
    seen = []

    def idle(ms):
        seen.append(dy.status().state)
        if len(seen) >= n:
            dy._running = False
    dy._idle = idle
    dy._running = True
    dy._run_loop()
    return seen


def test_a_pass_that_fails_every_time_is_not_reported_ready():
    """A tick error used to be logged every 2-5 s with the status ready."""
    dy, heard = _client(FakePage())
    dy.enable_receiving_msg()
    dy._scan_inbound = lambda: (_ for _ in ()).throw(RuntimeError("roster walk blew up"))

    _passes(dy, 3)

    status = dy.status()
    assert status.state == "page_unreadable"
    assert "3" in status.detail and "roster walk blew up" in status.detail
    assert heard[-1][0] == "page_unreadable"


def test_each_return_from_a_wrong_page_and_its_failure_is_counted_and_told():
    page = FakePage(url="https://www.douyin.com/user/self", goto_raises=True,
                    state=READY)
    dy, heard = _client(page)
    for _ in range(2):
        dy._tick()                       # wrong_page
        dy._wrong_page_since -= 60       # past the grace
        dy._return_blocked_until = 0     # past the hold
        dy._tick()                       # returns, and fails

    told = [detail for state, detail in heard if state == "starting"]
    assert any("return 1 of 3" in d for d in told) and any("return 2 of 3" in d for d in told)
    assert "not on the chat page after 2 returns" in told[-1]


def test_a_pass_that_goes_through_again_reads_ready_at_once():
    dy, heard = _client(FakePage())
    dy.enable_receiving_msg()
    scans = []

    def scan():
        scans.append(1)
        if len(scans) <= 3:
            raise RuntimeError("roster walk blew up")
    dy._scan_inbound = scan

    assert _passes(dy, 4) == ["ready", "ready", "page_unreadable", "ready"]
    assert [state for state, _ in heard] == ["ready", "page_unreadable", "ready"]


def test_a_pass_that_keeps_failing_gets_the_hours_reload_after_60_s():
    """The escalation: page_unreadable for 60 s is the stuck rule's, so the
    tab is reloaded once; if it still fails, the service reads `failed` 60 s
    later (no reload left)."""
    clock = Clock()
    page = ChangingPage(READY)
    dy, _ = _client(page, clock)
    dy.enable_receiving_msg()
    dy._scan_inbound = lambda: (_ for _ in ()).throw(RuntimeError("roster walk blew up"))
    left = [20]

    def idle(ms):
        clock.advance(5000)
        left[0] -= 1
        if left[0] <= 0:
            dy._running = False
    dy._idle = idle
    dy._running = True

    dy._run_loop()

    assert page.reloads == ["load"]
    assert dy.status().state == "page_unreadable" and dy.status().browser.reload_count == 1


def _wandering(page, monkeypatch, hours):
    """Ticks 5 s apart for *hours*, with the wall clock the returns are timed by."""
    import douyin4u.loop as loop

    wall = [1_800_000_000.0]
    monkeypatch.setattr(loop.time, "time", lambda: wall[0])
    dy, heard = _client(page)
    dy._running = True
    for _ in range(int(hours * 3600 // 5)):
        dy._tick()
        wall[0] += 5
    return dy, heard


def test_a_tab_that_keeps_landing_off_the_chat_page_is_returned_3_times_and_then_left(monkeypatch):
    """G-02: a logged-out chat page that redirects to a login page reads
    wrong_page; without a limit it was navigated back every 300 s for as long
    as nobody logged in (24 times in two hours)."""
    page = FakePage(url="https://www.douyin.com/user/self", goto_lands_on="https://www.douyin.com/passport/login")

    dy, heard = _wandering(page, monkeypatch, hours=2)

    assert len(page.gotos) == 3
    assert dy.status().state == "wrong_page" and dy.status().returns_spent is True


class _RedirectedAfterItLoads(FakePage):
    """A chat page that loads and is then redirected away before it ever reads ready."""

    def __init__(self):
        super().__init__(url="https://www.douyin.com/user/self", state=NOT_RENDERED)
        self.reads_left = None

    def goto(self, url, wait_until=None, timeout=None):
        super().goto(url, wait_until, timeout)
        self.reads_left = 2

    def evaluate(self, js, *args, **kwargs):
        if js is JS_DETECT_STATE and self.reads_left is not None:
            self.reads_left -= 1
            if self.reads_left < 0:
                self.url, self.reads_left = "https://www.douyin.com/passport/login", None
        return super().evaluate(js, *args, **kwargs)


def test_a_return_that_lands_and_is_redirected_away_before_the_chat_reads_ready_still_counts(monkeypatch):
    """Landing on the chat page's URL is not being back on the chat: a
    logged-out page may redirect after it loads, and each such return would
    start the count again, a navigation every 20 s for good."""
    page = _RedirectedAfterItLoads()

    dy, heard = _wandering(page, monkeypatch, hours=1)

    assert len(page.gotos) == 3 and dy.status().returns_spent is True


def test_a_tab_back_on_the_chat_page_starts_the_count_of_returns_anew(monkeypatch):
    page = FakePage(url="https://www.douyin.com/user/self", goto_lands_on="https://www.douyin.com/passport/login")
    dy, _ = _wandering(page, monkeypatch, hours=1)
    page.url, page.goto_lands_on = CHAT_URL, None       # a person brings it back
    dy._tick()
    assert dy.status().state == "ready"
    gotos = len(page.gotos)

    page.url = "https://www.douyin.com/user/self"       # and later it wanders off again
    dy._tick()
    dy._wrong_page_since -= 60
    dy._return_blocked_until = 0
    dy._tick()

    assert len(page.gotos) == gotos + 1 and dy.status().state == "ready"


def test_a_failed_return_that_later_lands_starts_the_count_again():
    page = FakePage(url="https://www.douyin.com/user/self", goto_raises=True, state=READY)
    dy, heard = _client(page)
    dy._tick()
    dy._wrong_page_since -= 60
    dy._tick()                           # return 1 fails
    page.goto_raises = False
    dy._wrong_page_since -= 60
    dy._return_blocked_until = 0         # past the 300 s hold
    dy._tick()                           # return 2 lands

    assert dy.status().state == "ready" and dy._returns_in_a_row == 0
    assert heard[-1] == ("ready", None)
