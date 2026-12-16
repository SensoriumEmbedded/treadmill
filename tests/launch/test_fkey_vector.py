"""Test 17: a program launched on a JiffyDOS or JaffyDOS KERNAL finds the
function-key vector set. Before it runs a program, the menu's loader
(PRGLoadStartReloc.s, TeensyROM PR #58) points $B0/$B1 at JiffyDOS's F-key
handler, $F672, when the KERNAL has JiffyDOS's command vector table ($33 at
$F7F5), then at JaffyDOS's, $FA88, when it has JaffyDOS's initialization
vector ($20 at $FA00). On a stock KERNAL it sets neither: $B0/$B1 are the
tape routines' timing bytes there.

The test serves each KERNAL through Kernal Replace and launches fkeyvec.a,
which shows $B0/$B1 and the two bytes the loader looked at, and reads them
by video: a host DMA access while a program runs under Kernal Replace
corrupts it. $B0/$B1 outlive a reset to the menu, so they are cleared by DMA
at the menu before each launch: a vector an earlier launch left cannot pass
or fail the next. The Kernal Replace file and Special IO are put back after. The
images are private assets (``treadmill.fixtures.assets``): JiffyDOS is sold,
and JaffyDOS is a patch applied to it."""

import re

import pytest

from treadmill.c64.settings import KERNAL_REPLACE, Settings
from treadmill.fixtures.sdcard import FIXTURE_ROOT
from treadmill.observe.capture import save_strip
from treadmill.observe.golden import save_golden

pytestmark = [pytest.mark.needs("dma"), pytest.mark.needs("video"), pytest.mark.destructive]

FKEYVEC = f"{FIXTURE_ROOT}/fkeyvec.prg"
FKEY_VECTOR = 0xB0
VECTOR_ROW, KERNAL_ROW = 12, 13                          # fkeyvec.a
VECTOR = re.compile(r"treadmill fkey vector ([0-9a-f]{4})")
KERNAL = re.compile(r"kernal f7f5 ([0-9a-f]{2}) fa00 ([0-9a-f]{2})")
JIFFYDOS, JAFFYDOS = "jiffydos601.bin", "jaffydos13.bin"
JIFFYDOS_FKEYS, JAFFYDOS_FKEYS = 0xF672, 0xFA88          # PRGLoadStartReloc.s
JIFFYDOS_MARK, JAFFYDOS_MARK = 0x33, 0x20                # at $F7F5 and $FA00
F7F5, FA00 = 0x17F5, 0x1A00                              # those addresses in an 8 KB image
LAUNCH_S = 20.0


def _shown(read) -> tuple[int, int, int] | None:
    """The vector, then the KERNAL's $F7F5 and $FA00, once both rows read whole."""
    rows = read.rows()
    vector, kernal = VECTOR.search(rows[VECTOR_ROW]), KERNAL.search(rows[KERNAL_ROW])
    if not (vector and kernal):
        return None
    return int(vector[1], 16), int(kernal[1], 16), int(kernal[2], 16)


def _launch(board, screen, programs, artifacts, name: str) -> tuple[int, int, int]:
    """fkeyvec launched and read, and the board back at the menu. Two reads in
    a row must agree on every digit, so one misread digit cannot pass or fail
    the test."""
    board.link.push_file(programs("fkeyvec").read_bytes(), FKEYVEC, "sd")
    board.link.write_memory(FKEY_VECTOR, bytes(2))
    board.link.launch(FKEYVEC, "sd")
    try:
        seen: list = []

        def steady(read) -> bool:
            shown = _shown(read)
            seen.append(shown)
            return shown is not None and len(seen) > 1 and seen[-2] == shown

        read = screen.wait(steady, LAUNCH_S, what="fkeyvec's vector and KERNAL bytes")
        save_golden(read.rows(), artifacts / f"{name}.screen.txt", (f"% {read.source} read",))
        if read.frame is not None:
            save_strip([read.frame], artifacts / f"{name}.png", columns=1, scale=1.0)
        return _shown(read)
    finally:
        board.reset()
        board.wait_for_menu()


@pytest.mark.parametrize("kernal, fkeys", [
    pytest.param(JIFFYDOS, JIFFYDOS_FKEYS, id="jiffydos", marks=pytest.mark.needs_asset(JIFFYDOS)),
    pytest.param(JAFFYDOS, JAFFYDOS_FKEYS, id="jaffydos", marks=pytest.mark.needs_asset(JAFFYDOS)),
])
@pytest.mark.duration(2)
def test_the_launch_points_the_fkey_vector_at_the_kernal_s_handler(kernal, fkeys, at_menu, sd_card, screen, keys,
                                                                   menu, programs, assets, artifacts):
    board = at_menu
    image = assets.read(kernal)
    path = f"{FIXTURE_ROOT}/{kernal}"
    board.link.push_file(image, path, "sd")
    settings = Settings(screen, keys, log=print)
    with settings.kernal_file(menu, "SD:" + path), settings.special_io(KERNAL_REPLACE):
        vector, f7f5, fa00 = _launch(board, screen, programs, artifacts, kernal.rsplit(".", 1)[0])
    assert (f7f5, fa00) == (image[F7F5], image[FA00]), (
        f"the KERNAL had ${f7f5:02X} at $F7F5 and ${fa00:02X} at $FA00, not {kernal}'s ${image[F7F5]:02X} and "
        f"${image[FA00]:02X}: Kernal Replace did not serve it")
    assert vector == fkeys, f"on {kernal} the loader left the F-key vector at ${vector:04X}, not ${fkeys:04X}"


@pytest.mark.needs("kernal:stock")
@pytest.mark.duration(1)
def test_the_launch_leaves_the_fkey_vector_alone_on_a_stock_kernal(at_menu, sd_card, screen, keys, programs,
                                                                   artifacts):
    board = at_menu
    with Settings(screen, keys, log=print).special_io("None"):
        vector, f7f5, fa00 = _launch(board, screen, programs, artifacts, "stock")
    assert f7f5 != JIFFYDOS_MARK and fa00 != JAFFYDOS_MARK, (
        f"the machine's own KERNAL has ${f7f5:02X} at $F7F5 and ${fa00:02X} at $FA00: a JiffyDOS or JaffyDOS mark, "
        "though the station says stock")
    assert vector not in (JIFFYDOS_FKEYS, JAFFYDOS_FKEYS), (
        f"on a stock KERNAL the loader set the F-key vector to ${vector:04X}, over the tape timing bytes")
