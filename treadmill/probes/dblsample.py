"""dblsample: the TeensyROM's own count of the bus reads it took too early,
beside another probe.

A firmware built with ``DbgDoubleSample`` has ``isrPHI2`` read the bus a
second time later in each half cycle, and count the cycles whose first read
differed: the address and R/W it read at nS_RWnReady, the select lines it
read at nS_PLAprop, and the VIC half's address and /ROMH it read at
nS_VICStart. Serial ``tq`` prints the counts, with the lines that changed,
and clears them. A count above zero says the knob that timed that read is
below its edge, whatever the C64 is running, so this probe has no program of
its own: it runs beside the workload probe (``companion``), clearing the
counts as a sample begins and reading them as it ends.

The knob swept picks the counts that judge a point: nS_PLAprop the selects,
nS_VICStart the VIC half, and nS_RWnReady the address and R/W and the selects
too. The select read comes a fixed stretch of code after the address read, so
once that lands past nS_PLAprop's wait it moves earlier with nS_RWnReady, and
a select read too early is then nS_RWnReady's edge with the address count
still at zero. Any other knob is judged on all three. The counts not judged
go in the record all the same, and the record's ``probe_info`` names the ones
that were.

Three things the counts cannot say:

- The address is read again right after the selects, so its second read
  moves with nS_PLAprop. Leave nS_PLAprop at its default while nS_RWnReady
  is swept, and read nothing into the address count of an nS_PLAprop sweep.
- The address count has no cycle count of its own. The one the firmware
  prints is the select compare's, taken on at most as many cycles.
- The VIC half is compared only while the firmware emulates VIC cycles (an
  Ultimax cartridge: vicrom, a game). An nS_VICStart sample that compared
  none fails.

The counters build is for finding an edge. With the define on, the address
re-read sits before the handlers, so their data is driven a little later
than in a build without it: an edge that sets a value is confirmed on the
build without the define.
"""

from __future__ import annotations

import re
import time
from typing import NamedTuple

from treadmill.knobs import Knob
from treadmill.link import DebugCommands
from treadmill.sweeps import Sample, SweepError, usage_error

DEFINE = "DbgDoubleSample"
# The counts that judge a point, by the knob swept; any other knob is judged on all three. nS_RWnReady
# moves the select read as well as the address read, so it is judged on both.
JUDGED = {"r": ("addr", "sel"), "p": ("sel",), "v": ("vic",)}
EVERY = ("addr", "sel", "vic")
# The firmware prints each mask as the Teensy's port bits: GPIO6 for the address and R/W, GPIO9 for the selects.
GPIO6_ADDRESS_BIT, GPIO6_RW = 16, 1 << 3
GPIO9_SELECTS = {1 << 4: "/IO1", 1 << 5: "/IO2", 1 << 6: "/ROML", 1 << 8: "/ROMH"}

_ADDR = re.compile(r"DblSample addr: changed (\d+) \(BA low\) (\d+) \(BA high\), lines ([0-9a-f]{8})")
_SEL = re.compile(r"DblSample sel:\s+changed (\d+) of (\d+) cycles, lines ([0-9a-f]{8})")
_VIC = re.compile(r"DblSample VIC:\s+changed (\d+) of (\d+) cycles, addr lines ([0-9a-f]{8}), "
                  r"sel lines ([0-9a-f]{8})")


class Counts(NamedTuple):
    addr_ba_low: int
    addr_ba_high: int
    addr_lines: int       # GPIO6 bits
    sel: int
    cycles: int           # Phi2-high cycles the select compare ran on
    sel_lines: int        # GPIO9 bits
    vic: int
    vic_cycles: int
    vic_addr_lines: int   # GPIO6 bits
    vic_sel_lines: int    # GPIO9 bits

    @property
    def addr(self) -> int:
        return self.addr_ba_low + self.addr_ba_high


def parse_counts(reply: str) -> Counts | None:
    """The three lines a ``tq`` reply starts with; None when it has none of
    them (a build without the define answers ``No changes``)."""
    addr, sel, vic = _ADDR.search(reply), _SEL.search(reply), _VIC.search(reply)
    if not (addr and sel and vic):
        return None
    return Counts(int(addr[1]), int(addr[2]), int(addr[3], 16), int(sel[1]), int(sel[2]), int(sel[3], 16),
                  int(vic[1]), int(vic[2]), int(vic[3], 16), int(vic[4], 16))


def lines_named(gpio6: int = 0, gpio9: int = 0) -> list[str]:
    """The bus lines two masks name: A0-A15 and R/W, then the selects."""
    names = [f"A{n}" for n in range(16) if gpio6 >> (GPIO6_ADDRESS_BIT + n) & 1]
    if gpio6 & GPIO6_RW:
        names.append("R/W")
    return names + [name for bit, name in GPIO9_SELECTS.items() if gpio9 & bit]


class DblSampleProbe:
    """Runs beside the workload (``companion``): ``begin`` clears the
    firmware's counts, ``end`` reads them and judges the ones ``knob`` times."""

    name = "dblsample"
    companion = True

    def __init__(self, dbg: DebugCommands, knob: Knob, *, log=print):
        self.dbg = dbg
        self.knob = knob
        self.judged = JUDGED.get(knob.letter, EVERY)
        self.log = log
        self._began: float | None = None
        self._cleared = False

    def setup(self) -> None:
        if DEFINE not in self.dbg.defines:
            raise usage_error(f"the dblsample probe reads the counts of a {DEFINE} build: build with --define "
                              f"{DEFINE}, or name it in --fw-defines for a build flashed by other means")
        reply = self.dbg.send("tq")
        if parse_counts(reply) is None:
            raise SweepError(f"tq printed no double-sample counts: is the flashed build's {DEFINE} on?\n{reply}")

    def _take(self) -> Counts | None:
        """The counts since the last ``tq``, which clears them; None when the
        reply has none (a board restarting, or answering late, past an edge)."""
        return parse_counts(self.dbg.send("tq"))

    def begin(self, label: str) -> None:
        self._cleared = self._take() is not None
        self._began = time.monotonic()

    def end(self) -> Sample:
        counts = self._take()
        seconds = time.monotonic() - self._began if self._began is not None else 0.0
        self._began = None
        if counts is None or not self._cleared:
            # Counts that were not cleared hold the cycles before this sample, and counts that were not read
            # are gone: the sample fails rather than the walk ending on one reply.
            lost = "read" if counts is None else "cleared"
            return Sample(1, 1, f"tq printed no double-sample counts when this sample's were to be {lost}: "
                                "nothing to judge it by", False, {"seconds": round(seconds, 2)})
        failures = samples = 0
        notes: list[str] = []
        if "addr" in self.judged or "sel" in self.judged:
            samples += counts.cycles
            if not counts.cycles:
                failures, samples = failures + 1, samples + 1
                notes.append("no Phi2-high cycle was compared: is the C64 running?")
        if "addr" in self.judged and counts.addr:
            failures += counts.addr
            notes.append(f"the address or R/W changed after its read in {counts.addr:,} cycles "
                         f"({counts.addr_ba_low:,} with BA low, {counts.addr_ba_high:,} with BA high): "
                         + " ".join(lines_named(counts.addr_lines)))
        if "sel" in self.judged and counts.sel:
            failures += counts.sel
            notes.append(f"a select changed after its read in {counts.sel:,} of {counts.cycles:,} cycles: "
                         + " ".join(lines_named(gpio9=counts.sel_lines)))
        if "vic" in self.judged:
            samples += counts.vic_cycles
            if not counts.vic_cycles and self.judged == JUDGED["v"]:
                failures, samples = failures + 1, samples + 1
                notes.append("no VIC cycle was compared: the firmware emulates them for an Ultimax cartridge only "
                             "(vicrom, a game)")
            if counts.vic:
                failures += counts.vic
                notes.append(f"the VIC half's address or /ROMH changed after its read in {counts.vic:,} of "
                             f"{counts.vic_cycles:,} cycles: "
                             + " ".join(lines_named(counts.vic_addr_lines, counts.vic_sel_lines)))
        measure = {"seconds": round(seconds, 2), "cycles": counts.cycles,
                   "addr": {"ba_low": counts.addr_ba_low, "ba_high": counts.addr_ba_high,
                            "lines": lines_named(counts.addr_lines)},
                   "sel": {"count": counts.sel, "lines": lines_named(gpio9=counts.sel_lines)},
                   "vic": {"count": counts.vic, "cycles": counts.vic_cycles,
                           "lines": lines_named(counts.vic_addr_lines, counts.vic_sel_lines)}}
        return Sample(failures, samples, "; ".join(notes) or None, False, measure)

    def teardown(self) -> None:
        pass

    def info(self) -> dict:
        return {"judged": list(self.judged)}
