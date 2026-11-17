# encoding:utf-8

"""The key presses a line is planned as (ime.py): a pinyin IME for Han characters, the US keyboard for the rest.

Pure, with a seeded ``rng``: no page and no clock. What Chrome makes of the presses is read back on the fake page
(test_input_shape.py).
"""

import random
from collections import Counter

import pytest

F15 = "S27/F15: a line is not planned as IME-shaped key presses (no douyin4u.ime)"


def _plan(text, mode="zh", seed=1):
    from douyin4u import ime

    return ime.plan_line(text, mode, random.Random(seed))


@pytest.mark.xfail(strict=True, reason=F15)
@pytest.mark.parametrize("text", ["你好呀", "在的，明天下午见", "OK呀，3点见 bye", "哈哈😊好的", "“真的？”她说……", "abc DEF 123"])
def test_a_planned_line_commits_exactly_its_text(text):
    keys, _mode = _plan(text)

    assert "".join(k.commit for k in keys) == text


@pytest.mark.xfail(strict=True, reason=F15)
def test_han_characters_are_typed_as_their_pinyin_and_committed_in_chunks_of_one_to_four():
    from douyin4u import ime

    keys, _mode = _plan("你好呀今天怎么样")
    commits = [k for k in keys if k.kind == ime.COMMIT]

    assert "".join(k.commit for k in commits) == "你好呀今天怎么样"
    assert all(1 <= len(k.commit) <= 4 for k in commits)
    letters = "".join(k.code[-1].lower() for k in keys if k.kind == ime.LETTER)
    assert letters == "nihaoyajintianzenmeyang"
    assert all(k.ime for k in keys if k.kind in (ime.LETTER, ime.COMMIT))
    assert {k.code for k in commits} <= {"Space", "Digit2", "Digit3"}


@pytest.mark.xfail(strict=True, reason=F15)
def test_the_composition_grows_a_letter_at_a_time_with_its_syllables_marked():
    from douyin4u import ime

    keys, _mode = ime.plan_line("你好", "zh", random.Random(3))
    chunked = [k.preedit for k in keys if k.kind == ime.LETTER]

    # One chunk of two: n, ni, ni'h ... ; two of one each: n, ni, then h, ha, hao.
    assert chunked in (["n", "ni", "ni'h", "ni'ha", "ni'hao"], ["n", "ni", "h", "ha", "hao"])


@pytest.mark.xfail(strict=True, reason=F15)
def test_chunks_lean_to_two_characters():
    from douyin4u import ime

    rng = random.Random(5)
    sizes = Counter(len(k.commit) for _ in range(400)
                    for k in ime.plan_line("今天天气真的很不错我们出去走走吧", "zh", rng)[0] if k.kind == ime.COMMIT)

    assert sizes.most_common(1)[0][0] == 2 and set(sizes) == {1, 2, 3, 4}


@pytest.mark.xfail(strict=True, reason=F15)
def test_chinese_punctuation_is_one_ime_key_that_commits_it_without_a_composition():
    from douyin4u import ime

    keys, _mode = _plan("好，")
    comma = keys[-1]

    assert (comma.kind, comma.code, comma.ime, comma.shift, comma.preedit, comma.commit) == \
        (ime.KEY, "Comma", True, False, None, "，")
    question = _plan("好？")[0][-1]
    assert (question.code, question.shift, question.commit) == ("Slash", True, "？")


@pytest.mark.xfail(strict=True, reason=F15)
def test_ascii_letters_switch_the_ime_to_english_with_a_shift_tap_and_han_switches_it_back():
    from douyin4u import ime

    keys, mode = _plan("OK呀 3点")
    shape = [(k.kind, k.code, k.shift, k.ime) for k in keys if k.kind != ime.LETTER]

    assert shape[:4] == [(ime.TOGGLE, "ShiftLeft", False, False), (ime.KEY, "KeyO", True, False),
                         (ime.KEY, "KeyK", True, False), (ime.TOGGLE, "ShiftLeft", False, False)]
    # A digit and a space need no switch either way.
    assert (ime.KEY, "Space", False, False) in shape and (ime.KEY, "Digit3", False, False) in shape
    assert mode == "zh"


@pytest.mark.xfail(strict=True, reason=F15)
def test_the_mode_a_line_ends_in_is_where_the_next_one_starts():
    from douyin4u import ime

    _keys, mode = _plan("好的 ok")
    keys, _ = _plan("bye", mode=mode)

    assert mode == "en" and keys[0].kind == ime.KEY


@pytest.mark.xfail(strict=True, reason=F15)
def test_an_emoji_is_inserted_with_no_key():
    from douyin4u import ime

    (key,), _mode = _plan("😊")

    assert (key.kind, key.code, key.commit) == (ime.INSERT, "", "😊")


@pytest.mark.xfail(strict=True, reason=F15)
def test_a_han_character_outside_the_table_is_still_typed_as_a_real_syllable_and_always_the_same_one():
    from douyin4u import ime

    rare = "龥"  # 龥: Unicode's, not GB2312's
    assert ime.pinyin(rare) == ime.pinyin(rare) and ime.pinyin(rare) in ime.SYLLABLES
    assert ime.pinyin("绿") == "lv" and ime.pinyin("你") == "ni"
