"""2026-12-19: does a file download at 38400 baud arrive whole under each SwiftLink Special IO?

    treadmill exec --station <id> scripts/2026-12-19-swiftlink-download.py --json -- --io "Swift-Turbo Lite" --prg ccgms-38400.prg --protocol xmodem-crc
    treadmill exec --station <id> scripts/2026-12-19-swiftlink-download.py --json -- --io "Swift-Turbo/Modem" --prg ccgms-38400.prg --protocol punter --kb 64

Firmware: any build whose Special IO list has the name given (Swift-Turbo Lite needs one that has it).
Station: a TR or TR+ on Ethernet, on the same network as this host, real keys on the matrix (the
keyboard board, or a C64 Ultimate's REST keys), video, and a C64 Ultimate with nothing in its drive
A: the download is saved there, as device 8, on a blank disk this script makes. ``--prg`` is a CCGMS
built for a SwiftLink at $DE00 (the firmware's own, in TRMenuFiles/ROMs, as a .prg): the menu's
CCGMS always starts Swift-Turbo/Modem, so the terminal is copied to the SD card and launched from
there, where the saved Special IO applies.

This script is the BBS. It listens on this host, CCGMS dials it with ``atdt``, F3 starts a download
of ``--name``, and the script sends ``--kb`` KB of fixed pseudo-random bytes by ``--protocol``:
Xmodem (128-byte blocks, a checksum), Xmodem-CRC (a CRC-16) or New Punter (blocks of up to 255
bytes with two checksums, after a one-block transfer that carries the file type). Both are
block-and-acknowledge, so the TeensyROM never holds more than a block: what this adds to the burst
in 2026-12-19-swiftlink-lite.py is bytes at the full rate, since CCGMS prints nothing while it
receives, and data that has to be exact, since the terminal checks every block and asks again for
one that fails. So the verdict is the sender's count: ``resent`` is the blocks the terminal refused
or never answered, and it should be 0. The directory CCGMS shows afterwards (F6) gives the file's
size in disk blocks and its type.

The screen is read off the picture while the call is up, so nothing stops the C64 during a
transfer; screen memory is read through the Ultimate only before the call and after NO CARRIER.

The Ultimate's drive A is switched on if it was off, the blank disk is uploaded and mounted, and
afterwards the disk is removed and the drive switched off again if it was off. A drive that already
holds a disk is refused: this replaces nothing. Special IO is put back and the board reset to the
menu on the way out. What stays: the CCGMS .prg on the SD card, under /treadmill, and the uploaded
disk image among the Ultimate's temporary files.

``result`` holds the Special IO and protocol, ``sender`` (``ok``, ``bytes``, ``blocks``,
``resent`` with the first reasons, ``seconds`` and ``bytes_per_s`` from the terminal's first
request to the last acknowledgment, and ``error`` when the transfer stopped), ``screen_after`` (the
rows CCGMS showed when the transfer ended), ``ccgms_blocks`` (the terminal's own ``good`` and
``bad`` counts), ``no_carrier`` after the hang-up, ``directory`` (the file's row: ``blocks``,
``type``) with ``blocks_expected``, ``drive`` (what drive A was and what
was done to it), and ``exit_reset_failed`` when the reset at the end did not reach the menu.
"""

import argparse
import random
import re
import socket
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlencode

import cv2

import treadmill.c64.settings as tr_settings
from treadmill.c64.keys import F3, F6, F7, RETURN
from treadmill.c64.settings import Settings
from treadmill.link.trlink import LinkError

parser = argparse.ArgumentParser()
parser.add_argument("--io", required=True, help="the Special IO to run under, as the Settings page names it")
parser.add_argument("--prg", required=True, type=Path, help="the CCGMS .prg to copy to the SD card and launch")
parser.add_argument("--protocol", required=True, choices=("xmodem", "xmodem-crc", "punter"))
parser.add_argument("--kb", type=int, default=64, help="how much to send")
parser.add_argument("--name", help="the file's name on the disk (default: tm-<protocol>)")
parser.add_argument("--limit", type=float, default=900.0, help="seconds the transfer may take")
opts = parser.parse_args()

LITE = "Swift-Turbo Lite"
MODEM = "Swift-Turbo/Modem"
REMOTE_DIR = "/treadmill"
MOVED_CELLS = 4             # more than a cursor's blink and an unsure video cell or two
POLL_S = 0.3
SETTLE_S = 3.0              # a screen that holds this long has finished drawing
ACCEPT_S = 60.0
HANG_UP_S = 1200.0          # the most the sender keeps the call up once it has finished
SCREEN_MEMORY, SCREEN_CELLS, VIC_MEMORY_SETUP = 0x0400, 1000, 0xD018
DRIVE = "a"
SCRATCH_NAME = "treadmill-scratch.d64"
D64_SECTORS = [21] * 17 + [19] * 7 + [18] * 6 + [17] * 5       # per track, 1 to 35
FILE_SECTOR_BYTES = 254

# -- the senders (no harness names below this line until "the station") ---------------

START_S = 90.0              # the terminal's first request: the file is opened on the disk first
BLOCK_S = 45.0              # an answer to a block: the terminal writes it to the disk before it answers
CODE_S = 4.0                # Punter: the code that answers a code
RETRIES = 10
SOH, EOT, ACK, NAK, CAN = 0x01, 0x04, 0x06, 0x15, 0x18
XMODEM_BLOCK = 128
PUNTER_HEADER = 7
PUNTER_PAYLOAD = 255 - PUNTER_HEADER
PUNTER_PRG = 1              # the file type the first transfer carries: 1 a program, 2 sequential
PUNTER_END_FILLER = 4       # "next length" of a last block: the terminal ignores it, the checksums cover it


class TransferError(Exception):
    pass


class Wire:
    """The connection as bytes, one at a time, with a timeout."""

    def __init__(self, conn: socket.socket):
        self.conn, self.pending = conn, bytearray()

    def read(self, timeout: float) -> int | None:
        if not self.pending:
            self.conn.settimeout(max(timeout, 0.01))
            try:
                chunk = self.conn.recv(256)
            except (socket.timeout, TimeoutError):
                return None
            if not chunk:
                raise TransferError("the TeensyROM closed the connection")
            self.pending += chunk
        return self.pending.pop(0)

    def wait(self, wanted: tuple[int, ...], timeout: float) -> int | None:
        """The first byte of ``wanted`` to arrive; anything else is passed over."""
        end = time.monotonic() + timeout
        while (left := end - time.monotonic()) > 0:
            b = self.read(left)
            if b is None:
                return None
            if b in wanted:
                return b
        return None

    def code(self, wanted: tuple[bytes, ...], timeout: float) -> bytes | None:
        """The first of Punter's three-letter codes in ``wanted`` to arrive, matched on a sliding window."""
        end, window = time.monotonic() + timeout, b""
        while (left := end - time.monotonic()) > 0:
            b = self.read(left)
            if b is None:
                return None
            window = (window + bytes([b]))[-3:]
            if window in wanted:
                return window
        return None

    def send(self, data: bytes) -> None:
        self.conn.sendall(data)


def crc16_xmodem(data: bytes) -> int:
    crc = 0
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def send_xmodem(wire: Wire, data: bytes, stats: dict, mark) -> None:
    """The receiver asks first: C for a CRC-16 on each block, NAK for a checksum."""
    start = wire.wait((ord("C"), NAK), START_S)
    if start is None:
        raise TransferError("the terminal never asked for the first block")
    crc = start == ord("C")
    stats["check"] = "crc-16" if crc else "checksum"
    mark("start")
    total = (len(data) + XMODEM_BLOCK - 1) // XMODEM_BLOCK
    for n in range(1, total + 1):
        payload = data[(n - 1) * XMODEM_BLOCK:n * XMODEM_BLOCK].ljust(XMODEM_BLOCK, b"\x1a")
        tail = crc16_xmodem(payload).to_bytes(2, "big") if crc else bytes([sum(payload) & 0xFF])
        packet = bytes([SOH, n & 0xFF, 0xFF - (n & 0xFF)]) + payload + tail
        for _ in range(RETRIES):
            wire.send(packet)
            answer = wire.wait((ACK, NAK, CAN), BLOCK_S)
            if answer == ACK:
                break
            if answer == CAN:
                raise TransferError(f"the terminal cancelled at block {n}")
            stats["resent"] += 1
            stats["resent_first"].append([n, "nak" if answer == NAK else "no answer"])
        else:
            raise TransferError(f"block {n} was refused {RETRIES} times")
        stats["blocks"], stats["bytes"] = n, min(n * XMODEM_BLOCK, len(data))
    for _ in range(RETRIES):
        wire.send(bytes([EOT]))
        if wire.wait((ACK, NAK, CAN), BLOCK_S) == ACK:
            break
        stats["eot_resent"] = stats.get("eot_resent", 0) + 1
    else:
        raise TransferError("the end of the file was never acknowledged")
    mark("end")


def punter_block(next_length: int, number: int, payload: bytes = b"") -> bytes:
    """Four checksum bytes over what follows them: the next block's whole length, this block's
    number (the high byte $FF on a last block) and the payload. The second pair is an exclusive-or
    into one byte and a 16-bit rotate left, per byte."""
    body = bytes([next_length, number & 0xFF, number >> 8]) + payload
    total = word = 0
    for b in body:
        total = (total + b) & 0xFFFF
        word ^= b << 8
        word = ((word << 1) | (word >> 15)) & 0xFFFF
    return bytes([total & 0xFF, total >> 8, word >> 8, word & 0xFF]) + body


def punter_send(wire: Wire, block: bytes, what: str, stats: dict) -> None:
    """One block, the terminal having said GOO: ACK until it says S/B, the block, then its GOO.
    BAD, or S/B again, is the same block once more."""
    for _ in range(RETRIES):
        for _ in range(RETRIES):
            wire.send(b"ACK")
            if wire.code((b"S/B",), CODE_S):
                break
        else:
            raise TransferError(f"the terminal never said S/B for {what}")
        wire.send(block)
        answer = wire.code((b"GOO", b"BAD", b"S/B"), BLOCK_S)
        if answer == b"GOO":
            return
        if answer is None:
            raise TransferError(f"the terminal never answered {what}")
        stats["resent"] += 1
        stats["resent_first"].append([what, answer.decode()])
    raise TransferError(f"{what} was refused {RETRIES} times")


def punter_end(wire: Wire) -> None:
    """After the GOO for a last block: ACK, its S/B, SYN both ways, then S/B three times."""
    for _ in range(RETRIES):
        wire.send(b"ACK")
        if wire.code((b"S/B",), CODE_S):
            break
    else:
        raise TransferError("the terminal never said S/B at the end of a transfer")
    for _ in range(RETRIES):
        wire.send(b"SYN")
        if wire.code((b"SYN",), CODE_S):
            break
    for _ in range(3):
        wire.send(b"S/B")
        time.sleep(0.4)


def send_punter(wire: Wire, data: bytes, stats: dict, mark) -> None:
    """Two transfers: one eight-byte block with the file type, then the file, which starts with
    a header-only block that says how long the first data block is."""
    if wire.code((b"GOO",), START_S) is None:
        raise TransferError("the terminal never said GOO")
    mark("start")
    punter_send(wire, punter_block(PUNTER_END_FILLER, 0xFFFF, bytes([PUNTER_PRG])), "the file type block", stats)
    punter_end(wire)
    if wire.code((b"GOO",), START_S) is None:
        raise TransferError("the terminal never said GOO for the file")
    chunks = [data[at:at + PUNTER_PAYLOAD] for at in range(0, len(data), PUNTER_PAYLOAD)]
    punter_send(wire, punter_block(PUNTER_HEADER + len(chunks[0]), 0), "block 0", stats)
    for n, chunk in enumerate(chunks, 1):
        last = n == len(chunks)
        next_length = PUNTER_END_FILLER if last else PUNTER_HEADER + len(chunks[n])
        number = (n & 0xFF) | 0xFF00 if last else n
        punter_send(wire, punter_block(next_length, number, chunk), f"block {n}", stats)
        stats["blocks"], stats["bytes"] = n, min(n * PUNTER_PAYLOAD, len(data))
    punter_end(wire)
    mark("end")


class Server(threading.Thread):
    """Takes one connection and sends ``data`` down it by ``protocol`` when the terminal asks."""

    def __init__(self, address: str, data: bytes, protocol: str):
        super().__init__(daemon=True)
        self.data, self.protocol = data, protocol
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.bind((address, 0))
        self.server.listen(1)
        self.port = self.server.getsockname()[1]
        self.accepted, self.done, self.hang_up = threading.Event(), threading.Event(), threading.Event()
        self.marks: dict[str, float] = {}
        self.stats: dict = {"ok": False, "bytes": 0, "blocks": 0, "resent": 0, "resent_first": [], "error": None}

    def run(self) -> None:
        conn = None
        try:
            self.server.settimeout(ACCEPT_S)
            conn, _ = self.server.accept()
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.accepted.set()
            send = send_punter if self.protocol == "punter" else send_xmodem
            send(Wire(conn), self.data, self.stats, lambda name: self.marks.__setitem__(name, time.monotonic()))
            self.stats["ok"] = True
        except (TransferError, OSError) as e:
            self.stats["error"] = f"{type(e).__name__}: {e}"
        finally:
            del self.stats["resent_first"][20:]
            if "start" in self.marks:
                seconds = self.marks.get("end", time.monotonic()) - self.marks["start"]
                self.stats["seconds"] = round(seconds, 1)
                self.stats["bytes_per_s"] = round(self.stats["bytes"] / seconds) if seconds > 0 else None
            self.done.set()
            self.hang_up.wait(HANG_UP_S)
            if conn is not None:
                conn.close()
            self.server.close()


def blank_d64(name: bytes = b"TREADMILL", disk_id: bytes = b"TM") -> bytes:
    """A formatted, empty 35-track disk: the BAM with the directory track's first two sectors
    taken, and an empty first directory sector."""
    image = bytearray(sum(D64_SECTORS) * 256)
    bam = sum(D64_SECTORS[:17]) * 256
    image[bam:bam + 4] = bytes([18, 1, 0x41, 0])
    for track, count in enumerate(D64_SECTORS, 1):
        free, bits = count, (1 << count) - 1
        if track == 18:
            free, bits = count - 2, bits & ~0b11
        at = bam + 4 * track
        image[at:at + 4] = bytes([free, bits & 0xFF, (bits >> 8) & 0xFF, (bits >> 16) & 0xFF])
    image[bam + 0x90:bam + 0xAB] = name.ljust(16, b"\xa0") + b"\xa0\xa0" + disk_id + b"\xa0" + b"2A" + b"\xa0" * 4
    image[bam + 256 + 1] = 0xFF
    return bytes(image)


# -- the station --------------------------------------------------------------------

if hw_keys is None:
    raise SystemExit("no real keys on this station (a keyboard board or a C64 Ultimate's REST keys): CCGMS reads "
                     "the keyboard itself")
u64 = getattr(board, "u64", None)
if u64 is None:
    raise SystemExit("this station has no C64 Ultimate: the download is saved to the Ultimate's drive A")

# treadmill's own list of names gains Swift-Turbo Lite when the firmware that has it is released.
if LITE not in tr_settings.SPECIAL_IO:
    at = tr_settings.SPECIAL_IO.index(MODEM) + 1
    tr_settings.SPECIAL_IO = tr_settings.SPECIAL_IO[:at] + (LITE,) + tr_settings.SPECIAL_IO[at:]

settings = Settings(screen, keys, log=log)
name = (opts.name or f"tm-{opts.protocol}").lower()
payload = b"\x01\x08" + random.Random(0x5357).randbytes(opts.kb * 1024 - 2)      # a load address, then anything
shots = 0


def moved(a, b) -> int:
    return int((a.codes != b.codes).sum())


def memory_text() -> str:
    """Screen memory as text, read through the Ultimate: only with no call up, since the read
    stops the C64 for a moment. Reverse video is dropped and a graphics cell is '#'."""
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


def save(stem: str, r=None, *, memory: bool = False) -> str:
    global shots
    shots += 1
    stem = f"{shots:02d}-{stem}"
    r = r if r is not None else screen.read()
    (artifacts / f"{stem}.screen.txt").write_text("\n".join(r.rows()) + "\n", encoding="utf-8")
    if r.frame is not None:
        cv2.imwrite(str(artifacts / f"{stem}.png"), r.frame.image)
    if memory:
        (artifacts / f"{stem}.mem.txt").write_text(memory_text(), encoding="utf-8")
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


def shows(words: str, timeout: float):
    """The first read whose text has ``words``, or None."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        r = screen.read()
        if words in r.text().lower():
            return r
        time.sleep(POLL_S)
    return None


def type_line(line: str) -> None:
    """Lower case is typed unshifted and upper case shifted, which CCGMS sends as lower and upper case."""
    codes = [ord(c) - 0x20 if c.islower() else ord(c) + 0x80 if c.isupper() else ord(c) for c in line]
    hw_keys.press(bytes(codes + [RETURN]))


def this_host_for(peer: str) -> str:
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect((peer, 9))
        return probe.getsockname()[0]
    finally:
        probe.close()


# -- the Ultimate's drive A -----------------------------------------------------------

def drive_now() -> dict:
    for entry in u64._json("GET", "/v1/drives").get("drives", []):
        if DRIVE in entry:
            return entry[DRIVE]
    raise SystemExit("the C64 Ultimate lists no drive A")


def drive_do(command: str) -> None:
    u64._request("PUT", f"/v1/drives/{DRIVE}:{command}")


def mount_scratch() -> None:
    """The blank disk in the request body: the Ultimate keeps it as a temporary file and mounts that."""
    query = urlencode({"type": "d64", "mode": "readwrite"})
    req = urllib.request.Request(f"{u64.url}/v1/drives/{DRIVE}:mount?{query}", method="POST", data=blank_d64())
    req.add_header("Content-Type", "application/octet-stream")
    req.add_header("Content-Disposition", f'attachment; filename="{SCRATCH_NAME}"')
    if u64.password:
        req.add_header("X-Password", u64.password)
    try:
        with urllib.request.urlopen(req, timeout=30.0) as reply:
            reply.read()
    except urllib.error.HTTPError as e:
        raise SystemExit(f"the C64 Ultimate refused the blank disk: HTTP {e.code} {e.read()[:120]!r}") from None
    except (urllib.error.URLError, OSError) as e:
        raise SystemExit(f"the C64 Ultimate did not take the blank disk ({type(e).__name__})") from None


# -- the download ---------------------------------------------------------------------

def set_protocol(out: dict) -> None:
    hw_keys.press(bytes([F7]))
    for _ in range(4):
        time.sleep(1.5)
        row = next((r for r in memory_text().splitlines() if "rotocol" in r), "")
        shown = row.split("-", 1)[1].strip().lower() if "-" in row else ""
        if shown == opts.protocol:      # the page's own names, in lower case: Punter, Xmodem, Xmodem-CRC
            out["protocol_shown"] = shown
            break
        hw_keys.press(b"P")             # PETSCII p, unshifted
    else:
        save("no-protocol", memory=True)
        raise SystemExit(f"CCGMS's parameter page never showed {opts.protocol!r}")
    hw_keys.press(bytes([RETURN]))
    time.sleep(1.0)


def directory_row(text: str) -> dict | None:
    for row in text.splitlines():
        found = re.search(r'(\d+)\s+"' + re.escape(name) + r'\s*"\s*([a-z]{3})', row.lower())
        if found:
            return {"blocks": int(found.group(1)), "type": found.group(2)}
    return None


result = {"special_io": opts.io, "protocol": opts.protocol, "bytes": len(payload), "name": name,
          "blocks_expected": (len(payload) + FILE_SECTOR_BYTES - 1) // FILE_SECTOR_BYTES}
was = drive_now()
if was.get("image_file"):
    raise SystemExit(f"the Ultimate's drive A holds {was['image_file']!r}: this script mounts its own blank disk "
                     "and replaces nothing")
result["drive"] = {"was_on": bool(was.get("enabled")), "bus_id": was.get("bus_id"), "type": was.get("type")}
server = None
special_io_was = None
try:
    if not was.get("enabled"):
        drive_do("on")
        time.sleep(2.0)
    mount_scratch()
    result["drive"]["mounted"] = drive_now().get("image_file")

    remote = f"{REMOTE_DIR}/{opts.prg.name.lower()}"
    board.link.push_file(opts.prg.read_bytes(), remote, "sd")
    special_io_was = settings.set_special_io(opts.io)
    before = screen.read()
    board.link.launch(remote, "sd")
    r, _, _ = settle(before, 20.0)
    save("ccgms", r)
    set_protocol(result)

    type_line("atc")
    r, _, _ = settle(r, 40.0)
    found = re.search(r"local ip:\s*(\d+\.\d+\.\d+\.\d+)", memory_text().lower())
    if not found:
        save("atc", r, memory=True)
        raise SystemExit("atc showed no Local IP line: is the board on Ethernet?")
    server = Server(this_host_for(found.group(1)), payload, opts.protocol)
    server.start()
    type_line(f"atdt {server.server.getsockname()[0]}:{server.port}")
    if not server.accepted.wait(ACCEPT_S):
        save("no-connection")
        raise SystemExit(f"the TeensyROM did not connect to the sender within {ACCEPT_S:g} s")
    time.sleep(2.0)

    hw_keys.press(bytes([F3]))
    if shows("enter filename", 10.0) is None:
        save("no-filename-prompt")
        raise SystemExit("F3 did not bring CCGMS's filename prompt")
    type_line(name)
    if shows("downloading", 4.0) is None:           # Xmodem carries no file type, so CCGMS asks: (P)rg, (S)eq or (U)sr?
        save("after-filename")
        hw_keys.press(b"P")
        if shows("downloading", 6.0) is None:
            save("no-download")
            raise SystemExit("CCGMS did not start the download after the filename and a file type of p")
    save("started")

    t0, kept = time.monotonic(), 0
    while not server.done.wait(10.0):
        if time.monotonic() - t0 > opts.limit:
            save("limit")
            result["limit_reached"] = True
            break
        if kept < 6:
            kept += 1
            save("during")
    time.sleep(3.0)
    after = screen.read()
    result["screen_after"] = [row.rstrip() for row in after.rows() if row.strip()][-8:]
    save("after", after)
    result["sender"] = dict(server.stats)

    server.hang_up.set()
    lost = shows("no carrier", 60.0)
    result["no_carrier"] = lost is not None
    time.sleep(2.0)
    hw_keys.press(bytes([F6]))
    r, _, _ = settle(screen.read(), 30.0)
    listing = memory_text()
    save("directory", r, memory=True)
    result["directory"] = directory_row(listing)
    counts = re.search(r"good blocks:\s*(\d+).*?bad blocks:\s*(\d+)", listing.lower() + after.text().lower())
    if counts:
        result["ccgms_blocks"] = {"good": int(counts.group(1)), "bad": int(counts.group(2))}
finally:
    if server is not None:
        server.hang_up.set()
    board.reset()
    try:
        board.wait_for_menu()
    except LinkError as e:      # seen once on a C64 Ultimate: the reset out of CCGMS left BASIC's READY.
        log(f"the reset out of CCGMS did not reach the menu ({e}); recovering")
        result["exit_reset_failed"] = str(e)
        board.ensure_menu()
    if special_io_was and special_io_was != opts.io:
        settings.set_special_io(special_io_was)
        result["special_io_put_back"] = special_io_was
    try:
        drive_do("remove")
        if not was.get("enabled"):
            drive_do("off")
        after_drive = drive_now()
        result["drive"]["left_on"] = bool(after_drive.get("enabled"))
        result["drive"]["left_holding"] = after_drive.get("image_file")
    except Exception as e:      # the drive's state is the last thing reported, whatever else went wrong
        result["drive"]["cleanup_error"] = f"{type(e).__name__}: {str(e)[:120]}"
