"""Data update coordinator for the ENTSO-E integration."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    EntsoeApiClient,
    EntsoeApiError,
    EntsoeAuthError,
    EntsoeNoDataError,
    PricePoint,
)
from .const import (
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    FAST_POLL_LEAD,
    FAST_SCAN_INTERVAL,
)

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1


def price_store(hass: HomeAssistant, entry_id: str) -> Store:
    """Return the store that keeps one config entry's prices across restarts."""
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}")


def _compute_window(now_local: datetime) -> tuple[datetime, datetime, datetime]:
    """Return UTC (today_start, tomorrow_start, tomorrow_end) for now_local's day.

    Re-normalizes to local midnight at each calendar-day step (rather than a
    flat timedelta(days=N)) so DST transition days, which are 23 or 25 hours
    long in wall-clock terms, still produce the correct UTC boundaries.
    """
    today_start_local = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    tomorrow_start_local = (today_start_local + timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    tomorrow_end_local = (tomorrow_start_local + timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return (
        dt_util.as_utc(today_start_local),
        dt_util.as_utc(tomorrow_start_local),
        dt_util.as_utc(tomorrow_end_local),
    )


def _complete_cover(
    points: list[PricePoint], start: datetime, end: datetime
) -> list[PricePoint] | None:
    """Return points inside [start, end) if they cover it without gaps, else None."""
    inside = sorted(
        (point for point in points if start <= point.start < end),
        key=lambda p: p.start,
    )
    expected = start
    for point in inside:
        if point.start != expected:
            return None
        expected = point.end
    return inside if expected >= end else None


class EntsoeDataUpdateCoordinator(DataUpdateCoordinator[list[PricePoint]]):
    """Fetches and caches today's and tomorrow's day-ahead prices."""

    def __init__(
        self,
        hass: HomeAssistant,
        client: EntsoeApiClient,
        area_code: str,
        store: Store | None = None,
    ) -> None:
        super().__init__(
            hass, _LOGGER, name=DOMAIN, update_interval=DEFAULT_SCAN_INTERVAL
        )
        self._client = client
        self._area_code = area_code
        self.tomorrow_valid = False
        self._store = store

    async def async_load_saved(self) -> None:
        """Start from the prices saved before the last restart, if any."""
        if self._store is None:
            return
        saved = await self._store.async_load()
        if not saved:
            return
        try:
            self.data = [
                PricePoint(
                    start=dt_util.parse_datetime(item["start"], raise_on_error=True),
                    end=dt_util.parse_datetime(item["end"], raise_on_error=True),
                    price_eur_per_mwh=float(item["price"]),
                )
                for item in saved["points"]
            ]
        except (KeyError, TypeError, ValueError) as err:
            _LOGGER.warning("Ignoring unreadable saved prices: %s", err)

    async def _async_update_data(self) -> list[PricePoint]:
        points = await self._async_fetch()
        self._schedule_next_poll()
        if self._store is not None:
            await self._store.async_save(
                {
                    "points": [
                        {
                            "start": point.start.isoformat(),
                            "end": point.end.isoformat(),
                            "price": point.price_eur_per_mwh,
                        }
                        for point in points
                    ]
                }
            )
        return points

    def _schedule_next_poll(self) -> None:
        """Poll more often while tomorrow's prices are missing and due."""
        now = dt_util.now()
        _, tomorrow_start, _ = _compute_window(now)
        due = now >= tomorrow_start - FAST_POLL_LEAD
        interval = (
            FAST_SCAN_INTERVAL
            if due and not self.tomorrow_valid
            else DEFAULT_SCAN_INTERVAL
        )
        if interval != self.update_interval:
            _LOGGER.debug("Polling ENTSO-E every %s from now on", interval)
            self.update_interval = interval

    async def _async_fetch(self) -> list[PricePoint]:
        now = dt_util.now()
        today_start, tomorrow_start, tomorrow_end = _compute_window(now)

        # Published day-ahead prices don't change, so once today is fully
        # cached (from an earlier fetch of today, or of yesterday's
        # "tomorrow") there is nothing to ask ENTSO-E for, and an outage
        # there must not make the sensor unavailable.
        today_points = _complete_cover(self.data or [], today_start, tomorrow_start)
        if today_points is None:
            try:
                today_points = await self._client.async_get_prices(
                    self._area_code, today_start, tomorrow_start
                )
            except EntsoeAuthError as err:
                raise ConfigEntryAuthFailed(str(err)) from err
            except EntsoeApiError as err:
                # Prices saved before a restart (or a partial earlier fetch)
                # are still right; serve them while they cover the current
                # hour rather than making the sensor unavailable.
                cached = [
                    point for point in (self.data or []) if point.end > today_start
                ]
                if not any(point.start <= now < point.end for point in cached):
                    raise UpdateFailed(str(err)) from err
                _LOGGER.warning(
                    "Fetching today's prices failed (%s); using cached prices", err
                )
                self.tomorrow_valid = bool(cached) and (
                    max(point.end for point in cached) >= tomorrow_end
                )
                return cached
            today_points = [
                point
                for point in today_points
                if today_start <= point.start < tomorrow_start
            ]

        try:
            tomorrow_points = await self._client.async_get_prices(
                self._area_code, tomorrow_start, tomorrow_end
            )
            tomorrow_points = [
                point
                for point in tomorrow_points
                if tomorrow_start <= point.start < tomorrow_end
            ]
            # ENTSO-E's market day is CET-aligned, so for zones east of CET
            # the start of the local "tomorrow" window overlaps today's
            # already-published market day; only full coverage means
            # tomorrow's prices are actually out.
            self.tomorrow_valid = bool(tomorrow_points) and (
                max(point.end for point in tomorrow_points) >= tomorrow_end
            )
            if not self.tomorrow_valid:
                _LOGGER.debug(
                    "Tomorrow's prices not complete yet: got %d points for tomorrow",
                    len(tomorrow_points),
                )
        except EntsoeAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except EntsoeNoDataError:
            # Tomorrow's prices are typically published around 13:00 CET;
            # not having them yet is expected, not a failure.
            _LOGGER.debug("Tomorrow's prices not published yet")
            tomorrow_points = []
            self.tomorrow_valid = False
        except EntsoeApiError as err:
            # A transient failure fetching tomorrow's (not-yet-guaranteed)
            # data must not take down an otherwise-successful update.
            _LOGGER.warning(
                "Fetching tomorrow's prices failed (%s); keeping cached prices", err
            )
            tomorrow_points = [
                point for point in (self.data or []) if point.start >= tomorrow_start
            ]
            self.tomorrow_valid = bool(tomorrow_points) and (
                max(point.end for point in tomorrow_points) >= tomorrow_end
            )

        by_start = {point.start: point for point in today_points + tomorrow_points}
        return sorted(by_start.values(), key=lambda p: p.start)
