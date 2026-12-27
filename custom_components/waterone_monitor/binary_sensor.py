"""Binary sensors for the WaterOne Monitor integration."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import override

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import WaterOneConfigEntry, WaterOneData
from .entity import WaterOneEntity


def _leak(data: WaterOneData) -> bool | None:
    if data.leakwatch.status == "nodata":
        return None
    return data.leakwatch.status == "leak"


def _fetch_failed(data: WaterOneData) -> bool | None:
    ok = data.status.last_scrape_ok
    return None if ok is None else not ok


@dataclass(frozen=True, kw_only=True)
class WaterOneBinarySensorDescription(BinarySensorEntityDescription):
    """Describes a WaterOne binary sensor."""

    value_fn: Callable[[WaterOneData], bool | None]


BINARY_SENSORS = (
    WaterOneBinarySensorDescription(
        key="possible_leak",
        translation_key="possible_leak",
        device_class=BinarySensorDeviceClass.PROBLEM,
        value_fn=_leak,
    ),
    WaterOneBinarySensorDescription(
        key="over_daily_limit",
        translation_key="over_daily_limit",
        device_class=BinarySensorDeviceClass.PROBLEM,
        value_fn=lambda data: data.summary.yesterday_over_limit,
    ),
    WaterOneBinarySensorDescription(
        key="last_fetch_failed",
        translation_key="last_fetch_failed",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_fetch_failed,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WaterOneConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the binary sensors."""
    async_add_entities(
        WaterOneBinarySensor(entry.runtime_data, desc) for desc in BINARY_SENSORS
    )


class WaterOneBinarySensor(WaterOneEntity, BinarySensorEntity):
    """A WaterOne binary sensor."""

    entity_description: WaterOneBinarySensorDescription

    @property
    @override
    def is_on(self) -> bool | None:
        """Return the state."""
        return self.entity_description.value_fn(self.coordinator.data)
