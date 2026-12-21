---
description: "Which protocols probe drives on real hardware in 1.0, through which backend, and what was validated on physical devices."
search_fr: matériel réel, adaptateur, carte
---

# Real hardware

The same verbs that drive a virtual target drive a real device: pick the backend with `--backend`
and the device with `--target`. Each real backend starts a `probe-bridge` daemon on loopback for
its device and keeps it between commands; nothing else changes on the client side.

## What runs on real hardware

Every protocol runs against Espilon labs and simulated targets through the default `virtual`
backend. The status says what a real device has done: **validated** on which hardware (and what is
still to run), **validated on vcan** (the kernel's virtual CAN, no physical adapter yet),
**experimental** (shipped, never run on a real device) or **virtual only** (no real backend in
1.0).

| Protocol | Status on real hardware | Real backend | Espilon lab |
|---|---|---|---|
| UART | validated on the native USB console of an ESP32-C6, final pass pending; USB-UART adapters not validated yet | `serial` | [U-Boot Debug Header Secrets](https://learn.espilon.net/learn/labs/lab-uart-bootloader) |
| CAN | validated on vcan, no physical adapter yet | `socketcan` | [CAN UDS Security Access](https://learn.espilon.net/learn/labs/lab-can-uds-unlock) |
| BLE GATT | validated on an ESP32-C6, final pass pending | `hci` | [BLE Smart Lock](https://learn.espilon.net/learn/labs/lab-ble-smart-lock) |
| SPI flash | experimental: never run on a real chip yet | `ftdi` | [SPI NOR Flash Read-Lock Unlock](https://learn.espilon.net/learn/labs/lab-spi-flash-unlock) |
| JTAG | virtual only; a real backend in 1.1 | not yet | [JTAG Debug Unlock](https://learn.espilon.net/learn/labs/lab-jtag-debug-unlock) |
| I2C | virtual only; a real backend in 1.1 | not yet | no lab yet |
| Zigbee | virtual only; a real backend later in 1.x | not yet | [Zigbee On/Off and Network-Key Recovery](https://learn.espilon.net/learn/labs/lab-zigbee-onoff) |
| sub-GHz | virtual only; a real backend later in 1.x | not yet | [Sub-GHz Fixed-Code Remote Replay](https://learn.espilon.net/learn/labs/lab-subghz-remote-replay) |
| ESP32 eFuse and secure boot | virtual only, by design: a real eFuse burn is irreversible | virtual only, by design | [ESP32 Secure Boot Hardening](https://learn.espilon.net/learn/labs/lab-esp32-secure-boot) |

**Final pass pending** means: every case of the backend passed on a pre-release of probe, and the
same cases are still to be played again on a released version.
[Tested hardware](validation.md) has every case, command and result.

## Backends

An experimental backend says so: `probe info` prints `backend: ftdi (experimental)` and every
command prints one warning line on stderr when it opens.

| Backend | Protocol | Target | Extra | Status |
|---|---|---|---|---|
| `virtual` | all | `tcp://host:port` | none | the default: labs and simulated targets |
| `serial` | `uart` | a tty, e.g. `/dev/ttyACM0`, `/dev/ttyUSB0` | none | validated on the native USB console of an ESP32-C6, final pass pending; USB-UART adapters not yet ([details](validation.md#serial)) |
| `socketcan` | `can` | a SocketCAN interface, e.g. `can0`, `vcan0` | none | validated on vcan, no physical adapter yet ([details](validation.md#socketcan)) |
| `hci` | `ble` (GATT) | a BLE address or advertised name | `[hci]` | validated on an ESP32-C6, final pass pending ([details](validation.md#hci)) |
| `ftdi` | `spi` | a pyftdi URL, default `ftdi://ftdi:232h/1` | `[ftdi]` | experimental: never run on a real chip yet ([details](validation.md#ftdi-spi)) |

**On Windows**, `serial` drives COM ports (`--target COM3`) and `uart console` runs in the Windows
console: run on a Windows Server 2022 virtual machine wired to a simulated board, not on a real
USB-UART adapter yet ([serial on Windows](validation.md#serial-on-windows)). `socketcan`, `hci` and
`ftdi` are Linux only and refused there in one line. **macOS** is not validated yet: the code for
`serial` (`/dev/cu.*` devices) is there; `socketcan` and `hci` are refused.

`i2c`, `jtag`, `zigbee`, `subghz` and `esp` have no real backend in 1.0: they run against virtual
targets only. What comes next is on the [Roadmap](../roadmap.md). `esp` stays virtual by choice:
burning a real eFuse is irreversible; on silicon, use Espressif's `espefuse` and `espsecure`.

## Per backend

- [serial](serial.md): UART adapters and native USB consoles.
- [socketcan](socketcan.md): Linux CAN interfaces.
- [hci](hci.md): real BLE GATT through BlueZ.
- [ftdi](ftdi.md): SPI through an FT232H or FT2232H.
