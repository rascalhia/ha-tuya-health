"""Config flow: instância única; opções para limites e exclusões."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import (
    CONF_BROADCAST_TIMEOUT,
    CONF_EXCLUDED,
    CONF_GRACE_PERIOD,
    DEFAULT_BROADCAST_TIMEOUT,
    DEFAULT_GRACE_PERIOD,
    DOMAIN,
    LOCALTUYA_DOMAIN,
)


class TuyaHealthConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()

        if not self.hass.config_entries.async_entries(LOCALTUYA_DOMAIN):
            return self.async_abort(reason="no_localtuya")

        if user_input is not None:
            return self.async_create_entry(title="Tuya Health", data={})
        return self.async_show_form(step_id="user")

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return TuyaHealthOptionsFlow()


class TuyaHealthOptionsFlow(config_entries.OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None):
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        devices: dict[str, str] = {}
        for entry in self.hass.config_entries.async_entries(LOCALTUYA_DOMAIN):
            raw = entry.data.get("devices")
            if isinstance(raw, dict):
                for dev_id, conf in raw.items():
                    devices[dev_id] = conf.get("friendly_name") or dev_id

        opts = self.config_entry.options
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_GRACE_PERIOD,
                    default=opts.get(CONF_GRACE_PERIOD, DEFAULT_GRACE_PERIOD),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(min=0, max=60, unit_of_measurement="min", mode="box")
                ),
                vol.Required(
                    CONF_BROADCAST_TIMEOUT,
                    default=opts.get(CONF_BROADCAST_TIMEOUT, DEFAULT_BROADCAST_TIMEOUT),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(min=1, max=120, unit_of_measurement="min", mode="box")
                ),
                vol.Optional(
                    CONF_EXCLUDED,
                    default=[d for d in opts.get(CONF_EXCLUDED, []) if d in devices],
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            selector.SelectOptionDict(value=k, label=v)
                            for k, v in sorted(devices.items(), key=lambda i: i[1].lower())
                        ],
                        multiple=True,
                        mode="list",
                    )
                ),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
