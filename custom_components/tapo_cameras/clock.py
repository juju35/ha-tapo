"""The camera's clock: its time zone, and its time set from Home Assistant's.

A camera without internet has no time server and drifts, along with the time written on its image and
the hours of its recordings. The time is set through ONVIF, then read back: some firmwares apply the
summer time twice, or not at all, and get it a second time with the difference taken off.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from pytapo import Tapo

from .api import TapoError, TapoPrivacyModeError
from .const import CLOCK_SYNC_INTERVAL, CLOCK_TOLERANCE, DEFAULT_ONVIF_PORT, DOMAIN
from .events import onvif_class
from .model import TapoData, dig

if TYPE_CHECKING:
    from .coordinator import TapoCoordinator

_LOGGER = logging.getLogger(__name__)

TIMEZONE = "getTimezone"
_BASIC = ("system", "basic")

# The zones the Tapo cameras know.
ZONES = [
    "Pacific/Midway",
    "Pacific/Honolulu",
    "America/Los_Angeles",
    "America/Chihuahua",
    "America/Denver",
    "America/Tegucigalpa",
    "America/Chicago",
    "America/Mexico_City",
    "Canada/Saskatchewan",
    "America/Bogota",
    "America/New_York",
    "America/Indiana/Indianapolis",
    "America/Caracas",
    "America/Asuncion",
    "America/Halifax",
    "America/Cuiaba",
    "America/La_Paz",
    "America/Santiago",
    "Canada/Newfoundland",
    "America/Sao_Paulo",
    "America/Buenos_Aires",
    "America/Cayenne",
    "America/Godthab",
    "America/Montevideo",
    "Atlantic/South_Georgia",
    "Atlantic/Cape_Verde",
    "Africa/Casablanca",
    "UTC",
    "Europe/London",
    "Atlantic/Reykjavik",
    "Europe/Amsterdam",
    "Europe/Belgrade",
    "Europe/Brussels",
    "Europe/Sarajevo",
    "Africa/Algiers",
    "Europe/Athens",
    "Asia/Beirut",
    "Africa/Cairo",
    "Asia/Damascus",
    "Africa/Harare",
    "Europe/Vilnius",
    "Asia/Jerusalem",
    "Asia/Amman",
    "Asia/Baghdad",
    "Europe/Minsk",
    "Asia/Kuwait",
    "Africa/Nairobi",
    "Asia/Istanbul",
    "Europe/Moscow",
    "Asia/Tehran",
    "Asia/Muscat",
    "Asia/Baku",
    "Asia/Tbilisi",
    "Asia/Yerevan",
    "Asia/Kabul",
    "Asia/Karachi",
    "Asia/Yekaterinburg",
    "Asia/Tashkent",
    "Asia/Kolkata",
    "Asia/Colombo",
    "Asia/Katmandu",
    "Asia/Dhaka",
    "Asia/Rangoon",
    "Asia/Bangkok",
    "Asia/Novosibirsk",
    "Asia/Krasnoyarsk",
    "Asia/Hong_Kong",
    "Asia/Kuala_Lumpur",
    "Australia/Perth",
    "Asia/Taipei",
    "Asia/Ulaanbaatar",
    "Asia/Irkutsk",
    "Asia/Tokyo",
    "Asia/Seoul",
    "Asia/Yakutsk",
    "Australia/Adelaide",
    "Australia/Darwin",
    "Australia/Brisbane",
    "Australia/Canberra",
    "Pacific/Guam",
    "Australia/Hobart",
    "Asia/Vladivostok",
    "Pacific/Noumea",
    "Asia/Magadan",
    "Pacific/Auckland",
    "Pacific/Fiji",
    "Asia/Kamchatka",
    "Pacific/Tongatapu",
]


def current_zone(data: TapoData) -> str | None:
    return data.get(TIMEZONE, *_BASIC, "zone_id")


def standard_offset(zone: str) -> str:
    """`UTC+01:00`: the zone's offset out of summer time, as the camera wants it."""
    now = datetime.now(ZoneInfo(zone))
    minutes = round(((now.utcoffset() or timedelta()) - (now.dst() or timedelta())).total_seconds() / 60)
    hours, rest = divmod(abs(minutes), 60)
    return f"UTC{'-' if minutes <= 0 else '+'}{hours:02}:{rest:02}"


def set_zone(tapo: Tapo, data: TapoData, zone: str) -> Any:
    """Change the zone; where the time comes from (time server or by hand) stays as it is."""
    answer = tapo.setTimezone(standard_offset(zone), zone, data.get(TIMEZONE, *_BASIC, "timing_mode") or "ntp")
    tapo.timeCorrection = False
    return answer


def apply_zone(data: TapoData, zone: str) -> None:
    data.set(TIMEZONE, (*_BASIC, "zone_id"), zone)


async def _async_late(coordinator: TapoCoordinator) -> float:
    """Seconds the camera's clock is behind Home Assistant's."""

    def read(tapo: Tapo) -> Any:
        tapo.timeCorrection = False  # asked again for the recordings, whose hours follow this clock
        return tapo.getTime()

    seconds = dig(await coordinator.client.async_call(read), "system", "clock_status", "seconds_from_1970")
    if seconds is None:
        raise TapoError("no clock in the answer")
    return dt_util.utcnow().timestamp() - float(seconds)


async def _async_set(service: Any, correction: float) -> None:
    now = dt_util.utcnow() + timedelta(seconds=correction)
    await service.SetSystemDateAndTime(
        {
            "DateTimeType": "Manual",
            "DaylightSavings": bool(dt_util.now().dst()),
            "UTCDateTime": {
                "Date": {"Year": now.year, "Month": now.month, "Day": now.day},
                "Time": {"Hour": now.hour, "Minute": now.minute, "Second": now.second},
            },
        }
    )


async def async_sync_clock(coordinator: TapoCoordinator) -> None:
    """Put the camera's clock right, unless it already is."""
    data = coordinator.config_entry.data
    host = data[CONF_HOST]
    try:
        if abs(await _async_late(coordinator)) <= CLOCK_TOLERANCE:
            return
        camera_class = await coordinator.hass.async_add_executor_job(onvif_class)
        camera = camera_class(host, DEFAULT_ONVIF_PORT, data[CONF_USERNAME], data[CONF_PASSWORD])
        try:
            await camera.update_xaddrs()
            service = await camera.create_devicemgmt_service()
            await _async_set(service, 0)
            if abs(late := await _async_late(coordinator)) > CLOCK_TOLERANCE:
                await _async_set(service, late)
                if abs(late := await _async_late(coordinator)) > CLOCK_TOLERANCE:
                    raise TapoError(f"still {round(late)} s late")
        finally:
            with contextlib.suppress(Exception):
                await camera.close()
    except TapoPrivacyModeError as err:
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="privacy_mode") from err
    except Exception as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="command_failed",
            translation_placeholders={"host": host, "error": str(err) or type(err).__name__},
        ) from err


async def async_keep_clock(coordinator: TapoCoordinator) -> None:
    """Keep the clock right for as long as the camera is set up."""
    while True:
        try:
            await async_sync_clock(coordinator)
        except HomeAssistantError as err:
            _LOGGER.debug("Clock of %s not set, trying again later: %s", coordinator.client.host, err.__cause__ or err)
        await asyncio.sleep(CLOCK_SYNC_INTERVAL)
