"""Tests for the ENTSO-E data update coordinator."""
import logging
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.entsoe_prices.api import (
    EntsoeApiError,
    EntsoeAuthError,
    EntsoeNoDataError,
    PricePoint,
)
from custom_components.entsoe_prices.coordinator import (
    EntsoeDataUpdateCoordinator,
    _compute_window,
)

UTC = timezone.utc
HELSINKI = ZoneInfo("Europe/Helsinki")
NOW_PATCH = "custom_components.entsoe_prices.coordinator.dt_util.now"


@pytest.fixture(autouse=True)
def fixed_now():
    # Pin "now" so today = 2026-10-06 and tomorrow = 2026-10-07 (UTC days),
    # matching the _point() fixtures below.
    with patch(NOW_PATCH, return_value=datetime(2026, 10, 6, 12, tzinfo=UTC)) as mock:
        yield mock


def _point(hour: int, price: float) -> PricePoint:
    start = datetime(2026, 10, 6, hour % 24, tzinfo=UTC) + timedelta(days=hour // 24)
    return PricePoint(start=start, end=start + timedelta(hours=1), price_eur_per_mwh=price)


def test_compute_window_spans_full_calendar_days_across_dst_change():
    # 2026-10-25 is the EU DST end date (last Sunday of October): Helsinki
    # falls back from EEST (UTC+3) to EET (UTC+2) at local 04:00, making
    # the local day 25 hours.
    helsinki = ZoneInfo("Europe/Helsinki")
    now_local = datetime(2026, 10, 25, 10, 0, tzinfo=helsinki)

    today_start, tomorrow_start, tomorrow_end = _compute_window(now_local)

    assert today_start == datetime(2026, 10, 24, 21, 0, tzinfo=UTC)
    assert tomorrow_start == datetime(2026, 10, 25, 22, 0, tzinfo=UTC)
    assert tomorrow_end == datetime(2026, 10, 26, 22, 0, tzinfo=UTC)
    assert tomorrow_start - today_start == timedelta(hours=25)
    assert tomorrow_end - today_start == timedelta(hours=49)


def test_compute_window_spans_full_calendar_days_across_spring_forward():
    # 2026-03-29 is the EU DST start date (last Sunday of March): Helsinki
    # springs forward from EET (UTC+2) to EEST (UTC+3) at local 03:00,
    # making the local day 23 hours.
    now_local = datetime(2026, 3, 29, 10, 0, tzinfo=HELSINKI)

    today_start, tomorrow_start, tomorrow_end = _compute_window(now_local)

    assert today_start == datetime(2026, 3, 28, 22, 0, tzinfo=UTC)
    assert tomorrow_start == datetime(2026, 3, 29, 21, 0, tzinfo=UTC)
    assert tomorrow_end == datetime(2026, 3, 30, 21, 0, tzinfo=UTC)
    assert tomorrow_start - today_start == timedelta(hours=23)
    assert tomorrow_end - today_start == timedelta(hours=47)


async def test_update_raises_auth_failed_on_bad_key(hass):
    client = AsyncMock()
    client.async_get_prices.side_effect = EntsoeAuthError("bad key")
    coordinator = EntsoeDataUpdateCoordinator(hass, client, "10YFI-1--------U")

    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()


async def test_update_raises_update_failed_when_today_fetch_fails(hass):
    client = AsyncMock()
    client.async_get_prices.side_effect = EntsoeApiError("network down")
    coordinator = EntsoeDataUpdateCoordinator(hass, client, "10YFI-1--------U")

    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()


async def test_update_succeeds_when_tomorrow_not_yet_published(hass):
    today_points = [_point(h, 10.0) for h in range(24)]
    client = AsyncMock()
    client.async_get_prices.side_effect = [today_points, EntsoeNoDataError("not published")]
    coordinator = EntsoeDataUpdateCoordinator(hass, client, "10YFI-1--------U")

    result = await coordinator._async_update_data()

    assert result == today_points
    assert coordinator.tomorrow_valid is False


async def test_update_includes_tomorrow_when_published(hass):
    today_points = [_point(h, 10.0) for h in range(24)]
    tomorrow_points = [_point(h, 12.0) for h in range(24, 48)]
    client = AsyncMock()
    client.async_get_prices.side_effect = [today_points, tomorrow_points]
    coordinator = EntsoeDataUpdateCoordinator(hass, client, "10YFI-1--------U")

    result = await coordinator._async_update_data()

    assert result == today_points + tomorrow_points
    assert coordinator.tomorrow_valid is True


async def test_transient_tomorrow_failure_preserves_todays_data(hass):
    # A transient error fetching tomorrow's (not-yet-guaranteed) data must
    # not take down an otherwise-successful update for today.
    today_points = [_point(h, 10.0) for h in range(24)]
    client = AsyncMock()
    client.async_get_prices.side_effect = [today_points, EntsoeApiError("timeout")]
    coordinator = EntsoeDataUpdateCoordinator(hass, client, "10YFI-1--------U")

    result = await coordinator._async_update_data()

    assert result == today_points
    assert coordinator.tomorrow_valid is False


async def test_update_raises_auth_failed_if_tomorrow_fetch_hits_auth_error(hass):
    # The key can be revoked after setup, not only be wrong at setup time;
    # the periodic refresh must still trigger HA's reauth flow.
    today_points = [_point(h, 10.0) for h in range(24)]
    client = AsyncMock()
    client.async_get_prices.side_effect = [today_points, EntsoeAuthError("revoked")]
    coordinator = EntsoeDataUpdateCoordinator(hass, client, "10YFI-1--------U")

    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()


async def test_tomorrow_not_valid_when_fetch_only_overlaps_todays_market_day(
    hass, fixed_now
):
    # Helsinki is UTC+3 in October: local "tomorrow" starts 2026-10-06T21:00Z,
    # but ENTSO-E's CET-aligned market day for 10-06 runs until 22:00Z. Before
    # tomorrow's auction is published, the "tomorrow" fetch still returns that
    # already-published tail hour — that must not count as tomorrow's prices.
    fixed_now.return_value = datetime(2026, 10, 6, 15, tzinfo=HELSINKI)
    today_points = [_point(h, 10.0) for h in range(-3, 21)]
    overlap_tail = [_point(21, 11.0)]
    client = AsyncMock()
    client.async_get_prices.side_effect = [today_points, overlap_tail]
    coordinator = EntsoeDataUpdateCoordinator(hass, client, "10YFI-1--------U")

    result = await coordinator._async_update_data()

    assert result == today_points + overlap_tail
    assert coordinator.tomorrow_valid is False


async def test_tomorrow_valid_when_fetch_covers_full_local_tomorrow(hass, fixed_now):
    fixed_now.return_value = datetime(2026, 10, 6, 15, tzinfo=HELSINKI)
    today_points = [_point(h, 10.0) for h in range(-3, 21)]
    tomorrow_points = [_point(h, 12.0) for h in range(21, 45)]
    client = AsyncMock()
    client.async_get_prices.side_effect = [today_points, tomorrow_points]
    coordinator = EntsoeDataUpdateCoordinator(hass, client, "10YFI-1--------U")

    result = await coordinator._async_update_data()

    assert result == today_points + tomorrow_points
    assert coordinator.tomorrow_valid is True


async def test_tomorrow_not_valid_when_cached_fallback_only_partially_covers_tomorrow(
    hass, fixed_now
):
    # Same overlap as the primary-path test, but reached via the cached-data
    # fallback after a transient tomorrow-fetch failure.
    fixed_now.return_value = datetime(2026, 10, 6, 15, tzinfo=HELSINKI)
    today_points = [_point(h, 10.0) for h in range(-3, 21)]
    cached_tail = [_point(21, 11.0)]
    client = AsyncMock()
    # Today is fully cached, so the only request is for tomorrow.
    client.async_get_prices.side_effect = [EntsoeApiError("timeout")]
    coordinator = EntsoeDataUpdateCoordinator(hass, client, "10YFI-1--------U")
    coordinator.data = today_points + cached_tail
    coordinator.tomorrow_valid = True

    result = await coordinator._async_update_data()

    assert result == today_points + cached_tail
    assert coordinator.tomorrow_valid is False
    assert client.async_get_prices.await_count == 1


async def test_update_clips_and_deduplicates_overlapping_fetches(hass):
    # If ENTSO-E returns whole market-day documents spilling past the
    # requested window, the today and tomorrow fetches can overlap.
    today_points = [_point(h, 10.0) for h in range(25)]
    tomorrow_points = [_point(h, 12.0) for h in range(23, 48)]
    tomorrow_points.append(_point(30, 99.0))
    client = AsyncMock()
    client.async_get_prices.side_effect = [today_points, tomorrow_points]
    coordinator = EntsoeDataUpdateCoordinator(hass, client, "10YFI-1--------U")

    result = await coordinator._async_update_data()

    starts = [point.start for point in result]
    assert len(starts) == len(set(starts)) == 48
    by_start = {point.start: point for point in result}
    # 23:00 on 10-06 belongs to today's window, 00:00 on 10-07 to tomorrow's.
    assert by_start[_point(23, 0).start].price_eur_per_mwh == 10.0
    assert by_start[_point(24, 0).start].price_eur_per_mwh == 12.0
    assert by_start[_point(30, 0).start].price_eur_per_mwh == 99.0
    assert coordinator.tomorrow_valid is True


async def test_complete_cached_today_survives_outage(hass):
    # 2026-12-10: ENTSO-E answered every request with HTTP 599 for hours.
    # Today's prices were already cached and never change once published,
    # so the update must not fail and the sensor must stay available.
    today_points = [_point(h, 10.0) for h in range(24)]
    client = AsyncMock()
    client.async_get_prices.side_effect = EntsoeApiError("HTTP 599")
    coordinator = EntsoeDataUpdateCoordinator(hass, client, "10YFI-1--------U")
    coordinator.data = today_points

    result = await coordinator._async_update_data()

    assert result == today_points
    assert coordinator.tomorrow_valid is False


async def test_complete_cached_today_is_not_fetched_again(hass):
    today_points = [_point(h, 10.0) for h in range(24)]
    tomorrow_points = [_point(h, 12.0) for h in range(24, 48)]
    client = AsyncMock()
    client.async_get_prices.side_effect = [tomorrow_points]
    coordinator = EntsoeDataUpdateCoordinator(hass, client, "10YFI-1--------U")
    coordinator.data = today_points

    result = await coordinator._async_update_data()

    assert result == today_points + tomorrow_points
    assert coordinator.tomorrow_valid is True
    client.async_get_prices.assert_awaited_once_with(
        "10YFI-1--------U",
        datetime(2026, 10, 7, 0, tzinfo=UTC),
        datetime(2026, 10, 8, 0, tzinfo=UTC),
    )


async def test_yesterdays_tomorrow_becomes_cached_today_after_midnight(
    hass, fixed_now
):
    # Data fetched on 10-05 held 10-05 and 10-06; after midnight 10-06 is
    # today and is complete, so only the new tomorrow (10-07) is requested.
    yesterday = [_point(h, 9.0) for h in range(-24, 0)]
    today_points = [_point(h, 10.0) for h in range(24)]
    client = AsyncMock()
    client.async_get_prices.side_effect = [EntsoeNoDataError("not published")]
    coordinator = EntsoeDataUpdateCoordinator(hass, client, "10YFI-1--------U")
    coordinator.data = yesterday + today_points

    result = await coordinator._async_update_data()

    assert result == today_points
    assert client.async_get_prices.await_count == 1


async def test_cached_today_with_a_gap_is_fetched_again(hass):
    cached = [_point(h, 10.0) for h in range(24) if h != 13]
    client = AsyncMock()
    client.async_get_prices.side_effect = EntsoeApiError("HTTP 599")
    coordinator = EntsoeDataUpdateCoordinator(hass, client, "10YFI-1--------U")
    coordinator.data = cached

    # The fetch is attempted; when it fails, the cached prices still cover
    # the current hour (12:00), so they keep being served.
    result = await coordinator._async_update_data()

    client.async_get_prices.assert_awaited_once_with(
        "10YFI-1--------U",
        datetime(2026, 10, 6, 0, tzinfo=UTC),
        datetime(2026, 10, 7, 0, tzinfo=UTC),
    )
    assert result == cached


async def test_cached_today_missing_the_last_hour_is_fetched_again(hass):
    cached = [_point(h, 10.0) for h in range(23)]
    full = [_point(h, 11.0) for h in range(24)]
    client = AsyncMock()
    client.async_get_prices.side_effect = [full, EntsoeNoDataError("not published")]
    coordinator = EntsoeDataUpdateCoordinator(hass, client, "10YFI-1--------U")
    coordinator.data = cached

    result = await coordinator._async_update_data()

    assert result == full


async def test_outage_serves_cached_prices_covering_the_current_hour(hass):
    # A restart during an outage starts from saved prices; when they cover
    # the current hour the update must not fail even though today is not
    # complete.
    cached = [_point(h, 10.0) for h in range(10, 14)]
    client = AsyncMock()
    client.async_get_prices.side_effect = EntsoeApiError("HTTP 599")
    coordinator = EntsoeDataUpdateCoordinator(hass, client, "10YFI-1--------U")
    coordinator.data = cached

    result = await coordinator._async_update_data()

    assert result == cached
    assert coordinator.tomorrow_valid is False


async def test_outage_fails_when_cached_prices_miss_the_current_hour(hass):
    cached = [_point(h, 10.0) for h in range(13, 24)]
    client = AsyncMock()
    client.async_get_prices.side_effect = EntsoeApiError("HTTP 599")
    coordinator = EntsoeDataUpdateCoordinator(hass, client, "10YFI-1--------U")
    coordinator.data = cached

    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()


async def test_outage_fallback_drops_days_that_are_over(hass):
    yesterday = [_point(h, 9.0) for h in range(-24, 0)]
    cached = [_point(h, 10.0) for h in range(10, 14)]
    client = AsyncMock()
    client.async_get_prices.side_effect = EntsoeApiError("HTTP 599")
    coordinator = EntsoeDataUpdateCoordinator(hass, client, "10YFI-1--------U")
    coordinator.data = yesterday + cached

    result = await coordinator._async_update_data()

    assert result == cached


LOGGER_NAME = "custom_components.entsoe_prices"


async def test_tomorrow_fetch_failure_is_logged_as_warning(hass, caplog):
    today_points = [_point(h, 10.0) for h in range(24)]
    client = AsyncMock()
    client.async_get_prices.side_effect = [today_points, EntsoeApiError("boom")]
    coordinator = EntsoeDataUpdateCoordinator(hass, client, "10YFI-1--------U")

    await coordinator._async_update_data()

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert any(
        "tomorrow" in r.getMessage().lower() and "boom" in r.getMessage() for r in warnings
    )


async def test_tomorrow_not_published_is_not_a_warning(hass, caplog):
    caplog.set_level(logging.DEBUG, logger=LOGGER_NAME)
    today_points = [_point(h, 10.0) for h in range(24)]
    client = AsyncMock()
    client.async_get_prices.side_effect = [today_points, EntsoeNoDataError("x")]
    coordinator = EntsoeDataUpdateCoordinator(hass, client, "10YFI-1--------U")

    await coordinator._async_update_data()

    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert any(
        r.levelno == logging.DEBUG and "tomorrow" in r.getMessage().lower()
        for r in caplog.records
    )


async def test_incomplete_tomorrow_reply_logged_at_debug(hass, fixed_now, caplog):
    caplog.set_level(logging.DEBUG, logger=LOGGER_NAME)
    fixed_now.return_value = datetime(2026, 10, 6, 15, tzinfo=HELSINKI)
    today_points = [_point(h, 10.0) for h in range(-3, 21)]
    client = AsyncMock()
    client.async_get_prices.side_effect = [today_points, [_point(21, 11.0)]]
    coordinator = EntsoeDataUpdateCoordinator(hass, client, "10YFI-1--------U")

    await coordinator._async_update_data()

    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert any(
        r.levelno == logging.DEBUG
        and "tomorrow" in r.getMessage().lower()
        and "1 " in r.getMessage()
        for r in caplog.records
    )


FAST = timedelta(minutes=15)
HOURLY = timedelta(hours=1)


def _coordinator(hass, *side_effect):
    client = AsyncMock()
    client.async_get_prices.side_effect = list(side_effect)
    return EntsoeDataUpdateCoordinator(hass, client, "10YFI-1--------U")


async def test_fast_polling_while_tomorrow_missing_after_noon(hass):
    today_points = [_point(h, 10.0) for h in range(24)]
    coordinator = _coordinator(hass, today_points, EntsoeNoDataError("x"))

    await coordinator._async_update_data()

    assert coordinator.update_interval == FAST


async def test_hourly_polling_once_tomorrow_complete(hass):
    today_points = [_point(h, 10.0) for h in range(24)]
    tomorrow_points = [_point(h, 12.0) for h in range(24, 48)]
    coordinator = _coordinator(hass, today_points, tomorrow_points)
    coordinator.update_interval = FAST

    await coordinator._async_update_data()

    assert coordinator.update_interval == HOURLY


async def test_hourly_polling_before_noon_utc(hass, fixed_now):
    fixed_now.return_value = datetime(2026, 10, 6, 11, 59, tzinfo=UTC)
    today_points = [_point(h, 10.0) for h in range(24)]
    coordinator = _coordinator(hass, today_points, EntsoeNoDataError("x"))
    coordinator.update_interval = FAST

    await coordinator._async_update_data()

    assert coordinator.update_interval == HOURLY


async def test_hourly_polling_just_after_local_midnight(hass, fixed_now):
    # 00:30 in Helsinki is 21:30 UTC: the new "tomorrow" is missing but
    # won't be published for another ~15 hours.
    fixed_now.return_value = datetime(2026, 10, 7, 0, 30, tzinfo=HELSINKI)
    today_points = [_point(h, 10.0) for h in range(21, 45)]
    coordinator = _coordinator(hass, today_points, EntsoeNoDataError("x"))
    coordinator.update_interval = FAST

    await coordinator._async_update_data()

    assert coordinator.update_interval == HOURLY


async def test_fast_polling_when_tomorrow_fetch_fails(hass):
    today_points = [_point(h, 10.0) for h in range(24)]
    coordinator = _coordinator(hass, today_points, EntsoeApiError("boom"))

    await coordinator._async_update_data()

    assert coordinator.update_interval == FAST


async def test_fast_polling_with_cached_today(hass):
    coordinator = _coordinator(hass, EntsoeNoDataError("x"))
    coordinator.data = [_point(h, 10.0) for h in range(24)]

    await coordinator._async_update_data()

    assert coordinator.update_interval == FAST


async def test_failed_update_keeps_interval(hass):
    coordinator = _coordinator(hass, EntsoeApiError("down"))
    coordinator.update_interval = FAST

    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()

    assert coordinator.update_interval == FAST
