"""A recording played while it is copied from the camera: FFmpeg cuts it into HLS segments as it comes.

The copy itself is untouched. What the camera sends to the library is also handed to FFmpeg, which writes a playlist
that grows and its segments; the whole MP4 takes over once it is there.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import secrets
from collections.abc import AsyncIterator
from pathlib import Path
from time import monotonic
from typing import Any

from pytapo.media_stream.session import HttpMediaSession
from rtp import PayloadType

from .const import RECORDING_LIVE_START, RECORDING_LIVE_WAIT

_LOGGER = logging.getLogger(__name__)

PLAYLIST = "index.m3u8"
SEGMENT = re.compile(r"^(init\.mp4|\d{1,6}\.m4s)$")
_INFO = re.compile(r"#EXTINF:([\d.]+)")
_END = "#EXT-X-ENDLIST"
# Packets of the camera without its usual sound after which it is taken from the video's own stream, if it has any.
_SILENT_PACKETS = 100
_POLL = 0.2


class Live:
    """The segments of one recording being copied."""

    def __init__(self, folder: Path, ffmpeg: str, audio_rate: int | None) -> None:
        # The segments' address: only given in the playlist, to those who may see the recording.
        self.token = secrets.token_urlsafe(32)
        self.folder = folder
        self.audio_rate = audio_rate
        self.failed = False
        self._ffmpeg = ffmpeg
        self._process: asyncio.subprocess.Process | None = None
        self._audio: asyncio.WriteTransport | None = None
        self._waiting: list[tuple[bytes, bytes]] = []
        self._packets = 0
        self._ended = False

    def watch(self, tapo: Any) -> Any:
        """The camera as the library's downloader wants it, its answers read on the way."""
        return _Watched(tapo, self)

    def session(self) -> None:
        """The library asks for the recording, again when the camera stopped sending: from its start."""
        if self._packets:
            self.fail()

    async def feed(self, video: bytes, audio: bytes, kind: Any) -> None:
        if self.failed or self._ended:
            return
        self._packets += 1
        try:
            if self._process is not None:
                if self._process.returncode is not None:
                    raise RuntimeError(f"FFmpeg stopped ({self._process.returncode})")
                self._write(video, audio)
                return
            self._waiting.append((video, audio))
            if audio or self._packets >= _SILENT_PACKETS:
                await self._start(kind if audio else None)
        except Exception as err:  # noqa: BLE001 - the copy goes on, whatever happens here
            _LOGGER.debug("A recording can't be played while it is copied: %s", err)
            self.fail()

    async def end(self) -> None:
        """The camera sent it whole."""
        if self.failed or self._ended:
            return
        if self._process is None:
            if not self._waiting:
                return
            try:
                await self._start(None)
            except Exception as err:  # noqa: BLE001 - as above
                _LOGGER.debug("A recording can't be played while it is copied: %s", err)
                self.fail()
                return
        self._ended = True
        self._close()

    async def finish(self) -> None:
        """The copy is over, whole or not."""
        if not self._ended:
            self.fail()
        if self._process is not None:
            try:
                await asyncio.wait_for(self._process.wait(), 30)
            except TimeoutError:
                self.fail()
            except asyncio.CancelledError:
                self.fail()
                raise

    def fail(self) -> None:
        self.failed = True
        self._waiting.clear()
        self._close()
        if self._process is not None and self._process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self._process.kill()

    async def _start(self, kind: Any) -> None:
        read, write = os.pipe()
        try:
            self._audio, _ = await asyncio.get_running_loop().connect_write_pipe(
                asyncio.BaseProtocol, os.fdopen(write, "wb", 0)
            )
            self._process = await asyncio.create_subprocess_exec(
                *self._arguments(kind, read),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                pass_fds=(read,),
            )
        finally:
            os.close(read)
        if self.failed:  # meanwhile
            self.fail()
            return
        waiting, self._waiting = self._waiting, []
        for video, audio in waiting:
            self._write(video, audio)

    def _arguments(self, kind: Any, audio: int) -> list[str]:
        if kind is None:
            sound = ["-map", "0:v:0", "-map", "0:a?", "-af", "asetpts=N/SR/TB"]
        else:
            mulaw = kind == PayloadType.PCMU
            rate = self.audio_rate or (16000 if mulaw else 8000)
            sound = ["-f", "mulaw" if mulaw else "alaw", "-ar", str(rate), "-i", f"pipe:{audio}"]
            sound += ["-map", "0:v:0", "-map", "1:a:0"]
        return [
            *(self._ffmpeg, "-v", "error", "-probesize", "1000000", "-analyzeduration", "2000000"),
            *("-f", "mpegts", "-i", "pipe:0", *sound, "-c:v", "copy", "-c:a", "aac"),
            *("-f", "hls", "-hls_time", "2", "-hls_playlist_type", "event", "-hls_segment_type", "fmp4"),
            *("-hls_flags", "independent_segments+temp_file", "-hls_fmp4_init_filename", "init.mp4"),
            *("-hls_segment_filename", str(self.folder / "%d.m4s"), str(self.folder / PLAYLIST)),
        ]

    def _write(self, video: bytes, audio: bytes) -> None:
        # Never waited for: FFmpeg is faster than the camera, and the copy comes first.
        assert self._process is not None and self._process.stdin is not None and self._audio is not None
        self._process.stdin.write(video)
        if audio:
            self._audio.write(audio)

    def _close(self) -> None:
        if self._process is not None and self._process.stdin is not None:
            self._process.stdin.close()
        if self._audio is not None:
            self._audio.close()

    async def playlist(self, base: str) -> str | None:
        """The playlist, once there is enough of it to play; None when there will be none, or not in time."""
        loop = asyncio.get_running_loop()
        until = monotonic() + RECORDING_LIVE_WAIT
        while not self.failed:
            text = await loop.run_in_executor(None, self._read)
            if _END in text or sum(map(float, _INFO.findall(text))) >= RECORDING_LIVE_START:
                return _from_start(text, base)
            if self._process is not None and self._process.returncode not in (None, 0):
                self.fail()
            elif monotonic() > until:
                raise TimeoutError
            else:
                await asyncio.sleep(_POLL)
        return None

    def _read(self) -> str:
        try:
            return (self.folder / PLAYLIST).read_text(encoding="utf-8")
        except FileNotFoundError:
            return ""


def _from_start(text: str, base: str) -> str:
    """Played from the start, where a player goes to the end of a playlist that grows; the segments' addresses."""
    text = re.sub(r'(#EXT-X-MAP:.*URI=")', rf"\1{base}/", text)
    text = re.sub(r"^(?=[^#\s])", f"{base}/", text, flags=re.MULTILINE)
    return re.sub(
        r"^(#EXT-X-TARGETDURATION.*)$", r"\1\n#EXT-X-START:TIME-OFFSET=0,PRECISE=YES", text, flags=re.MULTILINE
    )


class _Watched:
    """A camera whose recording is read while the library copies it."""

    def __init__(self, tapo: Any, live: Live) -> None:
        self._tapo = tapo
        self._live = live

    def __getattr__(self, name: str) -> Any:
        return getattr(self._tapo, name)

    def getMediaSession(self, *args: Any, **kwargs: Any) -> HttpMediaSession:  # noqa: N802
        session = self._tapo.getMediaSession(*args, **kwargs)
        transceive, live = session.transceive, self._live
        live.session()

        async def watched(*args: Any, **kwargs: Any) -> AsyncIterator[Any]:
            stream = transceive(*args, **kwargs)
            try:
                async for answer in stream:
                    if answer.mimetype == "video/mp2t":
                        await live.feed(answer.plaintext, answer.audioPayload, answer.audioPayloadType)
                    elif b'"finished"' in (answer.plaintext or b""):
                        await live.end()
                    yield answer
            finally:
                await stream.aclose()

        session.transceive = watched
        return session
