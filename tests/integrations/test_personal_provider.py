"""The HTTP layer is faked: these tests pin our handling of the documented API."""

import io
import zipfile
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from pydantic import SecretStr

from coach.domain.physiology import pace_zones
from coach.domain.workouts import easy_run
from coach.integrations.garmin import personal
from coach.integrations.garmin.base import (
    GarminAuthError,
    GarminNotSupportedError,
    GarminUnavailableError,
)
from coach.integrations.garmin.personal import (
    PersonalGarminProvider,
    StoredToken,
    extract_fit,
    parse_activity,
)

BASE = "https://garmin.test"
KEY = "test-personal-key"
START = date(2026, 10, 1)


class MemoryTokens:
    def __init__(self, token: StoredToken | None = None) -> None:
        self.token = token

    async def load(self) -> StoredToken | None:
        return self.token

    async def save(self, token: StoredToken | None) -> None:
        self.token = token


def valid_token(value: str = "cached") -> StoredToken:
    return StoredToken(value, datetime.now(UTC) + timedelta(hours=10))


class Harness:
    def __init__(self, handler: Callable[[httpx.Request], httpx.Response], tokens=None) -> None:
        self.requests: list[httpx.Request] = []
        self.sleeps: list[float] = []
        self.tokens = tokens if tokens is not None else MemoryTokens()

        def record(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return handler(request)

        async def sleep(seconds: float) -> None:
            self.sleeps.append(seconds)

        self.client = httpx.AsyncClient(transport=httpx.MockTransport(record))
        self.provider = PersonalGarminProvider(
            SecretStr(KEY), self.client, self.tokens, BASE, sleep=sleep
        )

    def paths(self) -> list[str]:
        return [r.url.path for r in self.requests]


def garmin(routes: dict[str, httpx.Response]) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == personal.TOKEN_PATH:
            return httpx.Response(200, text="new.jwt.token\n")
        for prefix, response in routes.items():
            if request.url.path.startswith(prefix):
                return response
        return httpx.Response(204)

    return handler


async def test_token_is_plain_text_and_sent_as_bearer():
    harness = Harness(garmin({personal.ACTIVITIES_PATH: httpx.Response(200, json=[])}))
    await harness.provider.fetch_activities(START, START)
    token_request, data_request = harness.requests
    assert token_request.method == "POST"
    assert token_request.headers["authorization"] == f"ApiKey {KEY}"
    assert data_request.headers["authorization"] == "Bearer new.jwt.token"
    assert harness.tokens.token.access_token == "new.jwt.token"


async def test_valid_cached_token_is_reused():
    harness = Harness(
        garmin({personal.ACTIVITIES_PATH: httpx.Response(200, json=[])}),
        MemoryTokens(valid_token()),
    )
    await harness.provider.fetch_activities(START, START)
    assert personal.TOKEN_PATH not in harness.paths()


async def test_nearly_expired_token_is_replaced():
    old = StoredToken("old", datetime.now(UTC) + timedelta(minutes=1))
    harness = Harness(
        garmin({personal.ACTIVITIES_PATH: httpx.Response(200, json=[])}), MemoryTokens(old)
    )
    await harness.provider.fetch_activities(START, START)
    assert personal.TOKEN_PATH in harness.paths()


async def test_revoked_token_is_replaced_once():
    calls = {"data": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == personal.TOKEN_PATH:
            return httpx.Response(200, text="fresh")
        calls["data"] += 1
        return httpx.Response(401) if calls["data"] == 1 else httpx.Response(200, json=[])

    harness = Harness(handler, MemoryTokens(valid_token()))
    assert await harness.provider.fetch_activities(START, START) == []
    assert harness.requests[-1].headers["authorization"] == "Bearer fresh"


async def test_rejected_key_raises_auth_error_without_leaking():
    harness = Harness(lambda _: httpx.Response(401, text=f"bad key {KEY}"))
    with pytest.raises(GarminAuthError) as error:
        await harness.provider.fetch_activities(START, START)
    assert KEY not in str(error.value)


async def test_forbidden_data_raises_auth_error():
    harness = Harness(
        garmin({personal.ACTIVITIES_PATH: httpx.Response(403)}), MemoryTokens(valid_token())
    )
    with pytest.raises(GarminAuthError):
        await harness.provider.fetch_activities(START, START)


async def test_retries_with_backoff_then_succeeds():
    responses = iter([httpx.Response(429), httpx.Response(503), httpx.Response(200, json=[])])
    harness = Harness(lambda _: next(responses), MemoryTokens(valid_token()))
    assert await harness.provider.fetch_activities(START, START) == []
    assert harness.sleeps == [1.0, 2.0]


async def test_network_errors_are_retried_then_reported():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    harness = Harness(handler, MemoryTokens(valid_token()))
    with pytest.raises(GarminUnavailableError):
        await harness.provider.fetch_activities(START, START)
    assert len(harness.requests) == personal.MAX_ATTEMPTS


async def test_unexpected_status_is_reported():
    harness = Harness(
        garmin({personal.ACTIVITIES_PATH: httpx.Response(400)}), MemoryTokens(valid_token())
    )
    with pytest.raises(GarminUnavailableError):
        await harness.provider.fetch_activities(START, START)


async def test_empty_token_body_is_an_error():
    harness = Harness(lambda _: httpx.Response(200, text="  "))
    with pytest.raises(GarminUnavailableError):
        await harness.provider.fetch_activities(START, START)


def activity_row(number: int) -> dict:
    return {
        "activityId": number,
        "beginTimestamp": 1_790_000_000_000,
        "activityType": {"typeKey": "running"},
        "distance": 10000.5,
        "duration": 3000.4,
        "averageHR": 150.2,
        "maxHR": 171.0,
    }


async def test_activities_are_paged_and_filtered_by_date():
    pages = [
        [activity_row(i) for i in range(personal.PAGE_SIZE)],
        [activity_row(1000)],
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        offset = int(request.url.params["start"])
        return httpx.Response(200, json=pages[offset // personal.PAGE_SIZE])

    harness = Harness(handler, MemoryTokens(valid_token()))
    rows = await harness.provider.fetch_activities(START, START + timedelta(days=5))
    assert len(rows) == personal.PAGE_SIZE + 1
    params = harness.requests[0].url.params
    assert params["startDate"] == "2026-10-01"
    assert params["endDate"] == "2026-10-06"


def test_parse_activity_converts_units_and_types():
    activity = parse_activity(activity_row(7))
    assert activity.provider_activity_id == "7"
    assert activity.started_at == datetime.fromtimestamp(1_790_000_000, UTC)
    assert activity.sport == "running"
    assert activity.duration_seconds == 3000
    assert activity.distance_meters == 10000.5
    assert activity.avg_hr == 150
    assert activity.raw["activityId"] == 7


def test_parse_activity_tolerates_missing_optional_fields():
    activity = parse_activity({"activityId": 1, "beginTimestamp": 1_790_000_000_000})
    assert activity.sport == "unknown"
    assert activity.distance_meters is None
    assert activity.avg_hr is None


@pytest.mark.parametrize(
    "row", [{"beginTimestamp": 1}, {"activityId": 1}, {"activityId": 1, "beginTimestamp": "x"}]
)
def test_parse_activity_skips_unusable_rows(row):
    assert parse_activity(row) is None


async def test_daily_health_merges_sources():
    day = START.isoformat()
    routes = {
        personal.SLEEP_PATH: httpx.Response(
            200, json=[{"calendarDate": day, "sleepTimeSeconds": 25200}]
        ),
        "/hrv-service": httpx.Response(
            200, json={"hrvSummaries": [{"calendarDate": day, "lastNightAvg": 61}]}
        ),
        personal.DAILY_SUMMARY_PATH: httpx.Response(
            200,
            json={
                "restingHeartRate": 49,
                "averageStressLevel": 27,
                "bodyBatteryAtWakeTime": 83,
            },
        ),
    }
    harness = Harness(garmin(routes), MemoryTokens(valid_token()))
    rows = await harness.provider.fetch_daily_health(START, START)
    assert len(rows) == 1
    row = rows[0]
    assert (row.sleep_seconds, row.hrv_ms, row.resting_hr, row.stress, row.body_battery) == (
        25200,
        61.0,
        49,
        27,
        83,
    )


async def test_daily_health_tolerates_missing_metrics():
    routes = {
        personal.DAILY_SUMMARY_PATH: httpx.Response(200, json={"bodyBatteryHighestValue": 70}),
    }
    harness = Harness(garmin(routes), MemoryTokens(valid_token()))
    row = (await harness.provider.fetch_daily_health(START, START))[0]
    assert row.body_battery == 70
    assert row.hrv_ms is None
    assert row.sleep_seconds is None


async def test_long_ranges_stay_within_documented_limits():
    harness = Harness(garmin({}), MemoryTokens(valid_token()))
    await harness.provider.fetch_daily_health(START, START + timedelta(days=59))
    sleep = [r for r in harness.requests if r.url.path == personal.SLEEP_PATH]
    assert len(sleep) == 3
    for request in sleep:
        first = date.fromisoformat(request.url.params["startDate"])
        last = date.fromisoformat(request.url.params["endDate"])
        assert (last - first).days + 1 <= 28
    assert sleep[-1].url.params["endDate"] == (START + timedelta(days=59)).isoformat()


def zip_of(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return buffer.getvalue()


async def test_fit_download_unzips_activity():
    content = zip_of({"123_ACTIVITY.fit": b"FITDATA"})
    harness = Harness(
        garmin({"/download-service": httpx.Response(200, content=content)}),
        MemoryTokens(valid_token()),
    )
    assert await harness.provider.download_activity_fit("123") == b"FITDATA"
    assert harness.paths() == ["/download-service/files/activity/123"]


async def test_missing_fit_returns_none():
    harness = Harness(garmin({}), MemoryTokens(valid_token()))
    assert await harness.provider.download_activity_fit("123") is None


def test_extract_fit_handles_bad_archives():
    assert extract_fit(b"not a zip") is None
    assert extract_fit(zip_of({"notes.txt": b"x"})) is None


async def test_personal_api_cannot_push_workouts():
    harness = Harness(garmin({}))
    assert harness.provider.can_push_workouts is False
    with pytest.raises(GarminNotSupportedError):
        await harness.provider.push_workout(easy_run(5, pace_zones(50)), "x", START)
