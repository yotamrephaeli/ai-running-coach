import pytest
from pydantic import ValidationError

from coach.domain.physiology import pace_zones
from coach.domain.workouts import (
    HrTarget,
    PaceTarget,
    Repeat,
    Step,
    StepKind,
    Workout,
    WorkoutKind,
    easy_run,
    interval_session,
    long_run,
    race,
    tempo_run,
)

ZONES = pace_zones(50)
PACE = 300.0


def test_step_needs_exactly_one_duration():
    with pytest.raises(ValidationError):
        Step(kind=StepKind.RUN)
    with pytest.raises(ValidationError):
        Step(kind=StepKind.RUN, meters=100, seconds=60)


def test_targets_reject_reversed_ranges():
    with pytest.raises(ValidationError):
        PaceTarget(fast_sec_per_km=320, slow_sec_per_km=300)
    with pytest.raises(ValidationError):
        HrTarget(low_bpm=160, high_bpm=150)


def test_repeat_needs_two_rounds_and_steps():
    step = Step(kind=StepKind.INTERVAL, meters=400)
    with pytest.raises(ValidationError):
        Repeat(count=1, steps=(step,))
    with pytest.raises(ValidationError):
        Repeat(count=4, steps=())


def test_workout_needs_items():
    with pytest.raises(ValidationError):
        Workout(kind=WorkoutKind.EASY, items=())


def test_interval_session_structure_and_distance():
    workout = interval_session(2, 6, 800, 400, 2, ZONES)
    assert len(workout.flat_steps()) == 14
    assert workout.total_meters(PACE) == 2000 + 6 * 1200 + 2000
    assert workout.work_meters(PACE) == 6 * 800


def test_tempo_targets_threshold_pace():
    workout = tempo_run(2, 6, 2, ZONES)
    tempo = workout.flat_steps()[1]
    assert tempo.target.fast_sec_per_km == ZONES.threshold.fast
    assert workout.work_meters(PACE) == 6000


def test_easy_runs_have_no_work_distance():
    assert easy_run(8, ZONES).work_meters(PACE) == 0
    assert long_run(20, ZONES).kind is WorkoutKind.LONG
    assert long_run(20, ZONES).work_meters(PACE) == 0


def test_total_seconds_uses_step_pace():
    target = PaceTarget(fast_sec_per_km=300, slow_sec_per_km=300)
    workout = Workout(
        kind=WorkoutKind.EASY, items=(Step(kind=StepKind.RUN, meters=1000, target=target),)
    )
    assert workout.total_seconds(999) == 300


def test_time_step_uses_default_pace_without_pace_target():
    workout = Workout(
        kind=WorkoutKind.EASY,
        items=(Step(kind=StepKind.RUN, seconds=600, target=HrTarget(low_bpm=120, high_bpm=140)),),
    )
    assert workout.total_seconds(PACE) == 600
    assert workout.total_meters(PACE) == 2000


def test_race_is_single_step_at_race_pace():
    workout = race(10000, 280)
    assert workout.total_seconds(PACE) == 2800
    assert workout.work_meters(PACE) == 10000


def test_json_round_trip_preserves_workout():
    workout = interval_session(2, 5, 1000, 400, 2, ZONES)
    assert Workout.model_validate(workout.model_dump(mode="json")) == workout
