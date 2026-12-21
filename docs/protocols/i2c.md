---
description: "Sweep an I2C bus, read and write device registers and dump an EEPROM, as i2c-tools do."
search_fr: EEPROM, registre, lecture, capteur
search:
  boost: 3
---

# I2C

Act as the I2C master: sweep the bus for devices, read and write their registers, dump an EEPROM.
This is what you do with `i2cdetect`, `i2cget`, `i2cset` and `i2cdump`, or a Bus Pirate.

!!! lab "No Espilon lab for I2C yet"
    There is no I2C lab on Espilon Learn yet. The commands of this page run against any virtual
    target that offers I2C, such as one you write yourself ([Write a
    target](../server/write-a-target.md)), with `ESP_PROBE` pointing at it.

| Property | Value |
|---|---|
| Shape | `transaction` |
| Verbs | `scan`, `i2c` (`scan`, `read`, `write`, `reg`, `dump`) |
| Real backend | none in 1.0: virtual targets only (I2C through `ftdi` is planned for 1.1, see the [Roadmap](../roadmap.md)) |
| Capture | no sniff: `i2c dump` writes a raw binary image, optionally a transaction pcap |
| Reference | [`probe i2c`](../reference/cli/i2c.md) |

## Find the devices

```console
$ probe scan
$ probe i2c scan
```

Both sweep the 7-bit addresses and list the ones that acknowledge, as `i2cdetect` does.

## Read and write

```console
$ probe i2c read --addr 0x50 --reg 0x00 -n 16
$ probe i2c read --addr 0x48 -n 2
$ probe i2c write --addr 0x50 --reg 0x10 --hex 0102
$ probe i2c reg config
$ probe i2c reg config --write 01
```

- `--addr` is the 7-bit device address, hex or decimal.
- `--reg` sets the register (or memory) pointer first: a write of the pointer, then the read or the
  write. Without it, the read starts where the device's pointer is.
- `i2c reg NAME` reads a register the target names; `--write HEX` writes it.

## Dump an EEPROM

```console
$ probe i2c dump --addr 0x50 -w eeprom.bin
$ probe i2c dump --addr 0x50 --size 0x2000 -w eeprom.bin --pcap session.pcap
```

`dump` reads the whole EEPROM in bounded chunks to a raw image. The size comes from `--size`, or
from the size the bus sweep reported; it is capped at 32 MiB. `--pcap` adds a transaction log
(link type 151, `DLT_USER4`).

## Capture: none, and why {#why-no-sniff}

A master does not sniff the bus it drives: `sniff`, `inject` and `replay` are refused on I2C.

## From the tools you know

| You would type | With probe |
|---|---|
| `i2cdetect -y 1` | `probe i2c scan` |
| `i2cget -y 1 0x48 0x00 w` | `probe i2c read --addr 0x48 --reg 0x00 -n 2` |
| `i2cset -y 1 0x50 0x10 0x01` | `probe i2c write --addr 0x50 --reg 0x10 --hex 01` |
| `eeprog -r 0:8192 /dev/i2c-1 0x50 > eeprom.bin` | `probe i2c dump --addr 0x50 --size 0x2000 -w eeprom.bin` |
