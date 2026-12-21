"""`can` is named the same way everywhere: absent from the wire, present wherever the client offers it.

A CAN server announces `scan, sniff, inject, replay`; the client offers `probe can send/dump` on top
of them. `probe info` lists `can`, so the message that refuses a verb must list it too, and the
wire reference must say the server never announces it.
"""

import pathlib

import pytest

from espilon_probe import cli
from espilon_probe.core.backend import Capabilities
from espilon_probe.core.errors import ProbeError

ROOT = pathlib.Path(__file__).resolve().parent.parent
CAN = Capabilities(protocol="can", transport="virtual", channels=[],
                   verbs=["scan", "sniff", "inject", "replay"])


def test_the_refusal_lists_what_info_lists():
    assert cli._info_verbs(CAN) == ["scan", "sniff", "inject", "replay", "can"]
    with pytest.raises(ProbeError) as e:
        cli._require_verb(CAN, "gatt")
    assert str(e.value) == ("'gatt' is not supported on protocol 'can' "
                            "(supported: scan, sniff, inject, replay, can)")


def test_the_gate_itself_still_reads_the_announced_verbs_only():
    with pytest.raises(ProbeError):
        cli._require_verb(CAN, "can")                 # `can` is never a wire verb
    cli._require_verb(CAN, "sniff")


def test_the_wire_reference_says_the_server_never_announces_can():
    text = (ROOT / "docs" / "reference" / "wire-protocol.md").read_text(encoding="utf-8")
    assert "There is no `can` verb on the wire" in text
    assert "A server never announces `can`" in text
