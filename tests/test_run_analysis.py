import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from garmin_fit_sdk import Encoder, convert_datetime_to_timestamp

from coach.db.models import Activity, AthleteProfile
from coach.domain.physiology import HrZone
from coach.services.run_analysis import (
    Point,
    analyze,
    for_coach,
    km_splits,
    read_points,
    zone_times,
)
from coach.web.charts import line_chart

START = datetime(2026, 11, 15, 5, 0, tzinfo=UTC)


def points(seconds_per_km: list[int], hr: int = 150) -> list[Point]:
    """One point every 100 m at a steady pace within each km."""
    result = [Point(0, 0, hr, 10.0, 170.0)]
    elapsed, meters = 0.0, 0.0
    for pace in seconds_per_km:
        for _ in range(10):
            elapsed += pace / 10
            meters += 100
            result.append(Point(elapsed, meters, hr, 10.0 + meters / 1000, 170.0))
    return result


def test_splits_follow_each_km_and_its_pace():
    splits = km_splits(points([300, 290, 310]))
    assert [round(s.pace) for s in splits] == [300, 290, 310]
    assert [s.number for s in splits] == [1, 2, 3]
    assert all(s.meters == 1000 for s in splits)


def test_short_tail_is_kept_tiny_tail_dropped():
    track = points([300, 300])
    track.append(Point(track[-1].seconds + 90, 2300, 150, None, None))
    assert km_splits(track)[-1].meters == pytest.approx(300)
    track[-1] = Point(track[-2].seconds + 15, 2050, 150, None, None)
    assert len(km_splits(track)) == 2


def test_split_elevation_gain_counts_only_climbing():
    assert km_splits(points([300]))[0].elevation_gain == pytest.approx(1.0)


def test_zone_times_sum_to_the_run():
    track = points([300, 300], hr=150)
    zones = [HrZone(1, 100, 140), HrZone(2, 140, 160), HrZone(3, 160, 200)]
    result = zone_times(track, zones)
    assert [round(z.share, 2) for z in result] == [0, 1, 0]
    assert sum(z.seconds for z in result) == pytest.approx(600)


def write_fit(path: Path) -> None:
    encoder = Encoder()
    encoder.on_mesg(
        0,
        {
            "type": "activity",
            "manufacturer": "development",
            "product": 0,
            "serial_number": 1,
            "time_created": convert_datetime_to_timestamp(START),
        },
    )
    for second in range(0, 1201, 10):
        encoder.on_mesg(
            20,
            {
                "timestamp": convert_datetime_to_timestamp(START + timedelta(seconds=second)),
                "distance": second * 3.3333,  # meters; the encoder applies the FIT scale
                "heart_rate": 140 + second // 60,
                "cadence": 86,
                "fractional_cadence": 0.5,
                "enhanced_altitude": 0,
            },
        )
    path.write_bytes(encoder.close())


def test_reads_a_real_fit_file_and_doubles_running_cadence(tmp_path: Path):
    path = tmp_path / "run.fit"
    write_fit(path)
    track = read_points(path.read_bytes())
    assert len(track) == 121
    assert track[-1].meters == pytest.approx(4000, abs=1)
    assert track[0].cadence_spm == pytest.approx(173)


def test_analysis_for_page_and_coach(tmp_path: Path):
    path = tmp_path / "run.fit"
    write_fit(path)
    activity = Activity(id=uuid.uuid4(), started_at=START, sport="running", fit_path=str(path))
    profile = AthleteProfile(max_hr=190, resting_hr=50)
    result = analyze(activity, profile)
    assert result.has_detail
    assert len(result.splits) == 4
    assert result.avg_cadence == 173
    assert len(result.zones) == 5
    coach = for_coach(result)
    assert coach["splits"][0]["pace_min_per_km"] == "5:00"
    assert "position_lat" not in str(coach)
    assert line_chart(result.hr_series) is not None


def test_missing_or_broken_files_degrade_gracefully(tmp_path: Path):
    activity = Activity(id=uuid.uuid4(), started_at=START, sport="running", fit_path=None)
    assert analyze(activity, AthleteProfile()).has_detail is False
    broken = tmp_path / "broken.fit"
    broken.write_bytes(b"not a fit file")
    activity.fit_path = str(broken)
    assert analyze(activity, AthleteProfile()).has_detail is False
    assert for_coach(analyze(activity, AthleteProfile())) == {}
