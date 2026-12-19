"""Constantes da integração Tuya Health."""

from __future__ import annotations

DOMAIN = "tuya_health"
LOCALTUYA_DOMAIN = "localtuya"

PLATFORMS = ["binary_sensor", "sensor"]

# Opções
CONF_BROADCAST_TIMEOUT = "broadcast_timeout"  # minutos sem broadcast para "sumiu da rede"
CONF_GRACE_PERIOD = "grace_period"  # minutos indisponível antes de virar problema
CONF_EXCLUDED = "excluded_devices"

DEFAULT_BROADCAST_TIMEOUT = 10
DEFAULT_GRACE_PERIOD = 3

UPDATE_INTERVAL_SECONDS = 30

# Portas de broadcast dos aparelhos Tuya
UDP_PORT_PLAIN = 6666  # protocolo 3.1 (JSON puro)
UDP_PORT_ENCRYPTED = 6667  # 3.3 / 3.4 (AES-ECB com chave fixa)
UDP_PORT_V35 = 7000  # 3.5 (AES-GCM)

# Chave pública usada por TODOS os aparelhos Tuya para cifrar o broadcast UDP.
# Não é segredo: é a mesma no tinytuya e no próprio LocalTuya.
UDP_KEY_SEED = b"yGAdlopoPVldABfn"

# Diagnósticos (valores do sensor enum)
DIAG_OK = "ok"
DIAG_STARTING = "iniciando"
DIAG_OFFLINE = "offline"
DIAG_IP_CHANGED = "ip_mudou"
DIAG_KEY_OR_PROTOCOL = "chave_ou_protocolo"
DIAG_NO_ENTITIES = "sem_entidades"

DIAGNOSES = [
    DIAG_OK,
    DIAG_STARTING,
    DIAG_OFFLINE,
    DIAG_IP_CHANGED,
    DIAG_KEY_OR_PROTOCOL,
    DIAG_NO_ENTITIES,
]

PROBLEM_DIAGNOSES = {DIAG_OFFLINE, DIAG_IP_CHANGED, DIAG_KEY_OR_PROTOCOL, DIAG_NO_ENTITIES}

STORAGE_VERSION = 1
STORAGE_KEY = f"{DOMAIN}.last_contact"
