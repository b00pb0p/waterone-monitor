"""Tests for turning readings into hourly statistics."""

from datetime import UTC, date, datetime, timedelta
from itertools import pairwise
from zoneinfo import ZoneInfo

import pytest

from custom_components.waterone_monitor.usage import (
    Row,
    changed_rows,
    day_hours,
    drop_placeholders,
    hourly_cost,
    hourly_usage,
    merge_usage,
)

TZ = ZoneInfo("America/Chicago")
NOW = datetime(2027, 1, 1, tzinfo=UTC)
DAY = date(2026, 6, 2)
SPRING = date(2026, 3, 8)
FALL = date(2026, 11, 1)


def as_rows(amounts: dict[datetime, float]) -> dict[datetime, Row]:
    return dict(changed_rows(amounts, {}))


def test_hours_are_placed_at_the_local_hour() -> None:
    usage = hourly_usage({DAY: [float(h) for h in range(24)]}, {}, TZ, NOW)
    assert len(usage) == 24
    assert usage[datetime(2026, 6, 2, 5, tzinfo=UTC)] == 0  # midnight CDT
    assert usage[datetime(2026, 6, 2, 12, tzinfo=UTC)] == 7  # 7 AM CDT


@pytest.mark.parametrize(("day", "count"), [(DAY, 24), (SPRING, 23), (FALL, 25)])
def test_hours_in_day(day: date, count: int) -> None:
    hours = day_hours(day, TZ)
    assert len(hours) == count
    assert all(b - a == timedelta(hours=1) for a, b in pairwise(hours))


def test_spring_forward_moves_the_missing_hour_and_loses_nothing() -> None:
    values = [1.0] * 24
    values[2], values[3] = 10.0, 20.0
    usage = hourly_usage({SPRING: values}, {SPRING: sum(values)}, TZ, NOW)
    assert sorted(usage) == day_hours(SPRING, TZ)
    assert usage[datetime(2026, 3, 8, 8, tzinfo=UTC)] == 30  # 3 AM CDT
    assert sum(usage.values()) == sum(values)


def test_spring_forward_with_no_2am_reading() -> None:
    values: list[float | None] = [1.0] * 24
    values[2] = None
    usage = hourly_usage({SPRING: values}, {SPRING: 23.0}, TZ, NOW)
    assert sorted(usage) == day_hours(SPRING, TZ)
    assert set(usage.values()) == {1.0}


def test_fall_back_gives_the_second_1am_the_remainder() -> None:
    usage = hourly_usage({FALL: [2.0] * 24}, {FALL: 55.0}, TZ, NOW)
    assert sorted(usage) == day_hours(FALL, TZ)
    assert usage[datetime(2026, 11, 1, 6, tzinfo=UTC)] == 2  # 1 AM CDT
    assert usage[datetime(2026, 11, 1, 7, tzinfo=UTC)] == 7  # 1 AM CST
    assert usage[datetime(2026, 11, 1, 8, tzinfo=UTC)] == 2  # 2 AM CST


@pytest.mark.parametrize(("day", "count"), [(DAY, 24), (SPRING, 23), (FALL, 25)])
def test_day_without_hourly_is_spread_evenly(day: date, count: int) -> None:
    usage = hourly_usage({}, {day: count * 3.0}, TZ, NOW)
    assert len(usage) == count
    assert set(usage.values()) == {3.0}


def test_missing_hours_share_the_rest_of_the_day() -> None:
    values: list[float | None] = [5.0] * 24
    values[10] = values[11] = None
    usage = hourly_usage({DAY: values}, {DAY: 130.0}, TZ, NOW)
    assert usage[datetime(2026, 6, 2, 15, tzinfo=UTC)] == 10
    assert usage[datetime(2026, 6, 2, 16, tzinfo=UTC)] == 10
    assert sum(usage.values()) == 130


def test_hours_above_the_daily_total_do_not_go_negative() -> None:
    values: list[float | None] = [5.0] * 23 + [None]
    usage = hourly_usage({DAY: values}, {DAY: 100.0}, TZ, NOW)
    assert min(usage.values()) == 0


def test_missing_hours_without_a_daily_total_are_left_out() -> None:
    usage = hourly_usage({DAY: [None] * 23 + [4.0]}, {}, TZ, NOW)
    assert usage == {datetime(2026, 6, 3, 4, tzinfo=UTC): 4.0}


def test_nothing_is_filled_in_the_future() -> None:
    now = datetime(2026, 6, 2, 8, 30, tzinfo=UTC)  # 3:30 AM CDT
    usage = hourly_usage({}, {DAY: 40.0}, TZ, now)
    assert len(usage) == 4
    assert max(usage) < now
    assert sum(usage.values()) == 40


def test_running_sum_continues_over_a_gap() -> None:
    usage = hourly_usage({}, {date(2026, 6, 1): 24.0, date(2026, 6, 4): 48.0}, TZ, NOW)
    rows = changed_rows(usage, {})
    sums = [row.sum for _, row in rows]
    assert len(rows) == 48  # the two days between have no rows
    assert sums == sorted(sums)
    assert sums[23] == pytest.approx(24)
    assert sums[24] == pytest.approx(26)
    assert sums[-1] == pytest.approx(72)


def test_unchanged_history_writes_nothing() -> None:
    usage = hourly_usage({DAY: [1.1] * 24}, {}, TZ, NOW)
    assert changed_rows(usage, as_rows(usage)) == []


def test_revised_reading_rewrites_only_from_that_hour() -> None:
    usage = hourly_usage({DAY: [1.0] * 24}, {}, TZ, NOW)
    existing = as_rows(usage)
    revised = datetime(2026, 6, 2, 15, tzinfo=UTC)
    usage[revised] = 6.0
    rows = changed_rows(usage, existing)
    assert rows[0] == (revised, Row(6.0, 16.0))
    assert len(rows) == 14
    assert rows[-1][1].sum == 29


def test_hourly_data_replaces_an_earlier_even_spread() -> None:
    existing = as_rows(hourly_usage({}, {DAY: 48.0}, TZ, NOW))
    values = [0.0] * 24
    values[7] = 48.0
    new = merge_usage(existing, hourly_usage({DAY: values}, {DAY: 48.0}, TZ, NOW))
    final = existing | dict(changed_rows(new, existing))
    assert final[datetime(2026, 6, 2, 11, tzinfo=UTC)] == Row(0.0, 0.0)
    assert final[datetime(2026, 6, 2, 12, tzinfo=UTC)] == Row(48.0, 48.0)
    assert max(row.sum for row in final.values()) == 48


def test_older_history_added_later_shifts_every_sum() -> None:
    existing = as_rows(hourly_usage({}, {DAY: 24.0}, TZ, NOW))
    more = hourly_usage({}, {DAY: 24.0, date(2026, 6, 1): 24.0}, TZ, NOW)
    rows = changed_rows(merge_usage(existing, more), existing)
    assert len(rows) == 48
    assert rows[-1][1].sum == pytest.approx(48)


def test_history_the_monitor_lost_is_kept() -> None:
    both = {date(2026, 6, 1): 24.0, DAY: 24.0}
    existing = as_rows(hourly_usage({}, both, TZ, NOW))
    after_reset = hourly_usage({}, {DAY: 24.0, date(2026, 6, 3): 24.0}, TZ, NOW)
    rows = changed_rows(merge_usage(existing, after_reset), existing)
    assert len(rows) == 24
    assert rows[-1][1].sum == pytest.approx(72)


def test_cost_uses_the_rate_per_thousand_gallons() -> None:
    hour = datetime(2026, 6, 2, 12, tzinfo=UTC)
    assert hourly_cost({hour: 500.0}, {}, {}, 8.0) == {hour: 4.0}


def test_new_rate_only_prices_new_and_revised_hours() -> None:
    first = datetime(2026, 6, 2, 12, tzinfo=UTC)
    second, third = first + timedelta(hours=1), first + timedelta(hours=2)
    old_usage = as_rows({first: 1000.0, second: 1000.0})
    old_cost = as_rows({first: 5.0, second: 5.0})
    cost = hourly_cost(
        {first: 1000.0, second: 2000.0, third: 1000.0}, old_usage, old_cost, 6.0
    )
    assert cost == {first: 5.0, second: 12.0, third: 6.0}


def test_placeholder_hours_count_as_zero() -> None:
    values = [10.0] * 20 + [57.5] * 4
    usage = hourly_usage({DAY: values}, {DAY: 200.0}, TZ, NOW)
    assert sum(usage.values()) == 200
    assert list(usage.values())[-4:] == [0, 0, 0, 0]


def test_a_single_placeholder_is_found() -> None:
    assert drop_placeholders([5.0, 178.5, None], 5.0) == [5.0, 0.0, None]


@pytest.mark.parametrize(
    ("values", "total"),
    [
        ([9.0, 9.0, 20.0], 20.0),  # whole gallons are real, even if they explain the gap
        ([57.5, 57.5, 20.0], 60.0),  # removing them does not give the day's total
        ([57.5, 20.0], 77.5),  # nothing to explain
        ([57.5, 20.0], 300.0),  # the hours are below the total
    ],
)
def test_other_readings_are_left_alone(values: list[float], total: float) -> None:
    assert drop_placeholders(values, total) == values


def test_imported_placeholders_are_corrected() -> None:
    values = [10.0] * 20 + [57.5] * 4
    later = DAY + timedelta(days=1)
    hourly = {DAY: values, later: [1.0] * 24}
    old = as_rows(hourly_usage(hourly, {}, TZ, NOW))
    new = hourly_usage(hourly, {DAY: 200.0, later: 24.0}, TZ, NOW)
    merged = merge_usage(old, new)
    rows = dict(old) | dict(changed_rows(merged, old))
    assert max(row.sum for row in rows.values()) == 224
