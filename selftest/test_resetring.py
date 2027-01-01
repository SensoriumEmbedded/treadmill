"""The reset ring reader: the cycle /RESET fell in, and how the CPU started.

``fixtures/resetring`` holds pieces cut from rings the snoop tap recorded on
2026-12-31 on system 29 (an NTSC C128 in 64 mode, TR+): the 64 bus cycles
before the first cycle with /RESET low, every mark, and the 8502's first
cycles after the Z80's hand-over. The programs were loops made for it: an
endless BRK, and a JMP loop with a timer IRQ or NMI every 27 cycles.
``watched-read`` is from firmware that asserts /RESET on the third CPU read
in a row; the others took the assert on whatever cycle the main loop reached.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from treadmill.link.trlink import SnoopTake
from treadmill.observe import resetring
from treadmill.observe.resetring import BA, IO1, IO2, MARK, READ, RESET, ROMH, ROML

RINGS = Path(__file__).parent / "fixtures" / "resetring"
HIGH = ROML | ROMH | IO1 | IO2 | BA | RESET
RECORDED = [
    # piece, the first low cycle, lost there, reads in a row with BA high, the 8502 ran its reset sequence
    ("brk-pcl-push", "PCL push", True, 0, False),
    ("brk-p-push", "P push", True, 0, False),
    ("brk-vector-low", "vector low read", True, 1, False),
    ("brk-vector-low-stopped", "vector low read, stopped by the VIC", True, 0, False),
    ("brk-vector-high", "vector high read", False, 2, True),
    ("brk-stack-write", "stack write", False, 0, True),
    ("brk-read-stopped", "read, stopped by the VIC", False, 0, True),
    ("irq-pcl-push", "PCL push", True, 0, False),
    ("irq-p-push", "P push", True, 0, False),
    ("irq-vector-low", "vector low read", True, 1, False),
    ("nmi-pcl-push", "PCL push", True, 0, False),
    ("nmi-vector-low", "vector low read", True, 1, False),
    ("watched-read", "read", False, 3, True),
]


class Ring:
    """A made-up ring, a bus cycle at a time."""

    def __init__(self) -> None:
        self.entries: list[tuple[int, int, int, int]] = []
        self.stamp = 0xFFFFF000

    def bus(self, address: int, data: int = 0, *, read: bool = True, lines: int = HIGH) -> None:
        self.stamp = (self.stamp + 587) & 0xFFFFFFFF
        self.entries.append((self.stamp, address, data, lines | (READ if read else 0)))

    def mark(self, step: int) -> None:
        self.entries.append(((self.stamp + 100) & 0xFFFFFFFF, 0, step, MARK))


@pytest.mark.parametrize("piece, step, unsafe, reads, full", RECORDED)
def test_a_recorded_reset_is_read_as_the_machine_took_it(piece, step, unsafe, reads, full):
    entries = resetring.load(RINGS / f"{piece}.ring.gz").entries
    low, how = resetring.first_low(entries), resetring.start(entries)
    assert (low.step, low.unsafe, low.reads) == (step, unsafe, reads)
    assert how.full == full and unsafe != full
    assert how.vector == (resetring.C64_RESET if full else None)


def test_every_recorded_piece_is_in_the_table_above():
    assert sorted(p.name for p in RINGS.glob("*.ring.gz")) == sorted(f"{r[0]}.ring.gz" for r in RECORDED)


def test_a_pcl_push_is_known_without_the_push_that_never_came():
    # /RESET low in the PCL push: the 8502 does not go on to push P, so only two pushes show.
    ring = Ring()
    for address in (0x0842, 0x0843):
        ring.bus(address)
    ring.bus(0x01F3, 0x08, read=False)
    ring.bus(0xD1F2, 0x44, read=False, lines=HIGH & ~RESET)
    low = resetring.first_low(ring.entries)
    assert (low.step, low.unsafe, low.cycles) == ("PCL push", True, "0842r00 0843r00 01F3W08 D1F2W44")


def test_a_jsr_pushes_twice_and_is_not_an_interrupts_entry():
    ring = Ring()
    for address in (0x0900, 0x0901, 0x01F3):        # the opcode, the low byte, the stack
        ring.bus(address)
    ring.bus(0x01F3, 0x09, read=False)
    ring.bus(0x01F2, 0x02, read=False, lines=HIGH & ~RESET)
    low = resetring.first_low(ring.entries)
    assert (low.step, low.unsafe) == ("JSR's PCL push", False)


def test_one_push_alone_is_safe():
    ring = Ring()
    for address in (0x0900, 0x0901):
        ring.bus(address)
    ring.bus(0x01F3, 0x55, read=False, lines=HIGH & ~RESET)
    assert resetring.first_low(ring.entries).step == "stack write"


def test_the_vics_last_cycle_of_a_bad_line_is_not_the_vector_read():
    # After the pushes the 8502 waits in the vector's low read through the bad line; the
    # cycle after it can show BA high with the VIC's address still on the bus.
    ring = Ring()
    for address, data in ((0x01F3, 0x08), (0x01F2, 0x44), (0x01F1, 0x34)):
        ring.bus(address, data, read=False)
    for _ in range(3):
        ring.bus(0xFFFE, 0x42, lines=HIGH & ~BA)
    ring.bus(0xF427, 0x20, lines=HIGH & ~RESET)
    low = resetring.first_low(ring.entries)
    assert (low.step, low.unsafe) == ("vector low read, stopped by the VIC", True)


def test_a_ring_with_no_reset_in_it_has_nothing_to_say():
    ring = Ring()
    ring.bus(0x0842)
    assert resetring.first_low(ring.entries) is None and resetring.start(ring.entries) is None


def test_a_c64_start_is_found_without_a_mode_switch():
    ring = Ring()
    ring.bus(0x0842, lines=HIGH & ~RESET)
    ring.mark(resetring.MK_RELEASE)
    for address, data in ((0x00FF, 0), (0x01F0, 0), (0xFFFC, 0x40), (0xFFFD, 0x48), (0x4840, 0x78)):
        ring.bus(address, data)
    how = resetring.start(ring.entries)
    assert how.full and how.vector == 0x4840


def test_a_watch_for_the_third_read_never_fires_on_or_before_an_unsafe_cycle():
    ring = Ring()
    stack = 0x01F3
    for _ in range(6):                               # an endless BRK through a RAM vector
        ring.bus(0x0842)
        ring.bus(0x0843, 0xEA)
        for data in (0x08, 0x44, 0x34):
            ring.bus(stack, data, read=False)
            stack -= 1
        ring.bus(0xFFFE, 0x42)
        ring.bus(0xFFFF, 0x08)
    ring.bus(0x0842, lines=HIGH & ~RESET)
    assert resetring.watch(ring.entries, 3) == (10, 7, [])
    fires, _, bad = resetring.watch(ring.entries, 1)
    assert fires == 24 and len(bad) == 6              # each vector low read


def test_a_ring_is_saved_and_loaded_whole(tmp_path: Path):
    take = SnoopTake(600_000_000, 7, 2, 9, True, [(1, 0x0842, 0, HIGH | READ), (2, 0, 5, MARK)])
    resetring.save(tmp_path / "a.ring.gz", take)
    assert resetring.load(tmp_path / "a.ring.gz") == take


def test_a_summary_names_the_marks_the_vector_and_the_kernal_reads():
    kernal = bytearray(8192)
    kernal[0x1FFC:0x1FFE] = bytes([0xE2, 0xFC])
    kernal[0x1CE2:0x1CE5] = bytes([0xA2, 0xFF, 0x78])
    ring = Ring()
    for _ in range(5):
        ring.bus(0x0842)
    ring.mark(resetring.MK_LINES)
    ring.mark(resetring.MK_ASSERT)
    for _ in range(4):
        ring.bus(0x0842, lines=HIGH & ~RESET)
    ring.mark(resetring.MK_RELEASE)
    ring.bus(0x0000, 0x3E, lines=HIGH & ~RESET)
    ring.bus(0xD505, 0xF1, read=False)
    for address, data in ((0x00FF, 0), (0x01F0, 0), (0xFFFC, 0xE2), (0xFFFD, 0xFC),
                          (0xFCE2, 0xA2), (0xFCE3, 0xFF), (0xFCE4, 0x79)):
        ring.bus(address, data)
    s = resetring.summarize(600_000_000, ring.entries, bytes(kernal))
    assert [m["step"] for m in s["marks"]] == ["lines", "assert", "release"]
    assert s["release_seen"] and s["reset_high_after"] == 1 and s["d505_write"]["cycle"] == 1
    assert s["first_low"]["step"] == "read" and s["first_low"]["reads"] == 6
    assert s["vector"]["address"] == "$FCE2" and s["vector"]["kernal"] and s["vector"]["cycles_after_d505"] == 3
    assert s["kernal_reads"] == {"right": 4, "total": 5, "wrong": ["$FCE4 read 79, ROM 78"]}
    text = resetring.brief(s)
    assert "/RESET fell in a read;" in text and "= $FCE2 (KERNAL)" in text and "4 of 5 right" in text
    assert resetring.since(5, 0xFFFFFFF0) == 21 and resetring.since(0xFFFFFFF0, 5) == -21


def test_the_reader_tables_a_folder_and_lists_a_ring(capsys):
    assert resetring.main([str(RINGS), "--watch"]) == 0
    out = capsys.readouterr().out
    assert "  PCL push                               0     3" in out
    assert "  all                                    4     9" in out
    assert "rings that do not fit the rule (unsafe and full, or safe and half): 0" in out
    assert "a watch for 3 reads in a row" in out and "on or before an unsafe cycle: 0" in out
    assert resetring.main([str(RINGS / "nmi-pcl-push.ring.gz"), "--before", "4", "--after", "3"]) == 0
    listed = capsys.readouterr().out
    assert "/RESET fell in a PCL push (UNSAFE)" in listed and "== release ==" in listed
    assert resetring.main([str(RINGS / "none.ring.gz")]) == 1
