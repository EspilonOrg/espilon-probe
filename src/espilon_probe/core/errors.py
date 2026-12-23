"""Shared operator-facing error type.

`ProbeError` is the one clean failure the CLI catches and renders as `probe: {msg}` with a
nonzero exit, never a traceback. It is raised for expected, operator-visible faults:
an unsupported verb on this protocol, a malformed argument only the protocol layer can
judge, a target/transaction-level refusal, a replay onto the wrong link type.

It is deliberately a `RuntimeError` subclass so existing `except RuntimeError` sites keep
catching it, while new code can catch `ProbeError` specifically. It is distinct from
`wire.ProtocolError` (a wire-framing fault one layer down); a wire fault may be wrapped into
a `ProbeError` for presentation, but the two types are not the same.
"""

from __future__ import annotations


class ProbeError(RuntimeError):
    """Operator-facing, expected failure. The CLI prints `probe: {msg}` and exits non-zero."""


class ConnectionClosed(ProbeError):
    """A stream connection ended before the read was over, and the client did not end it: closed
    in order or reset by the far end (wire-protocol.md section 6.3). Only the client ends a stream,
    so this is a bridge, a target, a relay or a network gone, not a quiet line: told apart from
    "nothing received", and an error. The one exception, an orderly close after the first byte
    from a server that announced `stream_end: "close"`, is the end of the stream, not this.
    `received` holds what came before the cut, for a caller that prints it first."""

    def __init__(self, after: float, received: bytes = b""):
        super().__init__(
            f"the connection closed after {after:.1f}s, before the read was over: the bridge or "
            "the target went away (stopped or killed, its device unplugged, replaced by another "
            "bridge on the device, or the network or a tunnel dropped)")
        self.after = after
        self.received = received


class Unreachable(ProbeError):
    """The connection could not be made in time: nothing answers at that address. Told apart from a
    target that accepted the connection and is busy, or refused it and said why."""


class TargetError(ProbeError):
    """The target answered that the operation failed. The connection is fine: told apart from one
    that was cut."""


class UsageError(ProbeError):
    """The command line asks for something that does not apply: an unknown backend, an option the
    current protocol cannot honour. The CLI prints `probe: {msg}` and exits 2, the usage-error code
    argparse already uses, so a script can tell "you typed it wrong" (2) from "it failed" (1)."""
