"""Held keys and RESTORE on the matrix (``hw_keys``: the keyboard board, or
a C64 Ultimate's ``machine:input``), seen from the C64's side at the menu:
the KERNAL's keyboard scan, which the menu's IRQ still runs, sets SHFLAG
from the SHIFT, C= and CTRL keys held at each scan; RESTORE's NMI goes
through the KERNAL's RAM vector at $0318 to a counter. Memory is read and
written by the TR+'s DMA, else by the Ultimate's."""

import time

import pytest

from treadmill.c64.keys import Matrix
from treadmill.session import fake_requested

pytestmark = pytest.mark.needs("keys_hw")

SHFLAG = 0x028D             # bits 0-2: SHIFT, C= and CTRL as the last scan found them
NMINV = 0x0318              # the KERNAL's NMI vector; its NMI entry jumps through it with nothing pushed
COUNTER = 0x0334            # $0334-$033B: free space the menu leaves alone (its MainMenu.asm says so)
WEDGE = 0x0335
WEDGE_CODE = bytes([0xEE, COUNTER & 0xFF, COUNTER >> 8, 0x40])    # INC COUNTER; RTI
SCAN_S = 1.0                # many IRQ scans, and a REST tap's time
SHIFT_CTRL = 0x05


@pytest.fixture
def memory(at_menu):
    """``(read, write)`` on C64 memory: the TR+'s DMA, else the Ultimate's."""
    if fake_requested():
        pytest.skip("the fake C64 runs no KERNAL keyboard scan and takes no NMI")
    if at_menu.station.has("dma"):
        return at_menu.link.read_memory, at_menu.link.write_memory
    if at_menu.station.has("u64_api") and at_menu.u64 is not None:
        return at_menu.u64.read_memory, at_menu.u64.write_memory
    pytest.skip(f"station {at_menu.station.id} has no way to read C64 memory: dma or u64_api")


def _until(read, address: int, want: int, what: str) -> None:
    deadline = time.monotonic() + SCAN_S
    while True:
        got = read(address, 1)[0]
        if got == want:
            return
        assert time.monotonic() < deadline, f"{what}: ${address:04X} reads ${got:02X}, not ${want:02X}"
        time.sleep(0.05)


def test_held_keys_reach_the_kernal_scan(hw_keys, memory):
    read, _ = memory
    hw_keys.hold([Matrix.LSHIFT, Matrix.CTRL])
    _until(read, SHFLAG, SHIFT_CTRL, "SHIFT and CTRL held")
    hw_keys.release(Matrix.CTRL)
    _until(read, SHFLAG, 0x01, "CTRL let go, SHIFT held")
    hw_keys.release_all()
    _until(read, SHFLAG, 0x00, "everything let go")


@pytest.mark.needs("nmi")
def test_restore_reaches_the_nmi_vector(hw_keys, memory):
    read, write = memory
    vector = read(NMINV, 2)
    write(COUNTER, b"\x00" + WEDGE_CODE)
    write(NMINV, WEDGE.to_bytes(2, "little"))
    try:
        hw_keys.restore()
        _until(read, COUNTER, 1, "one RESTORE")
        hw_keys.restore(with_keys=Matrix.RUN_STOP)
        _until(read, COUNTER, 2, "RESTORE with RUN/STOP")
    finally:
        write(NMINV, vector)
