"""Recordings of the SD card: browsed by day, copied when played or as they come."""

from __future__ import annotations

import asyncio
import struct
import time
from datetime import datetime, timedelta
from http import HTTPStatus
from pathlib import Path
from typing import ClassVar
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from homeassistant.components.http.auth import async_sign_path
from homeassistant.components.media_player import BrowseError
from homeassistant.components.media_source import Unresolvable, async_browse_media, async_resolve_media
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tapo_cameras import recordings as module
from custom_components.tapo_cameras.const import (
    CONF_RECORDINGS_ADMIN,
    CONF_RECORDINGS_FOLDER,
    CONF_SYNC_RECORDINGS,
    DOMAIN,
)
from custom_components.tapo_cameras.recordings import Recording, folder_allowed, parse_name

from .conftest import FakeCamera

ZONE = ZoneInfo("Europe/Paris")
NOON = int(datetime(2026, 12, 22, 12, 0, tzinfo=ZONE).timestamp())
ROOT = f"media-source://{DOMAIN}"


class FakeDownloader:
    """Writes the file the library would, or none when the camera gives up."""

    asked: ClassVar[list[tuple[int, int]]] = []
    fails = False

    def __init__(self, tapo, start, end, correction, outputDirectory, fileName) -> None:
        self.start, self.end, self.path = start, end, Path(outputDirectory) / fileName

    async def download(self):
        FakeDownloader.asked.append((self.start, self.end))
        yield {"currentAction": "Downloading"}
        await asyncio.sleep(0)
        if FakeDownloader.fails:
            yield {"currentAction": "Giving up"}
            return
        self.path.write_bytes(b"mp4" * 10)
        yield {"currentAction": "Converting"}


@pytest.fixture(autouse=True)
async def recordings(hass: HomeAssistant, camera: FakeCamera, tmp_path: Path, freezer):
    """A camera with two recordings on 22 December, one still being filmed today; its clock is 10 s late."""
    await hass.config.async_set_time_zone("Europe/Paris")
    freezer.move_to("2026-12-23 11:00:00+00:00")
    hass.config.media_dirs = {"local": str(tmp_path / "media")}
    now = int(datetime.now().timestamp())
    videos = {
        "20261222": [(NOON, NOON + 60), (NOON + 300, NOON + 330)],
        "20261223": [(now - 40, now - 20)],
    }
    camera.tapo.getRecordingsList.return_value = [
        {f"search_results_{i}": {"date": day}} for i, day in enumerate(videos, 1)
    ]
    camera.tapo.getRecordings.side_effect = lambda day: [
        {f"search_video_results_{i}": {"startTime": start, "endTime": end, "vedio_type": 2}}
        for i, (start, end) in enumerate(videos.get(day, []), 1)
    ]
    camera.tapo.getTimeCorrection.return_value = 10
    camera.tapo.getAudioConfig.return_value = {"audio_config": {"microphone": {"sampling_rate": "16"}}}
    FakeDownloader.asked, FakeDownloader.fails = [], False
    with (
        patch.object(module, "Downloader", FakeDownloader),
        patch.object(module, "gettempdir", lambda: str(tmp_path / "tmp")),
    ):
        yield tmp_path


async def test_browse(hass: HomeAssistant, loaded: MockConfigEntry) -> None:
    root = await async_browse_media(hass, ROOT)
    assert [c.title for c in root.children] == ["Living room"]
    days = await async_browse_media(hass, f"{ROOT}/{loaded.entry_id}")
    assert [c.title for c in days.children] == ["2026-12-23", "2026-12-22"]
    day = await async_browse_media(hass, f"{ROOT}/{loaded.entry_id}/2026-12-22")
    # The latest first, on Home Assistant's clock.
    assert [c.title for c in day.children] == ["12:05:10 - 12:05:40", "12:00:10 - 12:01:10"]
    assert all(c.can_play and not c.can_expand for c in day.children)
    # The recording in progress is left out.
    today = await async_browse_media(hass, f"{ROOT}/{loaded.entry_id}/2026-12-23")
    assert today.children == []


async def test_lists_kept(hass: HomeAssistant, loaded: MockConfigEntry, camera: FakeCamera) -> None:
    """The days that are over are asked once, today's and yesterday's again after 30 s; a listed one plays at once."""
    recordings = loaded.runtime_data.recordings
    tapo = camera.tapo
    clock = 1000.0

    async def ask() -> tuple[int, int]:
        tapo.getRecordingsList.reset_mock()
        tapo.getRecordings.reset_mock()
        await recordings.async_days()
        for day in ("2026-12-21", "2026-12-22", "2026-12-23"):
            await recordings.async_of_day(day)
        return tapo.getRecordingsList.call_count, tapo.getRecordings.call_count

    with patch.object(module, "monotonic", lambda: clock):
        assert await ask() == (1, 3)
        assert await ask() == (0, 0)
        clock += 31
        assert await ask() == (0, 2)
        clock += 300
        assert await ask() == (1, 2)
        clock += 3600
        assert await ask() == (1, 3)
        clock += 31
        tapo.getRecordings.reset_mock()
        await recordings.async_file(Recording(NOON, NOON + 60))
        assert tapo.getRecordings.call_count == 0
        # Without today in the list, its first recording is not waited for.
        tapo.getRecordingsList.return_value = [{"search_results_1": {"date": "20261222"}}]
        clock += 300
        assert (await ask())[0] == 1
        clock += 31
        assert (await ask())[0] == 1


async def test_no_sd_card(hass: HomeAssistant, camera: FakeCamera, entry: MockConfigEntry) -> None:
    camera.state["getSdCardStatus"] = [False]
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert (await async_browse_media(hass, ROOT)).children == []


async def test_empty_sd_card_slot(hass: HomeAssistant, camera: FakeCamera, entry: MockConfigEntry) -> None:
    """A slot without a card is reported as an offline disk: no recordings, until a card is in."""
    disk = {"hd_info_1": {"status": "offline", "free_space": "0B"}}
    camera.state["getSdCardStatus"] = [{"harddisk_manage": {"hd_info": [disk]}}]
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert (await async_browse_media(hass, ROOT)).children == []
    entry.runtime_data.data.disks[0]["status"] = "normal"
    assert [c.title for c in (await async_browse_media(hass, ROOT)).children] == ["Living room"]


async def test_browse_errors(hass: HomeAssistant, loaded: MockConfigEntry, camera: FakeCamera) -> None:
    with pytest.raises(BrowseError):
        await async_browse_media(hass, f"{ROOT}/unknown")
    camera.tapo.getRecordingsList.side_effect = Exception("Video playback is not supported by this camera")
    with pytest.raises(BrowseError, match="Living room"):
        await async_browse_media(hass, f"{ROOT}/{loaded.entry_id}")


async def test_play(hass: HomeAssistant, loaded: MockConfigEntry, hass_client) -> None:
    media = await async_resolve_media(hass, f"{ROOT}/{loaded.entry_id}/2026-12-22/{NOON}-{NOON + 60}", None)
    assert media.mime_type == "video/mp4"
    client = await hass_client()
    # Two players at once: one copy; then the cache.
    first, second = await asyncio.gather(client.get(media.url), client.get(media.url))
    assert (first.status, second.status) == (HTTPStatus.OK, HTTPStatus.OK)
    assert first.content_type == "video/mp4"
    assert await first.read() == b"mp4" * 10
    part = await client.get(media.url, headers={"Range": "bytes=0-2"})
    assert part.status == HTTPStatus.PARTIAL_CONTENT
    assert FakeDownloader.asked == [(NOON, NOON + 60)]


async def test_play_errors(hass: HomeAssistant, loaded: MockConfigEntry, hass_client, hass_client_no_auth) -> None:
    for identifier in (f"{loaded.entry_id}/2026-12-22/nope", f"unknown/2026-12-22/{NOON}-{NOON + 60}", ""):
        with pytest.raises(Unresolvable):
            await async_resolve_media(hass, f"{ROOT}/{identifier}", None)
    url = f"/api/{DOMAIN}/recordings/{loaded.entry_id}/"
    client = await hass_client()
    assert (await client.get(f"{url}5-1.mp4")).status == HTTPStatus.NOT_FOUND
    FakeDownloader.fails = True
    assert (await client.get(f"{url}{NOON}-{NOON + 60}.mp4")).status == HTTPStatus.BAD_GATEWAY
    assert (await (await hass_client_no_auth()).get(f"{url}{NOON}-{NOON + 60}.mp4")).status == HTTPStatus.UNAUTHORIZED


async def test_administrators_only(
    hass: HomeAssistant, entry: MockConfigEntry, hass_ws_client, hass_client, hass_client_no_auth, hass_admin_user
) -> None:
    """The other users see no recording of the camera and play none; Home Assistant itself still does."""
    camera = f"{ROOT}/{entry.entry_id}"
    clip = f"{camera}/2026-12-22/{NOON}-{NOON + 60}"
    hass.config_entries.async_update_entry(entry, options={**entry.options, CONF_RECORDINGS_ADMIN: True})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    ws, client = await hass_ws_client(hass), await hass_client()

    async def ask(kind: str, media: str) -> dict:
        await ws.send_json_auto_id({"type": f"media_source/{kind}_media", "media_content_id": media})
        return await ws.receive_json()

    assert len((await ask("browse", ROOT))["result"]["children"]) == 1
    url = (await ask("resolve", clip))["result"]["url"]
    assert (await client.get(url)).status == HTTPStatus.OK

    hass_admin_user.groups = []
    assert (await ask("browse", ROOT))["result"]["children"] == []
    assert not (await ask("browse", camera))["success"]
    assert not (await ask("resolve", clip))["success"]
    assert (await client.get(url)).status == HTTPStatus.FORBIDDEN
    # An automation, and the speaker or the TV it plays on.
    media = await async_resolve_media(hass, clip, None)
    signed = async_sign_path(hass, media.url, timedelta(minutes=5), use_content_user=True)
    anonymous = await hass_client_no_auth()
    assert (await anonymous.get(signed)).status == HTTPStatus.OK


async def test_only_listed_recordings(hass: HomeAssistant, loaded: MockConfigEntry, hass_client) -> None:
    """A range that is no recording of the camera is not asked to it."""
    client = await hass_client()
    for name in (f"{NOON - 80000}-{NOON + 100}", f"{NOON}-{NOON + 61}", "1-2", "9999999998-9999999999"):
        response = await client.get(f"/api/{DOMAIN}/recordings/{loaded.entry_id}/{name}.mp4")
        assert response.status == HTTPStatus.NOT_FOUND, name
    assert FakeDownloader.asked == []


async def test_private_temporary_folder(hass: HomeAssistant, loaded: MockConfigEntry, tmp_path: Path) -> None:
    temp = tmp_path / "tmp" / DOMAIN
    temp.mkdir(parents=True, mode=0o755)
    await loaded.runtime_data.recordings.async_file(Recording(NOON, NOON + 60))
    assert temp.stat().st_mode & 0o777 == 0o700
    # Someone else's folder, or a link to one, is not used.
    with patch.object(module.os, "getuid", return_value=-1), pytest.raises(PermissionError):
        await loaded.runtime_data.recordings.async_file(Recording(NOON, NOON + 60))
    temp.rename(tmp_path / "elsewhere")
    temp.symlink_to(tmp_path / "elsewhere")
    with pytest.raises(PermissionError):
        await loaded.runtime_data.recordings.async_file(Recording(NOON, NOON + 60))


async def test_sync(hass: HomeAssistant, camera: FakeCamera, entry: MockConfigEntry, recordings: Path) -> None:
    folder = recordings / "media" / DOMAIN / "living_room"
    old = folder / "2026-12-01"
    old.mkdir(parents=True)
    (old / "10-00-00_10-01-00.mp4").touch()
    kept = folder / "2026-12-02"
    kept.mkdir()
    (kept / "mine.mp4").touch()
    hass.config_entries.async_update_entry(entry, options={**entry.options, CONF_SYNC_RECORDINGS: True})
    assert await hass.config_entries.async_setup(entry.entry_id)
    for _ in range(100):
        await hass.async_add_executor_job(time.sleep, 0.01)  # the clock is frozen for asyncio.sleep
        day = [path.suffix for path in (folder / "2026-12-22").glob("*")]
        if day == [".mp4", ".mp4"]:  # the directory of the copy in progress is gone too
            break
    assert sorted(p.name for p in (folder / "2026-12-22").iterdir()) == [
        "12-00-10_12-01-10.mp4",
        "12-05-10_12-05-40.mp4",
    ]
    # Past the days kept: this integration's files only.
    assert not old.exists()
    assert (kept / "mine.mp4").exists()
    # Played from the copy, not from the camera.
    asked = len(FakeDownloader.asked)
    path = await entry.runtime_data.recordings.async_file(Recording(NOON, NOON + 60))
    assert path == folder / "2026-12-22" / "12-00-10_12-01-10.mp4"
    assert len(FakeDownloader.asked) == asked
    assert await hass.config_entries.async_unload(entry.entry_id)


def test_cache_limit(tmp_path: Path) -> None:
    import os  # noqa: PLC0415

    for age, name in enumerate(("new", "mid", "old")):
        path = tmp_path / f"{name}.mp4"
        path.write_bytes(b"x" * 10)
        os.utime(path, (1000 - age, 1000 - age))
    module._trim(tmp_path, 20, tmp_path / "old.mp4")
    assert sorted(p.stem for p in tmp_path.iterdir()) == ["new", "old"]


def test_names() -> None:
    assert parse_name("10-20.mp4") == Recording(10, 20)
    for name in ("20-10.mp4", "../10-20.mp4", "10-20.mp3", f"0-{int(timedelta(days=2).total_seconds())}.mp4"):
        assert parse_name(name) is None


async def test_options_folder(hass: HomeAssistant, loaded: MockConfigEntry, recordings: Path) -> None:
    assert await async_setup_component(hass, "homeassistant", {})
    assert folder_allowed(hass, str(recordings / "media" / "cameras"))
    assert not folder_allowed(hass, str(recordings / "media" / ".." / "etc"))
    flow = await hass.config_entries.options.async_init(loaded.entry_id)
    values = {
        key.schema: key.default() for key in flow["data_schema"].schema if callable(getattr(key, "default", None))
    }
    result = await hass.config_entries.options.async_configure(
        flow["flow_id"], {**values, CONF_RECORDINGS_FOLDER: "/etc/tapo"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_RECORDINGS_FOLDER: "folder_not_allowed"}
    result = await hass.config_entries.options.async_configure(
        flow["flow_id"], {**values, CONF_RECORDINGS_FOLDER: str(recordings / "media" / "cameras")}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()


def _box(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I4s", len(data) + 8, kind) + data


def _mp4(tag: bytes) -> bytes:
    """An MP4's boxes down to the video's tag, with the same letters in the video itself."""
    data = _box(b"stsd", bytes(8) + _box(tag, bytes(78)))
    for kind in (b"stbl", b"minf", b"mdia", b"trak", b"moov"):
        data = _box(kind, data)
    return _box(b"ftyp", b"isom") + _box(b"mdat", b"..hev1..") + data


def test_hevc_tag(tmp_path: Path) -> None:
    """H.265 is named the way Safari plays it; anything else is left as it is."""
    path = tmp_path / "video.mp4"
    for before, after in ((b"hev1", b"hvc1"), (b"hvc1", b"hvc1"), (b"avc1", b"avc1")):
        path.write_bytes(_mp4(before))
        module._tag_hevc(path)
        assert path.read_bytes() == _mp4(after)
    path.write_bytes(b"not a video")
    module._tag_hevc(path)
    assert path.read_bytes() == b"not a video"


async def test_hevc_recording(hass: HomeAssistant, loaded: MockConfigEntry, hass_client) -> None:
    """Copied from the camera, or already here from an earlier version."""
    media = await async_resolve_media(hass, f"{ROOT}/{loaded.entry_id}/2026-12-22/{NOON}-{NOON + 60}", None)
    client = await hass_client()

    async def download(self):
        self.path.write_bytes(_mp4(b"hev1"))
        yield {"currentAction": "Converting"}

    with patch.object(FakeDownloader, "download", download):
        assert await (await client.get(media.url)).read() == _mp4(b"hvc1")
    recordings = loaded.runtime_data.devices[0].recordings
    cached = recordings._cache / f"{NOON}-{NOON + 60}.mp4"
    cached.write_bytes(_mp4(b"hev1"))
    assert await (await client.get(media.url)).read() == _mp4(b"hvc1")
