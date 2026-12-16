"""Installing and removing a TR+'s extension host, ported from the
firmware's bench library (``tools/bench/hostops.py``).

Both operations validate before they erase, so each ends one of two ways:
the board still answering, nothing written, or the port dropping and the
main image coming back with the outcome in its record. The record is
printed twice: on serial as the image starts (``printBoot``, ``VMFail.h``:
``Extension boot: extension host installed (code $30, detail $1c000)``),
which a host that opens the port late misses, and to the C64 at the
menu's first request (``report``: ``Extension: extension host installed
($30/$1c000)``, the detail left off when it is 0); either will do, as in
the firmware's tool. A reboot is not the outcome: a failed install
($31-$34, $3f) and a failed removal ($41) reboot as a good one does, so a
caller reads the record for the one success phrase.

An install is a launch of the .TRH, the menu's own path for one. A removal
has no command over the wire: it is the Installed Extension page's ``u``
and ``y`` (``Settings.uninstall_host``), so the C64 reads its answer, and a
blank slot writes nothing and has the C64 say so (``DoHostUninstall`` in
``FlashUpdate.ino``). Neither enters the extension image, so neither needs
a hand on the board.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

from treadmill.board import Board
from treadmill.c64.menu import LEGEND_ROW1
from treadmill.c64.settings import Settings
from treadmill.errors import TreadmillError
from treadmill.firmware.hexinfo import HOST_NONE, host_line
from treadmill.link import LinkError, TransportError
from treadmill.observe.channels import ScreenChannel, ScreenError

INSTALLED = "extension host installed"     # VmFail::Installed, $30
REMOVED = "extension host removed"         # VmFail::Removed, $40
NOT_INSTALLED = "No extension host is installed."
RECORD = re.compile(r"Extension boot: (.+?) \(code \$([0-9a-f]+), detail \$([0-9a-f]+)\)")
SHOWN = re.compile(r"Extension: (.+?) \(\$([0-9a-f]+)(?:/\$([0-9a-f]+))?\)", re.I)   # the C64's copy
ONLINE = b"is on-line"                     # the main image's start, on a handle Windows kept open
TRH_MAGIC, TRH_HEADER_BYTES = b"TRH1", 64  # VMHostInstall.h's container header
# An install or a removal erases with the port still up, for up to 45 s by the firmware's own
# warning, before it reboots; the firmware's bench tools give it 60.
SETTLE_S = 60.0
REBOOT_S = 120.0                           # from the drop to the menu answering
SHOWN_S = 15.0                             # the C64's copy, once the menu answers: its first request carries it
POLL_S = 0.25


class HostOpsError(TreadmillError):
    pass


@dataclass(frozen=True)
class Record:
    text: str          # VmFail::describe()'s phrase
    code: int
    detail: int
    where: str         # "serial" or "c64"


@dataclass(frozen=True)
class Outcome:
    rebooted: bool
    record: Record | None      # the boot record, after a reboot
    serial: str                # what the board printed from the step on
    screen: str                # the C64's answer to a removal that wrote nothing

    def said(self, phrase: str) -> bool:
        """Case-folded: which case a glyph carries is the screen's."""
        return self.record is not None and self.record.text.lower() == phrase.lower()

    def removed_cleanly(self) -> bool:
        """REMOVED with detail 0: a sector that would not erase still gets
        $40, the slot no longer reading as a host, with the erase's status
        as the detail and part of the payload left in flash."""
        return self.said(REMOVED) and self.record.detail == 0


def boot_record(serial: str) -> Record | None:
    """The last boot record in ``serial``, or None when it holds none."""
    found = list(RECORD.finditer(serial))
    if not found:
        return None
    m = found[-1]
    return Record(m.group(1), int(m.group(2), 16), int(m.group(3), 16), "serial")


def shown_record(rows: list[str]) -> Record | None:
    """The record as the C64 shows it, or None when the screen has none. It
    is longer than a row, so the rows are read as the one line they wrap."""
    m = SHOWN.search("".join(rows))
    if m is None:
        return None
    return Record(m.group(1), int(m.group(2), 16), int(m.group(3) or "0", 16), "c64")


def package_host_line(package: bytes) -> str:
    """What the Installed Extension page names once ``package`` is installed:
    its payload is the slot's image from the slot's base."""
    if len(package) < TRH_HEADER_BYTES or not package.startswith(TRH_MAGIC):
        raise HostOpsError("not a TRH1 package: the firmware would refuse it unwritten")
    return host_line(package[TRH_HEADER_BYTES:])


def install_host(board: Board, screen: ScreenChannel, package: bytes, path: str) -> Outcome:
    """``package`` posted to ``path`` on the card and launched."""
    if not path.lower().endswith(".trh"):
        raise HostOpsError(f"{path}: the firmware routes a host package on its .TRH extension")
    board.link.push_file(package, path, "sd")
    since = time.monotonic()
    board.link.launch(path, "sd")
    if not _dropped(board, since, SETTLE_S):
        return Outcome(False, None, _serial(board, since), _screen_text(screen))
    return _back(board, screen, since)


def remove_host(board: Board, settings: Settings) -> Outcome:
    """Removal from the Installed Extension page. A slot the page calls empty
    should write nothing: the C64's answer is waited for on the screen and
    acknowledged, and the menu left as it was. Any other slot should reboot
    the board, and nothing reads the screen while it erases."""
    since = time.monotonic()
    page = settings.uninstall_host()
    if page.host != HOST_NONE:
        if not _dropped(board, since, SETTLE_S):
            return Outcome(False, None, _serial(board, since), _screen_text(settings.screen))
        return _back(board, settings.screen, since)
    deadline = time.monotonic() + SETTLE_S
    while time.monotonic() < deadline:
        if _gone(board, since):
            return _back(board, settings.screen, since)
        try:
            read = settings.screen.read(exact=True)
        except (LinkError, TransportError, ScreenError):
            read = None
        if read is not None and NOT_INSTALLED in read.text():
            settings.dismiss(NOT_INSTALLED)
            return Outcome(False, None, _serial(board, since), read.text())
        time.sleep(POLL_S)
    raise HostOpsError(f"a removal from an empty slot: neither {NOT_INSTALLED!r} on the C64 "
                       f"nor a reboot within {SETTLE_S:g} s")


def _gone(board: Board, since: float) -> bool:
    stream = board.link.stream
    return stream.ended or ONLINE in stream.tap.since(since)


def _dropped(board: Board, since: float, settle: float) -> bool:
    """The port dropping within ``settle``, or the next image announcing
    itself on the old handle, as ``Board.reconnect_after_drop`` takes it."""
    deadline = time.monotonic() + settle
    while time.monotonic() < deadline:
        if _gone(board, since):
            return True
        time.sleep(POLL_S)
    return False


def _screen_text(screen: ScreenChannel) -> str:
    """The C64's screen beside a step that wrote nothing, for the report."""
    try:
        return screen.read(exact=True).text()
    except (LinkError, TransportError, ScreenError) as e:
        return f"(the screen could not be read: {e})"


def _serial(board: Board, since: float) -> str:
    return board.link.stream.tap.since(since).decode("latin-1", "replace")


def _back(board: Board, screen: ScreenChannel, since: float) -> Outcome:
    """The board found again and its record read, from serial or else from
    the C64, and the menu's listing drawn, so the next keys reach the menu."""
    board.reconnect()
    board.wait_for_menu(REBOOT_S)
    record = boot_record(_serial(board, since))
    shown = ""
    if record is None:
        try:
            read = screen.wait(lambda r: shown_record(r.rows()) is not None, SHOWN_S, exact=True,
                               what="the extension record on the C64")
            shown, record = read.text(), shown_record(read.rows())
        except ScreenError as e:
            shown = str(e)
    screen.wait_text(LEGEND_ROW1.strip(), timeout=REBOOT_S, exact=True)
    return Outcome(True, record, _serial(board, since), shown)
