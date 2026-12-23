---
description: "Write a target in Python and serve it on the probe wire with espilon_probe.bridges.serve, then check it with wirecheck --strict."
search_fr: écrire une cible, simuler un appareil, cible virtuelle
---

# Write a target

A target is a Python object that models a device; `espilon_probe.bridges.serve` puts it on the
probe wire, and the ordinary `probe` client drives it. This is the public API, stable from 1.0:
`serve`, `Medium`, `BridgeServer` and `RemoteListenRefused` in `espilon_probe.bridges`.

## The smallest target

```python
from espilon_probe.bridges import serve


class Lamp:
    shape = "transaction"

    def caps(self):
        return {"protocol": "ble", "channels": [], "verbs": ["gatt"],
                "shape": "transaction", "meta": {}}

    def apply_config(self, config):
        pass

    def op(self, verb, args):
        if verb == "gatt.enum":
            return {"characteristics": []}
        raise ValueError("unsupported op")


serve(Lamp())    # 127.0.0.1, a free port, printed as PROBE_BRIDGE_LISTENING <port>
```

Two complete, commented targets ship in the package, `espilon_probe.examples`; copy one and
change the model (`python -c "import espilon_probe.examples.toy_target as m; print(m.__file__)"`
prints where the file is):

- `espilon_probe.examples.toy_target`: a **transaction** target, the BLE door lock of `probe demo`;
- `espilon_probe.examples.can_target`: a **packet** target, a CAN bus with two nodes and an
  OBD-II answer, the one [Your first target](../getting-started/first-target.md) captures to a
  pcap.

## The `Medium` surface

The methods a medium needs depend on its shape:

| Shape | Methods | Typical device |
|---|---|---|
| `transaction` | `op(verb: str, args: dict) -> dict` | BLE GATT, SPI, JTAG, I2C |
| `packet` | `inject(frame: bytes) -> None`, `take_frames(count: int \| None, deadline: float) -> list[bytes]` | CAN, sub-GHz |
| `stream` | `peek() -> bytes`, `consume(n: int) -> None`, `write(data: bytes) -> None` | a UART console |
| `op_console` | `op`, `peek`, `consume` | transactions plus a read-only console |

Every medium has `shape: str`, `caps() -> dict` and `apply_config(config: dict) -> None`;
`scan(seconds: float | None, count: int | None) -> list[dict]` returns one object per device, and
the client prints its keys as columns.

`scan(seconds, count)` is needed when `caps()` announces `scan`. Optional hooks: `open()`,
`close()`, `alive()`. `serve` refuses a medium that lacks a method its shape needs, before it binds
anything.

## Rules a target must follow

- Everything a method receives comes off the network: check it, and raise when you cannot
  interpret it. A raise becomes one wire `error` for that client, never the end of the server.
- A refusal the protocol defines is a result, not an exception: `{"error": 2}` is an ATT error.
- No method may block: put a timeout on every device call.
- Announce only the verbs you serve: the client sends a verb on that list alone.
- `serve` listens on loopback; another address needs `allow_remote=True`, because the wire has no
  authentication.

## A stream target: a console

A UART console is a byte pipe: the server asks your medium what the device printed (`peek`), tells
it what the client has taken (`consume`), and hands it what the client typed (`write`):

```python
import threading

from espilon_probe.bridges import serve


class EchoConsole:
    """A UART console that echoes what it receives and answers `help`."""

    shape = "stream"

    def __init__(self):
        self._lock = threading.Lock()
        self._out = bytearray(b"boot ok\r\n> ")
        self._line = bytearray()

    def caps(self):
        return {"protocol": "uart", "channels": [], "verbs": ["scan", "uart"],
                "shape": "stream", "meta": {}}

    def apply_config(self, config):
        pass                               # a real line would apply config.get("baud") here

    def scan(self, seconds=None, count=None):
        return [{"port": "echo-console"}]

    def peek(self):
        with self._lock:
            return bytes(self._out)

    def consume(self, n):
        with self._lock:
            del self._out[:n]

    def write(self, data):
        with self._lock:
            for b in data:
                self._out.append(b)                    # echo
                if b in (0x0D, 0x0A):
                    cmd = self._line.decode(errors="replace").strip()
                    self._line.clear()
                    reply = "commands: help" if cmd == "help" else f"unknown: {cmd}"
                    self._out += f"\r\n{reply}\r\n> ".encode()
                else:
                    self._line.append(b)


serve(EchoConsole(), "127.0.0.1", 41002)
```

```console
$ probe --target tcp://127.0.0.1:41002 uart send help
boot ok
> help
commands: help
>
```

The first command also prints what the console said before anyone was connected (`boot ok` and
its prompt); the next ones print the echo of the command, its answer and the prompt. That last
`> ` ends without a newline, as a real console's prompt does; on a terminal probe adds one, so
your shell's prompt starts on its own line, and a file or a pipe gets the exact bytes.

## A packet target: frames

A packet medium receives frames with `inject(frame)` and hands over what the bus carried with
`take_frames(count, deadline)`. A short class is enough for a node that talks and listens:

```python
import time

from espilon_probe.bridges import serve
from espilon_probe.protocols import can


class Beacon:
    """A CAN node that sends id 0x123 ten times a second, and accepts any whole frame."""

    shape = "packet"

    def caps(self):
        return {"protocol": "can", "channels": [], "verbs": ["sniff", "inject"],
                "shape": "packet", "pcap_dlt": can.PCAP_DLT, "meta": {}}

    def apply_config(self, config):
        pass

    def inject(self, frame: bytes) -> None:
        can.decode_frame(frame)            # raises on anything but one whole 16-byte frame

    def take_frames(self, count: int | None, deadline: float) -> list[bytes]:
        time.sleep(max(0.0, deadline - time.monotonic()))     # one frame per call, at its end
        return [can.encode_frame(0x123, int(time.time()).to_bytes(4, "big"))]


serve(Beacon(), "127.0.0.1", 41003)   # prints PROBE_BRIDGE_LISTENING 41003
```

```console
$ probe --target tcp://127.0.0.1:41003 sniff -w beacon.pcap -t 1
$ python -m espilon_probe.bridges.wirecheck tcp://127.0.0.1:41003 --strict --inject-hex 2301000004000000deadbeef00000000
```

`espilon_probe.examples.can_target` is a complete one, with a scan and an answer
to a request. What the server expects of a packet medium:

- `caps()` carries `pcap_dlt`, the link type the client writes in the pcap: 227 for CAN.
- `inject(frame: bytes) -> None`: one frame, in the protocol's wire format (for CAN the 16-byte
  SocketCAN structure, `can_id` little-endian, as `can.encode_frame` builds it). Raise when it did
  not go out.
- `take_frames(count: int | None, deadline: float) -> list[bytes | tuple[float, bytes]]`: the
  frames captured since the previous call, oldest first, at most `count` when it is not None.
  `deadline` is a `time.monotonic()` value: return by then at the latest, earlier when `count`
  frames are there. The server calls it once per 0.1 s slice of a sniff window and sends what it
  returns at once, so never return the same frame twice: a queue handed over whole on every call is
  captured again and again. `wirecheck` warns when three calls in a row each begin with the whole
  previous call's frames (or the capture is one block repeated); a medium that stamps its own
  frames escapes that check, so do not rely on it.
- Time: return a `(time.time(), frame)` pair to give a frame the time it was received, as the
  `socketcan` medium does; a bare frame gets the time its slice ended. That time is the one in the
  pcap. Use `time.time()`, not `time.monotonic()` (the deadline's clock): a monotonic time dates
  the capture in 1970, and `wirecheck` warns about it.

## `serve()`

```python
serve(medium, host="127.0.0.1", port=0, *, allow_remote=False, idle_timeout=None, on_ready=None)
```

| Parameter | Meaning |
|---|---|
| `host`, `port` | where to listen; port `0` picks a free one |
| `allow_remote` | accept a `host` that is not loopback; otherwise `RemoteListenRefused` is raised before anything opens |
| `idle_timeout` | stop after that many seconds without a connection; `None` serves until stopped |
| `on_ready` | called with the bound port; without it, `PROBE_BRIDGE_LISTENING <port>` is printed |

`serve` blocks until the server stops. Before it binds, it checks `medium.shape` and the methods
that shape needs, and raises `TypeError` naming what is missing. SIGTERM (systemd, `docker stop`)
ends it cleanly: your `close()` runs. The server handles one connection at a time, so no two
methods of your medium run at once.

A listener that can no longer accept is an error, not a stop: when its wait for a connection
fails, or `accept()` fails for a reason that is not the one connection's (out of descriptors,
`EMFILE` or `ENFILE`), `serve` raises that `OSError` after your `close()` has run. A connection
reset while it waited is skipped, and the server goes on.

In a process that already holds more than 1023 file descriptors, the server accepts and answers
the handshake, but a stream session (the pump), the console and the serial medium still wait with
`select()`, which takes descriptors below 1024 only: a session there ends at once. They move to the
same wait as the listener in a later release.

## What each verb sends

The `op` verbs (`gatt.read`, `spi.read`, `jtag.halt`, ...), their arguments and the result object
the client expects for each are in [Wire protocol v1, section 7](../reference/wire-protocol.md#7-verb-semantics-per-protocol).
A refusal the protocol defines is a result, not an exception: `{"error": 2}` is the ATT error
Read Not Permitted, which the client prints by name.

For BLE GATT, the three a target needs:

| `op` verb | `args` | Result |
|---|---|---|
| `gatt.enum` | none | `{"characteristics": [{"handle": 3, "uuid": "fff3", "props": "RW"}, ...]}` |
| `gatt.read` | `{"handle": 3}` | `{"value": "6f70656e"}` (hex), or `{"error": <ATT code>}` |
| `gatt.write` | `{"handle": 2, "value": "01", "response": true}` | `{"ok": true}`, or `{"error": <ATT code>}` |

`props` is free text the client prints as is in `gatt enum`: the toy target uses `R`, `W` and `RW`,
the `hci` backend the Bluetooth names (`read,write-without-response,write`). `handle` arrives as a
number or as a string a client typed (`"0x0003"`): accept both, as
`espilon_probe.examples.toy_target` does.
Values are hex strings both ways.

## Check it

```console
$ python -m espilon_probe.bridges.wirecheck tcp://127.0.0.1:41000 --strict
$ python -m espilon_probe.bridges.wirecheck tcp://127.0.0.1:41001 --strict --inject-hex 2301000004000000deadbeef00000000
```

`wirecheck` plays the handshake, the error cases and every verb your target announces
([Wire protocol v1](../reference/wire-protocol.md), section 12). With `--strict`, a verb it could
not exercise is a failure, so give a packet target a frame to inject: `--inject-hex` takes the
whole frame, as hex, in the protocol's wire format. For CAN that is the 16-byte SocketCAN structure
with `can_id` little-endian: `23010000` is id `0x123`, `04` the data length, three bytes of
padding, then 8 data bytes (`deadbeef` and zeros). The same frame, built in Python:
`can.encode_frame(0x123, bytes.fromhex("deadbeef")).hex()` with
`from espilon_probe.protocols import can`. The capture probes take whatever the target has buffered
for up to a second each.

![wirecheck --strict: does a target speak the probe wire protocol?](../assets/demos/wirecheck@2x.gif){ width="954" }
