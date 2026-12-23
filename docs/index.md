---
title: "probe, the physical-layer CLI"
description: "probe drives BLE, CAN, UART, Zigbee, JTAG, SPI, I2C, sub-GHz and the ESP32 eFuses with one set of commands, against an Espilon lab, a simulated target or real hardware."
search:
  boost: 2
---

# probe, the physical-layer CLI

![Espilon probe banner: the pixel sigma mark of Espilon, then "ESPILON / probe, physical-layer CLI, probe.espilon.net"](assets/brand/probe-banner.png){ .esp-banner width="1188" height="336" loading="eager" }

<p class="esp-lead">One command line to capture, inject, replay and read registers on radio and
hardware buses: the same commands against an Espilon lab, a simulated device and, for UART and
BLE, the real one, and CAN through SocketCAN (validated on vcan); every capture a standard pcap for
Wireshark.</p>

## What it does

<div class="esp-cases" markdown>
<div class="esp-case" markdown>

### Capture a bus to a pcap

A CAN bus, a Zigbee channel or a sub-GHz band, for a bounded time, then open it in Wireshark.
[CAN](protocols/can.md), [Zigbee](protocols/zigbee.md), [Sub-GHz](protocols/subghz.md).

```console
$ probe --backend socketcan --target can0 sniff -w bus.pcap -t 10
$ tshark -r bus.pcap
```

[Real hardware](hardware/index.md#what-runs-on-real-hardware): CAN through `socketcan` (validated
on vcan); Zigbee and sub-GHz on labs and simulated targets only in 1.0.

</div>
<div class="esp-case" markdown>

### Inject a frame, replay a capture

Send one crafted frame, or play a capture back exactly as it was heard.
[CAN](protocols/can.md#replay), [Sub-GHz](protocols/subghz.md#replay-a-fixed-code).

```console
$ probe --backend socketcan --target can0 can send 0x7df 02010c
$ probe replay -r fob.pcap
```

[Real hardware](hardware/index.md#what-runs-on-real-hardware): CAN through `socketcan`; sub-GHz
on labs and simulated targets only in 1.0.

</div>
<div class="esp-case" markdown>

### Read registers, dump a chip

An I2C EEPROM, an SPI flash, the memory of a halted core, to a raw image.
[I2C](protocols/i2c.md), [SPI](protocols/spi.md), [JTAG](protocols/jtag.md).

```console
$ probe i2c read --addr 0x50 --reg 0x00 -n 16
$ probe spi dump --len 0x1000000 -w flash.bin
```

[Real hardware](hardware/index.md#what-runs-on-real-hardware): SPI through `ftdi`, experimental
(never run on a real chip yet); I2C and JTAG on labs and simulated targets in 1.0, a real backend
in 1.1.

</div>
<div class="esp-case" markdown>

### Talk to a UART console

Send a command and get its answer in a script, or hold an interactive console.
[UART](protocols/uart.md).

```console
$ probe --backend serial --target /dev/ttyACM0 uart send help
$ probe --backend serial --target /dev/ttyACM0 uart console
```

[Real hardware](hardware/index.md#what-runs-on-real-hardware): `serial`, validated on the native
USB console of an ESP32-C6; USB-UART adapters not validated yet.

</div>
<div class="esp-case" markdown>

### Read and write BLE GATT

List a peripheral's characteristics, read them, write them, on one held link.
[BLE](protocols/ble.md).

```console
$ probe --backend hci --target my-lock gatt enum
$ probe --backend hci --target my-lock gatt write 0x0014 01
```

[Real hardware](hardware/index.md#what-runs-on-real-hardware): `hci`, validated on an ESP32-C6.

</div>
<div class="esp-case" markdown>

### Simulate your own device

Serve a device you model in Python on the probe wire, and check that it speaks the protocol.
[Write a target](server/write-a-target.md).

```console
$ python my_target.py
$ python -m espilon_probe.bridges.wirecheck tcp://127.0.0.1:41000 --strict
```

</div>
</div>

The same verbs drive every protocol, with the same flags, output and exit codes. Only `--backend`
and `--target` change between a lab and a real device; the client is pure Python standard library.

## Install it and try it

```console
$ pip install espilon-probe
$ probe demo
```

[Install](getting-started/install.md) has the Windows PowerShell commands. `probe demo` starts a
toy BLE lock bundled with the tool and drives it with the real client: no hardware, nothing to
configure.

![probe demo: a toy BLE lock driven by the real client, no hardware](assets/demos/probe-demo@2x.gif){ width="792" }

## On an Espilon lab

Start with the [probe tutorial: your first five minutes](https://learn.espilon.net/learn/labs/lab-probe-tutorial) lab on Espilon Learn: no points,
about five minutes, a welcome board on a serial console that walks you through your first
commands. Then the [U-Boot Debug Header Secrets](https://learn.espilon.net/learn/labs/lab-uart-bootloader) lab. Each [protocol page](protocols/index.md) that
has a lab starts with it. Start the lab, then point `probe` at the port its panel shows:

```console
$ export ESP_PROBE=tcp://espilon.net:PORT
$ probe info
```

`PORT` is the number on the lab's panel. In PowerShell, the first line is:

```powershell
$env:ESP_PROBE="tcp://espilon.net:PORT"
```

A real session on the probe tutorial lab of Espilon Learn, recorded on 2026-12-20 with the
client: the pairing code is that session's own, each lab start makes a new one, and the flag is
masked here. The board keeps its state between two commands, so `status` sees the LED that
`led on` switched:

```{.console .no-copy .esp-notab}
$ export ESP_PROBE=tcp://espilon.net:PORT
$ probe info
backend: virtual   protocol: uart   shape: stream   verbs: scan,uart   server: espilon-lab-kit/1.0.0
$ probe uart read

  _________
  \             E S P I L O N
   \            welcome board
   /
  /________     physical-layer CLI · probe.espilon.net

  boot: welcome board rev A, uart 115200 8N1
  boot: console ready. You are talking to it through probe.
  boot: type 'help' to see what this board can do.
  boot: docs at probe.espilon.net (FR: probe.espilon.net/fr/)

welcome>
$ probe uart send "led on"
welcome> led on
led: on
welcome>
$ probe uart send status
welcome> status
welcome board rev A
  line      uart 115200 8N1
  uptime    00:00:24
  led       on
  pairing   5FA1-8FDF
  claimed   no
welcome>
$ probe uart send "claim 5FA1-8FDF"
welcome> claim 5FA1-8FDF
pairing code 5FA1-8FDF accepted.

  flag      ESPILON{...}

Submit it on the lab page. Then, two next steps:
  1. a real console: the beginner lab "U-Boot Debug Header Secrets"
     (lab-uart-bootloader), same uart verbs, and a baud to find
  2. the documentation: probe.espilon.net (FR: probe.espilon.net/fr/)
welcome>
```

Coming in 1.1: [the shell](getting-started/shell.md), a prompt where you paste the lab's address once,
then type `send led on` or `read 0x0003`.

What each protocol does on real hardware today, and what was validated on it, is on
[Real hardware](hardware/index.md#what-runs-on-real-hardware).

## Where to go next

| You want to | Read |
|---|---|
| Drive your first target | [Your first target](getting-started/first-target.md) |
| See the prompt for labs coming in 1.1 | [The shell](getting-started/shell.md) |
| Understand backends, shapes and captures | [Concepts](concepts.md) |
| Use a real adapter (serial, SocketCAN, BLE, FT232H) | [Real hardware](hardware/index.md) and [Tested hardware](hardware/validation.md) |
| Put a device on the network for `probe` | [Deploy probe-bridge](server/probe-bridge.md) |
| Simulate your own device | [Write a target](server/write-a-target.md) |
| Implement a server in another language | [Wire protocol v1](reference/wire-protocol.md) |
| Know what is not in 1.0 | [Roadmap](roadmap.md) |

## What `probe` is not

`probe` does live I/O and normalized capture. Captures are standard pcap, analysed with the tools
you already use (tshark, Wireshark). It is not a dissector, and it does not handle IP protocols,
which have their own mature clients.
