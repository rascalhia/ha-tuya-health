# Tuya Health

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/rascalhia/ha-tuya-health/main/custom_components/tuya_health/brand/dark_logo.png">
  <img src="https://raw.githubusercontent.com/rascalhia/ha-tuya-health/main/custom_components/tuya_health/brand/logo.png" alt="Tuya Health logo" height="96">
</picture>

[![Validate](https://github.com/rascalhia/ha-tuya-health/actions/workflows/validate.yml/badge.svg)](https://github.com/rascalhia/ha-tuya-health/actions/workflows/validate.yml)

A Home Assistant integration that tracks the health of your **Tuya Wi-Fi devices**. It is especially useful when the devices are blocked from the internet at the firewall and controlled locally.

It works with these integrations, alone or together:

| Integration | Domain | Kind |
|---|---|---|
| [LocalTuya](https://github.com/rospogrigio/localtuya) / [hass-localtuya](https://github.com/xZetsubou/hass-localtuya) | `localtuya` | local |
| [Tuya Local](https://github.com/make-all/tuya-local) | `tuya_local` | local |
| [Xtend Tuya](https://github.com/azerty9971/xtend_tuya) | `xtend_tuya` | cloud |
| [Tuya (official)](https://www.home-assistant.io/integrations/tuya/) | `tuya` | cloud |
| [Tuya Room Vacuum](https://github.com/rascalhia/ha-tuya-room-vacuum) | `tuya_room_vacuum` | local |

For Tuya Room Vacuum, only the vacuum entity tells whether the robot is reachable: its history sensors and map stay available while the robot is offline. Robot vacuums are never treated as battery devices, since they stay on Wi-Fi on their dock.

Devices are discovered automatically from those integrations. You don't need to list them yourself. Devices you disabled in Home Assistant, and disabled integration entries, are skipped. If the same device appears in more than one integration, it is merged into one record, and the local integration's data takes priority.

## Screenshots

The summary of all your devices:

<img src="https://raw.githubusercontent.com/rascalhia/ha-tuya-health/main/assets/screenshots/summary.png" alt="Tuya Health device page with 3 devices with problems and 12 monitored devices" width="560">

A plug that LocalTuya lost because it got a new IP:

<img src="https://raw.githubusercontent.com/rascalhia/ha-tuya-health/main/assets/screenshots/device.png" alt="Diagnostic section of a plug, with the connection diagnosis showing IP changed" width="560">

The screenshots come from a demo installation with fictional devices.

## How it works

Tuya Health never opens a connection to your devices. Port 6668 stays with your local integration. It cross-checks three sources:

1. **Integration data:** the IP and protocol version configured in LocalTuya or Tuya Local. The cloud integrations don't provide these.
2. **Entity states:** if all of a device's entities from that integration are `unavailable`, the integration lost the device.
3. **UDP broadcasts** on ports 6666, 6667 and 7000: every Tuya device announces its `gwId`, IP and version on the LAN every few seconds, for protocols 3.1 through 3.5. Tuya Health only listens, using `SO_REUSEPORT`, so it coexists with LocalTuya.

## Diagnosis

| Integration status | Broadcast | Broadcast IP | Diagnosis |
|---|---|---|---|
| connected | — | same, or no broadcast | `ok` |
| connected | yes | different from configured | `ip_changed` (information only, not a problem) |
| lost | yes | different | `ip_changed` |
| lost (local integration) | yes | same | `key_or_protocol` (local key changed or wrong version) |
| lost (cloud integration only) | yes | — | `cloud_unreachable` (device is on the LAN, the cloud path is broken) |
| lost | no | — | `offline` |
| no enabled entities | — | — | `no_entities` |

Battery devices are handled separately (see below), with two extra states: `sleeping` (not a problem) and `stale`.

A device only counts as having a problem after the **grace period** (default: 3 min). For the first few minutes after Home Assistant starts, the diagnosis is `starting`.

To tell a device that refuses the connection from one that was just unplugged, `key_or_protocol` and `cloud_unreachable` need a broadcast received after the connection was lost.

## Repairs

When a device stays in `key_or_protocol` for 15 minutes, Home Assistant shows a notice under **Settings → System → Repairs** with what to do: update the local key, or change the protocol version when the device announces a different one. The notice goes away by itself once the device connects again.

<img src="https://raw.githubusercontent.com/rascalhia/ha-tuya-health/main/assets/screenshots/repair.png" alt="Repair notice for a plug that refuses the local connection, with the steps to fix it" width="500">

An IP change doesn't raise a notice, since it is routine on networks without fixed DHCP leases. The *Connection diagnosis* sensor still shows it, and it only counts as a problem if the integration also loses the device.

## Battery devices

Battery devices sleep between reports, don't broadcast on the LAN and may show as `unavailable` while they doze. Judging them like a smart plug would flag them all the time, so Tuya Health treats them differently:

- **Detection:** a device counts as battery powered when its Tuya integration exposes a battery entity: battery level, battery state (`low`/`middle`/`high`, as the official Tuya integration does) or battery voltage. Disabled battery entities count too. Devices without one can be marked by hand in the options.
- **Last contact:** the last time any of its entities reported a value, even an unchanged one. Being available doesn't count, and broadcasts are not expected. Neither do the cached values that Home Assistant writes again when it starts or when the Tuya integration is reloaded: for the first 2 minutes, only a changed value counts.
- **Diagnosis:** `ok` while available, `sleeping` while unavailable but within the **battery timeout** (default: 24 h), and `stale` once it stays silent longer than that. Only `stale` counts as a problem.

Some healthy devices stay silent for days, such as a contact sensor on a window nobody opens. If they show up as `stale`, raise the battery timeout.

## Entities

The per-device sensors are attached to **the device created by the Tuya integration**, under Diagnostic:

| Entity | Description |
|---|---|
| Connection | `connectivity` binary sensor; attributes `sources`, `available_entities`, `unavailable_since` and `last_seen` (when the integration last reached the device; empty while connected, so it only changes when the connection drops or comes back) |
| Connection problem | `problem` binary sensor; attribute `diagnosis` |
| Connection diagnosis | enum sensor; attributes `battery_powered`, `last_report`, `configured_ip`, `broadcast_ip`, `configured_version`, `broadcast_version`, `version_mismatch`, `sources` |
| Last contact | **optional, off by default** (see options). Timestamp of the last sign of life (integration connected or broadcast seen); kept across restarts. While connected it moves at most once per *update interval* (default: 15 min); it moves right away when the connection drops or comes back |
| IP | broadcast IP, falling back to the configured IP; only created once the device has a known IP |
| Last broadcast | timestamp; disabled by default because it changes every ~5 s and would fill the recorder |

There are also two summary sensors on the "Tuya Health" device:

- **Devices with problems** (`sensor.tuya_health_devices_with_problems`): a count, with the attributes `devices` (names) and `details` (name, diagnosis, sources, IPs, last seen), plus `udp_ports_ok` / `udp_ports_failed`.
- **Monitored devices** (`sensor.tuya_health_monitored_devices`): a count, with `connected`, `broadcasting`, `battery_powered`, `by_source` and `providers`.

> Entity IDs are generated in your Home Assistant language when the entities are first created. Check the real IDs under Settings → Entities.

## Installation

Requires Home Assistant 2025.8 or newer. The tests run on that release and on the latest one, every week and on every change.

1. HACS → Custom repositories → `https://github.com/rascalhia/ha-tuya-health`, category **Integration**. Alternatively, copy `custom_components/tuya_health` into `/config/custom_components/`.
2. Restart Home Assistant.
3. Settings → Devices & services → Add integration → **Tuya Health**.

### Options

<img src="https://raw.githubusercontent.com/rascalhia/ha-tuya-health/main/assets/screenshots/options.png" alt="Tuya Health options dialog" width="400">

- **Integrations to monitor:** defaults to every supported integration that is installed.
- **Grace period:** minutes a device may be unavailable before it is flagged.
- **Broadcast timeout:** minutes without a broadcast before a device is considered gone from the LAN.
- **Create last contact sensors:** off by default, because a timestamp sensor writes to the recorder. Without it, `last_seen` on the *Connection* sensor still tells when a device was last reached. Turning it off doesn't delete existing sensors: Home Assistant shows them as no longer provided, and you can remove them by hand.
- **Last contact sensor update interval:** how often *Last contact* may move while a device is connected.
- **Battery timeout:** hours a battery device may stay silent before it is `stale`.
- **Treat as battery powered:** devices to handle as battery devices, besides the auto-detected ones.
- **Ignored devices:** devices you don't want to monitor at all.

## Daily report example

A message template that lists the devices with problems:

```jinja
{%- set tuya = state_attr('sensor.tuya_health_devices_with_problems', 'details') or [] %}
{%- set label = {'offline': 'offline', 'ip_changed': 'IP changed', 'key_or_protocol': 'local key/protocol', 'cloud_unreachable': 'cloud unreachable', 'no_entities': 'no entities', 'stale': 'no report (battery)'} %}
{%- if tuya | count > 0 %}
📶 Tuya Wi-Fi devices with problems:
{%- for d in tuya %}
- {{ d.name }}: {{ label.get(d.diagnosis, d.diagnosis) }}
{%- endfor %}
{%- endif %}
```

To include that section only when something is wrong:

```yaml
condition: numeric_state
entity_id: sensor.tuya_health_devices_with_problems
above: 0
```

## Brand images

The icon and logo ship with the integration, in `custom_components/tuya_health/brand`. Home Assistant shows them from version 2026.3 onwards; older versions keep the placeholder. The SVG sources are in `assets/brand`.

This is an independent project, not affiliated with or endorsed by Tuya.

## Development

```bash
pip install pytest-homeassistant-custom-component
pytest tests
```

## License

MIT
