"""No file of the repository names a private path of the machine it was made on.

The rc4 review found the hash-pinned requirement files carrying the generator's input path in their
`# via` comments (a home directory and a session scratch directory), and the development log
citing a review report by its path in a home directory. A repository about to go public must not
publish either: a home path names an account, a scratch path names the tooling that wrote it.
Nor does any file name the assistant tooling or its vendor (a house rule; the pre-publication audit
found the tool's directory in .gitignore and its name in this very file).
Every file git tracks (every file of the tree in an unpacked sdist) is read as bytes, binary ones
too, since a recording or an image can carry a path in its metadata.

The patterns are put together from pieces, so this file does not match itself.
"""

from __future__ import annotations

import ntpath
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_HOME = "/" + "home" + "/"
# A made-up account in a test of the config path, the one home path the tree may carry.
_ALLOWED_HOMES = (b"somebody",)
_PRIVATE = re.compile(
    re.escape(_HOME.encode()) + rb"(?!(?:" + b"|".join(_ALLOWED_HOMES) + rb")\b)[A-Za-z0-9_.-]+"
    + rb"|[A-Za-z]+-tmp/"                       # a tool's own temp directory, <tool>-tmp/
    + rb"|" + b"scratch" + rb"pad"
    + rb"|/" + b"scratch" + rb"/"
    + rb"|" + b"eun" + rb"ous")

# The assistant tool and its vendor, by name, in any case.
_TOOLING = re.compile(rb"(?i)" + b"cla" + b"ude" + rb"|" + b"anth" + b"ropic")

_SKIP_DIRS = {".git", "__pycache__", "dist", "build", "site", ".pytest_cache", ".venv", "venv"}


def _files() -> list[str]:
    """The tracked files (git ls-files), or every file of the tree where there is no git
    repository (an unpacked sdist, a git archive)."""
    try:
        out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True,
                             timeout=60).stdout
        if out:
            return [os.path.join(ROOT, p) for p in out.decode("utf-8", "surrogateescape")
                    .split("\0") if p]
    except (OSError, subprocess.SubprocessError):
        pass
    found = []
    for folder, dirs, names in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS and not d.endswith(".egg-info")]
        found.extend(os.path.join(folder, n) for n in names)
    return found


def _shown(path: str) -> str:
    """`path` as a hit names it: relative to the tree, or whole where no relative path leads to it
    (on Windows, a file on another drive than the checkout: a tmp_path on C: and a checkout on D:,
    as on the hosted runners, where relpath raises ValueError)."""
    try:
        return os.path.relpath(path, ROOT)
    except ValueError:
        return path


def _hits(paths, pattern=_PRIVATE) -> list[str]:
    hits = []
    for path in paths:
        try:
            with open(path, "rb") as fh:
                data = fh.read()
        except (FileNotFoundError, IsADirectoryError):
            continue                            # deleted in the worktree, not yet committed
        for m in pattern.finditer(data):
            line = data.count(b"\n", 0, m.start()) + 1
            hits.append(f"{_shown(path)}:{line}: {m.group().decode('latin-1')}")
    return hits


def _hit_file(hit: str) -> str:
    """The base name of the file a hit names. A hit is "<path>:<line>: <match>", and the path can
    hold a colon itself (C:\\... on Windows, where a file off the tree's drive is named whole):
    the path ends at the first ":<line>: ", and ntpath takes the base name of a path in either
    separator."""
    m = re.match(r"(.*?):(\d+): ", hit)
    assert m, hit
    return ntpath.basename(m.group(1))


def test_no_tracked_file_names_a_home_or_a_scratch_path():
    files = _files()
    assert len(files) > 100, files[:5]          # the walk found the tree, not an empty folder
    hits = _hits(files)
    assert not hits, "private paths in the tree:\n" + "\n".join(hits)


def test_the_pattern_catches_what_it_is_for(tmp_path):
    """The negative proof: each shape the review found is caught, the allowed one is not."""
    bad = [
        "    # via -r " + _HOME + "someone/" + "scratch" + "/tool" + "-tmp/x/p5/req/release.in",
        "    # via -r /tmp/" + "agent" + "-tmp/1000/s/req/test.in",
        "From " + _HOME + "alice/notes/RAPPORT.md (18/20):",
        "a path under /var/tmp/" + "scratch" + "pad/rc4",
        "built by " + "eun" + "ous",
    ]
    for i, line in enumerate(bad):
        (tmp_path / f"f{i}.txt").write_text(line + "\n", encoding="utf-8")
    (tmp_path / "ok.txt").write_text('HOME="' + _HOME + 'somebody"\nfrom a scratch directory\n',
                                     encoding="utf-8")
    hits = _hits(sorted(str(p) for p in tmp_path.iterdir()))
    files_hit = {_hit_file(h) for h in hits}
    assert files_hit == {f"f{i}.txt" for i in range(len(bad))}, hits


def test_no_tracked_file_names_the_assistant_tooling():
    hits = _hits(_files(), _TOOLING)
    assert not hits, "assistant tooling named in the tree:\n" + "\n".join(hits)


def test_the_tooling_pattern_catches_what_it_is_for(tmp_path):
    name = "Cla" + "ude"
    for i, line in enumerate(["# local config\n." + name.lower() + "/\n",
                              "written with " + name + " Code\n", "by " + "Anth" + "ropic\n"]):
        (tmp_path / f"f{i}.txt").write_text(line, encoding="utf-8")
    (tmp_path / "ok.txt").write_text("# local editor config\n.idea/\nclaw, cloud, clade\n",
                                     encoding="utf-8")
    hits = _hits(sorted(str(p) for p in tmp_path.iterdir()), _TOOLING)
    assert {_hit_file(h) for h in hits} == {"f0.txt", "f1.txt", "f2.txt"}


def test_a_file_on_another_drive_than_the_tree_is_named_whole(tmp_path, monkeypatch):
    """The Windows runners check the tree out on D: and keep tmp_path on C:, where relpath has no
    answer (ValueError). The same split, made here with ntpath and a tree on another drive than
    tmp_path, must still name every hit (the two negative proofs above read their files there)."""
    drive = "E:" if ntpath.splitdrive(str(tmp_path))[0].upper() == "D:" else "D:"
    root = drive + "\\a\\espilon-probe\\espilon-probe"
    monkeypatch.setattr(os.path, "relpath", ntpath.relpath)
    monkeypatch.setattr(sys.modules[__name__], "ROOT", root)
    elsewhere = "C:\\Users\\runneradmin\\AppData\\Local\\Temp\\f0.txt"
    assert _shown(elsewhere) == elsewhere
    assert _shown(root + "\\README.md") == "README.md"
    (tmp_path / "f0.txt").write_text("built by " + "eun" + "ous\n", encoding="utf-8")
    hits = _hits([str(tmp_path / "f0.txt")])
    assert hits == [f"{tmp_path / 'f0.txt'}:1: " + "eun" + "ous"], hits


def test_the_negative_proofs_read_a_hit_named_with_a_drive(tmp_path, monkeypatch):
    """What the Windows runners print for a file in tmp_path, a whole path with its drive letter
    ("C:\\Users\\runneradmin\\...\\f0.txt:1: ..."), read by the two negative proofs above. Their
    first reading, the text before the first colon, gave "C" for every file."""
    temp = "C:\\Users\\runneradmin\\AppData\\Local\\Temp\\pytest-0\\"
    monkeypatch.setattr(sys.modules[__name__], "_shown", lambda path: temp + ntpath.basename(path))
    assert _hit_file(temp + "f3.txt:1: " + "scratch" + "pad") == "f3.txt"
    for name, proof in (("private", test_the_pattern_catches_what_it_is_for),
                        ("tooling", test_the_tooling_pattern_catches_what_it_is_for)):
        (tmp_path / name).mkdir()
        proof(tmp_path / name)
