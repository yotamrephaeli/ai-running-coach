"""Gets a planned workout onto the athlete's watch, by the best route available."""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx

from coach.core.config import Settings
from coach.db.models import PlannedWorkout, User
from coach.domain.workouts import Workout
from coach.integrations.garmin.base import DeliveryMethod, choose_delivery
from coach.integrations.garmin.fit_export import workout_to_fit
from coach.integrations.intervals import (
    WATCH_NAMES,
    IntervalsAuthError,
    IntervalsClient,
    IntervalsError,
    UnsupportedWorkoutError,
)

logger = logging.getLogger(__name__)

SENT = "sent"
READY_FOR_DOWNLOAD = "ready_for_download"


@dataclass(frozen=True)
class DeliveryResult:
    method: DeliveryMethod
    status: str
    note: str | None = None  # a stable code explaining a fallback


def intervals_owner(settings: Settings) -> str:
    email = settings.intervals_user_email or settings.garmin_personal_user_email
    return email.strip().lower()


def intervals_client(
    settings: Settings, user: User, http: httpx.AsyncClient
) -> IntervalsClient | None:
    """The personal key belongs to one athlete, so only that user may use it."""
    if not (settings.intervals_api_key and settings.intervals_athlete_id):
        return None
    owner = intervals_owner(settings)
    if not owner or user.email != owner:
        return None
    return IntervalsClient(
        settings.intervals_api_key,
        settings.intervals_athlete_id,
        http,
        settings.intervals_base_url,
    )


def _fit_fallback(row: PlannedWorkout, note: str | None) -> DeliveryResult:
    row.delivery_method = DeliveryMethod.FIT_DOWNLOAD.value
    row.delivery_status = READY_FOR_DOWNLOAD
    return DeliveryResult(DeliveryMethod.FIT_DOWNLOAD, READY_FOR_DOWNLOAD, note)


async def deliver(
    settings: Settings, http: httpx.AsyncClient, user: User, row: PlannedWorkout
) -> DeliveryResult:
    """Sending again replaces the earlier copy, so the watch never gets duplicates."""
    client = intervals_client(settings, user, http)
    if choose_delivery(None, client is not None) is not DeliveryMethod.INTERVALS:
        return _fit_fallback(row, None)
    assert client is not None  # noqa: S101  # checked by choose_delivery
    workout = Workout.model_validate(row.steps)
    try:
        row.remote_event_id = await client.send_workout(
            workout, row.title, row.day, f"coach-{row.id}", row.remote_event_id
        )
    except UnsupportedWorkoutError:
        return _fit_fallback(row, "workout_not_supported_by_intervals")
    except IntervalsAuthError:
        logger.warning("intervals.icu rejected the key for user %s", user.id)
        return _fit_fallback(row, "intervals_auth_failed")
    except IntervalsError:
        logger.warning("intervals.icu unavailable for user %s", user.id)
        return _fit_fallback(row, "intervals_unavailable")
    row.delivery_method = DeliveryMethod.INTERVALS.value
    row.delivery_status = SENT
    return DeliveryResult(DeliveryMethod.INTERVALS, SENT)


async def withdraw(
    settings: Settings, http: httpx.AsyncClient, user: User, row: PlannedWorkout
) -> None:
    """Removes the sent copy, so the watch drops a workout that left or changed in the plan.

    intervals.icu passes the deletion on to Garmin at its next sync.
    """
    client = intervals_client(settings, user, http)
    if client is None or row.remote_event_id is None:
        return
    try:
        await client.delete_workout(row.remote_event_id)
    except IntervalsError:
        logger.warning("could not remove intervals.icu event for user %s", user.id)
        return
    row.remote_event_id = None
    if row.delivery_status == SENT:
        row.delivery_status = "pending"


def fit_file(row: PlannedWorkout) -> tuple[str, bytes]:
    workout = Workout.model_validate(row.steps)
    name = WATCH_NAMES[workout.kind]
    data = workout_to_fit(workout, f"{name} {row.day.isoformat()}", datetime.now(UTC))
    return f"{row.day.isoformat()}-{name.replace(' ', '')}.fit", data
