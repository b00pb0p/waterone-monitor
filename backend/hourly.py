"""Clean-up of hourly readings before they are stored."""

TOLERANCE = 0.5  # gallons


def flag_placeholders(records, chart_max):
    """Mark the readings that may be placeholder bars.

    The portal's hourly chart draws an hour with no use as a bar half as tall as the chart's
    highest hour, so the value looks like a real reading.
    """
    for r in records:
        r["maybe_placeholder"] = r["gallons"] > 0 and r["gallons"] == chart_max / 2
    return records


def zero_placeholders(hours, total, suspects=()):
    """Return {hour: gallons} for one day with placeholder bars set to 0.

    A value is only treated as a placeholder if the day adds up to its own total without it.
    Candidates are the values flagged when the chart was read, and any value with a fraction
    (the meter reports whole gallons, so half of an odd maximum gives itself away).
    """
    if total is None:
        return hours
    excess = sum(hours.values()) - total
    if excess < TOLERANCE:
        return hours
    candidates = {hours[h] for h in suspects if h in hours}
    candidates |= {v for v in hours.values() if v != int(v)}
    for value in sorted(candidates):
        # A flagged whole number can also be a real reading in another hour, so only the
        # flagged hours count for it. A fraction is never real, so every match counts.
        found = [h for h, v in hours.items() if v == value and (v != int(v) or h in suspects)]
        if found and abs(excess - value * len(found)) < TOLERANCE:
            return {h: 0.0 if h in found else v for h, v in hours.items()}
    return hours
