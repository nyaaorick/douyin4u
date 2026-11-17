# encoding:utf-8

"""What the client hands out, and when -- the inbound half of Douyin.

Every test here pins an incident from CowAgent's Douyin channel, which owned
this logic before it moved into douyin4u; the dates say which. What used to be
asserted as "produced to the agent" is now "handed out by get_msg", because
who gets answered is the host's decision, not the client's.
"""

import json
import logging
import time

import pytest

import douyin4u.marks as marks_module
from douyin4u import Douyin
from douyin4u.inbound import _SCROLL_BACK_AFTER_SECONDS
from douyin4u.marks import InboundMarks
from fakes import CDP_URL, FakePage, drain, drained, msg_rows, now_ms, panel, row, tracked


# ------------------------------------------------------------ first sight
def test_first_sight_of_a_fan_starts_after_the_newest_message_and_hands_out_nothing(client):
    """No backlog replay for a fan never seen before."""
    client._page = FakePage(panel=panel(msg_rows(59, "history 1"), msg_rows(60, "history 2")))

    out, trusted = drain(client)

    assert trusted is True
    assert out == []
    assert client._marks.seq("fan1") == 60


FIRST_START = 1_789_000_000_000


def _first_start_client(**page):
    dy = Douyin(CDP_URL, first_start_ms=FIRST_START)
    dy.enable_receiving_msg()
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
    assert dy._marks.seq("fan1") == 62


def test_with_no_first_start_yet_the_first_ready_read_starts_the_clock():
    """G-01, owner 2026-11-16 ("First logged-in read"): the first-sight clock
    is the first time the page reads ready, not the first process start.
    Before it nothing is new; what a fan first seen after it sent since then
    is delivered, and the listeners hear that read at the clock's time."""
    dy = Douyin(CDP_URL, clock=lambda: FIRST_START)
    dy.enable_receiving_msg()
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
    assert (dy._marks.seq("fan1"), dy._marks.seq("fan2")) == (59, 1)


def test_a_message_with_no_time_is_history_on_first_sight():
    dy = _first_start_client(panel=panel(msg_rows(59, created_at_ms=FIRST_START - 1),
                                         msg_rows(60, "没有时间")))
    dy._page.panel["items"][1]["created_at_ms"] = None

    out, trusted = drain(dy)

    assert (out, trusted) == ([], True)
    assert dy._marks.seq("fan1") == 60


def test_first_sight_waits_while_the_list_is_still_filling_in(client):
    """Two reads must agree on the newest message before it becomes the
    starting point; otherwise the rest of a list still rendering would be
    replayed as new on the next read."""
    client._page = FakePage(panels=[panel(msg_rows(59)), panel(msg_rows(59), msg_rows(60))])

    out, trusted = drain(client)

    assert trusted is False
    assert out == []
    assert client._marks.seq("fan1") is None


def test_first_sight_never_starts_from_an_empty_list(client):
    """No roster row exists without a message, so an empty list is a
    conversation still loading."""
    client._page = FakePage(panel=panel())

    _, trusted = drain(client)

    assert trusted is False
    assert client._marks.seq("fan1") is None


def test_a_fan_first_seen_through_a_scrolled_up_panel_is_not_baselined_there(client):
    """A baseline at the newest message on screen would later replay every
    message between it and the real newest one as new."""
    client._page = FakePage(panel=dict(panel(msg_rows(63)), scrolled_px=1400))

    assert client._drain_open_panel("fan1", [row("fan1", last_seq="86")]) is False
    assert client._marks.seq("fan1") is None


# ------------------------------------------------------------- past the mark
def test_a_message_past_the_mark_is_handed_out_exactly_once(client):
    client._marks.advance("fan1", tracked(60))
    client._page = FakePage(panel=panel(msg_rows(59), msg_rows(60), msg_rows(61, "新消息")))

    first, _ = drain(client)
    second, _ = drain(client)

    assert [m.content for m in first] == ["新消息"]
    assert second == []
    assert client._marks.seq("fan1") == 61


def test_a_handed_out_message_carries_its_ids_its_fan_and_its_time(client):
    client._marks.advance("fan1", tracked(60))
    client._page = FakePage(panel=panel(msg_rows(61, "在吗", created_at_ms=1789653186726)))

    (msg,), _ = drain(client)

    assert (msg.id, msg.seq, msg.type, msg.content) == ("sid61", 61, "text", "在吗")
    assert (msg.peer, msg.is_self, msg.created_at_ms) == ("fan1", False, 1789653186726)


def test_a_position_that_cannot_be_saved_stays_and_its_message_is_handed_out_once(client, tmp_path, monkeypatch):
    """F05: a failed save was logged and ignored, so the position ran ahead of
    anything durable and a restart replayed the message. Now the position
    stays until it is saved; meanwhile the message is offered again, and
    still reaches get_msg once."""
    path = str(tmp_path / "inbound_marks.json")
    client._marks.path = path
    client._marks.advance("fan1", tracked(60))
    client._page = FakePage(panel=panel(msg_rows(60), msg_rows(61, "新消息")))

    def disk_full(*args, **kwargs):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(marks_module.os, "replace", disk_full)
    first, _ = drain(client)
    again, _ = drain(client)

    assert client._marks.seq("fan1") == 60 and InboundMarks(path).seq("fan1") == 60
    monkeypatch.undo()
    saved, _ = drain(client)

    assert client._marks.seq("fan1") == 61 and InboundMarks(path).seq("fan1") == 61
    assert [m.content for m in first + again + saved] == ["新消息"]


def test_the_2026_09_17_empty_read_replay_cannot_happen(client):
    """06:52:42 live: a read caught the list empty while it reloaded, the old
    position cursor dropped to 0, and the next read replayed seq 59-78 -- the
    whole window -- answering old messages again on the real account and
    filing old replies as typed by hand."""
    client._marks.advance("fan1", tracked(78))
    window = panel(*[msg_rows(seq, f"old {seq}", is_me=seq % 2 == 0) for seq in range(59, 79)])
    client._page = FakePage(panels=[panel(), window])

    loading, _ = drain(client)
    loaded, _ = drain(client)

    assert loading == [] and loaded == []
    assert client._marks.seq("fan1") == 78


def test_rows_still_belonging_to_the_previous_conversation_are_ignored(client):
    """Right after a switch the roster highlight can already say fan1 while
    the list still shows someone else's messages."""
    client._marks.advance("fan1", tracked(10))
    client._page = FakePage(panel=panel(msg_rows(11, "别人的消息", short_id="someone_else")))

    out, trusted = drain(client)

    assert trusted is False
    assert out == []
    assert client._marks.seq("fan1") == 10


def test_a_read_stopped_at_an_unacknowledged_bubble_is_not_up_to_date(client):
    """F06: rows [#59, the account's own bubble still sending, #61]. The read
    stops before the bubble, which has no ids yet, so #61 is not read; the
    drain must not report the conversation as read up to date, or a caller
    would take #61 as seen."""
    client._marks.advance("fan1", tracked(58))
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
    client._marks.advance("fan1", tracked(78))
    client._page = FakePage(panel=panel(*[msg_rows(seq) for seq in range(20, 79)]))

    out, _ = drain(client)

    assert out == []


def test_two_identical_messages_in_a_row_are_both_handed_out(client):
    client._marks.advance("fan1", tracked(60))
    client._page = FakePage(panel=panel(msg_rows(61, "dd"), msg_rows(62, "dd")))

    out, _ = drain(client)

    assert [m.content for m in out] == ["dd", "dd"]


def test_rows_are_dropped_when_the_panel_switched_conversation_mid_read(client):
    """The operator shares this browser and can click away at any moment.
    Rows read after such a switch belong to a different fan and must never be
    filed under the expected fan's id."""
    client._marks.advance("fan1", tracked(10))
    client._page = FakePage(active_sec_uid="fan2", panel=panel(msg_rows(11, "另一个人的消息")))

    out, trusted = drain(client)

    assert trusted is False
    assert out == []
    assert client._marks.seq("fan1") == 10


def test_a_failed_panel_read_leaves_the_mark_alone(client):
    client._marks.advance("fan1", tracked(5))
    client._page = FakePage(panel_raises=True)

    out, trusted = drain(client)

    assert trusted is False
    assert out == []
    assert client._marks.seq("fan1") == 5


def test_the_accounts_own_messages_are_handed_out_flagged_as_self(client):
    """Only the host knows which of them it sent and which a person typed on
    the real page -- so the client hands both out and says which side wrote it."""
    client._marks.advance("fan1", tracked(0))
    client._page = FakePage(panel=panel(msg_rows(1, "我来接一下", is_me=True)))

    (msg,), _ = drain(client)

    assert msg.is_self is True
    assert msg.peer == "fan1"


def test_an_own_message_douyin_kept_to_this_account_says_so(client):
    """2026-09-21: every message sent from the creator-center chat was stored
    as visible to its sender only, and nothing on this side said otherwise."""
    client._marks.advance("fan1", tracked(0))
    rows = [dict(r, self_only=True, callback_code="8101") for r in msg_rows(1, "在的", is_me=True)]
    client._page = FakePage(panel=panel(rows))

    (msg,), _ = drain(client)

    assert (msg.self_only, msg.callback_code) == (True, "8101")


def test_a_non_text_message_is_handed_out_with_its_type(client):
    """Classified in the browser; what to do with a picture is the host's call."""
    client._marks.advance("fan1", tracked(0))
    client._page = FakePage(panel=panel(msg_rows(1, "", kind="image")))

    (msg,), _ = drain(client)

    assert msg.type == "image"


def test_an_image_is_handed_out_with_its_pictures_key_and_urls(client):
    """What douyin_fetch_media needs to fetch and decrypt it later; an image
    has no text."""
    content = json.dumps({"resource_url": {
        "skey": "ab" * 32, "data_size": 99, "origin_url_list": ["https://o/1", "https://o/2"],
        "large_url_list": ["https://l/1"], "thumb_url_list": ["https://t/1"]}})
    client._marks.advance("fan1", tracked(0))
    client._page = FakePage(panel=panel(msg_rows(1, "", kind="image", content=content)))

    (msg,), _ = drain(client)

    assert (msg.type, msg.content, msg.raw_type) == ("image", None, 27)
    assert (msg.image.skey, msg.image.data_size) == ("ab" * 32, 99)
    assert dict(msg.image.urls) == {"original": "https://o/1", "large": "https://l/1", "thumbnail": "https://t/1"}


# ---------------------------------------------------------------- voice notes
def test_a_voice_note_with_its_transcript_is_handed_out_as_voice_with_the_text(client):
    client._marks.advance("fan1", tracked(0))
    client._page = FakePage(panel=panel(msg_rows(1, "语音语音语音。", kind="voice")))

    (msg,), trusted = drain(client)

    assert (msg.type, msg.content) == ("voice", "语音语音语音。")
    assert trusted is True and client._page.voice_converts == []


def test_a_voice_note_without_text_is_held_and_its_transcript_asked_for_once(client):
    """Nothing behind it goes out first, the mark stays before it, and a
    second read inside the wait does not click 转文字 again."""
    client._marks.advance("fan1", tracked(0))
    client._page = FakePage(panel=panel(msg_rows(1, "在吗"), msg_rows(2, "", kind="voice"), msg_rows(3, "听到没")))

    first, trusted = drain(client)
    second, _ = drain(client)

    assert [m.content for m in first] == ["在吗"] and second == []
    assert trusted is False
    assert client._page.voice_converts == ["sid2"]
    assert client._marks.seq("fan1") == 1


def test_a_held_voice_note_goes_out_with_its_text_once_the_transcript_appears(client):
    client._marks.advance("fan1", tracked(0))
    client._page = FakePage(panels=[
        panel(msg_rows(1, "", kind="voice"), msg_rows(2, "听到没")),
        panel(msg_rows(1, "为什么抖音可以发语音消息？", kind="voice"), msg_rows(2, "听到没")),
    ])

    held, _ = drain(client)
    out, trusted = drain(client)

    assert held == [] and trusted is True
    assert [(m.type, m.content) for m in out] == [("voice", "为什么抖音可以发语音消息？"), ("text", "听到没")]
    assert client._voice_waits == {}


def test_a_voice_note_still_without_text_after_the_wait_goes_out_with_no_text(client, caplog):
    """No transcript is not an empty one: the contract's text is null."""
    client._marks.advance("fan1", tracked(0))
    client._page = FakePage(panel=panel(msg_rows(1, "", kind="voice")))
    drain(client)
    sec_uid, _since = client._voice_waits["sid1"]
    client._voice_waits["sid1"] = (sec_uid, time.time() - 60)

    with caplog.at_level(logging.WARNING):
        (msg,), _ = drain(client)

    assert (msg.type, msg.content) == ("voice", None)
    assert any("no transcript" in r.getMessage() for r in caplog.records)


def test_a_held_voice_note_that_was_recalled_is_forgotten(client):
    """Addendum bug 3: an entry left only when its note came back, so a note
    recalled while held stayed in _voice_waits for the client's life."""
    client._marks.advance("fan1", tracked(1))
    client._page = FakePage(panels=[
        panel(msg_rows(1), msg_rows(2, "", kind="voice")),
        panel(msg_rows(1), msg_rows(3, "算了不说了")),
    ])
    drain(client)
    assert list(client._voice_waits) == ["sid2"]

    out, trusted = drain(client)

    assert ([m.content for m in out], trusted) == (["算了不说了"], True)
    assert client._voice_waits == {}


def test_the_accounts_own_voice_note_is_transcribed_too(client):
    """So the console mirrors what was said, not a bare "voice note"."""
    client._marks.advance("fan1", tracked(0))
    client._page = FakePage(panels=[
        panel(msg_rows(1, "", kind="voice", is_me=True)),
        panel(msg_rows(1, "语音2。", kind="voice", is_me=True)),
    ])

    held, _ = drain(client)
    (msg,), _ = drain(client)

    assert held == [] and client._page.voice_converts == ["sid1"]
    assert (msg.is_self, msg.content) == (True, "语音2。")


F33 = "S27/F33: 转文字 is scripted events at once, on every note including the account's own, with one guard"


def _clocked(monkeypatch, delay_ms):
    """The inbound side's clock, moved by hand, and the human delay before a voice note's right click."""
    from types import SimpleNamespace

    import douyin4u.inbound as inbound

    now = [1000.0]
    monkeypatch.setattr(inbound, "time", SimpleNamespace(time=lambda: now[0], localtime=time.localtime))
    monkeypatch.setattr(inbound, "sample_voice_delay_ms", lambda rng=None: delay_ms, raising=False)
    return now


@pytest.mark.xfail(strict=True, reason=F33)
def test_a_fans_voice_note_is_right_clicked_only_after_a_sampled_human_delay(client, monkeypatch):
    """A person sees the note arrive, then reaches for it: never within the read that first showed it."""
    now = _clocked(monkeypatch, 1500)
    client._marks.advance("fan1", tracked(0))
    client._page = FakePage(panel=panel(msg_rows(1, "", kind="voice")))

    held, _ = drain(client)
    assert (held, client._page.voice_converts) == ([], [])
    now[0] += 1.4
    drain(client)
    assert client._page.voice_converts == []

    now[0] += 0.2
    drain(client)
    assert client._page.voice_converts == ["sid1"]


@pytest.mark.xfail(strict=True, reason=F33)
def test_the_accounts_own_voice_note_is_never_clicked_and_goes_out_at_once_without_text(client):
    """Transcribing one's own note is no person's habit, and it costs a recognition request the server sees."""
    client._marks.advance("fan1", tracked(0))
    client._page = FakePage(panel=panel(msg_rows(1, "", kind="voice", is_me=True), msg_rows(2, "在吗")))

    out, trusted = drain(client)

    assert [(m.type, m.content, m.is_self) for m in out] == [("voice", None, True), ("text", "在吗", False)]
    assert trusted is True and client._page.voice_converts == []


@pytest.mark.xfail(strict=True, reason=F33)
@pytest.mark.parametrize("change", [
    lambda page: page.state.update(challenge=True),
    lambda page: setattr(page, "active_sec_uid", "fan2"),
], ids=["a challenge", "another conversation"])
def test_the_menu_item_is_not_clicked_when_the_page_changed_after_the_right_click(client, monkeypatch, change):
    """The guard is asked before each of the two clicks: a challenge, or the operator opening another fan, between
    them leaves 转文字 unclicked and the page alone."""
    _clocked(monkeypatch, 0)
    client._marks.advance("fan1", tracked(0))
    page = FakePage(panel=panel(msg_rows(1, "", kind="voice")))
    page.on_menu = lambda: change(page)
    client._page = page

    drain(client)

    assert page.voice_converts == []


def test_no_other_conversation_is_opened_while_a_voice_note_waits_for_its_text(client):
    client._marks.advance("fan1", tracked(0))
    client._marks.advance("fan2", tracked(10))
    client._page = FakePage(
        roster=[row("fan1", is_active=True, index=0), row("fan2", index=1, last_seq=15)],
        panel=panel(msg_rows(1, "", kind="voice")),
    )
    opened = []
    client._open_conversation = lambda index, sec_uid: opened.append(sec_uid) or True
    _hours_open(client)

    client._scan_inbound()

    assert opened == [] and client._page.voice_converts == ["sid1"]


def test_the_roster_row_names_the_fan_on_every_message(client):
    client._marks.advance("fan1", tracked(60))
    client._page = FakePage(panel=panel(msg_rows(61, "hi")))

    client._drain_open_panel("fan1", [row("fan1", nickname="小明", is_stranger=True)])
    (msg,) = drained(client)

    assert (msg.peer_nickname, msg.is_stranger) == ("小明", True)


def test_a_message_whose_ids_cannot_be_read_is_skipped_and_warned_about_once(client, caplog):
    client._marks.advance("fan1", tracked(60))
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
    client._marks.advance("fan1", tracked(60))
    failed = {"index": 1, "raw_type": 7, "is_me": True, "text": "发不出去", "transcript": "", "server_id": "",
              "seq": "", "created_at_ms": None, "short_id": "short1", "marker": "failed"}
    client._page = FakePage(panel={"header_text": "小明",
                                   "items": msg_rows(60, "在吗") + [failed] + msg_rows(61, "人呢")
                                   + msg_rows(62, "还在吗")})

    with caplog.at_level(logging.WARNING):
        first, trusted = drain(client)
        drain(client)

    assert ([m.content for m in first], trusted) == (["人呢", "还在吗"], True)
    assert client._marks.seq("fan1") == 62
    assert len([r for r in caplog.records if "marked 发送失败" in r.getMessage()]) == 1  # told once, not per read


# ---------------------------------------------------------------- scrolled up
def test_a_panel_scrolled_away_from_the_newest_message_is_not_remembered_as_read(client, caplog):
    """What is on screen is handed out, but the conversation is not recorded
    as read up to date: its newest messages are not on the page at all, and
    recording it would mean they are never looked at again."""
    client._marks.advance("fan1", tracked(60))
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
    client._marks.advance("fan1", tracked(60))
    client._page = FakePage(panel=dict(panel(msg_rows(61)), scrolled_px=1400))
    roster = [row("fan1", last_seq="86")]

    client._drain_open_panel("fan1", roster)
    assert client._page.scrolled_back == 0

    client._behind_since["fan1"] = time.time() - _SCROLL_BACK_AFTER_SECONDS - 1
    client._drain_open_panel("fan1", roster)
    client._drain_open_panel("fan1", roster)

    assert client._page.scrolled_back == 1


def test_a_panel_at_its_newest_message_is_never_scrolled(client):
    client._marks.advance("fan1", tracked(60))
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

    assert client._marks.seq("fan1") == 60


def _a_burst(client):
    """fan1 has written five messages past their position: a burst, which
    only opening the conversation can read."""
    client._marks.advance("fan1", tracked(10))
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


def test_every_scan_publishes_the_one_to_one_roster_as_contacts(client):
    """What a host builds its fan catalog from -- the same read the scan
    already makes, so nothing extra is asked of the page."""
    client._pick_candidate = lambda *a, **kw: None
    client._page = FakePage(roster=[
        row("fan1", nickname="小明", is_stranger=True),
        row("group1", nickname="群", is_group=True),
    ])
    before = client.roster_version

    client._scan_inbound()

    assert client.get_contacts() == [{"sec_uid": "fan1", "nickname": "小明", "is_stranger": True,
                                      "last_message_at_ms": None, "last_seq": None}]
    assert client.roster_version == before + 1


def test_a_client_that_is_not_receiving_never_scans():
    """Nobody reading means no mark may move past a message."""
    dy = Douyin(CDP_URL)  # receiving never enabled
    dy._page = FakePage()
    dy._scan_inbound = lambda: pytest.fail("must not scan while not receiving")

    dy._tick()


# ----------------------------------------------------- roster first (S15b)
def _hours_open(dy):
    """Inside the creator's active hours, whatever the clock says."""
    dy._active_hours = (0, 1439)
    dy._local_minutes = lambda: 600


def test_a_single_new_message_is_read_from_the_roster_without_opening_its_conversation(client):
    """Q4, the plan's measure: clicks per single inbound message 1 -> 0. The
    roster's newest message is the fan's position plus one, so nothing sits
    before it (measured: the number rises by exactly 1 per message)."""
    client._marks.advance("fan2", tracked(60))
    client._page = FakePage(roster=[row("fan1", index=0, is_active=True),
                                    row("fan2", index=1, last_seq=61, last_text="在吗", nickname="小红")])
    clicks = []
    client._open_conversation = lambda index, sec_uid: clicks.append(sec_uid) or True
    _hours_open(client)

    client._scan_inbound()

    assert clicks == []
    (msg,) = [m for m in drained(client) if m.peer == "fan2"]
    assert (msg.id, msg.seq, msg.content, msg.peer_nickname) == ("fan2-61", 61, "在吗", "小红")
    assert client._marks.seq("fan2") == 61


def test_the_conversation_waiting_longest_is_opened_first(client):
    """F29: the roster lists the newest first, so the first writer was read last."""
    client._marks.advance("fan1", tracked(10))
    client._marks.advance("fan2", tracked(10))
    roster = [row("fan1", index=0, last_seq=15, last_at_ms=2_000),
              row("fan2", index=1, last_seq=15, last_at_ms=1_000)]

    assert client._pick_candidate(roster, skip_sec_uid=None)["sec_uid"] == "fan2"


def test_a_conversation_read_successfully_is_not_held_off_from_its_next_open(client):
    """F07: the cooldown is a backoff after a failure. After a good read the
    position already says what was read, and a fan who writes again 10 s
    later was made to wait out the rest of a minute."""
    client._marks.advance("fan2", tracked(10))
    client._page = FakePage(roster=[row("fan1", index=0, is_active=True), row("fan2", index=1, last_seq=15)],
                            panel=panel(*[msg_rows(seq) for seq in range(10, 16)]), active_sec_uid="fan2")
    client._open_conversation = lambda index, sec_uid: True
    _hours_open(client)

    client._scan_inbound()

    assert client._marks.seq("fan2") == 15
    assert "fan2" not in client._reopen_after


def test_one_read_of_a_gap_hands_nothing_out(client):
    """With #61..#69 off screen, handing out #70 at once and moving the
    position there would lose them for good if the panel is only still
    loading. A gap is waited out for two complete reads (test_gap_tolerance.py)
    and only then given up."""
    client._marks.advance("fan1", tracked(60))
    client._page = FakePage(panel=panel(msg_rows(70), msg_rows(71)))

    out, trusted = drain(client)

    assert (out, trusted) == ([], False)
    assert client._marks.seq("fan1") == 60


def test_with_no_active_hours_no_conversation_is_ever_opened(client):
    """Q4: the window is the host's; unset, nothing is opened (fail closed)."""
    client._marks.advance("fan1", tracked(10))
    client._page = FakePage(roster=[row("fan1", index=0, last_seq=15)])
    client._open_conversation = lambda index, sec_uid: pytest.fail("no window, no click")

    client._scan_inbound()


def test_outside_the_active_hours_a_burst_waits_and_inside_them_it_is_opened():
    dy = Douyin(CDP_URL, active_hours="09:00-23:00")
    dy.enable_receiving_msg()
    dy._marks.advance("fan1", tracked(10))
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
    dy = Douyin(CDP_URL, active_hours="09:00-23:00")
    dy.enable_receiving_msg()
    dy._local_minutes = lambda: 4 * 60
    dy._marks.advance("fan1", tracked(10))
    dy._page = FakePage(roster=[row("fan1", index=0, last_seq=11, last_text="晚安")])

    dy._scan_inbound()

    assert [m.content for m in drained(dy)] == ["晚安"]


@pytest.mark.parametrize("hours", ["9-23", "09:00", "25:00-26:00"])
def test_active_hours_that_cannot_be_read_are_refused_at_construction(hours):
    with pytest.raises(ValueError):
        Douyin(CDP_URL, active_hours=hours)


def test_a_number_missing_inside_what_is_on_screen_is_not_a_gap(client):
    """The list renders a contiguous stretch: #61 absent between #60 and
    #62 (a recalled message) hides nothing."""
    client._marks.advance("fan1", tracked(60))
    client._page = FakePage(panel=panel(msg_rows(59), msg_rows(60), msg_rows(62, "还在吗")))

    out, trusted = drain(client)

    assert ([m.seq for m in out], trusted) == ([62], True)


# --------------------------------------------------------- candidate picking
def test_pick_candidate_skips_group_chats(client):
    client._marks.advance("group1", tracked(10))
    roster = [row("group1", is_group=True, last_seq=15)]
    assert client._pick_candidate(roster, skip_sec_uid=None) is None


def test_pick_candidate_skips_the_conversation_already_open(client):
    roster = _a_burst(client)
    assert client._pick_candidate(roster, skip_sec_uid="fan1") is None


def test_the_accounts_own_message_typed_on_another_device_is_read_from_the_roster(client):
    """A reply the creator typed on their phone, the next message after the
    position: indexed with nothing opened, flagged as the account's own."""
    client._marks.advance("fan1", tracked(60))
    client._page = FakePage(roster=[row("fan1", index=0, last_seq=61, last_text="ok!", last_is_me=True)])

    client._scan_inbound()

    (msg,) = drained(client)
    assert (msg.content, msg.is_self, client._marks.seq("fan1")) == ("ok!", True, 61)


def test_a_fan_never_stored_who_wrote_since_the_first_start_is_opened():
    dy = Douyin(CDP_URL, first_start_ms=FIRST_START)
    roster = [row("fan1", index=0, last_seq=5, last_at_ms=FIRST_START + 1)]
    assert dy._pick_candidate(roster, skip_sec_uid=None) is not None


def test_a_fan_never_stored_whose_newest_message_is_history_starts_there_unopened(client):
    """First sight from the roster: the position is set, nothing is opened
    and nothing is handed out (no first start: everything is history)."""
    client._page = FakePage(roster=[row("fan1", index=0, last_seq=7)])
    client._open_conversation = lambda index, sec_uid: pytest.fail("history needs no click")
    _hours_open(client)

    client._scan_inbound()

    assert (drained(client), client._marks.seq("fan1")) == ([], 7)


def test_pick_candidate_ignores_a_fan_whose_newest_message_is_at_its_position(client):
    client._marks.advance("fan1", tracked(60))
    roster = [row("fan1", last_seq="60")]

    assert client._pick_candidate(roster, skip_sec_uid=None) is None


def test_the_same_message_twice_is_still_seen_as_a_change(client):
    """The hole one cursor closes: identity by preview TEXT. A fan who sends
    "在" twice, or an operator who types the same reply again, left the
    preview identical, so the conversation was never opened again and the
    second message was not late -- it was never read at all. The roster's
    number for the newest message moves on every one."""
    client._marks.advance("fan1", tracked(60))
    roster = [row("fan1", last_text="在", last_seq="61")]

    assert client._changed("fan1", roster[0]) is True


def test_a_row_whose_newest_message_cannot_be_read_is_not_clicked(client):
    """A click is not made on a guess, for a fan stored or not."""
    client._marks.advance("fan1", tracked(60))
    _hours_open(client)

    assert client._pick_candidate([row("fan1", last_seq="")], skip_sec_uid=None) is None
    assert client._pick_candidate([row("fan2", last_seq="")], skip_sec_uid=None) is None


def test_a_drained_conversation_is_not_reopened(client):
    client._marks.advance("fan1", tracked(60))
    client._page = FakePage(panel=panel(msg_rows(61, "在")))
    roster = [row("fan1", index=0, is_active=True, last_seq="61")]

    client._drain_open_panel("fan1", roster)

    assert client._pick_candidate(roster, skip_sec_uid=None) is None


def test_a_restart_does_not_reopen_a_fan_with_nothing_past_its_position(tmp_path):
    """Positions are saved. Re-opening every fan on every restart was one
    more chance to replay history each time (two fans were replayed on five
    restarts in one morning)."""
    path = str(tmp_path / "inbound_marks.json")
    InboundMarks(path).advance("fan1", tracked(60))
    dy = Douyin(CDP_URL, marks_path=path)

    roster = [row("fan1", last_seq="60")]
    assert dy._pick_candidate(roster, skip_sec_uid=None) is None


# -------------------------------------------------------- between-tick reads
def test_the_open_conversation_is_drained_as_soon_as_it_moves(client):
    """Reads are free -- they run inside the browser and the server cannot see
    them -- so the conversation on screen does not have to wait for the next
    tick. Measured 2026-09-18: 12s from a message appearing on the page to it
    reaching the console, most of it waiting for the tick."""
    client._marks.advance("fan1", tracked(60))
    client._page = FakePage(
        roster=[row("fan1", index=0, is_active=True, last_seq="61")],
        panel=panel(msg_rows(61, "在吗")),
    )

    assert client.catch_up_open_conversation() is True
    assert [m.content for m in drained(client)] == ["在吗"]


def test_a_between_tick_read_never_opens_a_conversation(client):
    """The whole point of splitting the cadences: clicking is what has to stay
    on the jittered tick, so this path must never click."""
    client._marks.advance("fan1", tracked(60))
    client._page = FakePage(
        roster=[
            row("fan1", index=0, is_active=True, last_seq="61"),
            row("fan2", index=1, is_active=False, last_seq="9"),
        ],
        panel=panel(msg_rows(61, "在吗")),
    )
    client._open_conversation = lambda index, sec_uid: pytest.fail("must not click between ticks")

    client.catch_up_open_conversation()


def test_a_quiet_conversation_costs_only_the_roster_read(client):
    client._marks.advance("fan1", tracked(61))
    client._page = FakePage(
        roster=[row("fan1", index=0, is_active=True, last_seq="61")],
        panel=panel(msg_rows(61, "在吗")),
    )

    assert client.catch_up_open_conversation() is False
    # The panel is never serialized when the roster says nothing moved.
    assert not any("header_text" in js for js in client._page.evaluated)


# ------------------------------------------------------------------ get_msg
def test_get_msg_raises_empty_after_a_second_of_nothing_like_wcferry(client):
    import queue

    started = time.monotonic()
    with pytest.raises(queue.Empty):
        client.get_msg()
    assert 0.5 < time.monotonic() - started < 3.0


def test_get_msg_returns_what_the_scan_handed_out(client):
    client._marks.advance("fan1", tracked(60))
    client._page = FakePage(panel=panel(msg_rows(61, "在吗", created_at_ms=now_ms())))
    client._drain_open_panel("fan1", [row("fan1")])

    assert client.get_msg().content == "在吗"
