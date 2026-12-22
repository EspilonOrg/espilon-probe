"""espilon_probe.bridges - the generic real/loopback bridge (docs/design/02-bridge-contract.md).

A bridge terminates the wire tunnel (`core/wire.py`) into a real medium (serial/pty for the UART
pilot; CAN, SPI, ... later). It is generalist infrastructure: NO flag, NO device model, NO course
content - it opens a medium and moves bytes.

CRITICAL BOUNDARY (docs/design/00 decision 8, docs/design/02 section 4): this is a SEPARATE import surface. The
client core (`espilon_probe.cli`, `espilon_probe.core`, `espilon_probe.protocols`) never imports
this package; the loopback launcher spawns `probe-bridge` as a SUBPROCESS, it does not import
bridge code in-process. That is what keeps the client core stdlib-only while a medium here is free
to carry an optional third-party dependency (imported lazily inside that one medium module). The
serial/pty medium of this pilot is pure stdlib, so `probe --backend serial` works out of the box.

It imports the same `core/wire.py` the client does, so the two sides can never drift.

Public API, stable from 1.0 (`__all__`): write a target in Python as a `Medium`, then `serve` it.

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

    serve(Lamp())                    # 127.0.0.1, a free port, printed on stdout

`espilon_probe/examples/toy_target.py` (run it with `python -m espilon_probe.examples.toy_target`)
is a complete, commented target. Check one with
`python -m espilon_probe.bridges.wirecheck tcp://127.0.0.1:<port> --strict`.
"""

from __future__ import annotations

import signal
import threading
from typing import Any, Callable, Protocol

from ..core import wire
from .cli import READY_PREFIX as _READY_PREFIX
from .server import (IPV6_UNSUPPORTED, BridgeServer, RemoteListenRefused, _is_ipv6_literal,
                     _resolves_to_loopback)

__all__ = ["BridgeServer", "Medium", "RemoteListenRefused", "serve"]

# What a medium must implement, per shape, beyond `shape`, `caps` and `apply_config` (which every
# shape needs). `serve` refuses a medium that lacks one before it opens or binds anything.
_SHAPE_METHODS: dict[str, tuple[str, ...]] = {
    "packet": ("inject", "take_frames"),
    "stream": ("peek", "consume", "write"),
    "transaction": ("op",),
    "op_console": ("op", "peek", "consume"),
}


class Medium(Protocol):
    """What `BridgeServer` calls on a medium. A target is any object with this surface.

    Every medium has `shape`, `caps` and `apply_config`; the other methods depend on the shape, and
    one the shape does not use need not exist:

      - "transaction": `op` (BLE GATT, SPI, JTAG...: each verb runs against the target);
      - "packet": `inject`, `take_frames` (CAN, sub-GHz...: frames are relayed);
      - "stream": `peek`, `consume`, `write` (a UART console: a raw byte pipe);
      - "op_console": `op`, `peek`, `consume` (the transaction surface plus a read-only console).

    `scan` is needed by any shape that announces the "scan" verb. Optional hooks `open()`,
    `close()` and `alive()` are used by `serve` when present (see there). `interrupt()`, also
    optional, is called from another thread when the server must stop at once
    (`BridgeServer.interrupt`): it should make a `write` waiting on the device return, and stop
    reading it; the medium's owner closes it afterwards.

    Everything a method receives comes off the network: check it, and raise when you cannot
    interpret it. A raise becomes one wire `error` to that client, never the end of the server; so
    does a return value of the wrong type (`op` not returning an object, `scan` or `take_frames`
    not returning a list). The server handles one connection at a time, so no two methods run
    concurrently.

    No method may block: `op`, `scan` and `apply_config` included. Every client waits on the one
    that runs, and Python cannot interrupt a thread, so a method that hangs on a device hangs the
    server for good. Put a timeout on every device call, and return or raise when it expires.
    (docs/reference/wire-protocol.md, sections 5 to 7, is the wire side of each method.)
    """

    #: One of "transaction", "packet", "stream", "op_console"; equal to `caps()["shape"]`.
    shape: str

    def caps(self) -> dict:
        """The capabilities object sent in `welcome`: `protocol`, `channels`, `verbs`, `shape` and
        `meta`, plus `pcap_dlt` on a packet medium that announces sniff or replay. Announce only
        the verbs this medium serves: `wirecheck` exercises every one it sees."""
        ...

    def apply_config(self, config: dict) -> None:
        """Apply the client's link settings from `hello.config` (for example `baud`). Called once
        per connection, before `caps`. Ignore keys you do not know; raise on a value you cannot
        apply, which refuses that connection with an `error`."""
        ...

    def scan(self, seconds: float | None = None, count: int | None = None) -> list:
        """Needed when "scan" is announced. Return a list of objects, one per device, channel or
        chip found. The server has already validated and clamped `seconds` and `count`; None
        means "your default"."""
        ...

    def op(self, verb: str, args: dict) -> dict:
        """Transaction and op_console shapes: run one operation and return its result object, sent
        back as `op_result`. A refusal the protocol defines is a result too (for example
        `{"error": 2}`, an ATT error); raise for a verb or an argument you cannot interpret."""
        ...

    def inject(self, frame: bytes) -> None:
        """Packet shape: transmit one frame. Raise when it did not go out, so the client is told
        instead of being acknowledged for a frame that was never sent."""
        ...

    def take_frames(self, count: int | None, deadline: float) -> list:
        """Packet shape: return the frames captured since the previous call, oldest first, at
        most `count` when it is not None, and return by `deadline` (a `time.monotonic()` value) at
        the latest. Each item is the frame's `bytes` (or `bytearray`), or a `(time.time(), bytes)`
        pair giving the time the frame was received; a bare frame gets the time its call ended. A
        sniff window is served in short slices, each one call, so the frames reach the client while
        it is still reading: do not return the same frame twice. Anything else in the list refuses
        the whole capture with an `error`."""
        ...

    def peek(self) -> bytes:
        """Stream and op_console shapes: device output received and not yet consumed, left in
        place. b"" when there is none; never block."""
        ...

    def consume(self, n: int) -> None:
        """Stream and op_console shapes: drop the first `n` bytes `peek` returned (the client has
        them)."""
        ...

    def write(self, data: bytes) -> None:
        """Stream shape: send client bytes to the device."""
        ...


def _missing_methods(medium: Any) -> list[str]:
    needed = ("caps", "apply_config") + _SHAPE_METHODS[medium.shape]
    return [name for name in needed if not callable(getattr(medium, name, None))]


def _exit_on_sigterm(signum, frame) -> None:
    raise SystemExit(0)


def serve(medium: Medium, host: str = "127.0.0.1", port: int = 0, *, allow_remote: bool = False,
          idle_timeout: float | None = None,
          on_ready: Callable[[int], None] | None = None) -> None:
    """Serve `medium` on the probe wire; blocks until the server stops.

    Before anything is opened or bound, `medium.shape` must be a known shape and the medium must
    have the methods that shape needs (`Medium`), or TypeError is raised; `idle_timeout` must be
    None or a number of seconds above 0, or ValueError is raised.

    Optional hooks, called when the medium has them: `open()` before the port is bound, `close()`
    on the way out (always, also on an error or SIGTERM), and `alive()`, polled between
    connections: once it returns False the server stops.

    `alive()` that raises counts as False.

    `host` must be an IPv4 loopback address unless `allow_remote` is True (an IPv6 literal raises
    ValueError: not supported yet). The wire has no
    authentication and no encryption, so with a remote address anyone who reaches the port drives
    the medium: prefer a tunnel (SSH, WireGuard) to a loopback port. A refused address raises
    RemoteListenRefused before the medium is opened and before the port listens.

    Once listening, `on_ready(port)` gets the bound port; without it the line
    `PROBE_BRIDGE_LISTENING <port>` is printed, as `probe-bridge` does. `idle_timeout` stops the
    server after that many seconds without a connection; None, the default, serves forever.

    From the main thread, SIGTERM (systemd, `docker stop`, `kill`) becomes a normal exit so
    `close()` runs; the previous handler is restored on return.

    A listener that can no longer accept raises: a failed wait for a connection, or an
    `accept()` error that is not the one connection's (EMFILE, ENFILE), is raised as that OSError,
    after `close()`. A connection reset while it waited is skipped. In a process that holds more
    than 1023 descriptors, the stream pump, the console and the serial medium still wait with
    select(), which takes descriptors below 1024 only (planned for 1.0.2)."""
    shape = getattr(medium, "shape", None)
    if not isinstance(shape, str) or shape not in _SHAPE_METHODS:
        raise TypeError(f"medium.shape must be one of: {', '.join(wire.SHAPES)}")
    missing = _missing_methods(medium)
    if missing:
        raise TypeError(f"a {shape} medium needs: {', '.join(missing)}")
    if idle_timeout is not None and (isinstance(idle_timeout, bool)
                                     or not isinstance(idle_timeout, (int, float))
                                     or not idle_timeout > 0):
        raise ValueError("idle_timeout must be None or a number of seconds above 0")
    if _is_ipv6_literal(host):
        raise ValueError(IPV6_UNSUPPORTED)
    if not allow_remote and not _resolves_to_loopback(host):
        # Early, before the medium is opened; bind() checks again on the address it really holds.
        raise RemoteListenRefused(f"refusing to listen on '{host}': not a loopback address, and "
                                  "allow_remote is False")

    previous = None
    if threading.current_thread() is threading.main_thread():
        previous = signal.signal(signal.SIGTERM, _exit_on_sigterm)
    server = BridgeServer(medium, host, port, allow_remote=allow_remote)
    try:
        if callable(getattr(medium, "open", None)):
            medium.open()
        bound = server.bind()
        if on_ready is None:
            # the line `probe-bridge` prints: a script starting either reads the port the same way
            print(f"{_READY_PREFIX} {bound}", flush=True)
        else:
            on_ready(bound)
        alive = getattr(medium, "alive", None)
        server.serve_forever(idle_timeout=idle_timeout, liveness=alive if callable(alive) else None)
    finally:
        if previous is not None:
            signal.signal(signal.SIGTERM, signal.SIG_IGN)   # a second SIGTERM cannot cut close()
        try:
            server.close()
            if callable(getattr(medium, "close", None)):
                medium.close()
        finally:
            if previous is not None:
                signal.signal(signal.SIGTERM, previous)
