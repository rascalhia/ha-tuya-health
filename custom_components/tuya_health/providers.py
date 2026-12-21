"""Discover Tuya devices from the supported Tuya integrations.

Every provider turns the Home Assistant device/entity registries (plus the
integration's own config entry data, when it has local details) into a list
of ``DiscoveredDevice`` objects keyed by the Tuya device id (``gwId``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .const import (
    PROVIDER_LOCALTUYA,
    PROVIDER_TUYA,
    PROVIDER_TUYA_LOCAL,
    PROVIDER_TUYA_ROOM_VACUUM,
    PROVIDER_XTEND_TUYA,
)

# Providers that talk to the device over the LAN (port 6668).
LOCAL_PROVIDERS = {PROVIDER_LOCALTUYA, PROVIDER_TUYA_LOCAL, PROVIDER_TUYA_ROOM_VACUUM}


@dataclass
class DiscoveredDevice:
    """A Tuya device as seen by one integration."""

    dev_id: str
    provider: str
    name: str
    configured_ip: str | None = None
    configured_version: str | None = None
    ha_device_id: str | None = None
    entity_ids: list[str] = field(default_factory=list)
    battery: bool = False

    @property
    def is_local(self) -> bool:
        return self.provider in LOCAL_PROVIDERS


def _active_entities(
    ent_reg: er.EntityRegistry, device_id: str, platform: str
) -> list[str]:
    """Enabled entities of a device that belong to the given integration.

    Filtering by platform matters: our own health sensors live on the same
    device and must not count as "the device is reachable".
    """
    return [
        e.entity_id
        for e in er.async_entries_for_device(ent_reg, device_id)
        if e.disabled_by is None and e.platform == platform
    ]


def _devices_of_entry(hass: HomeAssistant, entry: ConfigEntry) -> list[dr.DeviceEntry]:
    """Devices of a config entry, without the ones the user disabled."""
    return [
        d
        for d in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
        if d.disabled_by is None
    ]


def _disabled_device_ids(hass: HomeAssistant, entry: ConfigEntry) -> set[str]:
    return {
        d.id
        for d in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
        if d.disabled_by is not None
    }


def _entries(hass: HomeAssistant, domain: str) -> list[ConfigEntry]:
    """Enabled config entries of a domain."""
    return [
        e for e in hass.config_entries.async_entries(domain) if e.disabled_by is None
    ]


def _is_battery_entity(entry: er.RegistryEntry) -> bool:
    """Battery level (%), battery state (low/middle/high) or battery voltage."""
    if (entry.device_class or entry.original_device_class) == "battery":
        return True
    # The official Tuya integration exposes "battery_state" as an enum sensor
    # without the battery device class; LocalTuya entities have no device class
    # unless the user set one. Fall back to the keys and ids.
    for value in (entry.translation_key, entry.unique_id, entry.entity_id):
        text = (value or "").lower()
        if "battery" in text or "bateria" in text:
            return True
    return False


def _has_battery(
    ent_reg: er.EntityRegistry,
    platform: str,
    device_id: str | None = None,
    entity_ids: list[str] | None = None,
) -> bool:
    """A device is battery powered if one of its entities is about the battery.

    Disabled entities count too: a disabled battery sensor still tells us
    how the device is powered.
    """
    if device_id:
        entries = [
            e
            for e in er.async_entries_for_device(
                ent_reg, device_id, include_disabled_entities=True
            )
            if e.platform == platform
        ]
    else:
        entries = [e for e in (ent_reg.async_get(i) for i in entity_ids or []) if e]
    # A robot vacuum has a battery but stays on Wi-Fi on its dock: it must be
    # judged like an always-on device, not as a sleeping battery sensor.
    if any(e.domain == "vacuum" for e in entries):
        return False
    return any(_is_battery_entity(e) for e in entries)


def _version(value: Any) -> str | None:
    return str(value) if value not in (None, "", "auto") else None


# --------------------------------------------------------------------- LocalTuya
def _discover_localtuya(hass: HomeAssistant) -> list[DiscoveredDevice]:
    """rospogrigio/localtuya and xZetsubou/hass-localtuya (same domain)."""
    ent_reg = er.async_get(hass)
    found: list[DiscoveredDevice] = []

    for entry in _entries(hass, PROVIDER_LOCALTUYA):
        disabled = _disabled_device_ids(hass, entry)
        raw = entry.data.get("devices")
        if isinstance(raw, dict):
            configs = {str(c.get("device_id", k)): c for k, c in raw.items()}
        elif entry.data.get("device_id"):  # very old format: one entry per device
            configs = {str(entry.data["device_id"]): dict(entry.data)}
        else:
            configs = {}

        # HA devices created by LocalTuya use the identifier "local_<dev_id>"
        registry_devices: dict[str, dr.DeviceEntry] = {}
        disabled_ids: set[str] = set()
        for device in dr.async_entries_for_config_entry(
            dr.async_get(hass), entry.entry_id
        ):
            for domain, ident in device.identifiers:
                if domain != PROVIDER_LOCALTUYA:
                    continue
                key = str(ident).removeprefix("local_")
                if device.id in disabled:
                    disabled_ids.add(key)
                else:
                    registry_devices[key] = device

        for dev_id, conf in configs.items():
            if dev_id in disabled_ids:
                continue  # device disabled by the user
            if conf.get("enabled") is False:
                continue  # device disabled inside hass-localtuya
            device = registry_devices.get(dev_id)
            entity_ids = (
                _active_entities(ent_reg, device.id, PROVIDER_LOCALTUYA)
                if device
                else []
            )
            if not entity_ids:
                # Fallback: entity unique_id is "local_<dev_id>_<dp>"
                entity_ids = [
                    e.entity_id
                    for e in er.async_entries_for_config_entry(ent_reg, entry.entry_id)
                    if dev_id in (e.unique_id or "")
                    and e.disabled_by is None
                    and e.platform == PROVIDER_LOCALTUYA
                ]
            found.append(
                DiscoveredDevice(
                    dev_id=dev_id,
                    provider=PROVIDER_LOCALTUYA,
                    name=conf.get("friendly_name")
                    or (device and device.name)
                    or dev_id,
                    configured_ip=conf.get("host"),
                    configured_version=_version(conf.get("protocol_version")),
                    ha_device_id=device.id if device else None,
                    entity_ids=entity_ids,
                    battery=_has_battery(
                        ent_reg,
                        PROVIDER_LOCALTUYA,
                        device_id=device.id if device else None,
                        entity_ids=entity_ids,
                    ),
                )
            )
    return found


# -------------------------------------------------------------------- Tuya Local
def _discover_one_entry_per_device(
    hass: HomeAssistant, provider: str, liveness_domains: set[str] | None = None
) -> list[DiscoveredDevice]:
    """Local integrations with one config entry per device.

    The entry data holds ``device_id``, ``host`` and ``protocol_version``.
    ``liveness_domains`` limits which entities tell whether the device is
    reachable, for integrations that keep some entities available on purpose
    while the device is offline (stored history, a cached map...).
    """
    ent_reg = er.async_get(hass)
    found: list[DiscoveredDevice] = []

    for entry in _entries(hass, provider):
        data = {**entry.data, **entry.options}
        dev_id = data.get("device_id")
        if not dev_id:
            continue
        if _disabled_device_ids(hass, entry):
            continue  # its only device is disabled
        devices = _devices_of_entry(hass, entry)
        device = devices[0] if devices else None
        entity_ids = [
            e.entity_id
            for e in er.async_entries_for_config_entry(ent_reg, entry.entry_id)
            if e.disabled_by is None
            and e.platform == provider
            and (liveness_domains is None or e.domain in liveness_domains)
        ]
        found.append(
            DiscoveredDevice(
                dev_id=str(dev_id),
                provider=provider,
                name=(device and (device.name_by_user or device.name))
                or entry.title
                or dev_id,
                configured_ip=data.get("host"),
                configured_version=_version(data.get("protocol_version")),
                ha_device_id=device.id if device else None,
                entity_ids=entity_ids,
                battery=_has_battery(
                    ent_reg,
                    provider,
                    device_id=device.id if device else None,
                    entity_ids=entity_ids,
                ),
            )
        )
    return found


def _discover_tuya_local(hass: HomeAssistant) -> list[DiscoveredDevice]:
    """make-all/tuya-local."""
    return _discover_one_entry_per_device(hass, PROVIDER_TUYA_LOCAL)


def _discover_tuya_room_vacuum(hass: HomeAssistant) -> list[DiscoveredDevice]:
    """rascalhia/ha-tuya-room-vacuum.

    Its history sensors and map camera stay available while the robot is
    offline, so only the vacuum entity tells whether the robot is reachable.
    """
    return _discover_one_entry_per_device(hass, PROVIDER_TUYA_ROOM_VACUUM, {"vacuum"})


# ------------------------------------------------- Tuya (official) / Xtend Tuya
def _discover_by_identifier(hass: HomeAssistant, domain: str) -> list[DiscoveredDevice]:
    """Cloud based integrations: the device identifier is the Tuya device id."""
    ent_reg = er.async_get(hass)
    found: list[DiscoveredDevice] = []
    for entry in _entries(hass, domain):
        for device in _devices_of_entry(hass, entry):
            dev_id = next(
                (str(ident) for dom, ident in device.identifiers if dom == domain), None
            )
            if not dev_id:
                continue
            entity_ids = _active_entities(ent_reg, device.id, domain)
            found.append(
                DiscoveredDevice(
                    dev_id=dev_id,
                    provider=domain,
                    name=device.name_by_user or device.name or dev_id,
                    ha_device_id=device.id,
                    entity_ids=entity_ids,
                    battery=_has_battery(ent_reg, domain, device_id=device.id),
                )
            )
    return found


DISCOVERERS = {
    PROVIDER_LOCALTUYA: _discover_localtuya,
    PROVIDER_TUYA_LOCAL: _discover_tuya_local,
    PROVIDER_TUYA_ROOM_VACUUM: _discover_tuya_room_vacuum,
    PROVIDER_TUYA: lambda hass: _discover_by_identifier(hass, PROVIDER_TUYA),
    PROVIDER_XTEND_TUYA: lambda hass: _discover_by_identifier(
        hass, PROVIDER_XTEND_TUYA
    ),
}


def installed_providers(hass: HomeAssistant) -> list[str]:
    """Supported Tuya integrations that have at least one config entry."""
    return [p for p in DISCOVERERS if _entries(hass, p)]


def discover(hass: HomeAssistant, providers: list[str]) -> list[DiscoveredDevice]:
    devices: list[DiscoveredDevice] = []
    for provider in providers:
        if provider in DISCOVERERS:
            devices.extend(DISCOVERERS[provider](hass))
    return devices
