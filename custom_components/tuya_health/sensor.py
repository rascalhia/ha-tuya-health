"""Sensores por aparelho + resumo geral."""

from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DIAGNOSES, DOMAIN
from .coordinator import TuyaHealthCoordinator
from .entity import TuyaHealthEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: TuyaHealthCoordinator = hass.data[DOMAIN][entry.entry_id]
    known: set[str] = set()

    async_add_entities([ProblemSummary(coordinator), DeviceCount(coordinator)])

    @callback
    def _add_new() -> None:
        new = [d for d in coordinator.data if d not in known]
        if not new:
            return
        known.update(new)
        entities = []
        for dev_id in new:
            entities += [
                Diagnosis(coordinator, dev_id),
                LastContact(coordinator, dev_id),
                LastBroadcast(coordinator, dev_id),
                IpAddress(coordinator, dev_id),
            ]
        async_add_entities(entities)

    _add_new()
    entry.async_on_unload(coordinator.async_add_listener(_add_new))


class Diagnosis(TuyaHealthEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = DIAGNOSES
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, dev_id):
        super().__init__(coordinator, dev_id, "diagnostico")

    @property
    def native_value(self):
        return self.device.diagnosis if self.device else None

    @property
    def extra_state_attributes(self):
        d = self.device
        if not d:
            return None
        return {
            "device_id_tuya": d.dev_id,
            "ip_configurado": d.configured_ip,
            "ip_broadcast": d.broadcast_ip,
            "versao_configurada": d.configured_version,
            "versao_broadcast": d.broadcast_version,
            "versao_divergente": bool(
                d.configured_version
                and d.broadcast_version
                and d.configured_version != d.broadcast_version
            ),
        }


class LastContact(TuyaHealthEntity, SensorEntity):
    """Última vez que o aparelho deu sinal (conexão ativa ou broadcast)."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, dev_id):
        super().__init__(coordinator, dev_id, "ultimo_contato")

    @property
    def native_value(self):
        return self.device.last_contact if self.device else None


class LastBroadcast(TuyaHealthEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False  # muda a cada ~5 s; ligue se quiser

    def __init__(self, coordinator, dev_id):
        super().__init__(coordinator, dev_id, "ultimo_broadcast")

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


# --------------------------------------------------------------------- resumo
class _HubEntity(CoordinatorEntity[TuyaHealthCoordinator], SensorEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator: TuyaHealthCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.entry.entry_id)},
            name="Tuya Health",
            manufacturer="Rafael",
            model="Monitor LocalTuya",
        )


class ProblemSummary(_HubEntity):
    """Quantos aparelhos estão com problema — é o que entra no relatório."""

    _attr_icon = "mdi:wifi-alert"
    _attr_native_unit_of_measurement = "aparelhos"

    def __init__(self, coordinator):
        super().__init__(coordinator, "com_problema")

    @property
    def native_value(self):
        return sum(1 for d in (self.coordinator.data or {}).values() if d.problem)

    @property
    def extra_state_attributes(self):
        problems = [d for d in (self.coordinator.data or {}).values() if d.problem]
        return {
            "aparelhos": [d.name for d in problems],
            "detalhes": [
                {
                    "nome": d.name,
                    "diagnostico": d.diagnosis,
                    "ip_configurado": d.configured_ip,
                    "ip_broadcast": d.broadcast_ip,
                    "ultimo_contato": d.last_contact.isoformat() if d.last_contact else None,
                }
                for d in problems
            ],
            "udp_portas_ok": self.coordinator.listener.ports_ok,
            "udp_portas_falha": self.coordinator.listener.ports_failed,
        }


class DeviceCount(_HubEntity):
    _attr_icon = "mdi:wifi-check"
    _attr_native_unit_of_measurement = "aparelhos"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator):
        super().__init__(coordinator, "monitorados")

    @property
    def native_value(self):
        return len(self.coordinator.data or {})

    @property
    def extra_state_attributes(self):
        data = self.coordinator.data or {}
        return {
            "conectados": sum(1 for d in data.values() if d.connected),
            "anunciando_na_rede": sum(1 for d in data.values() if d.broadcast_ip),
        }
