"""Config flow: single instance; options for providers, thresholds and exclusions."""

from __future__ import annotations

from typing import Any

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector
import voluptuous as vol

from .const import (
    CONF_BATTERY_DEVICES,
    CONF_BATTERY_TIMEOUT,
    CONF_BROADCAST_TIMEOUT,
    CONF_CONTACT_INTERVAL,
    CONF_CONTACT_SENSOR,
    CONF_EXCLUDED,
    CONF_GRACE_PERIOD,
    CONF_PROVIDERS,
    DEFAULT_BATTERY_TIMEOUT,
    DEFAULT_BROADCAST_TIMEOUT,
    DEFAULT_CONTACT_INTERVAL,
    DEFAULT_CONTACT_SENSOR,
    DEFAULT_GRACE_PERIOD,
    DOMAIN,
    PROVIDERS,
)
from .providers import discover, installed_providers

PROVIDER_LABELS = {
    "localtuya": "LocalTuya",
    "tuya_local": "Tuya Local",
    "xtend_tuya": "Xtend Tuya",
    "tuya": "Tuya (official)",
    "tuya_room_vacuum": "Tuya Room Vacuum",
}


class TuyaHealthConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()

        if not installed_providers(self.hass):
            return self.async_abort(reason="no_tuya_integration")

        if user_input is not None:
            return self.async_create_entry(title="Tuya Health", data={})
        return self.async_show_form(
            step_id="user",
            description_placeholders={
                "found": ", ".join(
                    PROVIDER_LABELS[p] for p in installed_providers(self.hass)
                )
            },
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return TuyaHealthOptionsFlow()


class TuyaHealthOptionsFlow(config_entries.OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None):
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        installed = installed_providers(self.hass)
        opts = self.config_entry.options
        chosen = [p for p in opts.get(CONF_PROVIDERS, installed) if p in PROVIDERS]

        devices: dict[str, str] = {}
        for dev in discover(self.hass, installed):
            label = f"{dev.name} ({PROVIDER_LABELS.get(dev.provider, dev.provider)})"
            devices.setdefault(dev.dev_id, label)
        device_options = [
            selector.SelectOptionDict(value=k, label=v)
            for k, v in sorted(devices.items(), key=lambda i: i[1].lower())
        ]

        schema = vol.Schema(
            {
                vol.Required(CONF_PROVIDERS, default=chosen): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            selector.SelectOptionDict(value=p, label=PROVIDER_LABELS[p])
                            for p in installed
                        ],
                        multiple=True,
                        mode="list",
                    )
                ),
                vol.Required(
                    CONF_GRACE_PERIOD,
                    default=opts.get(CONF_GRACE_PERIOD, DEFAULT_GRACE_PERIOD),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0, max=60, unit_of_measurement="min", mode="box"
                    )
                ),
                vol.Required(
                    CONF_BROADCAST_TIMEOUT,
                    default=opts.get(CONF_BROADCAST_TIMEOUT, DEFAULT_BROADCAST_TIMEOUT),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=1, max=120, unit_of_measurement="min", mode="box"
                    )
                ),
                vol.Required(
                    CONF_CONTACT_SENSOR,
                    default=opts.get(CONF_CONTACT_SENSOR, DEFAULT_CONTACT_SENSOR),
                ): selector.BooleanSelector(),
                vol.Required(
                    CONF_CONTACT_INTERVAL,
                    default=opts.get(CONF_CONTACT_INTERVAL, DEFAULT_CONTACT_INTERVAL),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=1, max=120, unit_of_measurement="min", mode="box"
                    )
                ),
                vol.Required(
                    CONF_BATTERY_TIMEOUT,
                    default=opts.get(CONF_BATTERY_TIMEOUT, DEFAULT_BATTERY_TIMEOUT),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=1, max=168, unit_of_measurement="h", mode="box"
                    )
                ),
                vol.Optional(
                    CONF_BATTERY_DEVICES,
                    default=[
                        d for d in opts.get(CONF_BATTERY_DEVICES, []) if d in devices
                    ],
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=device_options, multiple=True, mode="dropdown"
                    )
                ),
                vol.Optional(
                    CONF_EXCLUDED,
                    default=[d for d in opts.get(CONF_EXCLUDED, []) if d in devices],
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=device_options, multiple=True, mode="dropdown"
                    )
                ),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
