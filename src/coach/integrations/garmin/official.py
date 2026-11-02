"""Garmin Connect Developer Program provider: a skeleton until Starter access is approved.

Starter delivers data by push only and has no historical data. Implement only from the
official documentation once it is available; nothing here is a guess at that API.
"""

from datetime import date

from coach.domain.workouts import Workout
from coach.integrations.garmin.base import (
    ActivityData,
    DailyHealthData,
    GarminNotSupportedError,
)

_NOT_APPROVED = "official Garmin access is not approved yet"


class OfficialGarminProvider:
    name = "official"
    can_push_workouts = False  # TODO: True once the Training API is implemented

    # TODO: per-user OAuth consent, storing tokens in `garmin_connections`
    # TODO: revocation and expiry handling
    # TODO: webhook endpoint: verify authenticity, record `garmin_webhook_events`, process async

    async def fetch_activities(self, start: date, end: date) -> list[ActivityData]:
        raise GarminNotSupportedError(_NOT_APPROVED)  # TODO: webhooks replace pull here

    async def fetch_daily_health(self, start: date, end: date) -> list[DailyHealthData]:
        raise GarminNotSupportedError(_NOT_APPROVED)  # TODO: webhooks replace pull here

    async def download_activity_fit(self, activity_id: str) -> bytes | None:
        raise GarminNotSupportedError(_NOT_APPROVED)

    async def push_workout(self, workout: Workout, name: str, day: date) -> str:
        raise GarminNotSupportedError(_NOT_APPROVED)  # TODO: Training API
