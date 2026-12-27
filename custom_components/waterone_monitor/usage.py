"""Turn the monitor's readings into hourly statistics. Has no Home Assistant imports."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo

HOUR = timedelta(hours=1)
TOLERANCE = 1e-4
GALLON_TOLERANCE = 0.5


@dataclass(frozen=True)
class Row:
    """One hour: the amount used in it, and the running total at its end."""

    state: float
    sum: float


def day_hours(day: date, tz: tzinfo) -> list[datetime]:
    """Return the UTC start of every real hour in a local day (23, 24 or 25 of them)."""
    current = datetime.combine(day, time(), tz).astimezone(UTC)
    end = datetime.combine(day + timedelta(days=1), time(), tz).astimezone(UTC)
    hours = []
    while current < end:
        hours.append(current)
        current += HOUR
    return hours


def drop_placeholders(
    values: Sequence[float | None], total: float
) -> Sequence[float | None]:
    """Return a day's hours with the monitor's placeholder readings set to zero.

    The monitor has stored a made-up value, such as 57.5, for hours that used no water. The
    meter reports whole gallons, so a value is only taken for a placeholder if it has a
    fraction and the day matches its own total exactly without it.
    """
    excess = sum(v for v in values if v is not None) - total
    if excess < GALLON_TOLERANCE:
        return values
    for value in {v for v in values if v is not None and not float(v).is_integer()}:
        if abs(excess - value * values.count(value)) < GALLON_TOLERANCE:
            return [0.0 if v == value else v for v in values]
    return values


def hourly_usage(
    hourly: Mapping[date, Sequence[float | None]],
    daily: Mapping[date, float],
    tz: tzinfo,
    now: datetime,
) -> dict[datetime, float]:
    """Return gallons per real hour, keyed by the hour's UTC start.

    Hours with no reading share whatever part of the day's total the known hours do not
    account for. That one rule covers a day with no hourly data (spread evenly), a day with
    a few hours missing, and the repeated 1 AM when clocks go back: the monitor has one
    slot for it, so the second one gets the remainder.

    When clocks go forward, 2 AM does not exist. A reading there is counted at 3 AM.
    """
    usage: dict[datetime, float] = {}
    for day in sorted(hourly.keys() | daily.keys()):
        known: dict[datetime, float] = {}
        values = hourly.get(day, ())
        if day in daily:
            values = drop_placeholders(values, daily[day])
        for hour, gallons in enumerate(values):
            if gallons is None:
                continue
            start = datetime.combine(day, time(hour), tz).astimezone(UTC)
            known[start] = known.get(start, 0.0) + max(gallons, 0.0)

        if day in daily:
            missing = [h for h in day_hours(day, tz) if h not in known and h <= now]
            remainder = max(daily[day] - sum(known.values()), 0.0)
            for start in missing:
                known[start] = remainder / len(missing)

        usage.update({start: round(gallons, 4) for start, gallons in known.items()})
    return usage


def merge_usage(
    existing: Mapping[datetime, Row], new: Mapping[datetime, float]
) -> dict[datetime, float]:
    """Overlay new readings on imported ones.

    Hours the monitor no longer has (for example after its database was reset) are kept, so
    the running total never drops.
    """
    return {start: row.state for start, row in existing.items()} | dict(new)


def hourly_cost(
    usage: Mapping[datetime, float],
    existing_usage: Mapping[datetime, Row],
    existing_cost: Mapping[datetime, Row],
    rate: float,
) -> dict[datetime, float]:
    """Return cost per hour. rate is in dollars per 1,000 gallons.

    An hour that is already priced keeps its price unless its reading was revised, so a new
    rate applies from now on and does not rewrite what older water cost.
    """
    cost = {start: row.state for start, row in existing_cost.items()}
    for start, gallons in usage.items():
        old = existing_usage.get(start)
        if start in cost and old and abs(old.state - gallons) < TOLERANCE:
            continue
        cost[start] = round(gallons * rate / 1000, 6)
    return cost


def changed_rows(
    amounts: Mapping[datetime, float], existing: Mapping[datetime, Row]
) -> list[tuple[datetime, Row]]:
    """Return the rows to write: everything from the first hour that differs.

    Later rows must be rewritten too, because each running total includes earlier hours.
    """
    rows: list[tuple[datetime, Row]] = []
    total = 0.0
    for start in sorted(amounts):
        total += amounts[start]
        old = existing.get(start)
        if (
            rows
            or old is None
            or abs(old.state - amounts[start]) >= TOLERANCE
            or abs(old.sum - total) >= TOLERANCE
        ):
            rows.append((start, Row(amounts[start], round(total, 6))))
    return rows
