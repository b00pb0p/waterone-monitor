"""Data coordinator for the WaterOne Monitor integration."""

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, tzinfo
import logging
from typing import override

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    statistics_during_period,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_URL, CONF_USERNAME, UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
    UpdateFailedUnreachable,
)
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import VolumeConverter

from .api import (
    LeakWatch,
    Settings,
    Status,
    Summary,
    WaterOneAuthError,
    WaterOneClient,
    WaterOneConnectionError,
    WaterOneError,
)
from .const import (
    DOMAIN,
    FAST_POLLS_AFTER_FETCH,
    FAST_SCAN_INTERVAL,
    SCAN_INTERVAL,
    STATISTIC_COST,
    STATISTIC_WATER,
)
from .usage import Row, changed_rows, hourly_cost, hourly_usage, merge_usage

_LOGGER = logging.getLogger(__name__)

type WaterOneConfigEntry = ConfigEntry[WaterOneCoordinator]

WATER_METADATA = StatisticMetaData(
    mean_type=StatisticMeanType.NONE,
    has_sum=True,
    name="WaterOne water consumption",
    source=DOMAIN,
    statistic_id=STATISTIC_WATER,
    unit_class=VolumeConverter.UNIT_CLASS,
    unit_of_measurement=UnitOfVolume.GALLONS,
)
COST_METADATA = StatisticMetaData(
    mean_type=StatisticMeanType.NONE,
    has_sum=True,
    name="WaterOne water cost",
    source=DOMAIN,
    statistic_id=STATISTIC_COST,
    unit_class=None,
    unit_of_measurement=None,
)


@dataclass(frozen=True)
class WaterOneData:
    """Everything read in one poll."""

    status: Status
    summary: Summary
    leakwatch: LeakWatch
    settings: Settings


class WaterOneCoordinator(DataUpdateCoordinator[WaterOneData]):
    """Polls the monitor and imports its history into long-term statistics."""

    config_entry: WaterOneConfigEntry

    def __init__(self, hass: HomeAssistant, entry: WaterOneConfigEntry) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=SCAN_INTERVAL,
            always_update=False,
        )
        self.client = WaterOneClient(
            async_get_clientsession(hass),
            entry.data[CONF_URL],
            entry.data.get(CONF_USERNAME),
            entry.data.get(CONF_PASSWORD),
        )
        self._fast_polls = 0
        self._imported: tuple[object, ...] | None = None

    @override
    async def _async_update_data(self) -> WaterOneData:
        """Read the monitor. Never starts a fetch from the utility."""
        try:
            status = await self.client.async_get_status()
            summary, leakwatch, settings = await asyncio.gather(
                self.client.async_get_summary(),
                self.client.async_get_leakwatch(),
                self.client.async_get_settings(),
            )
        except WaterOneAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except WaterOneConnectionError as err:
            raise UpdateFailedUnreachable(str(err)) from err
        except WaterOneError as err:
            raise UpdateFailed(str(err)) from err

        fast = status.scrape_running or self._fast_polls > 0
        self._fast_polls = max(self._fast_polls - 1, 0)
        self.update_interval = FAST_SCAN_INTERVAL if fast else SCAN_INTERVAL

        # Every fetch adds a log row, so a new id means the readings may have changed.
        # Hourly readings are saved after that row, so wait until the fetch has finished.
        version = (status.last_scrape_id, status.latest_data, settings.water_rate)
        if not status.scrape_running and version != self._imported:
            try:
                await self._async_import_statistics(settings)
            except WaterOneAuthError as err:
                raise ConfigEntryAuthFailed(str(err)) from err
            except WaterOneError as err:
                _LOGGER.warning("Could not import water history, will retry: %s", err)
            else:
                self._imported = version

        return WaterOneData(status, summary, leakwatch, settings)

    async def async_start_fetch(self) -> None:
        """Start a fetch from the utility and follow it closely until it is done."""
        await self.client.async_start_fetch()
        self._fast_polls = FAST_POLLS_AFTER_FETCH
        await self.async_request_refresh()

    async def _async_time_zone(self, settings: Settings) -> tzinfo:
        """Return the monitor's time zone, which its hours are in."""
        if settings.timezone:
            if tz := await dt_util.async_get_time_zone(settings.timezone):
                return tz
            _LOGGER.warning("Unknown monitor time zone %s", settings.timezone)
        return dt_util.get_default_time_zone()

    async def _async_import_statistics(self, settings: Settings) -> None:
        """Bring long-term statistics in line with all of the monitor's history.

        The whole history is compared each time (about once a day) and only rows from the
        first difference on are written. Revised readings, late hourly data and older
        history added by a backfill are all picked up that way.
        """
        if settings.oldest_data is None:
            return
        tz = await self._async_time_zone(settings)
        now = dt_util.utcnow()
        # The monitor counts back from its own date, so allow a little extra.
        days = (now.date() - settings.oldest_data).days + 2
        hourly, daily = await asyncio.gather(
            self.client.async_get_hourly(days), self.client.async_get_daily(days)
        )

        existing = await get_instance(self.hass).async_add_executor_job(
            self._existing_rows
        )
        old_water, old_cost = existing[STATISTIC_WATER], existing[STATISTIC_COST]

        water = merge_usage(old_water, hourly_usage(hourly, daily, tz, now))
        self._write(WATER_METADATA, changed_rows(water, old_water))
        if settings.water_rate:
            cost = hourly_cost(water, old_water, old_cost, settings.water_rate)
            self._write(COST_METADATA, changed_rows(cost, old_cost))

    def _existing_rows(self) -> dict[str, dict[datetime, Row]]:
        """Return the rows already imported. Runs in the recorder's executor."""
        ids = {STATISTIC_WATER, STATISTIC_COST}
        found = statistics_during_period(
            self.hass,
            dt_util.utc_from_timestamp(0),
            None,
            ids,
            "hour",
            {VolumeConverter.UNIT_CLASS: UnitOfVolume.GALLONS},
            {"state", "sum"},
        )
        return {
            statistic_id: {
                datetime.fromtimestamp(row["start"], UTC): Row(
                    row.get("state") or 0.0, row.get("sum") or 0.0
                )
                for row in found.get(statistic_id, [])
            }
            for statistic_id in ids
        }

    def _write(
        self, metadata: StatisticMetaData, rows: list[tuple[datetime, Row]]
    ) -> None:
        if not rows:
            return
        _LOGGER.debug(
            "Writing %d hours to %s from %s",
            len(rows),
            metadata["statistic_id"],
            rows[0][0],
        )
        async_add_external_statistics(
            self.hass,
            metadata.copy(),
            [
                StatisticData(start=start, state=row.state, sum=row.sum)
                for start, row in rows
            ],
        )
