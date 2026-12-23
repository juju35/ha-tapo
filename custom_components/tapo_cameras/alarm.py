"""The camera's automatic alarm: rung by the detections chosen with the alarm trigger switches."""

from __future__ import annotations

from typing import Any

from pytapo import Tapo

ALARM = ("getLastAlarmInfo", "msg_alarm", "chn1_msg_alarm_info")
SOUND, LIGHT, BOTH = "sound", "light", "sound_and_light"
ALARM_MODES = [SOUND, LIGHT, BOTH]
ALARM_VOLUMES = ["low", "normal", "high"]


def alarm_mode(value: Any) -> str | None:
    """The camera's list (`["sound", "light"]`) to one of ALARM_MODES."""
    if not isinstance(value, list):
        return None
    sound, light = bool({"sound", "siren"} & set(value)), "light" in value
    if sound and light:
        return BOTH
    return SOUND if sound else LIGHT if light else None


def raw_mode(mode: str) -> list[str]:
    return [SOUND, LIGHT] if mode == BOTH else [mode]


def set_alarm(tapo: Tapo, **changes: Any) -> Any:
    """Change some of the alarm's settings; the camera wants them all, so the others are read first."""
    info = {**tapo.getAlarm(), **changes}
    mode = alarm_mode(info.get("alarm_mode")) or SOUND
    return tapo.setAlarm(
        info.get("enabled") in (True, "on"),
        soundEnabled=mode != LIGHT,
        lightEnabled=mode != SOUND,
        alarmVolume=info.get("alarm_volume"),
        alarmDuration=info.get("alarm_duration"),
        alarmType=info.get("alarm_type"),
    )
