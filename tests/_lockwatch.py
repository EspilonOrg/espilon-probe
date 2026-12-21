"""Test-only: prove at the end of a run that the real device-lock directory was not touched.

Every bridge the suite starts locks its device under a directory of the suite (tests/conftest.py,
tests/_lockbase). That holds only for children that import tests/_lockbase/sitecustomize.py; a
child that skips it (`python -I`, `-E`, `-S`) would lock in the developer's real
/tmp/espilon-probe-<uid>-locks, where the developer's own bridges (a real board on this machine)
lock too, and nothing would say so. So the directory is recorded at the start of the run (each
entry's name, inode, size and mtime, and the directory's own) and compared at the end: any change
fails the run, naming what changed and the holder each changed lock file names.

A bridge of the developer's own, started or retired during the run, changes the directory too: the
run then fails, and the message says so. A check that cannot tell the suite from someone else fails
rather than passes.

`PROBE_TEST_REAL_LOCK_DIR` points the check at another directory: for the test of this check only.
"""

from __future__ import annotations

import json
import os


def watched_dir() -> str:
    override = os.environ.get("PROBE_TEST_REAL_LOCK_DIR")
    if override:
        return override
    uid = os.getuid() if hasattr(os, "getuid") else None
    return "" if uid is None else os.path.join("/tmp", f"espilon-probe-{uid}-locks")


def snapshot(path: str) -> dict | None:
    """{name: (inode, size, mtime_ns, mode)} of `path` and its entries ("." for the directory
    itself); None when the directory does not exist."""
    if not path:
        return None
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    shot = {".": (st.st_ino, st.st_size, st.st_mtime_ns, st.st_mode)}
    try:
        names = os.listdir(path)
    except PermissionError:
        return shot                 # another user's directory: its own stat is all we can see
    for name in names:
        try:
            e = os.lstat(os.path.join(path, name))
        except FileNotFoundError:
            continue
        shot[name] = (e.st_ino, e.st_size, e.st_mtime_ns, e.st_mode)
    return shot


def _holder(path: str, name: str) -> str:
    try:
        with open(os.path.join(path, name), "rb") as fh:
            info = json.loads(fh.read(4096).decode("utf-8"))
        return f" (pid {info.get('pid')}, for {info.get('endpoint')!r})"
    except Exception:
        return ""


def changes(path: str, before: dict | None, after: dict | None) -> list[str]:
    """What differs between two snapshots of `path`, one line each; [] when nothing does."""
    if before == after:
        return []
    if before is None:
        return [f"{path} was created"]
    if after is None:
        return [f"{path} was removed"]
    out = []
    for name in sorted(set(before) | set(after)):
        if name not in after:
            out.append(f"removed: {name}")
        elif name not in before:
            out.append(f"created: {name}{_holder(path, name)}")
        elif before[name] != after[name]:
            out.append(f"changed: {name}{_holder(path, name) if name != '.' else ''}")
    return out


_KEY = "_probe_real_lock_snapshot"


def pytest_sessionstart(session):
    path = watched_dir()
    setattr(session.config, _KEY, (path, snapshot(path)))


def pytest_sessionfinish(session, exitstatus):
    path, before = getattr(session.config, _KEY, ("", None))
    if not path:
        return
    found = changes(path, before, snapshot(path))
    if not found:
        return
    lines = [f"the real device-lock directory {path} changed during this run:", *found,
             "a child of the suite took a device lock outside the suite's lock directory (a "
             "`python -I`, `-E` or `-S` child skips tests/_lockbase), or a bridge of your own "
             "started or retired meanwhile: find which before trusting this run"]
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    if reporter is not None:
        reporter.section("device-lock isolation", sep="!", red=True, bold=True)
        for line in lines:
            reporter.line(line, red=True)
    else:
        import sys
        print("\n".join(lines), file=sys.stderr)
    session.exitstatus = 1
