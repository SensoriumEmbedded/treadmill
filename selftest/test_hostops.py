"""The extension host's install and removal (treadmill.hostops): the record
read from serial or from the C64, and a round trip on the fake board."""

import pytest

from selftest.fake_board import fake_host_package, start_fake_board
from selftest.test_plugin import lab  # noqa: F401
from treadmill import hostops
from treadmill.board import Board
from treadmill.c64.keys import KernalKeys
from treadmill.c64.settings import Settings
from treadmill.firmware.hexinfo import HOST_NONE
from treadmill.hostops import (
    INSTALLED, NOT_INSTALLED, REMOVED, HostOpsError, Outcome, Record, boot_record, install_host, package_host_line,
    remove_host, shown_record,
)
from treadmill.link import Link
from treadmill.observe.channels import ScreenChannel
from treadmill.station import load_station


def test_the_record_is_read_from_serial_and_from_the_c64_s_wrapped_line():
    serial = ("TeensyROM+ v0.9.1 is on-line\r\nExtension boot: no record ($00000000 at $2027ff00)\r\n"
              "Extension boot: extension host installed (code $30, detail $1c000)\r\n")
    assert boot_record(serial) == Record("extension host installed", 0x30, 0x1C000, "serial")
    assert boot_record("Extension boot: no record ($00000000 at $2027ff00)") is None
    line = "Extension: extension host installed ($30/$1c000)".ljust(80)
    assert shown_record([line[:40], line[40:]]) == Record("extension host installed", 0x30, 0x1C000, "c64")
    removed = shown_record(["EXTENSION: EXTENSION HOST REMOVED ($40)".ljust(40)])
    assert removed == Record("EXTENSION HOST REMOVED", 0x40, 0, "c64"), "the C64 leaves a zero detail off"
    assert Outcome(True, removed, "", "").removed_cleanly(), "case-folded: the screen decides the case"
    assert shown_record(["Extension: nothing here".ljust(40)]) is None


def test_a_removal_with_a_detail_is_not_clean():
    """$40 with the erase's status as the detail: the tag is gone, part of the payload is not."""
    assert not Outcome(True, Record(REMOVED, 0x40, 0x0D, "serial"), "", "").removed_cleanly()
    assert not Outcome(True, Record("host removal failed", 0x41, 0x0D, "serial"), "", "").removed_cleanly()
    assert not Outcome(True, None, "", "").said(INSTALLED)


def test_the_package_names_the_host_the_page_will_show():
    assert package_host_line(fake_host_package(b"Stock")) == "Stock  ABI 2  services $0020"
    with pytest.raises(HostOpsError):
        package_host_line(b"TRH0" + bytes(0x2040))
    with pytest.raises(HostOpsError):
        package_host_line(b"TRH1")


@pytest.fixture
def host_station(lab, monkeypatch):  # noqa: F811
    monkeypatch.setattr(hostops, "SETTLE_S", 3.0)
    fake, stream = start_fake_board()
    board = Board.open(load_station("s1"), link_factory=lambda: Link(stream))
    board.reconnect_hook = lambda: Link(fake.host_stream)
    screen = ScreenChannel(lambda: board.link, None, None, None, dma_allowed=lambda: True)
    keys = KernalKeys(board)
    try:
        yield fake, board, screen, Settings(screen, keys, timeout=10.0, log=lambda *a: None)
    finally:
        board.close()


def test_a_round_trip_takes_the_record_from_the_c64_when_serial_misses_it(host_station):
    fake, board, screen, settings = host_station
    fake.faults["host_record_c64_only"] = True
    package = fake_host_package()
    done = install_host(board, screen, package, "/treadmill/HOST.TRH")
    assert done.rebooted and done.said(INSTALLED) and done.record.where == "c64"
    assert done.record.detail == len(package) - 64
    assert settings.installed_extension().host == package_host_line(package)
    gone = remove_host(board, settings)
    assert gone.rebooted and gone.removed_cleanly() and gone.record.where == "c64"
    again = remove_host(board, settings)
    assert not again.rebooted and NOT_INSTALLED in again.screen
    assert settings.installed_extension().host == HOST_NONE


def test_a_package_the_firmware_refuses_writes_nothing(host_station):
    fake, board, screen, settings = host_station
    refused = install_host(board, screen, b"TRH1" + bytes(100), "/treadmill/SHORT.TRH")
    assert not refused.rebooted and refused.record is None and "Not a valid host package" in refused.screen
    assert fake.extension_host == HOST_NONE
    with pytest.raises(HostOpsError):
        install_host(board, screen, fake_host_package(), "/treadmill/host.bin")
