"""The TeensyROM menu's Settings pages, driven by keys and read back from the screen.

F8 opens Settings from the main menu (``Source/C64/SettingsMenu``); a digit
picks a page; on page 2, the TeensyROM page, ``a`` steps Special IO to the
next IO handler, its name drawn at row 5 from column 19
(``Pg_TRSettings.asm``), wrapping after the last; SPACE goes back to the
menu. Special IO is a saved setting: it applies from the next launch and
survives a power cycle, so a test that changes it restores it in a finally
(``special_io``). The Kernal Replace file is chosen on the main menu, with
``K`` on a file of the SD card or the USB drive, and the TeensyROM page
shows it on the row after its label (``kernal_file``); the REU's image file
has a row like it. Firmware with the TR+ REU Size setting draws it under that
one, from column 29, and the key drawn before its label steps it: ``b`` since
the User Interface settings left this page for one of their own on ``+``
(TeensyROM ccb3a084), ``i`` before (``reu_size_now``, ``set_reu_size``);
it applies the next time the REU starts. ``0`` opens the
Installed Extension page, whose row 5 from column 3 names the extension host
in the slot and whose rows 12-20 list the packages in the SD card's /VMS
(``Pg_InstalledExt.asm``, the firmware's ``VMPackageList.h``); its ``u``,
then ``y``, removes the host (``uninstall_host``). Keys are typed through whatever the station has: the
KERNAL key buffer by DMA on a TR+, else the keyboard board; the page is
read by DMA where the board has it, the names being exact text.

A build with the Multi IO Special IO (Wes Biggs's combined Special IO
prototype) draws another TeensyROM page: Special IO is On or Off (``a``), and
each service has a row of its own, two to a screen row, which its key steps
to the next setting that fits beside the rest of the set (``MULTI_IO_ROWS``,
``multi_io``). ``set_special_io`` refuses that page.
"""

from __future__ import annotations

import re
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Callable, Iterator, Mapping

from treadmill.c64.keys import F8, SPACE, Keys
from treadmill.c64.menu import LEGEND_ROW1, MenuDriver, shown_name
from treadmill.errors import TreadmillError
from treadmill.observe.channels import DEFAULT_TIMEOUT, ScreenChannel, ScreenTimeout

SPECIAL_IO_LABEL = "Special IO:"
KERNAL_FILE_LABEL = "Kernal replace file:"   # the file's path is drawn on the row after it
REU_FILE_LABEL = "REU Pre-load/save file:"   # and the REU's image on the row after this one
REU_SIZE_LABEL = "TR+ REU Size:"
REU_SIZE_COL = 29                 # SetValColumn
REU_SIZE_KEYS = re.compile(r"([a-z])/[A-Z]")   # the keys drawn before the label, "b/B": the first steps it on, wrapping
# TblMsgREUSize's names in the order the key steps through them. An (SD) one is kept in a file on the card.
REU_SIZES = ("Auto (RAM)", "128K (RAM)", "256K (RAM)", "512K (RAM)", "1MB (SD)", "2MB (SD)", "4MB (SD)", "8MB (SD)",
             "16MB (SD)")
SET_KERNAL_FILE = 0xCB            # Shift+K on the main menu: the highlighted file becomes the Kernal file
KERNAL_FILE_SET = "KERNAL Binary selection updated"
CUT_PATH = "<.>"                  # MakeFilenameStr: a path too long for the row is its drive, this, and its tail
DRIVE_PREFIXES = {"SD:": "sd", "USB:": "usb"}
TR_PAGE = b"2"
INSTALLED_EXT_PAGE = b"0"
INSTALLED_EXT_TITLE = "Installed Extension"
HOST_ROW, HOST_COL = 5, 3          # MakeExtHostStr's line, printed there once the firmware answers
PACKAGE_ROWS = range(12, 21)       # VMPackageList.h's rows: the packages, then notes, then the last launch
# The page is drawn when its key loop shows the clock (DisplayTime, row 1 from column 29) over the
# "Waiting:" the host line's request left there. Should that not show, rows that hold still this long do.
CLOCK_COL = 29
CLOCK = re.compile(r"\d?\d:\d\d:\d\d")
PAGE_STILL_S = 3.0
UNINSTALL_KEY, YES_KEY = 0x55, 0x59          # PETSCII u and y, unshifted
CONFIRM_UNINSTALL = "Uninstall?"             # MsgConfirmPrompt, which waits for y or any other key


@dataclass(frozen=True)
class ExtensionPage:
    host: str                     # the host line: "MHS MPE  ABI 2  services $0020", "None installed."
    rows: tuple[str, ...]         # the whole page as read once it was drawn

    @property
    def packages(self) -> tuple[str, ...]:
        return tuple(self.rows[r] for r in PACKAGE_ROWS)
NEXT_IO = 0x41                    # PETSCII 'a' (unshifted): Special IO increment
# The manually selectable IO handlers in enumIOHandlers order (Menu_Regs.h) on a TR+ build, as
# the page names them: 'a' steps through these and wraps. USB Keyboard Out is only in a build with
# the USB keyboard (the Node build, not an Arduino IDE build).
SPECIAL_IO = ("None", "Swift-Turbo/Modem", "Swift-Turbo No Web", "MIDI:Datel/Siel", "MIDI:Sequential",
              "MIDI:Passport/Sent", "MIDI:Namesoft IRQ", "512KB REU", "Kernal Replace", "Debug",
              "REU+USB Mouse/Disk", "GeoRAM", "USB Mouse In", "USB Keyboard Out")
# Older firmware names these two without their direction (0.9.1 has USB Mouse). set_special_io takes
# either name and finds either on the page, so a script works on both.
FORMER_NAMES = {"USB Mouse In": "USB Mouse", "USB Keyboard Out": "USB Keyboard"}
CURRENT_NAMES = {former: name for name, former in FORMER_NAMES.items()}
REU = "512KB REU"
SWIFTLINK = "Swift-Turbo/Modem"
KERNAL_REPLACE = "Kernal Replace"


@dataclass(frozen=True)
class MultiIORow:
    key: int                      # PETSCII, as the page compares it under !convtab pet
    row: int
    col: int
    width: int                    # the field's width: its longest setting, the rest padded with spaces
    settings: tuple[str, ...]     # in the order its key steps through them

    def shown(self, rows: list[str]) -> str:
        return rows[self.row][self.col:self.col + self.width].strip()


# The Multi IO page: Pg_TRSettings.asm prints its labels first, then the ten fields of the
# firmware's rsstMultiIO in this order, each at its key's place; IOServices.h gives the settings
# and the widths. A row key writes wRegMultiIOToggle, and the firmware steps the row to its next
# setting that leaves a set it allows: one it fits beside the rest and someone has tested (or any
# that fits, with untested sets allowed). While Special IO is Off the rows keep their settings,
# greyed, and their keys change nothing.
OFF_ON = ("Off", "On")
NONE_FITS = "--"                  # a row that is Off, none of its other settings fitting beside the rest
SPECIAL_IO_ROW, UNTESTED_ROW, TDRIVE_ROW = "Special IO", "Untested IO combos", "TDrive"
MULTI_IO_ROWS = {
    SPECIAL_IO_ROW: MultiIORow(0x41, 5, 14, 3, OFF_ON),
    "MIDI": MultiIORow(0x48, 6, 14, 13, ("Off", "Datel/Siel", "Sequential", "Passport/Sent", "Namesoft IRQ")),
    "SwiftLink": MultiIORow(0x49, 7, 14, 3, ("Off", "On", "Web")),
    "REU": MultiIORow(0x4A, 8, 14, 3, OFF_ON),
    "GeoRAM": MultiIORow(0x4B, 9, 14, 3, OFF_ON),
    "Kernal Replace": MultiIORow(0x4C, 7, 34, 3, OFF_ON),
    TDRIVE_ROW: MultiIORow(0x4D, 8, 34, 6, ("Off", "KERNAL", "Agent")),
    "Debug": MultiIORow(0x4E, 9, 34, 3, OFF_ON),
    "USB Mouse": MultiIORow(0x4F, 5, 34, 3, OFF_ON),
    UNTESTED_ROW: MultiIORow(0x50, 21, 29, 5, ("Hide", "Allow")),
}
SERVICES = tuple(n for n in MULTI_IO_ROWS if n not in (SPECIAL_IO_ROW, UNTESTED_ROW))
MULTI_IO_MARK = "USB Mouse:"      # on Special IO's row only on the Multi IO page
WAITING = "Waiting"               # WaitForTRWaitMsg over the clock on row 1, until the page is drawn again


class SettingsError(TreadmillError):
    pass


def _bare(text: str) -> str:
    return re.sub(r"\s+", "", text).lower()


def multi_io_set(text: str) -> dict[str, str]:
    """``TDrive=KERNAL,SwiftLink=On,REU=On`` as the Multi IO rows and their
    settings, in the order given; names and settings are matched without
    case or spaces, and the untested-sets row is ``Untested`` too."""
    rows = {_bare(n): n for n in MULTI_IO_ROWS if n != SPECIAL_IO_ROW}
    rows["untested"] = UNTESTED_ROW
    want: dict[str, str] = {}
    for part in (p.strip() for p in text.split(",")):
        name, eq, setting = part.partition("=")
        row = rows.get(_bare(name))
        if not eq or row is None:
            raise SettingsError(f"Multi IO {part!r}: give ROW=SETTING, ROW one of "
                                f"{', '.join(n for n in MULTI_IO_ROWS if n != SPECIAL_IO_ROW)}")
        found = next((s for s in MULTI_IO_ROWS[row].settings if _bare(s) == _bare(setting)), None)
        if found is None:
            raise SettingsError(f"Multi IO {row}={setting.strip()}: one of {', '.join(MULTI_IO_ROWS[row].settings)}")
        if row in want:
            raise SettingsError(f"Multi IO gives {row} twice")
        want[row] = found
    return want


def _multi_io_want(want: Mapping[str, str] | str) -> dict[str, str]:
    """``want`` with its rows and settings as the page names them, checked."""
    return multi_io_set(want if isinstance(want, str) else ",".join(f"{n}={s}" for n, s in want.items()))


def _at(shown: str, setting: str) -> bool:
    return shown == setting or (setting == "Off" and shown == NONE_FITS)


def describe_multi_io(fields: Mapping[str, str]) -> str:
    """``Special IO On: TDrive=KERNAL, REU=On; untested sets Hide``."""
    running = [f"{n}={fields[n]}" for n in SERVICES if not _at(fields[n], "Off")]
    return (f"Special IO {fields[SPECIAL_IO_ROW]}: {', '.join(running) or 'no services'}; "
            f"untested sets {fields[UNTESTED_ROW]}")


def _same_file(path: str) -> str:
    """The page shows a file in a folder of the root as ``SD://folder/file``."""
    return re.sub("/+", "/", path)


class Settings:
    def __init__(self, screen: ScreenChannel, keys: Keys | None, *, timeout: float = DEFAULT_TIMEOUT, log=print):
        self.screen = screen
        self.keys = keys
        self.timeout = timeout
        self.log = log
        self.fields: dict[str, str] = {}

    def _press(self, codes: bytes) -> None:
        if self.keys is None:
            raise SettingsError("no way to press keys on this station (keys_kernal or keys_hw)")
        self.keys.press(codes)

    @staticmethod
    def _special_io(rows: list[str]) -> str | None:
        for row in rows:
            if SPECIAL_IO_LABEL in row:
                return row.split(SPECIAL_IO_LABEL, 1)[1].strip()
        return None

    @staticmethod
    def _shown(rows: list[str]) -> dict[str, str] | None:
        """What the TeensyROM page shows once it is drawn: ``{"Special IO":
        name}`` on the stock page, every field on the Multi IO page; None
        before then. The Multi IO page is drawn once all ten fields show and
        no key's "Waiting:" stands on row 1."""
        special = MULTI_IO_ROWS[SPECIAL_IO_ROW].row
        if SPECIAL_IO_LABEL in rows[special] and MULTI_IO_MARK in rows[special]:
            fields = {name: f.shown(rows) for name, f in MULTI_IO_ROWS.items()}
            return fields if all(fields.values()) and WAITING not in rows[1] else None
        name = Settings._special_io(rows)
        return {SPECIAL_IO_ROW: name} if name else None

    def _settled(self, what: str, moved: Callable[[dict[str, str]], bool] = lambda shown: True) -> dict[str, str]:
        """The page once two reads in a row show the same thing, and it has
        ``moved`` from what the last key left. The page prints its labels
        first and the settings only after asking the firmware for the Kernal
        and REU file names, and ``a`` prints the next name over the last a
        character at a time (``Pg_TRSettings.asm``): one read can catch the
        labels with nothing after them, or half of each name (the C64C #24,
        2026-12-18)."""
        last: list[dict[str, str] | None] = [None]

        def settled(read) -> bool:
            now = self._shown(read.rows())
            agreed = now is not None and moved(now) and now == last[0]
            last[0] = now
            return agreed

        read = self.screen.wait(settled, self.timeout, exact=True, what=what)
        return self._shown(read.rows())

    def _settled_special_io(self, other_than: str | None, what: str) -> str:
        """Special IO once two reads in a row show the same name, other than ``other_than``."""
        return self._settled(what, lambda shown: shown[SPECIAL_IO_ROW] != other_than)[SPECIAL_IO_ROW]

    def open(self) -> str:
        """From the main menu to the TeensyROM page, drawn as far as Special
        IO's name, which comes after the Kernal file's; Special IO as it
        shows. ``fields`` keeps what the page showed: every field, on the
        Multi IO page."""
        self._press(bytes([F8]))
        time.sleep(0.5)
        self._press(TR_PAGE)
        self.fields = self._settled("the Settings page with Special IO")
        return self.fields[SPECIAL_IO_ROW]

    @property
    def multi_io_page(self) -> bool:
        """The page ``open`` found was the Multi IO page."""
        return len(self.fields) == len(MULTI_IO_ROWS)

    def close(self) -> None:
        self._press(bytes([SPACE]))
        self.screen.wait_text(LEGEND_ROW1.strip(), timeout=self.timeout, exact=True)

    def installed_extension(self) -> ExtensionPage:
        """The Installed Extension page once it is drawn, the menu left as it
        was. The firmware sends the host line, then the package rows one
        message at a time, so the page is taken once its key loop shows the
        clock (or rows 2-24 hold still ``PAGE_STILL_S``) and two reads in a
        row agree."""
        self._press(bytes([F8]))
        time.sleep(0.5)
        try:
            return self._extension_page()
        finally:
            self.close()

    def uninstall_host(self) -> ExtensionPage:
        """The Installed Extension page's ``u``, then ``y`` at its
        confirmation, each typed once and only once the screen that reads it
        is up: a second ``u`` would answer the confirmation (the firmware's
        bench ``Link.remove_host``). Returns the page as it was before. What
        follows is the board's: a slot holding anything reboots it, and a
        blank one makes the C64 say so and wait for a key (``DoHostUninstall``,
        ``Pg_InstalledExt.asm``)."""
        self._press(bytes([F8]))
        time.sleep(0.5)
        page = self._extension_page()
        self._press(bytes([UNINSTALL_KEY]))
        self.screen.wait_text(CONFIRM_UNINSTALL, timeout=self.timeout, exact=True)
        self._press(bytes([YES_KEY]))
        return page

    def dismiss(self, message: str) -> None:
        """The Installed Extension page's answer ``message`` taken with SPACE
        for its "any key" (``AnyKeyMsgWait``), the page drawn again without
        it, and then the main menu."""
        self._press(bytes([SPACE]))
        self.screen.wait(lambda r: message not in r.text() and INSTALLED_EXT_TITLE in r.text(), self.timeout,
                         exact=True, what=f"the Installed Extension page again after {message!r}")
        self.close()

    def _extension_page(self) -> ExtensionPage:
        """From the Settings index, the Installed Extension page once it is drawn."""
        self._press(INSTALLED_EXT_PAGE)

        def host(rows: list[str]) -> str:
            on_page = any(INSTALLED_EXT_TITLE in r for r in rows[:HOST_ROW])
            return rows[HOST_ROW][HOST_COL:].strip() if on_page else ""

        def drawn(rows: list[str]) -> bool:
            clock = rows[1][CLOCK_COL:]
            return bool(host(rows)) and "Waiting" not in clock and bool(CLOCK.search(clock))

        deadline = time.monotonic() + self.timeout
        last: list[str] | None = None
        still_since = time.monotonic()
        while True:
            rows = self.screen.read(exact=True).rows()
            now = time.monotonic()
            if last is not None and rows[2:] == last[2:] and host(rows):
                if drawn(rows) and drawn(last) or now - still_since >= PAGE_STILL_S:
                    return ExtensionPage(host(rows), tuple(rows))
            else:
                still_since = now
            if now >= deadline:
                raise SettingsError("the Installed Extension page was not drawn within "
                                    f"{self.timeout:g} s; its host line read {host(rows)!r}")
            last = rows
            time.sleep(0.1)

    def special_io_now(self) -> str:
        """Special IO as the TeensyROM page shows it, the menu left as it was."""
        try:
            return self.open()
        finally:
            self.close()

    def set_special_io(self, want: str) -> str:
        """Special IO stepped round to ``want`` (its name or its former name); returns what it was,
        as the page showed it."""
        want = CURRENT_NAMES.get(want, want)
        if want not in SPECIAL_IO:
            raise SettingsError(f"Special IO {want!r}: one of {', '.join(SPECIAL_IO)}")
        shown_as = (want, FORMER_NAMES.get(want, want))
        was = self.open()
        try:
            if self.multi_io_page:
                raise SettingsError(f"Special IO {want!r}: this build's TeensyROM page is the Multi IO page, whose "
                                    "Special IO is On or Off with a row for each service; set its rows instead "
                                    "(multi_io, sweep --multi-io)")
            now = was
            for _ in range(len(SPECIAL_IO)):
                if now in shown_as:
                    break
                self._press(bytes([NEXT_IO]))
                now = self._settled_special_io(now, f"Special IO to move on from {now!r}")
            if now not in shown_as:
                raise SettingsError(f"Special IO never showed {want!r}; last {now!r}")
            self.log(f"[settings] Special IO {was!r} -> {now!r}")
        finally:
            self.close()
        return was

    @staticmethod
    def _kernal_file(rows: list[str]) -> str | None:
        for i, row in enumerate(rows[:-1]):
            if KERNAL_FILE_LABEL in row:
                shown = rows[i + 1].strip()
                return shown or None
        return None

    @staticmethod
    def _reu_size(rows: list[str]) -> str | None:
        """TR+ REU Size once the page is drawn, else None. A size half printed
        over the last can read as another one ("16MB" over "8MB" as "1MB"),
        so not while the key's "Waiting:" stands on row 1."""
        for row in rows:
            if REU_SIZE_LABEL in row:
                shown = row[REU_SIZE_COL:].strip()
                return shown if shown in REU_SIZES and WAITING not in rows[1] else None
        return None

    @staticmethod
    def _reu_size_key(rows: list[str]) -> int:
        """The key that steps TR+ REU Size on, as the page names it on the
        setting's row: PETSCII, a letter unshifted."""
        for row in rows:
            if REU_SIZE_LABEL in row and (keys := REU_SIZE_KEYS.search(row.split(REU_SIZE_LABEL, 1)[0])):
                return ord(keys.group(1)) - 0x20
        raise SettingsError("the TeensyROM page names no key for TR+ REU Size")

    def _settled_reu_size(self, other_than: str | None, what: str) -> str:
        last: list[str | None] = [None]

        def settled(read) -> bool:
            now = self._reu_size(read.rows())
            agreed = now is not None and now != other_than and now == last[0]
            last[0] = now
            return agreed

        return self._reu_size(self.screen.wait(settled, self.timeout, exact=True, what=what).rows())

    def _open_reu_size(self) -> tuple[str | None, str | None]:
        self.open()
        rows = self.screen.read(exact=True).rows()               # the labels are drawn before what ``open`` waits for
        if not any(REU_SIZE_LABEL in row for row in rows):
            return None, None
        size = self._settled_reu_size(None, "TR+ REU Size on the Settings page")
        rows = self.screen.read(exact=True).rows()
        return size, next((rows[i + 1].strip() or None for i, r in enumerate(rows[:-1]) if REU_FILE_LABEL in r), None)

    def reu_size_now(self) -> tuple[str | None, str | None]:
        """TR+ REU Size and the REU's image file as the TeensyROM page shows
        them, the menu left as it was; ``(None, None)`` on firmware without
        the setting."""
        try:
            return self._open_reu_size()
        finally:
            self.close()

    def set_reu_size(self, want: str) -> str:
        """TR+ REU Size stepped round to ``want``; returns what it was. A
        saved setting, like Special IO. With an (SD) size the next REU start
        makes or extends the image file on the card, and the C64 writes over
        what is in it: ``reu_size_now`` says which file that is."""
        if want not in REU_SIZES:
            raise SettingsError(f"TR+ REU Size {want!r}: one of {', '.join(REU_SIZES)}")
        try:
            was = now = self._open_reu_size()[0]
            if was is None:
                raise SettingsError("this firmware's TeensyROM page has no TR+ REU Size")
            key = self._reu_size_key(self.screen.read(exact=True).rows())
            for _ in range(len(REU_SIZES)):
                if now == want:
                    break
                self._press(bytes([key]))
                now = self._settled_reu_size(now, f"TR+ REU Size to move on from {now!r}")
            if now != want:
                raise SettingsError(f"TR+ REU Size never showed {want!r}; last {now!r}")
            self.log(f"[settings] TR+ REU Size {was!r} -> {now!r}")
        finally:
            self.close()
        return was

    def kernal_file_now(self) -> str | None:
        """The Kernal Replace file as the TeensyROM page shows it
        (``SD:/kernals/jiffy.bin``), or None when none is set."""
        self.open()
        try:
            read = self.screen.wait(lambda r: any(KERNAL_FILE_LABEL in row for row in r.rows()), self.timeout,
                                    exact=True, what="the Kernal replace file row")
            return self._kernal_file(read.rows())
        finally:
            self.close()

    def set_kernal_file(self, menu: MenuDriver, path: str) -> str | None:
        """``path`` (``SD:/treadmill/krprobe.bin``) made the Kernal Replace
        file with the main menu's K key on it; returns the file it was. The
        listing is read by DMA where the board has it, as the page is: on the
        C64 #14 video left a letter of the legend unread, and the listing was
        not taken for the menu's (2026-12-26)."""
        was = self.kernal_file_now()
        prefix = next((p for p in DRIVE_PREFIXES if path.startswith(p)), None)
        if prefix is None:
            raise SettingsError(f"Kernal file {path!r}: SD: or USB: and a path (Teensy Mem files are not taken)")
        *dirs, name = [part for part in path[len(prefix):].split("/") if part]
        menu = MenuDriver(menu.screen, menu.keys, menu.board, menu.timeout, exact=True)
        menu.ensure_root(DRIVE_PREFIXES[prefix])
        for d in dirs:
            menu.open("/" + d)
        menu.highlight(shown_name(name))
        self._press(bytes([SET_KERNAL_FILE]))
        self.screen.wait_text(KERNAL_FILE_SET, timeout=self.timeout, exact=True)
        self._press(bytes([SPACE]))
        self.screen.wait_text(LEGEND_ROW1.strip(), timeout=self.timeout, exact=True)
        self.log(f"[settings] Kernal file {was!r} -> {path!r}")
        return was

    @contextmanager
    def kernal_file(self, menu: MenuDriver, path: str) -> Iterator[str | None]:
        """``path`` as the Kernal Replace file for the block, and the file
        before it put back after; one the page could not name in full (a
        path cut short) stays unrestored, and the log says so."""
        was = self.set_kernal_file(menu, path)
        try:
            yield was
        finally:
            if was and _same_file(was) != _same_file(path):
                if any(was.startswith(p) for p in DRIVE_PREFIXES) and CUT_PATH not in was:
                    self.set_kernal_file(menu, was)
                else:
                    self.log(f"[settings] the Kernal file was {was!r}: not a path to put back; it is now {path!r}")

    @contextmanager
    def special_io(self, want: str) -> Iterator[str]:
        """Special IO set to ``want`` for the block and put back after it,
        whatever happened; yields what it was."""
        was = self.set_special_io(want)
        try:
            yield was
        finally:
            if was != want:
                self.set_special_io(was)

    # -- the Multi IO page -----------------------------------------------------------

    def _step(self, now: dict[str, str], name: str, setting: str) -> None:
        """Row ``name``'s key until it shows ``setting``, each press read
        back once the page is drawn again with that row moved; ``now`` takes
        every field as each read shows it, since a step can change another
        row's ``--``. A press that moves nothing raises."""
        row = MULTI_IO_ROWS[name]
        for _ in range(len(row.settings)):
            if _at(now[name], setting):
                return
            before = now[name]
            self._press(bytes([row.key]))
            try:
                now.update(self._settled(f"Multi IO {name} to move on from {before!r}",
                                         lambda shown: shown.get(name, before) != before))
            except ScreenTimeout as e:
                raise SettingsError(f"Multi IO {name} stayed {before!r} after its key: no other setting of it fits "
                                    f"beside the rest ({describe_multi_io(now)})") from e
        if not _at(now[name], setting):
            raise SettingsError(f"Multi IO {name} never showed {setting!r}; last {now[name]!r}")

    def _drive(self, now: dict[str, str], target: Mapping[str, str]) -> dict[str, str]:
        """Keys until the page shows ``target``. Special IO goes On first,
        since the row keys change nothing while it is Off, and Off last; the
        untested-sets row goes to Allow before the services and to Hide after
        them, since hiding untested sets while the set is one clears it. The
        services that go Off go first, in the page's order: the firmware
        skips a step that leaves a set it does not allow, and the tested sets
        are built on TDrive, which that order takes off after SwiftLink and
        the REU (taken off SwiftLink + REU, it would not move). Then the rest
        in ``target``'s order, a row that shows ``--`` after the others, which
        may make room for it."""
        now = dict(now)
        if now[SPECIAL_IO_ROW] != "On":
            self._step(now, SPECIAL_IO_ROW, "On")
        if target[UNTESTED_ROW] == "Allow":
            self._step(now, UNTESTED_ROW, "Allow")
        for name in SERVICES:
            if target[name] == "Off" and not _at(now[name], "Off"):
                self._step(now, name, "Off")
        pending = [n for n in target if n in SERVICES and not _at(now[n], target[n])]
        while pending:
            name = next((n for n in pending if now[n] != NONE_FITS), None)
            if name is None:
                raise SettingsError(f"Multi IO {', '.join(pending)}: {NONE_FITS!r}, no setting fits beside the rest "
                                    f"({describe_multi_io(now)})")
            self._step(now, name, target[name])
            pending.remove(name)
        self._step(now, UNTESTED_ROW, target[UNTESTED_ROW])
        self._step(now, SPECIAL_IO_ROW, target[SPECIAL_IO_ROW])
        wrong = [n for n in target if not _at(now[n], target[n])]
        if wrong:
            raise SettingsError(f"Multi IO {', '.join(f'{n}={target[n]}' for n in wrong)} did not hold: the page "
                                f"shows {describe_multi_io(now)}")
        return now

    def _open_multi_io(self) -> dict[str, str]:
        """``open``, on the Multi IO page only; every field as it shows."""
        self.open()
        if not self.multi_io_page:
            raise SettingsError(f"the TeensyROM page shows Special IO {self.fields[SPECIAL_IO_ROW]!r}: this build "
                                "has no Multi IO page")
        return dict(self.fields)

    def _multi_io_to(self, target_for: Callable[[dict[str, str]], dict[str, str]],
                     found: dict[str, str] | None = None) -> dict[str, str]:
        """The Multi IO page driven to ``target_for`` what it shows when
        opened, which goes into ``found`` before any key; returns that."""
        try:
            was = self._open_multi_io()
            if found is not None:
                found.update(was)
            now = self._drive(was, target_for(was))
            self.log(f"[settings] Multi IO {describe_multi_io(was)} -> {describe_multi_io(now)}")
        finally:
            self.close()
        return was

    @staticmethod
    def _wanted(want: Mapping[str, str], was: Mapping[str, str]) -> dict[str, str]:
        """Special IO On, ``want``'s rows in its order, every other service
        Off, and the untested-sets row as it was unless ``want`` names it."""
        target = {SPECIAL_IO_ROW: "On", **{n: s for n, s in want.items() if n != UNTESTED_ROW}}
        target.update({n: "Off" for n in SERVICES if n not in target})
        target[UNTESTED_ROW] = want.get(UNTESTED_ROW, was[UNTESTED_ROW])
        return target

    @staticmethod
    def _as_was(was: Mapping[str, str]) -> dict[str, str]:
        return {n: "Off" if s == NONE_FITS else s for n, s in was.items()}

    def multi_io_now(self) -> dict[str, str]:
        """Every field of the Multi IO page as it shows, the menu left as it was."""
        try:
            return self._open_multi_io()
        finally:
            self.close()

    def set_multi_io(self, want: Mapping[str, str] | str, found: dict[str, str] | None = None) -> dict[str, str]:
        """Special IO On and exactly ``want``'s services, its rows and
        settings named as ``multi_io_set`` takes them, read back from the
        page; returns every field as it was, which goes into ``found`` too
        before any key, for a caller to put back should this stop partway."""
        want = _multi_io_want(want)
        return self._multi_io_to(lambda was: self._wanted(want, was), found)

    def put_back_multi_io(self, was: Mapping[str, str]) -> None:
        """Every field as ``was`` showed it, Special IO included."""
        self._multi_io_to(lambda now: self._as_was(was))

    @contextmanager
    def multi_io(self, want: Mapping[str, str] | str) -> Iterator[dict[str, str]]:
        """Special IO On with exactly ``want``'s services for the block, and
        every field put back after, whatever happened, a set that stopped
        partway included; yields the fields as they were."""
        want = _multi_io_want(want)
        found: dict[str, str] = {}
        try:
            yield self.set_multi_io(want, found)
        finally:
            if found and any(not _at(found[n], s) for n, s in self._wanted(want, found).items()):
                self.put_back_multi_io(found)
