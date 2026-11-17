"""intervals.icu, used only to send planned workouts on to the athlete's watch.

Garmin's terms are expected to stop intervals.icu from passing Garmin data through its
API, so we never read data from it. Verified live: basic auth with user `API_KEY`,
events as `WORKOUT` with steps in the description text, and absolute `/km Pace`
targets, which reach the watch as real paces (uploaded FIT files arrive as %pace).
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import date
from typing import Any

import httpx
from pydantic import SecretStr

from coach.domain.physiology import format_pace
from coach.domain.workouts import PaceTarget, Repeat, Step, StepKind, Workout, WorkoutKind

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 4
BASE_BACKOFF_SECONDS = 1.0
MAX_RETRY_AFTER_SECONDS = 30.0

# Watches may not render Hebrew, so names on the watch stay English.
WATCH_NAMES = {
    WorkoutKind.EASY: "Easy Run",
    WorkoutKind.LONG: "Long Run",
    WorkoutKind.TEMPO: "Tempo",
    WorkoutKind.INTERVALS: "Intervals",
    WorkoutKind.RACE: "Race",
}


class IntervalsError(Exception):
    """Messages never contain the key or response bodies."""


class IntervalsAuthError(IntervalsError):
    pass


class UnsupportedWorkoutError(IntervalsError):
    """The text syntax can't express this workout; the FIT download still can."""


def _distance(meters: int) -> str:
    if meters < 1000:
        return f"{meters}mtr"  # a bare `m` would mean minutes
    return f"{meters / 1000:g}km"


def _duration(seconds: int) -> str:
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    parts = [(hours, "h"), (minutes, "m"), (secs, "s")]
    return "".join(f"{value}{unit}" for value, unit in parts if value) or "0s"


def _pace(target: PaceTarget) -> str:
    slow, fast = format_pace(target.slow_sec_per_km), format_pace(target.fast_sec_per_km)
    return f"{fast}/km Pace" if slow == fast else f"{slow}-{fast}/km Pace"


def _step_line(step: Step) -> str:
    if not isinstance(step.target, PaceTarget):
        # Absolute bpm and open steps are not in the documented syntax.
        raise UnsupportedWorkoutError("only pace targets can be sent")
    length = _distance(step.meters) if step.meters is not None else _duration(step.seconds or 0)
    return f"- {length} {_pace(step.target)}"


def workout_to_text(workout: Workout) -> str:
    lines: list[str] = []
    for item in workout.items:
        if isinstance(item, Repeat):
            lines += ["", f"{item.count}x", *(_step_line(s) for s in item.steps), ""]
            continue
        if item.kind is StepKind.WARMUP:
            lines += ["Warmup", _step_line(item), ""]
        elif item.kind is StepKind.COOLDOWN:
            lines += ["", "Cooldown", _step_line(item)]
        else:
            lines.append(_step_line(item))
    text = "\n".join(lines).strip()
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    return text


class IntervalsClient:
    def __init__(
        self,
        api_key: SecretStr,
        athlete_id: str,
        client: httpx.AsyncClient,
        base_url: str,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._auth = ("API_KEY", api_key.get_secret_value())
        self._athlete_url = f"{base_url.rstrip('/')}/athlete/{athlete_id}"
        self._events_url = f"{self._athlete_url}/events"
        self._client = client
        self._sleep = sleep

    async def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        problem = "no attempt made"
        for attempt in range(MAX_ATTEMPTS):
            if attempt:
                await self._sleep(BASE_BACKOFF_SECONDS * 2 ** (attempt - 1))
            try:
                response = await self._client.request(method, url, auth=self._auth, **kwargs)
            except httpx.TransportError as error:
                problem = type(error).__name__
                continue
            if response.status_code == 429:
                retry_after = response.headers.get("Retry-After", "")
                if retry_after.isdigit():
                    await self._sleep(min(float(retry_after), MAX_RETRY_AFTER_SECONDS))
                problem = "429"
                continue
            if response.status_code >= 500:
                problem = str(response.status_code)
                continue
            if response.status_code in (401, 403):
                raise IntervalsAuthError(f"intervals.icu refused access: {response.status_code}")
            return response
        raise IntervalsError(f"intervals.icu request failed: {problem}")

    @staticmethod
    def _event(workout: Workout, title: str, day: date, external_id: str) -> dict[str, Any]:
        return {
            "category": "WORKOUT",
            "type": "Run",
            "start_date_local": f"{day.isoformat()}T00:00:00",
            "name": WATCH_NAMES[workout.kind],
            "description": f"{title}\n\n{workout_to_text(workout)}",
            "indoor": False,
            # Without this, an athlete with no threshold pace set gets steps with no target
            # on the watch, even though intervals.icu parsed the paces (found 2026-11-16).
            "target": "PACE",
            "external_id": external_id,
        }

    async def send_workout(
        self,
        workout: Workout,
        title: str,
        day: date,
        external_id: str,
        event_id: str | None = None,
    ) -> str:
        """Creates the event, or replaces it when `event_id` is known. Returns its id."""
        body = self._event(workout, title, day, external_id)
        if event_id is not None:
            response = await self._request("PUT", f"{self._events_url}/{event_id}", json=body)
            if response.status_code != 404:
                return self._check(response)
        response = await self._request(
            "POST", self._events_url, params={"upsertOnUid": "false"}, json=body
        )
        return self._check(response)

    @staticmethod
    def _check(response: httpx.Response) -> str:
        if response.status_code != 200:
            raise IntervalsError(f"intervals.icu returned {response.status_code}")
        event_id = response.json().get("id")
        if event_id is None:
            raise IntervalsError("intervals.icu returned no event id")
        return str(event_id)

    async def delete_workout(self, event_id: str) -> None:
        response = await self._request("DELETE", f"{self._events_url}/{event_id}")
        if response.status_code not in (200, 204, 404):
            raise IntervalsError(f"intervals.icu returned {response.status_code}")

    async def run_threshold_pace_set(self) -> bool:
        """Without a Run threshold pace, intervals.icu drops pace targets on the way to Garmin."""
        response = await self._request("GET", f"{self._athlete_url}/sport-settings")
        if response.status_code != 200:
            raise IntervalsError(f"intervals.icu returned {response.status_code}")
        runs = [s for s in response.json() if "Run" in (s.get("types") or [])]
        return any(s.get("threshold_pace") for s in runs)
