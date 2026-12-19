# Tuya Health

[![Validate](https://github.com/rascalhia/ha-tuya-health/actions/workflows/validate.yml/badge.svg)](https://github.com/rascalhia/ha-tuya-health/actions/workflows/validate.yml)

Integração para o Home Assistant que vigia a saúde dos aparelhos Tuya Wi-Fi controlados pelo **LocalTuya**. Serve principalmente quando os aparelhos estão bloqueados da internet no firewall.

Os aparelhos são descobertos sozinhos: a integração lê a configuração do LocalTuya. Não é preciso cadastrar nada.

## Como funciona

A integração cruza três fontes, sem nunca abrir conexão com os aparelhos (a porta 6668 continua só com o LocalTuya):

1. **Configuração do LocalTuya**: IP e versão de protocolo cadastrados.
2. **Estado das entidades do LocalTuya**: se todas estão `unavailable`, a conexão local caiu.
3. **Broadcast UDP** (portas 6666, 6667 e 7000): todo aparelho Tuya anuncia `gwId`, IP e versão na rede a cada poucos segundos. A integração só escuta, com `SO_REUSEPORT`, e convive com o LocalTuya.

## Diagnóstico

| Conexão LocalTuya | Broadcast | IP do broadcast | Diagnóstico |
|---|---|---|---|
| conectado | — | igual ou sem broadcast | `ok` |
| conectado | sim | diferente do cadastrado | `ip_mudou` (aviso antes de cair) |
| caiu | sim | diferente | `ip_mudou` |
| caiu | sim | igual | `chave_ou_protocolo` (local key trocada ou versão errada) |
| caiu | não | — | `offline` |
| sem entidades ativas | — | — | `sem_entidades` |

Uma queda só vira problema depois da **carência** (padrão: 3 min). Nos primeiros minutos depois de o HA iniciar, o diagnóstico é `iniciando`.

## Entidades

Os sensores de cada aparelho entram **no mesmo dispositivo que o LocalTuya criou**, na seção Diagnóstico:

- `binary_sensor.<aparelho>_conexao_local` (conectividade)
- `binary_sensor.<aparelho>_problema_de_conexao` (problema; atributo `diagnostico`)
- `sensor.<aparelho>_diagnostico_de_conexao` (enum; atributos com IP cadastrado e IP do broadcast, versão cadastrada e versão do broadcast, e `versao_divergente`)
- `sensor.<aparelho>_ultimo_contato` (timestamp; sobrevive a reinícios)
- `sensor.<aparelho>_ip`
- `sensor.<aparelho>_ultimo_broadcast` (desativado por padrão: muda a cada ~5 s)

E dois sensores de resumo no dispositivo "Tuya Health":

- `sensor.tuya_health_aparelhos_com_problema`: quantidade, com os atributos `aparelhos` (nomes) e `detalhes` (lista com nome, diagnóstico, IPs e último contato), além das portas UDP que abriram ou falharam.
- `sensor.tuya_health_aparelhos_monitorados`

> Os entity_ids saem no idioma do HA no momento da criação. Confira o nome real em Configurações → Entidades.

## Instalação

1. HACS → Repositórios personalizados → `https://github.com/rascalhia/ha-tuya-health`, categoria **Integração**. Outra opção é copiar `custom_components/tuya_health` para o `/config/custom_components/`.
2. Reinicie o HA.
3. Configurações → Dispositivos e serviços → Adicionar integração → **Tuya Health**.
4. Nas opções, ajuste a carência e o tempo sem broadcast, e marque os aparelhos que devem ser ignorados (os que dormem por bateria, por exemplo).

## No relatório das 19h

Trecho para colar na mensagem da automação "Alerta - Baterias e Zigbee":

```jinja
{%- set tuya = state_attr('sensor.tuya_health_aparelhos_com_problema', 'detalhes') or [] %}
{%- set rotulo = {'offline': 'offline', 'ip_mudou': 'IP mudou', 'chave_ou_protocolo': 'local key/protocolo', 'sem_entidades': 'sem entidades'} %}
{%- if tuya | count > 0 %}
📶 Tuya Wi-Fi com problema:
{%- for d in tuya %}
- {{ d.nome }}: {{ rotulo.get(d.diagnostico, d.diagnostico) }}
{%- endfor %}
{%- endif %}
```

E, se quiser, uma condição para incluir essa parte só quando houver problema:

```yaml
condition: numeric_state
entity_id: sensor.tuya_health_aparelhos_com_problema
above: 0
```

## Testes

```bash
pip install pytest-homeassistant-custom-component
pytest tests
```
