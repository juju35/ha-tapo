"""The automatic alarm, whose settings are written all together, and the settings some cameras lack."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tapo_cameras.const import DOMAIN

from .conftest import FakeCamera

INFO = {
    "enabled": "off",
    "alarm_mode": ["sound", "light"],
    "alarm_volume": "high",
    "alarm_duration": "0",
    "alarm_type": "3",
}


def _entity_id(hass: HomeAssistant, platform: str, key: str) -> str | None:
    return er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"aa:bb:cc:dd:ee:ff_{key}")


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_alarm_settings(hass: HomeAssistant, camera: FakeCamera, entry: MockConfigEntry) -> None:
    camera.state["getLastAlarmInfo"] = [{"msg_alarm": {"chn1_msg_alarm_info": dict(INFO)}}]
    camera.tapo.getAlarm.side_effect = lambda: dict(INFO)
    await _setup(hass, entry)
    rest = {"alarmVolume": "high", "alarmDuration": "0", "alarmType": "3"}

    mode = _entity_id(hass, "select", "alarm_mode")
    assert hass.states.get(mode).state == "sound_and_light"
    await hass.services.async_call("select", "select_option", {"entity_id": mode, "option": "light"}, blocking=True)
    camera.tapo.setAlarm.assert_called_with(False, soundEnabled=False, lightEnabled=True, **rest)
    assert hass.states.get(mode).state == "light"

    switch = _entity_id(hass, "switch", "automatic_alarm")
    await hass.services.async_call("switch", "turn_on", {"entity_id": switch}, blocking=True)
    camera.tapo.setAlarm.assert_called_with(True, soundEnabled=True, lightEnabled=True, **rest)

    number = _entity_id(hass, "number", "alarm_duration")
    await hass.services.async_call("number", "set_value", {"entity_id": number, "value": 30}, blocking=True)
    camera.tapo.setAlarm.assert_called_with(
        False, soundEnabled=True, lightEnabled=True, alarmVolume="high", alarmDuration="30", alarmType="3"
    )


async def test_settings_of_some_cameras(hass: HomeAssistant, camera: FakeCamera, entry: MockConfigEntry) -> None:
    camera.state["getMediaEncrypt"] = [{"cet": {"media_encrypt": {"enabled": "off"}}}]
    camera.state["getVideoQualities"] = [{"video": {"main": {"hdr": "0"}}}]
    camera.state["getFloodlightConfig"] = [
        {"floodlight": {"config": {"img_det_tri_enabled": "on", "intensity_level": "40"}}}
    ]
    camera.state["getPirDetConfig"] = [{"pir_detection": {"pir_det": {"enabled": "on"}}}]
    camera.state["getDeviceInfo"][0]["device_info"]["basic_info"]["battery_percent"] = 74
    await _setup(hass, entry)
    for platform, key, state in (
        ("switch", "media_encryption", "off"),
        ("switch", "hdr", "off"),
        ("switch", "floodlight_on_detection", "on"),
        ("switch", "pir_detection", "on"),
        ("number", "floodlight_intensity", "40"),
        ("sensor", "battery", "74"),
    ):
        assert hass.states.get(_entity_id(hass, platform, key)).state == state, key
    hdr = _entity_id(hass, "switch", "hdr")
    await hass.services.async_call("switch", "turn_on", {"entity_id": hdr}, blocking=True)
    camera.tapo.setHDR.assert_called_once_with(True)
    patrol = _entity_id(hass, "button", "patrol_horizontal")
    await hass.services.async_call("button", "press", {"entity_id": patrol}, blocking=True)
    camera.tapo.setCruise.assert_called_once_with(True, "x")


async def test_no_entity_without_the_setting(hass: HomeAssistant, loaded: MockConfigEntry) -> None:
    for platform, key in (("switch", "hdr"), ("switch", "media_encryption"), ("sensor", "battery")):
        assert _entity_id(hass, platform, key) is None
