from datetime import UTC, datetime

import pytest
from garmin_fit_sdk import Decoder, Stream

from coach.domain.physiology import pace_zones
from coach.domain.workouts import (
    HrTarget,
    Repeat,
    Step,
    StepKind,
    Workout,
    WorkoutKind,
    easy_run,
    interval_session,
    tempo_run,
)
from coach.integrations.garmin.fit_export import ascii_name, workout_to_fit

CREATED = datetime(2027, 1, 3, 6, 0, tzinfo=UTC)
ZONES = pace_zones(50)


def decode(data: bytes) -> dict:
    assert Decoder(Stream.from_byte_array(bytearray(data))).check_integrity()
    messages, errors = Decoder(Stream.from_byte_array(bytearray(data))).read()
    assert errors == []
    return messages


def steps_of(workout: Workout) -> list[dict]:
    return decode(workout_to_fit(workout, "Test", CREATED))["workout_step_mesgs"]


def test_file_is_a_running_workout():
    messages = decode(workout_to_fit(easy_run(8, ZONES), "Easy 8K", CREATED))
    file_id = messages["file_id_mesgs"][0]
    workout = messages["workout_mesgs"][0]
    assert file_id["type"] == "workout"
    assert file_id["time_created"] == CREATED
    assert workout["sport"] == "running"
    assert workout["wkt_name"] == "Easy 8K"
    assert workout["num_valid_steps"] == 1


def test_distance_and_pace_survive_round_trip():
    step = steps_of(easy_run(8, ZONES))[0]
    assert step["duration_type"] == "distance"
    assert step["duration_distance"] == pytest.approx(8000)
    assert step["target_type"] == "speed"
    assert step["custom_target_speed_low"] == pytest.approx(1000 / ZONES.easy.slow, abs=0.001)
    assert step["custom_target_speed_high"] == pytest.approx(1000 / ZONES.easy.fast, abs=0.001)


def test_step_intensities():
    steps = steps_of(tempo_run(2, 6, 2, ZONES))
    assert [s["intensity"] for s in steps] == ["warmup", "active", "cooldown"]


def test_repeat_block_points_back_to_its_first_step():
    steps = steps_of(interval_session(2, 6, 800, 400, 2, ZONES))
    assert len(steps) == 5
    assert [s["intensity"] for s in steps[1:3]] == ["interval", "recovery"]
    repeat = steps[3]
    assert repeat["duration_type"] == "repeat_until_steps_cmplt"
    assert repeat["duration_step"] == 1
    assert repeat["repeat_steps"] == 6
    assert steps[4]["message_index"] == 4
    assert steps[4]["intensity"] == "cooldown"


def test_time_step_with_heart_rate_target():
    step = Step(
        kind=StepKind.RUN,
        seconds=1200,
        target=HrTarget(low_bpm=140, high_bpm=155),
    )
    decoded = steps_of(Workout(kind=WorkoutKind.EASY, items=(step,)))[0]
    assert decoded["duration_time"] == pytest.approx(1200)
    assert decoded["target_type"] == "heart_rate"
    assert decoded["custom_target_heart_rate_low"] == 240  # FIT encodes bpm + 100
    assert decoded["custom_target_heart_rate_high"] == 255


def test_step_without_target_is_open():
    step = Step(kind=StepKind.RUN, meters=1000)
    decoded = steps_of(Workout(kind=WorkoutKind.EASY, items=(step,)))[0]
    assert decoded["target_type"] == "open"


def test_repeat_with_three_inner_steps():
    inner = (
        Step(kind=StepKind.INTERVAL, meters=400),
        Step(kind=StepKind.RECOVERY, meters=200),
        Step(kind=StepKind.INTERVAL, meters=200),
    )
    workout = Workout(kind=WorkoutKind.INTERVALS, items=(Repeat(count=3, steps=inner),))
    steps = steps_of(workout)
    assert len(steps) == 4
    assert steps[3]["duration_step"] == 0


def test_names_are_ascii_and_bounded():
    assert ascii_name("אינטרוולים") == "Workout"
    assert ascii_name("Tempo אימון") == "Tempo"
    assert len(ascii_name("x" * 100)) == 32
