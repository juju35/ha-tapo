"""Doorbells, chimes, hubs and their cameras, the text on the image and the clock."""

from __future__ import annotations

import copy
import logging
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import available_timezones

import pytest
from homeassistant.components.media_player import BrowseError
from homeassistant.components.media_source import async_browse_media
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytapo.media_stream._utils import StreamType
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.tapo_cameras.api import TapoError
from custom_components.tapo_cameras.clock import ZONES, standard_offset
from custom_components.tapo_cameras.const import CONF_CLOUD_PASSWORD, DOMAIN, FULL_REFRESH_INTERVAL

from .conftest import ENTRY_DATA, FakeCamera

MAC = "aa:bb:cc:dd:ee:ff"
CHILD = "802D0001"
DOORBELL = "11-22-33-44-55-66"


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def _id(hass: HomeAssistant, platform: str, key: str, device: str = MAC) -> str | None:
    return er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{device}_{key}")


async def _call(hass: HomeAssistant, platform: str, service: str, key: str, device: str = MAC, **data: Any) -> None:
    target = _id(hass, platform, key, device)
    assert target, key
    await hass.services.async_call(platform, service, {"entity_id": target, **data}, blocking=True)


def _device(hass: HomeAssistant, key: str) -> dr.DeviceEntry:
    registry = dr.async_get(hass)
    return next(
        device
        for entry in hass.config_entries.async_entries(DOMAIN)
        for device in dr.async_entries_for_config_entry(registry, entry.entry_id)
        if (DOMAIN, key) in device.identifiers
    )


def _state(hass: HomeAssistant, platform: str, key: str, device: str = MAC) -> str:
    return hass.states.get(_id(hass, platform, key, device)).state


# Text on the image

IMAGE = {
    "OSD": {
        "date": {"enabled": "on", "x_coor": "0", "y_coor": "0"},
        "week": {"enabled": "off", "x_coor": "0", "y_coor": "0"},
        "logo": {"enabled": "on", "x_coor": "0", "y_coor": "9150"},
        "font": {"size": "auto"},
        "label_info": [{"label_info_1": {"enabled": "off", "text": "Garden", "x_coor": "0", "y_coor": "500"}}],
    }
}
SET_IMAGE = {
    "dateEnabled": True,
    "weekEnabled": False,
    "logoEnabled": True,
    "labelEnabled": False,
    **dict.fromkeys(("dateX", "dateY", "weekX", "weekY", "logoX", "labelX"), 0),
    "logoY": 9150,
    "labelY": 500,
}


@pytest.fixture
def image(camera: FakeCamera) -> None:
    camera.tapo.executeFunction.side_effect = lambda _method, params: [
        {"method": request["method"], "error_code": 0, "result": copy.deepcopy(IMAGE)}
        for request in params["requests"]
        if request["method"] == "getOsd"
    ]
    camera.tapo.getOsd.side_effect = lambda: copy.deepcopy(IMAGE)


async def test_text_on_the_image(hass: HomeAssistant, camera: FakeCamera, image: None, entry: MockConfigEntry) -> None:
    await _setup(hass, entry)
    assert _state(hass, "text", "image_text") == ""
    await _call(hass, "text", "set_value", "image_text", value="Gate")
    camera.tapo.setOsd.assert_called_with("Gate", **{**SET_IMAGE, "labelEnabled": True})
    assert _state(hass, "text", "image_text") == "Gate"
    await _call(hass, "text", "set_value", "image_text", value="")
    camera.tapo.setOsd.assert_called_with("", **SET_IMAGE)

    assert [_state(hass, "switch", f"{part}_on_image") for part in ("date", "weekday", "logo")] == ["on", "off", "on"]
    await _call(hass, "switch", "turn_off", "date_on_image")
    camera.tapo.setOsd.assert_called_with("Garden", **{**SET_IMAGE, "dateEnabled": False})
    assert _state(hass, "switch", "date_on_image") == "off"
    await _call(hass, "switch", "turn_on", "weekday_on_image")
    camera.tapo.setOsd.assert_called_with("Garden", **{**SET_IMAGE, "weekEnabled": True})


# Doorbell


async def test_doorbell(hass: HomeAssistant, camera: FakeCamera, entry: MockConfigEntry) -> None:
    camera.state["getQuickRespList"] = [
        {
            "quick_response": {
                "quick_resp_audio": [
                    {"quick_resp_audio_1": {"id": "1", "name": "On my way"}},
                    {"quick_resp_audio_2": {"id": "2", "name": "Leave it at the door"}},
                ]
            }
        }
    ]
    camera.state["getRingStatus"] = [{"ring": {"status": {"enabled": "on"}}}]
    camera.state["getChimeRingPlan"] = [{"chime_ring_plan": {"chn1_chime_ring_plan": {"enabled": "off"}}}]
    await _setup(hass, entry)
    assert _state(hass, "select", "quick_response") == "unknown"
    await _call(hass, "select", "select_option", "quick_response", option="Leave it at the door")
    camera.tapo.playQuickResponse.assert_called_once_with("2")
    await _call(hass, "switch", "turn_off", "doorbell_ring")
    camera.tapo.setRingStatus.assert_called_once_with(False)
    await _call(hass, "switch", "turn_on", "chime_ring")
    camera.tapo.setChimeRingPlan.assert_called_once_with(enabled=True)


async def test_none_of_it_on_a_camera_without(hass: HomeAssistant, loaded: MockConfigEntry) -> None:
    keys = ("quick_response", "timezone", "siren_sound", "chime_play_sound")
    assert [_id(hass, "select", key) for key in keys] == [None] * 4
    assert _id(hass, "text", "image_text") is None
    assert _id(hass, "number", "siren_volume") is None
    assert _id(hass, "button", "sync_clock")


# Chime


@pytest.fixture
def chime(camera: FakeCamera) -> FakeCamera:
    info = {
        "type": "SMART.TAPOCHIME",
        "model": "D100C",
        "mac": "AA-BB-CC-DD-EE-FF",
        "nickname": "SGFsbA==",
        "ssid": "aG9tZQ==",
        "fw_ver": "1.1.0",
        "hw_ver": "1.0",
        "rssi": -52,
    }
    camera.state.clear()
    camera.state |= {
        "get_device_info": [info],
        "get_pair_list": [{"mac_list": [DOORBELL]}],
        "get_support_alarm_type_list": [{"alarm_type_list": ["Doorbell Ring 1", "Alarm 1"]}],
        "get_device_time": [{"timestamp": 0}],
        "get_chime_alarm_configure": [{"on_off": 1, "type": "Doorbell Ring 1", "volume": "7", "duration": "0"}],
    }
    camera.tapo.deviceType = "SMART.TAPOCHIME"
    camera.tapo.isKLAP = True
    camera.tapo.basicInfo = info
    return camera


@pytest.fixture
def no_account(hass: HomeAssistant) -> MockConfigEntry:
    """A hub or a chime: no camera account."""
    data = {CONF_HOST: "192.168.1.16", CONF_CLOUD_PASSWORD: "cloud-secret"}
    entry = MockConfigEntry(domain=DOMAIN, title="Hall", unique_id=MAC, data=data)
    entry.add_to_hass(hass)
    return entry


async def test_chime(hass: HomeAssistant, chime: FakeCamera, no_account: MockConfigEntry) -> None:
    await _setup(hass, no_account)
    device = _device(hass, MAC)
    assert (device.name, device.model, device.sw_version) == ("Hall", "D100C", "1.1.0")
    chime.tapo.executeFunction.assert_not_called()
    assert _state(hass, "sensor", "signal_strength") == "-52"
    for platform in ("camera", "binary_sensor", "text", "siren"):
        assert not [e for e in er.async_entries_for_device(er.async_get(hass), device.id, True) if e.domain == platform]
    assert _id(hass, "button", "reboot") is None

    ringtone = _id(hass, "switch", f"chime_ringtone_{DOORBELL}")
    assert hass.states.get(ringtone).state == "on"
    # No doorbell with this address in Home Assistant: named after it.
    assert hass.states.get(ringtone).name == "Hall Ring for 11:22:33:44:55:66"
    configure = chime.tapo.setChimeAlarmConfigure
    await _call(hass, "switch", "turn_off", f"chime_ringtone_{DOORBELL}")
    configure.assert_called_with(DOORBELL, enabled=False)
    assert hass.states.get(ringtone).state == "off"
    await _call(hass, "select", "select_option", f"chime_sound_{DOORBELL}", option="Alarm 1")
    configure.assert_called_with(DOORBELL, type="Alarm 1")
    await _call(hass, "number", "set_value", f"chime_volume_{DOORBELL}", value=9)
    configure.assert_called_with(DOORBELL, volume=9)
    # The chime takes 0, or 5 s and more.
    await _call(hass, "number", "set_value", f"chime_duration_{DOORBELL}", value=3)
    configure.assert_called_with(DOORBELL, duration=5)

    await _call(hass, "button", "press", "chime_play")
    chime.tapo.playAlarm.assert_called_with(0, "Doorbell Ring 1", 15)
    await _call(hass, "select", "select_option", "chime_play_sound", option="Alarm 1")
    await _call(hass, "number", "set_value", "chime_play_volume", value=4)
    await _call(hass, "number", "set_value", "chime_play_duration", value=10)
    await _call(hass, "button", "press", "chime_play")
    chime.tapo.playAlarm.assert_called_with(10, "Alarm 1", 4)


async def test_chime_names_the_doorbell(hass: HomeAssistant, chime: FakeCamera, no_account: MockConfigEntry) -> None:
    other = MockConfigEntry(domain="other")
    other.add_to_hass(hass)
    dr.async_get(hass).async_get_or_create(
        config_entry_id=other.entry_id, connections={(dr.CONNECTION_NETWORK_MAC, "11:22:33:44:55:66")}, name="Gate"
    )
    await _setup(hass, no_account)
    assert hass.states.get(_id(hass, "switch", f"chime_ringtone_{DOORBELL}")).name == "Hall Ring for Gate"


async def test_account_only_for_a_camera(hass: HomeAssistant, camera: FakeCamera, request) -> None:
    async def submit(data: dict[str, Any]) -> dict[str, Any]:
        flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        return await hass.config_entries.flow.async_configure(flow["flow_id"], data)

    alone = {k: v for k, v in ENTRY_DATA.items() if k not in (CONF_USERNAME, CONF_PASSWORD)}
    result = await submit(alone)
    assert result["errors"] == {CONF_USERNAME: "account_required", CONF_PASSWORD: "account_required"}
    request.getfixturevalue("chime")
    result = await submit(alone)
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Hall"
    assert result["result"].unique_id == MAC


# Hub


@pytest.fixture
def hub(camera: FakeCamera) -> FakeCamera:
    """A hub with a siren, a battery camera (`camera.child`) and a door sensor."""
    info = {"device_type": "SMART.TAPOHUB", "device_model": "H200", "device_alias": "Hub", "mac": "AA-BB-CC-DD-EE-FF"}
    child_state = {
        "getDeviceInfo": [
            {
                "device_info": {
                    "basic_info": {
                        "device_type": "SMART.IPCAMERA",
                        "device_model": "C420",
                        "device_alias": "Garden",
                        "battery_percent": 80,
                    }
                }
            }
        ],
        "getLensMaskConfig": copy.deepcopy(camera.state["getLensMaskConfig"]),
    }
    camera.state.clear()
    camera.state |= {
        "getDeviceInfo": [{"device_info": {"basic_info": info}}],
        "getChildDeviceList": [
            {
                "child_device_list": [
                    {"device_id": CHILD, "category": "camera"},
                    {"device_id": "802E0002", "category": "subg.trigger.contact-sensor"},
                    {"device_id": "../etc", "category": "camera"},
                ]
            }
        ],
        "getSirenConfig": [{"siren_type": "Alarm 1", "volume": "5", "duration": 300}],
        "getSirenStatus": [False, {"status": "off"}],
        "getSirenTypeList": [False, {"siren_type_list": ["Alarm 1", "Alarm 2"]}],
        "getHubStorage": [{"hub_manage": {"hub_storage_info": {}}}],
    }
    camera.tapo.deviceType = "SMART.TAPOHUB"
    camera.tapo.executeFunction.return_value = []
    camera.child = MagicMock(name="child", deviceType="SMART.IPCAMERA", isKLAP=False)
    camera.child.getMost.side_effect = lambda omit_methods=(): {
        **copy.deepcopy(child_state),
        **{method: [False] for method in omit_methods},
    }
    camera.child.executeFunction.return_value = []
    camera.constructor.side_effect = lambda *args, childID=None, **kwargs: camera.child if childID else camera.tapo
    return camera


async def test_hub(hass: HomeAssistant, hub: FakeCamera, no_account: MockConfigEntry) -> None:
    await _setup(hass, no_account)
    await _call(hass, "siren", "turn_on", "siren")
    hub.tapo.setHubSirenStatus.assert_called_once_with(True)
    assert _state(hass, "siren", "siren") == "on"
    await _call(hass, "number", "set_value", "siren_volume", value=8)
    hub.tapo.setHubSirenConfig.assert_called_with(volume="8")
    await _call(hass, "number", "set_value", "siren_duration", value=60)
    hub.tapo.setHubSirenConfig.assert_called_with(duration=60)
    await _call(hass, "select", "select_option", "siren_sound", option="Alarm 2")
    hub.tapo.setHubSirenConfig.assert_called_with(siren_type="Alarm 2")

    # Its camera is a device of its own, driven through the hub's session.
    device = _device(hass, CHILD)
    assert (device.name, device.model) == ("Garden", "C420")
    assert device.via_device_id == _device(hass, MAC).id
    assert _state(hass, "sensor", "battery", CHILD) == "80"
    await _call(hass, "switch", "turn_on", "privacy_mode", CHILD)
    hub.child.setPrivacyMode.assert_called_once_with(True)
    hub.tapo.setPrivacyMode.assert_not_called()
    created = [call.kwargs for call in hub.constructor.call_args_list if "childID" in call.kwargs]
    assert [(options["childID"], options["transport"]) for options in created] == [(CHILD, hub.tapo.transport)]
    assert not hass.states.async_all("camera")
    # A battery camera is not read every 30 s.
    assert no_account.runtime_data.children[0].update_interval == timedelta(minutes=5)


async def test_hub_recordings(hass: HomeAssistant, hub: FakeCamera, no_account: MockConfigEntry) -> None:
    await _setup(hass, no_account)
    recordings = no_account.runtime_data.children[0].recordings
    assert (recordings.key, recordings.title, recordings.available) == (
        f"{no_account.entry_id}.{CHILD}",
        "Garden",
        True,
    )
    assert recordings._folder.name == "hall_garden"
    assert not no_account.runtime_data.recordings.available
    hub.child.getRecordingsList.return_value = [{"search_results_1": {"date": "20261222"}}]
    assert await recordings.async_days() == ["2026-12-22"]


async def test_hub_recordings_storage_not_told(
    hass: HomeAssistant, hub: FakeCamera, no_account: MockConfigEntry, caplog: pytest.LogCaptureFixture
) -> None:
    """#48: an H200 that refuses the storage requests still has its cameras in the media browser."""
    hub.state["getHubStorage"] = [False]
    hub.state["getSdCardStatus"] = [False]
    await _setup(hass, no_account)
    assert {"getHubStorage", "getSdCardStatus"} <= no_account.runtime_data.unsupported
    recordings = no_account.runtime_data.children[0].recordings
    assert recordings.available
    assert [node.title for node in (await async_browse_media(hass, f"media-source://{DOMAIN}")).children] == ["Garden"]
    # What fails when it is opened is in the log, without debug logging; a timeout has no text of its own.
    caplog.set_level(logging.WARNING, "custom_components.tapo_cameras")
    for error, told in ((Exception("Error: busy"), "Error: busy"), (TimeoutError(), "no answer in time")):
        hub.child.getRecordingsList.side_effect = error
        with pytest.raises(BrowseError) as raised:
            await async_browse_media(hass, f"media-source://{DOMAIN}/{recordings.key}")
        assert raised.value.translation_placeholders == {"name": "Garden", "error": told}
        assert f"Recordings of Garden not listed: {told}" in caplog.text


async def test_hub_recordings_empty_slot(hass: HomeAssistant, hub: FakeCamera, no_account: MockConfigEntry) -> None:
    """A hub that tells its slot is empty: nothing to browse."""
    hub.state["getHubStorage"] = [False]
    hub.state["getSdCardStatus"] = [{"harddisk_manage": {"hd_info": [{"hd_info_1": {"status": "offline"}}]}}]
    await _setup(hass, no_account)
    assert not no_account.runtime_data.children[0].recordings.available


async def test_hub_recordings_month_by_month(
    hass: HomeAssistant, hub: FakeCamera, no_account: MockConfigEntry, freezer: Any
) -> None:
    """#48: a hub gives up on a search that covers too many days."""
    freezer.move_to("2026-12-23 11:00:00+00:00")
    await _setup(hass, no_account)
    recordings = no_account.runtime_data.children[0].recordings
    found = {"202612": ["20261222"], "202601": ["20260102"], "202402": ["20240229"]}

    def search(start_date: str, end_date: str) -> list[dict[str, Any]]:
        # A month without a recording comes without its results.
        return [{f"search_results_{i}": {"date": day}} for i, day in enumerate(found[start_date[:6]], 1)]

    asked = hub.child.getRecordingsList
    asked.side_effect = search
    assert await recordings.async_days() == ["2026-12-22", "2026-01-02", "2024-02-29"], "empty months in between"
    periods = [tuple(call.kwargs.values()) for call in asked.call_args_list]
    assert len(periods) == 36, "three calendar years"
    assert (periods[0], periods[1], periods[-2], periods[-1]) == (
        ("20261201", "20261224"),
        ("20261101", "20261130"),
        ("20240201", "20240229"),
        ("20240101", "20240131"),
    )
    # The copy of the last days doesn't look further.
    asked.reset_mock()
    await recordings.async_days("2026-12-17")
    assert [tuple(call.kwargs.values()) for call in asked.call_args_list] == [("20261217", "20261224")]


async def test_hub_recordings_of_the_past_not_read(
    hass: HomeAssistant, hub: FakeCamera, no_account: MockConfigEntry, freezer: Any
) -> None:
    freezer.move_to("2026-12-23 11:00:00+00:00")
    await _setup(hass, no_account)
    recordings = no_account.runtime_data.children[0].recordings
    answers = [[{"search_results_1": {"date": "20261222"}}], Exception("Error: busy")]
    hub.child.getRecordingsList.side_effect = answers
    assert await recordings.async_days() == ["2026-12-22"], "this month's all the same"
    recordings._lists.clear()
    hub.child.getRecordingsList.side_effect = Exception("Error: busy")
    with pytest.raises(TapoError):
        await recordings.async_days()


async def test_hub_recordings_of_a_slow_hub(
    hass: HomeAssistant, hub: FakeCamera, no_account: MockConfigEntry, freezer: Any
) -> None:
    """The oldest months are left out, later when no day was found yet."""
    freezer.move_to("2026-12-23 11:00:00+00:00")
    await _setup(hass, no_account)
    recordings = no_account.runtime_data.children[0].recordings
    clock = 0.0

    def search(start_date: str, end_date: str) -> list[dict[str, Any]]:
        nonlocal clock
        clock += 6
        return [{"search_results_1": {"date": "20260802"}}] if start_date == "20260801" else []

    hub.child.getRecordingsList.side_effect = search
    with patch("custom_components.tapo_cameras.recordings.monotonic", lambda: clock):
        assert await recordings.async_days() == ["2026-08-02"]
    assert hub.child.getRecordingsList.call_count == 5, "December to August"
    recordings._lists.clear()
    hub.child.getRecordingsList.reset_mock()
    hub.child.getRecordingsList.side_effect = lambda **period: search(period["start_date"], "") and []
    with patch("custom_components.tapo_cameras.recordings.monotonic", lambda: clock):
        assert await recordings.async_days() == []
    assert hub.child.getRecordingsList.call_count == 11, "a minute, not the 36 months"


@pytest.mark.parametrize(
    ("components", "mac", "newer"),
    [
        (["playback", "recordDownload"], "AA-BB-CC-00-11-22", True),
        (["playback"], "AA-BB-CC-00-11-22", False),
        (["recordDownload"], None, False),
        (None, "AA-BB-CC-00-11-22", False),
    ],
)
async def test_hub_download_request(
    hass: HomeAssistant,
    hub: FakeCamera,
    no_account: MockConfigEntry,
    components: list[str] | None,
    mac: str | None,
    newer: bool,
) -> None:
    """#48: recent hub firmwares send a recording for the request that names the camera by its MAC address."""
    await _setup(hass, no_account)
    device = no_account.runtime_data.children[0]
    device.data.basic_info["mac"] = mac
    child = hub.child
    child.host, child.cloudPassword, child.superSecretKey = "192.0.2.1", "secret", ""
    child.streamPort, child.playerID = 8800, "player"
    child.getTimeCorrection.return_value = 3
    listed = {"app_component": {"app_component_list": [{"name": name} for name in components or []]}}
    child.executeFunction.side_effect = [listed] if components else Exception("Error: unknown method")
    tapo, _, offset = await device.client.async_call(device.recordings._prepare)
    assert offset == 3
    assert (tapo is not child) is newer
    if not newer:
        return
    assert tapo.getUserID is child.getUserID
    assert tapo.getMediaSession(StreamType.Download).query_params == {
        "camera_mac": "AABBCC001122",
        "type": "download",
        "playerId": "player",
        "media_type": 0,
    }
    # Refused by the hub: the library asks again its older way.
    tapo.downloader = MagicMock(method="playback")
    assert tapo.getMediaSession(StreamType.Download) is child.getMediaSession.return_value
    # The components are asked for once.
    await device.client.async_call(device.recordings._prepare)
    assert [call.args[0] for call in child.executeFunction.call_args_list].count("getAppComponentList") == 1


async def test_hub_camera_asleep(hass: HomeAssistant, hub: FakeCamera, no_account: MockConfigEntry) -> None:
    answer = hub.child.getMost.side_effect
    hub.child.getMost.side_effect = Exception("Error: device offline")
    await _setup(hass, no_account)
    assert no_account.state is ConfigEntryState.LOADED
    assert _id(hass, "sensor", "battery", CHILD) is None
    # Looked for again: added once it answers.
    hub.child.getMost.side_effect = answer
    async_fire_time_changed(hass, dt_util.utcnow() + FULL_REFRESH_INTERVAL + timedelta(seconds=1))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _state(hass, "sensor", "battery", CHILD) == "80"


async def test_hub_logs_in_again(hass: HomeAssistant, hub: FakeCamera, no_account: MockConfigEntry) -> None:
    await _setup(hass, no_account)
    child, session = no_account.runtime_data.children[0], MagicMock(name="new session")
    await no_account.runtime_data.client.async_close()
    hub.constructor.side_effect = lambda *args, childID=None, **kwargs: hub.child if childID else session
    await child.client.async_call(lambda tapo: tapo.reboot())
    assert hub.constructor.call_args.kwargs["transport"] is session.transport
    assert child.client.logins == 2


# Clock


def test_zones() -> None:
    assert set(ZONES) <= available_timezones()
    assert standard_offset("Europe/Brussels") == "UTC+01:00"
    assert standard_offset("Canada/Newfoundland") == "UTC-03:30"
    assert standard_offset("Asia/Kolkata") == "UTC+05:30"
    assert standard_offset("Europe/London") == "UTC-00:00"


async def test_timezone(hass: HomeAssistant, camera: FakeCamera, entry: MockConfigEntry) -> None:
    basic = {"timezone": "UTC+01:00", "zone_id": "Europe/Paris", "timing_mode": "manual"}
    camera.state["getTimezone"] = [{"system": {"basic": basic}}]
    er.async_get(hass).async_get_or_create(
        "select", DOMAIN, f"{MAC}_timezone", config_entry=entry, disabled_by=None, suggested_object_id="zone"
    )
    await _setup(hass, entry)
    state = hass.states.get("select.zone")
    # A zone out of the list is kept.
    assert state.state == state.attributes["options"][0] == "Europe/Paris"
    await _call(hass, "select", "select_option", "timezone", option="Asia/Tokyo")
    camera.tapo.setTimezone.assert_called_once_with("UTC+09:00", "Asia/Tokyo", "manual")
    assert hass.states.get("select.zone").state == "Asia/Tokyo"


class FakeClock:
    """A camera's clock, `late` seconds late, that adds `error` seconds to the time it is given."""

    def __init__(self, camera: FakeCamera, late: float, error: float = 0) -> None:
        self.late, self.error = late, error
        self.set = 0
        camera.tapo.getTime.side_effect = lambda: {
            "system": {"clock_status": {"seconds_from_1970": dt_util.utcnow().timestamp() - self.late}}
        }

    async def set_time(self, params: dict[str, Any]) -> None:
        self.set += 1
        date, time = params["UTCDateTime"]["Date"], params["UTCDateTime"]["Time"]
        given = dt_util.utcnow().replace(
            year=date["Year"],
            month=date["Month"],
            day=date["Day"],
            hour=time["Hour"],
            minute=time["Minute"],
            second=time["Second"],
            microsecond=0,
        )
        self.late = (dt_util.utcnow() - given).total_seconds() - self.error


@pytest.mark.parametrize(("late", "error", "sets"), [(2, 0, 0), (400, 0, 1), (400, 3600, 2)])
async def test_set_the_clock(
    hass: HomeAssistant, loaded: MockConfigEntry, camera: FakeCamera, late: int, error: int, sets: int
) -> None:
    clock = FakeClock(camera, late, error)
    onvif = MagicMock(update_xaddrs=AsyncMock(), close=AsyncMock())
    onvif.create_devicemgmt_service = AsyncMock(
        return_value=MagicMock(SetSystemDateAndTime=AsyncMock(side_effect=clock.set_time))
    )
    with patch("custom_components.tapo_cameras.clock.onvif_class", return_value=MagicMock(return_value=onvif)):
        await _call(hass, "button", "press", "sync_clock")
        assert clock.set == sets
        assert abs(clock.late) < 5
        assert onvif.close.await_count == (1 if sets else 0)
        # A camera that keeps its own time: said, not hidden.
        clock.late = 400
        onvif.create_devicemgmt_service.return_value.SetSystemDateAndTime = AsyncMock()
        with pytest.raises(HomeAssistantError):
            await _call(hass, "button", "press", "sync_clock")
