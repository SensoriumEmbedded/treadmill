"""2026-12-19: does Swift-Turbo Lite, the SwiftLink Special IO with no browser and one 8 KB receive
block, refuse the browser and take a long burst whole?

    treadmill exec --station <id> scripts/2026-12-19-swiftlink-lite.py --json -- --stage io-list
    treadmill exec --station <id> scripts/2026-12-19-swiftlink-lite.py --json -- --stage set --io "MIDI:Sequential"
    treadmill exec --station <id> scripts/2026-12-19-swiftlink-lite.py --json -- --stage at --io "Swift-Turbo Lite" --prg ccgms-2400.prg
    treadmill exec --station <id> scripts/2026-12-19-swiftlink-lite.py --json -- --stage burst --io "Swift-Turbo Lite" --prg ccgms-2400.prg --kb 64 --listen on
    treadmill exec --station <id> --fw ref=<ref> --define Dbg_SerMem scripts/2026-12-19-swiftlink-lite.py --json -- --stage ram2 --prg ccgms-2400.prg

Firmware: a build whose Special IO list has Swift-Turbo Lite (``io-list`` and ``set`` run on any).
Station: a TR+ on Ethernet, on the same network as this host, with real keys on the matrix (the
keyboard board, or a C64 Ultimate's REST keys) and video. ``--prg`` is a CCGMS built for a SwiftLink
at $DE00 (the firmware's own, in TRMenuFiles/ROMs, as a .prg): the menu's CCGMS always starts
Swift-Turbo/Modem, so the terminal is copied to the SD card and launched from there, where the
saved Special IO applies. While a call is up the screen is read off the picture, so no DMA runs.

``io-list``: the Special IO the Settings page shows, then every name in the order ``a`` steps
through them (it ends on the one it started on), and the Startup Options page's TCP listener.

``set``: Special IO set to ``--io``, the TCP listener to ``--listen``.

``at``: under ``--io``, CCGMS types ``atbrowse`` and ``at?``; every row the screen showed while each
answer printed is kept. ``browser_refused`` is the Lite handler's own line, ``help_names_browser``
whether the help listed the browser command.

``burst``: under ``--io``, CCGMS dials a sender this script runs on this host, which sends ``--kb``
KB as 40-character rows of digits with no line ends: a row's first six digits are its number and
the rest follow from it, so a row that reads whole arrived whole, a byte lost anywhere moves every
later row off column 0, and 40 lost together show as a number skipped. The sender's own send buffer
is kept small, so its timeline (``sender.csv``) is the pace the TeensyROM took the data at. The
screen is read until the sender has finished and NO CARRIER shows. ``rows_missing`` counts the rows
never read whole: at 2400 baud each row is on the screen for seconds and all of them should be
read; at 38400 they pass faster than the screen is read, and the skips, the misaligned rows and
the last screen are what say whether anything was lost. A row counts as read whole with up to
``UNSURE_CELLS`` cells the picture read could not name (a 9 in the last columns, on one station),
and a row caught while the screen scrolls, its left end still its own and its right end already
the next row's, is counted apart as ``scrolling_reads``, not as misaligned. The last screen is
read from screen memory where the station has an Ultimate, once the call is over. With
``--listen on`` the TCP listener is
switched on first (it starts at the next menu start, so the C64 is reset), and the version and
firmware-check commands are sent to it every few seconds while the burst runs, from their own
thread (``remote.csv``): the firmware answers none while it waits for the C64 to take what is
left in its queue after the sender has hung up.

``ram2``: on a build with ``Dbg_SerMem``, the heap the firmware has left in RAM2 (its ``f``
command) with CCGMS running under Swift-Turbo Lite and under Swift-Turbo/Modem. The figure is the
room above the heap's high-water mark, which a free does not always give back, so the Teensy is
restarted before each handler (on a host with no ``teensy_loader_cli`` that writes the same image
again): ``at_menu`` is the reading at the menu after the restart, ``running`` with CCGMS up,
``back_at_menu`` after the reset out of CCGMS, each with ``free`` and ``dir_listing``, the bytes
the SD/USB directory listing holds below the mark; ``taken`` is what ``free`` fell by, and
``lite_leaves_free`` how much more Lite has free than Modem while running. Each ``f`` reply is kept
whole (``*.f.txt``). Special IO is put back afterwards.

The board is reset to the menu on the way out of ``at``, ``burst`` and ``ram2``. Special IO and the
listener stay as ``at``, ``burst`` and ``set`` set them: run ``set`` to put them where they should
be left. The CCGMS .prg stays on the SD card, under /treadmill.
"""

import argparse
import re
import socket
import threading
import time
from pathlib import Path

import cv2

import treadmill.c64.settings as tr_settings
from treadmill.c64.keys import F8, RETURN
from treadmill.c64.settings import NEXT_IO, Settings
from treadmill.link.transport import open_tcp
from treadmill.link.trlink import Link, LinkError

parser = argparse.ArgumentParser()
parser.add_argument("--stage", required=True, choices=("io-list", "set", "at", "burst", "ram2"))
parser.add_argument("--io", help="the Special IO to run under, as the Settings page names it")
parser.add_argument("--prg", type=Path, help="the CCGMS .prg to copy to the SD card and launch")
parser.add_argument("--kb", type=int, default=64, help="burst: how much to send")
parser.add_argument("--listen", choices=("on", "off"), help="the TCP listener, set before the stage runs")
parser.add_argument("--lead", type=float, default=3.0, help="burst: seconds between the connection and the first byte")
parser.add_argument("--remote-every", type=float, default=5.0, help="burst: seconds between remote commands")
opts = parser.parse_args()

LITE = "Swift-Turbo Lite"
MODEM = "Swift-Turbo/Modem"
REMOTE_DIR = "/treadmill"
STARTUP_PAGE = b"3"
LISTENER_LABEL = "Enable TCP Listener:"
TOGGLE_LISTENER = 0x42      # PETSCII b, unshifted
MOVED_CELLS = 4             # more than a cursor's blink and an unsure video cell or two
POLL_S = 0.3
SETTLE_S = 3.0              # a screen that holds this long has finished drawing
ROW_CHARS = 40
ACCEPT_S = 60.0
SEND_CHUNK = 256
SEND_BUFFER = 2048          # this host's send buffer: small, so a blocked send is the TeensyROM's closed window
SCREEN_MEMORY, SCREEN_CELLS, VIC_MEMORY_SETUP = 0x0400, 1000, 0xD018
KEEP_ODD = 12               # screens kept for the rows that did not read as sent
UNSURE_CELLS = 4            # cells of a row the picture read may leave unnamed ('?')

# treadmill's own list of names gains Swift-Turbo Lite when the firmware that has it is released.
if LITE not in tr_settings.SPECIAL_IO:
    at = tr_settings.SPECIAL_IO.index(MODEM) + 1
    tr_settings.SPECIAL_IO = tr_settings.SPECIAL_IO[:at] + (LITE,) + tr_settings.SPECIAL_IO[at:]

settings = Settings(screen, keys, log=log)
u64 = getattr(board, "u64", None)
shots = 0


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


def save(name: str, r, *, memory: bool = False) -> str:
    """``memory`` also reads screen memory through the Ultimate: only with no call up."""
    global shots
    shots += 1
    stem = f"{shots:02d}-{name}"
    (artifacts / f"{stem}.screen.txt").write_text("\n".join(r.rows()) + "\n", encoding="utf-8")
    if r.frame is not None:
        cv2.imwrite(str(artifacts / f"{stem}.png"), r.frame.image)
    exact = memory_text() if memory else None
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


def rows_while(before, timeout: float) -> tuple[list[str], object]:
    """Every row the screen showed from now until it held still, in the order first seen, and the last read."""
    seen: list[str] = []
    t0 = time.monotonic()
    last, last_moved_at, changed = before, t0, False
    while time.monotonic() - t0 < timeout:
        time.sleep(POLL_S)
        now = screen.read()
        at = time.monotonic()
        for row in now.rows():
            if row.strip() and row.rstrip() not in seen:
                seen.append(row.rstrip())
        if moved(before, now) > MOVED_CELLS:
            changed = True
        if moved(last, now) > MOVED_CELLS:
            last_moved_at = at
        last = now
        if changed and at - last_moved_at >= SETTLE_S:
            break
    return seen, last


def type_line(line: str) -> None:
    """Lower case is typed unshifted and upper case shifted, which CCGMS sends as lower and upper case."""
    codes = [ord(c) - 0x20 if c.islower() else ord(c) + 0x80 if c.isupper() else ord(c) for c in line]
    hw_keys.press(bytes(codes + [RETURN]))


def to_menu(out: dict) -> None:
    board.reset()
    try:
        board.wait_for_menu()
    except LinkError as e:      # seen once on a C64 Ultimate: the reset out of CCGMS left BASIC's READY.
        log(f"the reset out of CCGMS did not reach the menu ({e}); recovering")
        out["exit_reset_failed"] = str(e)
        board.ensure_menu()


# -- the Settings pages ---------------------------------------------------------

def io_list() -> list[str]:
    """Every Special IO name in the order the page steps through them, from the one saved."""
    first = settings.open()
    names = [first]
    try:
        now = first
        for _ in range(40):
            keys.press(bytes([NEXT_IO]))
            before = now
            read = screen.wait(lambda r: settings._special_io(r.rows()) not in (None, before), settings.timeout,
                               exact=True, what=f"Special IO to move on from {before!r}")
            now = settings._special_io(read.rows())
            if now == first:
                break
            names.append(now)
    finally:
        settings.close()
    return names


def listener(want: bool | None = None) -> bool:
    """The Startup Options page's TCP listener, set to ``want`` when that differs; returns what it was."""
    def state(rows: list[str]) -> bool | None:
        for row in rows:
            if LISTENER_LABEL in row:
                shown = row.split(LISTENER_LABEL, 1)[1].strip().lower()
                return shown.startswith("on") if shown else None
        return None

    keys.press(bytes([F8]))
    time.sleep(0.5)
    keys.press(STARTUP_PAGE)
    read = screen.wait(lambda r: state(r.rows()) is not None, settings.timeout, exact=True,
                       what="the Startup Options page with the TCP listener")
    was = state(read.rows())
    try:
        if want is not None and want != was:
            keys.press(bytes([TOGGLE_LISTENER]))
            screen.wait(lambda r: state(r.rows()) == want, settings.timeout, exact=True,
                        what=f"the TCP listener to show {'On' if want else 'Off'}")
            log(f"[settings] TCP listener {'On' if was else 'Off'} -> {'On' if want else 'Off'}")
    finally:
        settings.close()
    return was


def apply_listener(out: dict) -> None:
    if opts.listen is None:
        return
    want = opts.listen == "on"
    was = listener(want)
    out["listener"] = {"was": was, "now": want}
    if was != want:             # the listener starts, or stops, at the next menu start
        board.reset()
        board.wait_for_menu()


# -- CCGMS ------------------------------------------------------------------------

def launch_ccgms(out: dict):
    if hw_keys is None:
        raise SystemExit("no real keys on this station (a keyboard board or a C64 Ultimate's REST keys): CCGMS reads "
                         "the keyboard itself")
    if not opts.io or opts.prg is None:
        raise SystemExit("this stage needs --io and --prg")
    remote = f"{REMOTE_DIR}/{opts.prg.name.lower()}"
    board.link.push_file(opts.prg.read_bytes(), remote, "sd")     # board.link: the one name that follows a restart
    out["special_io_was"] = settings.set_special_io(opts.io)
    before = screen.read()
    board.link.launch(remote, "sd")
    r, seconds, _ = settle(before, 20.0)
    log(f"{remote} under {opts.io}: settled after {seconds:.1f} s -> {save('ccgms', r)}")
    return r


def stage_at() -> dict:
    out = {"special_io": opts.io}
    try:
        r = launch_ccgms(out)
        type_line("atbrowse")
        browse_rows, r = rows_while(r, 20.0)
        save("atbrowse", r, memory=True)
        type_line("at?")
        help_rows, r = rows_while(r, 30.0)
        save("at-help", r, memory=True)
        (artifacts / "atbrowse.rows.txt").write_text("\n".join(browse_rows) + "\n", encoding="utf-8")
        (artifacts / "at-help.rows.txt").write_text("\n".join(help_rows) + "\n", encoding="utf-8")
        new_help = [row for row in help_rows if row not in browse_rows]
        out.update(browse_rows=browse_rows, help_rows=new_help,
                   browser_refused=any("browser needs" in row.lower() for row in browse_rows),
                   answered_error=any(row.strip().lower() == "error" for row in browse_rows),
                   help_names_browser=any("browse" in row.lower() for row in new_help))
    finally:
        to_menu(out)
    return out


# -- free RAM2 ----------------------------------------------------------------------

def ram2_free(name: str) -> dict:
    """The firmware's ``f`` report, kept whole in the artifacts: the heap left above its high-water
    mark, and what the SD/USB directory listing holds of the heap below it."""
    reply = dbg.send("f")
    (artifacts / f"{name}.f.txt").write_text(reply, encoding="utf-8")
    free = re.search(r"RAM2 Bytes Free:\s*(\d+)", reply)
    if free is None:
        raise SystemExit(f"the f command's reply has no RAM2 line: {reply[:200]!r}")
    listing = re.search(r"DriveDirMenu\+Filename chars:\s*(\d+)", reply)
    return {"free": int(free.group(1)), "dir_listing": int(listing.group(1)) if listing else None}


def stage_ram2() -> dict:
    if not dbg.available("f"):
        raise SystemExit("this stage needs a build with Dbg_SerMem: --fw ref=<ref> --define Dbg_SerMem")
    out = {}
    was = None
    for io in (LITE, MODEM):
        tag = "lite" if io == LITE else "modem"
        board.restart_teensy()      # a fresh heap for each handler
        entry = {"at_menu": ram2_free(f"{tag}-1-menu")}
        opts.io = io
        try:
            launch_ccgms(entry)
            io_was = entry.pop("special_io_was")
            was = was or io_was
            entry["running"] = ram2_free(f"{tag}-2-running")
            entry["taken"] = entry["at_menu"]["free"] - entry["running"]["free"]
        finally:
            to_menu(entry)
        entry["back_at_menu"] = ram2_free(f"{tag}-3-back")
        out[io] = entry
    if was:
        settings.set_special_io(was)
        out["special_io"] = was
    out["lite_leaves_free"] = out[LITE]["running"]["free"] - out[MODEM]["running"]["free"]
    return out


# -- the burst ----------------------------------------------------------------------

def row_text(n: int) -> str:
    return f"{n:06d}" + "".join(str((n + i) % 10) for i in range(ROW_CHARS - 6))


def read_row(row: str, total_rows: int) -> tuple[int | None, str]:
    """A row of the stream as the picture read it: its number and ``whole``, ``scrolling`` (the
    KERNAL's scroll copies a row from its right end, and a frame can catch it partway: the left
    cells this row's, the right cells the next one's) or ``odd``. (None, "") for any other row."""
    if not re.fullmatch(r"\d{6}[\d?]{34}", row) or row.count("?") > UNSURE_CELLS:
        return None, ""
    n = int(row[:6])

    def reads_as(expected: str) -> bool:
        return all(c in ("?", e) for c, e in zip(row, expected))

    if n < total_rows and reads_as(row_text(n)):
        return n, "whole"
    for first in (n - 1, n):
        if first >= 0 and any(reads_as(row_text(first)[:k] + row_text(first + 1)[k:]) for k in range(1, ROW_CHARS)):
            return n, "scrolling"
    return n, "odd"


class Sender(threading.Thread):
    """Takes one connection and sends ``data`` down it, noting when each piece was taken."""

    def __init__(self, address: str, data: bytes, lead: float):
        super().__init__(daemon=True)
        self.data, self.lead = data, lead
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.bind((address, 0))
        self.server.listen(1)
        self.port = self.server.getsockname()[1]
        self.accepted, self.finished = threading.Event(), threading.Event()
        self.timeline: list[tuple[float, int]] = []
        self.error: str | None = None
        self.closed_by_peer_s: float | None = None

    def run(self) -> None:
        try:
            self.server.settimeout(ACCEPT_S)
            conn, _ = self.server.accept()
            conn.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, SEND_BUFFER)
            self.accepted.set()
            time.sleep(self.lead)
            t0 = time.monotonic()
            for at in range(0, len(self.data), SEND_CHUNK):
                conn.sendall(self.data[at:at + SEND_CHUNK])
                self.timeline.append((time.monotonic() - t0, min(at + SEND_CHUNK, len(self.data))))
            conn.shutdown(socket.SHUT_WR)
            self.finished.set()
            conn.settimeout(600.0)
            while conn.recv(256):       # the TeensyROM closes its end once the C64 has taken everything
                pass
            self.closed_by_peer_s = time.monotonic() - t0
            conn.close()
        except OSError as e:
            self.error = f"{type(e).__name__}: {e}"
        finally:
            self.finished.set()
            self.server.close()


class RemoteAsker(threading.Thread):
    """Sends the firmware-check and version commands to the board's TCP listener every ``every``
    seconds, on its own thread: a command the board does not answer waits out its timeouts, and
    the screen has to be read meanwhile."""

    def __init__(self, address: str, every: float):
        super().__init__(daemon=True)
        self.link, self.every = Link(open_tcp(address)), every
        self.stop, self.t0 = threading.Event(), time.monotonic()
        self.log: list[dict] = []

    def run(self) -> None:
        while not self.stop.wait(self.every):
            sent = time.monotonic()
            entry = {"at_s": round(sent - self.t0, 1)}
            try:
                image, version = self.link.fw_check(), self.link.version()
                entry["ok"] = image == "main" and "TeensyROM" in version
            except LinkError as e:
                entry.update(ok=False, error=str(e)[:80])
            entry["took_s"] = round(time.monotonic() - sent, 2)
            self.log.append(entry)


def this_host_for(peer: str) -> str:
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect((peer, 9))
        return probe.getsockname()[0]
    finally:
        probe.close()


def board_address(r) -> str | None:
    text = memory_text() or "\n".join(r.rows())
    found = re.search(r"local ip:\s*(\d+\.\d+\.\d+\.\d+)", text.lower())
    return found.group(1) if found else None


def stage_burst() -> dict:
    total_rows = opts.kb * 1024 // ROW_CHARS
    stream = b"\r" + "".join(row_text(n) for n in range(total_rows)).encode("ascii")
    out = {"special_io": opts.io, "bytes": len(stream), "rows": total_rows}
    remote = None
    try:
        apply_listener(out)
        r = launch_ccgms(out)
        type_line("atc")
        r, seconds, _ = settle(r, 40.0)
        save("atc", r, memory=True)
        address = board_address(r)
        if address is None:
            raise SystemExit("atc showed no Local IP line: is the board on Ethernet?")
        sender = Sender(this_host_for(address), stream, opts.lead)
        sender.start()
        if opts.listen == "on":
            remote = RemoteAsker(address, opts.remote_every)
            out["remote_before"] = remote.link.fw_check()
        type_line(f"atdt {sender.server.getsockname()[0]}:{sender.port}")
        if not sender.accepted.wait(ACCEPT_S):
            save("no-connection", screen.read())
            raise SystemExit(f"the TeensyROM did not connect to the sender within {ACCEPT_S:g} s: {sender.error or ''}")

        seen: set[int] = set()
        skips, misaligned, scrolling, odd_kept = [], 0, 0, 0
        first_at = last_at = None
        t0 = time.monotonic()
        if remote is not None:
            remote.t0 = t0
            remote.start()
        limit = opts.lead + 180.0 + len(stream) * 10 / 1200       # a 2400-baud burst twice over, and then some
        last, still_since, carrier_lost = None, t0, False
        while time.monotonic() - t0 < limit:
            time.sleep(POLL_S)
            now = screen.read()
            at = time.monotonic()
            prev, odd = None, False
            for row in now.rows():
                n, how = read_row(row, total_rows)
                if how == "whole":
                    if prev is not None and n > prev + 1:
                        skips.append([prev, n])
                        odd = True
                    if n not in seen:
                        last_at = at - t0
                        first_at = first_at if first_at is not None else last_at
                    seen.add(n)
                    prev = n
                    continue
                prev = None
                if how == "scrolling":
                    scrolling += 1
                elif how == "odd":
                    misaligned += 1
                    odd = True
            if odd and odd_kept < KEEP_ODD:
                odd_kept += 1
                save("odd", now)
            if last is not None and moved(last, now) > MOVED_CELLS:
                still_since = at
            last = now
            carrier_lost = "no carrier" in now.text().lower()
            if sender.finished.is_set() and carrier_lost and at - still_since >= SETTLE_S:
                break
        took = time.monotonic() - t0
        remote_log = []
        if remote is not None:
            remote.stop.set()
            remote.join(20.0)
            remote_log = list(remote.log)

        final = screen.read()
        stem = save("final", final, memory=True)
        exact = (memory_text() or "\n".join(final.rows())).splitlines()
        tail = [int(row[:6]) for row in exact if re.fullmatch(r"\d{40}", row) and int(row[:6]) < total_rows
                and row == row_text(int(row[:6]))]
        tail_bad = [row for row in exact if re.fullmatch(r"\d{40}", row) and row != row_text(int(row[:6]) % 1000000)]
        (artifacts / "sender.csv").write_text("seconds,bytes\n" + "".join(f"{t:.3f},{n}\n" for t, n in sender.timeline),
                                              encoding="utf-8")
        missing = sorted(set(range(total_rows)) - seen)
        sent_s = sender.timeline[-1][0] if sender.timeline else None
        out.update(
            watch_s=round(took, 1), ended="no carrier" if carrier_lost else "timeout", final=stem,
            rows_read_whole=len(seen), rows_missing=len(missing), first_missing=missing[:20],
            skips=skips[:20], misaligned_reads=misaligned, scrolling_reads=scrolling, odd_screens_kept=odd_kept,
            first_row_s=None if first_at is None else round(first_at, 1),
            last_row_s=None if last_at is None else round(last_at, 1),
            last_screen_rows=[tail[0], tail[-1]] if tail else None, last_screen_consecutive=tail == list(range(
                tail[0], tail[0] + len(tail))) if tail else None, last_screen_misaligned=len(tail_bad),
            last_row_is_final=bool(tail) and tail[-1] == total_rows - 1,
            sender={"error": sender.error, "sent_all_s": None if sent_s is None else round(sent_s, 1),
                    "bytes_handed_over": sender.timeline[-1][1] if sender.timeline else 0,
                    "longest_wait_s": round(max((b[0] - a[0] for a, b in zip(sender.timeline, sender.timeline[1:])),
                                                default=0.0), 2),
                    "first_8k_s": next((round(t, 1) for t, n in sender.timeline if n >= 8192), None),
                    "first_16k_s": next((round(t, 1) for t, n in sender.timeline if n >= 16384), None),
                    "closed_by_board_s": None if sender.closed_by_peer_s is None else round(sender.closed_by_peer_s, 1)},
            remote={"asked": len(remote_log), "answered": sum(1 for e in remote_log if e["ok"]),
                    "slowest_answer_s": max((e["took_s"] for e in remote_log if e["ok"]), default=None),
                    "last_answer_before_a_failure_s": max((e["at_s"] for e in remote_log if e["ok"] and e["at_s"] < min(
                        (f["at_s"] for f in remote_log if not f["ok"]), default=0.0)), default=None),
                    "failures": [e for e in remote_log if not e["ok"]][:20]} if remote is not None else None)
        if remote is not None:
            (artifacts / "remote.csv").write_text("seconds,ok,took_s,error\n" + "".join(
                f"{e['at_s']},{e['ok']},{e['took_s']},{e.get('error', '')}\n" for e in remote_log), encoding="utf-8")
            try:
                out["remote_after"] = remote.link.fw_check()
            except LinkError as e:
                out["remote_after"] = f"failed: {e}"
    finally:
        if remote is not None:
            remote.stop.set()
            remote.link.close()
        to_menu(out)
    return out


if opts.stage == "io-list":
    names = io_list()
    result = {"version": board.banner.version, "built": getattr(board.banner, "built", None), "special_io": names[0],
              "order": names, "lite_follows_modem": LITE in names and names[names.index(LITE) - 1] == MODEM,
              "tcp_listener": listener()}
elif opts.stage == "set":
    result = {"version": board.banner.version}
    if opts.io:
        result["special_io_was"] = settings.set_special_io(opts.io)
        result["special_io"] = opts.io
    apply_listener(result)
elif opts.stage == "at":
    result = stage_at()
elif opts.stage == "ram2":
    result = stage_ram2()
else:
    result = stage_burst()
