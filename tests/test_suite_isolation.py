"""The suite keeps its device locks out of the developer's real lock directory, and says so.

tests/_lockbase reaches a child only through its site import; a `python -I`, `-E` or `-S` child
skips it and would lock in /tmp/espilon-probe-<uid>-locks, where a real board's bridge locks too
(the rc3 review, section 4). tests/conftest.py refuses such a child unless it is listed as taking
no lock, and tests/_lockwatch.py fails the run when the real directory changed during it.
"""

import os
import subprocess
import sys
import textwrap

import pytest

import conftest
import _lockwatch
from _host import needs_posix_uid

PY = sys.executable
HERE = os.path.dirname(os.path.abspath(__file__))


@pytest.mark.parametrize("argv, flag", [
    ([PY, "-I", "x.py"], "-I"),
    ([PY, "-IS", "-c", "pass"], "-I"),
    ([PY, "-sS", "x.py"], "-S"),
    ([PY, "-u", "-E", "-m", "x"], "-E"),
    ([PY, "-X", "dev", "-I", "x.py"], "-I"),
    ([PY, "-Xdev", "-S", "x.py"], "-S"),
    ([PY, "--check-hash-based-pycs", "always", "-E", "x.py"], None),   # its value ends options
    (["/usr/bin/python3.11", "-E", "x.py"], "-E"),
    ([PY, "-c", "import x", "-I"], None),
    ([PY, "-m", "espilon_probe.bridges", "-I"], None),
    ([PY, "-W", "error", "x.py", "-S"], None),
    ([PY, "x.py", "-I"], None),
    (["/bin/echo", "-I"], None),
])
def test_an_isolated_python_child_is_recognised(argv, flag):
    assert conftest._isolated_python(argv) == flag


def test_an_isolated_python_child_is_refused():
    with pytest.raises(RuntimeError, match="skips tests/_lockbase"):
        subprocess.Popen([PY, "-I", "-c", "pass"])
    with pytest.raises(RuntimeError, match="skips tests/_lockbase"):
        subprocess.run([PY, "-S", "-m", "espilon_probe.bridges", "--help"], capture_output=True)


def test_a_listed_isolated_child_still_runs():
    r = subprocess.run([PY, "-I", "-S", os.path.join(os.path.dirname(HERE), "scripts",
                                                     "check_stdlib_only.py"), "--help"],
                       capture_output=True, text=True, timeout=60)
    assert "skips tests/_lockbase" not in r.stderr


def test_changes_name_what_was_created_removed_or_changed(tmp_path):
    d = tmp_path / "locks"
    assert _lockwatch.changes(str(d), None, _lockwatch.snapshot(str(d))) == []
    d.mkdir()
    (d / "device-a.lock").write_text('{"pid": 4242, "endpoint": "/dev/ttyACM0"}')
    before = _lockwatch.snapshot(str(d))
    assert _lockwatch.changes(str(d), before, _lockwatch.snapshot(str(d))) == []
    (d / "device-b.lock").write_text('{"pid": 7, "endpoint": "/dev/pts/9"}')
    os.unlink(d / "device-a.lock")
    found = _lockwatch.changes(str(d), before, _lockwatch.snapshot(str(d)))
    assert "created: device-b.lock (pid 7, for '/dev/pts/9')" in found, found
    assert "removed: device-a.lock" in found, found
    (d / "device-b.lock").write_text('{"pid": 8, "endpoint": "/dev/pts/9"}')    # rewritten
    os.utime(d / "device-b.lock", ns=(1, 1))
    assert "changed: device-b.lock (pid 8, for '/dev/pts/9')" in _lockwatch.changes(
        str(d), _lockwatch.snapshot(str(d)) | {"device-b.lock": (0, 0, 0, 0)},
        _lockwatch.snapshot(str(d)))


_TOUCH = textwrap.dedent('''
    import os
    def test_touch():
        if os.environ.get("TOUCH") == "1":
            with open(os.path.join(os.environ["PROBE_TEST_REAL_LOCK_DIR"], "device-x.lock"),
                      "w") as fh:
                fh.write('{"pid": 1, "endpoint": "/dev/ttyUSB0"}')
''')


@pytest.mark.parametrize("touch", ["0", "1"])
def test_a_run_that_touched_the_watched_directory_fails(tmp_path, touch):
    watched = tmp_path / "watched"
    watched.mkdir()
    (tmp_path / "test_touch.py").write_text(_TOUCH)
    env = {**os.environ, "PROBE_TEST_REAL_LOCK_DIR": str(watched), "TOUCH": touch,
           "PYTHONPATH": HERE}
    r = subprocess.run([PY, "-m", "pytest", "-q", "-p", "_lockwatch", "-p", "no:cacheprovider",
                        "test_touch.py"], cwd=tmp_path, env=env, capture_output=True, text=True,
                       timeout=120)
    if touch == "0":
        assert r.returncode == 0, r.stdout + r.stderr
        assert "device-lock isolation" not in r.stdout
    else:
        assert r.returncode == 1, r.stdout + r.stderr
        assert f"the real device-lock directory {watched} changed" in r.stdout, r.stdout
        assert "created: device-x.lock (pid 1, for '/dev/ttyUSB0')" in r.stdout, r.stdout


@needs_posix_uid
def test_this_run_watches_the_real_directory():
    if "PROBE_TEST_REAL_LOCK_DIR" in os.environ:
        pytest.fail("PROBE_TEST_REAL_LOCK_DIR is set: the real lock directory is not watched")
    assert _lockwatch.watched_dir() == f"/tmp/espilon-probe-{os.getuid()}-locks"
