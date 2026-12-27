"""Config flow for the WaterOne Monitor integration."""

from collections.abc import Mapping
import logging
from typing import Any

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_PASSWORD, CONF_URL, CONF_USERNAME
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
import probatio

from .api import (
    WaterOneAuthError,
    WaterOneClient,
    WaterOneConnectionError,
    WaterOneError,
    normalize_url,
)
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

SIGN_IN_FIELDS = {
    probatio.Optional(CONF_USERNAME): TextSelector(
        TextSelectorConfig(autocomplete="username")
    ),
    probatio.Optional(CONF_PASSWORD): TextSelector(
        TextSelectorConfig(
            type=TextSelectorType.PASSWORD, autocomplete="current-password"
        )
    ),
}
SIGN_IN_SCHEMA = probatio.Schema(SIGN_IN_FIELDS)
USER_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_URL): TextSelector(
            TextSelectorConfig(type=TextSelectorType.URL)
        ),
        **SIGN_IN_FIELDS,
    }
)


class WaterOneConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for WaterOne Monitor."""

    async def _async_check(
        self, user_input: Mapping[str, Any]
    ) -> tuple[dict[str, Any], dict[str, str]]:
        """Return the data to store, and form errors if the monitor can't be read."""
        try:
            url = normalize_url(user_input[CONF_URL])
        except ValueError:
            return {}, {CONF_URL: "invalid_url"}
        data = {
            CONF_URL: url,
            CONF_USERNAME: user_input.get(CONF_USERNAME, ""),
            CONF_PASSWORD: user_input.get(CONF_PASSWORD, ""),
        }
        client = WaterOneClient(
            async_get_clientsession(self.hass),
            url,
            data[CONF_USERNAME],
            data[CONF_PASSWORD],
        )
        try:
            await client.async_get_status()
        except WaterOneAuthError:
            return data, {"base": "invalid_auth"}
        except WaterOneConnectionError:
            return data, {"base": "cannot_connect"}
        except WaterOneError:
            return data, {"base": "not_waterone"}
        except Exception:
            _LOGGER.exception("Unexpected error checking the monitor")
            return data, {"base": "unknown"}
        return data, {}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the monitor's address."""
        errors: dict[str, str] = {}
        if user_input is not None:
            data, errors = await self._async_check(user_input)
            if not errors:
                return self.async_create_entry(title="WaterOne Monitor", data=data)
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(USER_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the address or sign-in."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            data, errors = await self._async_check(user_input)
            if not errors:
                return self.async_update_reload_and_abort(entry, data_updates=data)
        suggested = user_input or {
            CONF_URL: entry.data[CONF_URL],
            CONF_USERNAME: entry.data.get(CONF_USERNAME, ""),
        }
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(USER_SCHEMA, suggested),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle a refused sign-in."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a new username and password."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            data, errors = await self._async_check(
                {CONF_URL: entry.data[CONF_URL], **user_input}
            )
            if not errors:
                return self.async_update_reload_and_abort(entry, data_updates=data)
        suggested = user_input or {CONF_USERNAME: entry.data.get(CONF_USERNAME, "")}
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=self.add_suggested_values_to_schema(SIGN_IN_SCHEMA, suggested),
            errors=errors,
        )
