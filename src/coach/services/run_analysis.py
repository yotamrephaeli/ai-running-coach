"""Per-run analysis from the activity's FIT file: km splits, HR and pace over distance, zones.

Only distance, time, heart rate, altitude and cadence are read; GPS positions are ignored.
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime
from itertools import pairwise
from pathlib import Path
from typing import Any

from garmin_fit_sdk import Decoder, Stream

from coach.db.models import Activity, AthleteProfile
from coach.domain.physiology import (
    HrZone,
    format_duration,
    format_pace,
    hr_zones_karvonen,
    hr_zones_lthr,
)

logger = logging.getLogger(__name__)

SPLIT_METERS = 1000
MIN_LAST_SPLIT_METERS = 100
SERIES_POINTS = 120


@dataclass(frozen=True)
class Point:
    seconds: float
    meters: float
    hr: int | None
    altitude: float | None
    cadence_spm: float | None


@dataclass(frozen=True)
class Split:
    number: int
    meters: float
    seconds: float
    avg_hr: int | None
    elevation_gain: float

    @property
    def pace(self) -> float:
        return self.seconds / (self.meters / 1000)


@dataclass(frozen=True)
class ZoneTime:
    zone: HrZone
    seconds: float
    share: float


@dataclass
class RunAnalysis:
    has_detail: bool
    splits: list[Split] = field(default_factory=list)
    hr_series: list[tuple[float, int]] = field(default_factory=list)  # (km, bpm)
    zones: list[ZoneTime] = field(default_factory=list)
    elevation_gain: float | None = None
    avg_cadence: float | None = None
    max_hr: int | None = None


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) else None


def read_points(data: bytes) -> list[Point]:
    messages, errors = Decoder(Stream.from_byte_array(bytearray(data))).read()
    if errors:
        logger.warning("FIT file had %d decode errors", len(errors))
    points: list[Point] = []
    start: datetime | None = None
    for record in messages.get("record_mesgs", []):
        stamp, meters = record.get("timestamp"), _number(record.get("distance"))
        if not isinstance(stamp, datetime) or meters is None:
            continue
        start = start or stamp
        cadence = _number(record.get("cadence"))
        if cadence is not None:
            # Running cadence in FIT counts one foot; steps per minute is twice that.
            cadence = (cadence + (_number(record.get("fractional_cadence")) or 0)) * 2
        hr = record.get("heart_rate")
        points.append(
            Point(
                seconds=(stamp - start).total_seconds(),
                meters=meters,
                hr=hr if isinstance(hr, int) and hr > 0 else None,
                altitude=_number(record.get("enhanced_altitude") or record.get("altitude")),
                cadence_spm=cadence if cadence else None,
            )
        )
    return points


def _gain(points: list[Point]) -> float:
    gain = 0.0
    previous = None
    for point in points:
        if point.altitude is None:
            continue
        if previous is not None and point.altitude > previous:
            gain += point.altitude - previous
        previous = point.altitude
    return gain


def _avg_hr(points: list[Point]) -> int | None:
    values = [p.hr for p in points if p.hr]
    return round(sum(values) / len(values)) if values else None


def km_splits(points: list[Point]) -> list[Split]:
    """Full km splits with interpolated crossing times; a short tail is the last split."""
    splits: list[Split] = []
    if len(points) < 2:
        return splits
    start_index, start_seconds, start_meters = 0, points[0].seconds, points[0].meters
    target = start_meters + SPLIT_METERS
    for index in range(1, len(points)):
        before, after = points[index - 1], points[index]
        while after.meters >= target > before.meters or after.meters >= target == before.meters:
            span = after.meters - before.meters
            fraction = (target - before.meters) / span if span else 0
            crossing = before.seconds + (after.seconds - before.seconds) * fraction
            chunk = points[start_index : index + 1]
            splits.append(
                Split(
                    number=len(splits) + 1,
                    meters=SPLIT_METERS,
                    seconds=crossing - start_seconds,
                    avg_hr=_avg_hr(chunk),
                    elevation_gain=_gain(chunk),
                )
            )
            start_index, start_seconds, start_meters = index, crossing, target
            target += SPLIT_METERS
    tail = points[-1].meters - start_meters
    if tail >= MIN_LAST_SPLIT_METERS:
        chunk = points[start_index:]
        splits.append(
            Split(
                number=len(splits) + 1,
                meters=tail,
                seconds=points[-1].seconds - start_seconds,
                avg_hr=_avg_hr(chunk),
                elevation_gain=_gain(chunk),
            )
        )
    return splits


def profile_zones(profile: AthleteProfile) -> list[HrZone]:
    if profile.lthr:
        return hr_zones_lthr(profile.lthr)
    if profile.max_hr and profile.resting_hr:
        return hr_zones_karvonen(profile.max_hr, profile.resting_hr)
    return []


def zone_times(points: list[Point], zones: list[HrZone]) -> list[ZoneTime]:
    """Time per zone; HR below zone 1 counts in zone 1, above the top in the top zone."""
    if not zones:
        return []
    totals = [0.0] * len(zones)
    for before, after in pairwise(points):
        if before.hr is None:
            continue
        index = next((i for i, z in enumerate(zones) if before.hr < z.high_bpm), len(zones) - 1)
        totals[index] += after.seconds - before.seconds
    total = sum(totals)
    return [
        ZoneTime(zone, seconds, seconds / total if total else 0.0)
        for zone, seconds in zip(zones, totals, strict=True)
    ]


def hr_series(points: list[Point]) -> list[tuple[float, int]]:
    with_hr = [(p.meters / 1000, p.hr) for p in points if p.hr]
    step = max(len(with_hr) // SERIES_POINTS, 1)
    return [(km, hr) for km, hr in with_hr[::step] if hr is not None]


def analyze(activity: Activity, profile: AthleteProfile) -> RunAnalysis:
    path = Path(activity.fit_path) if activity.fit_path else None
    if path is None or not path.is_file():
        return RunAnalysis(has_detail=False)
    try:
        points = read_points(path.read_bytes())
    except Exception:  # a damaged file must not break the page
        logger.warning("could not read FIT file for activity %s", activity.id)
        return RunAnalysis(has_detail=False)
    if len(points) < 2:
        return RunAnalysis(has_detail=False)
    cadences = [p.cadence_spm for p in points if p.cadence_spm]
    rates = [p.hr for p in points if p.hr]
    return RunAnalysis(
        has_detail=True,
        splits=km_splits(points),
        hr_series=hr_series(points),
        zones=zone_times(points, profile_zones(profile)),
        elevation_gain=round(_gain(points)),
        avg_cadence=round(sum(cadences) / len(cadences)) if cadences else None,
        max_hr=max(rates) if rates else None,
    )


def for_coach(analysis: RunAnalysis) -> dict[str, Any]:
    """Compact, number-ready view for the LLM tool."""
    if not analysis.has_detail:
        return {}
    return {
        "splits": [
            {
                "km": s.number,
                "distance_m": round(s.meters),
                "time": format_duration(s.seconds),
                "pace_min_per_km": format_pace(s.pace),
                "avg_hr": s.avg_hr,
                "elevation_gain_m": round(s.elevation_gain),
            }
            for s in analysis.splits
        ],
        "hr_zone_minutes": {f"z{z.zone.number}": round(z.seconds / 60, 1) for z in analysis.zones},
        "elevation_gain_m": analysis.elevation_gain,
        "avg_cadence_spm": analysis.avg_cadence,
    }
