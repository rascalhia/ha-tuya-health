"""Repair issues for devices that are online but refuse the local connection.

Only ``key_or_protocol`` raises one: it never fixes itself. An IP change doesn't,
because it is routine on networks without fixed DHCP leases.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir

from .const import DIAG_KEY_OR_PROTOCOL, DOMAIN, ISSUE_DELAY_SECONDS, PROVIDER_NAMES

if TYPE_CHECKING:
    from .coordinator import TuyaDeviceHealth

LEARN_MORE = "https://github.com/rascalhia/ha-tuya-health#repairs"


class KeyIssues:
    """Creates the repair issues and withdraws them once the device connects."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self._since: dict[str, float] = {}
        # dev_id -> what the issue says, to only touch the registry on changes
        self._active: dict[str, tuple[str, dict[str, str]]] = {}

    @callback
    def update(self, devices: dict[str, TuyaDeviceHealth], now: float) -> None:
        failing = {
            dev_id: dev
            for dev_id, dev in devices.items()
            if dev.diagnosis == DIAG_KEY_OR_PROTOCOL
        }
        for dev_id in [d for d in self._since if d not in failing]:
            del self._since[dev_id]
        for dev_id in [d for d in self._active if d not in failing]:
            self._withdraw(dev_id)

        for dev_id, dev in failing.items():
            since = self._since.setdefault(dev_id, now)
            if now - since < ISSUE_DELAY_SECONDS:
                continue
            content = self._content(dev)
            if self._active.get(dev_id) == content:
                continue
            self._active[dev_id] = content
            ir.async_create_issue(
                self._hass,
                DOMAIN,
                self._issue_id(dev_id),
                is_fixable=False,
                learn_more_url=LEARN_MORE,
                severity=ir.IssueSeverity.WARNING,
                translation_key=content[0],
                translation_placeholders=content[1],
            )

    @callback
    def clear(self) -> None:
        """Withdraw everything, when the integration is unloaded."""
        for dev_id in list(self._active):
            self._withdraw(dev_id)
        self._since.clear()

    def _withdraw(self, dev_id: str) -> None:
        del self._active[dev_id]
        ir.async_delete_issue(self._hass, DOMAIN, self._issue_id(dev_id))

    @staticmethod
    def _issue_id(dev_id: str) -> str:
        return f"key_or_protocol_{dev_id}"

    @staticmethod
    def _content(dev: TuyaDeviceHealth) -> tuple[str, dict[str, str]]:
        placeholders = {
            "name": dev.name,
            "integration": PROVIDER_NAMES.get(dev.sources[0], dev.sources[0]),
            "ip": dev.broadcast_ip or dev.configured_ip or "?",
        }
        configured, announced = dev.configured_version, dev.broadcast_version
        if configured and announced and configured != announced:
            return "protocol_version", {
                **placeholders,
                "configured": configured,
                "announced": announced,
            }
        return "local_key", placeholders
