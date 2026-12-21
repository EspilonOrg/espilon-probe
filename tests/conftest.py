import glob
import json
import os
import pathlib
import signal
import sys
import types

import pytest

_here = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(_here))                     # for _mock_bridge
sys.path.insert(0, str(_here.parent / "src"))      # for espilon_probe (editable install also works)
sys.path.insert(0, str(_here.parent))              # for the conformance harness package


from _lockwatch import pytest_sessionfinish, pytest_sessionstart  # noqa: E402,F401  (hooks)

_LOCKBASE_SITE = str(_here / "_lockbase")

# The children allowed to run under `python -I`, `-E` or `-S`, which skip tests/_lockbase and so
# would lock a device in the real directory: each takes no device lock (an import check, a 0.1 wire
# peer). Any other such child is refused (see `_isolated_python`).
_ISOLATED_CHILDREN_ALLOWED = (str(_here.parent / "scripts" / "check_stdlib_only.py"),
                              str(_here / "compat" / "v1_peer.py"))


def _isolated_python(argv) -> str | None:
    """The flag (-I, -E or -S) with which `argv` starts a Python that skips the suite's lock base,
    or None. Read from the options before the script, `-c` or `-m`, clusters (`-IS`) included."""
    if isinstance(argv, (str, bytes, os.PathLike)):
        argv = [argv]
    argv = [os.fsdecode(a) if isinstance(a, (bytes, os.PathLike)) else str(a) for a in argv]
    if not argv:
        return None
    exe = os.path.basename(argv[0]).lower()
    if not (exe.startswith("python") or os.path.realpath(argv[0]) == os.path.realpath(sys.executable)):
        return None
    rest = iter(argv[1:])
    for arg in rest:
        if arg == "--":
            return None
        if arg.startswith("--"):
            continue                            # a long option (--check-hash-based-pycs...)
        if not arg.startswith("-") or arg == "-":
            return None                         # the script: the interpreter's options end here
        letters = arg[1:]
        for i, ch in enumerate(letters):
            if ch in "IES":
                return f"-{ch}"
            if ch in "cm":
                return None
            if ch in "WX":
                if i == len(letters) - 1:
                    next(rest, None)
                break
    return None


def _with_lock_base(env: dict, base: str) -> dict:
    """`env` with the test lock base and its sitecustomize first on PYTHONPATH (tests/_lockbase)."""
    env = dict(env)
    env["PROBE_TEST_LOCK_BASE"] = base
    parts = [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p and p != _LOCKBASE_SITE]
    env["PYTHONPATH"] = os.pathsep.join([_LOCKBASE_SITE, *parts])
    return env


@pytest.fixture(scope="session", autouse=True)
def _isolate_device_locks(tmp_path_factory):
    """Keep every device lock the suite takes out of the real /tmp/espilon-probe-<uid>-locks.

    Every serial bridge locks its device in that per-user directory, and the developer's own
    bridges (a real board plugged in) lock there too. In this process LOCK_BASE is set directly; in
    every child, whatever env a test hands subprocess, tests/_lockbase/sitecustomize.py sets it
    (it is put first on the child's PYTHONPATH, with the directory in PROBE_TEST_LOCK_BASE). The
    package itself reads no variable for it."""
    import subprocess
    from espilon_probe.bridges import cli as bridge_cli
    if "/tmp" in (getattr(bridge_cli._lock_dir, "__defaults__", None) or ()):
        # A _lock_dir that binds its base at definition time would ignore LOCK_BASE below.
        pytest.exit("the device-lock base cannot be isolated: _lock_dir binds /tmp at definition",
                    returncode=3)
    base = str(tmp_path_factory.mktemp("lockbase"))
    mp = pytest.MonkeyPatch()
    mp.setattr(bridge_cli, "LOCK_BASE", base)
    for key, value in _with_lock_base(os.environ, base).items():
        if os.environ.get(key) != value:
            mp.setenv(key, value)
    original = subprocess.Popen.__init__

    # A speed bump, not the guarantee. It reads the argv list this process hands Popen, so it does
    # not see a `python -I` inside a shell command (`shell=True`, `sh -c "..."`), one a child
    # starts in turn (a grandchild), or a call that bypasses Popen (os.spawn*, os.exec*); and it
    # lets through any argv that merely mentions an allowed script. What guarantees that no test
    # touched the real lock directory is tests/_lockwatch.py: it fails the run on any change of
    # that directory, its creation included, whoever made it.
    def popen_init(self, *args, **kwargs):
        argv = args[0] if args else kwargs.get("args", ())
        flag = _isolated_python(argv)
        # The path as it is, or as repr() writes it inside `-c` code (doubled backslashes on Windows).
        spellings = [x for p in _ISOLATED_CHILDREN_ALLOWED for x in (p, repr(p)[1:-1])]
        if flag and not any(allowed in str(a) for a in argv for allowed in spellings):
            raise RuntimeError(
                f"tests/conftest.py refuses a `python {flag}` child: it skips tests/_lockbase, so "
                "a bridge it starts would lock a device in the real /tmp/espilon-probe-<uid>-locks. "
                "Drop the flag, or add the script to _ISOLATED_CHILDREN_ALLOWED if it never takes "
                f"a device lock: {argv!r}")
        if kwargs.get("env") is not None:
            kwargs["env"] = _with_lock_base(kwargs["env"], base)
        original(self, *args, **kwargs)

    mp.setattr(subprocess.Popen, "__init__", popen_init)
    yield base
    mp.undo()


@pytest.fixture(autouse=True)
def _isolate_probe_config(tmp_path, monkeypatch):
    """Point `probe`'s persistent config at an isolated, empty XDG dir for EVERY test.

    The `probe use` / wizard config lives at `$XDG_CONFIG_HOME/probe/config.json`. Without this,
    a developer's real `~/.config/probe/config.json` would leak into the suite and quietly break
    the "no config file present => historical behaviour" regression contract. A test that wants a
    config writes into this tmp XDG dir (via `config.save` or a direct file write)."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))


@pytest.fixture
def probe_runtime(tmp_path, monkeypatch):
    """Isolate the persistent serial-bridge daemon rendezvous to a tmp dir and retire any daemon a
    test spawned on teardown.

    The `--backend serial` client spawns a DETACHED persistent daemon (it deliberately outlives the
    client). For test hygiene we point its rendezvous at an isolated dir, give it a short idle
    lifetime, and on teardown SIGTERM + reap any daemon still registered so nothing leaks between
    tests."""
    rt = tmp_path / "runtime"
    monkeypatch.setenv("ESPILON_PROBE_RUNTIME", str(rt))
    monkeypatch.setenv("ESPILON_PROBE_BRIDGE_IDLE", "10")
    yield rt
    wedged = []
    for info in glob.glob(str(rt / "espilon-probe" / "*.json")):
        try:
            with open(info, encoding="utf-8") as fh:
                pid = int(json.load(fh)["pid"])
        except Exception:
            continue
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            continue
        if not _reaped_within(pid, 10.0):
            # A daemon SIGTERM does not stop is a wedged bridge (the rc3 double-SIGTERM deadlock
            # looked like this): kill it so the run goes on, and fail the test that left it.
            wedged.append(pid)
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
            _reaped_within(pid, 10.0)
    if wedged:
        pytest.fail(f"daemon(s) {wedged} still alive 10 s after SIGTERM: a wedged bridge")


def _reaped_within(pid: int, timeout: float) -> bool:
    """Reap our child `pid` (so it does not linger as a zombie); False when it is still running
    after `timeout` seconds. A pid that is not our child counts as gone once it no longer exists."""
    import time
    deadline = time.monotonic() + timeout
    while True:
        try:
            done, _ = os.waitpid(pid, os.WNOHANG)
            if done == pid:
                return True
        except ChildProcessError:
            try:
                os.kill(pid, 0)
            except OSError:
                return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


@pytest.fixture
def linux_host(monkeypatch):
    """Pretend the host is Linux, for the platform table only (core/platforms.py).

    For a test of CLI or wizard logic that fakes the backend itself: on Windows the table would
    refuse `--backend hci` before the fake is ever reached, and the logic under test would not run.
    What each real host gets is tested in tests/test_platforms.py."""
    from espilon_probe.core import platforms
    monkeypatch.setattr(platforms, "os", types.SimpleNamespace(name="posix"))
    monkeypatch.setattr(platforms, "sys", types.SimpleNamespace(platform="linux"))
