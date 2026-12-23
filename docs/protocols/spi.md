---
description: "Identify an SPI flash, read it and dump it to a raw image, as flashrom and a Bus Pirate do."
search_fr: mémoire flash, lecture, extraction, puce
search:
  boost: 3
---

# SPI

Act as the SPI master in front of a flash chip: identify it, read it, dump it, and (on virtual
targets) write it, its registers, or any raw transaction. This is what you do with `flashrom` and
a clip, or a Bus Pirate.

!!! lab "Try it on an Espilon lab"
    The [SPI NOR Flash Read-Lock Unlock](https://learn.espilon.net/learn/labs/lab-spi-flash-unlock) lab on Espilon
    Learn runs this protocol. Start the lab, then point `probe` at the port its panel shows. Against
    the lab, the commands of this page run without `--backend` and `--target`.

    ```console
    $ export ESP_PROBE=tcp://espilon.net:PORT
    $ probe info
    $ probe spi id
    $ probe spi read --addr 0x0 --len 16
    ```

    `PORT` is the number on the lab's panel. In PowerShell, the first line is:

    ```powershell
    $env:ESP_PROBE="tcp://espilon.net:PORT"
    ```

| Property | Value |
|---|---|
| Shape | `transaction` |
| Verbs | `scan`, `spi` (`id`, `read`, `write`, `reg`, `xfer`, `dump`) |
| Real backend | [`ftdi`](../hardware/ftdi.md), FT232H or FT2232H (extra `[ftdi]`), **experimental**, read path only |
| Capture | no sniff: `spi dump` writes a raw binary image, optionally a transaction pcap |
| Reference | [`probe spi`](../reference/cli/spi.md) |

## Identify and read

```console
$ probe spi id
$ probe scan
$ probe spi read --addr 0x0 --len 16
```

`spi id` sends RDID (`0x9F`) and prints the JEDEC id, with the manufacturer, part and size when
they are known:

```text
jedec=0xef4018  mfg=Winbond  capacity=16 MiB  name=W25Q128JV
```

`spi read` prints the bytes in hex. Addresses are 24-bit: the first 16 MiB of a chip.

## Dump the flash

```console
$ probe spi dump --len 0x1000000 -w flash.bin
$ probe spi dump --addr 0x10000 --len 0x100000 -w app.bin --pcap session.pcap
```

`dump` reads in chunks and writes a raw image, the same bytes `flashrom -r` writes; then use
`binwalk`, `esptool image_info` or a hex editor. A dump is capped at 32 MiB and must fit in the
24-bit address range; anything larger is refused before the first read. `--pcap` adds a
transaction log (link type 148, `DLT_USER1`).

## Write, registers, raw transactions

```console
$ probe spi write --addr 0x1000 --hex deadbeef
$ probe spi reg status
$ probe spi reg status --write 00
$ probe spi xfer --hex 9f000000
```

- `spi write` is a page program at an address; the target applies the same rules as a chip (write
  enable, protected regions).
- `spi reg NAME` reads a register; `--write HEX` writes it. Each target has its own names, often
  `status`, `status2` or `security`. As on a real chip, a register write may need the write enable
  first: `probe spi reg wren --write 00`, then your write.
- `spi xfer` is the escape hatch: it clocks your bytes out (MOSI) and prints what came back
  (MISO), same length. `9f000000` is an RDID by hand.

These three are served by virtual targets. On the real `ftdi` backend they are not implemented yet
and are refused with one line; nothing is sent to the chip.

## Chip-selects

`--cs N` addresses another chip on the same bus, when the target announces more than one
(`probe info`). Without `--cs`, chip-select 0. A chip-select the target does not announce is
refused.

## Capture: none, and why {#why-no-sniff}

A master does not sniff the bus it drives; listening to someone else's SPI bus is a logic
analyser's job. `sniff`, `inject` and `replay` are refused on SPI.

## From the tools you know

| You would type | With probe |
|---|---|
| `flashrom -p ft2232_spi:type=232H` (probe) | `probe --backend ftdi spi id` |
| `flashrom -p ft2232_spi:type=232H -r flash.bin` | `probe --backend ftdi spi dump --len 0x1000000 -w flash.bin` |
| Bus Pirate `[0x9f r:3]` | `probe spi xfer --hex 9f000000` |
