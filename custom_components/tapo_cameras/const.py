"""Constants for Tapo Cameras."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "tapo_cameras"
VERSION: Final = "1.8.0"

CONF_CLOUD_PASSWORD: Final = "cloud_password"
CONF_CONTROL_PORT: Final = "control_port"
CONF_RTSP_TRANSPORT: Final = "rtsp_transport"
CONF_MOTION_TIMEOUT: Final = "motion_timeout"
CONF_DETECTION_HOLD: Final = "detection_hold"
CONF_ONVIF_EVENTS: Final = "onvif_events"
CONF_EXTRA_FFMPEG_ARGS: Final = "extra_ffmpeg_arguments"
CONF_SYNC_RECORDINGS: Final = "sync_recordings"
CONF_RECORDINGS_ADMIN: Final = "recordings_admin_only"
CONF_RECORDINGS_DAYS: Final = "recordings_days"
CONF_RECORDINGS_FOLDER: Final = "recordings_folder"
CONF_SYNC_CLOCK: Final = "sync_clock"

# Seconds between two looks at the camera's clock, and the difference left alone.
CLOCK_SYNC_INTERVAL: Final = 6 * 3600
CLOCK_TOLERANCE: Final = 5

# The devices without video: no camera account, their settings only.
TYPE_CHIME: Final = "SMART.TAPOCHIME"
TYPE_HUB: Final = "SMART.TAPOHUB"
# Seconds between two reads of a hub's battery camera, at least: each one may wake it up.
BATTERY_SCAN_INTERVAL: Final = 300

# Sound of a chime: its volume, and its duration in seconds when it is not played just once.
CHIME_MAX_VOLUME: Final = 15
CHIME_MIN_DURATION: Final = 5
CHIME_MAX_DURATION: Final = 30

# Recordings of the SD card: days a copy is kept, seconds between two looks for new ones, copies given up after.
DEFAULT_RECORDINGS_DAYS: Final = 7
RECORDINGS_SYNC_INTERVAL: Final = 300
RECORDINGS_SYNC_TRIES: Final = 3
# Bytes of the recordings kept after being played, seconds a list of the camera is served again.
RECORDINGS_CACHE_LIMIT: Final = 500_000_000
RECORDINGS_LIST_CACHE: Final = 30.0
# The same for the list of days once today is in it, and for the days that are over.
RECORDINGS_DAYS_CACHE: Final = 300.0
RECORDINGS_PAST_CACHE: Final = 3600.0
# How far back the recordings of a camera behind a hub are looked for: calendar years, this one included.
RECORDINGS_HUB_YEARS: Final = 3
# Seconds after which the older months are left out, three times that while nothing was found: a slow hub would keep
# the browser waiting.
RECORDINGS_HUB_BUDGET: Final = 20.0
# Seconds after its end from which a recording can be read, and the longest one believed.
RECORDING_SETTLE: Final = 65
RECORDING_MAX_LENGTH: Final = 86_400
# Played while it is copied: seconds of it there before it starts, seconds a player waits for them, and recordings
# whose segments are kept per camera.
RECORDING_LIVE_START: Final = 6.0
RECORDING_LIVE_WAIT: Final = 45.0
RECORDINGS_LIVE_KEPT: Final = 2

DEFAULT_CONTROL_PORT: Final = 443
DEFAULT_ONVIF_PORT: Final = 2020
DEFAULT_RTSP_PORT: Final = 554
DEFAULT_SCAN_INTERVAL: Final = 30
MIN_SCAN_INTERVAL: Final = 10
MAX_SCAN_INTERVAL: Final = 600
DEFAULT_MOTION_TIMEOUT: Final = 60
# Seconds a detection stays on after the camera ends it (cameras end and start again every few seconds).
DEFAULT_DETECTION_HOLD: Final = 30
DEFAULT_RTSP_TRANSPORT: Final = "tcp"
RTSP_TRANSPORTS: Final = ["tcp", "udp", "udp_multicast", "http"]
# Stream quality → RTSP path.
STREAM_PATHS: Final = {"hd": "stream1", "sd": "stream2"}
# The same for the telephoto lens of a dual-lens camera; the wide-angle one is on the usual paths.
TELEPHOTO_STREAM_PATHS: Final = {"hd": "stream6", "sd": "stream7"}
DEFAULT_STREAM_QUALITY: Final = "hd"

# Control requests: the camera account is for RTSP/ONVIF, the control API logs in as "admin"
# with the password of the Tapo account (cloud password).
CONTROL_USER: Final = "admin"

# A write is confirmed by a refresh shortly after, once the camera has applied it.
REFRESH_AFTER_WRITE: Final = 2.0
# Timeout of one request to the camera (the library has no timeout of its own on every path).
REQUEST_TIMEOUT: Final = 20.0
# Requests of the batched read this integration never uses: never asked (half of the batch).
UNUSED_METHODS: Final = frozenset(
    {
        "getAlarmPlan",
        "getAlertConfig",
        "getAlertTypeList",
        "getAllChnInfo",
        "getBatteryCapability",
        "getBatteryConfig",
        "getBatteryOperatingMode",
        "getBatteryOperatingModeParam",
        "getBatteryPowerSave",
        "getBatteryStatistic",
        "getChargingMode",
        "getChimeCtrlList",
        "getClipsConfig",
        "getClockStatus",
        "getDstRule",
        "getDualCamCapability",
        "getDualCamLinkage",
        "getFloodlightCapability",
        "getLightFrequencyCapability",
        "getLightTypeList",
        "getLinkageTargetCapability",
        "getPatrolSchedule",
        "getPirDetCapability",
        "getPirSensitivity",
        "getPowerMode",
        "getVideoCapability",
        "getWakeUpConfig",
        "readLinkageTargetSetting",
    }
)
# Requests whose answer rarely changes: asked at setup, after a change, after a new login and
# every FULL_REFRESH_INTERVAL; the other refreshes keep their last answer.
# Smart-track kinds a camera reports but refuses to change (the C840's baby tracking answers -40101)
READ_ONLY_SMART_TRACK: Final = ("baby_enabled",)

SLOW_METHODS: Final = frozenset(
    {
        "getDeviceInfo",
        "getNightVisionCapability",
        "getWhitelampCapability",
        "getDeviceIpAddress",
        "getConnectionType",
        "getSdCardStatus",
        "getPresetConfig",
        "getReboot",
        "getFirmwareAutoUpgradeConfig",
        "getAlertEventType",
        "getSmartTrackConfig",
        "getDiagnoseMode",
        "getCircularRecordingConfig",
        "getMusicList",
        "getMediaEncrypt",
        "getVideoQualities",
        "getFloodlightConfig",
        "getPirDetConfig",
        "getChildDeviceList",
        "getChimeRingPlan",
        "getHubStorage",
        "getOsd",
        "getQuickRespList",
        "getRingStatus",
        "getSirenTypeList",
        "getTimezone",
        "get_support_alarm_type_list",
    }
)
# Requests the library's batched read does not know, asked in a second batch (baby camera features, text on the image).
# A camera that lacks them refuses them at the first full refresh; they are then left out like any
# unsupported request.
EXTRA_REQUESTS: Final = {
    "getBabySleepDetectionConfig": {"baby_sleep_detection": {"name": ["detection"]}},
    "getBabyLeaveDetectionConfig": {"baby_leave_detection": {"name": ["detection"]}},
    "getSafeFenceDetectionConfig": {"safefence_detection": {"name": ["detection"]}},
    "getCaregiverDetectionConfig": {"caregiver_detection": {"name": ["detection"]}},
    "getFacecoverDetectionConfig": {"facecover_detection": {"name": ["detection"]}},
    "getMusicList": {"music": {"get_music_list": {}}},
    "getOsd": {"OSD": {"name": ["logo", "date", "week", "font"], "table": ["label_info"]}},
}
FULL_REFRESH_INTERVAL: Final = timedelta(minutes=10)
# An answer that failed this time is replaced by the last good one for at most this long
# (requests refused in privacy mode, a busy camera): entities don't flap to unavailable.
STALE_ANSWER_LIMIT: Final = timedelta(minutes=10)

# Snapshots: a still taken less than this long ago is served again, and one ffmpeg at a time
# per camera (each one opens an RTSP session, the camera allows two).
SNAPSHOT_CACHE: Final = 5.0

# Login is rate limited by the camera: after a failure, wait before connecting again.
RECONNECT_BACKOFF: Final = (10, 30, 60, 120, 300)

# ONVIF pull point events.
ONVIF_PULL_TIMEOUT: Final = timedelta(seconds=20)
ONVIF_MESSAGE_LIMIT: Final = 100
# Seconds over ONVIF_PULL_TIMEOUT after which a pull without answer is a dead connection.
ONVIF_PULL_GRACE: Final = 15
# Minimum seconds between two pulls that came back empty at once.
ONVIF_MIN_PULL_INTERVAL: Final = 1.0
ONVIF_RETRY_BACKOFF: Final = (5, 15, 30, 60, 120, 300)
# A pull the camera cuts (Tapo firmwares close the connection of a long pull instead of answering it
# empty) is pulled again on the same subscription, up to this many times in a row.
ONVIF_PULL_RETRIES: Final = 3
# A long pull the camera cuts at its end is shortened, down to this.
ONVIF_MIN_PULL_TIMEOUT: Final = 5.0
ONVIF_SUBSCRIPTION_TTL: Final = timedelta(minutes=10)
# A subscription that answered but ended sooner than this is short-lived: after two in a row, the
# next ones wait (ONVIF_RETRY_BACKOFF) instead of subscribing again at once.
ONVIF_MIN_SUBSCRIPTION_LIFE: Final = 60.0

# Sound detections, which the cameras don't send through ONVIF: seconds between two looks, after a
# failure or a refusal, and the part of the camera's list looked at around its clock.
SOUNDS_POLL_INTERVAL: Final = 5.0
SOUNDS_RETRY_INTERVAL: Final = 60.0
# Failures in a row asked again at the normal pace (a busy camera answers -40214), before waiting longer.
SOUNDS_QUICK_RETRIES: Final = 3
SOUNDS_WINDOW: Final = 120
# Seconds a sound detection stays on at least: the camera gives its time, not its end.
SOUNDS_MIN_HOLD: Final = 10

EVENT_TAPO: Final = f"{DOMAIN}_event"

SERVICE_PTZ: Final = "ptz"
SERVICE_SAVE_PRESET: Final = "save_preset"
SERVICE_DELETE_PRESET: Final = "delete_preset"
SERVICE_GO_TO_PRESET: Final = "go_to_preset"

ATTR_PAN: Final = "pan"
ATTR_TILT: Final = "tilt"
ATTR_PRESET: Final = "preset"
ATTR_NAME: Final = "name"

DEFAULT_MOVE_ANGLE: Final = 15
