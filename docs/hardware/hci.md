---
description: "The hci backend: drive a real BLE peripheral's GATT server through BlueZ, with this machine's adapter as the central."
search_fr: adaptateur Bluetooth, BlueZ
search:
  boost: 2
---

# hci

Drives a real BLE peripheral's GATT server, with this machine's Bluetooth adapter as the central,
through BlueZ. Linux only. Needs the `[hci]` extra, which installs bleak.

!!! info "Status: validated on an ESP32-C6, final pass pending"
    With the host's built-in Intel AX201 as the central and an ESP32-C6-DevKitC-1 as the
    peripheral, every case passed on a pre-release of probe, after the fixes it found, the unplug
    and a btmon trace of `--no-response` included; the same cases are still to be played again on
    a released version. A USB BLE dongle has not been validated. Details, commands and
    captures: [Tested hardware](validation.md#hci).

## Install

```console
$ pip install 'espilon-probe[hci]'
```

Without the extra, `--backend hci` fails with one line that names this command.

## Use it

```console
$ probe --backend hci scan -t 5
$ probe --backend hci --target probe-gatt info
$ probe --backend hci --target probe-gatt gatt enum
$ probe --backend hci --target probe-gatt gatt read 0x000f
$ probe --backend hci --target probe-gatt gatt write 0x0012 01020304
$ probe --backend hci --target probe-gatt gatt write --no-response 0x0012 01020304
```

- `scan` needs no target: it lists the advertising devices for `-t` seconds (3 by default, or
  `ESP_PROBE_SCAN_SECS`); `-c N` stops as soon as N devices were seen.
- `gatt` needs `--target`: a BLE address, or the name the peripheral advertises.
- A characteristic is named by its handle (`0x000f`) or by its UUID as `gatt enum` prints it.
- `gatt write` sends a Write Request and waits for the peripheral's answer; `--no-response` sends
  a Write Command instead.

## One connection, held across commands

The first `gatt` command for a target starts a background `probe-bridge` that connects to the
peripheral and keeps the connection. The following commands reuse it, so a write that unlocks
something and the read after it happen on the same link, as they would in one gatttool session.
The bridge disconnects and exits after 120 s without a command.

## Errors

An ATT error from the peripheral is printed with its code and name, exit status 1:

```text
probe: ATT error 0x02 (Read Not Permitted)
```

A target that does not advertise within the scan window:

```text
probe: op 'gatt.enum' failed: no advertising BLE peripheral named 'absent-xyz' found
```

## Prerequisites and permissions

- BlueZ running (`bluetoothctl show` lists a powered controller).
- Access to BlueZ over D-Bus, which a desktop session has. On a headless machine or for a service
  user, the group your distribution's BlueZ D-Bus policy allows (often `bluetooth`).
- No root, no pairing: `probe` neither pairs nor bonds.

## Known limits

- `probe` uses BlueZ's default adapter (usually `hci0`); there is no adapter selection in 1.0.
- GATT only: `sniff`, `inject` and `replay` are refused on `hci`. Sniffing BLE needs a dedicated
  sniffer and is on the [Roadmap](../roadmap.md).
- `gatt enum` lists every characteristic, including the standard ones (Service Changed and
  friends), sorted by handle.

The verbs themselves are on [BLE](../protocols/ble.md).
