"""Constants for the WaterOne Monitor integration."""

from datetime import timedelta

DOMAIN = "waterone_monitor"

SCAN_INTERVAL = timedelta(minutes=30)
# Used while the monitor is fetching from the utility, so new data shows up promptly.
FAST_SCAN_INTERVAL = timedelta(minutes=1)
# Fast polls to make after "Fetch now", in case the first one is too early to see it running.
FAST_POLLS_AFTER_FETCH = 3

STATISTIC_WATER = f"{DOMAIN}:water_consumption"
STATISTIC_COST = f"{DOMAIN}:water_cost"
