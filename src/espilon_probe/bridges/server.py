"""The generic bridge server: speaks core/wire.py, terminates the tunnel into a medium.

It is medium-agnostic - the same server serves any medium, dispatching on the medium's `shape`:

  - a STREAM medium (a real serial port, a pty, a console) answers the framed handshake, then
    upgrades a connection to a raw byte pipe on STREAM_ATTACH and pumps bytes per the half-duplex
    mode hint (docs/design/01 section 3, docs/design/02 sections 1-2);
  - a PACKET medium (a CAN bus, and later sub-GHz / Zigbee capture-replay / the BLE relay) stays
    FRAMED end to end: each verb is a self-contained length-prefixed-JSON transaction over the
    ORIGINAL wire - INJECT/ACK, SNIFF/FRAME/SNIFF_END, REPLAY/REPLAYED, SCAN. There is no
    STREAM_ATTACH analogue and ZERO core/wire.py change (docs/design/can-framed.md sections 0-1).
  - a TRANSACTION medium (BLE GATT, and later SPI / JTAG) also stays FRAMED end to end, but each
    verb is a semantic OP the medium RUNS against a stateful peer: the client sends OP{verb,args},
    the medium performs it (drives the virtual GattServer model, or the real OS stack) and returns
    a result the server echoes back as OP_RESULT. No relay surface (sniff/inject/replay) - those are
    refused. Same ORIGINAL wire, ZERO core/wire.py change (docs/design/ble-gatt.md section 1).

The server keeps ONE medium open and serves connections against it in a loop, so a persistent
bridge accumulates device RX (a stream's OS buffer, a packet medium's frame FIFO) across the
per-verb connections (docs/design/01 section 4). A short-lived auto-spawned bridge just serves one
connection before its parent tears it down.
"""

from __future__ import annotations

import hmac
import ipaddress
import math
import errno
import select
import selectors
import socket
import time

from .. import __version__
from ..core import wire
from ..core.fields import hex_bytes
from ..core.render import safe_text

# Server-side capture window for a PACKET sniff that gives no positive `seconds`. With a `count` it
# is the client's own count-only guard (`virtual.SNIFF_COUNT_ONLY_TIMEOUT`): `sniff -c N` waits for
# N frames for up to 60 s, and returns the moment the N-th is buffered. With neither bound (a client
# always sends one; this is for a peer that does not) the window is short.
_PACKET_SNIFF_COUNT_WINDOW = 60.0
_PACKET_SNIFF_WINDOW = 2.0

# Once its window is over, a capture still sending (a peer reading slower than the medium produced)
# stops after this grace: the frames not sent yet are dropped and the capture ends, so a slow or
# stalled peer holds the single-serving daemon for the window plus this, not for the whole backlog.
_PACKET_SNIFF_SEND_GRACE = 2.0

# A PACKET sniff is served in slices of this length: each slice's frames are sent as soon as it
# returns, so the client receives them inside its own window. One take_frames call for the whole
# window sent everything at the deadline, when a client bounded by the same `seconds` had stopped
# reading: `probe sniff -t N` against probe-bridge captured nothing.
_PACKET_SNIFF_SLICE = 0.1

# Hard server-side ceiling on a SNIFF `seconds`, whatever the wire value. `seconds` is
# attacker-influenced (it arrives off the wire), so an unbounded value would pin the medium in a
# take_frames wait for effectively forever and wedge the single-serving daemon. The client keeps its
# own (smaller) wall-clock bound; this only caps a hostile/buggy request. 300s is far longer than any
# legitimate interactive capture window yet can never wedge the daemon indefinitely.
_PACKET_SNIFF_MAX = 300.0

# Hard server-side ceiling on a SCAN `seconds` listen window, whatever the wire value. Like the sniff
# ceiling, `seconds` is attacker-influenced (off the wire), so an unbounded value would pin the medium
# in a scan for effectively forever and wedge the single-serving daemon. The client keeps its own
# window; this only caps a hostile/buggy request. Same 300s as the sniff cap.
_SCAN_MAX = 300.0

# Hard server-side ceiling on a SCAN `count` distinct-device early-stop, whatever the wire value.
# Like `seconds`, `count` is attacker-influenced (off the wire); a hostile value cannot pin the
# medium (the listen window still bounds it) but is clamped anyway for symmetry, so a buggy/hostile
# request can never make the medium allocate/track an absurd number of distinct advertisements.
_SCAN_COUNT_MAX = 100000

# Poll cadence for the raw pump: how often we re-check the medium for new RX and the client socket
# for EOF. Well below the client's inter-byte idle gap (UART_READ_IDLE_GAP) so a burst is forwarded
# inside the client's drain window. A wall-clock cadence the fidelity contract lets differ.
_PUMP_POLL = 0.02

# Deadline for a FRAMED control read (the HELLO handshake, and every INJECT/SNIFF/REPLAY/SCAN/
# STREAM_ATTACH request read). The daemon serves ONE connection at a time, so a connection that
# connects and then never makes protocol progress - never sends a valid HELLO, or stalls mid-verb -
# would otherwise wedge the accept loop forever and starve every other client (and stop idle_timeout
# from ever firing). A control read that does not complete within this budget is a dead/silent
# connection: we reap it and return to the accept loop. This bounds ONLY the framed control phase;
# the raw stream pump (an attached interactive console) is deliberately exempt - it can legitimately
# sit with no bytes for minutes and is instead ended by client EOF, not by inactivity. 10s is well
# above any real client's back-to-back HELLO->request latency yet reaps a dead peer promptly.
_CONTROL_READ_TIMEOUT = 10.0

# On a bridge that requires a session token, how long a new connection has to deliver its HELLO.
# A client sends it the moment it connects; a peer that does not is not one, and while it holds the
# single-serving daemon the owner's command waits behind it. Short, so another user of the machine
# cannot starve the owner with silent connections for the full control deadline each.
_PREAUTH_HELLO_TIMEOUT = 1.0

# Deadline for every write to a peer. A peer that sends requests and never reads the replies fills
# its receive window; an unbounded write would then block the single-serving daemon forever, the
# same wedge `_CONTROL_READ_TIMEOUT` closes on the read side. A write that makes no progress within
# this budget drops the connection. It also bounds the raw pump's feed to a read-mode client.
_WRITE_TIMEOUT = 10.0

# Longest text of a peer's or a medium's making that goes back in an ERROR message.
_ERROR_DETAIL_MAX = 120

# Listen backlog. The daemon serves one connection at a time and `_pump` holds that connection for
# the whole read, so while a read is in flight the accept() loop is busy - but the KERNEL still
# completes the TCP handshake for new connections into this backlog without the app calling
# accept(). A client's reachability probe (connect + close) therefore succeeds as long as the
# backlog is not full. It must be well above the expected concurrent fan-out (reachability + real
# connects from many first-touches) so a burst never overflows it and makes a probe spuriously fail
# -> which used to be misread as "no daemon" and spawn a second one. 8 was too small.
_LISTEN_BACKLOG = 256

# WELCOME.server: which server build answers, shown by `probe info` (an optional v1 field).
_SERVER_ID = f"probe-bridge/{__version__}"


class RemoteListenRefused(Exception):
    """A listen address that is not loopback, asked for without `allow_remote`.

    The wire has no authentication and no encryption: whoever reaches the port drives the medium.
    So a server binds a non-loopback address only when its caller said so explicitly."""


def _resolves_to_loopback(host: str) -> bool:
    """True only when every IPv4 address `host` resolves to is a loopback address.

    This is the early check (before a medium is opened). It resolves the name the way an AF_INET
    bind does; a name that does not resolve is not known to be loopback, so it is False. The
    authoritative check is `BridgeServer.bind`, on the address the socket actually holds."""
    try:
        infos = socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return False
    addrs = {info[4][0] for info in infos}
    return bool(addrs) and all(_is_loopback(a) for a in addrs)


def _is_ipv6_literal(host) -> bool:
    """True for an IPv6 address written as one (`::1`, `[::1]`): the server listens on IPv4 only,
    so such a host is refused for what it is, not as "not loopback"."""
    if not isinstance(host, str):
        return False
    try:
        return ipaddress.ip_address(host[1:-1] if host[:1] == "[" and host[-1:] == "]"
                                    else host).version == 6
    except ValueError:
        return False


IPV6_UNSUPPORTED = "IPv6 listen addresses are not supported yet: listen on 127.0.0.1"


def _alive(liveness) -> bool:
    """A medium's `alive()`, read defensively: one that raises is a medium that is gone, so the
    daemon stops cleanly instead of ending on a traceback."""
    try:
        return bool(liveness())
    except Exception:
        return False


def _is_loopback(addr: str) -> bool:
    try:
        return ipaddress.ip_address(addr).is_loopback
    except ValueError:
        return False                        # not an address we can read: not known to be loopback


def _version_refusal(hello: dict) -> str | None:
    """Why a HELLO's `version` cannot be served, or None when it can.

    Absent is read as v1 (the rule the client applies to WELCOME). An integer above PROTO_VERSION is
    a newer, non-additive wire. Anything else (a string, a bool, a float, zero or below) is not a
    version this server can interpret, and is refused rather than read as "probably 1". The peer's
    value is never echoed: the reason names only the version this server speaks."""
    if "version" not in hello:
        return None
    v = hello["version"]
    if isinstance(v, bool) or not isinstance(v, int) or v < 1:
        return f"unreadable wire protocol version; this server speaks v{wire.PROTO_VERSION}"
    if v > wire.PROTO_VERSION:
        return (f"unsupported wire protocol version (newer than v{wire.PROTO_VERSION}); "
                f"this server speaks v{wire.PROTO_VERSION}")
    return None


def _token_ok(value, expected: str) -> bool:
    """Whether a HELLO's `token` is the session token this server requires. Absent, not a string,
    not ASCII, longer than wire.TOKEN_MAX, or different: all False, and all answered the same way.
    The comparison takes the same time wherever the first difference is."""
    return wire.token_ok(value) and hmac.compare_digest(value, expected)


def _detail(e: BaseException) -> str:
    """A medium's or codec's exception text, made safe and short for an ERROR message."""
    return safe_text(str(e), limit=_ERROR_DETAIL_MAX)


def _type_label(t) -> str:
    """A peer-supplied type or verb for an ERROR message: quoted, control-safe, bounded, never a
    Python repr of whatever the peer sent."""
    return "'" + safe_text(t, limit=40) + "'" if isinstance(t, str) else "of a non-string type"


def _sniff_count(msg: dict) -> int | None:
    """The `count` bound of an untrusted SNIFF message: a positive integer, else None."""
    count = msg.get("count")
    if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
        return None
    return count


def _sniff_window(msg: dict) -> float:
    """The length of a PACKET sniff window in seconds, from an untrusted SNIFF message: its
    `seconds` when it is a positive number, clamped to `_PACKET_SNIFF_MAX` so a huge value cannot
    pin the single-serving daemon; else `_PACKET_SNIFF_COUNT_WINDOW` for a count-only capture, and
    `_PACKET_SNIFF_WINDOW` when neither bound is given."""
    seconds = msg.get("seconds")
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not seconds > 0:
        return _PACKET_SNIFF_COUNT_WINDOW if _sniff_count(msg) is not None else _PACKET_SNIFF_WINDOW
    return min(float(seconds), _PACKET_SNIFF_MAX)


def _frame_item_ok(item) -> bool:
    """A take_frames item: frame bytes, or a (time.time() seconds, frame bytes) pair."""
    if isinstance(item, (bytes, bytearray)):
        return True
    return (isinstance(item, tuple) and len(item) == 2
            and isinstance(item[0], (int, float)) and not isinstance(item[0], bool)
            and math.isfinite(item[0]) and item[0] >= 0
            and isinstance(item[1], (bytes, bytearray)))


def _bind_option() -> int:
    """The socket option a listener sets before bind(): its port stays its own.

    On POSIX that is SO_REUSEADDR, which only lets a restarted bridge bind past connections still
    in TIME_WAIT; a second listener on the same port is refused either way. On Windows SO_REUSEADDR
    lets another socket bind the very port a listener holds and take its connections, so there the
    listener sets SO_EXCLUSIVEADDRUSE instead (and Windows needs nothing to rebind past TIME_WAIT)."""
    exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
    return socket.SO_REUSEADDR if exclusive is None else exclusive


# accept() errors that belong to the one connection, not to the listener: the peer reset it
# while it waited in the backlog (ECONNABORTED; ECONNRESET, Windows' WSAECONNRESET), or a network
# error already pending on it, which Linux passes on through accept() and says to retry on
# (accept(2): ENETDOWN, EPROTO, ENOPROTOOPT, EHOSTDOWN, ENONET, EHOSTUNREACH, EOPNOTSUPP,
# ENETUNREACH). A name the host's errno lacks is left out. Anything else (EMFILE, ENFILE,
# ENOBUFS, EBADF) is raised: a listener that cannot accept is not a stop.
_ACCEPT_TRANSIENT = frozenset(getattr(errno, n) for n in (
    "ECONNABORTED", "ECONNRESET", "EPROTO", "ENETDOWN", "ENOPROTOOPT", "EHOSTDOWN", "ENONET",
    "EHOSTUNREACH", "EOPNOTSUPP", "ENETUNREACH") if hasattr(errno, n))


def _drain(sock: socket.socket) -> bool:
    """Read what a non-blocking wake socket holds, so the wait does not find it ready again.
    False when its other end is closed: it would then read as ready for ever."""
    while True:
        try:
            if not sock.recv(4096):
                return False
        except BlockingIOError:
            return True                     # empty now
        except OSError:
            return False


def _send_at_once(conn: socket.socket) -> None:
    """Turn Nagle off on a connection that has become a raw stream (TCP_NODELAY): every send of
    the pump goes out when it is made.

    With Nagle, a small send waits while an earlier one is not acknowledged, and a client that
    only reads acknowledges late: about 40 ms on Linux loopback, 100 to 200 ms on macOS, up to
    200 ms across a network or from a Windows client. The device's bytes, pumped in small chunks
    as they come, then reach the client in bursts with pauses over UART_READ_IDLE_GAP between
    them, and `probe uart read` takes such a pause for the end of the output: it returned
    early, exit 0, the rest unread, and a bridge stopped during the read was not reported as a
    cut. A socket that refuses the option (already reset) is served as it is; its next send or
    recv fails on its own.

    Only the stream: the framed phase is request and reply, with no idle gap to misread, and it
    keeps Nagle. Set from HELLO on, it changed how a peer that floods requests and never reads is
    dropped: on Linux 6.8 (the ubuntu-24.04 runners) each small ERROR went out as its own segment,
    the peer's tiny receive buffer was full after about 400 of them, and the two ends stalled with
    the server waiting to READ, so the connection ended at the control-read deadline instead of
    the write timeout (tests/test_bridge_server_contract.py, CI run 51104929891). Coalesced by
    Nagle, the same replies fill the peer by bytes and the server's write gives up as it should."""
    try:
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        pass


def _peer_gone(conn) -> bool:
    """True when the client closed its end: the socket reads as end of file. Pending bytes (a
    client that sent something during the capture) are left where they are."""
    if conn is None:
        return False
    try:
        readable, _, _ = select.select([conn], [], [], 0)
        if not readable:
            return False
        return conn.recv(1, socket.MSG_PEEK) == b""
    except (OSError, ValueError):
        return True


class BridgeServer:
    """Serve one open medium on the probe wire, one connection at a time.

    `medium` is any object with the surface `espilon_probe.bridges.Medium` describes. The server
    does not open or close it: its owner does (`probe-bridge`, or `espilon_probe.bridges.serve`).
    `host` must be a loopback address unless `allow_remote` is True (see `bind`).

    `token`, when given, is a session token every HELLO must carry (`hello.token`): a connection
    without it, or with another one, gets one ERROR (wire.TOKEN_REFUSAL) and is closed before its
    version is read, its config applied or the medium asked anything. `probe-bridge --announce`
    sets it, so a daemon started for one user serves only the clients that could read its announce
    file. None (the default) requires nothing, and a stray `hello.token` is ignored."""

    def __init__(self, medium, host: str = "127.0.0.1", port: int = 0, *,
                 allow_remote: bool = False, token: str | None = None):
        if token is not None and not wire.token_ok(token):
            raise ValueError(f"a bridge token must be a non-empty ASCII string of at most "
                             f"{wire.TOKEN_MAX} characters")
        self.medium = medium
        self._token = token
        self.host = host
        self.port = port
        self.allow_remote = allow_remote
        self._srv: socket.socket | None = None
        # Per-connection framed-control read deadline (see _CONTROL_READ_TIMEOUT). serve_forever may
        # lower it toward a small idle_timeout; a test can also set it directly for a fast reap.
        self._control_timeout = _CONTROL_READ_TIMEOUT
        self._preauth_timeout = _PREAUTH_HELLO_TIMEOUT
        # Whether the connection being served got past the token check (always, without a token).
        self._authenticated = False
        self._write_timeout = _WRITE_TIMEOUT
        # The connection being served, and whether interrupt() was called. No lock: interrupt()
        # sets `_stopping` and then reads `_conn`; serve_forever sets `_conn` and then reads
        # `_stopping`. Each thread writes before it reads, so at least one of them sees the other's
        # write, and a connection accepted while another thread interrupts is either shut down by
        # interrupt() or never served. A lock here was one more lock a signal could catch held.
        self._conn: socket.socket | None = None
        self._stopping = False
        # The write end of the pair serve_forever's accept wait also watches: interrupt() sends a
        # byte on it. Set by serve_forever before it reads `_stopping`, read by interrupt() after
        # it sets it: the same order as `_conn`, so one of the two always sees the other.
        self._waker: socket.socket | None = None

    def bind(self) -> int:
        """Bind + listen; return the chosen port (so an auto-spawn launcher can read it back).

        Without `allow_remote`, the address the socket really holds after bind() must be loopback,
        or RemoteListenRefused is raised before listen(): a bound socket that does not listen
        accepts no connection, so a refused address is never reachable, not even for an instant.
        Checking the bound address rather than the host string is what makes the check hold for a
        name, a short form (`127.1`) or a wildcard alike. An IPv6 literal raises ValueError: the
        server listens on IPv4 only for now."""
        if _is_ipv6_literal(self.host):
            raise ValueError(IPV6_UNSUPPORTED)
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            srv.setsockopt(socket.SOL_SOCKET, _bind_option(), 1)
            srv.bind((self.host, self.port))
            addr = srv.getsockname()[0]
            if not self.allow_remote and not _is_loopback(addr):
                raise RemoteListenRefused(
                    f"refusing to listen on {addr} (from '{safe_text(self.host, limit=80)}'): "
                    "not a loopback address, and remote listening was not allowed")
            srv.listen(_LISTEN_BACKLOG)
        except BaseException:
            srv.close()
            raise
        self._srv = srv
        return srv.getsockname()[1]

    def serve_forever(self, idle_timeout: float | None = None, liveness=None) -> None:
        """Serve connections against the one open medium, one at a time, until asked to stop.

        This is the PERSISTENT-daemon loop (docs/design/00 decision 5, docs/design/02): the bridge holds the
        medium open and its RX FIFO across the discrete per-verb `probe` connections, which is what
        makes a `probe uart write` then a separate `probe uart read` preserve the device's async
        output. Lifetime is bounded so a daemon can never leak:
          - `idle_timeout`: exit after this many seconds with no client connection;
          - `liveness()`: exit when it returns False (the medium hit EOF / went away)."""
        srv = self._srv
        assert srv is not None, "call bind() first"
        # A short idle_timeout also caps the control-read reap, so a daemon that retires quickly
        # never waits the full default control budget on a dead peer first (never lengthen it).
        if idle_timeout is not None:
            self._control_timeout = min(self._control_timeout, idle_timeout)
        # A close() that came first (another thread, or before this call) leaves nothing to
        # serve: return as the loop would, not raise from the set-up below.
        if self._closed(srv):
            return
        # settimeout bounds an accept() that the wait below found ready but whose connection went
        # before it was taken: the loop comes back to its checks instead of blocking there.
        try:
            srv.settimeout(0.5)
        except OSError:
            if self._closed(srv):
                return
            raise
        # interrupt() and close() wake the wait through this pair. A shutdown() of the listening
        # socket wakes an accept on Linux; macOS refuses it (ENOTCONN: a listener is not
        # connected) and the wait slept on to its end, and no other host is relied on to do as
        # Linux does. The pair only shortens the wait: `_stopping` and the closed listener decide,
        # so a byte from anywhere else (Windows emulates the pair over loopback TCP) is drained
        # and changes nothing. A host that gives no pair waits on the timeout alone.
        wake = waker = None
        try:
            try:
                wake, waker = socket.socketpair()
                wake.setblocking(False)
                waker.setblocking(False)
            except OSError:
                for end in (wake, waker):
                    if end is not None:
                        end.close()
                wake = waker = None
            self._waker = waker
            self._accept_loop(srv, wake, idle_timeout, liveness)
        finally:
            self._waker = None
            for end in (wake, waker):
                if end is not None:
                    end.close()

    def _accept_loop(self, srv, wake, idle_timeout: float | None, liveness) -> None:
        """Wait for a connection and serve it, until interrupt(), close(), the medium's death or
        the idle timeout. The wait is a selector (epoll, kqueue or poll where the host has one),
        never select(): select() refuses a descriptor at or above FD_SETSIZE (1024), which a
        process that embeds the server can well hold, and the loop must not end on it. Only a
        listener that is closed or stopped ends the loop; any other error of the wait or of
        accept() is raised, never taken for a stop."""
        with selectors.DefaultSelector() as sel:
            try:
                sel.register(srv, selectors.EVENT_READ)
            except (OSError, ValueError):       # ValueError: the fd is -1, close() came first
                if self._closed(srv):
                    return
                raise
            if wake is not None:
                sel.register(wake, selectors.EVENT_READ)
            self._serve_until_stopped(srv, wake, sel, idle_timeout, liveness)

    def _closed(self, srv) -> bool:
        """Whether the loop was asked to end: interrupt(), or close() (the listener's fd is gone)."""
        return self._stopping or srv.fileno() == -1

    def _serve_until_stopped(self, srv, wake, sel, idle_timeout: float | None, liveness) -> None:
        last_active = time.monotonic()
        while True:
            if self._closed(srv):
                return                          # interrupt() or close(): stop now
            if liveness is not None and not _alive(liveness):
                return                          # the medium died: nothing left to serve
            if idle_timeout is not None and (time.monotonic() - last_active) > idle_timeout:
                return                          # idle long enough: retire the daemon
            try:
                ready = {key.fileobj for key, _ in sel.select(0.5)}
            except (OSError, ValueError):
                if self._closed(srv):
                    return
                raise
            if wake is not None and wake in ready and not _drain(wake):
                sel.unregister(wake)            # its other end is gone: the timeout alone, now
                wake = None
            if srv not in ready:
                continue
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue                        # the connection went before it was taken
            except OSError as e:
                if self._closed(srv):
                    return                      # Linux: the shut-down listener refuses accept()
                if e.errno in _ACCEPT_TRANSIENT:
                    continue                    # that one connection failed, not the listener
                raise
            self._conn = conn
            if self._stopping:                  # interrupt() came after the accept: never served
                self._conn = None
                conn.close()
                return
            self._authenticated = False
            try:
                self._handle(conn)
            except (OSError, wire.ProtocolError):
                pass
            finally:
                self._conn = None
                try:
                    conn.close()
                except OSError:
                    pass
            # Only a session counts as activity. On a token bridge a connection refused at the
            # token, or one that never said HELLO, does not extend the daemon's life: another user
            # must not keep it (and on Windows the COM port) held forever by poking the port.
            if self._token is None or self._authenticated:
                last_active = time.monotonic()

    def interrupt(self) -> None:
        """Stop serving, from another thread: the session in progress ends now (its connection is
        shut down, which also wakes a send blocked on a client that stopped reading, and its client
        sees an end of the stream it did not make: a cut, wire-protocol.md section 6.3), the medium
        is told to stop reading and to abandon a write that waits on the line (its optional
        `interrupt()`), and serve_forever returns instead of accepting another. How a bridge that
        lost its device lock leaves the line at once, even in the middle of a console session or of
        a write to a line that does not drain. Takes no lock."""
        self._stopping = True
        halt = getattr(self.medium, "interrupt", None)
        if halt is not None:
            try:
                halt()
            except Exception:
                pass
        for sock in (self._conn, self._srv):
            if sock is None:
                continue
            try:
                sock.shutdown(socket.SHUT_RDWR)     # wakes a select, a recv, a send; an accept
            except OSError:                         # on Linux only, hence the waker below
                pass
        waker = self._waker
        if waker is not None:
            try:
                waker.send(b"\0")                   # wakes the accept wait on every host
            except OSError:
                pass                                # closed (the loop returned) or already full

    def close(self) -> None:
        if self._srv is not None:
            try:
                self._srv.close()
            except OSError:
                pass
            self._srv = None
        waker = self._waker
        if waker is not None:
            try:
                waker.send(b"\0")                   # a loop still waiting sees the closed fd now
            except OSError:
                pass

    def _scan_args(self, msg: dict) -> dict:
        """Parse the OPTIONAL listen window / device-count early-stop off a SCAN message into the
        keyword args for `medium.scan(seconds=, count=)`.

        Both fields are attacker-influenced (they arrive off the wire), so each is coerced
        AUTHORITATIVELY and an uninterpretable value falls to None (the medium's own default), NEVER a
        guess. `seconds` and `count` are each clamped to a hard ceiling so a hostile value (e.g. 1e9)
        cannot pin the medium and wedge the single-serving daemon. A field that is absent, the wrong
        type, a bool, or non-positive is treated as "not requested". This is additive: a message with
        neither field is
        the historical bare SCAN and yields `{}` (the medium's default window)."""
        kwargs: dict = {}
        seconds = msg.get("seconds")
        if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and seconds > 0:
            kwargs["seconds"] = min(float(seconds), _SCAN_MAX)
        count = msg.get("count")
        if isinstance(count, int) and not isinstance(count, bool) and count > 0:
            kwargs["count"] = min(count, _SCAN_COUNT_MAX)
        return kwargs

    def _deadline_before_read(self, conn: socket.socket, deadline: float):
        """A `before_read` hook (see wire._read_exactly) that bounds a framed control read by an
        absolute monotonic deadline: it shrinks the socket timeout to the remaining budget before
        each underlying recv and raises `socket.timeout` once the deadline passes. Because the hook
        runs before EVERY recv (wire uses read1 on the bounded path), a peer that dribbles one byte
        at a time cannot hold the read past the deadline."""
        def before_read() -> None:
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                raise socket.timeout("control read deadline exceeded")
            conn.settimeout(remaining)
        return before_read

    def _read_control(self, conn: socket.socket, r, timeout: float | None = None) -> dict | None:
        """Read one framed control message under the per-connection deadline. Returns the message,
        or None on a clean client disconnect OR a blown deadline - both mean "stop serving this
        connection" (the caller returns and the accept loop frees up). The socket is reset to
        blocking on the way out so a following send/pump is not left with a stale timeout; on a
        deadline we abandon the connection anyway, so the buffered reader is never reused."""
        deadline = time.monotonic() + (self._control_timeout if timeout is None else timeout)
        try:
            return wire.decode(r, before_read=self._deadline_before_read(conn, deadline))
        except socket.timeout:
            return None
        finally:
            try:
                conn.settimeout(self._write_timeout)
            except OSError:
                pass

    def _send(self, w, msg: dict) -> bool:
        """Send one reply. A reply the codec cannot carry (a medium result holding bytes or a cycle,
        or over MAX_MSG once framed) is replaced by an ERROR that says so: author code must never
        end `serve_forever` with an exception, and the peer, who sent nothing wrong, must not read
        "bad frame". Returns True when `msg` itself went out. The write is bounded by the socket
        timeout set in `_handle` (`_write_timeout`)."""
        try:
            data = wire.encode(msg)
        except wire.ProtocolError:
            data = wire.encode(wire.error(
                f"{msg.get('t')} reply too large to send (over {wire.MAX_MSG} bytes)"))
            sent = False
        except (TypeError, ValueError, RecursionError) as e:
            data = wire.encode(wire.error(
                f"{msg.get('t')} reply cannot be sent: {_detail(e)}"))
            sent = False
        else:
            sent = True
        w.write(data)
        w.flush()
        return sent

    def _handle(self, conn: socket.socket) -> None:
        # Every write on this connection is bounded (a peer that never reads cannot hold the
        # daemon); every read sets its own deadline in `_read_control` and restores this one.
        conn.settimeout(self._write_timeout)
        r = conn.makefile("rb")
        w = conn.makefile("wb")
        try:
            self._serve_connection(conn, r, w)
        except wire.ProtocolError as e:
            # A frame the codec refused (declared length over MAX_MSG or zero, a body that is not
            # UTF-8 JSON, a non-object): say why in one ERROR, then drop the connection. The stream
            # cannot be trusted past it. The text is the codec's own, never the peer's bytes.
            try:
                self._send(w, wire.error(f"bad frame: {e}"))
            except OSError:
                pass
        finally:
            # Really end the connection here. The makefile objects hold the socket open, and a
            # writer left with unsent bytes (a write that timed out) would flush, and block, again
            # when collected: shut the socket down first so that flush fails at once.
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            for f in (w, r):
                try:
                    f.close()
                except (OSError, ValueError):
                    pass

    def _serve_connection(self, conn: socket.socket, r, w) -> None:
        # The HELLO handshake read is bounded: a connection that connects and never sends a valid
        # HELLO within the deadline is reaped here rather than wedging the single-serving daemon.
        hello = self._read_control(conn, r, timeout=(
            None if self._token is None else min(self._control_timeout, self._preauth_timeout)))
        if hello is None:
            return
        if hello.get("t") != wire.HELLO:
            self._send(w, wire.error("expected hello"))
            return
        if self._token is not None and not _token_ok(hello.get("token"), self._token):
            # A peer that could not read this bridge's announce file: one ERROR, the same for an
            # absent and a wrong token, never echoing either, then close. Nothing below has run:
            # no version answer, no apply_config, no medium call.
            self._send(w, wire.error(wire.TOKEN_REFUSAL))
            return
        self._authenticated = True
        refused = _version_refusal(hello)
        if refused:
            # A HELLO for a wire this server does not speak: one ERROR, then close (no WELCOME, so
            # the peer can never mistake a v1 answer for the protocol it asked for).
            self._send(w, wire.error(refused))
            return
        config = hello.get("config")
        try:
            # Medium code, fed peer values: a raise refuses this connection, never the daemon.
            self.medium.apply_config(config if isinstance(config, dict) else {})
            caps = self.medium.caps()
            if not isinstance(caps, dict):
                raise TypeError("the medium's capabilities are not an object")
        except Exception as e:
            self._send(w, wire.error(f"config or capabilities failed: {_detail(e)}"))
            return
        if not self._send(w, wire.welcome(caps, server=_SERVER_ID)):
            return                          # the capabilities could not be sent: nothing to serve
        # Dispatch on the medium's shape: a packet medium stays framed (self-contained relay verb
        # transactions), a transaction medium stays framed (semantic OPs the medium runs), an
        # op_console medium serves the same OPs plus a read-only console upgrade, a stream medium
        # can upgrade to a raw byte pipe.
        shape = getattr(self.medium, "shape", "stream")
        if shape == "packet":
            self._serve_packet(conn, r, w)
        elif shape == "transaction":
            self._serve_op(conn, r, w)
        elif shape == "op_console":
            self._serve_op(conn, r, w, console=True)
        else:
            self._serve_stream(conn, r, w)

    def _serve_stream(self, conn: socket.socket, r, w) -> None:
        # Framed control phase. `info` reads WELCOME and closes; `scan` sends SCAN; a stream data
        # verb sends STREAM_ATTACH, after which the socket is raw and we pump. The pre-attach
        # control reads are deadline-bounded (a client that HELLOs then goes silent WITHOUT
        # attaching is reaped); once attached, `_pump` is the exempt long-lived interactive path.
        while True:
            msg = self._read_control(conn, r)
            if msg is None:
                return
            t = msg.get("t")
            if t == wire.STREAM_ATTACH:
                mode = msg.get("mode", "duplex")
                self._send(w, wire.stream_ready())
                self._pump(conn, mode)
                return
            if t == wire.SCAN:
                self._scan_reply(w, msg)
            else:
                self._send(w, wire.error(
                    f"unsupported control message {_type_label(t)} on a stream bridge"))

    def _serve_packet(self, conn: socket.socket, r, w) -> None:
        """The generic FRAMED serve path for a shape=="packet" medium (docs/design/
        can-framed.md section 4). Every verb is a self-contained length-prefixed-JSON transaction
        on the ORIGINAL wire - the model-free relay a CAN bus (and every future capture/replay
        protocol) reuses. It parses NOTHING protocol-specific: it moves whole frames between the
        wire and the medium's inject()/take_frames() surface. Each verb read is deadline-bounded so
        a packet client that stalls mid-protocol is reaped instead of wedging the daemon."""
        while True:
            msg = self._read_control(conn, r)
            if msg is None:
                return
            t = msg.get("t")
            if t == wire.INJECT:
                self._packet_inject(w, msg)
            elif t == wire.SNIFF:
                self._packet_sniff(w, msg, conn)
            elif t == wire.REPLAY:
                self._packet_replay(w, msg)
            elif t == wire.SCAN:
                self._scan_reply(w, msg)
            elif t == wire.OP:
                # A packet bus has no connection-oriented op group; refuse clean (the client's
                # capability gate already refuses first, this is defence in depth).
                self._send(w, wire.error("op group is not supported on a packet bridge"))
            else:
                self._send(w, wire.error(
                    f"unsupported control message {_type_label(t)} on a packet bridge"))

    def _serve_op(self, conn: socket.socket, r, w, console: bool = False) -> None:
        """The generic FRAMED serve path for a shape=="transaction" medium (docs/design/
        ble-gatt.md section 1). Every verb is a self-contained OP{verb,args} the medium RUNS against
        its stateful peer (the virtual GattServer model, or the real OS stack), returning a result
        the server echoes as OP_RESULT. It parses NOTHING protocol-specific: the medium owns the
        semantics of `verb`/`args`. This is the transaction twin of `_serve_packet`, and the reusable
        serve path SPI and JTAG (also shape=="transaction") inherit later.

        Each OP read is deadline-bounded through the SAME `_read_control` the stream/packet paths use,
        so a transaction client that HELLOs then stalls mid-verb is reaped instead of wedging the
        single-serving daemon. The relay verbs (SNIFF/INJECT/REPLAY) are refused cleanly: a
        transaction peer has no capture/replay surface, and the client's capability gate already
        refuses them first - this is defence in depth (docs/design/ble-gatt.md section 6).

        `medium.op` owns its own authoritative coercion of the untrusted `args`; if it cannot
        interpret an argument it raises, and we surface that as a clean wire ERROR (a loud failure the
        client renders as a nonzero-exit error) rather than guessing a value or wedging the daemon.
        Normal protocol-level errors (e.g. an ATT permission error) are NOT exceptions: the medium
        returns them inside the result dict as `{error: <code>}`, which travels as an ordinary
        OP_RESULT and the client renders deterministically.

        `console=True` is the op_console shape (docs/reference/wire-protocol.md section 6.1): the same
        OP and SCAN surface, plus a STREAM_ATTACH that upgrades to a READ-ONLY console whatever the
        mode hint (the medium's output is fed, client bytes are dropped)."""
        bridge = "an op_console" if console else "a transaction"
        while True:
            msg = self._read_control(conn, r)
            if msg is None:
                return
            t = msg.get("t")
            if t == wire.OP:
                verb = msg.get("verb")
                args = msg.get("args")
                if not isinstance(args, dict):
                    args = {}
                try:
                    result = self.medium.op(verb, args)
                except Exception as e:
                    # Uninterpretable args / a medium fault: fail loud with a clean wire ERROR so the
                    # client exits nonzero, never a silent pass and never a wedged daemon.
                    self._send(w, wire.error(f"op {_type_label(verb)} failed: {_detail(e)}"))
                    continue
                if not isinstance(result, dict):
                    # OP_RESULT.result is an object (wire-protocol.md section 7): a medium that
                    # returns anything else is a medium fault, said as one.
                    self._send(w, wire.error(f"op {_type_label(verb)} failed: the medium "
                                             "returned no result object"))
                    continue
                self._send(w, {"t": wire.OP_RESULT, "result": result})
            elif t == wire.SCAN:
                self._scan_reply(w, msg)
            elif console and t == wire.STREAM_ATTACH:
                self._send(w, wire.stream_ready())
                self._pump(conn, "read")    # read-only: the mode hint cannot open a write path
                return
            elif t in (wire.SNIFF, wire.INJECT, wire.REPLAY):
                self._send(w, wire.error(
                    f"relay verb {_type_label(t)} is not supported on {bridge} bridge"))
            else:
                self._send(w, wire.error(
                    f"unsupported control message {_type_label(t)} on {bridge} bridge"))

    def _scan_reply(self, w, msg: dict) -> None:
        """Answer one SCAN, on every shape. A raising scan (a real medium's RDID over a bad clip
        contact, a CAN interface that went away) returns a clean wire ERROR; it must never escape to
        serve_forever and END the daemon thread (a wedge: socket bound, nothing accepts)."""
        try:
            items = self.medium.scan(**self._scan_args(msg))
            if not isinstance(items, (list, tuple)):
                raise TypeError("the medium returned no item list")
        except Exception as e:
            self._send(w, wire.error(f"scan failed: {_detail(e)}"))
            return
        self._send(w, {"t": wire.SCAN_RESULT, "items": items})

    def _packet_inject(self, w, msg: dict) -> None:
        # `frame` is attacker-influenced (it arrives off the wire): coerce it authoritatively and
        # refuse a malformed hex payload instead of leaking a bare fromhex error or transmitting
        # guessed bytes onto the bus.
        try:
            frame = hex_bytes(msg.get("frame", ""), "inject frame")
        except Exception:
            self._send(w, wire.error("malformed inject frame"))
            return
        try:
            self.medium.inject(frame)
        except Exception as e:
            # A medium fault is a refusal the client must see (never an ACK for a frame that did not
            # go out) and must not end the daemon thread.
            self._send(w, wire.error(f"inject failed: {_detail(e)}"))
            return
        self._send(w, {"t": wire.ACK})

    def _packet_sniff(self, w, msg: dict, conn=None) -> None:
        """Serve one capture: FRAMEs as the medium hands them over, then one SNIFF_END; a medium
        failure ends it with one ERROR instead (the frames sent before it stand). The window is
        taken in `_PACKET_SNIFF_SLICE` slices, each slice's frames sent at once, so a client bounded
        by the same `seconds` receives them while it reads. Between slices a client that closed the
        connection ends the capture; past the window, a client too slow to take what was captured
        ends it after `_PACKET_SNIFF_SEND_GRACE`."""
        count = _sniff_count(msg)
        channel = msg.get("channel")
        if not isinstance(channel, int) or isinstance(channel, bool):
            channel = 0                     # FRAME.channel is an integer (docs/reference section 5)
        deadline = time.monotonic() + _sniff_window(msg)
        n = 0
        while True:
            now = time.monotonic()
            if now >= deadline or (count is not None and n >= count) or _peer_gone(conn):
                break
            slice_end = min(deadline, now + _PACKET_SNIFF_SLICE)
            try:
                frames = self.medium.take_frames(None if count is None else count - n, slice_end)
                # Checked whole before anything is sent: a frame is bytes or bytearray, nothing
                # else (bytes(5) would silently send five zero bytes; a str or None is a medium
                # bug).
                if not isinstance(frames, (list, tuple)):
                    raise TypeError("the medium returned no frame list")
                if not all(_frame_item_ok(item) for item in frames):
                    raise TypeError("the medium returned a frame that is not bytes nor a "
                                    "(time, bytes) pair")
            except Exception as e:
                where = f" after {n} frame(s)" if n else ""
                self._send(w, wire.error(f"sniff failed{where}: {_detail(e)}"))
                return
            if count is not None:
                frames = frames[:count - n]  # a medium that returns more than asked is cut
            stamp = time.time()             # capture time of this slice, for bare frames
            for item in frames:
                # A (time, bytes) pair carries the time the medium received the frame; a bare frame
                # gets the time its slice ended.
                ts, raw = (item[0], item[1]) if isinstance(item, tuple) else (stamp, item)
                if time.monotonic() > deadline + _PACKET_SNIFF_SEND_GRACE:
                    break                   # the peer cannot keep up: end the capture
                try:
                    frame = wire.Frame(ts=float(ts), channel=channel, raw=bytes(raw),
                                       direction="rx",
                                       protocol="").to_msg()
                except (TypeError, ValueError):
                    continue                # not representable on the wire: not sent
                if self._send(w, frame):    # a client that left raises here, ending the sniff
                    n += 1
            else:
                if count is None or n < count:
                    # Wait out the slice before the next call, whatever the medium returned: a
                    # medium that answers at once (nothing yet, or a recording handed over whole on
                    # every call) is asked once per slice, never in a tight loop.
                    time.sleep(max(0.0, slice_end - time.monotonic()))
                continue
            break
        self._send(w, {"t": wire.SNIFF_END, "count": n})

    def _packet_replay(self, w, msg: dict) -> None:
        frames = msg.get("frames")
        if not isinstance(frames, list):
            # `frames` is required; an object, a string, null or nothing is refused, never read
            # as "no frame" and answered with a successful empty replay.
            self._send(w, wire.error("replay frames is not a list"))
            return
        # Decode every frame BEFORE transmitting any: a malformed frame refuses the whole replay
        # with nothing half-sent (the client applies the same rule to its header rewrites).
        decoded = []
        for hexed in frames:
            try:
                decoded.append(hex_bytes(hexed, "replay frame"))
            except Exception:
                self._send(w, wire.error("malformed replay frame"))
                return
        n = 0
        for raw in decoded:
            try:
                self.medium.inject(raw)
            except Exception as e:
                self._send(w, wire.error(f"replay failed after {n} frame(s): {_detail(e)}"))
                return
            n += 1
        self._send(w, {"t": wire.REPLAYED, "count": n})

    def _pump(self, conn: socket.socket, mode: str) -> None:
        """Raw byte pump after STREAM_READY. The mode hint (docs/design/01 section 3) makes it half-duplex
        and race-free: a read connection is only fed device RX (the client sends nothing), a write
        connection only forwards client bytes to the medium (its device RX is captured by the
        medium's background reader for the NEXT read, never pushed at a non-reading client). Duplex
        forwards both ways for a future full-duplex console session.

        Non-destructive feed (docs/design/02, and the -t0/short-read fix): the RX FIFO is PEEKed and only
        the bytes `send()` actually accepts are `consume`d. So device output the client did not
        receive stays buffered for the next read rather than being cleared into a socket the client
        may close before draining.

        A send that makes no progress within `_write_timeout` (a read-mode client that stopped
        reading) ends the pump, and so does a medium that raises: the connection is raw by now, so
        there is no ERROR to send, only the close.

        A medium whose `alive()` turns False (an adapter unplugged, a pty hung up) ends the pump
        too, once what its reader had already taken from the line is sent: nothing more will come,
        and the client must hear that now rather than wait out its read for a silence.

        Only the client ends a stream normally (wire-protocol.md section 6.3). Every other end
        above (interrupt(), a medium gone or failing, a client that stopped reading, a SIGTERM
        raised in it) is the same orderly close, and the client, which did not make it, reports
        its read as cut. probe-bridge never announces `stream_end`, so no client may read one of
        its closes as the end of a stream; an orderly close, unlike a reset, also delivers every
        byte already sent and survives a relay (ssh -L) as what it is."""
        _send_at_once(conn)
        conn.settimeout(self._write_timeout)
        try:
            self._pump_loop(conn, mode)
        except Exception:
            return                          # a medium fault ends this connection, not the daemon

    def _pump_loop(self, conn: socket.socket, mode: str) -> None:
        feed = mode in ("read", "duplex")
        sink = mode in ("write", "duplex")
        alive = getattr(self.medium, "alive", None)
        # `_stopping` is read on every pass and again right before each write to the medium: the
        # socket keeps delivering what the client had already sent after interrupt() shut it down
        # (tens of KiB), and none of it may reach a line this bridge no longer holds. Without a
        # lock one write can still slip through: an interrupt() that lands between this check and
        # the medium's own lets the write in progress (at most what the tty takes at once) go out.
        while not self._stopping:
            # Read before the peek: a reader appends its last bytes, then stops, so a medium seen
            # dead here has nothing left to add after the peek that follows.
            gone = alive is not None and not _alive(alive)
            if feed:
                data = self.medium.peek()
                if data:
                    try:
                        sent = conn.send(data)
                    except OSError:
                        return
                    if sent > 0:
                        self.medium.consume(sent)
                    if sent < len(data):
                        continue            # socket buffer full: retry the rest before polling
            if gone:
                return                      # the medium died: its last bytes are sent
            try:
                ready, _, _ = select.select([conn], [], [], _PUMP_POLL)
            except (OSError, ValueError):
                return
            if not ready:
                continue
            try:
                chunk = conn.recv(4096)
            except OSError:
                return
            if not chunk:
                return                      # client closed the connection: done
            if sink:
                if self._stopping:
                    return
                self.medium.write(chunk)
            # read-mode stray client bytes are ignored: a read verb sends nothing.
