"""Talking through a camera: the RTSP relay, against a camera and a player over real local connections."""

from __future__ import annotations

import asyncio
import hashlib
import re
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import patch

import pytest
from homeassistant.components import camera as camera_component
from homeassistant.components.camera import async_get_stream_source
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tapo_cameras.const import DOMAIN
from custom_components.tapo_cameras.relay import Message, TalkRelay, Voice, authorization, read, rtp_payload

SDP = b"v=0\r\nm=video 0 RTP/AVP 96\r\na=rtpmap:96 H264/90000\r\na=control:track1\r\n"
VOICE = bytes(range(160))


def _packet(channel: int, payload: bytes) -> bytes:
    rtp = bytes([0x80, 8]) + bytes(10) + payload
    return b"$" + bytes([channel]) + len(rtp).to_bytes(2, "big") + rtp


def _md5(*parts: str) -> str:
    return hashlib.md5(":".join(parts).encode(), usedforsecurity=False).hexdigest()


class RtspCamera:
    """A camera that wants a digest sign-in, sends one packet on PLAY and knows nothing of a backchannel."""

    def __init__(self) -> None:
        self.requests: list[Message] = []
        self.packets: list[bytes] = []
        self.tasks: list[asyncio.Task] = []

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.tasks.append(asyncio.current_task())
        try:
            while True:
                item = await read(reader)
                if isinstance(item, bytes):
                    self.packets.append(item)
                    continue
                self.requests.append(item)
                self.answer(item, writer)
        except (EOFError, OSError):
            writer.close()

    def answer(self, request: Message, writer: asyncio.StreamWriter) -> None:
        method, uri, _ = request.start.split(" ")
        cseq = ("CSeq", request.get("cseq"))
        expected = _md5(_md5("user", "cam", "secret"), "abc", _md5(method, uri))
        if f'response="{expected}"' not in (request.get("authorization") or ""):
            challenge = ("WWW-Authenticate", 'Digest realm="cam", nonce="abc"')
            writer.write(Message("RTSP/1.0 401 Unauthorized", [cseq, challenge]).encode())
            return
        headers = [cseq]
        if method == "DESCRIBE":
            headers.append(("Content-Base", f"{uri}/"))
        if method == "SETUP":
            headers += [("Transport", request.get("transport")), ("Session", "CAM42;timeout=60")]
        writer.write(Message("RTSP/1.0 200 OK", headers, SDP if method == "DESCRIBE" else b"").encode())
        if method == "PLAY":
            writer.write(_packet(0, b"picture"))


class FakeTalk:
    """The camera's speaker."""

    heard: ClassVar[list[bytes]] = []
    opened = 0
    error: Exception | None = None

    def __init__(self, tapo) -> None:
        pass

    async def __aenter__(self):
        if FakeTalk.error:
            raise FakeTalk.error
        FakeTalk.opened += 1
        return self

    async def __aexit__(self, *args) -> None:
        FakeTalk.opened -= 1

    async def write(self, audio: bytes) -> None:
        FakeTalk.heard.append(audio)


class Player:
    def __init__(self, relay: TalkRelay) -> None:
        self.url = relay.url("stream1")
        self.cseq = 0

    async def connect(self) -> Player:
        port = int(re.search(r":(\d+)/", self.url).group(1))
        self.reader, self.writer = await asyncio.open_connection("127.0.0.1", port)
        return self

    async def ask(self, method: str, url: str | None = None, **headers: str) -> Message:
        self.cseq += 1
        lines = [("CSeq", str(self.cseq)), *headers.items()]
        self.writer.write(Message(f"{method} {url or self.url} RTSP/1.0", lines).encode())
        answer = await self.next()
        assert answer.get("cseq") == str(self.cseq)
        return answer

    async def next(self) -> Message | bytes:
        return await asyncio.wait_for(read(self.reader), 5)


@pytest.fixture
async def camera_server(socket_enabled) -> RtspCamera:
    fake = RtspCamera()
    server = await asyncio.start_server(fake.serve, "127.0.0.1", 0)
    fake.port = server.sockets[0].getsockname()[1]
    yield fake
    server.close()
    await asyncio.gather(*fake.tasks)


@pytest.fixture
async def relay(hass: HomeAssistant, camera_server: RtspCamera, real_relay) -> TalkRelay:
    async def call(func):
        return None

    FakeTalk.heard, FakeTalk.opened, FakeTalk.error = [], 0, None
    client = SimpleNamespace(host="127.0.0.1", async_call=call)
    relay = TalkRelay(hass, client, "user", "secret")
    relay.camera_port = camera_server.port
    with patch("custom_components.tapo_cameras.relay.Talk", FakeTalk):
        await relay.async_start()
        yield relay
        await relay.async_stop()


async def _until(condition) -> None:
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.01)


async def test_stream_passed_on_with_a_backchannel(relay: TalkRelay, camera_server: RtspCamera) -> None:
    player = await Player(relay).connect()
    answer = await player.ask("DESCRIBE", Require="www.onvif.org/ver20/backchannel")
    assert answer.status == 200
    assert answer.get("content-base") == f"{relay.url('stream1')}/"
    sdp = answer.body.decode()
    assert "a=control:track1" in sdp
    assert sdp.endswith(f"a=control:{relay.url('stream1')}/talk\r\na=sendonly\r\n")
    # The camera never hears of the backchannel, and is asked again signed in.
    assert [r.start.split(" ")[0] for r in camera_server.requests] == ["DESCRIBE", "DESCRIBE"]
    assert all(r.get("require") is None for r in camera_server.requests)
    assert camera_server.requests[0].start == f"DESCRIBE rtsp://127.0.0.1:{camera_server.port}/stream1 RTSP/1.0"

    # Backchannel first: one session for the player, the camera's own for the camera.
    talk = await player.ask("SETUP", f"{player.url}/talk", Transport="RTP/AVP/TCP;unicast;interleaved=4-5")
    video = await player.ask("SETUP", f"{player.url}/track1", Transport="RTP/AVP/TCP;unicast;interleaved=0-1")
    session = talk.get("session")
    assert video.get("session") == f"{session};timeout=60"
    assert (await player.ask("PLAY", Session=session)).status == 200
    assert camera_server.requests[-1].get("session") == "CAM42"
    assert await player.next() == _packet(0, b"picture")

    # The voice goes to the speaker, the rest to the camera; a muted microphone doesn't take the speaker.
    player.writer.write(_packet(4, b"\xd5" * 160) + _packet(1, b"report"))
    await _until(lambda: camera_server.packets)
    assert camera_server.packets == [_packet(1, b"report")]
    assert FakeTalk.heard == []
    player.writer.write(_packet(4, VOICE))
    await _until(lambda: FakeTalk.heard)
    assert FakeTalk.heard == [VOICE]
    assert FakeTalk.opened == 1

    # The player leaves: the speaker is given back.
    player.writer.close()
    await _until(lambda: FakeTalk.opened == 0)


async def test_speaker_released_after_silence(relay: TalkRelay) -> None:
    with patch("custom_components.tapo_cameras.relay.TALK_IDLE", 0.05):
        player = await Player(relay).connect()
        await player.ask("SETUP", f"{player.url}/talk", Transport="RTP/AVP/TCP;unicast;interleaved=0-1")
        for count in (1, 2):
            player.writer.write(_packet(0, VOICE))
            await _until(lambda count=count: len(FakeTalk.heard) == count and FakeTalk.opened == 0)


async def test_speaker_opens_with_the_microphone(relay: TalkRelay) -> None:
    """Before the first word, and given back when none comes."""
    with patch("custom_components.tapo_cameras.relay.TALK_READY", 0.1):
        player = await Player(relay).connect()
        await player.ask("SETUP", f"{player.url}/talk", Transport="RTP/AVP/TCP;unicast;interleaved=0-1")
        assert FakeTalk.opened == 0
        await player.ask("PLAY")
        await _until(lambda: FakeTalk.opened == 1)
        assert FakeTalk.heard == []
        await _until(lambda: FakeTalk.opened == 0)


def test_late_voice_dropped() -> None:
    """The latest 0.5 s, and 1.5 s while the speaker opens."""
    for opening, kept in ((False, 25), (True, 75)):
        voice = Voice()
        voice.opening = opening
        for i in range(100):
            voice.put(bytes([i]) * 160)
        assert voice._queue.qsize() == kept
        assert voice._queue.get_nowait() == bytes([100 - kept]) * 160


async def test_camera_not_called_without_the_token(relay: TalkRelay, camera_server: RtspCamera) -> None:
    silent = await Player(relay).connect()
    wrong = await Player(relay).connect()
    await wrong.ask("OPTIONS", re.sub(r"(rtsp://[^/]+)/.*", r"\1/guess/stream1", wrong.url))
    assert camera_server.tasks == []
    with patch("custom_components.tapo_cameras.relay.TIMEOUT", 0.05):
        late = await Player(relay).connect()
        assert await asyncio.wait_for(late.reader.read(), 5) == b""
    silent.writer.close()


async def test_refused_speaker_keeps_the_video(relay: TalkRelay, caplog: pytest.LogCaptureFixture) -> None:
    FakeTalk.error = RuntimeError("The camera speaker is already in use")
    player = await Player(relay).connect()
    await player.ask("SETUP", f"{player.url}/talk", Transport="RTP/AVP/TCP;unicast;interleaved=0-1")
    caplog.set_level("DEBUG")
    with patch("custom_components.tapo_cameras.relay.TALK_RETRY", 0.01):
        for count in (1, 2, 3):
            player.writer.write(_packet(0, VOICE))
            await _until(lambda count=count: caplog.text.count("already in use") >= count)
            await asyncio.sleep(0.05)
    refusals = [record.levelname for record in caplog.records if "already in use" in record.getMessage()]
    assert refusals == ["WARNING", "DEBUG", "DEBUG"]
    assert (await player.ask("OPTIONS")).status == 200


async def test_wrong_token_refused(relay: TalkRelay, camera_server: RtspCamera) -> None:
    player = await Player(relay).connect()
    answer = await player.ask("DESCRIBE", re.sub(r"(rtsp://[^/]+)/.*", r"\1/guess/stream1", player.url))
    assert answer.status == 404
    assert camera_server.requests == []


async def test_stop_closes_the_connections(relay: TalkRelay) -> None:
    player = await Player(relay).connect()
    await player.ask("OPTIONS")
    await relay.async_stop()
    assert relay.url("stream1") is None
    assert await asyncio.wait_for(player.reader.read(), 5) == b""


def test_rtp_payload() -> None:
    header = bytes(10)
    assert rtp_payload(b"\x80\x08" + header + VOICE) == VOICE
    extended = b"\xb1\x08" + header + bytes(4) + b"\xbe\xde\x00\x01" + bytes(4) + VOICE + b"\x00\x02"
    assert rtp_payload(extended) == VOICE
    assert rtp_payload(b"short") == b""


def test_authorization() -> None:
    qop = authorization(['Digest realm="r", nonce="n", qop="auth", algorithm=SHA-256'], "PLAY", "u", "a", "b")
    assert "qop=auth" in qop and "algorithm=SHA-256" in qop
    assert authorization(['Basic realm="r"'], "PLAY", "u", "a", "b") == "Basic YTpi"
    assert authorization([], "PLAY", "u", "a", "b") is None


@pytest.mark.skipif(not hasattr(camera_component, "CameraEntityCapabilities"), reason="Home Assistant 2026.11+")
@pytest.mark.parametrize(
    ("live_microphone", "go2rtc", "relayed"),
    [
        (True, "http://localhost:11984/", True),
        (False, "http://localhost:11984/", False),
        (True, "http://192.168.1.9:1984/", False),
    ],
)
async def test_source_of_the_live_view(
    hass: HomeAssistant,
    loaded: MockConfigEntry,
    live_microphone: bool,
    go2rtc: str,
    relayed: bool,
) -> None:
    """Through the relay when the live view has a microphone and go2rtc is on this machine."""
    entity_id = er.async_get(hass).async_get_entity_id("camera", DOMAIN, "aa:bb:cc:dd:ee:ff_camera")
    camera = next(e for e in hass.data["camera"].entities if e.entity_id == entity_id)
    assert not camera.camera_entity_capabilities.two_way_audio  # no go2rtc
    hass.data["go2rtc"] = SimpleNamespace(url=go2rtc)
    assert camera.camera_entity_capabilities.two_way_audio is ("localhost" in go2rtc)
    direct = "rtsp://camuser:cam-secret@192.168.1.15:554/stream1"
    with (
        patch("homeassistant.components.labs.async_is_preview_feature_enabled", return_value=live_microphone),
        patch.object(TalkRelay, "url", lambda self, path: f"rtsp://127.0.0.1:1/token/{path}"),
    ):
        source = await async_get_stream_source(hass, entity_id)
        assert source == ("rtsp://127.0.0.1:1/token/stream1" if relayed else direct)
        # Home Assistant's own stream (HLS, recordings) never needs the relay.
        with patch("homeassistant.components.camera.entity.create_stream") as create_stream:
            await camera.async_create_stream()
        assert create_stream.call_args.args[1] == direct
