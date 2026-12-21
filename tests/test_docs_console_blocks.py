"""The terminal blocks of the site: read as commands, copied as commands.

contrib/docs-site/hooks/console_blocks.py rewrites every command line of a console block from its
plain text (the command and the verb in the blue, options with their value kept together, comments
and the prompt muted) and makes each line a block, so that the theme's copy rule hands over the
commands only. This test refuses:

  - a hook whose view of `probe` (the global options that take a value, the verbs that have
    sub-verbs) differs from the client's argument parser: it would colour a value as the verb;
  - a rewritten line whose text is not the original line, character for character (the copy
    button and the search index read that text);
  - a command line the hook cannot split that it does not stop the build for (an unclosed quote,
    a backslash), rather than guess;
  - a theme without the copy rule that hides the prompt, the output and the output lines;
  - lines that run together in the search index (two lines read as one word), an `export NAME=`
    split in the middle on a narrow screen;
  - on a phone, a long output or text line that does not wrap, a table row that does (its
    alignment is its meaning), a usage synopsis with a copy button or without its hanging indent,
    and a block whose first line can run under the copy button without the strip kept for it.
"""

import argparse
import html
import importlib.util
import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
HOOK = ROOT / "contrib" / "docs-site" / "hooks" / "console_blocks.py"
CSS = ROOT / "docs" / "assets" / "brand" / "board.css"

mkdocs = pytest.importorskip("mkdocs", reason="the hook imports mkdocs; the docs CI job has it")


def _hook():
    spec = importlib.util.spec_from_file_location("console_blocks", HOOK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


H = _hook()


def _probe_parser():
    from espilon_probe import cli
    return cli.build_parser()


def _subparsers(parser):
    for a in parser._actions:
        if isinstance(a, argparse._SubParsersAction):
            return a
    return None


def test_the_hook_knows_the_global_options_that_take_a_value():
    parser = _probe_parser()
    expected = {opt for a in parser._actions if a.option_strings and a.nargs != 0
                and not isinstance(a, (argparse._HelpAction, argparse._VersionAction))
                for opt in a.option_strings if opt.startswith("--")}
    assert H.PROBE_GLOBAL_VALUE_OPTIONS == expected


def test_the_hook_knows_the_verbs_that_have_sub_verbs():
    sub = _subparsers(_probe_parser())
    expected = {name for name, p in sub.choices.items() if _subparsers(p) is not None}
    assert H.PROBE_GROUPS == expected


def _kinds(line):
    return [(k, t) for k, t in H.classify(H.split(line)) if k != "space"]


@pytest.mark.parametrize("line,expect", [
    ("probe info", [("cmd", "probe"), ("verb", "info")]),
    ("probe uart read -t 2", [("cmd", "probe"), ("verb", "uart"), ("verb", "read"), ("opt", "-t 2")]),
    ("probe --backend serial --target /dev/ttyUSB0 uart send help",
     [("cmd", "probe"), ("opt", "--backend serial"), ("opt", "--target /dev/ttyUSB0"),
      ("verb", "uart"), ("verb", "send"), ("plain", "help")]),
    ("probe --version", [("cmd", "probe"), ("opt", "--version")]),
    ("sudo systemctl restart 'probe-bridge@*'",
     [("cmd", "sudo"), ("cmd", "systemctl"), ("plain", "restart"), ("plain", "'probe-bridge@*'")]),
    ('tshark -r bus.pcap -Y "can.id == 0x0c0" | head -4',
     [("cmd", "tshark"), ("opt", "-r bus.pcap"), ("opt", '-Y "can.id == 0x0c0"'), ("plain", "|"),
      ("cmd", "head"), ("opt", "-4")]),
    ("probe gatt read 0x0003          # the door",
     [("cmd", "probe"), ("verb", "gatt"), ("verb", "read"), ("plain", "0x0003"),
      ("cmt", "# the door")]),
    (".venv/bin/probe demo", [("cmd", ".venv/bin/probe"), ("verb", "demo")]),
])
def test_a_command_line_is_read_as_a_reader_reads_it(line, expect):
    assert _kinds(line) == expect


@pytest.mark.parametrize("line", [
    "probe info",
    'probe --backend serial --target /dev/ttyUSB0 uart write "printenv"',
    "export ESP_PROBE=tcp://espilon.net:<port>",
    "probe esp burn-key key0 secure_boot_digest0 --data 0123 # a & b < c",
    "python3 -m venv x && source x/bin/activate",
])
def test_the_rewritten_line_is_the_line(line):
    out = H.render(line)
    assert html.unescape(re.sub(r"<[^>]+>", "", out)) == line


@pytest.mark.parametrize("line", ['probe uart send "help', "probe uart send a\\ b"])
def test_a_line_it_cannot_read_is_refused(line):
    with pytest.raises(ValueError):
        H.split(line)


def test_a_block_keeps_its_output_and_marks_each_line():
    code = ('<span class="gp">$ </span>probe<span class="w"> </span>scan\n'
            '<span class="go">id</span>\n\n<span class="go">0x100</span>\n')
    out, first_is_row = H.rewrite_block(code)
    assert out.count('class="esp-line esp-line--cmd"') == 1
    assert out.count('class="esp-line"') == 3
    assert not first_is_row
    assert '<span class="go">0x100</span>' in out
    # a newline between two lines, only inside the span the theme never shows: not drawn, not
    # copied, but the search index reads two lines, not one word
    assert out.count(H.NL) == 3 and "\n" not in out.replace(H.NL, "")


def _text(html_):
    return html.unescape(re.sub(r"<[^>]+>", "", html_))


def test_export_keeps_its_name_and_moves_its_value_as_a_whole():
    out = H.render("export ESP_PROBE=tcp://espilon.net:<port>")
    assert out.startswith('<span class="esp-keep"><span class="esp-cmd">export</span> ESP_PROBE=</span><wbr>'
                          '<span class="esp-opt">tcp://espilon.net:&lt;port&gt;</span>'), out
    assert _text(out) == "export ESP_PROBE=tcp://espilon.net:<port>"
    assert "esp-keep" not in H.render("export")                       # nothing to keep together
    assert "esp-keep" not in H.render("probe export ESP_PROBE=x")     # not the command


@pytest.mark.parametrize("lines,rows", [
    (["name            addr               rssi", "demo-door-lock  00:DE:00:00:00:01  -40"], {0, 1}),
    (["backend: virtual   protocol: ble   shape: transaction"], set()),          # one line: no table
    (["probe: 'sniff' is not supported", "probe: ATT error 0x02 (Read Not Permitted)"], set()),
    (["0       1     op", "2       2     flags", "", "an  unrelated  line"], {0, 1}),
    (["a  b", None, "c  d"], set()),                                             # a command between
    (["  boot: welcome board rev A", "  boot: console ready."], set()),          # indentation only
    (["  line      uart 115200 8N1", "  led       on"], {0, 1}),                 # indented table
])
def test_a_table_row_is_a_line_aligned_with_another(lines, rows):
    assert H.table_rows(lines) == rows


def test_a_text_block_becomes_rows_and_a_table_keeps_its_lines():
    out, first_is_row = H.rewrite_text("offset  size  field\n0       4     can_id\n\nbody: {&quot;t&quot;:1}\n")
    assert first_is_row
    assert out.count('class="esp-row esp-row--tab"') == 2 and out.count('class="esp-row"') == 2
    assert _text(out.replace(H.NL, "\n")) == 'offset  size  field\n0       4     can_id\n \nbody: {"t":1}'
    assert H.rewrite_text('<span class="k">a\nb</span>\n') is None            # a span across lines


def test_a_synopsis_may_break_after_a_comma_or_a_bar_and_keeps_its_text():
    # every word a unit (`--clear` never cut after its `--`), a choice list one unit per choice
    # with a break after each `,` or `|` glued to the next one
    syn = "probe esp {summary,burn-key,reboot} [--show | --clear] [--eol {cr|lf}] ..."
    out = H.rewrite_synopsis(syn)
    assert out.count("<wbr>") == 3 and _text(out) == syn
    assert ('<span class="esp-w">{summary,</span><wbr><span class="esp-w">burn-key,</span><wbr>'
            '<span class="esp-w">reboot}</span>') in out
    assert '<span class="esp-w">--clear]</span>' in out and '<span class="esp-w">{cr|</span><wbr>' in out


class _Page:
    class file:
        src_uri = "x.md"


def _blocks(md_html):
    return H.on_page_content(md_html, _Page, None, None)


def test_each_kind_of_block_gets_its_treatment():
    head = '<div class="{}highlight"><pre><span></span><code>'
    tail = "</code></pre></div>"
    console = head.format("language-console ") + '<span class="gp">$ </span>probe info\n' + tail
    text = head.format("language-text ") + "a long line of output\n" + tail
    table = head.format("language-text ") + "a  b\nc  d\n" + tail
    shell = head.format("language-powershell ") + '<span class="n">py</span> -m venv probe\n' + tail
    python = head.format("language-python ") + '<span class="n">x</span> = 1\n' + tail
    synopsis = head.format("language-text esp-synopsis no-copy ") + "probe use {a,b}\n" + tail
    out = _blocks(console + text + table + shell + python + synopsis)
    assert '<div class="language-console highlight">' in out and "esp-line--cmd" in out
    assert ('<div class="language-text highlight"><pre><span></span><code><span class="esp-row">'
            '<span class="esp-w">a</span> <span class="esp-w">long</span>') in out
    assert '<div class="language-text esp-scrolls highlight">' in out and "esp-row--tab" in out
    assert '<div class="language-powershell highlight"><pre><span></span><code><span class="esp-row">' in out
    assert ('<div class="language-python esp-scrolls highlight"><pre><span></span><code>'
            '<span class="n">x</span> = 1\n</code>') in out                     # code kept as it is
    assert ('<div class="language-text esp-synopsis no-copy highlight"><pre><span></span><code>'
            '<span class="esp-w">probe</span> <span class="esp-w">use</span> '
            '<span class="esp-w">{a,</span><wbr><span class="esp-w">b}</span>\n</code>') in out
    with pytest.raises(mkdocs.exceptions.PluginError):
        _blocks(head.format("language-text esp-synopsis no-copy ") + '<span class="x">y</span>' + tail)


def test_the_theme_wraps_lines_keeps_table_rows_and_frees_the_copy_button():
    css = CSS.read_text(encoding="utf-8")
    m = re.search(r"\.md-typeset \.esp-line,\s*\.md-typeset \.esp-row \{([^}]*)\}", css)
    assert m and "white-space: pre-wrap;" in m.group(1) and "text-indent: -2ch;" in m.group(1)
    m = re.search(r"\.md-typeset \.esp-line--tab,\s*\.md-typeset \.esp-row--tab \{([^}]*)\}", css)
    assert m and "white-space: pre;" in m.group(1)
    assert re.search(r"\.md-typeset \.esp-nl \{ display: none; \}", css)
    assert re.search(r"\.md-typeset \.esp-keep \{ white-space: nowrap; \}", css)
    m = re.search(r"\.md-typeset \.esp-synopsis pre > code \{([^}]*)\}", css)
    assert m and "white-space: pre-wrap;" in m.group(1) and "text-indent: -4ch;" in m.group(1)
    assert re.search(r"\.md-typeset \.esp-synopsis \.esp-w \{ white-space: nowrap; \}", css)
    phone = re.search(r"@media screen and \(max-width: 44\.984375em\) \{\s*"
                      r"\.md-typeset \.esp-scrolls:not\(\.no-copy\) pre > code \{ padding-top: [\d.]+rem; \}", css)
    assert phone, "no strip for the copy button on a block that scrolls on a phone"


def test_the_theme_copies_the_commands_only():
    css = CSS.read_text(encoding="utf-8")
    m = re.search(r"([^{}]*code\[data-md-copying\][^{}]*)\{\s*display:\s*none;\s*\}", css)
    assert m, "no copy rule"
    for part in (".gp", ".go", ".esp-line:not(.esp-line--cmd)"):
        assert part in m.group(1), part


# ---- tables: command chips wrap between words, cells carry their column's label --------------

TABLE = ("<thead>\n<tr>\n<th>Espressif tool</th>\n<th>With <code>probe</code></th>\n<th>Note</th>\n"
         "</tr>\n</thead>\n<tbody>\n<tr>\n<td><code>espefuse.py summary</code></td>\n"
         "<td><code>probe esp burn-key key0 x --data &lt;hex&gt;</code></td>\n<td></td>\n</tr>\n"
         "</tbody>")


def test_a_command_chip_wraps_between_words_and_keeps_an_option_with_its_value():
    out = H.chip("probe esp burn-key key0 x --data &lt;hex&gt;")
    assert '<span class="esp-w">--data &lt;hex&gt;</span>' in out
    assert re.sub(r"<[^>]+>", "", out) == "probe esp burn-key key0 x --data &lt;hex&gt;"
    assert re.sub(r"<[^>]+>", "", H.chip("a  b -x")) == "a  b -x"          # spacing kept


def test_a_table_gets_labels_empty_marks_and_wrapping_chips():
    out = H.rewrite_table(TABLE)
    assert 'data-label="Espressif tool"' in out and 'data-label="With probe"' in out
    assert '<td data-label="Note" class="esp-empty"></td>' in out
    assert out.count('<code class="esp-chip">') == 2
    assert re.sub(r"<[^>]+>", "", out) == re.sub(r"<[^>]+>", "", TABLE)    # the text is the text


def test_the_theme_wraps_command_chips_and_stacks_tables_on_a_phone():
    css = CSS.read_text(encoding="utf-8")
    assert re.search(r"td code\.esp-chip \{ white-space: normal; \}", css)
    assert re.search(r"td code \.esp-w \{ white-space: nowrap; \}", css)
    phone = css[css.index("on a phone each row stacks"):]
    assert "content: attr(data-label);" in phone and "td.esp-empty { display: none; }" in phone
