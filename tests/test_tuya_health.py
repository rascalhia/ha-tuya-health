import binascii
from datetime import UTC, datetime
import json
import os
import struct
import time
from unittest.mock import patch

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from homeassistant.config_entries import ConfigEntryDisabler
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.tuya_health.const import DOMAIN
from custom_components.tuya_health.udp import UDP_KEY, Broadcast, decode_packet

PAYLOAD = {
    "ip": "192.0.2.51",
    "gwId": "bf123abc",
    "active": 2,
    "ability": 0,
    "mode": 0,
    "encrypt": True,
    "productKey": "keyxyz",
    "version": "3.3",
}


def _pkt_55aa(payload: dict) -> bytes:
    """Build a protocol 3.3 broadcast the way Tuya devices do (AES-ECB, fixed key)."""
    raw = json.dumps(payload).encode()
    pad = 16 - len(raw) % 16
    raw += bytes([pad]) * pad
    enc = Cipher(algorithms.AES(UDP_KEY), modes.ECB()).encryptor()
    body = struct.pack(">I", 0) + enc.update(raw) + enc.finalize()
    length = len(body) + 8
    head = struct.pack(">IIII", 0x55AA, 0, 0x13, length)
    crc = binascii.crc32(head + body) & 0xFFFFFFFF
    return head + body + struct.pack(">II", crc, 0xAA55)


def _pkt_6699(payload: dict) -> bytes:
    raw = struct.pack(">I", 0) + json.dumps(payload).encode()
    iv = os.urandom(12)
    length = 12 + len(raw) + 16
    header = struct.pack(">IHIII", 0x6699, 0, 1, 0x13, length)
    ct = AESGCM(UDP_KEY).encrypt(iv, raw, header[4:])
    return header + iv + ct + struct.pack(">I", 0x9966)


def test_decode_v33():
    assert decode_packet(_pkt_55aa(PAYLOAD))["gwId"] == "bf123abc"


def test_decode_v31_plain():
    raw = json.dumps(PAYLOAD).encode()
    head = struct.pack(">IIII", 0x55AA, 0, 0x13, len(raw) + 8)
    assert (
        decode_packet(head + raw + b"\0\0\0\0" + struct.pack(">I", 0xAA55))["ip"]
        == "192.0.2.51"
    )


def test_decode_v35():
    assert decode_packet(_pkt_6699({**PAYLOAD, "version": "3.5"}))["version"] == "3.5"


def test_decode_garbage():
    assert decode_packet(b"\x00" * 64) is None
    assert decode_packet(b"oi") is None


def _add_device(hass, entry, domain, ident, eid, name):
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    device = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(domain, ident)}, name=name
    )
    edomain, obj = eid.split(".")
    ent_reg.async_get_or_create(
        edomain,
        domain,
        f"{ident}_1",
        suggested_object_id=obj,
        config_entry=entry,
        device_id=device.id,
    )
    return device


async def _setup(hass, options):
    entry = MockConfigEntry(domain=DOMAIN, data={}, options=options, unique_id=DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coord = hass.data[DOMAIN][entry.entry_id]
    coord.started_at -= 3600
    return entry, coord


async def _refresh(hass, coord):
    await hass.async_block_till_done()
    await coord.async_refresh()
    await hass.async_block_till_done()


def _state(hass, entry, unique_id):
    ent_reg = er.async_get(hass)
    e = next(
        x
        for x in er.async_entries_for_config_entry(ent_reg, entry.entry_id)
        if x.unique_id == unique_id
    )
    return hass.states.get(e.entity_id), e


@pytest.fixture
def no_udp():
    with patch("custom_components.tuya_health.udp.BroadcastListener.start"):
        yield


async def test_localtuya_flow(hass, no_udp):
    lt = MockConfigEntry(
        domain="localtuya",
        data={
            "devices": {
                "bf123abc": {
                    "device_id": "bf123abc",
                    "friendly_name": "Kitchen Plug",
                    "host": "192.0.2.51",
                    "local_key": "x",
                    "protocol_version": "3.3",
                },
                "bf999zzz": {
                    "device_id": "bf999zzz",
                    "friendly_name": "Porch Lamp",
                    "host": "192.0.2.60",
                    "local_key": "y",
                    "protocol_version": "3.3",
                },
            }
        },
    )
    lt.add_to_hass(hass)
    kitchen = _add_device(
        hass, lt, "localtuya", "local_bf123abc", "switch.kitchen_plug", "Kitchen Plug"
    )
    _add_device(
        hass, lt, "localtuya", "local_bf999zzz", "light.porch_lamp", "Porch Lamp"
    )
    hass.states.async_set("switch.kitchen_plug", "on")
    hass.states.async_set("light.porch_lamp", "off")

    entry, coord = await _setup(hass, {"grace_period": 0})

    st, e = _state(hass, entry, "bf123abc_diagnosis")
    assert e.device_id == kitchen.id  # attached to the LocalTuya device
    assert st.state == "ok"

    hass.states.async_set("switch.kitchen_plug", STATE_UNAVAILABLE)
    await _refresh(hass, coord)
    assert _state(hass, entry, "bf123abc_diagnosis")[0].state == "offline"

    coord._on_broadcast(
        Broadcast("bf123abc", "192.0.2.51", "3.4", None, time.time() + 120, {})
    )
    await _refresh(hass, coord)
    st = _state(hass, entry, "bf123abc_diagnosis")[0]
    assert st.state == "key_or_protocol"
    assert st.attributes["version_mismatch"] is True

    coord._on_broadcast(
        Broadcast("bf123abc", "192.0.2.77", "3.3", None, time.time(), {})
    )
    await _refresh(hass, coord)
    assert _state(hass, entry, "bf123abc_diagnosis")[0].state == "ip_changed"

    summary = _state(hass, entry, f"{entry.entry_id}_devices_with_problems")[0]
    assert summary.state == "1" and summary.attributes["devices"] == ["Kitchen Plug"]

    hass.config_entries.async_update_entry(
        entry, options={"grace_period": 0, "excluded_devices": ["bf999zzz"]}
    )
    await hass.async_block_till_done()
    coord = hass.data[DOMAIN][entry.entry_id]
    assert "bf999zzz" not in coord.data
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_other_providers(hass, no_udp):
    # Official Tuya (cloud): device blocked from internet -> unavailable
    tuya = MockConfigEntry(domain="tuya", data={})
    tuya.add_to_hass(hass)
    _add_device(hass, tuya, "tuya", "eb555cloud", "switch.cloud_plug", "Cloud Plug")
    # Same device id in both Tuya cloud and LocalTuya -> merged, local wins
    _add_device(hass, tuya, "tuya", "bfdup", "light.dup_cloud", "Dup (cloud)")
    lt = MockConfigEntry(
        domain="localtuya",
        data={
            "devices": {
                "bfdup": {
                    "device_id": "bfdup",
                    "friendly_name": "Dup",
                    "host": "192.0.2.9",
                    "protocol_version": "3.3",
                }
            }
        },
    )
    lt.add_to_hass(hass)
    dup_local = _add_device(
        hass, lt, "localtuya", "local_bfdup", "light.dup_local", "Dup"
    )
    # Tuya Local: one entry per device
    tl = MockConfigEntry(
        domain="tuya_local",
        title="Desk Fan",
        data={"device_id": "bftl01", "host": "192.0.2.30", "protocol_version": 3.4},
    )
    tl.add_to_hass(hass)
    _add_device(hass, tl, "tuya_local", "bftl01", "fan.desk_fan", "Desk Fan")
    # Xtend Tuya
    xt = MockConfigEntry(domain="xtend_tuya", data={})
    xt.add_to_hass(hass)
    _add_device(hass, xt, "xtend_tuya", "bfxt01", "sensor.xt_temp", "Xtend Temp")

    hass.states.async_set("switch.cloud_plug", STATE_UNAVAILABLE)
    hass.states.async_set("light.dup_cloud", STATE_UNAVAILABLE)
    hass.states.async_set("light.dup_local", "on")
    hass.states.async_set("fan.desk_fan", "off")
    hass.states.async_set("sensor.xt_temp", "22")

    entry, coord = await _setup(hass, {"grace_period": 0})
    assert set(coord.data) == {"eb555cloud", "bfdup", "bftl01", "bfxt01"}

    dup = coord.data["bfdup"]
    assert (
        dup.sources == ["localtuya", "tuya"] and dup.connected and dup.diagnosis == "ok"
    )
    assert dup.configured_ip == "192.0.2.9"
    assert _state(hass, entry, "bfdup_diagnosis")[1].device_id == dup_local.id

    assert coord.data["bftl01"].configured_ip == "192.0.2.30"
    assert coord.data["bftl01"].configured_version == "3.4"
    assert coord.data["bfxt01"].diagnosis == "ok"

    await _refresh(hass, coord)
    assert coord.data["eb555cloud"].diagnosis == "offline"
    coord._on_broadcast(
        Broadcast("eb555cloud", "192.0.2.88", "3.3", None, time.time() + 120, {})
    )
    await _refresh(hass, coord)
    assert coord.data["eb555cloud"].diagnosis == "cloud_unreachable"

    # Only LocalTuya selected
    hass.config_entries.async_update_entry(
        entry, options={"grace_period": 0, "providers": ["localtuya"]}
    )
    await hass.async_block_till_done()
    coord = hass.data[DOMAIN][entry.entry_id]
    assert set(coord.data) == {"bfdup"} and coord.data["bfdup"].sources == ["localtuya"]


async def test_config_flow(hass, no_udp):
    r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert r["type"] == "abort" and r["reason"] == "no_tuya_integration"
    MockConfigEntry(domain="tuya_local", data={"device_id": "x"}).add_to_hass(hass)
    r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert r["type"] == "form"
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {})
    assert r["type"] == "create_entry"


async def test_no_forked_devices(hass, no_udp):
    """Our entities link to the Tuya device; our entry owns only the hub device."""
    lt = MockConfigEntry(
        domain="localtuya",
        data={
            "devices": {
                "bf1": {
                    "device_id": "bf1",
                    "friendly_name": "Plug One",
                    "host": "192.0.2.1",
                }
            }
        },
    )
    lt.add_to_hass(hass)
    plug_one = _add_device(
        hass, lt, "localtuya", "local_bf1", "switch.plug_one", "Plug One"
    )
    hass.states.async_set("switch.plug_one", "on")
    entry, _ = await _setup(hass, {})

    ours = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert [d.name for d in ours] == ["Tuya Health"]
    assert plug_one.id not in {d.id for d in ours}
    assert _state(hass, entry, "bf1_diagnosis")[1].device_id == plug_one.id


async def test_disabled_devices_and_entries_are_skipped(hass, no_udp):
    lt = MockConfigEntry(
        domain="localtuya",
        data={
            "devices": {
                "bfon": {
                    "device_id": "bfon",
                    "friendly_name": "Enabled Plug",
                    "host": "192.0.2.1",
                },
                "bfoff": {
                    "device_id": "bfoff",
                    "friendly_name": "Disabled Plug",
                    "host": "192.0.2.2",
                },
            }
        },
    )
    lt.add_to_hass(hass)
    _add_device(
        hass, lt, "localtuya", "local_bfon", "switch.enabled_plug", "Enabled Plug"
    )
    off = _add_device(
        hass, lt, "localtuya", "local_bfoff", "switch.disabled_plug", "Disabled Plug"
    )
    dr.async_get(hass).async_update_device(
        off.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    xt = MockConfigEntry(domain="xtend_tuya", data={})
    xt.add_to_hass(hass)
    xdev = _add_device(
        hass, xt, "xtend_tuya", "bfxoff", "vacuum.vacuum_xtend", "Vacuum (xtend)"
    )
    dr.async_get(hass).async_update_device(
        xdev.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    tuya = MockConfigEntry(domain="tuya", data={}, disabled_by=ConfigEntryDisabler.USER)
    tuya.add_to_hass(hass)
    hass.states.async_set("switch.enabled_plug", "on")

    entry, coord = await _setup(hass, {"grace_period": 0})
    assert set(coord.data) == {"bfon"}
    assert coord.providers == ["localtuya", "xtend_tuya"]  # disabled tuya entry ignored


async def test_battery_devices(hass, no_udp):
    tuya = MockConfigEntry(domain="tuya", data={})
    tuya.add_to_hass(hass)
    pir = _add_device(hass, tuya, "tuya", "bfpir", "binary_sensor.hall_pir", "Hall PIR")
    er.async_get(hass).async_get_or_create(
        "sensor",
        "tuya",
        "bfpir_battery",
        suggested_object_id="hall_pir_battery",
        config_entry=tuya,
        device_id=pir.id,
        original_device_class="battery",
    )
    _add_device(
        hass, tuya, "tuya", "bfplug", "switch.plug", "Plug"
    )  # mains, forced below
    hass.states.async_set("binary_sensor.hall_pir", "off")
    hass.states.async_set("sensor.hall_pir_battery", "80")
    hass.states.async_set("switch.plug", STATE_UNAVAILABLE)

    entry, coord = await _setup(
        hass, {"grace_period": 0, "battery_devices": ["bfplug"]}
    )
    pir_h, plug_h = coord.data["bfpir"], coord.data["bfplug"]
    assert pir_h.battery and plug_h.battery
    assert pir_h.diagnosis == "ok" and pir_h.last_report is not None

    # Sleeping: unavailable, but reported recently
    hass.states.async_set("binary_sensor.hall_pir", STATE_UNAVAILABLE)
    hass.states.async_set("sensor.hall_pir_battery", STATE_UNAVAILABLE)
    await _refresh(hass, coord)
    assert coord.data["bfpir"].diagnosis == "sleeping"
    assert not coord.data["bfpir"].problem
    # Forced battery device never reported, still inside its first period
    assert coord.data["bfplug"].diagnosis == "sleeping"

    # Silent for longer than the timeout -> stale (a problem)
    coord._last_contact["bfpir"] -= 25 * 3600
    coord._waiting_since["bfplug"] -= 25 * 3600
    await _refresh(hass, coord)
    assert coord.data["bfpir"].diagnosis == "stale" and coord.data["bfpir"].problem
    assert coord.data["bfplug"].diagnosis == "stale"
    st = _state(hass, entry, f"{entry.entry_id}_devices_with_problems")[0]
    assert st.state == "2"
    assert st.attributes["unit_of_measurement"] == "devices"  # translated unit


async def test_battery_state_enum_and_ip_sensor(hass, no_udp):
    """Official Tuya 'battery_state' enum counts as battery; IP sensor only when known."""
    tuya = MockConfigEntry(domain="tuya", data={})
    tuya.add_to_hass(hass)
    balcony = _add_device(
        hass, tuya, "tuya", "bfbalcony", "sensor.balcony_sensor", "Balcony Sensor"
    )
    er.async_get(hass).async_get_or_create(
        "sensor",
        "tuya",
        "bfbalconybattery_state",
        suggested_object_id="balcony_sensor_battery_state",
        config_entry=tuya,
        device_id=balcony.id,
        translation_key="battery_state",
    )
    hass.states.async_set("sensor.balcony_sensor", "24")
    lt = MockConfigEntry(
        domain="localtuya",
        data={
            "devices": {
                "bfplug": {
                    "device_id": "bfplug",
                    "friendly_name": "Plug",
                    "host": "192.0.2.5",
                }
            }
        },
    )
    lt.add_to_hass(hass)
    _add_device(hass, lt, "localtuya", "local_bfplug", "switch.plug", "Plug")
    hass.states.async_set("switch.plug", "on")

    entry, coord = await _setup(hass, {})
    assert coord.data["bfbalcony"].battery is True
    assert coord.data["bfplug"].battery is False

    ids = {
        e.unique_id
        for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    }
    assert "bfplug_ip" in ids and "bfbalcony_ip" not in ids

    # Starts broadcasting later -> IP sensor shows up
    coord._on_broadcast(
        Broadcast("bfbalcony", "192.0.2.99", "3.3", None, time.time(), {})
    )
    await _refresh(hass, coord)
    ids = {
        e.unique_id
        for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    }
    assert "bfbalcony_ip" in ids


async def test_last_contact_is_throttled(hass, no_udp):
    """Connected devices don't rewrite 'last contact' every refresh."""
    lt = MockConfigEntry(
        domain="localtuya",
        data={
            "devices": {
                "bfp": {
                    "device_id": "bfp",
                    "friendly_name": "Plug",
                    "host": "192.0.2.5",
                }
            }
        },
    )
    lt.add_to_hass(hass)
    _add_device(hass, lt, "localtuya", "local_bfp", "switch.plug", "Plug")
    hass.states.async_set("switch.plug", "on")

    clock = [1_000_000.0]
    with patch("custom_components.tuya_health.coordinator.time.time", lambda: clock[0]):
        entry, coord = await _setup(hass, {"grace_period": 0, "contact_interval": 15})
        coord.started_at = clock[0] - 3600
        first = coord.data["bfp"].last_contact

        clock[0] += 5 * 60  # 5 min later, still connected: unchanged
        await _refresh(hass, coord)
        assert coord.data["bfp"].last_contact == first

        clock[0] += 11 * 60  # 16 min after the first value: moves
        await _refresh(hass, coord)
        moved = coord.data["bfp"].last_contact
        assert moved.timestamp() == clock[0]

        clock[0] += 60  # connected, 1 min later: unchanged
        await _refresh(hass, coord)
        assert coord.data["bfp"].last_contact == moved
        seen_at = clock[0]

        clock[0] += 30  # drops: shows exactly the last time it was seen
        hass.states.async_set("switch.plug", STATE_UNAVAILABLE)
        await _refresh(hass, coord)
        assert coord.data["bfp"].last_contact.timestamp() == seen_at

        clock[0] += 120  # comes back: moves right away
        hass.states.async_set("switch.plug", "on")
        await _refresh(hass, coord)
        assert coord.data["bfp"].last_contact.timestamp() == clock[0]

    st, _ = _state(hass, entry, "bfp_diagnosis")
    from homeassistant.helpers.entity import entity_sources  # noqa: F401

    ent = hass.data["entity_components"]["sensor"].get_entity(st.entity_id)
    assert "last_report" in ent._unrecorded_attributes


async def test_last_seen_attribute_and_optional_sensor(hass, no_udp):
    """'Last seen' only moves on connection changes; the timestamp sensor is opt-in."""
    lt = MockConfigEntry(
        domain="localtuya",
        data={
            "devices": {
                "bfp": {
                    "device_id": "bfp",
                    "friendly_name": "Plug",
                    "host": "192.0.2.5",
                }
            }
        },
    )
    lt.add_to_hass(hass)
    _add_device(hass, lt, "localtuya", "local_bfp", "switch.plug", "Plug")
    hass.states.async_set("switch.plug", "on")

    clock = [2_000_000.0]
    with patch("custom_components.tuya_health.coordinator.time.time", lambda: clock[0]):
        entry, coord = await _setup(hass, {"grace_period": 0})
        coord.started_at = clock[0] - 3600

        ids = {
            e.unique_id
            for e in er.async_entries_for_config_entry(
                er.async_get(hass), entry.entry_id
            )
        }
        assert "bfp_last_contact" not in ids  # off by default

        conn = _state(hass, entry, "bfp_connection")[0]
        assert conn.attributes["last_seen"] is None  # connected: nothing to show
        last_change = conn.last_updated

        clock[0] += 60  # still connected: the Connection state is not rewritten
        await _refresh(hass, coord)
        assert _state(hass, entry, "bfp_connection")[0].last_updated == last_change
        seen_at = clock[0]

        clock[0] += 30  # drops: last_seen is the last refresh it was available
        hass.states.async_set("switch.plug", STATE_UNAVAILABLE)
        await _refresh(hass, coord)
        conn = _state(hass, entry, "bfp_connection")[0]
        assert (
            conn.attributes["last_seen"]
            == datetime.fromtimestamp(seen_at, UTC).isoformat()
        )
        frozen = conn.last_updated

        clock[0] += 300  # still down: frozen, no new writes
        await _refresh(hass, coord)
        assert _state(hass, entry, "bfp_connection")[0].last_updated == frozen
        summary = _state(hass, entry, f"{entry.entry_id}_devices_with_problems")[0]
        assert summary.attributes["details"][0]["last_seen"] is not None

    # Opt in: the timestamp sensor is created
    hass.config_entries.async_update_entry(entry, options={"last_contact_sensor": True})
    await hass.async_block_till_done()
    ids = {
        e.unique_id
        for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    }
    assert "bfp_last_contact" in ids

    # Opt out again: the entity is NOT removed from the registry
    hass.config_entries.async_update_entry(
        entry, options={"last_contact_sensor": False}
    )
    await hass.async_block_till_done()
    ids = {
        e.unique_id
        for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    }
    assert "bfp_last_contact" in ids


async def test_tuya_room_vacuum(hass, no_udp):
    """Tuya Room Vacuum: judged by the vacuum entity only, never as a battery device."""
    tv = MockConfigEntry(
        domain="tuya_room_vacuum",
        title="Robot",
        data={"device_id": "bfvac", "host": "192.0.2.40", "protocol_version": "3.3"},
    )
    tv.add_to_hass(hass)
    robot = _add_device(hass, tv, "tuya_room_vacuum", "bfvac", "vacuum.robot", "Robot")
    ent_reg = er.async_get(hass)
    # Stays available while the robot is offline (stored history)
    ent_reg.async_get_or_create(
        "sensor",
        "tuya_room_vacuum",
        "bfvac_last_cleaned_1",
        suggested_object_id="robot_last_cleaned_kitchen",
        config_entry=tv,
        device_id=robot.id,
        original_device_class="timestamp",
    )
    ent_reg.async_get_or_create(
        "sensor",
        "tuya_room_vacuum",
        "bfvac_battery",
        suggested_object_id="robot_battery",
        config_entry=tv,
        device_id=robot.id,
        original_device_class="battery",
    )
    hass.states.async_set("vacuum.robot", "docked")
    hass.states.async_set(
        "sensor.robot_last_cleaned_kitchen", "2026-12-20T10:00:00+00:00"
    )
    hass.states.async_set("sensor.robot_battery", "100")

    entry, coord = await _setup(hass, {"grace_period": 0})
    assert coord.providers == ["tuya_room_vacuum"]
    vac = coord.data["bfvac"]
    assert vac.sources == ["tuya_room_vacuum"]
    assert vac.has_local_source and not vac.battery
    assert vac.configured_ip == "192.0.2.40" and vac.configured_version == "3.3"
    assert vac.entity_ids == ["vacuum.robot"]
    assert vac.diagnosis == "ok"
    assert _state(hass, entry, "bfvac_diagnosis")[1].device_id == robot.id

    # Robot unreachable; the history sensor stays available but must not count
    hass.states.async_set("vacuum.robot", STATE_UNAVAILABLE)
    await _refresh(hass, coord)
    assert coord.data["bfvac"].diagnosis == "offline"

    # Seen on the LAN at its configured IP: local key or protocol problem
    coord._on_broadcast(
        Broadcast("bfvac", "192.0.2.40", "3.3", None, time.time() + 120, {})
    )
    await _refresh(hass, coord)
    assert coord.data["bfvac"].diagnosis == "key_or_protocol"


async def test_config_flow_with_room_vacuum_only(hass):
    MockConfigEntry(domain="tuya_room_vacuum", data={"device_id": "x"}).add_to_hass(
        hass
    )
    r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert r["type"] == "form"


def _add_pir(hass, provider="tuya"):
    """A battery motion sensor, with its battery level."""
    entry = MockConfigEntry(domain=provider, data={})
    entry.add_to_hass(hass)
    pir = _add_device(hass, entry, provider, "bfpir", "binary_sensor.pir", "PIR")
    er.async_get(hass).async_get_or_create(
        "sensor",
        provider,
        "bfpir_battery",
        suggested_object_id="pir_battery",
        config_entry=entry,
        device_id=pir.id,
        original_device_class="battery",
    )


PIR_STATES = {"binary_sensor.pir": "off", "sensor.pir_battery": "80"}


def _load_states(hass, states):
    """What Home Assistant does when an integration (re)loads its entities."""
    for entity_id in states:
        hass.states.async_set(entity_id, STATE_UNAVAILABLE, {"restored": True})
    for entity_id, value in states.items():
        hass.states.async_set(entity_id, value)


async def _restart(hass, entry, states):
    """Restart: Tuya Health starts again and every entity is written again."""
    assert await hass.config_entries.async_unload(entry.entry_id)
    _load_states(hass, states)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return hass.data[DOMAIN][entry.entry_id]


async def test_restart_does_not_reset_battery_silence(hass, no_udp, freezer):
    """A dead battery device becomes stale even if HA restarts every day."""
    _add_pir(hass)
    _load_states(hass, PIR_STATES)
    entry, coord = await _setup(hass, {})
    assert coord.data["bfpir"].diagnosis == "ok"

    freezer.tick(20 * 3600)
    coord = await _restart(hass, entry, PIR_STATES)
    assert coord.data["bfpir"].diagnosis == "ok"  # 20 h of silence

    freezer.tick(5 * 3600)
    await _refresh(hass, coord)
    assert coord.data["bfpir"].diagnosis == "stale"  # 25 h, restart in between


async def test_restart_does_not_reset_never_heard_device(hass, no_udp, freezer):
    """A battery device that never reported gets one full period, not one per restart."""
    tuya = MockConfigEntry(domain="tuya", data={})
    tuya.add_to_hass(hass)
    _add_device(hass, tuya, "tuya", "bfquiet", "sensor.quiet", "Quiet")
    states = {"sensor.quiet": STATE_UNAVAILABLE}
    _load_states(hass, states)
    entry, coord = await _setup(hass, {"battery_devices": ["bfquiet"]})
    assert coord.data["bfquiet"].diagnosis == "sleeping"

    freezer.tick(20 * 3600)
    coord = await _restart(hass, entry, states)
    freezer.tick(5 * 3600)
    await _refresh(hass, coord)
    assert coord.data["bfquiet"].diagnosis == "stale"


async def test_contacts_are_saved_while_running(hass, no_udp, freezer, hass_storage):
    """The contacts must survive a power cut, not only a clean shutdown."""
    _add_pir(hass)
    _load_states(hass, PIR_STATES)
    await _setup(hass, {})
    for _ in range(40):  # 20 minutes of normal operation
        freezer.tick(30)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert "bfpir" in hass_storage["tuya_health.last_contact"]["data"]["last_contact"]


async def test_real_reports_after_restart_count(hass, no_udp, freezer):
    """A new value, or any report once things settle, still counts after a restart."""
    _add_pir(hass)
    _load_states(hass, PIR_STATES)
    entry, coord = await _setup(hass, {})

    # The value changed while HA was down: that is a real report
    freezer.tick(20 * 3600)
    coord = await _restart(hass, entry, {**PIR_STATES, "sensor.pir_battery": "79"})
    freezer.tick(20 * 3600)
    await _refresh(hass, coord)
    assert coord.data["bfpir"].diagnosis == "ok"

    # Same value again, long after loading: a real report too
    hass.states.async_set("binary_sensor.pir", "off")
    await _refresh(hass, coord)
    freezer.tick(20 * 3600)
    await _refresh(hass, coord)
    assert coord.data["bfpir"].diagnosis == "ok"

    # A sleeping device that wakes up with the same value is a real report
    hass.states.async_set("binary_sensor.pir", STATE_UNAVAILABLE)
    await _refresh(hass, coord)
    hass.states.async_set("binary_sensor.pir", "off")
    await _refresh(hass, coord)
    freezer.tick(20 * 3600)
    await _refresh(hass, coord)
    assert coord.data["bfpir"].diagnosis == "ok"


async def test_reloading_the_tuya_integration_does_not_count(hass, no_udp, freezer):
    """Reloading only the Tuya integration writes cached values too."""
    _add_pir(hass)
    _load_states(hass, PIR_STATES)
    _, coord = await _setup(hass, {})
    freezer.tick(20 * 3600)
    await _refresh(hass, coord)
    _load_states(hass, PIR_STATES)
    await _refresh(hass, coord)
    freezer.tick(5 * 3600)
    await _refresh(hass, coord)
    assert coord.data["bfpir"].diagnosis == "stale"


async def test_upgrade_keeps_the_stored_contact(hass, no_udp, freezer, hass_storage):
    """Data saved by v0.1.7 has no entity values: the first start is not a report."""
    hass_storage["tuya_health.last_contact"] = {
        "version": 1,
        "minor_version": 1,
        "key": "tuya_health.last_contact",
        "data": {"last_contact": {"bfpir": time.time() - 30 * 3600}},
    }
    _add_pir(hass)
    _load_states(hass, PIR_STATES)
    _, coord = await _setup(hass, {})
    assert coord.data["bfpir"].diagnosis == "stale"


def _add_plug(hass, version="3.3"):
    """A LocalTuya plug, connected."""
    lt = MockConfigEntry(
        domain="localtuya",
        data={
            "devices": {
                "bfplug": {
                    "device_id": "bfplug",
                    "friendly_name": "Plug",
                    "host": "192.0.2.5",
                    "protocol_version": version,
                }
            }
        },
    )
    lt.add_to_hass(hass)
    _add_device(hass, lt, "localtuya", "local_bfplug", "switch.plug", "Plug")
    hass.states.async_set("switch.plug", "on")


async def _run(hass, coord, freezer, minutes, broadcasting, version="3.3"):
    """Let time pass, with the plug announcing itself on the LAN or not."""
    for _ in range(minutes):
        freezer.tick(60)
        if broadcasting:
            coord._on_broadcast(
                Broadcast("bfplug", "192.0.2.5", version, None, time.time(), {})
            )
        await _refresh(hass, coord)


async def test_unplugged_device_is_not_a_key_problem(hass, no_udp, freezer):
    """Its last broadcast is still recent, but it came from before the loss."""
    _add_plug(hass)
    _, coord = await _setup(hass, {})
    await _run(hass, coord, freezer, 5, broadcasting=True)
    hass.states.async_set("switch.plug", STATE_UNAVAILABLE)
    await _refresh(hass, coord)
    for _ in range(12):
        await _run(hass, coord, freezer, 1, broadcasting=False)
        assert coord.data["bfplug"].diagnosis in ("ok", "offline")
    assert coord.data["bfplug"].diagnosis == "offline"


def _issue(hass):
    return ir.async_get(hass).async_get_issue(DOMAIN, "key_or_protocol_bfplug")


async def test_local_key_issue(hass, no_udp, freezer):
    """Raised after 15 minutes, withdrawn when the device connects again."""
    _add_plug(hass)
    _, coord = await _setup(hass, {})
    await _run(hass, coord, freezer, 5, broadcasting=True)

    hass.states.async_set("switch.plug", STATE_UNAVAILABLE)
    await _refresh(hass, coord)
    await _run(hass, coord, freezer, 10, broadcasting=True)
    assert coord.data["bfplug"].diagnosis == "key_or_protocol"
    assert _issue(hass) is None  # too early

    await _run(hass, coord, freezer, 10, broadcasting=True)
    issue = _issue(hass)
    assert issue.translation_key == "local_key"
    assert issue.translation_placeholders == {
        "name": "Plug",
        "integration": "LocalTuya",
        "ip": "192.0.2.5",
    }

    hass.states.async_set("switch.plug", "on")
    await _refresh(hass, coord)
    assert _issue(hass) is None


async def test_protocol_version_issue_and_unload(hass, no_udp, freezer):
    """A different announced version gets its own text; unloading withdraws it."""
    _add_plug(hass, version="3.3")
    entry, coord = await _setup(hass, {})
    hass.states.async_set("switch.plug", STATE_UNAVAILABLE)
    await _refresh(hass, coord)
    await _run(hass, coord, freezer, 25, broadcasting=True, version="3.4")
    issue = _issue(hass)
    assert issue.translation_key == "protocol_version"
    assert issue.translation_placeholders["configured"] == "3.3"
    assert issue.translation_placeholders["announced"] == "3.4"

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert _issue(hass) is None


async def test_ip_change_raises_no_issue(hass, no_udp, freezer):
    """An IP change is routine with dynamic DHCP: diagnosis only, no notice."""
    _add_plug(hass)
    _, coord = await _setup(hass, {})
    hass.states.async_set("switch.plug", STATE_UNAVAILABLE)
    for _ in range(30):
        freezer.tick(60)
        coord._on_broadcast(
            Broadcast("bfplug", "192.0.2.99", "3.3", None, time.time(), {})
        )
        await _refresh(hass, coord)
    assert coord.data["bfplug"].diagnosis == "ip_changed"
    assert not ir.async_get(hass).issues


async def test_ip_change_is_a_problem_only_when_disconnected(hass, no_udp, freezer):
    _add_plug(hass)
    entry, coord = await _setup(hass, {})
    summary = f"{entry.entry_id}_devices_with_problems"
    coord._on_broadcast(Broadcast("bfplug", "192.0.2.99", "3.3", None, time.time(), {}))
    await _refresh(hass, coord)
    assert coord.data["bfplug"].diagnosis == "ip_changed"
    assert _state(hass, entry, "bfplug_problem")[0].state == "off"
    assert _state(hass, entry, summary)[0].state == "0"

    hass.states.async_set("switch.plug", STATE_UNAVAILABLE)
    await _refresh(hass, coord)
    freezer.tick(4 * 60)
    await _refresh(hass, coord)
    assert coord.data["bfplug"].diagnosis == "ip_changed"
    assert _state(hass, entry, "bfplug_problem")[0].state == "on"
    assert _state(hass, entry, summary)[0].state == "1"


async def test_options_flow(hass, no_udp):
    """The options dialog opens, lists the devices and saves."""
    _add_plug(hass)
    entry, _ = await _setup(hass, {})
    r = await hass.config_entries.options.async_init(entry.entry_id)
    assert r["type"] == "form"
    r = await hass.config_entries.options.async_configure(
        r["flow_id"],
        {
            "providers": ["localtuya"],
            "grace_period": 5,
            "broadcast_timeout": 10,
            "last_contact_sensor": False,
            "contact_interval": 15,
            "battery_timeout": 48,
            "battery_devices": [],
            "excluded_devices": ["bfplug"],
        },
    )
    assert r["type"] == "create_entry"
    await hass.async_block_till_done()
    assert entry.options["battery_timeout"] == 48
    assert hass.data[DOMAIN][entry.entry_id].data == {}
