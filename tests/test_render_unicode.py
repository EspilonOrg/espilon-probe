"""The safe renderer escapes every character that is not shown as itself, not only C0, DEL and C1.

The rc7 review (4): U+2028 LINE SEPARATOR, U+2029, the bidi controls (U+202A to U+202E, U+2066 to
U+2069), the zero-width characters and U+FEFF passed through `escape_controls` unescaped. With
`meta = {"k\\u202e": "abc\\u202edef\\u200b\\u2028X\\ufeff"}`, `probe info` printed three lines by
`str.splitlines()` (the way a script, or this suite, reads it), and a terminal with bidi support
reordered the rest of the line. The renderer now escapes by Unicode category: controls (Cc),
format characters (Cf), line and paragraph separators (Zl, Zp), surrogates (Cs) and code points
this Python does not assign (Cn). Checked here over every code point, and through `probe info`
with the reviewer's cases.
"""

import sys
import unicodedata

import pytest

from espilon_probe import cli
from espilon_probe.core.render import escape_controls, safe_text

from _mock_bridge import serve_mock

ESCAPED = {"Cc", "Cf", "Zl", "Zp", "Cs", "Cn"}


def test_every_code_point_of_an_escaped_category_becomes_an_ascii_token():
    missed = []
    for o in range(sys.maxunicode + 1):
        ch = chr(o)
        if unicodedata.category(ch) in ESCAPED:
            out = escape_controls(ch)
            if out == ch or not out.isascii() or not out.startswith("\\"):
                missed.append(hex(o))
    assert not missed, missed[:20]


def test_every_other_code_point_is_shown_as_itself():
    changed = [hex(o) for o in range(sys.maxunicode + 1)
               if unicodedata.category(chr(o)) not in ESCAPED and escape_controls(chr(o)) != chr(o)]
    assert not changed, changed[:20]


@pytest.mark.parametrize("ch, token", [
    ("\x1b", "\\x1b"), ("\x85", "\\x85"), ("\xad", "\\xad"), ("\u2028", "\\u2028"),
    ("\u2029", "\\u2029"), ("\u202e", "\\u202e"), ("\u2066", "\\u2066"), ("\u200b", "\\u200b"),
    ("\u200f", "\\u200f"), ("\ufeff", "\\ufeff"), ("\ud800", "\\ud800"),
    ("\U000e0041", "\\U000e0041"), ("\U0010ffff", "\\U0010ffff")])
def test_the_token_is_pythons_escape(ch, token):
    assert escape_controls(ch) == token


def test_keep_still_keeps_only_newline_and_tab():
    assert escape_controls("a\nb\tc\u2028d", keep="\n\t\u2028") == "a\nb\tc\\u2028d"


def test_printable_text_of_any_script_is_untouched():
    text = "caf\xe9 \u5168\u89d2 \u0645\u0631\u062d\u0628\u0627 a\u0301 \xa0\u00b5"
    assert escape_controls(text) == text
    assert safe_text(text) == text


CAPS = {"protocol": "uart", "channels": [], "verbs": ["scan", "uart"], "shape": "stream"}


def _info(capsys, meta):
    srv, port = serve_mock({**CAPS, "meta": meta}, lambda msg: None)
    try:
        assert cli.main(["--target", f"tcp://127.0.0.1:{port}", "info"]) in (0, None)
    finally:
        srv.shutdown()
        srv.server_close()
    return capsys.readouterr().out


@pytest.mark.parametrize("meta", [
    {"k\u202e": "abc\u202edef\u200b\u2028X\ufeff"},                 # the review's case
    {"a": "x\x85y\x9b31mz"},                                          # C1 NEL and the 8-bit CSI
    {"p": "one\u2029two", "q": "\u2066isolated\u2069", "r": "\u061cmark"},
], ids=["bidi-zw-ls", "c1", "ps-isolates"])
def test_probe_info_meta_forges_no_line_and_carries_no_format_character(capsys, meta):
    out = _info(capsys, meta)
    lines = out.splitlines()
    assert len(lines) == 2, lines
    bad = [hex(ord(c)) for c in out if c != "\n" and unicodedata.category(c) in ESCAPED]
    assert not bad, (bad, lines[1])


def test_the_reviewers_line_reads_back_as_tokens(capsys):
    out = _info(capsys, {"k\u202e": "abc\u202edef\u200b\u2028X\ufeff"})
    assert out.splitlines()[1] == "meta: k\\u202e=abc\\u202edef\\u200b\\u2028X\\ufeff"
