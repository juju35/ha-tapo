"""Polling of one camera."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import timedelta
from time import monotonic
from typing import TYPE_CHECKING, Any, TypeVar

from homeassistant.const import CONF_SCAN_INTERVAL, CONF_USERNAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

try:  # Home Assistant 2026.12+: an unreachable camera is logged at info level, not as an error
    from homeassistant.helpers.update_coordinator import UpdateFailedUnreachable
except ImportError:  # older Home Assistant
    UpdateFailedUnreachable = UpdateFailed
from pytapo import Tapo

from .api import (
    TapoAuthError,
    TapoClient,
    TapoError,
    TapoPrivacyModeError,
    TapoSuspendedError,
)
from .const import (
    BATTERY_SCAN_INTERVAL,
    CHIME_MAX_VOLUME,
    DEFAULT_MOVE_ANGLE,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_STREAM_QUALITY,
    DOMAIN,
    FULL_REFRESH_INTERVAL,
    REFRESH_AFTER_WRITE,
    SLOW_METHODS,
    STALE_ANSWER_LIMIT,
    UNUSED_METHODS,
)
from .model import TapoData, is_camera

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

    from .events import OnvifEvents
    from .recordings import Recordings
    from .relay import TalkRelay
    from .sounds import SoundDetections

_LOGGER = logging.getLogger(__name__)

T = TypeVar("T")


class TapoCoordinator(DataUpdateCoordinator[TapoData]):
    """State of one camera, refreshed with one request per interval."""

    config_entry: ConfigEntry
    events: OnvifEvents | None = None
    recordings: Recordings | None = None
    sounds: SoundDetections | None = None
    relay: TalkRelay | None = None
    # Step of the move buttons, in degrees (number entity "move angle").
    move_angle: float = DEFAULT_MOVE_ANGLE
    # Stream of the camera entity (select "stream quality").
    stream_quality: str = DEFAULT_STREAM_QUALITY

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: TapoClient,
        hub: TapoCoordinator | None = None,
        child_id: str | None = None,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {client.host}",
            update_interval=timedelta(seconds=entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)),
            # Several writes in a row (sliders, PTZ) end in one refresh.
            request_refresh_debouncer=Debouncer(hass, _LOGGER, cooldown=REFRESH_AFTER_WRITE, immediate=False),
            always_update=False,
        )
        self.client = client
        # A camera behind a hub: the hub's coordinator, and the camera's id there. For a hub, its cameras.
        self.hub = hub
        self.child_id = child_id
        self.children: list[TapoCoordinator] = []
        # What the play button of a chime plays: volume, duration (0: the sound once), sound.
        self.chime_play: dict[str, Any] = {"volume": CHIME_MAX_VOLUME, "duration": 0}
        # Monotonic time of the last refresh that asked every request; None: the next one must.
        self._full_at: float | None = None
        self._logins_seen = 0
        # Request → monotonic time it first failed, while the last good answer is kept.
        self._failing_since: dict[str, float] = {}
        # Requests this camera does not support (never answered): asked again at full refreshes only.
        self._unsupported: frozenset[str] = frozenset()

    @property
    def devices(self) -> list[TapoCoordinator]:
        """The device of the entry, then the cameras behind it."""
        return [self, *self.children]

    @property
    def device_key(self) -> str:
        """What identifies the device: its MAC address, or its id behind a hub."""
        return self.child_id or self.config_entry.unique_id or self.config_entry.entry_id

    @property
    def has_video(self) -> bool:
        """The device has a stream and events of its own: not a hub, a chime or a camera behind a hub."""
        return self.child_id is None and bool(self.config_entry.data.get(CONF_USERNAME)) and is_camera(self._info)

    @property
    def _info(self) -> dict[str, Any]:
        return self.data.basic_info if self.data else {}

    @property
    def failing(self) -> list[str]:
        return list(self._failing_since)

    @property
    def unsupported(self) -> frozenset[str]:
        return self._unsupported

    @callback
    def async_request_full_refresh(self) -> None:
        """Make the next refresh ask the slow requests too."""
        self._full_at = None

    async def _async_update_data(self) -> TapoData:
        now = monotonic()
        full = (
            self.data is None
            or self._full_at is None
            or self.client.logins != self._logins_seen
            or now - self._full_at >= FULL_REFRESH_INTERVAL.total_seconds()
        )
        omit = UNUSED_METHODS if full else UNUSED_METHODS | SLOW_METHODS | self._unsupported
        try:
            raw = await self.client.async_get_state(omit)
        except TapoAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="invalid_auth",
                translation_placeholders={"host": self.client.host},
            ) from err
        except TapoSuspendedError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="suspended",
                translation_placeholders={"host": self.client.host, "seconds": str(err.retry_after)},
            ) from err
        except TapoError as err:
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"host": self.client.host, "error": str(err)},
            ) from err
        if not isinstance(raw, dict):
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"host": self.client.host, "error": "unexpected answer"},
            )
        if full:
            self._full_at, self._logins_seen = now, self.client.logins
            self._unsupported = self._never_answered(raw, omit)
            self._slow_down(raw)
        return TapoData(raw=self._merge(raw, omit, now))

    def _slow_down(self, raw: dict[str, list[Any]]) -> None:
        """A battery camera behind a hub is read less often: each time may wake it up."""
        if self.child_id is not None and "battery_percent" in TapoData(raw=raw).basic_info:
            self.update_interval = max(self.update_interval, timedelta(seconds=BATTERY_SCAN_INTERVAL))

    def _never_answered(self, raw: dict[str, list[Any]], omit: frozenset[str]) -> frozenset[str]:
        """Requests refused now that never had an answer: features this camera lacks.

        Usually half of the batch on a given model (floodlight, siren, white lamp…); left out of the
        refreshes in between, the camera has less to process while it streams. A request that answered
        once is kept (privacy mode and a busy camera refuse supported requests too).
        """
        before = self.data.raw if self.data is not None else {}
        return frozenset(
            method
            for method, answers in raw.items()
            if method not in omit
            and not any(answer is not False for answer in answers)
            and not any(answer is not False for answer in before.get(method, ()))
        )

    def _merge(self, raw: dict[str, list[Any]], omit: frozenset[str], now: float) -> dict[str, list[Any]]:
        """Fill the requests not asked, or failing for a short while, with their last good answer."""
        if self.data is None:
            return raw
        for method, answers in self.data.raw.items():
            if method in UNUSED_METHODS:
                continue
            if method in omit:
                raw[method] = answers
                continue
            new = raw.get(method) or []
            # Answer by answer: a request asked twice may fail only once.
            lost = [i for i, answer in enumerate(answers) if answer is not False and (i >= len(new) or new[i] is False)]
            if not lost:
                self._failing_since.pop(method, None)
                continue
            since = self._failing_since.setdefault(method, now)
            if now - since >= STALE_ANSWER_LIMIT.total_seconds():
                if now - since < STALE_ANSWER_LIMIT.total_seconds() + self.update_interval.total_seconds():
                    _LOGGER.debug("%s: %s keeps failing, its entities become unavailable", self.client.host, method)
                continue
            merged = [*new, *[False] * (len(answers) - len(new))]
            for i in lost:
                merged[i] = answers[i]
            raw[method] = merged
        return raw

    async def async_command(
        self,
        func: Callable[[Tapo], T],
        *,
        apply: Callable[[TapoData], Any] | None = None,
        retry: bool = True,
    ) -> T:
        """Send a change; on success apply it to the state at once, then confirm with a refresh.

        `retry=False` for actions that must not run twice (moves, reboot) if the answer is lost.
        """
        try:
            result = await self.client.async_call(func, reconnect=retry)
        except TapoPrivacyModeError as err:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="privacy_mode") from err
        except TapoAuthError as err:
            self.config_entry.async_start_reauth(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="invalid_auth",
                translation_placeholders={"host": self.client.host},
            ) from err
        except TapoError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"host": self.client.host, "error": str(err)},
            ) from err
        if apply is not None and self.data is not None:
            apply(self.data)
            self.async_update_listeners()
        # The change may touch a slow request (preset saved, scheduled reboot…): confirm it too.
        self.async_request_full_refresh()
        await self.async_request_refresh()
        return result

    @property
    def device_info(self) -> DeviceInfo:
        info = self._info
        mac = self.data.mac if self.data else None
        return DeviceInfo(
            identifiers={(DOMAIN, self.device_key)},
            connections={(CONNECTION_NETWORK_MAC, mac)} if mac else set(),
            manufacturer="TP-Link",
            model=info.get("device_model") or info.get("dev_name"),
            name=info.get("device_alias") or info.get("device_name") or self.config_entry.title,
            sw_version=info.get("sw_version"),
            hw_version=info.get("hw_version"),
        )
