"""The code blocks of the site: terminal blocks highlighted for reading and copied as commands only,
and every block readable on a phone.

Pygments' console lexer colours a shell line by bash's grammar: `read` in `probe uart read` comes
out as a bash builtin, a number in an argument in another colour, and nothing marks the command or
its verb. This hook rewrites every command line of a console block (a line that starts with the
`$ ` prompt span the lexer writes) from its plain text, with a small vocabulary:

  esp-cmd    the command: the first word, the word after `sudo`, `|`, `&&`, `||` or `;`
  esp-verb   for `probe`, its verb and, for a protocol group (`gatt`, `can`, ...), the sub-verb
  esp-opt    an option with its value (`--target can0`), kept on one line when the line wraps
  esp-cmt    a `#` comment
  gp         the prompt, as the lexer wrote it

everything else is plain text in the body colour; after `export`, the name and its `=` stay with
`export` and the value moves to the next line as a whole (`export ESP_PROBE=` is never split).
Each line becomes one block (`esp-line`): the theme wraps a long line with a hanging indent, and
the copy button, which reads the block's text with the prompt and the output lines hidden, gets one
command per line and nothing else. Output lines keep the lexer's `go` span.

Between two lines there is a newline in a span the theme never shows (`esp-nl`): it is not drawn
and not copied, but the search index, which reads the page's text, sees the two lines as two
(without it `probe info` and the first word of its output ran together into one word).

A plain text block (program output, a usage line, a frame layout) gets the same treatment, one
block per line (`esp-row`), so a long line wraps with a hanging indent on a phone instead of
running off the screen. A line whose alignment carries meaning stays one line and the block
scrolls: a row of a table, that is a line that starts a word after two spaces or more at the same
column as another line of its run (`esp-line--tab`, `esp-row--tab`). A usage synopsis of the CLI
reference (`esp-synopsis`, written by scripts/gen_cli_ref.py with `no-copy`: it is not a command
to run) wraps with a deeper hanging indent, between words or after a `,` or a `|` of a choice
list, never inside a word.
A highlighted block of a shell-like language (WRAP_LANGUAGES: PowerShell, a unit file, a
Dockerfile) is split into rows the same way, its colours kept, when no span of the highlighter
crosses a line. Highlighted code whose indentation is its meaning (Python) keeps its lines; on a
phone it scrolls, and the theme keeps a strip at its top for the copy button (`esp-scrolls`), as it
does for any block whose first line is a table row, so the button never sits on the text.

In a table, a code chip that holds spaces wraps between its words (an option keeps its value), and
every cell carries its column's label (`data-label`) for the phone layout, where the theme stacks
each row as label and value: a wide command table is never cut at the edge of the column.

It fails the build rather than guess: a command line it cannot split (an unclosed quote, a `\\`
continuation) stops mkdocs with the page and the line. PROBE_GLOBAL_VALUE_OPTIONS and PROBE_GROUPS
mirror the client's argument parser; tests/test_docs_console_blocks.py holds them equal to it.
"""

from __future__ import annotations

import html
import re

from mkdocs.exceptions import PluginError

# The options of `probe` that come before the verb and take a value, and the verbs that have
# sub-verbs (tests/test_docs_console_blocks.py compares both with espilon_probe.cli).
PROBE_GLOBAL_VALUE_OPTIONS = frozenset({"--backend", "--target", "--baud", "--spi-hz"})
PROBE_GROUPS = frozenset({"gatt", "can", "uart", "jtag", "spi", "i2c", "esp", "subghz"})
PREFIXES = frozenset({"sudo"})
SEPARATORS = frozenset({"|", "&&", "||", ";"})

BLOCK = re.compile(r'<div class="([\w -]*?)\bhighlight"><pre><span></span><code>(.*?)(</code></pre>)', re.S)
PROMPT = '<span class="gp">$ </span>'
TAG = re.compile(r"<[^>]+>")
NL = '<span class="esp-nl">\n</span>'
ASSIGN = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*=)(.+)$")
# A column: a word after two spaces or more that follow another word. Leading indentation is not a
# column: an indented paragraph of output (`  boot: ...`) wraps like any line; it used to count as
# a table and scroll on a phone.
COLUMN = re.compile(r"(?<=\S)  +(\S)")
# The highlighted languages whose long lines may wrap: nothing in them is aligned on purpose.
WRAP_LANGUAGES = frozenset({"powershell", "ini", "dockerfile"})


def split(line: str) -> list[tuple[str, str]]:
    """[(kind, text)] of a command line, kinds `space`, `word`, `cmt`; the texts join back to the
    line exactly. A quote is part of its word; `#` starts a comment at the start of a word."""
    out, i, n = [], 0, len(line)
    while i < n:
        if line[i].isspace():
            j = i
            while j < n and line[j].isspace():
                j += 1
            out.append(("space", line[i:j]))
            i = j
        elif line[i] == "#":
            out.append(("cmt", line[i:]))
            break
        else:
            j, quote = i, None
            while j < n and (quote or not line[j].isspace()):
                c = line[j]
                if quote:
                    if c == quote:
                        quote = None
                elif c in "\"'":
                    quote = c
                elif c == "\\":
                    raise ValueError("a backslash: continuation or escape")
                j += 1
            if quote:
                raise ValueError("an unclosed quote")
            out.append(("word", line[i:j]))
            i = j
    return out


def classify(tokens: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """The kinds of the vocabulary above, for the tokens of `split`."""
    out, expect_cmd, state, k = [], True, None, 0
    while k < len(tokens):
        kind, text = tokens[k]
        if kind != "word":
            out.append((kind, text))
            k += 1
            continue
        if text in SEPARATORS:
            out.append(("plain", text))
            expect_cmd, state = True, None
        elif expect_cmd:
            out.append(("cmd", text))
            expect_cmd = text in PREFIXES
            base = text.rsplit("/", 1)[-1]
            state = "probe" if base == "probe" else None
        elif text.startswith("-") and len(text) > 1:
            # an option and, when the next word is not an option, its value: one unit when wrapping
            value = (k + 2 < len(tokens) and tokens[k + 1][0] == "space"
                     and tokens[k + 2][0] == "word" and not tokens[k + 2][1].startswith("-")
                     and tokens[k + 2][1] not in SEPARATORS
                     and (state != "probe" or text in PROBE_GLOBAL_VALUE_OPTIONS))
            if value:
                out.append(("opt", text + tokens[k + 1][1] + tokens[k + 2][1]))
                k += 3
                continue
            out.append(("opt", text))
        elif state == "probe":
            out.append(("verb", text))
            state = "group" if text in PROBE_GROUPS else "args"
        elif state == "group":
            out.append(("verb", text))
            state = "args"
        else:
            out.append(("plain", text))
        k += 1
    return out


CLASSES = {"cmd": "esp-cmd", "verb": "esp-verb", "opt": "esp-opt", "cmt": "esp-cmt"}


def _span(kind: str, text: str) -> str:
    cls = CLASSES.get(kind)
    esc = html.escape(text, quote=False)
    return f'<span class="{cls}">{esc}</span>' if cls else esc


def render(line: str) -> str:
    kinds = classify(split(line))
    parts, k = [], 0
    while k < len(kinds):
        kind, text = kinds[k]
        assign = (kind == "cmd" and text == "export" and k + 2 < len(kinds)
                  and kinds[k + 1][0] == "space" and kinds[k + 2][0] == "plain"
                  and ASSIGN.match(kinds[k + 2][1]))
        if assign:
            # `export NAME=` kept whole, the value a unit of its own: a narrow column breaks the
            # line after the `=`, never inside the name
            name, value = assign.group(1), assign.group(2)
            parts.append(f'<span class="esp-keep">{_span("cmd", text)}{html.escape(kinds[k + 1][1])}'
                         f'{html.escape(name, quote=False)}</span><wbr>{_span("opt", value)}')
            k += 3
            continue
        parts.append(_span(kind, text))
        k += 1
    return "".join(parts)


def table_rows(lines: list[str]) -> set[int]:
    """The indices of the lines that are rows of a table: in a run of non-blank lines (None ends a
    run too), a line with a word that starts after two spaces or more at the same column as such a
    word of another line of the run."""
    rows, run = set(), []

    def close():
        cols = [{m.start(1) for m in COLUMN.finditer(lines[i])} for i in run]
        for a, i in enumerate(run):
            if any(cols[a] & cols[b] for b in range(len(run)) if b != a):
                rows.add(i)
        run.clear()
    for i, line in enumerate(lines):
        if line is None or not line.strip():
            close()
        else:
            run.append(i)
    close()
    return rows


def _lines(code: str) -> list[str]:
    lines = code.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def rewrite_block(code: str, tables: bool = True) -> tuple[str, bool]:
    """A terminal block: (its new inner HTML, whether its first line is a table row). `tables`
    False (the `esp-notab` class): no line is a table row, every line wraps; for a transcript whose
    aligned lines are a drawing, not columns (the lab's banner)."""
    lines = _lines(code)
    texts = [None if raw.startswith(PROMPT) else html.unescape(TAG.sub("", raw)) for raw in lines]
    rows = table_rows(texts) if tables else set()
    out = []
    for i, raw in enumerate(lines):
        if raw.startswith(PROMPT):
            text = html.unescape(TAG.sub("", raw[len(PROMPT):]))
            out.append(f'<span class="esp-line esp-line--cmd">{PROMPT}'
                       f'{keep_words_whole(render(text))}</span>')
        else:
            cls = "esp-line esp-line--tab" if i in rows else "esp-line"
            out.append(f'<span class="{cls}">{keep_words_whole(raw) or " "}</span>')
    return NL.join(out), 0 in rows


def _balanced(line: str) -> bool:
    depth = 0
    for tag in TAG.findall(line):
        depth += -1 if tag.startswith("</") else 0 if tag.endswith("/>") else 1
        if depth < 0:
            return False
    return depth == 0


# In a highlighted line that may wrap (WRAP_LANGUAGES), a string or a variable name up to
# NOWRAP_MAX characters is one unit (esp-w): `$env:ESP_PROBE="tcp://espilon.net:PORT"` on a phone
# breaks before the quoted value, never inside it to leave a lone `"` or `PORT"` on the next line.
UNIT_SPAN = re.compile(r'<span class="(nv|s|s1|s2)">([^<]*)</span>')


def _units(line: str) -> str:
    def unit(m):
        if len(html.unescape(m.group(2))) > NOWRAP_MAX:
            return m.group(0)
        return f'<span class="{m.group(1)} esp-w">{m.group(2)}</span>'
    return UNIT_SPAN.sub(unit, line)


def rewrite_text(code: str, units: bool = False) -> tuple[str, bool] | None:
    """A plain text block, or a highlighted one whose spans each close on their line: (one row per
    line, whether its first line is a table row); None when a span crosses a line. `units`: keep
    short strings and variable names whole (`_units`)."""
    lines = _lines(code)
    if not all(_balanced(line) for line in lines):
        return None
    if units:
        lines = [_units(line) for line in lines]
    rows = table_rows([html.unescape(TAG.sub("", line)) for line in lines])
    out = [f'<span class="esp-row{" esp-row--tab" if i in rows else ""}">'
           f'{keep_words_whole(line) or " "}</span>' for i, line in enumerate(lines)]
    return NL.join(out), 0 in rows


# Inside a block line that wraps, a browser breaks after a hyphen or a slash as well as at a space:
# `server: probe-` then `bridge/1.0.0rc3`, `[--` then `inject-hex HEX]`, a path cut in two. Each
# run of characters between two spaces is therefore one unit (esp-w, white-space: nowrap): a line
# wraps at its spaces only, and a word longer than the column makes the block scroll instead of
# being cut. The text, the copy and the search index are unchanged (only spans are added).
WORD_TOKEN = re.compile(r"(<[^>]+>)|(\s+)|([^<\s]+)")


def keep_words_whole(line: str) -> str:
    """`line` (block HTML) with each word, the characters between two spaces, kept whole. A word
    whose tags open and close inside it is wrapped as a whole (`-` and `ExecutionPolicy` in two
    spans of the highlighter); in a word a tag of the line crosses (an output span holding several
    words), each piece of text is wrapped on its own, and so in a highlighted assignment
    (`$env:ESP_PROBE="tcp://..."`), which may still break between its spans, before its value."""
    groups: list[list[tuple[str, str]]] = [[]]
    for m in WORD_TOKEN.finditer(line):
        tag, space, text = m.groups()
        if space is not None:
            groups.append([("space", space)])
            groups.append([])
        elif tag is not None:
            groups[-1].append(("tag", tag))
        else:
            groups[-1].append(("text", text))
    out = []
    for group in groups:
        if not group or group[0][0] == "space" or not any(k == "text" for k, _ in group):
            out.append("".join(v for _, v in group))
            continue
        text = "".join(v for k, v in group if k == "text")
        if (_balanced("".join(v for k, v in group if k == "tag")) and "=" not in text[:-1]
                and not _commas(text)):
            out.append('<span class="esp-w">' + "".join(v for _, v in group) + "</span>")
        else:
            pieces, prev = [], ""
            for k, v in group:
                unit = k == "text" and not ESP_W_OPEN.fullmatch(prev)    # already a unit
                if unit and _commas(html.unescape(v)):
                    pieces.append("<wbr>".join(f'<span class="esp-w">{x}</span>'
                                               for x in re.split(r"(?<=,)(?=.)", v)))
                else:
                    pieces.append(f'<span class="esp-w">{v}</span>' if unit else v)
                prev = v
            out.append("".join(pieces))
    return "".join(out)


def _commas(text: str) -> bool:
    """A word longer than NOWRAP_MAX with a comma in it (a JSON body, a list): it may break after
    each comma, never elsewhere, rather than make the block scroll on a wide screen."""
    return len(text) > NOWRAP_MAX and "," in text[:-1]


ESP_W_OPEN = re.compile(r'<span class="[^"]*\besp-w\b[^"]*">')


def rewrite_synopsis(code: str) -> str:
    """A usage line, the text unchanged: each word a unit that never breaks inside (`--clear` is
    not cut after its `--`), a choice list (`{cr,lf,crlf}`) a unit per choice, with a break allowed
    after each `,` and `|`."""
    def word(w: str) -> str:
        pieces = [x for x in re.split(r"(?<=[,|])(?=\S)", w) if x]
        return "<wbr>".join(f'<span class="esp-w">{x}</span>' for x in pieces)
    return re.sub(r"[^ \n]+", lambda m: word(m.group(0)), code)


TABLE = re.compile(r"<table>(.*?)</table>", re.S)
ROW = re.compile(r"<tr>(.*?)</tr>", re.S)
CELL = re.compile(r"<td(\s[^>]*)?>(.*?)</td>", re.S)
CHIP = re.compile(r"<code>([^<]*\s[^<]*)</code>")


def chip(text: str) -> str:
    """The inner HTML of a code chip that holds spaces, as units that wrap only between them: each
    word, or an option with its value (`--data <hex>`), stays whole. The text is unchanged."""
    words = text.split(" ")
    units, k = [], 0
    while k < len(words):
        w = words[k]
        if (w.startswith("-") and len(w) > 1 and k + 1 < len(words) and words[k + 1]
                and not words[k + 1].startswith("-")):
            units.append(w + " " + words[k + 1])
            k += 2
        else:
            units.append(w)
            k += 1
    return " ".join(f'<span class="esp-w">{u}</span>' if u else "" for u in units)


def rewrite_table(table: str) -> str:
    """A table whose code chips wrap between words, and whose cells carry the label of their
    column (data-label), which the theme shows above each cell when it stacks the rows on a phone.
    A cell with nothing in it is marked esp-empty, so a stacked row does not show an empty label."""
    head = re.search(r"<thead>(.*?)</thead>", table, re.S)
    labels = [html.escape(html.unescape(TAG.sub("", h)).strip())
              for h in re.findall(r"<th[^>]*>(.*?)</th>", head.group(1), re.S)] if head else []

    def row(m):
        cells = iter(range(10_000))

        def cell(c):
            i = next(cells)
            attrs, body = c.group(1) or "", c.group(2)
            if i < len(labels):
                attrs += f' data-label="{labels[i]}"'
            if not TAG.sub("", body).strip():
                attrs += ' class="esp-empty"'
            body = CHIP.sub(lambda k: f'<code class="esp-chip">{chip(k.group(1))}</code>', body)
            return f"<td{attrs}>{body}</td>"
        return "<tr>" + CELL.sub(cell, m.group(1)) + "</tr>"
    return ROW.sub(row, table)


# Inline code with no space (`--backend`, `probe-bridge`, `/dev/ttyUSB0`) is one token: a line
# must not break inside it, at its hyphen or its slash, where `--` then `backend` on the next line
# no longer reads as an option. Up to NOWRAP_MAX characters it gets `esp-nw` (white-space: nowrap
# in board.css); a longer one keeps the browser's breaks, so a long path cannot overflow a phone.
# Inline code with spaces wraps at its spaces as before. Code in blocks (<pre>) is left alone.
#
# In a table cell a column is only as narrow as its widest unbreakable word, and a token kept whole
# up to NOWRAP_MAX characters (`/tmp/espilon-probe-<uid>-locks`, `ESPILON_PROBE_BRIDGE_IDLE`) made
# the environment table wider than the column at 768 and 960 px. There a token longer than
# CELL_SPLIT_MIN characters that holds a `/` or a `_` may break after one, and only there: each
# piece is kept whole (esp-nw spans joined by <wbr>), so it never breaks at a hyphen either.
NOWRAP_MAX = 36
CELL_SPLIT_MIN = 16
INLINE_CODE = re.compile(r'<code(?: class="([^"]*)")?>([^<]*)</code>')
PRE_BLOCK = re.compile(r"(<pre\b.*?</pre>)", re.S)
CELL_BLOCK = re.compile(r"(<td\b.*?</td>)", re.S)


def _mark(m, in_cell: bool = False) -> str:
    classes, body = (m.group(1) or "").split(), m.group(2)
    text = html.unescape(body)
    if (not text or len(text) > NOWRAP_MAX or any(c.isspace() for c in text)
            or "esp-chip" in classes):
        return m.group(0)
    if in_cell and len(text) > CELL_SPLIT_MIN and ("/" in text or "_" in text):
        # The escaped body holds no `/` or `_` inside an entity, so it splits as the text does.
        pieces = [x for x in re.split(r"(?<=[/_])", body) if x]
        inner = "<wbr>".join(f'<span class="esp-nw">{x}</span>' for x in pieces)
        return f'<code class="{" ".join(classes + ["esp-wb"])}">{inner}</code>'
    if "esp-nw" in classes:          # marked in the page already (`{ .esp-nw }`): once is enough
        return m.group(0)
    return f'<code class="{" ".join(classes + ["esp-nw"])}">{body}</code>'


def _mark_outside_cells(part: str) -> str:
    cells = CELL_BLOCK.split(part)
    return "".join(INLINE_CODE.sub(lambda m: _mark(m, in_cell=bool(i % 2)), cell)
                   for i, cell in enumerate(cells))


def keep_inline_code_whole(content: str) -> str:
    parts = PRE_BLOCK.split(content)
    return "".join(part if i % 2 else _mark_outside_cells(part) for i, part in enumerate(parts))


def _open(classes: list[str]) -> str:
    return f'<div class="{" ".join(classes + ["highlight"])}"><pre><span></span><code>'


def on_page_content(content: str, page, config, files) -> str:
    def block(m):
        classes, code, end = m.group(1).split(), m.group(2), m.group(3)
        if "esp-synopsis" in classes:
            if TAG.search(code) or PROMPT in code:
                raise PluginError(f"console_blocks hook: {page.file.src_uri}: a usage synopsis "
                                  f"that is not plain text: {code[:200]!r}")
            return _open(classes) + rewrite_synopsis(code) + end
        if PROMPT in code:
            try:
                body, first_is_row = rewrite_block(code, tables="esp-notab" not in classes)
            except ValueError as e:
                raise PluginError(f"console_blocks hook: {page.file.src_uri}: cannot read a "
                                  f"command line ({e}): {code[:200]!r}") from None
        else:
            language = next((c[len("language-"):] for c in classes if c.startswith("language-")), "")
            rows = (rewrite_text(code, units=language in WRAP_LANGUAGES)
                    if not TAG.search(code) or language in WRAP_LANGUAGES else None)
            if rows is None:
                # highlighted code: Pygments' colours and lines stay as they are, the block scrolls
                return _open(classes + ["esp-scrolls"]) + code + end
            body, first_is_row = rows
        return _open(classes + (["esp-scrolls"] if first_is_row else [])) + body + end
    content = BLOCK.sub(block, content)
    content = TABLE.sub(lambda m: "<table>" + rewrite_table(m.group(1)) + "</table>", content)
    content = keep_inline_code_whole(content)
    # A list item that opens on inline code names a verb, an option or a field: the theme draws
    # that code as the term it is (esp-term).
    return re.sub(r"<li>(\s*<p>)?<code>", lambda m: f"<li>{m.group(1) or ''}<code class=\"esp-term\">",
                  content)
