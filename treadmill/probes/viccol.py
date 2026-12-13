"""viccol: what the VIC latched from an Ultimax cartridge, told by its own
collision registers.

vicrom judges the same fetches by a captured picture against a threshold,
which leaves a small count open to argument. ``viccol.a`` has the C64 judge
them: its sprites sit in pairs over blank characters, the two of a pair with
complementary data, so a frame fetched right sets no bit in ``$D01E`` (sprite
against sprite) or ``$D01F`` (sprite against background). A byte fetched
from a wrong address, or latched before the cartridge drove it or after it
let go, brings pixels where its partner or the background has them, and the
frame is counted. The source says how the ROM is laid out to make every such
byte show.

``viccol`` has only its charset in ROMH, as vicrom has: the VIC fetches the
glyphs while Phi2 is low, in the TeensyROM's VIC cycles (nS_VICStart,
nS_VICDHold), and a blank that comes out with a pixel set touches the sprite
over it. Its sprites and screen matrix are in RAM. ``viccol-high`` keeps
those in ROMH too, so the VIC also reads the cartridge while Phi2 is high
with the CPU halted (the screen matrix on bad lines, each sprite row's first
and last byte: nS_RWnReady, nS_PLAprop and nS_DataHold), and a sprite byte
gone wrong touches its partner. With those fetches it loads the Phi2
interrupt as vicrom-high does, so a sweep holds nS_VICDHold where a TR+ has
kept answering (``pins``); a machine on which vicrom-high silences the board
will lose it under this one as well (BACKLOG 59).

Before it counts, the cartridge checks that the registers answer on this
machine, a sprite moved onto another and one moved over solid characters,
and the probe refuses a machine where they do not. The counters are read by
DMA, so it needs a TR+ on the main image; no video.
"""

from __future__ import annotations

import time
from pathlib import Path

from treadmill.board import Board
from treadmill.probes.vicrom import HIGH_VICDHOLD
from treadmill.sweeps import Sample, Setting, SweepError, at_defaults, stalled, with_stall

FRAMES, READY, READY_VALUE = 0x0F00, 0x0F04, 0x5A
COUNTERS = 11                     # $0F00-$0F0A: frames, ready, bad frames (24-bit), the last $D01E and $D01F, the check
CHECK_SPRITES, CHECK_BACKGROUND = 0x01, 0x02
START_S = 15.0
# Both baselines on the Kawari C64's TR+ (registry 002b, 2026-12-14) counted one frame with a collision within
# about two seconds of READY, and no window after them did; its cause is not known. Nothing is counted before
# this has passed, a relaunch's first window included.
SETTLE_S = 2.5


def sprites_named(mask: int) -> str:
    return " ".join(str(n) for n in range(8) if mask >> n & 1) or "none"


class VicColProbe:
    name = "viccol"

    def __init__(self, board: Board, program: Path, *, dwell: float = 2.0, drive: str = "sd",
                 name: str = "viccol", remote: str | None = None, settle: float = SETTLE_S, log=print):
        self.name = name
        self.pins = {"i": HIGH_VICDHOLD} if name == "viccol-high" else {}
        self.board = board
        self.program = Path(program)
        self.dwell = dwell
        self.settle = settle
        self.drive = drive
        self.remote = remote or f"/treadmill/{name}.crt"
        self.log = log
        self.rate: float | None = None    # frames a second at the defaults
        self.check: int | None = None
        self.baseline: int | None = None  # frames with a collision over one dwell at the defaults
        self._stalled = False

    def _counters(self) -> tuple[int, int, int, int, int, float]:
        """(frames, frames with a collision, the last $D01E, the last $D01F, the self-check, when read)."""
        b = self.board.link.read_memory(FRAMES, COUNTERS)
        return b[0] | b[1] << 8, b[5] | b[6] << 8 | b[7] << 16, b[8], b[9], b[10], time.monotonic()

    def _launch(self) -> None:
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
            raise SweepError(f"{self.name} never reported ready")
        self.check = self._counters()[4]
        missing = [what for bit, what in ((CHECK_SPRITES, "a sprite on another"),
                                          (CHECK_BACKGROUND, "a sprite on solid characters")) if not self.check & bit]
        if missing:
            raise SweepError(f"{self.name}'s self-check failed: this machine's collision registers did not answer "
                             + " or ".join(missing) + ", so they can judge nothing here")
        time.sleep(self.settle)

    def setup(self) -> None:
        if not self.board.dma_allowed():
            raise SweepError("the viccol probe reads its counters by DMA: it needs a TR+ on the main image")
        self._launch()
        before = self._counters()
        time.sleep(self.dwell)
        after = self._counters()
        frames, seconds = (after[0] - before[0]) & 0xFFFF, after[-1] - before[-1]
        self.rate = frames / seconds if seconds > 0 else None
        self.baseline = (after[1] - before[1]) & 0xFFFFFF
        self._stalled = False
        named = (f" (the last: sprites {sprites_named(after[2])} against each other, {sprites_named(after[3])} "
                 f"against the background)" if self.baseline else "")
        self.log(f"[sweep] {self.name} at the defaults: the registers answered the self-check; {self.baseline} of "
                 f"{frames} frames with a collision{named}")

    def sample(self, label: str, setting: Setting | None = None) -> Sample:
        if self._stalled:
            self.log(f"[sweep] {self.name} stopped at the last value; relaunching for {label}")
            with at_defaults(setting, always=True):
                self.board.reset()
                self.board.wait_for_menu()
                self._launch()
        before = self._counters()
        time.sleep(self.dwell)
        after = self._counters()
        frames, seconds = (after[0] - before[0]) & 0xFFFF, after[-1] - before[-1]
        if not frames:
            self._stalled = True
            return Sample(1, 1, f"{self.name} stopped: the C64 hung", hung=True)
        why = stalled(self.name, frames, seconds, self.rate, "frames")
        if why:
            self._stalled = True
        bad = (after[1] - before[1]) & 0xFFFFFF
        measure = {"frames": frames, "collided": bad}
        note = None
        if bad:
            measure.update(sprite_sprite=sprites_named(after[2]), sprite_background=sprites_named(after[3]))
            note = (f"{bad} of {frames} frames with a collision: sprites {sprites_named(after[2])} against each "
                    f"other, {sprites_named(after[3])} against the background")
        return with_stall(Sample(bad, frames, note, measure=measure), why)

    def teardown(self) -> None:
        self.board.reset()
        self.board.wait_for_menu()

    def info(self) -> dict:
        return {"check": self.check, "baseline": self.baseline, "rate": self.rate, "program": self.program.name}
