"""Sensors for the WaterOne Monitor integration."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import override

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfVolume, UnitOfVolumeFlowRate
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import WaterOneConfigEntry, WaterOneData
from .entity import WaterOneEntity


@dataclass(frozen=True, kw_only=True)
class WaterOneSensorDescription(SensorEntityDescription):
    """Describes a WaterOne sensor."""

    value_fn: Callable[[WaterOneData], float | date | None]
    # Sensors for optional settings are added once the setting has a value.
    exists_fn: Callable[[WaterOneData], bool] = lambda data: True


def _month_cost(data: WaterOneData) -> float | None:
    gallons, rate = data.summary.month_total_gallons, data.settings.water_rate
    if gallons is None or rate is None:
        return None
    return round(gallons * rate / 1000, 2)


# The volume sensors have no state class on purpose: they describe past days, so long-term
# statistics recorded from them would land on the wrong day. The imported statistics are
# the ones to use in the Energy dashboard.
SENSORS = (
    WaterOneSensorDescription(
        key="yesterday",
        translation_key="yesterday",
        device_class=SensorDeviceClass.WATER,
        native_unit_of_measurement=UnitOfVolume.GALLONS,
        suggested_display_precision=0,
        value_fn=lambda data: data.summary.yesterday_gallons,
    ),
    WaterOneSensorDescription(
        key="month_to_date",
        translation_key="month_to_date",
        device_class=SensorDeviceClass.WATER,
        native_unit_of_measurement=UnitOfVolume.GALLONS,
        suggested_display_precision=0,
        value_fn=lambda data: data.summary.month_total_gallons,
    ),
    WaterOneSensorDescription(
        key="projected_month",
        translation_key="projected_month",
        device_class=SensorDeviceClass.WATER,
        native_unit_of_measurement=UnitOfVolume.GALLONS,
        suggested_display_precision=0,
        value_fn=lambda data: data.summary.month_projected_gallons,
    ),
    WaterOneSensorDescription(
        key="month_cost",
        translation_key="month_cost",
        device_class=SensorDeviceClass.MONETARY,
        suggested_display_precision=2,
        value_fn=_month_cost,
        exists_fn=lambda data: data.settings.water_rate is not None,
    ),
    WaterOneSensorDescription(
        key="monthly_goal",
        translation_key="monthly_goal",
        device_class=SensorDeviceClass.WATER,
        native_unit_of_measurement=UnitOfVolume.GALLONS,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.settings.monthly_goal,
        exists_fn=lambda data: data.settings.monthly_goal is not None,
    ),
    WaterOneSensorDescription(
        key="overnight_baseline",
        translation_key="overnight_baseline",
        device_class=SensorDeviceClass.VOLUME_FLOW_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfVolumeFlowRate.GALLONS_PER_HOUR,
        suggested_display_precision=1,
        value_fn=lambda data: data.leakwatch.baseline_gph,
    ),
    WaterOneSensorDescription(
        key="latest_data",
        translation_key="latest_data",
        device_class=SensorDeviceClass.DATE,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.status.latest_data,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WaterOneConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors."""
    coordinator = entry.runtime_data
    added: set[str] = set()

    @callback
    def _add_new() -> None:
        new = [
            description
            for description in SENSORS
            if description.key not in added and description.exists_fn(coordinator.data)
        ]
        added.update(description.key for description in new)
        if new:
            async_add_entities(WaterOneSensor(coordinator, desc) for desc in new)

    _add_new()
    entry.async_on_unload(coordinator.async_add_listener(_add_new))


class WaterOneSensor(WaterOneEntity, SensorEntity):
    """A WaterOne sensor."""

    entity_description: WaterOneSensorDescription

    @property
    @override
    def native_value(self) -> float | date | None:
        """Return the value."""
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    @override
    def native_unit_of_measurement(self) -> str | None:
        """Return the unit. Money uses the currency set in Home Assistant."""
        if self.device_class is SensorDeviceClass.MONETARY:
            return self.hass.config.currency
        return super().native_unit_of_measurement
