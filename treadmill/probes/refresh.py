"""refresh: RAM a DMA write is not pointed at, and whether its own bytes land.

The other DMA probes check the bytes a DMA wrote. On the C64 #14 in NTSC
(2026-12-22) those were right at ``nS_DMASetup`` 410 and 420 while every DMA
write corrupted RAM elsewhere: R/W went low before the VIC's refresh read was
over, and the RAM took that read for a write. The cells hit are the ones being
refreshed, so the wrong bytes turn up only in the page the VIC refreshes, the
last of its bank ($3F00-$3FFF in bank 0).

``refresh.a`` fills that page and one the VIC does not refresh, runs REU to
C64 transfers somewhere else and counts what changed in each; then it reads
the REU into the refreshed page in 32 short transfers, each started further
into the raster line, and counts what they wrote wrong. The REU compares
those itself; a status other than done and equal is a failure too, and the
C64 checks one of the 32 on its own, so transfers that never ran can't pass
for clean ones. So it finds
``nS_DMASetup``'s lower edge (R/W low too early) and its upper one, and
``nS_DMARWDelay``'s (R/W low too late for the write to land).

A DMA that writes wrong can hit the program that counts: on that machine a
script once took the zeros of a corrupted program for a clean result. So
every reading compares the program in the C64's memory with its file, at the
defaults, and one that differs fails the sample and has it relaunched.
"""

from __future__ import annotations

import time
from pathlib import Path

from treadmill.board import Board
from treadmill.probes.reuloop import COUNTERS, ReuLoopProbe
from treadmill.sweeps import Sample, SweepError, stalled, with_stall

WRONG = 0xC116                    # refresh.a: four 24-bit counts, in KINDS' order
KINDS = ("refreshed", "elsewhere", "landed", "unequal")
PAGE, SHOTS = 256, 32
CHECKED = {"refreshed": PAGE, "elsewhere": PAGE, "landed": SHOTS * PAGE, "unequal": SHOTS}    # a round
SAID = {"refreshed": "bytes changed in the page the VIC refreshes", "elsewhere": "bytes changed in a page it does not",
        "landed": "bytes written wrong by the DMA", "unequal": "transfers the REU did not report done and equal"}
NOREU, FILLS = 0xC10D, 256        # of the transfers that fill the REU, those not reported done, to 255
LOAD = 0x0801


class RefreshProbe(ReuLoopProbe):
    """A sample's failures are the wrong bytes and the transfers not reported equal, its samples all it checked."""

    def __init__(self, board: Board, program: Path, *, dwell: float = 10.0, log=print):
        super().__init__(board, program, dwell=dwell, log=log)
        self.name = "refresh"
        self.remote = "/treadmill/refresh.prg"
        self.code = self.program.read_bytes()[2:]
        self.changed = ""         # the bytes of the program last found different

    def counters(self) -> tuple:
        """(good rounds, bad rounds, wrong bytes by kind, whether the program
        is still its file's, when they were read)."""
        link = self.board.link
        b = link.read_memory(COUNTERS, WRONG - COUNTERS + 3 * len(KINDS))
        at = WRONG - COUNTERS
        wrong = tuple(int.from_bytes(b[at + 3 * k:at + 3 * k + 3], "little") for k in range(len(KINDS)))
        return b[0] | b[1] << 8, b[2] | b[3] << 8, wrong, self.intact(), time.monotonic()

    def _refuse(self, good: int, bad: int) -> None:
        """A build can corrupt the refreshed page at its own defaults, in every
        round: that is a sweep's first point to fail. Only an REU that is not
        there ends the setup."""
        silent = self.board.link.read_memory(NOREU, 1)[0]
        if silent >= FILLS // 2:
            raise SweepError(f"{self.name}: no REU answered: {self.bad_at_defaults}")

    def intact(self) -> bool:
        """The program is still its file's. One that reads back different is
        read again: a bad read is only logged, and the bytes that differ both
        times are kept for the sample's note."""
        seen = [self.board.link.read_memory(LOAD, len(self.code))]
        if seen[0] == self.code:
            return True
        seen.append(self.board.link.read_memory(LOAD, len(self.code)))
        first, again = ([(LOAD + i, got, want) for i, (got, want) in enumerate(zip(s, self.code)) if got != want]
                        for s in seen)
        self.changed = ", ".join(f"${at:04X} ${got:02X} for ${want:02X}" for at, got, want in (again or first)[:8])
        self.log(f"[sweep] refresh: the program read back {len(first)} byte(s) different, then {len(again)}: {self.changed}")
        return not again

    def broken(self, before: tuple, after: tuple) -> str | None:
        """Every round can go bad at a value that is simply wrong; only a loop
        running too fast is taken again. A corrupted program is ``delta``'s."""
        return self.racing(before, after) if after[3] else None

    def delta(self, before: tuple, after: tuple) -> Sample:
        if not after[3]:
            self._stalled = True
            return Sample(1, 1, f"the C64 program was corrupted: a DMA wrote over it ({self.changed})", hung=True)
        rounds = ((after[0] - before[0]) & 0xFFFF) + ((after[1] - before[1]) & 0xFFFF)
        if not rounds:
            self._stalled = True
            return Sample(1, 1, "refresh stopped: the C64 hung", hung=True)
        wrong = {k: (a - b) & 0xFFFFFF for k, a, b in zip(KINDS, after[2], before[2])}
        said = [f"{wrong[k]} of {rounds * CHECKED[k]} {SAID[k]}" for k in KINDS if wrong[k]]
        got = Sample(sum(wrong.values()), rounds * sum(CHECKED.values()), "; ".join(said) or None,
                     measure={"rounds": rounds, **wrong})
        why = stalled(self.name, rounds, after[-1] - before[-1], self.rate, self.unit)
        self._stalled = why is not None
        # Finding wrong bytes takes the C64 several times as long as finding none, so a slow sample that has
        # them did not have to stop: it stands as counted, and the next one starts from a fresh launch.
        return got if said else with_stall(got, why)
