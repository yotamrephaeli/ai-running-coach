"""Structured workout to .FIT workout file, using Garmin's official SDK.

The SDK's encoder silently drops subfield names such as `duration_distance`, so this
writes the base fields with raw scaled values, as defined in the FIT profile.
"""

from datetime import datetime
from typing import Any

from garmin_fit_sdk import Encoder, convert_datetime_to_timestamp

from coach.domain.workouts import HrTarget, PaceTarget, Repeat, Step, StepKind, Workout

_FILE_ID = 0
_WORKOUT = 26
_WORKOUT_STEP = 27

_DISTANCE_SCALE = 100  # centimeters
_TIME_SCALE = 1000  # milliseconds
_SPEED_SCALE = 1000  # mm/s
_HR_BPM_OFFSET = 100  # FIT stores 0-100 as percent, 100+ as bpm

_INTENSITY = {
    StepKind.WARMUP: "warmup",
    StepKind.RUN: "active",
    StepKind.INTERVAL: "interval",
    StepKind.RECOVERY: "recovery",
    StepKind.COOLDOWN: "cooldown",
}

# Watches may not render Hebrew, so file names stay ASCII.
_MAX_NAME_LENGTH = 32


def _duration_fields(step: Step) -> dict[str, Any]:
    if step.meters is not None:
        return {"duration_type": "distance", "duration_value": step.meters * _DISTANCE_SCALE}
    assert step.seconds is not None  # noqa: S101  # guaranteed by Step's validator
    return {"duration_type": "time", "duration_value": step.seconds * _TIME_SCALE}


def _speed(sec_per_km: int) -> int:
    return round(1000 / sec_per_km * _SPEED_SCALE)


def _target_fields(step: Step) -> dict[str, Any]:
    target = step.target
    if isinstance(target, PaceTarget):
        return {
            "target_type": "speed",
            "target_value": 0,
            "custom_target_value_low": _speed(target.slow_sec_per_km),
            "custom_target_value_high": _speed(target.fast_sec_per_km),
        }
    if isinstance(target, HrTarget):
        return {
            "target_type": "heart_rate",
            "target_value": 0,
            "custom_target_value_low": target.low_bpm + _HR_BPM_OFFSET,
            "custom_target_value_high": target.high_bpm + _HR_BPM_OFFSET,
        }
    return {"target_type": "open"}


def _step_message(index: int, step: Step) -> dict[str, Any]:
    return {
        "message_index": index,
        "intensity": _INTENSITY[step.kind],
        **_duration_fields(step),
        **_target_fields(step),
    }


def _workout_messages(workout: Workout) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    for item in workout.items:
        if isinstance(item, Repeat):
            first = len(messages)
            messages.extend(_step_message(len(messages) + i, s) for i, s in enumerate(item.steps))
            messages.append(
                {
                    "message_index": len(messages),
                    "duration_type": "repeat_until_steps_cmplt",
                    "duration_value": first,
                    "target_type": "open",
                    "target_value": item.count,
                }
            )
        else:
            messages.append(_step_message(len(messages), item))
    return messages


def workout_to_fit(workout: Workout, name: str, created_at: datetime) -> bytes:
    """`created_at` must be timezone-aware."""
    steps = _workout_messages(workout)
    encoder = Encoder()
    encoder.on_mesg(
        _FILE_ID,
        {
            "type": "workout",
            "manufacturer": "development",
            "product": 0,
            "serial_number": 1,
            "time_created": convert_datetime_to_timestamp(created_at),
        },
    )
    encoder.on_mesg(
        _WORKOUT,
        {
            "sport": "running",
            "num_valid_steps": len(steps),
            "wkt_name": ascii_name(name),
        },
    )
    for message in steps:
        encoder.on_mesg(_WORKOUT_STEP, message)
    data: bytes = encoder.close()
    return data


def ascii_name(name: str) -> str:
    cleaned = name.encode("ascii", "ignore").decode().strip()
    return (cleaned or "Workout")[:_MAX_NAME_LENGTH]
