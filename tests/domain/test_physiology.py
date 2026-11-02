import math
from itertools import pairwise

import pytest

from coach.domain import physiology as ph
from coach.domain.physiology import Sex


def mmss(minutes: int, seconds: int, hours: int = 0) -> int:
    return hours * 3600 + minutes * 60 + seconds


# Equivalent performances from Daniels' Running Formula tables.
DANIELS_TABLE = [
    (30, 5000, mmss(30, 40)),
    (40, 5000, mmss(24, 8)),
    (40, 10000, mmss(49, 51)),
    (40, 42195, mmss(49, 45, 3)),
    (50, 5000, mmss(19, 57)),
    (50, 10000, mmss(41, 21)),
    (50, 21097.5, mmss(31, 35, 1)),
    (50, 42195, mmss(10, 49, 3)),
    (60, 5000, mmss(17, 3)),
    (60, 42195, mmss(43, 25, 2)),
]


@pytest.mark.parametrize(("vdot", "meters", "seconds"), DANIELS_TABLE)
def test_vdot_matches_published_table(vdot, meters, seconds):
    assert ph.vdot_from_race(meters, seconds) == pytest.approx(vdot, abs=0.2)


@pytest.mark.parametrize(("vdot", "meters", "seconds"), DANIELS_TABLE)
def test_race_prediction_matches_published_table(vdot, meters, seconds):
    assert ph.predict_race_seconds(vdot, meters) == pytest.approx(seconds, rel=0.005)


def test_prediction_inverts_vdot():
    vdot = ph.vdot_from_race(10000, mmss(47, 30))
    assert ph.predict_race_seconds(vdot, 10000) == pytest.approx(mmss(47, 30), abs=0.5)


@pytest.mark.parametrize(("meters", "seconds"), [(0, 100), (100, 0), (-1, 100)])
def test_vdot_rejects_invalid_input(meters, seconds):
    with pytest.raises(ValueError):
        ph.vdot_from_race(meters, seconds)


def test_prediction_rejects_invalid_input():
    with pytest.raises(ValueError):
        ph.predict_race_seconds(0, 5000)


def test_pace_zones_match_table_for_vdot_50():
    zones = ph.pace_zones(50)
    assert zones.threshold.middle == pytest.approx(mmss(4, 15), abs=3)
    assert zones.interval.middle == pytest.approx(mmss(3, 55), abs=3)
    assert zones.marathon.middle == pytest.approx(mmss(4, 31), abs=3)
    assert zones.easy.fast == pytest.approx(mmss(5, 6), abs=5)
    assert zones.easy.slow == pytest.approx(mmss(5, 39), abs=5)


@pytest.mark.parametrize("vdot", [30, 40, 50, 60, 70])
def test_zones_get_faster_with_intensity(vdot):
    z = ph.pace_zones(vdot)
    paces = [z.easy.fast, z.marathon.middle, z.threshold.middle, z.interval.middle]
    assert paces == sorted(paces, reverse=True)
    assert z.interval.middle > z.repetition.middle
    assert z.easy.fast < z.easy.slow


def test_higher_vdot_means_faster_threshold():
    assert ph.pace_zones(55).threshold.fast < ph.pace_zones(45).threshold.fast


def test_karvonen_zones():
    zones = ph.hr_zones_karvonen(190, 50)
    assert [(z.low_bpm, z.high_bpm) for z in zones] == [
        (120, 134),
        (134, 148),
        (148, 162),
        (162, 176),
        (176, 190),
    ]


def test_lthr_zones_are_contiguous():
    zones = ph.hr_zones_lthr(170)
    assert zones[1].low_bpm == round(170 * 0.85)
    assert zones[4].low_bpm == 170
    assert all(a.high_bpm == b.low_bpm for a, b in pairwise(zones))


@pytest.mark.parametrize(("max_hr", "resting"), [(190, 190), (100, 120), (190, 0)])
def test_karvonen_rejects_invalid_hr(max_hr, resting):
    with pytest.raises(ValueError):
        ph.hr_zones_karvonen(max_hr, resting)


def test_lthr_rejects_invalid_input():
    with pytest.raises(ValueError):
        ph.hr_zones_lthr(0)


def test_trimp_formula_male_and_female():
    assert ph.banister_trimp(30, 120, 190, 50, Sex.MALE) == pytest.approx(
        30 * 0.5 * 0.64 * math.exp(1.92 * 0.5)
    )
    assert ph.banister_trimp(30, 120, 190, 50, Sex.FEMALE) == pytest.approx(
        30 * 0.5 * 0.86 * math.exp(1.67 * 0.5)
    )


def test_trimp_clamps_heart_rate_range():
    assert ph.banister_trimp(30, 40, 190, 50, Sex.MALE) == 0
    capped = ph.banister_trimp(30, 190, 190, 50, Sex.MALE)
    assert ph.banister_trimp(30, 220, 190, 50, Sex.MALE) == capped


def test_trimp_rejects_invalid_input():
    with pytest.raises(ValueError):
        ph.banister_trimp(-1, 120, 190, 50, Sex.MALE)
    with pytest.raises(ValueError):
        ph.banister_trimp(30, 120, 50, 190, Sex.MALE)


def test_acwr_needs_28_days():
    assert ph.acwr([10.0] * 27) is None
    assert ph.acwr([0.0] * 28) is None


def test_acwr_steady_load_is_one():
    assert ph.acwr([10.0] * 28) == pytest.approx(1.0)


def test_acwr_spike_is_flagged():
    value = ph.acwr([10.0] * 21 + [30.0] * 7)
    assert value == pytest.approx(30 / 15)
    assert ph.is_acwr_high(value)
    assert not ph.is_acwr_high(1.3)
    assert not ph.is_acwr_high(None)


def test_acwr_uses_latest_28_days_only():
    assert ph.acwr([999.0] * 10 + [10.0] * 28) == pytest.approx(1.0)


def test_weekly_increase():
    assert ph.weekly_increase(40, 44) == pytest.approx(0.10)
    assert ph.weekly_increase(0, 44) is None
    assert ph.is_increase_high(40, 45)
    assert not ph.is_increase_high(40, 43)
    assert not ph.is_increase_high(0, 40)


def test_easy_share():
    assert ph.easy_share(80, 20) == pytest.approx(0.8)
    assert ph.easy_share(0, 0) is None


def test_heat_is_neutral_when_cool_and_capped_when_extreme():
    assert ph.heat_slowdown_percent(12, 90) == 0
    assert ph.heat_slowdown_percent(60, 100) == 15


def test_humidity_only_matters_when_warm():
    assert ph.heat_slowdown_percent(18, 90) == ph.heat_slowdown_percent(18, 50)
    assert ph.heat_slowdown_percent(30, 90) > ph.heat_slowdown_percent(30, 50)


def test_adjust_pace_for_heat_slows_down():
    assert ph.adjust_pace_for_heat(300, 12, 50) == 300
    assert ph.adjust_pace_for_heat(300, 30, 50) == 318


def test_format_pace_rolls_rounding_over():
    assert ph.format_pace(310) == "5:10"
    assert ph.format_pace(299.6) == "5:00"


def test_format_duration():
    assert ph.format_duration(754) == "12:34"
    assert ph.format_duration(3725) == "1:02:05"
