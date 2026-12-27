# Home Assistant integration

Brings water usage from the [WaterOne monitor](../README.md) into Home Assistant, including
hourly history for the Energy dashboard. Set up the monitor first.

It talks only to your monitor, never to the utility. Polling is read-only. The one thing
that starts a fetch from the utility is the **Fetch now** button.

Requires Home Assistant 2026.12 or later. Not affiliated with WaterOne.

## Install

**By hand**

1. Copy `custom_components/waterone_monitor` into the `custom_components` folder of your
   Home Assistant configuration (create that folder if it does not exist).
2. Restart Home Assistant.

**From the Marketplace (HACS)**: add `https://github.com/b00pb0p/waterone-monitor` as a custom
repository of type *Integration*, download **WaterOne Monitor**, and restart Home Assistant.

**Then set it up**

1. Go to **Settings > Devices & services > Add integration** and choose **WaterOne Monitor**.
2. Enter the address you open the monitor at, such as `http://192.168.1.10:5050`. If Home
   Assistant can't find the monitor by host name, use its IP address.
3. Fill in the username and password only if the monitor has `DASHBOARD_PASSWORD` set. The
   username is `admin` unless you changed `DASHBOARD_USER`.

All the history the monitor has is imported right after setup.

## Add water to the Energy dashboard

1. Open **Settings > Energy** and choose the **Water** tab.
2. Under **Water consumption**, choose **Add water source**.
3. For **Water consumption**, pick **WaterOne water consumption**. It is a statistic
   (`waterone_monitor:water_consumption`), not one of the sensors.
4. Under **Cost tracking**, choose **Use an entity tracking the total costs** and pick
   **WaterOne water cost**. It exists only if a water rate is set in the monitor.
5. Save.

The utility publishes readings about a day late, so today is always empty and yesterday
fills in after the monitor's morning fetch. Usage is filed under the hour the water was
used, not the hour it arrived.

## Entities

| Entity | Notes |
| --- | --- |
| Yesterday | Unknown from midnight until yesterday's reading arrives |
| Month to date, Projected month | |
| Month to date cost | Only if a water rate is set in the monitor |
| Monthly goal | Only if a goal is set in the monitor |
| Overnight baseline | The household's usual lowest overnight flow |
| Latest data | The newest day the monitor has |
| Possible leak | On when the monitor's leak watch reports a leak |
| Over daily limit | Whether yesterday was over the monitor's daily limit |
| Last fetch failed | Whether the monitor's last fetch from the utility failed |
| Fetch now | Asks the monitor to fetch from the utility now |

The monitor is polled every 30 minutes, or every minute while it is fetching.

## How the history is built

- **Revised readings:** after each fetch, the monitor's whole history is compared with what
  was imported, and everything from the first difference on is rewritten.
- **Days without hourly readings:** the day's total is spread evenly over its hours. The
  daily figure is right, but the hourly shape is not real. It is replaced if hourly
  readings arrive later.
- **Missing hours:** they share whatever the known hours leave of the day's total.
- **Placeholder readings:** monitor versions before 0.2.1 stored a made-up value, such as 57.5, for hours
  that used no water. A value with a fraction is counted as zero if the day matches its own
  total exactly without it.
- **Clock changes:** hours are read in the monitor's time zone. In autumn the monitor has one
  slot for the repeated 1 AM, so the second one gets the rest of the day's total.
- **Cost:** usage times the monitor's rate per 1,000 gallons, without fixed charges. A new
  rate applies to hours imported or revised after the change. To reprice everything, delete
  **WaterOne water cost** under **Settings > Tools > Statistics** and reload the integration.

Removing the integration leaves the imported statistics in place.

## Development

The integration is in `custom_components/`, its tests in `tests/`. Both share version numbers
with the monitor.

The tests run against a real Home Assistant core and recorder with a fake monitor. They need
Python 3.14. The newest test plugin (0.13.375) pins Home Assistant 2026.10, so install it
without its dependencies; `tests/ha_compat.py` covers the difference.

```bash
uv venv --python 3.14 .venv
uv pip install homeassistant==2026.12.3 sqlalchemy==2.1.9 respx freezegun pytest pytest-asyncio pytest-aiohttp pytest-freezer pytest-socket pytest-timeout pytest-unordered pytest-xdist requests-mock syrupy numpy paho-mqtt aiohasupervisor
uv pip install --no-deps pytest-homeassistant-custom-component==0.13.375
.venv/bin/python -m pytest
```
