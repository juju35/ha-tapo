"""Baby camera (Tapo C840): night light, baby detections, no phantom spotlight, extra requests."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.components.camera import async_get_stream_source
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tapo_cameras.const import DOMAIN, EXTRA_REQUESTS
from custom_components.tapo_cameras.diagnostics import async_get_config_entry_diagnostics
from custom_components.tapo_cameras.model import TapoData

from .conftest import FakeCamera

C840 = json.loads((Path(__file__).parent / "fixtures" / "c840.json").read_text(encoding="utf-8"))


class FakeBabyCamera(FakeCamera):
    """A C840: the library's batch, then the extra requests answered by `executeFunction`."""

    def __init__(self) -> None:
        super().__init__()
        self.state = copy.deepcopy(C840["getMost"])
        self.extra: dict[str, dict[str, Any]] = copy.deepcopy(C840["_extra"])
        self.tapo.basicInfo = self.state["getDeviceInfo"][0]
        self.tapo.executeFunction.side_effect = self.execute
        self.writes: list[tuple[str, dict[str, Any]]] = []

    def execute(self, method: str, params: dict[str, Any]) -> Any:
        if method == "multipleRequest":
            responses = []
            for request in params["requests"]:
                name = request["method"]
                if name in self.extra:
                    responses.append({"method": name, "result": copy.deepcopy(self.extra[name]), "error_code": 0})
                else:
                    responses.append({"method": name, "result": {}, "error_code": -40210})
            return responses
        self.writes.append((method, params))
        return {}


@pytest.fixture
def baby() -> FakeBabyCamera:
    fake = FakeBabyCamera()
    with (
        patch("custom_components.tapo_cameras.api.Tapo", fake.constructor),
        patch("custom_components.tapo_cameras.config_flow.Tapo", fake.constructor),
    ):
        yield fake


@pytest.fixture
async def baby_loaded(hass: HomeAssistant, baby: FakeBabyCamera, entry: MockConfigEntry) -> MockConfigEntry:
    with patch("custom_components.tapo_cameras.camera.async_get_image", return_value=b"jpeg"):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        yield entry


def _entity_id(hass: HomeAssistant, platform: str, key: str) -> str | None:
    return er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"aa:bb:cc:dd:ee:ff_{key}")


async def test_night_light_state_and_brightness(
    hass: HomeAssistant, baby_loaded: MockConfigEntry, baby: FakeBabyCamera
) -> None:
    light = _entity_id(hass, "light", "night_light")
    assert light, "night light not created"
    state = hass.states.get(light)
    assert state.state == "off"
    assert state.attributes["light_type"] == "cold"
    assert state.attributes["supported_color_modes"] == ["brightness"]

    await hass.services.async_call("light", "turn_on", {"entity_id": light, "brightness": 51}, blocking=True)
    baby.tapo.manualNightlightOp.assert_called_once_with(True)
    baby.tapo.setNightlightConfig.assert_called_once_with(20)
    state = hass.states.get(light)
    assert state.state == "on"
    assert state.attributes["brightness"] == 51

    # Already on, no brightness: nothing is sent.
    await hass.services.async_call("light", "turn_on", {"entity_id": light}, blocking=True)
    assert baby.tapo.manualNightlightOp.call_count == 1

    await hass.services.async_call("light", "turn_off", {"entity_id": light}, blocking=True)
    baby.tapo.manualNightlightOp.assert_called_with(False)
    assert hass.states.get(light).state == "off"


async def test_telephoto_lens(hass: HomeAssistant, baby_loaded: MockConfigEntry) -> None:
    """Two lenses, two cameras: the quality is shared, each has its own streams."""
    wide, tele = _entity_id(hass, "camera", "camera"), _entity_id(hass, "camera", "telephoto")
    assert tele == f"{wide}_telephoto"
    base = "rtsp://camuser:cam-secret@192.168.1.15:554"
    assert await async_get_stream_source(hass, wide) == f"{base}/stream1"
    assert await async_get_stream_source(hass, tele) == f"{base}/stream6"

    quality = _entity_id(hass, "select", "stream_quality")
    await hass.services.async_call("select", "select_option", {"entity_id": quality, "option": "sd"}, blocking=True)
    assert await async_get_stream_source(hass, wide) == f"{base}/stream2"
    assert await async_get_stream_source(hass, tele) == f"{base}/stream7"

    await hass.services.async_call("camera", "turn_off", {"entity_id": tele}, blocking=True)
    for camera in (wide, tele):
        assert hass.states.get(camera).attributes["privacy_mode"] is True


async def test_no_telephoto_camera_with_one_lens(hass: HomeAssistant, loaded: MockConfigEntry) -> None:
    assert _entity_id(hass, "camera", "camera")
    assert _entity_id(hass, "camera", "telephoto") is None


@pytest.mark.parametrize(
    ("model", "dual"),
    [
        ("C840", True),
        ("C246D", True),
        ("C545D", True),
        ("C225", False),
        ("C210", False),
        ("D235", False),
        (None, False),
    ],
)
def test_dual_lens_models(model: str | None, dual: bool) -> None:
    info = {"device_info": {"basic_info": {"device_model": model}}}
    assert TapoData(raw={"getDeviceInfo": [info]}).dual_lens is dual


async def test_no_spotlight_without_white_lamp(hass: HomeAssistant, baby_loaded: MockConfigEntry) -> None:
    """The C840 (and the C225 v2) answer the white lamp requests with an intensity range of 0."""
    assert _entity_id(hass, "light", "spotlight") is None
    assert _entity_id(hass, "number", "spotlight_intensity") is None


async def test_spotlight_kept_when_the_camera_has_a_white_lamp(
    hass: HomeAssistant, loaded: MockConfigEntry, camera: FakeCamera
) -> None:
    assert _entity_id(hass, "light", "spotlight")
    assert _entity_id(hass, "number", "spotlight_intensity")
    assert _entity_id(hass, "light", "night_light") is None


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        ("baby_sleep_detection", "high"),
        ("baby_leave_detection", "off"),
        ("safe_fence_detection", "off"),
        ("caregiver_detection", "off"),
    ],
)
async def test_baby_detection_selects(
    hass: HomeAssistant, baby_loaded: MockConfigEntry, key: str, expected: str
) -> None:
    select = _entity_id(hass, "select", key)
    assert select, f"{key} not created"
    assert hass.states.get(select).state == expected


async def test_baby_detection_change(hass: HomeAssistant, baby_loaded: MockConfigEntry, baby: FakeBabyCamera) -> None:
    select = _entity_id(hass, "select", "baby_leave_detection")
    await hass.services.async_call("select", "select_option", {"entity_id": select, "option": "normal"}, blocking=True)
    assert (
        "setBabyLeaveDetectionConfig",
        {"baby_leave_detection": {"detection": {"enabled": "on", "sensitivity": "50"}}},
    ) in baby.writes
    assert hass.states.get(select).state == "normal"


async def test_face_cover_switch(hass: HomeAssistant, baby_loaded: MockConfigEntry, baby: FakeBabyCamera) -> None:
    switch = _entity_id(hass, "switch", "face_cover_detection")
    assert switch, "face cover switch not created"
    assert hass.states.get(switch).state == "on"
    await hass.services.async_call("switch", "turn_off", {"entity_id": switch}, blocking=True)
    assert (
        "setFacecoverDetectionConfig",
        {"facecover_detection": {"detection": {"enabled": "off"}}},
    ) in baby.writes
    assert hass.states.get(switch).state == "off"


async def test_no_baby_entities_on_other_cameras(hass: HomeAssistant, loaded: MockConfigEntry) -> None:
    for platform, key in [
        ("select", "baby_sleep_detection"),
        ("select", "baby_leave_detection"),
        ("select", "safe_fence_detection"),
        ("select", "caregiver_detection"),
        ("switch", "face_cover_detection"),
    ]:
        assert _entity_id(hass, platform, key) is None


async def test_unsupported_extra_requests_are_left_out(
    hass: HomeAssistant, camera: FakeCamera, entry: MockConfigEntry
) -> None:
    """A camera refusing the extra requests: they join the unsupported ones, asked at full refreshes only."""
    camera.tapo.executeFunction.side_effect = lambda method, params: [
        {"method": r["method"], "result": {}, "error_code": -40210} for r in params["requests"]
    ]
    with patch("custom_components.tapo_cameras.camera.async_get_image", return_value=b"jpeg"):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert set(EXTRA_REQUESTS) <= entry.runtime_data.unsupported


async def test_diagnostics_redact_the_system_alias(hass: HomeAssistant, baby_loaded: MockConfigEntry) -> None:
    diagnostics = await async_get_config_entry_diagnostics(hass, baby_loaded)
    sys_info = diagnostics["state"]["getDiagnoseMode"][0]["system"]["sys"]
    assert sys_info["dev_alias"] == "**REDACTED**"
    wan = diagnostics["state"]["getDeviceIpAddress"][0]["network"]["wan"]
    assert wan["pri_dns"] == "**REDACTED**"


async def test_no_baby_tracking_switch(hass: HomeAssistant, baby: FakeBabyCamera, entry: MockConfigEntry) -> None:
    """The C840 reports baby tracking but refuses to change it: no switch, and an old one is removed."""
    old = er.async_get(hass).async_get_or_create(
        "switch", DOMAIN, "aa:bb:cc:dd:ee:ff_smart_track_baby_enabled", config_entry=entry
    )
    with patch("custom_components.tapo_cameras.camera.async_get_image", return_value=b"jpeg"):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert er.async_get(hass).async_get(old.entity_id) is None
    assert _entity_id(hass, "switch", "smart_track_baby_enabled") is None
    assert _entity_id(hass, "switch", "smart_track_people_enabled") is not None
