# encoding:utf-8

"""Which keys a line of text is typed with: a pinyin IME for Han characters, the US keyboard for the rest.

Why: a character off the US layout reached the page as a bare text insertion, with no key and no composition
events (Playwright's ``keyboard.type``; review 2026-11-16, F15), a shape no keyboard produces and the same telemetry
channel as the 2026-09-15 logout. A person on a pinyin IME types the syllables of a few characters -- keydowns the
page reads as "Process" (keyCode 229), keyups with the letters themselves -- sees them as a composition, and commits
the chunk with Space, or a digit for another candidate. Chinese punctuation is one key the IME turns into the
full-width mark. ASCII letters and ASCII punctuation need the IME's English mode, which Shift toggles; a digit or a
space goes through in either mode. Anything no key makes (an emoji) is inserted, as a picker does.

This module plans the presses (``plan_line``); humanize.py times them, chat_page.ChatPage presses them, and
outbound.py waits between them. Pure: an injected ``rng``, no page, no clock.
"""

import random
from typing import NamedTuple, Optional

from douyin4u.pinyin_table import TABLE

MODE_ZH = "zh"
MODE_EN = "en"

# Kinds of key press.
LETTER = "letter"   # a pinyin letter: the IME takes it and the composition grows
COMMIT = "commit"   # Space or a digit: the IME commits the composition
KEY = "key"         # one key that types its character: ASCII, or Chinese punctuation through the IME
TOGGLE = "toggle"   # a Shift tap: the IME between Chinese and English
INSERT = "insert"   # no key: text inserted as a picker does (an emoji)

# How many Han characters a person commits at once: a word, mostly two characters (S27; review H3).
CHUNK_WEIGHTS = ((1, 0.20), (2, 0.45), (3, 0.20), (4, 0.15))
# How often the wanted characters are not the first candidate and are picked with a digit instead of Space.
_PICK_BY_DIGIT_CHANCE = 0.12
_PICK_DIGITS = (("Digit2", 0.8), ("Digit3", 0.2))
# Between the syllables of a composition, as the common Windows IMEs show it (ni'hao).
_SYLLABLE_MARK = "'"

# The US layout, by KeyboardEvent.code: (key, key with Shift, keyCode). The keyup of a key the IME took carries
# these, so the page sees the physical key a person pressed.
US_KEYS = {
    **{f"Key{c}": (c.lower(), c, ord(c)) for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"},
    **{f"Digit{d}": (d, s, ord(d)) for d, s in zip("1234567890", "!@#$%^&*()")},
    "Space": (" ", " ", 32), "Comma": (",", "<", 188), "Period": (".", ">", 190), "Slash": ("/", "?", 191),
    "Semicolon": (";", ":", 186), "Quote": ("'", '"', 222), "BracketLeft": ("[", "{", 219),
    "BracketRight": ("]", "}", 221), "Backslash": ("\\", "|", 220), "Minus": ("-", "_", 189),
    "Equal": ("=", "+", 187), "Backquote": ("`", "~", 192),
}
# Each printable ASCII character: (code, with Shift).
_ASCII = {key: (code, False) for code, (key, _s, _n) in US_KEYS.items()}
_ASCII.update({shifted: (code, True) for code, (key, shifted, _n) in US_KEYS.items() if shifted != key})

# Chinese punctuation, by the key a pinyin IME in Chinese mode makes it with. A pair that one key makes (……, ——)
# is matched before its single mark.
_CJK_PUNCTUATION = {
    "……": ("Digit6", True), "——": ("Minus", True),
    "，": ("Comma", False), "。": ("Period", False), "、": ("Backslash", False), "；": ("Semicolon", False),
    "：": ("Semicolon", True), "？": ("Slash", True), "！": ("Digit1", True), "“": ("Quote", True),
    "”": ("Quote", True), "‘": ("Quote", False), "’": ("Quote", False), "（": ("Digit9", True),
    "）": ("Digit0", True), "《": ("Comma", True), "》": ("Period", True), "【": ("BracketLeft", False),
    "】": ("BracketRight", False), "…": ("Digit6", True), "—": ("Minus", True), "～": ("Backquote", True),
    "￥": ("Digit4", True), "·": ("Backquote", False),
}


class Key(NamedTuple):
    """One planned key press.

    ``code`` is the physical key (a KeyboardEvent.code: "KeyN", "Space", "Comma", "ShiftLeft"), "" for an insert.
    ``shift``: held with Shift. ``ime``: the IME takes it, so its keydown reads "Process" (keyCode 229) and only its
    keyup names the key. ``preedit``: the composition once the key is down (a pinyin letter), None for no change.
    ``commit``: the text the key commits or types ("" for a letter or a toggle).

    The waits, in ms, are humanize.time_keys's and 0 until it fills them: ``dwell`` key down to up, ``lead`` Shift
    down to key down, ``lag`` key up to Shift up, ``after`` from the key's release to the next key.
    """

    kind: str
    code: str
    shift: bool = False
    ime: bool = False
    preedit: Optional[str] = None
    commit: str = ""
    dwell: int = 0
    lead: int = 0
    lag: int = 0
    after: int = 0


def _rng(rng):
    return rng if rng is not None else random


def is_han(char: str) -> bool:
    """A Han character, typed through the IME's composition (the CJK unified ideographs and their extensions)."""
    point = ord(char) if len(char) == 1 else -1
    return (0x4E00 <= point <= 0x9FFF or 0x3400 <= point <= 0x4DBF or 0x20000 <= point <= 0x3134F
            or 0xF900 <= point <= 0xFAFF)


def _read_table():
    readings, syllables = {}, []
    for line in TABLE.splitlines():
        syllable, chars = line.split(" ")
        syllables.append(syllable)
        readings.update(dict.fromkeys(chars, syllable))
    return readings, tuple(syllables)


_READINGS, SYLLABLES = _read_table()


def pinyin(char: str) -> str:
    """The syllable *char* is typed with. A Han character outside the table gets a real syllable all the same,
    and always the same one, so the letters stay pinyin and a repeated character repeats its keys."""
    return _READINGS.get(char) or SYLLABLES[ord(char) % len(SYLLABLES)]


def _chunks(count: int, rng) -> list:
    """Split *count* Han characters into the chunks they are committed in (CHUNK_WEIGHTS, cut to what is left)."""
    out = []
    while count:
        sizes = [(size, weight) for size, weight in CHUNK_WEIGHTS if size <= count]
        size = rng.choices([s for s, _ in sizes], [w for _, w in sizes])[0]
        out.append(size)
        count -= size
    return out


def expected_chunks(count: int) -> float:
    """How many chunks *count* Han characters are committed in, on average (what ``_chunks`` samples)."""
    expected = [0.0]
    for left in range(1, count + 1):
        sizes = [(size, weight) for size, weight in CHUNK_WEIGHTS if size <= left]
        total = sum(weight for _, weight in sizes)
        expected.append(1 + sum(weight / total * expected[left - size] for size, weight in sizes))
    return expected[count]


def _composition(chars: str, rng) -> list:
    """One chunk: its pinyin letters, the composition growing with each, and the key that commits it."""
    keys, shown = [], ""
    for position, char in enumerate(chars):
        if position:
            shown += _SYLLABLE_MARK
        for letter in pinyin(char):
            shown += letter
            keys.append(Key(LETTER, f"Key{letter.upper()}", ime=True, preedit=shown))
    code = "Space"
    if rng.random() < _PICK_BY_DIGIT_CHANCE:
        code = rng.choices([c for c, _ in _PICK_DIGITS], [w for _, w in _PICK_DIGITS])[0]
    keys.append(Key(COMMIT, code, ime=True, commit=chars))
    return keys


def _needs(char: str):
    """The mode an ASCII *char* is typed in: English, which a Chinese-mode IME would turn its letters and
    punctuation away from; None for a digit or a space, which either mode passes through."""
    return None if char == " " or char.isdigit() else MODE_EN


def _units(text: str):
    """*text* as what is typed in one go: a run of Han characters, a Chinese punctuation mark (a pair that one key
    makes counts as one), or any other single character."""
    position = 0
    while position < len(text):
        char = text[position]
        if is_han(char):
            end = position
            while end < len(text) and is_han(text[end]):
                end += 1
            yield text[position:end]
            position = end
        elif text[position:position + 2] in _CJK_PUNCTUATION:
            yield text[position:position + 2]
            position += 2
        else:
            yield char
            position += 1


def plan_line(text: str, mode: str = MODE_ZH, rng=None):
    """The key presses that type *text* from the IME in *mode*: ``(keys, mode)``, the second the mode the IME is
    left in, which the next line starts from. Untimed: humanize.time_keys sets the waits.

    The keys commit exactly *text*, in order (``"".join(k.commit for k in keys) == text``).
    """
    r = _rng(rng)
    keys = []

    def switch_to(wanted):
        nonlocal mode
        if wanted is not None and wanted != mode:
            keys.append(Key(TOGGLE, "ShiftLeft"))
            mode = wanted

    for unit in _units(text):
        if is_han(unit[0]):
            switch_to(MODE_ZH)
            position = 0
            for size in _chunks(len(unit), r):
                keys.extend(_composition(unit[position:position + size], r))
                position += size
        elif unit in _CJK_PUNCTUATION:
            switch_to(MODE_ZH)
            code, shift = _CJK_PUNCTUATION[unit]
            keys.append(Key(KEY, code, shift=shift, ime=True, commit=unit))
        elif unit in _ASCII:
            switch_to(_needs(unit))
            code, shift = _ASCII[unit]
            keys.append(Key(KEY, code, shift=shift, commit=unit))
        else:
            keys.append(Key(INSERT, "", commit=unit))
    return keys, mode


class LineShape(NamedTuple):
    """What a line's keys come to on average, for humanize.estimate_send_ms: ``letters`` pinyin letters,
    ``chunks`` commits (expected), ``keys`` the (character, shift) of each direct key, ``toggles`` Shift taps,
    ``inserts`` the inserted texts."""

    letters: int
    chunks: float
    keys: tuple
    toggles: int
    inserts: tuple


def line_shape(text: str, mode: str = MODE_ZH):
    """``(LineShape, mode)``: the make-up of ``plan_line(text, mode)``, its sampled chunks as their expectation."""
    keys, mode = plan_line(text, mode, random.Random(0))
    return LineShape(
        letters=sum(1 for k in keys if k.kind == LETTER),
        chunks=sum(expected_chunks(len(unit)) for unit in _units(text) if is_han(unit[0])),
        keys=tuple((k.commit[-1], k.shift) for k in keys if k.kind == KEY),
        toggles=sum(1 for k in keys if k.kind == TOGGLE),
        inserts=tuple(k.commit for k in keys if k.kind == INSERT),
    ), mode
