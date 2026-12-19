"""Base entity: attaches the sensors to the device created by the Tuya integration."""

from __future__ import annotations

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import TuyaDeviceHealth, TuyaHealthCoordinator


class TuyaHealthEntity(CoordinatorEntity[TuyaHealthCoordinator]):
    """Per-device base entity."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: TuyaHealthCoordinator, dev_id: str, key: str) -> None:
        super().__init__(coordinator)
        self.dev_id = dev_id
        self._attr_unique_id = f"{dev_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = self._build_device_info()

    def _build_device_info(self) -> DeviceInfo:
        dev = self.coordinator.data[self.dev_id]
        if dev.ha_device_id:
            device = dr.async_get(self.coordinator.hass).async_get(dev.ha_device_id)
            if device and device.identifiers:
                # Reuse the device created by the Tuya integration
                return DeviceInfo(identifiers=set(device.identifiers))
        return DeviceInfo(
            identifiers={(DOMAIN, self.dev_id)},
            name=dev.name,
            manufacturer="Tuya",
        )

    @property
    def device(self) -> TuyaDeviceHealth | None:
        return (self.coordinator.data or {}).get(self.dev_id)

    @property
    def available(self) -> bool:
        # Health sensors never go "unavailable": their whole point is to
        # report when the device is.
        return super().available and self.device is not None
