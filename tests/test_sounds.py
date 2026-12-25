"""Sound detections: read from the control API, as the cameras don't send them through ONVIF."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.tapo_cameras.api import TapoConnectionError, TapoError
from custom_components.tapo_cameras.const import (
    EVENT_TAPO,
    SOUNDS_POLL_INTERVAL,
    SOUNDS_QUICK_RETRIES,
    SOUNDS_RETRY_INTERVAL,
)
from custom_components.tapo_cameras.diagnostics import async_get_config_entry_diagnostics
from custom_components.tapo_cameras.sounds import SoundDetections, sound_of, sounds_in

from .conftest import FakeCamera
from .test_events import _state, subscription, with_events  # noqa: F401 - fixtures

CLOCK = 1_000_000


class Answers:
    """The camera's side: its last alarm, its clock and its list; None: refused."""

    def __init__(self, camera: FakeCamera) -> None:
        self.last: dict | None = {"last_alarm_type": "motion", "last_alarm_time": "100"}
        self.clock = CLOCK
        self.items: list[dict] | None = []
        self.asked: list[str] = []
        camera.tapo.executeFunction.side_effect = self.execute

    def execute(self, method, params):
        assert method == "multipleRequest"
        results = {
            "getLastAlarmInfo": self.last and {"system": {"last_alarm_info": self.last}},
            "getClockStatus": {"system": {"clock_status": {"seconds_from_1970": self.clock}}},
            "searchDetectionList": None if self.items is None else {"playback": {"search_detection_list": self.items}},
        }
        self.asked = [request["method"] for request in params["requests"]]
        return [
            {"method": m, "result": results[m], "error_code": 0}
            if results.get(m) is not None
            else {"method": m, "error_code": -40210}
            for m in self.asked
        ]


@pytest.fixture(autouse=True)
def no_background_looks():
    """The integration's own reader stays idle: a jump in time would make it ask in the middle of a test."""
    with patch.object(SoundDetections, "async_run", AsyncMock()):
        yield


@pytest.fixture
def answers(camera: FakeCamera) -> Answers:
    return Answers(camera)


@pytest.fixture
def sounds(answers: Answers, with_events: MockConfigEntry) -> SoundDetections:  # noqa: F811
    """A fresh reader, polled by hand."""
    coordinator = with_events.runtime_data
    return SoundDetections(coordinator, coordinator.events)


@pytest.mark.parametrize(
    ("alarm_type", "expected"),
    [
        (7, "baby_cry"),
        ("7", "baby_cry"),
        ("BabyCry", "baby_cry"),
        ("baby_crying", "baby_cry"),
        ("bark", "bark"),
        (12, "meow"),
        ("glass_break", "glass_break"),
        (2, None),
        ("motion", None),
        (None, None),
    ],
)
def test_sound_of(alarm_type, expected) -> None:
    assert sound_of(alarm_type) == expected


@pytest.mark.parametrize(
    ("item", "expected"),
    [
        # As a C840 lists them: a person, then a person and a baby crying in one entry.
        ({"alarm_type": 6, "events_1": 32}, set()),
        ({"alarm_type": 7, "events_1": 96}, {"baby_cry"}),
        # The same entry under the other type.
        ({"alarm_type": 6, "events_1": 96}, {"baby_cry"}),
        ({"alarm_type": 11, "events_1": 64}, {"bark", "baby_cry"}),
        ({"alarm_type": 7}, {"baby_cry"}),
        ({"alarm_type": 2, "events_1": None}, set()),
    ],
)
def test_sounds_in(item, expected) -> None:
    assert sounds_in(item) == expected


async def test_crying_joins_a_person(hass: HomeAssistant, answers: Answers, sounds: SoundDetections) -> None:
    """An entry already listed for a person, in which the baby starts to cry."""
    await sounds.async_poll()
    answers.items = [{"alarm_type": 6, "start_time": CLOCK, "end_time": CLOCK + 5, "events_1": 32}]
    await sounds.async_poll()
    await hass.async_block_till_done()
    assert _state(hass, "baby_cry").state == "off"
    answers.items = [{"alarm_type": 6, "start_time": CLOCK, "end_time": CLOCK + 10, "events_1": 96}]
    await sounds.async_poll()
    await hass.async_block_till_done()
    assert _state(hass, "baby_cry").state == "on"


async def test_busy_camera_asked_again_soon(answers: Answers, sounds: SoundDetections) -> None:
    with patch.object(sounds, "async_poll", AsyncMock(side_effect=TapoError("-40214"))):
        delays = [await sounds.async_look() for _ in range(SOUNDS_QUICK_RETRIES + 1)]
    assert delays == [SOUNDS_POLL_INTERVAL] * SOUNDS_QUICK_RETRIES + [SOUNDS_RETRY_INTERVAL]
    assert await sounds.async_look() == SOUNDS_POLL_INTERVAL
    with patch.object(sounds, "async_poll", AsyncMock(side_effect=TapoError("-40214"))):
        assert await sounds.async_look() == SOUNDS_POLL_INTERVAL


async def test_last_alarm(hass: HomeAssistant, answers: Answers, sounds: SoundDetections) -> None:
    fired = []
    hass.bus.async_listen(EVENT_TAPO, fired.append)
    answers.last = {"last_alarm_type": "baby_cry", "last_alarm_time": "100"}
    await sounds.async_poll()
    await hass.async_block_till_done()
    assert _state(hass, "baby_cry").state == "off"  # an old one

    answers.last = {"last_alarm_type": "baby_cry", "last_alarm_time": "200"}
    await sounds.async_poll()
    await sounds.async_poll()
    await hass.async_block_till_done()
    assert _state(hass, "baby_cry").state == "on"
    assert [event.data["type"] for event in fired] == ["baby_cry"]

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
    await hass.async_block_till_done()
    assert _state(hass, "baby_cry").state == "off"


async def test_other_alarms_are_left_to_onvif(hass: HomeAssistant, answers: Answers, sounds: SoundDetections) -> None:
    await sounds.async_poll()
    answers.last = {"last_alarm_type": "motion", "last_alarm_time": "200"}
    await sounds.async_poll()
    await hass.async_block_till_done()
    assert _state(hass, "motion").state == "off"
    assert sounds.as_dict()["alarm_types"] == {"motion": "200"}


async def test_list_of_the_sd_card(hass: HomeAssistant, answers: Answers, sounds: SoundDetections) -> None:
    answers.last = None
    await sounds.async_poll()
    assert "searchDetectionList" not in answers.asked  # the clock first
    answers.items = [{"alarm_type": 7, "start_time": CLOCK - 60, "end_time": CLOCK - 50}]
    await sounds.async_poll()
    await hass.async_block_till_done()
    assert _state(hass, "baby_cry").state == "off"

    # Followed by another detection: not lost.
    answers.items += [
        {"alarm_type": 7, "start_time": CLOCK + 2, "end_time": CLOCK + 4},
        {"alarm_type": 2, "start_time": CLOCK + 3, "end_time": CLOCK + 9},
    ]
    await sounds.async_poll()
    await hass.async_block_till_done()
    assert _state(hass, "baby_cry").state == "on"
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
    await sounds.async_poll()
    await hass.async_block_till_done()
    assert _state(hass, "baby_cry").state == "off"

    # The clock put back: a detection after that is new.
    answers.clock, answers.items = CLOCK - 3600, []
    await sounds.async_poll()
    answers.items = [{"alarm_type": 7, "start_time": CLOCK - 3590, "end_time": CLOCK - 3585}]
    await sounds.async_poll()
    await hass.async_block_till_done()
    assert _state(hass, "baby_cry").state == "on"


async def test_no_list_without_a_card(answers: Answers, sounds: SoundDetections) -> None:
    disk = sounds._coordinator.data.raw["getSdCardStatus"][0]["harddisk_manage"]["hd_info"][0]["hd_info_1"]
    disk["status"] = "offline"
    await sounds.async_poll()
    await sounds.async_poll()
    assert answers.asked == ["getLastAlarmInfo"]


@pytest.mark.parametrize(
    ("case", "polls", "delay"),
    [
        ("on", 1, SOUNDS_POLL_INTERVAL),
        ("off", 0, SOUNDS_POLL_INTERVAL),
        ("error", 1, SOUNDS_RETRY_INTERVAL),
        ("refused", 1, SOUNDS_RETRY_INTERVAL),
    ],
)
async def test_pace(answers: Answers, sounds: SoundDetections, case: str, polls: int, delay: float) -> None:
    if case == "off":
        sounds._coordinator.data.raw["getBCDConfig"][0]["sound_detection"]["bcd"]["enabled"] = "off"
    if case == "refused":
        answers.last = answers.items = None
        await sounds.async_poll()
        await sounds.async_poll()
    poll = AsyncMock(wraps=sounds.async_poll, side_effect=TapoConnectionError("lost") if case == "error" else None)
    with patch.object(sounds, "async_poll", poll):
        assert await sounds.async_look() == delay
    assert poll.await_count == polls


async def test_diagnostics(hass: HomeAssistant, answers: Answers, with_events: MockConfigEntry) -> None:  # noqa: F811
    await with_events.runtime_data.sounds.async_poll()
    diagnostics = await async_get_config_entry_diagnostics(hass, with_events)
    assert diagnostics["sounds"]["enabled"] is True
    assert diagnostics["sounds"]["alarm_types"] == {"motion": "100"}
