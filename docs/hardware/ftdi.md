---
description: "The experimental ftdi backend: read an SPI flash through an FT232H or FT2232H with pyftdi."
search_fr: adaptateur SPI, mémoire flash, expérimental
search:
  boost: 2
---

# ftdi

Reads an SPI flash chip through an FTDI MPSSE adapter (FT232H, FT2232H), with pyftdi. This is how
you pull the external flash of an ESP32 board, a router or any device with a SOIC-8 NOR chip.
Needs the `[ftdi]` extra and libusb.

!!! warning "Status: experimental, never run on a real chip yet"
    **Experimental** in `probe`: it has **never been run against a real chip**. `probe` says so on
    stderr each time it opens it, and `probe info` shows `backend: ftdi (experimental)`. The read
    path is implemented and tested against a simulated adapter only; treat a dump as unverified
    until you compare it with a second read (or with `flashrom`). See
    [Tested hardware](validation.md#ftdi-spi).

## Install

```console
$ pip install 'espilon-probe[ftdi]'
```

pyftdi talks to the adapter through libusb (`apt install libusb-1.0-0` on Debian/Ubuntu). Without
the extra, `--backend ftdi` fails with one line that names the command above.

## Use it

```console
$ probe --backend ftdi info
$ probe --backend ftdi spi id
$ probe --backend ftdi spi read --addr 0x0 --len 256
$ probe --backend ftdi --spi-hz 1M spi dump --len 0x400000 -w flash.bin
```

- `--target` is a pyftdi URL; the default `ftdi://ftdi:232h/1` is the first FT232H. For the first
  interface of an FT2232H: `--target ftdi://ftdi:2232h/1`.
- `--spi-hz` sets the SPI clock for that command (`1M`, `500k`, `4000000`); without it the clock
  is 6 MHz. Slow it down for long wires or a clip.
- `spi id` reads the JEDEC id (`0x9F`) and names the part when it is a common one (Winbond,
  Macronix, GigaDevice); an unknown part shows just its id.
- `spi dump` reads in chunks to a raw binary image, the same bytes `flashrom -r` writes.

## What works on real hardware, and what does not

| Verb | On `ftdi` |
|---|---|
| `info`, `scan` | yes |
| `spi id` | yes (RDID `0x9F`) |
| `spi read`, `spi dump` | yes (READ `0x03`, 24-bit addresses: the first 16 MiB) |
| `spi write`, `spi reg`, `spi xfer` | not implemented yet: refused with one line, nothing is sent |
| `--cs` other than 0 | refused: one chip-select |

A chip that does not answer is an error (`no SPI chip answered`), never a made-up id of `0xffffff`.

## Permissions

The adapter is a USB device: give your user access with a udev rule rather than running as root,
for example in `/etc/udev/rules.d/11-ftdi.rules`:

```text
SUBSYSTEM=="usb", ATTR{idVendor}=="0403", ATTR{idProduct}=="6014", GROUP="plugdev", MODE="0660"
```

`6014` is the FT232H, `6010` the FT2232H. Reload with `sudo udevadm control --reload` and replug.

## Wiring an SPI flash (FT232H)

3.3 V only. With the target board powered off, or the chip isolated, through a SOIC-8 clip:

| FT232H | Flash (SOIC-8) |
|---|---|
| AD0 (SCK) | CLK (pin 6) |
| AD1 (MOSI) | DI (pin 5) |
| AD2 (MISO) | DO (pin 2) |
| AD3 (CS) | /CS (pin 1) |
| GND | GND (pin 4) |
| 3.3 V | VCC (pin 8), only if the board is not powered |

Hold /WP (pin 3) and /HOLD (pin 7) high (tie them to VCC). On an ESP32 board the chip shares the
bus with the SoC: keep the SoC in reset while you read, or the two masters fight.

## Coming in 1.1

I2C through the same adapter, and the write path once the read path has passed a hardware
validation. See the [Roadmap](../roadmap.md).

The verbs themselves are on [SPI](../protocols/spi.md).
