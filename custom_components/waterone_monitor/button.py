"""Button for the WaterOne Monitor integration."""

from typing import override

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import WaterOneAuthError, WaterOneBusyError, WaterOneError
from .const import DOMAIN
from .coordinator import WaterOneConfigEntry
from .entity import WaterOneEntity

FETCH_NOW = ButtonEntityDescription(key="fetch_now", translation_key="fetch_now")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WaterOneConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the button."""
    async_add_entities([WaterOneFetchButton(entry.runtime_data, FETCH_NOW)])


class WaterOneFetchButton(WaterOneEntity, ButtonEntity):
    """Asks the monitor to fetch from the utility now."""

    @override
    async def async_press(self) -> None:
        """Start a fetch."""
        try:
            await self.coordinator.async_start_fetch()
        except WaterOneBusyError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="fetch_running"
            ) from err
        except WaterOneError as err:
            if isinstance(err, WaterOneAuthError):
                self.coordinator.config_entry.async_start_reauth(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="fetch_failed",
                translation_placeholders={"error": str(err)},
            ) from err
