"""`python -m conformance.run_gatt [--virtual-only] <tape.json>` - the BLE GATT conformance runner.

The TRANSACTION-shape counterpart to run.py (UART) and run_can.py (CAN). The observable is stdout +
exit code (like UART, not the pcap CAN uses): the `probe gatt` CLI renders the op result to stdout
(enum rows, read value, write ack) and an ATT error to stderr with a nonzero exit, so the comparator
is essentially runner.normalize plus a stderr-aware content check for the ATT errors.

TWO legs, and a DELIBERATE asymmetry vs CAN (docs/design/ble-gatt.md sections 0.3, 4.6):

  - `--virtual-only` (the CI GATE): play the tape against ONLY the virtual GATT bridge (GattServer
    behind GattOpMedium over _serve_op). Needs nothing but stdlib - no bleak, no BlueZ, no hardware -
    so it runs anywhere. This is the virtual-self-consistent bar: it proves _serve_op + GattServer
    end to end over the SHIPPED client, and the tape's per-step `exit` / `expect` / `expect_stderr`
    are the oracle (there is no second software leg to diff against).

  - full mode (the SPOT-CHECK): virtual == the real host-adapter<->ESP32 leg. BLE has NO software
    loopback (no "vble"), so this needs the [hci] extra AND the flashed reference peripheral
    (conformance/hardware/gatt-peripheral-esp32/) and is a GATED spot-check on the dev box, NOT a CI
    gate. When either prerequisite is absent it prints the setup hint and exits 77 (the automake skip
    code), never fails - the same clean-skip contract as conformance-can on a missing vcan0.

The real leg keys characteristics by UUID (docs/design/ble-gatt.md section 3.4, the documented
fallback) until the silicon layout is recorded into ble_attrs: the peripheral's stack assigns the
handles, so the tape's pilot handles are translated through the shared table to the handles a
discovery `gatt enum` reports, and the enum step is compared as {uuid: props}. Every other step
(value, ATT error, exit code, stderr) is compared exactly, and the tape oracle must hold on BOTH
sides. Anything that cannot be translated authoritatively (a missing or duplicated UUID, a handle
outside the table, an enum line that does not parse) fails loud; nothing is guessed.

Exit codes: 0 pass, 1 a diff/oracle mismatch, 2 a bring-up error, 77 the real leg's prerequisites
are absent (a skip, not a failure).
"""

from __future__ import annotations

import copy
import re
import sys

from . import ble_attrs
from .gatt_server import GattServer
from .runner import StepResult, load_tape, normalize, run_tape
from .virtual_gatt_bridge import VirtualGattBridge


def _has_hci() -> bool:
    """True iff a BlueZ adapter is usable AND `import bleak` succeeds - the real leg's prerequisites.

    Conservative: any failure (no bleak, no adapter, no permission) returns False so the real leg
    SKIPS cleanly rather than erroring. The first guard of the real leg in main(), mirroring
    run_can._has_vcan."""
    try:
        import bleak  # noqa: F401
    except ImportError:
        return False
    try:
        import socket
        # A BlueZ HCI socket proves an adapter/stack is present without opening a device.
        s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_RAW, socket.BTPROTO_HCI)  # type: ignore[attr-defined]
        s.close()
        return True
    except (OSError, AttributeError):
        return False


def _esp32_addresses(scan=None) -> list[str]:
    """The BLE addresses of every advertising reference peripheral (name `probe-gatt` AND
    manufacturer data 0xFFFF + `pilot`, see hci_adapter.matches_reference). Raises if the scan itself
    fails; `scan` is injectable for tests."""
    from .hci_adapter import find_reference_peripherals
    return find_reference_peripherals(scan)


def _esp32_present(scan=None) -> bool:
    """True iff the reference GATT peripheral is advertising right now. Conservative: a scan that
    fails (no adapter, adapter off, no permission) is "not present", so the real leg SKIPS rather
    than running against a board that is not there. It never runs a leg; main() does, with the
    address this scan found."""
    try:
        return bool(_esp32_addresses(scan))
    except Exception:
        return False


def check_virtual(results, steps) -> tuple[bool, str]:
    """The virtual-self-consistent oracle: each step's exit code matches the tape's `exit`, each
    `expect` substring is present in stdout, and each `expect_stderr` substring is present in stderr.

    The stderr check is what makes the ATT-error path a HARD assertion (an error rendered to stderr
    with a nonzero exit), so a "the tool rendered nothing / exited zero" regression on an error step
    cannot pass green - the transaction analogue of the UART harness's expect-content check."""
    lines: list[str] = []
    ok = True
    if len(results) != len(steps):
        return False, f"step count differs: results={len(results)} tape={len(steps)}"

    lines.append(f"{'step':<4} {'argv':<26} {'stdout':<18} exit  result")
    lines.append("-" * 70)
    for i, (res, step) in enumerate(zip(results, steps)):
        want_exit = step.get("exit", 0)
        step_ok = res.exit_code == want_exit
        for want in step.get("expect", []):
            if want not in res.stdout:
                step_ok = False
                lines.append(f"  step {i} ({' '.join(res.argv)}): missing {want!r} in "
                             f"stdout={res.stdout!r}")
        for want in step.get("expect_stderr", []):
            if want not in res.stderr:
                step_ok = False
                lines.append(f"  step {i} ({' '.join(res.argv)}): missing {want!r} in "
                             f"stderr={res.stderr!r}")
        if res.exit_code != want_exit:
            lines.append(f"  step {i} ({' '.join(res.argv)}): exit {res.exit_code} != "
                         f"expected {want_exit}")
        ok = ok and step_ok
        stdout, code = normalize(res)
        lines.append(f"{i:<4} {_argv(res.argv):<26} {_show(stdout):<18} {code:<5} "
                     f"{'OK' if step_ok else 'FAIL'}")

    lines.append("-" * 70)
    lines.append(f"\nRESULT: {'PASS (virtual self-consistent, content present)' if ok else 'FAIL'}")
    return ok, "\n".join(lines)


def run_virtual_only(tape_path: str) -> tuple[list, list[dict]]:
    """Play the tape against ONLY the virtual GATT bridge (no bleak / no BlueZ / no hardware). Proves
    the transaction serve path + the model end to end over the shipped client."""
    tape = load_tape(tape_path)
    steps = tape["steps"]
    with VirtualGattBridge(GattServer()) as virtual:
        results = run_tape(virtual.backend, virtual.target, steps, env=virtual.env)
    return results, steps


# --- the real leg: UUID-keyed until the silicon layout is recorded (module docstring) -------------

_VENDOR_SUFFIX = ble_attrs.uuid(0)[8:]                 # "-e5b1-4f00-9c00-70726f626500"
_SIG_SUFFIX = "-0000-1000-8000-00805f9b34fb"          # Bluetooth SIG base: GAP/GATT boilerplate
_ENUM_ROW = re.compile(r"^0x([0-9a-f]{4})  ([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-"
                       r"[0-9a-f]{12})(?:  (\S+))?$")
_INT_HANDLE = re.compile(r"^(0[xX][0-9a-fA-F]+|[0-9]+)$")
_UUID128 = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                      r"[0-9a-fA-F]{12}$")


class LayoutError(ValueError):
    """The real peripheral's layout cannot be matched to the shared table authoritatively."""


def parse_enum(stdout: str) -> list[tuple[int, str, frozenset]]:
    """Parse `probe gatt enum` output into (handle, lowercase uuid, props set). Strict: a non-empty
    line that is not exactly the CLI's row format raises, never skipped."""
    rows = []
    for line in stdout.splitlines():
        if not line.strip():
            continue
        m = _ENUM_ROW.match(line.strip().lower())
        if not m:
            raise LayoutError(f"unparseable gatt enum line: {line!r}")
        props = frozenset(p for p in (m.group(3) or "").split(",") if p)
        rows.append((int(m.group(1), 16), m.group(2), props))
    return rows


def handle_map(real_rows) -> dict[int, int]:
    """Map each pilot handle of the shared table to the handle the real peripheral reports for the
    SAME uuid. Every table uuid must appear exactly once on the real side."""
    out: dict[int, int] = {}
    for attr in ble_attrs.CHARACTERISTICS:
        hits = [h for h, u, _p in real_rows if u == attr.uuid.lower()]
        if len(hits) != 1:
            raise LayoutError(f"the peripheral reports {len(hits)} characteristic(s) with uuid "
                              f"{attr.uuid}, expected exactly 1")
        out[attr.handle] = hits[0]
    return out


def remap_steps(steps: list[dict], hmap: dict[int, int]) -> list[dict]:
    """The tape with each pilot handle replaced by the real one: the handle operand of every
    `gatt read` / `gatt write`, and any `expect` entry that is exactly a pilot handle literal (the
    enum step lists handles). A full 128-bit uuid operand is left alone (the client resolves it);
    any other operand, or a handle outside the table, raises: it cannot be translated."""
    out = copy.deepcopy(steps)
    literals = {f"0x{v:04x}": f"0x{r:04x}" for v, r in hmap.items()}
    for step in out:
        argv = [str(a) for a in step.get("argv", [])]
        if len(argv) >= 2 and argv[0] == "gatt" and argv[1] in ("read", "write"):
            idx = next((i for i in range(2, len(argv)) if not argv[i].startswith("--")), None)
            if idx is None:
                raise LayoutError(f"tape step has no handle operand: {argv}")
            operand = argv[idx]
            if _INT_HANDLE.match(operand):
                h = int(operand, 0)
                if h not in hmap:
                    raise LayoutError(f"tape handle 0x{h:04x} is not in the shared table; "
                                      "it cannot be translated to the peripheral's layout")
                argv[idx] = f"0x{hmap[h]:04x}"
            elif not _UUID128.match(operand):
                raise LayoutError(f"tape operand {operand!r} is neither a handle nor a 128-bit uuid")
            step["argv"] = argv
        if "expect" in step:
            exp = step["expect"] if isinstance(step["expect"], list) else [step["expect"]]
            step["expect"] = [literals.get(e, e) for e in exp]
    return out


def _is_enum(argv: list[str]) -> bool:
    return argv[:2] == ["gatt", "enum"]


def _vendor_table(rows, side: str, problems: list[str]) -> dict[str, frozenset]:
    """{uuid: props} of the vendor characteristics. A SIG-base row (GAP/GATT boilerplate a stack
    may expose) is set aside; any other non-vendor row, or a duplicated uuid, is a problem."""
    table: dict[str, frozenset] = {}
    for _h, u, props in rows:
        if u.endswith(_VENDOR_SUFFIX):
            if u in table:
                problems.append(f"{side}: uuid {u} listed twice")
            table[u] = props
        elif not u.endswith(_SIG_SUFFIX):
            problems.append(f"{side}: unexpected characteristic {u}")
    return table


def compare_real(virtual: list[StepResult], real: list[StepResult], steps: list[dict],
                 real_steps: list[dict]) -> tuple[bool, str]:
    """virtual == real, UUID-keyed on the enum step, exact elsewhere, oracle on both sides."""
    if len(virtual) != len(real) or len(virtual) != len(steps):
        return False, (f"step count differs: virtual={len(virtual)} real={len(real)} "
                       f"tape={len(steps)}")
    lines: list[str] = []
    ok = True
    for i, (v, r) in enumerate(zip(virtual, real)):
        problems: list[str] = []
        if v.exit_code != r.exit_code:
            problems.append(f"exit virtual={v.exit_code} real={r.exit_code}")
        if v.stderr != r.stderr:
            problems.append(f"stderr virtual={v.stderr!r} real={r.stderr!r}")
        if _is_enum(v.argv):
            try:
                vt = _vendor_table(parse_enum(v.stdout), "virtual", problems)
                rt = _vendor_table(parse_enum(r.stdout), "real", problems)
                if vt != rt:
                    problems.append(f"enum by uuid differs: virtual={_table(vt)} real={_table(rt)}")
            except LayoutError as e:
                problems.append(str(e))
        elif v.stdout != r.stdout:
            problems.append(f"stdout virtual={v.stdout!r} real={r.stdout!r}")
        ok = ok and not problems
        lines.append(f"{i:<4} {_argv(v.argv):<26} {_show(v.stdout):<18} "
                     f"{'OK' if not problems else 'DIFFER'}")
        lines.extend(f"       {p}" for p in problems)

    v_ok, v_report = check_virtual(virtual, steps)
    r_ok, r_report = check_virtual(real, real_steps)
    ok = ok and v_ok and r_ok
    lines.append("-" * 70)
    lines.append(f"tape oracle on virtual: {'OK' if v_ok else 'FAIL'}; on real: "
                 f"{'OK' if r_ok else 'FAIL'}")
    for label, good, report in (("virtual", v_ok, v_report), ("real", r_ok, r_report)):
        if not good:
            lines.extend(f"  [{label}] {ln}" for ln in report.splitlines() if ln.startswith("  step"))
    lines.append(f"\nRESULT: {'PASS (virtual == real by uuid, content present)' if ok else 'FAIL'}")
    return ok, "\n".join(lines)


def run_real(tape_path: str, real_side) -> tuple[bool, str]:
    """Play the tape on the virtual bridge and on `real_side` (an HciRealSide, or any side with
    backend/target/env), translating handles through a discovery enum, then compare."""
    virtual_results, steps = run_virtual_only(tape_path)
    with real_side as real:
        discovery = run_tape(real.backend, real.target, [{"argv": ["gatt", "enum"]}],
                             env=real.env)[0]
        if discovery.exit_code != 0:
            raise RuntimeError(f"discovery `gatt enum` failed on {real.target!r}: "
                               f"{discovery.stderr.strip() or discovery.stdout.strip()}")
        try:
            rows = parse_enum(discovery.stdout)
            hmap = handle_map(rows)
            real_steps = remap_steps(steps, hmap)
        except LayoutError as e:
            return False, (f"the peripheral does not serve the shared table: {e}\n"
                           f"discovery enum:\n{discovery.stdout}\nRESULT: FAIL")
        real_results = run_tape(real.backend, real.target, real_steps, env=real.env)
    ok, report = compare_real(virtual_results, real_results, steps, real_steps)
    layout = ", ".join(f"{a.uuid[4:8]}->0x{hmap[a.handle]:04x}"
                       for a in ble_attrs.CHARACTERISTICS)
    return ok, f"real layout (record-then-encode, uuid short -> handle): {layout}\n{report}"


def _table(t: dict[str, frozenset]) -> str:
    return "{" + ", ".join(f"{u[4:8]}:{'+'.join(sorted(p))}" for u, p in sorted(t.items())) + "}"


def _argv(argv: list[str]) -> str:
    s = " ".join(argv)
    return s if len(s) <= 26 else s[:23] + "..."


def _show(stdout: str) -> str:
    r = repr(stdout)
    return r if len(r) <= 16 else r[:13] + "...'"


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    virtual_only = "--virtual-only" in args
    args = [a for a in args if a != "--virtual-only"]
    real_target = None
    if "--real-target" in args:
        i = args.index("--real-target")
        if i + 1 >= len(args):
            print("conformance-gatt: --real-target needs a BLE address", file=sys.stderr)
            return 2
        real_target = args[i + 1]
        del args[i:i + 2]
    if not args:
        print("usage: python -m conformance.run_gatt [--virtual-only] [--real-target ADDR] "
              "<tape.json>", file=sys.stderr)
        return 2
    tape_path = args[0]

    if not virtual_only:
        # The real host-adapter<->ESP32 spot-check: skip cleanly (exit 77) unless the [hci] extra
        # AND the flashed reference peripheral are both present.
        if not _has_hci():
            return _skip("no [hci] extra / BlueZ adapter")
        if real_target is None:
            try:
                found = _esp32_addresses()
            except Exception as e:
                return _skip(f"the presence scan failed ({e})")
            if not found:
                return _skip("no advertising reference peripheral (probe-gatt, mfg ffff+pilot)")
            if len(found) > 1:
                print(f"conformance-gatt-real: {len(found)} reference peripherals advertise "
                      f"({', '.join(found)}); power all but one off, or pass "
                      "--real-target <address>.", file=sys.stderr)
                return 2
            real_target = found[0]
        from .hci_adapter import HciRealSide
        try:
            ok, report = run_real(tape_path, HciRealSide(real_target))
        except RuntimeError as e:
            print(f"conformance-gatt-real: {e}", file=sys.stderr)
            return 2
        print(f"real peripheral: {real_target}")
        print(report)
        return 0 if ok else 1

    try:
        results, steps = run_virtual_only(tape_path)
    except RuntimeError as e:
        print(f"conformance-gatt: {e}", file=sys.stderr)
        return 2
    ok, report = check_virtual(results, steps)
    print(report)
    return 0 if ok else 1


def _skip(reason: str) -> int:
    print(f"conformance-gatt-real: {reason}; skipping the virtual==real spot-check.",
          file=sys.stderr)
    print("  install the extra: pip install 'espilon-probe[hci]', flash "
          "conformance/hardware/gatt-peripheral-esp32/, then re-run without --virtual-only.",
          file=sys.stderr)
    return 77                               # automake skip code: a skip, not a failure


if __name__ == "__main__":
    raise SystemExit(main())
