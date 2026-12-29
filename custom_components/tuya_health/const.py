"""Constants for the Tuya Health integration."""

from __future__ import annotations

DOMAIN = "tuya_health"

PLATFORMS = ["binary_sensor", "sensor"]

# Supported Tuya integrations (their HA domains)
PROVIDER_LOCALTUYA = "localtuya"  # rospogrigio/localtuya and xZetsubou/hass-localtuya
PROVIDER_TUYA_LOCAL = "tuya_local"  # make-all/tuya-local
PROVIDER_XTEND_TUYA = "xtend_tuya"  # azerty9971/xtend_tuya
PROVIDER_TUYA = "tuya"  # official Home Assistant integration (cloud)
PROVIDER_TUYA_ROOM_VACUUM = "tuya_room_vacuum"  # rascalhia/ha-tuya-room-vacuum (local)

PROVIDERS = [
    PROVIDER_LOCALTUYA,
    PROVIDER_TUYA_LOCAL,
    PROVIDER_XTEND_TUYA,
    PROVIDER_TUYA,
    PROVIDER_TUYA_ROOM_VACUUM,
]

PROVIDER_NAMES = {
    "localtuya": "LocalTuya",
    "tuya_local": "Tuya Local",
    "xtend_tuya": "Xtend Tuya",
    "tuya": "Tuya (official)",
    "tuya_room_vacuum": "Tuya Room Vacuum",
}

# Options
CONF_PROVIDERS = "providers"
CONF_BROADCAST_TIMEOUT = (
    "broadcast_timeout"  # minutes without broadcast = gone from LAN
)
CONF_GRACE_PERIOD = "grace_period"  # minutes unavailable before it is a problem
CONF_EXCLUDED = "excluded_devices"
CONF_BATTERY_DEVICES = "battery_devices"  # force battery mode on these devices
CONF_CONTACT_SENSOR = (
    "last_contact_sensor"  # create the "Last contact" timestamp sensors
)
CONF_CONTACT_INTERVAL = "contact_interval"  # minutes between "last contact" updates
CONF_BATTERY_TIMEOUT = "battery_timeout"  # hours without any report for battery devices

DEFAULT_BROADCAST_TIMEOUT = 10
DEFAULT_GRACE_PERIOD = 3
DEFAULT_BATTERY_TIMEOUT = 24
DEFAULT_CONTACT_INTERVAL = 15
DEFAULT_CONTACT_SENSOR = False

UPDATE_INTERVAL_SECONDS = 30

# Tuya UDP broadcast ports
UDP_PORT_PLAIN = 6666  # protocol 3.1 (plain JSON)
UDP_PORT_ENCRYPTED = 6667  # 3.3 / 3.4 (AES-ECB with a fixed key)
UDP_PORT_V35 = 7000  # 3.5 (AES-GCM)

# Public key used by EVERY Tuya device to encrypt its UDP broadcast.
# Not a secret: it is the same one used by tinytuya and LocalTuya.
UDP_KEY_SEED = b"yGAdlopoPVldABfn"

# Diagnoses (enum sensor values)
DIAG_OK = "ok"
DIAG_STARTING = "starting"
DIAG_OFFLINE = "offline"
DIAG_IP_CHANGED = "ip_changed"
DIAG_KEY_OR_PROTOCOL = "key_or_protocol"
DIAG_CLOUD_UNREACHABLE = "cloud_unreachable"
DIAG_NO_ENTITIES = "no_entities"
DIAG_SLEEPING = "sleeping"  # battery device dozing, within its timeout
DIAG_STALE = "stale"  # battery device silent for longer than its timeout

DIAGNOSES = [
    DIAG_OK,
    DIAG_STARTING,
    DIAG_OFFLINE,
    DIAG_IP_CHANGED,
    DIAG_KEY_OR_PROTOCOL,
    DIAG_CLOUD_UNREACHABLE,
    DIAG_NO_ENTITIES,
    DIAG_SLEEPING,
    DIAG_STALE,
]

PROBLEM_DIAGNOSES = {
    DIAG_OFFLINE,
    DIAG_IP_CHANGED,
    DIAG_KEY_OR_PROTOCOL,
    DIAG_CLOUD_UNREACHABLE,
    DIAG_NO_ENTITIES,
    DIAG_STALE,
}

# Right after an integration loads, Home Assistant writes every entity again
# with its cached value. During this time only a changed value is a real report.
LOAD_SETTLE_SECONDS = 120

# A broadcast only proves that a lost device is still on the LAN if it came
# clearly after the loss: the last one before being unplugged is recent too.
ALIVE_MARGIN_SECONDS = 60

# How long a device must refuse the local connection before a repair issue
ISSUE_DELAY_SECONDS = 15 * 60

STORAGE_VERSION = 1
SAVE_INTERVAL_SECONDS = 15 * 60
STORAGE_KEY = f"{DOMAIN}.last_contact"
