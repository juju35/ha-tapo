"""Camera state: the answers of one batched request, read through paths.

The camera answers a single `multipleRequest` with every setting it supports. Each answer is
kept as returned (`raw[method][index]`, `None` for a method the camera does not support), and
entities read their value through a path in it. A feature is supported when its path resolves.
"""

from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass, field
from typing import Any

from .const import TYPE_CHIME, TYPE_HUB

Path = tuple[str | int, ...]

ON_VALUES = frozenset({"on", "1", 1})

# Detection sensitivities: the camera stores a percentage, the app shows three levels.
SENSITIVITY_PERCENT = {"low": 20, "normal": 50, "high": 80}
SENSITIVITY_OPTIONS = ["off", "low", "normal", "high"]

# Mains-powered models with two lenses: the C840, and the C2xxD / C5xxD (C246D, C545D…).
_DUAL_LENS = re.compile(r"^(?:C840|C[25]\d\dD)\b", re.IGNORECASE)

_SIZE = re.compile(r"^\s*(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>[KMGT]?i?B)\s*$", re.IGNORECASE)
_UNIT_BYTES = {"B": 1, "KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12}


def dig(obj: Any, *path: str | int) -> Any:
    """Follow `path` through dicts (keys) and lists (indexes); None when a step is missing."""
    for key in path:
        if isinstance(obj, dict):
            obj = obj.get(key)
        elif isinstance(obj, list) and isinstance(key, int) and -len(obj) <= key < len(obj):
            obj = obj[key]
        else:
            return None
        if obj is None:
            return None
    return obj


def is_on(value: Any) -> bool | None:
    """'on'/'off' (and the 1/0 some firmwares use) to a bool; None when unknown."""
    if value is None:
        return None
    if isinstance(value, str):
        value = value.lower()
    return value in ON_VALUES


def on_off(value: bool) -> str:
    return "on" if value else "off"


def sensitivity_level(value: Any) -> str | None:
    """A percentage (or a label) to low / normal / high."""
    if value is None:
        return None
    if isinstance(value, str) and not value.strip().lstrip("-").isdigit():
        label = value.strip().lower()
        return {"medium": "normal", "middle": "normal"}.get(label, label if label in SENSITIVITY_PERCENT else None)
    percent = int(value)
    if percent <= 35:
        return "low"
    if percent <= 65:
        return "normal"
    return "high"


def size_in_bytes(value: Any) -> float | None:
    """'29.7GB', '512MB'… to bytes; None when not a size."""
    if not isinstance(value, str) or not (match := _SIZE.match(value)):
        return None
    unit = match["unit"].upper().replace("I", "")
    return float(match["value"]) * _UNIT_BYTES[unit]


def _decoded(value: Any) -> str | None:
    """A name a chime gives in base64."""
    try:
        return base64.b64decode(value, validate=True).decode() or None
    except (TypeError, ValueError, binascii.Error):
        return None


def device_info(answer: Any) -> dict[str, Any]:
    """The device information, under the names the cameras use: a chime has its own."""
    if (info := dig(answer, "device_info", "basic_info")) is not None:
        return info
    if not isinstance(answer, dict) or answer.get("type") != TYPE_CHIME:
        return answer if isinstance(answer, dict) else {}
    return {
        **answer,
        "device_type": TYPE_CHIME,
        "device_alias": _decoded(answer.get("nickname")),
        "device_model": answer.get("model"),
        "sw_version": answer.get("fw_ver"),
        "hw_version": answer.get("hw_ver"),
        "ssid": _decoded(answer.get("ssid")),
    }


def is_hub(info: dict[str, Any]) -> bool:
    return info.get("device_type") == TYPE_HUB


def is_camera(info: dict[str, Any]) -> bool:
    """A camera or a doorbell; hubs and chimes have no stream, no events and no camera account."""
    return info.get("device_type") not in (TYPE_CHIME, TYPE_HUB)


@dataclass(slots=True)
class TapoData:
    """Answers of the camera to the batched request."""

    raw: dict[str, list[Any]] = field(default_factory=dict)

    def get(self, method: str, *path: str | int, index: int = 0) -> Any:
        answers = self.raw.get(method)
        if not answers or index >= len(answers) or not answers[index]:
            return None
        return dig(answers[index], *path)

    def has(self, method: str, *path: str | int, index: int = 0) -> bool:
        return self.get(method, *path, index=index) is not None

    def set(self, method: str, path: Path, value: Any, index: int = 0) -> None:
        """Write `value` at `path`, after a successful change, until the next refresh confirms it."""
        answers = self.raw.get(method)
        if not answers or index >= len(answers) or not isinstance(answers[index], dict):
            return
        node = answers[index]
        for key in path[:-1]:
            nxt = node.get(key) if isinstance(node, dict) else None
            if not isinstance(nxt, dict):
                return
            node = nxt
        node[path[-1]] = value

    # Device

    @property
    def basic_info(self) -> dict[str, Any]:
        return device_info(self.get("getDeviceInfo") or self.get("get_device_info") or {})

    @property
    def dual_lens(self) -> bool:
        """A wide-angle and a telephoto lens, each with its own streams."""
        return bool(_DUAL_LENS.match(str(self.basic_info.get("device_model") or "")))

    @property
    def speaker(self) -> bool:
        return self.has("getAudioConfig", "audio_config", "speaker")

    @property
    def mac(self) -> str | None:
        mac = self.basic_info.get("mac")
        return mac.replace("-", ":").lower() if isinstance(mac, str) else None

    # Pan / tilt

    @property
    def ptz(self) -> bool:
        """Pan/tilt camera: only those answer the preset, patrol and tracking requests."""
        return any(self.get(m) is not None for m in ("getPresetConfig", "getPatrolAction", "getTargetTrackConfig"))

    @property
    def presets(self) -> dict[str, str]:
        """Preset id → name."""
        preset = self.get("getPresetConfig", "preset", "preset") or {}
        ids, names = preset.get("id") or [], preset.get("name") or []
        return {str(pid): str(name) for pid, name in zip(ids, names, strict=False)}

    # Storage

    @property
    def disks(self) -> list[dict[str, Any]]:
        disks = []
        for item in self.get("getSdCardStatus", "harddisk_manage", "hd_info") or []:
            if isinstance(item, dict):
                info = next((v for v in item.values() if isinstance(v, dict)), None)
                if info:
                    disks.append(info)
        return disks

    # Hub

    @property
    def child_cameras(self) -> list[str]:
        """The ids of the cameras behind a hub; its other devices (sensors, buttons) are left out."""
        children = []
        for child in self.get("getChildDeviceList", "child_device_list") or []:
            child_id = child.get("device_id") if isinstance(child, dict) else None
            if isinstance(child_id, str) and child_id.isalnum() and not str(child.get("category")).startswith("subg."):
                children.append(child_id)
        return children

    @property
    def siren_types(self) -> list[str]:
        # Asked twice, for the cameras and for the hubs.
        lists = (self.get("getSirenTypeList", "siren_type_list", index=index) for index in (0, 1))
        return next((list(types) for types in lists if types), [])

    # Chime

    @property
    def chimes(self) -> dict[str, int]:
        """Doorbell paired with the chime (its MAC address) → index of its settings."""
        return {str(mac): index for index, mac in enumerate(self.get("get_pair_list", "mac_list") or [])}

    @property
    def chime_sounds(self) -> list[str]:
        return [str(sound) for sound in self.get("get_support_alarm_type_list", "alarm_type_list") or []]

    # Doorbell

    @property
    def quick_responses(self) -> dict[str, str]:
        """Name of a recorded answer → its id."""
        audio = self.get("getQuickRespList", "quick_response", "quick_resp_audio") or []
        found = (value for item in audio if isinstance(item, dict) for value in item.values())
        return {str(a["name"]): str(a["id"]) for a in found if isinstance(a, dict) and {"id", "name"} <= a.keys()}

    # Network

    @property
    def connection(self) -> dict[str, Any]:
        return self.get("getConnectionType") or {}

    # Alarm events that can trigger the camera's alarm

    @property
    def alarm_event_types(self) -> dict[str, bool]:
        types = self.get("getAlertEventType", "msg_alarm", "msg_alarm_type") or []
        return {
            item["name"]: bool(is_on(item.get("enabled")))
            for item in types
            if isinstance(item, dict) and isinstance(item.get("name"), str)
        }

    @property
    def smart_track(self) -> dict[str, bool]:
        info = self.get("getSmartTrackConfig", "smart_track", "smart_track_info") or {}
        return {key: bool(is_on(value)) for key, value in info.items() if is_on(value) is not None}

    def set_alarm_event_type(self, name: str, enabled: bool) -> None:
        for item in self.get("getAlertEventType", "msg_alarm", "msg_alarm_type") or []:
            if isinstance(item, dict) and item.get("name") == name:
                item["enabled"] = on_off(enabled)
