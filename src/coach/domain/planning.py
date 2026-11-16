"""Periodized plan generation as a pure function of the athlete's inputs."""

import math
from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum

from coach.domain.physiology import (
    PaceZones,
    is_increase_high,
    pace_zones,
    predict_race_seconds,
)
from coach.domain.workouts import (
    Workout,
    easy_run,
    interval_session,
    long_run,
    race,
    tempo_run,
)

MIN_WEEKS = 4
MAX_WEEKS = 52
MIN_DAYS_PER_WEEK = 3
MIN_WEEKLY_KM = 10.0
MIN_EASY_KM = 3.0
RECOVERY_EVERY_WEEKS = 4
RECOVERY_FACTOR = 0.8
WEEKLY_PROGRESSION = 1.10
PROGRESSION_ROUNDING_KM = 0.01  # steps are whole meters, so totals can drift slightly
LONG_RUN_SHARE = 0.30
MAX_LONG_RUN_SECONDS = 3 * 3600  # coaching practice: about 2.5-3 hours at most (playbook §3)
THRESHOLD_SHARE = 0.10
INTERVAL_SHARE = 0.08
WARMUP_KM = 2.0
COOLDOWN_KM = 2.0
MAX_TAPER_EASY_KM = 8.0
HOT_MONTHS = frozenset({6, 7, 8, 9})


class PlanError(ValueError):
    """Inputs can't produce a safe plan. `code` is stable for translation."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class RaceDistance(StrEnum):
    K5 = "5k"
    K10 = "10k"
    HALF = "half"
    MARATHON = "marathon"


class Phase(StrEnum):
    BASE = "base"
    BUILD = "build"
    PEAK = "peak"
    TAPER = "taper"


@dataclass(frozen=True)
class RaceSpec:
    meters: float
    taper: tuple[float, ...]  # fraction of peak volume per taper week
    long_cap_km: float
    peak_cap_km: float


RACE_SPECS = {
    RaceDistance.K5: RaceSpec(5000, (0.6,), 15, 50),
    RaceDistance.K10: RaceSpec(10000, (0.6,), 18, 60),
    RaceDistance.HALF: RaceSpec(21097.5, (0.7, 0.5), 22, 70),
    # Two weeks, volume down about 40% then 55%, intensity kept: Bosquet 2007 (playbook §5).
    RaceDistance.MARATHON: RaceSpec(42195, (0.6, 0.45), 32, 90),
}


@dataclass(frozen=True)
class PlanRequest:
    start_date: date
    race_date: date
    distance: RaceDistance
    vdot: float
    current_weekly_km: float
    available_days: frozenset[int]  # 0 = Sunday ... 6 = Saturday
    long_run_day: int | None = None


@dataclass(frozen=True)
class PlannedDay:
    day: date
    workout: Workout


@dataclass(frozen=True)
class PlanWeek:
    start: date
    phase: Phase
    is_recovery: bool
    target_km: float
    days: tuple[PlannedDay, ...]
    hot_season: bool

    def planned_km(self, default_sec_per_km: float) -> float:
        """Training volume, leaving the race itself out."""
        meters = sum(
            d.workout.total_meters(default_sec_per_km)
            for d in self.days
            if d.workout.kind != "race"
        )
        return meters / 1000


@dataclass(frozen=True)
class TrainingPlanDraft:
    request: PlanRequest
    zones: PaceZones
    weeks: tuple[PlanWeek, ...]


def weekday_index(day: date) -> int:
    """Israeli week: Sunday is 0."""
    return (day.weekday() + 1) % 7


def week_start(day: date) -> date:
    return day - timedelta(days=weekday_index(day))


def first_sunday_on_or_after(day: date) -> date:
    return day + timedelta(days=(7 - weekday_index(day)) % 7)


def _round_half_km(km: float) -> float:
    return round(km * 2) / 2


def phase_for_week(index: int, training_weeks: int) -> Phase:
    """Split pre-taper weeks: about 40% base, 35% build, the rest peak."""
    base = math.ceil(training_weeks * 0.40)
    build = round(training_weeks * 0.35)
    if index < base:
        return Phase.BASE
    return Phase.BUILD if index < base + build else Phase.PEAK


def volume_progression(weeks: int, start_km: float, cap_km: float) -> list[tuple[float, bool]]:
    """(km, is_recovery) per week. Every 4th week recovers; then volume resumes where it was."""
    level = max(start_km, MIN_WEEKLY_KM)
    cap = max(cap_km, level)
    result: list[tuple[float, bool]] = []
    for index in range(weeks):
        if (index + 1) % RECOVERY_EVERY_WEEKS == 0:
            result.append((level * RECOVERY_FACTOR, True))
            continue
        if result and not result[-1][1]:
            level = min(level * WEEKLY_PROGRESSION, cap)
        result.append((level, False))
    return result


def _circular_distance(a: int, b: int) -> int:
    return min((a - b) % 7, (b - a) % 7)


def assign_days(
    available: frozenset[int], long_day: int, quality_count: int
) -> tuple[list[int], list[int]]:
    """Quality days as far as possible from the long run and each other, then easy days."""
    remaining = sorted(available - {long_day})
    taken = [long_day]
    quality: list[int] = []
    for _ in range(min(quality_count, len(remaining))):
        best = max(remaining, key=lambda d: (min(_circular_distance(d, t) for t in taken), -d))
        remaining.remove(best)
        quality.append(best)
        taken.append(best)
    return quality, remaining


def _quality_count(phase: Phase, days_per_week: int, is_recovery: bool) -> int:
    if is_recovery:
        return 0
    if phase is Phase.BASE or phase is Phase.TAPER:
        return 1 if days_per_week >= 4 else 0
    return 2 if days_per_week >= 5 else 1


def _tempo(weekly_km: float, zones: PaceZones) -> Workout:
    tempo_km = _round_half_km(min(max(weekly_km * THRESHOLD_SHARE, 2.0), 10.0))
    return tempo_run(WARMUP_KM, tempo_km, COOLDOWN_KM, zones)


def _intervals(weekly_km: float, zones: PaceZones) -> Workout:
    work_km = min(max(weekly_km * INTERVAL_SHARE, 2.4), 8.0)
    rep_meters = 800 if work_km < 5 else 1000
    count = max(int(work_km * 1000 / rep_meters), 3)
    return interval_session(WARMUP_KM, count, rep_meters, 400, COOLDOWN_KM, zones)


def _quality_workouts(
    phase: Phase, count: int, weekly_km: float, zones: PaceZones
) -> list[Workout]:
    if phase in (Phase.BASE, Phase.TAPER):
        order = [_tempo(weekly_km, zones)]
    else:
        order = [_intervals(weekly_km, zones), _tempo(weekly_km, zones)]
    return order[:count]


def _build_training_week(
    start: date,
    phase: Phase,
    is_recovery: bool,
    target_km: float,
    request: PlanRequest,
    long_day: int,
    zones: PaceZones,
) -> PlanWeek:
    spec = RACE_SPECS[request.distance]
    pace = zones.easy.middle
    # Capped by distance and by time, so slower runners don't run far beyond 3 hours.
    time_cap_km = MAX_LONG_RUN_SECONDS / zones.easy.middle
    long_km = _round_half_km(min(target_km * LONG_RUN_SHARE, spec.long_cap_km, time_cap_km))
    days_per_week = len(request.available_days)
    wanted = _quality_count(phase, days_per_week, is_recovery)
    quality_days, easy_days = assign_days(request.available_days, long_day, wanted)
    quality = _quality_workouts(phase, len(quality_days), target_km, zones)

    # Volume too low for a quality session plus easy runs: keep it all easy.
    quality_km = sum(w.total_meters(pace) for w in quality) / 1000
    if target_km - long_km - quality_km < MIN_EASY_KM:
        easy_days = sorted(easy_days + quality_days)
        quality_days, quality, quality_km = [], [], 0.0

    remainder = max(target_km - long_km - quality_km, 0.0)
    easy_count = min(len(easy_days), int(remainder // MIN_EASY_KM))
    chosen_easy = easy_days[:easy_count]
    schedule = {long_day: long_run(long_km, zones), **dict(zip(quality_days, quality, strict=True))}
    if chosen_easy:
        # Not rounded: easy runs absorb the remainder so the week hits its target exactly.
        easy_km = remainder / len(chosen_easy)
        schedule |= {day: easy_run(easy_km, zones) for day in chosen_easy}
    days = tuple(
        PlannedDay(start + timedelta(days=index), schedule[index]) for index in sorted(schedule)
    )
    return _week(start, phase, is_recovery, target_km, days)


def _build_race_week(
    start: date, target_km: float, request: PlanRequest, zones: PaceZones
) -> PlanWeek:
    spec = RACE_SPECS[request.distance]
    race_seconds = predict_race_seconds(request.vdot, spec.meters)
    race_pace = round(race_seconds / (spec.meters / 1000))
    race_index = weekday_index(request.race_date)
    # The day before the race stays free.
    days_before = sorted(d for d in request.available_days if d < race_index - 1)
    planned: list[PlannedDay] = []
    if days_before:
        easy_km = _round_half_km(min(target_km / len(days_before), MAX_TAPER_EASY_KM))
        if easy_km >= MIN_EASY_KM:
            planned = [
                PlannedDay(start + timedelta(days=d), easy_run(easy_km, zones)) for d in days_before
            ]
    planned.append(PlannedDay(request.race_date, race(spec.meters, race_pace)))
    return _week(start, Phase.TAPER, False, target_km, tuple(planned))


def _week(
    start: date, phase: Phase, is_recovery: bool, target_km: float, days: tuple[PlannedDay, ...]
) -> PlanWeek:
    hot = any((start + timedelta(days=i)).month in HOT_MONTHS for i in range(7))
    return PlanWeek(start, phase, is_recovery, target_km, days, hot)


def _validate(request: PlanRequest) -> tuple[date, int]:
    if not request.available_days <= frozenset(range(7)):
        raise PlanError("invalid_weekday")
    if len(request.available_days) < MIN_DAYS_PER_WEEK:
        raise PlanError("too_few_days")
    if request.vdot <= 0:
        raise PlanError("invalid_vdot")
    first = first_sunday_on_or_after(request.start_date)
    weeks = (week_start(request.race_date) - first).days // 7 + 1
    if weeks < MIN_WEEKS:
        raise PlanError("too_little_time")
    if weeks > MAX_WEEKS:
        raise PlanError("too_much_time")
    return first, weeks


def _long_day(request: PlanRequest) -> int:
    if request.long_run_day in request.available_days:
        assert request.long_run_day is not None  # noqa: S101  # membership proves it
        return request.long_run_day
    return max(request.available_days)


def generate_plan(request: PlanRequest) -> TrainingPlanDraft:
    first, total_weeks = _validate(request)
    spec = RACE_SPECS[request.distance]
    zones = pace_zones(request.vdot)
    long_day = _long_day(request)
    taper = spec.taper[-min(len(spec.taper), total_weeks - 1) :]
    training_weeks = total_weeks - len(taper)
    volumes = volume_progression(training_weeks, request.current_weekly_km, spec.peak_cap_km)
    peak_km = max(km for km, recovery in volumes if not recovery)

    weeks: list[PlanWeek] = []
    for index, (km, is_recovery) in enumerate(volumes):
        start = first + timedelta(weeks=index)
        phase = phase_for_week(index, training_weeks)
        weeks.append(_build_training_week(start, phase, is_recovery, km, request, long_day, zones))
    for offset, fraction in enumerate(taper):
        start = first + timedelta(weeks=training_weeks + offset)
        km = peak_km * fraction
        if offset == len(taper) - 1:
            weeks.append(_build_race_week(start, km, request, zones))
        else:
            weeks.append(
                _build_training_week(start, Phase.TAPER, False, km, request, long_day, zones)
            )
    return TrainingPlanDraft(request, zones, tuple(weeks))


def progression_warnings(draft: TrainingPlanDraft) -> list[date]:
    """Weeks rising more than 10% above the highest earlier non-recovery week."""
    pace = draft.zones.easy.middle
    highest = 0.0
    flagged: list[date] = []
    for week in draft.weeks:
        km = week.planned_km(pace)
        if highest and is_increase_high(highest, km - PROGRESSION_ROUNDING_KM):
            flagged.append(week.start)
        if not week.is_recovery:
            highest = max(highest, km)
    return flagged
