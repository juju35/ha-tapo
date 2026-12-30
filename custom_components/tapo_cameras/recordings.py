"""Recordings of the SD card: listed by day, copied to Home Assistant when they are played, or all along.

The camera sends one recording at a time over its media port (8800), about ten times faster than it was
filmed. A copy asked for by a player goes to the cache, the oldest ones making room for the new ones; with
the "keep a copy" option every recording of the last days goes to a folder, in a directory per day.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import secrets
import shutil
import stat
import struct
from calendar import monthrange
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import gettempdir
from time import monotonic
from typing import TYPE_CHECKING, Any, BinaryIO

from aiohttp import web
from homeassistant.auth.models import User
from homeassistant.components import websocket_api
from homeassistant.components.ffmpeg import get_ffmpeg_manager
from homeassistant.components.http import KEY_HASS_USER, HomeAssistantView, current_request
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from homeassistant.util import slugify
from pytapo import Tapo
from pytapo.media_stream._utils import StreamType
from pytapo.media_stream.downloader import Downloader
from pytapo.media_stream.session import HttpMediaSession

from .api import TapoError
from .const import (
    CONF_RECORDINGS_ADMIN,
    CONF_RECORDINGS_DAYS,
    CONF_RECORDINGS_FOLDER,
    CONF_SYNC_RECORDINGS,
    DEFAULT_RECORDINGS_DAYS,
    DOMAIN,
    RECORDING_MAX_LENGTH,
    RECORDING_SETTLE,
    RECORDINGS_CACHE_LIMIT,
    RECORDINGS_DAYS_CACHE,
    RECORDINGS_HUB_BUDGET,
    RECORDINGS_HUB_YEARS,
    RECORDINGS_LIST_CACHE,
    RECORDINGS_LIVE_KEPT,
    RECORDINGS_PAST_CACHE,
    RECORDINGS_SYNC_INTERVAL,
    RECORDINGS_SYNC_TRIES,
)
from .live import SEGMENT, Live
from .model import is_camera

if TYPE_CHECKING:
    from .coordinator import TapoCoordinator

_LOGGER = logging.getLogger(__name__)

URL = f"/api/{DOMAIN}/recordings/{{key}}/{{name}}"
LIVE_URL = f"/api/{DOMAIN}/live/{{token}}/{{name}}"
PLAYLIST_SUFFIX = ".m3u8"
PLAYLIST_MIME_TYPE = "application/vnd.apple.mpegurl"
_FILE = re.compile(r"^(\d{1,10})-(\d{1,10})\.mp4$")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_COPY = re.compile(r"^\d{2}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}\.mp4$")

_MP4_PARENTS = (b"moov", b"trak", b"mdia", b"minf", b"stbl", b"stsd")


class UnknownRecordingError(TapoError):
    """The camera has no such recording."""


@dataclass(frozen=True, slots=True)
class Recording:
    """A recording, in the camera's own time (epoch seconds)."""

    start: int
    end: int

    @property
    def name(self) -> str:
        return f"{self.start}-{self.end}"


def parse_name(name: str) -> Recording | None:
    """`<start>-<end>.mp4` to a recording; None when it cannot be one."""
    if not (match := _FILE.match(name)):
        return None
    start, end = int(match[1]), int(match[2])
    return Recording(start, end) if 0 < end - start <= RECORDING_MAX_LENGTH else None


def default_folder(hass: HomeAssistant) -> Path:
    """Where the copies go when no folder is set: the first media folder, shown by the media browser."""
    media = hass.config.media_dirs
    return Path(media.get("local") or next(iter(media.values()), hass.config.path("media"))) / DOMAIN


def folder_allowed(hass: HomeAssistant, folder: str) -> bool:
    """A folder Home Assistant may write to: a media folder, or one of `allowlist_external_dirs`."""
    path = Path(folder)
    if not path.is_absolute() or ".." in path.parts:
        return False
    return hass.config.is_allowed_path(folder) or any(
        path.is_relative_to(media) for media in hass.config.media_dirs.values()
    )


class HubCamera:
    """A camera behind a hub, asked for its recordings the way recent hub firmwares want it.

    They send nothing for the library's own request (`type=sdvod`): theirs names the camera by its MAC address.
    """

    def __init__(self, tapo: Tapo, mac: str) -> None:
        self._tapo = tapo
        self._mac = mac
        self.downloader: Downloader | None = None

    def __getattr__(self, name: str) -> Any:
        return getattr(self._tapo, name)

    def getMediaSession(self, stream_type: StreamType, start_time: str = "") -> HttpMediaSession:  # noqa: N802
        if getattr(self.downloader, "method", "download") != "download":
            # The hub refused it: the library falls back to its older request.
            return self._tapo.getMediaSession(stream_type, start_time)
        return HttpMediaSession(
            self._tapo.host,
            self._tapo.cloudPassword,
            self._tapo.superSecretKey,
            self._tapo.getEncryptionMethod(),
            port=self._tapo.streamPort,
            query_params={
                "camera_mac": self._mac,
                "type": "download",
                "playerId": self._tapo.playerID,
                "media_type": 0,
            },
        )


class Recordings:
    """The recordings of one camera."""

    def __init__(self, hass: HomeAssistant, coordinator: TapoCoordinator) -> None:
        entry = coordinator.config_entry
        self._hass = hass
        self._entry = entry
        self._coordinator = coordinator
        self._client = coordinator.client
        # How the media source names the camera: its entry, and its id behind a hub.
        self.key = entry.entry_id + (f".{coordinator.child_id}" if coordinator.child_id else "")
        self.title = entry.title
        if coordinator.child_id:
            self.title = str(coordinator.data.basic_info.get("device_alias") or coordinator.child_id)
        # Not in the configuration folder: played recordings have no place in the backups.
        self._temp = Path(gettempdir()) / DOMAIN
        self._cache = self._temp / slugify(coordinator.device_key)
        self._admin_only = bool(entry.options.get(CONF_RECORDINGS_ADMIN))
        self.synced = bool(entry.options.get(CONF_SYNC_RECORDINGS))
        self._days = int(entry.options.get(CONF_RECORDINGS_DAYS, DEFAULT_RECORDINGS_DAYS))
        folder = entry.options.get(CONF_RECORDINGS_FOLDER)
        self._folder = (Path(folder) if folder else default_folder(hass)) / self._directory()
        # One recording at a time: the camera has a single slot for them.
        hub = coordinator.hub.recordings if coordinator.hub else None
        self._lock: asyncio.Lock = hub._lock if hub else asyncio.Lock()
        self._tasks: dict[Recording, asyncio.Task[Path]] = {}
        # Those played while they are copied, the latest last.
        self._live: dict[Recording, Live] = {}
        # The camera's answers, with the time until which each one is served again.
        self._lists: dict[str, tuple[float, Any]] = {}
        # What the camera listed, by day: these can be copied without asking it again.
        self._listed: dict[str, frozenset[Recording]] = {}
        self._audio_rate: int | None = None
        # Seconds the camera's clock is behind Home Assistant's.
        self._offset = 0
        self._failures: dict[Recording, int] = {}
        # Behind a hub: whether it knows the newer download request; None until it was asked.
        self._hub_download: bool | None = None

    def _directory(self) -> str:
        """The camera's own directory: its name, with its MAC address when another camera has the same."""
        name = slugify(self.title) or self._entry.entry_id
        if self._coordinator.hub is not None:
            # Behind a hub: the hub's name first, then the camera's id when another one has the same name.
            names = [slugify(str(c.data.basic_info.get("device_alias"))) for c in self._coordinator.hub.children]
            name = f"{slugify(self._entry.title)}_{name}"
            return name if names.count(slugify(self.title)) == 1 else f"{name}_{self._coordinator.child_id}".lower()
        others = (e for e in self._hass.config_entries.async_entries(DOMAIN) if e.entry_id != self._entry.entry_id)
        if any(slugify(e.title) == name for e in others):
            return f"{name}_{slugify(self._entry.unique_id or self._entry.entry_id)}"
        return name

    @property
    def available(self) -> bool:
        """There is an SD card, the camera's own or the hub's: an empty slot is listed too, as an offline card."""
        disks = self._coordinator.data.disks
        if self._coordinator.hub is not None:
            hub = self._coordinator.hub.data
            disks = disks + hub.disks
            # Some hubs (H200 1.7.7) refuse to tell their storage: not knowing it is not having none.
            if not disks or hub.get("getHubStorage"):
                return True
        return self.has_slot and any(disk.get("status") != "offline" for disk in disks)

    @property
    def has_slot(self) -> bool:
        """The camera, or its hub, takes an SD card, there or not."""
        if self._coordinator.hub is None:
            return bool(self._coordinator.data.disks) and is_camera(self._coordinator.data.basic_info)
        return True  # the hub's, whether or not it tells about it

    def allowed(self, user: User | None) -> bool:
        """Whether this user may see them. Home Assistant's own ones may: an automation, a speaker it plays on."""
        return not self._admin_only or user is None or user.is_admin or user.system_generated

    # Lists

    async def _async_cached(self, key: str, func: Any, keep: Callable[[Any], float]) -> Any:
        """The camera's answer, served again for `keep(answer)` seconds: the cards ask the same lists."""
        if (hit := self._lists.get(key)) is not None and monotonic() < hit[0]:
            return hit[1]
        answer = await self._client.async_call(func)
        now = monotonic()
        self._lists = {k: hit for k, hit in self._lists.items() if now < hit[0]}
        self._lists[key] = (now + keep(answer), answer)
        return answer

    async def async_days(self, oldest: str | None = None) -> list[str]:
        """The days with recordings (`2026-12-23`), the latest first; `oldest`: those before it may be left out."""
        # Tomorrow included: the camera's clock may be ahead of Home Assistant's.
        last = dt_util.now() + timedelta(days=1)
        if self._coordinator.hub is None:
            end = f"{last:%Y%m%d}"
            answer = await self._async_cached("days", lambda tapo: tapo.getRecordingsList(end_date=end), _keep_days)
            return _days(answer)
        # A hub gives up on a long search after about ten seconds, then answers nothing for a minute: one month at a
        # time, the latest first. The other requests of the hub's queue go between two of them.
        days: list[str] = []
        first = (oldest or "").replace("-", "")
        began = monotonic()
        for month in range(last.year * 12 + last.month - 1, (last.year - RECORDINGS_HUB_YEARS + 1) * 12 - 1, -1):
            year, number = month // 12, month % 12 + 1
            start = max(f"{year}{number:02}01", first)
            end = min(f"{year}{number:02}{monthrange(year, number)[1]}", f"{last:%Y%m%d}")
            if start > end:
                break
            # Longer when nothing was found yet: the last recording may be months old.
            if monotonic() - began > RECORDINGS_HUB_BUDGET * (1 if days else 3):
                _LOGGER.debug("Recordings of %s: the hub is slow, those until %s are left out", self.title, end)
                break
            try:
                days += _days(await self._async_cached(f"days {start} {end}", _search(start, end), _keep_until(end)))
            except TapoError as err:
                if not days:
                    raise
                _LOGGER.debug("Recordings of %s until %s not read: %s", self.title, end, err)
                break
        return sorted(set(days), reverse=True)

    async def async_of_day(self, day: str) -> list[Recording]:
        """The recordings of a day, in order."""
        if not _DAY.match(day):
            return []

        def ask(tapo: Tapo) -> tuple[Any, int]:
            return tapo.getRecordings(day.replace("-", "")), int(tapo.getTimeCorrection() or 0)

        answer, self._offset = await self._async_cached(day, ask, _keep_until(day))
        found = set()
        for item in _items(answer):
            try:
                recording = Recording(int(item["startTime"]), int(item["endTime"]))
            except (KeyError, TypeError, ValueError):
                continue
            if 0 < recording.end - recording.start <= RECORDING_MAX_LENGTH:
                found.add(recording)
        self._listed[day] = frozenset(found)
        return sorted(found, key=lambda r: r.start)

    def local(self, timestamp: int) -> datetime:
        """A time of the camera in Home Assistant's time zone, its clock put right."""
        return dt_util.as_local(dt_util.utc_from_timestamp(timestamp + self._offset))

    def finished(self, recording: Recording) -> bool:
        """The camera is done with it: the one being filmed can't be read yet."""
        return recording.end + self._offset < dt_util.utcnow().timestamp() - RECORDING_SETTLE

    # Files

    def _copy_path(self, day: str, recording: Recording) -> Path:
        start, end = self.local(recording.start), self.local(recording.end)
        return self._folder / day / f"{start:%H-%M-%S}_{end:%H-%M-%S}.mp4"

    async def _async_check(self, recording: Recording) -> None:
        """Only what the camera lists is copied from it: a made-up one, hours long, would fill the disk."""
        if any(recording in listed for listed in self._listed.values()):
            return
        # The day before and the next one too: the camera may be in another time zone.
        for days in (0, -1, 1):
            day = f"{self.local(recording.start) + timedelta(days=days):%Y-%m-%d}"
            if recording in await self.async_of_day(day):
                return
        raise UnknownRecordingError(recording.name)

    async def async_here(self, recording: Recording) -> Path | None:
        """The recording's file when it was copied already."""
        await self._hass.async_add_executor_job(_keep_private, self._temp)
        known = [self._cache / f"{recording.name}.mp4"]
        if self.synced:
            known.insert(0, self._copy_path(f"{self.local(recording.start):%Y-%m-%d}", recording))
        return await self._hass.async_add_executor_job(_first_file, known)

    async def async_file(self, recording: Recording) -> Path:
        """The recording as an MP4 file, copied from the camera unless it already is here."""
        if (path := await self.async_here(recording)) is not None:
            # A copy made before 1.6.5 may still have the tag Safari doesn't play.
            await self._hass.async_add_executor_job(_tag_hevc, path)
            return path
        await self._async_check(recording)
        return await asyncio.shield(self._copy(recording, self._cache / f"{recording.name}.mp4"))

    async def async_playlist(self, recording: Recording) -> str | None:
        """The HLS playlist of a recording, copied from the camera meanwhile; None: only its file can be played."""
        if (live := self._live.get(recording)) is None or (live.failed and recording not in self._tasks):
            if await self.async_here(recording) is not None:
                return None
            await self._async_check(recording)
            live = await self._async_live(recording)
        if live is None:
            return None
        return await live.playlist(LIVE_URL.format(token=live.token, name="").rstrip("/"))

    async def _async_live(self, recording: Recording) -> Live | None:
        """Start its copy, to be played on the way; None when it is being copied without that."""
        folder = self._cache / "live"
        live = Live(folder / recording.name, get_ffmpeg_manager(self._hass).binary, self._audio_rate)
        if recording in self._tasks:
            # Another player asked for it meanwhile.
            return self._live.get(recording)
        self._live.pop(recording, None)
        self._live[recording] = live
        idle = [r for r in self._live if r not in self._tasks and r != recording]
        for old in idle[: max(0, len(idle) - RECORDINGS_LIVE_KEPT + 1)]:
            del self._live[old]
        kept = {r.name for r in self._live if r != recording}
        self._copy(recording, self._cache / f"{recording.name}.mp4", live, kept)
        return live

    def live_segments(self, token: str) -> Path | None:
        """The folder of the segments with this address."""
        lives = self._live.values()
        return next(
            (live.folder for live in lives if secrets.compare_digest(live.token.encode(), token.encode())), None
        )

    def _copy(
        self, recording: Recording, target: Path, live: Live | None = None, kept: set[str] | None = None
    ) -> asyncio.Task[Path]:
        """Copy it once, whoever waits for it: a player that gives up doesn't stop the copy."""
        if (task := self._tasks.get(recording)) is None:
            task = self._entry.async_create_background_task(
                self._hass, self._async_download(recording, target, live, kept), f"{DOMAIN} recording {recording.name}"
            )
            self._tasks[recording] = task
            task.add_done_callback(lambda done: self._copied(recording, done))
        return task

    def _copied(self, recording: Recording, task: asyncio.Task[Path]) -> None:
        self._tasks.pop(recording, None)
        # Nobody may be waiting for the file: the player has the segments.
        if not task.cancelled() and (err := task.exception()) is not None:
            _LOGGER.debug("Recording %s of %s not copied: %s", recording.name, self.title, err)

    def _prepare(self, tapo: Tapo) -> tuple[Tapo | HubCamera, int | None, int]:
        """What the download needs. Runs in the executor, in the camera's queue."""
        tapo.getUserID()
        if self._audio_rate is None:
            with contextlib.suppress(Exception):
                self._audio_rate = int(tapo.getAudioConfig()["audio_config"]["microphone"]["sampling_rate"]) * 1000
        rate = self._audio_rate
        offset = int(tapo.getTimeCorrection() or 0)
        if self._coordinator.hub is None:
            return tapo, rate, offset
        if self._hub_download is None:
            try:
                self._hub_download = _downloads(tapo)
            except Exception as err:  # noqa: BLE001 - the older request, and asked again next time
                _LOGGER.debug("Components of %s not read: %s", self.title, err)
        mac = re.sub(r"[^0-9A-F]", "", str(self._coordinator.data.basic_info.get("mac")).upper())
        return HubCamera(tapo, mac) if self._hub_download and len(mac) == 12 else tapo, rate, offset

    async def _async_download(
        self, recording: Recording, target: Path, live: Live | None = None, kept: set[str] | None = None
    ) -> Path:
        try:
            if live is not None:
                await self._hass.async_add_executor_job(_make_live, live.folder, kept or set())
            await self._async_fetch(recording, target, live)
            if live is not None:
                # Some hubs never say that they sent it whole.
                await live.end()
        finally:
            if live is not None:
                await live.finish()
        if target.parent == self._cache:
            await self._hass.async_add_executor_job(_trim, self._cache, RECORDINGS_CACHE_LIMIT, target)
        return target

    async def _async_fetch(self, recording: Recording, target: Path, live: Live | None) -> None:
        async with self._lock:
            # What the library would ask the camera while it streams, asked beforehand through the camera's queue.
            tapo, rate, offset = await self._client.async_call(self._prepare)
            self._offset = offset
            if live is not None:
                live.audio_rate = rate
            part = target.parent / f".{recording.name}"
            await self._hass.async_add_executor_job(_make_empty, part)
            last: dict[str, Any] = {}
            try:
                downloader = Downloader(
                    live.watch(tapo) if live else tapo,
                    recording.start,
                    recording.end,
                    offset,
                    outputDirectory=str(part),
                    fileName=target.name,
                )
                downloader.audio_sample_rate = rate
                if isinstance(tapo, HubCamera):
                    tapo.downloader = downloader
                async for status in downloader.download():
                    last = status
                if not await self._hass.async_add_executor_job(_move, part / target.name, target):
                    raise TapoError(last.get("currentAction") or "no video")
                await self._hass.async_add_executor_job(_tag_hevc, target)
            except TapoError:
                raise
            except Exception as err:
                raise TapoError(str(err) or type(err).__name__) from err
            finally:
                await self._hass.async_add_executor_job(lambda: shutil.rmtree(part, ignore_errors=True))

    # Copy of every recording

    async def async_sync(self) -> None:
        """Copy the recordings of the last days as they come, for as long as the camera is set up."""
        while True:
            try:
                await self._async_sync_once()
            except TapoError as err:
                _LOGGER.debug("Recordings of %s not read (%s), trying again later", self._client.host, err)
            except OSError as err:
                _LOGGER.warning("Recordings of %s can't be written to %s: %s", self._client.host, self._folder, err)
            await asyncio.sleep(RECORDINGS_SYNC_INTERVAL)

    async def _async_sync_once(self) -> None:
        oldest = f"{dt_util.now() - timedelta(days=self._days - 1):%Y-%m-%d}"
        await self._hass.async_add_executor_job(_purge, self._folder, oldest)
        for day in await self.async_days(oldest):
            if day < oldest:
                break
            for recording in reversed(await self.async_of_day(day)):
                target = self._copy_path(day, recording)
                if not self.finished(recording) or self._failures.get(recording, 0) >= RECORDINGS_SYNC_TRIES:
                    continue
                if await self._hass.async_add_executor_job(target.is_file):
                    continue
                try:
                    await asyncio.shield(self._copy(recording, target))
                except TapoError as err:
                    self._failures[recording] = self._failures.get(recording, 0) + 1
                    _LOGGER.debug("Recording %s of %s not copied: %s", recording.name, self._client.host, err)


def _items(answer: Any) -> list[dict[str, Any]]:
    """The camera wraps each result: `[{"search_results_1": {…}}, …]`."""
    return [
        value for item in answer or [] if isinstance(item, dict) for value in item.values() if isinstance(value, dict)
    ]


def _days(answer: Any) -> list[str]:
    days = {
        f"{date[:4]}-{date[4:6]}-{date[6:]}"
        for item in _items(answer)
        if isinstance(date := item.get("date"), str) and len(date) == 8 and date.isdigit()
    }
    return sorted(days, reverse=True)


def _keep_days(answer: Any) -> float:
    """The list of days changes with the first recording of a day: once today is in it, not before tomorrow."""
    return RECORDINGS_DAYS_CACHE if f"{dt_util.now():%Y-%m-%d}" in _days(answer) else RECORDINGS_LIST_CACHE


def _keep_until(day: str) -> Callable[[Any], float]:
    """A list that ends before yesterday changes no more: a recording past midnight, or a clock ahead, may still
    add to yesterday's."""
    past = day.replace("-", "") < f"{dt_util.now() - timedelta(days=1):%Y%m%d}"
    return lambda _: RECORDINGS_PAST_CACHE if past else RECORDINGS_LIST_CACHE


def _search(start: str, end: str) -> Callable[[Tapo], Any]:
    def ask(tapo: Tapo) -> Any:
        try:
            return tapo.getRecordingsList(start_date=start, end_date=end)
        except KeyError:
            return []  # a month without a recording: the hub leaves the results out

    return ask


def _downloads(tapo: Tapo) -> bool:
    """The camera's recordings are sent by the hub's newer request."""
    answer = tapo.executeFunction("getAppComponentList", {"app_component": {"name": "app_component_list"}})
    return any(c.get("name") == "recordDownload" for c in answer["app_component"]["app_component_list"])


def _first_file(paths: list[Path]) -> Path | None:
    for path in paths:
        if path.is_file():
            with contextlib.suppress(OSError):
                path.touch()  # last used: the cache drops the others first
            return path
    return None


def _keep_private(folder: Path) -> None:
    """A folder of Home Assistant's alone: the temporary folder is shared with the machine's other accounts."""
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise PermissionError(f"{folder} belongs to someone else")
    folder.chmod(0o700)


def _make_empty(folder: Path) -> None:
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)


def _make_live(folder: Path, kept: set[str]) -> None:
    """An empty folder for the segments, those of the other recordings dropped but the `kept` ones."""
    _make_empty(folder)
    for other in folder.parent.iterdir():
        if other != folder and other.name not in kept:
            shutil.rmtree(other, ignore_errors=True)


def _move(source: Path, target: Path) -> bool:
    if not source.is_file():
        return False
    source.replace(target)
    return True


def _segment(path: Path) -> bool:
    """A segment that is there, the first one named the way Safari plays it."""
    if not path.is_file():
        return False
    if path.name == "init.mp4":
        _tag_hevc(path)
    return True


def _tag_hevc(path: Path) -> None:
    """Name H.265 video `hvc1` in an MP4: FFmpeg's default, `hev1`, plays without a picture on Apple devices."""
    with path.open("r+b") as file:
        for offset in _hevc_tags(file, 0, path.stat().st_size):
            file.seek(offset)
            file.write(b"hvc1")


def _hevc_tags(file: BinaryIO, start: int, end: int) -> list[int]:
    """Where the `hev1` tags are, looked for box by box: never in the video itself."""
    found = []
    while start + 8 <= end:
        file.seek(start)
        size, kind = struct.unpack(">I4s", file.read(8))
        header = 8
        if size == 1:
            size, header = int.from_bytes(file.read(8)), 16
        elif size == 0:
            size = end - start
        if size < header or start + size > end:
            break  # not an MP4, or cut short
        if kind == b"hev1":
            found.append(start + 4)
        elif kind in _MP4_PARENTS:
            # `stsd` has a version and a count before what it holds.
            found += _hevc_tags(file, start + header + (8 if kind == b"stsd" else 0), start + size)
        start += size
    return found


def _trim(folder: Path, limit: int, keep: Path) -> None:
    """Drop the recordings used least recently until the cache fits in `limit` bytes."""
    files = []
    for path in folder.glob("*.mp4"):
        with contextlib.suppress(OSError):
            stat = path.stat()
            files.append((stat.st_mtime, stat.st_size, path))
    total = sum(size for _, size, _ in files)
    for _, size, path in sorted(files):
        if total <= limit:
            return
        if path != keep:
            with contextlib.suppress(OSError):
                path.unlink()
                total -= size


def _purge(folder: Path, oldest: str) -> None:
    """Delete the copies of the days before `oldest`: only files named by this integration."""
    if not folder.is_dir():
        return
    for day in folder.iterdir():
        if not day.is_dir() or not _DAY.match(day.name) or day.name >= oldest:
            continue
        for path in day.iterdir():
            if _COPY.match(path.name):
                path.unlink()
        with contextlib.suppress(OSError):
            day.rmdir()  # kept when something else is in it


class RecordingView(HomeAssistantView):
    """Serves a recording; the player waits while it is copied from the camera."""

    url = URL
    name = f"api:{DOMAIN}:recording"

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass

    async def get(self, request: web.Request, key: str, name: str) -> web.StreamResponse:
        recordings = get_recordings(self._hass, key)
        playlist = name.endswith(PLAYLIST_SUFFIX)
        recording = parse_name(f"{name.removesuffix(PLAYLIST_SUFFIX)}.mp4" if playlist else name)
        if recordings is None or recording is None:
            return web.Response(status=404)
        if not recordings.allowed(request.get(KEY_HASS_USER)):
            return web.Response(status=403)
        try:
            if playlist:
                if (text := await recordings.async_playlist(recording)) is None:
                    return web.Response(status=404)
                headers = {"Cache-Control": "no-store"}
                return web.Response(text=text, content_type=PLAYLIST_MIME_TYPE, headers=headers)
            path = await recordings.async_file(recording)
        except UnknownRecordingError:
            return web.Response(status=404)
        except TimeoutError:
            return web.Response(status=504)  # to be asked again: the copy goes on
        except (TapoError, OSError) as err:
            _LOGGER.warning("A recording could not be read from the camera: %s", err)
            return web.Response(status=502)
        return web.FileResponse(path, headers={"Content-Type": "video/mp4", "Cache-Control": "private, max-age=86400"})


class LiveView(HomeAssistantView):
    """Serves the segments of a recording being copied.

    A player can't sign each address: the token in it, drawn for this copy, is only given in the playlist.
    """

    url = LIVE_URL
    name = f"api:{DOMAIN}:live"
    requires_auth = False

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass

    async def get(self, request: web.Request, token: str, name: str) -> web.StreamResponse:
        folders = (recordings.live_segments(token) for recordings in all_recordings(self._hass))
        folder = next((folder for folder in folders if folder is not None), None)
        if folder is None or not SEGMENT.match(name):
            return web.Response(status=404)
        path = folder / name
        if not await self._hass.async_add_executor_job(_segment, path):
            return web.Response(status=404)
        return web.FileResponse(path, headers={"Content-Type": "video/mp4", "Cache-Control": "private, max-age=3600"})


def current_user() -> User | None:
    """Who asks, over the WebSocket or the REST API; None for Home Assistant itself (an automation)."""
    if (connection := websocket_api.current_connection.get()) is not None:
        return connection.user
    request = current_request.get()
    return request.get(KEY_HASS_USER) if request is not None else None


def all_recordings(hass: HomeAssistant) -> list[Recordings]:
    """The recordings of every camera that is set up."""
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    return [device.recordings for entry in entries for device in entry.runtime_data.devices if device.recordings]


def get_recordings(hass: HomeAssistant, key: str) -> Recordings | None:
    return next((recordings for recordings in all_recordings(hass) if recordings.key == key), None)
