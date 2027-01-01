"""The link against the fake board: framing, refusals, guards and the
unprompted text between commands."""

import random
import threading
import time

import pytest

from treadmill.c64.screen import (
    C128_RESET, KEYBUF, KEYBUF_128, KEYCOUNT, KEYCOUNT_128, RESET_VECTOR, SCREEN_BYTES,
)
from treadmill.link import Link, LinkError, NotAllowed, Refused, trlink
from treadmill.link.transport import (
    BULK_READ, PIPE_QUIET_SCALE, READ_CHUNK, ByteStream, PipeEnd, TransportError, _SerialRaw, open_pipe,
)
from treadmill.link.protocol import DRIVE_SD, FAIL, ProtocolError
from selftest.fake_board import BANNER, BANNER_TR, start_fake_board

C64_RESET = 0xFCE2


@pytest.fixture
def board_and_link():
    chatter = []
    board, stream = start_fake_board()
    link = Link(stream, on_unsolicited=chatter.append)
    yield board, link, chatter
    link.close()


def test_probe_identifies_a_tr_plus_main_image(board_and_link):
    board, link, _ = board_and_link
    probe = link.probe()
    assert probe.image == "main" and probe.banner.uid == "19277260" and probe.dma
    assert link.dma_allowed and not link.c128


def test_dma_is_refused_until_the_probe_allows_it(board_and_link):
    board, link, _ = board_and_link
    with pytest.raises(NotAllowed):
        link.read_memory(0x0400, 16)
    assert board.received == []                 # nothing was sent
    link.probe()
    board.memory[0x0400:0x0404] = bytes([0x14, 0x05, 0x18, 0x14])
    dump = link.read_screen()
    assert dump.address == 0x0400 and dump.rows[0].startswith("text")
    assert len(dump.codes) == SCREEN_BYTES


def test_plain_tr_never_gets_dma(board_and_link):
    board, link, _ = board_and_link
    board.banner = BANNER_TR
    board.dma = False
    probe = link.probe()
    assert probe.banner.kind == "tr" and not probe.dma and not link.dma_allowed
    with pytest.raises(NotAllowed):
        link.write_memory(0xC6, b"\x01")


def test_spans_land_in_list_order_and_a_locked_job_leaves_its_store_alone(board_and_link):
    board, link, _ = board_and_link
    link.probe()
    link.write_spans([(0x6000, 3), (0x7000, 2)], b"abcde", slice_bytes=33, gap_us=40)
    assert bytes(board.memory[0x6000:0x6003]) == b"abc" and bytes(board.memory[0x7000:0x7002]) == b"de"
    store = board.memory[0xD418]
    link.write_spans([(0x6000, 4)], b"wxyz", slice_bytes=33, gap_us=200, lock_to=0xD418)
    assert bytes(board.memory[0x6000:0x6004]) == b"wxyz" and board.memory[0xD418] == store


def test_a_refused_span_list_is_reported_and_the_link_carries_on(board_and_link, monkeypatch):
    board, link, _ = board_and_link
    monkeypatch.setattr(trlink, "DISCARD_QUIET_S", 0.0)
    link.probe()
    before = bytes(board.memory[0xDE00:0xDE02])
    with pytest.raises(Refused, match=r"Span touches \$DE00-\$DFFF"):
        link.write_spans([(0xDE00, 2)], b"\x01\x02")
    assert bytes(board.memory[0xDE00:0xDE02]) == before
    link.write_spans([(0x6000, 1)], b"z")
    assert board.memory[0x6000] == ord("z")


def test_a_spans_payload_that_does_not_fill_its_spans_is_never_sent(board_and_link):
    board, link, _ = board_and_link
    link.probe()
    sent = len(board.received)
    with pytest.raises(ProtocolError):
        link.write_spans([(0x6000, 4)], b"abc")
    with pytest.raises(ProtocolError):
        link.write_spans([], b"")
    assert len(board.received) == sent
    board.banner = BANNER_TR
    board.dma = False
    link.probe()
    with pytest.raises(NotAllowed):
        link.write_spans([(0x6000, 1)], b"z")


def test_a_snoop_tap_take_returns_the_ring_oldest_first(board_and_link):
    board, link, _ = board_and_link
    board.debug_defines = {"DbgSnoopTap"}
    link.probe()
    pages = bytes(0x90 == p and 16 for p in range(256))
    assert link.snoop_tap(trlink.SNOOP_ARM, pages).entries == []
    assert board.snoop_pages == pages
    board.snoop_ring = [(1000, 1500, 0, 0xC0), (0x60064D20, 0, 0, 0xC1)]
    take = link.snoop_tap(trlink.SNOOP_TAKE)
    assert take.hz == 816_000_000 and take.recorded == 2
    assert take.entries == [(1000, 1500, 0, 0xC0), (0x60064D20, 0, 0, 0xC1)]
    with pytest.raises(ProtocolError):
        link.snoop_tap(trlink.SNOOP_ARM)


def test_a_snoop_tap_ring_can_be_asked_for_again_until_it_is_taken(board_and_link):
    board, link, _ = board_and_link
    board.debug_defines = {"DbgSnoopTap"}
    link.probe()
    ring = [(1000, 0x0842, 0x00, 0x7F), (2000, 0, 5, 0xC8)]
    board.snoop_ring = list(ring)
    assert link.snoop_tap(trlink.SNOOP_AGAIN).entries == ring
    assert link.snoop_tap(trlink.SNOOP_AGAIN).entries == ring
    assert link.snoop_tap(trlink.SNOOP_STOP).entries == ring
    assert link.snoop_tap(trlink.SNOOP_AGAIN).entries == []
    with pytest.raises(ProtocolError):
        link.snoop_tap(4)


def test_a_snoop_tap_reply_can_be_its_counts_alone(board_and_link):
    board, link, _ = board_and_link
    board.debug_defines = {"DbgSnoopTap"}
    link.probe()
    board.snoop_ring = [(1000, 0x0842, 0x00, 0x7F)]
    pages = bytes([1 | 2 | 64]) * 256
    take = link.snoop_tap(trlink.SNOOP_ARM, pages, entries=False)
    assert take.recorded == 1 and take.entries == []
    assert board.snoop_pages == pages and board.snoop_ring == []


def test_keys_go_into_the_kernal_buffer(board_and_link):
    board, link, _ = board_and_link
    link.probe()
    link.key(0x85)
    # The fake's menu takes the keys as the real menu's GETIN loop does: the buffer is empty again.
    assert board.memory[KEYBUF] == 0x85 and board.memory[KEYCOUNT] == 0
    link.keys(b"run\r")
    assert bytes(board.memory[KEYBUF:KEYBUF + 4]) == b"run\r" and board.memory[KEYCOUNT] == 0


def _c128_with_reset_vector(board, link, vector: int) -> None:
    board.banner = BANNER.replace("C64 ", "C128")
    board.memory[RESET_VECTOR:RESET_VECTOR + 2] = vector.to_bytes(2, "little")
    link.probe()
    assert link.c128


def test_a_c128_at_the_tr_menu_gets_keys_in_the_c64_buffer(board_and_link):
    board, link, _ = board_and_link
    _c128_with_reset_vector(board, link, C64_RESET)        # 64 mode, where the TR menu runs it
    link.key(0x85)
    assert board.memory[KEYBUF] == 0x85 and board.memory[KEYCOUNT] == 0
    assert board.memory[KEYBUF_128] != 0x85


def test_a_c128_in_128_mode_gets_keys_in_its_own_buffer(board_and_link):
    board, link, _ = board_and_link
    _c128_with_reset_vector(board, link, C128_RESET)
    board.memory[KEYCOUNT_128] = 0
    link.keys(b"run\r")
    assert bytes(board.memory[KEYBUF_128:KEYBUF_128 + 4]) == b"run\r" and board.memory[KEYCOUNT_128] == 4
    assert board.memory[KEYBUF] != ord("r")


def test_ping_ready_then_busy_after_a_launch(board_and_link):
    board, link, chatter = board_and_link
    assert link.ping() == "TeensyROM+ v0.9 ready!"
    link.launch("/GAME.PRG", "sd")
    assert board.launched == [(DRIVE_SD, "/GAME.PRG")]
    with pytest.raises(Refused) as e:
        link.ping()
    assert e.value.text == "Busy!"
    # The handler-swap line the board printed after the launch was captured,
    # not mistaken for a reply.
    assert any(b"Loading IO handler" in c for c in chatter)
    assert "Reset cmd received" in link.reset()
    assert link.ping().endswith("ready!")


def test_file_round_trip_with_the_stats_trailer(board_and_link):
    board, link, _ = board_and_link
    board.directories.append("/T")
    data = bytes(range(256)) * 4
    link.push_file(data, "/T/A.PRG")
    assert board.files["/T/A.PRG"] == data
    link.push_file(b"new", "/T/A.PRG")                 # replace: delete, then post
    assert board.files["/T/A.PRG"] == b"new"
    assert link.get_file("/T/A.PRG") == b"new"
    board.listing = [{"type": "file", "name": "A.PRG", "size": 3}]
    assert link.list_directory("/T") == board.listing
    with pytest.raises(Refused) as e:
        link.list_directory("/missing")
    assert "Directory not found" in e.value.text
    link.delete_file("/T/A.PRG")
    with pytest.raises(Refused):
        link.delete_file("/T/A.PRG")
    # After all that, the trailers were consumed: a plain command still frames.
    assert link.ping().endswith("ready!")


def test_minimal_image_answers_only_its_four(board_and_link):
    board, link, _ = board_and_link
    board.image = "minimal"
    assert link.fw_check() == "minimal"
    with pytest.raises(Refused) as e:
        link.list_directory("/")
    assert e.value.text == "Busy!"


def test_silent_board_gives_none(board_and_link):
    board, link, _ = board_and_link
    board.silent = True
    assert link.fw_check() is None


def test_reset_boot_polls(board_and_link):
    board, link, _ = board_and_link
    board.boot_polls = 2
    link.reset()
    assert link.banner().boot == "in progress"
    assert link.banner().boot == "in progress"
    assert link.banner().boot == "complete"


# -- drain_when_pending: a command waits only for stray bytes ---------------------------------

def _arrived(stream, count: int = 1, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while len(stream.tap.chunks) < count and time.monotonic() < deadline:
        time.sleep(0.005)


def test_settle_returns_at_once_on_a_quiet_stream_and_waits_out_stray_bytes():
    stream, far = open_pipe()
    try:
        t0 = time.monotonic()
        assert stream.settle(5.0, 10.0) == (b"", True)          # 0.5 s of quiet on the pipe, not waited
        assert time.monotonic() - t0 < 0.25
        far.write(b"Loading IO handler: TeensyROM\n")
        _arrived(stream)
        t0 = time.monotonic()
        assert stream.settle(1.0, 10.0) == (b"Loading IO handler: TeensyROM\n", True)
        assert time.monotonic() - t0 >= 0.1
    finally:
        stream.close()


def test_settle_gives_up_on_a_stream_that_never_goes_quiet():
    stream, far = open_pipe()
    stop = threading.Event()

    def flood():
        while not stop.is_set():
            far.write(b"?Stat: c3\n")
            time.sleep(0.005)
    thread = threading.Thread(target=flood, daemon=True)
    thread.start()
    try:
        _arrived(stream)
        t0 = time.monotonic()
        stale, quiet = stream.settle(1.0, 0.5)
        assert not quiet and b"?Stat: c3\n" in stale
        assert 0.5 <= time.monotonic() - t0 < 1.5
    finally:
        stop.set()
        thread.join()
        stream.close()


def test_with_drain_when_pending_stray_text_is_logged_and_a_flood_refuses_the_command(board_and_link, monkeypatch):
    board, link, chatter = board_and_link
    link.probe()
    link.drain_when_pending = True
    board.say("Loading IO handler: TeensyROM\n")
    _arrived(link.stream, len(link.stream.tap.chunks) + 1)
    assert len(link.read_memory(KEYBUF, 4)) == 4
    assert b"Loading IO handler: TeensyROM\n" in b"".join(chatter)
    monkeypatch.setattr(trlink, "FLOOD_S", 0.3)
    stop = threading.Event()

    def flood():
        while not stop.is_set():
            board.say("?Stat: c3\n")
            time.sleep(0.005)
    seen = len(link.stream.tap.chunks)
    thread = threading.Thread(target=flood, daemon=True)
    thread.start()
    try:
        _arrived(link.stream, seen + 1)       # a flood already running; one starting mid-reply is not this guard's
        with pytest.raises(LinkError, match=r"did not go quiet in 0\.3 s, so nothing was sent: '\?Stat: c3'"):
            link.read_memory(KEYBUF, 4)
    finally:
        stop.set()
        thread.join()


def test_a_reset_goes_through_a_board_printing_in_a_loop(board_and_link):
    """A TR+ printing '?Stat: c3' for each status its stuck C64 writes never
    goes quiet for a drain; the reset is sent through it, and its reply read
    once the loop stops with the C64."""
    board, link, _ = board_and_link
    link.probe()
    link.drain_when_pending = True
    seen = len(link.stream.tap.chunks)
    board.flood("?Stat: c3\n")
    _arrived(link.stream, seen + 1)
    assert "Reset cmd received" in link.reset(through_noise=True) and not board.flooding


# Settings' exit on a TR+, as the bench's serial log has it between a DMA read of $DD00 and its Ack.
EXIT_LINES = "Button detected\nLoading IO handler: TeensyROM          \nResetting C64\r\n"


def test_lines_printed_between_a_command_and_its_reply_are_logged_and_the_reply_read(board_and_link):
    """loop() serves BtnPressed between a command's arrival and its reply, so
    a Settings exit's lines can come ahead of the Ack: the manufacturing test
    read 'Bu' as the reply (0x7542) on four boards."""
    board, link, chatter = board_and_link
    link.probe()
    link.drain_when_pending = True
    board.text_before_reply = EXIT_LINES
    assert link.read_memory(0xDD00, 1) == b"\x97"
    assert EXIT_LINES.encode("latin-1") in b"".join(chatter)


def test_text_that_runs_into_a_reply_without_ending_its_line_is_still_an_unexpected_reply(board_and_link):
    board, link, _ = board_and_link
    link.probe()
    board.text_before_reply = "Bu"
    with pytest.raises(LinkError, match=r"read of \$DD00: unexpected reply 0x7542"):
        link.read_memory(0xDD00, 1)


def test_a_board_that_prints_lines_and_never_replies_fails_within_the_reply_time(board_and_link):
    board, link, _ = board_and_link
    link.probe()
    board.silent = True
    board.flood("?Stat: c3\n")
    t0 = time.monotonic()
    try:
        with pytest.raises(LinkError, match=r"pause: no reply, only text from the board: '\?Stat: c3'"):
            link.pause(True)
    finally:
        board.flooding = False
    assert time.monotonic() - t0 < trlink.REPLY_S + 2.0


def test_a_write_the_port_refuses_is_a_transport_error():
    """pyserial raises 'Write timeout' (an OSError) when the board stopped
    reading or has gone; the stream says so as a TransportError, which the
    link's callers handle as a board that cannot be reached."""
    class Refusing:
        def read(self, n):
            time.sleep(0.05)
            return b""

        def write(self, data):
            raise OSError("Write timeout")

        def close(self):
            pass
    stream = ByteStream(Refusing(), "refusing")
    try:
        with pytest.raises(TransportError, match="refusing: Write timeout"):
            stream.write(b"d")
    finally:
        stream.close()


def test_a_port_whose_open_never_finishes_is_refused_in_time(monkeypatch):
    """While an extension image holds a TR+, Windows lists its port and the
    open waits 30 s on each request it makes of the board (backlog 63): the
    open gives up after OPEN_S, saying the board does not answer USB, and
    an open that finishes later closes the port it got."""
    import serial

    from treadmill.link import transport
    release, closed = threading.Event(), []

    class Held:
        def __init__(self, port, *args, **kwargs):
            release.wait(10)

        def close(self):
            closed.append(True)
    monkeypatch.setattr(serial, "Serial", Held)
    monkeypatch.setattr(transport, "OPEN_S", 0.3)
    t0 = time.monotonic()
    try:
        with pytest.raises(TransportError, match="COM7 did not open within 0.3 s: nothing on the board answers USB"):
            transport.open_serial("COM7")
        assert time.monotonic() - t0 < 2.0
    finally:
        release.set()
    deadline = time.monotonic() + 5.0
    while not closed and time.monotonic() < deadline:
        time.sleep(0.01)
    assert closed


def test_a_port_another_program_holds_is_still_refused_at_once(monkeypatch):
    import serial

    from treadmill.link import transport

    def refused(port, *args, **kwargs):
        raise serial.SerialException(f"could not open port '{port}': PermissionError(13, 'Access is denied.')")
    monkeypatch.setattr(serial, "Serial", refused)
    t0 = time.monotonic()
    with pytest.raises(TransportError, match="COM9: could not open port 'COM9': PermissionError"):
        transport.open_serial("COM9")
    assert time.monotonic() - t0 < 1.0


def test_a_launch_on_a_c128_holds_the_next_dma_command(board_and_link, monkeypatch):
    """A Remote Launch resets the C64 itself, and a C128 whose boot sees DMA in its
    first ~80 ms can hang: the link holds the next memory command for the launch
    hold after a launch on a C128, and not at all on a C64."""
    board, link, _ = board_and_link
    link.probe()
    slept = []
    monkeypatch.setattr(trlink.time, "sleep", lambda s: slept.append(s))
    link.launch("/treadmill/x.crt")
    link.read_memory(0x0400, 1)
    assert not any(s > 0.5 for s in slept)
    link.c128 = True
    link.launch("/treadmill/x.crt")
    link.read_memory(0x0400, 1)
    assert 0.9 < max(slept) <= trlink.C128_LAUNCH_HOLD_S


# -- replies that end on their last line, not on the idle after it ---------------------------

MINIMAL_BANNER = (b"\n  FW: TeensyROM+ v0.9.1(minimal)\r\n      Dec 10 2026, 15:08:09\r\n"
                  b"  Teensy: 816MHz  50.1C  UID: 1\r\n")


def test_an_idle_read_with_an_end_returns_at_it_and_leaves_what_follows():
    stream, far = open_pipe()
    idle = 1.0 / PIPE_QUIET_SCALE          # a pipe scales quiet periods down: 1 s of quiet here
    try:
        far.write(b"line one\nBoot: complete\nLoading IO handler: TeensyROM\n")
        t0 = time.monotonic()
        got = stream.read_idle(2.0, idle, 10.0, end=trlink._banner_end)
        assert got == b"line one\nBoot: complete\n" and time.monotonic() - t0 < 0.5, "the idle was waited"
        assert stream.read(64, 0.5) == b"Loading IO handler: TeensyROM\n"
        far.write(MINIMAL_BANNER + b"Busy!\n")
        assert stream.read_idle(2.0, idle, 10.0, end=trlink._banner_end) == MINIMAL_BANNER
        assert stream.read(64, 0.5) == b"Busy!\n"
        far.write(b"no known last line\n")
        t0 = time.monotonic()
        assert stream.read_idle(2.0, idle, 10.0, end=trlink._banner_end) == b"no known last line\n"
        assert time.monotonic() - t0 >= 0.9, "a reply without its last line ends on the idle"
    finally:
        stream.close()


def test_the_banner_and_the_ready_line_end_without_the_idle(board_and_link, monkeypatch):
    board, link, _ = board_and_link
    monkeypatch.setattr(trlink, "TEXT_REPLY", (5.0, 3.0 / PIPE_QUIET_SCALE, 30.0))     # 3 s of quiet here
    t0 = time.monotonic()
    assert link.probe().banner.uid == "19277260"
    assert link.ping() == "TeensyROM+ v0.9 ready!"
    assert time.monotonic() - t0 < 2.0, "a reply waited out the 3 s idle"


@pytest.fixture
def lossy(monkeypatch):
    """Drops ``pieces`` ((offset, bytes) in the data) from each of the next writes of a board's bulk data, a list a
    write, as usbser.sys does; the header, the ack and the stats all arrive."""
    plan = []
    whole = PipeEnd.write

    def write(self, data):
        if len(data) > 4096 and plan:
            data, skip = bytearray(data), len(data) % 512
            for offset, size in sorted(plan.pop(0), reverse=True):
                del data[skip + offset:skip + offset + size]
        whole(self, bytes(data))
    monkeypatch.setattr(PipeEnd, "write", write)
    return plan


def test_a_file_that_loses_packets_on_the_way_is_read_again(board_and_link, lossy, capsys):
    board, link, _ = board_and_link
    data = board.files["/T/A.BIN"] = bytes(random.Random(1).randbytes(40 * 1024))
    lossy += [[(14336, 512)], [(2048, 1536), (30720, 2048)]]
    assert link.get_file("/T/A.BIN") == data
    assert link.rereads == ["get /T/A.BIN: got 40448 of 40960 bytes", "get /T/A.BIN: got 37376 of 40960 bytes"]
    assert "lost on the way" in capsys.readouterr().err
    assert link.ping().endswith("ready!")               # nothing of the short reads is left behind


def test_a_file_that_loses_packets_every_time_is_an_error(board_and_link, lossy):
    board, link, _ = board_and_link
    board.files["/T/A.BIN"] = bytes(40 * 1024)
    lossy += [[(14336, 512)]] * trlink.READ_TRIES
    with pytest.raises(LinkError, match=f"got 40448 of 40960 bytes, the last of {trlink.READ_TRIES} tries"):
        link.get_file("/T/A.BIN")
    assert not lossy


def test_a_file_the_board_stops_sending_is_not_read_again(board_and_link, lossy, monkeypatch):
    board, link, _ = board_and_link
    board.files["/T/A.BIN"] = bytes(40 * 1024)
    lossy += [[(14336, 512)], []]
    reply = board._reply
    acks = iter([True, True, False])                    # the command, the path, then a refusal after the data
    monkeypatch.setattr(board, "_reply", lambda end, token: reply(end, token if next(acks) else FAIL))
    with pytest.raises(LinkError, match="of 40960 bytes$"):
        link.get_file("/T/A.BIN")
    assert not link.rereads and len(lossy) == 1


def test_a_memory_read_that_loses_packets_is_made_again(board_and_link, lossy):
    board, link, _ = board_and_link
    link.probe()
    data = board.memory[0x4000:0x8000] = bytes(random.Random(2).randbytes(0x4000))
    lossy += [[(2048, 1536)]]
    assert link.read_memory(0x4000, 0x4000) == data
    assert link.rereads == ["read of $4000: got 14848 of 16384 bytes"]


def test_a_read_of_known_length_asks_the_port_for_all_of_it():
    asked, chunks = [], [b"head", b"x" * 300_000, b"y" * 100]

    class Raw:
        def read(self, n):
            asked.append(n)
            if len(asked) == 1:
                gate.wait(5.0)
            if not chunks:
                time.sleep(0.01)
                return b""
            out, chunks[0] = chunks[0][:n], chunks[0][n:]
            if not chunks[0]:
                chunks.pop(0)
            return out

        def write(self, data): ...
        def close(self): ...

    gate = threading.Event()
    stream = ByteStream(Raw(), "raw")
    try:
        threading.Timer(0.1, gate.set).start()
        assert len(stream.read(300_104, 5.0)) == 300_104
        asked.clear()
        time.sleep(0.05)
        assert set(asked) == {READ_CHUNK}               # nothing is waited for: a chunk at a time again
    finally:
        stream._ended = True


def test_the_port_waits_for_a_read_bigger_than_a_chunk_and_takes_what_is_there_otherwise():
    asked = []

    class Port:
        in_waiting = 700

        def read(self, n):
            asked.append(n)
            return bytes(n)

    raw = _SerialRaw.__new__(_SerialRaw)
    raw._ser = Port()
    raw.read(READ_CHUNK)
    raw.read(BULK_READ)
    Port.in_waiting = 0
    raw.read(READ_CHUNK)
    assert asked == [700, BULK_READ, 1]


def test_a_read_with_a_quiet_time_ends_when_the_data_stops():
    stream, end = open_pipe()
    end.write(b"some")
    began = time.monotonic()
    assert stream.read(100, 5.0, quiet=1.0) == b"some"
    assert time.monotonic() - began < 2.0
    stream.close()
