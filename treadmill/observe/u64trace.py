"""A C64 Ultimate's bus trace: its debug stream, received and decoded.

The Ultimate sends one 32-bit entry per bus cycle by UDP while its debug
stream runs (``streams/debug:start``, to this host's port 11002 here),
over wired Ethernet only. A datagram is a 16-bit sequence number and 16
reserved bits, then entries, 360 to a full datagram, little-endian:
address (bits 0-15), data (16-23), then the bus lines in the flags byte
(24-31). A C64 Ultimate with firmware 1.1.0, in "6510 Only" mode, sent one
entry per CPU cycle, from source port 6510, with shorter datagrams among
the full ones, and its flags byte was: R/W# (bit 0, 1 for a read), NMI#
(1), IRQ# (2), BA (3), the cartridge select (4, low on every ROML and IO2
access and nowhere else), EXROM# (5), GAME# (6), PHI2 (7, 1 in a CPU
cycle). The Ultimate's documentation and its capture tools
(``tools/dump_bus_trace.c``) put ROM# at bit 2, IRQ# at 3 and BA at 4, but
in a capture of idread bit 3 was low in runs of 43 cycles (a badline's
halt, the CPU's address repeated, $FF on the bus), bit 4 only on cartridge
accesses, and bit 2 throughout, with interrupts off and the CIA's IRQ
held. A read with BA low is one the halted CPU repeats and does not take.

The stream is about 32 Mbit/s, unsolicited UDP from the Ultimate: a host
firewall drops it unless a rule lets UDP to port 11002 in from the
Ultimate's address (Windows on a Public network does). ``start`` waits for
the first datagram and says so when none comes.

``TraceRecorder`` keeps the last ``keep_s`` seconds of datagrams in a ring:
``mark`` and ``since`` give the entries of a window (a sweep's sample),
``tail`` the last entries before a crash (``u64snap``). The Ultimate stops
the stream when it restarts, so ``restart`` starts it again after a power
cycle, and ``last_at`` says how old the newest datagram is.
"""

from __future__ import annotations

import collections
import socket
import threading
import time
from pathlib import Path

import numpy as np

from treadmill.station.u64 import U64, U64Error

TRACE_PORT = 11002
ENTRY = np.dtype([("addr", "<u2"), ("data", "u1"), ("flags", "u1")])
HEADER = 4
READ, NMI, IRQ, BA, CART, EXROM, GAME, PHI2 = (1 << b for b in range(8))    # the flags byte's bits, as seen
PACKETS_PER_S = 3000                # a datagram of 360 cycles about every 0.35 ms at 1 MHz, and headroom
FIRST_S = 2.0                       # the first datagram after the start
KEEP_S = 4.0


def local_address(host: str) -> str:
    """This host's address on the route to ``host``: where the stream is sent."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect((host, TRACE_PORT))
        return probe.getsockname()[0]
    finally:
        probe.close()


def decode(payloads: list[bytes]) -> np.ndarray:
    """The entries of datagram payloads (header already off)."""
    data = b"".join(p[: len(p) - len(p) % 4] for p in payloads)
    return np.frombuffer(data, dtype=ENTRY)


def cpu(entries: np.ndarray) -> np.ndarray:
    return entries[(entries["flags"] & PHI2) != 0]


def taken_reads(entries: np.ndarray) -> np.ndarray:
    """Which entries are reads the CPU took: PHI2 high, BA high."""
    return (entries["flags"] & (PHI2 | BA | READ)) == (PHI2 | BA | READ)


def text(entries: np.ndarray) -> str:
    """One line a cycle: address, data, R or W, and which active-low lines were low."""
    names = ((NMI, "NMI"), (IRQ, "IRQ"), (CART, "CART"), (EXROM, "EXROM"), (GAME, "GAME"))
    lines = []
    for e in entries:
        f = int(e["flags"])
        low = " ".join(n for bit, n in names if not f & bit)
        ba = "" if f & BA else " BA"
        who = "" if f & PHI2 else " VIC"
        lines.append(f"{int(e['addr']):04X} {int(e['data']):02X} {'R' if f & READ else 'W'}{who}{ba}"
                     f"{' ' + low if low else ''}")
    return "\n".join(lines) + "\n"


class TraceRecorder:
    """The Ultimate's debug stream, received on a thread into a ring of
    datagrams, sent to this host's address on the route to the Ultimate, or
    to the client's ``trace_host`` and ``trace_port`` (a fake on localhost)."""

    def __init__(self, client: U64, *, port: int | None = None, keep_s: float = KEEP_S):
        self.client = client
        self.port = port or client.trace_port or TRACE_PORT
        self._ring: collections.deque = collections.deque(maxlen=int(keep_s * PACKETS_PER_S))
        self._lock = threading.Lock()
        self._count = 0                 # datagrams received since start: an index for mark()
        self._stop = threading.Event()
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._target = ""
        self.running = False
        self.last_at: float | None = None   # time.monotonic() of the newest datagram

    def start(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 16 << 20)
            sock.bind(("", self.port))               # every interface
        except OSError as e:
            sock.close()
            raise U64Error(f"the bus trace cannot listen on UDP port {self.port}: {e}") from None
        sock.settimeout(0.2)
        self._sock = sock
        self._stop.clear()
        self._thread = threading.Thread(target=self._receive, name="u64-trace", daemon=True)
        self._thread.start()
        self._target = f"{self.client.trace_host or local_address(self.client.host)}:{self.port}"
        try:
            self._start_stream()
        except U64Error:
            self.stop()
            raise

    def _start_stream(self) -> None:
        """The Ultimate told to stream here, and its first datagram waited for."""
        base = self.mark()
        self.client.stream_start("debug", self._target)
        self.running = True
        deadline = time.monotonic() + FIRST_S
        while self.mark() == base:
            if time.monotonic() >= deadline:
                raise U64Error(f"the C64 Ultimate started its debug stream and no datagram came to UDP port "
                               f"{self.port} within {FIRST_S:g} s: a host firewall dropping it (a rule must let "
                               f"UDP {self.port} in from the Ultimate), or the Ultimate's wired Ethernet is down")
            time.sleep(0.02)

    def restart(self) -> None:
        """The stream started again on the same socket, after the Ultimate
        restarted (a power cycle stops it); the datagrams from before are
        dropped, so a tail never reaches back across the restart. A stream
        that doesn't come back stops the recorder."""
        with self._lock:
            self._ring.clear()
        try:
            self._start_stream()
        except U64Error:
            self.stop()
            raise

    def _receive(self) -> None:
        while not self._stop.is_set():
            try:
                data = self._sock.recv(2048)
            except socket.timeout:
                continue
            except OSError:
                return
            if len(data) < HEADER:
                continue
            with self._lock:
                self._ring.append((self._count, data[0] | data[1] << 8, data[HEADER:]))
                self._count += 1
                self.last_at = time.monotonic()

    def _close(self) -> None:
        self._stop.set()
        if self._sock is not None:
            self._sock.close()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        self._sock = self._thread = None

    def stop(self) -> None:
        """The stream stopped and the socket closed; a stop that fails is only logged by the caller."""
        if self.running:
            self.running = False
            try:
                self.client.stream_stop("debug")
            except U64Error:
                pass
        self._close()

    def keep(self, seconds: float) -> None:
        """Hold at least ``seconds`` of datagrams from now on (a sample's
        dwell, and some), keeping those already held."""
        want = int(seconds * PACKETS_PER_S)
        with self._lock:
            if self._ring.maxlen < want:
                self._ring = collections.deque(self._ring, maxlen=want)

    def mark(self) -> int:
        with self._lock:
            return self._count

    def since(self, mark: int) -> tuple[np.ndarray, int]:
        """The entries received since ``mark``, and how many datagrams of the
        window are missing: lost on the network (a gap in the sequence
        numbers) or gone from the ring before this read."""
        with self._lock:
            window = [p for p in self._ring if p[0] >= mark]
            first = self._ring[0][0] if self._ring else self._count
        lost = max(0, first - mark)
        for (_, a, _), (_, b, _) in zip(window, window[1:]):
            lost += ((b - a) & 0xFFFF) - 1
        return decode([p[2] for p in window]), lost

    def tail(self, entries: int) -> np.ndarray:
        """The last ``entries`` entries received."""
        with self._lock:
            packets = list(self._ring)
        out, have = [], 0
        for _, _, payload in reversed(packets):
            out.append(payload)
            have += len(payload) // 4
            if have >= entries:
                break
        return decode(list(reversed(out)))[-entries:]

    def write_tail(self, folder: Path, entries: int, lines: int) -> dict:
        """``trace.bin`` (the last ``entries`` entries as received) and
        ``trace.txt`` (the last ``lines`` of them decoded) under ``folder``."""
        tail = self.tail(entries)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "trace.bin").write_bytes(tail.tobytes())
        (folder / "trace.txt").write_text(text(tail[-lines:]), encoding="utf-8")
        return {"trace": "trace.bin", "trace_text": "trace.txt", "entries": int(len(tail))}
