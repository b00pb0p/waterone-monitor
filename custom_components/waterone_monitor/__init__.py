"""The WaterOne Monitor integration."""

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .coordinator import WaterOneConfigEntry, WaterOneCoordinator

PLATFORMS = [Platform.BINARY_SENSOR, Platform.BUTTON, Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: WaterOneConfigEntry) -> None:
    """Set up WaterOne Monitor from a config entry."""
    coordinator = WaterOneCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: WaterOneConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
