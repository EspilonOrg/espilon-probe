# Changelog

All notable changes to probe. This project adheres to Semantic Versioning.

## [Unreleased]

## [1.1.2] - 2026-12-24

### Added

- `probe esp write-flash` and `probe esp burn-key` take their content from a file with
  `--data-file FILE`, read as raw bytes (what `espsecure` writes), instead of hex on the command
  line, where an 8 KiB image already passed the 8191 characters Windows `cmd` takes. The hex forms
  still work; giving both, or neither, is a usage error. A missing, unreadable, empty or too large
  file is refused before connecting. The limit is one wire message: about 4 MiB of content, which
  the error names exactly; a target may refuse less.
- A number typed without `0x` is still decimal, but when it reads like hex probe says so in one
  stderr line, with the value in hex: `probe: warning: arbitration id 244 is decimal, 0x0f4; for
  hex, write 0x244`. It applies to CAN IDs and I2C slave addresses with two digits or more whose
  hex reading is a valid one, and to SPI, JTAG and I2C register addresses and BLE handles that are
  round in hex and not in binary (`1000`, `8000`) or written at full width (`20000000`). Never to
  a count, a length, a speed or a timeout. stdout does not change. The same in `probe shell`.

### Changed

- An empty `probe uart read` says first that the device sent nothing, then what to try:
  `probe: the device sent nothing within 1.0s (try -t 3, or send it something: probe uart send
  help; else a probe uart console open elsewhere takes its output)`. It used to name the other
  console first, which was never the cause testers met. `uart send` says `probe: the device sent
  no reply within 1.0s (try -t 3; else a probe uart console open elsewhere takes its replies)`.
  The exit status stays 0.

### Fixed

- `probe uart send --no-read` could lose the device's answer: it attached its connection in duplex
  mode, so the bridge handed an answer that came before probe closed the connection to that
  connection, and the next `uart read` did not show it. A send that reads nothing now attaches in
  write mode, and the bridge keeps the answer for the next read (wire protocol section 6.3). The
  UART page says where the answer waits, and for how long.

## [1.1.1] - 2026-12-23

### Added

- `probe uart console`: F12 leaves the console, as Ctrl-] does. It is the same key on every keyboard,
  while Ctrl-] is Ctrl-`$` on a French Windows one. F12 is no longer sent to the device.

### Changed

- `probe uart console`: the first line says `to leave: F12 or Ctrl-]`, and pressing Ctrl-C three times
  in a row reminds you once. Ctrl-C still goes to the device.

## [1.1.0] - 2026-12-23

### Added

- `probe shell`: a prompt that keeps the lab between commands. Paste the `ESP_PROBE` line of the lab
  page, then type `read 0x0003` or `send led on`. It runs the same commands as the command line, says
  when the lab has stopped, and does not send the command when a lab that announces something else
  answers at the old address. `name 0x0013 secret` names a BLE handle or UUID, or a CAN ID.

### Fixed

- `probe spi reg` and `probe i2c reg`: a refused write now gives the target's reason, for example
  `register write rejected (WREN not set)`; a register the target gives no value for is an error
  (exit status 1) instead of `foo = `; the help says which names to expect, `wren` included.
- `probe uart read` through a `probe-bridge` ended early more often than it has to, exit status 0
  with the rest of the output unread, on a device that talks in small pieces: the bridge sent
  with Nagle's algorithm on, so each piece could wait for the client to acknowledge the one
  before, and a client that only reads acknowledges late (100 to 200 ms on macOS, up to 200 ms on
  Windows or across a network), longer than the read's 0.1 s idle gap. A bridge stopped, killed
  or cut off during such a read was then not reported as a cut. Seen on macOS. The bridge and the
  client now send with `TCP_NODELAY` once a connection is a raw stream (the framed requests
  keep Nagle), and the wire protocol (section 6.3) says a stream server should. This narrows the
  problem, it does not close it: a read still ends at any pause longer than the idle gap, and a
  stall on the path (a retransmit, a busy hop, a relay that keeps Nagle on) still ends it with
  exit 0, as section 6.3 says under what the client cannot see.
- A bridge that lost its device lock between two sessions left at the end of its half-second wait
  for a connection on macOS, where a listening socket cannot be shut down, instead of at once as
  on Linux. Its wait now has a wake-up of its own. The wait is a selector, so a listener at a
  descriptor above 1023 is served, and a wait or an accept that fails for a reason other than a
  stop is raised: `probe-bridge` says it in one line and exits with status 1, where it used to
  stop serving without a word.
- The release workflow's wheel check failed on the 1.0.0 tag: `scripts/smoke_wheel.py --dist dist`
  installed the wheel from its scratch directory, where the relative path names nothing.
  `--dist` and `--same-as` are now taken against the directory the script is called from.

### Tests

- macOS: a restored terminal is compared without PENDIN, the bit a BSD tty sets on its own when it
  goes back to canonical mode; the tests that make the serial medium run as on Linux give it
  Linux's B constants on every host; the suite's mock stream bridge and its ssh-like relay send
  with Nagle off, as the bridge does, and a relay that keeps Nagle on and a stall on the path are
  covered as the documented limit; the device lock's keeper is held to its cadence by the median
  interval between its checks, so one late wake-up of a loaded host does not fail it.

## [1.0.0] - 2026-12-21

First stable release of probe: `pip install espilon-probe`. It is 1.0.0rc8 with the version
changed; the candidates below, 1.0.0rc1 to 1.0.0rc8, list every change since 0.1.0 in detail.

### Highlights

- One command set for BLE, CAN, UART, Zigbee, JTAG, SPI, I2C, sub-GHz and the ESP32 eFuses, the
  same against an Espilon lab, a simulated target and, for UART and BLE, real hardware, and CAN
  through SocketCAN (validated on vcan).
- Real devices through four backends: `serial` (a tty on Linux, a COM port on Windows), `hci`
  (BLE GATT through BlueZ, the `[hci]` extra), `socketcan`, and `ftdi` for SPI flash through an
  FT232H (experimental, the `[ftdi]` extra). What ran on which hardware, and what has not run
  yet, is on the tested-hardware page.
- `probe-bridge` puts a device on the network, loopback only unless told otherwise; the bridge
  `probe` starts for you serves only you (a session token, the wire stays v1), and
  `probe release` frees the device.
- An interactive UART console (`probe uart console`, on Linux and in the Windows console) and
  `uart send` for scripts. Every capture is a standard pcap that tshark and Wireshark read.
- `probe demo` drives a toy BLE lock bundled with the tool: no hardware, nothing to configure.
  Write your own target in Python (`espilon_probe.bridges.serve`) and check it with `wirecheck
  --strict`.
- The base install uses the Python standard library only, on Python 3.10 to 3.13; the build is
  reproducible (the same commit gives the same wheel and sdist bytes).
- Documentation at https://probe.espilon.net/, with a CLI reference generated from the parser.

### Upgrading from 0.1.0

- See "Changed" in 1.0.0rc1 and "Upgrading from 1.0.0rc1" in 1.0.0rc2. The command surface is
  frozen within 1.x: a verb or an option does not disappear before 2.0.

### Known issues, fixed in 1.0.1

- `hci` bridge: a stop signal (SIGTERM or Ctrl-C) that lands in a narrow window inside a BLE
  operation can end the bridge with status 1 and a lock error instead of a clean stop, or, rarer,
  be lost: the bridge then ignores every later SIGTERM and Ctrl-C and has to be killed. Seen only
  in an instrumented run that places the signal on purpose; it needs real BLE hardware.
- A Ctrl-C in the first instant of a `probe-bridge` started by hand, while it opens its device,
  can exit with status 1 and `probe-bridge: release unlocked lock` instead of status 130 and
  `interrupted`. Nothing is left behind.
- A serial target written as `host:/dev/ttyUSB0` (a remote path without a user name) is taken as a
  file of the current directory, which then fails to open; `user@host:/dev/ttyUSB0` is already
  refused. Nothing is opened either way.
- The test suite's check that every test module imports on Windows misses two ways of reaching a
  POSIX-only name (`import_module` imported under another name or called with `name=`, and
  `from signal import Signals`). It reads the test files only; nothing in the package is affected.
- What a target sends is shown with a few legitimate invisible characters escaped: the zero-width
  joiner and non-joiner (`\u200d`, `\u200c`), the soft hyphen, the right-to-left mark and the
  tag characters of some flags, so an emoji sequence or a Persian word shows escape tokens. An
  emoji newer than the Python's Unicode tables (U+1FA77 on Python 3.10 and 3.11) shows as a token
  there and as itself on a newer Python.

## [1.0.0rc8] - 2026-12-21

Eighth release candidate of 1.0, from the review of the rc7 lot and the tenth documentation
review.

### Fixed

- A SIGTERM or a Ctrl-C that lands while `probe-bridge` starts the thread that keeps its lock and
  announce file exits through the clean-up (status 0, or 130 for Ctrl-C), with no traceback.
  1.0.0rc7 still exited 1 with `RuntimeError: release unlocked lock` when the signal's handler
  ran inside the thread's start (Python's `Condition.wait()` is not safe against an exception
  there), about one run in ten of the suite's own load test. The handler now only takes note
  while the thread starts, and stops the bridge once it has started. Blocking the two signals
  around the start would not do: the kernel then hands the signal to the line's reader thread,
  and Python runs the handler in the main thread all the same.
- What a target sends is printed with every format character and line separator escaped too, not
  only the controls: U+2028 and U+2029, the bidi controls, the zero-width characters and the BOM
  became `\u2028`, `\u202e`... (the safe renderer escapes by Unicode category: controls, format
  characters, separators, surrogates and unassigned code points). A `meta` value carrying U+2028
  forged a line for any `str.splitlines()` reader of `probe info`, and a bidi override reordered
  the rest of the line in a terminal that supports it.
- `make build` takes a `SOURCE_DATE_EPOCH` up to 4294967295 (2106-02-07), the last second a gzip
  header holds, not up to the zip's end in 2107: from 2106-02-07 to 2107 it built both artifacts,
  then died normalising the sdist and left both in `dist/`. `make check` now builds at that second
  for real and checks the stamps, and checks that the next one is refused before building
  (`scripts/check_sde_range.py`); `scripts/reproducible_sdist.py` refuses a later one in one line.
- Under `--backend serial`, the scp form of a remote device (`user@host:/dev/ttyUSB0`) is refused
  with the ssh address hint, exit 2, instead of starting a bridge on a file of the current
  directory of that name (`./NAME` still reaches such a file).

### Documentation

- From the tenth documentation review: `probe info --help` and the CLI reference say it prints the
  server's name and its `meta` annotations; the specification says `line_baud` is not repeated on
  the meta line and that the line is for reading, not for parsing, and writes the medium-fault
  error of an operation as the bridge sends it (`op '<verb>' failed: <reason>`); the environment
  page gives the Windows path of the `probe use` file (`%APPDATA%`); the demo page says what a
  real target adds to `probe info` and `probe scan`; the Deploy probe-bridge page's journal
  sentence no longer reads as the meta line.

### Tests

- The Windows-collection gate sees a listed POSIX-only name imported by name (`from signal import
  SIGKILL`, `from os import getuid`), `signal.Signals.SIGKILL` and a bare `import_module(...)`;
  the oldest-Python gate sees a name bound by `from ... import` (`from os import path` then
  `path.splitroot`), `import_module` imported by name or called with `name=`, and every file of
  the tree is compiled, so on the 3.10 job newer syntax is red with its file and line, in files no
  test imports too. Each docstring lists what the gate still does not model: a function called at
  import, a handler that re-raises, an import inside a `match`, `getattr`.
- The tests that end a stream with a reset after a first part reset once the client has read that
  part (the bridge waits on the client's reads), not a fixed 0.05 s after sending it, which a
  stall of the test process could beat on a host that drops unread data on a reset (Windows).
- New tests pin that the bridge's keeper stop waits for a check in progress, and that `probe info`
  prints at most 32 `meta` keys.

## [1.0.0rc7] - 2026-12-21

Seventh release candidate of 1.0, from the review of the rc6 lot and the ninth documentation
review.

### Fixed

- A SIGTERM or a Ctrl-C that reaches `probe-bridge` the moment it announces itself no longer
  skips the clean-up: the announce file is removed. Landing while the thread that keeps the lock
  and the announce file in place was starting, it printed a traceback (`cannot join thread before
  it is started`), exited 1 and left the announce file behind: 4 runs in 60 on an idle host, 41 in
  60 on a loaded one. The systemd unit had the same window for an early `systemctl stop`. This
  narrowed the window, it did not close it: a signal landing inside the thread's start could
  still end in `RuntimeError: release unlocked lock` and exit 1 (fixed in 1.0.0rc8).
- Under `--backend serial`, an ssh login with no port (`pi@raspberrypi`), any target with an `@`
  and no path separator, and an IPv6 address with an empty zone id (`[fe80::1%]:5555`) are refused
  with the fix, as `user@host:22` is, instead of naming a file in the current directory (`./NAME`
  still reaches such a file).
- A device the bridge cannot open is named once in the error, not three times: the OS error's own
  copy of the path is dropped, and the launcher names the bridge's target only when the bridge's
  line does not.
- `make build` refuses a `SOURCE_DATE_EPOCH` outside the dates a zip can hold (1980 to 2107;
  the gzip header of the sdist ends earlier, see 1.0.0rc8) before it builds anything; past 2107 it built the sdist, then the wheel failed and left a lone
  sdist. `scripts/reproducible_wheel.py` refuses a wheel it cannot read back (a damaged member, an
  unknown compression method) or cannot open in one line, as it said it did, instead of a
  traceback.
- `probe info` prints the target's `meta` on a second line, `meta: key=value ...`, as the wire
  specification always said it did: a serial bridge's `rx_buf_max` and `rx_dropped`, which the
  Deploy probe-bridge page sends the operator to, were nowhere on screen. Every key and value is
  rendered control-safe and cut (at most 32 keys).
- A blank `ESP_PROBE` or `ESP_PROBE_TARGET` (spaces only) is a usage error, exit 2, as a blank
  `--target` is; it failed as a connection error, exit 1.

### Documentation

- The wire specification, section 8, says that a medium gone (a device unplugged) is not a fault
  the server must survive: the server ends its streams and may stop, `probe-bridge` exits 1 for a
  supervisor to restart it. Section 10 no longer counts `welcome.server` among the fields a 0.1
  server ignores. The rc6 entry below names `wirecheck` as it runs.
- The systemd unit's check no longer says to press RESET to see the boot log: on the
  USB-Serial/JTAG port it names, a reset re-enumerates the chip and ends the bridge (the read is
  cut, the service is back 5 s later, after the boot log). It says what the read shows, and to
  serve a USB-UART adapter on the chip's UART0 for the boot log.

### Tests

- The two gates added in 1.0.0rc6 check more, and say exactly what. The oldest-Python gate lists
  the standard-library modules, attributes and builtins that Python 3.11 to 3.13 added and that
  3.10 lacks (`from datetime import UTC`, `hashlib.file_digest`, `ExceptionGroup`...), reads
  `importlib.import_module` and `__import__` of a literal name, `except*` and `.github/`, and a
  test checks each entry against the Python that runs the suite. The Windows-collection gate reads
  class bodies, decorators and default values, which run at import, tells an `os.name` or
  `sys.platform` test that keeps a line off Windows from one that does not, and flags the
  POSIX-only attributes it lists (`signal.SIGKILL`, `os.getuid`...). What neither can see is
  written in its docstring; the 3.10 and Windows jobs of the CI matrix stay the net.

## [1.0.0rc6] - 2026-12-20

Sixth release candidate of 1.0, from the review of the rc5 lot, the eighth documentation review
and the audit before the public repository.

### Fixed

- The test suite collects on Python 3.10 again (a test imported `tomllib`, which is 3.11 and
  later), so the release workflow, which tests 3.10 first, can pass. A test now fails on an
  unguarded import of `tomllib` or `wsgiref.types`, the two modules it listed.
- How a stream ends is back to the strict rule (wire specification, section 6.3): any end of the
  connection the client did not make, before its read is over, is a cut: what came, then `probe:
  the connection closed after N.Ns ...`, exit 1, whether the server closed it in order or reset
  it. 1.0.0rc5 needed a reset to see a cut, and resets do not cross `ssh -L`, socat or a
  container's port proxy, nor come from a killed bridge: through the documented `ssh -L` tunnel, a
  bridge stopped or killed mid-read, or the tunnel dropping, ended the read with exit 0 and
  truncated output. A server that ends its streams on purpose (a replay target, a one-shot
  service) now says so in its welcome, `capabilities.stream_end: "close"`; for it alone an orderly
  close after the first byte ends the read with exit 0. `wirecheck` (`python -m
  espilon_probe.bridges.wirecheck`) flags any other value.
- `probe-bridge` no longer resets the streams it ends: an orderly close is enough under that rule,
  delivers every byte it had already taken from the line (a reset discarded them), and a bridge
  that loses its device lock while blocked sending to a client that stopped reading leaves at once
  again (8 to 10 s on 1.0.0rc5).
- A device that goes away during a command is said at once: the bridge ends the stream when its
  medium dies (an adapter unplugged, a line hung up), so `uart read` and `uart send` print what came
  then the cut line, exit 1, and `uart console` prints `[probe] connection closed`; they used to
  wait out `-t` and say `nothing received ... (slow link ...)`, exit 0. The bridge then exits with
  status 1 and one line, `probe-bridge: <device> went away ...`, so the systemd unit's
  `Restart=on-failure` brings it back once the device returns; it used to exit 0 in silence and
  stay down for good.
- A bridge in front of a board nobody reads says that its 1 MiB buffer is full once, then at most
  once a minute with the bytes dropped since; it printed one line per read chunk (about 177 a
  second at 115200 baud, millions of journal lines a day for a service). The line is printed
  outside the medium's lock, so a stderr that blocks no longer freezes the session being served.
  The CAN FIFO says its drops the same way.
- Under `--backend serial`, an IPv6 address with a zone id (`[fe80::1%eth0]:5555`) and a
  `user@host:22` target are refused with the fix, as other network addresses are, instead of
  naming a file in the current directory.
- `make build` refuses a `SOURCE_DATE_EPOCH` that is not a unix time before it builds anything (it
  used to leave a lone sdist), and says when git refuses a checkout owned by another user.

### Build

- The wheel no longer depends on the builder's umask: its members get the sdist's modes (0644, or
  0755 when executable), so a maintainer whose umask is 0002 (Debian and Ubuntu desktop accounts)
  builds the same bytes as the CI. `make reproducible` builds in two fresh clones under umask 022
  and 0002 and compares; the CI package job runs it. A wheel built before this change is not
  reproduced by it (one mode byte of its RECORD member differs).

### Documentation

- Tested hardware: the date and the wheel name of the Windows run no longer break at a phone's
  width; the sdist difference is counted right. RELEASING.md says the public pull requests are
  merged or closed, and names roles, not genders.
- The wire specification's section 6.3 states the strict end-of-stream rule, why an orderly close
  is enough, the `stream_end` declaration, and what a client still cannot see. The UART page and
  the probe-bridge page say what an unplugged device, a killed bridge or a dropped tunnel print,
  how the systemd unit comes back with the device, and how often a full buffer is said.

## [1.0.0rc5] - 2026-12-20

Fifth release candidate of 1.0, from the review of the rc4 lot and the seventh documentation
review.

### Fixed

- Ctrl-C on a `probe-bridge` run in a terminal says `probe-bridge: interrupted` and exits 130,
  after the same clean-up as SIGTERM; it used to print a `KeyboardInterrupt` traceback. A second
  Ctrl-C or SIGTERM during the clean-up does nothing: two of them a few milliseconds apart used to
  leave the registration behind, and could wedge the bridge. A bridge started with SIGINT ignored
  (in the background of a script, under `nohup`) keeps ignoring it.
- A second SIGTERM that comes once the clean-up is over no longer ends the bridge by the signal:
  the exit status stays 0 (about 1 run in 100 of two SIGTERMs ended -15 on 1.0.0rc4).
- A bridge that loses its device no longer flushes the line's output queue as it closes it: the
  queue is the tty's, so the flush could discard what the bridge that took the line had just
  queued for the device. When nobody else has the line open, the retiring bridge now waits for its
  own last write to drain (up to the driver's closing wait) before it exits; the new bridge has the
  line and its lock all along.
- How a stream ends is now one rule, stated in the wire specification (section 6.3) and applied by
  the client: a server that sends what it has and then closes the connection ends the read
  (`uart read`, `uart send`), exit 0, as the specification always allowed; a reset at any point,
  or a close before the read's first byte, is a cut: what came, then `probe: the connection closed
  after N.Ns ...`, exit 1. A server ends a stream it did not finish with a reset, and `probe-bridge`
  does (device lock lost, medium fault, SIGTERM or Ctrl-C), so a read on a bridge that goes away is
  still said and still exits 1. 1.0.0rc4 made any close an error, a spec-following server
  included, and read a reset as an orderly close. `uart send` whose command meets a reset, and
  `uart console`, say the same instead of an OS error.
- Under `--backend serial`, a network address followed by a space (`127.0.0.1:5555 `) or written
  with an IPv6 address (`[::1]:5555`) is refused with the fix, as `127.0.0.1:5555` already was,
  instead of naming a file in the current directory. A `tcp://` target with spaces around it and a
  blank `$ESP_PROBE` say so, instead of a port that is not a number or a bad endpoint `' '`.

- The systemd unit no longer depends on the host's shared `/tmp`: any local account could create
  the `probe` user's lock directory there first and keep every instance from starting (a restart
  every 5 s, forever). The unit is back to `PrivateTmp=yes` and gives all its instances one
  directory as their `/tmp`, `/run/probe-bridge`, which systemd creates as root and no other
  account can create or enter; two instances on one device still meet one lock there. Checked on
  systemd 252; `systemd-analyze security` scores it as 1.0.0rc3's unit did, better than rc4's.

- When the bridge `probe` starts for a serial device refuses to start, the line says the bridge's
  reason first (`... is already served by another probe bridge ...`, a missing extra), then which
  bridge said it, instead of 90 characters of `loopback serial bridge for ... exited before
  announcing (code 1): probe-bridge:` before it.

### Documentation

- Your first target: the box for the Espilon lab says the lab is a UART board that answers `scan`
  and `uart`, links the UART page, says steps 1 to 7 use the example targets, and folds the
  recorded session. The README's example types `probe uart send status`, the command that gives
  the pairing code, and shows its answer.
- The UART page says what a cut connection prints and that it exits 1, what `--expect` sees, and
  that `wrote N byte(s)` means the bridge took the bytes; the exit-code table says a read that
  times out exits 0. The bar of the active navigation link stays blue under keyboard focus.

### Build

- `make build` (and the release workflow) stamps the wheel and the sdist with the time of the last
  commit that changed a wheel input (`src/`, `pyproject.toml`, `README.md`, `LICENSE`,
  `MANIFEST.in`), no longer the time of the last commit: a commit that changes only the docs or
  the tests gives the same wheel bytes, so the wheel tested on Windows is the one released after
  the proof page is committed. The build needs the whole history and stops in a shallow clone.

## [1.0.0rc4] - 2026-12-20

Fourth release candidate of 1.0, from the review of the rc3 lot and the sixth documentation
review.

### Fixed

- Two SIGTERMs close together (systemd's stop sequence, an impatient `kill`) no longer cut a
  bridge's clean-up short or wedge it: the second one does nothing. On 1.0.0rc3 about one bridge in
  ten left its registration behind, and about one in 250 hung for good, holding the device, its
  lock and a port that `probe release` called busy.
- A bridge that loses its device lock while it writes to a line that drains slowly or not at all
  (a pty nobody reads, CTS low, an adapter whose firmware stopped reading) now leaves the line at
  once: it stops reading it and abandons the write, then exits. It used to keep the line, and take
  half its output, for as long as the write waited. Measured on Linux over pseudo-terminals, two
  bridges now share a line for at most 0.22 s, writing or not.
- A bridge whose stderr is a pipe nobody reads any more (`probe-bridge ... | grep -m1 LISTENING`)
  still retires when it loses its lock; it used to go on serving next to the new one.
- `uart read` and `uart send` say when the connection closed before the read was over (another
  bridge took the device, the bridge stopped, the network dropped): what came is printed, then
  `probe: the connection closed after N.Ns ...`, exit status 1. They used to say `nothing received`
  and exit 0, as for a quiet line.
- Two instances of the systemd unit on one device no longer both serve it: the unit keeps the
  host's `/tmp`, where all its instances meet one lock directory (`PrivateTmp=` gave each instance
  its own).
- `--backend serial --target 127.0.0.1:5555` (a network address without `tcp://`) and a blank
  `--target " "` are refused with the fix instead of naming a file in the current directory;
  `-t 1e400` says `(got 1e400)`; the last client messages that wrote a placeholder between
  chevrons write `TEXT`, `MEDIUM`, `DEVICE` as the documentation does.

### Documentation

- SECURITY.md names the local limits of 1.0: any local account can create your
  `/tmp/espilon-probe-<uid>-locks` first and so keep your serial bridges from starting (probe
  refuses, it never uses a directory another account owns), and bridges without a token serve
  every local account.
- The README's example pastes cleanly from GitHub (commands in one block, the board's answers in
  another, without a copy button), and the CAN recording is back.
- No word of a code block is cut at its hyphen any more; the recordings open on their finished
  screen, so no still of them is an empty terminal; Your first target opens on a real session of
  the probe tutorial lab; the navigation reads near-white on the dark theme.

## [1.0.0rc3] - 2026-12-20

Third release candidate of 1.0, from the review of the rc2 fixes and the fifth documentation
review. Two different builds carried the name 1.0.0rc2 while it was prepared; neither is
published, and this number replaces both.

### Fixed

- Every serial bridge locks its device, not only the one `probe` starts: a `probe-bridge` run by
  hand or as a service under your account refuses a second bridge on the same device, and a
  `probe --backend serial` on that device is refused in one line naming it (`already served by a
  probe-bridge started by hand or as a service (pid N, ...)`) instead of starting a second bridge
  that re-rated the line under it. A bridge run as another account (sudo, the systemd unit's own
  user) has its own lock directory and does not meet yours; the serial page says so.
- The bridge checks its device lock and its registration four times a second during a command
  too, not only between two: a lock file or registration a cleaner removed while a console was
  open is put back at the next check, and a second bridge is then refused. A bridge that lost the
  lock to another one in between ends the command it serves and exits (the line is shared for at
  most one check and the time to close it, 0.29 s at most over 50 runs on Linux: true for a
  command that was not writing; a write to a line that drains slowly or not at all kept it, fixed
  in 1.0.0rc4).
- `refusing the lock directory ...` says what to run: `rm` or `chmod 700` when the directory is
  yours, and, when another account made `/tmp/espilon-probe-<uid>-locks` first, whose it is and
  the `sudo rm -rf` an administrator runs (you cannot remove it from a shared `/tmp`).
- A bridge started on a symlink (`/dev/serial/by-id/...`) keeps the lock of the device it opened
  when udev re-points the link; it used to move the lock to the other device.
- A bridge that cannot write its registration back says so once, not on every check.
- `uart console --replay-buffer` prints every byte the attach clean-up took: the receive that
  crossed the 1 MiB bound lost its tail (up to 64 KiB) on a line with odd read sizes.
- `--backend serial --target tcp://...` is refused in one line (`drop --backend serial`) instead
  of being read as a file in the current directory; an empty `--target ""` is a usage error on
  every backend instead of falling back to `$ESP_PROBE_TARGET`, `probe use` or `/dev/ttyUSB0`;
  the serial launcher's errors and `probe release` name the target as you typed it.
- `-t 604800.001` says `(got 604800.001)`, not `(got 604800)`, the bound itself.
- Client messages write `BRIDGE_HOST` and `PORT`, as the documentation does, not `<host>` and
  `<port>` (a shell reads `<` as a redirection when the line is pasted).
- The documentation says what the console does: keys typed before probe is up (in the shell, and
  in the first fraction of a second after Enter) are dropped; Ctrl-] detaches once `[probe]
  attached` shows, and Ctrl-C stops probe while it connects.

## [1.0.0rc2] - 2026-12-20

Second release candidate of 1.0: `pip install --pre espilon-probe`. Windows runs COM ports and
the UART console, the bridge `probe` starts serves only its user, and `probe release` frees a
device.

### Added

- Windows: `--backend serial` drives a COM port (`--target COM3`) through the Win32 comm API,
  standard library only, and `probe uart console` runs in the Windows console, keys sent as a
  POSIX terminal sends them (Backspace as DEL, arrows as VT sequences, accented letters in UTF-8).
  Run on a Windows Server 2022 virtual machine whose COM1 is wired to a simulated board; a real
  USB-UART adapter on Windows is not validated yet. macOS is not validated yet.
- `probe release`: stops the bridge `probe` started for `--target` (`serial`, `socketcan`, `hci`,
  `ftdi`), so esptool or the Arduino IDE can open the device now rather than after the bridge's idle
  timeout (120 s, 30 s on Windows).
- What the host cannot run is refused in one line before anything starts: `socketcan` and `hci` off
  Linux, `ftdi` on Windows, `uart console` without a terminal.

### Fixed

- Windows: a serial target must be a serial port name (`COM1` to `COM999`, or a com0com
  `CNCA<n>`/`CNCB<n>`); a device name such as `PhysicalDrive0` is refused before it is opened.
  `uart console` sends Backspace as DEL (0x7f), as a POSIX terminal does.
- Windows: an explicit `ESPILON_PROBE_RUNTIME` or `XDG_RUNTIME_DIR` is refused unless this
  user owns it and no other account may list, read or write it (its access list is read and
  checked), as POSIX already refuses one another user can enter.
- `--backend serial` on Linux sets any rate the adapter runs, not only those with a termios
  constant: 74880 (the ESP32 ROM boot rate) and 250000 go through termios2. On Linux and Windows
  the rate is read back: a driver that rounds it by at most 3 % (a CP2102 runs 74880 as 76800) is
  accepted, and `probe info` shows `line rate: 76800 baud` (`capabilities.meta.line_baud`);
  further off, it is refused with the rate the line runs at. Switching from such a rate back to a
  standard one now resets the input rate too. Linux on powerpc, mips, sparc and alpha still
  refuses a rate without a termios constant.
- `probe release` names its daemon by the process's command line, not by a handshake: a daemon
  busy serving another command is left running with its registration (exit 1, "is busy") instead
  of being reported absent and replaced by a second daemon on the same device, and a pid reused
  by an unrelated process is never signalled. A command line the host cannot read stops nothing.
- A line rate the serial port refuses, or runs more than 3 % off, no longer stays on the line:
  the settings it had are written back before the error (termios2 or termios on POSIX, the DCB on
  Windows), so the line runs the rate `probe info` reports. If even that fails, the error says the
  rate is unknown and the next command sets one before it reads or writes.
- One local serial daemon per device: the daemon `probe` starts holds a lock named after the
  device's real path in `/tmp/espilon-probe-<uid>-locks`, a directory fixed per user that no
  environment variable moves, for as long as it runs, so a second one for the same device (from a
  session with another runtime directory, its registration lost, or started another way) refuses
  to start in one line, naming the pid that serves it, instead of opening the line under the
  first. A lock file or registration removed under a running daemon is put back on its next idle
  tick. The tty is not
  locked: esptool and the Arduino IDE still open it (POSIX; on Windows the COM port already opens
  exclusively).
- `uart send` and `uart read` that get nothing say so in one stderr line, `probe: no reply within
  1.0s (slow link: add -t 3; a probe uart console attached elsewhere takes the replies)` (`nothing
  received` for `uart read`); the exit status stays 0. `uart send -t 0` is documented as what it
  does: it waits 0.1 s, and a slower answer goes to the next read or send.
- On a terminal, device output that does not end with a newline (a `board> ` prompt) gets one, so
  the shell prompt no longer starts on the same line; a file or a pipe still gets the exact bytes.
- `cannot connect: ... Connection refused` on a tcp:// target on another machine (a lab) adds
  `(is the lab started, and is the port the one its panel shows?)`; a target on this machine
  (127.0.0.1, localhost, ::1) does not get it.
- `uart console`: keys typed while probe connects reach the device instead of being dropped, Enter
  as `--eol` says, and keys typed before the command started (meant for the shell) are dropped;
  a device that never pauses no longer holds the attach forever with Ctrl-] ignored (at most 2 s,
  then live); the `[probe] attached` line ends with CR LF on a terminal and comes before the
  backlog `--replay-buffer` prints; without a terminal it points to `probe uart send`.
- `--expect` failures show the pattern as typed, without doubled backslashes.
- `can dump` and `can send` on a target without them are refused by those names, not as `sniff` and
  `inject`.
- An argument that is not UTF-8 is one usage line (exit 2) before anything is sent or stored, not
  a codec error; a capture file name keeps its bytes.
- The help texts and the CLI reference are written for users; the Default column shows `off` for
  a flag, `virtual` for `--backend` and `0` for `--cs`.
- `probe demo` puts what each command does on a line of its own (no `# the door` after a command,
  which a stock zsh pastes as arguments) and writes ADDRESS rather than `<address>`.
- `probe <verb> -h` says what the verb does and where `--backend` and `--target` go;
  `probe --backend hci release` names "the default adapter"; a rate a local port refuses reads
  `COM1 refuses 74880 baud 8N1: ...`, not "target refused the connection"; a Windows target that
  is not a COM port is shown as typed; `$ESP_PROBE` equal to the target `probe use` stored no
  longer draws a warning.

### Security

- The bridge `probe` starts for you (`--backend serial|socketcan|hci|ftdi`) serves only you.
  It is started with `--announce`, makes up a 128-bit session token, writes it only into its 0600
  announce file, and refuses any `hello` without it (`token required: this bridge serves only the
  user who started it`) before it reads the version, applies `config` or touches the device.
  Another user of a shared machine who finds the loopback port can no longer read the console,
  write to the line, inject on the bus or change the line rate. The token travels in a new
  optional field, `hello.token`; the wire stays v1, and a lab, a third-party target, `serve()`, the
  systemd unit and a hand-run `probe-bridge --listen` never ask for one and never receive one.
  A client older than this release cannot reach a bridge started by this release; this release
  still drives an older bridge. Another user's connections no longer make the owner wait more than
  about a second each, and no longer keep the daemon alive past its idle timeout.

### Upgrading from 1.0.0rc1

- A bridge daemon started by this release refuses a 1.0.0rc1 client: that client reports
  `cannot connect: handshake failed (no welcome from target)` (this release names the reason:
  `target refused the connection: token required: ...`). Stop the daemon with this release's
  `probe release`, or wait for its idle timeout (120 s, 30 s on Windows); no second daemon is
  started meanwhile.
- Development builds between 1.0.0rc1 and this release have a `probe release` that cannot tell a
  daemon of this release from a dead one: it removes the daemon's registration, and the next
  command of that build starts a second daemon on the same device. Use this release's
  `probe release`, never an older one, on a daemon this release started.
- `wirecheck --announce PATH` sends the token of a probe-bridge announce file and checks the
  guard (`token`); without it, a bridge that requires a token gets no verdict (exit 2).

## [1.0.0rc1] - 2026-12-19

Release candidate of 1.0: install it with `pip install --pre espilon-probe`.

### Highlights

- One command set for BLE, CAN, UART, Zigbee, JTAG, SPI, I2C, sub-GHz and the ESP32 eFuses,
  the same against an Espilon lab, a simulated target and, for UART and BLE, real hardware, and
  CAN through SocketCAN (validated on vcan).
- Every capture is a standard pcap that tshark and Wireshark read.
- `probe demo` drives a toy BLE lock bundled with the tool: no hardware, nothing to configure;
  two example targets ship in the package (`python -m espilon_probe.examples.toy_target`).
- An interactive UART console (`probe uart console`) and `uart send` for scripts.
- Write your own target in Python and serve it to probe; `probe-bridge` puts a real device on
  the network, loopback only unless told otherwise.

### Added

- Terminal recordings in the documentation and the README, each a real run of a versioned script.
- A tested-hardware page with the validation evidence (captures and transcripts, device
  identifiers masked).
- Two example targets in the package: `python -m espilon_probe.examples.can_target`, a toy CAN bus
  to capture, and `python -m espilon_probe.examples.toy_target`, which takes `--listen` and
  `--allow-remote` (replacing `--host` and `--port`) so it runs in a container.
- Documentation site (`mkdocs.yml`, `docs/`), to be served at https://probe.espilon.net/: install,
  `probe demo`, real hardware with a tested-hardware page, deploying `probe-bridge`, writing a
  target, and a CLI reference generated from the command-line parser.
- `espilon_probe.bridges.serve` and `Medium`: write a target in Python and serve it on the probe
  wire (`espilon_probe.examples.toy_target` is a complete one). `wirecheck --strict` checks it.
- `probe-bridge --allow-remote`: a `--listen` address that is not loopback is now refused
  without it (exit 2). The wire has no authentication; prefer an SSH or WireGuard tunnel.
- `contrib/systemd/probe-bridge@.service`: a hardened, unprivileged unit, one instance per
  medium.
- `wirecheck --sniff-slack S` for a server on a slow link; `wirecheck` sends a line rate only
  when `--baud` is given, so a check never changes a live serial link.
- `probe` sends a line rate (`config.baud`) only when one is asked for (`--baud` or
  `probe use --baud`), and a serial `probe-bridge` returns to its own `--baud` when a client asks
  none: connecting no longer resets a live serial link to 115200. The local `--backend serial`
  is the exception and always sends its rate (`--baud`, else 115200): it starts its relay itself,
  so a command no longer runs at the rate of whichever command started it.
- `hci`: ATT errors raised by bleak 3.x (`BleakGATTProtocolError`) are reported as ATT errors
  again; the `[hci]` extra takes `bleak>=0.21` with no ceiling, its API checked in CI against
  the lowest and the newest bleak; `gatt enum` is sorted by handle; `probe
  info` no longer lists `gatt` on an hci bridge started without a target.

- `probe demo`: a zero-setup tour. It starts a toy target bundled with the tool on loopback and
  runs a short example against it (info, scan, a read and a write), then prints the equivalent
  real-hardware commands, so `pip install --pre espilon-probe && probe demo` shows output with no
  endpoint to configure and no hardware.
- UART interactive console: `probe uart console` is a `screen`/`picocom`-grade terminal on the
  raw byte pipe (raw-mode tty, `Ctrl-]` to detach, `--local-echo`, `--eol cr|lf|crlf`), and
  `probe uart send <text>` is its scriptable one-shot sibling (atomic send-then-drain, with
  `--expect`). Both work identically against a virtual target and a real serial line.
- UART is served as a real bidirectional byte stream (RAW-STREAM) end to end, not
  request/response ops carrying hex; `uart read` takes a `-t/--timeout`.
- `hci` backend: real BLE GATT (`gatt enum/read/write`) over BlueZ, via a local `probe-bridge`
  daemon. It needs the optional `[hci]` extra (`pip install espilon-probe[hci]`, pulling
  `bleak`); the dependency loads lazily in the bridge, never in the client core.
- `scan` window tuning on packet backends: `-t/--seconds` sets how long to listen, `-c/--count`
  stops early once that many devices are seen, and `ESP_PROBE_SCAN_SECS` sets a default; the
  bus-enumerate scans (`jtag scan-chain`, `spi id`) are instantaneous and ignore the window.
- `probe use` persists defaults (backend / target / baud / scan-secs) to a config file, and a
  bare `probe` (or `probe wizard`) launches an interactive guided menu. Both are pure client-side
  layers with no new dependency and no wire change; a config-sourced backend/target is announced
  on stderr before a backend opens.

### Fixed

- **CAN captures: identifiers in network byte order, and real times.** Link type 227
  (`LINKTYPE_CAN_SOCKETCAN`) stores `can_id` big-endian; probe wrote it little-endian, as it is on
  the wire, so tshark and Wireshark read wrong identifiers (0x0c0 as an extended 0xc0000000) and a
  filter such as `can.id == 0x0c0` matched nothing. Replaying a conformant capture made by another
  tool sent a wrong identifier, silently. probe now converts when it writes a capture and when it
  reads one. **CAN captures made with earlier versions have their identifiers byte-swapped.**
  probe recognises them: each frame votes for the order in which it reads as an ordinary data
  frame (written little-endian and read in network order, an 11-bit identifier reads as a
  standard frame above 0x7FF, an error or remote frame, or an extended identifier with its low 16
  bits zero, as CANopen's 0x080 to 0x09F do; error and remote frames of the capture itself do not
  vote). When the little-endian side wins, reading warns and `replay` refuses (exit 2) unless
  `--can-id-order le` (read little-endian) or `--can-id-order be` (send as read) says how to read
  it. **The reverse is not caught: probe 0.x replays a 1.0 capture silently with byte-swapped
  identifiers. Update every client that replays CAN captures.** tshark reads them with
  `-o can.byte_swap:TRUE`. If you read probe's CAN captures with your own code or another
  library: from 1.0.0rc1 the 4 `can_id` bytes of each record are big-endian, as the link type
  says; in captures written by probe 0.x they are little-endian (`struct.unpack("<I", ...)`).
- Capture times: frames were all stamped 0. A frame from a SocketCAN interface now carries the
  time the bridge received it; a frame from a medium that gives no time carries the time of the
  0.1 s slice that delivered it (a Python target can return `(time, frame)` pairs to say better).
- `probe sniff -t N` against a packet medium served by `probe-bridge` (socketcan, or a Python
  packet target) captured nothing: the bridge sent the whole window at its end, after the client
  had stopped reading. It now sends frames as they come, and the client reads to the end of the
  capture, so no frame taken off the bus is lost at the end of the window (up to a quarter of a
  short capture was).
- `sniff -c N` alone stopped after 2 s on `probe-bridge`; it now waits up to 60 s for its frames.
- `scan` on a real SocketCAN interface took the buffered frames off the bus, so a `can dump`
  after it missed the answer it was waiting for; it now only looks, as the virtual scan does.
- A capture the device fails in the middle ends with an error after its frames; probe says the
  pcap is partial. A client that leaves during a capture no longer holds `probe-bridge` for the
  rest of the window, and a client too slow to read holds it for at most 2 s past the window.
- The verbs a refusal lists are the ones `probe info` lists (`can` included).
- A command that finds the bridge busy with another session (one client at a time) says so,
  instead of asking whether the target is running; `-c N` that ends with fewer frames warns.
- `scan` on SocketCAN no longer polls the whole buffer every few milliseconds (a CPU's worth on a
  busy bus).
- A pcapng file given to `replay` is named as such, with the `tshark -F pcap` that writes pcap.
- The notice of an experimental backend names its page on https://probe.espilon.net/.

### Changed

- `wirecheck` warns when a capture is one recording repeated, the sign of a medium written to the
  old `take_frames` contract (its whole recording on every call).
- The example targets exit with one line and a status on a busy port or an address that does not
  resolve (1), an IPv6 address (2, as probe-bridge) or Ctrl-C (130), and warn when they listen
  beyond loopback; the CAN example bounds its queue of answers and returns by its deadline.
- `Medium.take_frames` may return `(time, frame)` pairs; bare frames still work.
- The home page, Install and Your first target are in French too, with an EN/FR selector; the
  other pages stay in English and the French ones say so.
- README.md is a short front page (and the PyPI description, every link absolute); everything
  else is on https://probe.espilon.net.
- `wirecheck` recognises a medium that hands over its whole queue on every call by the batches of
  frames sharing one time, not only an exact repetition.
- `wirecheck` warns on frame times before 2001: a medium stamping with `time.monotonic()` instead
  of `time.time()` dates the capture in 1970.

<details markdown="1">
<summary>For packagers: how this release is built and published</summary>

- Release mechanics: version `1.0.0rc1`; `.github/workflows/release.yml` publishes from an
  annotated `v*` tag of `main` with PyPI Trusted Publishing (no token), TestPyPI first, every
  upload behind a human approval, then checks that the index serves the tested bytes;
  `RELEASING.md` is the procedure. `make check` builds, runs `twine check --strict` and installs
  the wheel in a fresh venv (`scripts/smoke_wheel.py`); `scripts/check_stdlib_only.py` proves
  every core module imports with the standard library only. CI covers Python 3.10 to 3.13, the
  socketcan backend on a real `vcan0`, and the lowest and newest bleak. The build chain is pinned
  by hash and the build is reproducible (the same commit gives the same wheel and sdist bytes).

</details>

## [0.1.0] - 2026-07-05

First public release. A working generalist CLI and library for the physical layer.

### Added

- `probe` CLI with core verbs `info` / `scan` / `sniff` / `inject` / `replay`, plus protocol
  verbs `gatt` (BLE), `can`, `uart`, `jtag`, `spi`, and `subghz`.
- Protocols: `ble`, `can`, `zigbee`, `uart`, `jtag`, `spi`, `subghz`.
- Transaction protocols `jtag` and `spi`: scan-chain / JEDEC-ID enumeration, halt/resume,
  memory and register read/write, and bounded firmware/flash `dump` to a raw image (with an
  optional transaction pcap under a documented DLT_USER linktype).
- sub-GHz radio: band scan, bounded `sniff`, `inject`/`replay` on `--freq`/`--mod`/`--rate`,
  and a `subghz demod` modulation/bitrate hint. Captures self-describe their radio params via
  an 8-byte pseudo-header.
- Backends:
  - `virtual` - talks a small length-prefixed wire protocol over TCP to a target server
    (for training targets); forwards a client config (including `--baud`) in the handshake.
  - `socketcan` - real CAN over Linux SocketCAN (raw PF_CAN, no third-party dependency).
  - `serial` - real UART over termios, with `--baud` (no third-party dependency).
- Standard pcap capture (`sniff` / `can dump`), so captures open in tshark / wireshark.
- Importable library API (`espilon_probe.backends`, `espilon_probe.protocols`,
  `espilon_probe.core`).
- The wire protocol is documented as a public contract (`docs/wire-protocol.md`).
- `Capabilities.shape` (`"packet"` | `"stream"` | `"transaction"`, default `"packet"`),
  surfaced by `probe info`, so the CLI can reason about a protocol generically.
- `inject --channel` to transmit on a specific channel where the protocol supports it.
- GPL-3.0-or-later.

### Changed

- `sniff` is now always bounded client-side: it stops at `-c`/`-t` and at a hard wall-clock
  timeout, and applies a default 30s ceiling when neither is given (no more unbounded capture
  that trusts the target to end the stream).
- `replay` validates the input pcap's link type against the active protocol and refuses a
  cross-protocol capture instead of transmitting foreign bytes.
- Unsupported verbs and other expected failures now exit cleanly as `probe: <msg>` with a
  nonzero status (never a traceback); a verb a protocol does not advertise is refused by the
  capability gate before it is routed.
- CAN frame decoding rejects an illegal data length (DLC > 8) and a wrong-sized buffer rather
  than silently clamping or truncating.
- BLE capture frames now carry the full LE_LL_WITH_PHDR layering for their declared link type
  (256), so they dissect as `btatt.opcode` in stock tools.

- Renamed the link-layer abstraction `medium` to `protocol` everywhere: the
  `espilon_probe.protocols` package (was `mediums`), `Capabilities.protocol`,
  `Frame.protocol`, and the `probe info` output field (`protocol:`). The wire JSON key
  `"medium"` is now `"protocol"` in the FRAME and WELCOME-capabilities messages; this is a
  wire-shape change. `PROTO_VERSION` is not bumped (client and target are re-vendored in
  lockstep, so no mixed-version peers exist). The wire framing in `core/wire.py`
  (`PROTO_VERSION`, `ProtocolError`) is unchanged and is referred to as "the wire".

### Notes

- The `hci` backend (real BLE GATT over BlueZ) is implemented and working behind the optional
  `[hci]` extra; see the Unreleased entry above.
- Hardware backends `killerbee` / `sdr` / `openocd` / `ftdi` are declared but not yet
  implemented; selecting one reports that clearly.
