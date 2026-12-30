"""The fake board's menu: the Teensy Mem tree as firmware 0.9 lists it, with
Minesweeper's USB Mouse handler from 239cb5f0 (transcribed from
``Source/Teensy/MainMenuItems.h``), the card's files from
the fake's store, and ``MainMenu.asm``'s key handling in miniature, rendered
into the fake's screen RAM through the layout the goldens use.

``python -m selftest.fake_menu <folder>`` writes the Teensy Mem goldens
from the tree, for ``tests/golden/menu``.
"""

from __future__ import annotations

import math
import sys
import time
from pathlib import Path

from treadmill.c64.keys import (
    CRSR_DOWN, CRSR_LEFT, CRSR_RIGHT, CRSR_UP, F1, F3, F5, F6, F8, HOME, RETURN, SPACE, UP_ARROW,
)
from treadmill.c64.menu import (
    ANY_ROW, EMPTY, FIRST_ITEM_ROW, ITEMS_PER_PAGE, MARK_DIR, MARK_NONE, MARK_UNKNOWN, SCREEN_COLUMNS, UP_DIR,
    Entry, mark_for, path_row, render_listing, shown_name, shown_path,
)
from treadmill.c64.screen import REVERSE_VIDEO, SCREEN_BYTES, SCREEN_RAM_DEFAULT, codes_for_text
from treadmill.c64.settings import (
    CONFIRM_UNINSTALL, KERNAL_FILE_LABEL, KERNAL_FILE_SET, MULTI_IO_ROWS, REU_FILE_LABEL, REU_SIZE_LABEL, REU_SIZES,
    SPECIAL_IO, SPECIAL_IO_LABEL, UNINSTALL_KEY,
    WAITING, YES_KEY,
)
from treadmill.observe.golden import save_golden

_UP = Entry(UP_DIR, MARK_DIR)
ROOT = [Entry(name, MARK_DIR) for name in (
    "/Games", "/MIDI + ASID", "/Featured SIDs", "/SID Cover Tunes", "/Pictures", "/Multimedia",
    "/Test+Diags", "/Utilities", "/Text + PETSCII + Docs", "/TeensyROM Specific",
)]
GAMES = [
    _UP,
    Entry("Retromate Internet Chess v1.04", "Prg", True),
    Entry("Beach Head II         256k MC", "Crt"),
    Entry("Dig Dug", "16k"),
    Entry("Donkey Kong", "16k"),
    Entry("Gorf!", "Crt"),
    Entry("Joust!", "Prg"),
    Entry("Jupiter Lander", "8Hi"),
    Entry("Jupiter Lander (Cracked)", "Prg"),
    Entry("Mario Brothers", "Prg"),
    Entry("Minesweeper", "Prg", True),
    Entry("Ms. Pac-Man", "Crt"),
    Entry("Robocop 2             224k EZF", "Crt"),
    Entry("Super Mario Brothers   48k PRG", "Prg"),
    Entry("Tetris", "Prg"),
]
PICTURES = [
    _UP,
    Entry("TS: TeensyROM", "Kla"),
    Entry("TS: BlackHole", "Kla"),
    Entry("TS: Ember Head", "Kla"),
    Entry("TS: Sensorium Heatmap", "Kla"),
    Entry("HA: Bluejay", "Kla"),
    Entry("HA: Hummingbird", "Kla"),
    Entry("HA: Sugar Skull", "Kla"),
    Entry("LP: Boston", "Kla"),
    Entry("LP: ELP Tarkus", "Kla"),
    Entry("LP: Zappa Sleep Dirt", "Kla"),
    Entry("LP: Zappa Apostrophe (')", "Kla"),
    Entry("Pie2 Hi-Res", "Art"),
    Entry("KP: Bird", "Kla"),
    Entry("KP: Burger", "Kla"),
    Entry("KP: Koala", "Kla"),
    Entry("KP: Tiger", "Kla"),
]
TEENSYROM_SPECIFIC = [
    _UP,
    Entry("TeensyROM Settings Menu", "Prg", True),
    Entry("TeensyROM Help Pages", "Prg", True),
    Entry("Text Viewer Usage Document", "Seq"),
    Entry("BASIC with TeensyROM Commands", "Prg", True),
    Entry("BASIC TR Command IO access only", "Prg", True),
    Entry("TeensyROM External Ports Test", "Prg", True),
    Entry("TR+ C64 Expansion Port Test", "Prg", True),
    Entry("TeensyROM ASID Player    +TR ASID", "Prg", True),
    Entry("MIDI2SID          +TeensyROM MIDI", "Prg", True),
    Entry("TS: TeensyROM", "Kla"),
]
TREE = {"/": ROOT, "/Games": GAMES, "/Pictures": PICTURES, "/TeensyROM Specific": TEENSYROM_SPECIFIC}
GOLDENS = {"root": ("/", ROOT), "games": ("/Games", GAMES), "pictures": ("/Pictures", PICTURES)}

_SOURCE_BY_KEY = {F1: "teensy", F3: "sd", F5: "usb"}
# The menus' own codes, not the driver's constants, so a driver that types the wrong one fails here:
# both assemble under ``!convtab pet``, so MainMenu.asm's 'K' is Shift+K and Pg_TRSettings.asm's 'a' is A.
KERNAL_KEY = 0xCB
SPECIAL_IO_KEY = 0x41
REU_SIZE_KEY = {True: 0x42, False: 0x49}          # 'b' since the User Interface settings left page 2, 'i' before
CLOCK = "12:00:00am"
HOT_KEY_FIRST, HOT_KEY_LAST = 0x31, 0x35          # '1'-'5' (NumHotKeys in Menu_Regs.h)
# The Multi IO page's labels (Pg_TRSettings.asm's MsgTRSettings on the combined Special IO prototype),
# each key between two fill characters, drawn here as spaces; its fields go at MULTI_IO_ROWS' places.
MULTI_IO_LABELS = {
    2: " Config: TeensyROM General ", 4: " Emulation Selections:",
    5: " a Special IO:      o   USB Mouse:", 6: " h       MIDI:",
    7: " i  SwiftLink:      l Kernal Repl:", 8: " j        REU:      m      TDrive:",
    9: " k     GeoRAM:      n       Debug:", 10: f"  {KERNAL_FILE_LABEL} ('K' to sel)",
    12: "  REU Pre-load/save file: ('R' to sel)", 14: " User Interface/other:",
    15: "     b  USB Host Serial Dev: None", 16: "     c   TR+ Alt Btn Action: AutoLaunch",
    17: "   d/D      Joystick2 Speed: 3", 18: "     e Show File Extensions: On",
    19: "     f TR+ Ext Reset Detect: On", 20: "     g RR/FC3-101/SS TR+REU: On",
    21: "     p   Untested IO combos:",
}
MULTI_IO_KEYS = {f.key: name for name, f in MULTI_IO_ROWS.items()}


def _parent(path: str) -> str:
    return path.rsplit("/", 1)[0] or "/"


def card_entries(board, path: str) -> list[Entry]:
    """What the menu lists for ``path`` on the fake's card: the up-dir entry
    off the root, subdirectories as ``/name``, files with their marks, all
    sorted together the way ``LoadDirectory`` sorts them."""
    dirs = {d for d in board.directories if d != "/" and _parent(d) == path}
    files = [p for p in board.files if _parent(p) == path]
    entries = [] if path == "/" else [_UP]
    entries += [Entry("/" + d.rsplit("/", 1)[-1], MARK_DIR) for d in dirs]
    named = [(e.name, e) for e in entries]
    named += [(p.rsplit("/", 1)[-1], Entry(shown_name(p.rsplit("/", 1)[-1]), mark_for(p))) for p in files]
    entries = [e for _, e in sorted(named, key=lambda pair: pair[0].lower().encode("latin-1", "replace"))]
    return entries or [Entry(EMPTY, MARK_NONE)]


class FakeMenu:
    def __init__(self, board):
        self.board = board
        # The real menu draws a listing an item at a time, its legend first and the clock last, and a
        # read with no drain before it lands in the middle. Set, each screen read after a redraw sees
        # one more item, the way the bench's reads did.
        self.draw_by_item = False
        self._drawing: list[bytes] = []
        self.reset()

    def reset(self) -> None:
        self.source, self.path, self.page, self.cursor = "teensy", "/", 1, 0
        self.info_page = False
        self.settings_page: int | None = None
        self.confirming = False                      # the Installed Extension page's "Uninstall?"
        self.message: list[str] | None = None        # a message screen the next key clears (K's answer)
        self.render()

    # -- what is listed ----------------------------------------------------------

    def entries(self) -> list[Entry]:
        if self.source == "teensy":
            return list(TREE.get(self.path, [_UP]))
        if self.source == "usb":
            return [Entry(EMPTY, MARK_NONE)]
        return card_entries(self.board, self.path)

    def pages(self) -> int:
        return max(1, math.ceil(len(self.entries()) / ITEMS_PER_PAGE))

    def page_entries(self) -> list[Entry]:
        return self.entries()[(self.page - 1) * ITEMS_PER_PAGE:self.page * ITEMS_PER_PAGE]

    def rows(self) -> list[str]:
        banner = self.board.version_string()
        if self.message is not None:
            rows = [banner.center(SCREEN_COLUMNS), ""] + self.message
            return [r.ljust(SCREEN_COLUMNS)[:SCREEN_COLUMNS] for r in rows + [""] * (25 - len(rows))]
        if self.confirming:
            # MsgConfirmUninstall, the host line, then MsgConfirmPrompt on row 8.
            rows = [banner.center(SCREEN_COLUMNS), "", " Uninstall Extension ", "", "   " + self.board.extension_host,
                    "", "", "", f" {CONFIRM_UNINSTALL} y = yes, any other key = no",
                    " TeensyROM reboots when complete."]
            return [r.ljust(SCREEN_COLUMNS)[:SCREEN_COLUMNS] for r in rows + [""] * (25 - len(rows))]
        if self.settings_page == 2 and self.board.multi_io is not None:
            return self._multi_io_rows(self.board.multi_io.fields())
        if self.settings_page is not None:
            # Pg_TRSettings.asm's page 2 in miniature: Special IO's name at row 5 from column 19.
            rows = [banner.center(SCREEN_COLUMNS), "", f" Settings page {self.settings_page}", "", ""]
            if self.settings_page == 0:
                # Pg_InstalledExt.asm as a TR+ draws it: the clock on row 1 from column 29, the title on
                # row 2, the host line at row 5 from column 3, the /VMS package rows from row 12.
                rows = [banner.center(SCREEN_COLUMNS), " " * 29 + " " + CLOCK, " Installed Extension", "",
                        " Currently installed:", "   " + self.board.extension_host, "",
                        "  u Uninstall Extension Host", "", " Uninstall before loading older FW.", "",
                        " File types registered on SD (/VMS):", *self.board.extension_packages]
            elif self.settings_page == 2:
                # Special IO's name at row 5 from column 19; the Kernal file's path on row 8.
                rows += [f" a/A {SPECIAL_IO_LABEL}".ljust(19) + self.board.special_io, "",
                         f"  {KERNAL_FILE_LABEL} ('K' to sel)", "  " + (self.board.kernal_file or "")]
                if self.board.reu_on_sd:
                    # The REU's image on row 11, TR+ REU Size from column 29: b/B on row 13 since the User
                    # Interface settings left this page, i/I on row 12 before; the clock is on row 1.
                    keys, blank = ("b/B", [""]) if self.board.ui_page else ("i/I", [])
                    rows += ["", f"  {REU_FILE_LABEL} ('R' to sel)", "  " + self.board.reu_image, *blank,
                             f"  {keys}         {REU_SIZE_LABEL}".ljust(29) + self.board.reu_size]
                    rows[1] = " " * 30 + CLOCK
            rows += [""] * (24 - len(rows)) + [" Space: back to the main menu"]
            return [r.ljust(SCREEN_COLUMNS)[:SCREEN_COLUMNS] for r in rows[:25]]
        if self.info_page:
            rows = [banner.center(SCREEN_COLUMNS), "", "SID Info Page:", "", " File Information for", "",
                    " This Machine: C64 NTSC 60Hz TOD"]
            rows += [""] * (22 - len(rows)) + ["   Space Back to Main menu", "", ""]
            return [r.ljust(SCREEN_COLUMNS)[:SCREEN_COLUMNS] for r in rows[:25]]
        entries = self.page_entries()
        if self.board.outside("io") > 0:
            # The NTSC item-type misread: outside the IO read window every other item's type comes back wrong.
            entries = [Entry(e.name, MARK_UNKNOWN if i % 2 == 0 and e.mark != MARK_NONE else e.mark, e.handler)
                       for i, e in enumerate(entries)]
        return render_listing(self.source, path_row(self.path), entries, (self.page, self.pages()), clock=CLOCK, banner=banner)

    def _multi_io_rows(self, fields: dict[str, str] | None, kernal: bool = True, waiting: bool = False) -> list[str]:
        """The Multi IO page: its labels, the Kernal file's path, and the ten
        fields at their places, each padded to its width (None: not drawn
        yet); the clock on row 1 from column 29, or a key's "Waiting:"."""
        rows = [""] * 25
        rows[0] = self.board.version_string().center(SCREEN_COLUMNS)
        rows[1] = " " * 29 + (f"{WAITING}:" if waiting else CLOCK)
        for r, text in MULTI_IO_LABELS.items():
            rows[r] = text
        if kernal:
            rows[11] = "  " + (self.board.kernal_file or "")
        rows = [r.ljust(SCREEN_COLUMNS)[:SCREEN_COLUMNS] for r in rows]
        for name, value in (fields or {}).items():
            f = MULTI_IO_ROWS[name]
            rows[f.row] = rows[f.row][:f.col] + value.ljust(f.width) + rows[f.row][f.col + f.width:]
        return rows

    def _multi_io_frames(self, before: dict[str, str] | None) -> list[bytearray]:
        """Pg_TRSettings.asm on the Multi IO page: on opening, the labels,
        then the Kernal file's path, then the fields, under "Waiting:" until
        the key loop shows the clock again. A key shows "Waiting:", then
        prints the fields over the last ones in turn: a read can land with
        the key's row half printed and the rows after it as they were."""
        after = self.board.multi_io.fields()
        if before is None:
            return [self._codes(self._multi_io_rows(None, kernal=False, waiting=True)),
                    self._codes(self._multi_io_rows(None, waiting=True)),
                    self._codes(self._multi_io_rows(after, waiting=True))]
        moved = next((n for n in after if after[n] != before[n]), None)
        half = dict(before)
        if moved is not None:
            names = list(after)
            half.update({n: after[n] for n in names[:names.index(moved)]})
            width = MULTI_IO_ROWS[moved].width
            new, old = after[moved].ljust(width), before[moved].ljust(width)
            half[moved] = new[:max(1, len(after[moved]) // 2)] + old[max(1, len(after[moved]) // 2):]
        stage = self._codes(self._multi_io_rows(half, waiting=True))
        return [self._codes(self._multi_io_rows(before, waiting=True)), stage, stage]

    def _tr_page_frames(self, was_special_io: str | None) -> list[bytearray]:
        """Pg_TRSettings.asm draws the page's labels first, then asks the
        firmware for the Kernal file's name, then the REU file's, and prints
        Special IO's name last; ``a`` prints the next name over the last a
        character at a time. A screen read lands on each stage in turn."""
        board = self.board
        full = self.rows()
        special_row = next(i for i, r in enumerate(full) if SPECIAL_IO_LABEL in r)
        kernal_row = next(i for i, r in enumerate(full) if KERNAL_FILE_LABEL in r) + 1
        value_col = full[special_row].index(SPECIAL_IO_LABEL) + len(SPECIAL_IO_LABEL)

        def with_special(rows: list[str], value: str) -> list[str]:
            out = list(rows)
            out[special_row] = (rows[special_row][:value_col].ljust(19) + value).ljust(SCREEN_COLUMNS)
            return out

        if was_special_io is None:
            labels = with_special(full, "")
            labels[kernal_row] = " " * SCREEN_COLUMNS
            stages = [labels, labels, with_special(full, "")]
            size = next((i for i, r in enumerate(full) if REU_SIZE_LABEL in r), None)
            if size is not None:                              # printed after Special IO's name
                blank = full[size][:29].ljust(SCREEN_COLUMNS)
                stages = [r[:size] + [blank] + r[size + 1:] for r in (*stages, full)]
            return [self._codes(r) for r in stages]
        half = len(board.special_io) // 2
        return [self._codes(with_special(full, board.special_io[:half] + was_special_io[half:]))]

    def _reu_size_frames(self, was: str) -> list[bytearray]:
        """``i``: "Waiting:" over the clock, then the new size a character at
        a time over the last, half of it read twice."""
        size = self.board.reu_size
        half = self.rows()
        half[1] = (" " * 29 + f"{WAITING}:").ljust(SCREEN_COLUMNS)
        row = next(i for i, r in enumerate(half) if REU_SIZE_LABEL in r)
        half[row] = (half[row][:29] + size[:1] + was.ljust(10)[1:]).ljust(SCREEN_COLUMNS)
        return [self._codes(half), self._codes(half)]

    def render(self, was_special_io: str | None = None, page_opened: bool = False,
               multi_io_before: dict[str, str] | None = None, was_reu_size: str | None = None) -> None:
        codes = self._codes(self.rows())
        listing = not self.info_page and self.settings_page is None and self.message is None
        if listing:
            row = FIRST_ITEM_ROW + self.cursor
            for i in range(row * SCREEN_COLUMNS, (row + 1) * SCREEN_COLUMNS):
                codes[i] |= REVERSE_VIDEO
        frames = [codes]
        if self.settings_page == 2 and self.board.multi_io is not None and (page_opened or multi_io_before):
            stages = self._multi_io_frames(multi_io_before)
            frames = stages[:1] + stages + frames
        elif was_reu_size is not None:
            stages = self._reu_size_frames(was_reu_size)
            frames = stages[:1] + stages + frames
        elif self.settings_page == 2 and (page_opened or was_special_io is not None):
            stages = self._tr_page_frames(was_special_io)
            frames = stages[:1] + stages + frames        # a read moves the drawing on before it reads
        elif self.draw_by_item and listing:
            entries = self.page_entries()
            frames = [self._codes(render_listing(self.source, path_row(self.path), entries[:k],
                                                 (self.page, self.pages()), clock="",
                                                 banner=self.board.version_string()))
                      for k in range(len(entries))] + frames
        self._drawing = frames[1:]
        self.board.memory[SCREEN_RAM_DEFAULT:SCREEN_RAM_DEFAULT + SCREEN_BYTES] = frames[0][:SCREEN_BYTES]

    def drawn_further(self) -> None:
        """A screen read came: the menu has drawn one more item since the last."""
        if self._drawing:
            self.board.memory[SCREEN_RAM_DEFAULT:SCREEN_RAM_DEFAULT + SCREEN_BYTES] = self._drawing.pop(0)[:SCREEN_BYTES]

    @staticmethod
    def _codes(rows: list[str]) -> bytearray:
        codes = bytearray()
        for row in rows:
            codes += codes_for_text(row)
        for i in range(SCREEN_COLUMNS):
            codes[i] |= REVERSE_VIDEO
        return codes

    # -- keys ----------------------------------------------------------------------

    def key(self, code: int) -> None:
        if self.message is not None:
            self.message = None          # "any key"
            self.render()
            return
        if code == KERNAL_KEY and not self.info_page and self.settings_page is None:
            self._set_kernal_file()
            self.render()
            return
        if self.confirming:
            self.confirming = False
            if code == YES_KEY:
                self.board.uninstall_host()      # a reboot, or the message that the slot is empty
                if self.settings_page is None:
                    return                       # the reboot reset the menu and drew it
            self.render()
            return
        if self.settings_page is not None:
            was_special_io, page_opened, multi_io_before, was_reu_size = None, False, None, None
            if code == UNINSTALL_KEY and self.settings_page == 0:
                self.confirming = True
            elif code == SPACE:
                self.settings_page = None
            elif ord("0") <= code <= ord("4"):
                self.settings_page = code - ord("0")
                page_opened = True
            elif code in MULTI_IO_KEYS and self.settings_page == 2 and self.board.multi_io is not None:
                multi_io_before = self.board.multi_io.fields()
                self.board.multi_io.key(MULTI_IO_KEYS[code])
            elif code == SPECIAL_IO_KEY and self.settings_page == 2:
                was_special_io = self.board.special_io
                i = SPECIAL_IO.index(was_special_io)
                self.board.special_io = SPECIAL_IO[(i + 1) % len(SPECIAL_IO)]
            elif code == REU_SIZE_KEY[self.board.ui_page] and self.settings_page == 2 and self.board.reu_on_sd:
                was_reu_size = self.board.reu_size
                self.board.reu_size = REU_SIZES[(REU_SIZES.index(was_reu_size) + 1) % len(REU_SIZES)]
            self.render(was_special_io, page_opened, multi_io_before, was_reu_size)
            return
        if not self.info_page and code == F8:
            self.settings_page = 1
            self.render()
            return
        if not self.info_page and HOT_KEY_FIRST <= code <= HOT_KEY_LAST:
            self.board.hot_key(code - HOT_KEY_FIRST + 1)      # the launched program draws its own screen
            return
        if self.info_page:
            if code == SPACE:
                self.info_page = False
        elif code in _SOURCE_BY_KEY:
            self.source, self.path, self.page, self.cursor = _SOURCE_BY_KEY[code], "/", 1, 0
        elif code == F6:
            self.info_page = True
        elif code == HOME:
            self.page, self.cursor = 1, 0
        elif code == CRSR_DOWN:
            if self.cursor + 1 < len(self.page_entries()):
                self.cursor += 1
            else:
                self._page_down()
        elif code == CRSR_UP:
            if self.cursor > 0:
                self.cursor -= 1
            else:
                self._page_up()
                self.cursor = len(self.page_entries()) - 1
        elif code == CRSR_RIGHT:
            self._page_down()
        elif code == CRSR_LEFT:
            self._page_up()
            self.cursor = 0
        elif code == UP_ARROW:
            self._up()
        elif code == RETURN:
            self._select()
            if self.board.program is not None:
                return                   # the launched program draws its own screen
        self.render()

    def _set_kernal_file(self) -> None:
        """StatusFunctions.c's SetKERNALBin: the highlighted card file becomes
        the Kernal Replace file; Teensy Mem files are refused."""
        if self.source != "sd":
            self.message = ["Select file from SD or USB only"]
            return
        entry = self.page_entries()[self.cursor]
        found = next((p for p in self.board.files
                      if _parent(p) == self.path and shown_name(p.rsplit("/", 1)[-1]) == entry.name), None)
        if entry.mark == MARK_DIR or found is None:
            self.message = ["Invalid File Type"]
            return
        self.board.kernal_file = "SD:" + shown_path(found)      # as the TeensyROM page shows it: SD://dir/file
        self.message = [f"File Selected:", found, f"{KERNAL_FILE_SET}:", "  * Enable via Settings menu/Special IO"]

    def _page_down(self) -> None:
        self.page = self.page % self.pages() + 1
        self.cursor = 0

    def _page_up(self) -> None:
        self.page = self.pages() if self.page == 1 else self.page - 1

    def _up(self) -> None:
        if self.path != "/":
            self.path = "/" if self.source == "teensy" else _parent(self.path)
            self.page, self.cursor = 1, 0

    def _select(self) -> None:
        entry = self.page_entries()[self.cursor]
        if entry.mark == MARK_DIR:
            if entry.name == UP_DIR:
                self._up()
            else:
                self.path = entry.name if self.source == "teensy" else f"{self.path.rstrip('/')}/{entry.name[1:]}"
                self.page, self.cursor = 1, 0
                load_s = self.board.faults.get("dir_load_s")
                if load_s:
                    self.board.stall_until = time.monotonic() + load_s
        elif entry.mark != MARK_NONE:
            self.board.run(f"{self.path.rstrip('/')}/{entry.name}")


def write_goldens(folder: Path) -> list[Path]:
    """The Teensy Mem goldens: the root, /Games and /Pictures listings, the
    banner and the clock left open."""
    folder = Path(folder)
    out = []
    for name, (path, entries) in GOLDENS.items():
        rows = ["*" if r == ANY_ROW else r for r in render_listing("teensy", shown_path(path), entries)]
        header = (f"% TeensyROM menu, Teensy Mem {path}: firmware 0.9, MainMenuItems.h",
                  "% Row 0 is the version banner, the clock on row 1 is a wildcard.")
        out.append(save_golden(rows, folder / f"{name}.screen.txt", header))
    return out


if __name__ == "__main__":
    for p in write_goldens(Path(sys.argv[1])):
        print(p)
