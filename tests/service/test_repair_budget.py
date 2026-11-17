# encoding:utf-8

"""The repair budgets across a restart of the service (final review 7, G-17).

The owner's rule limits the page side's repair: the tab is reloaded at most once an hour, and a dead Chrome is
restarted at most 5 times in 600 s. The library keeps those counts in memory, so a service that restarts (a crash
loop, a container restart) used to get a fresh budget every time it came back. The service owns the store: it hands
the library the times it kept at start, and keeps what the library reports.

Clauses proven here:
- a restart within the hour does not get a fresh reload, through the real service, adapter and library client and
  one data directory shared by two lifetimes of the service;
- the index keeps the times, and an index without them starts a fresh budget;
- a time the index cannot write is the library's to log: it never reaches the index's "failed" record, which only a
  later write of the same kind would clear.

The client is the library's own, its page a FakePage the test drives tick by tick: no browser, no thread, no wait.
"""

import pytest

pytest.importorskip("mcp")

from conftest import TOKEN  # noqa: E402
from fake_chrome import Clock  # noqa: E402
from fakes import CDP_URL, CHAT_URL, FakePage  # noqa: E402
from douyin4u import Douyin  # noqa: E402
from douyin4u.service.adapter import DouyinChannel  # noqa: E402
from douyin4u.service.app import Service  # noqa: E402
from douyin4u.service.config import Settings  # noqa: E402


class UnreadablePage(FakePage):
    """A tab that reads ready until ``state_raises`` is set, then cannot be read: ``page_unreadable``. A reload is
    recorded."""

    def __init__(self):
        super().__init__()
        self.reloads = []

    def reload(self, wait_until=None, timeout=None):
        self.reloads.append(wait_until)


class Driven(Douyin):
    """The library's client with no page thread and no browser: ``start`` hands it its tab, and a test calls ``_tick``."""

    page = None

    def start(self):
        self._page = self.page
        self._running = True
        return True


def _serve(tmp_path, clock):
    """One lifetime of the service on the data directory every lifetime shares: ``(service, client, page)``."""
    page = UnreadablePage()
    made = []

    def make(cdp_url, **options):
        client = Driven(cdp_url, **options)
        client.page = page
        made.append(client)
        return client

    channel = DouyinChannel(CDP_URL, client=make, chat_url=CHAT_URL, clock=clock)
    service = Service(Settings(token=TOKEN, data_dir=str(tmp_path / "data"), display=":99"), channel, clock=clock)
    service.start()
    return service, made[0], page


def _stop(service):
    service.stop()
    service.store.close()


def _stick(client, page, clock, seconds):
    """The tab turns unreadable, and stays so for *seconds*: one read of the tab at the start and one at the end."""
    client._tick()
    page.state_raises = True
    client._tick()
    assert client.status().state == "page_unreadable"
    clock.advance(seconds * 1000)
    client._tick()


@pytest.mark.xfail(strict=True, reason="G-17: the hour's reload is kept in memory, so a restart resets it")
def test_a_restart_within_the_hour_does_not_get_a_fresh_reload(tmp_path):
    clock = Clock()
    first, client, page = _serve(tmp_path, clock)
    _stick(client, page, clock, 60)
    assert page.reloads == ["load"]                  # this lifetime's one reload of the hour
    _stop(first)

    clock.advance(600_000)                            # the service is back ten minutes later
    second, client, page = _serve(tmp_path, clock)
    try:
        _stick(client, page, clock, 60)
        assert page.reloads == []
        assert second.page().reload_available is False

        clock.advance(2_950_000)                      # an hour and ten seconds after the reload, still stuck
        client._tick()
        assert page.reloads == ["load"]
    finally:
        _stop(second)


@pytest.mark.xfail(strict=True, reason="G-17: the hour's reload is kept in memory, so a restart resets it")
def test_a_service_started_on_a_fresh_index_has_its_reload_of_the_hour(tmp_path):
    clock = Clock()
    service, client, page = _serve(tmp_path, clock)
    try:
        _stick(client, page, clock, 60)
        assert page.reloads == ["load"]
        assert service.store.repair_times().last_reload_ms == clock.ms
    finally:
        _stop(service)


@pytest.mark.xfail(strict=True, reason="G-17: the index keeps no repair times")
def test_a_repair_time_the_index_cannot_write_is_not_the_indexs_failure(tmp_path, monkeypatch):
    clock = Clock()
    service, client, page = _serve(tmp_path, clock)
    try:
        def cannot(times):
            raise OSError("disk full")
        monkeypatch.setattr(service.store, "set_repair_times", cannot)

        _stick(client, page, clock, 60)

        assert page.reloads == ["load"]
        assert service.monitor.index_writable is True
    finally:
        _stop(service)
