"""A TeensyROM main image at the far end of an in-process pipe, answering the
commands as ``docs/ControlComms.md`` describes them. The self-tests run the
link against it with no hardware; it is the Python counterpart of the MCP
server's ``tools/mcp/test/fake-board.mjs`` and models the same details,
including the two 32-bit stats the firmware appends after a menu-only
command."""

from __future__ import annotations

import json
import re
import struct
import threading
import time
from dataclasses import dataclass, field

from selftest.fake_menu import TREE, UP_DIR, FakeMenu
from selftest.fake_multiio import FakeMultiIO
from selftest.fake_programs import ExpPort, ExtPorts, ReuChecker
from treadmill.c64.screen import (
    C128_RESET, CHARSET_LOWER_UPPER, CHARSET_UPPER_GRAPHICS, KEYBUF, KEYBUF_128, KEYBUF_SIZE, KEYCOUNT, KEYCOUNT_128,
    RESET_VECTOR, REVERSE_VIDEO, SCREEN_BYTES, SCREEN_COLUMNS, SCREEN_RAM_DEFAULT, SCREEN_ROWS, VIC_MEMPTR,
    codes_for_text,
)
from treadmill.firmware.hexinfo import (
    HOST_FLASH_MAGIC, HOST_ID_MAGIC, HOST_ID_OFFSET, HOST_NONE, HOST_SLOT_BASE, HOST_SLOT_BYTES, HOST_VECTOR_MAGIC,
    host_line,
)
from treadmill.knobs import KNOBS, standard_of
from treadmill.link.banner import parse_banner
from treadmill.mfg import IGETIN, JIFFY_CLOCK, LED_ROW
from treadmill.link.protocol import (
    ACK, C64_PAUSE_OFF, C64_PAUSE_ON, DELETE_FILE, DIR_END, DIR_START, DRIVE_SD, DRIVE_TEENSY, DRIVE_USB, FAIL,
    FW_CHECK, FW_FULL, FW_MINIMAL, GET_DIR_NDJSON, GET_FILE, GOOD_SID, LAUNCH_FILE, MENU_ONLY, PING, POST_FILE,
    READ_C64_MEM, RESET_C64, SNOOP_TAP, SPANS_LOCKED, SPANS_MAX, VERSION_INFO, WRITE_C64_MEM, WRITE_C64_SPANS,
    board_reply, checksum,
)
from treadmill.link.transport import PipeEnd, open_pipe

WAIT_S = 2.0
LETTER_ARG_S = 0.2              # a bare 't': the firmware's read() finds nothing and lists at once
DISCARD_QUIET_S = 1.0           # DiscardCmdInput: twice SerialTimoutMillis of nothing arriving
STATS_TRAILER = bytes([1, 0, 0, 0, 0x00, 0x2C, 0xA3, 0x30])
BANNER = ("\n  FW: TeensyROM+ v0.9\r\n      Oct 30 2026, 10:00:00\r\n"
          "  Teensy: 816MHz  55.0C  UID: 19277260\r\n  C64  NTSC Vid  60 Hz\n  Boot: complete\n")
BANNER_TR = BANNER.replace("TeensyROM+", "TeensyROM")
TR_BASIC_ITEM = "BASIC TR Command IO access only"      # the menu item that leaves BASIC under the TR BASIC handler
READY_LINE = "TeensyROM+ v0.9 ready!\n"
# Commands the firmware answers whatever else it is doing (ProcessCommand's first switch).
ALWAYS = {FW_CHECK, VERSION_INFO, RESET_C64, LAUNCH_FILE, C64_PAUSE_ON, C64_PAUSE_OFF,
          READ_C64_MEM, WRITE_C64_MEM, WRITE_C64_SPANS, SNOOP_TAP}
# The timing knobs at the firmware's NTSC C64 defaults, by their 't' letter (treadmill.knobs).
KNOB_DEFAULTS = {k.letter: k.default("NTSC") for k in KNOBS.values()}
# idread.a as the fake runs it: passes a second, and the share of a path's reads that go wrong
# per nanosecond the sample point lies outside that path's clean window.
IDREAD_RESULTS = 0xC000
IDREAD_PASSES_PER_S = 1500.0
IDREAD_WRONG_PER_NS = 0.02
MINIMAL_BANK = 64                 # a chip in this EasyFlash bank or above makes the main image hand off
REU_ROUNDS_PER_S = 142.0          # the bench's rate: about 1,420 rounds in 10 s
Z_PAGE_S = 0.2                    # z###'s time a page, as the bench's: 300 pages in about a minute
REU_NAMES = ("512KB REU", "REU+USB Mouse/Disk")
# The Special IOs that serve each Multi IO service a probe reads, by the Multi IO row's name.
SERVED_BY = {"REU": REU_NAMES, "SwiftLink": ("Swift-Turbo/Modem",)}
# The built-in programs the manufacturing test launches, by the name ending their path.
PROGRAMS = {"TeensyROM External Ports Test": ExtPorts, "TR+ C64 Expansion Port Test": ExpPort,
            "REU-Checker v1.0            +REU": ReuChecker}
# Hot keys at the EEPROM defaults on a TR+ (Teensy.ino): 2 is the REU checker.
HOT_KEYS = {2: "/Test+Diags/REU-Checker v1.0            +REU"}
KERNAL_GETIN = (0xF13E).to_bytes(2, "little")     # IGETIN as RESTOR sets it
# The bytes the menu's loader looks at in a KERNAL (PRGLoadStartReloc.s): JiffyDOS's mark at $F7F5,
# JaffyDOS's at $FA00, each with the F-key vector it sets; a stock KERNAL (901227-03) has neither.
F7F5, FA00 = 0x17F5, 0x1A00
FKEY_MARKS = ((F7F5, 0x33, 0xF672), (FA00, 0x20, 0xFA88))
STOCK_KERNAL = bytes(0x84 if i == F7F5 else 0xC6 if i == FA00 else 0 for i in range(0x2000))
# The Installed Extension page's package rows as a TR+ showed them for the master image's card.
FAKE_PACKAGES = ("  GBVM       gb,gbc", "  GGVM       gg", "  MPE        mpe", "  NESVM      nes",
                 "  TRITARI    a26,a52,a78")
LED_QUESTION_ROW = SCREEN_RAM_DEFAULT + LED_ROW * SCREEN_COLUMNS
LED_QUESTION_MARK = codes_for_text("Y/N")
# 'tq' on a DbgDoubleSample build: the bus cycles a second the fake compares, and the share of them it
# reports as read early while a knob is under its ``dbl_edges`` value, with the lines it names (GPIO bits).
DBL_CYCLES_PER_S = 985_000
DBL_SHARE = 0.01
DBL_READ_GAP = 35        # ns of code between isrPHI2's address read and its select read
DBL_ADDR_LINES, DBL_SEL_LINES, DBL_VIC_LINES = 0x03C00000, 0x00000100, 0x10000000
# vicrom-high's sprites cover text rows 8-11 from column 2 to 27 (vicrom.py's SPRITE_BOX); these cells lie
# wholly inside, where the fake draws a sprite fault.
SPRITE_CELLS = tuple(row * SCREEN_COLUMNS + col for row in (9, 10) for col in range(3, 27))
# faults["vic_flicker_cells"]: this many cells under vicrom alternate between two codes every frame at any
# value, as a capture's jitter moves a glyph's edge pixels; they sit outside the sprites' box.
FLICKER_CELLS = tuple(range(0, 8 * SCREEN_COLUMNS, 7))
# The menu's Jupiter Lander: where its instructions page draws the ship, inside the game probe's view of it.
LANDER_SHIP_ROWS = range(7, 12)
LANDER_SHIP_COLUMNS = range(14, 26)


@dataclass
class C64Loop:
    """reuclient.a's or cpuwatch.a's counters at $C110 (clean rounds, bad
    rounds), advanced by the clock: every round of the REU client is bad
    without an REU at Special IO, and a share of either's while the DMA
    knobs are outside their windows."""
    last: float
    needs_reu: bool = True
    rounds: float = 0.0
    bad: float = 0.0
    collapse_ns: int | None = None    # this far outside, the client crashes and counts nothing more
    crashed: bool = False
    breaks_ns: int | None = None      # this far outside, every round goes bad until a relaunch (BACKLOG 49)
    broken: bool = False
    wrong_ff00: float = 0.0           # reuclient.a built with FF00: $FF00 writes that read back wrong, at $C116
    refreshed: float = 0.0            # refresh.a: bytes changed in the page the VIC refreshes, at $C116
    landed: float = 0.0               # refresh.a: bytes a transfer wrote wrong, at $C11C
    unequal: float = 0.0              # refresh.a: compares the REU did not report equal, at $C11F
    began: float = 0.0                # when its last wait ended
    pace: float = 1.0                 # times REU_ROUNDS_PER_S
    told: int = 0                     # the wait the host last asked for, and when it ends
    resumes: float | None = None
    ends: float | None = None         # when it has run the rounds it was given, and waits by itself

    def advance(self, now: float, reu: bool, dma_outside_ns: int, ff00_share: float = 0.0, spoiled: bool = False) -> None:
        reu = reu or not self.needs_reu
        dt = max(0.0, now - self.last)
        self.last = now
        if self.collapse_ns is not None and dma_outside_ns > self.collapse_ns:
            self.crashed = True
        if self.crashed:
            return
        if self.breaks_ns is not None and dma_outside_ns > self.breaks_ns:
            self.broken = True
        n = dt * REU_ROUNDS_PER_S * self.pace
        share = 1.0 if not reu or self.broken or spoiled else min(1.0, dma_outside_ns * IDREAD_WRONG_PER_NS)
        self.bad += n * share
        self.rounds += n * (1.0 - share)
        self.wrong_ff00 += 2 * n * ff00_share

    def bytes(self) -> bytes:
        good, bad = int(self.rounds) & 0xFFFF, int(self.bad) & 0xFFFF
        return bytes([good & 0xFF, good >> 8, bad & 0xFF, bad >> 8])


@dataclass
class KrLoop:
    """krread.a's counters at $C110 (passes; the rest of the reads without
    the replacement with HIRAM set, with it over RAM; the first reads after
    the write, the same two ways), advanced by the clock: all of them wrong
    when Kernal Replace is not serving the probe KERNAL, a share while the
    sense knob in use lies outside its window. ``first_miss``: every pass's
    first read with HIRAM set misses whatever the knob, as 002b's Skoe sense
    did on NTSC."""
    last: float
    serving: bool
    first_miss: bool = False
    passes: float = 0.0
    rom: float = 0.0
    ram: float = 0.0
    rom_first: float = 0.0
    ram_first: float = 0.0
    stops: float | None = None    # when it hung partway (FakeBoard.until)

    def advance(self, now: float, outside_ns: int) -> None:
        dt = max(0.0, now - self.last)
        self.last = now
        n = dt * REU_ROUNDS_PER_S
        share = 1.0 if not self.serving else min(1.0, outside_ns * IDREAD_WRONG_PER_NS)
        self.passes += n
        self.rom += n * share
        self.ram += n * share / 2
        self.rom_first += n if self.first_miss else n * share / 28
        self.ram_first += n * share / 56

    def bytes(self) -> bytes:
        return b"".join((int(v) & 0xFFFF).to_bytes(2, "little")
                        for v in (self.passes, self.rom, self.ram, self.rom_first, self.ram_first))


@dataclass
class KrWrites:
    """krwrites.a's counters at $C110 (passes of 256 rounds, wrong rounds, the
    last unequal pair), or krscroll.a's rounds there. ``losing``: each host
    access costs one, a wrong round for krwrites and the program for krscroll,
    as firmware whose DMA start misses the KERNAL reads does."""
    began: float
    losing: bool
    scroll: bool = False
    wrong: int = 0
    stopped: float | None = None

    def access(self) -> None:
        if self.losing:
            self.wrong += 1
            if self.scroll and self.stopped is None:
                self.stopped = time.monotonic()

    def bytes(self) -> bytes:
        count = int(((self.stopped or time.monotonic()) - self.began) * REU_ROUNDS_PER_S) & 0xFFFF
        if self.scroll:
            return count.to_bytes(2, "little")
        return count.to_bytes(2, "little") + (self.wrong & 0xFFFF).to_bytes(2, "little") + bytes(
            [1, 0] if self.wrong else [0, 0])


@dataclass
class KrHold:
    """krhold.a's rounds at $C110, 24 bits, while the C64 is not held."""
    since: float | None              # running since, None while held
    ran: float = 0.0

    def hold(self) -> None:
        if self.since is not None:
            self.ran, self.since = self.ran + time.monotonic() - self.since, None

    def go(self) -> None:
        if self.since is None:
            self.since = time.monotonic()

    def bytes(self) -> bytes:
        running = time.monotonic() - self.since if self.since is not None else 0.0
        return (int((self.ran + running) * REU_ROUNDS_PER_S) & 0xFFFFFF).to_bytes(3, "little")


class ReuStream:
    """reustream.a: its parameter page at $0E00, a run started by its go byte
    and done ``seconds`` later. A command that arrives during the run is
    counted, as it can cost the C64 a register access. faults["reu_statuses"]
    are the bad statuses of the next runs, a list each; faults["reu_stream_hangs"]
    of them never end."""

    PAR = 0x0E00

    def __init__(self, board: "FakeBoard", seconds: float = 0.2):
        self.board, self.seconds = board, seconds
        self.began: float | None = None
        self.interrupted = 0
        self.params = b""
        board.memory[self.PAR:self.PAR + 0x100] = bytes(0x100)
        board.memory[self.PAR] = 0x5A

    def go(self) -> None:
        self.params = bytes(self.board.memory[self.PAR + 3:self.PAR + 12])
        self.board.reu_runs.append(self.params)
        self.began = time.monotonic()

    def command(self) -> None:
        """Another command has reached the board."""
        if self.began is None:
            return
        if self.board.faults.get("reu_stream_hangs"):
            return
        if time.monotonic() - self.began < self.seconds:
            self.interrupted += 1
            self.board.reu_interrupted += 1
            return
        self.began = None
        page = self.board.memory
        runs = self.board.faults.get("reu_statuses") or []
        bad = runs.pop(0) if runs else []
        for n, status in enumerate(bad):
            at = self.PAR + 0xA0 + 6 * n
            page[at:at + 6] = bytes([status, 1, 2, 0, 7 + n, 0])
            page[self.PAR + (0x13 if status & 0x20 else 0x15 if not status & 0x40 else 0x24)] += 1
        page[self.PAR + 0x1E] = 6 * len(bad)
        page[self.PAR + 2] = 0xA5


@dataclass
class IdRead:
    """The counters idread.a would leave at $C000, advanced by the clock each
    time they are read: a path's wrong reads accrue only while the sample
    point is outside its clean window."""
    last: float
    passes: float = 0.0
    rom_wrong: float = 0.0
    io_wrong: float = 0.0

    def advance(self, now: float, rom_outside_ns: int, io_outside_ns: int, pace: float = 1.0) -> None:
        dt = max(0.0, now - self.last)
        self.last = now
        passes = dt * IDREAD_PASSES_PER_S * pace
        self.passes += passes
        self.rom_wrong += passes * 512 * min(1.0, rom_outside_ns * IDREAD_WRONG_PER_NS)
        self.io_wrong += passes * 256 * min(1.0, io_outside_ns * IDREAD_WRONG_PER_NS)

    def bytes(self) -> bytes:
        passes = int(self.passes) & 0xFFFF
        rom, io = int(self.rom_wrong) & 0xFFFFFF, int(self.io_wrong) & 0xFFFFFF
        return bytes([passes & 0xFF, passes >> 8, rom & 0xFF, (rom >> 8) & 0xFF, rom >> 16,
                      io & 0xFF, (io >> 8) & 0xFF, io >> 16])


@dataclass
class VicCol:
    """viccol.a's counters at $0F00: a frame 60 times a second, and each one
    with a collision while a knob the VIC's fetches depend on is outside its
    window. The registers name sprites 0 and 1 against each other. ``due``:
    when a frame collides once on its own (faults["viccol_launch_glitch_s"])."""
    last: float
    frames: float = 0.0
    bad: int = 0
    last_ss: int = 0
    last_sb: int = 0
    due: list = field(default_factory=list)

    def advance(self, now: float, outside: bool) -> None:
        made = max(0.0, now - self.last) * 60
        whole = int(self.frames + made) - int(self.frames)    # so a read never sees more collisions than frames
        self.last = now
        self.frames += made
        if outside and whole:
            self.bad += whole
            self.last_ss, self.last_sb = 0x03, 0x00
        for at in [at for at in self.due if at <= now]:
            self.due.remove(at)
            self.bad += 1
            self.last_ss, self.last_sb = 0x03, 0x00

    def bytes(self, check: int) -> bytes:
        frames, bad = int(self.frames) & 0xFFFF, int(self.bad) & 0xFFFFFF
        return bytes([frames & 0xFF, frames >> 8, 0, 0, 0x5A, bad & 0xFF, (bad >> 8) & 0xFF, bad >> 16,
                      self.last_ss, self.last_sb, check])


EF_PASSES_PER_S = 4.0             # efbanks.a as the fake runs it: whole passes a second
EF_NAME = "TREADMILL EFBANKS"     # efbanks.a's CRT name, as build.py writes it
EF_SWAP_LINES = "L00: 00104010   H01: 00106020   1 mS swp\nL02: 00108030   2 mS swp\n"   # IOH_EasyFlash.c's format
# MinimalBoot prints the swaps for as long as efbanks runs: 3,268 lines in 70 s on a TR+ in the C64
# 002b (2026-12-18), so its serial never goes quiet until the board resets.
EF_SWAP_EVERY_S = 0.005


@dataclass
class EfBanks:
    """efbanks.a's counts, by the clock: passes, every page right."""
    start: float

    def counts(self, now: float) -> tuple[int, int, int, int]:
        return int(max(0.0, now - self.start) * EF_PASSES_PER_S), 0, 0, 0


C128_SIGNATURE = b"C128 CARTRIDGE"
C128_LINE = "TREADMILL C128 ROML 16K ROMH 16K"   # c128cart.a's line, printed under BASIC 7.0's banner
C128_BANNER = ["", " COMMODORE BASIC V7.0 122365 BYTES FREE", "   (C)1985 COMMODORE ELECTRONICS, LTD.",
               "         (C)1977 MICROSOFT CORP.", "           ALL RIGHTS RESERVED", ""]
C64_BANNER = ["", "    **** COMMODORE 64 BASIC V2 ****", "", " 64K RAM SYSTEM  38911 BASIC BYTES FREE", "",
              "READY."]
C64_RESET = (0xFCE2).to_bytes(2, "little")


class C128Basic:
    """BASIC 7.0 after c128cart.a's line, as far as GO64: the line typed
    through the 128-mode keyboard buffer, its question, then the C64."""

    def __init__(self, board: "FakeBoard"):
        self.board, self.line, self.sure = board, "", False
        self.rows = [*C128_BANNER, C128_LINE, "", "READY."]
        board.show(self.rows, charset=CHARSET_UPPER_GRAPHICS)
        board.memory[RESET_VECTOR:RESET_VECTOR + 2] = C128_RESET.to_bytes(2, "little")
        board.memory[KEYCOUNT_128] = 0

    def key(self, code: int) -> None:
        if code != 0x0D:
            self.line += chr(code)
            return
        line, self.line = self.line, ""
        if self.sure and line == "Y":
            self.board.c128basic = None
            self.board.show(C64_BANNER, charset=CHARSET_UPPER_GRAPHICS)
            self.board.memory[RESET_VECTOR:RESET_VECTOR + 2] = C64_RESET
        elif line == "GO64":
            self.sure = True
            self.rows += ["GO64", "ARE YOU SURE?"]
            self.board.show(self.rows, charset=CHARSET_UPPER_GRAPHICS)


REG_ROUNDS_PER_S = 55.0           # reureadback.a with HAMMER: 256 passes of 7 reads, about 71 cycles a pass
REG_WRITTEN = bytes([0xA5, 0x3C, 0xC3, 0x5A, 0x01, 0x96, 0x69])
SWIFT_WRITTEN = bytes([0xAA, 0x55])   # with SWIFT too: SwiftLink's command and control registers
MENU_PASSES_PER_S = 2600.0        # menuread.a: two register reads and the version string a pass
MENU_ENTRY = (0xC050).to_bytes(2, "little")
HANG_AFTER_S = 0.1                # faults["hangs_partway_above"]: how long a program runs there before it hangs


@dataclass
class RegHammer:
    """reureadback.a built with HAMMER: its counters at $C110, its pass at
    $FE and its histogram at $C200 advanced by the clock. Each read goes
    wrong with the same chance; an attempt starts at the first register and
    ends at its first wrong read or at a clean pass, as the loop's do. With
    no REU at Special IO most reads are open bus, wrong again on the second
    read; with one, a share go wrong while the REU read path's window misses
    the sample point, each counted as late or, one in ten (``late_share``),
    wrong twice, under the written value with bit 1 flipped. ``late[0]``
    takes what the host's jobs add as well."""
    last: float
    reu: bool                     # the handler it reads is served (the REU, or SwiftLink with SWIFT)
    written: bytes = REG_WRITTEN
    late_share: float = 0.9       # faults["reg_late_share"]: the misses right on a second read
    passes: float = 0.0           # clean passes
    late: list[float] = field(default_factory=lambda: [0.0] * 7)
    twice: list[float] = field(default_factory=lambda: [0.0] * 7)
    stops: float | None = None    # when it hung partway (FakeBoard.until)
    path: str = "reu"             # its window in FakeBoard.windows

    @property
    def registers(self) -> int:
        return len(self.written)

    def advance(self, now: float, outside_ns: int) -> None:
        """A read takes about 10 cycles, a miss about 50 more, so a loop that
        misses often reads slower, and its 16-bit counts last a few seconds."""
        dt = max(0.0, now - self.last)
        self.last = now
        share = 0.75 if not self.reu else min(1.0, outside_ns * IDREAD_WRONG_PER_NS)
        reads = dt * REG_ROUNDS_PER_S * 256 * 7 / (1.0 + 5.0 * share)
        clean = (1.0 - share) ** self.registers          # an attempt's chance of reading every register right
        attempts = reads * share / (1.0 - clean) if share else reads / self.registers
        self.passes += attempts * clean
        late = self.late_share if self.reu else 0.0
        for k in range(self.registers):
            missed = attempts * (1.0 - share) ** k * share
            self.late[k] += missed * late
            self.twice[k] += missed * (1.0 - late)

    def bytes(self) -> bytes:
        """$C110-$C146: rounds, bad pages, seed, then each register's late and twice counts."""
        out = bytearray(0x37)
        out[0:2] = (int(self.passes) // 256 & 0xFFFF).to_bytes(2, "little")
        for k in range(self.registers):
            late, twice = int(self.late[k]) & 0xFFFF, int(self.twice[k]) & 0xFFFF
            out[0x10 + k], out[0x18 + k] = late & 0xFF, late >> 8
            out[0x28 + k], out[0x30 + k] = twice & 0xFF, twice >> 8
        return bytes(out)

    def pass_byte(self) -> int:
        return int(self.passes) % 256

    def histogram(self) -> bytes:
        out = bytearray(512 * self.registers)
        for k, v in enumerate(self.written):
            count = (int(self.late[k]) + int(self.twice[k])) & 0xFFFF
            out[512 * k + (v ^ 0x02)], out[512 * k + 256 + (v ^ 0x02)] = count & 0xFF, count >> 8
        return bytes(out)


@dataclass
class MenuRead:
    """menuread.a in the menu's place: its counters at $C000, a share of each
    pass's reads wrong while the menu's IO1 read path misses the sample point."""
    last: float
    length: int
    passes: float = 0.0
    io: float = 0.0
    string: float = 0.0
    stops: float | None = None    # when it hung partway (FakeBoard.until)

    def advance(self, now: float, outside_ns: int) -> None:
        dt = max(0.0, now - self.last)
        self.last = now
        passes = dt * MENU_PASSES_PER_S
        share = min(1.0, outside_ns * IDREAD_WRONG_PER_NS)
        self.passes += passes
        self.io += passes * 2 * share
        self.string += passes * (self.length + 1) * share

    def bytes(self) -> bytes:
        return ((int(self.passes) & 0xFFFF).to_bytes(2, "little") + (int(self.io) & 0xFFFFFF).to_bytes(3, "little")
                + (int(self.string) & 0xFFFFFF).to_bytes(3, "little"))


@dataclass
class FakeBoard:
    image: str = "main"                  # main | minimal
    banner: str = BANNER
    busy: bool = False                   # a launched program's handler is active
    silent: bool = False                 # an extension image: answers nothing
    starved: bool = False                # silent until the power is cut: faults["game_silent_above"]
    deaf: bool = False                   # TR BASIC's handler: the port's bytes go to the C64 program until a reset
    stall_until: float = 0.0             # loop() loading a directory (faults["dir_load_s"]): commands wait until then
    dma: bool = True                     # a TR+; a plain TR has no DMA commands at all
    memory: bytearray = field(default_factory=lambda: bytearray(b"\x20" * 0x10000))
    files: dict[str, bytes] = field(default_factory=dict)
    directories: list[str] = field(default_factory=lambda: ["/"])
    listing: list[dict] = field(default_factory=list)
    launched: list[tuple[int, str]] = field(default_factory=list)
    received: list[int] = field(default_factory=list)
    chatter_on_launch: str = "Loading IO handler: TeensyROM\n"
    boot_polls: int = 0                  # how many version polls say "in progress" after a reset
    booting_for: int = 0
    startup_sid: bool = False            # the menu's startup SID, loaded partway through a boot, still to report
    # Printed once in front of the next command's reply: loop() serving BtnPressed (a Settings exit,
    # a MENU press) between a command's arrival and its reply (seen on the bench, ahead of a DMA read's Ack).
    text_before_reply: str = ""
    heartbeat: bool = False              # a launched hello.a is ticking its bottom-right cell
    flooding: bool = False               # a line printed in a loop (flood())
    dma_bit_once: tuple = ()             # screen cells the next DMA read of the screen returns with bit 1 low
    born: float = field(default_factory=time.monotonic)     # power-on, for faults timed from it
    menu_draws_by_item: bool = False     # FakeMenu.draw_by_item from the first redraw on
    menu: object = field(default=None, repr=False)
    # The bus timing model: the firmware samples the select lines at max(nS_PLAprop, nS_RWnReady),
    # both counted from the cycle's start, and a path's reads come back right only while that point
    # is inside its window. IO goes wrong first both ways: its selects settle later (a decoder after
    # the PLA) and its data leaves later (after both ROM tests and a handler call). Outside the IO
    # window the menu shows wrong item-type marks and idread counts wrong IO2 reads.
    # The REU's registers ("reu") and the menu's own IO1 reads ("io1") run more code before they drive the
    # byte than the EasyFlash IO2 page does, so their windows end lower.
    windows: dict = field(default_factory=lambda: {"io": (146, 210), "rom": (130, 230), "reu": (146, 200),
                                                   "io1": (146, 195), "swift": (146, 205)})
    # The other CPU-cycle knobs, each with a window of its own: outside any of them a path's reads go
    # wrong too. nS_DataSetup latches the C64's writes, so it counts against IO (idread's IO2 page) only.
    knob_windows: dict = field(default_factory=lambda: {"s": (160, 330), "h": (330, 460), "m": (930, 1100)})
    # The DMA knobs' windows: outside any of them the board's own DMA (z###, the REU) goes wrong. Wide
    # for nS_DMADataHold and nS_DMADataSetup, so that nS_DMASetup with the sums held decides alone.
    dma_windows: dict = field(default_factory=lambda: {"e": (380, 480), "w": (360, 520), "y": (300, 480),
                                                       "a": (0, 300), "b": (100, 330)})
    # Below this nS_DMASetup the DMA drives into the VIC's half of the cycle: stray cells on screen, a
    # cell for every ns, before the data goes wrong at the window's edge (as PR #99's sweeps showed).
    vic_noise_below: int = 400
    # vicrom.a running (an Ultimax image, its glyphs fetched in VIC cycles): the VIC knobs' windows, a
    # wrong cell a frame for every ns outside one, and when it started, for its frame counter at $0F00.
    vic_windows: dict = field(default_factory=lambda: {"v": (150, 290), "i": (300, 430)})
    # vicrom-high's sprites: outside this window of the CPU cycle's sample point their cells go wrong too, a
    # cell for every 5 ns, inside the box they cover; None: they go wrong with the screen matrix only.
    sprite_window: tuple | None = None
    ultimax_since: float | None = None
    vic_stops: float | None = None       # when vicrom's frame count stopped (until)
    vic_stops_counted: int = 0
    vicrom_high: bool = False           # vicrom-high: its screen and sprites read while Phi2 is high
    vicread: IdRead | None = field(default=None, repr=False)    # vicrom-cpu/-high: the CPU's ROMH reads
    game: bool = False                   # a game: an Ultimax picture with a cell that moves on its own
    lander: bool = False                 # the menu's Jupiter Lander: its blue instructions page, the ship in the middle
    lander_r_low: int = 70               # below this nS_RWnReady the game's own code draws the ship wrong
    viccol: VicCol | None = field(default=None, repr=False)    # viccol.a: frames and collisions
    idread: IdRead | None = field(default=None, repr=False)
    idread_show: bool = False            # idread built with SHOW: its counters in hex on the top row
    efbanks: EfBanks | None = field(default=None, repr=False)   # efbanks.a under MinimalBoot
    c128basic: C128Basic | None = field(default=None, repr=False)  # a C128 cart's 128 mode, up to GO64
    host_stream: object = field(default=None, repr=False)   # the host's side of the pipe now (a re-enumeration
                                                            # makes a new one)
    c64loop: C64Loop | None = field(default=None, repr=False)
    reghammer: RegHammer | None = field(default=None, repr=False)
    reustream: ReuStream | None = field(default=None, repr=False)
    reu_runs: list[bytes] = field(default_factory=list)  # each reustream run's parameters
    reu_interrupted: int = 0                             # commands that arrived during one
    reu_on_sd: bool = True               # firmware with TR+ REU Size, which can keep the REU on the card
    reu_size: str = "Auto (RAM)"         # that setting
    ui_page: bool = True                 # firmware whose User Interface settings have their own page, on +
    reu_image: str = "SD:/reu.reu"       # the REU image setting
    isr_since: float | None = None       # Dbg_SerIsrWait: when W1 started the timing
    menuread: MenuRead | None = field(default=None, repr=False)   # menuread.a in the menu's place
    special_io: str = "None"             # the Settings page's Special IO: what a launched PRG runs beside
    multi_io: FakeMultiIO | None = None  # a build with the Multi IO page: its set, in place of special_io
    kernal_file: str | None = None       # the Kernal Replace file the menu's K chose ("SD:/path")
    extension_host: str = "None installed."   # the Installed Extension page's host line (MakeExtHostStr)
    # Its /VMS package rows from row 12 (VMPackageList.h's layout), last launch included.
    extension_packages: tuple[str, ...] = FAKE_PACKAGES
    krloop: KrLoop | None = field(default=None, repr=False)
    krwrites: KrWrites | None = field(default=None, repr=False)
    krhold: KrHold | None = field(default=None, repr=False)
    # Kernal Replace's HIRAM sense: the knob each method times, and its window.
    sense_windows: dict = field(default_factory=lambda: {"k": (20, 60), "n": (150, 330)})
    # The manufacturing test's side: the program running and what breaks it (fake_programs.py), the
    # board's power, and the serve loop held while a program services nothing (the External Ports wait).
    faults: dict = field(default_factory=dict)
    program: object = field(default=None, repr=False)
    powered: bool = True
    buttons_pending: bool = False
    led_answers: list[str] | None = None  # what the operator types for each LED question still to come
    led_asked: bool = False               # a question is on screen, and its answer comes once the buffer is emptied
    key_on_screen_read: str = ""          # pressed on the C64 when a read of VIC_MEMPTR comes next
    unblocked: threading.Event = field(default_factory=threading.Event, repr=False)
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    end: PipeEnd | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        # A C64 at the TeensyROM menu: screen at $0400, lower/upper charset, VIC bank 0, no key waiting.
        self.memory[0xD018] = 0x17
        self.memory[0xDD00] = 0x97
        self.memory[0xFFFA:0x10000] = bytes.fromhex("43fee2fc48ff")    # the KERNAL's vectors
        self.cold_start()
        self.unblocked.set()
        self.menu = FakeMenu(self)       # draws the Teensy Mem root into screen RAM
        self.menu.draw_by_item = self.menu_draws_by_item

    def version_string(self) -> str:
        return parse_banner(self.banner).version or "TeensyROM"

    def serves(self, service: str) -> bool:
        """Whether a launched PRG runs beside ``service`` (a Multi IO row's
        name): the Special IO for it, or on a Multi IO build its set."""
        if self.multi_io is not None:
            return self.multi_io.serves(service)
        return self.special_io in SERVED_BY[service]

    def run(self, path: str) -> None:
        """What a launched program does to the screen: hello.a paints its text
        and starts its heartbeat; anything else leaves the screen as the menu
        left it. Either way the board is busy until a reset. The next
        faults["dead_launches"] launches never come up: nothing runs, as a
        C128 can hang its boot after one."""
        self.busy = True
        if self.faults.get("dead_launches"):
            self.faults["dead_launches"] -= 1
            return
        if path.rpartition("/")[2] == TR_BASIC_ITEM:
            self.deaf = True
            return
        program = PROGRAMS.get(path.rpartition("/")[2])
        if program is not None:
            self.program = program(self)
            self.program.start()
            return
        name = path.lower().rpartition("/")[2]
        if name.endswith(".trh"):
            self._install_host(path)
            return
        if name.endswith(".crt") and self.files.get(path, b"").startswith(C128_SIGNATURE):
            if self._c128_layout(path):
                self.c128basic = C128Basic(self)
            else:
                # The remote launch's direct start fails quietly; the menu's own try shows why and waits.
                self.busy = False
                self.menu.message = ["C128 crt", "C128 chip layout unsupported", "Press any key to return"]
                self.menu.render()
            return
        if name.endswith(".crt") and self._crt_name(path) == EF_NAME and self._top_bank(path) >= MINIMAL_BANK:
            # efbanks.a under MinimalBoot: its counts on the top row, and the swaps from SD on serial.
            self.image = "minimal"
            self.efbanks = EfBanks(time.monotonic())
            self.usb_restart()

            def swaps() -> None:
                time.sleep(0.6)          # after the restart's new stream is up
                while self.efbanks is not None:
                    self.say(EF_SWAP_LINES)
                    time.sleep(EF_SWAP_EVERY_S)
            threading.Thread(target=swaps, name="fake-ef-swaps", daemon=True).start()
            return
        if name.endswith(".crt") and self._top_bank(path) >= MINIMAL_BANK:
            # FileParsers.ino: an EasyFlash image with a chip this high goes to MinimalBoot, which
            # restarts the board's USB; MinimalBoot then refuses DMA, so idread shows its counters.
            self.image = "minimal"
            self.idread = IdRead(time.monotonic())
            self.idread_show = True
            self.usb_restart()
            return
        if name.endswith("idread.crt"):
            self.idread = IdRead(time.monotonic())
        if name.startswith("krread"):
            self.krloop = KrLoop(time.monotonic(), self.special_io == "Kernal Replace" and self.kernal_file is not None,
                                 first_miss=bool(self.faults.get("kr_first_read_miss")))
            self.memory[0xC104] = 0x5A
        if name.startswith(("krwrites", "krscroll")):
            self._krwrites(name, self.files.get(path, b""))
        if name.startswith("krhold"):
            prg = self.files.get(path, b"")
            self.memory[0x0801:0x0801 + len(prg) - 2] = prg[2:]
            self.memory[0xC104] = 0x5A
            self.memory[0xC110:0xC116] = bytes(6)
            self.krhold = KrHold(time.monotonic())
        self.lander = name == "jupiter lander"
        self.game = name.startswith("game") or self.lander
        self.viccol = None
        if self.lander:
            self.vicrom_high = False
            self.vicread = None
            page = bytearray(b" " * SCREEN_BYTES)
            for row in LANDER_SHIP_ROWS:
                page[row * 40 + LANDER_SHIP_COLUMNS.start:row * 40 + LANDER_SHIP_COLUMNS.stop] = bytes(
                    (row * 7 + c) & 0x3F | 0x40 for c in LANDER_SHIP_COLUMNS)
            self.memory[SCREEN_RAM_DEFAULT:SCREEN_RAM_DEFAULT + SCREEN_BYTES] = page
            self.memory[0xD018] = 0x1C
            self.ultimax_since = time.monotonic()
            self.vic_stops, self.vic_stops_counted = None, 0
        elif name.startswith("viccol"):
            # With HIGH its screen matrix and sprites are in ROMH too, read while Phi2 is high.
            self.vicrom_high, self.vicread = "high" in name, None
            self.viccol = VicCol(time.monotonic())
            if self.faults.get("viccol_launch_glitch_s") is not None:
                self.viccol.due.append(time.monotonic() + self.faults["viccol_launch_glitch_s"])
            self.ultimax_since = time.monotonic()
            self.vic_stops, self.vic_stops_counted = None, 0
        elif name.startswith(("vicrom", "game")):
            self.vicrom_high = "high" in path.lower()
            self.vicread = IdRead(time.monotonic()) if "-" in path.rsplit("/", 1)[-1] else None
            screen = bytes(i & 0xFF for i in range(SCREEN_BYTES))
            self.memory[SCREEN_RAM_DEFAULT:SCREEN_RAM_DEFAULT + SCREEN_BYTES] = screen
            self.memory[0xD018] = 0x1C
            self.memory[0x0F04] = 0x5A
            self.ultimax_since = time.monotonic()
            self.vic_stops, self.vic_stops_counted = None, 0
        self.refreshing = name == "refresh.prg"
        if self.refreshing:
            code = self.files.get(path, b"")[2:]
            self.memory[0x0801:0x0801 + len(code)] = code
        if "reuloop" in name or "cpuwatch" in name or "reureadback" in name or self.refreshing:
            self.c64loop = C64Loop(time.monotonic(), needs_reu="cpuwatch" not in name,
                                   collapse_ns=self.faults.get("reu_collapse_ns"),
                                   breaks_ns=self.faults.get("reu_breaks_ns"))
            self.memory[0xC104] = 0x5A
            self.memory[0xC105:0xC10E] = bytes(8) + bytes([0 if self.serves("REU") else 255])
            self.c64loop_ff00 = "ff00" in name
            self.loop_waits = "reuloop" in name or self.refreshing
        if name.startswith("regread"):
            self.reghammer = RegHammer(time.monotonic(), self.serves("REU"),
                                       late_share=self.faults.get("reg_late_share", 0.9))
            self.memory[0xC104] = 0x5A
            self.memory[0xC148:0xC148 + len(REG_WRITTEN)] = REG_WRITTEN
        if name.startswith("reustream"):
            self.reustream = ReuStream(self)
        if name.startswith("swiftread"):
            self.reghammer = RegHammer(time.monotonic(), self.serves("SwiftLink"), SWIFT_WRITTEN, path="swift")
            self.memory[0xC104] = 0x5A
            self.memory[0xC148:0xC148 + len(SWIFT_WRITTEN)] = SWIFT_WRITTEN
        if name == "fkeyvec.prg":
            self._fkeyvec()
            return
        if path.lower().endswith("hello.prg"):
            self.memory[SCREEN_RAM_DEFAULT:SCREEN_RAM_DEFAULT + SCREEN_BYTES] = b"\x20" * SCREEN_BYTES
            self.memory[0xD018] = 0x17
            text = codes_for_text("treadmill hello")
            at = SCREEN_RAM_DEFAULT + 12 * 40 + 12
            self.memory[at:at + len(text)] = text
            self.heartbeat = True

    debug_defines: set = field(default_factory=set)   # the Dbg_* defines this build carries
    snoop_ring: list = field(default_factory=list)     # DbgSnoopTap: the entries the next take sends
    snoop_pages: bytes = b""                           # DbgSnoopTap: the last armed page flags
    letters: list[str] = field(default_factory=list) # every letter command received
    # DbgDoubleSample: the value under which each knob's first read counts as early, and the last 'tq'
    dbl_edges: dict = field(default_factory=lambda: {"r": 105, "p": 125, "v": 195})
    # R/W low this long after Phi2 falls corrupts the page the VIC refreshes (refresh.a's count), the band
    # measured on the C64 #14 in NTSC. ``rw_delay`` False: firmware without nS_DMARWDelay, whose R/W goes
    # low at nS_DMASetup.
    refresh_band: tuple = (400, 425)
    rw_delay: bool = True
    rw_late: int = 230                # refresh.a: nS_DMARWDelay past this and the DMA's own writes do not land
    refreshing: bool = False          # the REU client running is refresh.a
    loop_waits: bool = False          # it waits between rounds when told to: refresh.a and reuclient.a
    set_while_running: int = 0        # knobs set one at a time while its transfers ran
    ff00_edge: int = 0                # nS_DMAAssert under this spoils the $FF00 write that starts a transfer
    c64loop_ff00: bool = False        # the REU client running is the one built with FF00
    dbl_since: float = field(default_factory=time.monotonic)
    knobs: dict = field(default_factory=lambda: dict(KNOB_DEFAULTS))

    # -- the manufacturing test's programs and hands --------------------------

    def _served_kernal(self) -> bytes:
        """The KERNAL a launched PRG sees: the Kernal Replace file, when Special
        IO is Kernal Replace and the file is an 8 KB image on the card, else the
        machine's own."""
        if self.special_io == "Kernal Replace" and self.kernal_file:
            image = self.files.get(re.sub("/+", "/", self.kernal_file.removeprefix("SD:")))
            if image is not None and len(image) == 0x2000:
                return image
        return STOCK_KERNAL

    def _fkeyvec(self) -> None:
        """The loader's F-key vector for the served KERNAL, then fkeyvec.a's
        two rows: the vector, and the bytes the loader looked at."""
        kernal = self._served_kernal()
        for at, mark, vector in FKEY_MARKS:
            if kernal[at] == mark:
                self.memory[0xB0:0xB2] = vector.to_bytes(2, "little")
        vector = int.from_bytes(self.memory[0xB0:0xB2], "little")
        self.memory[SCREEN_RAM_DEFAULT:SCREEN_RAM_DEFAULT + SCREEN_BYTES] = b"\x20" * SCREEN_BYTES
        self.memory[0xD018] = 0x17
        for row, text in ((12, f"treadmill fkey vector {vector:04x}"),
                          (13, f"kernal f7f5 {kernal[F7F5]:02x} fa00 {kernal[FA00]:02x}")):
            at = SCREEN_RAM_DEFAULT + row * SCREEN_COLUMNS + 8
            codes = codes_for_text(text)
            self.memory[at:at + len(codes)] = codes
        self.heartbeat = True

    def _krwrites(self, name: str, prg: bytes) -> None:
        """krwrites0 to 2.prg, by the home its loop runs in, or krscroll.prg.
        faults["kr_lost_writes"]: what the host's DMA costs a program whose
        reads Kernal Replace takes."""
        self.memory[0x0801:0x0801 + len(prg) - 2] = prg[2:]
        scroll = name.startswith("krscroll")
        losing = bool(self.faults.get("kr_lost_writes")) and self.special_io == "Kernal Replace"
        if scroll:
            self.memory[SCREEN_RAM_DEFAULT:SCREEN_RAM_DEFAULT + SCREEN_BYTES] = bytes(range(SCREEN_COLUMNS)) * 25
        else:
            at = 2 + 0x0813 - 0x0801
            loop, home = prg[at + 1:at + 1 + prg[at]], name[len("krwrites")]
            if home == "0" and loop not in self._served_kernal():
                self.memory[0xC104] = 0xEE
                return
            losing = losing and home != "2"
        self.memory[0xC104] = 0x5A
        self.krwrites = KrWrites(time.monotonic(), losing, scroll)

    def say(self, text: str) -> None:
        """Unprompted serial text, from any thread."""
        if self.end is not None:
            self.end.write(text.encode("latin-1"))

    def show(self, rows: list[str], reverse: set[int] = frozenset(), charset: str = CHARSET_LOWER_UPPER) -> None:
        """A program's screen: these rows, the rest blank, in ``charset``."""
        self.memory[0xD018] = 0x17 if charset == CHARSET_LOWER_UPPER else 0x15
        codes = bytearray()
        for r in range(SCREEN_ROWS):
            row = codes_for_text((rows[r] if r < len(rows) else "").ljust(SCREEN_COLUMNS)[:SCREEN_COLUMNS], charset)
            codes += bytes(c | REVERSE_VIDEO for c in row) if r in reverse else row
        self.memory[SCREEN_RAM_DEFAULT:SCREEN_RAM_DEFAULT + SCREEN_BYTES] = codes

    def hot_key(self, number: int) -> None:
        """The menu's 1-5: launch the path the settings hold for it."""
        path = self.faults.get(f"hot_key_{number}", HOT_KEYS.get(number))
        if path is None:
            return
        folder, _, name = path.rpartition("/")
        kb = self.faults.get("reu_kb", 512)
        handler = f"Loading IO handler: {kb}KB REU\nREU Size: {kb}K bytes\n" if name in PROGRAMS and \
            PROGRAMS[name] is ReuChecker else "Loading IO handler: TeensyROM\n"
        self.say(f"Remote Launch:\nP: {folder or '/'}\nF: {name}\n{handler}")
        self.run(path)

    def cold_start(self) -> None:
        """What the menu cartridge's cold start leaves that a test can see: no
        key waiting, GETIN through the KERNAL (it clears $0002-$03FF and runs
        RESTOR)."""
        self.memory[KEYCOUNT] = 0
        self.memory[IGETIN:IGETIN + 2] = KERNAL_GETIN

    def getin_live(self) -> bool:
        """A program's GETIN takes keys from the buffer: IGETIN is the KERNAL's."""
        return bytes(self.memory[IGETIN:IGETIN + 2]) == KERNAL_GETIN

    def type_keys(self, text: str) -> None:
        """Keys the operator presses, as the letters on them."""
        self.press_keys(text.upper().encode("latin-1"))

    def press_keys(self, codes: bytes) -> None:
        """Keys pressed on the C64's keyboard, as the GETIN codes they give:
        the IRQ's scan queues each one (ten at most), and a GETIN loop takes
        it at once."""
        with self.lock:
            for code in codes:
                if self.getin_live() and (self.program is not None or not self.busy):
                    (self.program or self.menu).key(code)
                elif self.memory[KEYCOUNT] < KEYBUF_SIZE:
                    self.memory[KEYBUF + self.memory[KEYCOUNT]] = code
                    self.memory[KEYCOUNT] += 1

    def watch_led_questions(self) -> None:
        """The operator reads the LED questions from now on, answering each as
        ``faults["leds"]`` says (Y to both by default); past its end, nothing."""
        self.led_answers = list(self.faults.get("leds", ["y", "y"]))

    def return_to_menu(self, sensed: bool = True) -> None:
        """What BtnPressed does in loop(): the menu's handler back, the C64
        reset. Not ``sensed``: the C64 reset by its own button with the TR+
        none the wiser, so nothing on serial."""
        if sensed:
            self.say("Button detected\nLoading IO handler: TeensyROM\nResetting C64\n")
        self.flooding = False
        with self.lock:                  # a program drawing from its own thread stops before the menu shows
            self.program = None
            self.busy = False
            self.deaf = False
            self.heartbeat = False
            self.idread = None
            self.efbanks = None
            self._leave_c128()
            self.c64loop = None
            self.reghammer = None
            self.reustream = None
            self.menuread = None
            self.krloop = None
            self.krwrites = None
            self.krhold = None
            self.ultimax_since = None
            self.booting_for = self.boot_polls
            self.cold_start()
            self.menu.reset()

    def press_buttons(self) -> None:
        """The operator's MENU then ALT, for the External Ports test; pressed
        before the test is up, they count once it is. They take
        ``faults["buttons_after_s"]`` to get to them."""
        delay = self.faults.get("buttons_after_s")
        if delay:
            timer = threading.Timer(delay, self._press_buttons)
            timer.daemon = True
            timer.start()
        else:
            self._press_buttons()

    def _press_buttons(self) -> None:
        with self.lock:
            if isinstance(self.program, ExtPorts) and self.program.waiting:
                self.program.buttons()
            else:
                self.buttons_pending = True

    def set_video(self, standard: str) -> None:
        """The C64 now runs ``standard`` (a Kawari reloaded): the banner's
        video line says so from the next version reply on."""
        line = {"PAL": "PAL Vid  50 Hz", "NTSC": "NTSC Vid  60 Hz"}[standard]
        self.banner = re.sub(r"(PAL|NTSC) Vid  \d\d Hz", line, self.banner)

    def external_reset(self) -> None:
        """A reset the board did not make: sensed unless the fault says not.
        The C64 resets either way, so its screen goes."""
        self.return_to_menu(sensed=self.faults.get("reset_sense", True))

    def flood(self, line: str) -> None:
        """The firmware printing ``line`` in a loop, as PollingHndlr does for a
        status the C64 keeps writing, until the C64 is reset or powered off."""
        self.flooding = True

        def run():
            while self.flooding and self.powered:
                self.say(line)
                time.sleep(0.003)
        threading.Thread(target=run, name="fake-board-flood", daemon=True).start()

    def power_off(self) -> None:
        self.powered = False
        self.starved = False
        self.silent = False                         # the Teensy starts again in its own firmware: no extension image
        self.knobs = dict(KNOB_DEFAULTS)            # the Teensy starts again at its compiled values
        self.unblocked.set()
        if self.end is not None:
            self.end.close()

    def outside(self, path: str) -> int:
        """How far, in ns, the sample point lies outside ``path``'s clean window; 0 inside it."""
        low, high = self.windows[path]
        point = max(self.knobs["p"], self.knobs["r"])
        worst = max(low - point, point - high, 0)
        for letter, (lo, hi) in self.knob_windows.items():
            if letter != "s" or path == "io":
                worst = max(worst, lo - self.knobs[letter], self.knobs[letter] - hi)
        return worst

    def sense_outside(self) -> int:
        """How far the knob of the HIRAM sense in effect lies outside its
        window: nS_KSenseSample for the DMA method (KSenseMode 2, or 9 on a
        C128), Cyc_KernProp for Skoe."""
        mode = self.knobs["x"]
        dma = mode == 2 or (mode == 9 and parse_banner(self.banner).machine == "C128")
        letter = "n" if dma else "k"
        lo, hi = self.sense_windows[letter]
        return max(0, lo - self.knobs[letter], self.knobs[letter] - hi)

    def _top_bank(self, path: str) -> int:
        """The highest bank among a CRT's CHIP packets on the card."""
        data, at, top = self.files.get(path, b""), 0x40, -1
        while data[at:at + 4] == b"CHIP":
            top = max(top, int.from_bytes(data[at + 10:at + 12], "big"))
            at += int.from_bytes(data[at + 4:at + 8], "big")
        return top

    def _leave_c128(self) -> None:
        """A reset: the TR's menu cart asserts EXROM and GAME, so the C128 comes up in 64 mode."""
        self.c128basic = None
        if self.memory[RESET_VECTOR:RESET_VECTOR + 2] == C128_RESET.to_bytes(2, "little"):
            self.memory[RESET_VECTOR:RESET_VECTOR + 2] = C64_RESET

    def _c128_layout(self, path: str) -> bool:
        """MapC128Cart's test: bank 0 chips of 8 or 16 KB, one at $8000 and
        one at $C000 at most."""
        data, at, loads = self.files.get(path, b""), 0x40, []
        while data[at:at + 4] == b"CHIP":
            bank, load, size = (int.from_bytes(data[at + o:at + o + 2], "big") for o in (10, 12, 14))
            if bank != 0 or size not in (0x2000, 0x4000) or load not in (0x8000, 0xC000) or load in loads:
                return False
            loads.append(load)
            at += int.from_bytes(data[at + 4:at + 8], "big")
        return bool(loads)

    def _crt_name(self, path: str) -> str:
        """The name field of a CRT's header on the card."""
        return self.files.get(path, b"")[0x20:0x40].rstrip(b"\x00").decode("latin-1")

    def usb_restart(self, delay: float = 0.3, hello: str = "") -> None:
        """The board re-enumerating, as a hand-off between images does: the
        host's stream ends and a new one comes up for the reconnect, with
        ``hello`` on it ahead of any answer, as an image's setup() prints."""
        def restart() -> None:
            time.sleep(delay)
            stream, far = open_pipe("fake-board")
            if hello:
                far.write(hello.encode("latin-1"))
            old, self.host_stream = self.end, stream
            if old is not None:
                old.close()
            threading.Thread(target=self.serve, args=(far,), name="fake-board", daemon=True).start()
        threading.Thread(target=restart, name="fake-board-usb", daemon=True).start()

    def _install_host(self, path: str) -> None:
        """DoHostInstall: a TRH1 package's payload written to the slot, and the
        board rebooted with the record saying so. A package it refuses writes
        nothing, and the menu says why."""
        data = self.files.get(path, b"")
        if not data.startswith(b"TRH1") or len(data) < 64 + 0x2000:
            self.busy = False
            self.menu.message = ["Not a valid host package", "Press any key to return"]
            self.menu.render()
            return
        payload = data[64:]
        self.extension_host = host_line(payload)
        self._reboot("extension host installed", 0x30, len(payload))

    def uninstall_host(self) -> None:
        """DoHostUninstall from the Installed Extension page: an empty slot
        writes nothing and the C64 says so; anything else is erased, and the
        board reboots with the record saying so."""
        if self.extension_host == HOST_NONE:
            self.menu.message = ["No extension host is installed.", "", "Press any key to continue"]
            return
        self.extension_host = HOST_NONE
        self._reboot("extension host removed", 0x40, 0)

    def _reboot(self, phrase: str, code: int, detail: int) -> None:
        """RebootTR after a write to the slot: the C64 reset to the menu, the
        USB re-enumerating, and the record printed as the main image starts
        (VmFail::printBoot) and shown on the C64 (VmFail::report). With the
        ``host_record_c64_only`` fault the serial copy is lost, as it is to a
        host that opens the port after the board printed it."""
        shown = f"Extension: {phrase} (${code:02x}" + (f"/${detail:x})" if detail else ")")
        with self.lock:
            self.image = "main"
            self.busy = False
            self.program = None
            self.cold_start()
            self.menu.reset()
            codes = codes_for_text(shown)
            at = SCREEN_RAM_DEFAULT + 20 * SCREEN_COLUMNS          # longer than a row: it wraps onto the next
            self.memory[at:at + len(codes)] = codes
        hello = f"\r\n{self.version_string()} is on-line\r\n"
        if not self.faults.get("host_record_c64_only"):
            hello += f"Extension boot: {phrase} (code ${code:02x}, detail ${detail:x})\r\n"
        self.usb_restart(0.0, hello=hello)

    def leave_minimal(self, after: float = 0.2) -> None:
        """MinimalBoot starting the main image on its own, after it has
        answered, as it does below nS_MaxAdj's lower edge (isrButton ->
        runMainTRApp_FromMin, the 250425 C64 in PAL on 2026-11-25): the main image boots
        at its defaults, the C64 resets to the menu, the USB re-enumerates."""
        def leave() -> None:
            time.sleep(after)
            with self.lock:
                self.image = "main"
                self.idread_show = False
                self.idread = None
                self.busy = False
                self.program = None
                self.restore_knobs()
                self.memory[0xD018] = 0x17
                self.cold_start()
                self.menu.reset()
            self.usb_restart(0.0)
        threading.Thread(target=leave, name="fake-minimal-leave", daemon=True).start()

    def show_counters(self) -> None:
        """idread.a with SHOW: passes, wrong ROM and wrong IO2 reads in hex on
        the top row (cells 0-3, 5-10 and 12-17); krread.a: passes and its four
        miss counts (cells 0, 5, 10, 15 and 20, four digits each). Digits as
        screen codes."""
        if self.krloop is not None:
            self.accrue()
            b = self.krloop.bytes()
            values = tuple((b[i] | b[i + 1] << 8, 4, 5 * (i // 2)) for i in range(0, 10, 2))
        elif self.idread is not None and self.idread_show:
            self.accrue()
            b = self.idread.bytes()
            values = ((b[0] | b[1] << 8, 4, 0), (b[2] | b[3] << 8 | b[4] << 16, 6, 5),
                      (b[5] | b[6] << 8 | b[7] << 16, 6, 12))
        elif self.efbanks is not None:
            passes, wrong, last, changed = self.efbanks.counts(time.monotonic())
            values = ((passes, 4, 0), (wrong, 6, 5), (last, 4, 12), (changed, 4, 17))
        else:
            return
        for value, width, cell in values:
            for i, ch in enumerate(f"{value:0{width}x}"):
                code = 0x30 + int(ch) if ch.isdigit() else 0x01 + ord(ch) - ord("a")
                self.memory[SCREEN_RAM_DEFAULT + cell + i] = code

    def vic_outside(self) -> int:
        """How far, in ns, the VIC knobs lie outside their windows while vicrom
        runs; with vicrom-high, the CPU cycle's knobs on the ROM path too."""
        if self.ultimax_since is None:
            return 0
        vic = max(0, *(max(lo - self.knobs[k], self.knobs[k] - hi) for k, (lo, hi) in self.vic_windows.items()))
        return max(vic, self.outside("rom")) if self.vicrom_high else vic

    def game_wrong(self) -> int:
        """A game running past an edge, in ns: its own code then draws cells of its picture wrong, the
        same cells in every frame while the knobs stay put. The VIC knobs count as for vicrom; the menu's
        Jupiter Lander also goes wrong below ``lander_r_low`` nS_RWnReady."""
        if not self.game or self.ultimax_since is None:
            return 0
        return max(self.vic_outside(), self.lander_r_low - self.knobs["r"] if self.lander else 0, 0)

    def game_cells(self) -> list[int]:
        """The cells a game past its edge can draw wrong: the ship's, for Jupiter Lander."""
        if self.lander:
            return [r * 40 + c for r in LANDER_SHIP_ROWS for c in LANDER_SHIP_COLUMNS]
        return list(range(SCREEN_BYTES))

    def vic_glitches(self) -> int:
        """How many screen cells the capture shows wrong in a frame."""
        return max(0, self.vic_noise_below - self.knobs["e"]) + self.vic_outside()

    def sprite_glitches(self) -> int:
        """vicrom-high: how many cells of the sprites' box show wrong in a frame."""
        if self.sprite_window is None or not self.vicrom_high or self.ultimax_since is None:
            return 0
        low, high = self.sprite_window
        point = max(self.knobs["p"], self.knobs["r"])
        outside = max(low - point, point - high, 0)
        return min(len(SPRITE_CELLS), (outside + 4) // 5)

    def dma_outside(self) -> int:
        """How far, in ns, the DMA knobs lie outside their windows; 0 inside all."""
        return max(0, *(max(lo - self.knobs[k], self.knobs[k] - hi) for k, (lo, hi) in self.dma_windows.items()))

    def loop_now(self) -> float:
        """The time refresh.a or reuclient.a has counted to: now, or, while it
        waits between rounds, when it stopped. The host writes its wait at
        $C106 and the rounds to run after it at $C107; past those the
        program writes $FF at $C106 itself, and what its cycle count had left
        at $C109. Past faults["reu_races_above"], {letter: value}, the loop
        runs at twice its rate until it is launched again."""
        loop, asked, now = self.c64loop, self.memory[0xC106], time.monotonic()
        if asked != loop.told:
            if asked == 255:
                self._timed(loop, now)
            loop.told, loop.ends = asked, None
            loop.resumes = None if not asked else now + (asked / 60 if asked < 255 else 1e9)
        until = now
        if loop.resumes is not None and now >= loop.resumes:
            quota = self.memory[0xC107] | self.memory[0xC108] << 8
            if any(self.knobs[k] > v for k, v in (self.faults.get("reu_races_above") or {}).items()):
                loop.pace = 2.0
            loop.ends = loop.resumes + quota / (REU_ROUNDS_PER_S * loop.pace) if quota else None
            loop.began = loop.resumes
            loop.last, loop.resumes, loop.told = loop.resumes, None, 0
            self.memory[0xC106] = 0
        if loop.ends is not None and now >= loop.ends:
            self._timed(loop, loop.ends)
            until, loop.ends, loop.told, loop.resumes = loop.ends, None, 255, now + 1e9
            self.memory[0xC106] = 255
            self.memory[0xC107:0xC109] = bytes(2)
        elif loop.resumes is not None:
            until = loop.last
        self.memory[0xC105] = loop.resumes is not None
        return until

    def _timed(self, loop: C64Loop, at: float) -> None:
        self.memory[0xC109:0xC10D] = (0xFFFFFFFF - int(1e6 * (at - loop.began)) & 0xFFFFFFFF).to_bytes(4, "little")

    def advance_refresh(self, now: float) -> bool:
        """refresh.a's counts up to now: ten wrong bytes a second while R/W
        goes low inside ``refresh_band``, and ten while a write's R/W or its
        address comes too late to land; whether there were any, since every
        round then has some and is bad. With faults["refresh_corrupts"] the
        first such write hits the program too. A loop that races runs no
        transfer: its 32 compares a round are never reported equal, and
        nothing else shows it."""
        dt = max(0.0, now - self.c64loop.last)
        low = self.knobs["e"] + (self.knobs["j"] if self.rw_delay else 0)
        lo, hi = self.refresh_band
        hit = lo <= low <= hi
        self.c64loop.refreshed += 10 * dt if hit else 0
        if self.dma_outside() or self.rw_delay and self.knobs["j"] > self.rw_late:
            self.c64loop.landed += 10 * dt
            hit = True
        if hit and self.faults.get("refresh_corrupts"):
            self.memory[0x0900] ^= 0xFF
            self.faults["refresh_corrupts"] = False
        if self.c64loop.pace > 1 or not self.serves("REU"):
            self.c64loop.unequal += 32 * dt * REU_ROUNDS_PER_S * self.c64loop.pace
            hit = True
        return hit

    def _z_report(self, pages: int) -> str:
        """z###'s serial report (StatusFunctions.c TestDMAPattern): the
        control pattern stays clean, the other four go wrong outside the
        DMA windows."""
        k = self.knobs
        total = pages * 256
        bad = int(total * min(1.0, self.dma_outside() * IDREAD_WRONG_PER_NS))
        lines = [f"\nDMA pattern test: DMADataHold={k['w']} DMADataSetup={k['y']} DMASetup={k['e']} "
                 f"Passes={pages}\n  (overwrites C64 $c000-$c0ff)\n"]
        for i, (head, prior) in enumerate((("$ff", "ff"), ("$ff", "00"), ("$00", "ff"), ("$00/$ff alt", "00"),
                                           ("$55/$aa alt", "ff"))):
            n = 0 if i == 0 else bad
            lines.append(f"{head} over ${prior} @ $c000: {n} bad of {total} bytes" + ("  CLEAN\n" if n == 0 else "\n"))
        return "".join(lines)

    def until(self, loop, attr: str = "stops") -> float:
        """Now, or when ``loop`` hung: past a value of faults["hangs_partway_above"]
        ({letter: value}) a program hangs faults["hang_after_s"] (HANG_AFTER_S)
        after the faults["hang_from_count"]th time (1) it is counted there,
        and stays hung until it is launched again, as a C64 that hangs partway
        through a sample does. A count is a call here: for regread and
        menuread a memory read or a ``t`` command, for krread those and each
        frame of its counters, for vicrom a memory read only. The ``t`` that
        moves the knob past the value is not one: it counts before the move."""
        now = time.monotonic()
        past = self.faults.get("hangs_partway_above") or {}
        if getattr(loop, attr) is None and any(self.knobs[k] > v for k, v in past.items()):
            counted = getattr(loop, attr + "_counted", 0) + 1
            setattr(loop, attr + "_counted", counted)
            if counted >= self.faults.get("hang_from_count", 1):
                setattr(loop, attr, now + self.faults.get("hang_after_s", HANG_AFTER_S))
        stops = getattr(loop, attr)
        return now if stops is None else min(now, stops)

    def accrue(self) -> None:
        """idread's and the REU client's counters up to now, at the knobs as
        they have been since the last read or change."""
        if self.idread is not None:
            # faults["idread_slow_above"]: {letter: value}, past which the loop makes a third of its passes, as
            # a C64 that hangs partway through a sample does on average.
            slow = any(self.knobs[k] > v for k, v in (self.faults.get("idread_slow_above") or {}).items())
            self.idread.advance(time.monotonic(), self.outside("rom"), self.outside("io"), 0.3 if slow else 1.0)
        if self.c64loop is not None:
            early = self.c64loop_ff00 and self.knobs["a"] < self.ff00_edge
            now = self.loop_now() if self.loop_waits else time.monotonic()
            spoiled = self.refreshing and self.advance_refresh(now)
            self.c64loop.advance(now, self.serves("REU"), self.dma_outside(), DBL_SHARE if early else 0.0, spoiled)
            if self.loop_waits and self.c64loop.resumes is not None:
                self.c64loop.last = time.monotonic()
        if self.reghammer is not None:
            self.reghammer.advance(self.until(self.reghammer), self.outside(self.reghammer.path))
        if self.menuread is not None:
            self.menuread.advance(self.until(self.menuread), self.outside("io1"))
        if self.krloop is not None:
            self.krloop.advance(self.until(self.krloop), self.sense_outside())
        if self.vicread is not None and self.ultimax_since is not None:
            # The CPU's reads of ROMH go wrong on its own path, or with a VIC-cycle drive held into its half.
            held = max(0, self.knobs["i"] - self.vic_windows["i"][1])
            self.vicread.advance(time.monotonic(), max(held, self.outside("rom")), 0)

    def serve(self, end: PipeEnd) -> None:
        self.end = end
        while True:
            self.unblocked.wait()
            if not self.powered:
                break
            first = end.read(1, 60.0)
            if len(first) < 1:
                if end.closed or end is not self.end:
                    break
                continue                            # a host reading only the screen for a minute is still there
            starve = self.faults.get("vicrom_high_silent_above")
            if starve is not None and self.vicrom_high and self.ultimax_since is not None and self.knobs["i"] > starve:
                self.silent = True                  # a TR+ under vicrom-high past its nS_VICDHold threshold (BACKLOG 59)
            quiet = self.faults.get("game_silent_above")
            if quiet is not None and self.game and self.ultimax_since is not None and self.knobs["i"] > quiet:
                self.starved = True                 # a VIC-cycle hold past this silences the TR+ (BACKLOG 39, 59)
            if self.silent or self.deaf or self.starved:
                continue
            left = self.stall_until - time.monotonic()
            if left > 0:
                time.sleep(left)
            if first != b"d":                       # 0x64: a token follows; anything else is a letter
                self._letter(end, first.decode("latin-1"))
                continue
            second = end.read(1, WAIT_S)
            if len(second) < 1:
                break
            value = int.from_bytes(first + second, "big")
            self.received.append(value)
            if self.image == "minimal" and value not in {FW_CHECK, VERSION_INFO, RESET_C64, LAUNCH_FILE}:
                self._refuse(end, "Busy!")
                continue
            if self.busy and value not in ALWAYS:
                self._refuse(end, "Busy!")
                continue
            handler = self._handlers().get(value)
            if self.startup_sid:
                # GoodSIDToken goes out on its own when the menu loads its startup SID, so the first
                # command after a reset can find it in front of its reply (seen on the bench).
                self.startup_sid = False
                end.write(board_reply(GOOD_SID))
            if self.text_before_reply:
                text, self.text_before_reply = self.text_before_reply, ""
                end.write(text.encode("latin-1"))
            if handler is None:
                end.write(f"Unk cmd: 0x{value:04x}\n".encode("latin-1"))
                continue
            handler(end)
            if not self.busy and value in MENU_ONLY:
                end.write(STATS_TRAILER)

    # -- letter commands (SerUSBIO.ino's single-letter debug set) -------------

    def _letter(self, end: PipeEnd, letter: str) -> None:
        """A letter is read only when its define is compiled in; otherwise the
        firmware drops it and reads what follows as new commands. 'e' and 'b'
        are always compiled in."""
        from treadmill.link.dbgcmds import LETTERS, TIMING_KNOBS
        need = LETTERS.get(letter)
        if letter == "e":
            self.letters.append("e")
            if self.faults.get("no_reset_reply"):    # the letter is taken and nothing comes back
                return
            for key in [k for k in self.faults if k.startswith("hot_key_")]:
                del self.faults[key]                 # a hot key's path is read from the EEPROM at each press
            end.write(b"--> Setting EEPROM to defaults\n")
            time.sleep(self.faults.get("reset_reply_gap_s", 0))   # the writes, on a board with much to change
            end.write(b"Applied upon reboot\n")
            return
        if letter == "b":
            self.letters.append("b")
            end.write(b"Bus analysis: A0-15 D0-7 R/W counts\n")
            return
        if need is None or need not in self.debug_defines:
            return                                   # dropped, like the firmware's switch
        if letter == "t":
            sub = end.read(1, LETTER_ARG_S).decode("latin-1")
            self.accrue()
            if sub in self._knob_letters():
                digits = end.read(TIMING_KNOBS[sub], WAIT_S).decode("latin-1")
                self.knobs[sub] = int(digits)
                self.letters.append(f"t{sub}{digits}")
                if self.loop_waits and self.c64loop is not None and self.c64loop.resumes is None:
                    self.set_while_running += 1
                below = (self.faults.get("minimal_leaves_below") or {}).get(sub)
                if self.image == "minimal" and below is not None and self.knobs[sub] < below:
                    self.leave_minimal()
                head = f"\nVal Set to: {int(digits)}\n\n"          # GetDigits()
                if sub == "x":
                    head += "Kernal HIRAM sense mode set: takes effect at the next Kernal Replace launch\n"
                if not self.busy:                                  # a running program's screen is its own
                    self.menu.render()                             # the marks follow the margin at once
            elif sub == "d":
                self.restore_knobs()
                self.letters.append("td")
                banner = parse_banner(self.banner)
                head = ("Defaults set\n" if self.image == "minimal"
                        else f"Defaults set ({banner.video or 'PAL'} {banner.machine or 'C64'})\n")
                if not self.busy:
                    self.menu.render()
            elif sub == "q" and "DbgDoubleSample" in self.debug_defines and self.image != "minimal":
                self.letters.append("tq")
                head = self._dbl_counts()
            else:
                self.letters.append(f"t{sub}")
                head = "No changes\n"
            listing = self._minimal_knob_listing() if self.image == "minimal" else self._knob_listing()
            end.write(("-----\n" + head + listing).encode("latin-1"))
            return
        if letter == "W":
            digit = end.read(1, LETTER_ARG_S).decode("latin-1")
            self.letters.append(f"W{digit}")
            if self.reustream is not None:
                self.reustream.command()
            end.write(self._isr_waits(digit).encode("latin-1"))
            return
        if letter == "z":
            digits = end.read(3, WAIT_S).decode("latin-1")
            self.letters.append(f"z{digits}")
            if self.faults.get("z_stall"):
                end.write(b"\nDMA pattern test: ...\n\n"
                          b"  no pattern write on pass 3: C64 bus not clocking, or DMA timed out\n")
            elif self.dma:
                pages = int(digits or 0) or 64
                if self.c64loop is not None and not self.loop_waits:
                    self.accrue()
                    self.c64loop.last -= pages * Z_PAGE_S     # the report comes at once, but the C64 counted all through it
                end.write(self._z_report(pages).encode("latin-1"))
            return
        self.letters.append(letter)
        end.write(f"ok {letter}\n".encode("latin-1"))

    def _isr_waits(self, digit: str) -> str:
        """'W1' and 'W0' as IsrWait.h prints them. faults["isr_waits"] are the
        long waits of the next timings, a list of (nS, pc) each."""
        if digit == "1":
            self.isr_since = time.monotonic()
            return "PHI2 interrupt exits: timing\n"
        if self.isr_since is None:
            return "PHI2 interrupt exits: not timing\n"
        timed, self.isr_since = int((time.monotonic() - self.isr_since) * 1e6), None
        runs = self.faults.get("isr_waits") or []
        waits = runs.pop(0) if runs else []
        worst = max(waits) if waits else (11, 0xC7E8)
        text = f"PHI2 interrupt exits, {timed} timed, {len(waits)} waited more than 78 nS:\n      4 nS up: {timed}\n"
        text += "".join(f"{kind} wait {ns} nS, interrupted pc=0x{pc:08x}\n"
                        for kind, (ns, pc) in [("worst", worst), *(("long", w) for w in waits)])
        return text + "PHI2 interrupt exits: end\n"

    def _dbl_counts(self) -> str:
        """'tq': the double-sample counts since the last one, as SerUSBIO.ino prints
        them, then cleared. The VIC half is compared only while an Ultimax
        cartridge runs; with vicrom-high it is the VIC's fetches (BA low) whose
        address reads early. The selects are read at nS_PLAprop, or
        ``DBL_READ_GAP`` after the address read when that is later."""
        now = time.monotonic()
        cycles = int((now - self.dbl_since) * DBL_CYCLES_PER_S)
        self.dbl_since = now
        ultimax = self.ultimax_since is not None
        vic_cycles = cycles if ultimax else 0
        read_at = {"r": self.knobs["r"], "p": max(self.knobs["p"], self.knobs["r"] + DBL_READ_GAP),
                   "v": self.knobs["v"]}
        addr, sel, vic = (int(n * DBL_SHARE) if read_at[letter] < self.dbl_edges[letter] else 0
                          for letter, n in (("r", cycles), ("p", cycles), ("v", vic_cycles)))
        low, high = (addr, 0) if ultimax and self.vicrom_high else (0, addr)
        return (f"DblSample addr: changed {low} (BA low) {high} (BA high), "
                f"lines {DBL_ADDR_LINES if addr else 0:08x}\n"
                f"DblSample sel:  changed {sel} of {cycles} cycles, lines {DBL_SEL_LINES if sel else 0:08x}\n"
                f"DblSample VIC:  changed {vic} of {vic_cycles} cycles, "
                f"addr lines {DBL_VIC_LINES if vic else 0:08x}, sel lines {0:08x}\n")

    def _knob_letters(self) -> set[str]:
        """The letters this build's 't' takes: MinimalBoot's six, or main's
        thirteen and, on a TR+ build, the Kernal Replace two."""
        if self.image == "minimal":
            return {k.letter for k in KNOBS.values() if "minimal" in k.images}
        return {k.letter for k in KNOBS.values()
                if (self.dma or not k.tr_plus_only) and (self.rw_delay or k.letter != "j")}

    def restore_knobs(self) -> None:
        """'td': the knobs to the defaults for the standard the banner shows.
        Main's leaves KSenseMode alone; MinimalBoot's restores its five
        rise/fall knobs, and nS_MaxAdj and the DMA set through
        SetVideoStdDMATiming, as Min_SerUSBIO.ino does."""
        banner = parse_banner(self.banner)
        standard = standard_of(banner.machine, banner.video)
        restored = {k.letter for k in KNOBS.values() if k.restored_by_td}
        if self.image == "minimal":
            restored = self._knob_letters() | {"a", "b", "e", "w", "y"}
        for letter in restored:
            self.knobs[letter] = KNOBS[letter].default(standard)

    def _knob_listing(self) -> str:
        """The block the firmware prints after every 't' command, as
        SerUSBIO.ino formats it; the Kernal Replace lines on a TR+ build only."""
        k = self.knobs
        return ("Current:    Variable  Val (Command)\n"
                f"\t nS_MaxAdj   {k['m']:04d} (tm####)\n"
                f"\t nS_RWnReady  {k['r']:03d} (tr###)\n"
                f"\t nS_PLAprop   {k['p']:03d} (tp###)\n"
                f"\t nS_DataSetup {k['s']:03d} (ts###)\n"
                f"\t nS_DataHold  {k['h']:03d} (th###)\n"
                f"\t nS_VICStart  {k['v']:03d} (tv###)\n"
                f"\t nS_VICDHold  {k['i']:03d} (ti###)\n"
                f"\t nS_DMAAssert {k['a']:03d} (ta###)\n"
                f"\t nS_DMABAWait {k['b']:03d} (tb###)\n"
                f"\t nS_DMASetup  {k['e']:03d} (te###)\n"
                + (f"\t nS_DMARWDelay   {k['j']:03d} (tj###)\n" if self.rw_delay else "")
                + f"\t nS_DMADataHold  {k['w']:03d} (tw###)\n"
                f"\t nS_DMADataSetup {k['y']:03d} (ty###)\n"
                f"\t Cyc_KernProp  {k['k']:02d} (tk##)\n"
                + (f"\t KSenseMode    {k['x']}, in effect {self._ksense_in_effect()} (tx#: 0 Skoe, 2 DMA, 9 auto)\n"
                   f"\t nS_KSenseSample {k['n']:03d} (tn###)\n" if self.dma else "")
                + "\tSet Defaults      (td)\n"
                "\tList current vals (t)\n-----\n")

    def _ksense_in_effect(self) -> int:
        """KSenseEff as a launch sets it: auto is DMA on a C128, Skoe on a C64."""
        mode = self.knobs["x"]
        if mode == 9:
            return 2 if parse_banner(self.banner).machine == "C128" else 0
        return 2 if mode == 2 else 0

    def _minimal_knob_listing(self) -> str:
        """Min_SerUSBIO.ino's block: six knobs, its own spacing."""
        k = self.knobs
        return ("Current:    Variable  Val (Command)\n"
                f"\t   nS_MaxAdj {k['m']:04d} (tm####)\n"
                f"\t nS_RWnReady  {k['r']:03d} (tr###)\n"
                f"\t  nS_PLAprop  {k['p']:03d} (tp###)\n"
                f"\tnS_DataSetup  {k['s']:03d} (ts###)\n"
                f"\t nS_DataHold  {k['h']:03d} (th###)\n"
                f"\t nS_VICStart  {k['v']:03d} (tv###)\n"
                "\tSet Defaults      (td)\n"
                "\tList current vals (t)\n-----\n")

    # -- helpers -----------------------------------------------------------

    def _reply(self, end: PipeEnd, token: int) -> None:
        end.write(board_reply(token))

    def _refuse(self, end: PipeEnd, text: str) -> None:
        end.write(board_reply(FAIL) + f"{text}\n".encode("latin-1"))

    @staticmethod
    def _path(end: PipeEnd) -> str:
        return end.read_until(b"\0", WAIT_S)[:-1].decode("latin-1")

    @staticmethod
    def _number(end: PipeEnd, width: int) -> int:
        return int.from_bytes(end.read(width, WAIT_S), "big")

    # -- commands ----------------------------------------------------------

    def _handlers(self):
        return {
            FW_CHECK: lambda e: self._reply(e, FW_FULL if self.image == "main" else FW_MINIMAL),
            VERSION_INFO: self._version,
            PING: lambda e: e.write(READY_LINE.encode("latin-1")),
            RESET_C64: self._reset,
            C64_PAUSE_ON: self._pause,
            C64_PAUSE_OFF: self._resume,
            READ_C64_MEM: self._read_memory,
            WRITE_C64_MEM: self._write_memory,
            WRITE_C64_SPANS: self._write_spans,
            SNOOP_TAP: self._snoop_tap,
            LAUNCH_FILE: self._launch,
            DELETE_FILE: self._delete,
            POST_FILE: self._post,
            GET_FILE: self._get,
            GET_DIR_NDJSON: self._list,
        }

    def _version(self, end: PipeEnd) -> None:
        booting = self.booting_for > 0
        self.booting_for -= 1
        self._reply(end, ACK)
        text = self.banner.replace("complete", "in progress") if booting else self.banner
        end.write(text.encode("latin-1"))

    def _reset(self, end: PipeEnd) -> None:
        if self.image == "minimal":      # a reset out of MinimalBoot restarts the board in its main image
            self.image = "main"
            self.idread_show = False
            self.usb_restart()
        self.flooding = False            # the C64's reset ends what it was looping on
        self.booting_for = self.boot_polls
        if self.busy and self.faults.get("stuck_boots"):
            # A C128 in 64 mode after Jupiter Lander: "Boot: in progress" until the next reset.
            self.faults["stuck_boots"] -= 1
            self.booting_for = 1 << 30
        self.startup_sid = True
        self.busy = False
        self.heartbeat = False
        self.idread = None
        self.efbanks = None
        self._leave_c128()
        self.c64loop = None
        self.reghammer = None
        self.menuread = None
        self.krloop = None
        self.krwrites = None
        self.krhold = None
        self.ultimax_since = None
        with self.lock:
            self.program = None
            self.memory[0xD018] = 0x17
            self.cold_start()
            self.menu.reset()
        end.write(b"Reset cmd received\nLoading IO handler: TeensyROM\n")

    def _read_memory(self, end: PipeEnd) -> None:
        if not self.dma:
            # A plain TR has no such command: the bytes that follow are read as
            # new commands. Modelled as an unknown-command line per byte pair.
            end.write(b"Unk cmd\n")
            return
        address = self._number(end, 2)
        length = self._number(end, 2)
        self.accrue()
        if self.reustream is not None:
            self.reustream.command()
        if self.idread is not None:
            self.memory[IDREAD_RESULTS:IDREAD_RESULTS + 8] = self.idread.bytes()
        if self.c64loop is not None:
            self.memory[0xC110:0xC114] = self.c64loop.bytes()
            self.memory[0xC116:0xC118] = (int(self.c64loop.wrong_ff00) & 0xFFFF).to_bytes(2, "little")
            if self.refreshing:
                self.memory[0xC116:0xC122] = b"".join(int(n).to_bytes(3, "little") for n in (
                    self.c64loop.refreshed, 0, self.c64loop.landed, self.c64loop.unequal))
        if self.reghammer is not None:
            self.memory[0xC110:0xC147] = self.reghammer.bytes()
            self.memory[0xFE] = self.reghammer.pass_byte()
            hist = self.reghammer.histogram()
            self.memory[0xC200:0xC200 + len(hist)] = hist
        if self.menuread is not None:
            self.memory[0xC000:0xC008] = self.menuread.bytes()
        if self.krloop is not None:
            self.memory[0xC110:0xC11A] = self.krloop.bytes()
        if self.krwrites is not None:
            counts = self.krwrites.bytes()
            self.memory[0xC110:0xC110 + len(counts)] = counts
            self.krwrites.access()
        if self.krhold is not None:
            self.memory[0xC110:0xC113] = self.krhold.bytes()
            self._access_while_held()            # the transfer's own CloseDMA lets the C64 go
        if self.ultimax_since is not None and not self.vic_outside() > self.faults.get("vic_hang_ns", 10 ** 6):
            frames = int((self.until(self, "vic_stops") - self.ultimax_since) * 60) & 0xFFFF
            self.memory[0x0F00:0x0F02] = frames.to_bytes(2, "little")
            if self.vicread is not None:          # wrong CPU reads (24-bit), then rounds of 512 reads
                b = self.vicread.bytes()
                self.memory[0x0F05:0x0F0A] = b[2:5] + b[0:2]
            if self.viccol is not None:           # faults["viccol_check"]: what its self-check found
                self.viccol.advance(self.until(self, "vic_stops"),
                                    self.vic_outside() > 0 or self.sprite_glitches() > 0)
                self.memory[0x0F00:0x0F0B] = self.viccol.bytes(self.faults.get("viccol_check", 3))
        if address == VIC_MEMPTR and self.key_on_screen_read:
            keys, self.key_on_screen_read = self.key_on_screen_read, ""
            self.type_keys(keys)
        if address == VIC_MEMPTR and self.program is None:
            self.menu.drawn_further()
        if address <= JIFFY_CLOCK + 2 and address + length > JIFFY_CLOCK and not self.faults.get("jiffy_stopped"):
            ticks = int(time.monotonic() * 60) & 0xFFFFFF          # the KERNAL's IRQ, 60 a second
            self.memory[JIFFY_CLOCK:JIFFY_CLOCK + 3] = ticks.to_bytes(3, "big")
        data = bytearray(self.memory[address:address + length])
        if self.dma_bit_once and address == SCREEN_RAM_DEFAULT:
            for at in self.dma_bit_once:                # bit 1 low on this read, not in memory
                data[at] &= ~0x02
            self.dma_bit_once = ()
        self._reply(end, ACK)
        end.write(bytes(data))

    def _write_memory(self, end: PipeEnd) -> None:
        if not self.dma:
            end.write(b"Unk cmd\n")
            return
        address = self._number(end, 2)
        length = self._number(end, 2)
        data = end.read(length, WAIT_S)
        self.memory[address:address + len(data)] = data
        if self.krwrites is not None:
            self.krwrites.access()
        self._access_while_held()
        self._reply(end, ACK)
        if self.reustream is not None and address == ReuStream.PAR + 1 and data == b"\x01":
            self.reustream.go()
        if address == 0x0314 and data == MENU_ENTRY and not self.busy and self.program is None:
            # menuread.a written at $C000 and the menu's interrupt pointed at it: it copies the version
            # string, says it is ready, and counts in the menu's place, the menu's handler serving IO1.
            text = self.version_string().encode("latin-1")
            self.menuread = MenuRead(time.monotonic(), len(text))
            self.memory[0xC008], self.memory[0xC009] = len(text), 0x5A
            self.memory[0xC010:0xC010 + len(text) + 1] = text + b"\0"
        if self.c128basic is not None and address <= KEYCOUNT_128 < address + len(data) and self.memory[KEYCOUNT_128]:
            count = self.memory[KEYCOUNT_128]          # BASIC 7.0's line editor takes them from its own buffer
            self.memory[KEYCOUNT_128] = 0
            for code in bytes(self.memory[KEYBUF_128:KEYBUF_128 + count]):
                self.c128basic.key(code)
        if address <= KEYCOUNT < address + len(data) and self.memory[KEYCOUNT] and self.getin_live() and (
                self.program is not None or not self.busy):
            # The menu's GETIN loop, or a launched program's, takes the keys as soon as they are in the buffer.
            count = self.memory[KEYCOUNT]
            self.memory[KEYCOUNT] = 0
            for code in bytes(self.memory[KEYBUF:KEYBUF + count]):
                (self.program or self.menu).key(code)
        if address == LED_QUESTION_ROW and self.led_answers and \
                LED_QUESTION_MARK in bytes(b & ~REVERSE_VIDEO for b in data):
            # faults["led_early"]: keys the operator presses as each question goes up, too soon to have read it.
            self.type_keys(self.faults.get("led_early", ""))
            self.led_asked = True
        elif address == KEYCOUNT and self.led_asked and self.led_answers:
            self.led_asked = False
            self.type_keys(self.led_answers.pop(0))

    def _held_after_release(self) -> bool:
        """faults["kr_release_stuck"]: under Kernal Replace a hold ended without CloseDMA stays on."""
        return bool(self.faults.get("kr_release_stuck")) and self.special_io == "Kernal Replace"

    def _access_while_held(self) -> None:
        """A host access lets a paused C64 go. faults["kr_paused_bits"]: under Kernal Replace it costs RAM a bit."""
        if self.krhold is None:
            return
        if self.krhold.since is None and self.faults.get("kr_paused_bits") and self.special_io == "Kernal Replace":
            self.memory[0x2345] ^= 0x10
            self.faults["kr_paused_bits"] = False
        self.krhold.go()

    def _pause(self, end: PipeEnd) -> None:
        if self.krhold is not None:
            self.krhold.hold()
        self._reply(end, ACK)

    def _resume(self, end: PipeEnd) -> None:
        if self.krhold is not None and not self._held_after_release():
            self.krhold.go()
        self._reply(end, ACK)

    def _write_spans(self, end: PipeEnd) -> None:
        """WriteC64Spans with WriteC64SpansCommand()'s refusals; every slice lands at once."""
        if not self.dma:
            end.write(b"Unk cmd\n")
            return
        self._reply(end, ACK)
        flags, _, _, count = end.read(4, WAIT_S)
        entries = [(self._number(end, 2), self._number(end, 2)) for _ in range(count)]
        locked = flags == SPANS_LOCKED
        spans = entries[1:] if locked else entries
        why = ("Flags must be 0" if flags & ~SPANS_LOCKED else
               "Want 1 to 64 spans" if not spans or count > SPANS_MAX else
               "Store entry's length must be 0" if locked and entries[0][1] else
               "Empty span" if any(n == 0 for _, n in spans) else
               "Span runs past $FFFF" if any(a + n > 0x10000 for a, n in spans) else
               "Span touches $DE00-$DFFF" if any(a < 0xE000 and a + n > 0xDE00 for a, n in spans) else "")
        if why:
            self._refuse(end, why)
            return
        self._reply(end, ACK)
        for address, length in spans:
            self.memory[address:address + length] = end.read(length, WAIT_S)
        if locked and self.krhold is not None and self._held_after_release():
            self._refuse(end, "DMA timed out")
            return
        if self.reghammer is not None:          # faults["reg_wrong_per_job"]: what each job costs the C64's reads
            self.reghammer.late[0] += self.faults.get("reg_wrong_per_job", 0)
        self._reply(end, ACK)

    def _snoop_tap(self, end: PipeEnd) -> None:
        """SnoopTapToken in a DbgSnoopTap build: the ring the test put in ``snoop_ring``, sent once;
        mode 3 sends it and keeps it, and 0x80 added to a mode sends the counts alone."""
        if "DbgSnoopTap" not in self.debug_defines:
            end.write(b"Unk cmd\n")
            return
        asked = end.read(1, WAIT_S)[0]
        mode, sent = asked & 0x7F, [] if asked & 0x80 else self.snoop_ring
        if mode > 3:
            self._refuse(end, "Mode must be 0 to 3")
            return
        if mode == 1:
            self.snoop_pages = end.read(256, WAIT_S)
        self._reply(end, ACK)
        end.write(struct.pack("<IIIIBH", 816_000_000, len(self.snoop_ring), 0, 0, 0, len(sent)))
        end.write(b"".join(struct.pack("<IHBB", *entry) for entry in sent))
        if mode != 3:
            self.snoop_ring = []

    def _launch(self, end: PipeEnd) -> None:
        self._reply(end, ACK)
        drive = end.read(1, WAIT_S)[0]
        path = self._path(end)
        self.launched.append((drive, path))
        self._reply(end, ACK)
        folder, _, name = path.rpartition("/")
        end.write(f"Remote Launch:\nP: {folder or '/'}\nF: {name}\n".encode("latin-1"))
        chatter = "Loading IO handler: TR_BASIC\n" if name == TR_BASIC_ITEM else self.chatter_on_launch
        if chatter:
            end.write(chatter.encode("latin-1"))
        if name.startswith("reustream") and self.serves("REU") and not self.faults.get("dead_launches"):
            end.write(self._reu_start().encode("latin-1"))
        self.run(path)

    def _reu_start(self) -> str:
        """What InitHndlr_REU prints: an REU in RAM, or one of TR+ REU Size's
        larger sizes, kept in a file it makes or extends."""
        if self.reu_on_sd and "(SD)" in self.reu_size:
            kb = int(self.reu_size.split("MB")[0]) * 1024
            if self.faults.get("reu_file_fails"):            # no room, or the file could not be extended
                return (f"REU: can't make /reu.reu {kb}K on the SD card\nREU: no {kb}K REU on the SD card, using RAM\n"
                        f"REU Size: 512K bytes\nLoading: {self.reu_image}\nNot found!\n")
            path = self.reu_image[3:] if self.reu_image.upper().startswith("SD:") else "/reu.reu"
            self.files.setdefault(path, b"\0")
            return f"REU Size: {kb}K bytes, kept in {path} on the SD card, 504K of it in RAM\n"
        return f"REU Size: 512K bytes\nLoading: {self.reu_image}\nNot found!\n"

    def _delete(self, end: PipeEnd) -> None:
        self._reply(end, ACK)
        end.read(1, WAIT_S)
        path = self._path(end)
        if self.files.pop(path, None) is None:
            self._refuse(end, "File not found")
            return
        self._reply(end, ACK)

    def _post(self, end: PipeEnd) -> None:
        self._reply(end, ACK)
        length = self._number(end, 4)
        total = self._number(end, 2)
        end.read(1, WAIT_S)
        path = self._path(end)
        if path in self.files:
            self._refuse(end, "File exists")
            return
        self._ensure_directories(path)
        self._reply(end, ACK)
        data = self._receive(end, length)
        if len(data) < length:                       # nothing kept: the firmware removes its partial file
            self._refuse(end, "Timeout!")
            self._refuse(end, f"Rec {len(data)} of {length} bytes")
            self._discard(end, length - len(data))
            return
        if checksum(data) != total:
            self._refuse(end, "Checksum mismatch")
            return
        self.files[path] = bytes(data)
        self._reply(end, ACK)

    @staticmethod
    def _receive(end: PipeEnd, length: int) -> bytes:
        """ReceiveFileData: bytes until the count is reached, given up when
        none arrive for half a second (SerialAvailabeTimeout), however slowly
        they come."""
        data = bytearray()
        while len(data) < length:
            part = end.read(min(length - len(data), 4096), 0.5)
            if not part:
                break
            data += part
        return bytes(data)

    @staticmethod
    def _discard(end: PipeEnd, owed: int) -> None:
        """DiscardCmdInput: what the sender still owed is dropped until it has
        all come or a second passes with nothing arriving, so a command sent
        inside that second is dropped with it."""
        while owed > 0:
            part = end.read(min(owed, 4096), DISCARD_QUIET_S)
            if not part:
                return
            owed -= len(part)

    def _ensure_directories(self, path: str) -> None:
        """EnsureDirectory: every folder on the way to a posted file exists afterwards."""
        folder = path.rpartition("/")[0]
        while folder and folder not in self.directories:
            self.directories.append(folder)
            folder = folder.rpartition("/")[0]

    def _get(self, end: PipeEnd) -> None:
        self._reply(end, ACK)
        end.read(1, WAIT_S)
        path = self._path(end)
        data = self.files.get(path)
        if data is None:
            self._refuse(end, "File not found")
            return
        self._reply(end, ACK)
        end.write(len(data).to_bytes(4, "little") + checksum(data).to_bytes(4, "little") + data)
        self._reply(end, ACK)

    def _list(self, end: PipeEnd) -> None:
        self._reply(end, ACK)
        drive = end.read(1, WAIT_S)[0]
        skip = self._number(end, 2)
        take = self._number(end, 2)
        path = self._path(end)
        if drive == DRIVE_TEENSY:
            # SendTRDirectory: the whole tree, whatever the path, skip and take say.
            self._reply(end, ACK)
            self._reply(end, DIR_START)
            end.write("".join(json.dumps(e) + "\r\n" for e in self._teensy_listing()).encode("latin-1"))
            self._reply(end, DIR_END)
            return
        # faults["no_sd"]: no card in the slot, so SD.begin() fails in GetStorageDevice.
        if drive == DRIVE_SD and self.faults.get("no_sd"):
            self._refuse(end, f"Specified storage device was not found: {drive}")
            return
        # faults["usb_ready_after_s"]: the thumb drive mounts that long after power-on, None never; until then
        # its volume does not open, as GetDirectoryCommand finds it.
        usb_after = self.faults.get("usb_ready_after_s", 0.0)
        usb_down = drive == DRIVE_USB and (usb_after is None or time.monotonic() - self.born < usb_after)
        if usb_down or path not in self.directories:
            self._refuse(end, "Directory not found. (Error 5)")
            return
        self._reply(end, ACK)
        self._reply(end, DIR_START)
        entries = self.listing or self._card_listing(path)
        lines = "".join(json.dumps(e) + "\r\n" for e in entries[skip:skip + take])
        end.write(lines.encode("latin-1"))
        self._reply(end, DIR_END)

    def _card_listing(self, path: str) -> list[dict]:
        def parent(p: str) -> str:
            return p.rpartition("/")[0] or "/"
        out = [{"type": "dir", "name": d.rpartition("/")[2]}
               for d in self.directories if d != "/" and parent(d) == path]
        out += [{"type": "file", "name": p.rpartition("/")[2], "size": len(data)}
                for p, data in self.files.items() if parent(p) == path]
        return out

    @staticmethod
    def _teensy_listing() -> list[dict]:
        out = []
        for folder in TREE["/"]:
            out.append({"type": "dir", "name": folder.name})
            out += [{"type": "file", "name": e.name, "size": 0}
                    for e in TREE.get(folder.name, []) if e.name != UP_DIR]
        return out


def fake_host_package(name: bytes = b"FakeHost") -> bytes:
    """A TRH1 package as build-firmware.mjs writes one (VMHostInstall.h's
    header, then the slot's image), its payload the two sectors the firmware
    requires at least, with the boot words and descriptor the Installed
    Extension page names it by. The CRCs are left zero: the fake does not
    check them."""
    payload = bytearray(b"\xff" * 0x2000)
    struct.pack_into("<I", payload, 0, HOST_FLASH_MAGIC)
    struct.pack_into("<2I", payload, 0x1000, HOST_VECTOR_MAGIC, HOST_SLOT_BASE + 0x1001)
    struct.pack_into("<2I", payload, 0x1020, HOST_SLOT_BASE, len(payload))
    struct.pack_into("<4I12sI", payload, HOST_ID_OFFSET, HOST_ID_MAGIC, 2, 0x20, len(payload), name, 0)
    header = struct.pack("<16I", 0x31485254, 1, 64, HOST_SLOT_BASE, HOST_SLOT_BYTES, len(payload), len(payload),
                         HOST_SLOT_BASE + 0x1001, 2, 0x20, 0, 0, 0, 0, 0, 0)
    return header + bytes(payload)


def start_fake_board(**overrides):
    """A fake board on its own thread and the host-side ByteStream to it."""
    board = FakeBoard(**overrides)
    stream, far_end = open_pipe("fake-board")
    board.host_stream = stream
    thread = threading.Thread(target=board.serve, args=(far_end,), name="fake-board", daemon=True)
    thread.start()
    return board, stream
