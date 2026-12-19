"""The TeensyROM menu's Settings pages, driven by keys and read back from the screen.

F8 opens Settings from the main menu (``Source/C64/SettingsMenu``); a digit
picks a page; on page 2, the TeensyROM page, ``a`` steps Special IO to the
next IO handler, its name drawn at row 5 from column 19
(``Pg_TRSettings.asm``), wrapping after the last; SPACE goes back to the
menu. Special IO is a saved setting: it applies from the next launch and
survives a power cycle, so a test that changes it restores it in a finally
(``special_io``). The Kernal Replace file is chosen on the main menu, with
``K`` on a file of the SD card or the USB drive, and the TeensyROM page
shows it on the row after its label (``kernal_file``). ``0`` opens the
Installed Extension page, whose row 5 from column 3 names the extension host
in the slot and whose rows 12-20 list the packages in the SD card's /VMS
(``Pg_InstalledExt.asm``, the firmware's ``VMPackageList.h``); its ``u``,
then ``y``, removes the host (``uninstall_host``). Keys are typed through whatever the station has: the
KERNAL key buffer by DMA on a TR+, else the keyboard board; the page is
read by DMA where the board has it, the names being exact text.
"""

from __future__ import annotations

import re
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Iterator

from treadmill.c64.keys import F8, SPACE, Keys
from treadmill.c64.menu import LEGEND_ROW1, MenuDriver, shown_name
from treadmill.errors import TreadmillError
from treadmill.observe.channels import DEFAULT_TIMEOUT, ScreenChannel

SPECIAL_IO_LABEL = "Special IO:"
KERNAL_FILE_LABEL = "Kernal replace file:"   # the file's path is drawn on the row after it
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
SPECIAL_IO = ("None", "Swift-Turbo/Modem", "MIDI:Datel/Siel", "MIDI:Sequential", "MIDI:Passport/Sent",
              "MIDI:Namesoft IRQ", "512KB REU", "Kernal Replace", "Debug", "REU+USB Mouse/Disk", "GeoRAM",
              "USB Mouse In", "USB Keyboard Out")
# Older firmware names these two without their direction (0.9.1 has USB Mouse). set_special_io takes
# either name and finds either on the page, so a script works on both.
FORMER_NAMES = {"USB Mouse In": "USB Mouse", "USB Keyboard Out": "USB Keyboard"}
CURRENT_NAMES = {former: name for name, former in FORMER_NAMES.items()}
REU = "512KB REU"
KERNAL_REPLACE = "Kernal Replace"


class SettingsError(TreadmillError):
    pass


def _same_file(path: str) -> str:
    """The page shows a file in a folder of the root as ``SD://folder/file``."""
    return re.sub("/+", "/", path)


class Settings:
    def __init__(self, screen: ScreenChannel, keys: Keys | None, *, timeout: float = DEFAULT_TIMEOUT, log=print):
        self.screen = screen
        self.keys = keys
        self.timeout = timeout
        self.log = log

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

    def _settled_special_io(self, other_than: str | None, what: str) -> str:
        """Special IO once two reads in a row show the same name, other than
        ``other_than``. The page prints its labels first and Special IO's name
        only after asking the firmware for the Kernal and REU file names, and
        ``a`` prints the next name over the last a character at a time
        (``Pg_TRSettings.asm``): one read can catch the label with nothing
        after it, or half of each name (the C64C #24, 2026-12-18)."""
        last: list[str | None] = [None]

        def settled(read) -> bool:
            now = self._special_io(read.rows())
            agreed = bool(now) and now != other_than and now == last[0]
            last[0] = now
            return agreed

        read = self.screen.wait(settled, self.timeout, exact=True, what=what)
        return self._special_io(read.rows())

    def open(self) -> str:
        """From the main menu to the TeensyROM page, drawn as far as Special
        IO's name, which comes after the Kernal file's; Special IO as it shows."""
        self._press(bytes([F8]))
        time.sleep(0.5)
        self._press(TR_PAGE)
        return self._settled_special_io(None, "the Settings page with Special IO")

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
        file with the main menu's K key on it; returns the file it was."""
        was = self.kernal_file_now()
        prefix = next((p for p in DRIVE_PREFIXES if path.startswith(p)), None)
        if prefix is None:
            raise SettingsError(f"Kernal file {path!r}: SD: or USB: and a path (Teensy Mem files are not taken)")
        *dirs, name = [part for part in path[len(prefix):].split("/") if part]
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
