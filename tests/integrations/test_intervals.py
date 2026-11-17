from collections.abc import Callable
from datetime import date

import httpx
import pytest
from pydantic import SecretStr

from coach.domain.physiology import pace_zones
from coach.domain.workouts import (
    HrTarget,
    PaceTarget,
    Step,
    StepKind,
    Workout,
    WorkoutKind,
    easy_run,
    interval_session,
)
from coach.integrations.intervals import (
    IntervalsAuthError,
    IntervalsClient,
    IntervalsError,
    UnsupportedWorkoutError,
    workout_to_text,
)

KEY = "test-intervals-key"
ZONES = pace_zones(40)
DAY = date(2026, 11, 17)


def test_text_matches_the_format_verified_on_a_watch():
    """This exact shape reached Garmin with real paces in the 2026-11-16 live test."""
    text = workout_to_text(interval_session(1, 2, 400, 200, 1, ZONES))
    assert text == (
        "Warmup\n- 1km 6:44-6:07/km Pace\n\n"
        "2x\n- 400mtr 4:44-4:38/km Pace\n- 200mtr 6:44-6:07/km Pace\n\n"
        "Cooldown\n- 1km 6:44-6:07/km Pace"
    )


def test_distances_never_use_bare_m():
    text = workout_to_text(easy_run(7.5, ZONES))
    assert text.startswith("- 7.5km ")
    assert "mtr" not in text


def test_time_steps_and_single_pace():
    step = Step(
        kind=StepKind.RUN,
        seconds=3725,
        target=PaceTarget(fast_sec_per_km=300, slow_sec_per_km=300),
    )
    assert workout_to_text(Workout(kind=WorkoutKind.EASY, items=(step,))) == (
        "- 1h2m5s 5:00/km Pace"
    )


@pytest.mark.parametrize("target", [None, HrTarget(low_bpm=140, high_bpm=150)])
def test_steps_without_pace_are_not_guessed(target):
    step = Step(kind=StepKind.RUN, meters=1000, target=target)
    with pytest.raises(UnsupportedWorkoutError):
        workout_to_text(Workout(kind=WorkoutKind.EASY, items=(step,)))


class Recorder:
    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]) -> None:
        self.requests: list[httpx.Request] = []
        self.sleeps: list[float] = []

        def record(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return handler(request)

        async def sleep(seconds: float) -> None:
            self.sleeps.append(seconds)

        http = httpx.AsyncClient(transport=httpx.MockTransport(record))
        self.client = IntervalsClient(SecretStr(KEY), "i42", http, "https://icu.test/api/v1", sleep)


async def test_create_sends_a_dated_workout_event_with_basic_auth():
    rec = Recorder(lambda _: httpx.Response(200, json={"id": 77}))
    event_id = await rec.client.send_workout(easy_run(5, ZONES), "ריצה קלה", DAY, "coach-1")
    assert event_id == "77"
    request = rec.requests[0]
    assert request.method == "POST"
    assert request.url.path == "/api/v1/athlete/i42/events"
    assert request.headers["authorization"].startswith("Basic ")
    body = httpx.Response(200, content=request.content).json()
    assert body["category"] == "WORKOUT"
    assert body["type"] == "Run"
    assert body["start_date_local"] == "2026-11-17T00:00:00"
    assert body["name"] == "Easy Run"
    assert body["external_id"] == "coach-1"
    assert body["target"] == "PACE"  # otherwise the watch can get steps without targets
    assert body["description"].startswith("ריצה קלה\n\n- 5km ")


async def test_resend_replaces_the_existing_event():
    rec = Recorder(lambda _: httpx.Response(200, json={"id": 77}))
    await rec.client.send_workout(easy_run(5, ZONES), "x", DAY, "coach-1", event_id="77")
    assert [(r.method, r.url.path) for r in rec.requests] == [
        ("PUT", "/api/v1/athlete/i42/events/77")
    ]


async def test_resend_recreates_an_event_deleted_on_intervals():
    responses = iter([httpx.Response(404), httpx.Response(200, json={"id": 88})])
    rec = Recorder(lambda _: next(responses))
    event_id = await rec.client.send_workout(easy_run(5, ZONES), "x", DAY, "c", event_id="77")
    assert event_id == "88"
    assert [r.method for r in rec.requests] == ["PUT", "POST"]


async def test_rate_limit_waits_for_retry_after():
    responses = iter(
        [httpx.Response(429, headers={"Retry-After": "3"}), httpx.Response(200, json={"id": 1})]
    )
    rec = Recorder(lambda _: next(responses))
    await rec.client.send_workout(easy_run(5, ZONES), "x", DAY, "c")
    assert 3.0 in rec.sleeps


async def test_rejected_key_raises_without_leaking_it():
    rec = Recorder(lambda _: httpx.Response(401, text=f"bad {KEY}"))
    with pytest.raises(IntervalsAuthError) as error:
        await rec.client.send_workout(easy_run(5, ZONES), "x", DAY, "c")
    assert KEY not in str(error.value)


async def test_server_errors_give_up_after_retries():
    rec = Recorder(lambda _: httpx.Response(503))
    with pytest.raises(IntervalsError):
        await rec.client.send_workout(easy_run(5, ZONES), "x", DAY, "c")
    assert len(rec.requests) == 4


async def test_delete_tolerates_already_missing_events():
    rec = Recorder(lambda _: httpx.Response(404))
    await rec.client.delete_workout("77")
    assert rec.requests[0].method == "DELETE"
