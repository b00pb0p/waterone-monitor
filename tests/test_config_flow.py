"""Tests for the config flow."""

import aiohttp
from homeassistant.config_entries import SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType
import pytest

from custom_components.waterone_monitor.const import DOMAIN

from .conftest import URL

pytestmark = pytest.mark.usefixtures("custom_integrations")


async def test_user_flow(hass, monitor) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": "monitor.test:5050/"}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {"url": URL, "username": "", "password": ""}
    assert monitor.calls("/api/scrape") == 0


@pytest.mark.parametrize(
    ("response", "error"),
    [
        ({"status": 401}, {"base": "invalid_auth"}),
        ({"exc": aiohttp.ClientError()}, {"base": "cannot_connect"}),
        ({"json": {"hello": "world"}}, {"base": "not_waterone"}),
        ({"text": "<html></html>"}, {"base": "not_waterone"}),
    ],
)
async def test_errors_then_recovery(hass, monitor, response, error) -> None:
    monitor.mock.clear_requests()
    monitor.mock.get(f"{URL}/api/status", **response)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}, data={"url": URL}
    )
    assert result["errors"] == error

    monitor.apply()
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": URL, "username": "admin", "password": "pw"}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_bad_url(hass) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}, data={"url": "ftp://x.test"}
    )
    assert result["errors"] == {"url": "invalid_url"}


async def test_only_one_entry(hass, entry) -> None:
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


async def test_reauth(hass, monitor, entry) -> None:
    entry.add_to_hass(hass)
    monitor.apply(http_status=401)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    (flow,) = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["step_id"] == "reauth_confirm"

    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"username": "admin", "password": "wrong"}
    )
    assert result["errors"] == {"base": "invalid_auth"}

    monitor.apply()
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"username": "admin", "password": "pw"}
    )
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert entry.data == {"url": URL, "username": "admin", "password": "pw"}
    assert entry.state.name == "LOADED"


async def test_reconfigure(hass, monitor, entry) -> None:
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": URL, "username": "me", "password": "pw"}
    )
    await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"
    assert entry.data["username"] == "me"
