"""The site findings of the sixth documentation review (18/20), each pinned.

- MINEUR 3: words cut at their hyphen inside code blocks, up to 1440 px (`server: probe-` /
  `bridge/1.0.0rc3`, `[--` / `inject-hex HEX]`). Every word of a block line is now one unit that
  never breaks inside (esp-w, white-space: nowrap): a line wraps at its spaces, a word too long for
  a phone makes the block scroll. Two breaks stay allowed inside a word: after the `=` of an
  assignment (`export ESP_PROBE=` / `tcp://...`, wanted since v5) and after a comma of a word
  longer than NOWRAP_MAX (a JSON body), so no block scrolls from 768 px up.
- DETAIL 1: the lab's banner in the home session was read as a table and scrolled on a phone. The
  transcript carries `esp-notab`: none of its lines is a table row.
- DETAIL 2: the copy button of that transcript copied a pairing code that only worked in that
  session. It carries `no-copy`.
- DETAIL 4: two colons in one French sentence of the home page.
- And from the rc4 lot: Your first target shows its recordings first in their steps and opens on
  the same real lab session as the home page; the left navigation's links are near-white on the
  dark board.

Measured in Chromium on the built site (the rc4 lot's notes); these tests pin what a change could
undo.
"""

import html
import importlib.util
import os
import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
CSS = DOCS / "assets" / "brand" / "board.css"
HOOK = ROOT / "contrib" / "docs-site" / "hooks" / "console_blocks.py"
TRANSCRIPT = "```{.console .no-copy .esp-notab}\n"
PAGES = [DOCS / "index.md", DOCS / "index.fr.md", DOCS / "getting-started" / "first-target.md",
         DOCS / "getting-started" / "first-target.fr.md"]


def _hook():
    if os.environ.get("PROBE_REQUIRE_MKDOCS") != "1" and importlib.util.find_spec("mkdocs") is None:
        pytest.skip("mkdocs not installed (pip install -r docs/requirements.txt)")
    spec = importlib.util.spec_from_file_location("console_blocks_v6", HOOK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _plain(fragment):
    return html.unescape(re.sub(r"<[^>]+>", "", fragment))


# --- MINEUR 3 ----------------------------------------------------------------------------------

def test_every_word_of_an_output_line_is_one_unit():
    h = _hook()
    line = '<span class="go">backend: virtual   server: probe-bridge/1.0.0rc4</span>'
    out = h.keep_words_whole(line)
    assert '<span class="esp-w">probe-bridge/1.0.0rc4</span>' in out, out
    assert _plain(out) == _plain(line)                  # the text, copied and indexed, unchanged


def test_an_option_split_across_spans_is_still_one_unit():
    h = _hook()
    line = '<span class="p">[</span><span class="o">--</span><span class="n">inject-hex</span> HEX]'
    out = h.keep_words_whole(line)
    assert out.startswith('<span class="esp-w"><span class="p">[</span><span class="o">--</span>'
                          '<span class="n">inject-hex</span></span>'), out


def test_an_assignment_may_break_after_its_equals_sign_only():
    h = _hook()
    line = ('<span class="nv">$env:ESP_PROBE</span><span class="p">=</span>'
            '<span class="s2">&quot;tcp://espilon.net:PORT&quot;</span>')
    out = h.keep_words_whole(line)
    assert '<span class="esp-w">$env:ESP_PROBE</span>' in out and '<span class="esp-w">=</span>' in out


def test_a_long_json_body_may_break_after_its_commas_only():
    h = _hook()
    body = '{"t":"welcome","version":1,"capabilities":{"protocol":"spi-flash"}}'
    out = h.keep_words_whole("body: " + body)
    assert out.count("<wbr>") == body.count(",")
    assert all(not u.endswith("-") for u in re.findall(r'<span class="esp-w">([^<]*)</span>', out))
    assert _plain(out) == "body: " + body


def test_a_rendered_command_line_keeps_its_words_whole():
    h = _hook()
    body, _ = h.rewrite_block('<span class="gp">$ </span>probe-bridge --medium serial --endpoint '
                              '/dev/ttyUSB0\n')
    assert '<span class="esp-w"><span class="esp-cmd">probe-bridge</span></span>' in body, body


def test_the_theme_never_breaks_inside_a_unit_of_a_block_line():
    css = CSS.read_text(encoding="utf-8")
    assert ".md-typeset .esp-row .esp-w,\n.md-typeset .esp-line .esp-w { white-space: nowrap; }" in css


# --- DETAIL 1 and 2: the lab session --------------------------------------------------------------

def _transcript(path):
    text = path.read_text(encoding="utf-8")
    assert text.count(TRANSCRIPT) == 1, path
    start = text.index(TRANSCRIPT)
    lines = text[start:].split("\n")
    indent = re.match(r"\s*", text[text.rindex("\n", 0, start) + 1:start]).group(0)
    body = []
    for line in lines[1:]:
        if line.strip() == "```":
            break
        body.append(line[len(indent):] if line.startswith(indent) else line)
    return "\n".join(body)


def test_the_lab_session_is_one_transcript_on_four_pages_with_no_copy_and_no_table():
    sessions = {p.name + str(p.parent.name): _transcript(p) for p in PAGES}
    assert len(set(sessions.values())) == 1, "the four transcripts differ"
    session = next(iter(sessions.values()))
    assert "$ probe uart send \"claim 5FA1-8FDF\"" in session
    assert "/________     physical-layer CLI" in session


def test_a_notab_block_has_no_table_row():
    h = _hook()
    code = ('<span class="gp">$ </span>probe uart read\n'
            '<span class="go">  \\             E S P I L O N</span>\n'
            '<span class="go">   \\            welcome board</span>\n')
    assert "esp-line--tab" in h.rewrite_block(code)[0]
    assert "esp-line--tab" not in h.rewrite_block(code, tables=False)[0]


# --- DETAIL 4 ----------------------------------------------------------------------------------

def test_one_colon_per_french_sentence_in_the_session_intro():
    text = (DOCS / "index.fr.md").read_text(encoding="utf-8")
    assert "La carte garde son état entre deux commandes, si bien que\n`status` voit" in text
    assert "deux commandes\u202f: `status`" not in text


# --- Your first target -------------------------------------------------------------------------

@pytest.mark.parametrize("page, heads", [
    ("first-target.md", ("## 2. Point `probe` at it", "## 4. Capture a bus to a pcap")),
    ("first-target.fr.md", ("## 2. Diriger `probe` vers elle", "## 4. Capturer un bus dans un pcap")),
])
def test_each_recording_is_the_first_thing_under_its_step(page, heads):
    text = (DOCS / "getting-started" / page).read_text(encoding="utf-8")
    for head, gif in zip(heads, ("toy-gatt@2x.gif", "can-capture@2x.gif")):
        after = text[text.index(head):].split("\n\n", 2)[1]
        assert after.startswith("![") and gif in after, (page, head, after[:80])


@pytest.mark.parametrize("page, title", [("first-target.md", "On an Espilon lab instead"),
                                         ("first-target.fr.md", "Sur un lab Espilon plutôt")])
def test_your_first_target_opens_on_the_lab_before_step_one(page, title):
    text = (DOCS / "getting-started" / page).read_text(encoding="utf-8")
    box = text.index(f'!!! lab "{title}"')
    assert box < text.index("## 1. ")
    assert "lab-probe-tutorial" in text[box:text.index("## 1. ")]


# --- the left navigation -------------------------------------------------------------------------

def test_the_navigation_links_are_near_white_on_the_board_and_ink_on_paper():
    css = CSS.read_text(encoding="utf-8")
    slate = css[css.index('[data-md-color-scheme="slate"] {'):]
    paper = css[css.index('[data-md-color-scheme="default"] {'):]
    assert re.search(r"--nav-ink: #eaeaee;", slate[:slate.index("}")])
    assert re.search(r"--nav-ink: #55555f;", paper[:paper.index("}")])
    link = re.search(r"\.md-sidebar--primary \.md-nav__link \{([^}]*)\}", css).group(1)
    assert "color: var(--nav-ink);" in link
    hover = re.search(r"\.md-sidebar--primary \.md-nav__link:hover,\s*"
                      r"\.md-sidebar--primary \.md-nav__link:focus-visible \{([^}]*)\}", css).group(1)
    assert "var(--cu-hover)" in hover
