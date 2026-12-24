---
description: "The probe wire protocol v1, byte for byte: framing, handshake, every message and field, the bounds, and how to check a server with wirecheck."
search_fr: protocole réseau, format des messages
search:
  boost: 0.5
---

# probe wire protocol, version 1 (normative reference)

This is the contract between the `probe` client and any server that answers it: `probe-bridge`, a
`Medium` served from Python, or a lab target. Read it to write a server in another language. Run
`python -m espilon_probe.bridges.wirecheck tcp://host:port` to check a server against it
(section 12).

!!! info "For contributors"
    This page describes what the code in `core/wire.py`, `backends/virtual.py` and
    `bridges/server.py` does, and `tests/test_wire_doc_complete.py` holds it to that code: every
    message type, every field, every nested key, every OP verb and every bound of the code appears
    here, and nothing appears here that the code does not have. The byte vectors of section 11
    are checked the same way, against the current codec and the 0.1.0 one.

## 1. Scope

Version 1 covers the TCP connection between one client and one server: the framing, the
handshake, the sixteen message types, the objects nested in them, how each shape of server serves
its verbs, the errors and the bounds. It does not cover how a server reaches its medium (a serial
port, a SocketCAN interface, a simulated device), which is the server's business.

## 2. Conventions

MUST, MUST NOT, SHOULD and MAY are used in their usual normative sense. "Sender" is the side that
puts a message on the wire, "receiver" the side that reads it. Byte strings travel as hexadecimal
text in JSON strings (`raw`, `frame`, `frames`, OP arguments such as `value` or `data`); a receiver
MUST refuse a hex string it cannot decode rather than guess.

The unknown-field rule applies everywhere: **a receiver ignores any field it does not know**, at the
top level of a message and inside `config`, `capabilities`, `radio` and `meta`. It is what lets a
1.x sender add an optional field without changing the version (section 10).

## 3. Framing

The transport is one TCP connection. Every message is

    [4-byte unsigned big-endian length N][N bytes: a UTF-8 JSON object]

- The JSON value MUST be an object and MUST carry a string field `t`, the message type.
- `N` MUST be at least 1 and at most `MAX_MSG` = 8388608 bytes (8 MiB). A receiver MUST refuse a
  declared length above `MAX_MSG` without reading the body, and MUST refuse a declared length of 0.
- A body that is not UTF-8, not JSON, nested too deep to parse, or not an object is malformed.
- A clean end of stream is a close on a message boundary. A close inside a length prefix or a body
  is a fault, never a message.

What a server does with a refused frame is in section 8. After `stream_ready` (section 6.3) the
connection stops being framed: from the next byte on, both directions carry raw bytes, and this
section no longer applies to that connection.

## 4. Session, handshake and version negotiation

A client opens one connection per command (`probe info`, `probe scan`, one `sniff`, one
`gatt read`) and closes it when the command is done. A server MAY serve one connection at a time
(`probe-bridge` does: it holds the medium and its receive buffer across connections) or several at
once (the lab kit serves each connection in a thread).

1. The client sends `hello` first. A server MUST answer a first message that is not `hello` with
   `error` (or close at once) and MUST NOT serve the connection.
2. A server MAY require `hello.token`. `probe-bridge` does when it is started with `--announce`:
   it then serves only clients that could read the token from its announce file, a file only its
   user can read. Such a server compares the token in constant time, before it checks the version
   or applies `config`. When the token is absent or different, it answers `error` with `msg`
   exactly `token required: this bridge serves only the user who started it`, then closes. A
   server that requires no token ignores the field. A client sends a token only to the server whose
   announce file gave it. The token is not network authentication: it travels in clear, so reach a
   remote bridge through a tunnel. A server that requires a token SHOULD give a new connection
   only a short time to deliver its `hello` (`probe-bridge`: 1 s), and SHOULD NOT count a
   connection refused at the token as activity that keeps it running.
3. The server checks `hello.version`:
   - absent: read as 1;
   - an integer above the version it serves, or anything that is not an integer of at least 1 (a
     string, a boolean, a float, 0, null): it SHOULD answer `error` and close. It MAY instead answer
     `welcome` with version 1, which the client reads as a downgrade to v1. It MUST NOT answer
     `welcome` with any version other than one it serves.

   `probe-bridge` refuses with `error` and closes. The servers deployed before 1.0 (the lab kit
   0.1) answer every `hello` with `welcome` version 1, which this rule allows.
4. Otherwise the server applies the link settings of `hello.config` it knows (object `config`,
   section 5), and answers `welcome` with the version it speaks and its `capabilities`.
5. The client checks `welcome.version` the same way: absent or 1, it continues; above 1, it stops
   with `target speaks wire protocol vN, this client speaks v1; upgrade espilon-probe`; anything
   else, it stops with `target sent an unreadable wire protocol version`.
6. The client then sends the requests of its one command, each answered as section 5 describes,
   and closes.

`PROTO_VERSION` is 1 for the whole 1.x series. A server that speaks a later version and also
serves v1 answers a v1 `hello` with a v1 `welcome`.

A server MUST bound how long it waits for the handshake, and a server that serves one connection at
a time MUST also bound how long it waits for each request and how long each of its writes may take:
a peer that connects and goes silent, or sends requests and never reads the replies, must not hold
it (`probe-bridge` drops such a connection after 10 s either way, section 9; the lab kit bounds its
handshake to 30 s). The client bounds the handshake (connection plus `welcome`) to 10 s as one
total deadline and every later reply to `ESP_PROBE_TIMEOUT` (30 s by default).

## 5. Messages

Each message lists its sender and its fields besides `t`. "required" binds the sender: the field
is always on the wire, possibly with the value `null` where the type says so. "optional" fields may
be absent; the table says what a receiver does then. A receiver ignores any other field.

### `hello`

Sender: client. Opens every connection.

| Field | Type | Presence | Meaning |
|---|---|---|---|
| `version` | integer, at least 1 | required | the wire version the client speaks, 1; a server reads an absent one as 1 |
| `config` | object | required | link settings (object `config` below); a server reads an absent or non-object one as `{}` |
| `client` | string | optional (1.0) | who is talking, `espilon-probe/<version>`; for a server log only |
| `token` | string, ASCII, at most 128 characters | optional (1.0) | the session token of a bridge that serves only the user who started it; the client sends the one it read from that bridge's announce file, and only to that bridge; a server that requires none ignores it |

### `welcome`

Sender: server. The answer to an accepted `hello`.

| Field | Type | Presence | Meaning |
|---|---|---|---|
| `version` | integer | required | the wire version the server speaks on this connection, 1; a client reads an absent one as 1 |
| `capabilities` | object | required | what the server offers (object `capabilities` below); every client verb is gated on it |
| `server` | string | optional (1.0) | which server build answers, `<name>/<version>`; `probe info` prints it |

When present, `server` MUST have the form `<name>/<version>`: a name of ASCII letters, digits, `.`,
`_` and `-` that starts with a letter or a digit, a slash, then a version that starts with a digit
and is made of letters, digits, `.`, `+` and `-`; 64 characters at most (`SERVER_ID_MAX`).
`probe-bridge` sends `probe-bridge/<package version>`; the lab kit is to send
`espilon-lab-kit/<version>`. A client MUST NOT fail on a malformed `server`: it reads it as absent,
an unnamed server.

### `scan`

Sender: client. Enumerate what is on the medium (advertisers, nodes, bus devices).

| Field | Type | Presence | Meaning |
|---|---|---|---|
| `seconds` | number above 0 | optional | listen window; absent, the server uses its own default; a server clamps it (section 9) |
| `count` | integer above 0 | optional | stop once this many distinct devices are seen; the window still bounds the scan |

A value of the wrong type, a boolean, or a value not above 0 is read as absent.

### `scan_result`

Sender: server. The answer to `scan`.

| Field | Type | Presence | Meaning |
|---|---|---|---|
| `items` | array of objects | required | one object per device; its keys are the columns `probe scan` prints |

### `op`

Sender: client. Run one protocol operation (section 7.2) on the server's peer.

| Field | Type | Presence | Meaning |
|---|---|---|---|
| `verb` | string | required | `<group>.<operation>`, for instance `gatt.read` or `spi.id` |
| `args` | object | required | the operation's arguments; a server reads a non-object as `{}` and refuses an argument it cannot interpret with `error` |

### `op_result`

Sender: server. The answer to a completed `op`.

| Field | Type | Presence | Meaning |
|---|---|---|---|
| `result` | object | required | the operation's outcome; a protocol-level refusal (an ATT error code) is a key of this object, for instance `{"error": 2}`, not an `error` message |

### `inject`

Sender: client. Transmit one frame on the medium.

| Field | Type | Presence | Meaning |
|---|---|---|---|
| `frame` | hex string | required | the frame bytes, protocol-encoded (a SocketCAN struct, a sub-GHz pseudo-header frame) |
| `channel` | integer or null | required | the channel to transmit on; null for the default |

### `ack`

Sender: server. The answer to an `inject` the server transmitted.

| Field | Type | Presence | Meaning |
|---|---|---|---|
| `ok` | boolean | optional | `false` marks a refusal; the client then reports the inject as refused |
| `error` | any | optional | a non-empty value marks a refusal, and is shown |
| `reason` | any | optional | a non-empty value marks a refusal, and is shown |

A server that refuses an inject SHOULD answer `error` instead; the three refusal markers exist so
that a client never prints "injected" for a frame the server did not send.

### `replay`

Sender: client. Transmit a sequence of frames, in order.

| Field | Type | Presence | Meaning |
|---|---|---|---|
| `frames` | array of hex strings | required | the frames, each encoded as for `inject`; anything but an array (an object, a string, null, absent) is answered `error`, never read as an empty replay |

probe 0.1 described a `filter` field as well. No client ever sent it and no server reads it, so it
is not part of v1: filter a capture with stock tools before replaying it.

### `replayed`

Sender: server. The answer to a `replay`.

| Field | Type | Presence | Meaning |
|---|---|---|---|
| `count` | integer | required | the number of frames transmitted |
| `ok` | boolean | optional | as for `ack` |
| `error` | any | optional | as for `ack` |
| `reason` | any | optional | as for `ack` |

### `sniff`

Sender: client. Capture frames from the medium. The server answers with zero or more `frame`
messages, then exactly one `sniff_end`; or, when it cannot finish the capture (the medium failed),
with zero or more `frame` messages then one `error` instead of the `sniff_end`. The frames sent
before an `error` are valid, and the client reports the capture as partial.

| Field | Type | Presence | Meaning |
|---|---|---|---|
| `count` | integer or null | required | stop after this many frames; null for no count bound |
| `seconds` | number or null | required | stop after this long; null for no time bound |
| `channel` | integer or null | required | the channel to capture on (for sub-GHz, the frequency in Hz); null for the default |
| `radio` | object | optional (1.0) | sub-GHz tuning (object `radio` below); a server that does not know it still tunes on `channel` |

A server MUST end every capture on its own (section 9): after `count` frames, when `seconds` have
elapsed, and after a finite window of its choosing when neither bound is given. It MUST clamp
`seconds` to a finite ceiling. A value of the wrong type or a boolean is read as null. A server that
announces channels SHOULD capture only on the requested one.

### `frame`

Sender: server. One captured frame, inside a capture.

| Field | Type | Presence | Meaning |
|---|---|---|---|
| `ts` | number | required | capture time, seconds since the epoch (`time.time()`); 0 means unstamped, and the client then stamps the frame on receipt |
| `channel` | integer | required | the channel the server attributes the frame to: the lab kit sends the channel the device emitted it on; `probe-bridge`'s packet media have no per-frame channel and stamp the requested `sniff.channel`, 0 when none |
| `direction` | string | required | `rx` (captured) or `tx` (sent by this side) |
| `protocol` | string | required | the protocol name, may be empty |
| `raw` | hex string | required | the frame bytes, written to the pcap under `capabilities.pcap_dlt` |
| `meta` | object | required | per-frame annotations, may be empty |

The client coerces every field of a `frame`, and drops and counts one it cannot read, so a single
hostile frame never aborts a capture.

### `sniff_end`

Sender: server. Ends a capture.

| Field | Type | Presence | Meaning |
|---|---|---|---|
| `count` | integer | required | the number of `frame` messages sent in this capture |

The client never sends `sniff_end`. It reads until the `sniff_end`, its `count`, or its own window
plus a grace (`virtual.SNIFF_END_DRAIN_GRACE`, section 9), whichever comes first; when its `count`
ends the capture, it drains the one trailing `sniff_end`. A server MAY consume an inbound `sniff_end` without answering (the lab kit does).

### `error`

Sender: server. A refusal or a failure, in place of the expected answer.

| Field | Type | Presence | Meaning |
|---|---|---|---|
| `msg` | string | required | why, for a human; the client renders it through its control-safe text filter |

The 0.1 comment said "either direction". No client sends `error`, and a server answers an inbound
one like any other type it does not serve.

### `stream_attach`

Sender: client. Upgrade this connection to a raw byte pipe (section 6.3). Control only, no data.

| Field | Type | Presence | Meaning |
|---|---|---|---|
| `mode` | string | required | `read`, `write` or `duplex`, the direction hint; a server reads an absent one as `duplex` |

### `stream_ready`

Sender: server. Accepts the upgrade. From the byte after this message, both directions are raw.

Fields: none besides `t`.

### Object `config`

`hello.config`: the client's link settings. Every key is optional; a medium reads the ones it
knows and ignores the rest.

| Key | Type | Presence | Meaning |
|---|---|---|---|
| `baud` | integer above 0 | optional | UART line rate; the remote client (`--backend virtual`) sends it only when the operator asks for one (`--baud`, or `probe use --baud`), the local `--backend serial` always sends its rate (`--baud`, else 115200) because it starts the relay itself; a serial medium re-sets the port, and absent, returns to the rate it was started with; a simulated one models a wrong rate |
| `spi_hz` | integer above 0 | optional (1.0) | SPI clock for a real SPI adapter, sent with `--spi-hz`; the FT232H medium applies it on every `hello` and falls back to its default when absent |
| `can_bitrate` | integer above 0 | optional | CAN bit rate; the SocketCAN medium records it and never applies it (the interface rate is set with `ip link`) |

### Object `capabilities`

`welcome.capabilities`: what the server offers on this connection.

| Key | Type | Presence | Meaning |
|---|---|---|---|
| `protocol` | string | required | `ble`, `can`, `uart`, `zigbee`, `jtag`, `spi`, `i2c`, `subghz`, `esp` |
| `channels` | array of integers | required | the channels the server captures and transmits on (sub-GHz: frequencies in Hz); empty when the protocol has none |
| `verbs` | array of strings | required | the verbs served (section 6.2); the client gates every command on exact membership |
| `shape` | string | required | `packet`, `stream`, `transaction` or `op_console` (section 6.1); a client reads an absent one as `packet` |
| `meta` | object | required | free annotations shown by `probe info` (object `meta` below) |
| `pcap_dlt` | integer | optional | the pcap link type of a capture (section 7.4); needed when `sniff` or `replay` is announced, since the client refuses to write or replay a capture without it |
| `stream_end` | string | optional (1.0) | `close` alone: the server may end a stream connection in order on purpose once it has sent everything (section 6.3); absent, or any other value, the client holds the server to the strict rule |

A client reads a `channels` or `verbs` that is not an array as empty: a string must never pass a
membership test by substring.

### Object `meta`

`capabilities.meta`: free annotations; a server may put any key there and `probe info` prints them,
on one line of `key=value` in the server's order, each rendered control-safe and bounded (at most
32 keys, then `(+N more)`; a key cut at 40 characters and a value at 80); `line_baud` is not
repeated there, the first line shows it as `line rate: N baud`. The line is for reading, not for
parsing: a value may itself contain spaces and `=`.
The keys below are the only ones the client reads.

| Key | Type | Presence | Meaning |
|---|---|---|---|
| `port` | string | optional | uart: the port name `uart console` shows in its banner |
| `bands` | array of objects | optional | subghz: the bands `scan --band` may name, each with a `name` |
| `chip_selects` | array of integers | optional | spi: the values `--cs` may take; absent, only 0 |
| `line_baud` | integer | optional (1.0) | uart: the rate the line really runs at, sent only when the driver rounded the one asked (by at most 3 %; `probe-bridge` refuses a rate further off); `probe info` shows it |

### Object `radio`

`sniff.radio`: the sub-GHz tuning of a capture. Any subset of the keys.

| Key | Type | Presence | Meaning |
|---|---|---|---|
| `freq` | integer | optional | centre frequency, Hz; also sent as `channel`, so a server without `radio` still tunes |
| `mod` | string | optional | `ook`, `ask`, `2fsk` or `gfsk` |
| `rate` | integer | optional | symbol rate, 1 to 65535 symbols/s |

## 6. Shapes and verbs

### 6.1 Shapes

`capabilities.shape` says how the server serves its verbs after `welcome`.

| Shape | Framed requests served | Raw upgrade |
|---|---|---|
| `packet` | `scan`, `sniff`, `inject`, `replay`, and `op` for the groups it announces | none: `stream_attach` is answered `error` |
| `transaction` | `scan`, `op` | none |
| `stream` | `scan`, then `stream_attach` | duplex, per the mode hint |
| `op_console` | `scan`, `op`, then `stream_attach` | read-only: a console the server writes, client bytes dropped |

The relay messages (`sniff`, `inject`, `replay`) received on a shape other than `packet` SHOULD be
answered with `error`; announcing them there is forbidden (section 6.2). `probe-bridge` answers them
with `error` on its transaction and op_console media, announces no OP group on its packet media
(SocketCAN) and so answers `op` there with `error`. The lab kit serves `op` on a packet device that
announces a group (a BLE lab is a packet device with the `gatt` group).

A request the server does not serve on its shape, and a type it does not know, MUST be answered with
`error`, and the connection MUST stay usable for the next request (section 8).

### 6.2 Verbs, and the honesty rule

A `capabilities.verbs` entry is one of:

- a core verb: `scan`, `sniff`, `inject`, `replay`, served by the message of the same name;
- the stream verb `uart`, served by `stream_attach`;
- a group verb: `gatt`, `spi`, `jtag`, `i2c`, `esp`, `subghz`, served by `op` messages whose `verb`
  is the group name, a dot and an operation (section 7.2).

There is no `can` verb on the wire: `probe can send` and `probe can dump` are the client's names
for `inject` and `sniff`. A server never announces `can`; the client lists it in `probe info`, and
in the verbs it names when it refuses one, whenever the server announces `inject` or `sniff`.

**Honesty rule.** `capabilities.verbs` MUST list only verbs the server serves on that connection,
because the client lets a command through on membership alone. In particular:

- `sniff`, `inject` and `replay` MUST NOT be announced on a shape other than `packet`;
- `uart` MUST NOT be announced on a shape other than `stream` or `op_console`;
- a group verb MUST NOT be announced unless the server answers the group's discovery operation
  (section 7.2) with `op_result`.

A verb that is not listed MAY still be served; the client never sends it.

### 6.3 The raw stream upgrade

On a `stream` or `op_console` server, the client sends `stream_attach` once, when its first byte
verb runs (`uart read`, `uart write`, `uart send`, `uart console`). The server answers
`stream_ready`, and from the following byte both directions are raw bytes on that connection, with
no length prefix and no JSON, until either side closes. The upgrade is one-way.

- `mode: read`: the server forwards device output to the client. It MUST NOT require client bytes;
  it MAY accept them (the lab kit does, so one connection can read a banner then send a command).
- `mode: write`: the server forwards client bytes to the device, and does not push device output
  at a client that is not reading; that output stays buffered for the next read.
- `mode: duplex`: both.
- `op_console`: read-only whatever the mode; client bytes are dropped.

A server that cannot upgrade answers `error`, and the client reports
`stream upgrade refused by bridge (no stream_ready)`.

A server SHOULD send device output as it comes, with Nagle's algorithm off on the connection
once it is a stream (`TCP_NODELAY`), as `probe-bridge` does from `stream_ready` on. With it on, a small send waits for the client to
acknowledge the one before, and a client that only reads acknowledges late (100 to 200 ms on
macOS, up to 200 ms on Windows or across a network): output that comes in small pieces then
reaches the client with pauses longer than the idle gap below, and the read ends at the first one.

**How a stream ends.** The client ends a stream connection: it closes it once its read is over. A
server SHOULD keep it open until then. It closes it first only to stop serving it (its medium gone,
its device lock taken by another bridge, the server stopping), or because it declared that it ends
streams on purpose (below); an orderly close (TCP FIN) is enough, a reset is not needed.

A read (`uart read`, the read of `uart send`) waits up to its timeout for a first byte, then reads
until the line is quiet for one idle gap. Any end of the connection the client did not make, seen
before that, is a cut: whether a FIN or a reset, before or after the first byte.

| What the client sees during the read | The read |
|---|---|
| an end of the connection (FIN or reset), at any point | failed: what came, then `the connection closed after N.Ns, before the read was over ...`, exit status 1 |
| nothing (the connection stays open) until the idle gap or the timeout | is over: what came, or `the device sent nothing within N.Ns` when nothing came, exit status 0 |

An orderly close is enough on purpose. Relays between the client and the server (`ssh -L`, socat,
a container's port proxy, any L4 proxy) terminate TCP on each side and turn the far side's reset
into an orderly close on the near side, and a server that is killed outright (SIGKILL, out of
memory) is closed in order by its kernel. A rule that needed a reset to see a cut would end those
reads with exit status 0 and their output silently truncated.

**A server that ends streams on purpose.** A replay target or a one-shot service that sends what it
has and then closes announces `capabilities.stream_end: "close"` in its `welcome`. For that server
only, an orderly close after the read's first byte ends the read like the idle gap does, with what
came, exit status 0; an orderly close before the first byte, and a reset at any point, are still a
cut. The value is compared exactly: absent, or anything but the string `close`, is the strict rule
above. `probe-bridge` never announces it.

What remains, and what the client cannot see:

- An end that comes after the read is over (after the idle gap, the timeout, the time cap or the
  size cap) is not seen by it: the next command meets it.
- A connection that stays open while nothing reaches the client (a network path that drops packets
  without closing, a server frozen without dying) is a quiet line: the read ends at its timeout or
  idle gap with exit status 0. TCP gives no faster signal.
- A pause on the path longer than the idle gap (a retransmit, a busy hop, a relay that holds
  small writes back with Nagle on its own sockets) ends the read there, with exit status 0: no
  server can remove it, and a cut that comes after it is not seen by that read.
- On a server that declared `stream_end: "close"`, a cut after the first byte looks like the end of
  the stream: that is the price of the declaration, which is why `probe-bridge` does not make it.

An interactive session (`uart console`) has no read window: any end the client did not ask for ends
it with `[probe] connection closed`, exit status 1, whatever the server declared.

## 7. Verb semantics per protocol

### 7.1 Core verbs

- `scan`: one `scan`, one `scan_result`. On a packet medium the server listens for `seconds`
  (clamped); on a transaction or stream medium it enumerates at once (a JEDEC identification, a scan
  chain, the port itself). The rows are protocol-specific, for instance `name`, `addr`, `rssi` for
  BLE and `id` for CAN.
- `sniff`: one `sniff`, then `frame` messages and one `sniff_end`, as in section 5. The client
  writes the frames to a pcap under `capabilities.pcap_dlt`. A server SHOULD send each frame as it
  is captured rather than at the end of the window: the client stops reading shortly after its own
  `seconds` bound, so frames held back until the window closes can arrive after it has stopped.
  `probe-bridge` takes the window from its medium in slices of 0.1 s and sends each slice at once;
  a frame's `ts` is the time the medium received it when the medium says so (the SocketCAN medium
  does), else the time its slice ended; it ends the capture early when the client has closed the
  connection. Without `seconds`, its window is 60 s when a `count` is given (the capture
  ends at the `count`-th frame) and 2 s otherwise.
- `inject`: one `inject`, one `ack`. The server MUST answer `ack` only for a frame it handed to the
  medium, and `error` for a frame it refuses (malformed hex, a frame the device rejects).
- `replay`: one `replay`, one `replayed`. A frame that does not decode refuses the replay with
  `error`. The client checks the pcap link type against `pcap_dlt` before sending anything, and
  rewrites sub-GHz headers itself (`--freq`, `--mod`, `--rate`): the wire carries the final bytes.

### 7.2 OP groups

Every operation travels as `op` and is answered by `op_result` or `error`. The arguments are exactly
the ones listed; one marked optional is absent when the operator does not give it. The Result column
is informative: it names the keys the client reads, and a server may add others. The discovery
operation of each group, the one its announcement promises, reads and never writes.

| `op.verb` | `args` | Result |
|---|---|---|
| `gatt.enum` | none | discovery for `gatt`: `characteristics`, rows of `handle`, `uuid`, `props` |
| `gatt.read` | `handle` | `value` (hex), or `error` (an ATT code) |
| `gatt.write` | `handle`, `value`, `response` | `ok`, or `error` (an ATT code) |
| `spi.id` | `cs` | discovery for `spi`: the JEDEC identification (`jedec_id`, a part `name`) |
| `spi.read` | `addr`, `len`, `cs` | `data` (hex) |
| `spi.write` | `addr`, `data`, `cs` | `ok` |
| `spi.reg` | `name`, `value` (optional), `cs` | the register `name` and its value; a write when `value` is given |
| `spi.xfer` | `mosi`, `cs` | the bytes clocked back |
| `jtag.scan_chain` | none | discovery for `jtag`: `taps`, rows of `index`, `idcode`, `irlen`, `name` |
| `jtag.idcode` | `tap` | `idcode` |
| `jtag.halt` | `tap` | the halt state |
| `jtag.resume` | `tap`, `addr` (optional) | the run state |
| `jtag.read` | `addr`, `words` | `words` |
| `jtag.write` | `addr`, `word` | the write outcome |
| `jtag.reg` | `name` (optional) | one register, or all of them |
| `i2c.scan` | none | discovery for `i2c`: `devices`, the 7-bit addresses that acknowledged |
| `i2c.read` | `addr`, `n`, `reg` (optional) | `data` (hex), `ack` |
| `i2c.write` | `addr`, `data`, `reg` (optional) | `ack` |
| `i2c.reg` | `name`, `value` (optional) | the register `name` and its value |
| `esp.summary` | none | discovery for `esp`: the eFuse, key block, flash and boot state |
| `esp.burn_key` | `block`, `purpose`, `data` | `ok`; refused for a burned or write-protected block |
| `esp.burn_efuse` | `field`, `value` | `ok`, `field`, `old`, `new` |
| `esp.read_protect` | `block` | `ok`, `block` |
| `esp.write_flash` | `region`, `data`, `encrypt` | `ok`, `region`, `bytes`, `encrypted`, `signed` |
| `esp.read_flash` | `region` | `region`, `data`, `opaque` |
| `esp.reboot` | none | `banner`, `verdict`; the banner is then read with `uart read` |
| `subghz.bands` | none | discovery for `subghz`: `bands`, the ISM bands the target lists |
| `subghz.demod` | `capture` (optional) | a modulation and rate hint, never a decoded payload |

### 7.3 Protocols, shapes and verbs as shipped

| Protocol | Shape | Verbs announced | Served by |
|---|---|---|---|
| `ble` | `transaction` | `scan`, `gatt` | `probe-bridge` (`hci`), `probe demo` |
| `can` | `packet` | `scan`, `sniff`, `inject`, `replay` | `probe-bridge` (`socketcan`) |
| `uart` | `stream` | `scan`, `uart` | `probe-bridge` (`serial`) |
| `spi` | `transaction` | `scan`, `spi` | `probe-bridge` (`ftdi`) |
| `jtag`, `i2c` | `transaction` | `scan` and the group | simulated targets |
| `zigbee` | `packet` | `scan`, `sniff`, `inject`, `replay` | simulated targets |
| `subghz` | `packet` | `scan`, `sniff`, `inject`, `replay`, `subghz` | simulated targets |
| `esp` | `op_console` | `scan`, `esp`, `uart` | simulated targets |

### 7.4 Capture link types

`capabilities.pcap_dlt` names the pcap link type of the frames of `sniff` and `replay`.

| Protocol | DLT | Name |
|---|---|---|
| `ble` | 256 | `LINKTYPE_BLUETOOTH_LE_LL_WITH_PHDR` |
| `can` | 227 | `LINKTYPE_CAN_SOCKETCAN`. On the wire a frame is the SocketCAN `struct can_frame` as the kernel hands it, `can_id` little-endian; in the pcap the link type stores `can_id` in network byte order, and the client converts when it writes a capture and when it reads one to replay |
| `zigbee` | 195 | `LINKTYPE_IEEE802_15_4_WITHFCS` |
| `subghz` | 147 | `DLT_USER0`: an 8-byte pseudo-header (u32 frequency in Hz, u8 modulation, u16 rate, u8 payload length, little-endian), then the payload |
| `spi` | 148 | `DLT_USER1`, transaction record (optional pcap) |
| `jtag` | 149 | `DLT_USER2`, transaction record (optional pcap) |
| `esp` | 150 | `DLT_USER3`, transaction record (optional pcap) |
| `i2c` | 151 | `DLT_USER4`, transaction record (optional pcap) |

## 8. Errors and connection fate

| What the server receives | It MUST | The connection |
|---|---|---|
| a first message that is not `hello` | answer `error` (or close at once) and serve nothing | closed |
| `hello` without the token the server requires, or with another one | answer `error` `token required: this bridge serves only the user who started it` and serve nothing | closed |
| `hello` with a version it does not serve, or an unreadable one | SHOULD answer `error` (MAY answer `welcome` v1, MUST NOT answer another version) | closed after the `error` |
| a type it does not know, or does not serve on its shape | answer `error` | stays usable |
| a request it serves but cannot carry out (bad arguments, a medium fault, a refused frame) | answer `error`, never a guessed result | stays usable |
| a length prefix above `MAX_MSG` | close without awaiting the body; it MAY send `error` first | closed |
| a length prefix of 0, a body that is not UTF-8 JSON, a non-object, an object without `t` | answer `error` or close, and not act on it | closed, or usable after the `error` |
| silence past its read deadline | close | closed |
| no progress on a write past its write deadline (a peer that does not read) | close | closed |

In every row the server keeps serving other connections. An internal fault reaches the peer only
as an `error` that says what failed, and a fault of the medium (its configuration, its capabilities,
an operation, a result the codec cannot carry) is never allowed to stop the server. A medium that
is gone (a device unplugged, its line hung up, its interface removed) is not a fault of this kind:
the server ends the streams it serves (section 6.3) and MAY stop; `probe-bridge` exits with status
1, so that a supervisor restarts it once the device is back. `probe-bridge`
sends `bad frame: <codec reason>` for a frame it refused, `op '<verb>' failed: <reason>` for a
medium fault in an operation (`scan failed: <reason>`, `inject failed: <reason>` for those two), `config or capabilities failed: <reason>` before closing a connection whose `hello` the medium
could not take, and `<type> reply too large to send` or `<type> reply cannot be sent` when a reply
would break the codec. Text of the peer's or the medium's making is control-safe and cut to 120
characters (`_ERROR_DETAIL_MAX`); a type is never echoed as a language-level repr. The lab kit sends
`internal lab error`.

On the client side, an `error` in place of a reply fails the command with exit status 1, its `msg`
rendered control-safe; a malformed message from the server is a `malformed frame from target`
fault; a silent server is a `target went silent` fault after `ESP_PROBE_TIMEOUT`.

## 9. Bounds

Every bound a peer can trip, with the code constant it is held to.

| Constant | Value | Side | Meaning |
|---|---|---|---|
| `wire.PROTO_VERSION` | 1 | both | the wire version of the whole 1.x series |
| `wire.MAX_MSG` | 8388608 | both | largest message body, bytes; a larger declared length is refused unread |
| `wire.SERVER_ID_MAX` | 64 | both | longest `welcome.server` |
| `wire.TOKEN_MAX` | 128 | both | longest `hello.token` |
| `server._CONTROL_READ_TIMEOUT` | 10.0 | probe-bridge | seconds a handshake or a request may take to arrive before the connection is reaped |
| `server._PREAUTH_HELLO_TIMEOUT` | 1.0 | probe-bridge | on a bridge that requires a session token, seconds a new connection has to deliver its `hello` |
| `server._WRITE_TIMEOUT` | 10.0 | probe-bridge | seconds a write to the peer (a reply, or the raw feed) may make no progress before the connection is dropped |
| `server._ERROR_DETAIL_MAX` | 120 | probe-bridge | longest text of the peer's or the medium's making inside an `error` |
| `server._PACKET_SNIFF_COUNT_WINDOW` | 60.0 | probe-bridge | capture window, seconds, when `sniff` gives a `count` and no positive `seconds` |
| `server._PACKET_SNIFF_WINDOW` | 2.0 | probe-bridge | capture window, seconds, when `sniff` gives neither bound |
| `server._PACKET_SNIFF_SEND_GRACE` | 2.0 | probe-bridge | past its window, how long a capture keeps sending to a peer that reads slower than the medium produced; then the rest is dropped and the capture ends |
| `server._PACKET_SNIFF_MAX` | 300.0 | probe-bridge | ceiling on `sniff.seconds`, whatever the wire value |
| `server._SCAN_MAX` | 300.0 | probe-bridge | ceiling on `scan.seconds` |
| `server._SCAN_COUNT_MAX` | 100000 | probe-bridge | ceiling on `scan.count` |
| `virtual.HANDSHAKE_TIMEOUT` | 10.0 | client | total budget, seconds, for the connection plus `welcome` |
| `virtual.TXN_DEFAULT_TIMEOUT` | 30.0 | client | budget for every later reply (`ESP_PROBE_TIMEOUT` overrides it) |
| `virtual.SNIFF_DEFAULT_SECONDS` | 30.0 | client | `seconds` the client sends when the operator gives neither count nor time |
| `virtual.SNIFF_COUNT_ONLY_TIMEOUT` | 60.0 | client | wall-clock guard on a count-only capture |
| `virtual.SNIFF_END_DRAIN_GRACE` | 1.0 | client | past its own window, how long the client keeps reading for the frames of the window's end and the `sniff_end` |
| `virtual.SCAN_TXN_MARGIN` | 5.0 | client | added to `scan.seconds` for the reply budget of a long scan |
| `backend.UART_READ_DRAIN_CAP` | 2.0 | client | how long a raw-stream read may run past its first-byte wait, however the line dribbles |
| `backend.UART_READ_MAX_BYTES` | 8388608 | client | largest raw-stream read, bytes (`ESP_PROBE_MAX_READ_BYTES` overrides it) |

A server that is not `probe-bridge` chooses its own values but MUST have the same kinds of bound: a
handshake deadline, a finite default capture window, a ceiling on `seconds`. The client never relies
on them: it bounds every read and every capture by its own clock.

## 10. Compatibility and evolution

- `PROTO_VERSION` stays 1 for the whole 1.x series, and the sixteen types of section 5 are frozen.
- Additive changes need no new version: an optional field, an OP verb, a key in `meta`, `config`,
  `capabilities` or `radio`. They work because a receiver ignores what it does not know.
- 1.0 added four optional fields, one config key and one capabilities key: `hello.client`,
  `hello.token`, `welcome.server`, `sniff.radio`, `config.spi_hz`, `capabilities.stream_end`. A
  0.1 server ignores the four a client sends (`hello.client`, `hello.token`, `sniff.radio`,
  `config.spi_hz`) and sends neither `server` nor `stream_end`; a 1.0 client reads a `welcome`
  without `server` as an unnamed server, and one without `stream_end` as a server held to the
  strict end-of-stream rule (section 6.3).
- A 0.1 or 1.0rc server ignores `hello.token`; a client older than 1.0.0 cannot reach a
  probe-bridge started with `--announce` by 1.0.0 or later.
- Anything that is not additive (a field changing type or meaning, a required field added, a type
  removed, a change to the framing) sets `PROTO_VERSION = 2` and ships as `espilon-probe` 2.0.0.

## 11. Byte vectors

The exact bytes of v1 messages, to test a server or a client against. The first three are what the
0.1.0 codec produced, the one every deployed target carries; the current codec encodes and decodes
each vector below, and the 0.1.0 codec decodes them too. Each vector is the 4-byte length prefix in
hex, then the body.

<!-- vector HELLO_V1 -->
```text
length: 00 00 00 32
body: {"t":"hello","version":1,"config":{"baud":115200}}
```

<!-- vector WELCOME_V1 -->
```text
length: 00 00 00 82
body: {"t":"welcome","version":1,"capabilities":{"protocol":"spi","channels":[],"verbs":["scan","spi"],"shape":"transaction","meta":{}}}
```

<!-- vector SNIFF_V1 -->
```text
length: 00 00 00 3a
body: {"t":"sniff","count":1,"seconds":null,"channel":433920000}
```

The same three messages with the 1.0 optional fields:

<!-- vector HELLO_1_0 -->
```text
length: 00 00 00 51
body: {"t":"hello","version":1,"config":{"baud":115200},"client":"espilon-probe/1.0.0"}
```

<!-- vector WELCOME_1_0 -->
```text
length: 00 00 00 a0
body: {"t":"welcome","version":1,"capabilities":{"protocol":"spi","channels":[],"verbs":["scan","spi"],"shape":"transaction","meta":{}},"server":"probe-bridge/1.0.0"}
```

<!-- vector SNIFF_1_0 -->
```text
length: 00 00 00 6d
body: {"t":"sniff","count":1,"seconds":null,"channel":433920000,"radio":{"freq":433920000,"mod":"ook","rate":2000}}
```

## 12. Checking a server: `wirecheck`

    python -m espilon_probe.bridges.wirecheck tcp://host:port [--strict] [--inject-hex HEX]
        [--baud N] [--timeout S] [--sniff-slack S] [--announce PATH]

It opens a fresh connection per probe and checks the handshake and the capabilities, the `server`
form, the version refusal, that nothing is served before `hello`, unknown types, an oversize prefix,
malformed bodies, unknown fields, the server-side capture bound, the honesty of every announced verb
(section 6.2) and that every `error` it received carried a `msg`. After each hostile probe it makes a
fresh handshake, to prove the server still serves. Each line is `PASS`, `FAIL`, `WARN` or `SKIP`
with what was proved, and the last line is the verdict.

Every ordinary `hello` it sends is the client's own (`client` is `espilon-probe/<version>`), so a
server cannot announce one thing to the check and another to players. `config` carries `baud` only
when `--baud` names one, as the client does: a serial relay applies it, and neither a check nor a
plain `probe` command changes the rate of a live link. With `--baud N` the `hello` is byte for byte
the one `probe --baud N` sends; without it, the one a plain `probe` sends.

A `probe-bridge` started with `--announce` serves only a `hello` that carries the token of its
announce file (section 4). `--announce PATH` reads that token and puts it in every `hello` the check
sends, the hostile ones too, so the version refusal still tests the version and not the token. It
also adds the `token` check: a `hello` without `token`, then one with another token of the same
length (one hex digit changed), must each get `error` with the token refusal, then a close, and no
`welcome`. That is a PASS; a `welcome` to either is a FAIL (`the server ignores its token`), and so
is any other reply or no reply. Without `--announce`, a server that answers the baseline handshake
with the token refusal gets no verdict (exit 2, `pass --announce PATH`): every hostile probe would
otherwise read as an `error` then close, a PASS that proves nothing.

The version refusal sends `hello` with version 2, `"1"`, `true`, `1.0`, `0` and `null`. For each:
`error` then close is a PASS; `welcome` v1 is a WARN (accepted and answered as v1, allowed, not the
SHOULD); a close without `error` is a WARN; a `welcome` claiming another version, another reply, an
`error` that leaves the connection open, or no answer at all, is a FAIL.

The capture bound sends `sniff` with `seconds` = 1, with and without `count` = 1: the capture must
have ended (`sniff_end` received) within 1 s plus the slack, whatever `--timeout` says. The slack is
1 s, the server's own latency on a local link; `--sniff-slack S` (at most 30) widens it for a slow
one, such as a relay reached through a tunnel, and the result line prints the slack used.

- Exit 0: conformant. Exit 1: not conformant. Exit 2: usage error, nothing listening, a server
  that requires a session token and no `--announce`, or no verdict.
- An absent `welcome.server` is a warning, since the field is optional in v1.
- `inject` transmits on the medium, so it is exercised only with `--inject-hex` naming a frame the
  medium accepts; otherwise it is a `SKIP`, and the verdict line names it as announced but not
  exercised. `replay` is exercised with an empty list, which proves the message is served, not that
  frames reach the medium. The `sniff` probes capture for up to 1 s each and so take, from a
  persistent server's buffer, every frame the medium holds or receives meanwhile; a `uart` probe
  can consume buffered console output. Run `wirecheck` on a target whose buffered traffic you do not
  need.
- A one-second capture whose frames come back call after call is a warning: frames sharing one
  `ts` are one `take_frames` call's batch, and three batches in a row of two frames or more that
  each begin with the whole previous batch (or, failing batches, a capture that is one block
  repeated three times or more) are what a medium handing over its whole queue on every call
  produces. A real bus repeating itself exactly can look the same, which is why it is a warning
  and not a failure; a server that stamps each frame with its own time is checked by the second
  rule only.
- A frame time between 0 and 1e9 (before 2001) is a warning: it is not a wall-clock time, and the
  usual cause is a medium stamping frames with `time.monotonic()`, which dates the pcap in 1970.
- `--strict` counts warnings and announced verbs left unexercised as failures. It is the mode for a
  CI gate: a server that announces `inject` passes it only with a frame it really accepts.
- Everything the server sends is untrusted, and is printed control-safe.
