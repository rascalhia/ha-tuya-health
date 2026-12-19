"""Coordenador: cruza config do LocalTuya, estado das entidades e broadcasts."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import logging
import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import (
    CONF_BROADCAST_TIMEOUT,
    CONF_EXCLUDED,
    CONF_GRACE_PERIOD,
    DEFAULT_BROADCAST_TIMEOUT,
    DEFAULT_GRACE_PERIOD,
    DIAG_IP_CHANGED,
    DIAG_KEY_OR_PROTOCOL,
    DIAG_NO_ENTITIES,
    DIAG_OFFLINE,
    DIAG_OK,
    DIAG_STARTING,
    DOMAIN,
    LOCALTUYA_DOMAIN,
    PROBLEM_DIAGNOSES,
    STORAGE_KEY,
    STORAGE_VERSION,
    UPDATE_INTERVAL_SECONDS,
)
from .udp import Broadcast, BroadcastListener

_LOGGER = logging.getLogger(__name__)


@dataclass
class TuyaDeviceHealth:
    """Retrato da saúde de um aparelho."""

    dev_id: str
    name: str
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
    unavailable_since: datetime | None = None
    diagnosis: str = DIAG_STARTING

    @property
    def problem(self) -> bool:
        return self.diagnosis in PROBLEM_DIAGNOSES


def _ts(value: float | None) -> datetime | None:
    return datetime.fromtimestamp(value, tz=timezone.utc) if value else None


def _now() -> datetime:
    return datetime.now(timezone.utc)


class TuyaHealthCoordinator(DataUpdateCoordinator[dict[str, TuyaDeviceHealth]]):
    """Mantém o estado de saúde de todos os aparelhos do LocalTuya."""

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
        self._last_contact: dict[str, float] = {}
        self._unavailable_since: dict[str, float] = {}
        self._store: Store = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._unsub_state = None
        self._tracked_entities: set[str] = set()
        self.started_at = time.time()

    # ------------------------------------------------------------------ setup
    async def async_start(self) -> None:
        stored = await self._store.async_load() or {}
        self._last_contact = {k: float(v) for k, v in stored.get("last_contact", {}).items()}
        await self.listener.start()

    async def async_stop(self) -> None:
        self.listener.stop()
        if self._unsub_state:
            self._unsub_state()
            self._unsub_state = None
        await self._save()

    async def _save(self) -> None:
        await self._store.async_save({"last_contact": self._last_contact})

    # ---------------------------------------------------------------- options
    @property
    def broadcast_timeout(self) -> int:
        return int(self.entry.options.get(CONF_BROADCAST_TIMEOUT, DEFAULT_BROADCAST_TIMEOUT))

    @property
    def grace_period(self) -> int:
        return int(self.entry.options.get(CONF_GRACE_PERIOD, DEFAULT_GRACE_PERIOD))

    @property
    def excluded(self) -> set[str]:
        return set(self.entry.options.get(CONF_EXCLUDED, []))

    # -------------------------------------------------------------- broadcast
    @callback
    def _on_broadcast(self, bc: Broadcast) -> None:
        first_time = bc.dev_id not in self._broadcasts
        self._broadcasts[bc.dev_id] = bc
        self._last_contact[bc.dev_id] = bc.received_at
        # Primeiro broadcast de um aparelho ou mudança de IP: atualiza na hora
        if self.data and bc.dev_id in self.data:
            dev = self.data[bc.dev_id]
            if first_time or dev.broadcast_ip != bc.ip:
                self.hass.async_create_task(self.async_request_refresh())

    # ------------------------------------------------------------ localtuya
    def _localtuya_devices(self) -> dict[str, dict[str, Any]]:
        """Lê os aparelhos de todas as config entries do LocalTuya."""
        devices: dict[str, dict[str, Any]] = {}
        for entry in self.hass.config_entries.async_entries(LOCALTUYA_DOMAIN):
            raw = entry.data.get("devices")
            if isinstance(raw, dict):
                for dev_id, conf in raw.items():
                    devices[str(conf.get("device_id", dev_id))] = {**conf, "_entry_id": entry.entry_id}
            elif entry.data.get("device_id"):
                # formato antigo: uma entry por aparelho
                devices[str(entry.data["device_id"])] = {**entry.data, "_entry_id": entry.entry_id}
        return devices

    def available_device_names(self) -> dict[str, str]:
        """dev_id -> nome, para o formulário de opções."""
        return {
            dev_id: conf.get("friendly_name") or dev_id
            for dev_id, conf in self._localtuya_devices().items()
        }

    def _entities_for(self, dev_id: str, entry_id: str) -> tuple[list[str], str | None]:
        ent_reg = er.async_get(self.hass)
        entity_ids: list[str] = []
        device_id: str | None = None
        for ent in er.async_entries_for_config_entry(ent_reg, entry_id):
            if ent.platform != LOCALTUYA_DOMAIN or dev_id not in (ent.unique_id or ""):
                continue
            if ent.disabled_by is not None:
                continue
            entity_ids.append(ent.entity_id)
            device_id = device_id or ent.device_id
        return entity_ids, device_id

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
            was = old is not None and old.state == STATE_UNAVAILABLE
            now = new is not None and new.state == STATE_UNAVAILABLE
            if was != now:
                self.hass.async_create_task(self.async_request_refresh())

        self._unsub_state = async_track_state_change_event(
            self.hass, list(entity_ids), _changed
        )

    # ----------------------------------------------------------------- update
    async def _async_update_data(self) -> dict[str, TuyaDeviceHealth]:
        now = time.time()
        excluded = self.excluded
        result: dict[str, TuyaDeviceHealth] = {}
        all_entities: set[str] = set()

        for dev_id, conf in self._localtuya_devices().items():
            if dev_id in excluded:
                continue
            entity_ids, ha_device_id = self._entities_for(dev_id, conf["_entry_id"])
            all_entities.update(entity_ids)

            states = [self.hass.states.get(e) for e in entity_ids]
            available = [s for s in states if s is not None and s.state != STATE_UNAVAILABLE]
            connected = bool(available) if entity_ids else None

            if connected:
                self._last_contact[dev_id] = now
                self._unavailable_since.pop(dev_id, None)
            elif connected is False:
                self._unavailable_since.setdefault(dev_id, now)

            bc = self._broadcasts.get(dev_id)
            bc_fresh = bc is not None and now - bc.received_at < self.broadcast_timeout * 60
            configured_ip = conf.get("host")

            health = TuyaDeviceHealth(
                dev_id=dev_id,
                name=conf.get("friendly_name") or dev_id,
                configured_ip=configured_ip,
                configured_version=str(conf.get("protocol_version") or "") or None,
                ha_device_id=ha_device_id,
                entity_ids=entity_ids,
                connected=connected,
                available_entities=len(available),
                broadcast_ip=bc.ip if bc else None,
                broadcast_version=bc.version if bc else None,
                last_broadcast=_ts(bc.received_at) if bc else None,
                last_contact=_ts(self._last_contact.get(dev_id)),
                unavailable_since=_ts(self._unavailable_since.get(dev_id)),
            )
            health.diagnosis = self._diagnose(health, bc_fresh, now)
            result[dev_id] = health

        self._track_entities(all_entities)
        self._store.async_delay_save(lambda: {"last_contact": self._last_contact}, 60)
        return result

    def _diagnose(self, h: TuyaDeviceHealth, bc_fresh: bool, now: float) -> str:
        if h.connected is None:
            return DIAG_NO_ENTITIES

        ip_changed = (
            bc_fresh
            and h.broadcast_ip
            and h.configured_ip
            and h.broadcast_ip != h.configured_ip
        )

        if h.connected:
            # Conectado mas anunciando IP diferente: o LocalTuya vai perder
            # a conexão no próximo reconnect. Avisa antes.
            return DIAG_IP_CHANGED if ip_changed else DIAG_OK

        # Desconectado. Respeita a carência (soluços normais de Wi-Fi).
        since = self._unavailable_since.get(h.dev_id, now)
        if now - since < self.grace_period * 60:
            return DIAG_OK
        # Logo depois do boot do HA o LocalTuya ainda está conectando
        if now - self.started_at < max(self.grace_period, 2) * 60:
            return DIAG_STARTING

        if ip_changed:
            return DIAG_IP_CHANGED
        if bc_fresh:
            # Está vivo na rede, no IP certo, mas o LocalTuya não conecta:
            # local key trocada (re-pareado) ou versão de protocolo errada.
            return DIAG_KEY_OR_PROTOCOL
        return DIAG_OFFLINE
