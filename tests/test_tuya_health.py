import json
import os
import struct
import binascii
from unittest.mock import patch

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.helpers import device_registry as dr, entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tuya_health.udp import UDP_KEY, Broadcast, decode_packet
from custom_components.tuya_health.const import DOMAIN

PAYLOAD = {"ip": "10.10.0.51", "gwId": "bf123abc", "active": 2, "ability": 0,
           "mode": 0, "encrypt": True, "productKey": "keyxyz", "version": "3.3"}


def _pkt_55aa(payload: dict) -> bytes:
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
    assert decode_packet(head + raw + b"\0\0\0\0" + struct.pack(">I", 0xAA55))["ip"] == "10.10.0.51"


def test_decode_v35():
    assert decode_packet(_pkt_6699({**PAYLOAD, "version": "3.5"}))["version"] == "3.5"


def test_decode_garbage():
    assert decode_packet(b"\x00" * 64) is None
    assert decode_packet(b"oi") is None


async def test_full_flow(hass):
    lt = MockConfigEntry(domain="localtuya", data={"devices": {
        "bf123abc": {"device_id": "bf123abc", "friendly_name": "Tomada Adega",
                     "host": "10.10.0.51", "local_key": "x", "protocol_version": "3.3"},
        "bf999zzz": {"device_id": "bf999zzz", "friendly_name": "Lâmpada Varanda",
                     "host": "10.10.0.60", "local_key": "y", "protocol_version": "3.3"},
    }})
    lt.add_to_hass(hass)
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    for dev_id, eid in (("bf123abc", "switch.tomada_adega"), ("bf999zzz", "light.lampada_varanda")):
        device = dev_reg.async_get_or_create(config_entry_id=lt.entry_id,
                                             identifiers={("localtuya", f"local_{dev_id}")},
                                             name=dev_id)
        domain, obj = eid.split(".")
        ent_reg.async_get_or_create(domain, "localtuya", f"local_{dev_id}_1",
                                    suggested_object_id=obj, config_entry=lt, device_id=device.id)
    hass.states.async_set("switch.tomada_adega", "on")
    hass.states.async_set("light.lampada_varanda", "off")

    entry = MockConfigEntry(domain=DOMAIN, data={}, options={"grace_period": 0}, unique_id=DOMAIN)
    entry.add_to_hass(hass)
    patcher = patch("custom_components.tuya_health.udp.BroadcastListener.start")
    patcher.start()
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coord = hass.data[DOMAIN][entry.entry_id]
    coord.started_at -= 3600

    # Entidades penduradas no aparelho do LocalTuya
    ents = er.async_entries_for_config_entry(ent_reg, entry.entry_id)
    print(sorted(e.entity_id for e in ents))
    adega_dev = dev_reg.async_get_device(identifiers={("localtuya", "local_bf123abc")})
    assert any(e.device_id == adega_dev.id for e in ents)

    def diag(name):
        e = next(x for x in ents if x.unique_id == f"{name}_diagnostico")
        return hass.states.get(e.entity_id)

    assert diag("bf123abc").state == "ok"

    # 1) cai, sem broadcast -> offline
    hass.states.async_set("switch.tomada_adega", STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    await coord.async_refresh(); await hass.async_block_till_done()
    assert diag("bf123abc").state == "offline"

    # 2) aparece anunciando no mesmo IP -> chave/protocolo
    import time
    coord._on_broadcast(Broadcast("bf123abc", "10.10.0.51", "3.4", None, time.time(), {}))
    await coord.async_refresh(); await hass.async_block_till_done()
    s = diag("bf123abc")
    assert s.state == "chave_ou_protocolo"
    assert s.attributes["versao_divergente"] is True

    # 3) anuncia IP novo -> ip_mudou
    coord._on_broadcast(Broadcast("bf123abc", "10.10.0.77", "3.3", None, time.time(), {}))
    await coord.async_refresh(); await hass.async_block_till_done()
    assert diag("bf123abc").state == "ip_mudou"

    summary = [x for x in ents if x.unique_id.endswith("_com_problema")][0]
    st = hass.states.get(summary.entity_id)
    print(summary.entity_id, st.state, st.attributes)
    assert st.state == "1" and st.attributes["aparelhos"] == ["Tomada Adega"]

    # 4) volta -> ok (mas ainda IP divergente => ip_mudou, pois config diz .51)
    hass.states.async_set("switch.tomada_adega", "on")
    await hass.async_block_till_done()
    await coord.async_refresh(); await hass.async_block_till_done()
    assert diag("bf123abc").state == "ip_mudou"

    # exclusão via opções
    hass.config_entries.async_update_entry(entry, options={"grace_period": 0, "excluded_devices": ["bf999zzz"]})
    await hass.async_block_till_done()
    coord = hass.data[DOMAIN][entry.entry_id]
    assert "bf999zzz" not in coord.data
    assert await hass.config_entries.async_unload(entry.entry_id)
    patcher.stop()


async def test_config_flow(hass):
    r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert r["type"] == "abort" and r["reason"] == "no_localtuya"
    MockConfigEntry(domain="localtuya", data={"devices": {}}).add_to_hass(hass)
    r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert r["type"] == "form"
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {})
    assert r["type"] == "create_entry"
