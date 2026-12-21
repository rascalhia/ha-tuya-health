"""Base entity: links the sensors to the device created by the Tuya integration."""

from __future__ import annotations

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import TuyaDeviceHealth, TuyaHealthCoordinator


class TuyaHealthEntity(CoordinatorEntity[TuyaHealthCoordinator]):
    """Per-device base entity."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: TuyaHealthCoordinator, dev_id: str, key: str
    ) -> None:
        super().__init__(coordinator)
        self.dev_id = dev_id
        self._attr_unique_id = f"{dev_id}_{key}"
        self._attr_translation_key = key

        dev = coordinator.data[dev_id]
        device = (
            dr.async_get(coordinator.hass).async_get(dev.ha_device_id)
            if dev.ha_device_id
            else None
        )
        if device is not None:
            # Since HA 2026.8 a device belongs to a single config entry. Returning
            # the other integration's identifiers in device_info would fork a new,
            # unnamed device under our entry. Linking via device_entry is the
            # supported way to show our entities on the Tuya integration's device.
            self.device_entry = device
        else:
            # No device from the Tuya integration: create our own
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, dev_id)},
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
