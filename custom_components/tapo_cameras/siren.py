"""Siren: the camera's alarm (sound and light), started and stopped by hand."""

from __future__ import annotations

from typing import Any

from homeassistant.components.siren import SirenEntity, SirenEntityDescription, SirenEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from pytapo import Tapo

from . import TapoConfigEntry
from .entity import TapoEntity
from .model import TapoData, is_hub, is_on

PARALLEL_UPDATES = 1

SIREN = SirenEntityDescription(key="siren", translation_key="siren")

# Requests answered by cameras that have an alarm (older and newer firmwares).
ALARM_METHODS = ("getLastAlarmInfo", "getAlarmConfig", "getSirenConfig", "getSirenStatus")


def _status(data: TapoData) -> bool | None:
    for index in (0, 1):
        if (status := is_on(data.get("getSirenStatus", "status", index=index))) is not None:
            return status
    return None


class TapoSiren(TapoEntity, SirenEntity):
    _attr_supported_features = SirenEntityFeature.TURN_ON | SirenEntityFeature.TURN_OFF

    @property
    def is_on(self) -> bool | None:
        return _status(self.data)

    @property
    def assumed_state(self) -> bool:
        return _status(self.data) is None

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_set(False)

    async def _async_set(self, on: bool) -> None:
        def command(tapo: Tapo) -> Any:
            if hub:
                return tapo.setHubSirenStatus(on)
            return tapo.startManualAlarm() if on else tapo.stopManualAlarm()

        hub = is_hub(self.data.basic_info)
        await self.coordinator.async_command(command, apply=_set(on), retry=False)


def _set(on: bool):
    def apply(data: TapoData) -> None:
        for index in (0, 1):
            data.set("getSirenStatus", ("status",), "on" if on else "off", index=index)

    return apply


async def async_setup_entry(
    hass: HomeAssistant, entry: TapoConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities(
        TapoSiren(coordinator, SIREN)
        for coordinator in entry.runtime_data.devices
        if any(coordinator.data.get(method) is not None for method in ALARM_METHODS)
    )
