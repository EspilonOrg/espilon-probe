"""The one safe rendering of target-supplied values for a terminal.

Everything a target sends is attacker-influenced once the target is remote: a BLE name, a register
value, an ERROR message, the protocol name in WELCOME. Before any of it reaches stdout or stderr it
goes through `safe_text`, which is conservative by construction:

  - no Python repr ever: a dict renders `k=v, k2=v2`, a list `a, b`, a bool `true`/`false`,
    None the empty string, anything else `str()`;
  - every character that is not shown as itself is replaced by a visible token, `\\xHH`,
    `\\uHHHH` or `\\UHHHHHHHH` (Python's escapes): the controls (C0, DEL, C1), the format
    characters (bidi embeddings and overrides, isolates, zero-width characters, the BOM), the line
    and paragraph separators U+2028 and U+2029, lone surrogates, and any code point this Python's
    Unicode tables do not assign (a later version may make it any of the above). It is a filter by
    Unicode category, decided per character from the tables, not a list of known-bad sequences, so
    a value can neither forge an output line (for a terminal or for `str.splitlines()`), reorder
    the rest of a line, nor drive the terminal with an escape sequence. `keep` names the few
    controls a multi-line text (a boot banner) may keep, newline and tab only;
  - the work is bounded: nesting deeper than `_MAX_DEPTH` and any output past `limit` characters are
    cut with an ellipsis before the rest is even rendered, so a hostile multi-megabyte value cannot
    make the client spend O(size) on text nobody will read when a limit is given.
"""

from __future__ import annotations

import sys
import unicodedata

_MAX_DEPTH = 4
_ALLOWED_KEEP = frozenset("\n\t")

# The Unicode general categories never shown as themselves: controls (Cc), format characters (Cf:
# bidi controls, zero-width characters, the BOM, soft hyphen, tag characters), line and paragraph
# separators (Zl, Zp), surrogates (Cs) and unassigned code points (Cn).
_ESCAPED_CATEGORIES = frozenset(("Cc", "Cf", "Zl", "Zp", "Cs", "Cn"))


def _token(o: int) -> str:
    if o <= 0xFF:
        return "\\x%02x" % o
    if o <= 0xFFFF:
        return "\\u%04x" % o
    return "\\U%08x" % o


def escape_controls(text: str, keep: str = "") -> str:
    """Replace every character of `text` whose Unicode category is a control, a format character,
    a line or paragraph separator, a surrogate or unassigned (see the module docstring) by
    `\\xHH`, `\\uHHHH` or `\\UHHHHHHHH`, except those in `keep` (restricted to newline and
    tab). Printable ASCII is passed without a table lookup."""
    kept = _ALLOWED_KEEP.intersection(keep)
    out: list[str] = []
    for ch in text:
        o = ord(ch)
        if 0x20 <= o < 0x7F or ch in kept or \
                unicodedata.category(ch) not in _ESCAPED_CATEGORIES:
            out.append(ch)
        else:
            out.append(_token(o))
    return "".join(out)


def _plain(value, depth: int, budget: int | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple, dict)):
        if depth >= _MAX_DEPTH:
            return "..."
        items = value.items() if isinstance(value, dict) else value
        parts: list[str] = []
        used = 0
        for item in items:
            if isinstance(value, dict):
                k, v = item
                part = f"{_plain(k, depth + 1, budget)}={_plain(v, depth + 1, budget)}"
            else:
                part = _plain(item, depth + 1, budget)
            parts.append(part)
            used += len(part) + 2
            if budget is not None and used > budget:
                parts.append("...")
                break
        return ", ".join(parts)
    text = str(value)
    if budget is not None and len(text) > budget:
        text = text[:budget]
    return text


def safe_text(value, limit: int | None = None, keep: str = "") -> str:
    """Render one target-supplied value as plain, control-safe text (see the module docstring).

    `limit` bounds the rendered length (an ellipsis marks the cut); None renders it all."""
    budget = None if limit is None else limit + 4
    text = escape_controls(_plain(value, 0, budget), keep)
    if limit is not None and len(text) > limit:
        text = text[:max(0, limit - 3)] + "..."
    return text


def escape_unencodable_output() -> None:
    """Make stdout and stderr write a character their encoding cannot carry as a backslash escape
    (`\\u2192`) instead of raising UnicodeEncodeError, for the rest of the process.

    A redirected or piped stdout on Windows is encoded in the ANSI code page (cp1252 and the like),
    so a target-supplied name or the U+FFFD of an undecodable byte would otherwise end a run in an
    internal error. Every character the encoding does carry is written as before; the escape is
    plain ASCII, so it cannot add a control character either. A stream that cannot be reconfigured
    (not a TextIOWrapper, already closed) is left as it is."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(errors="backslashreplace")
        except (ValueError, OSError):
            pass
