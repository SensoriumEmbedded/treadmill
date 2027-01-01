"""The suite's C64 programs and cartridges assemble (when ACME is reachable)."""

import hashlib
import os
from pathlib import Path

import pytest

from treadmill import asid
from treadmill.programs.build import (
    CARTRIDGES, CRT_EASYFLASH, CRT_SIGNATURE, PAYLOADS, PROGRAMS, AssembleError, assemble, crt_image, find_acme,
)


def _acme() -> Path | None:
    primary = os.environ.get("TREADMILL_FW_REPO")
    return find_acme(Path(primary) if primary else None)


@pytest.mark.skipif(_acme() is None, reason="no ACME: set TREADMILL_ACME or TREADMILL_FW_REPO")
def test_programs_assemble(tmp_path: Path):
    for name in PROGRAMS:
        prg = assemble(name, tmp_path, acme=_acme())
        data = prg.read_bytes()
        assert data[:2] == b"\x01\x08" and 50 < len(data) < 2048, name    # reustream carries its result page
    ug, lu = (tmp_path / "allcodes_ug0.prg").read_bytes(), (tmp_path / "allcodes_lu0.prg").read_bytes()
    assert ug != lu and len(ug) == len(lu)                     # only the $D018 value differs
    assert len((tmp_path / "allcodes_lu1.prg").read_bytes()) < len(lu)   # page 1 has a shorter table


@pytest.mark.skipif(_acme() is None, reason="no ACME: set TREADMILL_ACME or TREADMILL_FW_REPO")
def test_cartridges_assemble_to_crt_files(tmp_path: Path):
    for name, cart in CARTRIDGES.items():
        loads = cart.loads
        crt = assemble(name, tmp_path, acme=_acme())
        data = crt.read_bytes()
        assert crt.suffix == ".crt" and len(data) == 0x40 + len(loads) * (0x10 + cart.chip_size), name
        if cart.signature != CRT_SIGNATURE:
            continue                                                         # a C128 function ROM: its own test
        if loads[0] == 0x8000:
            assert data[0x50 + 4:0x50 + 9] == b"\xc3\xc2\xcd80", name         # CBM80: the KERNAL starts it
        else:                                                                # Ultimax: the reset vector does
            assert data[-4:-2] == loads[0].to_bytes(2, "little"), name
    vicrom = (tmp_path / "vicrom.crt").read_bytes()
    assert vicrom[0x18:0x1A] == bytes([1, 0]) and vicrom[0x50 + 0x1000:0x50 + 0x1008] != bytes(8), \
        "EXROM high, GAME low (8K-Hi), and a charset at $F000, where the VIC sees ROMH"
    high = (tmp_path / "vicrom-high.crt").read_bytes()[0x50:]
    assert high[0x1000:0x1800] == vicrom[0x50 + 0x1000:0x50 + 0x1800], "the same charset"
    assert high[0x1800:0x1BE8] == bytes(i & 0xFF for i in range(1000)), "the screen matrix at $F800 ($3800)"
    assert high[0x1BF8:0x1C00] == bytes(range(240, 248)) and all(high[0x1C00:0x1E00]), "eight sprites at $FC00"
    assert bytes([0xA9, 0xEC, 0x8D, 0x18, 0xD0]) in high, "lda #$ec, sta $d018: screen $3800, charset $3000"
    for name in ("vicrom-cpu", "vicrom-high"):
        romh = (tmp_path / f"{name}.crt").read_bytes()[0x50:]
        assert 0x0C00 <= int.from_bytes(romh[-2:], "little") < 0x0F00, "the frame interrupt's handler is in RAM"
        page = romh.find(bytes(range(256)))
        assert page > 0 and page % 256 == 0 and romh[page + 256:page + 512] == bytes(i ^ 0xFF for i in range(256))
    data = (tmp_path / "idread.crt").read_bytes()
    roml, romh, roml1 = data[0x50:0x2050], data[0x2060:0x4060], data[0x4070:]
    assert roml[0x100:0x200] == bytes(range(256)) and roml[0x200:0x300] == bytes(i ^ 0xFF for i in range(256))
    assert romh[-4:-2] == bytes([0x00, 0xE0])                                       # Ultimax reset into ROMH
    assert roml[2:4] == bytes([0xBC, 0xFE])          # RESTORE returns through the KERNAL's NMI exit, counters kept
    assert data[0x4060 + 10:0x4060 + 12] == bytes([0, 1]), "the third chip is bank 1"
    assert roml1[:0x11] == roml[:0x11], "a reset finds the same entry in either bank, which selects bank 0"
    assert roml[9:14] == bytes([0xA9, 0x00, 0x8D, 0x00, 0xDE])                     # lda #0, sta $DE00
    assert roml1[0x100:0x200] == bytes(i ^ 0xC0 for i in range(256))
    assert roml1[0x200:0x300] == bytes(i ^ 0x3F for i in range(256))


@pytest.mark.skipif(_acme() is None, reason="no ACME: set TREADMILL_ACME or TREADMILL_FW_REPO")
def test_payloads_assemble_raw_at_their_origin(tmp_path: Path):
    assert PAYLOADS["tputecho"][2] == 0xC000 and PAYLOADS["asidlog"][2] == asid.LOGGER
    tput = assemble("tputecho", tmp_path, acme=_acme()).read_bytes()
    assert tput[:2] == bytes([0xA2, 0x00]) and len(tput) < 0x0400          # ldx #0, no load address
    assert bytes([0xFE, 0xFD, 0xFC, 0xFB]) in tput
    log = assemble("asidlog", tmp_path, acme=_acme(), extra={"RESUME": 0x1A2B}).read_bytes()
    assert log[:3] == bytes(3)                                              # the pair count starts at 0
    assert log[3:9] == asid.PLAYER_IRQ_HEAD                                 # the entry makes the player's reads
    assert log[9:12] == bytes([0x8E, 0x00, asid.LOG >> 8])                  # stx LOG
    assert log[-3:] == bytes([0x4C, 0x2B, 0x1A])                            # jmp RESUME
    with pytest.raises(AssembleError, match="RESUME"):
        assemble("asidlog", tmp_path, acme=_acme())


@pytest.mark.skipif(_acme() is None, reason="no ACME: set TREADMILL_ACME or TREADMILL_FW_REPO")
def test_the_register_loops_count_against_the_values_written(tmp_path: Path):
    from treadmill.probes import regread
    for name, page, written in (("reureadback_hammer", 0xDF, [0xA5, 0x3C, 0xC3, 0x5A, 0x01, 0x96, 0x69]),
                                ("reureadback_swift", 0xDE, [0xAA, 0x55])):
        code = assemble(name, tmp_path, acme=_acme()).read_bytes()
        assert bytes(written) in code, name
        assert bytes([0x9D, 0x02, page, 0x95, 0xF7]) in code, f"{name}: sta reg,x / sta expect,x: right is as written"
        assert bytes([0xBD, 0x02, page, 0x95, 0xF7]) not in code, f"{name}: lda reg,x / sta expect,x: a read-back"
        first = regread.FIRST.to_bytes(2, "little")
        assert bytes([0xBD, 0x02, page, 0x9D]) + first in code, f"{name}: the first read-back kept for the record"
        for k in range(len(written)):
            assert bytes([0xAD, 0x02 + k, page, 0xC5, 0xF7 + k, 0xD0]) in code, f"{name}: lda abs / cmp zp / bne"


@pytest.mark.skipif(_acme() is None, reason="no ACME: set TREADMILL_ACME or TREADMILL_FW_REPO")
def test_menuread_enters_where_the_probe_points_the_interrupt(tmp_path: Path):
    from treadmill.probes import regread
    assert PAYLOADS["menuread"][2] == regread.MENU_ORIGIN
    code = assemble("menuread", tmp_path, acme=_acme()).read_bytes()
    entry = regread.MENU_ENTRY - regread.MENU_ORIGIN
    assert code[:entry] == bytes(entry), "the counters, the length, ready and the copy start at 0"
    assert code[entry:entry + 2] == bytes([0x78, 0xD8])                    # sei, cld
    assert regread.MENU_READY - regread.MENU_ORIGIN == 9 and regread.MAX_COPY == 62
    assert bytes([0xA9, 0x03, 0x8D, 0x17, 0xDE]) in code                    # lda #3, sta $DE17: its only IO1 write
    io1_stores = [code[i + 1] for i in range(len(code) - 2) if code[i] == 0x8D and code[i + 2] == 0xDE]
    assert io1_stores == [0x17, 0x17], "sta $DExx: the select, on the first pass and in the loop"


@pytest.mark.skipif(_acme() is None, reason="no ACME: set TREADMILL_ACME or TREADMILL_FW_REPO")
def test_the_reset_loops_are_the_programs_the_recorded_rings_came_from(tmp_path: Path):
    # fixtures/resetring was recorded out of these bytes: a change here is another program.
    recorded = {
        "rstloop_brk": "0638063aede2835bc42e5511a3f162a33bc16bb2a15ffb47ac557b5327d34c7e",
        "rstloop_brk_kernal": "209773bf1eee7fa00a56e27ce3e9d0d99172216648dcf47e6b07ac32d59b281e",
        "rstloop_jmp": "a7598f01ff97cd76ef29c9a81872c9213bb2feff17e56533939875438bd25c83",
        "rstloop_irq": "67234c51a3e86296f326b5d1c30bc90504f7d2ad91b1177e706d2722d535ad9e",
        "rstloop_nmi": "afb63938f66a5b3d63e5d9c08431e9de64321dbc96831c685ea2ce34fcf83f29",
    }
    for name, digest in recorded.items():
        data = assemble(name, tmp_path, acme=_acme()).read_bytes()
        assert hashlib.sha256(data).hexdigest() == digest, name
    brk = (tmp_path / "rstloop_brk.prg").read_bytes()
    assert bytes([0xA9, 0x35, 0x85, 0x01, 0x00, 0xEA, 0x40]) in brk, "KERNAL out, then BRK, its skipped byte, RTI"


def test_crt_image_lays_out_the_header_and_chips():
    rom = bytes(range(256)) * 64
    data = crt_image(rom, "NAME", CRT_EASYFLASH, (0x8000, 0xA000), (1, 0))
    assert data[:16] == b"C64 CARTRIDGE   " and data[0x10:0x14] == bytes([0, 0, 0, 0x40])
    assert data[0x14:0x16] == bytes([1, 0]) and data[0x16:0x18] == bytes([0, 0x20])   # version 1.0, EasyFlash
    assert (data[0x18], data[0x19]) == (1, 0)                                         # EXROM, GAME as given
    assert data[0x20:0x40] == b"NAME" + bytes(28)
    assert data[0x40:0x50] == b"CHIP" + bytes([0, 0, 0x20, 0x10, 0, 0, 0, 0, 0x80, 0, 0x20, 0])
    assert data[0x50:0x2050] == rom[:0x2000]
    assert data[0x2050:0x2060] == b"CHIP" + bytes([0, 0, 0x20, 0x10, 0, 0, 0, 0, 0xA0, 0, 0x20, 0])
    assert data[0x2060:] == rom[0x2000:]
    with pytest.raises(AssembleError):
        crt_image(rom[:100], "SHORT", CRT_EASYFLASH, (0x8000,), (0, 1))
    banked = crt_image(rom, "NAME", CRT_EASYFLASH, (0x8000, 0x8000), (1, 0), (0, 5))
    assert banked[0x2050 + 10:0x2050 + 14] == bytes([0, 5, 0x80, 0])                  # bank 5, at $8000
    with pytest.raises(AssembleError):
        crt_image(rom, "NAME", CRT_EASYFLASH, (0x8000, 0x8000), (1, 0), (0,))


def test_sparse_layout_covers_every_code_with_blank_neighbors():
    from treadmill.programs.build import sparse_pages
    seen = []
    for cells, codes in sparse_pages():
        seen += codes
        for cell in cells:
            r, c = divmod(cell, 40)
            assert r % 2 == 1 and c % 2 == 1 and 1 <= r <= 23 and 1 <= c <= 37
    assert sorted(seen) == list(range(256))


def test_unknown_program_is_refused(tmp_path: Path):
    with pytest.raises(AssembleError):
        assemble("nope", tmp_path, acme=Path("acme"))


@pytest.mark.skipif(_acme() is None, reason="no ACME: set TREADMILL_ACME or TREADMILL_FW_REPO")
def test_easyflash_images_stamp_every_bank_and_go_to_minimalboot(tmp_path: Path):
    from treadmill.programs.easyflash import IMAGES, STAMP_PAGES, stamp_page, with_stamped_banks
    for image, defines in IMAGES.items():
        crt = with_stamped_banks(assemble("efbanks", tmp_path, acme=_acme(), extra=defines).read_bytes(),
                                 defines["LAST"])
        assert crt[0x16:0x18] == bytes([0, CRT_EASYFLASH]) and len(crt) == 0x40 + 2 * (defines["LAST"] + 1) * 0x2010
        chips = [crt[at:at + 0x2010] for at in range(0x40, len(crt), 0x2010)]
        for n, chip in enumerate(chips):
            bank, half = divmod(n, 2)
            load = 0xA000 if half else 0x8000
            assert chip[:4] == b"CHIP" and chip[10:14] == bank.to_bytes(2, "big") + load.to_bytes(2, "big")
            for at in STAMP_PAGES:
                assert chip[0x10 + at:0x10 + at + 256] == stamp_page(bank, half), (image, bank, half, hex(at))
        roml, romh = chips[0][0x10:], chips[1][0x10:]
        assert roml[4:9] == b"\xc3\xc2\xcd80" and romh[-4:-2] == bytes([0x00, 0xE0])   # CBM80; Ultimax reset into ROMH
        assert defines["LAST"] >= 64, "a bank at 64 or above is what sends an EasyFlash image to MinimalBoot"
    assert stamp_page(5, 1)[:4] == bytes([5, 1, 5 ^ 0x5A, 3 ^ 5 ^ 0xFF])
    with pytest.raises(AssembleError):           # bit 7 only folds back under a 2 MB image's $7F mask
        assemble("efbanks", tmp_path, acme=_acme(), extra={"LAST": 255, "LOOPFROM": 128, "ALIAS": 1})


def _chips(crt: bytes) -> list[tuple[int, int, bytes]]:
    """A .crt's CHIP packets as (bank, load address, ROM)."""
    chips, at = [], 0x40
    while crt[at:at + 4] == b"CHIP":
        size = int.from_bytes(crt[at + 4:at + 8], "big")
        chips.append((int.from_bytes(crt[at + 10:at + 12], "big"), int.from_bytes(crt[at + 12:at + 14], "big"),
                      crt[at + 16:at + size]))
        at += size
    return chips


@pytest.mark.skipif(_acme() is None, reason="no ACME: set TREADMILL_ACME or TREADMILL_FW_REPO")
def test_c128_cartridges_are_function_roms_in_the_layouts_the_firmware_takes_and_refuses(tmp_path: Path):
    def text(rom: bytes, at: int) -> str:            # PETSCII letters as the screen shows them
        return rom[at:rom.index(0, at)].decode("ascii").lower()

    crt = assemble("c128cart", tmp_path, acme=_acme()).read_bytes()
    assert crt[:16] == b"C128 CARTRIDGE  " and crt[0x16:0x18] == bytes(2)       # generic hardware
    (bank_l, load_l, roml), (bank_h, load_h, romh) = _chips(crt)
    assert (bank_l, load_l, len(roml), bank_h, load_h, len(romh)) == (0, 0x8000, 0x4000, 0, 0xC000, 0x4000)
    assert roml[0] == 0x4C and roml[6] == 2 and roml[7:10] == b"CBM"   # cold start; ID 2, PHOENIX's; POLL's "CBM"
    assert romh[7:10] != b"CBM"                                        # one function ROM, not a second at $C000
    assert text(roml, 0x3000) + text(romh, 0x3000) == "treadmill c128 roml 16k romh 16k"
    assert "8k?" in text(roml, 0x1000) and "8k?" in text(romh, 0x1000)  # what an 8 KB mask would serve instead
    refused = assemble("c128cart-a000", tmp_path, acme=_acme()).read_bytes()
    assert refused[:16] == crt[:16]
    assert [(load, len(rom)) for _, load, rom in _chips(refused)] == [(0x8000, 0x2000), (0xA000, 0x2000)]
    assert crt_image(bytes(0x2000), "X", 0, (0x8000,), (0, 1))[:16] == b"C64 CARTRIDGE   "


def test_easyflash_names_the_wrong_page():
    from treadmill.programs.easyflash import describe_page
    assert describe_page(37, 0xBE) == "bank 37 ROMH page $1E00"
    assert describe_page(200, 0x90) == "bank 200 ROML page $1000"
    assert describe_page(5, 0xD0) == "bank 5 ROML page $1000, selected with bit 7 set"   # $90 | $40
    assert describe_page(9, 0xFE) == "bank 9 ROMH page $1E00, selected with bit 7 set"
