"""Per-device sensors plus summary sensors."""

from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_CONTACT_SENSOR, DEFAULT_CONTACT_SENSOR, DIAGNOSES, DOMAIN
from .coordinator import TuyaHealthCoordinator
from .entity import TuyaHealthEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: TuyaHealthCoordinator = hass.data[DOMAIN][entry.entry_id]
    known: set[str] = set()
    known_ip: set[str] = set()
    # Off by default: a timestamp sensor writes to the recorder. When it is
    # turned off, existing sensors are left as "no longer provided" for the
    # user to remove; we never delete entities.
    contact_sensor = entry.options.get(CONF_CONTACT_SENSOR, DEFAULT_CONTACT_SENSOR)

    async_add_entities([ProblemSummary(coordinator), DeviceCount(coordinator)])

    @callback
    def _add_new() -> None:
        entities = []
        for dev_id, dev in coordinator.data.items():
            if dev_id not in known:
                known.add(dev_id)
                entities += [
                    Diagnosis(coordinator, dev_id),
                    LastBroadcast(coordinator, dev_id),
                ]
                if contact_sensor:
                    entities.append(LastContact(coordinator, dev_id))
            # Only devices with a known IP get an IP sensor. Cloud devices that
            # never broadcast (most battery devices) would just show "unknown".
            # A device that starts broadcasting later gets its sensor then.
            if dev_id not in known_ip and (dev.configured_ip or dev.broadcast_ip):
                known_ip.add(dev_id)
                entities.append(IpAddress(coordinator, dev_id))
        if entities:
            async_add_entities(entities)

    _add_new()
    entry.async_on_unload(coordinator.async_add_listener(_add_new))


class Diagnosis(TuyaHealthEntity, SensorEntity):
    # Changes on every report of the device: keep it out of the recorder
    _unrecorded_attributes = frozenset({"last_report"})
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = DIAGNOSES
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, dev_id):
        super().__init__(coordinator, dev_id, "diagnosis")

    @property
    def native_value(self):
        return self.device.diagnosis if self.device else None

    @property
    def extra_state_attributes(self):
        d = self.device
        if not d:
            return None
        return {
            "tuya_device_id": d.dev_id,
            "sources": d.sources,
            "battery_powered": d.battery,
            "last_report": d.last_report.isoformat() if d.last_report else None,
            "configured_ip": d.configured_ip,
            "broadcast_ip": d.broadcast_ip,
            "configured_version": d.configured_version,
            "broadcast_version": d.broadcast_version,
            "version_mismatch": bool(
                d.configured_version
                and d.broadcast_version
                and d.configured_version != d.broadcast_version
            ),
        }


class LastContact(TuyaHealthEntity, SensorEntity):
    """Last sign of life (integration connected or UDP broadcast)."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, dev_id):
        super().__init__(coordinator, dev_id, "last_contact")

    @property
    def native_value(self):
        return self.device.last_contact if self.device else None


class LastBroadcast(TuyaHealthEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False  # changes every ~5 s

    def __init__(self, coordinator, dev_id):
        super().__init__(coordinator, dev_id, "last_broadcast")

    @property
    def native_value(self):
        return self.device.last_broadcast if self.device else None


class IpAddress(TuyaHealthEntity, SensorEntity):
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, dev_id):
        super().__init__(coordinator, dev_id, "ip")

    @property
    def native_value(self):
        d = self.device
        if not d:
            return None
        return d.broadcast_ip or d.configured_ip


# -------------------------------------------------------------------- summary
class _HubEntity(CoordinatorEntity[TuyaHealthCoordinator], SensorEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator: TuyaHealthCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.entry.entry_id)},
            name="Tuya Health",
            manufacturer="Tuya Health",
            model="Tuya device monitor",
        )


class ProblemSummary(_HubEntity):
    """How many devices have a problem; meant for daily reports."""

    def __init__(self, coordinator):
        super().__init__(coordinator, "devices_with_problems")

    @property
    def native_value(self):
        return sum(1 for d in (self.coordinator.data or {}).values() if d.problem)

    @property
    def extra_state_attributes(self):
        problems = [d for d in (self.coordinator.data or {}).values() if d.problem]
        return {
            "devices": [d.name for d in problems],
            "details": [
                {
                    "name": d.name,
                    "diagnosis": d.diagnosis,
                    "sources": d.sources,
                    "battery_powered": d.battery,
                    "configured_ip": d.configured_ip,
                    "broadcast_ip": d.broadcast_ip,
                    "last_seen": d.last_seen.isoformat() if d.last_seen else None,
                }
                for d in problems
            ],
            "udp_ports_ok": self.coordinator.listener.ports_ok,
            "udp_ports_failed": self.coordinator.listener.ports_failed,
        }


class DeviceCount(_HubEntity):
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator):
        super().__init__(coordinator, "monitored_devices")

    @property
    def native_value(self):
        return len(self.coordinator.data or {})

    @property
    def extra_state_attributes(self):
        data = self.coordinator.data or {}
        by_source: dict[str, int] = {}
        for d in data.values():
            for s in d.sources:
                by_source[s] = by_source.get(s, 0) + 1
        return {
            "connected": sum(1 for d in data.values() if d.connected),
            "broadcasting": sum(1 for d in data.values() if d.broadcast_ip),
            "battery_powered": sum(1 for d in data.values() if d.battery),
            "by_source": by_source,
            "providers": self.coordinator.providers,
        }
