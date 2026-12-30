# Tapo Cameras — Agent Context

## Purpose
Home Assistant custom integration for TP-Link Tapo cameras, fully local: settings through the camera's control API (`pytapo`), video through RTSP, detections through an ONVIF pull point subscription.

## Architecture

```
custom_components/tapo_cameras/
├── __init__.py      # Entry setup: TapoClient + TapoCoordinator, first refresh, OnvifEvents (option onvif_events + camera account), platforms; camera actions (ptz, go_to/save/delete_preset) registered in async_setup with service.async_register_platform_entity_service, by camera.py before HA 2025.10
├── api.py           # TapoClient: one asyncio.Lock per camera (firmwares drop the session on concurrent requests), calls in the executor with REQUEST_TIMEOUT, getMost() = every setting in one request (retried without getAudioConfig), one reconnect on a lost session (not for retry=False nor after a timeout, the request may still run in its thread), login backoff RECONNECT_BACKOFF or the camera's own "Temporary Suspension" delay; classify() maps the library's bare Exceptions to TapoAuthError / TapoSuspendedError / TapoPrivacyModeError / TapoConnectionError / TapoError (camera answered: session kept)
├── coordinator.py   # DataUpdateCoordinator[TapoData]: omits UNUSED_METHODS always and SLOW_METHODS except on a full refresh (setup, FULL_REFRESH_INTERVAL, after a command, after a new login: client.logins); _merge keeps omitted answers and, answer by answer, the last good one of a failing request for STALE_ANSWER_LIMIT; auth error → ConfigEntryAuthFailed; async_command(func, apply, retry) = write, apply to the state at once, debounced refresh (REFRESH_AFTER_WRITE); device_info; move_angle and stream_quality kept here for the entities that share them
├── model.py         # TapoData: raw getMost answers (method → [answer or False]), get(method, *path, index), set() for optimistic writes; helpers is_on, on_off, sensitivity_level (percent or label → low/normal/high), size_in_bytes; ptz, presets, disks, connection, alarm_event_types, smart_track
├── events.py        # OnvifEvents: background task, subscribe (ONVIFCamera port 2020 + create_pullpoint_manager), PullMessages loop (wait_for ONVIF_PULL_TIMEOUT + ONVIF_PULL_GRACE: no answer = dead connection; empty instant answers paced by ONVIF_MIN_PULL_INTERVAL) until the manager reports the subscription lost, backoff ONVIF_RETRY_BACKOFF (_backoff, patched in tests); parse_message() → (key, active) from SimpleItem names (EVENT_ITEMS, unknown "Is…" → snake_case key, topic fallback EVENT_TOPICS); states cleared when the subscription is lost; detection_hold keeps a state on after the camera ends it (a new start continues it); motion_timeout safety off; fires tapo_cameras_event on each start
├── sounds.py        # SoundDetections: baby cry, bark, meow, glass break are not sent through ONVIF; background task asking last_alarm_info (and searchDetectionList with an SD card) every SOUNDS_POLL_INTERVAL while one is on, first answer = baseline, new one → OnvifEvents.async_pulse()
├── entity.py        # TapoEntity (unique_id = <mac>_<key>), TapoDescriptionMixin (method + path; supported = path resolves, or supported_fn), TapoDescribedEntity (unavailable when its value is missing)
├── camera.py        # One entity per lens (name None; TELEPHOTO for data.dual_lens models, stream6|stream7), always is_on (HA serves nothing for an off camera); privacy mode: no STREAM feature, stream stopped, stream_source None, privacy.jpg as still; use_stream_for_stills only with the stream integration loaded, else ffmpeg snapshots single-flight + SNAPSHOT_CACHE; rtsp://user:pass@host:554/stream1|stream2 by coordinator.stream_quality, switched with stream.update_source on change; on/off = privacy; snapshots via ffmpeg, use_stream_for_stills
├── binary_sensor.py # Detections from events (DETECTIONS: device class + request telling support), created at setup; new keys seen in events get a sensor; event_subscription connectivity sensor
├── switch.py / select.py / number.py / button.py / light.py / siren.py / sensor.py / update.py  # Descriptions with method/path + pytapo setter
├── recordings.py    # Recordings (one per device, coordinator.recordings; key = entry id, plus ".<child id>" behind a hub): lists through client.async_call, copies with pytapo's Downloader under one lock per camera (what it asks the control API is asked beforehand in _prepare, through the queue), written in a hidden directory then moved; cache in the temp folder (_trim, RECORDINGS_CACHE_LIMIT) or, with sync_recordings, <folder>/<camera>/<day>/ (async_sync background task, _purge deletes its own files only); RecordingView serves the MP4, or the playlist of live.py for `<start>-<end>.m3u8`; LiveView its segments (token in the path)
├── live.py          # Live: a recording played while it is copied. watch() wraps the camera given to the Downloader, whose session answers also go to an FFmpeg (video on stdin, G.711 on a second pipe) that writes a growing HLS playlist (fMP4) in <cache>/live/<recording>/; failed = no playlist (404), the player takes the MP4. The copy never waits for it
├── relay.py         # TalkRelay (coordinator.relay, HA 2026.11+ and a speaker only): RTSP relay on 127.0.0.1 with a token in the path; signs in to the camera, passes its packets on as they are, adds an ONVIF backchannel (PCMA) to the SDP and plays it with pytapo's Talk (Voice: what waits for the speaker, opened as soon as the microphone is on). camera.stream_source() gives its address when the preview feature is on and go2rtc is local, whatever camera_capabilities say (they need go2rtc to be known first); HLS always goes direct (_DIRECT)
├── osd.py           # Text on the image: the camera wants every part at once, set_osd reads them (getOsd) before writing
├── clock.py         # Time zone (ZONES, the ones the cameras know) and clock: set through ONVIF, read back through the control API, set again with the difference when the firmware shifts it; async_keep_clock background task (sync_clock option)
├── chime.py         # Entities of a chime (SMART.TAPOCHIME): per paired doorbell, and the play button; added by each platform
├── text.py          # Text of the image
├── media_source.py  # Media source: cameras → days → recordings; titles "2026-12-23" and "10:15:00 - 10:16:02" are read by ha-camera's timeline, don't change them
├── alarm.py         # Automatic alarm: set_alarm reads the settings it doesn't change, the camera wants them all
├── config_flow.py   # user (host, cloud_password, camera account, control_port), dhcp, reauth_confirm, reconfigure (abort wrong_camera on another MAC); options (scan_interval, onvif_events, detection_hold, motion_timeout, rtsp_transport, extra_ffmpeg_arguments, sync_recordings, recordings_days, recordings_folder) with OptionsFlowWithReload
├── diagnostics.py   # Entry, raw state and events, redacted
└── const.py / manifest.json / services.yaml / icons.json / translations/*.json / brand/
```

## Rules
- Never call pytapo from the event loop: it is synchronous, and with `hass` given it schedules its own coroutines on the loop and waits for them.
- A new getMost request read by an entity must not be in UNUSED_METHODS; put it in SLOW_METHODS if it rarely changes.
- Every request goes through `TapoClient.async_call` (the lock). Actions that must not run twice if their answer is lost (moves, presets, reboot, alarm, firmware) use `retry=False`.
- A new setting = a description: `method` from the getMost list (pytapo `getMost`), `path` into its answer, setter calling the pytapo setter, `to_raw` for the optimistic write. Add its translation key to en.json only: entity names and states are not translated (English everywhere, the other files have no "entity" section; tests/test_translations.py checks it and that the other keys are equal everywhere).
- Control login: user `admin` + Tapo account password (cloud password) for both password arguments; RTSP/ONVIF: the camera account.

## Release
Bump `version` in manifest.json and `VERSION` in const.py, add the CHANGELOG.md section; pushing to main publishes `vX.Y.Z` with `tapo_cameras.zip`.

## Tests
`pip install -r requirements_test.txt && pytest`. The library is replaced by `FakeCamera` (tests/conftest.py, state from tests/fixtures/c225.json); ONVIF is blocked by the autouse `no_onvif` fixture and faked in tests/test_events.py. CI also runs the suite on HA 2025.8.0 (minimum in hacs.json). `no_deprecated_calls` fails a test on any deprecation report naming the integration.

Hubs: the entry's coordinator is the hub's; each camera behind it has its own TapoCoordinator (`hub.children`) on a
TapoChildClient, which runs its requests in the hub's queue and session. Platforms loop over `entry.runtime_data.devices`;
a stream, ONVIF events and the clock need `coordinator.has_video` (not a hub, a chime or a camera behind a hub).
