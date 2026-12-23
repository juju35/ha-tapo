"""The entities of a chime: what it plays for each doorbell paired with it, and a sound played on demand."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.components.number import NumberEntity, NumberEntityDescription, NumberMode, RestoreNumber
from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.restore_state import RestoreEntity

from .const import CHIME_MAX_DURATION, CHIME_MAX_VOLUME, CHIME_MIN_DURATION
from .coordinator import TapoCoordinator
from .entity import TapoEntity
from .model import is_on

SETTINGS = "get_chime_alarm_configure"

_VOLUME: dict[str, Any] = {"native_min_value": 1, "native_max_value": CHIME_MAX_VOLUME, "native_step": 1}
# 0: the sound once, whatever its length.
_DURATION: dict[str, Any] = {
    "native_min_value": 0,
    "native_max_value": CHIME_MAX_DURATION,
    "native_step": 1,
    "native_unit_of_measurement": UnitOfTime.SECONDS,
    "mode": NumberMode.BOX,
}


def _duration(value: float) -> int:
    """The chime plays the sound once, or from 5 to 30 s."""
    return max(CHIME_MIN_DURATION, round(value)) if value > 0 else 0


def _doorbell_name(coordinator: TapoCoordinator, mac: str) -> str:
    """The name of the paired doorbell when Home Assistant knows it, its MAC address otherwise."""
    address = dr.format_mac(mac)
    registry = dr.async_get(coordinator.hass)
    connections = {(dr.CONNECTION_NETWORK_MAC, address)}
    if hasattr(registry, "async_get_devices"):
        devices = registry.async_get_devices(connections=connections)
    else:  # older Home Assistant
        devices = [registry.async_get_device(connections=connections)]
    return next((name for d in devices if d and (name := d.name_by_user or d.name)), address)


class _DoorbellSetting(TapoEntity):
    """A setting of the chime for one doorbell. `field` is its name in the chime's answer."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: TapoCoordinator, description: EntityDescription, field: str, mac: str) -> None:
        super().__init__(coordinator, description, f"{description.key}_{mac}")
        self._attr_translation_placeholders = {"doorbell": _doorbell_name(coordinator, mac)}
        self._field = field
        self._mac = mac

    @property
    def _value(self) -> Any:
        index = self.data.chimes.get(self._mac)
        return None if index is None else self.data.get(SETTINGS, self._field, index=index)

    @property
    def available(self) -> bool:
        return super().available and self._value is not None

    async def _async_change(self, option: str, value: Any, raw: Any) -> None:
        mac, field = self._mac, self._field
        await self.coordinator.async_command(
            lambda tapo: tapo.setChimeAlarmConfigure(mac, **{option: value}),
            apply=lambda data: data.set(SETTINGS, (field,), raw, index=data.chimes.get(mac, 0)),
        )


class TapoChimeRingtone(_DoorbellSetting, SwitchEntity):
    @property
    def is_on(self) -> bool | None:
        return is_on(self._value)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_change("enabled", True, 1)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_change("enabled", False, 0)


class TapoChimeSound(_DoorbellSetting, SelectEntity):
    @property
    def options(self) -> list[str]:
        return self.data.chime_sounds

    @property
    def current_option(self) -> str | None:
        return None if self._value is None else str(self._value)

    async def async_select_option(self, option: str) -> None:
        await self._async_change("type", option, option)


class TapoChimeNumber(_DoorbellSetting, NumberEntity):
    @property
    def native_value(self) -> float | None:
        return None if self._value is None else int(self._value)

    async def async_set_native_value(self, value: float) -> None:
        level = _duration(value) if self._field == "duration" else round(value)
        await self._async_change(self._field, level, str(level))


class TapoChimePlaySound(TapoEntity, SelectEntity, RestoreEntity):
    """The sound of the play button. Kept by Home Assistant, like the volume and the duration below."""

    _attr_entity_category = EntityCategory.CONFIG

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (last := await self.async_get_last_state()) is not None and last.state in self.options:
            self.coordinator.chime_play["sound"] = last.state

    @property
    def options(self) -> list[str]:
        return self.data.chime_sounds

    @property
    def current_option(self) -> str | None:
        return self.coordinator.chime_play.get("sound") or next(iter(self.options), None)

    async def async_select_option(self, option: str) -> None:
        self.coordinator.chime_play["sound"] = option
        self.async_write_ha_state()


class TapoChimePlayNumber(TapoEntity, RestoreNumber):
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: TapoCoordinator, description: NumberEntityDescription, field: str) -> None:
        super().__init__(coordinator, description)
        self._field = field

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (last := await self.async_get_last_number_data()) is not None and last.native_value is not None:
            self.coordinator.chime_play[self._field] = last.native_value

    @property
    def native_value(self) -> float:
        return self.coordinator.chime_play[self._field]

    async def async_set_native_value(self, value: float) -> None:
        self.coordinator.chime_play[self._field] = _duration(value) if self._field == "duration" else round(value)
        self.async_write_ha_state()


class TapoChimePlay(TapoEntity, ButtonEntity):
    async def async_press(self) -> None:
        play = self.coordinator.chime_play
        sound = play.get("sound") or next(iter(self.data.chime_sounds), "")
        duration, volume = int(play["duration"]), int(play["volume"])
        await self.coordinator.async_command(lambda tapo: tapo.playAlarm(duration, sound, volume), retry=False)


def _per_doorbell(coordinator: TapoCoordinator, make: Callable[[str], list[TapoEntity]]) -> list[Any]:
    return [entity for mac in coordinator.data.chimes for entity in make(mac)]


def chime_switches(coordinator: TapoCoordinator) -> list[SwitchEntity]:
    ringtone = SwitchEntityDescription(key="chime_ringtone", translation_key="chime_ringtone")
    return _per_doorbell(coordinator, lambda mac: [TapoChimeRingtone(coordinator, ringtone, "on_off", mac)])


def chime_selects(coordinator: TapoCoordinator) -> list[SelectEntity]:
    if not coordinator.data.chime_sounds:
        return []
    sound = SelectEntityDescription(key="chime_sound", translation_key="chime_sound")
    play = SelectEntityDescription(key="chime_play_sound", translation_key="chime_play_sound")
    return [
        TapoChimePlaySound(coordinator, play),
        *_per_doorbell(coordinator, lambda mac: [TapoChimeSound(coordinator, sound, "type", mac)]),
    ]


def chime_numbers(coordinator: TapoCoordinator) -> list[NumberEntity]:
    if not coordinator.data.chime_sounds:
        return []

    def describe(key: str, options: dict[str, Any]) -> NumberEntityDescription:
        return NumberEntityDescription(key=key, translation_key=key, **options)

    volume, duration = describe("chime_volume", _VOLUME), describe("chime_duration", _DURATION)
    return [
        TapoChimePlayNumber(coordinator, describe("chime_play_volume", _VOLUME), "volume"),
        TapoChimePlayNumber(coordinator, describe("chime_play_duration", _DURATION), "duration"),
        *_per_doorbell(
            coordinator,
            lambda mac: [
                TapoChimeNumber(coordinator, volume, "volume", mac),
                TapoChimeNumber(coordinator, duration, "duration", mac),
            ],
        ),
    ]


def chime_buttons(coordinator: TapoCoordinator) -> list[ButtonEntity]:
    if not coordinator.data.chime_sounds:
        return []
    return [TapoChimePlay(coordinator, ButtonEntityDescription(key="chime_play", translation_key="chime_play"))]
