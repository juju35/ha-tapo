"""Media source: the recordings of each camera's SD card, by day.

Identifiers: `<camera>`, `<camera>/2026-12-23`, `<camera>/2026-12-23/<start>-<end>`, where `<camera>` is its config
entry id, followed by `.` and its own id when it is behind a hub. A player of HLS adds `.m3u8` to a recording: it gets
a playlist that is played while the recording is copied, or its file when it was copied already.
"""

from __future__ import annotations

import logging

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
from .recordings import (
    PLAYLIST_MIME_TYPE,
    PLAYLIST_SUFFIX,
    URL,
    Recordings,
    all_recordings,
    current_user,
    get_recordings,
    parse_name,
)

_LOGGER = logging.getLogger(__name__)

MIME_TYPE = "video/mp4"


async def async_get_media_source(hass: HomeAssistant) -> TapoMediaSource:
    return TapoMediaSource(hass)


class TapoMediaSource(MediaSource):
    name = "Tapo Cameras"

    def __init__(self, hass: HomeAssistant) -> None:
        super().__init__(DOMAIN)
        self._hass = hass

    async def async_resolve_media(self, item: MediaSourceItem) -> PlayMedia:
        key, _, rest = (item.identifier or "").partition("/")
        stem = rest.rpartition("/")[2]
        name = f"{stem.removesuffix(PLAYLIST_SUFFIX)}.mp4"
        recordings, recording = self._recordings(key), parse_name(name)
        if recordings is None or recording is None:
            raise Unresolvable(translation_domain=DOMAIN, translation_key="recording_not_found")
        if stem.endswith(PLAYLIST_SUFFIX) and await recordings.async_here(recording) is None:
            return PlayMedia(URL.format(key=key, name=stem), PLAYLIST_MIME_TYPE)
        return PlayMedia(URL.format(key=key, name=name), MIME_TYPE)

    async def async_browse_media(self, item: MediaSourceItem) -> BrowseMediaSource:
        if not item.identifier:
            return self._cameras()
        key, _, day = item.identifier.partition("/")
        recordings = self._recordings(key)
        if recordings is None or "/" in day:
            raise BrowseError(translation_domain=DOMAIN, translation_key="recording_not_found")
        try:
            if day:
                return await self._day(key, day, recordings)
            days = await recordings.async_days()
        except TapoError as err:
            _LOGGER.warning("Recordings of %s%s not listed: %s", recordings.title, f", {day}" if day else "", err)
            raise BrowseError(
                translation_domain=DOMAIN,
                translation_key="recordings_failed",
                translation_placeholders={"name": recordings.title, "error": str(err)},
            ) from err
        node = _folder(key, recordings.title)
        node.children = [_folder(f"{key}/{day}", day) for day in days]
        return node

    def _recordings(self, key: str) -> Recordings | None:
        """Those of a camera, None too when they are not for the user who asks."""
        recordings = get_recordings(self._hass, key)
        return recordings if recordings is not None and recordings.allowed(current_user()) else None

    def _cameras(self) -> BrowseMediaSource:
        user = current_user()
        node = _folder(None, self.name)
        node.children = [
            _folder(recordings.key, recordings.title)
            for recordings in all_recordings(self._hass)
            if recordings.available and recordings.allowed(user)
        ]
        return node

    async def _day(self, key: str, day: str, recordings: Recordings) -> BrowseMediaSource:
        node = _folder(f"{key}/{day}", day)
        node.children_media_class = MediaClass.VIDEO
        node.children = [
            BrowseMediaSource(
                domain=DOMAIN,
                identifier=f"{key}/{day}/{recording.name}",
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
