"""The EasyFlash images of the bank test: efbanks.a assembled as bank 0, and
every other bank made here with the same two stamped pages, so a 2 MB or
4 MB image needs no asset."""

from __future__ import annotations

from treadmill.programs.build import CHIP_SIZE, chip_packet

ROML, ROMH = 0x8000, 0xA000           # the CHIP load addresses of an EasyFlash bank's two halves
STAMP_PAGES = (0x1000, 0x1E00)        # efbanks.a's PAGE_A and PAGE_B, as offsets in a half
STAMP_XOR = 0x5A
# efbanks.a's defines per image: its highest bank, the bank passes after the first start at, and whether
# each bank is selected again with bit 7 set, which a 2 MB image's $7F mask folds back.
IMAGES = {
    "ef2mb": {"LAST": 127, "LOOPFROM": 0, "ALIAS": 1},
    "ef4mb": {"LAST": 255, "LOOPFROM": 128, "ALIAS": 0},
}
# efbanks.a's top row: (first cell, digits) for the passes, the wrong pages, the last wrong page's bank and
# page byte, and the bytes of its loop found changed in RAM.
SHOW_FIELDS = ((0, 4), (5, 6), (12, 4), (17, 4))


def stamp_page(bank: int, half: int) -> bytes:
    """A stamped page of ``bank``'s ROML (``half`` 0) or ROMH (1): the bank,
    the half and the bank XOR $5A, then i XOR the bank, XOR $FF in ROMH."""
    flip = 0xFF if half else 0x00
    return bytes([bank, half, bank ^ STAMP_XOR]) + bytes(i ^ bank ^ flip for i in range(3, 256))


def stamped_half(bank: int, half: int) -> bytes:
    """An 8K half: erased ($FF) but for its two stamped pages."""
    chip = bytearray(b"\xff" * CHIP_SIZE)
    page = stamp_page(bank, half)
    for at in STAMP_PAGES:
        chip[at:at + 256] = page
    return bytes(chip)


def with_stamped_banks(crt: bytes, last: int) -> bytes:
    """efbanks.a's .crt (bank 0) with banks 1 to ``last`` added, ROML then
    ROMH, each half stamped."""
    return crt + b"".join(chip_packet(bank, load, stamped_half(bank, half))
                          for bank in range(1, last + 1) for half, load in ((0, ROML), (1, ROMH)))


def describe_page(bank: int, code: int) -> str:
    """efbanks.a's last wrong page in words: ``code`` is the page's high byte
    as the loop reads it ($90 or $9E in ROML, $B0 or $BE in ROMH), plus $40
    when the bank was selected with bit 7 set."""
    half = "ROMH" if code & 0x20 else "ROML"
    page = STAMP_PAGES[0] if code & 0x0F == 0 else STAMP_PAGES[1]
    alias = ", selected with bit 7 set" if code & 0x40 else ""
    return f"bank {bank} {half} page ${page:04X}{alias}"
