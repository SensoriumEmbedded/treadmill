"""Test 15: a C128 cartridge laid out to the CRT spec (PR #59) starts in 128
mode, GO64 after it gives a clean C64, and a layout the C128 has no place for
is refused with the menu left standing.

c128cart.a is a function ROM, 16 KB at $8000 and 16 KB at $C000 in a "C128
CARTRIDGE" .crt. Its ID 2 has BASIC 7.0's PHOENIX call it once the banner is
up, and it prints one line whose halves come from the upper 8 KB of ROML and
of ROMH. BASIC prints on the screen the 40/80 key chose at reset, and the
line is read off the VIC's picture, so the key must be up. The refused image
is the same ROML as a C64 16 KB cartridge lays it out, 8 KB at $8000 and
$A000. A release build says why it refused only to the C64: the remote
launch's direct start fails quietly, and the menu's own try shows the
message and waits for a key (AnyKeyErrMsgWait) before it lists again."""

import hashlib

import pytest

from treadmill.c64.menu import LEGEND_ROW1
from treadmill.c64.screen import C128_RESET, RESET_VECTOR
from treadmill.fixtures.sdcard import FixtureFile, provision
from treadmill.observe.capture import save_strip
from treadmill.observe.golden import save_golden
from treadmill.session import keys_for

pytestmark = [pytest.mark.needs("c128")]

# BASIC's screens use the upper case and graphics set, so they read in capitals.
LINE = "TREADMILL C128 ROML 16K ROMH 16K"     # c128cart.a's line; "8K?" in it is a half served under an 8 KB mask
SURE = "ARE YOU SURE?"                        # GO64's question
C64_BANNER, C64_BANNER_ROW = "COMMODORE 64 BASIC V2", 1
C64_RESET = 0xFCE2                            # the C64 KERNAL's reset entry
REFUSED = "c128 chip layout unsupported"      # C128Crt.h, on the menu's screen
START_S = 20.0         # the launch, through the C128's reset and BASIC's cold start, to the cart's line
GO64_S = 15.0          # GO64 confirmed, to the C64 banner
REFUSED_S = 20.0       # the direct start failing, to the menu's own try showing why


def _on_card(board, sd_card, programs, name: str) -> str:
    """``name`` posted under the card's C128 folder, its hash in the file
    name: provision compares sizes, and a changed image keeps its size."""
    crt = programs(name).read_bytes()
    file_name = f"{name}-{hashlib.sha256(crt).hexdigest()[:8]}.crt"
    directory = f"{sd_card}/c128/{name}"
    provision(board.link, [FixtureFile(file_name, crt)], directory=directory, log=print)
    return f"{directory}/{file_name}"


def _save_screen(read, artifacts, name: str) -> None:
    save_golden(read.rows(), artifacts / f"{name}.screen.txt", (f"% {read.source} read",))
    if read.frame is not None:
        save_strip([read.frame], artifacts / f"{name}.png", columns=1, scale=1.0)


def _reset_vector(board) -> int | None:
    """$FFFC as the C128 maps it now, by DMA, or None where DMA is not allowed."""
    if not board.dma_allowed():
        return None
    return int.from_bytes(board.link.read_memory(RESET_VECTOR, 2), "little")


def _start(board, screen, artifacts, path: str):
    board.link.launch(path, "sd")
    read = screen.wait_text(LINE, timeout=START_S)
    _save_screen(read, artifacts, "128-mode")
    vector = _reset_vector(board)
    assert vector in (None, C128_RESET), f"the cart's line is up but $FFFC reads ${vector:04X}, not 128 mode's"
    return read


@pytest.mark.duration(1)
def test_c128_cartridge_starts_in_128_mode(at_menu, screen, programs, sd_card, artifacts):
    board = at_menu
    path = _on_card(board, sd_card, programs, "c128cart")
    try:
        _start(board, screen, artifacts, path)
    finally:
        board.reset()
        board.wait_for_menu()


@pytest.mark.duration(1)
def test_go64_after_the_cartridge_gives_a_clean_c64(at_menu, screen, keys, programs, sd_card, artifacts):
    """The cart deasserts GAME and EXROM at launch (PR #59), so GO64 finds no
    cartridge and the C64 KERNAL boots to BASIC."""
    board = at_menu
    path = _on_card(board, sd_card, programs, "c128cart")
    try:
        _start(board, screen, artifacts, path)
        keys.press(b"GO64\r")
        screen.wait_text(SURE, timeout=GO64_S)
        keys.press(b"Y\r")
        # By DMA where the TR+ allows it: the video reader is unproven on 64 mode's light blue on blue.
        read = screen.wait_text(C64_BANNER, row=C64_BANNER_ROW, timeout=GO64_S, exact=True)
        _save_screen(read, artifacts, "go64")
        vector = _reset_vector(board)
        assert vector in (None, C64_RESET), f"after GO64 $FFFC reads ${vector:04X}, not the C64 KERNAL's"
    finally:
        board.reset()
        board.wait_for_menu()


@pytest.mark.duration(1)
def test_a_c64_layout_in_a_c128_crt_is_refused(at_menu, screen, programs, sd_card, artifacts):
    """With no way to press a key, a reset takes the board back instead."""
    board = at_menu
    path = _on_card(board, sd_card, programs, "c128cart-a000")
    try:
        board.link.launch(path, "sd")
        read = screen.wait(lambda s: REFUSED in "\n".join(s.rows()).lower(), REFUSED_S, what=repr(REFUSED))
        _save_screen(read, artifacts, "refused")
        board.link.ping()                     # not Busy: the refused image left nothing running
        press = keys_for(board)
        if press is None:
            board.reset()
            board.wait_for_menu()
        else:
            press.press(b" ")
        screen.wait_text(LEGEND_ROW1.strip(), row=23, timeout=REFUSED_S)
    finally:
        board.ensure_menu()
