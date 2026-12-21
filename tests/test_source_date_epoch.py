"""scripts/source_date_epoch.py: the build time is the last change of what the wheel is made of.

The rc4 review (section 4): rc4 reproduced the Windows-tested wheel after a docs-only commit by
giving that commit the committer date of the tested one, since SOURCE_DATE_EPOCH was the time of
the last commit, whatever it touched. That had to be redone by hand for every later docs commit
and left a commit dated before its author. The build now takes the commit time of the last commit
that changed a wheel input, so a commit that touches only the docs or the tests gives the same
wheel bytes, with no date edited.

The script refuses where it cannot know that commit (a shallow clone, no git): a build that would
silently take another time would not reproduce.
"""

import importlib.util
import os
import pathlib
import shutil
import stat
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "source_date_epoch.py"

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


def _module():
    spec = importlib.util.spec_from_file_location("source_date_epoch", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _git(repo, *args, date=None):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    if date is not None:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = f"@{date} +0000"
    return subprocess.run(["git", "-C", str(repo), *args], env=env, check=True,
                          capture_output=True, text=True).stdout


def _run(cwd):
    return subprocess.run([sys.executable, str(SCRIPT)], cwd=cwd, capture_output=True, text=True)


def _repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / "src" / "pkg").mkdir(parents=True)
    _git(tmp_path, "init", "-q", str(repo))
    for name in ("pyproject.toml", "README.md", "LICENSE", "MANIFEST.in"):
        (repo / name).write_text(name + "\n")
    (repo / "src" / "pkg" / "__init__.py").write_text("v = 1\n")
    (repo / "docs").mkdir()
    (repo / "docs" / "index.md").write_text("docs\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "first", date=1_700_000_000)
    return repo


@needs_git
def test_a_docs_or_tests_commit_keeps_the_time_of_the_last_wheel_change(tmp_path):
    repo = _repo(tmp_path)
    (repo / "src" / "pkg" / "__init__.py").write_text("v = 2\n")
    _git(repo, "commit", "-q", "-am", "code", date=1_700_000_100)
    (repo / "docs" / "index.md").write_text("more docs\n")
    (repo / "tests").mkdir()
    (repo / "tests" / "t.py").write_text("x\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "docs and tests", date=1_700_000_200)
    r = _run(repo)
    assert (r.returncode, r.stdout, r.stderr) == (0, "1700000100\n", ""), r


@needs_git
@pytest.mark.parametrize("name", ["README.md", "LICENSE", "pyproject.toml", "MANIFEST.in"])
def test_each_wheel_input_moves_the_time(tmp_path, name):
    repo = _repo(tmp_path)
    (repo / name).write_text("changed\n")
    _git(repo, "commit", "-q", "-am", name, date=1_700_000_300)
    assert _run(repo).stdout == "1700000300\n"


@needs_git
def test_a_shallow_clone_is_refused(tmp_path):
    repo = _repo(tmp_path)
    (repo / "docs" / "index.md").write_text("later\n")
    _git(repo, "commit", "-q", "-am", "docs", date=1_700_000_400)
    shallow = tmp_path / "shallow"
    _git(tmp_path, "clone", "-q", "--depth", "1", f"file://{repo}", str(shallow))
    r = _run(shallow)
    assert r.returncode == 1 and r.stdout == "", r
    assert "shallow" in r.stderr and r.stderr.count("\n") == 1, r.stderr


def test_outside_a_git_checkout_it_is_refused(tmp_path):
    r = _run(tmp_path)
    assert r.returncode == 1 and r.stdout == "", r
    assert r.stderr.startswith("source_date_epoch: ") and r.stderr.count("\n") == 1, r.stderr


def test_the_inputs_cover_what_pyproject_puts_in_the_wheel():
    """The list must name every file the wheel is built from: the package directory, the
    metadata, the long description and the licence. A missing one would let a change of it keep
    an old time (the bytes would still differ, but not by the time alone). `tomllib` is 3.11 and
    later: on 3.10 this one test is skipped and the rest of the file runs
    (tests/test_oldest_python_imports.py)."""
    tomllib = pytest.importorskip("tomllib")
    inputs = set(_module().WHEEL_INPUTS)
    meta = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert "pyproject.toml" in inputs
    assert meta["project"]["readme"] in inputs
    assert set(meta["project"]["license-files"]) <= inputs
    assert set(meta["tool"]["setuptools"]["packages"]["find"]["where"]) <= inputs
    assert "MANIFEST.in" in inputs                  # include_package_data reads it
    assert all((ROOT / p).exists() for p in inputs), inputs


def test_the_build_takes_its_time_from_the_script():
    make = (ROOT / "Makefile").read_text(encoding="utf-8")
    assert "scripts/source_date_epoch.py" in make
    assert "git log -1 --format=%ct" not in make
    release = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "git log -1 --format=%ct" not in release


@needs_git
def test_run_from_a_subdirectory_it_reads_the_inputs_from_the_top(tmp_path):
    """The rc5 review's surviving mutant `sdenotop`: the inputs are paths from the top of the
    checkout, so `git log -- src ...` must run there, not in a subdirectory the build was started
    from (where it would find no commit, or the wrong one)."""
    repo = _repo(tmp_path)
    (repo / "docs" / "index.md").write_text("later\n")
    _git(repo, "commit", "-q", "-am", "docs", date=1_700_000_500)
    r = _run(repo / "docs")
    assert (r.returncode, r.stdout, r.stderr) == (0, "1700000000\n", ""), r
    assert _run(repo / "src" / "pkg").stdout == "1700000000\n"


def test_a_checkout_git_refuses_says_why(monkeypatch):
    """A checkout owned by another user: git refuses it (safe.directory), and the reason must not
    read as "not a git checkout"."""
    mod = _module()

    def refused(*args):
        raise subprocess.CalledProcessError(
            128, ["git", *args], output="",
            stderr="fatal: detected dubious ownership in repository at '/srv/probe'\n")
    monkeypatch.setattr(mod, "_git", refused)
    with pytest.raises(RuntimeError, match="owned by another user") as ei:
        mod.source_date_epoch()
    assert "not a git checkout" not in str(ei.value)


@pytest.mark.skipif(os.name != "posix" or shutil.which("make") is None, reason="needs make")
@pytest.mark.parametrize("sde", ["12abc", "1.5", "-1", " "])
def test_make_build_refuses_a_source_date_epoch_that_is_not_a_unix_time(tmp_path, sde):
    """The rc5 review: `12abc` built the sdist, then the wheel backend failed and a lone sdist
    stayed in dist/. Now refused before anything is built: a stand-in `python` records each call,
    and none may be the build."""
    shutil.copy(ROOT / "Makefile", tmp_path / "Makefile")
    log = tmp_path / "calls.log"
    fake = tmp_path / "python"
    fake.write_text(f'#!/bin/sh\necho "$*" >> "{log}"\nexit 0\n', encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    env = {**os.environ, "SOURCE_DATE_EPOCH": sde}
    r = subprocess.run(["make", "build", f"PYTHON={fake}"], cwd=tmp_path, env=env,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode != 0, r.stdout + r.stderr
    assert (f"SOURCE_DATE_EPOCH must be a unix time from 1980 to 2106 (what a zip and a gzip "
            f"header can hold), not '{sde}'") in r.stderr, r.stderr
    calls = log.read_text(encoding="utf-8") if log.exists() else ""
    assert "-m build" not in calls, calls
    assert not (tmp_path / "dist").exists()


@pytest.mark.skipif(os.name != "posix" or shutil.which("make") is None, reason="needs make")
def test_make_build_takes_a_unix_time(tmp_path):
    """The positive side of the same check: a numeric SOURCE_DATE_EPOCH reaches the build."""
    shutil.copy(ROOT / "Makefile", tmp_path / "Makefile")
    log = tmp_path / "calls.log"
    fake = tmp_path / "python"
    fake.write_text(f'#!/bin/sh\necho "$SOURCE_DATE_EPOCH $*" >> "{log}"\nexit 0\n',
                    encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    env = {**os.environ, "SOURCE_DATE_EPOCH": "1700000000"}
    r = subprocess.run(["make", "build", f"PYTHON={fake}", "BUILD_FLAGS=--no-isolation"],
                       cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "1700000000 -m build --no-isolation" in log.read_text(encoding="utf-8")
