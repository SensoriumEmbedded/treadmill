"""``Board`` against the fake board: a reconnect probes again and keeps the
run's capabilities, and an open that fails holds nothing."""

import os
import time

import pytest

from selftest.fake_board import start_fake_board
from selftest.test_plugin import lab  # noqa: F401  (the fake station and environment)
from treadmill.board import Board, Wedged
from treadmill.link import Link, LinkError, NotFound, TransportError
from treadmill.station import load_station
from treadmill.station.lock import HELD_ENV, RigLock


def test_reconnect_probes_again_and_keeps_the_caps(lab):  # noqa: F811
    _, first = start_fake_board()
    _, second = start_fake_board()
    board = Board.open(load_station("s1"), link_factory=lambda: Link(first),
                       fw_defines=("Dbg_SerDMA",), caps_mask={"screen_dma"})
    try:
        assert board.link.dma_allowed
        assert board.station.has("dma", "fw:Dbg_SerDMA") and not board.station.has("screen_dma")
        board.link.ping()
        board.link.drain_when_pending = True
        board.link.rereads.append("get /A.BIN: got 512 of 1024 bytes")
        before = list(board.link.stream.tap.chunks)
        assert before
        reboots = []
        board.reboot_hook = lambda: reboots.append("reboot")
        board.reconnect_hook = lambda: Link(second)
        first.close()                                   # the USB went away under the link
        board.ensure_menu()
        assert board.recoveries == ["reconnect"] and board.link.stream is second
        assert reboots == [], "a board back on USB by itself needs no reboot (backlog 42)"
        assert board.link.dma_allowed and not board.probe_pending and board.link.drain_when_pending
        assert board.station.has("dma", "fw:Dbg_SerDMA") and not board.station.has("screen_dma")
        assert board.link.stream.tap.chunks[:len(before)] == before
        assert board.link.rereads == ["get /A.BIN: got 512 of 1024 bytes"]
    finally:
        board.close()


def test_an_opened_board_sends_at_once_when_nothing_is_waiting(lab, monkeypatch):  # noqa: F811
    # Backlog 4: every command waited out a 300 ms drain first. The probe still does.
    switch: list[bool] = []
    send = Link._send

    def counted_send(self, data, *args, **kwargs):
        switch.append(self.drain_when_pending)
        return send(self, data, *args, **kwargs)
    monkeypatch.setattr(Link, "_send", counted_send)
    _, stream = start_fake_board()
    board = Board.open(load_station("s1"), link_factory=lambda: Link(stream))
    try:
        assert switch and not any(switch)
        assert board.link.drain_when_pending
        board.link.ping()
        assert switch[-1]
    finally:
        board.close()


def test_a_handler_that_ignores_the_port_goes_straight_to_the_reboot(lab):  # noqa: F811
    """Under TR BASIC the firmware drops every host command, so a reset could
    only wait out the boot timeout: the ladder starts at the USB reboot."""
    _, first = start_fake_board()
    _, second = start_fake_board()
    board = Board.open(load_station("s1"), link_factory=lambda: Link(first))
    try:
        board.events.feed(b"Loading IO handler: TR_BASIC\r\n")
        resets = []
        board._rung_reset = lambda: resets.append("reset")
        board.reboot_hook = lambda: None
        board.reconnect_hook = lambda: Link(second)
        first.close()
        board.ensure_menu()
        assert resets == [] and board.recoveries == ["usb-reboot"]
    finally:
        board.close()


def test_without_a_reboot_the_ladder_still_tries_the_reset(lab):  # noqa: F811
    _, stream = start_fake_board()
    board = Board.open(load_station("s1"), link_factory=lambda: Link(stream))
    try:
        board.events.feed(b"Loading IO handler: TR_BASIC\r\n")
        resets = []
        board._rung_reset = lambda: resets.append("reset")
        board.wait_for_menu = lambda timeout=None: None
        stream.close()
        board.ensure_menu()
        assert resets == ["reset"] and board.recoveries == ["reset"]
    finally:
        board.close()


def test_a_reconnect_that_finds_no_board_marks_the_station_wedged(lab):  # noqa: F811
    """On a port, the reconnect hook looks the board up by chip id, and a
    board that never came back is NotFound: a rung that failed, not a crash."""
    _, stream = start_fake_board()
    board = Board.open(load_station("s1"), link_factory=lambda: Link(stream))
    try:
        board.reboot_hook = lambda: None

        def gone() -> Link:
            raise NotFound("no TeensyROM with chip id 1 on USB")

        board.reconnect_hook = gone
        stream.close()
        with pytest.raises(Wedged, match="usb-reboot: no TeensyROM"):
            board.ensure_menu()
        assert board.wedged_reason and board.recoveries == []
        with pytest.raises(Wedged):
            board.ensure_menu()                         # the rest of the run skips without retrying
    finally:
        board.close()


def test_open_on_a_port_attaches_the_ladder_s_upper_rungs(lab, monkeypatch):  # noqa: F811
    """On a real port the board can always be found again by chip id; the
    USB reboot needs the run to know the hex and the checkout that flashed it."""
    from pathlib import Path

    import treadmill.board as board_module
    from treadmill.firmware.hexinfo import HexInfo
    from treadmill.firmware.prepare import FirmwareRun
    from treadmill.firmware.spec import parse_spec
    from treadmill.link.discover import Found

    streams = iter([start_fake_board()[1], start_fake_board()[1]])
    monkeypatch.setattr(board_module, "find_port", lambda uid, hint=None, timeout=0.0: Found("COM0", uid, "banner"))
    monkeypatch.setattr(board_module, "open_serial", lambda port: next(streams))
    station = load_station("s1")
    board = Board.open(station)
    try:
        assert board.reconnect_hook is not None and board.reboot_hook is None
    finally:
        board.close()
    run = FirmwareRun(parse_spec("hex=x.hex"), hex=HexInfo(Path("x.hex"), "tr-plus", "TeensyROM+ v0.9",
                                                             "Oct 30 2026, 10:00:00", "Oct 30 2026", "10:00:00"),
                      primary=Path("."))
    board = Board.open(station, firmware=run)
    try:
        assert board.reconnect_hook is not None and board.reboot_hook is not None
    finally:
        board.close()


def test_the_reboot_rung_writes_a_board_waiting_alone_in_the_bootloader_unnamed(monkeypatch):
    """The 134-baud request sends the board into HalfKay, where it cannot say
    its chip id, so the flasher refuses it by --uid (backlog 42). When it is
    the one board waiting there, by the serial HalfKay shows (the chip id
    over ten, in hex), it is written without --uid; otherwise as before."""
    from pathlib import Path

    import treadmill.firmware.flash as flash_mod

    calls = []                                          # no port: no 134-baud request and no wait after it
    monkeypatch.setattr(flash_mod.shutil, "which", lambda name: None)
    monkeypatch.setattr(flash_mod, "flash", lambda info, uid, primary, **kw: calls.append(kw)
                        or flash_mod.Flashed(info, "banner", 0.0, False))
    assert flash_mod.bootloader_serial("123456780") == "BC614E"
    monkeypatch.setattr(flash_mod, "halfkay_serials", lambda: ["BC614E"])
    assert flash_mod.relaunch("hex", "123456780", Path("."), None, log=lambda m: None) == "banner"
    assert calls[-1]["named"] is False and calls[-1]["force"]
    for others in (["BC614E", "1234"], ["1234"], []):
        monkeypatch.setattr(flash_mod, "halfkay_serials", lambda others=others: others)
        assert not flash_mod.waiting_alone("123456780", timeout=0)
    monkeypatch.setattr(flash_mod, "waiting_alone", lambda uid: False)
    flash_mod.relaunch("hex", "123456780", Path("."), None, log=lambda m: None)
    assert "named" not in calls[-1], "still running, or beside another waiting board: by --uid, as before"


def test_the_reboot_hook_writes_its_lines_to_stderr(lab, monkeypatch, capsys):  # noqa: F811
    """A sweep's --json record is its stdout, so the reboot's lines go to
    stderr: a survey once read the flash's lines there as the start of a
    step's record (the Kawari C64, registry 002b, 2026-12-13)."""
    from pathlib import Path
    from types import SimpleNamespace

    import treadmill.firmware.flash as flash_mod

    monkeypatch.setattr(flash_mod.shutil, "which", lambda name: None)
    monkeypatch.setattr(flash_mod, "waiting_alone", lambda uid: True)
    monkeypatch.setattr(flash_mod, "flash", lambda info, uid, primary, log, **kw: log("flashing: node ...")
                        or flash_mod.Flashed(info, "banner", 0.0, False))
    _, stream = start_fake_board()
    board = Board.open(load_station("s1"), link_factory=lambda: Link(stream))
    try:
        board.attach_recovery(SimpleNamespace(hex="hex", primary=Path(".")))
        capsys.readouterr()
        assert board.reboot_hook() == "banner"
        out, err = capsys.readouterr()
        assert out == "", out
        assert "waits in the bootloader" in err and "flashing: node" in err
    finally:
        board.close()


def test_open_holds_nothing_when_the_probe_fails(lab):  # noqa: F811
    _, stream = start_fake_board()
    stream.close()                                      # a port that opens, with nothing answering through it
    with pytest.raises(TransportError):
        Board.open(load_station("s1"), link_factory=lambda: Link(stream))
    assert "rigA" not in os.environ.get(HELD_ENV, "")
    lock = RigLock("rigA").acquire()                    # free: neither busy nor a nested hold
    assert not lock.nested
    lock.release()


def test_a_reconnect_looks_again_when_the_listed_port_is_already_gone(lab, monkeypatch):  # noqa: F811
    """Windows can still list a port for a moment after a reset out of
    MinimalBoot took it away: the open fails with FileNotFoundError, and the
    reconnect looks again instead of failing. A port another program holds
    is refused at once, never retried."""
    import treadmill.board as board_module
    from treadmill.link.discover import Found

    second = start_fake_board()[1]
    opens = iter([start_fake_board()[1],
                  TransportError("COM0: could not open port 'COM0': FileNotFoundError(2, 'The system cannot "
                                 "find the file specified.', None, 2)"),
                  second,
                  TransportError("COM0: could not open port 'COM0': PermissionError(13, 'Access is denied.', "
                                 "None, 5)")])

    def open_serial(port):
        got = next(opens)
        if isinstance(got, Exception):
            raise got
        return got

    monkeypatch.setattr(board_module, "find_port", lambda uid, hint=None, timeout=0.0: Found("COM0", uid, "banner"))
    monkeypatch.setattr(board_module, "open_serial", open_serial)
    board = Board.open(load_station("s1"))
    try:
        assert board.reconnect_hook().stream is second
        with pytest.raises(TransportError, match="Access is denied"):
            board.reconnect_hook()
    finally:
        board.close()


def test_a_hand_off_whose_handle_survives_counts_the_next_image_s_banner_as_the_drop(lab):  # noqa: F811
    """A TR+ came back on USB about 230 ms after it left and the host kept the
    old handle valid, so the stream never ended while the next image's text
    arrived on it (a C64 Ultimate station, 2026-12-02): the banner is the
    drop. With neither, the wait times out."""
    _, first = start_fake_board()
    _, second = start_fake_board()
    board = Board.open(load_station("s1"), link_factory=lambda: Link(first))
    try:
        board.reconnect_hook = lambda: Link(second)
        with pytest.raises(LinkError, match="did not drop"):
            board.reconnect_after_drop(0.3)
        assert board.link.stream is first
        board.link.stream.tap.chunks.append((time.monotonic(), b"TeensyROM+ v0.9 *minimal* is on-line\r\n"))
        board.reconnect_after_drop(2.0)
        assert board.link.stream is second and board.recoveries == []
    finally:
        board.close()
