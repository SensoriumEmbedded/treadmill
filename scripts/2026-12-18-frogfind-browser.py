"""2026-12-18: what does the TeensyROM web browser show for a site's pages, FrogFind 2.0's first?

    treadmill exec --station <id> scripts/2026-12-18-frogfind-browser.py --json -- --launch --line "u frogfind.com" --leave
    treadmill exec --as-is --station <id> scripts/2026-12-18-frogfind-browser.py --json -- --line "3"

Firmware: 0.9.1 or later, any build with the built-in CCGMS and the browser.
Station: a TR or TR+ on Ethernet with a route to the internet, real keys on
the matrix (the keyboard board, or a C64 Ultimate's REST keys) and video.
The screen is read off the picture, so the TR runs no DMA while a page
loads; on a C64 Ultimate the settled screen is also read from screen memory
through the Ultimate's REST, which gives the exact text.

``--launch`` starts CCGMS from the TeensyROM menu and types ``atc`` and
``atbrowse``. Each ``--line`` is typed into the browser as it is (``u
host/path``, a link number, ``s term``), then the page is followed to its
pause or finish line, RETURN pressed at each pause up to ``--pages`` times.
``--gap`` seconds pass between lines, since each one is a request to
someone's server. Every settled screen is written under the artifacts
folder: the video read (``.screen.txt``), the frame (``.png``) and, on a
C64 Ultimate, screen memory as text (``.mem.txt``).

``--leave`` leaves the browser running, so the next call (``--as-is``,
without ``--launch``) can follow a link the last one showed. Without it the
board is reset to the menu on the way out.

``result`` holds the firmware version and, per line, each page's file name,
whether it ended at ``pause``, ``finished`` or a ``timeout``, and the
seconds it took to get there; and ``exit_reset_failed`` when the reset at the
end did not reach the menu.
"""

import argparse
import re
import time

import cv2

from treadmill.c64.keys import RETURN
from treadmill.link.trlink import LinkError

parser = argparse.ArgumentParser()
parser.add_argument("--launch", action="store_true", help="launch CCGMS from the menu, then atc and atbrowse")
parser.add_argument("--line", action="append", default=[], help="a line to type into the browser (repeatable)")
parser.add_argument("--pages", type=int, default=4, help="the most RETURNs to page through after a line")
parser.add_argument("--gap", type=float, default=25.0, help="seconds between lines")
parser.add_argument("--timeout", type=float, default=60.0, help="seconds a page may take to reach its prompt line")
parser.add_argument("--leave", action="store_true", help="leave the browser running on the way out")
opts = parser.parse_args()

CCGMS = "/Utilities/CCGMS 2021 Term       +SwiftLink "     # MainMenuItems.h: the name, its spaces included
MIN_VERSION = (0, 9, 1)
MOVED_CELLS = 4         # more than a cursor's blink and an unsure video cell or two
POLL_S = 0.5
SETTLE_S = 3.0          # a screen that holds this long has finished drawing
SCREEN_MEMORY, SCREEN_CELLS, VIC_MEMORY_SETUP = 0x0400, 1000, 0xD018

if hw_keys is None:
    raise SystemExit("no real keys on this station (a keyboard board or a C64 Ultimate's REST keys): CCGMS reads "
                     "the keyboard itself")
found = re.search(r"v(\d+)\.(\d+)(?:\.(\d+))?", board.banner.version or "")
if not found or tuple(int(n or 0) for n in found.groups()) < MIN_VERSION:
    raise SystemExit(f"the board runs {board.banner.version!r}: this wants 0.9.1 or later")
u64 = getattr(board, "u64", None)
shots = len(list(artifacts.glob("*.screen.txt")))


def moved(a, b) -> int:
    return int((a.codes != b.codes).sum())


def memory_text() -> str | None:
    """Screen memory as text, read through the Ultimate. Reverse video is dropped and a graphics cell is '#'."""
    if u64 is None:
        return None
    lower = bool(u64.read_memory(VIC_MEMORY_SETUP, 1)[0] & 0x02)
    cells = u64.read_memory(SCREEN_MEMORY, SCREEN_CELLS)

    def char(code: int) -> str:
        c = code & 0x7F
        if c == 0:
            return "@"
        if c <= 26:
            return chr((ord("a") if lower else ord("A")) + c - 1)
        if c <= 31:
            return "[\\]^_"[c - 27]
        if c <= 63:
            return chr(c)
        if lower and 65 <= c <= 90:
            return chr(c)
        return "#"
    return "\n".join("".join(char(c) for c in cells[r:r + 40]) for r in range(0, SCREEN_CELLS, 40)) + "\n"


def save(name: str, r) -> str:
    global shots
    shots += 1
    stem = f"{shots:02d}-{name}"
    (artifacts / f"{stem}.screen.txt").write_text("\n".join(r.rows()) + "\n", encoding="utf-8")
    if r.frame is not None:
        cv2.imwrite(str(artifacts / f"{stem}.png"), r.frame.image)
    exact = memory_text()
    if exact is not None:
        (artifacts / f"{stem}.mem.txt").write_text(exact, encoding="utf-8")
    return stem


def settle(before, timeout: float):
    """The screen once it has changed from ``before`` and then held for SETTLE_S: (read, seconds, changed)."""
    t0 = time.monotonic()
    last, last_moved_at, changed = before, t0, False
    while time.monotonic() - t0 < timeout:
        time.sleep(POLL_S)
        now = screen.read()
        at = time.monotonic()
        if moved(before, now) > MOVED_CELLS:
            changed = True
        if moved(last, now) > MOVED_CELLS:
            last_moved_at = at
        last = now
        if changed and at - last_moved_at >= SETTLE_S:
            return now, at - t0, True
    return last, time.monotonic() - t0, changed


def prompt(r) -> str | None:
    """Which of the browser's two prompt lines is the last thing on the screen, if either."""
    rows = [row.strip().lower() for row in r.rows() if row.strip()]
    last = rows[-1] if rows else ""
    return "finished" if last.startswith("finished (") else "pause" if last.startswith("pause (ret") else None


def wait_page(before, timeout: float):
    """The screen once the browser has drawn a prompt line under something new: (read, seconds, end). A page that
    never gets there (an error line, a server that does not answer) is a ``timeout``."""
    t0 = time.monotonic()
    last = before
    while time.monotonic() - t0 < timeout:
        time.sleep(POLL_S)
        last = screen.read()
        end = prompt(last)
        if end and moved(before, last) > MOVED_CELLS:
            time.sleep(1.0)
            again = screen.read()
            if prompt(again) == end and moved(last, again) <= MOVED_CELLS:
                return again, time.monotonic() - t0, end
    return last, time.monotonic() - t0, "timeout"


def type_line(line: str) -> None:
    """Lower case is typed unshifted and upper case shifted, which the browser reads as lower and upper case."""
    codes = [ord(c) - 0x20 if c.islower() else ord(c) + 0x80 if c.isupper() else ord(c) for c in line]
    hw_keys.press(bytes(codes + [RETURN]))


def browse(line: str, tag: str) -> list[dict]:
    pages = []
    before = screen.read()
    type_line(line)
    for page in range(1, opts.pages + 2):
        r, seconds, end = wait_page(before, opts.timeout)
        stem = save(f"{tag}-p{page}", r)
        pages.append({"file": stem, "end": end, "settled_s": round(seconds, 1)})
        log(f"{line!r} page {page}: {end} after {seconds:.1f} s -> {stem}")
        if end != "pause" or page > opts.pages:
            break
        before = r
        hw_keys.press(bytes([RETURN]))
    return pages


result = {"version": board.banner.version, "lines": []}
try:
    if opts.launch:
        before = screen.read()
        link.launch(CCGMS, "teensy")
        r, _, _ = settle(before, 20.0)
        for line, wait in (("atc", 40.0), ("atbrowse", 40.0)):
            type_line(line)
            r, seconds, _ = settle(r, wait)
            log(f"{line}: settled after {seconds:.1f} s -> {save(line, r)}")
    for n, line in enumerate(opts.line):
        if n or opts.launch:
            time.sleep(opts.gap)
        slug = re.sub(r"[^a-z0-9]+", "-", line.lower()).strip("-")[:30] or "line"
        result["lines"].append({"line": line, "pages": browse(line, slug)})
finally:
    if not opts.leave:
        board.reset()
        try:
            board.wait_for_menu()
        except LinkError as e:      # seen once on a C64 Ultimate: the reset out of CCGMS left BASIC's READY.
            log(f"the reset out of CCGMS did not reach the menu ({e}); recovering")
            result["exit_reset_failed"] = str(e)
            board.ensure_menu()
