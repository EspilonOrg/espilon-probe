"""The small fixes of 1.0.0rc5, from the review of the rc4 lot (its NITs and surviving mutants).

Targets that still became a path in the current directory under --backend serial (a HOST:PORT
with a space after it, an IPv6 address between brackets), short ports no test pinned, a target
with spaces around it and a blank $ESP_PROBE that got the wrong words, the name argparse gives the
-t type, the keeper that must stop checking once it called its on_lost, and the conformance
harness that left a temporary directory behind and changed the suite's environment.

Each test was seen red against 1.0.0rc4 (12dbe58), or against a mutant of the line it pins.
"""

import os
import threading
import time

import pytest

from espilon_probe import cli
from espilon_probe.backends.virtual import VirtualBackend
from espilon_probe.bridges import cli as bridge_cli
from espilon_probe.core import platforms

from _host import needs_pty


def _usage(argv, capsys):
    with pytest.raises(SystemExit) as ei:
        cli.main(argv)
    assert ei.value.code == 2
    return capsys.readouterr().err.strip()


# --- HOST:PORT under --backend serial -----------------------------------------------------------

@pytest.mark.parametrize("target, bare", [
    ("127.0.0.1:5555 ", "127.0.0.1:5555"),      # a space typed after it
    (" localhost:41000", "localhost:41000"),
    ("[::1]:5555", "[::1]:5555"),               # an IPv6 address between brackets
    ("[fe80::1]:41000", "[fe80::1]:41000"),
    ("host:80", "host:80"),                     # short ports: {1,5}, not {4,5}
    ("host:443", "host:443"),
    ("h:1", "h:1"),
])
def test_more_network_addresses_are_refused_under_the_serial_backend(capsys, target, bare,
                                                                    linux_host):
    err = _usage(["--backend", "serial", "--target", target, "uart", "read"], capsys)
    assert err.startswith(f"probe: '{target}' looks like a network address (HOST:PORT)"), err
    assert f"--target tcp://{bare} " in err, err
    assert os.getcwd() not in err


@pytest.mark.parametrize("path", ["/dev/ttyUSB0", "./[::1]:5555", "/dev/serial/by-id/usb-x:1"])
def test_a_path_is_still_a_path(path):
    assert platforms.serial_target(path, "posix") == os.path.realpath(path)


# --- the tcp:// target: spaces around it, a blank $ESP_PROBE ------------------------------------

def test_a_target_with_spaces_around_it_says_so():
    with pytest.raises(RuntimeError) as ei:
        VirtualBackend(" tcp://127.0.0.1:1")._endpoint()
    msg = str(ei.value)
    assert "spaces around it" in msg and "'tcp://127.0.0.1:1'" in msg, msg
    assert "is not a number" not in msg, msg


def test_a_blank_esp_probe_is_empty_not_a_bad_endpoint(monkeypatch, capsys):
    monkeypatch.setenv("ESP_PROBE", " ")
    monkeypatch.delenv("ESP_PROBE_TARGET", raising=False)
    monkeypatch.delenv("ESP_PROBE_BACKEND", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", os.devnull)       # no `probe use` file
    with pytest.raises(SystemExit) as ei:
        cli.main(["info"])
    said = ei.value.code if isinstance(ei.value.code, str) else capsys.readouterr().err
    assert "the target is empty" in said, said
    assert "bad endpoint" not in said, said


# --- -t: the type argparse names -------------------------------------------------------------------

def test_a_wait_that_is_not_a_number_is_an_invalid_float(capsys):
    err = _usage(["--target", "tcp://127.0.0.1:1", "uart", "read", "-t", "soon"], capsys)
    assert "invalid float value: 'soon'" in err, err
    assert "_float_as_typed" not in err, err


# --- the keeper stops checking once it said the lock is lost -------------------------------------

def test_the_keeper_calls_on_lost_once_and_stops(monkeypatch):
    keeper = bridge_cli._Rendezvous("/dev/null", None, None)
    monkeypatch.setattr(keeper, "ok", lambda: False)
    monkeypatch.setattr(bridge_cli, "KEEP_INTERVAL", 0.02)
    calls = []
    keeper.watch(lambda: calls.append(time.monotonic()))
    time.sleep(0.3)                     # fifteen intervals
    try:
        assert len(calls) == 1, calls
        assert keeper.lost.is_set()
        assert keeper._done.is_set()        # the keeper thread has returned
    finally:
        keeper.close()


def test_stop_waits_for_a_check_in_progress(monkeypatch):
    # stop() promises that nothing is re-written after it returns: a check that is running (a lock
    # being taken back, the announce file being written again) ends first. The rc7 review's
    # stopnowait mutant (stop() never waits) left a keeper inside its check re-writing the
    # announce file after the clean-up had removed it. Here the check blocks until released.
    keeper = bridge_cli._Rendezvous("/dev/null", None, None)
    monkeypatch.setattr(bridge_cli, "KEEP_INTERVAL", 0.01)
    entered, release, order = threading.Event(), threading.Event(), []

    def slow_ok():
        entered.set()
        release.wait(10)
        order.append("check ended")
        return True
    monkeypatch.setattr(keeper, "ok", slow_ok)
    keeper.watch(lambda: None)
    assert entered.wait(10), "the keeper never ran a check"
    stopper = threading.Thread(target=lambda: (keeper.stop(), order.append("stop returned")))
    stopper.start()
    try:
        stopper.join(0.5)
        assert stopper.is_alive(), "stop() returned while a check was still running"
        assert order == []
    finally:
        release.set()
        stopper.join(10)
    assert order == ["check ended", "stop returned"], order
    assert keeper._done.is_set()
    keeper.close()


# --- the conformance harness leaves nothing behind ----------------------------------------------

@needs_pty
def test_the_pty_conformance_side_removes_its_directory_and_restores_the_environment(monkeypatch):
    from conformance.console import Console
    from conformance.pty_adapter import ConformanceRealSide
    monkeypatch.setenv("ESPILON_PROBE_RUNTIME", "/nonexistent/before")
    monkeypatch.delenv("ESPILON_PROBE_BRIDGE_IDLE", raising=False)
    side = ConformanceRealSide(Console())
    side.start()
    try:
        runtime = side._runtime
        assert runtime and os.path.isdir(runtime)
        assert os.environ["ESPILON_PROBE_RUNTIME"] == runtime
    finally:
        side.stop()
    assert not os.path.exists(runtime), runtime
    assert os.environ["ESPILON_PROBE_RUNTIME"] == "/nonexistent/before"
    assert "ESPILON_PROBE_BRIDGE_IDLE" not in os.environ
    assert not [t for t in threading.enumerate() if t.name == "pty-console-device" and t.is_alive()]
