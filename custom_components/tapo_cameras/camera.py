"""Camera: one entity per lens, its RTSP stream in the quality chosen with the "stream quality" select.

Turning it off turns privacy mode on. In privacy mode the camera sends no video: the entity stays
on, without live stream, and shows a crossed-out camera instead of a snapshot.
"""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
from pathlib import Path
from time import monotonic
from typing import Any
from urllib.parse import quote, urlsplit

from homeassistant.components import camera as camera_component
from homeassistant.components.camera import Camera, CameraEntityDescription, CameraEntityFeature
from homeassistant.components.ffmpeg import async_get_image
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_platform, service
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import TapoConfigEntry
from .const import (
    ATTR_NAME,
    ATTR_PAN,
    ATTR_PRESET,
    ATTR_TILT,
    CONF_EXTRA_FFMPEG_ARGS,
    CONF_RTSP_TRANSPORT,
    DEFAULT_RTSP_PORT,
    DEFAULT_RTSP_TRANSPORT,
    SNAPSHOT_CACHE,
    STREAM_PATHS,
    TELEPHOTO_STREAM_PATHS,
)
from .coordinator import TapoCoordinator
from .entity import TapoEntity
from .model import TapoData, is_on
from .relay import TalkRelay

PARALLEL_UPDATES = 0

# Set while Home Assistant's HLS stream (also recordings and stills) asks for its source: it carries no microphone.
_DIRECT: ContextVar[bool] = ContextVar("tapo_cameras_direct", default=False)

PRIVACY = ("getLensMaskConfig", "lens_mask", "lens_mask_info", "enabled")


# The device's main entity: named after the camera.
CAMERA = CameraEntityDescription(key="camera", name=None)
# The second lens of a dual-lens camera; privacy mode, quality and pan/tilt are the device's.
TELEPHOTO = CameraEntityDescription(key="telephoto", translation_key="telephoto")


def _privacy(data: TapoData) -> bool | None:
    return is_on(data.get(*PRIVACY))


def _microphone_enabled(hass: HomeAssistant) -> bool:
    """The preview feature "Two-way audio" of Home Assistant is turned on, or no longer a preview."""
    feature = getattr(camera_component.const, "PREVIEW_FEATURE_TWO_WAY_AUDIO", None)
    if feature is None:
        return True
    from homeassistant.components.labs import async_is_preview_feature_enabled  # noqa: PLC0415 - not in 2025.8

    return async_is_preview_feature_enabled(hass, camera_component.DOMAIN, feature)


PRIVACY_IMAGE = Path(__file__).parent / "privacy.jpg"


class TapoCamera(TapoEntity, Camera):
    _attr_brand = "TP-Link"
    _privacy_image: bytes | None = None

    def __init__(
        self,
        coordinator: TapoCoordinator,
        description: CameraEntityDescription = CAMERA,
        paths: dict[str, str] = STREAM_PATHS,
    ) -> None:
        TapoEntity.__init__(self, coordinator, description)
        Camera.__init__(self)
        entry = coordinator.config_entry
        user = quote(entry.data[CONF_USERNAME], safe="")
        password = quote(entry.data[CONF_PASSWORD], safe="")
        self._base_url = f"rtsp://{user}:{password}@{entry.data[CONF_HOST]}:{DEFAULT_RTSP_PORT}/"
        self._paths = paths
        self._quality = coordinator.stream_quality
        self._snapshot_lock = asyncio.Lock()
        self._snapshot: tuple[tuple[str, int | None, int | None], float, bytes] | None = None
        self._extra_arguments: str = entry.options.get(CONF_EXTRA_FFMPEG_ARGS, "")
        self.stream_options[CONF_RTSP_TRANSPORT] = entry.options.get(CONF_RTSP_TRANSPORT, DEFAULT_RTSP_TRANSPORT)

    @property
    def _url(self) -> str:
        return self._base_url + self._paths[self.coordinator.stream_quality]

    @property
    def privacy(self) -> bool:
        return bool(_privacy(self.data))

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._privacy_image = await self.hass.async_add_executor_job(PRIVACY_IMAGE.read_bytes)

    @callback
    def _handle_coordinator_update(self) -> None:
        if self.stream is not None:
            if self.privacy:
                # No video in privacy mode: stop the stream, the frontend falls back to stills.
                stream, self.stream = self.stream, None
                self.hass.async_create_task(stream.stop())
            elif self._quality != self.coordinator.stream_quality:
                # The quality changed: the running stream switches to the other one.
                self.stream.update_source(self._url)
        self._quality = self.coordinator.stream_quality
        super()._handle_coordinator_update()

    @property
    def supported_features(self) -> CameraEntityFeature:
        # Without STREAM in privacy mode, dashboards show the still (crossed-out camera) instead of a
        # live view that would never start. Home Assistant follows the change at each state write.
        features = CameraEntityFeature.ON_OFF
        return features if self.privacy else features | CameraEntityFeature.STREAM

    @property
    def use_stream_for_stills(self) -> bool:
        # A frame of the running stream instead of a new RTSP connection (the camera allows two);
        # ffmpeg (async_camera_image) only without the stream integration, and for the privacy image.
        return not self.privacy and "stream" in self.hass.config.components

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"stream_quality": self.coordinator.stream_quality, "privacy_mode": self.privacy}

    @property
    def model(self) -> str | None:
        return self.data.basic_info.get("device_model")

    @property
    def is_on(self) -> bool:
        # Stays on in privacy mode: Home Assistant serves no image at all for a camera that is off.
        return True

    @property
    def motion_detection_enabled(self) -> bool:
        return bool(is_on(self.data.get("getDetectionConfig", "motion_detection", "motion_det", "enabled")))

    async def stream_source(self) -> str | None:
        if self.privacy:
            return None
        # Not from camera_capabilities: without microphone until go2rtc is known, they would give it the direct address
        # first, and a preloaded stream would keep that connection to the camera next to the relay's.
        if (relay := self._relay) is None or _DIRECT.get() or not _microphone_enabled(self.hass):
            return self._url
        return relay.url(self._paths[self.coordinator.stream_quality]) or self._url

    @property
    def _relay(self) -> TalkRelay | None:
        """The relay, when go2rtc can reach it: it is on this machine only."""
        host = urlsplit(getattr(self.hass.data.get("go2rtc"), "url", "")).hostname
        return self.coordinator.relay if host in ("localhost", "127.0.0.1", "::1") else None

    @property
    def camera_entity_capabilities(self) -> Any:
        """Read by Home Assistant 2026.11+ only: whether the live view gets a microphone button."""
        return camera_component.CameraEntityCapabilities(two_way_audio=self._relay is not None)

    async def async_create_stream(self) -> Any:
        token = _DIRECT.set(True)
        try:
            return await super().async_create_stream()
        finally:
            _DIRECT.reset(token)

    async def async_camera_image(self, width: int | None = None, height: int | None = None) -> bytes | None:
        """The crossed-out camera in privacy mode, otherwise a still from ffmpeg.

        Only called without the stream integration (see use_stream_for_stills). Dashboards ask every
        few seconds, often several at once: one ffmpeg at a time, and a still taken less than
        SNAPSHOT_CACHE ago is served again, so that stills don't use up the camera's two RTSP sessions.
        """
        if self.privacy:
            return self._privacy_image
        key = (self._url, width, height)
        async with self._snapshot_lock:
            cached = self._snapshot
            if cached is not None and cached[0] == key and monotonic() - cached[1] < SNAPSHOT_CACHE:
                return cached[2]
            image = await async_get_image(
                self.hass, self._url, extra_cmd=self._extra_arguments or None, width=width, height=height
            )
            self._snapshot = (key, monotonic(), image) if image else None
            return image

    async def _async_set_privacy(self, enabled: bool) -> None:
        await self.coordinator.async_command(
            lambda tapo: tapo.setPrivacyMode(enabled),
            apply=lambda data: data.set(PRIVACY[0], PRIVACY[1:], "on" if enabled else "off"),
        )

    async def async_turn_on(self) -> None:
        await self._async_set_privacy(False)

    async def async_turn_off(self) -> None:
        await self._async_set_privacy(True)

    async def async_enable_motion_detection(self) -> None:
        await self._async_set_motion(True)

    async def async_disable_motion_detection(self) -> None:
        await self._async_set_motion(False)

    async def _async_set_motion(self, enabled: bool) -> None:
        await self.coordinator.async_command(
            lambda tapo: tapo.setMotionDetection(enabled),
            apply=lambda data: data.set(
                "getDetectionConfig", ("motion_detection", "motion_det", "enabled"), "on" if enabled else "off"
            ),
        )

    # Entity actions (registered in __init__.py)

    async def async_ptz(self, **kwargs: Any) -> None:
        pan, tilt = round(kwargs.get(ATTR_PAN, 0)), round(kwargs.get(ATTR_TILT, 0))
        await self.coordinator.async_command(lambda tapo: tapo.moveMotor(pan, tilt), retry=False)

    async def async_go_to_preset(self, **kwargs: Any) -> None:
        preset = self._preset_id(kwargs[ATTR_PRESET])
        await self.coordinator.async_command(lambda tapo: tapo.setPreset(preset), retry=False)

    async def async_save_preset(self, **kwargs: Any) -> None:
        name = kwargs[ATTR_NAME]
        await self.coordinator.async_command(lambda tapo: tapo.savePreset(name), retry=False)

    async def async_delete_preset(self, **kwargs: Any) -> None:
        preset = self._preset_id(kwargs[ATTR_PRESET])
        await self.coordinator.async_command(lambda tapo: tapo.deletePreset(preset), retry=False)

    def _preset_id(self, preset: str) -> str:
        """A preset given by name or by id."""
        preset = str(preset)
        presets = self.data.presets
        if preset in presets:
            return preset
        return next((pid for pid, name in presets.items() if name == preset), preset)


async def async_setup_entry(
    hass: HomeAssistant, entry: TapoConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    if coordinator.has_video:
        cameras = [TapoCamera(coordinator)]
        if coordinator.data.dual_lens:
            cameras.append(TapoCamera(coordinator, TELEPHOTO, TELEPHOTO_STREAM_PATHS))
        async_add_entities(cameras)
    if not hasattr(service, "async_register_platform_entity_service"):
        from . import ENTITY_SERVICES  # noqa: PLC0415

        platform = entity_platform.async_get_current_platform()
        for name, (schema, method) in ENTITY_SERVICES.items():
            platform.async_register_entity_service(name, schema, method)
