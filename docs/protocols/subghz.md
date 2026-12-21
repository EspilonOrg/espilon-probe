---
description: "Find active sub-GHz frequencies, capture OOK and FSK packets, replay a fixed code and craft one, as rtl_433 and URH do."
search_fr: radio, télécommande, fréquence, capture, modulation
search:
  boost: 6
---

# Sub-GHz

The 433, 868 and 915 MHz ISM bands, where remotes, sensors, doorbells and gate openers talk in
simple OOK or FSK: find the active frequencies, capture packets, replay a fixed code, transmit a
crafted one. This is what you do with an RTL-SDR and `rtl_433`, a HackRF and URH, or a CC1101.

!!! lab "Try it on an Espilon lab"
    The [Sub-GHz Fixed-Code Remote Replay](https://learn.espilon.net/learn/labs/lab-subghz-remote-replay) lab
    on Espilon Learn runs this protocol. Start the lab, then point `probe` at the port its panel
    shows. Against the lab, the commands of this page run without `--backend` and `--target`.

    ```console
    $ export ESP_PROBE=tcp://espilon.net:PORT
    $ probe info
    $ probe subghz bands
    $ probe scan --band 433
    $ probe sniff -w fob.pcap --freq 433.92M --mod ook -t 10
    ```

    `PORT` is the number on the lab's panel. In PowerShell, the first line is:

    ```powershell
    $env:ESP_PROBE="tcp://espilon.net:PORT"
    ```

| Property | Value |
|---|---|
| Shape | `packet` (radio) |
| Verbs | `scan`, `sniff`, `inject`, `replay`, `subghz` (`demod`, `bands`) |
| Real backend | none in 1.0: virtual targets only (`sdr` is on the [Roadmap](../roadmap.md)) |
| Capture link type | 147, `DLT_USER0`, with the 8-byte header below |
| Reference | [`probe subghz`](../reference/cli/subghz.md), [core verbs](../reference/cli/core.md) |

## Bands and scan

```console
$ probe subghz bands
$ probe scan --band 433
```

`subghz bands` lists the bands the target offers, with their range and default frequency. `scan`
sweeps one band and lists the frequencies that show activity.

## Capture with `sniff`

```console
$ probe sniff -w fob.pcap --freq 433.92M --mod ook -t 10
$ probe sniff -w sensor.pcap --freq 868.3M --mod 2fsk --rate 4800 -c 5
```

- `--freq` takes `433.92M`, `868.3M`, `915M` or a number of Hz. A frequency the target does not
  list is still used (a receiver can be tuned anywhere), with one warning naming the listed ones.
- `--mod` is `ook`, `ask`, `2fsk` or `gfsk`; `--rate` the symbol rate, by default the band's.
- What is captured is demodulated packets, not raw IQ samples.

## Replay a fixed code

```console
$ probe replay -r fob.pcap
$ probe replay -r fob.pcap --freq 433.92M --mod ook
```

Each captured packet carries its own frequency, modulation and rate (the header below), so `replay`
sends it back exactly as it was heard. `--freq`, `--mod` and `--rate` override those fields in
every packet, the payload untouched. A pcap that is not sub-GHz (link type 147) is refused, and a
packet whose header does not parse refuses the whole replay before anything is sent.

## Transmit a crafted packet

```console
$ probe inject --hex aaaa55 --freq 433.92M --mod ook
$ probe inject --hex aaaa55 --freq 433.92M --mod ook --rate 2000
```

`inject` needs `--freq` and `--mod` with a raw payload, or a whole packet with its header (one
taken from a capture). Anything in between is refused with exit status 2, so nothing goes out on a
frequency you did not choose.

## A hint, not a decoder

```console
$ probe subghz demod -r fob.pcap
```

`demod` looks at a capture and guesses the modulation, bit rate and line coding (OOK or FSK,
Manchester or PWM), so you can pick the right flags. It does not decode what the packet means:
that is `rtl_433`'s and URH's job.

## The capture format

There is no standard pcap link type for a demodulated ISM packet with its radio settings, so the
captures use `DLT_USER0` (147) and put an 8-byte header in front of each packet, little-endian:

```text
offset  size  field
0       4     freq_hz       center frequency, Hz
4       1     modulation    1 = ook, 2 = ask, 3 = 2fsk, 4 = gfsk
5       2     bitrate       symbols per second
7       1     payload_len   bytes of payload that follow
8       ...   payload       the demodulated packet
```

Wireshark shows these records as raw `USER0` bytes; a few lines of Lua or Scapy decode them.

## From the tools you know

| You would type | With probe |
|---|---|
| `rtl_power -f 433M:435M:10k` | `probe scan --band 433` |
| `rtl_433 -f 433.92M` (record) | `probe sniff -w fob.pcap --freq 433.92M --mod ook -t 30` |
| URH: replay a recorded signal | `probe replay -r fob.pcap` |
| URH: auto-detect parameters | `probe subghz demod -r fob.pcap` |
