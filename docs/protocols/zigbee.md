---
description: "Scan 802.15.4 channels, capture Zigbee frames to pcap, inject and replay them, as KillerBee does."
search_fr: réseau maillé, capture, trame, radio, domotique
search:
  boost: 6
---

# Zigbee / 802.15.4

IEEE 802.15.4 radio, the layer under Zigbee, Thread and 6LoWPAN: scan the channels, capture
frames, inject one, replay a capture. This is what you do with KillerBee (`zbdump`, `zbreplay`)
and an ApiMote or a CC2531.

!!! lab "Try it on an Espilon lab"
    The [Zigbee On/Off and Network-Key Recovery](https://learn.espilon.net/learn/labs/lab-zigbee-onoff) lab on Espilon Learn
    runs this protocol. Start the lab, then point `probe` at the port its panel shows. Against the
    lab, the commands of this page run without `--backend` and `--target`.

    ```console
    $ export ESP_PROBE=tcp://espilon.net:PORT
    $ probe info
    $ probe scan
    $ probe sniff -w mesh.pcap -t 10
    ```

    `PORT` is the number on the lab's panel. In PowerShell, the first line is:

    ```powershell
    $env:ESP_PROBE="tcp://espilon.net:PORT"
    ```

| Property | Value |
|---|---|
| Shape | `packet` |
| Verbs | `scan`, `sniff`, `inject`, `replay` |
| Real backend | none in 1.1: virtual targets only (`killerbee` is on the [Roadmap](../roadmap.md)) |
| Capture link type | 195, `LINKTYPE_IEEE802_15_4_WITHFCS`, dissected by tshark and Wireshark |
| Reference | [core verbs](../reference/cli/core.md) |

## Scan, sniff, inject

```console
$ probe info
$ probe scan
$ probe sniff -w mesh.pcap -t 10
$ probe sniff -w mesh.pcap -c 50 --channel 15
$ probe inject --hex 4188013412ffff0000 --channel 15
$ probe replay -r mesh.pcap
```

- `probe info` lists the channels the target offers (11 to 26 for 2.4 GHz). `--channel` picks
  one; a channel outside that list is refused.
- `scan` lists the nodes heard: name, short address, signal strength, PAN id.
- A frame is the on-air PDU including its FCS, exactly what the pcap holds.

## Analysis

There is no Zigbee verb group on purpose: analysis stays in your tools. Open the capture in
Wireshark, give it the network key in the Zigbee protocol preferences to decrypt, or feed it to
`zbdsniff` to look for a key in transit.

## Known limit of virtual targets

The virtual Zigbee targets build frames with the right 802.15.4 structure and FCS, so they dissect,
but not with valid Zigbee network encryption: a capture from a virtual target does not decrypt.
A target that needs real AES-CCM* frames is on the [Roadmap](../roadmap.md).

## From the tools you know

| You would type | With probe |
|---|---|
| `zbstumbler` | `probe scan` |
| `zbdump -c 15 -w mesh.pcap` | `probe sniff -w mesh.pcap -t 30 --channel 15` |
| `zbreplay -c 15 -r mesh.pcap` | `probe replay -r mesh.pcap` |
