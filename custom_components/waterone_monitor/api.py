"""Client for the WaterOne monitor's HTTP API. Has no Home Assistant imports."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
import math
from typing import Any

import aiohttp
from yarl import URL

TIMEOUT = aiohttp.ClientTimeout(total=30)


class WaterOneError(Exception):
    """The monitor could not be read."""


class WaterOneConnectionError(WaterOneError):
    """The monitor could not be reached."""


class WaterOneAuthError(WaterOneError):
    """The monitor refused the username or password."""


class WaterOneResponseError(WaterOneError):
    """The monitor answered with something unexpected."""


class WaterOneBusyError(WaterOneError):
    """A fetch is already in progress."""


@dataclass(frozen=True)
class Status:
    """GET /api/status."""

    scrape_running: bool
    last_scrape_id: int | None
    last_scrape_ok: bool | None
    latest_data: date | None


@dataclass(frozen=True)
class Summary:
    """GET /api/usage/summary."""

    yesterday_gallons: float | None
    yesterday_over_limit: bool | None
    month_total_gallons: float | None
    month_projected_gallons: float | None


@dataclass(frozen=True)
class LeakWatch:
    """GET /api/usage/leakwatch."""

    status: str
    baseline_gph: float | None


@dataclass(frozen=True)
class Settings:
    """The parts of GET /api/settings that are used.

    The response also holds account and meter numbers. They are deliberately not read.
    """

    water_rate: float | None  # dollars per 1,000 gallons
    monthly_goal: float | None
    timezone: str | None
    oldest_data: date | None


def normalize_url(value: str) -> str:
    """Return a clean base URL, or raise ValueError."""
    value = value.strip()
    if "://" not in value:
        value = f"http://{value}"
    url = URL(value)
    if url.scheme not in ("http", "https") or not url.host:
        raise ValueError("Not an http(s) URL")
    if url.user or url.password:
        raise ValueError("Credentials do not belong in the URL")
    return str(url.with_query(None).with_fragment(None)).rstrip("/")


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _positive(value: Any) -> float | None:
    """The monitor stores "not set" as 0."""
    number = _number(value)
    return number if number and number > 0 else None


def _date(value: Any) -> date | None:
    try:
        return date.fromisoformat(value)
    except TypeError, ValueError:
        return None


def _require(data: Any, *keys: str) -> Mapping[str, Any]:
    if not isinstance(data, dict) or any(key not in data for key in keys):
        raise WaterOneResponseError("This does not look like a WaterOne monitor")
    return data


def parse_status(data: Any) -> Status:
    """Parse /api/status."""
    data = _require(data, "scrape_running", "last_scrape", "latest_data")
    last = data["last_scrape"]
    if not isinstance(last, dict):
        last = {}
    return Status(
        scrape_running=bool(data["scrape_running"]),
        last_scrape_id=last.get("id"),
        last_scrape_ok=bool(last["success"]) if "success" in last else None,
        latest_data=_date(data["latest_data"]),
    )


def parse_summary(data: Any) -> Summary:
    """Parse /api/usage/summary."""
    data = _require(data, "yesterday_gallons", "month_total_gallons")
    yesterday = _number(data["yesterday_gallons"])
    month_total = _number(data["month_total_gallons"])
    if month_total is None and data.get("month_days_recorded") is not None:
        month_total = 0.0  # the monitor sends null for a month with no usage yet
    return Summary(
        yesterday_gallons=yesterday,
        # The monitor says False when yesterday is missing; that is really "not known yet".
        yesterday_over_limit=(
            bool(data.get("yesterday_alert")) if yesterday is not None else None
        ),
        month_total_gallons=month_total,
        month_projected_gallons=_number(data.get("month_projected")),
    )


def parse_leakwatch(data: Any) -> LeakWatch:
    """Parse /api/usage/leakwatch."""
    data = _require(data, "status")
    status = str(data["status"])
    # With no complete nights the monitor reports a baseline of 0, which is not a reading.
    baseline = None if status == "nodata" else _number(data.get("baseline_gph"))
    return LeakWatch(status=status, baseline_gph=baseline)


def parse_settings(data: Any) -> Settings:
    """Parse /api/settings."""
    data = _require(data)
    return Settings(
        water_rate=_positive(data.get("water_rate")),
        monthly_goal=_positive(data.get("monthly_goal")),
        timezone=data.get("timezone") or None,
        oldest_data=_date(data.get("oldest_dtm")),
    )


def parse_hourly_grid(data: Any) -> dict[date, list[float | None]]:
    """Parse /api/usage/hourly/grid into 24 values per local day."""
    rows = _require(data, "rows")["rows"]
    if not isinstance(rows, dict):
        raise WaterOneResponseError("Unexpected hourly data")
    grid: dict[date, list[float | None]] = {}
    for key, values in rows.items():
        if (day := _date(key)) is None or not isinstance(values, list):
            continue
        hours = [_number(value) for value in values[:24]]
        grid[day] = hours + [None] * (24 - len(hours))
    return grid


def parse_daily(data: Any) -> dict[date, float]:
    """Parse /api/usage/daily."""
    rows = _require(data, "data")["data"]
    if not isinstance(rows, list):
        raise WaterOneResponseError("Unexpected daily data")
    daily: dict[date, float] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        day, gallons = _date(row.get("date")), _number(row.get("gallons"))
        if day is not None and gallons is not None:
            daily[day] = gallons
    return daily


class WaterOneClient:
    """Reads the monitor. Only async_start_fetch changes anything."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        url: str,
        username: str | None = None,
        password: str | None = None,
    ) -> None:
        """Initialize the client."""
        self._session = session
        self._url = url
        self._headers = {"Accept": "application/json"}
        if password:
            self._headers["Authorization"] = aiohttp.encode_basic_auth(
                username or "", password, "utf-8"
            )

    async def _request(
        self, method: str, path: str, params: dict[str, int] | None = None
    ) -> Any:
        try:
            async with self._session.request(
                method,
                f"{self._url}{path}",
                params=params,
                headers=self._headers,
                timeout=TIMEOUT,
            ) as response:
                if response.status in (401, 403):
                    raise WaterOneAuthError("The monitor refused the sign-in")
                if response.status == 409:
                    raise WaterOneBusyError("A fetch is already in progress")
                if response.status >= 400:
                    raise WaterOneResponseError(f"HTTP {response.status} from {path}")
                return await response.json()
        except (aiohttp.ContentTypeError, ValueError) as err:
            raise WaterOneResponseError(f"{path} did not return JSON") from err
        except (aiohttp.ClientError, TimeoutError) as err:
            raise WaterOneConnectionError(
                f"Could not reach the monitor: {err}"
            ) from err

    async def async_get_status(self) -> Status:
        """Return the fetch status."""
        return parse_status(await self._request("GET", "/api/status"))

    async def async_get_summary(self) -> Summary:
        """Return yesterday's and this month's usage."""
        return parse_summary(await self._request("GET", "/api/usage/summary"))

    async def async_get_leakwatch(self) -> LeakWatch:
        """Return the leak watch result."""
        return parse_leakwatch(await self._request("GET", "/api/usage/leakwatch"))

    async def async_get_settings(self) -> Settings:
        """Return the settings."""
        return parse_settings(await self._request("GET", "/api/settings"))

    async def async_get_hourly(self, days: int) -> dict[date, list[float | None]]:
        """Return hourly gallons per local day."""
        return parse_hourly_grid(
            await self._request("GET", "/api/usage/hourly/grid", {"days": days})
        )

    async def async_get_daily(self, days: int) -> dict[date, float]:
        """Return total gallons per local day."""
        return parse_daily(
            await self._request("GET", "/api/usage/daily", {"days": days})
        )

    async def async_start_fetch(self) -> None:
        """Ask the monitor to fetch from the utility now."""
        await self._request("POST", "/api/scrape")
