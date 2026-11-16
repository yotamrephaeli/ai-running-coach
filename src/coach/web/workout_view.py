"""Hebrew one-line summaries of structured workouts for the calendar."""

from coach.domain.physiology import format_duration, format_pace
from coach.domain.workouts import PaceTarget, Repeat, Step, StepKind, Workout
from coach.web.i18n import t


def _length(step: Step) -> str:
    if step.meters is not None:
        if step.meters < 1000:
            return t("unit.meters", n=str(step.meters))
        return t("unit.km", n=f"{round(step.meters / 1000, 1):g}")
    return format_duration(step.seconds or 0)


def _target(step: Step) -> str:
    if isinstance(step.target, PaceTarget):
        fast = format_pace(step.target.fast_sec_per_km)
        slow = format_pace(step.target.slow_sec_per_km)
        return t("unit.pace", pace=fast if fast == slow else f"{fast}-{slow}")
    return ""


def _step(step: Step) -> str:
    target = _target(step)
    label = (
        t(f"step.{step.kind.value}") if step.kind in (StepKind.WARMUP, StepKind.COOLDOWN) else ""
    )
    return " ".join(part for part in (label, _length(step), target) if part)


def summarize(workout: Workout) -> list[str]:
    lines = []
    for item in workout.items:
        if isinstance(item, Repeat):
            inner = " + ".join(_step(step) for step in item.steps)
            lines.append(t("step.repeat", count=str(item.count), steps=inner))
        else:
            lines.append(_step(item))
    return lines
