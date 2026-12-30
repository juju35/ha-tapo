"""Tapo Cameras: local control of TP-Link Tapo cameras."""

from __future__ import annotations

import logging
from datetime import datetime

import voluptuous as vol
from homeassistant.components import camera as camera_component
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import service
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.typing import ConfigType

from .api import TapoChildClient, TapoClient
from .clock import async_keep_clock
from .const import (
    ATTR_NAME,
    ATTR_PAN,
    ATTR_PRESET,
    ATTR_TILT,
    CONF_CLOUD_PASSWORD,
    CONF_CONTROL_PORT,
    CONF_DETECTION_HOLD,
    CONF_MOTION_TIMEOUT,
    CONF_ONVIF_EVENTS,
    CONF_SYNC_CLOCK,
    CONF_SYNC_RECORDINGS,
    DEFAULT_CONTROL_PORT,
    DEFAULT_DETECTION_HOLD,
    DEFAULT_MOTION_TIMEOUT,
    DEFAULT_ONVIF_PORT,
    DOMAIN,
    FULL_REFRESH_INTERVAL,
    SERVICE_DELETE_PRESET,
    SERVICE_GO_TO_PRESET,
    SERVICE_PTZ,
    SERVICE_SAVE_PRESET,
)
from .coordinator import TapoCoordinator
from .events import OnvifEvents
from .model import is_hub
from .recordings import LiveView, Recordings, RecordingView
from .relay import TalkRelay
from .sounds import SoundDetections

_LOGGER = logging.getLogger(__name__)

# Home Assistant 2026.11+: the microphone in the live view (preview feature "Two-way audio").
TWO_WAY_AUDIO = hasattr(camera_component, "CameraEntityCapabilities")

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CAMERA,
    Platform.LIGHT,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SIREN,
    Platform.SWITCH,
    Platform.TEXT,
    Platform.UPDATE,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type TapoConfigEntry = ConfigEntry[TapoCoordinator]

_ANGLE = vol.All(vol.Coerce(float), vol.Range(min=-360, max=360))
_PRESET = vol.All(cv.string, vol.Length(min=1))
ENTITY_SERVICES = {
    SERVICE_PTZ: ({vol.Optional(ATTR_PAN, default=0): _ANGLE, vol.Optional(ATTR_TILT, default=0): _ANGLE}, "async_ptz"),
    SERVICE_GO_TO_PRESET: ({vol.Required(ATTR_PRESET): _PRESET}, "async_go_to_preset"),
    SERVICE_SAVE_PRESET: ({vol.Required(ATTR_NAME): _PRESET}, "async_save_preset"),
    SERVICE_DELETE_PRESET: ({vol.Required(ATTR_PRESET): _PRESET}, "async_delete_preset"),
}


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the camera actions (pan/tilt and presets) and the address of the recordings."""
    hass.http.register_view(RecordingView(hass))
    hass.http.register_view(LiveView(hass))
    # Home Assistant before 2025.10: registered by the camera platform instead (camera.py).
    if hasattr(service, "async_register_platform_entity_service"):
        for name, (schema, method) in ENTITY_SERVICES.items():
            service.async_register_platform_entity_service(
                hass, DOMAIN, name, entity_domain=Platform.CAMERA, schema=schema, func=method
            )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: TapoConfigEntry) -> bool:
    data, options = entry.data, entry.options
    client = TapoClient(
        hass, data[CONF_HOST], data[CONF_CLOUD_PASSWORD], data.get(CONF_CONTROL_PORT, DEFAULT_CONTROL_PORT)
    )
    coordinator = TapoCoordinator(hass, entry, client)
    try:
        await coordinator.async_config_entry_first_refresh()
    except Exception:
        await client.async_close()
        raise

    if options.get(CONF_ONVIF_EVENTS, True) and coordinator.has_video:
        coordinator.events = OnvifEvents(
            hass,
            data[CONF_HOST],
            DEFAULT_ONVIF_PORT,
            data[CONF_USERNAME],
            data[CONF_PASSWORD],
            options.get(CONF_MOTION_TIMEOUT, DEFAULT_MOTION_TIMEOUT),
            lambda: _device_id(hass, entry),
            hold=options.get(CONF_DETECTION_HOLD, DEFAULT_DETECTION_HOLD),
        )
        coordinator.events.async_start()

    if TWO_WAY_AUDIO and coordinator.has_video and coordinator.data.speaker:
        relay = TalkRelay(hass, client, data[CONF_USERNAME], data[CONF_PASSWORD])
        try:
            await relay.async_start()
        except OSError as err:
            _LOGGER.warning("Talking through %s is not available: %s", data[CONF_HOST], err)
        else:
            coordinator.relay = relay
            entry.async_on_unload(relay.async_stop)

    await _async_add_children(hass, coordinator)
    for device in coordinator.devices:
        device.recordings = Recordings(hass, device)
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    if coordinator.events is not None:
        coordinator.sounds = SoundDetections(coordinator, coordinator.events)
        entry.async_create_background_task(hass, coordinator.sounds.async_run(), f"{DOMAIN} sounds")
    if options.get(CONF_SYNC_RECORDINGS):
        for device in coordinator.devices:
            if device.recordings.has_slot:  # a card may be put in later
                entry.async_create_background_task(hass, device.recordings.async_sync(), f"{DOMAIN} recordings")
    if options.get(CONF_SYNC_CLOCK) and coordinator.has_video:
        entry.async_create_background_task(hass, async_keep_clock(coordinator), f"{DOMAIN} clock")
    return True


async def _async_add_children(hass: HomeAssistant, hub: TapoCoordinator) -> None:
    """The cameras behind a hub, each a device of its own; one that doesn't answer is looked for again later."""
    entry = hub.config_entry

    async def read(child_id: str) -> TapoCoordinator | None:
        child = TapoCoordinator(hass, entry, TapoChildClient(hass, hub.client, child_id), hub, child_id)
        await child.async_refresh()
        return child if child.last_update_success else None

    hub.children = [child for child_id in hub.data.child_cameras if (child := await read(child_id)) is not None]
    if hub.children:
        registry = dr.async_get(hass)
        hub_device = registry.async_get_or_create(config_entry_id=entry.entry_id, **hub.device_info)
        for child in hub.children:
            device = registry.async_get_or_create(config_entry_id=entry.entry_id, **child.device_info)
            registry.async_update_device(device.id, via_device_id=hub_device.id)

    async def look_again(_now: datetime) -> None:
        known = {child.child_id for child in hub.children}
        for child_id in hub.data.child_cameras:
            if child_id not in known and await read(child_id) is not None:
                hass.config_entries.async_schedule_reload(entry.entry_id)
                return

    if is_hub(hub.data.basic_info):
        entry.async_on_unload(async_track_time_interval(hass, look_again, FULL_REFRESH_INTERVAL))


def _device_id(hass: HomeAssistant, entry: TapoConfigEntry) -> str | None:
    """The camera's device (one per entry), for the data of its events."""
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    return devices[0].id if devices else None


async def async_unload_entry(hass: HomeAssistant, entry: TapoConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        coordinator = entry.runtime_data
        if coordinator.events is not None:
            coordinator.events.async_stop()
        await coordinator.client.async_close()
    return unloaded
