"""Running physiology as pure functions: VDOT, pace and HR zones, training load, heat."""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

ACWR_WARNING = 1.3
WEEKLY_INCREASE_WARNING = 0.10
EASY_SHARE_TARGET = 0.80

MARATHON_METERS = 42195.0

# Fractions of VDOT, calibrated against Daniels' pace tables.
_EASY_FAST = 0.70
_EASY_SLOW = 0.62
_THRESHOLD = 0.88
_INTERVAL = 0.975
_REPETITION = 1.05
_POINT_PACE_SPREAD_SECONDS = 3

_MAX_RACE_MINUTES = 1000.0
_BISECTION_STEPS = 60


class Sex(StrEnum):
    MALE = "male"
    FEMALE = "female"


@dataclass(frozen=True)
class PaceRange:
    """Seconds per km. `fast` is the smaller number."""

    fast: int
    slow: int

    @property
    def middle(self) -> float:
        return (self.fast + self.slow) / 2


@dataclass(frozen=True)
class PaceZones:
    easy: PaceRange
    marathon: PaceRange
    threshold: PaceRange
    interval: PaceRange
    repetition: PaceRange


@dataclass(frozen=True)
class HrZone:
    number: int
    low_bpm: int
    high_bpm: int


def _vo2_at_velocity(meters_per_minute: float) -> float:
    v = meters_per_minute
    return -4.60 + 0.182258 * v + 0.000104 * v * v


def _velocity_at_vo2(vo2: float) -> float:
    a, b, c = 0.000104, 0.182258, -4.60 - vo2
    return (-b + math.sqrt(b * b - 4 * a * c)) / (2 * a)


def _sustainable_fraction(minutes: float) -> float:
    return (
        0.8 + 0.1894393 * math.exp(-0.012778 * minutes) + 0.2989558 * math.exp(-0.1932605 * minutes)
    )


def vdot_from_race(distance_meters: float, duration_seconds: float) -> float:
    """Daniels-Gilbert VDOT from a race result."""
    if distance_meters <= 0 or duration_seconds <= 0:
        raise ValueError("distance and duration must be positive")
    minutes = duration_seconds / 60
    return _vo2_at_velocity(distance_meters / minutes) / _sustainable_fraction(minutes)


def predict_race_seconds(vdot: float, distance_meters: float) -> float:
    """Equivalent race time for a VDOT, found by bisection on the VDOT formula."""
    if vdot <= 0 or distance_meters <= 0:
        raise ValueError("vdot and distance must be positive")
    fast, slow = 0.5, _MAX_RACE_MINUTES
    for _ in range(_BISECTION_STEPS):
        middle = (fast + slow) / 2
        if vdot_from_race(distance_meters, middle * 60) > vdot:
            fast = middle
        else:
            slow = middle
    return (fast + slow) / 2 * 60


def _pace_at_fraction(vdot: float, fraction: float) -> int:
    return round(60_000 / _velocity_at_vo2(vdot * fraction))


def _point_range(pace: int) -> PaceRange:
    return PaceRange(pace - _POINT_PACE_SPREAD_SECONDS, pace + _POINT_PACE_SPREAD_SECONDS)


def pace_zones(vdot: float) -> PaceZones:
    marathon = round(predict_race_seconds(vdot, MARATHON_METERS) / (MARATHON_METERS / 1000))
    return PaceZones(
        easy=PaceRange(_pace_at_fraction(vdot, _EASY_FAST), _pace_at_fraction(vdot, _EASY_SLOW)),
        marathon=_point_range(marathon),
        threshold=_point_range(_pace_at_fraction(vdot, _THRESHOLD)),
        interval=_point_range(_pace_at_fraction(vdot, _INTERVAL)),
        repetition=_point_range(_pace_at_fraction(vdot, _REPETITION)),
    )


def hr_zones_karvonen(max_hr: int, resting_hr: int) -> list[HrZone]:
    """Five zones from heart-rate reserve."""
    if not 0 < resting_hr < max_hr:
        raise ValueError("resting HR must be positive and below max HR")
    reserve = max_hr - resting_hr
    bounds = (0.50, 0.60, 0.70, 0.80, 0.90, 1.00)
    edges = [round(resting_hr + reserve * bound) for bound in bounds]
    return [HrZone(i + 1, edges[i], edges[i + 1]) for i in range(5)]


def hr_zones_lthr(lthr: int) -> list[HrZone]:
    """Five zones from lactate threshold HR (Friel's running percentages)."""
    if lthr <= 0:
        raise ValueError("LTHR must be positive")
    bounds = (0.70, 0.85, 0.90, 0.95, 1.00, 1.06)
    edges = [round(lthr * bound) for bound in bounds]
    return [HrZone(i + 1, edges[i], edges[i + 1]) for i in range(5)]


def banister_trimp(
    duration_minutes: float, avg_hr: int, max_hr: int, resting_hr: int, sex: Sex
) -> float:
    """Banister TRIMP for one session. HR below resting counts as zero."""
    if not 0 < resting_hr < max_hr:
        raise ValueError("resting HR must be positive and below max HR")
    if duration_minutes < 0:
        raise ValueError("duration cannot be negative")
    ratio = min(max((avg_hr - resting_hr) / (max_hr - resting_hr), 0.0), 1.0)
    a, b = (0.64, 1.92) if sex is Sex.MALE else (0.86, 1.67)
    return duration_minutes * ratio * a * math.exp(b * ratio)


def acwr(daily_loads: Sequence[float]) -> float | None:
    """Rolling acute:chronic ratio, oldest day first. None without 28 days or chronic load."""
    if len(daily_loads) < 28:
        return None
    chronic = sum(daily_loads[-28:]) / 28
    if chronic == 0:
        return None
    return (sum(daily_loads[-7:]) / 7) / chronic


def is_acwr_high(value: float | None) -> bool:
    return value is not None and value > ACWR_WARNING


def weekly_increase(previous_km: float, current_km: float) -> float | None:
    """Fractional change in weekly volume; None when there is no previous volume."""
    if previous_km <= 0:
        return None
    return (current_km - previous_km) / previous_km


def is_increase_high(previous_km: float, current_km: float) -> bool:
    change = weekly_increase(previous_km, current_km)
    return change is not None and change > WEEKLY_INCREASE_WARNING


def easy_share(easy_minutes: float, hard_minutes: float) -> float | None:
    """Share of training time at low intensity, for the 80/20 check."""
    total = easy_minutes + hard_minutes
    return easy_minutes / total if total > 0 else None


def heat_slowdown_percent(temperature_c: float, humidity_percent: float) -> float:
    """Project heuristic, not a published formula: tune it against athlete data."""
    temperature_part = max(temperature_c - 15, 0) * 0.4
    humidity_part = max(humidity_percent - 60, 0) * 0.05 if temperature_c > 20 else 0.0
    return min(temperature_part + humidity_part, 15.0)


def adjust_pace_for_heat(pace_seconds: int, temperature_c: float, humidity_percent: float) -> int:
    slowdown = heat_slowdown_percent(temperature_c, humidity_percent)
    return round(pace_seconds * (1 + slowdown / 100))


def format_pace(seconds_per_km: float) -> str:
    total = round(seconds_per_km)
    return f"{total // 60}:{total % 60:02d}"


def format_duration(seconds: float) -> str:
    total = round(seconds)
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"
