"""The ESP32-C6 console's USB-Serial-JTAG send (usj_tx.h), compiled and run on the host.

The P6 session froze the C6 console with any response longer than 256 bytes: in ESP-IDF v5.3.2,
`usb_serial_jtag_write_bytes()` is one all-or-nothing `xRingbufferSend()`, so a buffer larger than
the driver's TX ring returns 0 forever, and the old send looped on that 0. This test compiles the
EXACT header the firmware includes against a C model of that driver (all-or-nothing, a fixed ring,
a host that drains it at its own pace) and holds the send to three properties: everything arrives in
order while the host reads, no driver call is ever larger than a chunk, and a host that stops
reading ends the send in bounded time instead of hanging.

Needs a host C compiler; skips without one.
"""

from __future__ import annotations

import pathlib
import shutil
import subprocess

import pytest

_HDR_DIR = (pathlib.Path(__file__).resolve().parent.parent / "conformance" / "hardware" /
            "uart-console-esp32" / "main")

_HARNESS = r"""
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "usj_tx.h"

static size_t cap, used, drain_per_yield, max_call, writes;
static int partial;                 /* 1: accept half of what fits instead of all-or-nothing */
static uint32_t clock_ms;
static unsigned char wire[1 << 16];
static size_t wire_len;

/* The host side: takes bytes out of the ring, in order. */
static void host_drain(size_t n)
{
    if (n > used) n = used;
    used -= n;
}

/* The IDF v5.3.2 driver model: the bytes go to the ring whole or not at all, never more than cap. */
static int model_write(const void *p, size_t n)
{
    writes++;
    if (n > max_call) max_call = n;
    if (partial) {
        size_t room = cap - used, take = n / 2 ? n / 2 : 1;
        if (take > room) take = room;
        if (!take) return 0;
        memcpy(wire + wire_len, p, take); wire_len += take; used += take;
        return (int)take;
    }
    if (n > cap - used) return 0;
    memcpy(wire + wire_len, p, n); wire_len += n; used += n;
    return (int)n;
}

static void model_yield(void) { clock_ms += 1; host_drain(drain_per_yield); }
static uint32_t model_now(void) { return clock_ms; }

int main(int argc, char **argv)
{
    if (argc != 5) return 2;
    size_t len = (size_t)atoi(argv[1]);
    cap = (size_t)atoi(argv[2]);
    drain_per_yield = (size_t)atoi(argv[3]);
    partial = atoi(argv[4]);
    unsigned char *src = malloc(len);
    for (size_t i = 0; i < len; i++) src[i] = (unsigned char)(i * 7 + 3);
    size_t sent = usj_tx_all(src, len, model_write, model_yield, model_now, 1000);
    int in_order = wire_len == sent && memcmp(wire, src, sent) == 0;
    printf("%zu %zu %d %u %zu\n", sent, max_call, in_order, clock_ms, writes);
    return 0;
}
"""


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    cc = shutil.which("cc") or shutil.which("gcc")
    if cc is None:
        pytest.skip("no host C compiler")
    d = tmp_path_factory.mktemp("usj")
    (d / "h.c").write_text(_HARNESS)
    exe = d / "h"
    subprocess.run([cc, "-std=c11", "-Wall", "-Wextra", "-Werror", f"-I{_HDR_DIR}",
                    str(d / "h.c"), "-o", str(exe)], check=True)

    def run(length, cap, drain, partial=0):
        out = subprocess.run([str(exe), str(length), str(cap), str(drain), str(partial)],
                             capture_output=True, text=True, check=True, timeout=10).stdout.split()
        sent, max_call, in_order, clock, writes = map(int, out)
        return {"sent": sent, "max_call": max_call, "in_order": bool(in_order),
                "clock_ms": clock, "writes": writes}
    return run


@pytest.mark.parametrize("length", [1, 255, 256, 257, 300, 2048 + 20, 4096])
@pytest.mark.parametrize("cap", [256, 4096])
def test_everything_arrives_in_order_while_the_host_reads(harness, length, cap):
    r = harness(length, cap, drain=64)
    assert r["sent"] == length and r["in_order"], r
    assert r["max_call"] <= 256                           # every call fits the default ring


def test_short_writes_are_resumed_not_repeated(harness):
    r = harness(3000, 256, drain=64, partial=1)
    assert r["sent"] == 3000 and r["in_order"], r


def test_a_host_that_stops_reading_ends_the_send_in_bounded_time(harness):
    # Nothing is drained: the first chunk fills the ring, then no progress. The send must return
    # (the old loop spun here forever), after the stall bound, having queued only what fitted.
    r = harness(3000, 256, drain=0)
    assert r["sent"] == 256 and r["in_order"], r
    assert 1000 <= r["clock_ms"] <= 1001, r


def test_the_chunk_fits_the_default_driver_ring():
    text = (_HDR_DIR / "usj_tx.h").read_text(encoding="utf-8")
    assert "#define USJ_TX_CHUNK 256" in text               # IDF default tx_buffer_size is 256
    src = (_HDR_DIR / "uart_console.c").read_text(encoding="utf-8")
    assert "_Static_assert(USJ_TX_CHUNK <= USJ_TX_BUF" in src
    assert "#define UART_RX_BUF  8192" in src               # holds a whole 4 KiB burst (S08)
