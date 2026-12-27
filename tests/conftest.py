"""Shared fixtures: a fake monitor and a config entry."""

from collections.abc import Generator
from copy import deepcopy
from typing import Any

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.waterone_monitor.const import DOMAIN

URL = "http://monitor.test:5050"

STATUS = {
    "scrape_running": False,
    "last_scrape": {
        "id": 1,
        "run_at": "2026-06-03T11:00:00",
        "success": 1,
        "message": "",
    },
    "latest_data": "2026-06-02",
}
SUMMARY = {
    "yesterday_gallons": 120.0,
    "yesterday_alert": False,
    "month_total_gallons": 220.0,
    "month_days_recorded": 2,
    "month_projected": 3300,
    "threshold": 500.0,
}
LEAK = {"status": "clear", "baseline_gph": 0.4}
SETTINGS = {
    "timezone": "America/Chicago",
    "oldest_dtm": "2026-06-01",
    "water_rate": 0.0,
    "monthly_goal": 0.0,
}
GRID = {"dates": ["2026-06-02"], "rows": {"2026-06-02": [5.0] * 24}, "max": 5.0}
DAILY = {
    "data": [
        {"date": "2026-06-01", "gallons": 100.0, "temp": None},
        {"date": "2026-06-02", "gallons": 120.0, "temp": 75.0},
    ]
}


@pytest.fixture(autouse=True, scope="session")
def mock_bluetooth_adapters() -> None:
    """Replace the plugin's fixture: it fails on 2026.12, and Bluetooth is not used."""


class FakeMonitor:
    """The monitor's responses. Change an attribute, then call apply()."""

    def __init__(self, mock: AiohttpClientMocker) -> None:
        self.mock = mock
        self.status: dict[str, Any] = deepcopy(STATUS)
        self.summary: dict[str, Any] = deepcopy(SUMMARY)
        self.leak: dict[str, Any] = deepcopy(LEAK)
        self.settings: dict[str, Any] = deepcopy(SETTINGS)
        self.grid: dict[str, Any] = deepcopy(GRID)
        self.daily: dict[str, Any] = deepcopy(DAILY)
        self.scrape_status = 202
        self.apply()

    def apply(self, http_status: int = 200) -> None:
        self.mock.clear_requests()
        for path, body in {
            "/api/status": self.status,
            "/api/usage/summary": self.summary,
            "/api/usage/leakwatch": self.leak,
            "/api/settings": self.settings,
            "/api/usage/hourly/grid": self.grid,
            "/api/usage/daily": self.daily,
        }.items():
            self.mock.get(f"{URL}{path}", json=body, status=http_status)
        self.mock.post(f"{URL}/api/scrape", json={}, status=self.scrape_status)

    def calls(self, path: str) -> int:
        return sum(call[1].path == path for call in self.mock.mock_calls)


@pytest.fixture
def monitor(aioclient_mock: AiohttpClientMocker) -> FakeMonitor:
    return FakeMonitor(aioclient_mock)


@pytest.fixture
def entry() -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="WaterOne Monitor",
        data={"url": URL, "username": "", "password": ""},
    )


@pytest.fixture
def custom_integrations(
    recorder_mock: Any, enable_custom_integrations: None
) -> Generator[None]:
    """Load this integration. The recorder has to be set up first."""
    yield
