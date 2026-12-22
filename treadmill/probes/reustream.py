"""reustream: the C64 fills the REU and reads it back, checking the status
register after every transfer.

``reustream.a`` is the firmware's ``tools/bench/reustream.a``, whose own
script runs it with no harness. It writes a pattern in 256-byte transfers,
reads it back 8K at a time, and counts every transfer whose status is not
the one a good transfer leaves: one that failed, or a ``$DF00`` read the
TR+ did not answer in time. The REU loop (reuloop) checks the data only,
and an REU kept on the SD card has its own way to go wrong: a page written
back while the C64 runs (TeensyROM PR #135).

A sample is one run of the program. Nothing is sent to the board while it
runs, since a host command can itself cost the C64 a register access, so the
probe works out how long the run takes, waits that out, and then asks. Each
run has a seed of its own: an REU kept in a file still holds the last run's
pattern, which would hide a write that was lost.

The run overwrites the REU. ``reustream`` wants it in RAM. ``reustream-sd``
puts 16M of it on the SD card, by the TR+ REU Size setting, which it puts
back after, and removes the ``/reu.reu`` the firmware made for it. It refuses
a card that has one already, and an REU image setting that names another file
on the card, which the firmware would use, and extend, in place of its own.
"""

from __future__ import annotations

import random
import re
import time
from pathlib import Path

from treadmill.board import Board
from treadmill.c64.settings import Settings
from treadmill.errors import TreadmillError
from treadmill.link import Refused
from treadmill.sweeps import Sample, Setting, StartError, SweepError, relaunch_reset

PAR, PAR_BYTES = 0x0E00, 0x100
MARKER, GO, DONE, FIRST = 0x00, 0x01, 0x02, 0x03         # reustream.a's, from PAR
BAD, FAULTS, NOEOB, FSEEN, FPAGE, FBLOCK, LOGX, ODD, BADLOG = 0x10, 0x13, 0x15, 0x17, 0x18, 0x1A, 0x1E, 0x24, 0xA0
READY_VALUE, DONE_VALUE = 0x5A, 0xA5
LOGGED, LOG_BYTES = 16, 6
SAMPLE_LEVEL = 1                  # four bytes checked in each 256
PAGE_KB, BLOCKS = 8, 32
SD_SIZE = "16MB (SD)"             # TR+ REU Size's name for it
SD_KB = 16 * 1024
SD_FILE = "/reu.reu"
DEFAULT_IMAGE = "SD:/reu.reu"     # the REU image setting's default; an REU on the card lives there

WRITE_S, READ_S = 0.0148, 0.0165  # a page's, measured with the REU on the SD card
RAM_WRITES = 24                   # write passes a sample of an REU in RAM, about 25 s of a 512K one
START_S = 15.0
SIZE_S = 60.0                     # the first start of a 16M REU makes its file
SLACK = 1.25                      # the run is asked for its result this many times its expected length after go,
SLACK_S = 3.0                     # and this much later
LATE_S = 60.0                     # a run not done this long after that has hung
ASK_AGAIN_S = 5.0

SIZE = re.compile(r"REU Size: (\d+)K bytes(?:, kept in ([^\r\n]+?) on the SD card[^\r\n]*)?\r?\n")
HANDLER = re.compile(r"Loading IO handler: ([^\r\n]+?)[ \t]*\r?\n")
# What firmware that keeps an REU on the card prints when it could not: it then falls back to one in RAM.
REFUSED = re.compile(r"(REU: (?:can't make|no \d+K REU)[^\r\n]*)")
LIST_PAGE = 1000                  # entries a listing is asked for at a time


class NotHere(SweepError):
    """This firmware or this card cannot run the probe: a skip, not a failure."""


def good_status(size_kb: int) -> int:
    """``$DF00`` after a transfer that went well with the REU's interrupts off."""
    return 0x50 if size_kb > 128 else 0x40


def parse(block: bytes) -> dict:
    """The program's results out of its parameter page."""
    word = lambda at: block[at] | block[at + 1] << 8                # noqa: E731
    log = [block[at:at + LOG_BYTES] for at in range(BADLOG, BADLOG + min(block[LOGX], LOGGED * LOG_BYTES), LOG_BYTES)]
    first = None
    if block[FSEEN]:
        first = dict(zip(("block", "offset", "got", "want"), block[FBLOCK:FBLOCK + 4]), page=word(FPAGE))
    return {"faults": word(FAULTS), "no_end_of_block": word(NOEOB), "other_status": word(ODD),
            "wrong_bytes": word(BAD) | block[BAD + 2] << 16, "first_wrong_byte": first,
            "statuses": [{"status": f"${s[0]:02X}", "phase": "write" if s[1] == 1 else "read",
                          "pass": s[2] if s[1] == 1 else s[3], "page": s[4] | s[5] << 8} for s in log]}


class ReuStreamProbe:
    """A sample is one run over the whole REU. ``beside``, a companion that
    ``soak`` gives a probe with this attribute, is begun and ended around the
    run itself, so it does not see the launch or the REU's shutdown."""

    unit = "transfers"

    def __init__(self, board: Board, program: Path, *, sd: bool = False, settings: Settings | None = None, log=print):
        if sd and settings is None:
            raise ValueError("an REU on the SD card is chosen on the Settings page: give settings")
        self.board = board
        self.settings = settings
        self.program = Path(program)
        self.sd = sd
        self.name = "reustream-sd" if sd else "reustream"
        self.remote = f"/treadmill/{self.name}.prg"
        self.log = log
        self.dwell = 0.0                  # a soak sets it; a run's length is the REU's size and the passes
        self.beside = None
        self.waits: dict | None = None    # what ``beside`` found in the last sample
        self.size_kb = 0
        self.rng = random.Random()
        self._size_was: str | None = None  # TR+ REU Size, once this probe may have changed it
        self._ready = False

    # -- the card --------------------------------------------------------------------

    def _on_card(self) -> bool:
        """Whether the card has the REU's file, its whole root listed: one
        past the first page is someone's all the same."""
        skip = 0
        while True:
            page = self.board.link.list_directory("/", "sd", skip=skip, take=LIST_PAGE)
            if any(f"/{e['name']}".lower() == SD_FILE for e in page):
                return True
            skip += len(page)
            if len(page) < LIST_PAGE:
                return False

    def _use_card(self) -> None:
        """TR+ REU Size to 16M, once nothing of anyone's is in its way."""
        if self._on_card():
            raise NotHere(f"{self.name}: the SD card already has {SD_FILE}: this probe makes and removes it, so it "
                          "leaves such a card alone")
        size, image = self.settings.reu_size_now()
        if size is None:
            raise NotHere(f"{self.name}: this firmware keeps no REU on the SD card")
        if image is None or (image.upper().startswith("SD:") and image.lower() != DEFAULT_IMAGE.lower()):
            raise NotHere(f"{self.name}: the REU image setting is {image or 'not shown'}: an REU on the card would "
                          f"use, and extend, that file. Set it to {DEFAULT_IMAGE}")
        self._size_was = size
        self.settings.set_reu_size(SD_SIZE)

    def _clean_up(self) -> None:
        """The setting put back, then the file off the card and seen to be
        gone: a refused delete can be a bad reply. The setting goes first, so
        that nothing makes the file again, and the file goes whether or not
        it did."""
        left = []
        try:
            self.settings.set_reu_size(self._size_was)
            self._size_was = None
        except TreadmillError as e:
            left.append(f"TR+ REU Size could not be put back to {self._size_was!r} ({e}): set it before anything uses "
                        "an REU there")
        for _ in range(2):
            if not self._on_card():
                break
            try:
                self.board.link.delete_file(SD_FILE, "sd")
            except Refused as e:
                self.log(f"[probe] {self.name}: deleting {SD_FILE} was refused: {e.text or e}")
        if self._on_card():
            left.append(f"{SD_FILE} would not delete and is still on the SD card: remove it before anything uses an "
                        "REU there")
        if left:
            raise SweepError(f"{self.name}: {'; '.join(left)}")

    # -- launching -------------------------------------------------------------------

    def _launch(self) -> str:
        """The program launched and waiting for go; returns what the board
        printed as its REU started."""
        link = self.board.link
        tap = link.stream.tap
        mark = len(tap.chunks)
        link.write_memory(PAR + MARKER, b"\0")
        link.launch(self.remote, "sd")

        def said() -> str:
            return b"".join(c for _, c in tap.chunks[mark:]).decode("latin-1")

        deadline = time.monotonic() + (SIZE_S if self.sd else START_S)
        while not SIZE.search(said()):
            if time.monotonic() > deadline:
                handler = ([None] + HANDLER.findall(said()))[-1]
                if handler in (None, "TeensyROM"):          # the C64 never asked for the program's handler
                    raise StartError(f"{self.name}: the C64 program never came up")
                raise SweepError(f"{self.name}: the board started no REU, but {handler}: is Special IO set to one?")
            time.sleep(0.2)
        deadline = time.monotonic() + START_S
        while link.read_memory(PAR + MARKER, 1)[0] != READY_VALUE:
            if time.monotonic() > deadline:
                raise StartError(f"{self.name}: the C64 program never reported ready")
            time.sleep(0.5)
        return said()

    def _start(self) -> None:
        said = self._launch()
        size, kept_in = SIZE.search(said).groups()
        self.size_kb = int(size)
        if not self.sd and kept_in:
            raise NotHere(f"{self.name}: the REU is {kept_in} on the SD card (TR+ REU Size), and this probe would "
                          "overwrite it")
        if self.sd and not kept_in and (why := REFUSED.search(said)):
            raise SweepError(f"{self.name}: the board did not keep the REU on the SD card: {why.group(1)}")
        if self.sd and not kept_in:
            raise SweepError(f"{self.name}: TR+ REU Size is {SD_SIZE}, and the board started a {size}K REU in RAM")
        if self.sd and (kept_in != SD_FILE or self.size_kb != SD_KB):
            raise SweepError(f"{self.name}: the REU is {size}K in {kept_in}, not {SD_KB}K in {SD_FILE}")
        self._ready = True

    def setup(self) -> None:
        if not self.board.dma_allowed():
            raise SweepError(f"the {self.name} probe reads its results by DMA: it needs a TR+ running its main image")
        self.board.ensure_menu()
        self._ready = False
        self.board.link.push_file(self.program.read_bytes(), self.remote, "sd")
        if self.sd:
            self._use_card()
        self._start()
        self.log(f"[probe] {self.name}: a {self.size_kb}K REU" + (f" in {SD_FILE}" if self.sd else " in RAM"))

    # -- a sample --------------------------------------------------------------------

    def _run(self) -> tuple[bytes | None, bool]:
        """One run: the parameter page once it is done (None: it never was),
        and whether it had to be asked more than once."""
        link = self.board.link
        time.sleep(self._expected * SLACK + SLACK_S)
        deadline = time.monotonic() + LATE_S
        late = False
        while link.read_memory(PAR + DONE, 1)[0] != DONE_VALUE:
            late = True
            if time.monotonic() > deadline:
                return None, late
            time.sleep(ASK_AGAIN_S)
        return link.read_memory(PAR, PAR_BYTES), late

    def _relaunch(self) -> None:
        relaunch_reset(self.board, self.name, self.log)
        self.board.ensure_menu()
        self._start()

    def sample(self, label: str, setting: Setting | None = None) -> Sample:
        self.waits = None
        if not self._ready:                                  # the program ends in a loop: every run is a launch
            try:
                self._relaunch()
            except StartError as e:                          # once more, as ``sweeps.start`` does for the first
                self.log(f"[probe] {e}; launching it once more")
                self.board.recoveries.append(f"setup-retry {self.name}")
                try:
                    self._relaunch()
                except StartError as again:
                    return Sample(1, 1, f"{again}, twice", hung=True)
        self._ready = False
        pages = self.size_kb // PAGE_KB
        writes = 1 if self.sd else RAM_WRITES
        seed = self.rng.randrange(256)
        self._expected = pages * (writes * WRITE_S + READ_S)
        link = self.board.link
        link.write_memory(PAR + FIRST, (0).to_bytes(2, "little") + pages.to_bytes(2, "little")
                          + bytes([writes, 1, SAMPLE_LEVEL, seed, good_status(self.size_kb)]))
        if self.beside is not None:
            self.beside.begin(label)
        link.write_memory(PAR + GO, b"\x01")
        block, late = self._run()
        if self.beside is not None:
            self.waits = self.beside.end()
        transfers = pages * (BLOCKS * writes + 1)
        if block is None:
            return Sample(1, 1, f"{self.name} never finished: the C64 hung", hung=True)
        got = parse(block)
        wrong = max(got["faults"] + got["no_end_of_block"] + got["other_status"], len(got["statuses"]))
        failures = min(transfers, wrong + got["wrong_bytes"])
        note = None
        if failures:
            note = (f"{got['faults']} with Fault, {got['no_end_of_block']} without End of Block, "
                    f"{got['other_status']} with another wrong status, {got['wrong_bytes']} bytes wrong")
            if got["statuses"]:
                s = got["statuses"][0]
                note += f"; first {s['status']} on page {s['page']}, {s['phase']} pass {s['pass']}"
            if late:
                note += "; asked for its result before the end, which can itself cause one"
        return Sample(failures, transfers, note, measure={"seed": seed, "pages": pages, "writes": writes, **got})

    def teardown(self) -> None:
        self._ready = False
        relaunch_reset(self.board, self.name, self.log)
        self.board.ensure_menu()                             # whatever it takes: the file comes off the card
        if self._size_was:
            self._clean_up()

    def info(self) -> dict:
        return {"reu_kb": self.size_kb, "on_sd": self.sd}
