"""Escuta passiva dos broadcasts UDP dos aparelhos Tuya.

Os aparelhos Tuya anunciam {gwId, ip, version, ...} na rede local a cada
poucos segundos. Só escutamos: nada é enviado aos aparelhos, então não
disputamos a conexão TCP (porta 6668) que o LocalTuya mantém aberta.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from hashlib import md5
import json
import logging
import socket
import struct
import time
from collections.abc import Callable

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .const import UDP_KEY_SEED, UDP_PORT_ENCRYPTED, UDP_PORT_PLAIN, UDP_PORT_V35

_LOGGER = logging.getLogger(__name__)

UDP_KEY = md5(UDP_KEY_SEED).digest()

PREFIX_55AA = 0x000055AA
PREFIX_6699 = 0x00006699


@dataclass
class Broadcast:
    """Um anúncio recebido."""

    dev_id: str
    ip: str
    version: str | None
    product_key: str | None
    received_at: float  # time.time()
    raw: dict


def _ecb_decrypt(data: bytes) -> bytes:
    decryptor = Cipher(algorithms.AES(UDP_KEY), modes.ECB()).decryptor()
    plain = decryptor.update(data) + decryptor.finalize()
    pad = plain[-1]
    if 1 <= pad <= 16 and plain.endswith(bytes([pad]) * pad):
        plain = plain[:-pad]
    return plain


def decode_packet(msg: bytes) -> dict | None:
    """Decodifica um broadcast Tuya (3.1, 3.3, 3.4 ou 3.5). Retorna o JSON."""
    if len(msg) < 20:
        return None
    prefix = struct.unpack(">I", msg[:4])[0]

    try:
        if prefix == PREFIX_55AA:
            # prefix(4) seq(4) cmd(4) len(4) [retcode(4)] payload crc(4) suffix(4)
            length = struct.unpack(">I", msg[12:16])[0]
            payload = msg[16 : 16 + length - 8]
            if len(payload) >= 4 and struct.unpack(">I", payload[:4])[0] & 0xFFFFFF00 == 0:
                payload = payload[4:]
            if payload[:1] != b"{":
                payload = _ecb_decrypt(payload)
        elif prefix == PREFIX_6699:
            # prefix(4) unk(2) seq(4) cmd(4) len(4) | iv(12) cifrado tag(16) | suffix(4)
            length = struct.unpack(">I", msg[14:18])[0]
            header = msg[4:18]
            body = msg[18 : 18 + length]
            iv, ciphertext = body[:12], body[12:]
            payload = AESGCM(UDP_KEY).decrypt(iv, ciphertext, header)
            if len(payload) >= 4 and struct.unpack(">I", payload[:4])[0] & 0xFFFFFF00 == 0:
                payload = payload[4:]
        else:
            # Alguns firmwares antigos mandam só o bloco cifrado, sem cabeçalho
            payload = _ecb_decrypt(msg)

        payload = payload.rstrip(b"\x00")
        data = json.loads(payload.decode("utf-8", errors="ignore"))
    except Exception:  # noqa: BLE001 - pacote estranho da rede, só ignorar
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
    """Abre os três sockets UDP com SO_REUSEPORT (convive com o LocalTuya)."""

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
                    "Não consegui escutar a porta UDP %s (%s). "
                    "A integração segue funcionando sem o broadcast dessa porta",
                    port,
                    err,
                )

    def stop(self) -> None:
        for transport in self._transports:
            transport.close()
        self._transports.clear()
