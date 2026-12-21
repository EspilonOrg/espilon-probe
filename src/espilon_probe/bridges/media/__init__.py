"""Bridge media: one module per real medium (serial/pty for the UART pilot).

A medium opens the device/interface named by `--endpoint`, advertises truthful capabilities, and
moves bytes at its spectrum position (a raw byte pump for the stream media, a frame relay for the
packet media, later). Stdlib media (serial, socketcan) carry no dependency; hardware media (ftdi,
openocd, hci, sdr, killerbee) will import their dependency LAZILY inside their own module so the
client core stays stdlib-only (docs/design/02-bridge-contract.md section 4).
"""

from __future__ import annotations

import sys
import time

# How often a medium whose receive buffer stays full says so again, in seconds. The first drop is
# said at once; after it, one line per interval at most, with what was dropped since the last one.
# A bridge that runs as a service in front of a chatty board nobody reads is in that state for
# good: one line per read chunk was about 177 lines a second, 15 million a day in the journal.
DROP_NOTE_INTERVAL = 60.0


class DropNote:
    """Says on stderr that a medium's receive buffer is full and drops its oldest data, at a bounded
    rate, and never under the medium's lock.

    `due(n, total)` is called under the lock with the count just dropped and the running total; it
    only does arithmetic and returns the line to print now, or None. `say(line)` prints it, called
    by the medium after it released the lock: a stderr that blocks (a pipe nobody drains, a paused
    terminal, a slow journal) then holds the reader thread at most, never `peek()`, `consume()` or a
    client's session. A stderr that fails (a closed pipe) is ignored: a note must never end the
    reader, which would read as the line being gone."""

    def __init__(self, first: str, again: str, interval: float = DROP_NOTE_INTERVAL,
                 clock=time.monotonic):
        self._first, self._again = first, again
        self._interval = interval
        self._clock = clock
        self._last: float | None = None
        self._since = 0

    def due(self, n: int, total: int) -> str | None:
        self._since += n
        now = self._clock()
        if self._last is None:
            line = self._first.format(total=total)
        elif now - self._last >= self._interval:
            line = self._again.format(since=self._since, total=total)
        else:
            return None
        self._last, self._since = now, 0
        return line

    @staticmethod
    def say(line: str | None) -> None:
        if line is None:
            return
        try:
            print(line, file=sys.stderr, flush=True)
        except (OSError, ValueError):
            pass
