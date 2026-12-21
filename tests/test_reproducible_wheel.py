"""The wheel does not depend on the builder's umask (rc5 review, section 4, finding 7).

setuptools records each member's mode as it finds it on disk, so a build under umask 0002 (the
default of a user account on Debian and Ubuntu) gave 47 members 0664 where the CI gives 0644: a
different wheel from the same commit, and RELEASING.md's "build twice and compare" failed on a
stock desktop. scripts/reproducible_wheel.py now sets every mode in the central directory, the
one place a zip keeps it, and `make reproducible` (scripts/check_reproducible.py) builds HEAD under
both umasks and compares the bytes.
"""

import importlib.util
import os
import pathlib
import shlex
import shutil
import stat
import subprocess
import sys
import zipfile

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


rw = _load("reproducible_wheel")
cr = _load("check_reproducible")

# (name, data, mode) as a build under umask 022 leaves them; `group_write` adds 0o020, as 0002 does.
MEMBERS = [("pkg/__init__.py", b"v = 1\n" * 50, 0o644),
           ("pkg/run.py", b"#!/usr/bin/env python\n", 0o755),
           ("pkg-1.0.dist-info/METADATA", b"Name: pkg\n", 0o644),
           ("pkg-1.0.dist-info/RECORD", b"pkg/__init__.py,,\n", 0o664)]


def _wheel(path, group_write, members=MEMBERS, comment=b"", trailing=b""):
    """A wheel written the way setuptools' wheel writer does: the mode in the high 16 bits."""
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data, mode in members:
            info = zipfile.ZipInfo(name, date_time=(2026, 12, 20, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            if stat.S_IFMT(mode) == 0:
                mode |= stat.S_IFREG
            info.external_attr = (mode | (0o020 if group_write else 0)) << 16
            zf.writestr(info, data)
        zf.comment = comment
    if trailing:
        with open(path, "ab") as fh:
            fh.write(trailing)
    return str(path)


def test_two_umasks_give_the_same_wheel_and_only_the_modes_change(tmp_path):
    a = _wheel(tmp_path / "a.whl", group_write=False)
    b = _wheel(tmp_path / "b.whl", group_write=True)
    built_a = pathlib.Path(a).read_bytes()
    assert built_a != pathlib.Path(b).read_bytes()
    rw.normalise(a)
    rw.normalise(b)
    out = pathlib.Path(a).read_bytes()
    assert out == pathlib.Path(b).read_bytes()
    with zipfile.ZipFile(a) as zf:
        assert zf.testzip() is None
        assert {i.filename: oct(i.external_attr >> 16) for i in zf.infolist()} == {
            "pkg/__init__.py": "0o100644", "pkg/run.py": "0o100755",
            "pkg-1.0.dist-info/METADATA": "0o100644", "pkg-1.0.dist-info/RECORD": "0o100644"}
        assert [(i.filename, zf.read(i)) for i in zf.infolist()] == [(n, d) for n, d, _ in MEMBERS]
    # Only the central directory moved: the local headers and the compressed data are the bytes
    # as built, and in it only the attribute byte of the RECORD entry (0664 -> 0644) differs.
    cd = int.from_bytes(out[-6:-2], "little")
    assert len(out) == len(built_a) and out[:cd] == built_a[:cd]
    assert sum(x != y for x, y in zip(out, built_a)) == 1


def test_the_rewrite_is_idempotent(tmp_path):
    a = _wheel(tmp_path / "a.whl", group_write=True)
    rw.normalise(a)
    once = pathlib.Path(a).read_bytes()
    rw.normalise(a)
    assert pathlib.Path(a).read_bytes() == once


@pytest.mark.parametrize("mode, why", [
    (stat.S_IFLNK | 0o777, "not a regular file"),
    (stat.S_IFDIR | 0o755, "not a regular file"),
])
def test_an_entry_that_is_not_a_regular_file_is_refused(tmp_path, mode, why):
    path = _wheel(tmp_path / "l.whl", False, MEMBERS + [("pkg/link", b"/etc/passwd", mode)])
    before = pathlib.Path(path).read_bytes()
    with pytest.raises(SystemExit, match=f"pkg/link: {why}"):
        rw.normalise(path)
    assert pathlib.Path(path).read_bytes() == before            # left as it was


def test_an_entry_without_a_unix_mode_is_refused(tmp_path):
    path = tmp_path / "n.whl"
    with zipfile.ZipFile(path, "w") as zf:
        info = zipfile.ZipInfo("pkg/__init__.py", date_time=(2026, 12, 20, 0, 0, 0))
        info.external_attr = 0                                  # what a non-Unix writer leaves
        zf.writestr(info, b"v = 1\n")
    with pytest.raises(SystemExit, match="not a regular file with a Unix mode"):
        rw.normalise(str(path))


@pytest.mark.parametrize("kw, why", [
    ({"comment": b"hello"}, "not the last 22 bytes"),
    ({"trailing": b"junk"}, "not the last 22 bytes"),
])
def test_an_archive_that_cannot_be_read_for_certain_is_refused(tmp_path, kw, why):
    with pytest.raises(SystemExit, match=why):
        rw.normalise(_wheel(tmp_path / "c.whl", False, **kw))


@pytest.mark.parametrize("count, why", [(5, "shorter than its entry count"),
                                         (3, "more than its entry count")])
def test_a_central_directory_that_disagrees_with_its_entry_count_is_refused(tmp_path, count, why):
    data = bytearray(pathlib.Path(_wheel(tmp_path / "e.whl", False)).read_bytes())
    data[-14:-12] = data[-12:-10] = count.to_bytes(2, "little")   # 4 entries written
    with pytest.raises(SystemExit, match=why):
        rw.normalised("e.whl", bytes(data))


def test_compare_names_every_difference():
    a = {"x.whl": "1", "x.tar.gz": "2"}
    assert cr.compare(a, dict(a)) == []
    assert cr.compare(a, {"x.whl": "9", "x.tar.gz": "2"}) == [
        "x.whl: 1 under umask 0022, 9 under umask 0002"]
    assert cr.compare(a, {"x.whl": "1"}) == ["x.tar.gz: only under umask 0022"]
    assert cr.compare({}, {}) == ["neither build left anything in dist/"]


def test_the_build_normalises_the_wheel_and_ci_proves_it():
    make = (ROOT / "Makefile").read_text(encoding="utf-8")
    recipe = make.split("\nbuild:\n", 1)[1].split("\n\n", 1)[0]
    assert "scripts/reproducible_wheel.py dist/*.whl" in recipe
    assert recipe.index("-m build") < recipe.index("reproducible_wheel.py")
    assert "\nreproducible:\n\t$(PYTHON) scripts/check_reproducible.py" in make
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    package = ci.split("\n  package:\n", 1)[1].split("\n\n", 1)[0]
    assert "make reproducible PYTHON=python BUILD_FLAGS=--no-isolation" in package
    assert "fetch-depth: 0" in package


@pytest.mark.skipif(shutil.which("make") is None, reason="needs make")
def test_make_reproducible_passes_build_flags_that_start_with_a_dash():
    # `--build-flags --no-isolation` reads as a second option: the CI's own call failed that way.
    out = subprocess.run(["make", "-n", "reproducible", "PYTHON=python",
                          "BUILD_FLAGS=--no-isolation"], cwd=ROOT, capture_output=True,
                         text=True, check=True).stdout.strip().splitlines()
    assert len(out) == 1, out
    argv = shlex.split(out[0])
    assert argv[:2] == ["python", "scripts/check_reproducible.py"]
    args = cr.parse_args(argv[2:])
    assert (args.python, args.build_flags) == ("python", "--no-isolation")


# End to end: a small project with this repository's Makefile and build scripts, committed, built
# under both umasks by check_reproducible.py with the build chain of this interpreter. Skipped when
# that chain is absent (the CI `package` job runs `make reproducible` on the repository itself).
_HAVE_CHAIN = all(importlib.util.find_spec(m) for m in ("build", "setuptools"))
needs_chain = pytest.mark.skipif(
    os.name != "posix" or not _HAVE_CHAIN or not (shutil.which("git") and shutil.which("make")),
    reason="needs POSIX, git, make and the build chain (pip install --require-hashes -r "
           ".github/release-requirements.txt)")


def _project(tmp_path, makefile):
    repo = tmp_path / "proj"
    (repo / "src" / "tinypkg").mkdir(parents=True)
    (repo / "scripts").mkdir()
    for name in ("source_date_epoch.py", "reproducible_sdist.py", "reproducible_wheel.py",
                 "check_reproducible.py", "check_sde_range.py"):
        shutil.copy(ROOT / "scripts" / name, repo / "scripts" / name)
    (repo / "Makefile").write_text(makefile, encoding="utf-8")
    (repo / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["setuptools"]\nbuild-backend = "setuptools.build_meta"\n\n'
        '[project]\nname = "tinypkg"\nversion = "1.0"\nreadme = "README.md"\n', encoding="utf-8")
    (repo / "README.md").write_text("tiny\n", encoding="utf-8")
    (repo / "LICENSE").write_text("none\n", encoding="utf-8")
    (repo / "MANIFEST.in").write_text("", encoding="utf-8")
    (repo / "src" / "tinypkg" / "__init__.py").write_text("v = 1\n", encoding="utf-8")
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
           "GIT_AUTHOR_DATE": "@1700000000 +0000", "GIT_COMMITTER_DATE": "@1700000000 +0000"}
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "first"]):
        subprocess.run(["git", "-C", str(repo), *args], env=env, check=True, capture_output=True)
    return repo


def _check(repo):
    env = {k: v for k, v in os.environ.items() if k != "SOURCE_DATE_EPOCH"}
    return subprocess.run([sys.executable, str(repo / "scripts" / "check_reproducible.py"),
                           "--python", sys.executable, "--build-flags=--no-isolation",
                           "--repo", str(repo)], capture_output=True, text=True, env=env,
                          timeout=600)


@needs_chain
def test_make_reproducible_fails_without_the_wheel_rewrite_and_passes_with_it(tmp_path):
    make = (ROOT / "Makefile").read_text(encoding="utf-8")
    line = " && \\\n\t$(PYTHON) scripts/reproducible_wheel.py dist/*.whl"
    assert line in make
    (tmp_path / "before").mkdir()
    red = _check(_project(tmp_path / "before", make.replace(line, "")))
    assert red.returncode == 1, red.stdout + red.stderr
    assert "differs: tinypkg-1.0-py3-none-any.whl:" in red.stderr, red.stderr
    assert "tar.gz" not in red.stderr                            # the sdist was already normalised
    (tmp_path / "after").mkdir()
    green = _check(_project(tmp_path / "after", make))
    assert green.returncode == 0, green.stdout + green.stderr
    assert "same bytes under umask 0022 and 0002" in green.stdout
    assert green.stdout.count("  tinypkg-1.0") == 2               # the wheel and the sdist


@needs_chain
def test_a_real_build_at_the_sde_ceiling_and_one_past_it(tmp_path):
    """scripts/check_sde_range.py (`make check`) on a project built with this Makefile: green; red
    with the rc7 ceiling (the zip's, 4354819199), where 4294967296 was taken and the build died
    in the sdist's normalisation with both artifacts left in dist/."""
    make = (ROOT / "Makefile").read_text(encoding="utf-8")
    bound = '[ "$$SOURCE_DATE_EPOCH" -le 4294967295 ]'
    assert bound in make

    def run(repo):
        return subprocess.run([sys.executable, str(repo / "scripts" / "check_sde_range.py"),
                               "--python", sys.executable, "--build-flags=--no-isolation",
                               "--repo", str(repo)], capture_output=True, text=True,
                              timeout=600)
    (tmp_path / "before").mkdir()
    red = run(_project(tmp_path / "before", make.replace(bound, bound.replace("4294967295",
                                                                              "4354819199"))))
    assert red.returncode == 1, red.stdout + red.stderr
    assert "make build at 4294967296 was not refused before building" in red.stderr, red.stderr
    (tmp_path / "after").mkdir()
    green = run(_project(tmp_path / "after", make))
    assert green.returncode == 0, green.stdout + green.stderr
    assert green.stdout == ("check_sde_range: make build builds at 4294967295 (2106-02-07) and "
                            "refuses 4294967296 before building\n"), green.stdout


def test_check_stamps_sees_a_wrong_stamp(tmp_path):
    """The stamp check of check_sde_range.py, on hand-made artifacts: it must not pass a wrong
    gzip header, a wrong member mtime or a wrong zip date."""
    import gzip
    import io
    import struct as st
    import tarfile
    import time as tm
    mod = _load("check_sde_range")
    sde = 4294967295

    def make(dist, gz_mtime, tar_mtime, zip_time):
        dist.mkdir()
        raw = io.BytesIO()
        with tarfile.open(fileobj=raw, mode="w") as tar:
            info = tarfile.TarInfo("p-1/a")
            info.mtime, info.size = tar_mtime, 1
            tar.addfile(info, io.BytesIO(b"x"))
        out = io.BytesIO()
        with gzip.GzipFile(filename="", mode="wb", fileobj=out, mtime=gz_mtime) as gz:
            gz.write(raw.getvalue())
        (dist / "p-1.tar.gz").write_bytes(out.getvalue())
        with zipfile.ZipFile(dist / "p-1-py3-none-any.whl", "w") as zf:
            zf.writestr(zipfile.ZipInfo("p/a", date_time=zip_time), b"x")
        return dist
    right = tm.gmtime(sde)[:6]
    assert mod.check_stamps(make(tmp_path / "ok", sde, sde, right), sde) == []
    assert mod.check_stamps(make(tmp_path / "gz", sde - 1, sde, right), sde)
    assert mod.check_stamps(make(tmp_path / "tar", sde, sde - 86400, right), sde)
    assert mod.check_stamps(make(tmp_path / "zip", sde, sde, (2106, 2, 6, 6, 28, 14)), sde)
    assert st.unpack("<I", (tmp_path / "ok" / "p-1.tar.gz").read_bytes()[4:8])[0] == sde
