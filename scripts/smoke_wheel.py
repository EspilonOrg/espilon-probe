"""Prove what a user installs, not the source tree: the built wheel, in a fresh venv.

    python scripts/smoke_wheel.py [--dist DIR] [--expect-version V]
    python scripts/smoke_wheel.py --from-index URL --expect-version V [--same-as DIR] [--attempts N]

Local mode (the CI `package` job, `make check`, the release workflow before any upload) checks the
artifacts in DIR (default `dist`):

  - exactly one wheel and one sdist, both for the expected version, the wheel pure `py3-none-any`;
  - the wheel METADATA: name, version, `License-Expression` (and no full-text `License`), no
    unconditional `Requires-Dist`, the extras `hci`, `ftdi`, `dev` and nothing else, `[hci]`
    pulling bleak only and `[ftdi]` pyftdi only;
  - the wheel holds `espilon_probe/` and its dist-info, nothing else; the sdist one root.

Then, in both modes, it installs into a NEW venv (local mode: `pip install --no-index`, so a hidden
dependency fails the install; index mode: `espilon-probe==V` from URL, retried while the index
catches up) and runs, from a scratch directory with no PYTHONPATH:

  - `probe --version`, which must print exactly `espilon-probe V (wire protocol 1)`;
  - `probe demo`, rc 0;
  - `probe-bridge --help`, rc 0;
  - `python -m espilon_probe.examples.toy_target` from the installed wheel, and `probe info`
    against it, rc 0;
  - `scripts/check_stdlib_only.py` against the venv's site-packages, in `python -I -S`.

Index mode with `--same-as DIR` first checks that the index serves, for this version, exactly the
wheel and the sdist in DIR, byte for byte (the sha256 in the index's JSON API): what was published
is what was tested.

The expected version defaults to `__version__` read from `src/espilon_probe/__init__.py`. Every
failure is one `smoke: FAIL` line and exit 1; nothing is skipped. Stdlib only.
"""

from __future__ import annotations

import argparse
import email.parser
import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
import zipfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NAME = "espilon-probe"
DIST_NAME = "espilon_probe"
# What each extra may pull, and nothing more: the core itself pulls nothing.
EXTRAS = {"hci": {"bleak"}, "ftdi": {"pyftdi"}, "dev": {"pytest"}}
LICENSE = "GPL-3.0-or-later"


class SmokeError(Exception):
    pass


def check(cond: bool, what: str) -> None:
    if not cond:
        raise SmokeError(what)


def source_version() -> str:
    path = os.path.join(REPO, "src", DIST_NAME, "__init__.py")
    with open(path, encoding="utf-8") as fh:
        found = re.findall(r'^__version__ = "([^"]+)"$', fh.read(), re.M)
    check(len(found) == 1, f"{path}: expected one __version__ line, found {len(found)}")
    return found[0]


# --- the artifacts ------------------------------------------------------------------------------

def artifacts(dist: str, version: str) -> tuple[str, str]:
    names = sorted(os.listdir(dist)) if os.path.isdir(dist) else []
    wheels = [n for n in names if n.endswith(".whl")]
    sdists = [n for n in names if n.endswith(".tar.gz")]
    check(len(wheels) == 1 and len(sdists) == 1 and len(names) == 2,
          f"{dist} must hold exactly one wheel and one sdist, holds {names}")
    check(wheels[0] == f"{DIST_NAME}-{version}-py3-none-any.whl",
          f"wheel {wheels[0]} is not {DIST_NAME}-{version}-py3-none-any.whl")
    check(sdists[0] == f"{DIST_NAME}-{version}.tar.gz",
          f"sdist {sdists[0]} is not {DIST_NAME}-{version}.tar.gz")
    return os.path.join(dist, wheels[0]), os.path.join(dist, sdists[0])


def requirement(line: str) -> tuple[str, str]:
    """(distribution name, extra) of one Requires-Dist line. Only the `extra == "x"` marker is
    understood; any other marker, or none, is refused rather than interpreted."""
    req, sep, marker = line.partition(";")
    name = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", req)
    check(name is not None, f"unreadable Requires-Dist {line!r}")
    m = re.fullmatch(r'\s*extra\s*==\s*"([a-z0-9-]+)"\s*', marker) if sep else None
    check(m is not None, f"Requires-Dist {line!r} is not conditional on an extra: the core must "
                         "pull nothing")
    return name.group(1).lower().replace("_", "-"), m.group(1)


def check_wheel(wheel: str, version: str) -> None:
    info = f"{DIST_NAME}-{version}.dist-info/"
    with zipfile.ZipFile(wheel) as zf:
        entries = zf.namelist()
        stray = [e for e in entries if not (e.startswith(DIST_NAME + "/") or e.startswith(info))]
        check(not stray, f"wheel carries files outside the package: {stray[:5]}")
        meta = email.parser.Parser().parsestr(zf.read(info + "METADATA").decode("utf-8"))
        wheel_meta = zf.read(info + "WHEEL").decode("utf-8")
        entry_points = zf.read(info + "entry_points.txt").decode("utf-8")
    check(meta["Name"] == NAME, f"Name is {meta['Name']!r}")
    check(meta["Version"] == version, f"Version is {meta['Version']!r}, expected {version!r}")
    check(meta["License-Expression"] == LICENSE,
          f"License-Expression is {meta['License-Expression']!r}, expected {LICENSE!r}")
    check(meta["License"] is None, "a full-text License field sits next to the expression")
    check(meta.get_all("License-File") == ["LICENSE"], "License-File is not exactly LICENSE")
    check(not any(c.startswith("License ::") for c in meta.get_all("Classifier") or []),
          "a License classifier sits next to the expression")
    check("Root-Is-Purelib: true" in wheel_meta and "Tag: py3-none-any" in wheel_meta,
          "the wheel is not pure py3-none-any")
    for script in ("probe = espilon_probe.cli:main",
                   "probe-bridge = espilon_probe.bridges.cli:main"):
        check(script in entry_points, f"entry point missing: {script}")
    pulled: dict[str, set] = {}
    for line in meta.get_all("Requires-Dist") or []:
        dist, extra = requirement(line)
        pulled.setdefault(extra, set()).add(dist)
    provided = set(meta.get_all("Provides-Extra") or [])
    check(provided == set(EXTRAS), f"extras are {sorted(provided)}, expected {sorted(EXTRAS)}")
    for extra, allowed in EXTRAS.items():
        check(pulled.get(extra, set()) == allowed,
              f"[{extra}] pulls {sorted(pulled.get(extra, set()))}, expected {sorted(allowed)}")


def check_sdist(sdist: str, version: str) -> None:
    root = f"{DIST_NAME}-{version}/"
    with tarfile.open(sdist) as tf:
        names = tf.getnames()
    check(all(n == root.rstrip("/") or n.startswith(root) for n in names),
          f"sdist has entries outside {root}")
    for need in ("PKG-INFO", "pyproject.toml", "LICENSE", "README.md",
                 f"src/{DIST_NAME}/__init__.py"):
        check(root + need in names, f"sdist lacks {need}")


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 16), b""):
            h.update(block)
    return h.hexdigest()


def check_index_serves(index: str, version: str, dist: str, attempts: int) -> list[str]:
    """The index's files for `version` are exactly the wheel and sdist in `dist`, by sha256."""
    check(index.endswith("/simple/"), f"--same-as needs an index URL ending in /simple/: {index}")
    url = f"{index[:-len('simple/')]}pypi/{NAME}/{version}/json"
    wheel, sdist = artifacts(dist, version)
    want = {os.path.basename(p): sha256(p) for p in (wheel, sdist)}
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(url, timeout=30) as resp:
                files = json.load(resp)["urls"]
            served = {f["filename"]: f["digests"]["sha256"] for f in files}
            break
        except (OSError, ValueError, KeyError, TypeError) as e:
            if attempt == attempts:
                raise SmokeError(f"{url}: {e}")
            time.sleep(30)
    check(served == want, f"{url} serves {served}, the tested artifacts are {want}")
    return [f"{name} on the index: sha256 {digest}" for name, digest in sorted(want.items())]


# --- the installed package ----------------------------------------------------------------------

def run(argv, env, cwd, timeout=120, ok=(0,)):
    try:
        r = subprocess.run(argv, env=env, cwd=cwd, capture_output=True, text=True,
                           timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise SmokeError(f"{' '.join(argv)}: no exit within {timeout}s")
    if r.returncode not in ok:
        tail = (r.stderr or r.stdout).strip().splitlines()[-5:]
        raise SmokeError(f"{' '.join(argv)}: rc {r.returncode}: " + " | ".join(tail))
    return r


def venv_bin(venv: str, name: str) -> str:
    sub = "Scripts" if os.name == "nt" else "bin"
    exe = ".exe" if os.name == "nt" else ""
    return os.path.join(venv, sub, name + exe)


def install(work: str, env: dict, wheel: str | None, index: str | None, version: str,
            attempts: int) -> str:
    venv = os.path.join(work, "venv")
    run([sys.executable, "-m", "venv", venv], env, work)
    py = venv_bin(venv, "python")
    if wheel is not None:
        run([py, "-m", "pip", "install", "--no-index", wheel], env, work, timeout=300)
        return venv
    for attempt in range(1, attempts + 1):               # an index serves a new file with a lag
        try:
            run([py, "-m", "pip", "install", "--no-cache-dir", "--index-url", index,
                 f"{NAME}=={version}"], env, work, timeout=300)
            return venv
        except SmokeError:
            if attempt == attempts:
                raise
            time.sleep(30)
    raise AssertionError("unreachable")


def check_installed(venv: str, version: str, env: dict, work: str) -> list[str]:
    py, probe = venv_bin(venv, "python"), venv_bin(venv, "probe")
    done = []
    out = run([probe, "--version"], env, work).stdout.strip()
    check(out == f"{NAME} {version} (wire protocol 1)", f"probe --version printed {out!r}")
    done.append(f"probe --version: {out}")

    run([probe, "demo"], env, work, timeout=180)
    done.append("probe demo: rc 0")
    run([venv_bin(venv, "probe-bridge"), "--help"], env, work)
    done.append("probe-bridge --help: rc 0")

    # The example target from the installed wheel, as the getting-started pages run it.
    target = subprocess.Popen([py, "-I", "-m", "espilon_probe.examples.toy_target", "--listen",
                               "127.0.0.1:0"], env=env, cwd=work,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              stdin=subprocess.DEVNULL, text=True)
    try:
        line = target.stdout.readline().split()
        check(len(line) == 2 and line[0] == "PROBE_BRIDGE_LISTENING" and line[1].isdigit(),
              f"espilon_probe.examples.toy_target did not announce a port: {line}")
        info = run([probe, "info"], {**env, "ESP_PROBE": f"tcp://127.0.0.1:{line[1]}"},
                   work).stdout
        check("protocol: ble" in info and f"server: probe-bridge/{version}" in info,
              f"probe info against the toy target printed {info.strip()!r}")
    finally:
        target.terminate()
        target.wait(timeout=10)
    done.append("probe info against python -m espilon_probe.examples.toy_target: rc 0")

    purelib = run([py, "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
                  env, work).stdout.strip()
    script = os.path.join(REPO, "scripts", "check_stdlib_only.py")
    done.append(run([py, "-I", "-S", script, purelib], env, work).stdout.strip())
    return done


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Install the built package in a new venv and run it.")
    ap.add_argument("--dist", default=os.path.join(REPO, "dist"),
                    help="directory holding the wheel and the sdist (default: dist)")
    ap.add_argument("--expect-version", help="default: __version__ of src/espilon_probe")
    ap.add_argument("--from-index", metavar="URL",
                    help="install espilon-probe==VERSION from this simple index instead")
    ap.add_argument("--same-as", metavar="DIR",
                    help="index mode: the index must serve exactly the wheel and sdist in DIR")
    ap.add_argument("--attempts", type=int, default=10,
                    help="index mode: install attempts, 30 s apart (default 10)")
    args = ap.parse_args(argv)
    # Absolute now, against the directory the script was called from: pip and every check run in
    # a scratch directory, where a relative `--dist dist` (release.yml) names nothing.
    args.dist = os.path.abspath(args.dist)
    if args.same_as is not None:
        args.same_as = os.path.abspath(args.same_as)
    try:
        version = args.expect_version or source_version()
        wheel = None
        if args.from_index is None:
            wheel, sdist = artifacts(args.dist, version)
            check_wheel(wheel, version)
            check_sdist(sdist, version)
            print(f"smoke: {os.path.basename(wheel)} and {os.path.basename(sdist)}: "
                  "metadata, extras and contents as expected")
        elif args.same_as is not None:
            for line in check_index_serves(args.from_index, version, args.same_as, args.attempts):
                print(f"smoke: {line}")
        with tempfile.TemporaryDirectory(prefix="probe-smoke-") as work:
            env = {k: v for k, v in os.environ.items()
                   if k not in ("PYTHONPATH", "PYTHONHOME", "ESP_PROBE", "VIRTUAL_ENV")}
            env.update(PIP_DISABLE_PIP_VERSION_CHECK="1", PYTHONDONTWRITEBYTECODE="1",
                       XDG_CONFIG_HOME=os.path.join(work, "config"),
                       ESPILON_PROBE_RUNTIME=os.path.join(work, "runtime"))
            venv = install(work, env, wheel, args.from_index, version, args.attempts)
            for line in check_installed(venv, version, env, work):
                print(f"smoke: {line}")
    except SmokeError as e:
        print(f"smoke: FAIL {e}", file=sys.stderr)
        return 1
    print(f"smoke: PASS {NAME} {version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
