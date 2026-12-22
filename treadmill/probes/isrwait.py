"""isrwait: how long the end of each PHI2 interrupt waited, beside another probe.

The Teensy core's GPIO dispatcher, which calls ``isrPHI2``, ends with a DSB:
the interrupt does not end until the memory writes already under way are
finished. A slow one holds it open past the next Phi2 rise, and C64 cycles go
unanswered (the firmware's Constraints.md, "A write to RAM2 just before a
flash read can hold the ISR open"). A build with ``Dbg_SerIsrWait`` times that
wait: serial ``W1`` clears the counts and starts, ``W0`` stops and prints them,
with the code each long one interrupted. The firmware's own script for it is
``tools/bench/isrwait.py``.

This has no program of its own: a soak begins it as an interval's work starts
and ends it before the counters are read, so a relaunch, whose own long waits
cost the C64 nothing, is not timed. A wait over ``FAIL_NS`` fails the soak;
one the firmware lists (over 78 nS) and shorter than that is kept in the
record. The define moves code about, so this finds where a build is at risk
and does not clear one built without it.
"""

from __future__ import annotations

import bisect
import re
import struct
from pathlib import Path

from treadmill.link import DebugCommands

DEFINE = "Dbg_SerIsrWait"
# Bad reads came with waits of 1,274 nS and up, and none in runs that stayed at 795 and under
# (TR+ on a C64 and a C64 Ultimate, 2026-12-22).
FAIL_NS = 1000

STARTED = "PHI2 interrupt exits: timing"
END = "PHI2 interrupt exits: end"
_HEAD = re.compile(r"PHI2 interrupt exits, (\d+) timed, (\d+) waited more than (\d+) nS:")
_EVENT = re.compile(r"(worst|long) wait (\d+) nS, interrupted pc=0x([0-9a-f]{8})")


class Symbols:
    """The functions of a build by address, from ``nm -S``-style lines."""

    def __init__(self, text: str = ""):
        found = re.findall(r"^([0-9a-f]{8}) ([0-9a-f]{8}) \w (.+?)\s*$", text, re.M)
        self._table = sorted((int(at, 16) & ~1, int(size, 16), name) for at, size, name in found)
        self._starts = [at for at, _, _ in self._table]

    @classmethod
    def beside(cls, hex_path: Path | None) -> "Symbols":
        """The symbols a build of the suite's own left next to its hex (none
        for a hex from elsewhere, or a board flashed by other means)."""
        path = Path(hex_path).with_name(SYMBOLS_FILE) if hex_path else None
        return cls(path.read_text(encoding="utf-8")) if path and path.is_file() else cls()

    def name(self, pc: int) -> str:
        i = bisect.bisect_right(self._starts, pc) - 1
        if i >= 0:
            at, size, name = self._table[i]
            if pc < at + size:
                return f"{name}+0x{pc - at:x}"
        return f"0x{pc:08x}"


SYMBOLS_FILE = "symbols.txt"


def elf_functions(elf: bytes) -> str:
    """The function symbols of a 32-bit little-endian ELF, a line each as
    ``nm -S`` prints them (C++ names mangled), so that no toolchain is needed."""
    if elf[:6] != b"\x7fELF\x01\x01":
        raise ValueError("not a 32-bit little-endian ELF")
    offset, = struct.unpack_from("<I", elf, 32)
    entry, count = struct.unpack_from("<HH", elf, 46)
    sections = [struct.unpack_from("<10I", elf, offset + i * entry) for i in range(count)]
    lines = []
    for kind, start, size, link in ((s[1], s[4], s[5], s[6]) for s in sections):
        if kind != 2:                                        # SHT_SYMTAB
            continue
        strings = sections[link][4]
        for at in range(start, start + size, 16):
            name, value, length, info = struct.unpack_from("<IIIB", elf, at)
            if info & 15 == 2 and length:                    # STT_FUNC
                end = elf.index(b"\0", strings + name)
                lines.append(f"{value:08x} {length:08x} T {elf[strings + name:end].decode('ascii', 'replace')}")
    return "\n".join(sorted(lines)) + "\n"


def parse(reply: str, symbols: Symbols) -> dict:
    """What a ``W0`` reply says, or ``{"problem": why}``."""
    head = _HEAD.search(reply)
    if not head:
        return {"problem": "the board was not timing: it restarted, or the reply was lost"}
    if END not in reply[head.end():]:
        return {"problem": "the W0 report was cut short"}
    timed, over, limit = (int(n) for n in head.groups())
    if not timed:
        return {"problem": "no PHI2 interrupt was timed: is the C64 on?"}
    events = [(kind, int(ns), symbols.name(int(pc, 16))) for kind, ns, pc in _EVENT.findall(reply)]
    worst = next(((ns, where) for kind, ns, where in events if kind == "worst"), (0, ""))
    return {"timed": timed, "long": over, "long_ns": limit, "worst_ns": worst[0], "worst_in": worst[1],
            "listed": [{"ns": ns, "in": where} for kind, ns, where in events if kind == "long"]}


class IsrWaitProbe:
    """Begun and ended around each interval's work by a soak."""

    name = "isrwait"
    companion = True

    def __init__(self, dbg: DebugCommands, symbols: Symbols | None = None):
        self.dbg = dbg
        self.symbols = symbols or Symbols()
        self._started = False

    def begin(self, label: str) -> None:
        self._started = STARTED in self.dbg.send("W1")

    def end(self) -> dict:
        reply = self.dbg.send("W0")
        if not self._started:
            return {"problem": "W1 did not start the timing"}
        return parse(reply, self.symbols)


def failed(waits: dict | None) -> str | None:
    """Why an interval's waits fail a soak, or None."""
    if waits is None:
        return None
    if "problem" in waits:
        return f"the interrupt waits were not timed: {waits['problem']}"
    if waits["worst_ns"] > FAIL_NS:
        return f"a PHI2 interrupt took {waits['worst_ns']:,} nS to end, at {waits['worst_in']}"
    return None
