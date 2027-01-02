# Changelog

## 1.8.2 - 2027-01-02

### Maintenance
- Documentation and development tools updated; nothing changes in the integration.

## 1.8.1 - 2026-12-30

### Fixes
- **Playing while copying**: when FFmpeg stops on the way, the player is told at once and takes the whole recording, and the log no longer fills up.
- **Playing while copying, behind a hub** that never says it sent the recording whole: it plays to its end, instead of starting again from the copy.

## 1.8.0 - 2026-12-30

### Features
- **Recordings played while they are copied** from the camera, instead of once they are whole: with [ha-camera](https://github.com/juju35/ha-camera) 4.37.0 or newer. The media browser still waits for the whole copy. When the camera stops sending on the way, the recording plays once it is whole, as before.

### Performance
- **Recordings listed faster**: the days that are over are asked to the camera once an hour instead of every 30 seconds, and the list of days every 5 minutes once today is in it. Going back to a day already seen no longer waits for the camera.
- **Recordings played sooner**: a recording the camera already listed is copied right away, without listing its day again first.

## 1.7.3 - 2026-12-29

### Fixes
- **Recordings of the cameras behind a hub** (H200, H500): their days are now looked for one month at a time instead of one year, because a hub may give up on a year too. When the hub is slow, the oldest months are left out rather than kept waiting for (#48).
- **Recordings that can't be listed**: the reason is now a warning in the log, without turning on debug logging, and an answer that never came is told as such in the media browser.

## 1.7.2 - 2026-12-28

### Fixes
- **Cameras behind a hub missing from the media browser**: a hub that refuses to tell its storage, like an H200 on firmware 1.7.7, was taken for one without an SD card. Its cameras are now listed, and left out only when the hub says that its slot is empty (#48).
- **Recordings that can't be listed**: the reason is written in the debug log.

## 1.7.1 - 2026-12-28

### Fixes
- **Recordings of the cameras behind a hub** (H200, H500): their days are looked for one year at a time, over the last three years, because the hub gives up on a longer search; and they are copied with the request the recent hub firmwares expect (#48).

## 1.7.0 - 2026-12-27

### Features
- **Dual-lens cameras** (C840, C246D and the other wired C2xxD / C5xxD): the telephoto lens gets its own camera entity, `camera.<name>_telephoto`, next to the wide-angle one. Stream quality, privacy mode and pan/tilt are shared by both.
- **Talk through the camera** from Home Assistant's live view, on the cameras with a speaker: needs Home Assistant 2026.11 or newer and its preview feature **Settings → System → Labs → Two-way audio**. The video is not re-encoded.

## 1.6.5 - 2026-12-25

### Fixes
- **Recordings in H.265 played with their sound but no picture** in Safari and the iOS app: the MP4 files now name this format the way Apple devices expect it. The recordings already copied are put right when they are played.

## 1.6.4 - 2026-12-25

### Fixes
- **Baby crying while someone is in the room**: the camera gathers detections close to each other in one entry, which may be called "person"; the crying in it is now seen too.
- **Baby crying told later than needed**: when the camera is too busy to answer, it is asked again after 5 seconds instead of a minute.
- **Documentation**: the C840 needs an SD card for its baby crying sensor; without one, it calls every alarm "motion".

## 1.6.3 - 2026-12-25

### Fixes
- **Baby crying never detected**, nor barking, meowing and glass break: the cameras don't send these sounds as ONVIF events, the only source of the sensors so far. While one of them is turned on, the camera is now asked every 5 seconds for its last alarm and, with an SD card, for its latest detections.
- **Diagnostics**: what the camera answers about its sound detections, with the types of alarm it reported.

## 1.6.2 - 2026-12-25

### Features
- **Recordings for administrators only** (option of each camera, off by default): the other users don't see its recordings in the media browser, nor in ha-camera, and can't play them.

### Fixes
- **Recordings**: a camera without an SD card is no longer listed in the media browser, nor in the Recordings tab of [ha-camera](https://github.com/juju35/ha-camera). It has an empty slot, reported as an *offline* card, and opening it only gave the error `STORAGE_NOT_EXIST`. It is listed again once a card is in.

## 1.6.1 - 2026-12-23

### Fixes
- **Security**: only the recordings the camera lists can be played. Any signed-in user could ask for a made-up one, up to 24 hours long, and fill the disk.
- **Security**: the recordings kept after being played are in a folder only Home Assistant can read; on a shared machine, its other accounts could read them.

## 1.6.0 - 2026-12-23

### Features
- **Recordings of the SD card** in the media browser, by camera and by day: a recording is copied from the camera when it is played, fast and with its sound, then served from Home Assistant.
- **Keep a copy of the recordings** (option, off by default): every recording is copied as it comes, in a folder per day, and kept for the number of days you choose. The SD card is never touched.
- **Automatic alarm**: a switch for the alarm itself, its mode (sound, light, both), volume and duration.
- **Patrol** buttons on pan/tilt cameras: horizontally, vertically, stop.
- For the cameras that have them: media encryption, HDR, floodlight on detection and PIR detection switches, floodlight intensity, spotlight duration, battery level.
- **Text on the image**: a text of your own, and switches for the date, the day of the week and the logo.
- **Doorbells**: a **Quick response** select that plays a recorded answer, and switches for the doorbell's sound and its chime.
- **Chimes** (D100C): a sound played on demand (sound, volume, duration), and for each paired doorbell its ring, sound, volume and duration.
- **Hubs** (H200, H500): the siren with its sound, volume and duration, and each camera behind the hub as a device of its own, with its settings, battery and recordings (no live video: these cameras have no RTSP stream).
- **Clock**: a button that gives the camera Home Assistant's time, an option that keeps it right (off by default), and its time zone (disabled by default).
- The camera account is no longer asked for a hub or a chime.

### Fixes
- The next major version of the ONVIF library waits for a version of the integration tested with it.

## 1.5.0 - 2026-12-13

### Features
- New icon, in the shared style of the ha-* integrations: a rounded tile in the colour of its family, a white pictogram that says what it does and a round badge for the detail (mdi:webcam + mdi:wifi).

## 1.4.2 - 2026-12-09

### Fixes
- **Entity names stay in English**: the restart button, the signal strength sensor and the firmware update were named after their device class, in Home Assistant's language (e.g. "Redémarrer", "Force du signal" in French). They are now `Restart`, `Signal strength` and `Firmware` in every language, like the other entities. Existing entity IDs are kept.

## 1.4.1 - 2026-12-08

### Fixes
- **No baby tracking switch on the C840**: the camera reports its baby tracking setting but refuses every change to it (error -40101), so the `Smart track baby_enabled` switch is no longer created, and the one an earlier version created is removed. The other tracking switches and auto track are unchanged.

## 1.4.0 - 2026-12-08

### Features
- **Baby cameras (Tapo C840)**: the night light becomes a `light` entity, with on/off and brightness; its type, auto-off timeout and remaining time are attributes. A camera whose batched answer breaks on the night light request gets it again without it.
- **Baby detections** of the C840: baby sleep, baby leave, safe fence and caregiver detection selects (off / low / normal / high), and a face cover detection switch. Cameras without them get no new entity.

### Fixes
- **No spotlight on cameras without a white lamp**: a camera answering the white lamp requests with an intensity range of 0 (the C840, the C225 v2) no longer gets a `Spotlight` light nor a `Spotlight intensity` number.
- **Diagnostics**: the camera name kept by the system settings (`dev_alias`) and the DNS servers are now redacted.

## 1.3.5 - 2026-12-03

### Fixes
- **Quieter logs for an unreachable camera**: on Home Assistant 2026.12 and later, a camera that does not answer is reported with `UpdateFailedUnreachable`, which Home Assistant logs at info level instead of as an error. Older versions behave as before.

## 1.3.4 - 2026-12-01

### Fixes
- **Detection sensors flapping between off and unavailable every few seconds** (#23): a camera that accepts the event subscription but fails every pull made the sensors available at each new subscription, then unavailable again, and was subscribed to again every 5 s without end. After such a subscription the sensors now stay unavailable until a pull is answered, the retries wait longer each time (5 s, 15 s, 30 s… up to 5 min), and the camera's error is logged as a warning on the third try and shown on the *Event subscription* sensor.
- **Event subscriptions renewed in a loop**: a camera that answers one pull of each subscription then drops it was subscribed to again at once, endlessly. From the second short-lived subscription in a row (under 60 s), the next one waits longer each time (5 s, 15 s… up to 5 min), the sensors staying available.

## 1.3.3 - 2026-11-22

### Maintenance
- README: a Screenshots section showing what the integration brings to Camera, light and dark (the showcase site shows them too).

## 1.3.2 - 2026-11-20

### Fixes
- **Diagnostics**: the last ONVIF event error is the library's own text, which can carry the camera's address; it is now redacted like the host of the entry.

## 1.3.1 (2026-11-14)

### Improvements
- New integration icon: the Tapo wordmark under a PTZ camera on a Tapo-blue tile, with a pan/tilt badge, in the same style as the other integrations (source in `brand/icon.svg`).

## 1.3.0 (2026-11-11)

### Improvements
- New option **Detection hold time** (30 s by default): a detection stays on this long after the camera ends it, and a new start in the meantime continues it. Tapo cameras end a detection and start it again every one to four seconds while something moves, so the sensors switched off and on as often and every start fired a `tapo_cameras_event`; now one movement is one detection and one event. 0 follows the camera as before.

## 1.2.2 (2026-11-11)

### Fixes
- Detection sensors flapping between off and unavailable every 20 s or so: Tapo firmwares cut the connection of a long event pull instead of answering it empty (`Server disconnected`), and each cut made a new subscription, the sensors unavailable meanwhile. A cut pull is pulled again on the same subscription (up to 3 times in a row), a pull cut at the end of its wait is shortened (20 s, then 10 s, down to 5 s), and a subscription that worked is replaced at once without the sensors turning unavailable: they only do when no new subscription can be made.

## 1.2.1 (2026-11-11)

### Fixes
- Detection sensors unavailable since 1.1.1: the ONVIF client was built in the executor, where its HTTP sessions find no event loop (`events unavailable (no running event loop)`), so the subscription never came up. Only its import runs in the executor now; the client is built in the event loop.

## 1.2.0 (2026-11-11)

### Improvements
- Lighter refreshes: the requests a camera does not support (floodlight, siren, white lamp… depending on the model), refused at a full refresh and never answered before, are left out of the refreshes in between and asked again every 10 minutes. The camera has less to process while it streams. Diagnostics list them under `unsupported`.

## 1.1.1 (2026-11-11)

- Detection events: the ONVIF client is loaded and built outside Home Assistant's event loop, which no longer reports blocking calls (package metadata, WSDL files, certificates) at startup

## 1.1.0 (2026-11-11)

- Privacy mode: the camera shows a large crossed-out camera instead of a black or frozen picture; the live stream stops and comes back when privacy mode is turned off. The camera entity stays on, with a `privacy_mode` attribute
- Entity names (and select states) are no longer translated: English in every language, so names and entity IDs don't depend on the language of Home Assistant. Configuration, options, actions and errors stay translated
- Stills taken from the running stream only when the stream integration is loaded; otherwise one shared FFmpeg snapshot

## 1.0.0 (2026-11-11)

First release.

- One camera entity per camera, with a stream quality select (HD or SD) that switches the running stream; on/off is the privacy mode
- Detection sensors (motion, person, vehicle, pet, line crossing, tamper, baby crying, barking, meowing, glass break, package) created at setup from what the camera supports, fed by an ONVIF event subscription that is renewed and recreated on its own, with a safety timeout and a `tapo_cameras_event` event
- One request at a time per camera and one light batched request per refresh (unused requests left out, slow ones every 10 minutes); last good answer kept for 10 minutes when a request fails; changes shown at once and confirmed by a debounced refresh; backoff after a failed login, re-authentication on a wrong password
- Snapshots: one FFmpeg at a time per camera, stills reused for 5 s; dead ONVIF connections detected
- Switches, selects, numbers, buttons, siren, lights, sensors and firmware update entity for the camera's settings
- Pan/tilt and preset actions, DHCP discovery, reconfigure, diagnostics
- 23 languages
