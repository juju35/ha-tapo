"""Sound detections (baby crying, barking, meowing, glass break), read from the control API.

The cameras notify them in the app but don't send them as ONVIF events. While at least one is turned
on, the camera is asked every few seconds for its last alarm (type and time) and, when it has an SD
card, for the list of its latest detections. Some cameras (the C840) call every last alarm "motion":
without a card, their sounds are not known. A new one turns its sensor on, through `OnvifEvents`.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from pytapo import Tapo

from .api import TapoError
from .const import SOUNDS_POLL_INTERVAL, SOUNDS_QUICK_RETRIES, SOUNDS_RETRY_INTERVAL, SOUNDS_WINDOW
from .coordinator import TapoCoordinator
from .events import OnvifEvents
from .model import dig, is_on

_LOGGER = logging.getLogger(__name__)

# Detection → its settings: request, then path to `enabled`.
SETTINGS: dict[str, tuple[str, ...]] = {
    "baby_cry": ("getBCDConfig", "sound_detection", "bcd", "enabled"),
    "bark": ("getBarkDetectionConfig", "bark_detection", "detection", "enabled"),
    "meow": ("getMeowDetectionConfig", "meow_detection", "detection", "enabled"),
    "glass_break": ("getGlassDetectionConfig", "glass_detection", "detection", "enabled"),
}
# Number of a detection in the camera's list.
ALARM_TYPES = {7: "baby_cry", 11: "bark", 12: "meow", 13: "glass_break"}
# Bit of `events_1`, what an entry of the list gathers: detections close to each other share one entry,
# whose type tells only one of them (seen on a C840: 32 a person, 96 a person and a baby crying).
EVENT_FLAGS = {64: "baby_cry"}
# Part of the last alarm's type, whose spelling depends on the firmware.
ALARM_NAMES = {"cry": "baby_cry", "bcd": "baby_cry", "bark": "bark", "meow": "meow", "glass": "glass_break"}

LAST_ALARM = {"method": "getLastAlarmInfo", "params": {"system": {"name": ["last_alarm_info"]}}}
CLOCK = {"method": "getClockStatus", "params": {"system": {"name": "clock_status"}}}


def sound_of(alarm_type: Any) -> str | None:
    """The sound detection a type stands for, a number or a name; None for the other detections."""
    text = str(alarm_type).strip().lower()
    if text.isdigit():
        return ALARM_TYPES.get(int(text))
    return next((key for part, key in ALARM_NAMES.items() if part in text), None)


def sounds_in(item: dict[str, Any]) -> set[str]:
    """The sound detections of an entry of the list: its type, and the others it gathers."""
    flags = _number(item.get("events_1")) or 0
    found = {key for flag, key in EVENT_FLAGS.items() if flags & flag}
    return found | {key} if (key := sound_of(item.get("alarm_type"))) else found


def _number(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class SoundDetections:
    """Looks for new sound detections of one camera."""

    def __init__(self, coordinator: TapoCoordinator, events: OnvifEvents) -> None:
        self._coordinator = coordinator
        self._events = events
        # Time of the last alarm already seen; None until the first answer, whose alarm is an old one.
        self._last_alarm: str | None = None
        # The camera's clock at the last look, and the end of the latest detection already seen.
        self._clock: int | None = None
        self._seen = 0
        self._failures = 0
        # Request → error code of its last answer (0: answered), and type of alarm → its last time.
        self.answers: dict[str, int] = {}
        self.alarm_types: dict[str, str] = {}

    @property
    def enabled(self) -> bool:
        data = self._coordinator.data
        return any(is_on(data.get(method, *path)) for method, *path in SETTINGS.values())

    async def async_run(self) -> None:
        while True:
            await asyncio.sleep(await self.async_look())

    async def async_look(self) -> float:
        """Look for new detections if one is turned on; seconds until the next look."""
        if not self._coordinator.last_update_success or not self.enabled:
            return SOUNDS_POLL_INTERVAL
        try:
            await self.async_poll()
        except TapoError as err:
            _LOGGER.debug("%s: sound detections not read: %s", self._coordinator.client.host, err)
            self._failures += 1
            # The camera answered, too busy for this one: asked again soon, the alert must not wait.
            busy = type(err) is TapoError and self._failures <= SOUNDS_QUICK_RETRIES
            return SOUNDS_POLL_INTERVAL if busy else SOUNDS_RETRY_INTERVAL
        self._failures = 0
        if any(self.answers.get(method) == 0 for method in ("getLastAlarmInfo", "searchDetectionList")):
            return SOUNDS_POLL_INTERVAL
        # The first look asks the clock alone: the list comes with the next one.
        if self._has_card and "searchDetectionList" not in self.answers:
            return SOUNDS_POLL_INTERVAL
        return SOUNDS_RETRY_INTERVAL

    @property
    def _has_card(self) -> bool:
        recordings = self._coordinator.recordings
        return recordings is not None and recordings.available

    async def async_poll(self) -> None:
        """Ask once; the first time only tells what is already old."""
        requests: list[dict[str, Any]] = [LAST_ALARM]
        if self._has_card:
            requests.append(CLOCK)
            if self._clock is not None:
                window = {
                    "start_index": 0,
                    "end_index": 999,
                    "channel": 0,
                    "start_time": self._clock - SOUNDS_WINDOW,
                    "end_time": self._clock + SOUNDS_WINDOW,
                }
                params = {"playback": {"search_detection_list": window}}
                requests.append({"method": "searchDetectionList", "params": params})

        def ask(tapo: Tapo) -> Any:
            return tapo.executeFunction("multipleRequest", {"requests": requests})

        responses = await self._coordinator.client.async_call(ask)
        results: dict[str, Any] = {}
        for response in responses if isinstance(responses, list) else []:
            if not isinstance(response, dict) or not isinstance(method := response.get("method"), str):
                continue
            self.answers[method] = code = response.get("error_code", 0)
            if code == 0:
                results[method] = response.get("result")
        found = self._from_list(results) | self._from_last_alarm(results)
        for key in sorted(found):
            self._events.async_pulse(key)

    def _from_last_alarm(self, results: dict[str, Any]) -> set[str]:
        info = dig(results.get("getLastAlarmInfo"), "system", "last_alarm_info")
        if not isinstance(info, dict) or info.get("last_alarm_time") is None:
            if "getLastAlarmInfo" in results:
                self.answers["getLastAlarmInfo"] = -1  # answered, without an alarm in it
            return set()
        at, kind = str(info["last_alarm_time"]), str(info.get("last_alarm_type"))
        before, self._last_alarm = self._last_alarm, at
        self.alarm_types[kind] = at
        if before is None or before == at:
            return set()
        key = sound_of(kind)
        return {key} if key else set()

    def _from_list(self, results: dict[str, Any]) -> set[str]:
        clock = _number(dig(results.get("getClockStatus"), "system", "clock_status", "seconds_from_1970"))
        if clock is not None:
            if self._clock is None or clock < self._clock:
                # First look, or a clock put back: what ended before now is old.
                self._seen = clock
            self._clock = clock
        found = set()
        latest = self._seen
        items = dig(results.get("searchDetectionList"), "playback", "search_detection_list")
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict) or not (keys := sounds_in(item)):
                continue
            end = _number(item.get("end_time")) or _number(item.get("start_time")) or 0
            if end > self._seen:
                found |= keys
                latest = max(latest, end)
        self._seen = latest
        return found

    def as_dict(self) -> dict[str, Any]:
        return {"enabled": self.enabled, "answers": dict(self.answers), "alarm_types": dict(self.alarm_types)}
