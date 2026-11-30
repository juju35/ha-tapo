"""Detection events: parsing, subscription loss and recovery, sensors created before any event."""

from __future__ import annotations

import asyncio
import threading
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.tapo_cameras.const import (
    CONF_DETECTION_HOLD,
    CONF_MOTION_TIMEOUT,
    CONF_ONVIF_EVENTS,
    DOMAIN,
    EVENT_TAPO,
)
from custom_components.tapo_cameras.events import OnvifEvents, parse_message

from .conftest import FakeCamera

# The real subscription, before the autouse no_onvif fixture replaces it.
REAL_SUBSCRIBE = OnvifEvents._subscribe


def message(topic: str, name: str, value: str) -> SimpleNamespace:
    item = SimpleNamespace(Name=name, Value=value)
    payload = SimpleNamespace(Data=SimpleNamespace(SimpleItem=[item]), Source=SimpleNamespace(SimpleItem=[]))
    return SimpleNamespace(Topic=SimpleNamespace(_value_1=topic), Message=SimpleNamespace(_value_1=payload))


@pytest.mark.parametrize(
    ("topic", "name", "value", "expected"),
    [
        ("tns1:RuleEngine/CellMotionDetector/Motion", "IsMotion", "true", [("motion", True)]),
        ("tns1:RuleEngine/CellMotionDetector/People", "IsPeople", "false", [("person", False)]),
        ("tns1:RuleEngine/TPSmartEventDetector/TPSmartEvent", "IsVehicle", "true", [("vehicle", True)]),
        ("tns1:RuleEngine/TPSmartEventDetector/TPSmartEvent", "IsPet", "true", [("pet", True)]),
        ("tns1:RuleEngine/CellMotionDetector/LineCross", "IsLineCross", "true", [("line_crossing", True)]),
        ("tns1:RuleEngine/TamperDetector/Tamper", "IsTamper", "true", [("tamper", True)]),
        # A detection not known yet keeps its own key.
        ("tns1:RuleEngine/TPSmartEventDetector/TPSmartEvent", "IsFireAlarm", "true", [("fire_alarm", True)]),
        # A topic-named detection whose item is not "Is…".
        ("tns1:RuleEngine/CellMotionDetector/Motion", "State", "1", [("motion", True)]),
        # Not a detection.
        ("tns1:Device/HardwareFailure/StorageFailure", "Failed", "nope", []),
    ],
)
def test_parse_message(topic: str, name: str, value: str, expected: list) -> None:
    assert parse_message(message(topic, name, value)) == expected


class FakeSubscription:
    """A pull point: queued batches of messages, then waits like a camera with nothing to say."""

    def __init__(self) -> None:
        self.batches: asyncio.Queue = asyncio.Queue()
        self.lost = None
        service = MagicMock()
        service.PullMessages = AsyncMock(side_effect=self._pull)
        self.manager = MagicMock()
        self.manager.get_service.return_value = service
        self.manager.shutdown = AsyncMock()
        self.camera = MagicMock()
        self.camera.close = AsyncMock()

    async def _pull(self, params):
        batch = await self.batches.get()
        if isinstance(batch, Exception):
            raise batch
        return SimpleNamespace(NotificationMessage=batch)


@pytest.fixture
def subscription():
    fake = FakeSubscription()

    async def subscribe(self):
        self._lost.clear()
        return fake.camera, fake.manager

    with patch.object(OnvifEvents, "_subscribe", subscribe):
        yield fake


@pytest.fixture
async def with_events(hass: HomeAssistant, camera: FakeCamera, entry: MockConfigEntry, subscription) -> MockConfigEntry:
    hass.config_entries.async_update_entry(
        entry, options={CONF_ONVIF_EVENTS: True, CONF_MOTION_TIMEOUT: 60, CONF_DETECTION_HOLD: 0}
    )
    # Time jumps in these tests must not look like a dead connection (tested on its own below).
    with patch("custom_components.tapo_cameras.events.ONVIF_PULL_GRACE", 3600):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        yield entry
        await hass.config_entries.async_unload(entry.entry_id)


def _state(hass: HomeAssistant, key: str):
    entity_id = er.async_get(hass).async_get_entity_id("binary_sensor", DOMAIN, f"aa:bb:cc:dd:ee:ff_{key}")
    assert entity_id, key
    return hass.states.get(entity_id)


async def test_sensors_exist_before_any_event(hass: HomeAssistant, with_events: MockConfigEntry) -> None:
    for key in ("motion", "person", "vehicle", "pet", "tamper", "baby_cry", "line_crossing"):
        assert _state(hass, key).state == "off", key
    # Not supported by the fixture camera.
    assert er.async_get(hass).async_get_entity_id("binary_sensor", DOMAIN, "aa:bb:cc:dd:ee:ff_bark") is None
    assert _state(hass, "event_subscription").state == "on"


async def test_events_drive_the_sensors(hass: HomeAssistant, with_events: MockConfigEntry, subscription) -> None:
    fired = []
    hass.bus.async_listen(EVENT_TAPO, fired.append)
    await subscription.batches.put([message("tns1:RuleEngine/CellMotionDetector/Motion", "IsMotion", "true")])
    await hass.async_block_till_done()
    assert _state(hass, "motion").state == "on"
    assert fired[0].data["type"] == "motion"
    device = dr.async_entries_for_config_entry(dr.async_get(hass), with_events.entry_id)[0]
    assert fired[0].data["device_id"] == device.id

    await subscription.batches.put([message("tns1:RuleEngine/CellMotionDetector/Motion", "IsMotion", "false")])
    await hass.async_block_till_done()
    assert _state(hass, "motion").state == "off"


async def test_detection_held_after_the_camera_ends_it(
    hass: HomeAssistant, with_events: MockConfigEntry, subscription
) -> None:
    """A camera ending and starting a detection every few seconds: one detection, held after the end."""
    events = with_events.runtime_data.events
    events._hold = 30
    fired = []
    hass.bus.async_listen(EVENT_TAPO, fired.append)
    changes = []
    remove = events.async_add_listener(lambda: changes.append(events.states.get("motion")))
    start = message("tns1:RuleEngine/CellMotionDetector/Motion", "IsMotion", "true")
    end = message("tns1:RuleEngine/CellMotionDetector/Motion", "IsMotion", "false")
    now = dt_util.utcnow()
    for batch in ([start], [end], [start], [end]):
        await subscription.batches.put(batch)
        await hass.async_block_till_done()
    async_fire_time_changed(hass, now + timedelta(seconds=20))
    await hass.async_block_till_done()
    assert _state(hass, "motion").state == "on"
    async_fire_time_changed(hass, now + timedelta(seconds=31))
    await hass.async_block_till_done()
    remove()
    assert _state(hass, "motion").state == "off"
    assert changes == [True, False]
    assert len(fired) == 1


async def test_unknown_detection_gets_a_sensor(hass: HomeAssistant, with_events: MockConfigEntry, subscription) -> None:
    await subscription.batches.put(
        [message("tns1:RuleEngine/TPSmartEventDetector/TPSmartEvent", "IsFireAlarm", "true")]
    )
    await hass.async_block_till_done()
    assert _state(hass, "fire_alarm").state == "on"


async def test_safety_timeout(hass: HomeAssistant, with_events: MockConfigEntry, subscription) -> None:
    await subscription.batches.put([message("tns1:RuleEngine/PeopleDetector/People", "IsPeople", "true")])
    await hass.async_block_till_done()
    assert _state(hass, "person").state == "on"
    # The camera never sends the end of the event.
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()
    assert _state(hass, "person").state == "off"


async def test_subscription_loss_and_recovery(hass: HomeAssistant, with_events: MockConfigEntry, subscription) -> None:
    """A subscription that worked is replaced at once, its sensors staying available."""
    events = with_events.runtime_data.events
    await subscription.batches.put([message("tns1:RuleEngine/CellMotionDetector/Motion", "IsMotion", "true")])
    await hass.async_block_till_done()
    changes = []
    remove = events.async_add_listener(lambda: changes.append(events.connected))
    with patch.object(OnvifEvents, "_backoff", AsyncMock()) as backoff:
        await subscription.batches.put(TimeoutError("subscription gone"))
        await hass.async_block_till_done()
        backoff.assert_not_awaited()
    remove()
    assert False not in changes
    assert _state(hass, "event_subscription").state == "on"
    assert _state(hass, "motion").state == "on"
    subscription.manager.shutdown.assert_awaited()


async def test_camera_down_makes_sensors_unavailable(
    hass: HomeAssistant, with_events: MockConfigEntry, subscription
) -> None:
    """When no new subscription can be made (camera rebooting), the sensors turn unavailable."""
    events = with_events.runtime_data.events
    await subscription.batches.put([message("tns1:RuleEngine/CellMotionDetector/Motion", "IsMotion", "true")])
    await hass.async_block_till_done()
    calls = 0
    changes = []
    remove = events.async_add_listener(lambda: changes.append(events.connected))

    async def subscribe(self):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("No route to host")
        self._lost.clear()
        return subscription.camera, subscription.manager

    with (
        patch.object(OnvifEvents, "_subscribe", subscribe),
        patch.object(OnvifEvents, "_backoff", AsyncMock()) as backoff,
    ):
        await subscription.batches.put(TimeoutError("camera rebooting"))
        await hass.async_block_till_done()
        backoff.assert_awaited_once_with(5)
    remove()
    assert False in changes
    assert events.connected
    # The detection from before the loss is not known to have ended: cleared.
    assert _state(hass, "motion").state == "off"


async def test_subscription_whose_pulls_fail_does_not_flap(
    hass: HomeAssistant, with_events: MockConfigEntry, subscription
) -> None:
    """A camera that accepts the subscription but fails every pull: unavailable, retried less and less often."""
    events = with_events.runtime_data.events
    events.async_stop()
    events._set_connected(False, None)
    changes = []
    remove = events.async_add_listener(lambda: changes.append(events.connected))
    service = subscription.manager.get_service.return_value
    service.PullMessages.side_effect = Exception("Unknown action")
    waits = []

    async def wait(delay):
        waits.append(delay)
        if len(waits) == 4:
            raise asyncio.CancelledError

    with patch.object(OnvifEvents, "_backoff", side_effect=wait):
        events.async_start()
        with pytest.raises(asyncio.CancelledError):
            await events._task
    remove()
    assert waits == [5, 15, 30, 60]
    # Available once, on the first subscription, then no longer until a pull is answered.
    assert changes[0] is True
    assert True not in changes[1:]
    assert events.last_error == "Unknown action"
    assert _state(hass, "motion").state == "unavailable"


async def test_failed_subscribe_keeps_waiting_for_an_answer(
    hass: HomeAssistant, with_events: MockConfigEntry, subscription
) -> None:
    """Unanswered subscriptions and failed subscribes alternating: available again only on an answer."""
    events = with_events.runtime_data.events
    events.async_stop()
    events._set_connected(False, None)
    changes = []
    remove = events.async_add_listener(lambda: changes.append(events.connected))
    service = subscription.manager.get_service.return_value
    service.PullMessages.side_effect = Exception("Unknown action")
    calls = 0
    waits = []

    async def subscribe(self):
        nonlocal calls
        calls += 1
        if calls % 2 == 0:
            raise OSError("No route to host")
        self._lost.clear()
        return subscription.camera, subscription.manager

    async def wait(delay):
        waits.append(delay)
        if len(waits) == 5:
            raise asyncio.CancelledError

    with (
        patch.object(OnvifEvents, "_subscribe", subscribe),
        patch.object(OnvifEvents, "_backoff", side_effect=wait),
    ):
        events.async_start()
        with pytest.raises(asyncio.CancelledError):
            await events._task
    remove()
    assert waits == [5, 15, 30, 60, 120]
    assert changes[0] is True
    assert True not in changes[1:]


async def test_short_lived_subscriptions_back_off(
    hass: HomeAssistant, with_events: MockConfigEntry, subscription
) -> None:
    """A camera answering one pull then failing, at every subscription: waits between them, stays available."""
    events = with_events.runtime_data.events
    events.async_stop()
    changes = []
    remove = events.async_add_listener(lambda: changes.append(events.connected))
    service = subscription.manager.get_service.return_value
    pulls = 0

    async def pull(params):
        nonlocal pulls
        pulls += 1
        if pulls % 2:
            return SimpleNamespace(NotificationMessage=[])
        raise TimeoutError("subscription gone")

    waits = []

    async def wait(delay):
        waits.append(delay)
        if len(waits) == 3:
            raise asyncio.CancelledError

    service.PullMessages.side_effect = pull
    with (
        patch("custom_components.tapo_cameras.events.ONVIF_MIN_PULL_INTERVAL", 0),
        patch.object(OnvifEvents, "_backoff", side_effect=wait),
    ):
        events.async_start()
        with pytest.raises(asyncio.CancelledError):
            await events._task
    remove()
    # The first short-lived subscription is replaced at once, the next ones wait longer each time.
    assert waits == [5, 15, 30]
    assert pulls == 8
    assert False not in changes
    assert events.connected


async def test_cut_pulls_retried_and_shortened(hass: HomeAssistant, with_events: MockConfigEntry, subscription) -> None:
    """A camera that cuts long pulls: pulled again on the same subscription, then with a shorter timeout."""
    events = with_events.runtime_data.events
    changes = []
    remove = events.async_add_listener(lambda: changes.append(events.connected))
    clock = [1000.0]
    service = subscription.manager.get_service.return_value
    timeouts = []
    real_pull = service.PullMessages.side_effect

    async def pull(params):
        timeouts.append(params["Timeout"].total_seconds())
        if len(timeouts) <= 2:
            clock[0] += params["Timeout"].total_seconds()  # cut at the end of the wait
            raise aiohttp.ServerDisconnectedError
        return await real_pull(params)

    with (
        patch("custom_components.tapo_cameras.events.time.monotonic", side_effect=lambda: clock[0]),
        patch.object(OnvifEvents, "_backoff", AsyncMock()),
    ):
        service.PullMessages.side_effect = pull
        # The current pull (started before) ends; the next ones are cut twice, then answered.
        await subscription.batches.put([])
        await subscription.batches.put([message("tns1:RuleEngine/CellMotionDetector/People", "IsPeople", "true")])
        await hass.async_block_till_done()
    remove()
    assert timeouts[:3] == [20.0, 10.0, 5.0]
    assert False not in changes
    assert _state(hass, "person").state == "on"


async def test_dead_connection_detected(hass: HomeAssistant, with_events: MockConfigEntry, subscription) -> None:
    """A pull that never answers (connection dead without a reset) ends in a new subscription."""
    events = with_events.runtime_data.events
    events.async_stop()
    with (
        patch("custom_components.tapo_cameras.events.ONVIF_PULL_TIMEOUT", timedelta(seconds=0.01)),
        patch("custom_components.tapo_cameras.events.ONVIF_PULL_GRACE", 0.01),
        patch.object(OnvifEvents, "_backoff", AsyncMock(side_effect=asyncio.CancelledError)) as backoff,
    ):
        events.async_start()
        with pytest.raises(asyncio.CancelledError):
            await events._task
    backoff.assert_awaited_once_with(5)
    assert not events.connected


async def test_empty_answers_do_not_spin(hass: HomeAssistant, with_events: MockConfigEntry, subscription) -> None:
    """A firmware answering at once with nothing is pulled at most once a second."""
    waits = []

    async def wait(delay):
        waits.append(delay)
        if len(waits) == 3:
            raise asyncio.CancelledError

    events = with_events.runtime_data.events
    events.async_stop()
    for _ in range(5):
        await subscription.batches.put([])
    with patch.object(OnvifEvents, "_backoff", side_effect=wait):
        events.async_start()
        with pytest.raises(asyncio.CancelledError):
            await events._task
    assert waits == [1.0, 1.0, 1.0]


async def test_onvif_client_imported_in_executor_built_in_loop(hass: HomeAssistant) -> None:
    """The ONVIF client is imported in the executor (blocking file and certificate reads) and built in
    the event loop, which its HTTP sessions need."""
    from onvif import ONVIFCamera  # noqa: PLC0415

    events = OnvifEvents(hass, "192.168.1.15", 2020, "camuser", "campass", 60, lambda: None)
    loop_thread = threading.get_ident()
    imported = []

    def import_class():
        imported.append(threading.get_ident())
        return ONVIFCamera

    with (
        patch("custom_components.tapo_cameras.events._onvif_class", import_class),
        patch.object(ONVIFCamera, "update_xaddrs", AsyncMock()),
        patch.object(ONVIFCamera, "create_pullpoint_manager", AsyncMock(return_value="manager")),
    ):
        camera, manager = await REAL_SUBSCRIBE(events)
    try:
        assert imported and imported[0] != loop_thread
        assert isinstance(camera, ONVIFCamera)
        assert manager == "manager"
    finally:
        await camera.close()
