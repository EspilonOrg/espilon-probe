"""A player's session with the installed wheel, on whatever host runs it (Linux, macOS, Windows).

    python .github/smoke_session.py [--dist DIR]

`scripts/smoke_wheel.py` proves the package (metadata, `probe --version`, `probe demo`, one
`probe info` over tcp://). This drives the verbs a player uses against a lab, every one over
tcp:// to the shipped example targets, from a NEW venv holding only the wheel in DIR (default
`dist`), from a scratch directory with no PYTHONPATH:

  - espilon_probe.examples.toy_target, run from the installed wheel: info, scan, gatt enum, gatt
    read, gatt write, gatt read again (the door is "locked", then "open"), and `wirecheck --strict`
    against it;
  - espilon_probe.examples.can_target, likewise: sniff to a pcap (classic pcap, link type 227, read back with the
    installed package), replay that pcap, can send of an OBD-II request, can dump of the answer
    (0x7e8 in the capture);
  - what this host refuses (core/platforms.py) is one `probe:` line and exit 1, from the real
    entry point: on Windows socketcan, hci and ftdi, on macOS socketcan and hci;
  - on Windows, `probe --backend serial --target COM250` goes through the real launcher, a
    detached daemon and the COM-port medium, and the port that does not exist is one line.

Both CI services run it (.github/workflows/ci.yml, .gitlab-ci.yml). Every failure is one
`session: FAIL` line and exit 1; nothing is skipped. Stdlib only.
"""

from __future__ import annotations

import argparse
import glob
import os
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class SessionError(Exception):
    pass


def check(cond: bool, what: str) -> None:
    if not cond:
        raise SessionError(what)


def venv_bin(venv: str, name: str) -> str:
    sub = "Scripts" if os.name == "nt" else "bin"
    return os.path.join(venv, sub, name + (".exe" if os.name == "nt" else ""))


def run(argv, env, cwd, timeout=120, ok=(0,)):
    try:
        r = subprocess.run(argv, env=env, cwd=cwd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout,
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise SessionError(f"{' '.join(argv)}: no exit within {timeout}s")
    if r.returncode not in ok:
        tail = (r.stderr or r.stdout).strip().splitlines()[-5:]
        raise SessionError(f"{' '.join(argv)}: rc {r.returncode}: " + " | ".join(tail))
    return r


class Target:
    """An example target the wheel ships, started with the venv's Python on a free loopback port."""

    def __init__(self, py: str, name: str, env: dict, cwd: str):
        module = f"espilon_probe.examples.{name}"
        self.proc = subprocess.Popen([py, "-I", "-m", module, "--listen", "127.0.0.1:0"], env=env,
                                     cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     stdin=subprocess.DEVNULL, text=True)
        line = self.proc.stdout.readline().split()
        if not (len(line) == 2 and line[0] == "PROBE_BRIDGE_LISTENING" and line[1].isdigit()):
            self.close()
            raise SessionError(f"{module} did not announce a port: {line}")
        self.url = f"tcp://127.0.0.1:{line[1]}"

    def close(self) -> None:
        self.proc.terminate()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=10)
        self.proc.stdout.close()


def ble_session(py, probe, env, work) -> list[str]:
    toy = Target(py, "toy_target", env, work)
    try:
        e = {**env, "ESP_PROBE": toy.url}
        info = run([probe, "info"], e, work).stdout
        check("protocol: ble" in info, f"probe info printed {info.strip()!r}")
        scan = run([probe, "scan"], e, work).stdout
        check("demo-door-lock" in scan, f"probe scan printed {scan.strip()!r}")
        enum = run([probe, "gatt", "enum"], e, work).stdout
        check("0x0003" in enum and "0x0002" in enum, f"probe gatt enum printed {enum.strip()!r}")
        before = run([probe, "gatt", "read", "0x0003"], e, work).stdout
        run([probe, "gatt", "write", "0x0002", "01"], e, work)
        after = run([probe, "gatt", "read", "0x0003"], e, work).stdout
        check("locked" in before and "open" in after,
              f"gatt read before/after the key: {before.strip()!r} / {after.strip()!r}")
        verdict = run([py, "-m", "espilon_probe.bridges.wirecheck", "--strict", toy.url],
                      env, work).stdout
        check("FAIL" not in verdict, f"wirecheck --strict: {verdict.strip()[-300:]!r}")
    finally:
        toy.close()
    return ["toy_target over tcp://: info, scan, gatt enum/read/write/read (locked -> open)",
            "wirecheck --strict against toy_target: rc 0"]


def can_session(py, probe, env, work) -> list[str]:
    bus = Target(py, "can_target", env, work)
    try:
        e = {**env, "ESP_PROBE": bus.url}
        cap = os.path.join(work, "bus.pcap")
        run([probe, "sniff", "-w", cap, "-t", "1"], e, work)
        with open(cap, "rb") as fh:
            head = fh.read(24)
        check(head[:4] == bytes.fromhex("d4c3b2a1") and int.from_bytes(head[20:24], "little") == 227,
              f"bus.pcap header is {head.hex()}, not a little-endian classic pcap of link type 227")
        n = run([py, "-c", "import sys; from espilon_probe.core.frame import read_pcap; "
                           "print(len(read_pcap(sys.argv[1])[1]))", cap], env, work).stdout
        check(n.strip().isdigit() and int(n) > 0, f"bus.pcap holds {n.strip()!r} frame(s)")
        replay = run([probe, "replay", "-r", cap], e, work).stdout
        check(f"replayed {int(n)} frame(s)" in replay, f"probe replay printed {replay.strip()!r}")
        run([probe, "can", "send", "0x7df", "02010c"], e, work)
        ans = os.path.join(work, "answer.pcap")
        run([probe, "can", "dump", "-w", ans, "-c", "20"], e, work)
        ids = run([py, "-c", "import sys; from espilon_probe.core.frame import read_pcap; "
                             "from espilon_probe.protocols import can; "
                             "print(' '.join(hex(can.decode_frame(f)[0]) "
                             "for f in read_pcap(sys.argv[1])[1]))", ans], env, work).stdout
        check("0x7e8" in ids.split(), f"no 0x7e8 answer in answer.pcap: {ids.strip()!r}")
    finally:
        bus.close()
    return [f"can_target over tcp://: sniff -> pcap ({int(n)} frames, link type 227), replay, "
            "can send 0x7df, can dump with the 0x7e8 answer"]


def refusals(py, probe, env, work) -> list[str]:
    """What this host refuses, checked against the installed table, from the real entry point."""
    table = run([py, "-c", "from espilon_probe.core import platforms as p; "
                           "print(' '.join(n for n in p.LAUNCHED_BACKENDS "
                           "if p.backend_refusal(n)))"], env, work).stdout.split()
    expected = (["socketcan", "hci", "ftdi"] if os.name == "nt"
                else ["socketcan", "hci"] if sys.platform == "darwin" else [])
    check(table == expected, f"this host refuses {table}, expected {expected}")
    done = []
    for name in table:
        r = run([probe, "--backend", name, "--target", "x", "info"], env, work, ok=(1,))
        lines = r.stderr.strip().splitlines()
        check(len(lines) == 1 and lines[0].startswith(f"probe: backend '{name}' "),
              f"--backend {name} printed {r.stderr.strip()!r}")
        done.append(f"--backend {name}: one line, rc 1")
    if os.name == "nt":
        r = run([probe, "--backend", "serial", "--target", "com250", "info"], env, work, ok=(1,))
        lines = r.stderr.strip().splitlines()
        # The bridge's own reason first, then which process said it (rc6, tests/
        # test_rc6_review_nits.py): the line names the port once, says why, and that the daemon
        # the launcher started exited.
        check(len(lines) == 1
              and lines[0].startswith("probe: cannot connect: cannot open serial endpoint "
                                      "'COM250': no such port")
              and lines[0].endswith("(the serial bridge exited, code 1)"),
              f"--backend serial --target com250 printed {r.stderr.strip()!r}")
        done.append("--backend serial --target com250: launcher, daemon, COM medium, one line")
    return done or ["no backend refused on this host"]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="A player's session with the installed wheel.")
    ap.add_argument("--dist", default=os.path.join(REPO, "dist"),
                    help="directory holding the built wheel (default: dist)")
    args = ap.parse_args(argv)
    try:
        wheels = [os.path.abspath(w) for w in glob.glob(os.path.join(args.dist, "*.whl"))]
        check(len(wheels) == 1, f"{args.dist} must hold exactly one wheel, holds {wheels}")
        with tempfile.TemporaryDirectory(prefix="probe-session-") as work:
            env = {k: v for k, v in os.environ.items()
                   if k not in ("PYTHONPATH", "PYTHONHOME", "ESP_PROBE", "VIRTUAL_ENV")}
            env.update(PIP_DISABLE_PIP_VERSION_CHECK="1", PYTHONDONTWRITEBYTECODE="1",
                       XDG_CONFIG_HOME=os.path.join(work, "config"),
                       ESPILON_PROBE_RUNTIME=os.path.join(work, "runtime"))
            venv = os.path.join(work, "venv")
            run([sys.executable, "-m", "venv", venv], env, work)
            py, probe = venv_bin(venv, "python"), venv_bin(venv, "probe")
            run([py, "-m", "pip", "install", "--no-index", wheels[0]], env, work, timeout=300)
            print(f"session: {os.path.basename(wheels[0])} installed on {sys.platform}, "
                  f"python {sys.version.split()[0]}")
            for step in (ble_session, can_session, refusals):
                for line in step(py, probe, env, work):
                    print(f"session: {line}")
    except SessionError as e:
        print(f"session: FAIL {e}", file=sys.stderr)
        return 1
    print("session: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
