"""The client fixes of 1.0.0rc4, from the review of the rc3 lot and the docs review v6.

A target with no scheme (`127.0.0.1:5555`) or a blank one under --backend serial, which became a
path in the current directory; a TCP:// scheme in capitals; the placeholders left between chevrons
in client messages (the docs write TEXT, MEDIUM, DEVICE); and the -t value shown as typed.

Each test was seen red against 1.0.0rc3's client (cf58cae) before its fix.
"""

import ast
import os
import pathlib
import re

import pytest

from espilon_probe import cli
from espilon_probe.core import platforms

PKG = pathlib.Path(__file__).resolve().parent.parent / "src" / "espilon_probe"


def _usage(argv, capsys):
    with pytest.raises(SystemExit) as ei:
        cli.main(argv)
    assert ei.value.code == 2
    return capsys.readouterr().err.strip()


@pytest.mark.parametrize("target", ["127.0.0.1:5555", "localhost:41000", "espilon.net:41022"])
def test_a_host_and_port_without_a_scheme_is_refused_with_the_fix(capsys, target, linux_host):
    err = _usage(["--backend", "serial", "--target", target, "uart", "read"], capsys)
    assert err == (f"probe: '{target}' looks like a network address (HOST:PORT), not a serial "
                   f"device: drop --backend serial and write it --target tcp://{target} (a file "
                   f"of that name here: --target ./{target})"), err
    assert os.getcwd() not in err


@pytest.mark.parametrize("target", [" ", "\t", "  \n"])
def test_a_blank_target_is_empty(capsys, target):
    err = _usage(["--backend", "serial", "--target", target, "info"], capsys)
    assert err.startswith("probe: --target is empty"), err


@pytest.mark.parametrize("target", [" ", "\t\n"])
def test_a_blank_serial_target_from_anywhere_is_empty(target):
    """The launcher refuses it too, whoever gives it (a `probe use` default, a caller of the
    backend), not only the command line, which refuses it first."""
    with pytest.raises(ValueError, match="the serial target is empty"):
        platforms.serial_target(target, "posix")


@pytest.mark.parametrize("target", ["TCP://127.0.0.1:5555", "Tcp://h:1", "udp://h:1"])
def test_any_scheme_under_the_serial_backend_is_a_network_address(target):
    with pytest.raises(ValueError, match="is a network address, not a serial device"):
        platforms.serial_target(target, "posix")


@pytest.mark.parametrize("path", ["/dev/serial/by-path/pci-0000:00:14.0-usb-0:1:1.0-port0",
                                  "./board:1", "/dev/ttyUSB0", "ttyACM0"])
def test_a_device_path_with_colons_is_still_a_path(path):
    assert platforms.serial_target(path, "posix") == os.path.realpath(path)


@pytest.mark.parametrize("target", ["127.0.0.1:5555", " "])
def test_the_rules_hold_on_windows_too(target):
    with pytest.raises(ValueError):
        platforms.serial_target(target, "nt")


def _message_strings():
    """Every string literal of the package that is not a docstring, with its place."""
    for path in sorted(PKG.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docs = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                first = node.body[0] if node.body else None
                if (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
                        and isinstance(first.value.value, str)):
                    docs.add(id(first.value))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                    and id(node) not in docs):
                yield f"{path.relative_to(PKG)}:{node.lineno}", node.value


def test_no_client_message_writes_a_placeholder_between_chevrons():
    """`<text>` pasted into a shell is a redirection; the docs write TEXT, MEDIUM, DEVICE, PORT."""
    found = [f"{where}: {text[:80]!r}" for where, text in _message_strings()
             if re.search(r"<[a-z]", text)]
    assert not found, "\n".join(found)


def test_the_scan_of_message_strings_reads_f_strings_too():
    texts = [t for _, t in _message_strings()]
    assert any("must be a number of seconds from 0 to" in t for t in texts)   # an f-string part
    assert not any(t.startswith("probe-bridge - the generic") for t in texts)   # a docstring


def test_the_console_refusal_names_text_as_the_docs_do():
    from espilon_probe.core import console
    assert "'probe uart send TEXT'" in console.NO_TTY_MESSAGE

