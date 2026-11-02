"""Structured workout model and builders. Serializes to `planned_workouts.steps`."""

from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from coach.domain.physiology import PaceRange, PaceZones


class StepKind(StrEnum):
    WARMUP = "warmup"
    RUN = "run"
    INTERVAL = "interval"
    RECOVERY = "recovery"
    COOLDOWN = "cooldown"


class WorkoutKind(StrEnum):
    EASY = "easy"
    LONG = "long"
    TEMPO = "tempo"
    INTERVALS = "intervals"
    RACE = "race"


class PaceTarget(BaseModel):
    model_config = ConfigDict(frozen=True)

    type: Literal["pace"] = "pace"
    fast_sec_per_km: int = Field(gt=0)
    slow_sec_per_km: int = Field(gt=0)

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.fast_sec_per_km > self.slow_sec_per_km:
            raise ValueError("fast pace must not be slower than slow pace")
        return self


class HrTarget(BaseModel):
    model_config = ConfigDict(frozen=True)

    type: Literal["hr"] = "hr"
    low_bpm: int = Field(gt=0)
    high_bpm: int = Field(gt=0)

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.low_bpm > self.high_bpm:
            raise ValueError("low HR must not exceed high HR")
        return self


Target = Annotated[PaceTarget | HrTarget, Field(discriminator="type")]


class Step(BaseModel):
    """A step ends after either a distance or a time, never both."""

    model_config = ConfigDict(frozen=True)

    type: Literal["step"] = "step"
    kind: StepKind
    meters: int | None = Field(default=None, gt=0)
    seconds: int | None = Field(default=None, gt=0)
    target: Target | None = None

    @model_validator(mode="after")
    def _one_duration(self) -> Self:
        if (self.meters is None) == (self.seconds is None):
            raise ValueError("a step needs exactly one of meters or seconds")
        return self


class Repeat(BaseModel):
    model_config = ConfigDict(frozen=True)

    type: Literal["repeat"] = "repeat"
    count: int = Field(ge=2, le=50)
    steps: tuple[Step, ...] = Field(min_length=1)


Item = Annotated[Step | Repeat, Field(discriminator="type")]


class Workout(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: WorkoutKind
    items: tuple[Item, ...] = Field(min_length=1)

    def flat_steps(self) -> list[Step]:
        """Every step in execution order, with repeats expanded."""
        steps: list[Step] = []
        for item in self.items:
            if isinstance(item, Repeat):
                steps.extend(list(item.steps) * item.count)
            else:
                steps.append(item)
        return steps

    def total_meters(self, default_sec_per_km: float) -> float:
        return sum(_step_meters(step, default_sec_per_km) for step in self.flat_steps())

    def total_seconds(self, default_sec_per_km: float) -> float:
        return sum(_step_seconds(step, default_sec_per_km) for step in self.flat_steps())

    def work_meters(self, default_sec_per_km: float) -> float:
        """Distance at quality effort: threshold, interval or race work."""
        if self.kind in (WorkoutKind.EASY, WorkoutKind.LONG):
            return 0.0
        hard_kinds = (StepKind.RUN, StepKind.INTERVAL)
        return sum(
            _step_meters(step, default_sec_per_km)
            for step in self.flat_steps()
            if step.kind in hard_kinds
        )


def _step_pace(step: Step, default_sec_per_km: float) -> float:
    if isinstance(step.target, PaceTarget):
        return (step.target.fast_sec_per_km + step.target.slow_sec_per_km) / 2
    return default_sec_per_km


def _step_meters(step: Step, default_sec_per_km: float) -> float:
    if step.meters is not None:
        return float(step.meters)
    assert step.seconds is not None  # noqa: S101  # guaranteed by Step's validator
    return step.seconds / _step_pace(step, default_sec_per_km) * 1000


def _step_seconds(step: Step, default_sec_per_km: float) -> float:
    if step.seconds is not None:
        return float(step.seconds)
    assert step.meters is not None  # noqa: S101  # guaranteed by Step's validator
    return step.meters / 1000 * _step_pace(step, default_sec_per_km)


def pace_target(pace: PaceRange) -> PaceTarget:
    return PaceTarget(fast_sec_per_km=pace.fast, slow_sec_per_km=pace.slow)


def _km_step(kind: StepKind, km: float, pace: PaceRange) -> Step:
    return Step(kind=kind, meters=round(km * 1000), target=pace_target(pace))


def easy_run(km: float, zones: PaceZones, kind: WorkoutKind = WorkoutKind.EASY) -> Workout:
    return Workout(kind=kind, items=(_km_step(StepKind.RUN, km, zones.easy),))


def long_run(km: float, zones: PaceZones) -> Workout:
    return easy_run(km, zones, WorkoutKind.LONG)


def tempo_run(warmup_km: float, tempo_km: float, cooldown_km: float, zones: PaceZones) -> Workout:
    return Workout(
        kind=WorkoutKind.TEMPO,
        items=(
            _km_step(StepKind.WARMUP, warmup_km, zones.easy),
            _km_step(StepKind.RUN, tempo_km, zones.threshold),
            _km_step(StepKind.COOLDOWN, cooldown_km, zones.easy),
        ),
    )


def interval_session(
    warmup_km: float,
    count: int,
    rep_meters: int,
    recovery_meters: int,
    cooldown_km: float,
    zones: PaceZones,
) -> Workout:
    return Workout(
        kind=WorkoutKind.INTERVALS,
        items=(
            _km_step(StepKind.WARMUP, warmup_km, zones.easy),
            Repeat(
                count=count,
                steps=(
                    _km_step(StepKind.INTERVAL, rep_meters / 1000, zones.interval),
                    _km_step(StepKind.RECOVERY, recovery_meters / 1000, zones.easy),
                ),
            ),
            _km_step(StepKind.COOLDOWN, cooldown_km, zones.easy),
        ),
    )


def race(meters: float, pace_sec_per_km: int) -> Workout:
    target = PaceTarget(fast_sec_per_km=pace_sec_per_km, slow_sec_per_km=pace_sec_per_km)
    step = Step(kind=StepKind.RUN, meters=round(meters), target=target)
    return Workout(kind=WorkoutKind.RACE, items=(step,))
