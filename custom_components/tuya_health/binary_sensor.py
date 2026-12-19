"""Binary sensors: conexão local e problema."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import TuyaHealthCoordinator
from .entity import TuyaHealthEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: TuyaHealthCoordinator = hass.data[DOMAIN][entry.entry_id]
    known: set[str] = set()

    @callback
    def _add_new() -> None:
        new = [d for d in coordinator.data if d not in known]
        if not new:
            return
        known.update(new)
        entities = []
        for dev_id in new:
            entities += [
                LocalConnection(coordinator, dev_id),
                Problem(coordinator, dev_id),
            ]
        async_add_entities(entities)

    _add_new()
    entry.async_on_unload(coordinator.async_add_listener(_add_new))


class LocalConnection(TuyaHealthEntity, BinarySensorEntity):
    """On = LocalTuya conectado ao aparelho."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, dev_id):
        super().__init__(coordinator, dev_id, "conexao_local")

    @property
    def is_on(self) -> bool | None:
        return self.device.connected if self.device else None

    @property
    def extra_state_attributes(self):
        d = self.device
        if not d:
            return None
        return {
            "entidades_disponiveis": d.available_entities,
            "entidades_total": len(d.entity_ids),
            "indisponivel_desde": d.unavailable_since.isoformat() if d.unavailable_since else None,
        }


class Problem(TuyaHealthEntity, BinarySensorEntity):
    """On = tem algo errado (já passou da carência)."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, dev_id):
        super().__init__(coordinator, dev_id, "problema")

    @property
    def is_on(self) -> bool | None:
        return self.device.problem if self.device else None

    @property
    def extra_state_attributes(self):
        d = self.device
        return {"diagnostico": d.diagnosis} if d else None
