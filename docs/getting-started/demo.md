---
description: "probe demo drives a toy BLE lock bundled with the tool, with no hardware and nothing to configure; probe wizard guides you through menus that print the real commands."
search_fr: démonstration, assistant, serrure jouet, premier essai
---

# `probe demo` and the wizard

`probe demo` is a zero-setup tour: it starts a toy BLE door lock on a loopback port, inside the
`probe` process, and runs six ordinary `probe` commands against it. Nothing is installed, no
hardware is needed, and the toy holds no secret.

```console
$ probe demo
```

![probe demo: a toy BLE lock driven by the real client, no hardware](../assets/demos/probe-demo@2x.gif){ width="792" }

## What it runs, step by step

The output below is from `espilon-probe 1.0.0`. The loopback port changes on every run.

```text
probe demo - a zero-setup tour against a bundled toy target (no hardware needed).
Spun up the toy 'demo-door-lock' BLE peripheral on 127.0.0.1:40461.

$ probe info
backend: virtual   protocol: ble   shape: transaction   verbs: scan,gatt

$ probe scan
demo-door-lock  00:DE:00:00:00:01  -40

$ probe gatt enum
0x0001  demo-0001-model  R
0x0002  demo-0002-key  W
0x0003  demo-0003-door  R

Read the door:
$ probe gatt read 0x0003
locked
Turn the key:
$ probe gatt write 0x0002 01
ok
Read the door again:
$ probe gatt read 0x0003
open

That was the shipped client driving a simulated target. The SAME commands drive real
hardware - only the backend changes (ADDRESS is the peripheral's, from
`probe --backend hci scan`):

  probe --backend hci --target ADDRESS gatt read 0x0003
  probe --backend hci --target ADDRESS gatt write 0x0002 01

Next: `probe --help`, or point ESP_PROBE at a virtual target and go.
```

1. **`probe info`**: what the target is. The `virtual` backend reached a server that models a
   BLE peripheral; it serves its verbs as transactions (one request, one answer) and offers
   `scan` and `gatt`. A verb a target does not list here is refused before anything is sent.
   The demo prints the first fields of `probe info`; against a target, `probe info` adds the
   server's name and a `meta:` line, and `probe scan` a header row
   ([Your first target](first-target.md#2-point-probe-at-it)).
2. **`probe scan`**: what is on the medium. For BLE, the advertising devices: name, address,
   signal strength. The address is the toy's own, not a real device.
3. **`probe gatt enum`**: the GATT characteristics, by handle, with their properties (`R` read,
   `W` write).
4. **`probe gatt read 0x0003`**: read the door characteristic.
5. **`probe gatt write 0x0002 01`**: write `01` to the key characteristic; the target answers `ok`.
6. **`probe gatt read 0x0003`** again: the write changed the target's state.

## The same commands on real hardware

Only the backend and the target change (`ADDRESS` is the peripheral's, as
`probe --backend hci scan` lists it):

```console
$ probe --backend hci --target ADDRESS gatt read 0x0003
$ probe --backend hci --target ADDRESS gatt write 0x0002 01
```

`--backend hci` drives the host's BLE adapter and needs the `[hci]` extra
([Install](install.md)). What was validated on real boards is on
[Tested hardware](../hardware/validation.md).

## The guided wizard

```console
$ probe wizard
```

`probe wizard` (or `probe` alone, in an interactive terminal) is a numbered-menu front end over the
same commands, for a first session. It lists the backends it can use on this machine: a lab or
simulated target (`virtual`), and the serial ports, CAN interfaces and BLE support it finds by
looking, without opening anything. You pick a number, it scans, you pick a device, then an action
(read, write, sniff, a console). Every action also prints the command it ran, as
`# same as: probe ...`, so you can leave the menus and script it. It writes your choices to the
`probe use` file only when you answer `y` to its save prompt. `0` quits, `b` goes back. It needs
an interactive terminal; in a script or a pipe, use the commands.

## The shell for a lab

```console
$ probe shell
```

`probe shell` keeps the address of your lab between commands. Start the lab, then paste the line
its page gives you, `export ESP_PROBE=...` or the PowerShell one. When `ESP_PROBE` is already set,
it connects on its own.

```text
probe> export ESP_PROBE=tcp://espilon.net:PORT
connected to espilon.net:PORT: ble 'demo-door-lock'
commands: info scan ls read write   (help for more)
probe(espilon.net:PORT)> read 0x0003
locked
probe(espilon.net:PORT)> cli
probe --target tcp://espilon.net:PORT gatt read 0x0003
```

- The commands are those of the command line, without `probe`. Those of the lab's own protocol lose
  their group too: `read` is `gatt read` on a BLE lab and `uart read` on a UART one. The full form
  works as well, so a line copied from a course can be pasted as it is.
- `help` lists what this lab can do, and `cli` shows the last command as you would type it outside.
- On a UART lab, `send led on` needs no quotes: the text goes out as you typed it, quotes and
  backslashes included. Start it with a quote (`send "a # b"`) for a text that holds a lone `#` or
  `|`. `baud 9600` changes the line rate for the commands that follow: that is how you look for
  the right one.
- `name 0x0013 secret` gives a name to a handle or a UUID of a BLE lab, or to an ID of a CAN one:
  then `read secret` works, `ls` shows the name, Tab completes it (not on Windows),
  and `cli` still prints the real handle. `name` alone lists the names, `name -d secret` forgets
  one. They last until you leave the prompt, and are back when the same lab restarts.
- You can take your time: no connection stays open between two commands, and a second terminal can
  use the lab too.
- When the lab stops or reaches its time limit, the prompt says `lost`. Start it again on its page
  and paste the new line: the port changes. When what answers at the old address announces
  something else (another protocol, name or set of commands), your command is not sent to it. Two
  labs that announce the same thing look the same: check the address on your lab's page.
- `disconnect` forgets the lab, it does not stop it: that is done on its page.

It is for labs. For a device on this machine, use the commands with `--backend`.

## Next

- [The shell](shell.md), coming in 1.1: a prompt that keeps your lab between commands.
- [Your first target](first-target.md): run the same toy as a separate process and point `probe`
  at it, as you will at a lab or a device.
- [CLI reference](../reference/cli/index.md): every verb and option.
