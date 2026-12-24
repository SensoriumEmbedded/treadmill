"""reuloop: the C64's own REU transfers, stash and fetch, counted on the C64.

``reuclient.a`` loops a page out to the REU and back and compares it, so
every round is a DMA write and a DMA read of 256 bytes, started by the C64
(the path PR #99's first-byte loss was on). Its counters are read by DMA,
with the defaults back in place while a DMA knob is off. It needs Special
IO set to an REU: without one the fetch brings nothing back and every
round counts as bad, which ``setup`` reports as that rather than as an edge.

The C64 program runs nothing while the timing changes. A sweep of
``nS_DMASetup`` with its sums held sends three values, one at a time, and
until the last one is in, a transfer runs on a release or a latch off by the
whole distance moved. Counting those transfers, sweeps up to 2026-12-23
showed edges that were not the machine's, the same distance either side of
the default (45 to 55 ns on a C64 Ultimate). So a sample tells the program
to wait a number of frames, puts the values in meanwhile, and gives it the
rounds to run after that. The program stops by itself after the last one,
before the values go back, and has timed them with a CIA's timers; one
slowed by wrong bytes or hung is stopped at the defaults.

A sample whose rounds a second fall under ``STALL_SHARE`` of the setup's
rate at the defaults stopped partway and fails as a collapse. One whose
rounds were every one bad, or came at over ``RACING`` times that rate, is a
loop the last value broke rather than a verdict on this one: on a borrowed
NTSC C128 (2026-11-22) ``nS_DMASetup`` 490 left the loop counting every
round bad at twice its rate, and every value after it failed, the default
included (BACKLOG 49). Such a sample is taken again after a relaunch at the
defaults, and the second one stands.

``reuloop-ff00`` is the same loop with every transfer started the REU's
other way, by a write to $FF00 once the command is armed. That write goes
to the C64's RAM and /DMA is asserted in the half cycle after it, so it is
the one write an assert that comes too soon (nS_DMAAssert) can spoil: the
write that starts a transfer at $DF01 goes to the TeensyROM, which has
latched it by then. The program reads $FF00 back after each transfer and
counts the wrong ones, and a sample fails on those as well as on bad rounds.
"""

from __future__ import annotations

import time
from pathlib import Path

from treadmill.board import Board
from treadmill.sweeps import Sample, Setting, StartError, SweepError, at_defaults, relaunch_reset, stalled, with_stall

READY, READY_VALUE = 0xC104, 0x5A
COUNTERS = 0xC110                 # rounds (16-bit), then bad rounds (16-bit)
TRIGGERS = 0xC116                 # reuloop-ff00: $FF00 writes that read back wrong (16-bit)
STARTS_A_ROUND = 2                # a round is a stash and a fetch, each started by its own $FF00 write
HELD, HOLD = 0xC105, 0xC106       # 1 while the program waits; what it is told (0 run, 1-254 frames, 255 wait)
QUOTA = 0xC107                    # 16 bits: the rounds it runs before it waits by itself, 0 no end
LEFT = 0xC109                     # 32 bits: $FFFFFFFF less the cycles those rounds took
CPU_HZ = 1e6                      # within 2.5% of a PAL and an NTSC C64
SPARE = 1.15                      # times the dwell: how long the rounds may take
WAIT, FRAMES, MOST_FRAMES = 255, 60, 240
FASTEST_HZ, SLOWEST_HZ = 61, 50   # frames a second: the wait lasts between frames / one and frames / the other
STOP_S = 3.0                      # for the round under way to end: refresh's takes about 0.1 s, more with wrong bytes
START_S = 15.0
CHECK_S = 1.0
RACING = 1.5                      # rounds a second past this many times the defaults' rate: a broken loop


class ReuLoopProbe:
    """A sample is the good and bad rounds over ``dwell`` seconds; a client
    that stops counting has crashed and is relaunched at the defaults."""

    unit = "rounds"
    bad_at_defaults = "is Special IO set to an REU?"
    waits = True                      # its program waits while the timing changes (``HOLD``)

    def __init__(self, board: Board, program: Path, *, dwell: float = 10.0, sprites: bool = False,
                 drive: str = "sd", remote: str | None = None, log=print):
        self.board = board
        self.program = Path(program)
        self.dwell = dwell
        self.drive = drive
        self.name = "reuloop-sprites" if sprites else "reuloop"
        self.remote = remote or f"/treadmill/{self.name}.prg"
        self.log = log
        self.rate: float | None = None    # rounds a second at the defaults
        self._stalled = False
        self._frames = FRAMES             # how long the program waits for the values; doubled when they take longer
        self._waiting = False

    def counters(self) -> tuple:
        """(good rounds, bad rounds, when they were read)."""
        b = self.board.link.read_memory(COUNTERS, 4)
        return b[0] | b[1] << 8, b[2] | b[3] << 8, time.monotonic()

    def setup(self) -> None:
        if not self.board.dma_allowed():
            raise SweepError("the reuloop probe reads its counters by DMA: it needs a TR+ running its main image")
        self.board.ensure_menu()
        link = self.board.link
        link.push_file(self.program.read_bytes(), self.remote, self.drive)
        link.write_memory(READY, b"\0")
        link.launch(self.remote, self.drive)
        deadline = time.monotonic() + START_S
        while time.monotonic() < deadline:
            time.sleep(0.5)
            if link.read_memory(READY, 1)[0] == READY_VALUE:
                break
        else:
            raise StartError(f"{self.name}: the C64 program never reported ready")
        r0, e0, *_, t0 = self.counters()
        time.sleep(CHECK_S)
        r1, e1, *_, t1 = self.counters()
        good, bad = (r1 - r0) & 0xFFFF, (e1 - e0) & 0xFFFF
        if good + bad == 0:
            raise StartError(f"{self.name}: the C64 program is not looping")
        self._refuse(good, bad)
        self._stalled = self._waiting = False
        self.rate = (good + bad) / max(t1 - t0, 1e-6)
        self.log(f"[sweep] {self.name} at the defaults: {good} {self.unit} in {CHECK_S:.0f} s"
                 + (f", {bad} bad" if bad else ""))
        if self.waits and not self._stop():
            raise StartError(f"{self.name}: the C64 program does not stop between rounds")

    def _refuse(self, good: int, bad: int) -> None:
        """Ends the setup when what it counted at the defaults says the probe can't run here."""
        if bad:
            raise SweepError(f"{self.name}: {bad} of {good + bad} {self.unit} bad at the defaults: "
                             f"{self.bad_at_defaults}")

    def _stop(self) -> bool:
        """The program told to wait and waiting: nothing runs until it is told to."""
        link = self.board.link
        link.write_memory(HOLD, bytes([WAIT, 0, 0]))
        deadline = time.monotonic() + STOP_S
        while link.read_memory(HELD, 1)[0] != 1:
            if time.monotonic() > deadline:
                return False
            time.sleep(0.05)
        self._waiting = True
        return True

    def workload(self) -> None:
        """What runs at the value under test while the C64 counts; a soak calls it straight after the setup."""
        if self._waiting:
            self.board.link.write_memory(HOLD, bytes(3))
            self._waiting = False
        time.sleep(self.dwell)

    def _relaunch(self, setting: Setting | None) -> None:
        with at_defaults(setting, always=True):
            relaunch_reset(self.board, self.name, self.log)
            self.setup()

    def _take(self, setting: Setting | None) -> tuple[Sample, str | None]:
        """One sample, and why its loop looks broken, if it does."""
        if not self.waits:
            with at_defaults(setting):
                before = self.counters()
            self.workload()
            with at_defaults(setting):
                after = self.counters()
            return self.delta(before, after), self.broken(before, after)
        quota = min(0xFFFF, max(1, round(self.rate * self.dwell)))
        while True:
            with at_defaults(setting):
                self.board.link.write_memory(HOLD, bytes([self._frames, quota & 0xFF, quota >> 8]))
                told = time.monotonic()
                self._waiting = False
                *before, _ = self.counters()
            if time.monotonic() - told < self._frames / FASTEST_HZ:
                break                                   # the values are in, and nothing has run yet
            if self._frames >= MOST_FRAMES:
                raise SweepError(f"{self.name}: the timing values take over {self._frames} frames to set")
            self._frames = min(2 * self._frames, MOST_FRAMES)
            with at_defaults(setting):
                if not self._stop():
                    break
        began = told + self._frames / SLOWEST_HZ
        time.sleep(max(0.0, began - time.monotonic()) + SPARE * quota / self.rate)
        with at_defaults(setting):
            done = self.board.link.read_memory(HELD, 1)[0] == 1
            stopped = done or self._stop()
            after = self.counters()
            left = int.from_bytes(self.board.link.read_memory(LEFT, 4), "little")
        self._waiting = stopped
        if done:                                        # it stopped by itself: timed by its own count of cycles
            after = (*after[:-1], began + (0xFFFFFFFF - left) / CPU_HZ)
        if not stopped:                                 # hung: what it counted before that is not a sample
            after = (*before[:2], *after[2:])
        return self.delta((*before, began), after), self.broken((*before, began), after)

    def sample(self, label: str, setting: Setting | None = None) -> Sample:
        if self._stalled:
            self.log(f"[sweep] {self.name} stopped at the last value; resetting and relaunching for {label}")
            self._relaunch(setting)
        got, broken = self._take(setting)
        if broken:
            self.log(f"[sweep] {self.name} at {label}: {broken}; relaunching at the defaults and sampling again")
            self._relaunch(setting)
            got, _ = self._take(setting)
        return got

    def broken(self, before: tuple, after: tuple) -> str | None:
        """Why the loop looks broken rather than failing at this value: every
        round bad, or rounds far faster than at the defaults."""
        good, bad = (after[0] - before[0]) & 0xFFFF, (after[1] - before[1]) & 0xFFFF
        if good + bad and not good:
            return f"every one of {bad} {self.unit} bad"
        return self.racing(before, after)

    def racing(self, before: tuple, after: tuple) -> str | None:
        done = ((after[0] - before[0]) & 0xFFFF) + ((after[1] - before[1]) & 0xFFFF)
        seconds = after[-1] - before[-1]
        if self.rate and seconds > 0 and done / seconds > RACING * self.rate:
            return (f"{done / seconds:.0f} {self.unit} a second, {done / seconds / self.rate:.1f} "
                    f"times the defaults' {self.rate:.0f}")
        return None

    def delta(self, before: tuple, after: tuple) -> Sample:
        """The rounds between two readings, each modulo 16 bits."""
        good, bad = (after[0] - before[0]) & 0xFFFF, (after[1] - before[1]) & 0xFFFF
        if good + bad == 0:
            self._stalled = True
            return Sample(1, 1, f"{self.name} stopped: the C64 hung", hung=True)
        why = stalled(self.name, good + bad, after[-1] - before[-1], self.rate, self.unit)
        if why:
            self._stalled = True
        return with_stall(Sample(bad, good + bad, f"{bad} bad of {good + bad} {self.unit}" if bad else None), why)

    def teardown(self) -> None:
        self.board.reset()
        self.board.wait_for_menu()


class ReuFf00Probe(ReuLoopProbe):
    """The loop with its transfers started by the $FF00 write. A sample's
    checks are a compare and two $FF00 read-backs a round; it fails on a bad
    round or a wrong read-back."""

    bad_at_defaults = "is Special IO set to an REU, and does this firmware start a transfer on the $FF00 write?"

    def __init__(self, board: Board, program: Path, *, dwell: float = 10.0, log=print):
        super().__init__(board, program, dwell=dwell, log=log)
        self.name = "reuloop-ff00"
        self.remote = f"/treadmill/{self.name}.prg"

    def counters(self) -> tuple:
        good, bad, at = super().counters()
        b = self.board.link.read_memory(TRIGGERS, 2)
        return good, bad, b[0] | b[1] << 8, at

    def delta(self, before: tuple, after: tuple) -> Sample:
        got = super().delta(before, after)
        rounds = ((after[0] - before[0]) & 0xFFFF) + ((after[1] - before[1]) & 0xFFFF)
        wrong = (after[2] - before[2]) & 0xFFFF
        note = "; ".join(n for n in (got.note, f"{wrong} of {STARTS_A_ROUND * rounds} $FF00 writes read back wrong"
                                     if wrong else None) if n)
        return Sample(got.failures + wrong, got.samples + STARTS_A_ROUND * rounds, note or None, got.hung,
                      {"rounds": rounds, "bad_rounds": (after[1] - before[1]) & 0xFFFF, "wrong_ff00": wrong})
