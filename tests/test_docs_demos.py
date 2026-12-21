"""Every terminal recording the documentation shows is a real run of a versioned script.

The GIFs under docs/assets/demos/ are rendered by scripts/record_demos.py from
scripts/demos/<name>.demo, never typed by hand. This test refuses:

  - a page (docs/**/*.md or README.md) showing a GIF that is not one of the recordings, a recording
    that is not there, or one without alt text; on an English page and in the README the alt text
    is the demo's title;
  - a page showing a recording other than as its 2x rendering at the width of the 1x one (sharp
    on a HiDPI screen, same layout), or naming a GIF in a form this test does not read;
  - a README image that is not the absolute raw URL of a recording on main (PyPI cannot follow a
    relative one);
  - a recording with no script, a script with no recording, or a recording no page shows;
  - in a git checkout, a recording, its script or the recorder not tracked by git (an sdist has no
    git: there the files must exist, and they come from a tracked tree);
  - a script that reaches anything but the loopback example targets, or that passes
    --allow-remote or a real backend;
  - a recorder whose identifier check or GIF comment stripping lets something through;
  - a recording that loops forever (it cannot be paused: each one plays a bounded number of times,
    then holds its last frame), or a loop bound the recorder writes without reading the file.
"""

import importlib.util
import pathlib
import re
import shutil
import struct
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
DEMOS = DOCS / "assets" / "demos"
SOURCES = ROOT / "scripts" / "demos"
RECORDER = ROOT / "scripts" / "record_demos.py"
RAW = "https://raw.githubusercontent.com/EspilonOrg/espilon-probe/main/docs/assets/demos/"
# A GIF in Markdown, with its optional attr_list block, or as an HTML tag (the README: GitHub and
# PyPI drop an attr_list).
IMAGE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+\.gif)\)(?:\{([^}]*)\})?")
TAG = re.compile(r"<img\b([^>]*)>")
ATTR = re.compile(r'([\w-]+)="([^"]*)"')


def _recorder():
    spec = importlib.util.spec_from_file_location("record_demos", RECORDER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


REC = _recorder()


def _pages():
    return sorted(DOCS.rglob("*.md")) + [ROOT / "README.md"]


def images(text):
    """[(alt text, target, {attribute: value})] of every GIF a page shows."""
    out = [(alt, target, dict(ATTR.findall(attrs))) for alt, target, attrs in IMAGE.findall(text)]
    for tag in TAG.findall(text):
        attrs = dict(ATTR.findall(tag))
        if attrs.get("src", "").endswith(".gif"):
            out.append((attrs.get("alt", ""), attrs["src"], attrs))
    return out


def shown():
    """[(page, alt text, file shown or None when it is not a recording, {attribute: value})]"""
    out = []
    for page in _pages():
        text = page.read_text(encoding="utf-8")
        found = images(text)
        # Every ".gif" on the page is one read above: a GIF shown some other way fails here.
        assert len(found) == len(re.findall(r"\.gif\b", text)), (
            f"{page.relative_to(ROOT)}: a GIF named in a form this test does not read")
        for alt, target, attrs in found:
            if page.name == "README.md":
                name = target[len(RAW):] if target.startswith(RAW) else None
            else:
                resolved = (page.parent / target).resolve()
                name = resolved.name if resolved.parent == DEMOS.resolve() else None
            out.append((page, alt, name, attrs))
    return out


def recording(name):
    """The recording a shown file is a rendering of: probe-demo@2x.gif -> probe-demo."""
    return name[:-len(".gif")].removesuffix("@2x")


def _titles():
    return {src.stem: REC.parse(src)["title"] for src in SOURCES.glob("*.demo")}


def test_every_shown_gif_is_a_recording_that_exists_with_alt_text():
    found = shown()
    assert found, "no recording shown: the pattern is broken"
    titles = _titles()
    for page, alt, name, _ in found:
        rel = page.relative_to(ROOT)
        assert name, f"{rel}: a GIF that is not under docs/assets/demos/ (or not {RAW})"
        assert (DEMOS / name).is_file(), f"{rel}: {name} is not in docs/assets/demos/"
        assert alt.strip(), f"{rel}: {name} has no alt text"
        if not page.name.endswith(".fr.md"):
            assert alt == titles.get(recording(name)), f"{rel}: alt text of {name} is not its title"


def test_every_page_shows_the_2x_rendering_at_the_width_of_the_1x():
    found = [(page, name, attrs) for page, _, name, attrs in shown() if name]
    assert found, "no recording shown: the pattern is broken"
    for page, name, attrs in found:
        rel = page.relative_to(ROOT)
        one = DEMOS / f"{recording(name)}.gif"
        width = struct.unpack("<HH", one.read_bytes()[6:10])[0]
        assert name == f"{recording(name)}@2x.gif", f"{rel}: {name} is not the 2x rendering"
        assert attrs.get("width") == str(width), (
            f"{rel}: {name} shown at width {attrs.get('width')!r}, the 1x is {width}")


@pytest.mark.parametrize("text,expect", [
    ('![t](a/x.gif){ width="918" }', [("t", "a/x.gif", {"width": "918"})]),
    ("![t](a/x.gif)", [("t", "a/x.gif", {})]),
    ('<img src="https://h/x@2x.gif" width="918" alt="t"/>',
     [("t", "https://h/x@2x.gif", {"src": "https://h/x@2x.gif", "width": "918", "alt": "t"})]),
    ('<img src="https://h/banner.png" width="100%" alt="b"/>', []),
])
def test_the_image_reader_reads_both_forms(text, expect):
    assert images(text) == expect


def test_recordings_scripts_and_pages_match_one_to_one():
    gifs = {p.stem for p in DEMOS.glob("*.gif") if not p.stem.endswith("@2x")}
    scripts = {p.stem for p in SOURCES.glob("*.demo")}
    used = {recording(name) for _, _, name, _ in shown() if name}
    assert gifs, "no recording"
    assert gifs == scripts, (f"recording without script {gifs - scripts}, "
                             f"script without recording {scripts - gifs}")
    assert gifs == used, f"recorded but shown on no page: {gifs - used}"


def test_every_recording_has_a_2x_rendering_exactly_twice_its_size():
    ones = sorted(p for p in DEMOS.glob("*.gif") if not p.stem.endswith("@2x"))
    twos = {p.name for p in DEMOS.glob("*@2x.gif")}
    assert ones and twos == {f"{p.stem}@2x.gif" for p in ones}, twos
    for one in ones:
        w, h = struct.unpack("<HH", one.read_bytes()[6:10])
        w2, h2 = struct.unpack("<HH", (DEMOS / f"{one.stem}@2x.gif").read_bytes()[6:10])
        assert (w2, h2) == (2 * w, 2 * h), (one.name, (w, h), (w2, h2))


def test_the_readme_shows_at_most_two_recordings_by_absolute_url():
    readme = [(alt, name) for page, alt, name, _ in shown() if page.name == "README.md"]
    assert 1 <= len(readme) <= 2, readme
    assert all(name for _, name in readme)
    assert all((DEMOS / name).stat().st_size < 1_000_000 for _, name in readme)


@pytest.mark.skipif(not (ROOT / ".git").exists() or not shutil.which("git"),
                    reason="not a git checkout (an sdist): existence is checked above")
def test_the_scripts_and_recordings_are_tracked_by_git():
    files = [RECORDER, REC.HEADER] + sorted(SOURCES.glob("*.demo")) + sorted(DEMOS.glob("*.gif"))
    for f in files:
        r = subprocess.run(["git", "ls-files", "--error-unmatch", str(f.relative_to(ROOT))],
                           cwd=ROOT, capture_output=True)
        assert r.returncode == 0, f"{f.relative_to(ROOT)} is not tracked by git"


def test_the_scripts_drive_only_the_loopback_example_targets():
    ports = set(REC.TARGETS.values())
    for src in sorted(SOURCES.glob("*.demo")):
        demo = REC.parse(src)
        for kind, cmd in demo["steps"]:
            if kind != "cmd" or cmd.startswith("#"):
                continue
            assert "--allow-remote" not in cmd, f"{src.name}: {cmd}"
            for host, port in re.findall(r"tcp://([^:/\s]+):(\d+)", cmd):
                assert host == "127.0.0.1" and int(port) in ports, f"{src.name}: {cmd}"
            backend = re.search(r"--backend[ =](\S+)", cmd)
            assert not backend or backend.group(1) == "virtual", f"{src.name}: {cmd}"


@pytest.mark.parametrize("text,expect", [
    ("a board at 02:00:00:aa:bb:01", "02:00:00:aa:bb:01"),
    ("lladdr 02-00-5E-10-00-01 seen", "02-00-5E-10-00-01"),
    ("/dev/serial/by-id/usb-Vendor_Serial_0001-if00", "a /dev/serial/by-id name"),
    (f"wrote {pathlib.Path.home()}/x.pcap", "the home directory"),
])
def test_the_recorder_refuses_an_identifier(text, expect):
    assert expect in REC._leaks(text)


def test_the_recorder_refuses_the_user_name_and_accepts_the_toy_address():
    assert "the user name" in REC._leaks(f"owner: {REC.getpass.getuser()}")
    assert REC._leaks("demo-door-lock  00:DE:00:00:00:01  -40") == []


def _gif(*blocks, trailer=b";"):
    return b"GIF89a" + struct.pack("<HHBBB", 1, 1, 0, 0, 0) + b"".join(blocks) + trailer


IMG = b"," + struct.pack("<HHHHB", 0, 0, 1, 1, 0) + b"\x02\x02\x44\x01\x00"
COMMENT = b"!\xfe\x07gif.ski\x00"


def test_the_recorder_strips_every_comment_and_keeps_the_rest():
    assert REC.strip_gif_comments(_gif(COMMENT, IMG, COMMENT, IMG)) == _gif(IMG, IMG)


@pytest.mark.parametrize("gif", [
    _gif(COMMENT, IMG[:-1], trailer=b""),           # truncated image data
    _gif(IMG, trailer=b";tail"),                     # bytes after the trailer
    _gif(b"\x00", IMG),                              # unknown block
    b"GIF90a" + _gif(IMG)[6:],
])
def test_the_recorder_refuses_a_gif_it_cannot_walk(gif):
    with pytest.raises(SystemExit):
        REC.strip_gif_comments(gif)


LOOP = b"!\xff\x0bNETSCAPE2.0\x03\x01\x00\x00\x00"         # agg's: repeat forever


def _loop_counts(data):
    """The repeat count of every NETSCAPE2.0 loop extension of a GIF (read by its own pattern, not
    by the recorder's walk)."""
    return [struct.unpack("<H", data[i + 16:i + 18])[0]
            for i in (m.start() for m in re.finditer(re.escape(b"!\xff\x0bNETSCAPE2.0\x03\x01"), data))]


@pytest.mark.parametrize("gif", sorted(p.name for p in DEMOS.glob("*.gif")))
def test_every_recording_plays_a_bounded_number_of_times(gif):
    # A count of N repeats after the first play (0 is forever): PLAYS plays in all, then the
    # browser holds the last frame. Measured in Chromium: 2 plays three times and stops.
    data = (DEMOS / gif).read_bytes()
    assert REC.PLAYS == 3
    assert _loop_counts(data) == [REC.PLAYS - 1], (gif, _loop_counts(data))
    assert REC.set_loop_count(data) == data                    # what the recorder writes


def test_the_recorder_bounds_the_loop_and_keeps_the_rest():
    out = REC.set_loop_count(_gif(LOOP, IMG, IMG))
    assert _loop_counts(out) == [REC.PLAYS - 1]
    assert out.replace(LOOP[:16] + (REC.PLAYS - 1).to_bytes(2, "little"), LOOP[:18]) == _gif(LOOP, IMG, IMG)
    assert _loop_counts(REC.set_loop_count(_gif(LOOP, IMG), plays=10)) == [9]


@pytest.mark.parametrize("gif,plays", [
    (_gif(IMG, IMG), 3),                             # no loop extension: nothing to bound
    (_gif(LOOP, IMG, LOOP, IMG), 3),                 # two of them
    (_gif(LOOP[:-1] + b"\x07\x00", IMG), 3),          # a loop extension it cannot read
    (_gif(LOOP, IMG[:-1], trailer=b""), 3),          # truncated
    (_gif(LOOP, IMG, trailer=b";tail"), 3),          # bytes after the trailer
    (_gif(LOOP, IMG), 1),                            # 1 play would be written as 0: forever
])
def test_the_recorder_refuses_a_loop_it_cannot_bound(gif, plays):
    with pytest.raises(SystemExit):
        REC.set_loop_count(gif, plays=plays)


def test_every_recording_opens_on_the_espilon_header():
    lines = REC.HEADER.read_text(encoding="utf-8").rstrip("\n").split("\n")
    assert 1 <= len(lines) <= 8 and max(map(len, lines)) <= REC.COLS
    assert any("ESPILON" in l.replace(" ", "") for l in lines)
    assert any("probe.espilon.net" in l for l in lines)
    shown = re.sub(r"\x1b\[[0-9;]*m", "", REC.header()).split("\r\n")
    assert shown[:len(lines)] == lines
    assert REC._leaks("\n".join(lines)) == []


def test_a_header_too_big_is_refused(tmp_path, monkeypatch):
    big = tmp_path / "h.txt"
    big.write_text("x\n" * 9, encoding="utf-8")
    monkeypatch.setattr(REC, "HEADER", big)
    with pytest.raises(SystemExit):
        REC.header()
    big.write_text("x" * (REC.COLS + 1), encoding="utf-8")
    with pytest.raises(SystemExit):
        REC.header()



BACKGROUND = bytes((0x0B, 0x0D, 0x12))                   # the terminal background of the theme


def _lzw(min_size, body, count):
    clear, end = 1 << min_size, (1 << min_size) + 1
    out, bits, nbits, pos = bytearray(), 0, 0, 0
    size, codes, prev = min_size + 1, None, None
    while len(out) < count:
        while nbits < size and pos < len(body):
            bits |= body[pos] << nbits
            nbits += 8
            pos += 1
        if nbits < size:
            break
        code, bits, nbits = bits & ((1 << size) - 1), bits >> size, nbits - size
        if code == clear:
            codes = [bytes([c]) for c in range(clear)] + [b"", b""]
            size, prev = min_size + 1, None
            continue
        if code == end:
            break
        if prev is None:
            entry = codes[code]
        elif code < len(codes):
            entry = codes[code]
            codes.append(prev + entry[:1])
        else:
            entry = prev + prev[:1]
            codes.append(entry)
        out += entry
        prev = entry
        if len(codes) == 1 << size and size < 12:
            size += 1
    assert len(out) >= count, "image data truncated"
    return out


def ink_frames(data):
    """Each frame of a GIF composited on the screen, as one byte per pixel: 1 where it is not the
    terminal background. Decoded with the standard library only (LZW, transparency, disposal 0/1
    as agg writes them; anything else fails rather than be guessed)."""
    assert data[:6] in (b"GIF87a", b"GIF89a")
    width, height = struct.unpack("<HH", data[6:10])
    flags, i = data[10], 13
    table = None
    if flags & 0x80:
        size = 3 * (2 << (flags & 7))
        table, i = data[i:i + size], i + size
    screen, transparent = bytearray(width * height), None
    while data[i] != 0x3B:
        if data[i] == 0x21:
            label, j = data[i + 1], i + 2
            if label == 0xF9:
                assert (data[j + 1] >> 2) & 7 in (0, 1), "a disposal this decoder does not apply"
                transparent = data[j + 4] if data[j + 1] & 1 else None
            while data[j]:
                j += 1 + data[j]
            i = j + 1
            continue
        assert data[i] == 0x2C, f"unknown block 0x{data[i]:02x}"
        x, y, w, h = struct.unpack("<HHHH", data[i + 1:i + 9])
        flags, i = data[i + 9], i + 10
        assert not flags & 0x40, "interlaced"
        local = table
        if flags & 0x80:
            size = 3 * (2 << (flags & 7))
            local, i = data[i:i + size], i + size
        min_size, i, body = data[i], i + 1, bytearray()
        while data[i]:
            body += data[i + 1:i + 1 + data[i]]
            i += 1 + data[i]
        i += 1
        pixels = _lzw(min_size, body, w * h)
        ink = bytes(int(local[3 * p:3 * p + 3] != BACKGROUND) for p in range(256))
        for r in range(h):
            row, base = pixels[r * w:(r + 1) * w], (y + r) * width + x
            if transparent is None:
                screen[base:base + w] = row.translate(ink)
            else:
                screen[base:base + w] = bytes(o if p == transparent else ink[p]
                                              for o, p in zip(screen[base:base + w], row))
        yield width, height, bytes(screen)
        transparent = None


def first_frame_ink(data):
    """The share of the first frame's pixels that are not the terminal background."""
    width, height, screen = next(ink_frames(data))
    return sum(screen) / (width * height)


def last_frame_empty_bottom(data):
    """The share of the last frame's pixel rows, from the bottom up, that hold nothing."""
    for width, height, screen in ink_frames(data):
        pass
    used = [r for r in range(height) if any(screen[r * width:(r + 1) * width])]
    return (height - 1 - max(used)) / height


def last_frame_empty_right(data):
    """The share of the last frame's pixel columns, from the right, that hold nothing."""
    for width, height, screen in ink_frames(data):
        pass
    used = [c for c in range(width) if any(screen[r * width + c] for r in range(height))]
    return (width - 1 - max(used)) / width


@pytest.mark.parametrize("gif", sorted(p.name for p in DEMOS.glob("*.gif")))
def test_the_first_frame_of_a_recording_already_shows_something(gif):
    # Measured: a blank terminal with its cursor is 0.03 to 0.04 % ink, the Espilon header and
    # the prompt 0.4 to 1 %. The floor sits between, an order of magnitude above blank.
    assert first_frame_ink((DEMOS / gif).read_bytes()) >= 0.002


@pytest.mark.parametrize("gif", sorted(p.name for p in DEMOS.glob("*.gif")))
def test_a_recording_leaves_no_empty_band_under_its_last_line(gif):
    # The terminal is the demo's height plus one line: under 10 % of the image stays empty.
    assert last_frame_empty_bottom((DEMOS / gif).read_bytes()) <= 0.15


@pytest.mark.parametrize("gif", sorted(p.name for p in DEMOS.glob("*.gif")))
def test_a_recording_leaves_no_empty_band_right_of_its_longest_line(gif):
    # The terminal is the longest line plus two columns: the right 12 % of the image holds text.
    # Measured: 1 to 4 %; the fixed 100-column recordings before left 17 % (probe demo) and 22 %
    # (the CAN capture).
    assert last_frame_empty_right((DEMOS / gif).read_bytes()) <= 0.12


def test_the_measured_width_is_the_longest_line_plus_a_margin():
    events = [(0.0, "\x1b[34m$\x1b[0m "), (0.1, "x" * 60 + "\r\nok\r\n")]
    assert REC.used_cols(events) == len("$ ") + 60 + REC.MARGIN_COLS
    assert REC.used_cols([(0.0, "$ ")]) == REC.MIN_COLS
    assert REC.used_cols([(0.0, "x" * (REC.COLS + 30))]) == REC.COLS


@pytest.mark.parametrize("text", ["a\tb", "\u4e2d", "e\u0301", "a\rb", "a\x08b", "a\x1b]0;t\x07"])
def test_a_line_whose_width_cannot_be_measured_is_refused(text):
    with pytest.raises(SystemExit):
        REC.used_cols([(0.0, text)])


def test_the_measured_height_counts_wrapped_lines():
    events = [(0.0, "\x1b[34m$\x1b[0m "), (0.1, "x" * (REC.COLS + 1) + "\r\nok\r\n"), (0.2, "$ ")]
    assert REC.used_rows(events) == 4                   # 2 for the wrapped line, ok, the prompt
    assert REC.used_rows(events, REC.COLS + 3) == 3     # "$ " and the line fit: no wrap
    with pytest.raises(SystemExit):
        REC.used_rows([(0.0, "a\tb")])


# --- what a recording shows: no word cut by the terminal, no comment typed at the prompt -----------

def test_a_long_output_line_is_folded_at_a_space_never_inside_a_word():
    line = "  " + " ".join(["slack"] * 30)
    folded = REC.wrap_output(line + "\nshort", cols=40).split("\n")
    assert all(len(l) <= 40 for l in folded), folded
    assert folded[-1] == "short"
    assert " ".join(" ".join(folded[:-1]).split()) == " ".join(line.split())   # same words, whole
    assert folded[1].startswith("  slack")                                    # under the text
    table = REC.wrap_output("PASS  sniff-bound   " + "word " * 20, cols=40).split("\n")
    assert table[1].startswith(" " * 20 + "word"), table                      # under the message
    with pytest.raises(SystemExit, match="a word longer than 40 columns"):
        REC.wrap_output("x" * 41, cols=40)


def test_a_demo_script_never_types_a_comment_at_the_prompt(tmp_path):
    for script in sorted((ROOT / "scripts" / "demos").glob("*.demo")):
        assert not [l for l in script.read_text(encoding="utf-8").splitlines()
                    if l.startswith("$ ") and l[2:].lstrip().startswith("#")], script.name
    bad = tmp_path / "bad.demo"
    bad.write_text("# title: x\n$ # a comment\n$ probe info\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="a comment typed at the prompt"):
        REC.parse(bad)
