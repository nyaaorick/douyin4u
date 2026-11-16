# encoding:utf-8

"""Each fan's position on disk: it only moves forward, survives a restart,
and an unreadable file starts empty rather than crashing."""

import json
import os

from douyin4u.ingest import PanelMessage
from douyin4u.marks import InboundMarks


def _message(seq, server_id=None):
    return PanelMessage(server_id=server_id or f"sid{seq}", seq=seq, created_at_ms=seq, is_me=False,
                        kind="text", text="t")


def test_a_fan_never_seen_has_no_mark():
    assert InboundMarks().seq("fan1") is None


def test_a_mark_only_moves_forward():
    marks = InboundMarks()
    marks.advance("fan1", _message(79))
    marks.advance("fan1", _message(60))

    assert marks.seq("fan1") == 79


def test_marks_survive_a_restart(tmp_path):
    path = str(tmp_path / "douyin" / "inbound_marks.json")
    marks = InboundMarks(path)
    marks.advance("fan1", _message(79))
    marks.set_preview("fan1", ("在吗", False))

    reloaded = InboundMarks(path)

    assert reloaded.seq("fan1") == 79
    assert reloaded.preview("fan1") == ("在吗", False)


def test_memory_only_marks_never_write(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    marks = InboundMarks()
    marks.advance("fan1", _message(79))
    assert os.listdir(tmp_path) == []


def test_a_malformed_marks_file_starts_empty_instead_of_crashing(tmp_path):
    """No marks means every fan is baselined on its next open -- a silent gap,
    never a replay -- which is the safe direction to fail in."""
    path = tmp_path / "inbound_marks.json"
    path.write_text("{not json", encoding="utf-8")

    assert InboundMarks(str(path)).seq("fan1") is None


def test_a_marks_file_with_garbage_entries_keeps_the_good_ones(tmp_path):
    path = tmp_path / "inbound_marks.json"
    path.write_text(json.dumps({"version": 1, "fans": {
        "good": {"seq": 5, "server_id": "s5", "preview": ["x", True]},
        "bad": {"seq": "not a number"},
        "worse": "nope",
    }}), encoding="utf-8")

    marks = InboundMarks(str(path))

    assert marks.seq("good") == 5
    assert marks.seq("bad") is None
    assert marks.seq("worse") is None


def test_a_mark_is_rebased_when_its_own_message_shows_a_different_sequence():
    """Defence against the page ever renumbering a conversation: the message
    the mark was taken from is found by its server id, and the mark follows
    it instead of silently swallowing or replaying everything in between."""
    marks = InboundMarks()
    marks.advance("fan1", _message(79, server_id="anchor"))

    rebased = marks.rebase_if_renumbered("fan1", [_message(80, server_id="x"), _message(12, server_id="anchor")])

    assert rebased is True
    assert marks.seq("fan1") == 12


def test_a_mark_whose_message_is_not_on_screen_is_left_alone():
    marks = InboundMarks()
    marks.advance("fan1", _message(79, server_id="anchor"))

    assert marks.rebase_if_renumbered("fan1", [_message(80)]) is False
    assert marks.seq("fan1") == 79


def test_a_preview_write_that_changes_nothing_does_not_touch_the_disk(tmp_path):
    path = tmp_path / "inbound_marks.json"
    marks = InboundMarks(str(path))
    marks.set_preview("fan1", ("hi", False))
    before = path.stat().st_mtime_ns

    marks.set_preview("fan1", ("hi", False))

    assert path.stat().st_mtime_ns == before
