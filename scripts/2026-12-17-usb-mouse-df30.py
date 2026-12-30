"""2026-12-17: does the USB mouse answer at $DF30, and at its older bases,
under each Special IO that carries it, and does the divider setting stick?

    treadmill exec --station <id> --fw ref=<ref> scripts/2026-12-17-usb-mouse-df30.py --json \\
        [-- --divider N | --read-divider] [--skip-regs]

Firmware: TeensyROM whose USB mouse answers at $DF30 and has the USB Mouse
Divider setting: on the Settings page's TeensyROM General screen, or, since
the User Interface settings got a screen of their own (TeensyROM ccb3a084),
on that one, reached with +.
Station: any TR with a screen and keys for the Settings driver. A TR+
running its main image reads the results back by DMA; a plain TR reads
the hex the PRG prints from video, and skips REU+USB Mouse/Disk (TR+ only).

A small PRG reads 35 IO addresses in a loop and keeps the last value of
each at $C000, counting passes at $C0FF: $DF30-$DF37 (the mouse's new
base), $DE00-$DE07 and $DF00-$DF07 (its older bases), $DF10-$DF12 and
$DE10-$DE12 (where the block device's ID is), $DF2F and $DF38 (either side
of $DF30) and $DE33-$DE35 (where the REU's IO1 page must not answer the
mouse). It is launched with Special IO None, USB Mouse, GeoRAM and
REU+USB Mouse/Disk in turn, and the block is read back by DMA once the pass
count moves. No mouse movement is wanted: with the mouse still, or none
plugged in, the registers read X 0, Y 0, buttons $80, "TRM", wheel 0 and
features $00. An address another device or nothing answers is not judged
by value (the C64 Ultimate's open bus is its own), only by not showing the
mouse's or the block device's ID.

``--divider N`` sets the USB mouse divider on whichever of those screens
has it (h/H on TeensyROM General, f/F on the + screen) and reads it back;
``--read-divider`` only reads it. Run one, power-cycle the machine, run the other to see the value
survive. Puts back Special IO and leaves the board at the menu.
``result`` holds each Special IO's reads and verdicts, and the divider.
"""

import argparse
import time

from treadmill.c64.settings import Settings

ADDRESSES = ([0xDF30 + i for i in range(8)] + [0xDE00 + i for i in range(8)] + [0xDF00 + i for i in range(8)]
             + [0xDF10, 0xDF11, 0xDF12, 0xDE10, 0xDE11, 0xDE12, 0xDF2F, 0xDF38, 0xDE33, 0xDE34, 0xDE35])
N = len(ADDRESSES)
RESULTS = 0xC000
PASSES = RESULTS + N
CODE = 0x080D
TABLE = CODE + 77
SCREEN_ROW0, PER_ROW = 2, 8          # the block's hex on screen: 8 bytes a row from row 2
HEX_CODES = bytes(range(0x30, 0x3A)) + bytes(range(0x01, 0x07))   # screen codes for 0-9, A-F
MOUSE_IDLE = bytes([0x00, 0x00, 0x80]) + b"TRM" + bytes([0x00, 0x00])
TRM, TRB = b"TRM", b"TRB"
REMOTE = "/treadmill/mousedf30.prg"
DIVIDER_LABEL = "USB Mouse Divider:"
UI_PAGE = b"+"                      # the User Interface/Other screen; firmware before it takes no notice of the key
UI_TITLE, TR_TITLE = "User Interface/Other", "TeensyROM General"     # on row 2
DIVIDER_UP = {TR_TITLE: 0x48, UI_TITLE: 0x46}                        # PETSCII 'h' and 'f'
SETTLE_S = 15.0


def screen_at(i: int) -> int:
    return 0x0400 + 40 * (SCREEN_ROW0 + i // PER_ROW) + 3 * (i % PER_ROW)


def prg() -> bytes:
    """Reads the block into $C000 (the pass count after it) and prints it all
    as hex on the screen, so a plain TR, with no DMA, reads it from video."""
    stub = bytes([0x0B, 0x08, 0x0A, 0x00, 0x9E]) + b"2061" + bytes([0x00, 0x00, 0x00])
    tablo, tabhi = TABLE, TABLE + N
    poslo, poshi = TABLE + 2 * N, TABLE + 3 * N + 1
    hexes = TABLE + 4 * N + 2
    loop = CODE + 3

    def w(a: int) -> list[int]:
        return [a & 0xFF, a >> 8]

    code = bytes([
        0x20, *w(0xE544),               #       JSR $E544      clear the screen
        0xA2, 0x00,                     # loop: LDX #0
        0xBD, *w(tablo),                # nxt:  LDA tablo,X
        0x85, 0xFB,                     #       STA $FB
        0xBD, *w(tabhi),                #       LDA tabhi,X
        0x85, 0xFC,                     #       STA $FC
        0xA0, 0x00,                     #       LDY #0
        0xB1, 0xFB,                     #       LDA ($FB),Y    (Y=0: no dummy read)
        0x9D, *w(RESULTS),              #       STA $C000,X
        0xE8,                           #       INX
        0xE0, N,                        #       CPX #N
        0xD0, 0xEA,                     #       BNE nxt
        0xEE, *w(PASSES),               #       INC passes
        0xA2, 0x00,                     #       LDX #0
        0xBD, *w(poslo),                # rend: LDA poslo,X
        0x85, 0xFD,                     #       STA $FD
        0xBD, *w(poshi),                #       LDA poshi,X
        0x85, 0xFE,                     #       STA $FE
        0xBD, *w(RESULTS),              #       LDA $C000,X
        0x48,                           #       PHA
        0x4A, 0x4A, 0x4A, 0x4A,         #       LSR x4
        0xA8,                           #       TAY
        0xB9, *w(hexes),                #       LDA hex,Y
        0xA0, 0x00,                     #       LDY #0
        0x91, 0xFD,                     #       STA ($FD),Y
        0x68,                           #       PLA
        0x29, 0x0F,                     #       AND #$0F
        0xA8,                           #       TAY
        0xB9, *w(hexes),                #       LDA hex,Y
        0xA0, 0x01,                     #       LDY #1
        0x91, 0xFD,                     #       STA ($FD),Y
        0xE8,                           #       INX
        0xE0, N + 1,                    #       CPX #N+1
        0xD0, 0xD6,                     #       BNE rend
        0x4C, *w(loop),                 #       JMP loop
    ])
    assert len(code) == TABLE - CODE
    table = (bytes(a & 0xFF for a in ADDRESSES) + bytes(a >> 8 for a in ADDRESSES)
             + bytes(screen_at(i) & 0xFF for i in range(N + 1)) + bytes(screen_at(i) >> 8 for i in range(N + 1))
             + HEX_CODES)
    return bytes([0x01, 0x08]) + stub + code + table


def parse_screen(rows: list[str]) -> bytes | None:
    """The block as the PRG printed it, or None while a cell does not read as hex."""
    out = []
    for i in range(N):
        row, col = SCREEN_ROW0 + i // PER_ROW, 3 * (i % PER_ROW)
        cell = rows[row][col:col + 2] if row < len(rows) else ""
        try:
            out.append(int(cell, 16))
        except ValueError:
            return None
        if len(cell) != 2:
            return None
    return bytes(out)


def read_block_video() -> bytes | None:
    """Two reads that parse and agree; the values do not move with the mouse still."""
    last, deadline = None, time.monotonic() + SETTLE_S
    while time.monotonic() < deadline:
        block = parse_screen(screen.read().rows())
        if block is not None and block == last:
            return block
        last = block
        time.sleep(0.5)
    rows = screen.read().rows()
    (artifacts / "unreadable.screen.txt").write_text("\n".join(rows) + "\n", encoding="utf-8")
    return None


def at(block: bytes, address: int, length: int = 1) -> bytes:
    i = ADDRESSES.index(address)
    return block[i:i + length]


def verdicts(io: str, block: bytes) -> dict:
    df30, de00, df00 = at(block, 0xDF30, 8), at(block, 0xDE00, 8), at(block, 0xDF00, 8)
    df10, de10 = at(block, 0xDF10, 3), at(block, 0xDE10, 3)
    de33 = at(block, 0xDE33, 3)
    checks = {}
    if io == "None":
        checks["no mouse at $DF30"] = df30[3:6] != TRM
        checks["no mouse at $DE00"] = de00[3:6] != TRM
        checks["no mouse at $DF00"] = df00[3:6] != TRM
        checks["no block device at $DF10"] = df10 != TRB
        checks["no block device at $DE10"] = de10 != TRB
    else:
        checks["mouse idle at $DF30"] = df30 == MOUSE_IDLE
        checks["no mouse alias at $DE33"] = de33 != TRM
    if io == "USB Mouse":
        checks["mouse idle at $DE00"] = de00 == MOUSE_IDLE
        checks["no mouse at $DF00"] = df00[3:6] != TRM
        checks["no block device at $DF10"] = df10 != TRB
        checks["no block device at $DE10"] = de10 != TRB
    elif io == "GeoRAM":
        checks["mouse idle at $DF00"] = df00 == MOUSE_IDLE
        checks["block device at $DF10"] = df10 == TRB
    elif io == "REU+USB Mouse/Disk":
        checks["mouse idle at $DE00"] = de00 == MOUSE_IDLE
        checks["block device at $DE10"] = de10 == TRB
        checks["REU unused $DF10-$DF12 read $FF"] = df10 == b"\xff\xff\xff"
        checks["REU unused $DF2F reads $FF"] = at(block, 0xDF2F) == b"\xff"
        checks["REU unused $DF38 reads $FF"] = at(block, 0xDF38) == b"\xff"
    return checks


def read_block(io: str) -> dict:
    board.ensure_menu()
    settings.set_special_io(io)
    link.launch(REMOTE, "sd")
    block = None
    if board.dma_allowed():
        first, deadline = None, time.monotonic() + SETTLE_S
        while time.monotonic() < deadline:
            time.sleep(1.0)
            count = link.read_memory(PASSES, 1, drain=0.5)[0]
            if first is None:
                first = count
            elif count != first:
                block = link.read_memory(RESULTS, N)
                break
    else:
        time.sleep(3.0)
        block = read_block_video()
    if block is None:
        board.reset()
        board.wait_for_menu()
        return {"special_io": io, "running": False, "checks": {}, "pass": False}
    board.reset()
    board.wait_for_menu()
    rows = {f"${a:04X}": f"{b:02X}" for a, b in zip(ADDRESSES, block)}
    checks = verdicts(io, block)
    row = {"special_io": io, "running": True, "reads": rows, "checks": checks, "pass": all(checks.values())}
    log(f"[{io}] $DF30 {at(block, 0xDF30, 8).hex(' ')} | $DE00 {at(block, 0xDE00, 8).hex(' ')} | "
        f"$DF00 {at(block, 0xDF00, 8).hex(' ')} | $DF10 {at(block, 0xDF10, 3).hex(' ')} | "
        f"$DE10 {at(block, 0xDE10, 3).hex(' ')} | $DF2F {at(block, 0xDF2F).hex()} $DF38 {at(block, 0xDF38).hex()} | "
        f"$DE33 {at(block, 0xDE33, 3).hex(' ')}")
    for name, ok in checks.items():
        log(f"[{io}]   {'pass' if ok else 'FAIL'}  {name}")
    return row


def divider_shown() -> int:
    """The divider once two reads in a row show the same number: a screen
    prints its labels before its values, and the + screen is drawn while this waits."""
    last: list[str | None] = [None]

    def number(rows: list[str]) -> str | None:
        shown = next((row.split(DIVIDER_LABEL, 1)[1].split()[:1] for row in rows if DIVIDER_LABEL in row), None)
        return shown[0] if shown and shown[0].isdigit() else None

    def settled(read) -> bool:
        now = number(read.rows())
        agreed = now is not None and now == last[0]
        last[0] = now
        return agreed

    read = screen.wait(settled, settings.timeout, exact=True, what="the USB Mouse Divider row")
    return int(number(read.rows()))


def divider_screen() -> str:
    """The title of the screen the divider's row is on, that row being drawn."""
    read = screen.wait(lambda r: any(t in r.rows()[2] for t in DIVIDER_UP), settings.timeout, exact=True,
                       what="the Settings screen's title")
    return next(t for t in DIVIDER_UP if t in read.rows()[2])


def divider(want: int | None) -> dict:
    board.ensure_menu()
    settings.open()
    try:
        keys.press(UI_PAGE)
        was = divider_shown()
        up = DIVIDER_UP[divider_screen()]
        now = was
        if want is not None:
            for _ in range(31):
                if now == want:
                    break
                keys.press(bytes([up]))
                before = now
                screen.wait(lambda r: any(DIVIDER_LABEL in row and row.split(DIVIDER_LABEL, 1)[1].split()[:1] != [str(before)]
                                          for row in r.rows()), settings.timeout, exact=True,
                            what=f"the divider to move on from {before}")
                now = divider_shown()
        log(f"[divider] {was} -> {now}")
        return {"was": was, "now": now, "pass": want is None or now == want}
    finally:
        settings.close()


parser = argparse.ArgumentParser()
parser.add_argument("--divider", type=int, help="set the USB mouse divider (1-31) and read it back")
parser.add_argument("--read-divider", action="store_true", help="only read the USB mouse divider")
parser.add_argument("--skip-regs", action="store_true", help="leave out the register reads")
opts = parser.parse_args()
if opts.divider is not None and not 1 <= opts.divider <= 31:
    raise SystemExit("--divider is 1 to 31")
settings = Settings(screen, keys, log=log)
result = {}
if not opts.skip_regs:
    link.push_file(prg(), REMOTE, "sd")
    board.ensure_menu()
    original = settings.special_io_now()
    handlers = ("None", "USB Mouse", "GeoRAM") + (("REU+USB Mouse/Disk",) if board.dma_allowed() else ())
    try:
        result["special_io"] = [read_block(io) for io in handlers]
    finally:
        board.ensure_menu()
        settings.set_special_io(original)
if opts.divider is not None or opts.read_divider:
    result["divider"] = divider(opts.divider)
result["pass"] = all(r["pass"] for r in result.get("special_io", [])) and result.get("divider", {}).get("pass", True)
