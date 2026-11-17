from datetime import date, timedelta
from itertools import pairwise, product

import pytest

from coach.domain import planning as pl
from coach.domain.planning import Phase, PlanError, PlanRequest, RaceDistance
from coach.domain.workouts import WorkoutKind

SUNDAY = date(2027, 1, 3)
WEEKDAYS = frozenset({0, 2, 4, 5})


def request(**overrides) -> PlanRequest:
    values = {
        "start_date": SUNDAY,
        "race_date": SUNDAY + timedelta(weeks=16, days=5),
        "distance": RaceDistance.K10,
        "vdot": 45.0,
        "current_weekly_km": 35.0,
        "available_days": WEEKDAYS,
    }
    return PlanRequest(**{**values, **overrides})


def kinds(week: pl.PlanWeek) -> list[WorkoutKind]:
    return [d.workout.kind for d in week.days]


def test_week_starts_on_sunday():
    assert pl.weekday_index(SUNDAY) == 0
    assert pl.weekday_index(SUNDAY + timedelta(days=6)) == 6
    assert pl.week_start(SUNDAY + timedelta(days=3)) == SUNDAY
    assert pl.first_sunday_on_or_after(SUNDAY) == SUNDAY
    assert pl.first_sunday_on_or_after(SUNDAY + timedelta(days=1)) == SUNDAY + timedelta(days=7)


def test_phases_run_in_order():
    phases = [pl.phase_for_week(i, 12) for i in range(12)]
    assert phases == sorted(phases, key=[Phase.BASE, Phase.BUILD, Phase.PEAK].index)
    assert set(phases) == {Phase.BASE, Phase.BUILD, Phase.PEAK}


def test_every_fourth_week_is_recovery():
    volumes = pl.volume_progression(12, 40, 100)
    assert [i for i, (_, recovery) in enumerate(volumes) if recovery] == [3, 7, 11]


def test_progression_never_exceeds_ten_percent():
    volumes = pl.volume_progression(16, 40, 100)
    hard = [km for km, recovery in volumes if not recovery]
    assert all(b / a <= 1.1 + 1e-9 for a, b in pairwise(hard))


def test_progression_returns_to_level_after_recovery():
    volumes = pl.volume_progression(5, 40, 100)
    assert volumes[3] == pytest.approx((volumes[2][0] * 0.8, True))
    assert volumes[4][0] == pytest.approx(volumes[2][0])


def test_progression_respects_cap_and_existing_volume():
    assert max(km for km, _ in pl.volume_progression(30, 40, 50)) == 50
    assert max(km for km, _ in pl.volume_progression(10, 80, 50)) == 80


def test_low_starting_volume_uses_minimum():
    assert pl.volume_progression(1, 0, 50)[0][0] == pl.MIN_WEEKLY_KM


def test_assign_days_keeps_quality_away_from_long_run():
    quality, easy = pl.assign_days(frozenset({0, 1, 2, 3, 5}), 5, 2)
    assert len(quality) == 2
    assert all(pl._circular_distance(d, 5) >= 2 for d in quality)
    assert not set(quality) & set(easy)


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"available_days": frozenset({1, 2})}, "too_few_days"),
        ({"available_days": frozenset({1, 2, 9})}, "invalid_weekday"),
        ({"vdot": 0}, "invalid_vdot"),
        ({"race_date": SUNDAY + timedelta(days=10)}, "too_little_time"),
        ({"race_date": SUNDAY + timedelta(weeks=60)}, "too_much_time"),
    ],
)
def test_invalid_requests_raise_stable_codes(overrides, code):
    with pytest.raises(PlanError) as error:
        pl.generate_plan(request(**overrides))
    assert error.value.code == code


def test_plan_ends_on_race_day():
    plan = pl.generate_plan(request())
    last = plan.weeks[-1].days[-1]
    assert last.day == plan.request.race_date
    assert last.workout.kind is WorkoutKind.RACE
    assert last.workout.total_meters(300) == 10000


def test_day_before_race_is_free():
    plan = pl.generate_plan(request())
    race_date = plan.request.race_date
    assert all(d.day != race_date - timedelta(days=1) for d in plan.weeks[-1].days)


def test_mid_week_start_begins_next_sunday():
    plan = pl.generate_plan(request(start_date=SUNDAY + timedelta(days=2)))
    assert plan.weeks[0].start == SUNDAY + timedelta(days=7)


def test_long_run_falls_on_requested_day():
    plan = pl.generate_plan(request(long_run_day=4))
    for week in plan.weeks[:-1]:
        long_days = [d.day for d in week.days if d.workout.kind is WorkoutKind.LONG]
        assert [pl.weekday_index(day) for day in long_days] == [4]


def test_unavailable_long_day_falls_back_to_last_available():
    plan = pl.generate_plan(request(long_run_day=1))
    first_long = next(d for d in plan.weeks[0].days if d.workout.kind is WorkoutKind.LONG)
    assert pl.weekday_index(first_long.day) == 5


def test_recovery_weeks_have_no_quality():
    plan = pl.generate_plan(request())
    recovery = [w for w in plan.weeks if w.is_recovery]
    assert recovery
    for week in recovery:
        assert not {WorkoutKind.TEMPO, WorkoutKind.INTERVALS} & set(kinds(week))


def test_three_day_runner_gets_no_base_quality():
    plan = pl.generate_plan(request(available_days=frozenset({0, 2, 5})))
    assert WorkoutKind.TEMPO not in kinds(plan.weeks[0])


def test_build_phase_has_intervals_with_five_days():
    plan = pl.generate_plan(request(available_days=frozenset({0, 1, 2, 4, 5})))
    build = next(w for w in plan.weeks if w.phase is Phase.BUILD and not w.is_recovery)
    assert {WorkoutKind.INTERVALS, WorkoutKind.TEMPO} <= set(kinds(build))


def test_very_low_volume_stays_easy():
    plan = pl.generate_plan(request(current_weekly_km=10))
    assert WorkoutKind.TEMPO not in kinds(plan.weeks[0])


def test_marathon_taper_steps_down():
    plan = pl.generate_plan(
        request(
            distance=RaceDistance.MARATHON,
            current_weekly_km=50,
            race_date=SUNDAY + timedelta(weeks=20, days=5),
        )
    )
    taper = plan.weeks[-2:]
    assert all(w.phase is Phase.TAPER for w in taper)
    assert plan.weeks[-3].phase is not Phase.TAPER  # two weeks, as in Bosquet 2007
    targets = [w.target_km for w in taper]
    assert targets == sorted(targets, reverse=True)
    peak = max(w.target_km for w in plan.weeks)
    assert 0.4 <= 1 - targets[-1] / peak <= 0.6


def test_taper_week_keeps_quality():
    plan = pl.generate_plan(
        request(
            distance=RaceDistance.MARATHON,
            current_weekly_km=50,
            available_days=frozenset({0, 1, 2, 4, 5}),
            race_date=SUNDAY + timedelta(weeks=20, days=5),
        )
    )
    assert WorkoutKind.TEMPO in kinds(plan.weeks[-2])


def test_long_runs_stay_under_three_hours_for_slower_runners():
    plan = pl.generate_plan(
        request(
            distance=RaceDistance.MARATHON,
            vdot=30.0,
            current_weekly_km=85,
            race_date=SUNDAY + timedelta(weeks=20, days=5),
        )
    )
    long_runs = [
        d.workout for w in plan.weeks for d in w.days if d.workout.kind is WorkoutKind.LONG
    ]
    assert long_runs
    longest = max(w.total_seconds(plan.zones.easy.middle) for w in long_runs)
    assert longest <= pl.MAX_LONG_RUN_SECONDS + 60  # rounding to half a km
    assert max(w.total_meters(plan.zones.easy.middle) for w in long_runs) < 32000


def test_hot_season_is_flagged():
    summer = date(2027, 6, 6)
    plan = pl.generate_plan(
        request(start_date=summer, race_date=summer + timedelta(weeks=8, days=5))
    )
    assert plan.weeks[0].hot_season
    assert not pl.generate_plan(request()).weeks[0].hot_season


def all_plans():
    distances = list(RaceDistance)
    volumes = [12.0, 25.0, 40.0, 60.0, 85.0]
    day_sets = [
        frozenset({0, 2, 5}),
        frozenset({0, 2, 4, 5}),
        frozenset({0, 1, 2, 3, 4}),
        frozenset(range(7)),
    ]
    lengths = [6, 10, 16, 24]
    for distance, km, days, weeks in product(distances, volumes, day_sets, lengths):
        race_day = SUNDAY + timedelta(weeks=weeks, days=5)
        yield pl.generate_plan(
            request(
                distance=distance,
                current_weekly_km=km,
                available_days=days,
                race_date=race_day,
            )
        )


def test_safety_properties_hold_across_many_athletes():
    count = 0
    for plan in all_plans():
        count += 1
        pace = plan.zones.easy.middle
        assert pl.progression_warnings(plan) == []
        for week in plan.weeks:
            assert len(week.days) >= 1
            days = [d.day for d in week.days]
            assert len(days) == len(set(days))
            assert all(week.start <= day < week.start + timedelta(days=7) for day in days)
            assert week.planned_km(pace) <= week.target_km + 2.0

            training = [d.workout for d in week.days if d.workout.kind != WorkoutKind.RACE]
            total = sum(w.total_meters(pace) for w in training)
            hard = sum(w.work_meters(pace) for w in training)
            if total:
                assert hard / total <= 0.30

        spec = pl.RACE_SPECS[plan.request.distance]
        for week in plan.weeks:
            for planned in week.days:
                if planned.workout.kind is WorkoutKind.LONG:
                    assert planned.workout.total_meters(pace) <= spec.long_cap_km * 1000
    assert count == 4 * 5 * 4 * 4


def test_generation_is_deterministic():
    assert pl.generate_plan(request()) == pl.generate_plan(request())
