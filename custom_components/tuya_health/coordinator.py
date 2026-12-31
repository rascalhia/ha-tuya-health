"""Coordinator: cross-checks Tuya integrations, entity states and UDP broadcasts."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import logging
import time

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_RESTORED, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, HomeAssistant, State, callback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import (
    ALIVE_MARGIN_SECONDS,
    CONF_BATTERY_DEVICES,
    CONF_BATTERY_TIMEOUT,
    CONF_BROADCAST_TIMEOUT,
    CONF_CONTACT_INTERVAL,
    CONF_EXCLUDED,
    CONF_GRACE_PERIOD,
    CONF_PROVIDERS,
    DEFAULT_BATTERY_TIMEOUT,
    DEFAULT_BROADCAST_TIMEOUT,
    DEFAULT_CONTACT_INTERVAL,
    DEFAULT_GRACE_PERIOD,
    DIAG_CLOUD_UNREACHABLE,
    DIAG_IP_CHANGED,
    DIAG_KEY_OR_PROTOCOL,
    DIAG_NO_ENTITIES,
    DIAG_OFFLINE,
    DIAG_OK,
    DIAG_SLEEPING,
    DIAG_STALE,
    DIAG_STARTING,
    DOMAIN,
    LOAD_SETTLE_SECONDS,
    PROBLEM_DIAGNOSES,
    SAVE_INTERVAL_SECONDS,
    STORAGE_KEY,
    STORAGE_VERSION,
    UPDATE_INTERVAL_SECONDS,
)
from .issues import KeyIssues
from .providers import DiscoveredDevice, discover, installed_providers
from .udp import Broadcast, BroadcastListener

_LOGGER = logging.getLogger(__name__)


@dataclass
class TuyaDeviceHealth:
    """Health snapshot of one Tuya device (merged across integrations)."""

    dev_id: str
    name: str
    sources: list[str]
    has_local_source: bool
    battery: bool
    configured_ip: str | None
    configured_version: str | None
    ha_device_id: str | None
    entity_ids: list[str] = field(default_factory=list)
    connected: bool | None = None
    available_entities: int = 0
    broadcast_ip: str | None = None
    broadcast_version: str | None = None
    last_broadcast: datetime | None = None
    last_contact: datetime | None = None
    # Last time the integration could reach the device. None while it is
    # connected, so it only changes when the connection drops or comes back.
    last_seen: datetime | None = None
    last_report: datetime | None = None
    unavailable_since: datetime | None = None
    diagnosis: str = DIAG_STARTING

    @property
    def problem(self) -> bool:
        if self.diagnosis == DIAG_IP_CHANGED and self.connected:
            # Fixed IPs are not required: a new one only matters if the
            # integration loses the device because of it.
            return False
        return self.diagnosis in PROBLEM_DIAGNOSES


def _ts(value: float | None) -> datetime | None:
    return datetime.fromtimestamp(value, tz=UTC) if value else None


def _merge(found: list[DiscoveredDevice]) -> dict[str, list[DiscoveredDevice]]:
    """Group by Tuya device id; local integrations first."""
    merged: dict[str, list[DiscoveredDevice]] = {}
    for dev in found:
        merged.setdefault(dev.dev_id, []).append(dev)
    for items in merged.values():
        items.sort(key=lambda d: not d.is_local)
    return merged


class TuyaHealthCoordinator(DataUpdateCoordinator[dict[str, TuyaDeviceHealth]]):
    """Keeps the health state of every Tuya device."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=UPDATE_INTERVAL_SECONDS),
        )
        self.entry = entry
        self.listener = BroadcastListener(self._on_broadcast)
        self._broadcasts: dict[str, Broadcast] = {}
        # Real last contact (updated every refresh while connected)...
        self._last_contact: dict[str, float] = {}
        # ...and the value shown by the sensor, throttled to spare the recorder
        self._published_contact: dict[str, float] = {}
        # Last time the Tuya integration had the device available
        self._last_connected: dict[str, float] = {}
        self._prev_connected: dict[str, bool | None] = {}
        self._unavailable_since: dict[str, float] = {}
        # Battery devices: last value of each entity, to tell a real report from
        # a cached value written again when Home Assistant starts...
        self._last_values: dict[str, str] = {}
        # ...when each entity was loaded in this run...
        self._loaded_at: dict[str, float] = {}
        # ...and since when we wait for a device that never reported
        self._waiting_since: dict[str, float] = {}
        self._next_save = 0.0
        self._store: Store = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._issues = KeyIssues(hass)
        self._unsub_state = None
        self._tracked_entities: set[str] = set()
        self.started_at = time.time()

    # ------------------------------------------------------------------ setup
    async def async_start(self) -> None:
        stored = await self._store.async_load() or {}
        self._last_contact = {
            k: float(v) for k, v in stored.get("last_contact", {}).items()
        }
        self._last_connected = {
            k: float(v) for k, v in stored.get("last_connected", {}).items()
        }
        self._last_values = dict(stored.get("last_values", {}))
        self._waiting_since = {
            k: float(v) for k, v in stored.get("waiting_since", {}).items()
        }
        await self.listener.start()

    async def async_stop(self) -> None:
        self.listener.stop()
        self._issues.clear()
        if self._unsub_state:
            self._unsub_state()
            self._unsub_state = None
        await self._store.async_save(self._store_data())

    def _store_data(self) -> dict:
        return {
            "last_contact": self._last_contact,
            "last_connected": self._last_connected,
            "last_values": self._last_values,
            "waiting_since": self._waiting_since,
        }

    def _schedule_save(self, now: float) -> None:
        """Save at most once per interval.

        Every call to async_delay_save pushes the write back, so calling it on
        each refresh would only ever write on a clean shutdown.
        """
        if now >= self._next_save:
            self._next_save = now + SAVE_INTERVAL_SECONDS
            self._store.async_delay_save(self._store_data, 1)

    # ---------------------------------------------------------------- options
    @property
    def providers(self) -> list[str]:
        """Integrations to read. Default: every supported one that is installed."""
        chosen = self.entry.options.get(CONF_PROVIDERS)
        return list(chosen) if chosen else installed_providers(self.hass)

    @property
    def broadcast_timeout(self) -> int:
        return int(
            self.entry.options.get(CONF_BROADCAST_TIMEOUT, DEFAULT_BROADCAST_TIMEOUT)
        )

    @property
    def grace_period(self) -> int:
        return int(self.entry.options.get(CONF_GRACE_PERIOD, DEFAULT_GRACE_PERIOD))

    @property
    def excluded(self) -> set[str]:
        return set(self.entry.options.get(CONF_EXCLUDED, []))

    @property
    def contact_interval(self) -> float:
        return float(
            self.entry.options.get(CONF_CONTACT_INTERVAL, DEFAULT_CONTACT_INTERVAL)
        )

    def _publish_contact(self, dev_id: str, connected: bool | None) -> float | None:
        """Throttle "last contact" so it doesn't write to the recorder every 30 s.

        The value moves immediately when the connection is lost or comes back
        (so it shows exactly when the device was last seen) and, otherwise, at
        most once per contact interval.
        """
        real = self._last_contact.get(dev_id)
        shown = self._published_contact.get(dev_id)
        changed = self._prev_connected.get(dev_id, connected) != connected
        self._prev_connected[dev_id] = connected
        if real is not None and (
            shown is None or changed or real - shown >= self.contact_interval * 60
        ):
            self._published_contact[dev_id] = real
        return self._published_contact.get(dev_id)

    @property
    def forced_battery(self) -> set[str]:
        return set(self.entry.options.get(CONF_BATTERY_DEVICES, []))

    @property
    def battery_timeout(self) -> float:
        return float(
            self.entry.options.get(CONF_BATTERY_TIMEOUT, DEFAULT_BATTERY_TIMEOUT)
        )

    # -------------------------------------------------------------- broadcast
    @callback
    def _on_broadcast(self, bc: Broadcast) -> None:
        first_time = bc.dev_id not in self._broadcasts
        self._broadcasts[bc.dev_id] = bc
        self._last_contact[bc.dev_id] = bc.received_at
        # First broadcast from a device, or a new IP: refresh right away
        if self.data and bc.dev_id in self.data:
            dev = self.data[bc.dev_id]
            if first_time or dev.broadcast_ip != bc.ip:
                self.hass.async_create_task(self.async_request_refresh())

    def _track_entities(self, entity_ids: set[str]) -> None:
        if entity_ids == self._tracked_entities:
            return
        if self._unsub_state:
            self._unsub_state()
        self._tracked_entities = entity_ids

        @callback
        def _changed(event: Event) -> None:
            old = event.data.get("old_state")
            new = event.data.get("new_state")
            if new is None or new.attributes.get(ATTR_RESTORED):
                # Its integration was unloaded: what comes next is a new load
                self._loaded_at.pop(event.data["entity_id"], None)
            was = old is not None and old.state == STATE_UNAVAILABLE
            now = new is not None and new.state == STATE_UNAVAILABLE
            if was != now:
                # Not eager: when several entities are reloaded at once, every
                # event has to be handled before the states are read again.
                self.hass.async_create_task(
                    self.async_request_refresh(), eager_start=False
                )

        self._unsub_state = async_track_state_change_event(
            self.hass, list(entity_ids), _changed
        )

    def _battery_report(
        self, dev_id: str, states: list[State], now: float
    ) -> float | None:
        """Time of the last real report among the entities of a battery device.

        When Home Assistant starts, or an integration is reloaded, every entity
        is written again with its cached value. Counting that as a report would
        restart the silence of a dead device on every restart.
        """
        never_heard = dev_id not in self._last_contact
        reports: list[float] = []
        for state in states:
            if state.attributes.get(ATTR_RESTORED):
                self._loaded_at.pop(state.entity_id, None)
                continue
            loaded_at = self._loaded_at.setdefault(state.entity_id, now)
            if state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                continue
            previous = self._last_values.get(state.entity_id)
            self._last_values[state.entity_id] = state.state
            reported = state.last_reported.timestamp()
            if (
                never_heard
                or (previous is not None and previous != state.state)
                or reported > loaded_at + LOAD_SETTLE_SECONDS
            ):
                reports.append(reported)
        return max(reports, default=None)

    # ----------------------------------------------------------------- update
    async def _async_update_data(self) -> dict[str, TuyaDeviceHealth]:
        now = time.time()
        excluded = self.excluded
        forced_battery = self.forced_battery
        result: dict[str, TuyaDeviceHealth] = {}
        all_entities: set[str] = set()

        for dev_id, items in _merge(discover(self.hass, self.providers)).items():
            if dev_id in excluded:
                continue
            primary = items[0]
            local = next((d for d in items if d.is_local), None)
            entity_ids = [e for d in items for e in d.entity_ids]
            all_entities.update(entity_ids)

            states = [self.hass.states.get(e) for e in entity_ids]
            available = [
                s for s in states if s is not None and s.state != STATE_UNAVAILABLE
            ]
            connected = bool(available) if entity_ids else None
            battery = dev_id in forced_battery or any(d.battery for d in items)

            if battery:
                # Being "available" says little for a sleeping device: only a
                # real report counts as contact.
                report = self._battery_report(
                    dev_id, [s for s in states if s is not None], now
                )
                if report:
                    self._last_contact[dev_id] = max(
                        report, self._last_contact.get(dev_id, 0)
                    )
                if dev_id not in self._last_contact:
                    self._waiting_since.setdefault(dev_id, now)
                last_report = self._last_contact.get(dev_id)
            else:
                # Last time any entity reported a value (even unchanged)
                last_report = max(
                    (s.last_reported.timestamp() for s in available), default=None
                )
                if connected:
                    self._last_contact[dev_id] = now
            if connected:
                self._last_connected[dev_id] = now
                self._unavailable_since.pop(dev_id, None)
            elif connected is False:
                self._unavailable_since.setdefault(dev_id, now)

            bc = self._broadcasts.get(dev_id)
            bc_fresh = (
                bc is not None and now - bc.received_at < self.broadcast_timeout * 60
            )

            health = TuyaDeviceHealth(
                dev_id=dev_id,
                name=primary.name,
                sources=[d.provider for d in items],
                has_local_source=local is not None,
                battery=battery,
                configured_ip=local.configured_ip if local else None,
                configured_version=local.configured_version if local else None,
                ha_device_id=primary.ha_device_id,
                entity_ids=entity_ids,
                connected=connected,
                available_entities=len(available),
                broadcast_ip=bc.ip if bc else None,
                broadcast_version=bc.version if bc else None,
                last_broadcast=_ts(bc.received_at) if bc else None,
                last_contact=_ts(self._publish_contact(dev_id, connected)),
                last_report=_ts(last_report),
                unavailable_since=_ts(self._unavailable_since.get(dev_id)),
            )
            health.diagnosis = self._diagnose(health, bc_fresh, now)
            if not connected or health.diagnosis == DIAG_STALE:
                # Frozen values: they don't move while the device is unreachable
                last = (
                    self._last_contact.get(dev_id)
                    if battery
                    else self._last_connected.get(dev_id)
                )
                health.last_seen = _ts(last)
            result[dev_id] = health

        self._issues.update(result, now)
        self._track_entities(all_entities)
        self._schedule_save(now)
        return result

    def _diagnose(self, h: TuyaDeviceHealth, bc_fresh: bool, now: float) -> str:
        if h.connected is None:
            return DIAG_NO_ENTITIES

        if h.battery:
            return self._diagnose_battery(h, now)

        ip_changed = bool(
            bc_fresh
            and h.broadcast_ip
            and h.configured_ip
            and h.broadcast_ip != h.configured_ip
        )

        if h.connected:
            # Still connected but announcing another IP: shown in the diagnosis,
            # but not a problem unless the connection is lost.
            return DIAG_IP_CHANGED if ip_changed else DIAG_OK

        # Disconnected. Respect the grace period (normal Wi-Fi hiccups).
        since = self._unavailable_since.get(h.dev_id, now)
        if now - since < self.grace_period * 60:
            return DIAG_OK
        # Right after HA starts the integrations are still connecting
        if now - self.started_at < max(self.grace_period, 2) * 60:
            return DIAG_STARTING

        if ip_changed:
            return DIAG_IP_CHANGED
        heard = self._broadcasts.get(h.dev_id)
        if bc_fresh and heard and heard.received_at > since + ALIVE_MARGIN_SECONDS:
            # Alive on the LAN but the integration cannot reach it
            if h.has_local_source:
                return DIAG_KEY_OR_PROTOCOL  # local key changed or wrong version
            return DIAG_CLOUD_UNREACHABLE  # device online, Tuya cloud path broken
        return DIAG_OFFLINE

    def _diagnose_battery(self, h: TuyaDeviceHealth, now: float) -> str:
        """Battery devices sleep: judge them only by how long they stay silent."""
        last = self._last_contact.get(h.dev_id)
        if last is not None and now - last < self.battery_timeout * 3600:
            return DIAG_OK if h.connected else DIAG_SLEEPING
        waiting = self._waiting_since.get(h.dev_id, now)
        if last is None and now - waiting < self.battery_timeout * 3600:
            # Never heard from it since we started tracking: give it a full period
            return DIAG_SLEEPING
        return DIAG_STALE
