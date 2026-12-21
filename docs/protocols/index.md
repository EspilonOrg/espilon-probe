---
description: "The protocols probe drives, with their shape, their verbs and their real backend in 1.0, one page each."
search_fr: protocoles, bus matériels, radio
search:
  boost: 3
---

# Protocols

One page per protocol: what it models, its verbs with examples, the capture it writes, its real
backend, and the commands of the tools you know it replaces. Every option of every verb is in the
[CLI reference](../reference/cli/index.md); the rules they all share are in
[Protocol conventions](../protocol-conventions.md).

| Protocol | Shape | Verbs | Real backend in 1.0 |
|---|---|---|---|
| [BLE](ble.md) | `transaction` through `hci`, `packet` with `op` on a virtual lab | `scan`, `gatt` | `hci` |
| [CAN](can.md) | `packet` | `scan`, `sniff`, `inject`, `replay` (`probe can` is shorthand over them) | `socketcan` |
| [UART](uart.md) | `stream` | `scan`, `uart` | `serial` |
| [Zigbee / 802.15.4](zigbee.md) | `packet` | `scan`, `sniff`, `inject`, `replay` | none |
| [JTAG](jtag.md) | `transaction` | `scan`, `jtag` | none |
| [SPI](spi.md) | `transaction` | `scan`, `spi` | `ftdi` (experimental) |
| [I2C](i2c.md) | `transaction` | `scan`, `i2c` | none |
| [ESP32 eFuse and secure boot](esp.md) | `op_console` | `scan`, `esp`, `uart` (the boot log) | none, by choice |
| [Sub-GHz](subghz.md) | `packet` | `scan`, `sniff`, `inject`, `replay`, `subghz` | none |

The exact verbs a target offers are the ones `probe info` lists: a virtual lab may announce a
different set (a BLE lab can be a packet target with the `gatt` group).

Terminal recordings of `probe` driving demo targets (`probe --help` and `info`, a Zigbee scan and
sniff, BLE GATT on a lock, an SPI flash dump, a BLE vault unlocked over the protocol) are in the
repository's [`demo/`](https://github.com/EspilonOrg/espilon-probe/tree/main/demo) folder, each
with the script that recorded it.
