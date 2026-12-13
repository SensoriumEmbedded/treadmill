"""idread: the C64's own count of wrong reads from TeensyROM-served bytes,
under the main image (read back by DMA) or under MinimalBoot (read off the
screen, since MinimalBoot refuses DMA)."""

from __future__ import annotations

import time
from pathlib import Path

from treadmill.board import Board
from treadmill.link import LinkError, TransportError
from treadmill.observe.channels import CONFIDENCE_FLOOR, ScreenChannel
from treadmill.programs.build import CHIP_SIZE
from treadmill.probes.usbload import usb_load
from treadmill.sweeps import Sample, Setting, StartError, SweepError, at_defaults, stalled, with_stall

IDREAD_RESULTS = 0xC000           # idread.a's counters: passes (16-bit), wrong ROM reads, wrong IO2 reads (24-bit)
IDREAD_ROM_READS_PER_PASS = 512   # two ROM pages, 256 rounds
IDREAD_IO_READS_PER_PASS = 256    # the IO2 page, 256 rounds
IDREAD_START_S = 6.0
RATE_S = 1.0                      # passes counted at the defaults once the loop runs: its rate, for stalls
MINIMAL_BANK = 64                 # a chip this high makes the main image hand the cartridge to MinimalBoot
DROP_S = 20.0                     # the launch, to the main image restarting as MinimalBoot
MINIMAL_S = 20.0                  # MinimalBoot answering once the port is back
# idread.a built with SHOW: its counters on the top row in hex (cells, width), digits as screen codes.
SHOW_FIELDS = ((0, 4), (5, 6), (12, 6))
# A-F are $01-$06 in the upper-case charset the programs set, and the same glyphs are $41-$46 in the
# lower/upper one, which the video reader may pick for a screen with no lower-case letters (C64 #14).
SHOW_DIGITS = {**{0x30 + i: i for i in range(10)}, **{0x01 + i: 10 + i for i in range(6)},
               **{0x41 + i: 10 + i for i in range(6)}}
SHOW_READS = 5


def unpack_counters(b: bytes) -> tuple[int, int, int, float]:
    """The eight bytes at ``IDREAD_RESULTS``: (passes, wrong ROM reads, wrong IO2 reads, when they were read)."""
    return b[0] | b[1] << 8, b[2] | b[3] << 8 | b[4] << 16, b[5] | b[6] << 8 | b[7] << 16, time.monotonic()


class IdReadProbe:
    """idread.a, an EasyFlash cartridge, reads its own ROM and the EasyFlash
    handler's IO2 page on the C64 and counts wrong answers per path; a
    sample is the counts added over ``dwell`` seconds, read by DMA, with
    both paths' shares in its note. Its writes count through the reads:
    each pass writes the IO2 page a new pattern and ``$DE00`` the other
    bank, so a wrong IO2 write is a wrong IO2 read and a wrong bank write
    a pass of wrong ROM reads (512). A sample whose passes a second fall
    under ``STALL_SHARE`` of the rate counted at the defaults in the setup
    stopped partway, and fails as a collapse."""

    name = "idread"

    def __init__(self, board: Board, program: Path, *, dwell: float = 1.0, drive: str = "sd",
                 remote: str = "/treadmill/idread.crt", usb_load: bool = False, log=print):
        self.board = board
        self.program = Path(program)
        self.dwell = dwell
        self.drive = drive
        self.usb_load = usb_load
        if usb_load:
            self.name = f"{self.name}-usbload"
        self.remote = remote
        self.log = log
        self.rate: float | None = None    # passes a second at the defaults
        self._stalled = False

    def _rate(self) -> float:
        """Passes a second over RATE_S of the workload."""
        before = self.counters()
        self.workload(RATE_S)
        after = self.counters()
        return ((after[0] - before[0]) & 0xFFFF) / max(after[-1] - before[-1], 1e-6)

    def setup(self) -> None:
        if not self.board.dma_allowed():
            raise SweepError("the idread probe reads its counters by DMA: it needs a TR+ running its main image")
        self.board.ensure_menu()
        self.board.link.push_file(self.program.read_bytes(), self.remote, self.drive)
        self.board.link.launch(self.remote, self.drive)
        # The first change can be the start-up zeroing the counters over what RAM held: a
        # cartridge that dies right after that passed this check on the bench. Two changes
        # mean the loop runs.
        deadline = time.monotonic() + IDREAD_START_S
        seen, moves = self.counters()[0], 0
        while time.monotonic() < deadline:
            time.sleep(0.5)
            passes = self.counters()[0]
            if passes != seen:
                seen, moves = passes, moves + 1
                if moves >= 2:
                    self._stalled = False
                    self.rate = self._rate()
                    return
        raise StartError("idread is not running on the C64: its pass counter does not move")

    def counters(self) -> tuple[int, int, int, float]:
        return unpack_counters(self.board.link.read_memory(IDREAD_RESULTS, 8))

    def sample(self, label: str, setting: Setting | None = None) -> Sample:
        if self._stalled:
            self.log(f"[sweep] idread stopped at the last value; relaunching for {label}")
            with at_defaults(setting, always=True):        # a CPU knob past its edge may not boot the menu
                self.setup()
        with at_defaults(setting):
            before = self.counters()
        self.workload()
        with at_defaults(setting):
            after = self.counters()
        return self.delta(before, after)

    def workload(self, seconds: float | None = None) -> None:
        """What runs while the C64 counts: ``dwell`` seconds, under USB load if asked."""
        seconds = self.dwell if seconds is None else seconds
        if self.usb_load:
            usb_load(self.board.link, seconds)
        else:
            time.sleep(seconds)

    def delta(self, before: tuple, after: tuple) -> Sample:
        """The counts between two readings, each modulo its counter's width."""
        passes = (after[0] - before[0]) & 0xFFFF
        rom = (after[1] - before[1]) & 0xFFFFFF
        io = (after[2] - before[2]) & 0xFFFFFF
        if passes == 0:
            self._stalled = True
            return Sample(1, 1, "idread stopped: the C64 hung", hung=True)
        rom_reads, io_reads = passes * IDREAD_ROM_READS_PER_PASS, passes * IDREAD_IO_READS_PER_PASS
        why = stalled(self.name, passes, after[-1] - before[-1], self.rate, "passes")
        if why:
            self._stalled = True
        return with_stall(Sample(rom + io, rom_reads + io_reads, f"rom {rom}/{rom_reads}, io2 {io}/{io_reads}"), why)

    def teardown(self) -> None:
        self.board.ensure_menu()


def with_minimal_chip(crt: bytes) -> bytes:
    """A cartridge image with an erased chip in bank ``MINIMAL_BANK`` added,
    which the cartridge never selects: enough for the main image to hand the
    whole image to MinimalBoot (FileParsers.ino)."""
    return (crt + b"CHIP" + (0x10 + CHIP_SIZE).to_bytes(4, "big") + bytes(2) + MINIMAL_BANK.to_bytes(2, "big")
            + (0x8000).to_bytes(2, "big") + CHIP_SIZE.to_bytes(2, "big") + b"\xff" * CHIP_SIZE)


class MinimalIdReadProbe(IdReadProbe):
    """idread under MinimalBoot, the image large EasyFlash cartridges run
    in. ``program`` is idread built with SHOW; the probe adds a bank-64 chip,
    launches it, follows the board's USB as it restarts in MinimalBoot, and
    reads the counters at ``$C000`` through a C64 Ultimate's own DMA where
    the station has one (``u64_api``), else off the screen by video. It
    changes the image the knobs belong to, so the sweep sets it up before
    it reads the defaults (``changes_image``), and the teardown resets back
    to the main image."""

    changes_image = True

    def __init__(self, board: Board, screen: ScreenChannel, program: Path, *, dwell: float = 2.0,
                 drive: str = "sd", usb_load: bool = False, log=print):
        super().__init__(board, program, dwell=dwell, drive=drive, remote="/treadmill/idread-mb.crt",
                         usb_load=usb_load, log=log)
        self.screen = screen
        self.name = "idread-minimal" + ("-usbload" if usb_load else "")

    def _by_ultimate(self) -> bool:
        return self.board.u64 is not None and self.board.station.has("u64_api")

    def counters(self) -> tuple[int, int, int, float]:
        if self._by_ultimate():
            # The Ultimate's HDMI capture reads a 6 as a G or a b and an 8 as a b (C64 Ultimate, NTSC,
            # 2026-12-02), and a digit the loop keeps for seconds never reads whole; its DMA is exact.
            return unpack_counters(self.board.u64.read_memory(IDREAD_RESULTS, 8))
        for _ in range(SHOW_READS):
            read = self.screen.read_video()
            values = []
            for start, width in SHOW_FIELDS:
                cells = range(start, start + width)
                if any(int(read.codes[i]) not in SHOW_DIGITS or read.confidence[i] < CONFIDENCE_FLOOR
                       for i in cells):
                    break
                values.append(int("".join("%x" % SHOW_DIGITS[int(read.codes[i])] for i in cells), 16))
            else:
                return values[0], values[1], values[2], time.monotonic()
            time.sleep(0.2)
        raise SweepError("idread's counters on the top row do not read whole")

    def setup(self) -> None:
        if not self.screen.has_video and not self._by_ultimate():
            raise SweepError("the MinimalBoot idread probe reads its counters by video: the station needs a "
                             "capture, its calibration and a glyph bank (or a C64 Ultimate's REST API)")
        self.board.ensure_menu()
        link = self.board.link
        link.push_file(with_minimal_chip(self.program.read_bytes()), self.remote, self.drive)
        link.launch(self.remote, self.drive)
        self.board.reconnect_after_drop(DROP_S)
        deadline = time.monotonic() + MINIMAL_S
        while self.board.link.fw_check() != "minimal":
            if time.monotonic() > deadline:
                raise StartError(f"MinimalBoot did not answer within {MINIMAL_S:.0f} s of the hand-off")
            time.sleep(0.5)
        deadline = time.monotonic() + IDREAD_START_S
        seen, moves = None, 0
        while time.monotonic() < deadline:
            try:
                passes = self.counters()[0]
            except SweepError:
                passes = None
            if passes is not None and seen is not None and passes != seen:
                moves += 1
                if moves >= 2:
                    self._stalled = False
                    self.rate = self._rate()
                    return
            seen = passes if passes is not None else seen
            time.sleep(0.3)
        raise StartError("idread is not counting on the C64's top row under MinimalBoot")

    def sample(self, label: str, setting: Setting | None = None) -> Sample:
        if self._stalled:
            self.log(f"[sweep] idread stopped at the last value; handing off to MinimalBoot again for {label}")
            self._back_to_minimal()
            if setting is not None:
                setting.again()            # a fresh MinimalBoot starts at its own defaults
        try:
            got = super().sample(label, setting)
        except (LinkError, TransportError, SweepError):
            if not self._left():
                raise
            got = None
        if got is None or self._left():
            # Below nS_MaxAdj's lower edge MinimalBoot starts the main image on its own (isrButton ->
            # runMainTRApp_FromMin; the 250425 C64 with a Kawari, PAL, 2026-11-25): a failure at this
            # value, not a lost board.
            self.log(f"[sweep] MinimalBoot left for the main image at {label}; handing off to it again")
            self._back_to_minimal()
            return Sample(1, 1, "MinimalBoot left for the main image", hung=True)
        return got

    def _left(self) -> bool:
        """MinimalBoot no longer answers: its port dropped, or the main image answers instead."""
        if self.board.link.stream.ended:
            return True
        try:
            return self.board.link.fw_check() != "minimal"
        except (LinkError, TransportError):
            return self.board.link.stream.ended

    def _back_to_minimal(self) -> None:
        """A fresh MinimalBoot with idread counting, at its own defaults."""
        if self.board.link.stream.ended:
            self.board.reconnect_after_drop(DROP_S)      # already gone: the main image's port comes back
            self.board.wait_for_menu()
        else:
            self.teardown()                              # a reset leaves MinimalBoot for the main image
        self.setup()

    def teardown(self) -> None:
        try:
            self.board.link.reset()      # out of MinimalBoot: the board restarts in its main image
        except (LinkError, TransportError):
            pass                         # the reply can be cut off by the port dropping
        self.board.reconnect_after_drop(DROP_S)
        self.board.wait_for_menu()
