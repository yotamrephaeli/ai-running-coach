import uuid
from datetime import UTC, date, datetime, timedelta

from coach.db.models import Activity
from coach.services.training import weekly_km
from coach.web.charts import HEIGHT, weekly_chart

TODAY = date(2026, 11, 18)  # a Wednesday; its week starts Sunday Nov 15


def run(day: date, km: float, sport: str = "running") -> Activity:
    return Activity(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        provider="mock",
        provider_activity_id=str(uuid.uuid4()),
        started_at=datetime.combine(day, datetime.min.time(), UTC),
        sport=sport,
        distance_meters=km * 1000,
    )


def test_weekly_km_buckets_sunday_weeks_and_skips_other_sports():
    rows = [
        run(date(2026, 11, 15), 8),  # this week's Sunday
        run(date(2026, 11, 18), 10),
        run(date(2026, 11, 14), 5),  # last week's Saturday
        run(date(2026, 11, 16), 40, "cycling"),
        run(TODAY - timedelta(weeks=20), 9),  # outside the window
    ]
    weeks = weekly_km(rows, TODAY, 4)
    assert [w for w, _ in weeks] == [
        date(2026, 10, 25),
        date(2026, 11, 1),
        date(2026, 11, 8),
        date(2026, 11, 15),
    ]
    assert [km for _, km in weeks] == [0, 0, 5, 18]


def test_chart_puts_this_week_first_and_labels_selectively():
    weeks = [(date(2026, 11, 1), 30.0), (date(2026, 11, 8), 42.0), (date(2026, 11, 15), 12.0)]
    chart = weekly_chart(weeks)
    assert [b.week for b in chart.bars] == [w for w, _ in reversed(weeks)]
    assert chart.bars[0].is_current
    assert [b.show_value for b in chart.bars] == [True, True, False]  # this week + the peak
    assert [t.value for t in chart.ticks] == [0, 25, 50]


def test_only_the_first_of_equal_peaks_is_labeled():
    weeks = [(date(2026, 11, 1), 40.0), (date(2026, 11, 8), 40.0), (date(2026, 11, 15), 0.0)]
    assert [b.show_value for b in weekly_chart(weeks).bars] == [False, True, False]


def test_bars_are_thin_and_grow_from_the_baseline():
    chart = weekly_chart([(date(2026, 11, 8), 50.0), (date(2026, 11, 15), 0.0)])
    tallest, empty = chart.bars[1], chart.bars[0]
    assert tallest.y + tallest.height == chart.baseline
    assert tallest.path.startswith(f"M{tallest.x:.1f},{chart.baseline:.1f}")
    assert empty.path == ""
    assert 0 < chart.baseline < HEIGHT


def test_empty_history_still_draws_an_axis():
    chart = weekly_chart([(date(2026, 11, 15), 0.0)])
    assert [t.value for t in chart.ticks] == [0, 5, 10]
