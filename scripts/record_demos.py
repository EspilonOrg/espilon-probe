"""Record the documentation's terminal demos from their scripts: real probe output, never typed.

    python scripts/record_demos.py --agg PATH [--tshark PATH] [--only NAME]

Each demo is a script, `scripts/demos/<name>.demo`, versioned with the code:

    # title: what the demo shows (first line, also the GIF's alt text)
    # hold: 4                        seconds the last frame stays on screen (default 4)
    target: can_target               start espilon_probe.examples.can_target (or toy_target) first
    $ probe info                     a command, typed on screen then run for real
    pause 1.5                        a pause before the next command, in seconds

Every recording opens on the Espilon header, `scripts/demos/espilon-header.txt` (its first
HEADER_ART_COLS columns, the sigma, in the accent colour; the name in bold), then the demo. The script runs
the targets on their documented loopback ports, runs each `$` command in a fresh working directory
with a clean environment (`export X=Y` lines set the environment for the next commands; `$?` is
the status of the previous command), records the typing and the real output as an asciicast v2
file whose terminal is exactly as wide and as tall as what the run printed (plus a margin), and
renders it to `docs/assets/demos/<name>.gif` with agg (asciinema's GIF renderer, a
static binary), then again at twice the font size to `<name>@2x.gif`. `python` and `probe` are
the interpreter running this script and the package of this checkout; `tshark` is the one given
with --tshark, if any.

Before anything is written, every output is checked for what a public page must not show: the
home directory, the user name, a MAC address, a /dev/serial/by-id name. A hit stops the script.
The comment extension agg writes in each GIF is removed, its finished screen is put first
(scripts/gif_still.py: the still a page shows is the whole session, never a bare prompt), and its
loop is bounded: a recording plays PLAYS times, then holds its last frame (agg writes "forever", and an animation that never
stops cannot be paused). The GIFs then go through the image manifest (docs/MANIFEST.tsv) like every
other image.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import pathlib
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unicodedata

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
from gif_still import still_first  # noqa: E402
SOURCES = ROOT / "scripts" / "demos"
OUT = ROOT / "docs" / "assets" / "demos"
COLS = 104                                         # the width the commands run at ($COLUMNS)
MIN_COLS = 40                                      # the narrowest terminal a recording gets
MARGIN_COLS = 2                                    # empty columns right of the longest line
TARGETS = {"toy_target": 41000, "can_target": 41001}
PROMPT = "\x1b[34m$\x1b[0m "                   # the accent colour, palette slot 4
# The Board palette of the Espilon sites: background, foreground, then the 8 base colours.
THEME = "0b0d12,eaeaee,11141b,ff3b5c,3ad07f,ffb020,0099ff,9898a8,33adff,eaeaee"
TYPE_DELAY = 0.035
FONT_SIZE = 15
LINE_HEIGHT = 1.4                                  # 21 px at 1x, 42 px at 2x: the 2x is exactly 2x
SCALES = ((1, ""), (2, "@2x"))                     # <name>.gif and <name>@2x.gif
PLAYS = 3                                          # each recording plays 3 times, then holds still
LOOP_APP = b"NETSCAPE2.0"
HEADER = SOURCES / "espilon-header.txt"
HEADER_ART_COLS = 11
MAC = re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{2}([:-])(?:[0-9A-Fa-f]{2}\1){4}[0-9A-Fa-f]{2}"
                 r"(?![0-9A-Fa-f])")
ALLOWED_MACS = {"00:DE:00:00:00:01"}               # the toy lock's synthetic address


def parse(path: pathlib.Path) -> dict:
    demo = {"name": path.stem, "title": "", "hold": 4.0, "targets": [], "steps": []}
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        if line.startswith("# title:"):
            demo["title"] = line.split(":", 1)[1].strip()
        elif line.startswith("# rows:"):
            raise SystemExit(f"{path}:{n}: the height is measured from the run, drop `# rows:`")
        elif line.startswith("# hold:"):
            demo["hold"] = float(line.split(":", 1)[1])
        elif line.startswith("#"):
            continue
        elif line.startswith("target:"):
            name = line.split(":", 1)[1].strip()
            if name not in TARGETS:
                raise SystemExit(f"{path}:{n}: unknown target {name!r}")
            demo["targets"].append(name)
        elif line.startswith("$ "):
            if line[2:].lstrip().startswith("#"):
                # typed at the prompt, a comment is what a reader copies into a shell where it is
                # not one (zsh): a demo says what it does in its title and its page
                raise SystemExit(f"{path}:{n}: a comment typed at the prompt: {line!r}")
            demo["steps"].append(("cmd", line[2:]))
        elif line.startswith("pause "):
            demo["steps"].append(("pause", float(line.split()[1])))
        else:
            raise SystemExit(f"{path}:{n}: cannot read {line!r}")
    if not demo["title"] or not demo["steps"]:
        raise SystemExit(f"{path}: a demo needs a title and at least one command")
    return demo


def _port_taken(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def _wait_port(port: int, proc: subprocess.Popen, timeout: float = 10.0) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if proc.poll() is not None:
            raise SystemExit(f"the target for 127.0.0.1:{port} exited with {proc.returncode}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return
        except OSError:
            time.sleep(0.1)
    raise SystemExit(f"nothing listens on 127.0.0.1:{port}")


def _leaks(text: str) -> list[str]:
    home, user = str(pathlib.Path.home()), getpass.getuser()
    found = [m.group(0) for m in MAC.finditer(text) if m.group(0).upper() not in ALLOWED_MACS]
    if home in text:
        found.append("the home directory")
    if re.search(rf"\b{re.escape(user)}\b", text):
        found.append("the user name")
    if "by-id/usb-" in text:
        found.append("a /dev/serial/by-id name")
    return found


def header() -> str:
    """The Espilon header as terminal output: the art in the accent colour, the words in bold."""
    lines = HEADER.read_text(encoding="utf-8").rstrip("\n").split("\n")
    if len(lines) > 8 or max(len(l) for l in lines) > COLS:
        raise SystemExit(f"{HEADER.name}: at most 8 lines of at most {COLS} columns")
    out = []
    for line in lines:
        art, words = line[:HEADER_ART_COLS], line[HEADER_ART_COLS:]
        if words and "ESPILON" in words:
            words = f"\x1b[1m{words}\x1b[0m"
        out.append(f"\x1b[34m{art}\x1b[0m" + words)
    return "\r\n".join(out) + "\r\n\r\n"


def record(demo: dict, tshark: str | None, work: pathlib.Path) -> list:
    """Run the demo for real; return the asciicast events [(t, data)]."""
    bindir = work / "bin"
    bindir.mkdir()
    (bindir / "python").symlink_to(sys.executable)
    (bindir / "probe").write_text(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} -c "
                                  "'import sys; from espilon_probe.cli import main; "
                                  "sys.exit(main(sys.argv[1:]))' \"$@\"\n")
    (bindir / "probe-bridge").write_text(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} -m "
                                         "espilon_probe.bridges \"$@\"\n")
    if tshark:
        (bindir / "tshark").write_text(f"#!/bin/sh\nexec {shlex.quote(tshark)} \"$@\" 2>/dev/null\n")
    for f in bindir.iterdir():
        if not f.is_symlink():
            f.chmod(0o755)
    cwd = work / "demo"
    cwd.mkdir()
    env = {"PATH": f"{bindir}:/usr/bin:/bin", "HOME": str(cwd), "XDG_CONFIG_HOME": str(cwd / ".config"),
           "ESPILON_PROBE_RUNTIME": str(work / "run"), "PYTHONPATH": str(ROOT / "src"),
           "LANG": "C.UTF-8", "COLUMNS": str(COLS), "TERM": "xterm-256color"}
    if os.environ.get("LD_LIBRARY_PATH"):
        env["LD_LIBRARY_PATH"] = os.environ["LD_LIBRARY_PATH"]
    procs = []
    try:
        for name in demo["targets"]:
            port = TARGETS[name]
            if _port_taken(port):
                # Something else already answers there: recording it would show its state, not a
                # fresh target's. Stop rather than record a demo of an unknown process.
                raise SystemExit(f"127.0.0.1:{port} is already in use: stop what listens there")
            procs.append(subprocess.Popen(
                [sys.executable, "-m", f"espilon_probe.examples.{name}", "--listen",
                 f"127.0.0.1:{port}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                env={**env, "PYTHONPATH": str(ROOT / "src")}))
            _wait_port(port, procs[-1])
        # The header and the prompt are on screen from time 0: the first frame is the still image
        # a page shows before the GIF plays, with reduced motion and in previews, so never blank.
        events, t, status = [(0.0, header() + PROMPT)], 1.5, 0
        for kind, value in demo["steps"]:
            if kind == "pause":
                t += value
                continue
            for ch in value:
                t += TYPE_DELAY
                events.append((t, ch))
            t += 0.4
            events.append((t, "\r\n"))
            if value.startswith("export "):
                key, _, val = value[len("export "):].partition("=")
                env[key] = val
                status = 0
                out = ""
            else:
                started = time.monotonic()
                r = subprocess.run(["bash", "-c", f"(exit {status}); {value}"], cwd=cwd, env=env,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                   timeout=120)
                status, out = r.returncode, r.stdout
                t += max(0.3, min(time.monotonic() - started, 3.0))
            leaks = _leaks(out)
            if leaks:
                raise SystemExit(f"{demo['name']}: `{value}` printed {leaks}: refusing to record")
            out = wrap_output(out)
            if out:
                events.append((t, out.replace("\n", "\r\n")))
            t += 1.0
            events.append((t, PROMPT))
        events.append((t + 2.5, ""))
        return events
    finally:
        for p in procs:
            p.terminate()
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()


def wrap_output(out: str, cols: int = COLS) -> str:
    """An output line longer than the terminal, folded at a space before it is recorded: the
    terminal would cut it at column `cols`, in the middle of a word (`slack 1s` then `)` alone).
    The folded part lines up under the last column the line's first half starts (`PASS  name
    message`: under the message), else under the line's indent plus two columns. A single word
    longer than the line stops the script: it could only be cut, and a cut word is what this
    avoids."""
    import textwrap
    lines = []
    for line in out.split("\n"):
        if len(line) <= cols:
            lines.append(line)
            continue
        columns = [m for m in re.finditer(r"  +(?=\S)", line) if m.end() <= cols // 2]
        hang = columns[-1].end() if columns else len(line) - len(line.lstrip(" ")) + 2
        parts = textwrap.wrap(line, width=cols, subsequent_indent=" " * hang,
                              break_long_words=False, break_on_hyphens=False)
        if any(len(part) > cols for part in parts):
            raise SystemExit(f"a word longer than {cols} columns: {line[:80]!r}...")
        lines.extend(parts)
    return "\n".join(lines)


def strip_gif_comments(data: bytes) -> bytes:
    """The GIF without its comment extensions (agg's encoder signs each file in one).

    The block structure is walked to the trailer; anything this walk cannot read stops the script,
    and tests/test_docs_images_manifest.py walks the result again.
    """
    if data[:6] not in (b"GIF87a", b"GIF89a") or len(data) < 13:
        raise SystemExit("agg did not write a GIF")

    def skip_sub_blocks(i: int) -> int:
        while data[i]:
            i += 1 + data[i]
        return i + 1

    flags, i = data[10], 13
    if flags & 0x80:
        i += 3 * (2 << (flags & 7))
    out = bytearray(data[:i])
    try:
        while data[i] != 0x3B:
            start = i
            if data[i] == 0x2C:
                flags, i = data[i + 9], i + 10
                if flags & 0x80:
                    i += 3 * (2 << (flags & 7))
                i = skip_sub_blocks(i + 1)
            elif data[i] == 0x21:
                i = skip_sub_blocks(i + 2)
                if data[start + 1] == 0xFE:
                    continue
            else:
                raise SystemExit(f"unknown GIF block 0x{data[i]:02x} at {i}")
            out += data[start:i]
    except IndexError:
        raise SystemExit("truncated GIF") from None
    if i + 1 != len(data):
        raise SystemExit("bytes after the GIF trailer")
    return bytes(out + b";")


def set_loop_count(data: bytes, plays: int = PLAYS) -> bytes:
    """The GIF with its animation loop bounded: played `plays` times in all, then its last frame
    stays on screen.

    The NETSCAPE2.0 application extension holds the number of repeats AFTER the first play, 0
    meaning forever, so `plays` is written as plays - 1 (measured in Chromium: a count of 2 plays
    three times and stops on the last frame). The block structure is walked to the trailer; a GIF
    without that extension, with two of them, with one this walk cannot read, or anything else it
    cannot read stops the script: a loop left at forever must not pass for a bounded one.
    """
    if not 2 <= plays <= 0x10000:
        raise SystemExit(f"plays must be 2 to 65536, not {plays}")
    if data[:6] not in (b"GIF87a", b"GIF89a") or len(data) < 13:
        raise SystemExit("not a GIF")

    def skip_sub_blocks(i: int) -> int:
        while data[i]:
            i += 1 + data[i]
        return i + 1

    flags, i = data[10], 13
    if flags & 0x80:
        i += 3 * (2 << (flags & 7))
    found = []
    try:
        while data[i] != 0x3B:
            if data[i] == 0x2C:
                flags, i = data[i + 9], i + 10
                if flags & 0x80:
                    i += 3 * (2 << (flags & 7))
                i = skip_sub_blocks(i + 1)
            elif data[i] == 0x21:
                if data[i + 1] == 0xFF and data[i + 2] == 11 and data[i + 3:i + 14] == LOOP_APP:
                    if data[i + 14:i + 16] != b"\x03\x01" or data[i + 18] != 0:
                        raise SystemExit(f"a loop extension this script cannot read at {i}")
                    found.append(i + 16)
                i = skip_sub_blocks(i + 2)
            else:
                raise SystemExit(f"unknown GIF block 0x{data[i]:02x} at {i}")
    except IndexError:
        raise SystemExit("truncated GIF") from None
    if i + 1 != len(data):
        raise SystemExit("bytes after the GIF trailer")
    if len(found) != 1:
        raise SystemExit(f"{len(found)} loop extensions: expected exactly one")
    at = found[0]
    return data[:at] + (plays - 1).to_bytes(2, "little") + data[at + 2:]


def screen_lines(events: list) -> list[str]:
    """The lines the recording prints, as they stand on the screen (colours removed).

    A line is measured one column per character, so anything whose width this cannot know stops
    the script: a tab, an escape sequence other than a colour, a wide (East Asian) or a combining
    character. A recording whose size is guessed is worse than none."""
    text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", "".join(data for _, data in events))
    if "\t" in text or "\x1b" in text:
        raise SystemExit("an output carries a tab or an escape sequence: "
                         "its size cannot be measured")
    lines = text.split("\r\n")
    for ch in set("".join(lines)):
        if (unicodedata.category(ch) == "Cc" or unicodedata.combining(ch)
                or unicodedata.east_asian_width(ch) in ("W", "F")):
            raise SystemExit(f"an output carries {ch!r}, whose width on screen is not one column: "
                             "its size cannot be measured")
    return lines


def used_cols(events: list) -> int:
    """The terminal width: the longest line plus MARGIN_COLS, between MIN_COLS and COLS. An output
    is folded at a space to COLS before it is recorded (`wrap_output`), so the cap never cuts a
    word."""
    longest = max(len(line) for line in screen_lines(events))
    return max(MIN_COLS, min(COLS, longest + MARGIN_COLS))


def used_rows(events: list, cols: int = COLS) -> int:
    """The screen lines the recording fills: every line of output, wrapped at `cols` columns."""
    return sum(max(1, -(-len(line) // cols)) for line in screen_lines(events))


def write_cast(demo: dict, events: list, path: pathlib.Path) -> None:
    # The terminal is as wide as the longest line plus a margin, and as tall as the demo plus one
    # line: no empty band right of the text or under the end.
    cols = used_cols(events)
    header = {"version": 2, "width": cols, "height": used_rows(events, cols) + 1,
              "title": demo["title"],
              "env": {"TERM": "xterm-256color", "SHELL": "/bin/bash"}}
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(header) + "\n")
        for t, data in events:
            fh.write(json.dumps([round(t, 3), "o", data]) + "\n")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Record the documentation's terminal demos.")
    ap.add_argument("--agg", required=True, help="the agg binary (asciinema GIF renderer)")
    ap.add_argument("--tshark", help="a tshark binary, for the demos that read a capture")
    ap.add_argument("--font-dir", help="a directory holding IBM Plex Mono")
    ap.add_argument("--only", action="append", help="record this demo only (repeatable)")
    args = ap.parse_args(argv)
    OUT.mkdir(parents=True, exist_ok=True)
    for src in sorted(SOURCES.glob("*.demo")):
        if args.only and src.stem not in args.only:
            continue
        demo = parse(src)
        with tempfile.TemporaryDirectory(prefix="probe-demo-") as tmp:
            work = pathlib.Path(tmp)
            if any("tshark" in v for k, v in demo["steps"] if k == "cmd") and not args.tshark:
                raise SystemExit(f"{src.name} reads a capture with tshark: pass --tshark")
            events = record(demo, args.tshark, work)
            cast = work / f"{demo['name']}.cast"
            write_cast(demo, events, cast)
            # The same run rendered twice: 1x for the pages, and 2x with a font twice as large
            # (real pixels, not resampled) for a wide or HiDPI display.
            for scale, suffix in SCALES:
                gif = OUT / f"{demo['name']}{suffix}.gif"
                cmd = [args.agg, "--theme", THEME, "--font-family", "IBM Plex Mono,DejaVu Sans Mono",
                       "--font-size", str(FONT_SIZE * scale), "--line-height", str(LINE_HEIGHT),
                       "--idle-time-limit", "3", "--last-frame-duration", str(demo["hold"]),
                       "--fps-cap", "15", str(cast), str(gif)]
                if args.font_dir:
                    cmd[1:1] = ["--font-dir", args.font_dir]
                subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                # The finished screen first, so the still a page or a preview shows is never the
                # bare header and prompt (scripts/gif_still.py).
                gif.write_bytes(still_first(set_loop_count(strip_gif_comments(gif.read_bytes()))))
                print(f"{gif.relative_to(ROOT)}  {gif.stat().st_size} bytes  {demo['title']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
