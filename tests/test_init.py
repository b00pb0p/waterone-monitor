"""Tests against a real Home Assistant core and recorder, with a fake monitor."""

from datetime import UTC, datetime, timedelta

from homeassistant.components.energy.data import async_get_manager
from homeassistant.components.energy.validate import async_validate
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.recorder import get_instance
from homeassistant.setup import async_setup_component
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
import pytest
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.waterone_monitor.const import STATISTIC_COST, STATISTIC_WATER

START = datetime(2026, 6, 3, 13, tzinfo=UTC)  # 8 AM CDT, after the morning fetch

pytestmark = [
    pytest.mark.usefixtures("custom_integrations"),
    pytest.mark.freeze_time(START),
]


async def setup(hass, entry) -> None:
    hass.config.units = US_CUSTOMARY_SYSTEM
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await settle(hass)


async def settle(hass) -> None:
    await hass.async_block_till_done()
    await get_instance(hass).async_block_till_done()
    await hass.async_block_till_done()


async def tick(hass, freezer, delta: timedelta) -> None:
    freezer.tick(delta)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    await settle(hass)


async def read(hass, statistic_id: str) -> dict[datetime, tuple[float, float]]:
    found = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        datetime(2020, 1, 1, tzinfo=UTC),
        None,
        {statistic_id},
        "hour",
        None,
        {"state", "sum"},
    )
    return {
        datetime.fromtimestamp(row["start"], UTC): (row["state"], row["sum"])
        for row in found.get(statistic_id, [])
    }


def value(hass, entity: str) -> str:
    return hass.states.get(entity).state


async def test_entities(hass, monitor, entry) -> None:
    await setup(hass, entry)
    assert value(hass, "sensor.waterone_monitor_yesterday") == "120.0"
    assert value(hass, "sensor.waterone_monitor_month_to_date") == "220.0"
    assert value(hass, "sensor.waterone_monitor_projected_month") == "3300.0"
    assert value(hass, "sensor.waterone_monitor_latest_data") == "2026-06-02"
    assert value(hass, "sensor.waterone_monitor_overnight_baseline") == "0.4"
    assert value(hass, "binary_sensor.waterone_monitor_possible_leak") == "off"
    assert value(hass, "binary_sensor.waterone_monitor_over_daily_limit") == "off"
    assert value(hass, "binary_sensor.waterone_monitor_last_fetch_failed") == "off"
    assert hass.states.get("sensor.waterone_monitor_month_to_date_cost") is None
    assert monitor.calls("/api/scrape") == 0

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_problems_and_optional_sensors_appear(
    hass, monitor, entry, freezer
) -> None:
    await setup(hass, entry)
    monitor.leak["status"] = "leak"
    monitor.summary["yesterday_alert"] = True
    monitor.status["last_scrape"] |= {"id": 2, "success": 0}
    monitor.settings |= {"water_rate": 10.0, "monthly_goal": 4000.0}
    monitor.apply()
    await tick(hass, freezer, timedelta(minutes=31))
    assert value(hass, "binary_sensor.waterone_monitor_possible_leak") == "on"
    assert value(hass, "binary_sensor.waterone_monitor_over_daily_limit") == "on"
    assert value(hass, "binary_sensor.waterone_monitor_last_fetch_failed") == "on"
    assert value(hass, "sensor.waterone_monitor_month_to_date_cost") == "2.2"
    assert value(hass, "sensor.waterone_monitor_monthly_goal") == "4000.0"


async def test_watch_is_not_a_leak(hass, monitor, entry) -> None:
    monitor.leak["status"] = "watch"
    monitor.apply()
    await setup(hass, entry)
    assert value(hass, "binary_sensor.waterone_monitor_possible_leak") == "off"


async def test_backfill_then_revision(hass, monitor, entry, freezer) -> None:
    monitor.settings["water_rate"] = 10.0
    monitor.apply()
    await setup(hass, entry)

    water = await read(hass, STATISTIC_WATER)
    assert len(water) == 48
    # June 1 has only a daily total, June 2 has hourly readings.
    assert water[datetime(2026, 6, 1, 5, tzinfo=UTC)][0] == pytest.approx(
        100 / 24, abs=1e-3
    )
    assert water[datetime(2026, 6, 2, 5, tzinfo=UTC)][0] == 5
    assert water[max(water)][1] == pytest.approx(220, abs=0.01)
    cost = await read(hass, STATISTIC_COST)
    assert cost[max(cost)][1] == pytest.approx(2.2, abs=1e-3)

    # The next poll finds nothing new, so history is not read again.
    await tick(hass, freezer, timedelta(minutes=31))
    assert monitor.calls("/api/usage/hourly/grid") == 1

    # The next fetch revises June 2 and adds June 3.
    monitor.status["last_scrape"]["id"] = 2
    monitor.status["latest_data"] = "2026-06-03"
    monitor.grid["rows"]["2026-06-02"][7] = 25.0
    monitor.grid["rows"]["2026-06-03"] = [1.0] * 24
    monitor.daily["data"][1]["gallons"] = 140.0
    monitor.daily["data"].append({"date": "2026-06-03", "gallons": 24.0})
    monitor.apply()
    await tick(hass, freezer, timedelta(days=1))

    water = await read(hass, STATISTIC_WATER)
    assert len(water) == 72
    assert water[datetime(2026, 6, 2, 12, tzinfo=UTC)][0] == 25
    assert water[max(water)][1] == pytest.approx(264, abs=0.01)
    sums = [water[start][1] for start in sorted(water)]
    assert sums == sorted(sums)
    cost = await read(hass, STATISTIC_COST)
    assert cost[max(cost)][1] == pytest.approx(2.64, abs=1e-3)


async def test_waits_for_a_running_fetch(hass, monitor, entry, freezer) -> None:
    monitor.status["scrape_running"] = True
    monitor.apply()
    await setup(hass, entry)
    assert await read(hass, STATISTIC_WATER) == {}

    monitor.status["scrape_running"] = False
    monitor.apply()
    await tick(hass, freezer, timedelta(seconds=65))  # fast polling during a fetch
    assert len(await read(hass, STATISTIC_WATER)) == 48


async def test_failed_import_keeps_sensors_and_retries(
    hass, monitor, entry, freezer
) -> None:
    good = monitor.grid
    monitor.grid = {"error": "x"}
    monitor.apply()
    await setup(hass, entry)
    assert value(hass, "sensor.waterone_monitor_yesterday") == "120.0"
    assert await read(hass, STATISTIC_WATER) == {}

    monitor.grid = good
    monitor.apply()
    await tick(hass, freezer, timedelta(minutes=31))
    assert len(await read(hass, STATISTIC_WATER)) == 48


async def test_monitor_goes_away(hass, monitor, entry, freezer) -> None:
    await setup(hass, entry)
    monitor.apply(http_status=500)
    await tick(hass, freezer, timedelta(minutes=31))
    assert value(hass, "sensor.waterone_monitor_yesterday") == "unavailable"


async def test_fetch_button(hass, monitor, entry) -> None:
    await setup(hass, entry)
    press = {"entity_id": "button.waterone_monitor_fetch_now"}
    await hass.services.async_call("button", "press", press, blocking=True)
    assert monitor.calls("/api/scrape") == 1

    monitor.scrape_status = 409
    monitor.apply()
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call("button", "press", press, blocking=True)
    assert err.value.translation_key == "fetch_running"


async def test_energy_dashboard_accepts_the_statistics(hass, monitor, entry) -> None:
    monitor.settings["water_rate"] = 10.0
    monitor.apply()
    await setup(hass, entry)
    assert await async_setup_component(hass, "energy", {})
    manager = await async_get_manager(hass)
    await manager.async_update(
        {
            "energy_sources": [
                {
                    "type": "water",
                    "stat_energy_from": STATISTIC_WATER,
                    "stat_cost": STATISTIC_COST,
                    "entity_energy_price": None,
                    "number_energy_price": None,
                }
            ]
        }
    )
    assert (await async_validate(hass)).as_dict()["energy_sources"] == [[]]


async def test_polling_never_starts_a_fetch(hass, monitor, entry, freezer) -> None:
    monitor.status["last_scrape"]["success"] = 0
    monitor.apply()
    await setup(hass, entry)
    for _ in range(18):
        await tick(hass, freezer, timedelta(minutes=31))
    assert monitor.calls("/api/status") == 19
    assert {call[0].upper() for call in monitor.mock.mock_calls} == {"GET"}
