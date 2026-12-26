"""Host DMA beside a program running under Kernal Replace: the CPU must lose
no write to it (TeensyROM issue #160).

A host DMA waits for a write followed by a read before it takes the bus, so
that /DMA never goes low ahead of a CPU write. Kernal Replace's KernalCheck
answers the CPU's reads of $E000-$FFFF itself, and firmware up to 0.9.1 then
left isrPHI2 before that wait's steps. The reads after a write went unseen,
and the first one KernalCheck did not take, such as the zero page read of an
INC in KERNAL code, passed for the read after the write: /DMA came down onto
the INC's own write, and the write was lost.

The first test counts it. krwrites.a raises two zero page bytes by turns and
compares them, in a loop that uses no stack, so a lost write costs a count and
not the program. The loop runs in the served KERNAL, in the RAM under it with
the KERNAL banked out (KernalCheck takes those reads too, on a path of its
own), and at $C000, which it leaves alone: the control. The host writes and
reads one byte at $CF00 by turns. In a simulation of the interrupt's own code
about three DMA starts in four cost a write in the first two homes on main at
0c34a4e4, none at $C000, and none anywhere with the issue's patch.

The second runs what the issue ran: the KERNAL's scroll routine in a loop,
which a lost write crashes within thousands of starts.

The third is the control: the same loops with Special IO None. On the C64 #14
(NTSC, 2026-12-26) the issue's patch ended the lost writes, and single bits of
the C64's RAM still changed, in the $C000 loop too. Whether host DMA does that
with Kernal Replace off says whose fault it is. Each loop's code is compared
with the file, and the scroll's screen with what it writes, byte by byte.

The Kernal Replace file is the machine's own KERNAL, with the loop over its
longest run of filler for the first test. That file and Special IO are put
back after. Needs a TR+; a C64 uses the Skoe HIRAM sense and a C128 the DMA
sense, and neither program writes $01 while the host's DMA runs."""

import json
import time

import pytest

from treadmill.c64.settings import KERNAL_REPLACE, SPECIAL_IO, Settings
from treadmill.fixtures.sdcard import FIXTURE_ROOT
from treadmill.link import LinkError
from treadmill.probes.krread import KERNAL, KERNAL_SIZE, probe_kernal
from treadmill.session import fake_requested

pytestmark = [pytest.mark.needs("dma"), pytest.mark.destructive]

IMAGE = f"{FIXTURE_ROOT}/krdma.bin"
TARGET = 0xCF00                          # one byte neither program uses
READY, RUNNING, UNSERVED = 0xC104, 0x5A, 0xEE
COUNTERS = 0xC110
LOOP_LEN = 0x0813                        # krwrites.a: the loop's length, then the loop
HOMES = ((2, "$C000"), (0, "the served KERNAL"), (1, "the RAM under the KERNAL"))
ACCESSES = 2000                          # each home; the unpatched firmware is wrong within the first few
CONTROL_ACCESSES = 20000                 # at $C000, on and off: #14 changed 0 and 2 code bytes in 2,000
SCROLL_ACCESSES = 20000                  # the issue's runs crashed after 1,800 to 16,600
SCROLL_BATCH = 500
START_S = 4.0                            # the launch, with no DMA until the program runs: it could break the boot
MOVE_S = 0.3
SCREEN, COLUMNS, SCROLLED_ROWS = 0x0400, 40, 24


def _own_kernal(link) -> bytes:
    """The machine's KERNAL. The menu's SID tune plays from the RAM under it
    with the KERNAL banked out, so a read can catch the tune instead."""
    for _ in range(10):
        image = link.read_memory(KERNAL, KERNAL_SIZE)
        if all(int.from_bytes(image[at:at + 2], "little") >= KERNAL for at in (0x1FFA, 0x1FFC, 0x1FFE)):
            return image
        time.sleep(0.05)
    pytest.fail("no read of $E000-$FFFF at the menu had a KERNAL's vectors")


def _host_dma(link, accesses: int) -> int:
    """One-byte writes and reads of TARGET by turns, as fast as the board
    answers; how many reads did not give back the byte before them."""
    wrong = 0
    for n in range(accesses // 2):
        value = bytes([n & 0xFF])
        link.write_memory(TARGET, value, drain=0.0)
        wrong += link.read_memory(TARGET, 1, drain=0.0) != value
    return wrong


def _u16(data: bytes, at: int) -> int:
    return int.from_bytes(data[at:at + 2], "little")


def _launch(board, prg: bytes, name: str) -> int:
    """``prg`` launched, and its ready byte once it has had time to run."""
    path = f"{FIXTURE_ROOT}/{name}.prg"
    board.ensure_menu()
    board.link.write_memory(READY, b"\0")
    board.link.push_file(prg, path, "sd")
    board.link.launch(path, "sd")
    time.sleep(0.2 if fake_requested() else START_S)
    return board.link.read_memory(READY, 1)[0]


def _count_lost_writes(board, prg: bytes, home: int) -> dict:
    link = board.link
    ready = _launch(board, prg, f"krwrites{home}")
    assert ready != UNSERVED, "Kernal Replace is not serving the test's KERNAL: its loop is not at the marked address"
    assert ready == RUNNING, f"krwrites did not start: ${ready:02X} at ${READY:04X}"
    accesses = 100 if fake_requested() else CONTROL_ACCESSES if home == 2 else ACCESSES
    before = link.read_memory(COUNTERS, 6)
    t0 = time.monotonic()
    readback = _host_dma(link, accesses)
    seconds = time.monotonic() - t0
    after = link.read_memory(COUNTERS, 6)
    time.sleep(MOVE_S)
    later = link.read_memory(COUNTERS, 6)
    code = link.read_memory(0x0801, len(prg) - 2)
    again = link.read_memory(0x0801, len(prg) - 2)
    return {"accesses": accesses, "seconds": round(seconds, 1),
            "wrong_rounds": (_u16(after, 2) - _u16(before, 2)) & 0xFFFF,
            "last_unequal_pair": after[4:6].hex(" "),
            "rounds": ((_u16(after, 0) - _u16(before, 0)) & 0xFFFF) * 256,
            "running": _u16(later, 0) != _u16(after, 0),
            "readback_wrong": readback,
            "code_changed": [f"${0x0801 + i:04X} {a:02X}->{b:02X}"
                             for i, (a, b) in enumerate(zip(prg[2:], code)) if a != b],
            "second_read_same": again == code}


def _loop_faults(seen: dict) -> list[str]:
    faults = []
    for name, row in seen.items():
        if row["wrong_rounds"]:
            faults.append(f"in {name}, {row['wrong_rounds']} rounds went wrong in {row['accesses']} host DMA accesses")
        if not (row["running"] and row["rounds"]):
            faults.append(f"in {name}, the program stopped")
        if row["readback_wrong"]:
            faults.append(f"in {name}, {row['readback_wrong']} host reads did not give back the byte written")
        if row["code_changed"]:
            faults.append(f"in {name}, the program's own code changed: {', '.join(row['code_changed'][:4])}")
    return faults


def _loops(board, prgs: dict, homes, artifacts, report: str) -> list[str]:
    """Each home's loop beside the host's DMA, the counts in ``report``; what went wrong."""
    seen = {}
    try:
        for home, name in homes:
            seen[name] = _count_lost_writes(board, prgs[home], home)
            print(f"[krwrites] the loop in {name}: {seen[name]}")
    finally:
        (artifacts / report).write_text(json.dumps(seen, indent=2), encoding="utf-8")
        board.reset()
        board.wait_for_menu()
    return _loop_faults(seen)


@pytest.mark.duration(3)
def test_host_dma_costs_the_cpu_no_write_under_kernal_replace(at_menu, sd_card, screen, keys, menu, programs,
                                                              artifacts):
    board = at_menu
    own = _own_kernal(board.link)
    _, marked = probe_kernal(own)
    mark = marked["MARK"]
    prgs = {home: programs("krwrites", MARK=mark, HOME=home).read_bytes() for home, _ in HOMES}
    at = 2 + LOOP_LEN - 0x0801
    loop = prgs[0][at + 1:at + 1 + prgs[0][at]]
    assert len(loop) <= marked["LEN"], f"the KERNAL's filler run is {marked['LEN']} bytes, the loop {len(loop)}"
    image = bytearray(own)
    image[mark - KERNAL:mark - KERNAL + len(loop)] = loop
    board.link.push_file(bytes(image), IMAGE, "sd")

    settings = Settings(screen, keys, log=print)
    with settings.kernal_file(menu, "SD:" + IMAGE), settings.special_io(KERNAL_REPLACE):
        faults = _loops(board, prgs, HOMES, artifacts, "krwrites.json")
    assert not faults, "; ".join(faults)


def _scroll_state(link) -> tuple[int, list[str]]:
    """The rounds so far, and the screen's bytes that are not what krscroll writes."""
    rounds = _u16(link.read_memory(COUNTERS, 2), 0)
    rows = link.read_memory(SCREEN, SCROLLED_ROWS * COLUMNS)
    return rounds, [f"row {i // COLUMNS} column {i % COLUMNS} {i % COLUMNS:02X}->{b:02X}"
                    for i, b in enumerate(rows) if b != i % COLUMNS]


def _scroll(board, prg: bytes, artifacts, report: str) -> str | None:
    """krscroll beside the host's DMA until it goes wrong, or SCROLL_ACCESSES;
    what went wrong, the counts in ``report``."""
    link = board.link
    total = SCROLL_BATCH if fake_requested() else SCROLL_ACCESSES
    row = {"accesses": 0, "seconds": 0.0, "stopped": False, "wrong_before": [], "wrong_bytes": [], "refused": None}
    try:
        ready = _launch(board, prg, "krscroll")
        assert ready == RUNNING, f"krscroll did not start: ${ready:02X} at ${READY:04X}"
        last, row["wrong_before"] = _scroll_state(link)
        t0 = time.monotonic()
        while row["accesses"] < total and not (row["stopped"] or row["wrong_bytes"]):
            _host_dma(link, SCROLL_BATCH)
            row["accesses"] += SCROLL_BATCH
            rounds, row["wrong_bytes"] = _scroll_state(link)
            row["stopped"], last = rounds == last, rounds
            row["seconds"] = round(time.monotonic() - t0, 1)
    except LinkError as e:                          # a crashed C64 can also stop answering
        row["refused"] = str(e)
    finally:
        print(f"[krscroll] {row}")
        (artifacts / report).write_text(json.dumps(row, indent=2), encoding="utf-8")
        board.reset()
        board.wait_for_menu()
    wrong = row["wrong_bytes"]
    why = (f"the board said {row['refused']}" if row["refused"] else "it stopped" if row["stopped"]
           else f"{len(wrong)} screen bytes changed: {', '.join(wrong[:4])}" if wrong else None)
    return why and f"the scroll loop went wrong within {row['accesses']} host DMA accesses: {why}"


@pytest.mark.duration(3)
def test_the_kernal_s_scroll_survives_host_dma_under_kernal_replace(at_menu, sd_card, screen, keys, menu, programs,
                                                                    artifacts):
    board = at_menu
    board.link.push_file(_own_kernal(board.link), IMAGE, "sd")
    settings = Settings(screen, keys, log=print)
    with settings.kernal_file(menu, "SD:" + IMAGE), settings.special_io(KERNAL_REPLACE):
        fault = _scroll(board, programs("krscroll").read_bytes(), artifacts, "krscroll.json")
    assert not fault, fault


@pytest.mark.duration(3)
def test_host_dma_changes_nothing_with_kernal_replace_off(at_menu, sd_card, screen, keys, programs, artifacts):
    """The control: the same loops, but for the served KERNAL's, and the scroll."""
    board = at_menu
    _, marked = probe_kernal(_own_kernal(board.link))
    homes = [(home, name) for home, name in HOMES if home]
    prgs = {home: programs("krwrites", MARK=marked["MARK"], HOME=home).read_bytes() for home, _ in homes}
    with Settings(screen, keys, log=print).special_io(SPECIAL_IO[0]):
        faults = _loops(board, prgs, homes, artifacts, "krwrites-off.json")
        faults.append(_scroll(board, programs("krscroll").read_bytes(), artifacts, "krscroll-off.json"))
    faults = [f for f in faults if f]
    assert not faults, "; ".join(faults)
