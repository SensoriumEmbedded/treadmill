"""Test 8: EasyFlash images of 2 MB and 4 MB run bank for bank under
MinimalBoot. Guards PR #65 (MinimalBoot's 256-bank decoder, its $DE00 mask
of $7F or $FF by the highest bank present, the CHIP table on the RAM2 heap)
and the main image's hand-off: any EasyFlash chip in bank 64 or above sends
the cartridge to MinimalBoot (FileParsers.ino).

Both images are made here: efbanks.a is bank 0, every other bank carries
the same two stamped pages, and the C64 checks each bank's pages as it
selects it. MinimalBoot keeps about a hundred 8K halves in RAM; the rest
come from SD into its 16 swap buffers while the C64 is held by DMA, so every
pass of either image swaps. The 2 MB image also selects each bank with bit 7
set, which its $7F mask must fold back. The 4 MB image makes one whole pass,
then cycles banks 128 to 255 for a minute: 256 halves through 16 buffers.
MinimalBoot refuses DMA, so the counts are read off the screen by video, or
on a C64 Ultimate through its REST. Every swap holds the C64 by a floating
DMA hold, which corrupts RAM on some NTSC machines (the 250425 C64 with a
Kawari, registry 002b, in NTSC; clean in PAL); efbanks compares its own code
in RAM with its ROM image, and the test reports that apart from wrong pages.

Machines: the swap's DMA pause is the part that differs between machines;
Constraints.md records it as unreliable on most C128s and some NTSC C64s, a
claim due for a re-test. Run it on a C64 and a C128, PAL and NTSC, on a TR+
and a plain TR."""

import hashlib
import re
import time

import pytest

from treadmill.fixtures.sdcard import FixtureFile, provision
from treadmill.link import LinkError, TransportError
from treadmill.observe.capture import save_strip
from treadmill.observe.channels import CONFIDENCE_FLOOR
from treadmill.observe.golden import save_golden
from treadmill.probes.idread import SHOW_DIGITS
from treadmill.programs.easyflash import IMAGES, SHOW_FIELDS, describe_page, with_stamped_banks

pytestmark = [pytest.mark.needs("video")]

EF_RESULTS = 0xC000    # efbanks.a's counts in C64 RAM
DROP_S = 20.0          # the launch, to the main image restarting as MinimalBoot
MINIMAL_S = 30.0       # MinimalBoot answering once the port is back; it loads the image first
START_S = 30.0         # MinimalBoot answering, to efbanks' first counts on the top row
STALL_S = 30.0         # a pass of either image takes seconds; a count this long unchanged is a hang
LOOP_S = 60.0          # the 4 MB image cycling banks 128-255 after its whole pass
SWAP_TIME = re.compile(rb"(\d+) mS swp")
SWAP_FAILED = b"EasyFlash bank unavailable"

CASES = [
    pytest.param("ef2mb", 2, 0.0, id="2mb", marks=pytest.mark.duration(2)),
    pytest.param("ef4mb", 1, LOOP_S, id="4mb", marks=pytest.mark.duration(3)),
]


def _counters(board, screen):
    """efbanks.a's counts, (passes, wrong pages, last wrong page as bank * 256
    + page byte, changed RAM bytes), or None while a digit does not read
    whole; and the screen read they came from (None through the Ultimate)."""
    if board.u64 is not None and board.station.has("u64_api"):
        # As for idread: the C64 Ultimate's HDMI capture misreads digits, and its own DMA is exact.
        b = board.u64.read_memory(EF_RESULTS, 9)
        return (b[0] | b[1] << 8, b[2] | b[3] << 8 | b[4] << 16, b[5] << 8 | b[6], b[7] | b[8] << 8), None
    read = screen.read_video()
    values = []
    for start, width in SHOW_FIELDS:
        cells = range(start, start + width)
        if any(int(read.codes[i]) not in SHOW_DIGITS or read.confidence[i] < CONFIDENCE_FLOOR for i in cells):
            return None, read
        values.append(int("".join("%x" % SHOW_DIGITS[int(read.codes[i])] for i in cells), 16))
    return tuple(values), read


def _save_screen(read, artifacts, name: str) -> None:
    if read is None:
        return
    save_golden(read.rows(), artifacts / f"{name}.screen.txt", (f"% {read.source} read",))
    if read.frame is not None:
        save_strip([read.frame], artifacts / f"{name}.png", columns=1, scale=1.0)


def _hand_off(board, path: str) -> None:
    """Launch ``path``, follow the board's USB as the main image restarts in
    MinimalBoot, and wait for MinimalBoot to answer."""
    board.link.launch(path, "sd")
    board.reconnect_after_drop(DROP_S)
    deadline = time.monotonic() + MINIMAL_S
    while True:
        try:
            if board.link.fw_check() == "minimal":
                return
        except (LinkError, TransportError):
            pass
        if time.monotonic() > deadline:
            pytest.fail(f"MinimalBoot did not answer within {MINIMAL_S:.0f} s of the hand-off")
        time.sleep(0.5)


def _back_to_main(board) -> None:
    """Out of MinimalBoot: a reset restarts the board in its main image. A
    launch the main image refused leaves it there, where a reset drops no USB.
    MinimalBoot prints every swap for as long as efbanks runs, so its serial
    never goes quiet and the reset goes through the noise."""
    if not board.link.stream.ended:
        try:
            image = board.link.fw_check()
        except (LinkError, TransportError):
            image = None
        if image == "main":
            board.ensure_menu()
            return
        try:
            board.link.reset(through_noise=True)
        except (LinkError, TransportError):
            pass                         # the reply can be cut off by the port dropping
    board.reconnect_after_drop(DROP_S)
    board.wait_for_menu()


def _watch(board, screen, passes: int, loop_s: float, artifacts) -> int:
    """Read the counts until the passes have risen by ``passes`` from the
    first reading and ``loop_s`` more seconds have gone by; returns the passes
    seen. Fails on changed RAM, then on a wrong page, once two readings in a
    row show it (the counts only grow); on counts that go backwards (their
    RAM changed, or a misread row); and when the counts never show or stop
    moving. Every new reading goes to counts.txt, and the screen at the first
    reading and at the end to first.* and last.*."""
    start = last_move = time.monotonic()
    first = prev = reached = latest = None
    log = []
    try:
        while True:
            now = time.monotonic()
            got, latest = _counters(board, screen)
            if got is not None:
                done, wrong, last, changed = got
                if got != prev:
                    log.append(f"{now - start:7.1f} s  passes {done}  wrong {wrong}  last ${last:04x}  "
                               f"RAM changed {changed}")
                if first is None:
                    first = got
                    _save_screen(latest, artifacts, "first")
                elif done < prev[0] or wrong < prev[1] or changed < prev[3]:
                    pytest.fail(f"efbanks' counts went backwards, {prev} to {got}: its counters in C64 RAM changed "
                                "(a floating DMA hold corrupts RAM on some NTSC machines) or the row misread")
                elif changed and prev[3]:
                    pytest.fail(f"efbanks' code in C64 RAM changed while the swaps held the C64 by DMA ({changed} "
                                f"byte(s) counted, {wrong} wrong page(s) after {done} pass(es)): RAM corruption, "
                                "as a floating DMA hold causes on some NTSC machines, not wrong ROM data")
                elif wrong and prev[1]:
                    pytest.fail(f"{wrong} wrong page(s) after {done} pass(es); the last: "
                                f"{describe_page(last >> 8, last & 0xFF)}")
                if prev is None or done != prev[0]:
                    last_move = now
                prev = got
                if done - first[0] >= passes:
                    reached = reached or now
                    if now - reached >= loop_s:
                        return done - first[0]
            if prev is None and now - start > START_S:
                pytest.fail(f"efbanks' counts did not show on the top row within {START_S:.0f} s of MinimalBoot")
            if prev is not None and now - last_move > STALL_S:
                pytest.fail(f"efbanks stopped: its passes stayed at {prev[0]} for {STALL_S:.0f} s")
            time.sleep(0.5)
    finally:
        (artifacts / "counts.txt").write_text("\n".join(log) + "\n", encoding="utf-8")
        _save_screen(latest, artifacts, "last")


@pytest.mark.parametrize("image, passes, loop_s", CASES)
def test_easyflash_banks(image, passes, loop_s, at_menu, screen, programs, sd_card, artifacts):
    board = at_menu
    defines = IMAGES[image]
    crt = with_stamped_banks(programs("efbanks", **defines).read_bytes(), defines["LAST"])
    name = f"{image}-{hashlib.sha256(crt).hexdigest()[:8]}.crt"
    directory = f"{sd_card}/easyflash/{image}"
    provision(board.link, [FixtureFile(name, crt)], directory=directory, log=print)
    t0 = time.monotonic()
    try:
        _hand_off(board, f"{directory}/{name}")
        done = _watch(board, screen, passes, loop_s, artifacts)
    finally:
        said = board.link.stream.tap.since(t0)
        (artifacts / "minimalboot.log").write_bytes(said)
        _back_to_main(board)
    assert SWAP_FAILED not in said, "MinimalBoot could not read a bank from SD (see minimalboot.log)"
    times = [int(ms) for ms in SWAP_TIME.findall(said)]
    assert times, "no bank came from SD: the image fit in MinimalBoot's RAM, so the swap path never ran"
    print(f"[easyflash] {image}: {done} pass(es) seen with no wrong page; {len(times)} swap(s) from SD, "
          f"the longest {max(times)} ms")
