"""Provider contract shared by the mock, personal and official Garmin integrations."""

from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum
from typing import Any, Protocol

from coach.domain.workouts import Workout


class GarminError(Exception):
    """Base error. Messages must never contain tokens, keys or response bodies."""


class GarminAuthError(GarminError):
    """The key or token was rejected: the athlete must reconnect."""


class GarminUnavailableError(GarminError):
    """Garmin kept failing after retries; a later sync can try again."""


class GarminNotSupportedError(GarminError):
    """This provider cannot perform the operation."""


class DeliveryMethod(StrEnum):
    TRAINING_API = "training_api"
    INTERVALS = "intervals"
    FIT_DOWNLOAD = "fit_download"


@dataclass(frozen=True)
class ActivityData:
    provider_activity_id: str
    started_at: datetime
    sport: str
    duration_seconds: int | None = None
    distance_meters: float | None = None
    avg_hr: int | None = None
    max_hr: int | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class DailyHealthData:
    """Any metric can be missing: not every watch or day reports all of them."""

    day: date
    sleep_seconds: int | None = None
    hrv_ms: float | None = None
    resting_hr: int | None = None
    stress: int | None = None
    body_battery: int | None = None
    raw: dict[str, Any] = field(default_factory=dict)


class GarminProvider(Protocol):
    name: str
    can_push_workouts: bool

    async def fetch_activities(self, start: date, end: date) -> list[ActivityData]: ...

    async def fetch_daily_health(self, start: date, end: date) -> list[DailyHealthData]: ...

    async def download_activity_fit(self, activity_id: str) -> bytes | None: ...

    async def push_workout(self, workout: Workout, name: str, day: date) -> str: ...


def choose_delivery(
    provider: GarminProvider | None, intervals_available: bool = False
) -> DeliveryMethod:
    """Garmin's own Training API first, then intervals.icu, then a file to copy by USB."""
    if provider is not None and provider.can_push_workouts:
        return DeliveryMethod.TRAINING_API
    if intervals_available:
        return DeliveryMethod.INTERVALS
    return DeliveryMethod.FIT_DOWNLOAD
