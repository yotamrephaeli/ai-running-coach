"""Deterministic fake athlete, so the whole app works without Garmin."""

import random
from datetime import UTC, date, datetime, time, timedelta

from coach.domain.workouts import Workout
from coach.integrations.garmin.base import (
    ActivityData,
    DailyHealthData,
    GarminNotSupportedError,
)

_EPOCH = date(2020, 1, 5)  # a Sunday, so the weekly pattern never shifts

# Sunday first: (sport, km, pace sec/km, avg HR).
_WEEK: dict[int, tuple[float, int, int]] = {
    0: (8.0, 345, 142),  # easy
    2: (10.0, 290, 165),  # intervals
    3: (6.0, 355, 138),  # recovery
    5: (16.0, 350, 148),  # long
}


class MockGarminProvider:
    name = "mock"
    can_push_workouts = False

    def __init__(self, seed: int = 1) -> None:
        self._seed = seed

    def _random(self, day: date) -> random.Random:
        return random.Random(self._seed * 100_003 + day.toordinal())  # noqa: S311  # not security

    async def fetch_activities(self, start: date, end: date) -> list[ActivityData]:
        return [a for d in _days(start, end) if (a := self._activity(d)) is not None]

    def _activity(self, day: date) -> ActivityData | None:
        pattern = _WEEK.get((day - _EPOCH).days % 7)
        if pattern is None:
            return None
        rng = self._random(day)
        km, pace, hr = pattern
        distance = km * 1000 * rng.uniform(0.95, 1.05)
        duration = distance / 1000 * pace * rng.uniform(0.97, 1.03)
        avg_hr = hr + rng.randint(-3, 3)
        return ActivityData(
            provider_activity_id=f"mock-{day.isoformat()}",
            started_at=datetime.combine(day, time(4, 30), tzinfo=UTC),
            sport="running",
            duration_seconds=round(duration),
            distance_meters=round(distance, 1),
            avg_hr=avg_hr,
            max_hr=avg_hr + rng.randint(10, 20),
        )

    async def fetch_daily_health(self, start: date, end: date) -> list[DailyHealthData]:
        rows = []
        for day in _days(start, end):
            rng = self._random(day)
            rows.append(
                DailyHealthData(
                    day=day,
                    sleep_seconds=rng.randint(6 * 3600, 8 * 3600 + 1800),
                    hrv_ms=float(rng.randint(48, 72)),
                    resting_hr=rng.randint(46, 54),
                    stress=rng.randint(18, 45),
                    body_battery=rng.randint(55, 95),
                )
            )
        return rows

    async def download_activity_fit(self, activity_id: str) -> bytes | None:
        return None

    async def push_workout(self, workout: Workout, name: str, day: date) -> str:
        raise GarminNotSupportedError("mock provider cannot push workouts")


def _days(start: date, end: date) -> list[date]:
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]
