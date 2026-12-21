"""wirecheck - does a server speak probe wire protocol v1? (docs/reference/wire-protocol.md)

    python -m espilon_probe.bridges.wirecheck tcp://host:port [--strict] [--inject-hex HEX]
        [--announce PATH]

Connects to a running server (probe-bridge, a `serve()`d Medium, a lab kit, anything that claims
v1) and checks, one fresh connection per probe, what the reference makes normative:

  handshake        HELLO v1 is answered by a WELCOME v1 whose capabilities are well formed;
  server-field     WELCOME.server, when present, has the `<name>/<version>` form;
  version-refusal  a HELLO above v1, or with a version that is not an integer, gets ERROR, then close;
  unknown-type     a message type the server does not know gets ERROR, and the connection still serves;
  oversize         a length prefix above MAX_MSG closes the connection without the body being awaited;
  malformed        a body that is not a JSON object with a type gets ERROR or a close, never silence;
  unknown-field    fields and config keys the server does not know are ignored;
  sniff-bound      a capture stops on `count` and on `seconds` by the server's own doing;
  verb <name>      every verb the server announces is served on the wire (honesty of the gate);
  token            with --announce: a HELLO without the session token, or with another one, is
                   refused with the token refusal, then closed (the guard of a probe-bridge started
                   with --announce).

A probe-bridge started with --announce serves only HELLOs that carry the token of its announce file.
--announce PATH reads that token and puts it in every HELLO this tool sends, the hostile ones too,
so each probe still tests what it names. Without --announce, such a server refuses the baseline
handshake with the token refusal, and that is no verdict (exit 2): every hostile probe would then
read as an "ERROR then close" PASS that proves nothing.

Each probe that sends something hostile is followed by a fresh handshake, so a server that died on
it fails there and then rather than taking every later check down with it.

What a PASS proves is printed next to it, and no more. Two limits are stated in the output rather
than hidden: `inject` transmits a frame on the medium, so it is only exercised when the operator
names a frame with --inject-hex (otherwise SKIP); and `replay` is exercised with an empty list, which
proves the message is served, not that frames reach the medium.

Everything the server sends is untrusted text: it is rendered through core.render.safe_text before
it reaches the terminal. Stdlib only.

The verdict names every announced verb left unexercised. --strict counts those, and the warnings,
as failures: a CI that runs --strict cannot go green on a server announcing inject unless it also
names a frame that server accepts.

Exit status: 0 conformant (warnings and unexercised verbs allowed unless --strict), 1 not
conformant, 2 usage error or no verdict (endpoint unreadable, nothing listening, a server that
requires a session token and no --announce, or an internal fault of this tool).
"""

from __future__ import annotations

import argparse
import json
import re
import socket
import struct
import sys
import time
from dataclasses import dataclass

from .. import __version__
from ..core import wire
from ..core.errors import ProbeError
from ..core.render import escape_unencodable_output, safe_text
from ..protocols import ble, esp, i2c, jtag, spi, subghz

PASS, FAIL, WARN, SKIP = "PASS", "FAIL", "WARN", "SKIP"

# The identity this tool sends in HELLO.client: the real client's, so a server cannot tell this
# check from `probe` and announce one thing to it and another to players. HELLO.config carries a
# line rate only when --baud gives one, as the client does: a serial relay applies `baud`, and a
# check must never change the rate of a live link. Every ordinary HELLO here is byte for byte the
# one `probe info` sends with the same --baud (or without one).
CLIENT_ID = f"espilon-probe/{__version__}"

# Default budget for one reply, in seconds. A conformant server answers a control message at once;
# this only bounds how long a silent one is waited for.
DEFAULT_TIMEOUT = 5.0

# The capture window of the sniff probes. Short, so the check is quick against a live medium.
SNIFF_WINDOW = 1.0
# How much later than `seconds` a capture may end: the server's own latency, not a second window.
# A capture still open past SNIFF_WINDOW + the slack fails, whatever --timeout says. The default
# fits a local or LAN server; --sniff-slack widens it for a slow link (a relay over a tunnel), and
# the report prints the slack it used, so a widened bound is never a hidden one.
SNIFF_SLACK = 1.0
# Upper limit of --sniff-slack: past it, the check would no longer tell a server that ends the
# capture on `seconds` from one that ends it on its own window.
SNIFF_SLACK_MAX = 30.0

# The HELLO versions a v1 server does not serve, each labelled for the report (wire-protocol.md
# section 4): above v1, and values that are not an integer of at least 1.
VERSION_PROBES = (("2", wire.PROTO_VERSION + 1), ('"1" (a string)', str(wire.PROTO_VERSION)),
                  ("true", True), ("1.0", 1.0), ("0", 0), ("null", None))

# The verbs the relay messages serve. In v1 they belong to the packet shape (wire-protocol.md
# section 6): a server of another shape that announces one of them makes the client gate pass for a
# verb that will be refused.
RELAY_VERBS = ("sniff", "inject", "replay")
# The verb served by a raw-stream upgrade, and the shapes that upgrade.
STREAM_VERB = "uart"
STREAM_SHAPES = ("stream", "op_console")

# Each OP group verb and the read-only discovery sub-verb its announcement promises
# (wire-protocol.md section 7). The message is built by the client's own protocol function, so it
# is byte for byte what `probe <group> <discovery>` sends.
DISCOVERY = {
    "gatt": ble.gatt_enum,
    "spi": spi.device_id,
    "jtag": jtag.scan_chain,
    "i2c": i2c.bus_scan,
    "esp": esp.summary,
    "subghz": subghz.bands,
}

# Every verb a v1 capabilities list may carry: the four core verbs, the stream verb, the groups.
VERBS = ("scan",) + RELAY_VERBS + (STREAM_VERB,) + tuple(DISCOVERY)

# Field and config key this tool invents to prove the unknown-field rule. Never a real field.
UNKNOWN_FIELD = "x_wirecheck_unknown"


@dataclass
class Result:
    name: str
    status: str
    detail: str
    unproven: bool = False      # an announced verb this run could not exercise (a SKIP)


class _Timeout(Exception):
    """The server did not send a whole message within the budget."""


class Unreachable(Exception):
    """Nothing to check: the endpoint does not accept a TCP connection."""


class _Fault(Exception):
    """A server behaviour that fails the current check (the message says how)."""


class TokenRequired(Exception):
    """No verdict: the server refused the baseline handshake for want of a session token."""


TOKEN_NO_VERDICT = ("the server requires a session token (a probe-bridge started with --announce): "
                    "pass --announce PATH")


def read_announce_token(path: str) -> str:
    """The session token of a probe-bridge announce file. Raises ValueError with the reason when
    the file cannot be read or holds no well-formed token: a check run with a token it guessed
    would prove nothing about the guard."""
    try:
        with open(path, encoding="utf-8") as fh:
            info = json.load(fh)
    except OSError as e:
        raise ValueError(f"cannot read --announce {_text(path, 80)}: {_text(e.strerror or e)}") \
            from None
    except ValueError:
        raise ValueError(f"--announce {_text(path, 80)} is not JSON") from None
    if not isinstance(info, dict) or "token" not in info:
        raise ValueError(f"--announce {_text(path, 80)} holds no token (a probe-bridge older "
                         "than 1.0.0 requires none: run without --announce)")
    token = info["token"]
    if not wire.token_ok(token):
        raise ValueError(f"--announce {_text(path, 80)}: the token is not an ASCII string of 1 "
                         f"to {wire.TOKEN_MAX} characters")
    return token


def _other_token(token: str) -> str:
    """`token` with its last character changed: the same length, one digit off."""
    return token[:-1] + ("1" if token[-1] == "0" else "0")


def parse_endpoint(text: str) -> tuple[str, int]:
    """`tcp://host:port`, `host:port`, or `[v6]:port`. Raises ValueError with the reason."""
    rest = text[len("tcp://"):] if text.startswith("tcp://") else text
    if "://" in rest:
        raise ValueError(f"unsupported scheme in '{safe_text(text, limit=80)}' (expected tcp://)")
    if rest.startswith("["):
        host, sep, port = rest[1:].partition("]:")
    else:
        host, sep, port = rest.rpartition(":")
    if not sep or not host or not re.fullmatch(r"[0-9]{1,5}", port):
        raise ValueError(f"bad endpoint '{safe_text(text, limit=80)}', expected tcp://host:port")
    num = int(port)
    if not 0 < num < 65536:
        raise ValueError(f"port {num} out of range (1..65535)")
    return host, num


def _text(value, limit: int = 120) -> str:
    return safe_text(value, limit=limit)


class _Conn:
    """One TCP connection speaking the framed codec, every read bounded by a TOTAL deadline."""

    def __init__(self, host: str, port: int, timeout: float, errors: list | None = None):
        self.timeout = timeout
        self.welcome: dict = {}
        # every ERROR this connection receives, as (msg ok, its msg): the error-form check reads it
        self.errors = errors if errors is not None else []
        try:
            self.sock = socket.create_connection((host, port), timeout=timeout)
        except OSError as e:
            raise Unreachable(f"cannot connect to {host}:{port}: {e.strerror or e}") from None
        self.r = self.sock.makefile("rb")

    def send(self, msg: dict) -> None:
        self.send_raw(wire.encode(msg))

    def send_raw(self, data: bytes) -> None:
        self.sock.settimeout(self.timeout)
        self.sock.sendall(data)

    def recv(self, timeout: float | None = None) -> dict | None:
        """One message, None on a clean close. Raises _Timeout, wire.ProtocolError, OSError."""
        deadline = time.monotonic() + (self.timeout if timeout is None else timeout)

        def before_read() -> None:
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                raise socket.timeout("deadline")
            self.sock.settimeout(remaining)

        try:
            return wire.decode(self.r, before_read=before_read)
        except socket.timeout:
            raise _Timeout() from None

    def outcome(self, timeout: float | None = None):
        """What the server does next: ("msg", m), ("closed", None) or ("silent", None).

        A reset counts as a close: either way the server dropped the connection."""
        try:
            m = self.recv(timeout)
        except _Timeout:
            return "silent", None
        except (ConnectionResetError, BrokenPipeError):
            return "closed", None
        if m is not None and m.get("t") == wire.ERROR:
            self.errors.append((isinstance(m.get("msg"), str), m.get("msg")))
        return ("closed", None) if m is None else ("msg", m)

    def close(self) -> None:
        for close in (self.r.close, lambda: self.sock.shutdown(socket.SHUT_RDWR), self.sock.close):
            try:
                close()
            except OSError:
                pass


class _Recorder:
    """A backend stand-in that records the OP a protocol function would send, and answers {}."""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []

    def op(self, verb: str, **kwargs) -> dict:
        self.calls.append((verb, kwargs))
        return {}


def discovery_op(group: str) -> dict:
    """The OP message `probe <group> <discovery>` sends, built by the client's own function."""
    rec = _Recorder()
    DISCOVERY[group](rec)
    verb, args = rec.calls[0]
    return {"t": wire.OP, "verb": verb, "args": args}


def _welcome_problems(m: dict) -> list[str]:
    """Every way a WELCOME breaks the v1 reference (sections 5 and 6), as readable reasons."""
    problems = []
    if "version" not in m:
        problems.append("WELCOME has no version")
    else:
        v = m["version"]
        if isinstance(v, bool) or not isinstance(v, int) or v != wire.PROTO_VERSION:
            problems.append(f"WELCOME version is '{_text(v, 20)}', expected {wire.PROTO_VERSION}")
    caps = m.get("capabilities")
    if not isinstance(caps, dict):
        return problems + ["capabilities is not an object"]
    required, _ = wire.OBJECTS["capabilities"]
    missing = [k for k in required if k not in caps]
    if missing:
        problems.append(f"capabilities lacks {', '.join(missing)}")
    if "protocol" in caps and not (isinstance(caps["protocol"], str) and caps["protocol"]):
        problems.append("capabilities.protocol is not a non-empty string")
    if "channels" in caps and not (isinstance(caps["channels"], list) and all(
            isinstance(c, int) and not isinstance(c, bool) for c in caps["channels"])):
        problems.append("capabilities.channels is not a list of integers")
    if "verbs" in caps and not (isinstance(caps["verbs"], list)
                                and all(isinstance(v, str) for v in caps["verbs"])):
        problems.append("capabilities.verbs is not a list of strings")
    if "shape" in caps and caps["shape"] not in wire.SHAPES:
        problems.append(f"capabilities.shape '{_text(caps['shape'], 40)}' is not one of "
                        f"{', '.join(wire.SHAPES)}")
    if "meta" in caps and not isinstance(caps["meta"], dict):
        problems.append("capabilities.meta is not an object")
    dlt = caps.get("pcap_dlt")
    if "pcap_dlt" in caps and (isinstance(dlt, bool) or not isinstance(dlt, int) or dlt < 0):
        problems.append("capabilities.pcap_dlt is not a non-negative integer")
    if "stream_end" in caps and not (isinstance(caps["stream_end"], str)
                                     and caps["stream_end"] == wire.STREAM_END_CLOSE):
        problems.append(f"capabilities.stream_end '{_text(caps['stream_end'], 40)}' is not "
                        f"'{wire.STREAM_END_CLOSE}', the only value (the client holds this server "
                        "to the strict end-of-stream rule)")
    verbs = caps.get("verbs") if isinstance(caps.get("verbs"), list) else []
    if any(v in verbs for v in ("sniff", "replay")) and "pcap_dlt" not in caps:
        problems.append("sniff/replay announced without capabilities.pcap_dlt (the client refuses "
                        "to write or replay a capture without it)")
    return problems


class Checker:
    def __init__(self, host: str, port: int, timeout: float = DEFAULT_TIMEOUT,
                 inject_hex: str | None = None, baud: int | None = None,
                 sniff_slack: float = SNIFF_SLACK, token: str | None = None):
        self.host, self.port, self.timeout = host, port, timeout
        self.token = token          # from --announce: sent in every HELLO, the hostile ones too
        self.sniff_slack = sniff_slack
        self.inject_hex = inject_hex
        self.baud = baud
        self.welcome: dict = {}
        self.caps: dict = {}
        self.errors: list = []      # every ERROR received on every connection (error-form check)

    # --- connection helpers ---------------------------------------------------------------------

    def _connect(self) -> _Conn:
        return _Conn(self.host, self.port, self.timeout, self.errors)

    def _hello(self, version=wire.PROTO_VERSION, config=None, extra=None) -> dict:
        """The client's own HELLO (`wire.hello`, the client identity, the line rate of --baud), so
        an ordinary handshake here is `probe --baud N`'s; a probe changes only what it tests."""
        config = self._link_config() if config is None else config
        msg = wire.hello(config=config, client=CLIENT_ID, token=self.token)
        msg["version"] = version
        msg.update(extra or {})
        return msg

    def _link_config(self) -> dict:
        """HELLO.config for an ordinary handshake: the line rate when --baud named one, else
        nothing, so the server keeps the rate it runs at."""
        return {} if self.baud is None else {"baud": self.baud}

    def _open(self, **hello) -> _Conn:
        """A connection past a successful handshake, or a raised _Fault with the reason."""
        conn = self._connect()
        try:
            conn.send(self._hello(**hello))
            kind, m = conn.outcome()
            if kind != "msg":
                raise _Fault(f"no WELCOME to HELLO v1 (connection {kind})")
            if m.get("t") != wire.WELCOME:
                # Only the baseline handshake turns the token refusal into "no verdict": a server
                # that welcomed it and refuses a later HELLO this way fails that check instead.
                if (self.token is None and not self.welcome
                        and wire.error_text(m) == wire.TOKEN_REFUSAL):
                    raise TokenRequired(TOKEN_NO_VERDICT)
                raise _Fault(f"HELLO v1 answered by '{_text(m.get('t'), 40)}' "
                             f"{_text(m.get('msg', ''))}".rstrip())
            conn.welcome = m
            return conn
        except BaseException:
            conn.close()
            raise

    def _alive(self, after: str) -> str | None:
        """None when a fresh handshake still succeeds, else why not."""
        try:
            self._open().close()
        except (Unreachable, _Fault, OSError, wire.ProtocolError) as e:
            return f"server stopped serving after {after}: {_text(e)}"
        return None

    def _reply(self, conn: _Conn, msg: dict, timeout: float | None = None):
        conn.send(msg)
        return conn.outcome(timeout)

    # --- checks ---------------------------------------------------------------------------------

    def check_handshake(self) -> Result:
        try:
            conn = self._open()
        except (_Fault, Unreachable, OSError, wire.ProtocolError) as e:
            return Result("handshake", FAIL, _text(e))
        conn.close()
        self.welcome = conn.welcome
        problems = _welcome_problems(self.welcome)
        caps = self.welcome.get("capabilities")
        self.caps = caps if isinstance(caps, dict) else {}
        if problems:
            return Result("handshake", FAIL, "; ".join(problems))
        return Result("handshake", PASS, f"WELCOME v{wire.PROTO_VERSION}, capabilities well formed")

    def check_server_field(self) -> Result:
        if "server" not in self.welcome:
            return Result("server-field", WARN, "WELCOME.server absent (optional in v1; a 1.0 "
                                                "server names itself, e.g. probe-bridge/1.0.0)")
        value = self.welcome["server"]
        if wire.server_id_ok(value):
            return Result("server-field", PASS, value)
        return Result("server-field", FAIL, f"WELCOME.server '{_text(value, 80)}' is not "
                                            f"NAME/VERSION (at most {wire.SERVER_ID_MAX} "
                                            "chars)")

    def check_version_refusal(self) -> Result:
        """Each HELLO version a v1 server does not serve (VERSION_PROBES), on its own connection.

        Per probe (wire-protocol.md section 4): ERROR then close is the SHOULD, a PASS; a WELCOME
        that says v1 is the allowed downgrade, a WARN; a close without ERROR is a refusal that does
        not say why, a WARN; a WELCOME with any other version, another reply, an ERROR that keeps
        the connection open, or silence, is a FAIL."""
        warned = []
        for label, version in VERSION_PROBES:
            conn = self._connect()
            try:
                kind, m = self._reply(conn, self._hello(version=version))
                if kind == "silent":
                    return Result("version-refusal", FAIL, f"HELLO version {label}: no answer")
                if kind == "closed":
                    warned.append(f"{label}: closed without ERROR")
                    continue
                t = m.get("t")
                if t == wire.WELCOME:
                    v = m.get("version", wire.PROTO_VERSION)
                    if isinstance(v, bool) or v != wire.PROTO_VERSION:
                        return Result("version-refusal", FAIL,
                                      f"HELLO version {label} answered by a WELCOME with version "
                                      f"'{_text(v, 20)}' (only v1 may answer)")
                    warned.append(f"{label}: accepted and answered as v1 (SHOULD refuse)")
                    continue
                if t != wire.ERROR:
                    return Result("version-refusal", FAIL, f"HELLO version {label} answered by "
                                                           f"'{_text(t, 40)}', not ERROR")
                kind, _ = conn.outcome()
                if kind != "closed":
                    return Result("version-refusal", FAIL,
                                  f"HELLO version {label}: ERROR, but the connection stayed open")
            finally:
                conn.close()
        dead = self._alive("a HELLO with a version it does not serve")
        if dead:
            return Result("version-refusal", FAIL, dead)
        if warned:
            return Result("version-refusal", WARN, "; ".join(warned))
        return Result("version-refusal", PASS, f"{len(VERSION_PROBES)} versions it does not serve "
                                               "(2, a string, true, 1.0, 0, null): ERROR, then "
                                               "close")

    def check_token(self) -> Result:
        """With --announce only: a HELLO without `token`, then one with another token of the same
        length, must each get ERROR with the token refusal and then a close, no WELCOME."""
        tampered = dict(self._hello())
        tampered["token"] = _other_token(self.token)
        absent = dict(self._hello())
        absent.pop("token", None)
        for label, hello in (("without a token", absent), ("with another token", tampered)):
            conn = self._connect()
            try:
                kind, m = self._reply(conn, hello)
                if kind == "msg" and m.get("t") == wire.WELCOME:
                    return Result("token", FAIL, f"HELLO {label} answered WELCOME: the server "
                                                 "ignores its token")
                if kind != "msg" or wire.error_text(m) != wire.TOKEN_REFUSAL:
                    return Result("token", FAIL, f"HELLO {label} answered by "
                                                 f"{_describe(kind, m)}, not the token refusal")
                kind, _ = conn.outcome()
                if kind != "closed":
                    return Result("token", FAIL, f"HELLO {label}: the token refusal, but the "
                                                 "connection stayed open")
            finally:
                conn.close()
        dead = self._alive("a HELLO without its token")
        if dead:
            return Result("token", FAIL, dead)
        return Result("token", PASS, "a HELLO without the token, and one with another token, "
                                     "refused, then closed; server still serving")

    def check_hello_first(self) -> Result:
        """A request before HELLO is refused (ERROR or close), never served."""
        conn = self._connect()
        try:
            kind, m = self._reply(conn, {"t": wire.SCAN})
        finally:
            conn.close()
        if kind == "silent":
            return Result("hello-first", FAIL, "SCAN before HELLO: no ERROR and no close")
        if kind == "msg" and m.get("t") != wire.ERROR:
            return Result("hello-first", FAIL, "SCAN before HELLO served: answered by "
                                               + _describe(kind, m))
        dead = self._alive("a request before HELLO")
        if dead:
            return Result("hello-first", FAIL, dead)
        return Result("hello-first", PASS, "a request before HELLO refused, server still serving")

    def check_error_form(self) -> Result:
        """Every ERROR received during the run carries a string `msg` (section 5)."""
        bad = [m for ok, m in self.errors if not ok]
        if bad:
            return Result("error-form", FAIL, f"{len(bad)} of {len(self.errors)} ERROR(s) without "
                                              f"a string msg (e.g. '{_text(bad[0], 40)}')")
        if not self.errors:
            return Result("error-form", SKIP, "no ERROR received during the run")
        return Result("error-form", PASS, f"{len(self.errors)} ERROR(s) received, each with a "
                                          "string msg")

    def check_unknown_type(self) -> Result:
        conn = self._open()
        try:
            for msg in ({"t": "x_wirecheck_unknown_type"}, {"t": "x_wirecheck_unknown_type_2"}):
                kind, m = self._reply(conn, msg)
                if kind != "msg":
                    return Result("unknown-type", FAIL,
                                  f"unknown type '{msg['t']}': connection {kind}, no ERROR")
                if m.get("t") != wire.ERROR:
                    return Result("unknown-type", FAIL, f"unknown type answered by "
                                                        f"'{_text(m.get('t'), 40)}', not ERROR")
        finally:
            conn.close()
        dead = self._alive("an unknown message type")
        if dead:
            return Result("unknown-type", FAIL, dead)
        return Result("unknown-type", PASS, "ERROR twice on one connection, server still serving")

    def check_oversize(self) -> Result:
        conn = self._open()
        try:
            conn.send_raw(struct.pack(">I", wire.MAX_MSG + 1))
            kind, m = conn.outcome()
            if kind == "msg":
                if m.get("t") != wire.ERROR:
                    return Result("oversize", FAIL, f"length {wire.MAX_MSG + 1} answered by "
                                                    f"'{_text(m.get('t'), 40)}'")
                kind, _ = conn.outcome()
            if kind != "closed":
                return Result("oversize", FAIL, f"length {wire.MAX_MSG + 1} (over MAX_MSG): the "
                                                "connection stayed open, the body is being awaited")
        finally:
            conn.close()
        dead = self._alive("an oversize length prefix")
        if dead:
            return Result("oversize", FAIL, dead)
        return Result("oversize", PASS, f"length prefix {wire.MAX_MSG + 1} refused, connection "
                                        "closed, server still serving")

    def check_malformed(self) -> Result:
        bodies = (("invalid JSON", b'{"t":'), ("non-UTF-8", b"\xff\xfe\xfd"),
                  ("a JSON array", b'[1,2]'), ("JSON null", b"null"),
                  ("an object without t", b'{"x":1}'), ("an empty body", b""))
        for label, body in bodies:
            conn = self._open()
            try:
                conn.send_raw(struct.pack(">I", len(body)) + body)
                kind, m = conn.outcome()
                if kind == "silent":
                    return Result("malformed", FAIL, f"{label}: no ERROR and no close")
                if kind == "msg" and m.get("t") != wire.ERROR:
                    return Result("malformed", FAIL, f"{label}: answered by "
                                                     f"'{_text(m.get('t'), 40)}', not ERROR")
            finally:
                conn.close()
            dead = self._alive(label)
            if dead:
                return Result("malformed", FAIL, dead)
        return Result("malformed", PASS, f"{len(bodies)} malformed bodies refused (ERROR or "
                                         "close), server still serving")

    def check_unknown_field(self) -> Result:
        try:
            conn = self._open(config={**self._link_config(), UNKNOWN_FIELD: True},
                              extra={UNKNOWN_FIELD: {"nested": [1, "a"]}})
        except _Fault as e:
            return Result("unknown-field", FAIL, f"HELLO with an unknown field and config key: {e}")
        covered = "HELLO field and config key"
        try:
            verbs = self._verbs()
            if "scan" in verbs:
                kind, m = self._reply(conn, {"t": wire.SCAN, "seconds": SNIFF_WINDOW,
                                             UNKNOWN_FIELD: 1}, self.timeout + SNIFF_WINDOW)
                if kind != "msg" or m.get("t") != wire.SCAN_RESULT:
                    return Result("unknown-field", FAIL, "SCAN with an unknown field: "
                                                         + _describe(kind, m))
                covered += ", SCAN field"
            elif "sniff" in verbs:
                conn.send({"t": wire.SNIFF, "count": 1, "seconds": SNIFF_WINDOW, "channel": None,
                           UNKNOWN_FIELD: 1})
                fault = self._drain_capture(conn, 1)[1]
                if fault:
                    return Result("unknown-field", FAIL, f"SNIFF with an unknown field: {fault}")
                covered += ", SNIFF field"
        finally:
            conn.close()
        return Result("unknown-field", PASS, f"ignored ({covered})")

    def check_sniff_bound(self) -> Result:
        if "sniff" not in self._verbs():
            return Result("sniff-bound", SKIP, "sniff not announced")
        for count in (1, None):
            conn = self._open()
            try:
                started = time.monotonic()
                conn.send({"t": wire.SNIFF, "count": count, "seconds": SNIFF_WINDOW,
                           "channel": None})
                n, fault = self._drain_capture(conn, count)
            finally:
                conn.close()
            what = f"SNIFF count={count if count is not None else 'null'} seconds={SNIFF_WINDOW:g}"
            if fault:
                return Result("sniff-bound", FAIL, f"{what}: {fault}")
        took = time.monotonic() - started
        early = [ts for ts, _ in self._last_capture
                 if isinstance(ts, (int, float)) and not isinstance(ts, bool) and 0 < ts < 1e9]
        if early:
            return Result("sniff-bound", WARN, (
                f"bounds honoured, but {len(early)} frame(s) carry a time of {early[0]:g}: before "
                "2001, so not a wall-clock time. A medium stamping frames with time.monotonic() "
                "instead of time.time() gives captures dated 1970; FRAME.ts is seconds since the "
                "epoch (0 means unstamped, and the client stamps it on receipt)"))
        resent = _resent_frames(self._last_capture)
        if resent:
            return Result("sniff-bound", WARN, (
                f"bounds honoured, but the {SNIFF_WINDOW:g}s capture {resent}: the medium seems to "
                "hand over frames it already returned on every take_frames call (its whole queue "
                "or recording, the contract before 1.0.0rc1); a call must return the frames "
                "captured since the previous one"))
        return Result("sniff-bound", PASS, f"count and seconds honoured by the server "
                                           f"(last capture ended after {took:.1f}s, slack "
                                           f"{self.sniff_slack:g}s)")

    def _drain_capture(self, conn: _Conn, count: int | None) -> tuple[int, str | None]:
        """Read a capture, sent with `seconds` = SNIFF_WINDOW, to its SNIFF_END. Returns (frames,
        fault or None). The capture must END by SNIFF_WINDOW + the slack, measured from the
        request: a server that keeps streaming past `seconds` fails, even if it ends later on its
        own and even with frames still arriving."""
        deadline = time.monotonic() + SNIFF_WINDOW + self.sniff_slack
        n = 0
        self._last_capture = []
        while True:
            kind, m = conn.outcome(max(0.0, deadline - time.monotonic()))
            if kind == "msg" and time.monotonic() > deadline:
                kind = "silent"             # it arrived, but after the bound: same verdict
            if kind == "silent":
                return n, (f"no SNIFF_END within seconds={SNIFF_WINDOW:g} + "
                           f"{self.sniff_slack:g}s: the server did not end the capture on "
                           "`seconds`")
            if kind == "closed":
                return n, "connection closed before SNIFF_END"
            t = m.get("t")
            if t == wire.FRAME:
                n += 1
                self._last_capture.append((m.get("ts"), m.get("raw")))
                if count is not None and n > count:
                    return n, f"{n} FRAMEs sent for count {count}"
                fault = _frame_problem(m)
                if fault:
                    return n, fault
            elif t == wire.SNIFF_END:
                c = m.get("count")
                if isinstance(c, bool) or not isinstance(c, int) or c != n:
                    return n, f"SNIFF_END count '{_text(c, 20)}' but {n} FRAME(s) sent"
                return n, None
            else:
                return n, "answered by " + _describe(kind, m)

    _last_capture: list = []

    def check_verbs(self) -> list[Result]:
        verbs = self.caps.get("verbs")
        if not isinstance(verbs, list) or not all(isinstance(v, str) for v in verbs):
            return [Result("verbs", FAIL, "capabilities.verbs is not a list of strings: the "
                                          "client gate sees no verb at all")]
        shape = self.caps.get("shape")
        results = []
        seen = set()
        for verb in verbs:
            if verb in seen:
                results.append(Result(f"verb {_text(verb, 30)}", WARN, "announced twice"))
                continue
            seen.add(verb)
            results.append(_guarded(lambda v=verb: self._check_verb(v, shape),
                                    f"verb {_text(verb, 30)}"))
        if not verbs:
            results.append(Result("verbs", WARN, "no verb announced"))
        return results

    def _check_verb(self, verb: str, shape) -> Result:
        name = f"verb {_text(verb, 30)}"
        if verb not in VERBS:
            return Result(name, WARN, "not a v1 verb: no client command is gated on it")
        if verb in RELAY_VERBS and shape != "packet":
            return Result(name, FAIL, f"announced on shape '{_text(shape, 20)}': relay verbs are "
                                      "served on the packet shape only")
        if verb == STREAM_VERB and shape not in STREAM_SHAPES:
            return Result(name, FAIL, f"announced on shape '{_text(shape, 20)}': the uart verbs "
                                      "need a stream upgrade (shape stream or op_console)")
        if verb == "inject" and not self.inject_hex:
            return Result(name, SKIP, "inject transmits a frame on the medium; give --inject-hex "
                                      "HEX to exercise it", unproven=True)
        conn = self._open()
        try:
            return self._exercise(conn, name, verb)
        finally:
            conn.close()

    def _exercise(self, conn: _Conn, name: str, verb: str) -> Result:
        if verb == "scan":
            kind, m = self._reply(conn, {"t": wire.SCAN, "seconds": SNIFF_WINDOW},
                                  self.timeout + SNIFF_WINDOW)
            if kind == "msg" and m.get("t") == wire.SCAN_RESULT and isinstance(m.get("items"),
                                                                                list):
                return Result(name, PASS, f"SCAN answered SCAN_RESULT ({len(m['items'])} item(s))")
            return Result(name, FAIL, "SCAN answered by " + _describe(kind, m))
        if verb == "sniff":
            conn.send({"t": wire.SNIFF, "count": 1, "seconds": SNIFF_WINDOW, "channel": None})
            n, fault = self._drain_capture(conn, 1)
            if fault:
                return Result(name, FAIL, f"SNIFF: {fault}")
            return Result(name, PASS, f"SNIFF answered, {n} frame(s) then SNIFF_END")
        if verb == "replay":
            kind, m = self._reply(conn, {"t": wire.REPLAY, "frames": []})
            if kind == "msg" and m.get("t") == wire.REPLAYED and m.get("count") == 0 \
                    and not isinstance(m.get("count"), bool):
                return Result(name, PASS, "REPLAY of an empty list answered REPLAYED 0 (the "
                                          "message is served; no frame was transmitted)")
            return Result(name, FAIL, "REPLAY of an empty list answered by " + _describe(kind, m))
        if verb == "inject":
            kind, m = self._reply(conn, {"t": wire.INJECT, "frame": self.inject_hex,
                                         "channel": None})
            if kind == "msg" and m.get("t") == wire.ACK:
                return Result(name, PASS, "INJECT of the given frame answered ACK")
            return Result(name, FAIL, "INJECT of the given frame answered by " + _describe(kind, m))
        if verb == STREAM_VERB:
            kind, m = self._reply(conn, wire.stream_attach("read"))
            if kind == "msg" and m.get("t") == wire.STREAM_READY:
                return Result(name, PASS, "STREAM_ATTACH answered STREAM_READY")
            return Result(name, FAIL, "STREAM_ATTACH answered by " + _describe(kind, m))
        msg = discovery_op(verb)
        kind, m = self._reply(conn, msg)
        if kind == "msg" and m.get("t") == wire.OP_RESULT and isinstance(m.get("result"), dict):
            return Result(name, PASS, f"discovery {msg['verb']} answered OP_RESULT")
        return Result(name, FAIL, f"discovery {msg['verb']} answered by " + _describe(kind, m)
                      + " (the group is not served, or the medium cannot reach its target)")

    def _verbs(self) -> list:
        verbs = self.caps.get("verbs")
        return verbs if isinstance(verbs, list) else []

    # --- the run --------------------------------------------------------------------------------

    def run(self) -> list[Result]:
        """Every check, in order. Raises Unreachable when nothing listens at the endpoint."""
        self._connect().close()                       # no verdict at all without a listener
        first = self.check_handshake()
        if first.status == FAIL and not self.welcome:
            return [first]                            # no WELCOME: nothing else can be judged
        results = [first, self.check_server_field()]
        if self.token is not None:
            results.append(_guarded(self.check_token, "token"))
        for check in (self.check_version_refusal, self.check_hello_first, self.check_unknown_type,
                      self.check_oversize, self.check_malformed, self.check_unknown_field,
                      self.check_sniff_bound):
            results.append(_guarded(check, check.__name__[len("check_"):].replace("_", "-")))
        results.extend(self.check_verbs())
        results.append(self.check_error_form())
        return results


def _guarded(check, name: str) -> Result:
    """Run one check; a server that breaks the connection under it fails that check only."""
    try:
        return check()
    except (_Fault, Unreachable) as e:
        return Result(name, FAIL, _text(e))
    except (OSError, wire.ProtocolError) as e:
        return Result(name, FAIL, f"connection fault: {_text(e)}")


def _describe(kind: str, m: dict | None) -> str:
    if kind != "msg":
        return f"nothing (connection {kind})"
    t = m.get("t")
    if t == wire.ERROR:
        return f"ERROR '{_text(m.get('msg'))}'"
    return f"'{_text(t, 40)}'"


def _resent_frames(capture: list) -> str | None:
    """Why a capture looks like a medium re-sending frames it already returned, or None.

    `capture` is [(FRAME.ts, raw)]. probe-bridge stamps the bare frames of one take_frames call
    with one time, so frames sharing a time are one call's batch. When three batches in a row of
    at least two frames each begin with the whole previous batch (the same queue again, maybe
    longer), the medium is handing over what it already gave. Without such batches (a medium that
    stamps each frame, another server) the whole capture is tested for one block repeated."""
    batches: list[list] = []
    last = object()
    for ts, raw in capture:
        if ts != last or not batches:
            batches.append([])
            last = ts
        batches[-1].append(raw)
    run = 0
    for prev, cur in zip(batches, batches[1:]):
        if len(prev) >= 2 and cur[:len(prev)] == prev:
            run += 1
            if run >= 3:
                return (f"repeats each call's frames at the start of the next ({len(batches)} "
                        f"calls, {len(capture)} frames, {len(set(r for _, r in capture))} "
                        "different)")
        else:
            run = 0
    repeat = _repeated_block([raw for _, raw in capture])
    if repeat:
        size, times = repeat
        return f"is the same {size} frame(s) sent {times} times over"
    return None


def _repeated_block(frames: list) -> tuple[int, int] | None:
    """(block size, repetitions) when a capture is one block of at least 2 different frames sent 3
    or more times back to back and nothing else, else None. That is what a medium written to the
    old take_frames contract produces once the server serves the window in slices: its whole
    recording, again, on every call. A real bus repeating itself frame for frame, in the same
    order, for a whole window, is far rarer; the verdict says what it saw, as a warning."""
    total = len(frames)
    for size in range(2, total // 3 + 1):
        if total % size or len(set(frames[:size])) < 2:
            continue
        if frames == frames[:size] * (total // size):
            return size, total // size
    return None


def _frame_problem(m: dict) -> str | None:
    _, required, _ = wire.MESSAGES[wire.FRAME]
    missing = [k for k in required if k not in m]
    if missing:
        return f"FRAME lacks {', '.join(missing)}"
    if m.get("direction") not in ("rx", "tx"):
        return f"FRAME direction '{_text(m.get('direction'), 20)}' is not rx or tx"
    if not isinstance(m.get("meta"), dict):
        return "FRAME meta is not an object"
    if not isinstance(m.get("protocol"), str):
        return "FRAME protocol is not a string"
    try:
        wire.Frame.from_msg(m)
    except ProbeError as e:
        return f"FRAME unreadable: {_text(e)}"
    return None


def render(endpoint: str, welcome: dict, results: list[Result], strict: bool) -> tuple[str, int]:
    """The report text and the exit status."""
    caps = welcome.get("capabilities") if isinstance(welcome.get("capabilities"), dict) else {}
    lines = [f"wirecheck {_text(endpoint, 80)} (wire protocol v{wire.PROTO_VERSION})"]
    if welcome:
        verbs = caps.get("verbs")
        lines.append(f"server: {_text(welcome.get('server', '(not named)'), 64)}   "
                     f"protocol: {_text(caps.get('protocol'), 30)}   "
                     f"shape: {_text(caps.get('shape'), 20)}   "
                     f"verbs: {_text(verbs if isinstance(verbs, list) else '(not a list)', 120)}")
    width = max(len(r.name) for r in results)
    for r in results:
        lines.append(f"{r.status}  {r.name.ljust(width)}  {r.detail}")
    counts = {s: sum(1 for r in results if r.status == s) for s in (PASS, FAIL, WARN, SKIP)}
    unproven = [r.name for r in results if r.unproven]
    failed = counts[FAIL] > 0 or (strict and (counts[WARN] > 0 or bool(unproven)))
    verdict = "NOT conformant" if failed else "conformant"
    lines.append(f"result: {verdict} ({counts[PASS]} passed, {counts[FAIL]} failed, "
                 f"{counts[WARN]} warning(s), {counts[SKIP]} skipped"
                 + (f"; announced but not exercised: {', '.join(unproven)}" if unproven else "")
                 + ("; --strict: warnings and unexercised verbs count as failures" if strict
                    else "") + ")")
    return "\n".join(lines), 1 if failed else 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m espilon_probe.bridges.wirecheck",
        description="Check that a server speaks probe wire protocol v1 "
                    "(docs/reference/wire-protocol.md).",
        epilog="exit status: 0 conformant, 1 not conformant, 2 usage error or no verdict")
    p.add_argument("endpoint", help="the server, tcp://host:port")
    p.add_argument("--strict", action="store_true",
                   help="count warnings, and announced verbs left unexercised, as failures")
    p.add_argument("--inject-hex", metavar="HEX",
                   help="a frame the medium accepts; with it, an announced inject is exercised "
                        "(the frame IS transmitted)")
    p.add_argument("--baud", type=int, default=None,
                   help="HELLO.config line rate, as `probe --baud` sends it; a serial relay "
                        "APPLIES it. Absent (the default), no rate is sent and the link keeps its "
                        "own")
    p.add_argument("--sniff-slack", type=float, default=SNIFF_SLACK, metavar="S",
                   help=f"how long after `seconds` a capture may still end (default "
                        f"{SNIFF_SLACK:g}, at most {SNIFF_SLACK_MAX:g}); widen it for a slow link")
    p.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, metavar="S",
                   help=f"seconds to wait for one reply (default {DEFAULT_TIMEOUT:g})")
    p.add_argument("--announce", metavar="PATH",
                   help="the announce file of a probe-bridge started with --announce: its token "
                        "goes in every HELLO, and the token check runs")
    return p


def main(argv=None) -> int:
    escape_unencodable_output()        # a report naming what a server sent must still print
    args = build_parser().parse_args(argv)
    try:
        host, port = parse_endpoint(args.endpoint)
    except ValueError as e:
        print(f"wirecheck: {e}", file=sys.stderr)
        return 2
    if not (args.timeout > 0 and args.timeout < 3600):
        print("wirecheck: --timeout must be a number of seconds in (0, 3600)", file=sys.stderr)
        return 2
    if not (args.sniff_slack > 0 and args.sniff_slack <= SNIFF_SLACK_MAX):
        print(f"wirecheck: --sniff-slack must be a number of seconds in (0, {SNIFF_SLACK_MAX:g}]",
              file=sys.stderr)
        return 2
    if args.baud is not None and args.baud <= 0:
        print("wirecheck: --baud must be a positive line rate", file=sys.stderr)
        return 2
    if args.inject_hex is not None:
        try:
            if not bytes.fromhex(args.inject_hex):
                raise ValueError
        except ValueError:
            print("wirecheck: --inject-hex must be a non-empty even-length hex string",
                  file=sys.stderr)
            return 2
    token = None
    if args.announce is not None:
        try:
            token = read_announce_token(args.announce)
        except ValueError as e:
            print(f"wirecheck: {e}", file=sys.stderr)
            return 2
    checker = Checker(host, port, timeout=args.timeout, inject_hex=args.inject_hex,
                      baud=args.baud, sniff_slack=args.sniff_slack, token=token)
    try:
        results = checker.run()
    except (Unreachable, TokenRequired) as e:
        print(f"wirecheck: no verdict: {_text(e)}", file=sys.stderr)
        return 2
    except Exception as e:                            # a fault of this tool, never a verdict
        print(f"wirecheck: no verdict: internal error: {type(e).__name__}: {_text(e)}",
              file=sys.stderr)
        return 2
    text, status = render(args.endpoint, checker.welcome, results, args.strict)
    print(text)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
