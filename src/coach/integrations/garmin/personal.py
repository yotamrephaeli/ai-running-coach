"""Garmin Personal API: the owner's own data, read-only and pull-only.

Implements the published Swagger and FAQ. Two facts come from a live call, not the
docs: the token endpoint returns the JWT as plain text, and it is sent as a Bearer token.
"""

import asyncio
import io
import logging
import zipfile
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Protocol

import httpx
from pydantic import SecretStr

from coach.domain.workouts import Workout
from coach.integrations.garmin.base import (
    ActivityData,
    DailyHealthData,
    GarminAuthError,
    GarminNotSupportedError,
    GarminUnavailableError,
)

logger = logging.getLogger(__name__)

TOKEN_PATH = "/personalapitoken-service/personal-api/personal-api-key/token"  # noqa: S105
ACTIVITIES_PATH = "/activitylist-service/activities/search/activities"
FIT_PATH = "/download-service/files/activity/{activity_id}"
SLEEP_PATH = "/sleep-service/sleep/dailySleepSummariesByDate"
HRV_PATH = "/hrv-service/hrv/daily/{start}/{end}"
DAILY_SUMMARY_PATH = "/usersummary-service/usersummary/daily"

TOKEN_LIFETIME = timedelta(hours=24)
TOKEN_SAFETY_MARGIN = timedelta(minutes=5)
PAGE_SIZE = 100
RANGE_DAYS = 28  # the documented limits are 28-31 days per request
MAX_ATTEMPTS = 4
BASE_BACKOFF_SECONDS = 1.0


@dataclass(frozen=True)
class StoredToken:
    access_token: str
    expires_at: datetime


class TokenCache(Protocol):
    async def load(self) -> StoredToken | None: ...

    async def save(self, token: StoredToken | None) -> None: ...


class PersonalGarminProvider:
    name = "personal"
    can_push_workouts = False

    def __init__(
        self,
        api_key: SecretStr,
        client: httpx.AsyncClient,
        tokens: TokenCache,
        base_url: str,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._api_key = api_key
        self._client = client
        self._tokens = tokens
        self._base_url = base_url.rstrip("/")
        self._sleep = sleep

    async def _new_token(self) -> str:
        headers = {"Authorization": f"ApiKey {self._api_key.get_secret_value()}"}
        response = await self._request("POST", TOKEN_PATH, headers, None)
        if response.status_code in (401, 403):
            raise GarminAuthError("Garmin rejected the personal API key")
        if response.status_code != 200 or not response.text.strip():
            raise GarminUnavailableError(f"token request returned {response.status_code}")
        token = response.text.strip()
        expires_at = datetime.now(UTC) + TOKEN_LIFETIME
        await self._tokens.save(StoredToken(token, expires_at))
        return token

    async def _access_token(self) -> str:
        stored = await self._tokens.load()
        if stored and stored.expires_at - TOKEN_SAFETY_MARGIN > datetime.now(UTC):
            return stored.access_token
        return await self._new_token()

    async def _request(
        self,
        method: str,
        path: str,
        headers: dict[str, str],
        params: dict[str, Any] | None,
    ) -> httpx.Response:
        """Retries rate limits, server errors and network failures with backoff."""
        last_problem = "no attempt made"
        for attempt in range(MAX_ATTEMPTS):
            if attempt:
                await self._sleep(BASE_BACKOFF_SECONDS * 2 ** (attempt - 1))
            try:
                response = await self._client.request(
                    method, self._base_url + path, headers=headers, params=params
                )
            except httpx.TransportError as error:
                last_problem = type(error).__name__
                continue
            if response.status_code == 429 or response.status_code >= 500:
                last_problem = str(response.status_code)
                continue
            return response
        raise GarminUnavailableError(f"Garmin request failed: {last_problem}")

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> httpx.Response | None:
        """GET with the access token. None means Garmin has no data."""
        token = await self._access_token()
        response = await self._request("GET", path, _bearer(token), params)
        if response.status_code == 401:
            # A cached token can be revoked before it expires.
            await self._tokens.save(None)
            token = await self._new_token()
            response = await self._request("GET", path, _bearer(token), params)
        if response.status_code in (401, 403):
            raise GarminAuthError(f"Garmin refused access: {response.status_code}")
        if response.status_code in (204, 404):
            return None
        if response.status_code != 200:
            raise GarminUnavailableError(f"Garmin returned {response.status_code}")
        return response

    async def _get_json(self, path: str, params: dict[str, Any] | None = None) -> Any:
        response = await self._get(path, params)
        return response.json() if response is not None and response.content else None

    async def fetch_activities(self, start: date, end: date) -> list[ActivityData]:
        activities: list[ActivityData] = []
        offset = 0
        while True:
            page = await self._get_json(
                ACTIVITIES_PATH,
                {
                    "start": offset,
                    "limit": PAGE_SIZE,
                    "startDate": start.isoformat(),
                    "endDate": end.isoformat(),
                    "sortOrder": "asc",
                },
            )
            rows = page or []
            activities.extend(a for row in rows if (a := parse_activity(row)) is not None)
            if len(rows) < PAGE_SIZE:
                return activities
            offset += PAGE_SIZE

    async def fetch_daily_health(self, start: date, end: date) -> list[DailyHealthData]:
        merged: dict[date, dict[str, Any]] = {}
        for first, last in _ranges(start, end):
            sleep = await self._get_json(
                SLEEP_PATH, {"startDate": first.isoformat(), "endDate": last.isoformat()}
            )
            for row in sleep or []:
                _merge_sleep(merged, row)
            hrv = await self._get_json(
                HRV_PATH.format(start=first.isoformat(), end=last.isoformat())
            )
            for row in (hrv or {}).get("hrvSummaries") or []:
                _merge_hrv(merged, row)
        for offset in range((end - start).days + 1):
            day = start + timedelta(days=offset)
            summary = await self._get_json(DAILY_SUMMARY_PATH, {"calendarDate": day.isoformat()})
            if summary:
                _merge_summary(merged, day, summary)
        return [_health_row(day, merged[day]) for day in sorted(merged)]

    async def download_activity_fit(self, activity_id: str) -> bytes | None:
        response = await self._get(FIT_PATH.format(activity_id=activity_id))
        if response is None:
            return None
        return extract_fit(response.content)

    async def push_workout(self, workout: Workout, name: str, day: date) -> str:
        raise GarminNotSupportedError("the Personal API has no Training API")


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _ranges(start: date, end: date) -> Iterator[tuple[date, date]]:
    first = start
    while first <= end:
        last = min(first + timedelta(days=RANGE_DAYS - 1), end)
        yield first, last
        first = last + timedelta(days=1)


def _int(value: Any) -> int | None:
    return round(value) if isinstance(value, int | float) else None


def parse_activity(row: dict[str, Any]) -> ActivityData | None:
    """A row without an ID or start time is unusable; everything else is optional."""
    activity_id = row.get("activityId")
    begin = row.get("beginTimestamp")
    if activity_id is None or not isinstance(begin, int | float):
        logger.warning("skipping Garmin activity without id or start time")
        return None
    activity_type = row.get("activityType") or {}
    distance = row.get("distance")
    return ActivityData(
        provider_activity_id=str(activity_id),
        started_at=datetime.fromtimestamp(begin / 1000, UTC),
        sport=str(activity_type.get("typeKey") or "unknown"),
        duration_seconds=_int(row.get("duration")),
        distance_meters=float(distance) if isinstance(distance, int | float) else None,
        avg_hr=_int(row.get("averageHR")),
        max_hr=_int(row.get("maxHR")),
        raw=row,
    )


def _merge_sleep(merged: dict[date, dict[str, Any]], row: dict[str, Any]) -> None:
    text = row.get("calendarDate")
    if text:
        merged.setdefault(date.fromisoformat(text), {})["sleep"] = row


def _merge_hrv(merged: dict[date, dict[str, Any]], row: dict[str, Any]) -> None:
    text = row.get("calendarDate")
    if text:
        merged.setdefault(date.fromisoformat(text), {})["hrv"] = row


def _merge_summary(merged: dict[date, dict[str, Any]], day: date, summary: dict[str, Any]) -> None:
    merged.setdefault(day, {})["summary"] = summary


def _health_row(day: date, parts: dict[str, Any]) -> DailyHealthData:
    sleep = parts.get("sleep", {})
    hrv = parts.get("hrv", {})
    summary = parts.get("summary", {})
    hrv_value = hrv.get("lastNightAvg")
    battery = summary.get("bodyBatteryAtWakeTime")
    return DailyHealthData(
        day=day,
        sleep_seconds=_int(sleep.get("sleepTimeSeconds")),
        hrv_ms=float(hrv_value) if isinstance(hrv_value, int | float) else None,
        resting_hr=_int(summary.get("restingHeartRate")),
        stress=_int(summary.get("averageStressLevel")),
        body_battery=_int(
            battery if battery is not None else summary.get("bodyBatteryHighestValue")
        ),
        raw=parts,
    )


def extract_fit(archive: bytes) -> bytes | None:
    """The download is a zip holding the activity file in its original format."""
    try:
        with zipfile.ZipFile(io.BytesIO(archive)) as zipped:
            names = [n for n in zipped.namelist() if n.lower().endswith(".fit")]
            return zipped.read(names[0]) if names else None
    except zipfile.BadZipFile:
        logger.warning("Garmin activity download was not a zip archive")
        return None
