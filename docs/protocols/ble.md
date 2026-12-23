---
description: "Connect to a BLE peripheral, list its GATT characteristics, read and write them, as gatttool and bluetoothctl do."
search_fr: Bluetooth basse consommation, serrure, caractéristique, lecture, écriture, capture
search:
  boost: 3
---

# BLE

Bluetooth Low Energy, as a GATT client: discover a peripheral, list its characteristics, read
them, write them. This is what you do with `gatttool` or `bluetoothctl`'s GATT menu against a smart
lock, a tracker or a sensor.

!!! lab "Try it on an Espilon lab"
    The [BLE Smart Lock](https://learn.espilon.net/learn/labs/lab-ble-smart-lock) lab on Espilon
    Learn runs this protocol. Start the lab, then point `probe` at the port its panel shows. Against
    the lab, the commands of this page run without `--backend` and `--target`.

    ```console
    $ export ESP_PROBE=tcp://espilon.net:PORT
    $ probe info
    $ probe scan
    $ probe gatt enum
    $ probe gatt read 0x0011
    ```

    `PORT` is the number on the lab's panel. In PowerShell, the first line is:

    ```powershell
    $env:ESP_PROBE="tcp://espilon.net:PORT"
    ```

    Handles and values differ from one device to the next: take them from `gatt enum`.

    From 1.1 on, [the shell](../getting-started/shell.md) keeps the lab between commands: `ls`, `read 0x0011`, `write 0x0014 01`.

| Property | Value |
|---|---|
| Shape | `transaction` on `hci`; a virtual lab may be `packet` with the `gatt` group |
| Verbs | `scan`, `gatt` (`enum`, `read`, `write`); `sniff`, `inject`, `replay` only where a virtual target offers them |
| Real backend | [`hci`](../hardware/hci.md), the host adapter through BlueZ (extra `[hci]`) |
| Capture link type | 256, `LINKTYPE_BLUETOOTH_LE_LL_WITH_PHDR` (virtual targets that offer `sniff`) |
| Reference | [`probe gatt`](../reference/cli/gatt.md), [core verbs](../reference/cli/core.md) |

## Find the peripheral

```console
$ probe --backend hci scan -t 5
$ probe --backend hci scan -t 15 -c 1
```

`scan` lists the advertising devices: name, address, signal strength, manufacturer data. `-t`
sets the listen window (3 s by default on `hci`), `-c` stops as soon as that many devices were
seen. A device that rotates its address shows up under several addresses: listen longer.

## Enumerate, read, write

```console
$ probe --backend hci --target my-lock gatt enum
$ probe --backend hci --target my-lock gatt read 0x0011
$ probe --backend hci --target my-lock gatt read fff1
$ probe --backend hci --target my-lock gatt write 0x0014 01
$ probe --backend hci --target my-lock gatt write --no-response 0x0014 01
```

- `--target` is the peripheral's address or its advertised name.
- `gatt enum` prints one line per characteristic, sorted by handle: handle, UUID, properties.
- A characteristic is named by its handle (`0x0011`, or `17`) or by its UUID exactly as
  `gatt enum` prints it.
- `gatt read` prints the value as text when it is printable, as hex otherwise.
- `gatt write` takes the value in hex. By default it is a Write Request: the peripheral answers,
  and a refusal is reported. `--no-response` sends a Write Command, which the peripheral never
  acknowledges.

Against a lab, the same commands run without `--backend hci` and `--target`, once `ESP_PROBE`
points at it (`tcp://espilon.net:PORT`, box above).

## ATT errors

A refusal from the peripheral is an ATT error, printed with its code and name, exit status 1:

```text
probe: ATT error 0x02 (Read Not Permitted)
probe: ATT error 0x03 (Write Not Permitted)
```

Other common codes: `0x01` Invalid Handle, `0x05` Insufficient Authentication, `0x08` Insufficient
Authorization, `0x0A` Attribute Not Found, `0x0F` Insufficient Encryption. A characteristic behind
pairing answers `0x05` or `0x0F`: `probe` does not pair.

## A session that holds

With `hci`, the first `gatt` command connects and a background bridge keeps the connection; the
next commands reuse it. A write that unlocks something and the read that follows happen on the same
link, as in one gatttool session. The bridge disconnects after 120 s without a command.

## Capture, where a target offers it

`hci` has no `sniff`: a host adapter is a central, not a sniffer. A virtual BLE lab can model the
radio and offer `sniff`, `inject` and `replay` of advertising and link-layer packets, written as
pcap with link type 256, which Wireshark dissects down to ATT. `probe info` shows whether the
target offers them.

## From the tools you know

| You would type | With probe |
|---|---|
| `bluetoothctl scan on` | `probe --backend hci scan -t 10` |
| `gatttool -b <addr> --characteristics` | `probe --backend hci --target <addr> gatt enum` |
| `gatttool -b <addr> --char-read -a 0x0011` | `probe --backend hci --target <addr> gatt read 0x0011` |
| `gatttool -b <addr> --char-write-req -a 0x0014 -n 01` | `probe --backend hci --target <addr> gatt write 0x0014 01` |
