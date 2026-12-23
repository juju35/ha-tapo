"""Media source: the recordings of each camera's SD card, by day.

Identifiers: `<entry id>`, `<entry id>/2026-12-23`, `<entry id>/2026-12-23/<start>-<end>`.
"""

from __future__ import annotations

from homeassistant.components.media_player import BrowseError, MediaClass, MediaType
from homeassistant.components.media_source import (
    BrowseMediaSource,
    MediaSource,
    MediaSourceItem,
    PlayMedia,
    Unresolvable,
)
from homeassistant.core import HomeAssistant

from .api import TapoError
from .const import DOMAIN
from .recordings import URL, Recordings, get_recordings, parse_name

MIME_TYPE = "video/mp4"


async def async_get_media_source(hass: HomeAssistant) -> TapoMediaSource:
    return TapoMediaSource(hass)


class TapoMediaSource(MediaSource):
    name = "Tapo Cameras"

    def __init__(self, hass: HomeAssistant) -> None:
        super().__init__(DOMAIN)
        self._hass = hass

    async def async_resolve_media(self, item: MediaSourceItem) -> PlayMedia:
        entry_id, _, rest = (item.identifier or "").partition("/")
        name = f"{rest.rpartition('/')[2]}.mp4"
        if get_recordings(self._hass, entry_id) is None or parse_name(name) is None:
            raise Unresolvable(translation_domain=DOMAIN, translation_key="recording_not_found")
        return PlayMedia(URL.format(entry_id=entry_id, name=name), MIME_TYPE)

    async def async_browse_media(self, item: MediaSourceItem) -> BrowseMediaSource:
        if not item.identifier:
            return self._cameras()
        entry_id, _, day = item.identifier.partition("/")
        entry = self._hass.config_entries.async_get_entry(entry_id)
        recordings = get_recordings(self._hass, entry_id)
        if entry is None or recordings is None or "/" in day:
            raise BrowseError(translation_domain=DOMAIN, translation_key="recording_not_found")
        try:
            if day:
                return await self._day(entry_id, day, recordings)
            days = await recordings.async_days()
        except TapoError as err:
            raise BrowseError(
                translation_domain=DOMAIN,
                translation_key="recordings_failed",
                translation_placeholders={"name": entry.title, "error": str(err)},
            ) from err
        node = _folder(entry_id, entry.title)
        node.children = [_folder(f"{entry_id}/{day}", day) for day in days]
        return node

    def _cameras(self) -> BrowseMediaSource:
        node = _folder(None, self.name)
        node.children = [
            _folder(entry.entry_id, entry.title)
            for entry in self._hass.config_entries.async_loaded_entries(DOMAIN)
            if (recordings := get_recordings(self._hass, entry.entry_id)) is not None and recordings.available
        ]
        return node

    async def _day(self, entry_id: str, day: str, recordings: Recordings) -> BrowseMediaSource:
        node = _folder(f"{entry_id}/{day}", day)
        node.children_media_class = MediaClass.VIDEO
        node.children = [
            BrowseMediaSource(
                domain=DOMAIN,
                identifier=f"{entry_id}/{day}/{recording.name}",
                media_class=MediaClass.VIDEO,
                media_content_type=MediaType.VIDEO,
                title=f"{recordings.local(recording.start):%H:%M:%S} - {recordings.local(recording.end):%H:%M:%S}",
                can_play=True,
                can_expand=False,
            )
            for recording in reversed(await recordings.async_of_day(day))
            if recordings.finished(recording)
        ]
        return node


def _folder(identifier: str | None, title: str) -> BrowseMediaSource:
    return BrowseMediaSource(
        domain=DOMAIN,
        identifier=identifier,
        media_class=MediaClass.DIRECTORY,
        media_content_type=MediaType.VIDEO,
        title=title,
        can_play=False,
        can_expand=True,
        children_media_class=MediaClass.DIRECTORY,
    )
