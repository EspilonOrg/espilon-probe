---
description: "Run two example targets, a BLE lock and a CAN bus, and drive them with probe: info, scan, GATT reads and writes, a CAN capture read with tshark."
---

# Your first target

`probe demo` ran a target inside the `probe` process. A real session has the target somewhere else:
a lab, a simulated device, a `probe-bridge` in front of hardware. This page runs the two example
targets that ship with probe as their own processes and drives them as you will drive any other: a
BLE door lock (transactions) and a CAN bus (frames you capture to a pcap and read with tshark).

Run the targets with the Python of the venv probe is installed in (once the venv is activated,
`python` below is that one; a system Python reports `No module named 'espilon_probe'`), see
[Install: the example targets](install.md#the-example-targets). Step 5 needs `tshark`, the
command-line Wireshark (`apt install tshark` on Debian/Ubuntu).

!!! lab "On an Espilon lab instead"
    The [probe tutorial: your first five minutes](https://learn.espilon.net/learn/labs/lab-probe-tutorial)
    lab on Espilon Learn is a UART board, not the two targets below: it answers `scan` and `uart`
    only, the verbs of the [UART page](../protocols/uart.md), and steps 1 to 7 use the example
    targets instead. Start the lab, then point `probe` at the port its panel shows:

    ```console
    $ export ESP_PROBE=tcp://espilon.net:PORT
    $ probe info
    $ probe uart send status
    ```

    ??? example "A real session on that lab, recorded on 20 December 2026"
        The pairing code is that session's own and the flag is masked.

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

## 1. Start a target

In a first terminal:

```console
$ python -m espilon_probe.examples.toy_target
PROBE_BRIDGE_LISTENING 41000
```

It serves the toy door lock of `probe demo` on `127.0.0.1:41000`. Leave it running.

## 2. Point `probe` at it

![A target over TCP: info, scan, then GATT reads and a write on the toy lock](../assets/demos/toy-gatt@2x.gif){ width="945" }

In a second terminal, tell `probe` where the target is. `ESP_PROBE` is the endpoint of the
default `virtual` backend:

```console
$ export ESP_PROBE=tcp://127.0.0.1:41000
$ probe info
backend: virtual   protocol: ble   shape: transaction   verbs: scan,gatt   server: probe-bridge/1.0.0
meta: peripheral=demo-door-lock
```

`--target tcp://127.0.0.1:41000` does the same for one command. Now the lock:

```console
$ probe scan
name            addr               rssi
demo-door-lock  00:DE:00:00:00:01  -40
$ probe gatt enum
0x0001  demo-0001-model  R
0x0002  demo-0002-key  W
0x0003  demo-0003-door  R
$ probe gatt read 0x0003
locked
$ probe gatt write 0x0002 01
ok
$ probe gatt read 0x0003
open
```

A characteristic can be named by its handle (`0x0003`) or by its UUID as `gatt enum` lists it
(`demo-0003-door`). A value is printed as text when it is printable, as hex otherwise.

## 3. Remember the target

`probe use` stores defaults so you stop repeating them:

```console
$ probe use virtual --target tcp://127.0.0.1:41000
$ probe use --show
$ probe use --clear
```

Precedence: a command-line flag, then the environment (`ESP_PROBE_BACKEND`, `ESP_PROBE_TARGET`),
then `probe use`, then the built-in default. `ESP_PROBE` comes last: the `virtual` backend reads it
only when nothing above set a target, and `probe` says so on stderr when a `probe use` value hides
it. See [Environment and exit codes](../reference/environment.md).

## 4. Capture a bus to a pcap

![A CAN bus to a pcap, read with tshark, then a request and its answer](../assets/demos/can-capture@2x.gif){ width="747" }

Stop the lock (Ctrl-C) and start the toy CAN bus in the first terminal:

```console
$ python -m espilon_probe.examples.can_target
PROBE_BRIDGE_LISTENING 41001
```

It carries a heartbeat on id `0x100` every 100 ms and the engine speed on `0x0c0` every 200 ms,
and answers one OBD-II request. In the second terminal:

```console
$ export ESP_PROBE=tcp://127.0.0.1:41001
$ probe info
backend: virtual   protocol: can   shape: packet   verbs: scan,sniff,inject,replay,can   server: probe-bridge/1.0.0
meta: bus=toy
$ probe scan
id
0x100
0xc0
$ probe sniff -w bus.pcap -t 2
captured 30 frame(s) -> bus.pcap
```

The count varies by a frame or so from run to run. `sniff` stops on its own: after `-t` seconds,
at `-c` frames, or after 30 seconds if you give neither; with `-c` alone it waits up to 60 seconds
for its frames. The file is a standard pcap with the SocketCAN link type (227), each frame stamped
with the time it was captured.

## 5. Read it with tshark

```console
$ tshark -r bus.pcap
$ tshark -r bus.pcap -Y "can.id == 0x0c0"
$ tshark -r bus.pcap -Y "can.id == 0x0c0" -V
```

The first command lists every frame, the second keeps the engine-speed frames, the third shows
each one in detail, payload included (`0c b0`: 0x0cb0 = 3248, divided by 4 = 812 rpm). Wireshark opens the
same file. `probe` never dissects: analysis stays in the tools you already use.

## 6. Send a frame and catch the answer

```console
$ probe can send 0x7df 02010c
sent
$ probe can dump -w answer.pcap -c 20
captured 20 frame(s) -> answer.pcap
$ tshark -r answer.pcap -Y "can.id == 0x7e8"
```

`can send` is `inject` with CAN arguments: an arbitration id and a hex payload. The request
`02 01 0c` (OBD-II, mode 01, PID 0c) is answered on `0x7e8` with `04 41 0c 0c b0`. `can dump` is
`sniff` under another name. `probe replay -r answer.pcap` sends a capture back onto the bus; it
refuses a pcap whose link type is not the bus's.

## 7. When something goes wrong

Every failure is one line on stderr and an exit status: `1` when the operation failed, `2` when the
command itself is wrong.

```console
$ probe gatt enum
probe: 'gatt' is not supported on protocol 'can' (supported: scan, sniff, inject, replay, can)
$ probe sniff -w x.pcap -t 1 --channel 3
probe: --channel: protocol 'can' advertises no channels
$ probe --target tcp://127.0.0.1:1 info
probe: cannot connect: [Errno 111] Connection refused
```

The first and the last exit with `1`, the second with `2`. `PROBE_DEBUG=1` shows the traceback
behind a failure, for a bug report.

## Next

- Type less on a lab, from 1.1 on: [The shell](shell.md).
- Use a real adapter: [Real hardware](../hardware/index.md).
- Put a device on the network: [Deploy probe-bridge](../server/probe-bridge.md).
- Write your own target, and check it speaks the protocol with `wirecheck`:
  [Write a target](../server/write-a-target.md).
