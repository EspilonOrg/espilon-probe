---
description: "probe's exit status and every environment variable it reads: ESP_PROBE, its timeouts, scan windows, bridge settings and debug output."
search_fr: variables d'environnement, codes de sortie, configuration
search:
  boost: 2
---

# Environment and exit codes

## Exit status

| Code | Meaning |
|---|---|
| `0` | success |
| `1` | the operation failed: target unreachable or refusing, a connection or handshake timeout, a connection cut during a read, unreadable file |
| `2` | usage error: bad arguments, unknown backend, an option that does not apply to the protocol, a target made of spaces (`--target`, `ESP_PROBE_TARGET`, `ESP_PROBE`) |

A read that times out is not a failure: `uart read` and `uart send` that get nothing within `-t`
say so in one line on stderr and exit 0, since a quiet line is an answer. `--expect` turns a
missing answer into 1.

Every failure is one `probe: ...` line on stderr, never a traceback. `PROBE_DEBUG=1` lets the
traceback through, for a bug report.

`probe --version` prints `espilon-probe <version> (wire protocol 1)`.

## Environment variables

| Variable | Read by | Effect | Default |
|---|---|---|---|
| `ESP_PROBE` | `probe`, `virtual` backend | endpoint `tcp://host:port`, used only when no `--target`, `ESP_PROBE_TARGET` or `probe use` target is set | none |
| `ESP_PROBE_BACKEND` | `probe` | backend, below `--backend` and above `probe use` | `virtual` |
| `ESP_PROBE_TARGET` | `probe` | backend endpoint, below `--target` and above `probe use` | none |
| `ESP_PROBE_SCAN_SECS` | `probe scan` | listen window in seconds, below `-t/--seconds` | the medium's own |
| `ESP_PROBE_TIMEOUT` | `probe` | budget of one request and its answer, in seconds; `<= 0` disables it | `30` |
| `ESP_PROBE_MAX_READ_BYTES` | `probe uart` | most bytes one stream read accumulates; a malformed or non-positive value keeps the default | 8 MiB |
| `PROBE_DEBUG` | `probe` | `1` shows the traceback of a failure | off |
| `ESPILON_PROBE_RUNTIME` | `probe`, local backends | directory of the auto-started bridge's rendezvous files and session tokens (not of the device locks: see below the table); refused unless it is yours alone (owner, mode or access list) | `$XDG_RUNTIME_DIR`, else the temp dir |
| `ESPILON_PROBE_BRIDGE_IDLE` | `probe`, local backends | seconds an auto-started bridge waits idle before it exits | `120` |
| `XDG_CONFIG_HOME` | `probe use` | where the config file lives | `~/.config` (`%APPDATA%` on Windows) |

No variable moves the device locks: every serial bridge locks its device in
`/tmp/espilon-probe-<uid>-locks`, whatever the environment of the session that started it, so
bridges started from a desktop, cron or ssh meet there
([One bridge per device](../hardware/serial.md#one-bridge-per-device)).

**Three prefixes, by role.** `ESP_PROBE` and the `ESP_PROBE_*` variables choose what a command
talks to and how long it waits; the prefix is short for espilon-probe and has nothing to do with
the ESP32. `ESPILON_PROBE_*` configure the bridge a local backend starts on its own.
`PROBE_DEBUG` is the debug switch. The names stay as they are within 1.x, so scripts that set them
keep working.

The handshake (connection plus the server's `welcome`) has its own budget of 10 seconds, whatever
`ESP_PROBE_TIMEOUT` says. A connection that is never accepted ends with `probe: target did not
answer the handshake within 10s (is the target running?)`; one that is accepted but never answered
with `the bridge may be busy serving another session`, since a bridge serves one client at a time
([concepts](../concepts.md#one-client-at-a-time)).

## The `probe use` file

`probe use` writes a single JSON object to `$XDG_CONFIG_HOME/probe/config.json`
(`~/.config/probe/config.json` when the variable is unset, `%APPDATA%\probe\config.json` on
Windows; `probe use --show` prints the path). It holds `backend`, `target`, `baud`
and `scan_secs`, never a secret. The directory is created `0700`, the file `0600`. A missing or
corrupt file never stops `probe`: it warns once and goes on with the defaults.

Precedence for each value: command-line flag, then environment, then the config file, then the
built-in default. `probe use --show` prints the effective value of each key and where it came from.

### A worked case

`PORT` stands for a lab's port.

```console
$ probe use hci --target my-lock
$ export ESP_PROBE=tcp://espilon.net:PORT
$ probe gatt read 0x0003
```

The stored `hci` backend and target win over `ESP_PROBE`, so this reads the real lock, not the lab.
`probe` says so on stderr before it opens anything, naming the config file; `probe use --show`
prints each value and its source, and `--backend virtual` on the command line, or
`probe use --clear`, puts the lab back.
