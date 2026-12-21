"""Passive listener for Tuya UDP broadcasts.

Tuya devices announce {gwId, ip, version, ...} on the LAN every few seconds.
We only listen: nothing is ever sent to the devices, so we never compete for
the TCP connection (port 6668) held by LocalTuya / Tuya Local.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import md5
import json
import logging
import socket
import struct
import time

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .const import UDP_KEY_SEED, UDP_PORT_ENCRYPTED, UDP_PORT_PLAIN, UDP_PORT_V35

_LOGGER = logging.getLogger(__name__)

# Not a security choice: this is how every Tuya device derives the key of
# its LAN broadcast, and the seed is public. We only decrypt what devices
# already announce to the whole network; nothing secret is protected here.
UDP_KEY = md5(UDP_KEY_SEED).digest()

PREFIX_55AA = 0x000055AA
PREFIX_6699 = 0x00006699


@dataclass
class Broadcast:
    """A received announcement."""

    dev_id: str
    ip: str
    version: str | None
    product_key: str | None
    received_at: float  # time.time()
    raw: dict


def _ecb_decrypt(data: bytes) -> bytes:
    # AES-ECB is weak, but it is the mode Tuya devices use for protocol 3.1-3.4
    # broadcasts. Decoding them requires it; we never encrypt anything with it.
    decryptor = Cipher(algorithms.AES(UDP_KEY), modes.ECB()).decryptor()
    plain = decryptor.update(data) + decryptor.finalize()
    pad = plain[-1]
    if 1 <= pad <= 16 and plain.endswith(bytes([pad]) * pad):
        plain = plain[:-pad]
    return plain


def decode_packet(msg: bytes) -> dict | None:
    """Decode a Tuya broadcast (3.1, 3.3, 3.4 or 3.5) into its JSON payload."""
    if len(msg) < 20:
        return None
    prefix = struct.unpack(">I", msg[:4])[0]

    try:
        if prefix == PREFIX_55AA:
            # prefix(4) seq(4) cmd(4) len(4) [retcode(4)] payload crc(4) suffix(4)
            length = struct.unpack(">I", msg[12:16])[0]
            payload = msg[16 : 16 + length - 8]
            if (
                len(payload) >= 4
                and struct.unpack(">I", payload[:4])[0] & 0xFFFFFF00 == 0
            ):
                payload = payload[4:]
            if payload[:1] != b"{":
                payload = _ecb_decrypt(payload)
        elif prefix == PREFIX_6699:
            # prefix(4) unk(2) seq(4) cmd(4) len(4) | iv(12) ciphertext tag(16) | suffix(4)
            length = struct.unpack(">I", msg[14:18])[0]
            header = msg[4:18]
            body = msg[18 : 18 + length]
            iv, ciphertext = body[:12], body[12:]
            payload = AESGCM(UDP_KEY).decrypt(iv, ciphertext, header)
            if (
                len(payload) >= 4
                and struct.unpack(">I", payload[:4])[0] & 0xFFFFFF00 == 0
            ):
                payload = payload[4:]
        else:
            # Some old firmwares send only the encrypted block, without a header
            payload = _ecb_decrypt(msg)

        payload = payload.rstrip(b"\x00")
        data = json.loads(payload.decode("utf-8", errors="ignore"))
    except Exception:
        return None

    if not isinstance(data, dict) or "gwId" not in data:
        return None
    return data


class _Protocol(asyncio.DatagramProtocol):
    def __init__(self, callback: Callable[[Broadcast], None]) -> None:
        self._callback = callback

    def datagram_received(self, data: bytes, addr) -> None:
        decoded = decode_packet(data)
        if decoded is None:
            return
        self._callback(
            Broadcast(
                dev_id=str(decoded.get("gwId")),
                ip=str(decoded.get("ip") or addr[0]),
                version=str(decoded["version"]) if decoded.get("version") else None,
                product_key=decoded.get("productKey"),
                received_at=time.time(),
                raw=decoded,
            )
        )


class BroadcastListener:
    """Opens the three UDP sockets with SO_REUSEPORT (coexists with LocalTuya)."""

    def __init__(self, callback: Callable[[Broadcast], None]) -> None:
        self._callback = callback
        self._transports: list[asyncio.BaseTransport] = []
        self.ports_ok: list[int] = []
        self.ports_failed: dict[int, str] = {}

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        for port in (UDP_PORT_PLAIN, UDP_PORT_ENCRYPTED, UDP_PORT_V35):
            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                if hasattr(socket, "SO_REUSEPORT"):
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                # Tuya devices broadcast to 255.255.255.255, which a socket bound
                # to a single interface address doesn't receive. The socket is
                # receive-only: it never replies, and anything that isn't a valid
                # Tuya announcement is dropped.
                sock.bind(("0.0.0.0", port))
                sock.setblocking(False)
                transport, _ = await loop.create_datagram_endpoint(
                    lambda: _Protocol(self._callback), sock=sock
                )
                self._transports.append(transport)
                self.ports_ok.append(port)
            except OSError as err:
                self.ports_failed[port] = str(err)
                _LOGGER.warning(
                    "Could not listen on UDP port %s (%s). "
                    "The integration keeps working without broadcasts on that port",
                    port,
                    err,
                )

    def stop(self) -> None:
        for transport in self._transports:
            transport.close()
        self._transports.clear()
