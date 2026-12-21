"""Every shell block a reader can copy pastes into a stock zsh.

zsh leaves INTERACTIVE_COMMENTS off by default: a `#` comment typed or pasted at its prompt is not a
comment but arguments, so `probe info   # what it is` runs `probe info '#' what it is` and fails
with a usage error. The site's copy button hands over the command lines as they are written, and
GitHub's and PyPI's copy the whole block. So no command line a reader can copy carries a comment,
trailing or alone: what a command does goes in the text around the block.

Scanned: the published pages (docs/, without the contributor notes in docs/design/, which the site
leaves out), the README (the PyPI page too), the other Markdown files at the root and under
conformance/ and contrib/ (they ship in the sdist). A block is copyable unless its fence says
`text` (or another non-shell language) or `no-copy`. In a `console` block only the `$ ` lines are
commands (the copy button drops the prompt and the output); in a `bash`, `sh`, `shell` or `zsh`
block, and in an unlabelled block outside docs/, every line is.
"""

import os
import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SHELL = {"bash", "sh", "shell", "zsh"}
FENCE = re.compile(r"^(?P<indent>\s*)(?P<fence>```+|~~~+)\s*(?P<lang>[\w+-]*)(?P<attrs>.*)$")


def sources():
    docs = [p for p in (ROOT / "docs").rglob("*.md") if "design" not in p.relative_to(ROOT / "docs").parts]
    rest = [p for p in ROOT.glob("*.md")]
    for sub in ("conformance", "contrib"):
        rest += list((ROOT / sub).rglob("*.md"))
    return [(p, True) for p in docs] + [(p, False) for p in rest]


def command_lines(text, in_docs):
    """(line number, command) for every line of a copyable shell block of `text`."""
    lines = text.splitlines()
    block = None
    for i, line in enumerate(lines, 1):
        m = FENCE.match(line)
        if block is None:
            if m:
                block = (m.group("fence"), m.group("lang"), m.group("attrs"), len(m.group("indent")))
            continue
        if line.strip().startswith(block[0]) and not line.strip().strip(block[0][0]):
            block = None
            continue
        _, lang, attrs, indent = block
        line = line[indent:] if line[:indent].isspace() else line.lstrip()   # inside an admonition
        if "no-copy" in attrs:
            continue
        if lang == "console":
            if line.startswith("$ "):
                yield i, line[2:]
        elif lang in SHELL or (lang == "" and not in_docs):
            if line.strip():
                yield i, line


def has_comment(command):
    """Whether a POSIX shell with comments on reads a comment in `command`: a `#` that starts a
    word, outside quotes (`a#b` is one word). A line with an unclosed quote counts as one too: it
    cannot paste cleanly either."""
    quote = None
    start = True                                # at the start of a word
    i = 0
    while i < len(command):
        c = command[i]
        if quote == "'":
            quote = None if c == "'" else quote
        elif quote == '"':
            if c == "\\":
                i += 1
            elif c == '"':
                quote = None
        elif c == "\\":
            i += 1
            start = False
        elif c in "'\"":
            quote, start = c, False
        elif c == "#" and start:
            return True
        else:
            start = c in " \t;&|()<>"
        i += 1
    return quote is not None


def test_the_scan_reads_the_blocks():
    found = sum(1 for p, d in sources() for _ in command_lines(p.read_text("utf-8"), d))
    assert found > 200, found


@pytest.mark.parametrize("command,comment", [
    ("probe info   # what it is", True),
    ("# a whole-line comment", True),
    ("probe uart send '#help'", False),
    ("probe uart send \"a # b\"", False),
    ("probe uart send a#b", False),
    ("echo 'unclosed", True),
])
def test_the_check_reads_a_comment_as_a_shell_does(command, comment):
    assert has_comment(command) is comment


def test_a_block_is_read_by_its_fence():
    text = ("```console\n$ probe info  # no\nprobe: out # fine\n```\n"
            "```text\nprobe x  # fine\n```\n"
            "```\nprobe y  # no outside docs\n```\n")
    assert [c for _, c in command_lines(text, in_docs=False) if has_comment(c)] == [
        "probe info  # no", "probe y  # no outside docs"]
    assert [c for _, c in command_lines(text, in_docs=True) if has_comment(c)] == [
        "probe info  # no"]


def test_no_copyable_command_line_carries_a_comment():
    bad = [f"{p.relative_to(ROOT)}:{n}: {c}" for p, d in sources()
           for n, c in command_lines(p.read_text("utf-8"), d) if has_comment(c)]
    assert not bad, "\n".join(bad)


# --- the whole block parses: a placeholder must not be shell syntax ---------------------------------

def blocks():
    """(file, first line number, [command lines]) for each copyable shell block."""
    out = []
    for p, in_docs in sources():
        current, start, last = [], None, None
        for n, c in command_lines(p.read_text("utf-8"), in_docs):
            if last is not None and n != last + 1 and current:
                out.append((p, start, current))
                current = []
            if not current:
                start = n
            current.append(c)
            last = n
        if current:
            out.append((p, start, current))
    return out


PLACEHOLDER = re.compile(r"<[A-Za-z][\w -]*>")


def test_no_copyable_command_holds_an_angle_bracket_placeholder():
    """`tcp://espilon.net:<port>` is a redirection to a shell: the whole pasted block failed to
    parse (`parse error near '\\n'`), `probe info` after it included. Placeholders are words in
    capitals (PORT, BRIDGE_HOST, ADDRESS), explained beside the block."""
    bad = [f"{p.relative_to(ROOT)}:{n}: {c}" for p, n, cmds in blocks() for c in cmds
           if PLACEHOLDER.search(c)]
    assert not bad, "\n".join(bad)


@pytest.mark.parametrize("shell", ["bash", "zsh"])
def test_every_copyable_block_parses_in_the_shell(shell):
    import shutil
    import subprocess
    exe = shutil.which(shell)
    if exe is None:
        if os.name == "nt":
            pytest.skip(f"{shell} is not on a Windows host; the blocks are checked on POSIX")
        if shell == "bash":
            pytest.fail("bash is needed to check the blocks")
        pytest.skip("zsh not installed (bash -n still runs)")
    found = blocks()
    assert len(found) > 60, len(found)
    bad = []
    for p, n, cmds in found:
        r = subprocess.run([exe, "-n"], input="\n".join(cmds) + "\n", text=True,
                           capture_output=True, timeout=30)
        if r.returncode:
            bad.append(f"{p.relative_to(ROOT)}:{n}: {r.stderr.strip()[:200]}")
    assert not bad, "\n".join(bad)


def test_the_parse_check_sees_a_placeholder_that_breaks_a_block():
    import shutil
    import subprocess
    assert PLACEHOLDER.search("probe --target <address> info")
    if shutil.which("bash") is None and os.name == "nt":
        pytest.skip("bash is not on a Windows host; the blocks are checked on POSIX")
    r = subprocess.run([shutil.which("bash"), "-n"], text=True, capture_output=True,
                       input="export ESP_PROBE=tcp://espilon.net:<port>\nprobe info\n")
    assert r.returncode != 0
    assert PLACEHOLDER.search("probe --target <address> info")
