# encoding:utf-8

"""douyin_account_status (S18): douyin-mcp.md's state table, row by row.

Clauses proven here:
- the state table (page.state -> state, next_action), first match wins,
  including the 60 s rules with the hourly reload spent or not, selector
  health "stale" in any page state, wrong_page failed once its returns are
  spent, a lost or stopped or hung page thread
  (starting while repaired, failed otherwise), shutdown and an unwritable index;
- "receive and send are ready only in ready";
- "state is never older than the page thread's last check, which is
  evidence.observed_at; a thread that stopped checking is never reported as
  the last state it saw";
- page_history records the page-state transitions with their times.
"""

import pytest

pytest.importorskip("mcp")

from douyin4u.service.port import PageStatus, SelectorHealth  # noqa: E402
from douyin4u.service.status import HEARTBEAT_STALE_MS, PageMonitor, derive_state, readiness  # noqa: E402
from douyin4u.service.store import Store  # noqa: E402

NOW = 1_800_000_000_000
STALE = SelectorHealth(status="stale", failing=("roster",))


def page(state="ready", *, running=True, checked_ago=1_000, **kw):
    return PageStatus(state=state, thread_running=running, checked_at_ms=NOW - checked_ago, **kw)


# (case id, page snapshot, how long the page state has lasted, flags, state, next_action)
TABLE = [
    ("starting", page("starting"), 0, {}, "starting", "wait"),
    ("ready", page("ready"), 0, {}, "ready", "none"),
    ("logged_out", page("logged_out"), 0, {}, "logged_out", "scan_qr"),
    ("challenge", page("challenge"), 0, {}, "restricted", "complete_security_verification"),
    ("wrong_page", page("wrong_page"), 0, {}, "disconnected", "wait"),
    ("loading", page("loading"), 0, {}, "disconnected", "wait"),
    ("unreadable_10s", page("page_unreadable"), 10_000, {}, "disconnected", "wait"),
    ("unreadable_61s_reload_left", page("page_unreadable", reload_available=True), 61_000, {},
     "disconnected", "wait"),
    ("unreadable_30s_reload_spent", page("page_unreadable"), 30_000, {}, "disconnected", "wait"),
    ("unreadable_61s_reload_spent", page("page_unreadable"), 61_000, {}, "failed", "check_runtime"),
    ("not_rendered_10s", page("chat_not_rendered"), 10_000, {}, "disconnected", "wait"),
    ("not_rendered_61s_reload_left", page("chat_not_rendered", reload_available=True), 61_000, {},
     "disconnected", "wait"),
    ("not_rendered_61s_reload_spent", page("chat_not_rendered"), 61_000, {}, "failed", "upgrade_adapter"),
    ("stale_selectors_ready", page("ready", selector_health=STALE), 0, {}, "failed", "upgrade_adapter"),
    ("stale_selectors_logged_out", page("logged_out", selector_health=STALE), 0, {}, "failed", "upgrade_adapter"),
    ("thread_stopped", page("ready", running=False), 0, {}, "failed", "check_runtime"),
    ("thread_stopped_repairing", page("ready", running=False, repairing=True), 0, {}, "failed", "check_runtime"),
    ("tab_lost", page("ready", lost=True), 0, {}, "failed", "check_runtime"),
    ("tab_lost_repairing", page("ready", lost=True, repairing=True), 0, {}, "starting", "wait"),
    ("thread_hung", page("ready", checked_ago=HEARTBEAT_STALE_MS + 1), 0, {}, "failed", "check_runtime"),
    ("thread_hung_repairing", page("ready", checked_ago=HEARTBEAT_STALE_MS + 1, repairing=True), 0, {},
     "failed", "check_runtime"),
    ("shutting_down", page("ready"), 0, {"shutting_down": True}, "stopped", "none"),
    ("index_not_writable", page("ready"), 0, {"index_writable": False}, "failed", "check_runtime"),
]


@pytest.mark.parametrize("snapshot, lasted, flags, state, action",
                         [row[1:] for row in TABLE], ids=[row[0] for row in TABLE])
def test_the_state_table(snapshot, lasted, flags, state, action):
    derived = derive_state(snapshot, now_ms=NOW, page_since_ms=NOW - lasted, **flags)
    assert (derived.state, derived.next_action) == (state, action)


def test_wrong_page_is_failed_once_the_page_side_returns_it_no_more():
    """G-02: after 3 returns in a row that did not land the tab is not
    returned again, so it waits for a person: failed, check_runtime."""
    spent = derive_state(PageStatus(state="wrong_page", thread_running=True, checked_at_ms=NOW - 1_000,
                                    returns_spent=True), now_ms=NOW, page_since_ms=NOW)
    assert (spent.state, spent.next_action) == ("failed", "check_runtime")


# ------------------------------------- a repair that nobody is making any more (review 7, G-18)
@pytest.mark.parametrize("snapshot, reason", [
    (page("ready", running=False, repairing=True), "PAGE_THREAD_STOPPED"),
    (page("ready", checked_ago=HEARTBEAT_STALE_MS + 1, repairing=True, lost=True), "PAGE_THREAD_HUNG"),
], ids=["thread_died_inside_a_repair", "thread_hung_inside_a_repair"])
def test_repairing_counts_only_while_the_page_thread_is_alive_and_checking(snapshot, reason):
    """Only the page thread repairs: one that is gone or silent for 90 s is repairing nothing, and the state is
    `failed` for a person, not `starting` until the service is restarted."""
    derived = derive_state(snapshot, now_ms=NOW, page_since_ms=NOW)
    assert (derived.state, derived.next_action, derived.reason_code) == ("failed", "check_runtime", reason)


def test_a_repair_under_way_by_a_live_checking_thread_is_still_starting():
    derived = derive_state(page("ready", lost=True, repairing=True, checked_ago=HEARTBEAT_STALE_MS - 1),
                           now_ms=NOW, page_since_ms=NOW)
    assert (derived.state, derived.next_action) == ("starting", "wait")


@pytest.mark.parametrize("silent_ms, state, action", [
    (HEARTBEAT_STALE_MS - 1_000, "starting", "wait"),
    (HEARTBEAT_STALE_MS + 1_000, "failed", "check_runtime"),
], ids=["89s", "91s"])
def test_a_thread_that_never_checked_is_hung_90_s_after_the_service_started(silent_ms, state, action):
    """A first evaluate() that never returns leaves ``checked_at_ms`` null for good."""
    snapshot = PageStatus(state="starting", thread_running=True, checked_at_ms=None)
    derived = derive_state(snapshot, now_ms=NOW, page_since_ms=NOW - silent_ms, started_ms=NOW - silent_ms)
    assert (derived.state, derived.next_action) == (state, action)


def test_the_monitor_counts_a_silent_thread_from_the_start_of_the_service(tmp_path):
    clock = [NOW]
    store = Store(str(tmp_path / "i.sqlite3"))
    monitor = PageMonitor(store, clock=lambda: clock[0])
    snapshot = PageStatus(state="starting", thread_running=True, checked_at_ms=None)

    assert monitor.evaluate(snapshot)[0].state == "starting"
    clock[0] += HEARTBEAT_STALE_MS + 1_000

    derived = monitor.evaluate(snapshot)[0]
    assert (derived.state, derived.reason_code) == ("failed", "PAGE_THREAD_HUNG")


def test_receive_and_send_are_ready_only_in_ready():
    for state in ("starting", "logged_out", "restricted", "disconnected", "failed", "stopped"):
        block = readiness(state, display_set=True, send_cap_set=True, executor_running=True,
                          media_available=True)
        assert block["receive"] == {"ready": False, "reason_code": "ACCOUNT_NOT_READY"}
        assert block["send"]["ready"] is False
    ready = readiness("ready", display_set=True, send_cap_set=True, executor_running=True, media_available=True)
    assert ready["receive"]["ready"] and ready["send"]["ready"]


def test_send_is_unsupported_while_the_cap_is_unset_and_restricted_during_a_challenge():
    assert readiness("ready", display_set=True, send_cap_set=False, executor_running=True,
                     media_available=True)["send"] == {"ready": False, "reason_code": "UNSUPPORTED"}
    assert readiness("restricted", display_set=True, send_cap_set=True, executor_running=True,
                     media_available=True)["send"] == {"ready": False, "reason_code": "ACCOUNT_RESTRICTED"}


# ---------------------------------------------------------- the full status
def test_a_ready_page_reports_the_heartbeat_as_observed_at(service, channel):
    status = service.account_status()
    assert status["state"] == "ready" and status["next_action"]["code"] == "none"
    assert status["evidence"]["source"] == "browser_page"
    assert status["page"] == {"state": "ready", "detail": None}
    assert status["runtime"]["accessibility"] == "not_applicable"
    assert status["runtime"]["window_manager"] == "openbox"
    assert status["runtime"]["client_process"] == "running" and status["runtime"]["client_pid"] == 4242
    assert status["browser"] == {"name": "Google Chrome", "version": None}
    assert "client" not in status
    assert status["readiness"]["login"] == {"ready": False, "reason_code": "UNSUPPORTED"}


def test_a_stopped_page_thread_is_failed_and_not_its_last_state(service, channel):
    channel.set(thread_running=False, checked_at_ms=1_000)
    channel.heartbeat = False
    status = service.account_status()
    assert status["state"] == "failed" and status["next_action"]["code"] == "check_runtime"
    assert status["evidence"]["source"] == "supervisor"
    assert status["evidence"]["observed_at"] != "1970-01-01T00:00:01.000Z"
    assert "not checking" in status["page"]["detail"]


def test_a_challenge_is_a_restriction_of_scope_all(service, channel):
    channel.set(state="challenge")
    status = service.account_status()
    assert status["state"] == "restricted"
    assert status["restriction"]["scope"] == "all"


def test_transitions_are_recorded_with_state_since(service, channel):
    first = service.account_status()
    assert first["last_transition"] is None
    channel.set(state="logged_out")
    second = service.account_status()
    assert second["last_transition"]["from"] == "ready" and second["last_transition"]["to"] == "logged_out"
    assert second["state_since"] >= first["state_since"]


def test_an_index_that_cannot_be_written_is_failed(service, channel):
    from douyin4u.service.port import PageMessage

    with pytest.raises(Exception):
        service.sink.on_messages("fan", [PageMessage(server_id="", seq=1, is_self=False, type="text")], 1)
    status = service.account_status()
    assert status["state"] == "failed" and status["next_action"]["code"] == "check_runtime"


def test_a_failed_message_write_stays_failed_until_a_message_write_succeeds(service, channel, caplog):
    from douyin4u.service.port import PageMessage, RosterRow

    bad = PageMessage(server_id="", seq=1, is_self=False, type="text", text="hi")
    with pytest.raises(Exception):
        service.sink.on_messages("fan", [bad], 1)
    service.sink.on_roster([RosterRow("fan", "Fan")])  # the next scan tick's roster write succeeds ...
    assert service.account_status()["state"] == "failed"  # ... and the message is still not stored
    service.sink.on_messages("fan", [PageMessage(server_id="m1", seq=1, is_self=False, type="text", text="hi")], 1)
    assert service.account_status()["state"] == "ready"
    assert any("on_messages" in r.getMessage() and r.exc_info for r in caplog.records)  # the cause is logged


# ----------------------------------------------------------- page history
def test_page_history_records_every_event_the_page_thread_reports(tmp_path):
    """A repair comes as repeated ("starting", detail, at_ms) events, one per
    action and outcome (supervisor.py): each is history, so a logout can be
    compared with what the service did about the tab. Repeats do not move
    since when the tab has shown its state (the 60 s rules)."""
    store = Store(str(tmp_path / "i.sqlite3"))
    monitor = PageMonitor(store, clock=lambda: NOW)
    monitor.on_page_state("starting", "the chat tab was closed", NOW - 3000)
    monitor.on_page_state("starting", "reopening the chat tab (step 1)", NOW - 2500)
    monitor.on_page_state("starting", "the chat tab is open again", NOW - 2000)
    assert monitor.page_since() == NOW - 3000
    monitor.on_page_state("ready", None, NOW - 1000)
    assert [(e["state"], e["detail"], e["at_ms"]) for e in store.page_history(10)] == [
        ("starting", "the chat tab was closed", NOW - 3000),
        ("starting", "reopening the chat tab (step 1)", NOW - 2500),
        ("starting", "the chat tab is open again", NOW - 2000),
        ("ready", None, NOW - 1000)]
    assert monitor.page_since() == NOW - 1000


def test_a_snapshot_adds_a_change_nobody_reported_and_never_repeats_one(tmp_path):
    """Every tool call reads a snapshot: it records a state the page thread
    has not reported (yet), and nothing the page thread's own report of the
    same reading already holds."""
    store = Store(str(tmp_path / "i.sqlite3"))
    monitor = PageMonitor(store, clock=lambda: NOW)
    monitor.evaluate(page("ready", checked_ago=3000))
    monitor.evaluate(page("ready", checked_ago=2000))  # no change: nothing
    monitor.evaluate(page("challenge", checked_ago=1000))  # seen in a snapshot first ...
    monitor.on_page_state("challenge", None, NOW - 1000)  # ... then its listener event: the same reading
    monitor.on_page_state("logged_out", "the login dialog", NOW - 500)
    monitor.evaluate(page("logged_out", detail="the login dialog", checked_ago=500))  # already recorded
    assert [(e["state"], e["at_ms"]) for e in store.page_history(10)] == [
        ("ready", NOW - 3000), ("challenge", NOW - 1000), ("logged_out", NOW - 500)]


def test_a_page_history_write_that_fails_is_logged(tmp_path, caplog):
    store = Store(str(tmp_path / "i.sqlite3"))
    monitor = PageMonitor(store, clock=lambda: NOW)
    store.close()  # every write now raises
    monitor.on_page_state("ready", None, NOW)  # never stops the page thread ...
    assert any("page history" in r.getMessage() for r in caplog.records)  # ... but says why


def test_the_window_manager_is_openbox_with_a_display_and_null_without(service, tmp_path, channel):
    from douyin4u.service.app import Service
    from douyin4u.service.config import Settings

    assert service.account_status()["runtime"]["window_manager"] == "openbox"  # DOUYIN4U_DISPLAY=:99
    bare = Service(Settings(token="t", data_dir=str(tmp_path / "bare")), channel)
    try:
        runtime = bare.account_status()["runtime"]
        assert runtime["display"] == "down" and runtime["window_manager"] is None
    finally:
        bare.store.close()
