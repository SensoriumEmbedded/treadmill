"""``Link``: the commands a TeensyROM answers, over a ``ByteStream``.

The main image answers everything here. The minimal image answers reset,
launch, version and the firmware check and fails the rest with ``Busy!``.
The extension image runs with USB off and answers nothing. Reading and
writing C64 memory also needs a TR+ running its main image, and the link
refuses those commands until a probe has shown that: a plain TR's firmware
would read their address and length bytes as further commands.

Ported from the TeensyROM MCP server's ``tools/mcp/lib/trlink.mjs`` with the
bench library's extras (keys, screen, pause, get file).
"""

from __future__ import annotations

import json
import re
import struct
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Callable, Iterator

from treadmill.c64.screen import (
    C128_RESET, CIA2_PORT_A, KEYBUF, KEYBUF_128, KEYBUF_SIZE, KEYCOUNT, KEYCOUNT_128, RESET_VECTOR,
    SCREEN_BYTES, VIC_MEMPTR, charset_in, screen_address, screen_rows,
)
from treadmill.errors import TreadmillError
from treadmill.link.banner import TR_PLUS, Banner, parse_banner
from treadmill.link.protocol import (
    ACK, BAD_SID, C64_PAUSE_OFF, C64_PAUSE_ON, DELETE_FILE, DIR_END, DIR_START, DRIVES, FAIL, FW_CHECK,
    GET_DIR_NDJSON, GET_FILE, GOOD_SID, IMAGES, LAUNCH_FILE, MENU_ONLY, PING, POST_FILE, READ_C64_MEM,
    RESET_C64, SNOOP_TAP, SPANS_LOCKED, SPANS_MAX, STATS_TRAILER_BYTES, VERSION_INFO, WRITE_C64_MEM, WRITE_C64_SPANS,
    ProtocolError, board_reply, checksum, from_board, path_field, to_board,
)
from treadmill.link.transport import LOSS_UNIT, ByteStream

REPLY_BYTES = 2
REPLY_S = 5.0
DRAIN_S = 0.3
FW_CHECK_S = 3.0
POST_DATA_S = 180.0
POST_CHUNK = 0x10000     # bytes a write: the port's 5 s write_timeout covers one write, and a 4 MB body
                         # in one write outlasted it (TR+, 250425 C64 with a Kawari, 2026-12-13)
SPANS_DATA_S = 30.0
GET_DATA_S = 180.0
# How long the board may go quiet inside data of known length before what came is all there is: it
# gives a file up itself after 2 s with no progress (SendFileData, FileTransfer.ino).
DATA_QUIET_S = 2.5
# How many times such data is read when Windows loses some of it (transport.py's BULK_READ): two in a row
# lost some in 80 files read just after power-ons, never three. A try that does costs about 3.5 s.
READ_TRIES = 8
LISTING_S = 120.0
TRAILER_S = 0.3
TEXT_REPLY = (5.0, 0.3, 30.0)    # first byte, idle, total
# The last line of a reply that has one, so the read ends there and not 300 ms of quiet later
# (SerUSBIO.ino and Min_SerUSBIO.ino): the main image's banner ends on its Boot: line, MinimalBoot's,
# which has none, on its UID line, and the ready line on "ready!". A reply of another shape, as an
# older build's may be, still ends on the idle.
BANNER_END = re.compile(rb"\n[ \t]*Boot: [^\r\n]*\r?\n")
MINIMAL_BANNER_END = re.compile(rb"\(minimal\).*?UID: \d+\r?\n", re.S)
READY_END = re.compile(rb"ready!\r?\n")
FAIL_TEXT = (1.0, 0.1, 2.0)
KEYBUF_DRAIN_S = 5.0
# With drain_when_pending, how long stray bytes may keep arriving before a command is refused: a
# board printing the same line in a loop would otherwise have its text read as the reply.
FLOOD_S = 2.0
# After a failed transfer the board discards what the sender still owed until a second passes with
# nothing arriving (ControlComms.md, under Write C64 Memory Spans; PostFile does the same), and a
# command sent inside that second is discarded with it.
DISCARD_QUIET_S = 1.2
# Sent on their own whenever a SID's header is parsed, the menu's startup SID partway through a boot
# included (ControlComms.md): never the reply a command is waiting for.
ASYNC_TOKENS = (GOOD_SID, BAD_SID)
# loop() can serve BtnPressed or a status the C64 wrote between a command's arrival and its reply, so
# whole lines of text ('Button detected', '?Stat: c3') can come where the reply should (seen on the
# bench in front of a DMA read's Ack). A line's rest arrives with its first bytes. Only a value that is
# not the token waited for is read as text, and the one printable token, DirStart, is only ever waited for.
LINE_REST_S = 0.3
LINE_MAX = 256
PRINTABLE = range(0x20, 0x7F)


class LinkError(TreadmillError):
    """The board did not do what was asked."""


class Refused(LinkError):
    """The board answered FailToken; ``text`` is its own explanation."""

    def __init__(self, what: str, text: str):
        super().__init__(f"{what}: the board refused it" + (f": {text}" if text else ""))
        self.text = text


class NoReply(LinkError):
    pass


class NotAllowed(LinkError):
    """A command the link refuses to send to this board (DMA on a plain TR)."""


def drive_number(name: str | int) -> int:
    if isinstance(name, int):
        return name
    if name in DRIVES:
        return DRIVES[name]
    raise LinkError(f"drive {name!r}: use {', '.join(DRIVES)}")


@dataclass(frozen=True)
class ScreenDump:
    address: int
    charset: str
    codes: bytes
    rows: list[str]


@dataclass(frozen=True)
class Probe:
    image: str | None          # main | minimal | None (nothing answered)
    banner: Banner | None

    @property
    def dma(self) -> bool:
        return self.image == "main" and self.banner is not None and self.banner.kind == TR_PLUS


@dataclass
class SnoopTake:
    """One SnoopTapToken reply: the counts since the last take and the ring, oldest first, as
    (ARM cycle stamp, address, data, info) per entry (docs/ControlComms.md, "Snoop Tap")."""
    hz: int
    recorded: int
    skipped: int
    page_cycles: int
    triggered: bool
    entries: list[tuple[int, int, int, int]]


SNOOP_HEADER = struct.Struct("<IIIIBH")
SNOOP_ENTRY = struct.Struct("<IHBB")
SNOOP_TAKE, SNOOP_ARM, SNOOP_STOP, SNOOP_AGAIN = 0, 1, 2, 3
SNOOP_NO_ENTRIES = 0x80     # added to a mode: the reply is its counts alone
# A Remote Launch loads the file, then resets the C64 and releases it; a C128 whose bus sees DMA
# in the first ~80 ms after that release can hang its boot (Constraints.md), and the load comes
# first, so the hold runs from the launch's ack. Board.reset's own hold covers a plain reset.
C128_LAUNCH_HOLD_S = 1.0


def _end_of(pattern: re.Pattern[bytes], data: bytes) -> int:
    m = pattern.search(data)
    return m.end() if m else 0


def _banner_end(data: bytes) -> int:
    return _end_of(BANNER_END, data) or _end_of(MINIMAL_BANNER_END, data)


class _LostOnTheWay(LinkError):
    """The board sent all of it and whole USB packets are missing: worth reading again."""


class Link:
    def __init__(self, stream: ByteStream, *, dma_allowed: bool = False,
                 on_unsolicited: Callable[[bytes], None] | None = None):
        self._s = stream
        self.dma_allowed = dma_allowed
        self.c128 = False
        self.dma_hold_until = 0.0          # no DMA command before this (a C128 after a launch)
        self._on_unsolicited = on_unsolicited or (lambda data: None)
        # False: every command first waits out its drain time and discards what came. True: a
        # command goes at once when nothing is waiting, else after the stray bytes have stopped.
        self.drain_when_pending = False
        self.reply_s = REPLY_S             # how long a command's reply is awaited (patient())
        self.rereads: list[str] = []       # reads that lost data on the way and were made again

    @contextmanager
    def patient(self, seconds: float) -> Iterator[None]:
        """Replies awaited up to ``seconds`` inside the block: the board
        answers no command while its main loop loads a large card directory,
        which took over 5 s on a 0.9.1 TR+."""
        before, self.reply_s = self.reply_s, seconds
        try:
            yield
        finally:
            self.reply_s = before

    # -- lifecycle ----------------------------------------------------------

    @property
    def stream(self) -> ByteStream:
        return self._s

    def close(self) -> None:
        self._s.close()

    def __enter__(self) -> "Link":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- identity --------------------------------------------------------

    def fw_check(self) -> str | None:
        """'main', 'minimal', or None when nothing answered (an extension image,
        or no board). Reads past anything the board says unprompted."""
        self._send(to_board(FW_CHECK))
        replies = [board_reply(t) for t in IMAGES]
        seen = self._s.read_until_any(replies, FW_CHECK_S)
        if seen is None:
            return None
        if len(seen) > REPLY_BYTES:
            self._on_unsolicited(seen[:-REPLY_BYTES])
        return IMAGES[from_board(seen[-REPLY_BYTES:])]

    def version(self) -> str:
        self._send(to_board(VERSION_INFO))
        self._ack("version")
        return self._s.read_idle(*TEXT_REPLY, end=_banner_end).decode("latin-1")

    def banner(self) -> Banner:
        return parse_banner(self.version())

    def probe(self) -> Probe:
        """Which image and board this is; afterwards DMA commands are allowed
        exactly when the board is a TR+ running its main image."""
        image = self.fw_check()
        banner = self.banner() if image else None
        probe = Probe(image, banner)
        self.dma_allowed = probe.dma
        if banner and banner.machine:
            self.c128 = banner.machine == "C128"
        return probe

    def ping(self) -> str:
        """The ready line ('TeensyROM+ v0.9 ready!'); raises Refused('Busy!')
        once a launched program's handler has replaced the menu's."""
        self._send(to_board(PING))
        head = self._s.read(REPLY_BYTES, REPLY_S)
        if len(head) < REPLY_BYTES:
            raise NoReply("ping: no reply from the board")
        if from_board(head) == FAIL:
            raise Refused("ping", self._fail_text())
        rest = self._s.read_idle(*TEXT_REPLY, end=lambda b: max(_end_of(READY_END, head + b) - len(head), 0))
        return (head + rest).decode("latin-1").strip()

    # -- control ---------------------------------------------------------

    def reset(self, *, through_noise: bool = False) -> str:
        """Reset the C64 to the menu. Answers with text lines, not an Ack; from
        the minimal image this restarts the board, so the port may drop.
        ``through_noise`` sends it whatever the board is sending: a board
        printing in a loop until its C64 resets never goes quiet for the
        drain, and the reply is read once the loop's output stops."""
        if through_noise:
            self._s.write(to_board(RESET_C64))
        else:
            self._send(to_board(RESET_C64))
        return self._s.read_idle(*TEXT_REPLY).decode("latin-1").strip()

    def pause(self, on: bool, *, drain: float = DRAIN_S) -> None:
        """``drain`` as for ``read_memory``."""
        self._send(to_board(C64_PAUSE_ON if on else C64_PAUSE_OFF), drain)
        self._ack("pause" if on else "resume")

    def launch(self, path: str, drive: str | int = "sd") -> None:
        target = bytes([drive_number(drive)]) + path_field(path)
        self._send(to_board(LAUNCH_FILE))
        self._ack("launch")
        self._s.write(target)
        self._ack(f"launch {path}")
        if self.c128:
            self.dma_hold_until = time.monotonic() + C128_LAUNCH_HOLD_S

    # -- memory (TR+ main image only) --------------------------------------

    def _require_dma(self, what: str) -> None:
        if not self.dma_allowed:
            raise NotAllowed(f"{what}: DMA commands need a TeensyROM+ running its main image; "
                             "probe() first, and never send them to a plain TR")
        left = self.dma_hold_until - time.monotonic()
        if left > 0:
            time.sleep(left)

    def read_memory(self, address: int, length: int, *, drain: float = DRAIN_S) -> bytes:
        """``drain``: how long to wait for stray bytes before the command. A
        caller that knows nothing is in flight can read many times faster."""
        self._require_dma(f"read of ${address:04X}")

        def once() -> bytes:
            self._send(to_board(READ_C64_MEM) + to_board(address) + to_board(length), drain)
            self._ack(f"read of ${address:04X}")
            data = self._s.read(length, REPLY_S, DATA_QUIET_S)
            if len(data) != length:
                lost = data and (length - len(data)) % LOSS_UNIT == 0
                raise (_LostOnTheWay if lost else LinkError)(
                    f"read of ${address:04X}: got {len(data)} of {length} bytes")
            return data
        return self._again_if_lost(once)

    def write_memory(self, address: int, data: bytes, drain: float = DRAIN_S) -> None:
        """``drain`` is the quiet waited out first; a caller timing writes
        to each other, such as notes on the SID, passes 0."""
        self._require_dma(f"write to ${address:04X}")
        data = bytes(data)
        self._send(to_board(WRITE_C64_MEM) + to_board(address) + to_board(len(data)) + data, drain)
        self._ack(f"write to ${address:04X}")

    def write_spans(self, spans: list[tuple[int, int]], payload: bytes, *, slice_bytes: int = 0, gap_us: int = 0,
                    lock_to: int | None = None, drain: float = DRAIN_S) -> None:
        """WriteC64Spans: ``payload`` written over ``spans`` ((address, length), in order) by DMA,
        ``slice_bytes`` at a time (0: a span at a time) with the 6510 running ``gap_us`` between
        slices. ``lock_to`` starts each slice on the C64's next store to that address (a sample
        player's) instead, and ``gap_us`` becomes the longest wait for one."""
        payload = bytes(payload)
        entries = ([(lock_to, 0)] if lock_to is not None else []) + list(spans)
        if not spans or len(entries) > SPANS_MAX or sum(length for _, length in spans) != len(payload):
            raise ProtocolError(f"spans write: {len(spans)} spans of {sum(n for _, n in spans)} bytes "
                                f"for a {len(payload)}-byte payload")
        self._require_dma(f"spans write to ${spans[0][0]:04X}")
        header = bytes([SPANS_LOCKED if lock_to is not None else 0, slice_bytes, gap_us, len(entries)])
        header += b"".join(to_board(address) + to_board(length) for address, length in entries)
        self._send(to_board(WRITE_C64_SPANS), drain)
        try:
            self._ack("spans write")
            self._s.write(header)
            self._ack(f"spans write to ${spans[0][0]:04X}")
        except Refused:
            time.sleep(DISCARD_QUIET_S)          # the board discards what it is still owed until the line is quiet
            raise
        self._s.write(payload)
        self._ack(f"spans write data to ${spans[0][0]:04X}", SPANS_DATA_S)

    def snoop_tap(self, mode: int, pages: bytes = b"", *, entries: bool = True,
                  drain: float = DRAIN_S) -> SnoopTake:
        """SnoopTapToken, in a build with DbgSnoopTap: the ring and its counts. ``SNOOP_TAKE``
        keeps recording, ``SNOOP_ARM`` then records ``pages`` (256 flag bytes, one per page),
        ``SNOOP_STOP`` stops. ``SNOOP_AGAIN`` changes nothing in the board, so it is the one
        to repeat when a reply came short: any other mode starts the ring anew as it answers.
        ``entries=False`` asks for the counts alone. Firmware from before the tap's bus detail
        refuses both."""
        if (mode not in (SNOOP_TAKE, SNOOP_ARM, SNOOP_STOP, SNOOP_AGAIN)
                or len(pages) != (256 if mode == SNOOP_ARM else 0)):
            raise ProtocolError(f"snoop tap: mode {mode} with {len(pages)} page bytes")
        self._require_dma("snoop tap")
        asked = mode if entries else mode | SNOOP_NO_ENTRIES
        self._send(to_board(SNOOP_TAP) + bytes([asked]) + bytes(pages), drain)
        self._ack("snoop tap")
        head = self._s.read(SNOOP_HEADER.size, REPLY_S)
        if len(head) != SNOOP_HEADER.size:
            raise LinkError(f"snoop tap: got {len(head)} of {SNOOP_HEADER.size} header bytes")
        hz, recorded, skipped, page_cycles, triggered, count = SNOOP_HEADER.unpack(head)
        body = self._s.read(SNOOP_ENTRY.size * count, REPLY_S)
        if len(body) != SNOOP_ENTRY.size * count:
            raise LinkError(f"snoop tap: got {len(body) // SNOOP_ENTRY.size} of {count} entries")
        return SnoopTake(hz, recorded, skipped, page_cycles, bool(triggered), list(SNOOP_ENTRY.iter_unpack(body)))

    def read_screen(self) -> ScreenDump:
        """The text screen wherever the VIC is pointed, decoded for the charset
        it is showing."""
        memptr = self.read_memory(VIC_MEMPTR, 1)[0]
        cia2 = self.read_memory(CIA2_PORT_A, 1)[0]
        address = screen_address(memptr, cia2)
        charset = charset_in(memptr, cia2)
        codes = self.read_memory(address, SCREEN_BYTES)
        return ScreenDump(address, charset, codes, screen_rows(codes, charset))

    def _key_buffer(self) -> tuple[int, int]:
        """The keyboard buffer and count the running KERNAL's GETIN reads. A
        C128 runs the TR menu and every C64 program in 64 mode, with the C64
        KERNAL's pair; it uses its own pair only in 128 mode, which its reset
        vector shows."""
        if self.c128 and int.from_bytes(self.read_memory(RESET_VECTOR, 2), "little") == C128_RESET:
            return KEYBUF_128, KEYCOUNT_128
        return KEYBUF, KEYCOUNT

    def key(self, code: int) -> None:
        """One key into the KERNAL keyboard buffer, so the next GETIN returns it.
        Programs that scan the keyboard matrix themselves never see it."""
        buf, count = self._key_buffer()
        self.write_memory(buf, bytes([code]))
        self.write_memory(count, bytes([1]))

    def keys(self, codes: bytes | list[int]) -> None:
        """Several keys, at most the buffer's ten at a time, waiting for the
        KERNAL to drain the buffer between chunks."""
        buf, count = self._key_buffer()
        codes = bytes(codes)
        for i in range(0, len(codes), KEYBUF_SIZE):
            chunk = codes[i:i + KEYBUF_SIZE]
            deadline = time.monotonic() + KEYBUF_DRAIN_S
            while self.read_memory(count, 1)[0] != 0:
                if time.monotonic() > deadline:
                    raise LinkError("the keyboard buffer did not drain; is a program reading keys?")
                time.sleep(0.05)
            self.write_memory(buf, chunk)
            self.write_memory(count, bytes([len(chunk)]))

    # -- files (main image, at the menu) ---------------------------------------

    def delete_file(self, path: str, drive: str | int = "sd") -> None:
        self._send(to_board(DELETE_FILE))
        self._ack("delete")
        self._s.write(bytes([drive_number(drive)]) + path_field(path))
        self._ack(f"delete {path}")
        self._trailer()

    def post_file(self, data: bytes, path: str, drive: str | int = "sd", *,
                  pace: tuple[int, float] | None = None, truncate: int | None = None) -> None:
        """Copy ``data`` to the board. The firmware refuses to overwrite, so a
        caller that wants replacement deletes first. ``pace`` sends the data
        as a slow host would, ``(bytes per write, seconds between writes)``;
        ``truncate`` sends only that many bytes and then waits for the board
        to give the transfer up, which it reports as a refusal, and for it
        to stop discarding the bytes it was still owed."""
        data = bytes(data)
        header = (to_board(len(data), 4) + to_board(checksum(data))
                  + bytes([drive_number(drive)]) + path_field(path))
        self._send(to_board(POST_FILE))
        self._ack("post")
        self._s.write(header)
        self._ack(f"post {path}")
        body = data if truncate is None else data[:truncate]
        if pace is None:
            for i in range(0, len(body), POST_CHUNK):
                self._s.write(body[i:i + POST_CHUNK])
        else:
            chunk, pause = pace
            for i in range(0, len(body), chunk):
                self._s.write(body[i:i + chunk])
                time.sleep(pause)
        try:
            self._ack(f"post {path} data", POST_DATA_S)
        except Refused:
            if len(body) < len(data):
                time.sleep(DISCARD_QUIET_S)
            raise
        self._trailer()

    def push_file(self, data: bytes, path: str, drive: str | int = "sd") -> None:
        """Post, replacing any file at that path."""
        try:
            self.delete_file(path, drive)
        except Refused:
            pass
        self.post_file(data, path, drive)

    def get_file(self, path: str, drive: str | int = "sd") -> bytes:
        """Copy a file from the board. The board sends its length and checksum
        as 32-bit values, least significant byte first, then the data."""
        return self._again_if_lost(lambda: self._get_file_once(path, drive))

    def _get_file_once(self, path: str, drive: str | int) -> bytes:
        self._send(to_board(GET_FILE))
        self._ack("get")
        self._s.write(bytes([drive_number(drive)]) + path_field(path))
        self._ack(f"get {path}")
        head = self._s.read(8, REPLY_S)
        if len(head) < 8:
            raise NoReply(f"get {path}: no length from the board")
        length = int.from_bytes(head[:4], "little")
        expected = int.from_bytes(head[4:8], "little") & 0xFFFF
        data = self._s.read(length, GET_DATA_S, DATA_QUIET_S)
        if len(data) != length:
            # what follows the data came in with it: the ack, and the stats when the image sends them
            for after in (REPLY_BYTES + STATS_TRAILER_BYTES, REPLY_BYTES):
                came = len(data) - after
                if came >= 0 and data[came:came + REPLY_BYTES] == board_reply(ACK) and (length - came) % LOSS_UNIT == 0:
                    raise _LostOnTheWay(f"get {path}: got {came} of {length} bytes")
            raise LinkError(f"get {path}: got {len(data)} of {length} bytes")
        self._ack(f"get {path} done")
        self._trailer()
        if checksum(data) != expected:
            raise LinkError(f"get {path}: checksum {checksum(data):04x} != {expected:04x}")
        return data

    def list_directory(self, path: str = "/", drive: str | int = "sd", *,
                       skip: int = 0, take: int = 1000) -> list[dict]:
        """One dict per entry as the board's NDJSON listing gives them."""
        request = bytes([drive_number(drive)]) + to_board(skip) + to_board(take) + path_field(path)
        self._send(to_board(GET_DIR_NDJSON))
        self._ack("directory")
        self._s.write(request)
        self._ack(f"directory {path}")
        self._expect(DIR_START, f"directory {path}")
        listing = self._s.read_until(board_reply(DIR_END), LISTING_S)
        if listing is None:
            raise LinkError(f"the listing of {path} stopped before its end marker")
        self._trailer()
        text = listing[:-REPLY_BYTES].decode("latin-1")
        return [json.loads(line) for line in text.splitlines() if line.strip()]

    # -- framing -----------------------------------------------------------

    def _again_if_lost(self, read: Callable[[], bytes]) -> bytes:
        for left in reversed(range(READ_TRIES)):
            try:
                return read()
            except _LostOnTheWay as e:
                self.rereads.append(str(e))
                if not left:
                    raise LinkError(f"{e}, the last of {READ_TRIES} tries that each lost some") from e
                print(f"[link] {e}: lost on the way, reading it again", file=sys.stderr)
        raise AssertionError("unreachable")

    def _send(self, data: bytes, drain: float = DRAIN_S) -> None:
        if self.drain_when_pending:
            stale, quiet = self._s.settle(drain, FLOOD_S)
        else:
            stale, quiet = self._s.drain(drain), True
        if stale:
            self._on_unsolicited(stale)
        if not quiet:
            lines = [ln.strip() for ln in stale.decode("latin-1").splitlines() if ln.strip().isprintable()]
            last = f": {lines[-1][:40]!r}" if lines else ""
            raise LinkError(f"serial did not go quiet in {FLOOD_S:g} s, so nothing was sent{last}")
        self._s.write(data)

    def _ack(self, what: str, timeout: float | None = None) -> None:
        self._expect(ACK, what, timeout)

    def _expect(self, token: int, what: str, timeout: float | None = None) -> None:
        deadline = time.monotonic() + (self.reply_s if timeout is None else timeout)
        text = None
        while True:
            reply = self._s.read(REPLY_BYTES, max(deadline - time.monotonic(), 0.0))
            if len(reply) < REPLY_BYTES:
                if text is not None:
                    raise LinkError(f"{what}: no reply, only text from the board: {text!r}")
                raise NoReply(f"{what}: no reply from the board")
            value = from_board(reply)
            if value in ASYNC_TOKENS:
                self._on_unsolicited(reply)
                continue
            line = self._line_from(reply) if value not in (token, FAIL) else None
            if line is None:
                break
            self._on_unsolicited(line)
            text = line.decode("latin-1").strip()
            if time.monotonic() >= deadline:
                raise LinkError(f"{what}: no reply, only text from the board: {text!r}")
        if value == token:
            return
        if value == FAIL:
            raise Refused(what, self._fail_text())
        raise LinkError(f"{what}: unexpected reply 0x{value:04x}")

    def _line_from(self, head: bytes) -> bytes | None:
        """The text line that starts with ``head``, through its newline; None
        when ``head`` is not text or a byte that is not text comes first."""
        if not all(b in PRINTABLE for b in head):
            return None
        line = bytearray(head)
        limit = time.monotonic() + LINE_REST_S
        while len(line) < LINE_MAX:
            byte = self._s.read(1, max(limit - time.monotonic(), 0.0))
            if not byte:
                return None
            line += byte
            if byte == b"\n":
                return bytes(line)
            if byte[0] not in PRINTABLE and byte != b"\r":
                return None
        return None

    def _fail_text(self) -> str:
        """The line after a FailToken. At the menu, the stats trailer follows
        it; the first line is the board's own words."""
        raw = self._s.read_idle(*FAIL_TEXT).decode("latin-1")
        return raw.strip().splitlines()[0] if raw.strip() else ""

    def _trailer(self) -> None:
        """Consume the two 32-bit stats the main image appends after a
        menu-only command, so they never masquerade as the next reply."""
        trailer = self._s.read(STATS_TRAILER_BYTES, TRAILER_S)
        if trailer and len(trailer) < STATS_TRAILER_BYTES:
            self._on_unsolicited(trailer)
