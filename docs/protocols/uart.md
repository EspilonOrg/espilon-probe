---
description: "Read a UART console, send commands and get their answers, or hold an interactive session, as screen and picocom do."
search_fr: débit, bauds, console série, liaison série, port série, vitesse
search:
  boost: 3
---

# UART

A serial console: read what the device prints, type commands, hold an interactive session. This is
what you do with `screen`, `picocom` or `minicom` on a router's debug header or a board's boot
console.

!!! lab "Try it on an Espilon lab"
    Start with the [probe tutorial: your first five minutes](https://learn.espilon.net/learn/labs/lab-probe-tutorial)
    lab on Espilon Learn (no points, about five minutes, a welcome board on a serial console), then
    the [U-Boot Debug Header Secrets](https://learn.espilon.net/learn/labs/lab-uart-bootloader) lab.
    Start the lab, then point `probe` at the port its panel shows. Against the lab, the commands of
    this page run without `--backend` and `--target`.

    ```console
    $ export ESP_PROBE=tcp://espilon.net:PORT
    $ probe info
    $ probe uart read -t 2
    $ probe uart send help
    $ probe uart console
    ```

    `PORT` is the number on the lab's panel. In PowerShell, the first line is:

    ```powershell
    $env:ESP_PROBE="tcp://espilon.net:PORT"
    ```

    [The shell](../getting-started/shell.md) keeps the lab between commands: `read`, `send help`, `console`.

| Property | Value |
|---|---|
| Shape | `stream`: a raw byte pipe, no frames |
| Verbs | `scan`, `uart` (`read`, `write`, `send`, `console`) |
| Real backend | [`serial`](../hardware/serial.md), any tty; validated on the native USB console of an ESP32-C6, USB-UART adapters not validated yet |
| Capture | none: a byte stream has no frames; redirect `uart read` to a file |
| Reference | [`probe uart`](../reference/cli/uart.md) |

The examples use `--backend serial --target /dev/ttyUSB0`, a real adapter. Against a lab, drop both
once `ESP_PROBE` points at it (`tcp://espilon.net:PORT`, box above).

## Read and write

```console
$ probe --backend serial --target /dev/ttyUSB0 uart read
$ probe --backend serial --target /dev/ttyUSB0 uart read -t 5
$ probe --backend serial --target /dev/ttyUSB0 uart write "printenv"
```

- `uart read` waits up to `-t` seconds (1 by default) for the first byte, then drains until the
  line has been quiet for 0.1 s, and prints what came. `-t 0` waits only those 0.1 s: a quick look
  at what is already there. When nothing came, one line on stderr says so
  (`probe: the device sent nothing within 1.0s ...`); the exit status stays 0.
- When the connection ends before the read is over, whatever ended it (the bridge stopped or
  killed, the device unplugged, the lab gone, an `ssh -L` tunnel or the network dropped), what
  came is printed, then one line on stderr, `probe: the connection closed after N.Ns, before the
  read was over: ...`, and the exit status is 1. Only a target that announces it ends its streams
  on purpose may close one to end a read normally
  ([how a stream ends](../reference/wire-protocol.md#63-the-raw-stream-upgrade)).
- What no command can see: a network path that goes silent without closing (a cable pulled
  between two routers, a frozen host). The connection stays open, so the read ends on its
  timeout or on the line's silence, exit status 0, with what came before.
- `uart write` sends the text as is, with no line ending, and prints `wrote N byte(s)` once the
  bridge has taken them; they reach the device as fast as the line drains.
- Between two commands the bridge keeps the port open and buffers what the device prints, so a
  `uart read` after a `uart write` sees the answer (real hardware through `probe-bridge`).
- An Espilon lab keeps its state between connections, as a board does, so `uart write` then
  `uart read` works there too. `uart send`, which writes and reads the reply on one connection,
  is simply the more reliable form.
- On a terminal, output that does not end with a newline (a `board> ` prompt) gets one, so your
  shell prompt starts on its own line; redirected to a file, the bytes are exactly the device's.

## Send a command and get its answer

```console
$ probe --backend serial --target /dev/ttyUSB0 uart send help
$ probe --backend serial --target /dev/ttyUSB0 uart send printenv --eol crlf -t 2
$ probe --backend serial --target /dev/ttyUSB0 uart send "reset" --no-read
$ probe --backend serial --target /dev/ttyUSB0 uart send ver --expect "v[0-9]+"
```

`uart send` is the scriptable form: it writes the text plus a line ending (`--eol cr`, the
default, `lf` or `crlf`), then reads the answer on the same connection, so the reply belongs to
this command and not to the previous one. `-t` is how long it waits for the first byte of the
answer (1 s by default). `-t 0` waits only 0.1 s: an answer slower than that is not read by this
command, and the next `uart read` or `uart send` prints it first.

`--no-read` only sends, and leaves the answer to the next `uart read` or `uart send` (before 1.1.2,
an answer that came before probe had closed the connection was lost). Where the answer waits
depends on what holds the line between the two commands:

- `probe-bridge` (`--backend serial`, or a bridge you started) keeps what the device prints, up to
  1 MiB, dropping the oldest bytes first, for as long as it runs. A bridge probe started itself
  exits after 120 s without a command (30 s on Windows), and what the device prints after that is
  not kept.
- A tcp:// target (a lab, another server) keeps it only if its server keeps the device's output
  between connections; probe cannot tell from here whether it does.
- `uart console` drops what came before it attached, unless `--replay-buffer`.

`--expect REGEX` makes the exit status 0 only when the answer matches, 1 otherwise:

```text
probe: expected pattern 'pong' not found in the response
```

`--expect` judges what came during the read. A connection cut during the read is said as such
(`probe: the connection closed after N.Ns ...`, exit 1) whatever came before it; one that closes
after the read is over is not seen by this command.

## Interactive console

```console
$ probe --backend serial --target /dev/ttyUSB0 uart console
```

A terminal on the line, like `screen`. Leave it with **F12** (since probe 1.1.1) or **Ctrl-]**. Ctrl-C
and Ctrl-D are sent to the device, not to your shell, because a console needs them; press Ctrl-C
three times and probe reminds you how to leave. Keys go out as a POSIX terminal sends
them on every host, Windows included: Backspace is DEL (0x7f), arrows and Home, End, Delete are VT
sequences, and accented letters are UTF-8. Options:

- `--eol cr|lf|crlf`: what Enter sends (default `cr`);
- `--local-echo`: echo what you type, for a device that does not;
- `--replay-buffer`: print what the device said before you attached (by default it is dropped,
  as `screen` would not see it).

It needs an interactive terminal; in a script, use `uart send`. Keys typed while it connects are
kept and go to the device once `[probe] attached` shows, Enter as `--eol` says; keys typed before
probe is up (in your shell, and in the first fraction of a second after Enter) were meant for your
shell and are dropped. F12 and Ctrl-] detach from the moment `[probe] attached` shows, even while a
device that never stops talking (a boot loop) floods the line, which is shown live after at most
2 s. While probe is still connecting, Ctrl-C stops it.

F12 is never sent to the device. A laptop may need Fn+F12.

**Ctrl-] on a French AZERTY keyboard.** F12 is the same key on every keyboard; Ctrl-] is not. `]` is AltGr+`)` there, so under Linux the detach key is
**Ctrl+AltGr+`)`**: that is what the `fr` layout of the X keyboard tables gives, checked with
libxkbcommon and in the terminal widget of GNOME Terminal, where Ctrl+`$` sends a plain `$` and
does not detach. Under Windows it is the other way round: the French layout's own tables
(`kbdfr.dll`, read on Windows Server 2022) give Ctrl+`$` the Ctrl-] byte, 0x1d, so there the detach
key is **Ctrl+`$`**, and Ctrl+AltGr+`)` types a plain `]`.

## The line rate (`--baud`) {#the-line-rate}

`--baud` goes before the verb: `probe --backend serial --target /dev/ttyUSB0 --baud 57600 uart
read`. A wrong rate reads as garbage on a real line, and a virtual target models the same thing.
See [serial](../hardware/serial.md#the-line-rate) for when the rate is sent.

## Troubleshooting {#troubleshooting}

**`uart read` or `uart send` prints nothing.** stderr then says `probe: the device sent nothing
within 1.0s (try -t 3, or send it something: probe uart send help; else a probe uart console open
elsewhere takes its output)`, or for `uart send`, `probe: the device sent no reply within 1.0s
(try -t 3; else a probe uart console open elsewhere takes its replies)`. The exit status is 0,
since a silent line is not an error. In order:

- the device had nothing to say in that time: many boards print only at boot or when asked, so
  ask, `probe uart send help`, or give it longer, `probe uart read -t 3`;
- with `-t 0` the answer is waited for 0.1 s only: a slower one is printed by the next `uart read`
  or `uart send`;
- on a real board: the line rate (`--baud`), then the wiring (the adapter's TX to the target's
  RX, and a common GND);
- last, a `probe uart console` still open in another terminal receives the output: leave it (F12
  or Ctrl-]).

**`probe: the connection closed after N.Ns, before the read was over`.** The connection was cut
during `uart read` or `uart send`, after what came was printed; the exit status is 1. In order:

- on a lab: the lab was stopped, restarted or timed out; start it again from its panel;
- on a remote bridge: the bridge was stopped or killed, its device was unplugged, or the network
  or the `ssh -L` tunnel dropped;
- on a local adapter: another bridge took the device (see
  [one bridge per device](../hardware/serial.md#one-bridge-per-device)), or it was unplugged: the
  bridge then exits, and the next command starts a new one once the device is back.

**`cannot connect: [Errno 111] Connection refused`.** Nothing listens on that port. On a lab,
probe adds `(is the lab started, and is the port the one its panel shows?)`: start the lab, then
copy the port from its panel again.

**The prompt of your shell lands after the board's.** That was probe before 1.0.0rc2: update it.

## From the tools you know

| You would type | With probe |
|---|---|
| `screen /dev/ttyUSB0 115200` | `probe --backend serial --target /dev/ttyUSB0 uart console` |
| type `help`, read the answer | `probe --backend serial --target /dev/ttyUSB0 uart send help` |
| `cat /dev/ttyUSB0 > log.txt` | `probe --backend serial --target /dev/ttyUSB0 uart read -t 30 > log.txt` |
