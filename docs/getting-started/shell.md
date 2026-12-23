---
description: "probe shell is a prompt that keeps your Espilon lab between commands: paste its address once, then type read, write, send or ls."
search:
  boost: 3
---

# The shell

`probe shell` is a prompt for a lab. You paste the lab's address once, then you type short commands:
`read 0x0003` instead of `probe gatt read 0x0003`.

!!! warning "Coming in probe 1.1"
    The shell is not in the version `pip install espilon-probe` gives you today (1.0): there,
    `probe shell` is an unknown command. This page describes what 1.1 brings. Until then, every
    lab works with the ordinary commands: [Your first target](first-target.md).

## Connect to a lab

Start the lab on Espilon Learn, open the shell, and paste the line the lab's panel gives you:

```text
$ probe shell
probe shell: type help, or exit to leave.
Start a lab on its page, then paste its ESP_PROBE line here.
probe> export ESP_PROBE=tcp://espilon.net:PORT
connected to espilon.net:PORT: uart
commands: info scan console read send write   (help for more)
line rate: not set. If what you read is garbage, try another: baud 9600
probe(espilon.net:PORT)>
```

- The PowerShell line (`$env:ESP_PROBE="..."`) and the bare address work too.
- When `ESP_PROBE` is already set, the shell connects on its own.
- A lab that is still starting is waited for, up to 15 seconds. Ctrl-C stops the wait.
- For another lab, or another port of the same lab, paste the other address.

`help` lists what this lab can do, and `help read` shows the options of one command.

## A UART lab

The welcome board of the
[probe tutorial: your first five minutes](https://learn.espilon.net/learn/labs/lab-probe-tutorial) lab:

```text
probe(espilon.net:PORT)> send led on
welcome> led on
led: on
welcome>
probe(espilon.net:PORT)> send status
welcome> status
welcome board rev A
  line      uart 115200 8N1
  uptime    00:00:08
  led       on
  pairing   4B06-88FC
  claimed   no
welcome>
```

- `send` needs no quotes: the text goes out as you typed it. Start it with a quote
  (`send "a # b"`) when it holds a lone `#` or `|`.
- Garbage on the screen means the wrong line rate. `baud 9600` changes it for the commands that
  follow, and `baud` alone shows it.
- `console` opens the interactive console. Ctrl-] brings you back to the shell.

## A BLE lab

Here on the [toy lock](first-target.md) that comes with `probe`:

```text
probe(127.0.0.1:41000)> ls
0x0001  demo-0001-model  R
0x0002  demo-0002-key  W
0x0003  demo-0003-door  R
probe(127.0.0.1:41000)> name 0x0003 door
door is 0x0003
probe(127.0.0.1:41000)> read door
locked
probe(127.0.0.1:41000)> ls
0x0001  demo-0001-model  R
0x0002  demo-0002-key  W
0x0003  demo-0003-door  R  [door]
```

`name` gives a name to a handle, so you stop copying numbers. `name` alone lists the names and
`name -d door` forgets one. They last until you leave the shell. Standard Bluetooth entries, such as
the device name, are labelled in `ls` without you doing anything.

## A CAN lab

```text
probe(espilon.net:PORT)> scan -t 2
probe(espilon.net:PORT)> name 0x7E0 ecu
probe(espilon.net:PORT)> send ecu 021003
probe(espilon.net:PORT)> sniff -w bus.pcap -t 10
```

`name` works on arbitration ids too. Captures are the same pcap files as outside the shell.

## When the lab stops

You can take your time: nothing is lost while you think, and a second terminal can use the lab too.
When the lab stops or reaches its time limit, the prompt says so:

```text
probe(espilon.net:PORT)> read door
probe: cannot connect: [Errno 111] Connection refused
The lab does not answer: it may have stopped or reached its time limit. Start it again on its page, then paste its new ESP_PROBE line here.
probe(espilon.net:PORT, lost)>
```

Start it again and paste the new line: the port changes at each start. If something that announces
itself differently answers at the old address, your command is not sent to it. Two labs that announce
the same thing look the same: check the address on your lab's page.

`disconnect` leaves the lab without stopping it: that is done on its page. `exit` or Ctrl-D closes the
shell.

## From the shell to the command line

The shell runs the ordinary commands. A line copied from a course works as it is, with or without
`probe` in front, and `cli` prints the last command as you would type it in a terminal or a script:

```text
probe(127.0.0.1:41000)> cli
probe --target tcp://127.0.0.1:41000 gatt read 0x0003
```

| Command | What it does |
|---|---|
| `connect` | connect to a lab, or try the last address again |
| `disconnect` | leave the lab, which keeps running |
| `name` | name a BLE handle or a CAN id |
| `baud` | set or show the line rate of a UART lab |
| `cli` | print the last command in its long form |
| `help` | list the commands, or show the options of one |
| `exit` | leave the shell |

Tab completes commands, names and the handles `ls` showed; not on Windows, where Python has no
readline.

## Limits

- The shell is for labs and simulated targets (`tcp://`). For a device on your machine, use the
  commands with [`--backend`](../hardware/index.md).
- No pipes and no scripts: use `cli`, then an ordinary terminal.
- Run on Linux and on Windows Server 2022. Not tried on macOS yet.
