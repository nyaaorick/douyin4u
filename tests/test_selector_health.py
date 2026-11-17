# encoding:utf-8

"""Selector health (S24): is the page still shaped the way the scripts read it?

Contract, ``douyin_get_diagnostics``: ``selector_health`` is the result of a
read-only check of the page's selectors that runs on a schedule, so a page
change shows up as a diagnosis and not as silence. Three layers:

* ``selector_health`` is pure, over what the page script answered;
* the script itself, on the fake chat page in Chromium: a broken fixture
  selector reads ``stale`` and is named in ``failing`` (the plan's measure);
* the page thread's schedule, published through ``Douyin.status()``.

The Chromium ones skip unless ``DOUYIN4U_TEST_CHROME`` names a browser binary.
"""

import json

import pytest

from douyin4u import loop
from douyin4u.client import Douyin
from fakes import CDP_URL, RecordingSink
from douyin4u.page.health import selector_health
from douyin4u.page.scripts import JS_CHECK_SELECTORS, script_arg
from douyin4u.page.selectors import HEALTH_CHECKS
from douyin4u.status import SelectorHealth, Status

AT = 1_789_000_000_000


def _result(open_conversation=True, active_row=None, unreadable=None, **gone):
    """What JS_CHECK_SELECTORS answers on a healthy page, then changed:
    ``name=0`` takes a hook away, ``unreadable="message"`` makes the objects of
    that fiber prop unreadable, ``active_row`` sets the highlighted rows."""
    found, read = {}, {}
    for check in HEALTH_CHECKS:
        if check["group"] == "open" and not open_conversation:
            found[check["name"]] = 0
            continue
        found[check["name"]] = 3
        if check["fiber"]:
            read[check["name"]] = 0 if check["fiber"] == unreadable else 3
    found.update(gone)
    return {"found": found, "read": read,
            "active_row": (1 if open_conversation else 0) if active_row is None else active_row}


# ------------------------------------------------------------- the pure part
def test_a_healthy_page_is_ok_with_nothing_failing():
    assert selector_health(_result(), AT) == SelectorHealth("ok", AT, ())


def test_a_page_with_no_conversation_open_is_ok_without_its_composer_and_message_list():
    """Those hooks only exist while a conversation is open: absent, they say nothing."""
    assert selector_health(_result(open_conversation=False), AT) == SelectorHealth("ok", AT, ())


@pytest.mark.parametrize("name", ["row", "row_title", "composer_hook", "composer", "list_wrapper",
                                  "list_scroller", "message_box"])
def test_a_hook_that_is_gone_is_stale_and_named(name):
    assert selector_health(_result(**{name: 0}), AT) == SelectorHealth("stale", AT, (name,))


@pytest.mark.parametrize("fiber", ["conversation", "cur_conversation", "message"])
def test_a_fiber_prop_that_no_longer_reads_is_stale_and_named(fiber):
    health = selector_health(_result(unreadable=fiber), AT)

    assert (health.status, health.failing) == ("stale", (f"fiber:{fiber}",))


def test_every_failing_name_is_listed_in_the_tables_order():
    health = selector_health(_result(composer=0, row_title=0, unreadable="message"), AT)

    assert health.failing == ("row_title", "composer", "fiber:message")


def test_a_renamed_row_hook_is_stale_while_a_conversation_is_open():
    """Its composer is there and its rows are not: the page is a chat."""
    assert selector_health(_result(row=0), AT).failing == ("row",)


def test_the_highlighted_row_alone_says_a_conversation_is_open():
    """Even when every hook of the open conversation is the one that changed."""
    only_the_row = _result(open_conversation=False, active_row=1)

    assert selector_health(only_the_row, AT).failing == ("composer_hook", "composer", "list_wrapper",
                                                         "list_scroller", "message_box")


def test_a_page_that_shows_no_chat_at_all_is_unknown_not_stale():
    """Nothing to compare: a login page, an inbox with no conversations. The
    page state says what is wrong there."""
    nothing = _result(open_conversation=False, row=0, row_title=0)

    assert selector_health(nothing, AT) == SelectorHealth("unknown", AT, ())


@pytest.mark.parametrize("result", [None, "x", {}, {"found": None}, {"found": []}])
def test_an_answer_that_cannot_be_read_is_unknown(result):
    assert selector_health(result, AT) == SelectorHealth("unknown", AT, ())


# --------------------------------------------------- the script, on the page
T0 = 1_789_000_000_000
SCENARIO = {
    "conversations": [
        {"secUid": "MS4wfan1", "nickname": "小明", "shortId": "7001", "firstSeq": 59,
         "messages": [{"text": "在吗", "createdAt": T0}, {"text": "我在的", "fromMe": True, "createdAt": T0 + 1}]},
        {"secUid": "MS4wfan2", "nickname": "小红", "shortId": "7002", "messages": [{"text": "hi", "createdAt": T0 + 5}]},
    ],
    "active": "MS4wfan1",
}


def _load(page, scenario=SCENARIO, **config):
    for key, value in config.items():
        page.evaluate("([k, v]) => { window.__fake.config[k] = v; }", [key, value])
    page.evaluate("s => window.__fake.load(s)", scenario)


def _health(page):
    answer = json.loads(page.evaluate(JS_CHECK_SELECTORS, script_arg(checks=HEALTH_CHECKS)))
    return selector_health(answer, AT)


def test_the_fixture_page_reads_ok(fake_page):
    _load(fake_page)

    assert _health(fake_page) == SelectorHealth("ok", AT, ())


def test_the_fixture_page_with_no_conversation_open_reads_ok(fake_page):
    _load(fake_page, dict(SCENARIO, active=None))

    assert _health(fake_page) == SelectorHealth("ok", AT, ())


@pytest.mark.parametrize("config, failing", [
    ({"conversationProp": "conversationModel"}, ("fiber:conversation",)),
    ({"messageProp": "msg"}, ("fiber:message",)),
    ({"curConversationProp": "current"}, ("fiber:cur_conversation",)),
])
def test_a_renamed_fiber_prop_on_the_fixture_reads_stale_and_is_named(fake_page, config, failing):
    _load(fake_page, **config)

    health = _health(fake_page)

    assert (health.status, health.failing) == ("stale", failing)


@pytest.mark.parametrize("breakage, failing", [
    ("document.querySelector('[data-e2e=\"msg-input\"] [contenteditable]').removeAttribute('contenteditable')",
     ("composer",)),
    ("document.querySelector('.messageMessageListlist').className = 'x'", ("list_scroller",)),
    ("document.querySelectorAll('.messageMessageBoxmessageBox').forEach((e) => { e.className = 'y'; })",
     ("message_box",)),
    ("document.querySelectorAll('.conversationConversationItemtitle').forEach((e) => { e.className = 'z'; })",
     ("row_title",)),
])
def test_a_class_or_hook_the_fixture_lost_reads_stale_and_is_named(fake_page, breakage, failing):
    _load(fake_page)
    fake_page.evaluate(f"() => {{ {breakage}; }}")

    health = _health(fake_page)

    assert (health.status, health.failing) == ("stale", failing)


# ------------------------------------------- the page thread's own schedule
@pytest.fixture
def dy(fake_page, fake_site, monkeypatch):
    monkeypatch.setattr(loop, "_SELECTOR_RECHECK_MS", 0)
    _load(fake_page)
    client = Douyin(CDP_URL, sink=RecordingSink(), chat_url=f"{fake_site}/chat", clock=lambda: AT)
    client._page = fake_page
    return client


def _counted(client):
    """Count the page script runs the schedule makes."""
    runs = []
    check = client._chat.check_selectors
    client._chat.check_selectors = lambda: runs.append(1) or check()
    return runs


def test_before_any_check_the_status_says_unknown(dy):
    assert dy.status().selector_health == SelectorHealth("unknown", None, ())
    assert Status().selector_health == SelectorHealth()


def test_a_tick_on_a_healthy_page_publishes_ok_with_its_time(dy):
    dy._tick()

    assert dy.status().selector_health == SelectorHealth("ok", AT, ())


def test_a_tick_on_a_page_that_changed_publishes_stale_and_the_names(dy, fake_page):
    _load(fake_page, messageProp="msg")

    dy._tick()

    assert dy.status().selector_health == SelectorHealth("stale", AT, ("fiber:message",))


def test_the_check_runs_once_per_interval_and_not_every_tick(dy):
    runs = _counted(dy)

    dy._tick()
    dy._tick()
    dy._tick()

    assert len(runs) == 1


def test_the_interval_is_the_hosts(fake_page, fake_site):
    _load(fake_page)
    never = Douyin(CDP_URL, sink=RecordingSink(), chat_url=f"{fake_site}/chat", selector_check_seconds=0)
    never._page = fake_page
    runs = _counted(never)

    never._tick()

    assert runs == [] and never.status().selector_health.status == "unknown"


def test_a_check_that_finds_the_page_stale_looks_again_before_saying_so(dy):
    """A conversation still loading has no message list for a moment."""
    reads = []
    real = dy._chat.check_selectors

    def check():
        read = real()
        if not reads:  # the first look: the message list is not rendered yet
            read = read._replace(value={**read.value, "found": {**read.value["found"], "message_box": 0}})
        reads.append(1)
        return read
    dy._chat.check_selectors = check

    dy._tick()

    assert (len(reads), dy.status().selector_health) == (2, SelectorHealth("ok", AT, ()))


def test_a_page_that_is_not_the_chat_is_not_checked(dy, fake_page):
    runs = _counted(dy)
    fake_page.evaluate("() => window.__fake.cover('verifycenter-mask')")  # a challenge

    dy._tick()

    assert dy.status().state == "challenge" and runs == []
