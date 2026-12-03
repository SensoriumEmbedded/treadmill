"""u64trace: idread's cartridge loop, judged by a C64 Ultimate's bus trace.

idread.a reads its own ROM at $8000 and the EasyFlash handler's IO2 page
and counts the wrong answers itself; this probe runs the same cartridge and
checks every one of those reads in the Ultimate's debug stream instead
(``observe/u64trace.py``): a read the CPU took (not one a badline halted)
of $8000-$9FFF against the image's
byte in the bank the trace last saw written to $DE00, and a read of
$DF00-$DFFF against the last byte the trace saw written to that address.
On a C64 Ultimate the CPU core reads exactly the data its FPGA sampled from
the cartridge port, so what the trace shows is what the CPU got. That is
the Ultimate's sampling point, not a real C64's: a margin found here holds
for this machine, and is never the reference for another.

A sample reads no counter by DMA, so the TeensyROM does no DMA during it,
and its note says which bits came back wrong: the C64's own counts say only
how many. Datagrams lost on the network or out of the ring take their
reads with them, so a sample with a loss says how many; a sample with no
cartridge read at all is the C64 hung.
"""

from __future__ import annotations

import collections
import time
from pathlib import Path

import numpy as np

from treadmill.board import Board
from treadmill.observe.u64trace import PHI2, READ, TraceRecorder, taken_reads
from treadmill.probes.idread import RATE_S, IdReadProbe
from treadmill.station.u64 import U64Error
from treadmill.sweeps import Sample, SweepError, at_defaults, stalled, with_stall

FULL_DATAGRAM = 360                # entries in a full datagram
ROML, ROML_END = 0x8000, 0xA000
IO2, IO2_END = 0xDF00, 0xE000
EFBANK = 0xDE00
BANK_BITS = 0x3F                   # the EasyFlash bank register's bank number
KEEP_MARGIN_S = 2.0                # the ring holds a sample's dwell and this much more
DEBUG_MODE = ("Data Streams", "Debug Stream Mode")
CPU_MODES = ("6510 Only", "6510 & VIC")     # modes whose entries for the CPU are its bus cycles, PHI2 high


def rom_banks(crt: bytes) -> dict[int, bytes]:
    """Each bank's ROML image ($8000) from a CRT file's CHIP packets."""
    banks: dict[int, bytes] = {}
    at = int.from_bytes(crt[0x10:0x14], "big")
    while crt[at:at + 4] == b"CHIP":
        length = int.from_bytes(crt[at + 4:at + 8], "big")
        bank = int.from_bytes(crt[at + 10:at + 12], "big")
        load = int.from_bytes(crt[at + 12:at + 14], "big")
        size = int.from_bytes(crt[at + 14:at + 16], "big")
        if load == ROML:
            banks[bank] = crt[at + 16:at + 16 + size]
        at += length
    return banks


def judge(entries: np.ndarray, banks: dict[int, bytes]) -> dict:
    """The cartridge reads in ``entries`` and how many came back wrong:
    ``rom``/``rom_reads``, ``io``/``io_reads``, the wrong bits' counts by
    bit number, and ``unjudged``: reads before the trace had seen the
    bank written, or the IO2 byte."""
    c = entries[(entries["flags"] & PHI2) != 0]
    addr = c["addr"].astype(np.int64)
    data = c["data"].astype(np.int64)
    read = (c["flags"] & READ) != 0
    taken = taken_reads(c)
    bits: collections.Counter = collections.Counter()

    bank_writes = np.flatnonzero(~read & (addr == EFBANK))
    last = np.searchsorted(bank_writes, np.arange(len(c)), side="left") - 1
    bank = np.where(last >= 0, data[bank_writes[np.maximum(last, 0)]] & BANK_BITS, -1) if len(bank_writes) \
        else np.full(len(c), -1)
    roml = taken & (addr >= ROML) & (addr < ROML_END)
    rom_reads = rom_wrong = 0
    for b, image in banks.items():
        at = roml & (bank == b)
        want = np.frombuffer(image, dtype=np.uint8).astype(np.int64)[addr[at] - ROML]
        diff = data[at] ^ want
        rom_reads += int(at.sum())
        rom_wrong += int((diff != 0).sum())
        for bit in range(8):
            bits[bit] += int(((diff >> bit) & 1).sum())
    unjudged = int(roml.sum()) - rom_reads

    io_reads = io_wrong = 0
    written: dict[int, int] = {}
    for i in np.flatnonzero((addr >= IO2) & (addr < IO2_END) & (taken | ~read)):
        a, d = int(addr[i]), int(data[i])
        if not read[i]:
            written[a] = d
        elif a in written:
            io_reads += 1
            diff = d ^ written[a]
            if diff:
                io_wrong += 1
                for bit in range(8):
                    bits[bit] += (diff >> bit) & 1
        else:
            unjudged += 1
    return {"rom": rom_wrong, "rom_reads": rom_reads, "io": io_wrong, "io_reads": io_reads,
            "bits": {b: n for b, n in sorted(bits.items()) if n}, "unjudged": unjudged}


class U64TraceProbe(IdReadProbe):
    """idread on a C64 Ultimate, its reads judged from the bus trace. The
    setup is idread's (the cartridge launched and seen counting, by DMA, at
    the defaults); the trace starts after it, or the run's own is used
    (``--u64-trace``), and the reads a second it shows at the defaults are
    the rate a later sample's progress is judged by: a sample whose reads a
    second fall under the sweeps' stall share stopped partway, and fails as
    a collapse, as idread's own does. The probe's trace is the board's while
    it runs, so a power cycle in the ladder starts it again."""

    name = "u64trace"

    def __init__(self, board: Board, program: Path, *, dwell: float = 1.0, port: int | None = None, log=print):
        super().__init__(board, program, dwell=dwell, log=log)
        self.banks = rom_banks(Path(program).read_bytes())
        self.port = port
        self.trace: TraceRecorder | None = None
        self.trace_rate: float | None = None   # cartridge reads a second in the trace at the defaults
        self._owns_trace = False

    def setup(self) -> None:
        u64 = self.board.u64
        if u64 is None:
            raise SweepError("the u64trace probe reads a C64 Ultimate's bus trace: the station has no C64 Ultimate "
                             f"REST{': ' + self.board.u64_problem if self.board.u64_problem else ''}")
        try:
            mode = str(u64.config_item(*DEBUG_MODE)["current"])
        except U64Error as e:
            raise SweepError(f"the u64trace probe could not read the Ultimate's Debug Stream Mode: {e}") from None
        if mode not in CPU_MODES:
            raise SweepError(f"the Ultimate's Debug Stream Mode is {mode!r}: the u64trace probe needs the CPU's "
                             f"cycles, {' or '.join(map(repr, CPU_MODES))} (Data Streams, in its menu)")
        super().setup()
        if self.trace is None:
            shared = self.board.u64_trace
            if shared is not None and shared.running:
                self.trace, self._owns_trace = shared, False
            else:
                trace = TraceRecorder(u64, port=self.port)
                try:
                    trace.start()
                except U64Error as e:
                    raise SweepError(f"the u64trace probe: {e}") from None
                self.trace, self._owns_trace = trace, True
                self.board.u64_trace = trace
            self.trace.keep(self.dwell + KEEP_MARGIN_S)
            self.trace_rate = self._trace_rate()

    def _window(self, seconds: float | None = None) -> tuple[dict, int, float, int]:
        """The workload run, then its window of the trace judged: the
        verdict, datagrams lost, seconds, entries received."""
        mark = self.trace.mark()
        t0 = time.monotonic()
        self.workload(seconds)
        took = time.monotonic() - t0
        entries, lost = self.trace.since(mark)
        return judge(entries, self.banks), lost, took, len(entries)

    def _trace_rate(self) -> float:
        got, lost, took, entries = self._window(RATE_S)
        return _progress(got, lost, entries) / max(took, 1e-6)

    def sample(self, label: str, setting=None) -> Sample:
        if self._stalled:
            self.log(f"[sweep] u64trace's cartridge stopped at the last value; relaunching for {label}")
            with at_defaults(setting, always=True):
                IdReadProbe.setup(self)
        got, lost, took, entries = self._window()
        return self.verdict(got, lost, took, entries)

    def verdict(self, got: dict, lost: int, seconds: float | None = None, entries: int = 0) -> Sample:
        reads = got["rom_reads"] + got["io_reads"]
        if reads == 0:
            self._stalled = True
            return Sample(1, 1, "u64trace: no cartridge read in the trace: the C64 hung", hung=True)
        parts = [f"rom {got['rom']}/{got['rom_reads']}", f"io2 {got['io']}/{got['io_reads']}"]
        if got["bits"]:
            parts.append("bits " + " ".join(f"{b}:{n}" for b, n in got["bits"].items()))
        if lost:
            parts.append(f"{lost} datagrams lost")
        why = stalled(self.name, _progress(got, lost, entries), seconds, self.trace_rate, "reads") \
            if seconds else None
        self._stalled = why is not None
        return with_stall(Sample(got["rom"] + got["io"], reads, ", ".join(parts)), why)

    def teardown(self) -> None:
        if self.trace is not None:
            if self._owns_trace:
                self.trace.stop()
                if self.board.u64_trace is self.trace:
                    self.board.u64_trace = None
            self.trace = None
        super().teardown()


def _progress(got: dict, lost: int, entries: int) -> float:
    """The cartridge reads a window would have shown with nothing lost: a
    lost datagram takes its reads with it, and is no sign of the C64
    slowing."""
    reads = got["rom_reads"] + got["io_reads"]
    if not lost or not entries:
        return float(reads)
    return reads * (entries + lost * FULL_DATAGRAM) / entries
