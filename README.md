# ha-tapo

<!-- ha-marketplace:exclude-start -->
[![Marketplace](https://img.shields.io/badge/Marketplace-Custom-41BDF5.svg)](https://www.home-assistant.io/integrations/marketplace/)
[![Marketplace Validation](https://github.com/juju35/ha-tapo/actions/workflows/hacs.yml/badge.svg)](https://github.com/juju35/ha-tapo/actions/workflows/hacs.yml)
[![Validate](https://github.com/juju35/ha-tapo/actions/workflows/validate.yml/badge.svg)](https://github.com/juju35/ha-tapo/actions/workflows/validate.yml)
[![Lint](https://github.com/juju35/ha-tapo/actions/workflows/lint.yml/badge.svg)](https://github.com/juju35/ha-tapo/actions/workflows/lint.yml)
[![Release](https://img.shields.io/github/v/release/juju35/ha-tapo)](https://github.com/juju35/ha-tapo/releases/latest)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://github.com/juju35/ha-tapo/blob/main/LICENSE)
[![Buy Me a Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-FFDD00?logo=buymeacoffee&logoColor=black)](https://buymeacoffee.com/julienstep9)
<!-- ha-marketplace:exclude-end -->

<p align="center"><img src="https://raw.githubusercontent.com/juju35/ha-tapo/main/custom_components/tapo_cameras/brand/icon.png" alt="Tapo Cameras" width="120"></p>

<p align="center">💛 <b>Free and open source.</b> Support my work with a coffee or a <a href="https://github.com/juju35/ha-tapo">star on GitHub ⭐</a><br>
<a href="https://buymeacoffee.com/julienstep9"><img src="https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png" alt="Buy Me a Coffee" height="36"></a></p>

<p align="center">
  <a href="https://www.tapo.com/"><img src="https://raw.githubusercontent.com/juju35/ha-tapo/main/images/tapo.svg" alt="Tapo" height="36"></a>
</p>

Home Assistant integration for TP-Link Tapo cameras, fully local: live stream, privacy mode, pan/tilt and presets, detection settings, and motion, person, vehicle, pet… sensors that exist from the start and come back on their own after a camera reboot.

[![Open your Home Assistant instance and open a repository inside the Marketplace.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=juju35&repository=ha-tapo&category=integration)

## Features

- **One camera entity** per camera, with a **Stream quality** select (HD or SD) that switches the running stream; turning the camera off turns privacy mode on
- **Dual-lens cameras** (C840, C246D…): the telephoto lens has a camera entity of its own, next to the wide-angle one, so both can be watched together; privacy mode, stream quality and pan/tilt are shared
- **Talk through the camera** (Home Assistant 2026.11 or newer): the live view gets a microphone button on the cameras that have a speaker, see [Talking through a camera](#talking-through-a-camera)
- **Privacy mode shown**: the camera displays a large crossed-out camera instead of a black or frozen picture, and its live stream stops until privacy mode is turned off
- **Detection sensors created at setup**, for every detection the camera supports (motion, person, vehicle, pet, line crossing, tamper, baby crying, barking, meowing, glass break, package), before any event happens; a detection the camera reports and this integration doesn't know yet gets a sensor too
- **Events that survive reboots**: the camera's ONVIF event subscription is renewed before it expires and created again, with a backoff, when the camera drops it; a pull the camera cuts is pulled again (and shortened if the camera doesn't hold long pulls), and a lost subscription is replaced at once, so the sensors only turn unavailable when the camera can't be reached; a **Detection events** sensor shows whether the subscription is up
- **Steady detections**: a detection stays on 30 s (configurable) after the camera ends it, so a movement is one detection and one event instead of an on/off every few seconds
- **Safety timeout**: a detection still on after 60 s without news (configurable) is switched off, for firmwares that never send the end of an event
- **One request at a time** per camera: Tapo firmwares drop the session when two requests arrive together, so polling and changes share a queue
- **One light request per refresh**: the settings are read with a single batched request, without the half of it this integration never uses; capabilities, network, SD card and presets are read every 10 minutes, after a change and after a new login only, and so are the requests the camera does not support
- **No flapping**: a setting the camera refuses for a moment (privacy mode, busy camera) keeps its last value for up to 10 minutes instead of turning its entity unavailable
- **Snapshots shared**: one FFmpeg at a time per camera, a still reused for 5 s, and stills taken from the running stream when there is one, so dashboards don't use up the camera's two RTSP sessions
- **Dead event connections detected**: a pull without any answer 15 s past its timeout restarts the subscription; an empty answer arriving at once is not pulled again for a second
- **Changes shown at once**, then confirmed by a refresh 2 s later; several changes in a row (sliders, moves) end in one refresh
- **No login storms**: after a failed login the integration waits (10 s, 30 s… up to 5 min) instead of hitting a camera that locks itself after too many attempts; a wrong password opens the **re-authentication** flow
- **Entities follow what the camera answers**: an unsupported setting gets no entity
- **Recordings of the SD card** in Home Assistant's media browser, by camera and by day, played without the Tapo app: a recording is copied from the camera when it is played (about ten times faster than it was filmed), or, with **Keep a copy of the recordings**, every one as it comes, in a folder per day kept for the number of days you choose. [Camera](https://github.com/juju35/ha-camera) shows them on a timeline, with nothing to configure
- Switches: privacy mode, face cover detection (baby cameras), status LED, notifications, rich notifications, audio recording, microphone mute, noise cancelling, lens distortion correction, flip, auto track, smart track per target, privacy zones, recording to SD card, loop recording, line crossing detection, scheduled reboot, automatic firmware upgrade, automatic alarm, media encryption, HDR, floodlight on detection, PIR detection, date, day of the week and logo on the image, doorbell sound and chime ring, diagnose mode, and which detections trigger the alarm (disabled by default)
- Selects: motion, person, vehicle, pet, package, baby crying, barking, meowing, glass break, tamper, baby sleep, baby leave, safe fence and caregiver detection (off / low / normal / high), night vision, day/night mode, light frequency, alarm mode (sound, light, both) and volume, presets, stream quality, quick response (doorbells), time zone (disabled by default)
- Numbers: speaker and microphone volume, motion sensitivity, spotlight intensity and duration, floodlight intensity, alarm duration, step of the move buttons
- Text on the image: 15 characters of your own, empty to hide it
- Buttons: set the clock, reboot, move up / down / left / right, patrol horizontally / vertically and stop, calibrate, format SD card (disabled by default)
- Siren (the camera's alarm), spotlight and floodlight lights (only on cameras that have one), night light with brightness on baby cameras (C840), firmware update entity
- Sensors: battery (cameras on battery), Wi-Fi signal, SD card status, free space and size; Wi-Fi network, connection type and IP address (disabled by default)
- Actions to pan/tilt by an angle and to go to, save or delete a preset
- **Chimes** (D100C): play a sound on demand, at the volume and for the duration you choose, and set the ring, sound, volume and duration of each paired doorbell
- **Hubs** (H200, H500): siren with its sound, volume and duration, and every camera behind the hub as a device of its own (settings, battery, recordings)
- **Clock kept right** (option), for the cameras without internet: Home Assistant's time is given to the camera when it drifts, then read back
- **DHCP discovery**, and a camera that changes address is followed by its MAC address
- **Reconfigure** (address, accounts) without removing the camera
- **Diagnostics** with personal data redacted
- English, French, German, Spanish, Italian, Dutch, Portuguese (European and Brazilian), Polish, Serbian (Cyrillic and Latin), Romanian, Danish, Swedish, Bulgarian, Russian, Ukrainian, Hungarian, Slovak, Czech, Slovenian, Latvian and Greek

## Screenshots

Tapo cameras shown by [Camera](https://github.com/juju35/ha-camera): live streams, the **HD / SD** switch driving each camera's stream quality, the privacy switch and the pan and tilt buttons, all found on each camera's device.

| Light | Dark |
|---|---|
| <img src="https://raw.githubusercontent.com/juju35/ha-camera/main/screenshots/card-ptz.png" alt="Tapo cameras in the Camera card" width="400"> | <img src="https://raw.githubusercontent.com/juju35/ha-camera/main/screenshots/card-ptz-dark.png" alt="Tapo cameras in the Camera card, dark theme" width="400"> |

## Prerequisites

- Home Assistant 2025.8 or newer
- In the Tapo app: **Third-Party Compatibility** turned on (under **Me**), and a **camera account** created in the camera's **Advanced Settings → Camera Account**
- From Home Assistant, the camera must be reachable on ports **443** (settings), **554** (RTSP stream), **2020** (ONVIF events) and **8800** (recordings, talking). These are local ports: never forward them on your router
- Use only one integration per camera: the camera accepts few simultaneous connections

<!-- ha-marketplace:exclude-start -->
## Installation

### Via the Marketplace (recommended)

Click the button below to add the repository directly:

[![Add to the Marketplace](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=juju35&repository=ha-tapo&category=integration)

Then click **Install** and restart Home Assistant.

Or manually:

1. Open **Settings → Marketplace → Add from link** (top right; this needs a GitHub account connected)
2. Add `https://github.com/juju35/ha-tapo` — Type: **Integration**
3. Open **Tapo Cameras** and click **Install**
4. Restart Home Assistant

### Manual

Copy `custom_components/tapo_cameras/` to `/config/custom_components/tapo_cameras/`, then restart Home Assistant.
<!-- ha-marketplace:exclude-end -->

## Configuration

**Settings → Devices & services → Add integration → Tapo Cameras**, or accept the discovered camera.

| Field | Description |
|---|---|
| Host | IP address of the camera (give it a fixed address in your router) |
| Tapo account password | Password of the TP-Link account the camera is added to: used for the settings |
| Camera account username / password | The camera account created in the app: used for the stream and the detection events. Left empty for a hub or a chime |
| Control port | 443 for cameras and doorbells |

### Options

| Option | Default | Description |
|---|---|---|
| Refresh interval | 30 s | How often the settings are read. Detections are pushed by the camera, whatever this interval |
| Detection events | on | Detection sensors from the camera's ONVIF events |
| Detection hold time | 30 s | A detection stays on this long after the camera ends it (cameras end and start again every few seconds while something moves); 0 to follow the camera |
| Detection safety timeout | 60 s | A detection without news for this long is switched off; 0 to wait for the camera |
| RTSP transport | TCP | TCP, UDP, UDP multicast or HTTP |
| Extra FFmpeg arguments | — | Added to the FFmpeg command that takes snapshots |
| Keep the clock right | off | Looks at the camera's clock every 6 hours, and gives it Home Assistant's time when it is more than 5 s off. For cameras without internet: the others have a time server |
| Recordings for administrators only | off | The other users don't see the recordings of this camera in the media browser, and can't play them. Automations still can |
| Keep a copy of the recordings | off | Copies every recording of the SD card to Home Assistant as it comes (looked for every 5 minutes). Off: a recording is copied when it is played |
| Days of recordings kept | 7 | Older copies are deleted; the SD card is never touched |
| Folder of the recordings | — | Absolute path, in a media folder or in `allowlist_external_dirs`. Empty: `tapo_cameras` in Home Assistant's media folder |

### Recordings

**Media → Tapo Cameras** lists the cameras with an SD card, their days and their recordings, on Home Assistant's clock. The camera sends one recording at a time: from here, the first play waits for the whole copy, a few seconds for a one-minute recording. [Camera](https://github.com/juju35/ha-camera) 4.37.0 or newer plays it while it is copied. Without the copy option, the recordings played stay in a temporary folder, up to 500 MB, the ones used least recently dropped first.

**For administrators only**: the option is set on each camera. The copies are not covered when they are in a media folder, which Home Assistant shows to every user: with both options, choose a folder outside of it, allowed in `allowlist_external_dirs`.

The copies are plain files, `<folder>/<camera>/2026-12-23/10-15-00_10-16-02.mp4`: a minute of HD video takes about 10 to 20 MB, so mind the disk space with continuous recording. Behind a hub, the hub's name comes first: `<folder>/<hub>_<camera>/…`. Playing a recording does not put it there: only the copy option does. A recording in progress shows about a minute after it ends.

### Talking through a camera

1. Turn on **Settings → System → Labs → Two-way audio** (a preview feature of Home Assistant 2026.11)
2. Open the camera's live view, over HTTPS in a browser (browsers keep the microphone off otherwise)
3. Press the microphone button and talk

It needs the go2rtc that comes with Home Assistant, running on the same machine: with a go2rtc elsewhere, there is no button. One person talks at a time per camera. The speaker opens when the microphone is turned on or a voice comes in, and is given back after 2 s without one.

### Hubs and chimes

Added like a camera, with their own address and the Tapo account password only. The cameras behind a hub come with it: don't add them again. They have no RTSP stream, so no camera entity and no detection events; the battery ones are read every 5 minutes, and one that doesn't answer when Home Assistant starts is looked for again every 10 minutes. Their recordings on the hub's SD card are looked for month by month, over the last three calendar years: when the hub is slow, the oldest months may be missing from the list; the cameras are in the media browser unless the hub says that its slot is empty. The hub's sensors and buttons are left to other integrations.

A chime's **Play** button uses the sound, volume and duration set next to it. A duration of 0 plays the sound once; otherwise it lasts from 5 to 30 s.

## Entities

The camera entity is named after the camera; the others are named after what they control (`switch.living_room_privacy_mode`, `binary_sensor.living_room_person`…).

| Entity | Notes |
|---|---|
| `camera.<name>` | Stream in the quality of `select.<name>_stream_quality`; turn on/off = privacy mode; in privacy mode, no live stream and a crossed-out camera as picture; attributes `stream_quality`, `privacy_mode` |
| `camera.<name>_telephoto` | Telephoto lens of a dual-lens camera, with the same quality, privacy mode and actions; `camera.<name>` is the wide-angle lens |
| `binary_sensor.<name>_motion`, `_person`, `_vehicle`… | From the event subscription; unavailable only while it is down; attribute `last_change` |
| `binary_sensor.<name>_detection_events` | Subscription state; attributes `last_error`, `messages` |
| `select.<name>_<type>_detection` | `off`, `low`, `normal`, `high` |
| `select.<name>_preset` | Moves to the chosen preset; the state stays unknown (the camera has no current preset) |
| `select.<name>_quick_response` | Plays the chosen answer on the doorbell; the state stays unknown |
| `text.<name>_text_on_the_image` | Empty: not shown |
| `number.<name>_move_step` | Degrees of the move buttons (15 by default), kept by Home Assistant |

### Event `tapo_cameras_event`

Fired when a detection starts:

```yaml
trigger:
  - trigger: event
    event_type: tapo_cameras_event
    event_data:
      type: person
action:
  - action: notify.mobile_app_phone
    data:
      message: "Someone at {{ trigger.event.data.host }}"
```

Data: `device_id`, `host`, `type` (`motion`, `person`, `vehicle`, `pet`, `line_crossing`, `tamper`, `baby_cry`, `bark`, `meow`, `glass_break`, `package`, `area_intrusion`, or the name the camera gives a new kind of detection).

### Actions

All target a camera entity.

```yaml
action: tapo_cameras.ptz
target:
  entity_id: camera.living_room
data:
  pan: 30     # degrees to the right, negative to the left
  tilt: -10   # degrees up, negative down
```

```yaml
action: tapo_cameras.go_to_preset   # also save_preset (field: name) and delete_preset
target:
  entity_id: camera.living_room
data:
  preset: Door   # name or ID
```

## How it works

- Settings: the camera's local API on port 443, signed in as `admin` with the Tapo account password (the camera's own rule), through the `pytapo` library. Every refresh is one batched request (unused requests left out, slow and unsupported ones every 10 minutes); every call goes through one queue per camera, run in the executor; a request that timed out is not retried at once, as it may still be running
- Stream: RTSP on port 554 with the camera account (`stream1` = HD, `stream2` = SD; `stream6` and `stream7` for the telephoto lens of a dual-lens camera). Snapshots are taken from the running stream when there is one, so they don't use one of the camera's two stream slots
- Talking: Tapo cameras take no sound over RTSP. While two-way audio is turned on, the live view goes through a small relay inside Home Assistant, on `127.0.0.1` only: it passes the stream on without decoding it, announces a microphone channel in it, and sends the voice to the camera over port 8800 with the Tapo account password
- Recordings: listed through the local API, then copied over port 8800 with the Tapo account password, one at a time per camera, and turned into MP4 with FFmpeg without re-encoding the video; for a player that asks for it, into HLS segments too as they come
- Detections: ONVIF pull point on port 2020 with the camera account, pulled every 20 s at most (the camera answers as soon as something happens), subscription renewed before it expires
- Sound detections (baby crying, barking, meowing, glass break): the cameras don't send them through ONVIF, so the local API is asked every 5 s, while at least one of them is turned on, for the latest detections listed on the SD card and for the last alarm. **Without an SD card they may not be detected**: the C840 calls every last alarm "motion", so its baby crying sensor needs a card

## Development

```bash
pip install -r requirements_test.txt && pytest
pre-commit run --all-files
```

### Releasing

1. Bump the version in `custom_components/tapo_cameras/manifest.json` and `const.py` (`VERSION`)
2. Add a `## <version>` section at the top of [CHANGELOG.md](https://github.com/juju35/ha-tapo/blob/main/CHANGELOG.md)
3. Merge to `main`, then run the **Release** workflow by hand (`gh workflow run release.yml`): it creates the tag and the GitHub release with the changelog section as notes

## Translations

The configuration, options, actions and error messages follow the language of Home Assistant. Entity names (and select states) stay in English in every language, so that names and entity IDs are the same everywhere. Currently supported:

| Language | Code |
|---|---|
| English | `en` |
| Français | `fr` |
| Deutsch | `de` |
| Español | `es` |
| Italiano | `it` |
| Nederlands | `nl` |
| Português | `pt` |
| Português (Brasil) | `pt-BR` |
| Polski | `pl` |
| Română | `ro` |
| Dansk | `da` |
| Svenska | `sv` |
| Български | `bg` |
| Русский | `ru` |
| Українська | `uk` |
| Magyar | `hu` |
| Slovenčina | `sk` |
| Čeština | `cs` |
| Slovenščina | `sl` |
| Latviešu | `lv` |
| Ελληνικά | `el` |
| Српски | `sr` |
| Srpski (latinica) | `sr-Latn` |

Contributions for additional languages are welcome!

## License

[MIT](https://github.com/juju35/ha-tapo/blob/main/LICENSE)

## Support

If you find this project useful, you can support its development:

<a href="https://buymeacoffee.com/julienstep9"><img src="https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png" alt="Buy Me a Coffee" height="50"></a>
