"""reustream and isrwait without hardware: the REU filled in runs nothing is
sent during, the SD card's files made and taken away, a card or a firmware
that cannot run it refused before anything is written, and the interrupt
waits begun and ended beside a soak."""

import re
import struct
from pathlib import Path

import pytest

import treadmill.link.dbgcmds as dbgcmds
from selftest.fake_board import start_fake_board
from selftest.test_plugin import lab  # noqa: F401  (the fake station and environment)
from treadmill.board import Board
from treadmill.c64.keys import KernalKeys
from treadmill.c64.settings import REU_SIZES, Settings, SettingsError
from treadmill.link import DebugCommands, Link, Refused
from treadmill.observe.channels import ScreenChannel
from treadmill.probes import isrwait, reustream
from treadmill.probes.isrwait import IsrWaitProbe, Symbols, elf_functions
from treadmill.probes.reustream import NotHere, ReuStreamProbe
from treadmill.probes.reuloop import ReuLoopProbe
from treadmill.programs.build import SOURCES
from treadmill.soaks import soak
from treadmill.station import load_station
from treadmill.sweeps import SweepError

QUIET = {"log": lambda m: None}
SEEK = "6007c360 00000008 T FatFile::seekSet veneer\n"


@pytest.fixture
def bench(lab, monkeypatch, tmp_path: Path):  # noqa: F811
    """``bench(**fake)``: the fake board, a Board on it, and a stand-in program."""
    monkeypatch.setattr(dbgcmds, "TEXT_REPLY", (3.0, 0.05, 20.0))
    for name, value in {"WRITE_S": 0.0, "READ_S": 0.0, "SLACK_S": 0.4, "LATE_S": 0.6, "ASK_AGAIN_S": 0.2}.items():
        monkeypatch.setattr(reustream, name, value)
    prg = tmp_path / "reustream.prg"
    prg.write_bytes(bytes([0x01, 0x08]) + bytes(16))
    boards = []

    def open_(**fake):
        board_, stream = start_fake_board(special_io="512KB REU", **fake)
        boards.append(Board.open(load_station("s1"), link_factory=lambda: Link(stream)))
        return board_, boards[-1], prg

    yield open_
    for board in boards:
        board.close()


def page(board) -> Settings:
    screen = ScreenChannel(lambda: board.link, None, None, None, dma_allowed=lambda: True)
    return Settings(screen, KernalKeys(board), timeout=10.0, **QUIET)


def on_card(board, prg) -> ReuStreamProbe:
    return ReuStreamProbe(board, prg, sd=True, settings=page(board), **QUIET)


def test_the_results_are_read_where_the_program_keeps_them():
    source = (SOURCES / "reustream.a").read_text(encoding="utf-8")
    at = {name: int(value, 16) for name, value in re.findall(r"^(\w+) *= *par\+\$(\w+)", source, re.M)}
    ours = dict(marker="MARKER", go="GO", done="DONE", first="FIRST", bad="BAD", faults="FAULTS", noeob="NOEOB",
                fseen="FSEEN", fpage="FPAGE", fblock="FBLOCK", logx="LOGX", odd="ODD", badlog="BADLOG")
    assert {n: at[n] for n in ours} == {n: getattr(reustream, ours[n]) for n in ours}
    assert [at[n] - at["first"] for n in ("count", "wpasses", "passes", "level", "seed", "good")] == [2, 4, 5, 6, 7, 8]


def test_an_reu_in_ram_is_filled_in_runs_nothing_interrupts(bench):
    fake, board, prg = bench()
    result = soak(ReuStreamProbe(board, prg, **QUIET), 2.5, 1.0, **QUIET)
    assert result.clean and len(result.intervals) >= 2, result.describe()
    assert result.samples == len(result.intervals) * 64 * (32 * reustream.RAM_WRITES + 1)
    assert fake.reu_interrupted == 0 and len(fake.reu_runs) == len(result.intervals)
    first, pages, writes, reads, level, seed, good = struct.unpack("<HHBBBBB", fake.reu_runs[0])
    assert (first, pages, writes, reads, level, good) == (0, 64, reustream.RAM_WRITES, 1, 1, 0x50)
    assert fake.reu_size == "Auto (RAM)" and not fake.busy


def test_a_bad_status_fails_the_soak_and_is_named(bench):
    fake, board, prg = bench()
    fake.faults["reu_statuses"] = [[0xFF, 0x10, 0xD4]]
    result = soak(ReuStreamProbe(board, prg, **QUIET), 0.5, 1.0, **QUIET)
    assert result.failures == 3 and not result.clean
    assert "1 with Fault, 1 without End of Block, 1 with another wrong status" in result.intervals[0].note
    assert "first $FF on page 7, write pass 2" in result.intervals[0].note


def test_a_run_that_never_ends_is_a_hang(bench):
    fake, board, prg = bench()
    fake.faults["reu_stream_hangs"] = True
    result = soak(ReuStreamProbe(board, prg, **QUIET), 0.5, 1.0, **QUIET)
    assert result.hangs == 1 and not result.clean and not fake.busy


def test_each_run_has_a_seed_of_its_own(bench):
    """A file still holds the last run's pattern, which would hide a lost write."""
    fake, board, prg = bench()
    probe = ReuStreamProbe(board, prg, **QUIET)
    probe.rng.seed(1)
    soak(probe, 2.5, 1.0, **QUIET)
    assert len({run[7] for run in fake.reu_runs}) == len(fake.reu_runs) >= 2


@pytest.mark.parametrize("size", ["Auto (RAM)", "256K (RAM)"])
def test_16m_on_the_card_is_set_and_put_back(bench, size):
    fake, board, prg = bench(reu_size=size)
    probe = on_card(board, prg)
    seen = []
    real = probe.sample
    probe.sample = lambda label: (seen.append((fake.reu_size, "/reu.reu" in fake.files)), real(label))[1]
    result = soak(probe, 0.5, 1.0, **QUIET)
    assert result.clean and result.samples == len(result.intervals) * 2048 * 33, result.describe()
    assert fake.reu_interrupted == 0
    assert set(seen) == {("16MB (SD)", True)}
    assert fake.reu_size == size and "/reu.reu" not in fake.files


@pytest.mark.parametrize("sd, fake, files, why", [
    (True, {}, {"/reu.reu": b"mine"}, "already has /reu.reu"),
    (True, {"reu_image": "SD:/geos/work.reu"}, {"/geos/work.reu": b"mine"}, "work.reu"),
    (True, {"reu_on_sd": False}, {}, "keeps no REU on the SD card"),
    (False, {"reu_size": "16MB (SD)"}, {"/reu.reu": b"mine"}, "would overwrite it"),
])
def test_a_card_or_a_firmware_it_cannot_use_is_left_alone(bench, sd, fake, files, why):
    board_, board, prg = bench(**fake)
    board_.files.update(files)
    probe = on_card(board, prg) if sd else ReuStreamProbe(board, prg, **QUIET)
    with pytest.raises(NotHere, match=why):
        soak(probe, 0.5, 1.0, **QUIET)
    assert board_.reu_size == fake.get("reu_size", "Auto (RAM)")
    assert not board_.reu_runs, "no run was started"
    assert {p: board_.files.get(p) for p in files} == files
    assert {p for p in board_.files if p.startswith("/reu.")} == {p for p in files if p.startswith("/reu.")}


def test_a_file_past_the_first_page_of_the_listing_is_seen(bench):
    fake, board, prg = bench()
    fake.files.update({f"/a{n:04d}.prg": b"x" for n in range(1100)})
    fake.files["/reu.reu"] = b"mine"
    with pytest.raises(NotHere, match="already has /reu.reu"):
        soak(on_card(board, prg), 0.5, 1.0, **QUIET)
    assert fake.files["/reu.reu"] == b"mine" and not fake.reu_runs and fake.reu_size == "Auto (RAM)"


@pytest.mark.parametrize("refusals", [1, 9])
def test_a_refused_delete_is_tried_again_and_never_passed_over(bench, refusals):
    fake, board, prg = bench()
    real, left = board.link.delete_file, [refusals]

    def flaky(path, drive="sd"):
        if path == "/reu.reu" and left[0]:
            left[0] -= 1
            raise Refused("delete /reu.reu", "Timeout!")
        return real(path, drive)

    board.link.delete_file = flaky
    probe = on_card(board, prg)
    if refusals == 1:
        assert soak(probe, 0.5, 1.0, **QUIET).clean
        assert not [f for f in fake.files if f.startswith("/reu.")]
    else:
        with pytest.raises(SweepError, match="/reu.reu would not delete and is still on the SD card"):
            soak(probe, 0.5, 1.0, **QUIET)
    assert fake.reu_size == "Auto (RAM)"


def test_a_size_that_will_not_go_back_is_said_and_the_file_still_goes(bench):
    fake, board, prg = bench()
    probe = on_card(board, prg)
    real = probe.settings.set_reu_size

    def stuck(want):
        if want == "Auto (RAM)":
            raise SettingsError("the key did nothing")
        return real(want)

    probe.settings.set_reu_size = stuck
    with pytest.raises(SweepError, match=r"TR\+ REU Size could not be put back to 'Auto \(RAM\)'"):
        soak(probe, 0.5, 1.0, **QUIET)
    assert "/reu.reu" not in fake.files


@pytest.mark.parametrize("ui_page", [True, False], ids=["b_on_row_13", "i_on_row_12"])
def test_every_reu_size_is_reached_past_a_half_printed_one(bench, ui_page):
    fake, board, _ = bench(ui_page=ui_page)       # the key is the page's own: i before the + page, b since
    settings = page(board)
    for want in (*REU_SIZES[::-1], "Auto (RAM)"):
        settings.set_reu_size(want)
        assert fake.reu_size == want and settings.reu_size_now() == (want, "SD:/reu.reu")
    with pytest.raises(SettingsError, match="one of Auto"):
        settings.set_reu_size("16M")


def test_firmware_without_the_reu_size_says_so(bench):
    _, board, _ = bench(reu_on_sd=False)
    assert page(board).reu_size_now() == (None, None)
    with pytest.raises(SettingsError, match="has no TR. REU Size"):
        page(board).set_reu_size("16MB (SD)")


def test_firmware_that_cannot_make_its_file_fails(bench):
    """Firmware that has an REU on the card and could not start one is not
    firmware without it."""
    fake, board, prg = bench()
    fake.faults["reu_file_fails"] = True
    with pytest.raises(SweepError, match="can't make /reu.reu 16384K") as caught:
        soak(on_card(board, prg), 0.5, 1.0, **QUIET)
    assert not isinstance(caught.value, NotHere)
    assert "/reu.reu" not in fake.files and fake.reu_size == "Auto (RAM)"


@pytest.mark.parametrize("dead, hangs", [(1, 0), (2, 1)])
def test_a_launch_partway_that_never_comes_up_does_not_end_the_soak(bench, monkeypatch, dead, hangs):
    fake, board, prg = bench()
    monkeypatch.setattr(reustream, "START_S", 0.6)
    probe = ReuStreamProbe(board, prg, **QUIET)
    real, calls = probe.sample, []

    def sample(label):
        calls.append(label)
        if len(calls) == 2:
            fake.faults["dead_launches"] = dead
        return real(label)

    probe.sample = sample
    result = soak(probe, 5.0, 1.0, **QUIET)
    assert len(result.intervals) >= 3 and result.hangs == hangs and not result.failures, result.describe()
    assert board.recoveries.count("setup-retry reustream") == 1
    assert not result.intervals[-1].hung and result.clean == (hangs == 0)


def test_an_reu_that_is_not_selected_says_so(bench, monkeypatch):
    fake, board, prg = bench()
    monkeypatch.setattr(reustream, "START_S", 0.6)
    fake.special_io, fake.chatter_on_launch = "Swift-Turbo/Modem", "Loading IO handler: Swift-Turbo/Modem\n"
    with pytest.raises(SweepError, match="is Special IO set to one"):
        soak(ReuStreamProbe(board, prg, **QUIET), 0.5, 1.0, **QUIET)


def _waits(board, symbols=SEEK):
    return IsrWaitProbe(DebugCommands(lambda: board.link, {isrwait.DEFINE}), Symbols(symbols))


def test_isrwait_times_each_interval_and_fails_a_long_wait(bench, tmp_path):
    fake, board, prg = bench()
    fake.debug_defines = {isrwait.DEFINE}
    fake.faults["isr_waits"] = [[(255, 0xCA8A)], [(4846, 0x6007C360), (118, 0x6007C364)]]
    result = soak(ReuLoopProbe(board, prg, **QUIET), 1.0, 0.3, beside=_waits(board), **QUIET)
    assert not result.failures and not result.hangs and not result.clean
    assert [i.waits["worst_ns"] for i in result.intervals[:3]] == [255, 4846, 11]
    assert len(result.late) == 1 and "4,846 nS to end, at FatFile::seekSet veneer+0x0" in result.describe()
    assert result.to_dict()["intervals"][1]["isr_wait"]["listed"][1] == {"ns": 118, "in": "FatFile::seekSet veneer+0x4"}


def test_isrwait_leaves_a_reustream_run_alone(bench):
    """The run is begun and ended around by the probe itself, so its launches
    are not timed and neither letter reaches the board during the run."""
    fake, board, prg = bench()
    fake.debug_defines = {isrwait.DEFINE}
    result = soak(ReuStreamProbe(board, prg, **QUIET), 2.0, 1.0, beside=_waits(board), **QUIET)
    assert result.clean and all(i.waits["timed"] for i in result.intervals), result.describe()
    assert fake.letters == ["W1", "W0"] * len(result.intervals) and fake.reu_interrupted == 0


def test_a_timing_the_board_lost_fails_rather_than_passes(bench):
    fake, board, prg = bench()
    fake.debug_defines = {isrwait.DEFINE}
    waits = _waits(board)
    waits.begin("x")
    fake.isr_since = None                                    # the board restarted
    assert "was not timing" in isrwait.failed(waits.end())
    assert isrwait.failed(None) is None
    whole = fake._isr_waits("1") and fake._isr_waits("0").replace(" 0 timed", " 9 timed")
    assert "cut short" in isrwait.failed(isrwait.parse(whole[:-20], Symbols()))


def test_functions_are_read_from_an_elf():
    names = b"\0loop\0data\0"
    syms = b"".join(struct.pack("<IIIBBH", *s) for s in
                    [(0, 0, 0, 0, 0, 0), (1, 0xCA41, 0x100, 0x12, 0, 1), (6, 0x20000000, 4, 0x11, 0, 2)])
    head = 52
    sections = [(0,) * 10, (0, 2, 0, 0, head, len(syms), 2, 0, 0, 16), (0, 3, 0, 0, head + len(syms), len(names), 0, 0, 0, 0)]
    elf = bytearray(b"\x7fELF\x01\x01" + bytes(46))
    struct.pack_into("<I", elf, 32, head + len(syms) + len(names))
    struct.pack_into("<HH", elf, 46, 40, len(sections))
    elf += syms + names + b"".join(struct.pack("<10I", *s) for s in sections)
    symbols = Symbols(elf_functions(bytes(elf)))
    assert symbols.name(0xCA8A) == "loop+0x4a" and symbols.name(0x20000000) == "0x20000000"
    with pytest.raises(ValueError):
        elf_functions(b"MZ")


def test_a_build_keeps_its_symbols_and_not_its_work_folder(tmp_path: Path):
    from treadmill.firmware.build import _keep_symbols
    work = tmp_path / "run-abc123" / "main"
    work.mkdir(parents=True)
    (work / "Teensy.ino.elf").write_bytes(b"not an elf")
    said = []
    _keep_symbols(tmp_path, said.append)
    assert "no symbols from the build" in said[0] and not list(tmp_path.glob("run-*"))
    hex_path = tmp_path / "TeensyROM+_x_full.hex"
    assert Symbols.beside(hex_path).name(0x6007C360) == "0x6007c360" == Symbols.beside(None).name(0x6007C360)
    (tmp_path / isrwait.SYMBOLS_FILE).write_text(SEEK, encoding="utf-8")
    assert Symbols.beside(hex_path).name(0x6007C360) == "FatFile::seekSet veneer+0x0"
