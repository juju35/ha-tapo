"""The text written on the image: date, day of the week, logo and a text of your own."""

from __future__ import annotations

from typing import Any

from pytapo import Tapo

from .model import TapoData, dig, is_on, on_off

OSD = "getOsd"
# The camera takes 16 characters, its library one less.
MAX_TEXT = 15
# Setting → its name in the library's setter.
_PARTS = {"date": "date", "week": "week", "logo": "logo", "label_info_1": "label"}


def _parts(answer: Any) -> dict[str, dict[str, Any]]:
    """The settings of each part; the text is in a list of its own (`[{"label_info_1": {…}}]`)."""
    osd = dig(answer, "OSD") or {}
    parts = {name: value for name, value in osd.items() if name in _PARTS and isinstance(value, dict)}
    for item in osd.get("label_info") or []:
        if isinstance(item, dict) and isinstance(item.get("label_info_1"), dict):
            parts["label_info_1"] = item["label_info_1"]
    return parts


def osd_shown(data: TapoData, part: str) -> bool | None:
    return is_on(_parts(data.get(OSD)).get(part, {}).get("enabled"))


def osd_text(data: TapoData) -> str | None:
    """The text on the image, empty when it is not shown; None when the camera has none."""
    label = _parts(data.get(OSD)).get("label_info_1")
    if label is None:
        return None
    return str(label.get("text") or "") if is_on(label.get("enabled")) else ""


def apply_osd(data: TapoData, part: str, shown: bool, text: str | None = None) -> None:
    if (settings := _parts(data.get(OSD)).get(part)) is not None:
        settings["enabled"] = on_off(shown)
        if text:
            settings["text"] = text


def set_osd(tapo: Tapo, part: str, shown: bool, text: str | None = None) -> Any:
    """Change one part; the camera wants them all with their places, so the others are read first."""
    parts = _parts(tapo.getOsd())
    parts.setdefault(part, {})["enabled"] = on_off(shown)
    label = parts.get("label_info_1", {})
    if text is not None:
        label["text"] = text
    options: dict[str, Any] = {}
    for name, argument in _PARTS.items():
        settings = parts.get(name, {})
        options[f"{argument}Enabled"] = bool(is_on(settings.get("enabled")))
        for axis in ("x", "y"):
            if (place := settings.get(f"{axis}_coor")) is not None:
                options[f"{argument}{axis.upper()}"] = int(place)
    return tapo.setOsd(str(label.get("text") or ""), **options)
