"""The site details the fourth documentation review measured, each pinned.

- Inline code with no space (`--backend`, `probe-bridge`) broke at its hyphen: `--` at the end of
  a line, `backend` on the next. The console hook marks it `esp-nw` (white-space: nowrap), up to
  NOWRAP_MAX characters, outside code blocks only.
- In the light palette the theme switch had no visible keyboard focus and Space did nothing: the
  focus sits on the radio whose own label is hidden there.
- The left navigation faded its top edge only; an entry cut at the bottom did not read as "more".
- With reduced motion the still of a recording was its first frame (the header and an empty
  prompt); it is the last one where the browser can decode GIF frames.
- Your first target, step 7, printed a line the client no longer printed.
"""

import importlib.util
import os
import pathlib
import re
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
BRAND = ROOT / "docs" / "assets" / "brand"
HOOK = ROOT / "contrib" / "docs-site" / "hooks" / "console_blocks.py"


def _hook():
    if os.environ.get("PROBE_REQUIRE_MKDOCS") != "1" and importlib.util.find_spec("mkdocs") is None:
        pytest.skip("mkdocs not installed (pip install -r docs/requirements.txt)")
    spec = importlib.util.spec_from_file_location("console_blocks_v4", HOOK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_inline_code_without_a_space_is_kept_on_one_line():
    h = _hook()
    html = ('<p>without <code>--backend</code>, see <code>probe uart send</code> and '
            '<code class="esp-term">--local-echo</code> or <code>a&amp;b-c</code> and '
            f'<code>{"x" * 40}</code></p><pre><code>--backend x</code></pre>'
            '<td><code class="esp-chip">--cs</code></td>')
    out = h.keep_inline_code_whole(html)
    assert '<code class="esp-nw">--backend</code>' in out
    assert "<code>probe uart send</code>" in out                       # wraps at its spaces
    assert '<code class="esp-term esp-nw">--local-echo</code>' in out
    assert '<code class="esp-nw">a&amp;b-c</code>' in out              # length of the text, not the entity
    assert f'<code>{"x" * 40}</code>' in out                           # too long: may break
    assert "<pre><code>--backend x</code></pre>" in out                # blocks untouched
    assert '<code class="esp-chip">--cs</code>' in out


def test_inline_code_already_marked_is_not_marked_twice():
    # 1.0.0: `espilon_probe-1.0.0-py3-none-any.whl`{ .esp-nw } on Tested hardware is exactly
    # NOWRAP_MAX characters, so the hook marked it too: class="esp-nw esp-nw".
    h = _hook()
    name = "espilon_probe-1.0.0-py3-none-any.whl"
    assert len(name) <= h.NOWRAP_MAX
    out = h.keep_inline_code_whole(f'<p><code class="esp-nw">{name}</code> and '
                                   f'<code class="esp-term esp-nw">--x</code> and <code>--y</code></p>')
    assert f'<code class="esp-nw">{name}</code>' in out, out
    assert '<code class="esp-term esp-nw">--x</code>' in out, out
    assert '<code class="esp-nw">--y</code>' in out, out                # unmarked: marked once


def test_the_theme_keeps_marked_inline_code_whole():
    css = (BRAND / "board.css").read_text(encoding="utf-8")
    assert re.search(r"\.md-typeset code\.esp-nw\s*\{\s*white-space:\s*nowrap;\s*\}", css)
    # a stacked table on a phone lets its code wrap anywhere; a marked token stays whole there too
    assert "table:not([class]) td code.esp-nw { white-space: nowrap; overflow-wrap: normal; }" in css


def test_the_theme_switch_shows_its_focus_on_the_visible_label_in_both_palettes():
    css = (BRAND / "board.css").read_text(encoding="utf-8")
    assert ".md-header__option:has(.md-option:focus-visible) label:not([hidden])" in css
    js = (BRAND / "site.js").read_text(encoding="utf-8")
    switch = js[js.index("function paletteSwitch"):js.index("function navigationEdge")]
    assert 'form.querySelector("label:not([hidden])")' in switch
    assert "nextElementSibling" not in switch       # the hidden label in the light palette


def test_the_navigation_fades_at_its_bottom_edge_too():
    css = (BRAND / "board.css").read_text(encoding="utf-8")
    js = (BRAND / "site.js").read_text(encoding="utf-8")
    assert "[data-esp-more]" in css and "linear-gradient(to top, transparent 0" in css
    assert 'setAttribute("data-esp-more"' in js and 'addEventListener("resize", update)' in js


def test_the_still_of_a_recording_is_its_last_frame_where_it_can_be():
    js = (BRAND / "recordings.js").read_text(encoding="utf-8")
    assert "new window.ImageDecoder" in js and "frameCount" in js
    assert "Math.max(0, n - 1)" in js
    assert 'canvas.getAttribute("data-esp-last")' in js      # the first frame never overwrites it


@pytest.mark.parametrize("page", ["getting-started/first-target.md",
                                  "getting-started/first-target.fr.md"])
def test_step_7_prints_what_the_client_prints(page):
    text = (ROOT / "docs" / page).read_text(encoding="utf-8")
    shown = re.search(r"\$ probe --target tcp://127\.0\.0\.1:1 info\n(probe: [^\n]+)\n", text)
    assert shown, page
    r = subprocess.run([sys.executable, "-m", "espilon_probe.cli", "--target", "tcp://127.0.0.1:1",
                        "info"], capture_output=True, text=True, timeout=60,
                       env={**os.environ, "PYTHONPATH": str(ROOT / "src")})
    if "Errno 111" not in r.stderr:
        pytest.skip(f"this host words a refused connection otherwise: {r.stderr.strip()}")
    assert r.stderr.strip() == shown.group(1), (r.stderr, shown.group(1))
    assert r.returncode == 1


def test_the_french_azerty_link_reaches_the_paragraph():
    fr = (ROOT / "docs" / "getting-started" / "install.fr.md").read_text(encoding="utf-8")
    uart = (ROOT / "docs" / "protocols" / "uart.md").read_text(encoding="utf-8")
    assert "protocols/uart.md#interactive-console" in fr
    section = uart[uart.index("## Interactive console"):uart.index("## The line rate")]
    assert "AZERTY" in section


def test_the_jtag_byte_table_fits_the_text_column():
    text = (ROOT / "docs" / "protocol-conventions.md").read_text(encoding="utf-8")
    blocks = re.findall(r"```text\n(.*?)```", text, re.S)
    assert blocks
    assert max(len(line) for b in blocks for line in b.splitlines()) <= 100
