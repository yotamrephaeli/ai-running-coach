"""Server-rendered SVG chart geometry. Templates draw it; no scripts or inline styles needed."""

import math
from dataclasses import dataclass
from datetime import date

WIDTH = 640
HEIGHT = 200
TOP = 22  # room for the value label above the tallest bar
BOTTOM = 26  # room for week labels
AXIS = 34  # room for y tick labels, on the left
BAR = 24  # mark spec: bars are at most 24px thick
RADIUS = 4  # mark spec: 4px rounded data end, square at the baseline


@dataclass(frozen=True)
class Bar:
    x: float
    y: float
    height: float
    path: str
    week: date
    km: float
    label_x: float
    show_value: bool
    is_current: bool


@dataclass(frozen=True)
class Tick:
    y: float
    value: int


@dataclass(frozen=True)
class WeeklyChart:
    width: int
    height: int
    baseline: float
    plot_left: float
    plot_right: float
    bars: list[Bar]
    ticks: list[Tick]


def _nice_max(value: float) -> int:
    """Rounds up to a clean axis top: 10, 20, 50, 100 steps."""
    if value <= 0:
        return 10
    step = 10 if value <= 60 else 20 if value <= 120 else 50
    return int(math.ceil(value / step) * step)


def _bar_path(x: float, top: float, bottom: float) -> str:
    """A column with a rounded top and a square foot on the baseline."""
    radius = min(RADIUS, (bottom - top) / 2, BAR / 2)
    if bottom - top < 1:
        return ""
    right = x + BAR
    return (
        f"M{x:.1f},{bottom:.1f}V{top + radius:.1f}"
        f"Q{x:.1f},{top:.1f} {x + radius:.1f},{top:.1f}"
        f"H{right - radius:.1f}Q{right:.1f},{top:.1f} {right:.1f},{top + radius:.1f}"
        f"V{bottom:.1f}Z"
    )


@dataclass(frozen=True)
class LineChart:
    width: int
    height: int
    baseline: float
    plot_left: float
    plot_right: float
    points: str  # SVG polyline points
    area: str  # SVG polygon points for the 10% wash
    ticks: list[Tick]
    x_ticks: list[tuple[float, str]]


def line_chart(series: list[tuple[float, int]]) -> LineChart | None:
    """One series over distance; km grows right to left to match the Hebrew page."""
    if len(series) < 2:
        return None
    low = min(v for _, v in series)
    high = max(v for _, v in series)
    floor = int(math.floor(low / 10) * 10)
    ceiling = int(math.ceil(high / 10) * 10) or floor + 10
    if ceiling == floor:
        ceiling += 10
    baseline = HEIGHT - BOTTOM
    plot_left, plot_right = AXIS, WIDTH - 4
    span = series[-1][0] - series[0][0] or 1

    def x(km: float) -> float:
        return plot_right - (km - series[0][0]) / span * (plot_right - plot_left)

    def y(value: float) -> float:
        return baseline - (value - floor) / (ceiling - floor) * (baseline - TOP)

    coords = [f"{x(km):.1f},{y(v):.1f}" for km, v in series]
    area = " ".join(
        [f"{x(series[0][0]):.1f},{baseline:.1f}", *coords, f"{x(series[-1][0]):.1f},{baseline:.1f}"]
    )
    ticks = [
        Tick(y=y(value), value=value) for value in (floor, round((floor + ceiling) / 2), ceiling)
    ]
    whole_km = range(int(series[0][0]) + 1, int(series[-1][0]) + 1)
    step = max(len(whole_km) // 6, 1)
    x_ticks = [(x(km), str(km)) for km in list(whole_km)[::step]]
    return LineChart(
        WIDTH, HEIGHT, baseline, plot_left, plot_right, " ".join(coords), area, ticks, x_ticks
    )


def weekly_chart(weeks: list[tuple[date, float]]) -> WeeklyChart:
    """Newest week on the left, so time reads right to left like the Hebrew page."""
    top_value = _nice_max(max((km for _, km in weeks), default=0))
    baseline = HEIGHT - BOTTOM
    plot_left, plot_right = AXIS, WIDTH - 4
    slot = (plot_right - plot_left) / max(len(weeks), 1)
    newest_first = list(reversed(weeks))
    peak = max((km for _, km in weeks), default=0)
    peak_index = next((i for i, (_, km) in enumerate(newest_first) if km == peak), -1)
    bars = []
    for index, (week, km) in enumerate(newest_first):
        x = plot_left + slot * index + (slot - BAR) / 2
        height = (baseline - TOP) * km / top_value
        top = baseline - height
        is_current = index == 0
        bars.append(
            Bar(
                x=x,
                y=top,
                height=height,
                path=_bar_path(x, top, baseline),
                week=week,
                km=km,
                label_x=x + BAR / 2,
                # Label selectively: this week and the peak only.
                show_value=km > 0 and (is_current or index == peak_index),
                is_current=is_current,
            )
        )
    ticks = [
        Tick(y=baseline - (baseline - TOP) * fraction, value=round(top_value * fraction))
        for fraction in (0, 0.5, 1)
    ]
    return WeeklyChart(WIDTH, HEIGHT, baseline, plot_left, plot_right, bars, ticks)
