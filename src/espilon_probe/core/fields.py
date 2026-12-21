"""Conservative coercion of backend-supplied response fields.

A backend response is partly attacker-influenced with a remote target server (a peer drives
some of what the target returns). The protocol layer must never let a malformed field surface a raw
Python error (a `ValueError` from `int(...)`, an `AttributeError` from `.get()` on a non-dict):
it interprets the field authoritatively or refuses loud with a `ProbeError`. These helpers are
the single, sound place that judgement lives, so every protocol module coerces the same way.
"""

from __future__ import annotations

from .errors import ProbeError
from .render import safe_text as _safe_text


def as_int(value, field: str) -> int:
    """Coerce a backend numeric field to int, or raise a clean `ProbeError`.

    Accepts a Python int, or a string in any base Python understands (`int(s, 0)`: 0x.., 0b..,
    decimal). Rejects bools (a bool is not a numeric the protocol intends), floats, None, and
    unparseable strings with a field-named message rather than letting `int()` leak its own
    "invalid literal" text. Conservative by design: when the value cannot be interpreted as the
    integer the field is supposed to be, we fail rather than guess.
    """
    if isinstance(value, bool):
        raise ProbeError(f"backend returned non-numeric {field} '{_safe_text(value, limit=80)}'")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value, 0)
        except ValueError:
            raise ProbeError(f"backend returned non-numeric {field} '{_safe_text(value, limit=80)}'")
    raise ProbeError(f"backend returned non-numeric {field} '{_safe_text(value, limit=80)}'")


def as_float(value, field: str) -> float:
    """Coerce a backend numeric field to float, or raise a clean `ProbeError`.

    Accepts a Python int or float, or a numeric string. Rejects bools, None, and unparseable
    strings with a field-named message rather than leaking `float()`'s own text. An int too
    large to represent as a float (`float(10**400)`) is refused rather than crashing. Non-finite
    inputs (`inf`/`nan`) are returned as-is: they are numerically valid floats, and the single
    place that must not choke on them is where they reach a fixed-width field (see
    `frame._pcap_ts`, which clamps them to a representable pcap timestamp).
    """
    if isinstance(value, bool):
        raise ProbeError(f"backend returned non-numeric {field} '{_safe_text(value, limit=80)}'")
    if isinstance(value, (int, float)):
        try:
            return float(value)
        except (OverflowError, ValueError):
            raise ProbeError(f"backend returned out-of-range {field} '{_safe_text(value, limit=80)}'")
    if isinstance(value, str):
        try:
            return float(value)
        except (ValueError, OverflowError):
            raise ProbeError(f"backend returned non-numeric {field} '{_safe_text(value, limit=80)}'")
    raise ProbeError(f"backend returned non-numeric {field} '{_safe_text(value, limit=80)}'")


def hex_bytes(value, field: str) -> bytes:
    """Coerce a backend hex string to bytes, or raise a clean `ProbeError`.

    A non-string, or a string that is not valid hex (`"zz"`, an odd length), is refused with a
    field-named message instead of leaking a bare `ValueError`/`TypeError` from `bytes.fromhex`.
    This is the single sound place that hex coercion lives; the protocol modules and the wire
    Frame path route their `raw`/`data`/`value` fields through it so they all fail the same way.
    """
    if not isinstance(value, str):
        raise ProbeError(f"backend returned non-string {field}: '{_safe_text(value, limit=80)}'")
    try:
        return bytes.fromhex(value)
    except ValueError:
        raise ProbeError(f"backend returned malformed hex for {field}: '{_safe_text(value, limit=80)}'")


def as_int_list(value, field: str) -> list[int]:
    """Coerce a backend list-of-ints field, or raise a clean `ProbeError`.

    The container must be a list/tuple (not a dict, not None, not a bare scalar) and every
    element must coerce via `as_int`. This is what `jtag.read` words / scan-chain idcodes go
    through before any formatting touches them."""
    if not isinstance(value, (list, tuple)):
        raise ProbeError(f"backend returned non-list {field} '{_safe_text(value, limit=80)}'")
    return [as_int(v, field) for v in value]
