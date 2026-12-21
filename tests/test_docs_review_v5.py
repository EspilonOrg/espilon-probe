"""The site details the fifth documentation review measured, each pinned.

- DETAIL 1: the environment table overflowed its column at 960 and 768 px: in a table cell a long
  token kept whole (`/tmp/espilon-probe-<uid>-locks`, `ESPILON_PROBE_BRIDGE_IDLE`) set the column's
  width. There such a token may now break after a `/` or a `_`, each piece still whole.
- DETAIL 2: `$env:ESP_PROBE="tcp://espilon.net:PORT"` broke inside its quoted value on a phone,
  leaving `"` or `PORT"` alone on the next line. A short string or variable name in a wrapping
  PowerShell line is one unit now.
- DETAIL 3: Tested hardware said every backend ran on physical hardware, above a table that names
  vcan, a virtual machine and nothing, and that no backend had its final run while the Windows run
  was on the release candidate.
- DETAIL 5: the CAN frame table (a text block that keeps its columns, so it scrolls instead of
  wrapping) was cut by 7 px at 960 px.

The widths were measured in Chromium on the built site (the rc3 lot's notes); these tests pin the
mechanism and the text, which is what a change could silently undo.
"""

import html
import importlib.util
import os
import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
BRAND = DOCS / "assets" / "brand"
HOOK = ROOT / "contrib" / "docs-site" / "hooks" / "console_blocks.py"


def _hook():
    if os.environ.get("PROBE_REQUIRE_MKDOCS") != "1" and importlib.util.find_spec("mkdocs") is None:
        pytest.skip("mkdocs not installed (pip install -r docs/requirements.txt)")
    spec = importlib.util.spec_from_file_location("console_blocks_v5", HOOK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# --- DETAIL 1 ----------------------------------------------------------------------------------

def test_a_long_token_in_a_table_cell_breaks_only_after_a_slash_or_an_underscore():
    h = _hook()
    cell = ('<td>not of the locks, in <code>/tmp/espilon-probe-&lt;uid&gt;-locks</code></td>'
            '<td><code>ESPILON_PROBE_BRIDGE_IDLE</code></td><td><code>--backend</code></td>'
            '<td><code>espilon-probe-locks-x</code></td>')
    out = h.keep_inline_code_whole(cell)
    assert ('<code class="esp-wb"><span class="esp-nw">/</span><wbr><span class="esp-nw">tmp/'
            '</span><wbr><span class="esp-nw">espilon-probe-&lt;uid&gt;-locks</span></code>') in out
    assert ('<code class="esp-wb"><span class="esp-nw">ESPILON_</span><wbr><span class="esp-nw">'
            'PROBE_</span><wbr><span class="esp-nw">BRIDGE_</span><wbr><span class="esp-nw">IDLE'
            '</span></code>') in out
    assert '<code class="esp-nw">--backend</code>' in out          # short: whole, as before
    assert '<code class="esp-nw">espilon-probe-locks-x</code>' in out    # no / or _: never cut
    # the text a reader copies is unchanged
    plain = html.unescape(re.sub(r"<[^>]+>", "", out))
    assert "/tmp/espilon-probe-<uid>-locks" in plain and "ESPILON_PROBE_BRIDGE_IDLE" in plain


def test_outside_a_table_cell_a_long_token_stays_whole():
    h = _hook()
    out = h.keep_inline_code_whole("<p>in <code>/tmp/espilon-probe-&lt;uid&gt;-locks</code></p>")
    assert '<code class="esp-nw">/tmp/espilon-probe-&lt;uid&gt;-locks</code>' in out


def test_the_theme_lets_a_split_token_break_only_between_its_pieces():
    css = (BRAND / "board.css").read_text(encoding="utf-8")
    assert ".md-typeset code.esp-wb { white-space: normal; overflow-wrap: normal; }" in css
    assert ".md-typeset code.esp-wb > .esp-nw { white-space: nowrap; }" in css
    # the phone's stacked table lets its code wrap anywhere: not a split token
    assert "table:not([class]) td code.esp-wb { white-space: normal; overflow-wrap: normal; }" in css


def test_the_environment_table_is_built_with_split_tokens():
    if importlib.util.find_spec("mkdocs") is None and os.environ.get("PROBE_REQUIRE_MKDOCS") != "1":
        pytest.skip("mkdocs not installed (pip install -r docs/requirements.txt)")
    h = _hook()
    md = (DOCS / "reference" / "environment.md").read_text(encoding="utf-8")
    assert "`/tmp/espilon-probe-<uid>-locks`" in md and "`ESPILON_PROBE_BRIDGE_IDLE`" in md
    assert h.CELL_SPLIT_MIN < len("ESP_PROBE_SCAN_SECS")


# --- DETAIL 2 ----------------------------------------------------------------------------------

def test_a_powershell_assignment_breaks_before_its_value_not_inside_it():
    h = _hook()
    code = ('<span class="nv">$env:ESP_PROBE</span><span class="p">=</span>'
            '<span class="s2">&quot;tcp://espilon.net:PORT&quot;</span>\n')
    body, _ = h.rewrite_text(code, units=True)
    assert '<span class="nv esp-w">$env:ESP_PROBE</span>' in body
    assert '<span class="s2 esp-w">&quot;tcp://espilon.net:PORT&quot;</span>' in body
    # without units (a plain text block) no string becomes a unit of its own
    body, _ = h.rewrite_text(code)
    assert 'class="nv esp-w"' not in body and 'class="s2 esp-w"' not in body


def test_the_page_hook_keeps_units_in_a_powershell_block():
    """Through on_page_content, as mkdocs calls it: the language decides, not the caller."""
    h = _hook()
    page = '''<div class="language-powershell highlight"><pre><span></span><code><span class="nv">$env:ESP_PROBE</span><span class="p">=</span><span class="s2">&quot;tcp://espilon.net:PORT&quot;</span>
</code></pre></div>'''
    out = h.on_page_content(page, None, None, None)
    assert '<span class="s2 esp-w">&quot;tcp://espilon.net:PORT&quot;</span>' in out, out
    plain = page.replace("powershell", "text")
    assert "esp-w" not in h.on_page_content(plain, None, None, None)


def test_a_string_too_long_for_a_line_is_not_a_unit_but_its_word_stays_whole():
    """Past NOWRAP_MAX a highlighted string is no longer a unit of the highlighter's; since the
    docs review v6 (MINEUR 3) its word is still kept whole, as every word of a block is: the block
    scrolls rather than cut a word (tests/test_docs_review_v6.py)."""
    h = _hook()
    long = "x" * (h.NOWRAP_MAX + 1)
    body, _ = h.rewrite_text(f'<span class="s2">{long}</span>\n', units=True)
    assert 'class="s2 esp-w"' not in body
    assert f'<span class="esp-w"><span class="s2">{long}</span></span>' in body


def test_the_theme_keeps_a_powershell_unit_whole():
    css = (BRAND / "board.css").read_text(encoding="utf-8")
    assert ".md-typeset .esp-row .esp-w,\n.md-typeset .esp-line .esp-w { white-space: nowrap; }" in css


def test_every_lab_box_powershell_line_is_the_one_the_hook_keeps_whole():
    """The line DETAIL 2 measured, wherever it is written, is the `$env:NAME="value"` shape."""
    found = 0
    for path in DOCS.rglob("*.md"):
        if "design" in path.parts:
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith('$env:ESP_PROBE="'):
                found += 1
                assert re.fullmatch(r'\s*\$env:ESP_PROBE="tcp://espilon\.net:PORT"', line), line
    assert found >= 8


# --- DETAIL 3 ----------------------------------------------------------------------------------

def test_tested_hardware_says_what_its_table_says():
    page = (DOCS / "hardware" / "validation.md").read_text(encoding="utf-8")
    assert "exercised on physical hardware" not in page
    assert "Each real backend is run, one at a time, on what the table below names" in page
    assert "no backend has had its final run" not in page
    assert "no\nphysical backend has had its final run" in page or \
        "no physical backend has had its final run" in page.replace("\n", " ")
    # 1.0.0: the run is on the release itself, no longer on a candidate.
    assert "The Windows run below is on the release\nitself, 1.0.0," in page or \
        "The Windows run below is on the release itself, 1.0.0," in page.replace("\n", " ")


# --- DETAIL 5 ----------------------------------------------------------------------------------

# A text block row that keeps its columns cannot wrap: at 960 px (the narrowest width where the
# navigation is a column) the content holds 82 columns of that monospace before it scrolls; the CAN
# row was 84.
TABLE_ROW_MAX = 80


def test_no_aligned_text_block_row_is_wider_than_the_960_px_column():
    h = _hook()
    too_wide = []
    for path in sorted(DOCS.rglob("*.md")):
        if "design" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        for m in re.finditer(r"^( *)```text\n(.*?)^\1```", text, re.S | re.M):
            lines = [ln[len(m.group(1)):] for ln in m.group(2).splitlines()]
            rows = h.table_rows(lines)
            too_wide += [f"{path.relative_to(DOCS)}: {lines[i]!r}" for i in rows
                         if len(lines[i]) > TABLE_ROW_MAX]
    assert not too_wide, "\n".join(too_wide)


def test_the_can_frame_table_folds_its_long_description():
    page = (DOCS / "protocols" / "can.md").read_text(encoding="utf-8")
    assert ("0       4     can_id   (id, plus 0x80000000 for an extended frame,\n"
            "                        little-endian)\n") in page
