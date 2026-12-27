"""Talking through a camera: a local RTSP relay that adds the camera's speaker to its stream.

Home Assistant sends the microphone back over the RTSP stream it plays, as an ONVIF backchannel. Tapo cameras have
none: their speaker is behind a protocol of their own (port 8800, `pytapo`'s Talk). The relay passes the camera's
RTSP stream on as it is, without decoding anything, announces a backchannel in it, and gives what comes in to Talk.

It listens on 127.0.0.1 only and signs in to the camera itself: the address it hands out holds a random token
instead of the camera account.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import secrets
from base64 import b64encode
from urllib.parse import urlsplit
from urllib.request import parse_http_list, parse_keqv_list

from homeassistant.core import HomeAssistant
from pytapo import Tapo
from pytapo.media_stream.talk import Talk

from .api import TapoClient
from .const import DEFAULT_RTSP_PORT

_LOGGER = logging.getLogger(__name__)

TIMEOUT = 10.0
# The largest body of a message (an SDP is a few hundred bytes), and the voice a slow camera may leave waiting:
# 0.5 s, at 8000 bytes a second, and 1.5 s while the speaker opens. go2rtc sends packets of 20 to 128 ms.
MAX_BODY = 65_536
MAX_LATE = 4_000
MAX_LATE_OPENING = 12_000
# Seconds without a voice after which the speaker is given back, the same when the microphone has just been turned on,
# and before trying again after a refusal.
TALK_IDLE = 2.0
TALK_READY = 5.0
TALK_RETRY = 5.0
# What a muted microphone sends, in A-law.
SILENCE = frozenset((0xD5, 0x55))

BACKCHANNEL = "talk"
_AUTHORITY = re.compile(rb"rtsp://[^/\s;,\"]+", re.IGNORECASE)
_INTERLEAVED = re.compile(r"interleaved=(\d+)(?:-\d+)?", re.IGNORECASE)
# Headers the relay answers for on its own.
_OWN_HEADERS = frozenset({"cseq", "session", "authorization", "require", "content-length", "www-authenticate"})


class RelayError(Exception):
    """The conversation with the camera or the player can't go on."""


class Message:
    """An RTSP request or response."""

    def __init__(self, start: str, headers: list[tuple[str, str]] | None = None, body: bytes = b"") -> None:
        self.start = start
        self.headers = headers or []
        self.body = body

    def get(self, name: str) -> str | None:
        return next((value for key, value in self.headers if key.lower() == name), None)

    def forwarded(self) -> list[tuple[str, str]]:
        return [(key, value) for key, value in self.headers if key.lower() not in _OWN_HEADERS]

    @property
    def status(self) -> int:
        parts = self.start.split(" ", 2)
        return int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0

    def encode(self) -> bytes:
        headers = [*self.headers, *([("Content-Length", str(len(self.body)))] if self.body else [])]
        return "".join([f"{self.start}\r\n", *(f"{k}: {v}\r\n" for k, v in headers), "\r\n"]).encode() + self.body


async def read(reader: asyncio.StreamReader) -> Message | bytes:
    """The next message, or the next interleaved packet (with its 4-byte header)."""
    first = await reader.readexactly(1)
    if first == b"$":
        head = await reader.readexactly(3)
        return first + head + await reader.readexactly(int.from_bytes(head[1:], "big"))
    try:
        text = (first + await reader.readuntil(b"\r\n\r\n")).decode(errors="replace").lstrip()
    except asyncio.LimitOverrunError as err:
        raise RelayError("message too long") from err
    start, *lines = text.rstrip().split("\r\n")
    message = Message(start, [(k.strip(), v.strip()) for k, _, v in (line.partition(":") for line in lines)])
    length = message.get("content-length") or "0"
    if not length.isdigit() or int(length) > MAX_BODY:
        raise RelayError("body too long")
    message.body = await reader.readexactly(int(length))
    return message


def rtp_payload(packet: bytes) -> bytes:
    """The audio of an RTP packet; empty when it isn't one."""
    if len(packet) < 12 or packet[0] >> 6 != 2:
        return b""
    start = 12 + 4 * (packet[0] & 0x0F)
    if packet[0] & 0x10:  # header extension
        start += 4 + 4 * int.from_bytes(packet[start + 2 : start + 4], "big")
    end = len(packet) - (packet[-1] if packet[0] & 0x20 else 0)  # padding
    return packet[start:end]


def authorization(challenges: list[str], method: str, uri: str, username: str, password: str) -> str | None:
    """The `Authorization` header answering the camera's challenge, digest first."""
    for challenge in challenges:
        scheme, _, rest = challenge.partition(" ")
        if scheme.lower() != "digest":
            continue
        params = parse_keqv_list(parse_http_list(rest))
        algorithm = params.get("algorithm", "MD5")
        if algorithm.upper() not in ("MD5", "SHA-256"):
            continue
        name = "sha256" if algorithm.upper() == "SHA-256" else "md5"

        def digest(*parts: str, name: str = name) -> str:
            return hashlib.new(name, ":".join(parts).encode(), usedforsecurity=False).hexdigest()

        realm, nonce = params.get("realm", ""), params.get("nonce", "")
        ha1, ha2 = digest(username, realm, password), digest(method, uri)
        fields = f'username="{username}", realm="{realm}", nonce="{nonce}", uri="{uri}"'
        if "auth" in params.get("qop", "").replace(" ", "").split(","):
            cnonce = secrets.token_hex(8)
            response = digest(ha1, nonce, "00000001", cnonce, "auth", ha2)
            fields += f', qop=auth, nc=00000001, cnonce="{cnonce}"'
        else:
            response = digest(ha1, nonce, ha2)
        fields += f', response="{response}"'
        if "algorithm" in params:
            fields += f", algorithm={algorithm}"
        if "opaque" in params:
            fields += f', opaque="{params["opaque"]}"'
        return f"Digest {fields}"
    if any(challenge.lower().startswith("basic") for challenge in challenges):
        return f"Basic {b64encode(f'{username}:{password}'.encode()).decode()}"
    return None


class Voice:
    """What the microphone sends, waiting for the speaker."""

    def __init__(self) -> None:
        self._queue: asyncio.Queue[bytes] = asyncio.Queue()
        self.opening = False

    def announce(self) -> None:
        """The microphone is on: the speaker can open before the first word."""
        self._queue.put_nowait(b"")

    def put(self, audio: bytes) -> None:
        limit = MAX_LATE_OPENING if self.opening else MAX_LATE
        while self._queue.qsize() * len(audio) >= limit:
            self._queue.get_nowait()  # late: the oldest is dropped rather than heard with a delay
        self._queue.put_nowait(audio)

    async def get(self, timeout: float | None = None) -> bytes:
        """The next audio; empty for an announcement, or when nothing came in time."""
        try:
            return await asyncio.wait_for(self._queue.get(), timeout)
        except TimeoutError:
            return b""

    def clear(self) -> None:
        while not self._queue.empty():
            self._queue.get_nowait()


class TalkRelay:
    """The relay of one camera, for all its lenses and players."""

    def __init__(self, hass: HomeAssistant, client: TapoClient, username: str, password: str) -> None:
        self._hass = hass
        self._client = client
        self.username = username
        self.password = password
        self.camera_port = DEFAULT_RTSP_PORT
        self._token = secrets.token_urlsafe(24)
        self._server: asyncio.Server | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._refused = False

    @property
    def host(self) -> str:
        return self._client.host

    async def async_start(self) -> None:
        self._server = await asyncio.start_server(self._async_accept, "127.0.0.1", 0)

    async def async_stop(self) -> None:
        if self._server is None:
            return
        self._server.close()
        self._server = None
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def url(self, path: str) -> str | None:
        """The address of a stream of the camera (`stream1`…) through the relay; None when it doesn't run."""
        return None if self._server is None else f"{self.base}/{path}"

    @property
    def base(self) -> str:
        assert self._server is not None
        return f"rtsp://127.0.0.1:{self._server.sockets[0].getsockname()[1]}/{self._token}"

    async def _async_accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None
        self._tasks.add(task)
        try:
            await _Connection(self, reader, writer).async_run()
        except asyncio.CancelledError:
            pass  # the relay stops: nothing awaits this task but async_stop
        except (OSError, EOFError, TimeoutError, RelayError, ValueError) as err:
            _LOGGER.debug("Stream of %s through the relay ended: %s", self.host, str(err) or type(err).__name__)
        finally:
            self._tasks.discard(task)
            writer.close()

    async def async_talk(self, voice: Voice) -> None:
        """Play what the microphone sends, holding the camera's speaker only while someone talks."""
        while True:
            audio = await voice.get()
            voice.opening = True
            try:
                # The library asks the control API for the user id: through the camera's queue, beforehand.
                tapo = await self._client.async_call(_prepare)
                async with Talk(tapo) as talk:
                    voice.opening = self._refused = False
                    audio = audio or await voice.get(TALK_READY)
                    while audio:
                        await talk.write(audio)
                        audio = await voice.get(TALK_IDLE)
            except Exception as err:  # noqa: BLE001 - the library raises bare Exceptions; the video goes on
                voice.opening = False
                # Once, not every few seconds for as long as someone talks.
                level = logging.DEBUG if self._refused else logging.WARNING
                self._refused = True
                _LOGGER.log(level, "Can't talk through %s: %s", self.host, str(err) or type(err).__name__)
                await asyncio.sleep(TALK_RETRY)
                voice.clear()


def _prepare(tapo: Tapo) -> Tapo:
    tapo.getUserID()
    return tapo


def _uri(request: Message) -> str:
    return request.start.partition(" ")[2].rpartition(" ")[0]


class _Connection:
    """One player: its requests go to the camera one at a time, the camera's packets come back as they are."""

    def __init__(self, relay: TalkRelay, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._relay = relay
        self._reader, self._writer = reader, writer
        self._camera: tuple[asyncio.StreamReader, asyncio.StreamWriter] | None = None
        self._camera_base = f"rtsp://{relay.host}:{relay.camera_port}"
        # The player's session is the relay's: it may set the backchannel up before anything of the camera.
        self._session = secrets.token_hex(8)
        self._camera_session: str | None = None
        self._cseq = 0
        self._challenges: list[str] = []
        self._answer: asyncio.Future[Message] | None = None
        # Set once an answer of the camera is dealt with: the packets after it wait, so that order is kept.
        self._answered = asyncio.Event()
        self._talk_channel: int | None = None
        self._voice = Voice()

    async def async_run(self) -> None:
        """Until the player or the camera leaves."""
        # The camera is only called for a player that knows the address: it accepts few connections.
        first = await asyncio.wait_for(read(self._reader), TIMEOUT)
        if isinstance(first, bytes) or self._path(_uri(first)) is None:
            if isinstance(first, Message):
                self._reply(first, Message("RTSP/1.0 404 Not Found"))
                await self._writer.drain()
            raise RelayError("unknown address")
        self._camera = await asyncio.wait_for(
            asyncio.open_connection(self._relay.host, self._relay.camera_port), TIMEOUT
        )
        tasks = [
            asyncio.ensure_future(task)
            for task in (self._async_player(first), self._async_camera(), self._relay.async_talk(self._voice))
        ]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            self._camera[1].close()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _async_camera(self) -> None:
        assert self._camera is not None
        while True:
            item = await read(self._camera[0])
            if isinstance(item, bytes):
                self._writer.write(item)
                await self._writer.drain()
            elif item.start.startswith("RTSP/") and self._answer is not None and not self._answer.done():
                self._answered.clear()
                self._answer.set_result(item)
                await self._answered.wait()

    async def _async_player(self, item: Message | bytes) -> None:
        while True:
            if isinstance(item, bytes):
                await self._async_packet(item)
                item = await read(self._reader)
                continue
            method = item.start.partition(" ")[0]
            path = self._path(_uri(item))
            if path is None:
                self._reply(item, Message("RTSP/1.0 404 Not Found"))
                await self._writer.drain()
                raise RelayError("unknown address")
            self._reply(item, await self._async_answer(method.upper(), path, item))
            await self._writer.drain()
            if method.upper() == "TEARDOWN":
                return
            if method.upper() == "PLAY" and self._talk_channel is not None:
                self._voice.announce()
            item = await read(self._reader)

    def _path(self, uri: str) -> str | None:
        """What follows the token in the address, `None` without the right token."""
        url = urlsplit(uri)
        path = f"{url.path}?{url.query}" if url.query else url.path
        own = urlsplit(self._relay.base).path
        head, tail = path[: len(own)], path[len(own) :]
        return tail if secrets.compare_digest(head.encode(), own.encode()) and tail.startswith("/") else None

    async def _async_packet(self, packet: bytes) -> None:
        channel = packet[1]
        if self._talk_channel is not None and channel in (self._talk_channel, self._talk_channel + 1):
            audio = rtp_payload(packet[4:]) if channel == self._talk_channel else b""
            if audio and not SILENCE.issuperset(audio):
                self._voice.put(audio)
        elif self._camera is not None:
            self._camera[1].write(packet)
            await self._camera[1].drain()

    def _reply(self, request: Message, answer: Message) -> None:
        answer.headers = [("CSeq", request.get("cseq") or "0"), *answer.headers]
        self._writer.write(answer.encode())
        self._answered.set()

    async def _async_answer(self, method: str, path: str, request: Message) -> Message:
        session = ("Session", self._session)
        if method == "SETUP" and path.rstrip("/").endswith(f"/{BACKCHANNEL}"):
            transport = request.get("transport") or ""
            if (match := _INTERLEAVED.search(transport)) is None:
                return Message("RTSP/1.0 461 Unsupported Transport")
            self._talk_channel = int(match.group(1))
            return Message("RTSP/1.0 200 OK", [("Transport", transport), session])
        if method in ("PLAY", "TEARDOWN") and self._camera_session is None:
            return Message("RTSP/1.0 200 OK", [session])  # the backchannel alone
        answer = await self._async_ask(method, path, request)
        if (camera_session := answer.get("session")) is not None:
            self._camera_session = camera_session.partition(";")[0].strip()
        local = self._relay.base.encode()
        body = _AUTHORITY.sub(local, answer.body)
        if method == "DESCRIBE" and answer.status == 200:
            backchannel = (
                f"m=audio 0 RTP/AVP 8\r\na=rtpmap:8 PCMA/8000\r\na=control:{self._relay.base}{path.rstrip('/')}"
            )
            body = body.rstrip() + f"\r\n{backchannel}/{BACKCHANNEL}\r\na=sendonly\r\n".encode()
        headers = [(k, _AUTHORITY.sub(local, v.encode()).decode()) for k, v in answer.forwarded()]
        if camera_session is not None:
            timeout = camera_session.partition(";")[2]
            headers.append(("Session", f"{self._session};{timeout}" if timeout else self._session))
        return Message(answer.start, headers, body)

    async def _async_ask(self, method: str, path: str, request: Message) -> Message:
        """The camera's answer, signed in when it asks for it."""
        uri = self._camera_base + path
        for attempt in (1, 2):
            answer = await self._async_send(method, uri, request)
            if answer.status != 401 or attempt == 2:
                return answer
            self._challenges = [value for key, value in answer.headers if key.lower() == "www-authenticate"]
        raise AssertionError

    async def _async_send(self, method: str, uri: str, request: Message) -> Message:
        assert self._camera is not None
        self._cseq += 1
        headers = [("CSeq", str(self._cseq)), *request.forwarded()]
        if self._camera_session is not None:
            headers.append(("Session", self._camera_session))
        relay = self._relay
        if value := authorization(self._challenges, method, uri, relay.username, relay.password):
            headers.append(("Authorization", value))
        self._answer = asyncio.get_running_loop().create_future()
        self._answered.set()
        self._camera[1].write(Message(f"{method} {uri} RTSP/1.0", headers, request.body).encode())
        await self._camera[1].drain()
        return await asyncio.wait_for(self._answer, TIMEOUT)
