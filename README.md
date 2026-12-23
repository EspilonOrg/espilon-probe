# espilon-probe

[![CI](https://img.shields.io/github/actions/workflow/status/EspilonOrg/espilon-probe/ci.yml?branch=main&label=CI)](https://github.com/EspilonOrg/espilon-probe/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.10%20to%203.13-blue.svg)](https://probe.espilon.net/getting-started/install/)
[![License](https://img.shields.io/badge/license-GPL--3.0--or--later-blue.svg)](https://github.com/EspilonOrg/espilon-probe/blob/main/LICENSE)

<img src="https://raw.githubusercontent.com/EspilonOrg/espilon-probe/main/docs/assets/brand/probe-banner.png" width="100%" alt="probe banner"/>

> One command line for the physical layer: radio, wired buses and the ESP32 security surface.
>
> [Espilon](https://espilon.net) · Open source · Security research

**Documentation:** [probe.espilon.net](https://probe.espilon.net)

---

`probe` drives radio (BLE, Zigbee, sub-GHz), wired buses (CAN, UART, JTAG, SPI, I2C) and the ESP32 eFuse and secure-boot surface with one set of verbs.

The same commands drive an Espilon lab, a simulated target and real hardware: only the backend changes. The client is pure Python standard library, and captures are standard pcap for tshark and Wireshark.

---

## Protocols

| Protocol | Status on real hardware | Real backend | Espilon lab |
|---|---|---|---|
| UART | validated on the native USB console of an ESP32-C6, final pass pending; USB-UART adapters not validated yet | `serial` | [U-Boot Debug Header Secrets](https://learn.espilon.net/learn/labs/lab-uart-bootloader) |
| CAN | validated on vcan, no physical adapter yet | `socketcan` | [CAN UDS Security Access](https://learn.espilon.net/learn/labs/lab-can-uds-unlock) |
| BLE GATT | validated on an ESP32-C6, final pass pending | `hci` | [BLE Smart Lock](https://learn.espilon.net/learn/labs/lab-ble-smart-lock) |
| SPI flash | experimental: never run on a real chip yet | `ftdi` | [SPI NOR Flash Read-Lock Unlock](https://learn.espilon.net/learn/labs/lab-spi-flash-unlock) |
| JTAG | virtual only; a real backend later | not yet | [JTAG Debug Unlock](https://learn.espilon.net/learn/labs/lab-jtag-debug-unlock) |
| I2C | virtual only; a real backend later | not yet | no lab yet |
| Zigbee | virtual only; a real backend later in 1.x | not yet | [Zigbee On/Off and Network-Key Recovery](https://learn.espilon.net/learn/labs/lab-zigbee-onoff) |
| sub-GHz | virtual only; a real backend later in 1.x | not yet | [Sub-GHz Fixed-Code Remote Replay](https://learn.espilon.net/learn/labs/lab-subghz-remote-replay) |
| ESP32 eFuse and secure boot | virtual only, by design: a real eFuse burn is irreversible | virtual only, by design | [ESP32 Secure Boot Hardening](https://learn.espilon.net/learn/labs/lab-esp32-secure-boot) |

Status: validated (on which hardware), validated on vcan, experimental, virtual only. Details: [real hardware](https://probe.espilon.net/hardware/), [tested hardware](https://probe.espilon.net/hardware/validation/) and the [roadmap](https://probe.espilon.net/roadmap/).

---

## Install

```sh
pip install espilon-probe
```

Real BLE through BlueZ (Linux) takes the `hci` extra, `pip install 'espilon-probe[hci]'`; SPI flash through an FT232H (experimental) the `ftdi` extra. Tested on Python 3.10 to 3.13, on Linux and on Windows (PowerShell; USB-UART adapters there not validated yet); macOS is not validated yet: see [Install](https://probe.espilon.net/getting-started/install/). `pipx install espilon-probe` works too.

---

## Try it

```sh
probe demo
```

`probe demo` starts a toy BLE lock on loopback and drives it with the real client: no hardware, nothing to configure.

<img src="https://raw.githubusercontent.com/EspilonOrg/espilon-probe/main/docs/assets/demos/probe-demo@2x.gif" width="792" alt="probe demo: a toy BLE lock driven by the real client, no hardware"/>

---

## Example

A real session on the [probe tutorial: your first five minutes](https://learn.espilon.net/learn/labs/lab-probe-tutorial) lab of Espilon Learn, recorded on 2026-12-20. PORT is the number on the lab's panel and CODE the pairing code `probe uart send status` gives your session:

```sh
export ESP_PROBE=tcp://espilon.net:PORT
probe uart send "led on"
probe uart send status
probe uart send "claim CODE"
```

The board's answers in that session (its code was 5FA1-8FDF; the flag is masked here). The whole session is on the [documentation site](https://probe.espilon.net/#on-an-espilon-lab):

<pre>
welcome&gt; led on
led: on
welcome&gt;
welcome&gt; status
welcome board rev A
  line      uart 115200 8N1
  uptime    00:00:24
  led       on
  pairing   5FA1-8FDF
  claimed   no
welcome&gt;
welcome&gt; claim 5FA1-8FDF
pairing code 5FA1-8FDF accepted.

  flag      ESPILON{...}
</pre>

In a lab, `probe shell` saves typing: paste the lab's address once, then type `send led on` ([the shell](https://probe.espilon.net/getting-started/shell/)).

The same verbs on a CAN bus: a capture to pcap, read with tshark, then a request and its answer.

<img src="https://raw.githubusercontent.com/EspilonOrg/espilon-probe/main/docs/assets/demos/can-capture@2x.gif" width="747" alt="A CAN bus to a pcap, read with tshark, then a request and its answer"/>

Next steps on the documentation site: [your first target](https://probe.espilon.net/getting-started/first-target/), [deploying probe-bridge](https://probe.espilon.net/server/probe-bridge/), [writing a target](https://probe.espilon.net/server/write-a-target/) and the [CLI reference](https://probe.espilon.net/reference/cli/).

---

## Contributing, security, license

- Contributing: [CONTRIBUTING.md](https://github.com/EspilonOrg/espilon-probe/blob/main/CONTRIBUTING.md) (standard library only in the client, keep the tests green).
- Security issues: [SECURITY.md](https://github.com/EspilonOrg/espilon-probe/blob/main/SECURITY.md).
- License: GPL-3.0-or-later, see [LICENSE](https://github.com/EspilonOrg/espilon-probe/blob/main/LICENSE).

Part of the [Espilon](https://espilon.net) open-source security research ecosystem.
