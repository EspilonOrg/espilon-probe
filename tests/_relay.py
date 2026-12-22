"""A TCP relay in this process that behaves like `ssh -L`, socat or any L4 proxy, for tests.

It terminates TCP on each side and copies bytes between the two connections, by default each read
sent on at once (Nagle off on both sides). `nodelay=False` leaves Nagle on, as socat and many
proxies do: such a relay holds small writes back and adds pauses no bridge can remove.
`stall=(after, seconds)` makes the server-to-client copy pause once, `after` seconds into the
stream, for `seconds`: a retransmit, a Wi-Fi hiccup, a busy hop. When one side ends, in order or
with a reset, the relay ends the other side in order (shutdown for writing, a FIN): that is what such
relays do, and why a reset never crosses one (the rc5 review, 2.3). `drop()` is the tunnel itself
going away (ssh killed, the network path gone): every socket it holds is closed.
"""

from __future__ import annotations

import socket
import threading
import time


class Relay:
    def __init__(self, upstream_port: int, upstream_host: str = "127.0.0.1", *,
                 nodelay: bool = True, stall: tuple[float, float] | None = None):
        self._upstream = (upstream_host, upstream_port)
        self._nodelay = nodelay
        self._stall = stall
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.bind(("127.0.0.1", 0))
        self._srv.listen(4)
        self.port = self._srv.getsockname()[1]
        self._socks: list[socket.socket] = []
        self._lock = threading.Lock()
        self._closed = False
        threading.Thread(target=self._accept, name="relay-accept", daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                near, _ = self._srv.accept()
            except OSError:
                return
            try:
                far = socket.create_connection(self._upstream, timeout=5)
                far.settimeout(None)
            except OSError:
                near.close()
                continue
            if self._nodelay:
                for s in (near, far):
                    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            with self._lock:
                if self._closed:
                    near.close()
                    far.close()
                    return
                self._socks += [near, far]
            for src, dst, stall in ((near, far, None), (far, near, self._stall)):
                threading.Thread(target=self._copy, args=(src, dst, stall), daemon=True).start()

    @staticmethod
    def _copy(src: socket.socket, dst: socket.socket, stall=None) -> None:
        first = None
        while True:
            if stall is not None and first is not None and time.monotonic() - first > stall[0]:
                time.sleep(stall[1])
                stall = None
            try:
                data = src.recv(65536)
            except OSError:
                data = b""                  # a reset on this side: passed on as an orderly end
            if not data:
                try:
                    dst.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
                return
            if first is None:
                first = time.monotonic()
            try:
                dst.sendall(data)
            except OSError:
                return

    def drop(self) -> None:
        """The relay goes away: the listener and every connection it carries are closed."""
        with self._lock:
            self._closed = True
            socks, self._socks = self._socks, []
        for s in [self._srv, *socks]:
            # shutdown first: a close alone does not end a connection another thread is blocked
            # in recv() on (the call keeps the socket alive), so nothing would reach the client.
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                s.close()
            except OSError:
                pass

    close = drop
