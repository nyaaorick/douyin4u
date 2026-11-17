# encoding:utf-8

"""Timing samplers and send quotas.

Every function under test is pure given an injected ``rng`` or ``now``, which
is the whole point of the module: the channel's anti-detection behaviour can
be pinned down here without a browser, a clock, or a single ``sleep``.

The assertions are about *bounds and shape*, not exact draws -- pinning an
exact millisecond from a seeded generator would just re-encode CPython's
Mersenne Twister into the test suite and break on any distribution tweak.
"""

import random
import threading

import pytest

from douyin4u import humanize
from douyin4u.humanize import (
    SendBudget,
    estimate_send_ms,
    in_daily_window,
    parse_daily_window,
    sample_inter_line_ms,
    sample_keystroke_ms,
    sample_pre_enter_ms,
    sample_reading_ms,
    sample_thinking_pause_ms,
    sample_tick_ms,
)

_HOUR = 3600
_DAY = 86400


# ------------------------------------------------------------- send estimate
def _sampled_send_ms(lines, opens, rng):
    """One send's sampled parts, the way outbound.py and the page wait them out: a click into the composer (and
    on the row, when the conversation is opened) and the pause before the first key, each line's planned keys as
    timed, the beat before Enter and Enter held."""
    from douyin4u import ime
    from douyin4u.humanize import (
        plan_pointer_path,
        sample_click_dwell_ms,
        sample_click_to_type_ms,
        sample_key_dwell_ms,
        sample_settle_ms,
        time_keys,
    )

    def click():
        path = plan_pointer_path((0, 0), (500, 0), 40, rng)
        return sum(wait for wait, _x, _y in path) + sample_settle_ms(rng) + sample_click_dwell_ms(rng)

    total = click() + sample_click_to_type_ms(rng)
    if opens:
        total += click() + sample_reading_ms(len("\n".join(lines)), rng)
    mode = ime.MODE_ZH
    for position, line in enumerate(lines):
        if position:
            total += sample_inter_line_ms(len(line), rng)
        keys, mode = ime.plan_line(line, mode, rng)
        total += sum(k.lead + k.dwell + k.lag + k.after for k in time_keys(keys, rng))
        total += sample_pre_enter_ms(rng) + sample_key_dwell_ms(rng)
    return total


@pytest.mark.parametrize("lines, opens", [
    (["你好呀，在的呢"], False),
    (["OK呀，3点见 bye", "哈哈😊好的"], False),
    (["你好呀，在的呢"], True),
    (["今天下午三点到，记得带上东西。"] * 3, False),
    (["今天下午三点到，记得带上东西。"] * 10, True),
])
def test_the_send_estimate_is_the_mean_of_the_parts_a_send_samples(lines, opens):
    """What a host plans a deadline and a rhythm with is computed from the
    samplers a send waits out, so a changed constant changes both."""
    rng = random.Random(11)
    runs = [_sampled_send_ms(lines, opens, rng) for _ in range(3000)]
    mean = sum(runs) / len(runs)

    assert abs(estimate_send_ms(lines, opens=opens) - mean) <= 0.03 * mean


def test_the_send_estimate_grows_with_each_line_and_with_opening_the_conversation():
    one, three = ["你好"], ["你好"] * 3
    assert estimate_send_ms(three) > estimate_send_ms(one) > 0
    assert estimate_send_ms(one, opens=True) > estimate_send_ms(one)
    assert estimate_send_ms([]) == 0


# ----------------------------------------------- timing distributions (S28)
S28 = "S28: timing is still independent clamped Gaussians, one fixed speed, no pause over 1.4 s"


@pytest.fixture
def session(monkeypatch):
    """This thread's own session, undone with the test (a session lives in the thread that started it)."""
    monkeypatch.setattr(humanize, "_session", threading.local(), raising=False)


def _skew(values):
    mean = sum(values) / len(values)
    spread = (sum((v - mean) ** 2 for v in values) / len(values)) ** 0.5
    return sum((v - mean) ** 3 for v in values) / len(values) / spread ** 3


def _typing_ms_per_char(text, runs, rng):
    """What typing *text* takes per character, keys held and spaced as a send waits them out."""
    from douyin4u import ime
    from douyin4u.humanize import time_keys

    total = 0
    for _ in range(runs):
        keys, _mode = ime.plan_line(text, ime.MODE_ZH, rng)
        total += sum(k.lead + k.dwell + k.lag + k.after for k in time_keys(keys, rng))
    return total / (runs * len(text))


def test_typing_takes_about_as_long_per_character_as_it_did_before_the_reshaping():
    """The contract's latency numbers are written from these: ~0.84 s a Han character, ~0.23 s an ASCII one."""
    rng = random.Random(41)

    han = _typing_ms_per_char("今天下午三点到记得带上东西" * 4, 400, rng)
    ascii_ = _typing_ms_per_char("hello world see you at three ok" * 2, 400, rng)

    assert 0.9 * 840 <= han <= 1.1 * 840
    assert 0.9 * 230 <= ascii_ <= 1.1 * 230


@pytest.mark.parametrize("lines, opens, closed_s, open_s", [
    (["今天下午三点到！"], False, 8.4, 10.2),
    (["今天下午三点到，记得带上东西。"] * 3, False, 41, 43.5),
    (["今天下午三点到，记得带上东西。"] * 10, False, 137, 141),
])
def test_a_sends_median_stays_within_ten_percent_of_the_numbers_the_contract_quotes(lines, opens, closed_s, open_s):
    import statistics

    rng = random.Random(43)
    for opening, expected in ((False, closed_s), (True, open_s)):
        runs = [_sampled_send_ms(lines, opening, rng) for _ in range(600)]
        assert abs(statistics.median(runs) / 1000 - expected) <= 0.1 * expected


@pytest.mark.xfail(strict=True, reason=S28)
@pytest.mark.parametrize("name, sample", [
    ("keystroke gap", lambda rng: sample_keystroke_ms(rng)),
    ("key dwell", lambda rng: humanize.sample_key_dwell_ms(rng)),
    ("candidates look", lambda rng: humanize.sample_candidates_ms(rng)),
    ("click to type", lambda rng: humanize.sample_click_to_type_ms(rng)),
    ("reading pause", lambda rng: sample_reading_ms(15, rng)),
    ("inter-line gap", lambda rng: sample_inter_line_ms(15, rng)),
])
def test_a_gap_is_right_skewed_a_few_long_ones_and_many_short(name, sample):
    """Human gaps are log-normal: a Gaussian's two sides are the same, a hand's are not."""
    rng = random.Random(47)
    values = [sample(rng) for _ in range(20000)]

    assert _skew(values) > 0.3, name
    assert sorted(values)[len(values) // 2] < sum(values) / len(values)


@pytest.mark.xfail(strict=True, reason=S28)
def test_a_word_ends_in_a_hesitation_of_several_seconds_four_times_in_a_thousand():
    """A pause past anything the ordinary thinking pause reaches, with small probability after each word (a Han
    chunk's commit, a space, a clause's punctuation) and never in the middle of an English one."""
    rng = random.Random(53)
    ends = {char: [sample_thinking_pause_ms(char, rng) for _ in range(100000)] for char in "好 ，"}
    mid = [sample_thinking_pause_ms("a", rng) for _ in range(20000)]

    for char, values in ends.items():
        long = sorted(v for v in values if v > 1900)
        assert 320 <= len(long) <= 480, char
        assert 2500 <= long[len(long) // 2] <= 5500, char
    assert not [v for v in mid if v > 1900]


@pytest.mark.xfail(strict=True, reason=S28)
def test_a_line_may_wait_several_seconds_before_its_enter_three_times_in_a_hundred():
    rng = random.Random(59)
    values = [sample_pre_enter_ms(rng) for _ in range(20000)]
    long = sorted(v for v in values if v > 1900)

    assert 530 <= len(long) <= 670
    assert 2500 <= long[len(long) // 2] <= 5500


@pytest.mark.xfail(strict=True, reason=S28)
def test_a_session_has_a_speed_that_differs_from_the_next_sessions_and_holds_within_its_own(session):
    rng = random.Random(61)

    speeds = [humanize.start_session(rng) for _ in range(300)]
    assert all(0.85 <= speed <= 1.2 for speed in speeds)
    assert len(set(speeds)) > 250 and min(speeds) < 0.9 and max(speeds) > 1.15

    held = humanize.start_session(rng)
    for _ in range(200):
        sample_keystroke_ms(rng)
        sample_reading_ms(20, rng)
    assert humanize.session_speed() == held


@pytest.mark.xfail(strict=True, reason=S28)
def test_every_wait_is_scaled_by_the_sessions_speed(session):
    """Two sessions given the same draws differ by exactly their speeds: one fingerprint per session."""
    samplers = [
        lambda rng: sample_keystroke_ms(rng), lambda rng: humanize.sample_key_dwell_ms(rng),
        lambda rng: humanize.sample_modifier_ms(rng), lambda rng: humanize.sample_candidates_ms(rng),
        lambda rng: humanize.sample_click_dwell_ms(rng), lambda rng: humanize.sample_click_to_type_ms(rng),
        lambda rng: humanize.sample_settle_ms(rng), lambda rng: humanize.sample_voice_delay_ms(rng),
        lambda rng: humanize.sample_menu_pause_ms(rng), lambda rng: sample_pre_enter_ms(rng),
        lambda rng: sample_reading_ms(20, rng), lambda rng: sample_inter_line_ms(20, rng),
    ]
    speeds = []
    for seed in (101, 102):
        speeds.append(humanize.start_session(random.Random(seed)))
    slow, fast = sorted(speeds)
    assert fast / slow > 1.05

    values = {}
    for speed_name, seed in (("slow", 101), ("fast", 102)):
        humanize.start_session(random.Random(seed))
        values[speed_name] = [sample(random.Random(7)) for sample in samplers]

    scale = humanize.session_speed()  # the last session started: seed 102's
    assert scale == speeds[1]
    for low, high in zip(values["slow"], values["fast"]):
        assert abs(high / low - speeds[1] / speeds[0]) < 0.03


@pytest.mark.xfail(strict=True, reason=S28)
def test_a_session_belongs_to_the_thread_that_started_it(session):
    humanize.start_session(random.Random(5))
    seen = []

    def other():
        seen.append(humanize.session_speed())  # no session started here: the nominal speed
        seen.append(humanize.start_session(random.Random(6)))
        seen.append(humanize.session_speed())

    thread = threading.Thread(target=other)
    thread.start()
    thread.join()

    assert seen[0] == 1.0 and seen[1] == seen[2]
    assert humanize.session_speed() != seen[1]


# ------------------------------------------------------------------ keystrokes
def test_keystroke_delays_stay_inside_their_clamp():
    rng = random.Random(7)
    samples = [sample_keystroke_ms(rng) for _ in range(2000)]
    assert all(45 <= value <= 320 for value in samples)


def test_keystroke_delays_actually_vary():
    """The defect being fixed: a fixed 25ms delay is what the risk-control
    system had to look at. A sampler that returned one value would be no
    better than the constant it replaced."""
    rng = random.Random(7)
    samples = {sample_keystroke_ms(rng) for _ in range(200)}
    assert len(samples) > 50


def test_keystroke_delays_are_never_as_fast_as_the_old_fixed_value():
    rng = random.Random(11)
    assert min(sample_keystroke_ms(rng) for _ in range(2000)) > 25


# --------------------------------------------------------------- thinking gaps
def test_a_pause_is_much_likelier_after_punctuation_than_mid_text():
    """A uniform sprinkle of pauses would be its own unnatural signature --
    people pause when a clause closes."""
    rng = random.Random(3)
    after_punctuation = sum(1 for _ in range(4000) if sample_thinking_pause_ms("。", rng))
    rng = random.Random(3)
    mid_text = sum(1 for _ in range(4000) if sample_thinking_pause_ms("好", rng))

    assert after_punctuation > mid_text * 3


def test_a_thinking_pause_is_either_zero_or_a_real_pause():
    rng = random.Random(5)
    samples = [sample_thinking_pause_ms("，", rng) for _ in range(2000)]
    assert all(value == 0 or 180 <= value <= 1400 for value in samples)


def test_an_empty_previous_character_still_samples_without_raising():
    assert sample_thinking_pause_ms("", random.Random(1)) >= 0


# ------------------------------------------------------------------- pre-Enter
def test_pre_enter_delay_stays_inside_its_clamp():
    rng = random.Random(13)
    samples = [sample_pre_enter_ms(rng) for _ in range(2000)]
    assert all(150 <= value <= 1200 for value in samples)


# ------------------------------------------------------ dwell, points, paths (S27)


def test_a_key_or_a_button_is_held_down_for_a_sampled_dwell():
    from douyin4u.humanize import sample_click_dwell_ms, sample_key_dwell_ms

    rng = random.Random(17)
    keys = [sample_key_dwell_ms(rng) for _ in range(2000)]
    buttons = [sample_click_dwell_ms(rng) for _ in range(2000)]

    assert all(40 <= ms <= 200 for ms in keys) and len(set(keys)) > 50
    assert all(50 <= ms <= 250 for ms in buttons) and len(set(buttons)) > 50


def test_a_click_point_lies_inside_its_box_in_whole_pixels_and_spreads_around_the_centre():
    from douyin4u.humanize import sample_point_in

    rng = random.Random(19)
    box = {"x": 100.5, "y": 200.25, "width": 240, "height": 40}
    points = [sample_point_in(box, rng) for _ in range(2000)]

    assert all(isinstance(x, int) and isinstance(y, int) for x, y in points)
    assert all(101 <= x <= 340 and 201 <= y <= 240 for x, y in points)
    assert len(set(points)) > 500
    assert abs(sum(x for x, _ in points) / len(points) - 220.5) < 5


def test_a_pointer_path_reaches_its_target_in_curved_whole_pixel_steps_at_a_hands_speed():
    import math

    from douyin4u.humanize import plan_pointer_path

    rng = random.Random(23)
    for _ in range(200):
        path = plan_pointer_path((40, 60), (700, 420), 40, rng)
        points = [(x, y) for _wait, x, y in path]
        total = sum(wait for wait, _x, _y in path)

        assert len(path) >= 4 and points[-1] == (700, 420)
        assert all(isinstance(x, int) and isinstance(y, int) for x, y in points)
        assert 150 <= total <= 1500
        chord = math.dist((40, 60), (700, 420))
        off = max(abs(660 * (60 - y) - (40 - x) * 360) / chord for x, y in points)
        assert off >= 2


def test_a_short_pointer_move_takes_less_time_than_a_long_one():
    from douyin4u.humanize import plan_pointer_path

    rng = random.Random(29)
    short = sum(sum(w for w, _x, _y in plan_pointer_path((500, 500), (530, 510), 40, rng)) for _ in range(300))
    long = sum(sum(w for w, _x, _y in plan_pointer_path((0, 0), (1200, 700), 40, rng)) for _ in range(300))

    assert long > short * 1.5


def test_planned_keys_are_timed_a_letter_before_its_commit_with_a_look_at_the_candidates():
    from douyin4u import ime
    from douyin4u.humanize import time_keys

    rng = random.Random(31)
    keys = time_keys(ime.plan_line("你好呀，OK", "zh", rng)[0], rng)

    for key, nxt in zip(keys, keys[1:] + [None]):
        if key.kind == ime.INSERT:
            assert key.dwell == 0
            continue
        assert 40 <= key.dwell <= 200
        if key.kind == ime.LETTER and nxt is not None and nxt.kind == ime.COMMIT:
            assert key.after >= 120  # the candidates are read before the commit
        elif key.kind == ime.LETTER:
            assert 45 <= key.after <= 320
        assert (key.lead > 0 and key.lag > 0) == key.shift


# --------------------------------------------------------- length-scaled gaps
def test_reading_time_grows_with_a_longer_reply():
    short = [sample_reading_ms(5, random.Random(seed)) for seed in range(60)]
    long = [sample_reading_ms(200, random.Random(seed)) for seed in range(60)]
    assert sum(long) / len(long) > sum(short) / len(short)


def test_reading_time_is_capped_for_an_enormous_reply():
    assert sample_reading_ms(100000, random.Random(2)) <= 6000


def test_reading_time_has_a_floor_for_an_empty_reply():
    assert sample_reading_ms(0, random.Random(2)) >= 600


def test_a_negative_length_is_treated_as_empty_not_as_a_negative_delay():
    assert sample_reading_ms(-50, random.Random(2)) >= 600


def test_inter_line_gap_grows_with_the_next_lines_length():
    short = [sample_inter_line_ms(3, random.Random(seed)) for seed in range(60)]
    long = [sample_inter_line_ms(150, random.Random(seed)) for seed in range(60)]
    assert sum(long) / len(long) > sum(short) / len(short)


def test_inter_line_gap_stays_inside_its_clamp():
    rng = random.Random(17)
    samples = [sample_inter_line_ms(40, rng) for _ in range(500)]
    assert all(700 <= value <= 5000 for value in samples)


# ------------------------------------------------------------------ poll cadence
def test_tick_lands_between_the_configured_bounds():
    rng = random.Random(19)
    samples = [sample_tick_ms(2.0, 5.0, rng) for _ in range(500)]
    assert all(2000 <= value <= 5000 for value in samples)


def test_tick_varies_rather_than_polling_on_a_fixed_beat():
    rng = random.Random(19)
    samples = {sample_tick_ms(2.0, 5.0, rng) for _ in range(200)}
    assert len(samples) > 50


def test_swapped_bounds_do_not_produce_a_negative_or_inverted_window():
    rng = random.Random(23)
    samples = [sample_tick_ms(5.0, 2.0, rng) for _ in range(200)]
    assert all(value >= 5000 for value in samples)


def test_a_zero_tick_bound_cannot_turn_the_loop_into_a_busy_wait():
    """A config typo must not have the channel hammering the live site."""
    rng = random.Random(29)
    samples = [sample_tick_ms(0, 0, rng) for _ in range(200)]
    assert all(value >= 200 for value in samples)


# ---------------------------------------------------------------- daily window
def test_a_daily_window_parses_to_minutes_since_midnight():
    assert parse_daily_window("01:00-08:00") == (60, 480)


def test_an_unset_window_means_no_window():
    assert parse_daily_window("") is None
    assert parse_daily_window(None) is None
    assert parse_daily_window("   ") is None


@pytest.mark.parametrize("spec", ["01:00", "1pm-2pm", "25:00-08:00", "01:70-08:00", "01:00/08:00"])
def test_a_malformed_window_raises_rather_than_being_ignored(spec):
    """Silently dropping it would have the avatar replying all night exactly
    as if the operator had never configured anything."""
    with pytest.raises(ValueError):
        parse_daily_window(spec)


def test_a_time_inside_the_window_is_in_it():
    window = parse_daily_window("01:00-08:00")
    assert in_daily_window(3 * 60, window) is True


def test_a_time_outside_the_window_is_not_in_it():
    window = parse_daily_window("01:00-08:00")
    assert in_daily_window(12 * 60, window) is False


def test_the_window_boundaries_are_half_open():
    window = parse_daily_window("01:00-08:00")
    assert in_daily_window(60, window) is True
    assert in_daily_window(480, window) is False


def test_a_window_that_wraps_past_midnight_still_works():
    """The normal shape for a sleep schedule."""
    window = parse_daily_window("23:00-07:00")
    assert in_daily_window(23 * 60 + 30, window) is True
    assert in_daily_window(2 * 60, window) is True
    assert in_daily_window(12 * 60, window) is False


def test_a_window_with_equal_ends_is_empty_not_all_day():
    assert in_daily_window(5 * 60, (300, 300)) is False


def test_no_window_configured_holds_no_time():
    assert in_daily_window(3 * 60, None) is False


# ---------------------------------------------------------------- send budget
def test_a_fresh_budget_allows_a_send():
    assert SendBudget(max_per_hour=5, max_per_day=50).allow(1000.0) is True


def test_the_hourly_cap_blocks_the_next_send():
    budget = SendBudget(max_per_hour=3, max_per_day=50)
    for _ in range(3):
        budget.record(1000.0)
    assert budget.allow(1000.0) is False


def test_the_hourly_cap_frees_up_once_the_hour_has_rolled_past():
    budget = SendBudget(max_per_hour=3, max_per_day=50)
    for _ in range(3):
        budget.record(1000.0)
    assert budget.allow(1000.0 + _HOUR + 1) is True


def test_the_daily_cap_still_blocks_after_the_hour_rolls():
    budget = SendBudget(max_per_hour=100, max_per_day=5)
    for index in range(5):
        budget.record(1000.0 + index * _HOUR)
    assert budget.allow(1000.0 + 5 * _HOUR) is False


def test_the_daily_cap_frees_up_once_the_day_has_rolled_past():
    budget = SendBudget(max_per_hour=100, max_per_day=5)
    for index in range(5):
        budget.record(1000.0 + index)
    assert budget.allow(1000.0 + _DAY + 1) is True


@pytest.mark.parametrize("hourly,daily", [(0, 50), (50, 0), (-1, 50), (50, -1)])
def test_a_zero_or_negative_quota_blocks_sending_rather_than_meaning_unlimited(hourly, daily):
    """Fail closed: a quota accidentally set to 0 should stop the avatar,
    never uncork it."""
    assert SendBudget(max_per_hour=hourly, max_per_day=daily).allow(1000.0) is False


def test_old_timestamps_do_not_accumulate_forever():
    budget = SendBudget(max_per_hour=100, max_per_day=1000)
    for index in range(50):
        budget.record(1000.0 + index)
    budget.allow(1000.0 + 2 * _DAY)
    assert len(budget._sent) == 0
