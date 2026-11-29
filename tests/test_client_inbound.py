# encoding:utf-8

"""What the client hands out, and when -- the inbound half of Douyin.

Every test here pins an incident from CowAgent's Douyin channel, which owned
this logic before it moved into douyin4u; the dates say which. What used to be
asserted as "produced to the agent" is now "handed to the sink", because
who gets answered is the host's decision, not the client's.
"""

import json
import logging
import time

import pytest

from douyin4u.client import Douyin
from douyin4u.inbound import _SCROLL_BACK_AFTER_SECONDS
from fakes import CDP_URL, FakePage, RecordingSink, drain, drained, msg_rows, panel, row


# ------------------------------------------------------------ first sight
def test_first_sight_of_a_fan_starts_after_the_newest_message_and_hands_out_nothing(client):
    """No backlog replay for a fan never seen before."""
    client._page = FakePage(panel=panel(msg_rows(59, "history 1"), msg_rows(60, "history 2")))

    out, trusted = drain(client)

    assert trusted is True
    assert out == []
    assert client._sink.position("fan1") == 60


FIRST_START = 1_789_000_000_000


def _first_start_client(**page):
    dy = Douyin(CDP_URL, sink=RecordingSink(), first_start_ms=FIRST_START)
    dy._page = FakePage(**page)
    return dy


def test_a_new_fans_messages_since_the_first_start_are_delivered_and_their_history_is_not():
    """F01, Q3 (owner, 2026-11-16): a fan seen for the first time has what
    they sent since the service's first start delivered -- what arrived
    while it was down included -- and nothing older. First sight used to
    start after the newest message on screen, so a new fan's first message
    was never handed out."""
    dy = _first_start_client(panel=panel(
        msg_rows(59, "以前的", created_at_ms=FIRST_START - 60_000),
        msg_rows(60, "以前回的", is_me=True, created_at_ms=FIRST_START - 1),
        msg_rows(61, "在吗", created_at_ms=FIRST_START),
        msg_rows(62, "人呢", created_at_ms=FIRST_START + 5_000),
    ))

    out, trusted = drain(dy)

    assert ([m.content for m in out], trusted) == (["在吗", "人呢"], True)
    assert dy._sink.position("fan1") == 62


def test_with_no_first_start_yet_the_first_ready_read_starts_the_clock():
    """G-01, owner 2026-11-16 ("First logged-in read"): the first-sight clock
    is the first time the page reads ready, not the first process start.
    Before it nothing is new; what a fan first seen after it sent since then
    is delivered, and the listeners hear that read at the clock's time."""
    dy = Douyin(CDP_URL, sink=RecordingSink(), clock=lambda: FIRST_START)
    heard = []
    dy.add_page_state_listener(lambda *event: heard.append(event))
    dy._page = page = FakePage(roster=[row("fan1", last_seq=59, index=0, is_active=True)],
                               panel=panel(msg_rows(59, "登录前", created_at_ms=FIRST_START - 1)))

    dy._tick()                       # the first ready read: fan1's message is history
    page.active_sec_uid = "fan2"     # a fan first seen afterwards
    page.roster = [row("fan2", last_seq=1, index=0, is_active=True)]
    page.panel = panel(msg_rows(1, "登录后", created_at_ms=FIRST_START + 5_000))
    dy._tick()

    assert heard[0] == ("ready", None, FIRST_START)
    assert [m.content for m in drained(dy)] == ["登录后"]
    assert (dy._sink.position("fan1"), dy._sink.position("fan2")) == (59, 1)


def test_a_message_with_no_time_is_history_on_first_sight():
    dy = _first_start_client(panel=panel(msg_rows(59, created_at_ms=FIRST_START - 1),
                                         msg_rows(60, "没有时间")))
    dy._page.panel["items"][1]["created_at_ms"] = None

    out, trusted = drain(dy)

    assert (out, trusted) == ([], True)
    assert dy._sink.position("fan1") == 60


def test_first_sight_waits_while_the_list_is_still_filling_in(client):
    """Two reads must agree on the newest message before it becomes the
    starting point; otherwise the rest of a list still rendering would be
    replayed as new on the next read."""
    client._page = FakePage(panels=[panel(msg_rows(59)), panel(msg_rows(59), msg_rows(60))])

    out, trusted = drain(client)

    assert trusted is False
    assert out == []
    assert client._sink.position("fan1") is None


def test_first_sight_never_starts_from_an_empty_list(client):
    """No roster row exists without a message, so an empty list is a
    conversation still loading."""
    client._page = FakePage(panel=panel())

    _, trusted = drain(client)

    assert trusted is False
    assert client._sink.position("fan1") is None


def test_a_fan_first_seen_through_a_scrolled_up_panel_is_not_baselined_there(client):
    """A baseline at the newest message on screen would later replay every
    message between it and the real newest one as new."""
    client._page = FakePage(panel=dict(panel(msg_rows(63)), scrolled_px=1400))

    assert client._drain_open_panel("fan1", [row("fan1", last_seq="86")]) is False
    assert client._sink.position("fan1") is None


# ------------------------------------------------------------- past the mark
def test_a_message_past_the_mark_is_handed_out_exactly_once(client):
    client._sink.positions["fan1"] = 60
    client._page = FakePage(panel=panel(msg_rows(59), msg_rows(60), msg_rows(61, "新消息")))

    first, _ = drain(client)
    second, _ = drain(client)

    assert [m.content for m in first] == ["新消息"]
    assert second == []
    assert client._sink.position("fan1") == 61


def test_a_handed_out_message_carries_its_ids_and_its_time(client):
    client._sink.positions["fan1"] = 60
    client._page = FakePage(panel=panel(msg_rows(61, "在吗", created_at_ms=1789653186726)))

    (msg,), _ = drain(client)

    assert (msg.id, msg.seq, msg.type, msg.content) == ("sid61", 61, "text", "在吗")
    assert (msg.is_self, msg.created_at_ms) == (False, 1789653186726)
    assert client._sink.calls == [("messages", "fan1", ["sid61"], 61)]


def test_the_2026_09_17_empty_read_replay_cannot_happen(client):
    """06:52:42 live: a read caught the list empty while it reloaded, the old
    position cursor dropped to 0, and the next read replayed seq 59-78 -- the
    whole window -- answering old messages again on the real account and
    filing old replies as typed by hand."""
    client._sink.positions["fan1"] = 78
    window = panel(*[msg_rows(seq, f"old {seq}", is_me=seq % 2 == 0) for seq in range(59, 79)])
    client._page = FakePage(panels=[panel(), window])

    loading, _ = drain(client)
    loaded, _ = drain(client)

    assert loading == [] and loaded == []
    assert client._sink.position("fan1") == 78


def test_rows_still_belonging_to_the_previous_conversation_are_ignored(client):
    """Right after a switch the roster highlight can already say fan1 while
    the list still shows someone else's messages."""
    client._sink.positions["fan1"] = 10
    client._page = FakePage(panel=panel(msg_rows(11, "别人的消息", short_id="someone_else")))

    out, trusted = drain(client)

    assert trusted is False
    assert out == []
    assert client._sink.position("fan1") == 10


def test_a_read_stopped_at_an_unacknowledged_bubble_is_not_up_to_date(client):
    """F06: rows [#59, the account's own bubble still sending, #61]. The read
    stops before the bubble, which has no ids yet, so #61 is not read; the
    drain must not report the conversation as read up to date, or a caller
    would take #61 as seen."""
    client._sink.positions["fan1"] = 58
    sending = [dict(msg_rows(60, "收到", is_me=True)[0], server_id="", seq="")]
    client._page = FakePage(panels=[
        panel(msg_rows(59, "在吗"), sending, msg_rows(61, "人呢")),
        panel(msg_rows(59, "在吗"), msg_rows(60, "收到", is_me=True), msg_rows(61, "人呢")),
    ])
    roster = [row("fan1", last_seq="61")]

    first = client._drain_open_panel("fan1", roster)
    before_ack = drained(client)
    second = client._drain_open_panel("fan1", roster)

    assert (first, [m.seq for m in before_ack]) == (False, [59])
    assert (second, [m.seq for m in drained(client)]) == (True, [60, 61])


def test_older_history_loaded_by_scrolling_up_is_not_new(client):
    client._sink.positions["fan1"] = 78
    client._page = FakePage(panel=panel(*[msg_rows(seq) for seq in range(20, 79)]))

    out, _ = drain(client)

    assert out == []


def test_two_identical_messages_in_a_row_are_both_handed_out(client):
    client._sink.positions["fan1"] = 60
    client._page = FakePage(panel=panel(msg_rows(61, "dd"), msg_rows(62, "dd")))

    out, _ = drain(client)

    assert [m.content for m in out] == ["dd", "dd"]


def test_rows_are_dropped_when_the_panel_switched_conversation_mid_read(client):
    """The operator shares this browser and can click away at any moment.
    Rows read after such a switch belong to a different fan and must never be
    filed under the expected fan's id."""
    client._sink.positions["fan1"] = 10
    client._page = FakePage(active_sec_uid="fan2", panel=panel(msg_rows(11, "另一个人的消息")))

    out, trusted = drain(client)

    assert trusted is False
    assert out == []
    assert client._sink.position("fan1") == 10


def test_a_failed_panel_read_leaves_the_mark_alone(client):
    client._sink.positions["fan1"] = 5
    client._page = FakePage(panel_raises=True)

    out, trusted = drain(client)

    assert trusted is False
    assert out == []
    assert client._sink.position("fan1") == 5


def test_the_accounts_own_messages_are_handed_out_flagged_as_self(client):
    """Only the host knows which of them it sent and which a person typed on
    the real page -- so the client hands both out and says which side wrote it."""
    client._sink.positions["fan1"] = 0
    client._page = FakePage(panel=panel(msg_rows(1, "我来接一下", is_me=True)))

    (msg,), _ = drain(client)

    assert msg.is_self is True


def test_an_own_message_douyin_kept_to_this_account_says_so(client):
    """2026-09-21: every message sent from the creator-center chat was stored
    as visible to its sender only, and nothing on this side said otherwise."""
    client._sink.positions["fan1"] = 0
    rows = [dict(r, self_only=True) for r in msg_rows(1, "在的", is_me=True)]
    client._page = FakePage(panel=panel(rows))

    (msg,), _ = drain(client)

    assert msg.self_only is True


def test_a_non_text_message_is_handed_out_with_its_type(client):
    """Classified in the browser; what to do with a picture is the host's call."""
    client._sink.positions["fan1"] = 0
    client._page = FakePage(panel=panel(msg_rows(1, "", kind="image")))

    (msg,), _ = drain(client)

    assert msg.type == "image"


def test_an_image_is_handed_out_with_its_pictures_key_and_urls(client):
    """What douyin_fetch_media needs to fetch and decrypt it later; an image
    has no text."""
    content = json.dumps({"resource_url": {
        "skey": "ab" * 32, "data_size": 99, "origin_url_list": ["https://o/1", "https://o/2"],
        "large_url_list": ["https://l/1"], "thumb_url_list": ["https://t/1"]}})
    client._sink.positions["fan1"] = 0
    client._page = FakePage(panel=panel(msg_rows(1, "", kind="image", content=content)))

    (msg,), _ = drain(client)

    assert (msg.type, msg.content, msg.raw_type) == ("image", None, 27)
    assert (msg.image.skey, msg.image.data_size) == ("ab" * 32, 99)
    assert dict(msg.image.urls) == {"original": "https://o/1", "large": "https://l/1", "thumbnail": "https://t/1"}


# ---------------------------------------------------------------- voice notes
def test_a_voice_note_with_its_transcript_is_handed_out_as_voice_with_the_text(client):
    client._sink.positions["fan1"] = 0
    client._page = FakePage(panel=panel(msg_rows(1, "语音语音语音。", kind="voice")))

    (msg,), trusted = drain(client)

    assert (msg.type, msg.content) == ("voice", "语音语音语音。")
    assert trusted is True and client._page.voice_converts == []


def test_a_voice_note_without_text_is_held_and_its_transcript_asked_for_once(client, no_voice_delay):
    """Nothing behind it goes out first, the mark stays before it, and a
    second read inside the wait does not click 转文字 again."""
    client._sink.positions["fan1"] = 0
    client._page = FakePage(panel=panel(msg_rows(1, "在吗"), msg_rows(2, "", kind="voice"), msg_rows(3, "听到没")))

    first, trusted = drain(client)
    second, _ = drain(client)

    assert [m.content for m in first] == ["在吗"] and second == []
    assert trusted is False
    assert client._page.voice_converts == ["sid2"]
    assert client._sink.position("fan1") == 1


def test_a_held_voice_note_goes_out_with_its_text_once_the_transcript_appears(client):
    client._sink.positions["fan1"] = 0
    client._page = FakePage(panels=[
        panel(msg_rows(1, "", kind="voice"), msg_rows(2, "听到没")),
        panel(msg_rows(1, "为什么抖音可以发语音消息？", kind="voice"), msg_rows(2, "听到没")),
    ])

    held, _ = drain(client)
    out, trusted = drain(client)

    assert held == [] and trusted is True
    assert [(m.type, m.content) for m in out] == [("voice", "为什么抖音可以发语音消息？"), ("text", "听到没")]
    assert client._voice_waits == {}


def test_a_voice_note_still_without_text_after_the_wait_goes_out_with_no_text(client, caplog, no_voice_delay):
    """No transcript is not an empty one: the contract's text is null."""
    client._sink.positions["fan1"] = 0
    client._page = FakePage(panel=panel(msg_rows(1, "", kind="voice")))
    drain(client)
    sec_uid, _since = client._voice_waits["sid1"]
    client._voice_waits["sid1"] = (sec_uid, time.time() - 60)

    with caplog.at_level(logging.WARNING):
        (msg,), _ = drain(client)

    assert (msg.type, msg.content) == ("voice", None)
    assert any("no transcript" in r.getMessage() for r in caplog.records)


def test_a_held_voice_note_that_was_recalled_is_forgotten(client, no_voice_delay):
    """Addendum bug 3: an entry left only when its note came back, so a note
    recalled while held stayed in _voice_waits for the client's life."""
    client._sink.positions["fan1"] = 1
    client._page = FakePage(panels=[
        panel(msg_rows(1), msg_rows(2, "", kind="voice")),
        panel(msg_rows(1), msg_rows(3, "算了不说了")),
    ])
    drain(client)
    assert list(client._voice_waits) == ["sid2"]

    out, trusted = drain(client)

    assert ([m.content for m in out], trusted) == (["算了不说了"], True)
    assert client._voice_waits == {}


def _clocked(monkeypatch, delay_ms):
    """The inbound side's clock, moved by hand, and the human delay before a voice note's right click."""
    from types import SimpleNamespace

    import douyin4u.inbound as inbound

    now = [1000.0]
    monkeypatch.setattr(inbound, "time", SimpleNamespace(time=lambda: now[0], localtime=time.localtime))
    monkeypatch.setattr(inbound, "sample_voice_delay_ms", lambda rng=None: delay_ms, raising=False)
    return now


def test_a_fans_voice_note_is_right_clicked_only_after_a_sampled_human_delay(client, monkeypatch):
    """A person sees the note arrive, then reaches for it: never within the read that first showed it."""
    now = _clocked(monkeypatch, 1500)
    client._sink.positions["fan1"] = 0
    client._page = FakePage(panel=panel(msg_rows(1, "", kind="voice")))

    held, _ = drain(client)
    assert (held, client._page.voice_converts) == ([], [])
    now[0] += 1.4
    drain(client)
    assert client._page.voice_converts == []

    now[0] += 0.2
    drain(client)
    assert client._page.voice_converts == ["sid1"]


def test_the_accounts_own_voice_note_is_never_clicked_and_goes_out_at_once_without_text(client):
    """Transcribing one's own note is no person's habit, and it costs a recognition request the server sees."""
    client._sink.positions["fan1"] = 0
    client._page = FakePage(panel=panel(msg_rows(1, "", kind="voice", is_me=True), msg_rows(2, "在吗")))

    out, trusted = drain(client)

    assert [(m.type, m.content, m.is_self) for m in out] == [("voice", None, True), ("text", "在吗", False)]
    assert trusted is True and client._page.voice_converts == []


@pytest.mark.parametrize("change", [
    lambda page: page.state.update(challenge=True),
    lambda page: setattr(page, "active_sec_uid", "fan2"),
], ids=["a challenge", "another conversation"])
def test_the_menu_item_is_not_clicked_when_the_page_changed_after_the_right_click(client, monkeypatch, change):
    """The guard is asked before each of the two clicks: a challenge, or the operator opening another fan, between
    them leaves 转文字 unclicked and the page alone."""
    _clocked(monkeypatch, 0)
    client._sink.positions["fan1"] = 0
    page = FakePage(panel=panel(msg_rows(1, "", kind="voice")))
    page.on_menu = lambda: change(page)
    client._page = page

    drain(client)

    assert page.voice_converts == []


def test_no_other_conversation_is_opened_while_a_voice_note_waits_for_its_text(client, no_voice_delay):
    client._sink.positions["fan1"] = 0
    client._sink.positions["fan2"] = 10
    client._page = FakePage(
        roster=[row("fan1", is_active=True, index=0), row("fan2", index=1, last_seq=15)],
        panel=panel(msg_rows(1, "", kind="voice")),
    )
    opened = []
    client._open_conversation = lambda index, sec_uid: opened.append(sec_uid) or True
    _hours_open(client)

    client._scan_inbound()

    assert opened == [] and client._page.voice_converts == ["sid1"]


def test_a_message_whose_ids_cannot_be_read_is_skipped_and_warned_about_once(client, caplog):
    client._sink.positions["fan1"] = 60
    rows = [{"index": 0, "kind": "text", "is_me": False, "text": "hi", "server_id": "", "seq": "",
             "created_at_ms": None, "short_id": "short1"}]
    client._page = FakePage(panel={"header_text": "小明", "items": rows})

    with caplog.at_level(logging.WARNING):
        first, trusted = drain(client)
        drain(client)

    assert trusted is False and first == []
    assert len([r for r in caplog.records if "could not read message ids" in r.getMessage()]) == 1


def test_a_failed_bubble_does_not_hold_back_the_fans_messages_after_it(client, caplog):
    """A send the page marked 发送失败 leaves an own bubble with no ids, for as long as it stays on the panel. The
    fan's next messages are on the panel with theirs, and are handed out: 50 reads used to deliver nothing."""
    client._sink.positions["fan1"] = 60
    failed = {"index": 1, "raw_type": 7, "is_me": True, "text": "发不出去", "transcript": "", "server_id": "",
              "seq": "", "created_at_ms": None, "short_id": "short1", "marker": "failed"}
    client._page = FakePage(panel={"header_text": "小明",
                                   "items": msg_rows(60, "在吗") + [failed] + msg_rows(61, "人呢")
                                   + msg_rows(62, "还在吗")})

    with caplog.at_level(logging.WARNING):
        first, trusted = drain(client)
        drain(client)

    assert ([m.content for m in first], trusted) == (["人呢", "还在吗"], True)
    assert client._sink.position("fan1") == 62
    assert len([r for r in caplog.records if "marked 发送失败" in r.getMessage()]) == 1  # told once, not per read


# ---------------------------------------------------------------- scrolled up
def test_a_panel_scrolled_away_from_the_newest_message_is_not_remembered_as_read(client, caplog):
    """What is on screen is handed out, but the conversation is not recorded
    as read up to date: its newest messages are not on the page at all, and
    recording it would mean they are never looked at again."""
    client._sink.positions["fan1"] = 60
    client._page = FakePage(panel=dict(panel(msg_rows(61, "在吗")), scrolled_px=1400))
    roster = [row("fan1", last_seq="86")]

    with caplog.at_level(logging.WARNING):
        trusted = client._drain_open_panel("fan1", roster)
        client._drain_open_panel("fan1", roster)

    assert [m.content for m in drained(client)] == ["在吗"]
    assert trusted is False
    assert len([r for r in caplog.records if "scrolled up" in r.getMessage()]) == 1


def test_a_panel_left_scrolled_up_is_scrolled_back_after_the_grace_period(client):
    """A person glancing back through history gets the grace period; past it
    the client scrolls back itself, once per episode rather than every pass."""
    client._sink.positions["fan1"] = 60
    client._page = FakePage(panel=dict(panel(msg_rows(61)), scrolled_px=1400))
    roster = [row("fan1", last_seq="86")]

    client._drain_open_panel("fan1", roster)
    assert client._page.scrolled_back == 0

    client._behind_since["fan1"] = time.time() - _SCROLL_BACK_AFTER_SECONDS - 1
    client._drain_open_panel("fan1", roster)
    client._drain_open_panel("fan1", roster)

    assert client._page.scrolled_back == 1


def test_a_panel_at_its_newest_message_is_never_scrolled(client):
    client._sink.positions["fan1"] = 60
    client._page = FakePage(panel=dict(panel(msg_rows(86)), scrolled_px=0))
    client._behind_since["fan1"] = time.time() - 3600

    client._drain_open_panel("fan1", [row("fan1", last_seq="86")])

    assert client._page.scrolled_back == 0
    assert "fan1" not in client._behind_since


# --------------------------------------------------------------- inbound scan
def test_scan_drains_the_open_conversation(client):
    roster = [row("fan1", index=0, is_active=True, last_seq="60")]
    client._page = FakePage(roster=roster, panel=panel(msg_rows(60, "hi")))

    client._scan_inbound()

    assert client._sink.position("fan1") == 60


def _a_burst(client):
    """fan1 has written five messages past their position: a burst, which
    only opening the conversation can read."""
    client._sink.positions["fan1"] = 10
    _hours_open(client)
    return [row("fan1", index=0, last_seq=15)]


def test_a_conversation_whose_click_failed_is_not_clicked_again_right_away(client):
    roster = _a_burst(client)
    client._page = FakePage(roster=roster)
    clicks = []
    client._open_conversation = lambda index, sec_uid: clicks.append(sec_uid) or False

    client._scan_inbound()
    client._scan_inbound()

    assert clicks == ["fan1"]


def test_the_scan_never_clicks_a_conversation_open_on_a_page_that_is_not_ready(client):
    """The page can change between the tick's check and the click (the open
    conversation's drain can wait out a baseline re-read first)."""
    roster = _a_burst(client)
    client._page = FakePage(roster=roster, state={"challenge": True, "logged_out": False,
                                                  "chat_ready": True, "ready_state": "complete"})
    clicks = []
    client._open_conversation = lambda index, sec_uid: clicks.append(sec_uid) or True

    client._scan_inbound()

    assert clicks == []
    assert client._page_state == "challenge"


def test_a_failed_click_does_not_use_up_the_change(client):
    """Only a message handed out moves the position. Remembering where the
    conversation stood before the click meant a failed click consumed the
    change and the message was never looked at again."""
    roster = _a_burst(client)
    client._page = FakePage(roster=roster)
    client._open_conversation = lambda index, sec_uid: False

    client._scan_inbound()
    client._reopen_after.clear()  # the cooldown has passed

    assert client._pick_candidate(roster, skip_sec_uid=None) is not None


def test_every_scan_hands_the_sink_the_one_to_one_roster(client):
    """What a host builds its fan catalog from -- the same read the scan
    already makes, so nothing extra is asked of the page."""
    client._pick_candidate = lambda *a, **kw: None
    client._page = FakePage(roster=[
        row("fan1", nickname="小明", is_stranger=True),
        row("group1", nickname="群", is_group=True),
    ])

    client._scan_inbound()

    assert client._sink.rosters == [[{"sec_uid": "fan1", "nickname": "小明", "is_stranger": True,
                                      "last_message_at_ms": None, "last_seq": None}]]
    assert client._sink.calls == [("roster", ["fan1"])]


# ----------------------------------------------------- roster first (S15b)
def _hours_open(dy):
    """Inside the creator's active hours, whatever the clock says."""
    dy._active_hours = (0, 1439)
    dy._local_minutes = lambda: 600


def test_a_single_new_message_is_read_from_the_roster_without_opening_its_conversation(client):
    """Q4, the plan's measure: clicks per single inbound message 1 -> 0. The
    roster's newest message is the fan's position plus one, so nothing sits
    before it (measured: the number rises by exactly 1 per message)."""
    client._sink.positions["fan2"] = 60
    client._page = FakePage(roster=[row("fan1", index=0, is_active=True),
                                    row("fan2", index=1, last_seq=61, last_text="在吗", nickname="小红")])
    clicks = []
    client._open_conversation = lambda index, sec_uid: clicks.append(sec_uid) or True
    _hours_open(client)

    client._scan_inbound()

    assert clicks == []
    (msg,) = drained(client)
    assert (msg.id, msg.seq, msg.content) == ("fan2-61", 61, "在吗")
    assert client._sink.calls[-1] == ("messages", "fan2", ["fan2-61"], 61)
    assert client._sink.position("fan2") == 61


def test_the_conversation_waiting_longest_is_opened_first(client):
    """F29: the roster lists the newest first, so the first writer was read last."""
    client._sink.positions["fan1"] = 10
    client._sink.positions["fan2"] = 10
    roster = [row("fan1", index=0, last_seq=15, last_at_ms=2_000),
              row("fan2", index=1, last_seq=15, last_at_ms=1_000)]

    assert client._pick_candidate(roster, skip_sec_uid=None)["sec_uid"] == "fan2"


def test_a_conversation_read_successfully_is_not_held_off_from_its_next_open(client):
    """F07: the cooldown is a backoff after a failure. After a good read the
    position already says what was read, and a fan who writes again 10 s
    later was made to wait out the rest of a minute."""
    client._sink.positions["fan2"] = 10
    client._page = FakePage(roster=[row("fan1", index=0, is_active=True), row("fan2", index=1, last_seq=15)],
                            panel=panel(*[msg_rows(seq) for seq in range(10, 16)]), active_sec_uid="fan2")
    client._open_conversation = lambda index, sec_uid: True
    _hours_open(client)

    client._scan_inbound()

    assert client._sink.position("fan2") == 15
    assert "fan2" not in client._reopen_after


def test_one_read_of_a_gap_hands_nothing_out(client):
    """With #61..#69 off screen, handing out #70 at once and moving the
    position there would lose them for good if the panel is only still
    loading. A gap is waited out for two complete reads (test_gap_tolerance.py)
    and only then given up."""
    client._sink.positions["fan1"] = 60
    client._page = FakePage(panel=panel(msg_rows(70), msg_rows(71)))

    out, trusted = drain(client)

    assert (out, trusted) == ([], False)
    assert client._sink.position("fan1") == 60


def test_with_no_active_hours_no_conversation_is_ever_opened(client):
    """Q4: the window is the host's; unset, nothing is opened (fail closed)."""
    client._sink.positions["fan1"] = 10
    client._page = FakePage(roster=[row("fan1", index=0, last_seq=15)])
    client._open_conversation = lambda index, sec_uid: pytest.fail("no window, no click")

    client._scan_inbound()


def test_outside_the_active_hours_a_burst_waits_and_inside_them_it_is_opened():
    dy = Douyin(CDP_URL, sink=RecordingSink(), active_hours="09:00-23:00")
    dy._sink.positions["fan1"] = 10
    dy._page = FakePage(roster=[row("fan1", index=0, last_seq=15)])
    clicks = []
    dy._open_conversation = lambda index, sec_uid: clicks.append(sec_uid) or False

    dy._local_minutes = lambda: 4 * 60
    dy._scan_inbound()
    assert clicks == []
    dy._local_minutes = lambda: 10 * 60
    dy._scan_inbound()
    assert clicks == ["fan1"]


def test_outside_the_active_hours_the_roster_is_still_read():
    """Reading is not a click: a single message is indexed at any hour."""
    dy = Douyin(CDP_URL, sink=RecordingSink(), active_hours="09:00-23:00")
    dy._local_minutes = lambda: 4 * 60
    dy._sink.positions["fan1"] = 10
    dy._page = FakePage(roster=[row("fan1", index=0, last_seq=11, last_text="晚安")])

    dy._scan_inbound()

    assert [m.content for m in drained(dy)] == ["晚安"]


@pytest.mark.parametrize("hours", ["9-23", "09:00", "25:00-26:00"])
def test_active_hours_that_cannot_be_read_are_refused_at_construction(hours):
    with pytest.raises(ValueError):
        Douyin(CDP_URL, sink=RecordingSink(), active_hours=hours)


def test_a_number_missing_inside_what_is_on_screen_is_not_a_gap(client):
    """The list renders a contiguous stretch: #61 absent between #60 and
    #62 (a recalled message) hides nothing."""
    client._sink.positions["fan1"] = 60
    client._page = FakePage(panel=panel(msg_rows(59), msg_rows(60), msg_rows(62, "还在吗")))

    out, trusted = drain(client)

    assert ([m.seq for m in out], trusted) == ([62], True)


# --------------------------------------------------------- candidate picking
def test_pick_candidate_skips_group_chats(client):
    client._sink.positions["group1"] = 10
    roster = [row("group1", is_group=True, last_seq=15)]
    assert client._pick_candidate(roster, skip_sec_uid=None) is None


def test_pick_candidate_skips_the_conversation_already_open(client):
    roster = _a_burst(client)
    assert client._pick_candidate(roster, skip_sec_uid="fan1") is None


def test_the_accounts_own_message_typed_on_another_device_is_read_from_the_roster(client):
    """A reply the creator typed on their phone, the next message after the
    position: indexed with nothing opened, flagged as the account's own."""
    client._sink.positions["fan1"] = 60
    client._page = FakePage(roster=[row("fan1", index=0, last_seq=61, last_text="ok!", last_is_me=True)])

    client._scan_inbound()

    (msg,) = drained(client)
    assert (msg.content, msg.is_self, client._sink.position("fan1")) == ("ok!", True, 61)


def test_a_fan_never_stored_who_wrote_since_the_first_start_is_opened():
    dy = Douyin(CDP_URL, sink=RecordingSink(), first_start_ms=FIRST_START)
    roster = [row("fan1", index=0, last_seq=5, last_at_ms=FIRST_START + 1)]
    assert dy._pick_candidate(roster, skip_sec_uid=None) is not None


def test_a_fan_never_stored_whose_newest_message_is_history_starts_there_unopened(client):
    """First sight from the roster: the position is set, nothing is opened
    and nothing is handed out (no first start: everything is history)."""
    client._page = FakePage(roster=[row("fan1", index=0, last_seq=7)])
    client._open_conversation = lambda index, sec_uid: pytest.fail("history needs no click")
    _hours_open(client)

    client._scan_inbound()

    assert (drained(client), client._sink.position("fan1")) == ([], 7)


def test_pick_candidate_ignores_a_fan_whose_newest_message_is_at_its_position(client):
    client._sink.positions["fan1"] = 60
    roster = [row("fan1", last_seq="60")]

    assert client._pick_candidate(roster, skip_sec_uid=None) is None


def test_the_same_message_twice_is_still_seen_as_a_change(client):
    """The hole one cursor closes: identity by preview TEXT. A fan who sends
    "在" twice, or an operator who types the same reply again, left the
    preview identical, so the conversation was never opened again and the
    second message was not late -- it was never read at all. The roster's
    number for the newest message moves on every one."""
    client._sink.positions["fan1"] = 60
    roster = [row("fan1", last_text="在", last_seq="61")]

    assert client._changed("fan1", roster[0]) is True


def test_a_row_whose_newest_message_cannot_be_read_is_not_clicked(client):
    """A click is not made on a guess, for a fan stored or not."""
    client._sink.positions["fan1"] = 60
    _hours_open(client)

    assert client._pick_candidate([row("fan1", last_seq="")], skip_sec_uid=None) is None
    assert client._pick_candidate([row("fan2", last_seq="")], skip_sec_uid=None) is None


def test_a_drained_conversation_is_not_reopened(client):
    client._sink.positions["fan1"] = 60
    client._page = FakePage(panel=panel(msg_rows(61, "在")))
    roster = [row("fan1", index=0, is_active=True, last_seq="61")]

    client._drain_open_panel("fan1", roster)

    assert client._pick_candidate(roster, skip_sec_uid=None) is None


# -------------------------------------------------------- between-tick reads
def test_the_open_conversation_is_drained_as_soon_as_it_moves(client):
    """Reads are free -- they run inside the browser and the server cannot see
    them -- so the conversation on screen does not have to wait for the next
    tick. Measured 2026-09-18: 12s from a message appearing on the page to it
    reaching the console, most of it waiting for the tick."""
    client._sink.positions["fan1"] = 60
    client._page = FakePage(
        roster=[row("fan1", index=0, is_active=True, last_seq="61")],
        panel=panel(msg_rows(61, "在吗")),
    )

    assert client.catch_up_inbound() is True
    assert [m.content for m in drained(client)] == ["在吗"]


def test_a_between_tick_read_never_opens_a_conversation(client):
    """The whole point of splitting the cadences: clicking is what has to stay
    on the jittered tick, so this path must never click."""
    client._sink.positions["fan1"] = 60
    client._sink.positions["fan2"] = 5
    _hours_open(client)
    client._page = FakePage(
        roster=[
            row("fan1", index=0, is_active=True, last_seq="61"),
            row("fan2", index=1, is_active=False, last_seq="9"),
        ],
        panel=panel(msg_rows(61, "在吗")),
    )
    client._open_conversation = lambda index, sec_uid: pytest.fail("must not click between ticks")

    client.catch_up_inbound()


def test_a_quiet_conversation_costs_only_the_roster_read(client):
    client._sink.positions["fan1"] = 61
    client._page = FakePage(
        roster=[row("fan1", index=0, is_active=True, last_seq="61")],
        panel=panel(msg_rows(61, "在吗")),
    )

    assert client.catch_up_inbound() is False
    # The panel is never serialized when the roster says nothing moved.
    assert not any("header_text" in js for js in client._page.evaluated)


def test_a_between_tick_read_delivers_a_single_new_message_from_an_unopened_conversation(client):
    """D4U-11b: a single next message in an unopened conversation is indexed on
    the fast read without waiting for the next 2-5 s scan tick, without opening
    the conversation, without reading the quiet open panel, and exactly once."""
    client._sink.positions["fan1"] = 60
    client._sink.positions["fan2"] = 10
    _hours_open(client)
    client._page = FakePage(
        roster=[
            row("fan1", index=0, is_active=True, last_seq="60"),
            row("fan2", index=1, is_active=False, last_seq="11", last_text="在吗"),
        ],
        panel=panel(msg_rows(60, "旧消息")),
    )
    client._open_conversation = lambda index, sec_uid: pytest.fail("must not click between ticks")

    assert client.catch_up_inbound() is True
    (msg,) = drained(client)
    assert (msg.id, msg.seq, msg.content) == ("fan2-11", 11, "在吗")
    assert client._sink.position("fan2") == 11
    assert not any("header_text" in js for js in client._page.evaluated)

    # A second fast read sees no change and delivers nothing.
    assert client.catch_up_inbound() is False
    assert drained(client) == []


def test_a_between_tick_read_reports_roster_only_when_it_changes(client):
    """Fast reads run several times a second, so idle reads skip on_roster
    to avoid flushing SQLite; _scan_inbound still reports on_roster every tick."""
    client._sink.positions["fan1"] = 60
    client._sink.positions["fan2"] = 10
    client._page = FakePage(
        roster=[
            row("fan1", index=0, is_active=True, last_seq="60"),
            row("fan2", index=1, is_active=False, last_seq="10", last_text="旧的"),
        ],
        panel=panel(msg_rows(60, "旧消息")),
    )

    client._scan_inbound()
    assert len(client._sink.rosters) == 1

    # Unchanged roster: fast reads skip on_roster.
    assert client.catch_up_inbound() is False
    assert client.catch_up_inbound() is False
    assert len(client._sink.rosters) == 1

    # New message changes last_seq: fast read reports roster once and delivers.
    client._page.roster[1] = row("fan2", index=1, is_active=False, last_seq="11", last_text="新的")
    assert client.catch_up_inbound() is True
    assert len(client._sink.rosters) == 2
    assert [m.content for m in drained(client)] == ["新的"]

    # Next idle fast read skips on_roster again; a full tick still reports it.
    assert client.catch_up_inbound() is False
    assert len(client._sink.rosters) == 2
    client._scan_inbound()
    assert len(client._sink.rosters) == 3


def test_a_between_tick_read_never_clicks_transcribe_or_opens_burst_or_voice(client, no_voice_delay):
    """Strict read-only boundary: bursts and voice notes in unopened chats stay
    unopened until _tick(), and an untranscribed fan voice note in the open chat
    is held without clicking 转文字 until _tick(); once transcribed, fast read
    delivers it immediately."""
    client._sink.positions["fan1"] = 60
    client._sink.positions["fan2"] = 10
    client._sink.positions["fan3"] = 20
    _hours_open(client)
    client._page = FakePage(
        roster=[
            row("fan1", index=0, is_active=True, last_seq="61"),
            row("fan2", index=1, is_active=False, last_seq="15", last_text="连发"),
            row("fan3", index=2, is_active=False, last_seq="21", last_kind="voice", last_text=""),
        ],
        panel=panel(msg_rows(61, "", kind="voice", server_id="v61")),
    )
    client._open_conversation = lambda index, sec_uid: pytest.fail("must not click between ticks")

    assert client.catch_up_inbound() is False
    assert client._page.voice_converts == []
    assert drained(client) == []
    assert (client._sink.position("fan1"), client._sink.position("fan2"), client._sink.position("fan3")) == (60, 10, 20)

    # Once the transcript appears on the open panel, fast read delivers it with no click.
    client._page.panel = panel(msg_rows(61, "你好语音", kind="voice", server_id="v61"))
    assert client.catch_up_inbound() is True
    assert client._page.voice_converts == []
    assert [(m.type, m.content) for m in drained(client)] == [("voice", "你好语音")]


def test_a_between_tick_read_baselines_history_and_offers_self_only_flips(client):
    """Unopened history baselines (STEP_BASELINE) and self_only flips
    (_offer_flips) are also handled on fast reads without opening anything."""
    client._sink.positions["fan3"] = 70
    client._own_flags["fan3-70"] = False
    _hours_open(client)
    flipped = row("fan3", index=1, is_active=False, last_seq=70, last_is_me=True, last_text="好的")
    flipped["last"]["self_only"] = True
    client._page = FakePage(roster=[
        row("fan2", index=0, is_active=False, last_seq=7),
        flipped,
    ])
    client._open_conversation = lambda index, sec_uid: pytest.fail("must not click between ticks")

    assert client.catch_up_inbound() is True
    assert client._sink.position("fan2") == 7
    (msg,) = drained(client)
    assert (msg.id, msg.self_only, client._sink.position("fan3")) == ("fan3-70", True, 70)

    # Neither baseline nor flip repeats on the next read.
    assert client.catch_up_inbound() is False
    assert drained(client) == []


def test_a_between_tick_read_stops_when_the_sink_refuses_the_roster(client):
    """Fail closed: if on_roster raises, nothing is delivered and the roster is
    retried on the next read once the sink recovers."""
    client._sink.positions["fan2"] = 10
    client._sink.fail = "roster"
    client._page = FakePage(roster=[row("fan2", index=0, is_active=False, last_seq=11, last_text="在吗")])

    assert client.catch_up_inbound() is False
    assert drained(client) == []
    assert client._sink.position("fan2") == 10

    client._sink.fail = False
    assert client.catch_up_inbound() is True
    assert [m.content for m in drained(client)] == ["在吗"]


def test_idle_fast_reads_unopened_message_without_running_a_tick(client):
    """_idle() invokes catch_up_inbound() on the _FAST_READ_MS (~200 ms)
    cadence so an unopened single message is indexed well within 1 s without
    waiting for _scan_inbound()."""
    client._page_state = "ready"
    client._running = True
    client._sink.positions["fan2"] = 10
    client._page = FakePage(roster=[row("fan2", index=0, is_active=False, last_seq=11, last_text="马上到")])
    client._scan_inbound = lambda: pytest.fail("must not run full tick during idle")

    client._idle(350)

    assert [m.content for m in drained(client)] == ["马上到"]
    assert client._sink.position("fan2") == 11


# ----------------------------------------------------------- seen_at_ms (11a)
def test_seen_at_ms_records_first_sight_on_panel_and_roster_once(monkeypatch):
    from douyin4u import inbound

    now = [1000]
    dy = Douyin(CDP_URL, sink=RecordingSink({"fan1": 60, "fan2": 9}), clock=lambda: now[0])
    dy._page = FakePage(
        roster=[
            row("fan1", index=0, is_active=True, last_seq="61"),
            row("fan2", index=1, is_active=False, last_seq="10", last_text="在吗"),
        ],
        panel=panel(msg_rows(61, "你好", server_id="fan1-61")),
    )

    dy._scan_inbound()
    got = drained(dy)
    assert [(m.id, m.seen_at_ms) for m in got] == [("fan1-61", 1000), ("fan2-10", 1000)]

    # A voice note held for transcript keeps the timestamp of the first read that showed it.
    monkeypatch.setattr(inbound, "sample_voice_delay_ms", lambda: 0)
    now[0] = 2000
    dy._page.panel = panel(msg_rows(61, "你好", server_id="fan1-61"), msg_rows(62, "", kind="voice", server_id="v62"))
    drain(dy)  # first sight of v62 -> right-clicked and held
    assert drained(dy) == []

    now[0] = 5000
    dy._page.panel = panel(msg_rows(61, "你好", server_id="fan1-61"),
                           msg_rows(62, "语音转文字", kind="voice", server_id="v62"))
    out, _ = drain(dy)
    assert [(m.id, m.seen_at_ms) for m in out] == [("v62", 2000)]


def test_seen_at_ms_keeps_roster_first_sight_when_burst_is_opened_later():
    now = [3000]
    dy = Douyin(CDP_URL, sink=RecordingSink({"fan2": 9}), clock=lambda: now[0])
    # Burst of 2 messages on a non-open conversation: roster shows #11 at t=3000 (not opened outside active hours).
    dy._page = FakePage(
        roster=[row("fan2", index=0, is_active=False, last_seq="11", last_text="第二句")],
        panel=panel(msg_rows(10, "第一句", server_id="fan2-10"), msg_rows(11, "第二句", server_id="fan2-11")),
        active_sec_uid="fan2",
    )
    dy._scan_inbound()
    assert drained(dy) == []

    # Opened later at t=7000: #11 keeps its earlier roster seen_at (3000), while #10 was first seen on panel (7000).
    now[0] = 7000
    out, _ = drain(dy, sec_uid="fan2")
    assert [(m.id, m.seen_at_ms) for m in out] == [("fan2-10", 7000), ("fan2-11", 3000)]


def test_seen_at_ms_keeps_first_read_across_gap_wait():
    now = [4000]
    dy = Douyin(CDP_URL, sink=RecordingSink({"fan1": 1}), clock=lambda: now[0])
    dy._page = FakePage(panel=panel(msg_rows(10, "断层后", server_id="gap-10")))

    assert drain(dy) == ([], False)  # gap wait 1
    now[0] = 6000
    assert drain(dy) == ([], False)  # gap wait 2
    now[0] = 9000
    out, trusted = drain(dy)         # delivered on 3rd read
    assert trusted is True
    assert [(m.id, m.gap_before, m.seen_at_ms) for m in out] == [("gap-10", 8, 4000)]


# ---------------------------------------------- dedicated roster read (11c)
def test_read_roster_now_always_reports_roster_and_syncs_read_only(client):
    """D4U-11c: read_roster_now() always calls on_roster even when unchanged
    (so the host's freshness gate advances), syncs the open panel and single
    unopened messages, and never clicks open another conversation."""
    client._sink.positions["fan1"] = 60
    client._sink.positions["fan2"] = 10
    _hours_open(client)
    client._page = FakePage(
        roster=[
            row("fan1", index=0, is_active=True, last_seq="60"),
            row("fan2", index=1, is_active=False, last_seq="10", last_text="旧的"),
        ],
        panel=panel(msg_rows(60, "旧消息")),
    )
    client._open_conversation = lambda index, sec_uid: pytest.fail("must not click on dedicated roster read")

    assert client.read_roster_now() is True
    assert client.read_roster_now() is True
    assert len(client._sink.rosters) == 2  # always reported, even when unchanged

    # A single new message on an unopened fan (e.g. creator's phone reply) is delivered read-only.
    client._page.roster[1] = row("fan2", index=1, is_active=False, last_seq="11", last_is_me=True, last_text="手机回的")
    assert client.read_roster_now() is True
    assert len(client._sink.rosters) == 3
    (msg,) = drained(client)
    assert (msg.id, msg.is_self, msg.content) == ("fan2-11", True, "手机回的")


def test_refresh_roster_is_serviced_during_idle_and_unblocks_on_not_ready_or_stop(client):
    """Douyin.refresh_roster() runs on the page thread during _idle() within
    _COMMAND_POLL_MS without waiting for a scan tick, returns False when the
    page is not ready, and unblocks immediately if the loop stops."""
    import threading

    client._page_state = "ready"
    client._running = True
    client._sink.positions["fan1"] = 60
    client._page = FakePage(
        roster=[row("fan1", index=0, is_active=True, last_seq="60")],
        panel=panel(msg_rows(60, "在吗")),
    )
    client._scan_inbound = lambda: pytest.fail("must not run full scan tick")

    results = []
    worker = threading.Thread(target=lambda: results.append(client.refresh_roster(timeout_s=2.0)), daemon=True)
    worker.start()
    deadline = time.monotonic() + 2.0
    while not client._has_roster_waiters() and time.monotonic() < deadline:
        time.sleep(0.005)
    assert client._has_roster_waiters()

    started = time.monotonic()
    client._idle(60)
    worker.join(2.0)
    assert results == [True]
    assert len(client._sink.rosters) == 1
    assert time.monotonic() - started < 0.5

    # When the page turns challenge, _service_roster_reads reports False and exits _idle.
    client._page = FakePage(state={"challenge": True, "logged_out": False, "chat_ready": False,
                                   "ready_state": "complete"})
    results.clear()
    worker = threading.Thread(target=lambda: results.append(client.refresh_roster(timeout_s=2.0)), daemon=True)
    worker.start()
    deadline = time.monotonic() + 2.0
    while not client._has_roster_waiters() and time.monotonic() < deadline:
        time.sleep(0.005)
    client._idle(60)
    worker.join(2.0)
    assert results == [False]
    assert client._page_state == "challenge"

    # Stopping the loop unblocks any waiting caller immediately with False.
    client._page_state = "ready"
    results.clear()
    worker = threading.Thread(target=lambda: results.append(client.refresh_roster(timeout_s=5.0)), daemon=True)
    worker.start()
    deadline = time.monotonic() + 2.0
    while not client._has_roster_waiters() and time.monotonic() < deadline:
        time.sleep(0.005)
    t0 = time.monotonic()
    client._fail_pending_roster_reads()
    worker.join(2.0)
    assert results == [False] and time.monotonic() - t0 < 0.5

    # Leaving ready via _note_page_state also unblocks any waiting caller immediately.
    client._page_state = "ready"
    results.clear()
    worker = threading.Thread(target=lambda: results.append(client.refresh_roster(timeout_s=5.0)), daemon=True)
    worker.start()
    deadline = time.monotonic() + 2.0
    while not client._has_roster_waiters() and time.monotonic() < deadline:
        time.sleep(0.005)
    t0 = time.monotonic()
    client._note_page_state("logged_out")
    worker.join(2.0)
    assert results == [False] and time.monotonic() - t0 < 0.5
