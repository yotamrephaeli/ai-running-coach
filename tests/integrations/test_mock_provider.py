from datetime import date, timedelta

import pytest

from coach.domain.physiology import pace_zones
from coach.domain.workouts import easy_run
from coach.integrations.garmin.base import (
    DeliveryMethod,
    GarminNotSupportedError,
    choose_delivery,
)
from coach.integrations.garmin.mock import MockGarminProvider
from coach.integrations.garmin.official import OfficialGarminProvider

START = date(2026, 9, 6)
END = START + timedelta(weeks=8) - timedelta(days=1)


async def test_mock_has_realistic_weeks():
    activities = await MockGarminProvider().fetch_activities(START, END)
    assert len(activities) == 8 * 4
    longest = max(a.distance_meters for a in activities)
    assert 15000 < longest < 17500
    assert all(30 <= a.distance_meters / 1000 * 60 for a in activities)
    assert all(a.avg_hr < a.max_hr for a in activities)
    assert {a.sport for a in activities} == {"running"}


async def test_mock_health_covers_every_day():
    rows = await MockGarminProvider().fetch_daily_health(START, END)
    assert [r.day for r in rows] == [START + timedelta(days=i) for i in range(56)]
    assert all(r.hrv_ms and r.sleep_seconds and r.resting_hr for r in rows)


async def test_mock_is_deterministic_and_seeded():
    first = await MockGarminProvider(1).fetch_activities(START, END)
    assert first == await MockGarminProvider(1).fetch_activities(START, END)
    assert first != await MockGarminProvider(2).fetch_activities(START, END)


async def test_mock_cannot_push_or_download():
    provider = MockGarminProvider()
    assert await provider.download_activity_fit("x") is None
    with pytest.raises(GarminNotSupportedError):
        await provider.push_workout(easy_run(5, pace_zones(50)), "x", START)


class PushingProvider(MockGarminProvider):
    can_push_workouts = True


def test_delivery_prefers_push_then_falls_back_to_fit():
    assert choose_delivery(PushingProvider()) is DeliveryMethod.TRAINING_API
    assert choose_delivery(MockGarminProvider()) is DeliveryMethod.FIT_DOWNLOAD
    assert choose_delivery(None) is DeliveryMethod.FIT_DOWNLOAD


async def test_official_skeleton_refuses_cleanly():
    provider = OfficialGarminProvider()
    assert provider.can_push_workouts is False
    for call in (
        provider.fetch_activities(START, END),
        provider.fetch_daily_health(START, END),
        provider.download_activity_fit("1"),
        provider.push_workout(easy_run(5, pace_zones(50)), "x", START),
    ):
        with pytest.raises(GarminNotSupportedError):
            await call
