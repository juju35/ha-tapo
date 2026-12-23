"""Lights: the spotlight (white lamp), the floodlight and the night light of the cameras that have one."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.light import ATTR_BRIGHTNESS, ColorMode, LightEntity, LightEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from pytapo import Tapo

from . import TapoConfigEntry
from .entity import TapoDescribedEntity, TapoDescriptionMixin
from .model import TapoData, is_on

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class TapoLightDescription(LightEntityDescription, TapoDescriptionMixin):
    # Called with the client and the wanted state, knowing the current one.
    switch: Callable[[Tapo, bool], Any]
    to_raw: Callable[[bool], Any]


LIGHTS = (
    TapoLightDescription(
        key="spotlight",
        translation_key="spotlight",
        method="getWhitelampStatus",
        path=("status",),
        # Cameras without a white lamp answer the status too, with an intensity range of "0".
        supported_fn=lambda data: (
            data.has("getWhitelampStatus", "status")
            and str(data.get("getWhitelampCapability", "image_capability", "white_lamp", "wtl_intensity_range")) != "0"
        ),
        # The camera only offers "toggle": called only when the state differs.
        switch=lambda tapo, _on: tapo.reverseWhitelampStatus(),
        to_raw=lambda on: "1" if on else "0",
    ),
    TapoLightDescription(
        key="floodlight",
        translation_key="floodlight",
        method="getFloodlightStatus",
        path=("status",),
        switch=lambda tapo, on: tapo.manualFloodlightOp(on),
        to_raw=lambda on: 1 if on else 0,
    ),
)


NIGHT_LIGHT = TapoLightDescription(
    key="night_light",
    translation_key="night_light",
    method="getNightlightStatus",
    path=("state",),
    switch=lambda tapo, on: tapo.manualNightlightOp(on),
    to_raw=lambda on: "on" if on else "off",
)


def _to_intensity(brightness: int) -> int:
    """Home Assistant brightness (1-255) to the night light intensity (1-100)."""
    return max(1, min(100, round(brightness * 100 / 255)))


class TapoLight(TapoDescribedEntity, LightEntity):
    entity_description: TapoLightDescription
    _attr_color_mode = ColorMode.ONOFF
    _attr_supported_color_modes = frozenset({ColorMode.ONOFF})

    @property
    def is_on(self) -> bool | None:
        return is_on(self.entity_description.raw_value(self.data))

    async def _async_set(self, on: bool) -> None:
        if self.is_on == on:
            return
        description = self.entity_description

        def apply(data: TapoData) -> None:
            data.set(description.method, description.path, description.to_raw(on))

        await self.coordinator.async_command(lambda tapo: description.switch(tapo, on), apply=apply, retry=False)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_set(False)


class TapoNightLight(TapoLight):
    """The night light of a baby camera: on/off and intensity."""

    _attr_color_mode = ColorMode.BRIGHTNESS
    _attr_supported_color_modes = frozenset({ColorMode.BRIGHTNESS})

    def _status(self, key: str) -> Any:
        return self.data.get("getNightlightStatus", key)

    @property
    def brightness(self) -> int | None:
        intensity = self._status("intensity")
        try:
            return round(int(intensity) * 255 / 100)
        except (TypeError, ValueError):
            return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "light_type": self._status("type"),
            "auto_off_timeout": self._status("auto_off_timeout"),
            "remaining_time": self._status("rest_time"),
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        intensity = _to_intensity(kwargs[ATTR_BRIGHTNESS]) if ATTR_BRIGHTNESS in kwargs else None
        switch_on = not self.is_on

        def command(tapo: Tapo) -> None:
            if switch_on:
                tapo.manualNightlightOp(True)
            if intensity is not None:
                tapo.setNightlightConfig(intensity)

        def apply(data: TapoData) -> None:
            data.set("getNightlightStatus", ("state",), "on")
            if intensity is not None:
                data.set("getNightlightStatus", ("intensity",), intensity)

        if switch_on or intensity is not None:
            await self.coordinator.async_command(command, apply=apply, retry=False)


async def async_setup_entry(
    hass: HomeAssistant, entry: TapoConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    entities: list[TapoLight] = []
    for coordinator in entry.runtime_data.devices:
        entities += [TapoLight(coordinator, d) for d in LIGHTS if d.supported(coordinator.data)]
        if NIGHT_LIGHT.supported(coordinator.data):
            entities.append(TapoNightLight(coordinator, NIGHT_LIGHT))
    async_add_entities(entities)
