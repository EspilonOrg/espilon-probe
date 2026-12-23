---
description: "What is not in probe 1.0 and why it waits: real JTAG, I2C and SPI writes on the FT232H, Zigbee and SDR backends, BLE sniffing."
search_fr: feuille de route, prochaines versions
---

# Roadmap

What is not finished is listed here,
not in `probe --help`: a backend named below is an unknown backend for the 1.0 client (exit status
2). Every protocol on this page already works against virtual targets; what waits is a real
backend, or a feature.

There are no dates: an item ships when it is correct and has passed a hardware validation.

## 1.1

| Item | What it brings | Why it waits |
|---|---|---|
| `openocd` backend | real JTAG and SWD: `probe jtag` against a board through any adapter OpenOCD drives (FT2232H, J-Link, ESP-Prog), over OpenOCD's TCL port, standard library only | it needs its own hardware validation pass, on an ESP32 and an ESP-Prog |
| I2C through `ftdi` | a real I2C master on the FT232H: `probe i2c` against an EEPROM or a sensor | the SPI read path of `ftdi` is validated on hardware first |
| `ftdi` SPI write path | `spi write`, `spi reg`, `spi xfer` on real hardware | same: read first, then write, which can damage a chip |
| [Interactive shell](getting-started/shell.md) | `probe shell`, a prompt that keeps your lab between commands | written, and run on Linux and Windows against labs; it ships with 1.1. For a device on your machine, later |
| Local bridge: refuse other users at accept | the bridge `probe` starts checks who connects (the peer's uid on Linux, its SID on Windows) and drops another user at once, so nobody can hold it to make your command wait | 1.0 already keeps other users out with a session token; this closes the remaining wait. macOS, not validated yet, has no standard way to read a TCP peer's user |

**Windows** (PowerShell) runs the labs, `probe demo`, and `--backend serial` on a COM port with
`uart console`, run on a Windows Server 2022 virtual machine wired to a simulated board
(1.0.0). A real USB-UART adapter on Windows is not validated yet: that run is next.
**macOS** is not validated yet: the code for the `virtual` and `serial` backends is there, and a
run on a Mac comes before any claim ([Install](getting-started/install.md#platforms)).

## Later in 1.x

| Item | What it brings |
|---|---|
| `killerbee` backend | real 802.15.4 and Zigbee through an ApiMote or a CC2531 |
| `sdr` backend | real sub-GHz through SoapySDR (HackRF, RTL-SDR for receive) |
| BLE sniffing | passive capture of advertising and connections; 1.0 does GATT as a central only |
| Zigbee captures that decrypt | the virtual Zigbee target builds frames with the right structure but not valid network encryption, so a capture does not decrypt in tshark yet |

## Not planned

- Burning eFuses on real silicon through `probe esp`: irreversible; `espefuse` exists for that.
- Dissecting captures: tshark and Wireshark do it better.
- Network authentication or TLS on the wire: a tunnel (SSH, WireGuard) does it better and adds
  no dependency. See [Deploy probe-bridge](server/probe-bridge.md). (The session token of the
  bridge `probe` starts for you keeps other users of the same machine out; it is not network
  authentication.)

## Principles that do not change

- The client is the Python standard library only. A real-hardware dependency is an optional extra,
  imported only by the backend that needs it.
- The same verbs on a virtual target and on hardware; only the backend changes.
- Within 1.x, no verb and no option disappears.
- Captures are standard pcap; analysis stays in your tools.
