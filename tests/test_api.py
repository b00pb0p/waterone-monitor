"""Tests for reading the monitor's API."""

from datetime import date

import aiohttp
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import pytest

from custom_components.waterone_monitor import api

from .conftest import LEAK, SETTINGS, STATUS, SUMMARY, URL


def test_status() -> None:
    status = api.parse_status(STATUS)
    assert status == api.Status(False, 1, True, date(2026, 6, 2))


def test_status_of_a_new_monitor() -> None:
    status = api.parse_status(
        {"scrape_running": True, "last_scrape": None, "latest_data": None}
    )
    assert status == api.Status(True, None, None, None)


@pytest.mark.parametrize("data", [None, [], "ok", {}, {"status": "ok"}])
def test_not_a_monitor(data: object) -> None:
    with pytest.raises(api.WaterOneResponseError):
        api.parse_status(data)


def test_summary_missing_yesterday_is_unknown_not_ok() -> None:
    summary = api.parse_summary(SUMMARY | {"yesterday_gallons": None})
    assert summary.yesterday_gallons is None
    assert summary.yesterday_over_limit is None


def test_summary_first_of_month_is_zero() -> None:
    summary = api.parse_summary(
        SUMMARY
        | {
            "month_total_gallons": None,
            "month_days_recorded": 0,
            "month_projected": None,
        }
    )
    assert summary.month_total_gallons == 0
    assert summary.month_projected_gallons is None


def test_leakwatch_without_nights_has_no_baseline() -> None:
    assert api.parse_leakwatch(LEAK).baseline_gph == 0.4
    empty = api.parse_leakwatch({"status": "nodata", "baseline_gph": 0.0})
    assert empty.baseline_gph is None


def test_settings_zero_means_not_set() -> None:
    settings = api.parse_settings(SETTINGS)
    assert settings.water_rate is None
    assert settings.monthly_goal is None
    assert settings.oldest_data == date(2026, 6, 1)
    # The older monitor does not send a time zone.
    assert api.parse_settings({"water_rate": 7.5}) == api.Settings(
        7.5, None, None, None
    )


def test_settings_do_not_keep_account_details() -> None:
    settings = api.parse_settings(
        SETTINGS | {"account_number": "SECRET-1", "meter_id": "SECRET-2"}
    )
    assert "SECRET" not in repr(settings)


def test_grid_skips_bad_values_and_pads_short_days() -> None:
    grid = api.parse_hourly_grid(
        {"rows": {"2026-06-02": [1, None, "x", 2.5], "nonsense": [1] * 24}}
    )
    assert list(grid) == [date(2026, 6, 2)]
    assert grid[date(2026, 6, 2)] == [1.0, None, None, 2.5] + [None] * 20


def test_daily_skips_bad_rows() -> None:
    daily = api.parse_daily(
        {"data": [{"date": "2026-06-02", "gallons": 7}, {"date": "2026-06-03"}, 4]}
    )
    assert daily == {date(2026, 6, 2): 7.0}


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("monitor.test:5050", "http://monitor.test:5050"),
        (" http://monitor.test:5050/ ", "http://monitor.test:5050"),
        ("https://home.test/water/?a=1#x", "https://home.test/water"),
    ],
)
def test_normalize_url(value: str, expected: str) -> None:
    assert api.normalize_url(value) == expected


@pytest.mark.parametrize("value", ["", "ftp://a.test", "http://", "http://u:p@a.test"])
def test_normalize_url_rejects(value: str) -> None:
    with pytest.raises(ValueError):
        api.normalize_url(value)


@pytest.mark.parametrize(
    ("response", "error"),
    [
        ({"status": 401}, api.WaterOneAuthError),
        ({"status": 409}, api.WaterOneBusyError),
        ({"status": 500}, api.WaterOneResponseError),
        ({"text": "<html>"}, api.WaterOneResponseError),
        ({"exc": aiohttp.ClientError()}, api.WaterOneConnectionError),
        ({"exc": TimeoutError()}, api.WaterOneConnectionError),
    ],
)
async def test_client_errors(hass, aioclient_mock, response, error) -> None:
    aioclient_mock.get(f"{URL}/api/status", **response)
    session = async_get_clientsession(hass)
    with pytest.raises(error):
        await api.WaterOneClient(session, URL).async_get_status()


async def test_client_sends_basic_auth_only_with_a_password(hass, monitor) -> None:
    session = async_get_clientsession(hass)
    await api.WaterOneClient(session, URL).async_get_status()
    await api.WaterOneClient(session, URL, "admin", "pw").async_get_status()
    headers = [call[3] for call in monitor.mock.mock_calls]
    assert "Authorization" not in headers[0]
    assert headers[1]["Authorization"] == "Basic YWRtaW46cHc="
