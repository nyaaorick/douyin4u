# encoding:utf-8

"""Behavioural timing and send quotas for driving the Douyin chat page.

Why this module exists, concretely: during Phase 0 probing on 2026-09-15 the
test account was logged out mid-session, with a ByteDance bot-verification
widget appearing immediately beforehand. The automation's timing signature is
the near-certain cause. ``page.keyboard.type(text, delay=25)`` emits one
keystroke every 25ms with *zero* variance -- no human hand produces that --
and the channel polled the page on an exactly fixed cadence. Both are visible
to Douyin's own page telemetry, unlike the React fiber reads this channel
does through ``evaluate()``, which never leave the browser and cannot be
observed server-side at all. Timing was the cheapest thing to get wrong and
is the cheapest thing to fix, so it is fixed here first.

Everything below is a pure function of its inputs plus an injected ``rng`` or
clock: **nothing sleeps and nothing touches a page**. The caller does the
waiting through ``page.wait_for_timeout()`` so Playwright's event pump keeps
running, which also keeps every number here unit-testable without a browser --
the same split the client's own tests rely on (``tests/fakes.py``).

Every wait is drawn from the shape human timing has, not a symmetric one: a
floor nothing goes under and a log-normal excess over it (``_wait``), so a
gap is mostly short with a tail of long ones, as keystroke and reaction-time
studies fit it; one speed per session (``start_session``) scales them all, so
two sessions do not share one fingerprint; and a word or a line now and then
ends in a hesitation of several seconds (``_hesitation``). Before this
(review 2026-11-16, F34) each was an independent clamped Gaussian with the
same parameters in every session, no pause longer than 1.4 s, a rhythm visible
only in aggregate and there all the more plainly.

The distribution shapes are module constants rather than config keys on
purpose. They are the behavioural core, and an operator tuning them without
telemetry to evaluate the result is more likely to make the signature worse
than better. What is config-facing is the coarse per-account stuff an
operator genuinely needs to set -- poll cadence bounds and send quotas -- and
those are constructor arguments: the poll bounds on :class:`douyin4u.Douyin`,
the quotas on :class:`SendBudget`, which the host application owns because
only it knows which sends are autonomous replies and which a human chose.

None of this defeats a determined anti-bot system. It removes the specific
tells we have evidence for; it does not make the channel undetectable, and
nothing here changes the fact that driving the site this way is outside
Douyin's terms of service.
"""

import math
import random
import threading
from collections import deque
from typing import Optional, Tuple

from douyin4u import ime

_MINUTES_PER_DAY = 24 * 60
_SECONDS_PER_HOUR = 3600
_SECONDS_PER_DAY = 86400

# Each wait below is ``(mean, sigma, floor, cap)`` in ms, as ``_wait`` reads them: nothing is faster than the
# floor, the rest of the wait is a log-normal excess over it whose mean makes the wait's own, with *sigma* the
# excess's spread (log scale), and the cap only trims a tail that has run off (S28; review 2026-11-16, F34). The
# means are what the clamped Gaussians averaged to before, so a typist is as fast as ever (the session's speed and
# the hesitations add a few percent on average), and the shapes are not: most waits are shorter than their mean
# and a few are much longer.

# The gap from one key's release to the next key's press. With a key's own dwell (below) a press follows the last
# one by about 205 ms on average, a typist of about 60 words a minute (keystroke studies put the mean near
# 240 ms); the floor is deliberately well above the old fixed 25ms, which is faster than a human sustains.
_KEYSTROKE_MEAN_MS = 110.0
_KEYSTROKE_SIGMA = 0.58
_KEYSTROKE_MIN_MS = 30
_KEYSTROKE_MAX_MS = 900

# Occasional longer "thinking" gap. People pause far more often after a
# clause ends than mid-word, so the chance is conditioned on the character
# just typed -- a uniform sprinkle of pauses is its own unnatural signature.
_PAUSE_AFTER_PUNCTUATION_CHANCE = 0.35
_PAUSE_MID_TEXT_CHANCE = 0.05
_PAUSE_MEAN_MS = 520.0
_PAUSE_SIGMA = 0.6
_PAUSE_MIN_MS = 180
_PAUSE_MAX_MS = 1800
_PUNCTUATION = "。，、；：！？…—.,;:!?"

# Rarely, a hesitation of several seconds on top: after a word (a Han chunk's commit, a space, a clause's
# punctuation; never in the middle of an English one) and before a line's Enter. A few seconds is the usual
# thinking pause's several times over, and past its cap, so a hesitation is told from a long ordinary pause.
_HESITATION_PER_WORD = 0.004
_HESITATION_PER_LINE = 0.03
_HESITATION_MEAN_MS = 4000.0
_HESITATION_SIGMA = 0.6
_HESITATION_MIN_MS = 2000
_HESITATION_MAX_MS = 12000

# Gap between finishing a line and pressing Enter -- the beat where a person
# re-reads what they just wrote.
_PRE_ENTER_MEAN_MS = 420.0
_PRE_ENTER_SIGMA = 0.55
_PRE_ENTER_MIN_MS = 150
_PRE_ENTER_MAX_MS = 1800

# Pause between opening a conversation and starting to type: reading time.
# Scaled by the reply's length as a stand-in for how much there was to think
# about -- the channel does not know the inbound message's length at this
# point, and the agent's own LLM latency already contributes several seconds
# of genuinely variable delay ahead of this. The mean grows with the length: ``base + per_char * length``.
_READING_BASE_MS = 800
_READING_PER_CHAR_MS = 18
_READING_SIGMA = 0.47
_READING_MIN_MS = 600
_READING_MAX_MS = 6000

# Gap between the separate messages of one multi-line reply, scaled by how
# much is about to be typed next.
_INTER_LINE_BASE_MS = 900
_INTER_LINE_PER_CHAR_MS = 22
_INTER_LINE_SIGMA = 0.47
_INTER_LINE_MIN_MS = 700
_INTER_LINE_MAX_MS = 5000

# One speed for a whole session of the page thread (``start_session``), by which every wait above and below is
# scaled: log-uniform between these, so a session may type a sixth slower or a fifth faster than the means say,
# and two sessions are two typists. Not each wait's own jitter: that is what the shapes are for.
_SPEED_RANGE = (0.85, 1.2)


# How long a key is held down, and a mouse button (S27; review 2026-11-16, M1): a key press and its release in the
# same millisecond is no hand's. People hold a key for about a tenth of a second (keystroke studies put the mean
# near 115 ms); a click is held a little longer.
_KEY_DWELL_MEAN_MS = 95.0
_KEY_DWELL_SIGMA = 0.47
_KEY_DWELL_MIN_MS = 40
_KEY_DWELL_MAX_MS = 300
_CLICK_DWELL_MEAN_MS = 105.0
_CLICK_DWELL_SIGMA = 0.54
_CLICK_DWELL_MIN_MS = 50
_CLICK_DWELL_MAX_MS = 350

# Shift goes down a beat before the key it modifies and comes up a beat after it.
_MODIFIER_MEAN_MS = 65.0
_MODIFIER_SIGMA = 0.54
_MODIFIER_MIN_MS = 20
_MODIFIER_MAX_MS = 300

# After the last pinyin letter of a chunk, before the key that commits it: reading the IME's candidates.
_CANDIDATES_MEAN_MS = 330.0
_CANDIDATES_SIGMA = 0.58
_CANDIDATES_MIN_MS = 120
_CANDIDATES_MAX_MS = 1500

# From the click into the composer to the first key: nobody types the instant the click lands.
_CLICK_TO_TYPE_MEAN_MS = 450.0
_CLICK_TO_TYPE_SIGMA = 0.6
_CLICK_TO_TYPE_MIN_MS = 200
_CLICK_TO_TYPE_MAX_MS = 1600


# A pointer's way to a click (S27; review 2026-11-16, M1): no mouse teleports to the exact centre of what it
# clicks. The time a move takes follows Fitts's law (a + b * log2(1 + distance / size), jittered); its points are
# reported about 60 times a second, along a bent line (a quadratic curve whose control point sits off the straight
# one by a share of the distance, either side), with a minimum-jerk speed profile: slow away, fast in the middle,
# slow into the target, as a hand reaches.
_FITTS_A_MS = 120.0
_FITTS_B_MS = 130.0
_PATH_JITTER = 0.2
_PATH_MIN_MS = 150
_PATH_MAX_MS = 1500
_PATH_STEP_MS = 16
_PATH_MIN_STEPS = 4
_PATH_BEND = (0.05, 0.2)
# Where in an element a click lands, as a share of its width and height: around the middle, rarely the edge.
_POINT_STDDEV = 0.17
_POINT_LIMIT = 0.1
# Arrived on the target, before the button goes down.
_SETTLE_MEAN_MS = 110.0
_SETTLE_SIGMA = 0.6
_SETTLE_MIN_MS = 40
_SETTLE_MAX_MS = 500
# A fan's voice note, first seen on the panel, to the right click on it that asks for its transcript: a person
# notices it and reaches for it, never within the read that showed it (review 2026-11-16, M2). Then the menu that
# click opens is looked at before 转文字 is clicked.
_VOICE_DELAY_MEAN_MS = 2000.0
_VOICE_DELAY_SIGMA = 0.63
_VOICE_DELAY_MIN_MS = 900
_VOICE_DELAY_MAX_MS = 6000
_MENU_MEAN_MS = 450.0
_MENU_SIGMA = 0.6
_MENU_MIN_MS = 200
_MENU_MAX_MS = 1600
# What estimate_send_ms counts a click's move as: the roster or the dialog to the composer, about.
_TYPICAL_MOVE_PX = 500
_TYPICAL_TARGET_PX = 40


def _clamp(value: float, low: int, high: int) -> int:
    return int(max(low, min(high, value)))


def _rng(rng):
    """Default to the module-level ``random``; tests inject a seeded Random."""
    return rng if rng is not None else random


# One session's speed, for the thread that started it: the page thread's, which waits out every sampler below.
_session = threading.local()


def start_session(rng=None) -> float:
    """Begin a session on this thread -- the page thread's run -- and return its speed, a factor every wait
    sampled on this thread is scaled by until the next ``start_session`` (``_SPEED_RANGE``)."""
    low, high = _SPEED_RANGE
    speed = min(max(math.exp(_rng(rng).uniform(math.log(low), math.log(high))), low), high)
    _session.speed = speed
    return speed


def session_speed() -> float:
    """This thread's session speed; 1.0, the means as they are, on a thread that started none."""
    return getattr(_session, "speed", 1.0)


def _excess_mu(mean: float, sigma: float, low: int) -> float:
    """The log-scale location of the excess over *low* whose mean makes the wait's own mean."""
    return math.log(mean - low) - sigma * sigma / 2


def _wait(rng, mean: float, sigma: float, low: int, high: int) -> int:
    """One wait in ms: *low* plus a log-normal excess, its spread *sigma*, so that the mean is *mean* before the
    cap *high*; then scaled by this session's speed."""
    draw = low + _rng(rng).lognormvariate(_excess_mu(mean, sigma, low), sigma)
    return int(round(min(draw, high) * session_speed()))


def _hesitation(rng, chance: float) -> int:
    """0, or with probability *chance* a hesitation of several seconds."""
    if _rng(rng).random() >= chance:
        return 0
    return _wait(rng, _HESITATION_MEAN_MS, _HESITATION_SIGMA, _HESITATION_MIN_MS, _HESITATION_MAX_MS)


def _ends_a_word(char: str) -> bool:
    """Is *char* the last of a word or a clause: a Han character (a chunk's commit), a space, or punctuation."""
    return bool(char) and (char == " " or char in _PUNCTUATION or ime.is_han(char))


def sample_keystroke_ms(rng=None) -> int:
    """How long to wait before typing the next character."""
    return _wait(rng, _KEYSTROKE_MEAN_MS, _KEYSTROKE_SIGMA, _KEYSTROKE_MIN_MS, _KEYSTROKE_MAX_MS)


def sample_thinking_pause_ms(prev_char: str, rng=None) -> int:
    """An extra gap after *prev_char*, or 0 for no pause.

    Conditioned on the character just typed: a pause is much likelier once a
    clause has closed. Returning 0 rather than a tiny number keeps the caller
    free to skip the wait entirely. Rarely, after a word, a hesitation of
    several seconds instead of or on top of it.
    """
    r = _rng(rng)
    pause = 0
    if r.random() < _pause_chance(prev_char):
        pause = _wait(r, _PAUSE_MEAN_MS, _PAUSE_SIGMA, _PAUSE_MIN_MS, _PAUSE_MAX_MS)
    if _ends_a_word(prev_char):
        pause += _hesitation(r, _HESITATION_PER_WORD)
    return pause


def sample_pre_enter_ms(rng=None) -> int:
    """The beat between finishing a line and sending it; now and then a hesitation of several seconds too."""
    r = _rng(rng)
    return _wait(r, _PRE_ENTER_MEAN_MS, _PRE_ENTER_SIGMA, _PRE_ENTER_MIN_MS, _PRE_ENTER_MAX_MS) \
        + _hesitation(r, _HESITATION_PER_LINE)


def sample_key_dwell_ms(rng=None) -> int:
    """How long a key is held down."""
    return _wait(rng, _KEY_DWELL_MEAN_MS, _KEY_DWELL_SIGMA, _KEY_DWELL_MIN_MS, _KEY_DWELL_MAX_MS)


def sample_click_dwell_ms(rng=None) -> int:
    """How long a mouse button is held down for a click."""
    return _wait(rng, _CLICK_DWELL_MEAN_MS, _CLICK_DWELL_SIGMA, _CLICK_DWELL_MIN_MS, _CLICK_DWELL_MAX_MS)


def sample_modifier_ms(rng=None) -> int:
    """The beat between a modifier going down and its key, or between the key coming up and the modifier."""
    return _wait(rng, _MODIFIER_MEAN_MS, _MODIFIER_SIGMA, _MODIFIER_MIN_MS, _MODIFIER_MAX_MS)


def sample_candidates_ms(rng=None) -> int:
    """The look at the IME's candidates before the key that commits them."""
    return _wait(rng, _CANDIDATES_MEAN_MS, _CANDIDATES_SIGMA, _CANDIDATES_MIN_MS, _CANDIDATES_MAX_MS)


def sample_click_to_type_ms(rng=None) -> int:
    """From a click into the composer to the first key typed there."""
    return _wait(rng, _CLICK_TO_TYPE_MEAN_MS, _CLICK_TO_TYPE_SIGMA, _CLICK_TO_TYPE_MIN_MS, _CLICK_TO_TYPE_MAX_MS)


def sample_settle_ms(rng=None) -> int:
    """The beat between the pointer arriving on its target and the button going down."""
    return _wait(rng, _SETTLE_MEAN_MS, _SETTLE_SIGMA, _SETTLE_MIN_MS, _SETTLE_MAX_MS)


def sample_voice_delay_ms(rng=None) -> int:
    """From a fan's voice note first showing on the panel to the right click on it."""
    return _wait(rng, _VOICE_DELAY_MEAN_MS, _VOICE_DELAY_SIGMA, _VOICE_DELAY_MIN_MS, _VOICE_DELAY_MAX_MS)


def sample_menu_pause_ms(rng=None) -> int:
    """From a voice note's menu opening to the click on its 转文字."""
    return _wait(rng, _MENU_MEAN_MS, _MENU_SIGMA, _MENU_MIN_MS, _MENU_MAX_MS)


def sample_point_in(box, rng=None) -> Tuple[int, int]:
    """Where in *box* (a Playwright bounding box: x, y, width, height) a click lands: whole pixels, inside it and
    off its very edge, spread around the middle -- not the exact centre a script would compute, which in a box of
    odd size is a half pixel no mouse reports."""
    r = _rng(rng)

    def axis(start, length):
        low, high = math.ceil(start + 1), math.floor(start + length - 1)
        if high < low:
            return int(round(start + length / 2))
        share = min(max(r.gauss(0.5, _POINT_STDDEV), _POINT_LIMIT), 1 - _POINT_LIMIT)
        return min(max(int(round(start + share * length)), low), high)

    return axis(box["x"], box["width"]), axis(box["y"], box["height"])


def plan_pointer_path(start, end, size: float, rng=None) -> list:
    """The pointer's way from *start* to *end*, a target *size* px across: ``[(wait_ms, x, y), ...]``, each a
    wait and then a move to (x, y) in whole pixels, the last onto *end*; none when it is there already. See the
    constants above for the shape."""
    r = _rng(rng)
    (x0, y0), (x1, y1) = start, (int(end[0]), int(end[1]))
    distance = math.hypot(x1 - x0, y1 - y0)
    if distance < 1:
        return []  # already there: a move of nothing is no hand's
    nominal = _FITTS_A_MS + _FITTS_B_MS * math.log2(1 + distance / max(size, 8))
    duration = _clamp(nominal * (1 + r.uniform(-_PATH_JITTER, _PATH_JITTER)), _PATH_MIN_MS, _PATH_MAX_MS)
    steps = max(_PATH_MIN_STEPS, int(round(duration / _PATH_STEP_MS)))
    bend = r.uniform(*_PATH_BEND) * distance * r.choice((-1, 1))
    normal = (-(y1 - y0) / distance, (x1 - x0) / distance) if distance else (0.0, 0.0)
    cx, cy = (x0 + x1) / 2 + normal[0] * bend, (y0 + y1) / 2 + normal[1] * bend
    shares = [r.uniform(0.7, 1.3) for _ in range(steps)]
    scale = duration / sum(shares)
    path, carried = [], 0.0
    for step, share in enumerate(shares, start=1):
        t = step / steps
        s = 10 * t ** 3 - 15 * t ** 4 + 6 * t ** 5
        point = (int(round((1 - s) ** 2 * x0 + 2 * (1 - s) * s * cx + s * s * x1)),
                 int(round((1 - s) ** 2 * y0 + 2 * (1 - s) * s * cy + s * s * y1)))
        if step == steps:
            point = (x1, y1)
        carried += share * scale
        # A step that would not move the pointer is not reported: its time goes to the next one.
        if (path and point == path[-1][1:]) or (not path and point == (x0, y0) and step < steps):
            continue
        path.append((int(round(carried)), point[0], point[1]))
        carried = 0.0
    return path


def time_keys(keys, rng=None) -> list:
    """*keys* (ime.plan_line's) with their waits filled in (``ime.Key``): every key a dwell, a shifted one Shift's
    lead and lag, and after each the gap before the next -- a keystroke gap, which after a committed character or a
    typed one may grow by a thinking pause (``sample_thinking_pause_ms``), and before the key that commits a
    composition the look at its candidates. An insert has no key to hold."""
    keys = list(keys)
    out = []
    for position, key in enumerate(keys):
        following = keys[position + 1] if position + 1 < len(keys) else None
        if key.kind == ime.LETTER and following is not None and following.kind == ime.COMMIT:
            after = sample_candidates_ms(rng)
        else:
            after = sample_keystroke_ms(rng)
            if key.commit:
                after += sample_thinking_pause_ms(key.commit[-1], rng)
        out.append(key._replace(
            dwell=0 if key.kind == ime.INSERT else sample_key_dwell_ms(rng),
            lead=sample_modifier_ms(rng) if key.shift else 0,
            lag=sample_modifier_ms(rng) if key.shift else 0,
            after=after,
        ))
    return out


def sample_reading_ms(reply_length: int, rng=None) -> int:
    """Pause after opening a conversation, before typing into it."""
    return _wait(rng, _reading_mean(reply_length), _READING_SIGMA, _READING_MIN_MS, _READING_MAX_MS)


def sample_inter_line_ms(next_line_length: int, rng=None) -> int:
    """Pause between two messages of the same multi-line reply."""
    return _wait(rng, _inter_line_mean(next_line_length), _INTER_LINE_SIGMA, _INTER_LINE_MIN_MS,
                 _INTER_LINE_MAX_MS)


def _reading_mean(length: int) -> float:
    return float(_READING_BASE_MS + _READING_PER_CHAR_MS * max(0, length))


def _inter_line_mean(length: int) -> float:
    return float(_INTER_LINE_BASE_MS + _INTER_LINE_PER_CHAR_MS * max(0, length))


def _capped_mean(mean: float, sigma: float, low: int, high: int) -> float:
    """E[min(low + excess, high)]: what ``_wait`` averages to once its cap is counted, before the session's
    speed -- the excess log-normal with mean ``mean - low``, so below *mean* by what the cap trims."""
    def cdf(z):
        return 0.5 * (1 + math.erf(z / math.sqrt(2)))

    mu = _excess_mu(mean, sigma, low)
    reach = high - low
    b = (math.log(reach) - mu) / sigma
    return low + (mean - low) * cdf(b - sigma) + reach * (1 - cdf(b))


def _speed_mean() -> float:
    """What a session's speed averages to over sessions: log-uniform over ``_SPEED_RANGE``."""
    low, high = _SPEED_RANGE
    return low if low == high else (high - low) / math.log(high / low)


def _pause_chance(char: str) -> float:
    return _PAUSE_AFTER_PUNCTUATION_CHANCE if char and char in _PUNCTUATION else _PAUSE_MID_TEXT_CHANCE


def estimate_send_ms(lines, opens: bool = False) -> int:
    """How long a send of *lines* takes on average, in ms, from the samplers
    it waits out: each line's planned keys (ime.plan_line) as time_keys
    times them -- their dwell, Shift's lead and lag, the gaps and thinking
    pauses after them and the look at the candidates before each commit --,
    the beat before each Enter and Enter held, the gaps between lines, one
    click into the composer (a pointer's move of a typical length, the
    button held) and the pause before the first key, and when the
    conversation has to be opened first (*opens*) the click on its row and
    the reading pause; counting the rare hesitations and a session's speed
    at their means.

    What a host plans a deadline (a job's ``ttl_seconds``) and a rhythm with;
    computed here, beside the samplers, so the two cannot drift apart. Not
    included, because neither is measured on the live page: the time from
    each Enter to its bubble (at most 2.7 s, see outbound.py) and from a
    click to its panel.
    """
    lines = list(lines)
    if not lines:
        return 0

    def mean(m, sigma, low, high):
        return _capped_mean(m, sigma, low, high) * _speed_mean()

    keystroke = mean(_KEYSTROKE_MEAN_MS, _KEYSTROKE_SIGMA, _KEYSTROKE_MIN_MS, _KEYSTROKE_MAX_MS)
    pause = mean(_PAUSE_MEAN_MS, _PAUSE_SIGMA, _PAUSE_MIN_MS, _PAUSE_MAX_MS)
    hesitation = mean(_HESITATION_MEAN_MS, _HESITATION_SIGMA, _HESITATION_MIN_MS, _HESITATION_MAX_MS)
    pre_enter = mean(_PRE_ENTER_MEAN_MS, _PRE_ENTER_SIGMA, _PRE_ENTER_MIN_MS, _PRE_ENTER_MAX_MS) \
        + _HESITATION_PER_LINE * hesitation
    dwell = mean(_KEY_DWELL_MEAN_MS, _KEY_DWELL_SIGMA, _KEY_DWELL_MIN_MS, _KEY_DWELL_MAX_MS)
    modifier = mean(_MODIFIER_MEAN_MS, _MODIFIER_SIGMA, _MODIFIER_MIN_MS, _MODIFIER_MAX_MS)
    candidates = mean(_CANDIDATES_MEAN_MS, _CANDIDATES_SIGMA, _CANDIDATES_MIN_MS, _CANDIDATES_MAX_MS)
    click = (_FITTS_A_MS + _FITTS_B_MS * math.log2(1 + _TYPICAL_MOVE_PX / _TYPICAL_TARGET_PX)
             + mean(_SETTLE_MEAN_MS, _SETTLE_SIGMA, _SETTLE_MIN_MS, _SETTLE_MAX_MS)
             + mean(_CLICK_DWELL_MEAN_MS, _CLICK_DWELL_SIGMA, _CLICK_DWELL_MIN_MS, _CLICK_DWELL_MAX_MS))
    total = click + mean(_CLICK_TO_TYPE_MEAN_MS, _CLICK_TO_TYPE_SIGMA, _CLICK_TO_TYPE_MIN_MS, _CLICK_TO_TYPE_MAX_MS)

    def thinking(char):
        """What sample_thinking_pause_ms(char) averages to."""
        return _pause_chance(char) * pause + (_HESITATION_PER_WORD * hesitation if _ends_a_word(char) else 0.0)

    if opens:
        total += click + mean(_reading_mean(len("\n".join(lines))), _READING_SIGMA, _READING_MIN_MS,
                              _READING_MAX_MS)
    mode = ime.MODE_ZH
    for position, line in enumerate(lines):
        if position:
            total += mean(_inter_line_mean(len(line)), _INTER_LINE_SIGMA, _INTER_LINE_MIN_MS, _INTER_LINE_MAX_MS)
        shape, mode = ime.line_shape(line, mode)
        # Every pinyin letter is held; the last of each chunk is followed by the look at the candidates, the rest
        # by a keystroke gap. Each chunk's commit is a key like any other, after a Han character.
        total += shape.letters * dwell + (shape.letters - shape.chunks) * keystroke + shape.chunks * candidates
        total += shape.chunks * (dwell + keystroke + thinking("字"))
        for char, shift in shape.keys:
            total += dwell + keystroke + thinking(char) + (2 * modifier if shift else 0)
        total += shape.toggles * (dwell + keystroke)
        for text in shape.inserts:
            total += keystroke + thinking(text[-1])
        total += pre_enter + dwell
    return int(round(total))


def sample_tick_ms(min_seconds: float, max_seconds: float, rng=None) -> int:
    """The main loop's next sleep, in milliseconds.

    A fixed poll interval is a bot signature in its own right -- a person does
    not check their inbox every 2.000 seconds. Bounds swapped or non-positive
    are corrected rather than trusted, so a typo in config cannot turn the
    loop into a busy-wait against the live site.
    """
    r = _rng(rng)
    low = max(0.2, float(min_seconds))
    high = max(low, float(max_seconds))
    return int(r.uniform(low, high) * 1000)


def parse_daily_window(spec: Optional[str]) -> Optional[Tuple[int, int]]:
    """A daily window of time, ``"01:00-08:00"`` -> ``(60, 480)`` in minutes
    since midnight: the creator's active hours, a host's quiet hours.

    Empty or unset means "no window" and returns None. A *non-empty* but
    unparseable value raises ValueError instead of being silently ignored: the
    operator asked for a window, and quietly dropping it would have the
    client behave exactly as if it had never been configured. A caller
    validates this once at startup and refuses to run on a bad value, rather
    than discovering it at 3am.
    """
    if not spec or not str(spec).strip():
        return None
    text = str(spec).strip()
    try:
        start_text, end_text = text.split("-")
        start = _parse_hhmm(start_text)
        end = _parse_hhmm(end_text)
    except ValueError:
        raise ValueError(f"a daily window must look like '01:00-08:00', got {spec!r}")
    return (start, end)


def _parse_hhmm(text: str) -> int:
    hours_text, minutes_text = text.strip().split(":")
    hours = int(hours_text)
    minutes = int(minutes_text)
    if not (0 <= hours < 24 and 0 <= minutes < 60):
        raise ValueError(f"not a valid time of day: {text!r}")
    return hours * 60 + minutes


def in_daily_window(minutes_since_midnight: int, window: Optional[Tuple[int, int]]) -> bool:
    """Is *minutes_since_midnight* inside *window*?

    Handles a window that wraps past midnight (``23:00-07:00``), which is the
    normal shape for a sleep schedule. A window whose ends are equal is
    treated as empty, not as "all day"; so is no window.
    """
    if window is None:
        return False
    start, end = window
    now = minutes_since_midnight % _MINUTES_PER_DAY
    if start == end:
        return False
    if start < end:
        return start <= now < end
    return now >= start or now < end


class SendBudget:
    """Rolling per-hour and per-day caps on outbound messages.

    A digital avatar that answers every fan instantly, around the clock, is
    not behaving like the person it stands in for -- the volume and the
    tirelessness are both signals independent of any per-keystroke timing.

    State is a single deque of send timestamps; the caller injects ``now``
    (epoch seconds) on every call, so the whole class is testable without
    sleeping or patching the clock. A cap of zero or less blocks sending
    entirely rather than meaning "unlimited": a quota accidentally set to 0
    should stop the avatar, never uncork it.
    """

    def __init__(self, max_per_hour: int, max_per_day: int):
        self.max_per_hour = int(max_per_hour)
        self.max_per_day = int(max_per_day)
        self._sent = deque()

    def _prune(self, now: float) -> None:
        cutoff = now - _SECONDS_PER_DAY
        while self._sent and self._sent[0] <= cutoff:
            self._sent.popleft()

    def allow(self, now: float) -> bool:
        """Is there room to send one more message right now?"""
        if self.max_per_hour <= 0 or self.max_per_day <= 0:
            return False
        self._prune(now)
        if len(self._sent) >= self.max_per_day:
            return False
        hour_cutoff = now - _SECONDS_PER_HOUR
        recent = sum(1 for stamp in self._sent if stamp > hour_cutoff)
        return recent < self.max_per_hour

    def record(self, now: float) -> None:
        """Count one message as sent."""
        self._prune(now)
        self._sent.append(now)
