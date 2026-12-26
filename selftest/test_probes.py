"""The DMA-path probes on the fake board: the firmware's z### pattern test,
the C64's own REU loop with the Settings page that turns the REU on, the
C64's own writes beside z###, screen noise beside a workload, the VIC's
fetches from an Ultimax cartridge, and what each makes of a stall, a crash or
a hang."""

import functools
import time
from pathlib import Path

import pytest

import selftest.fake_menu as fake_menu
import treadmill.link.dbgcmds as dbgcmds
from selftest.fake_board import KNOB_DEFAULTS, start_fake_board
from selftest.fake_multiio import FakeMultiIO
from selftest.test_plugin import lab  # noqa: F401  (the fake station and environment)
from selftest.test_power_ladder import power_lab  # noqa: F401  (a rig with the mains relay)
from selftest.test_station_keyboard import kb_lab  # noqa: F401
from treadmill.board import Board
from treadmill.c64.keys import KernalKeys
from treadmill.c64.settings import (
    FORMER_NAMES, NONE_FITS, REU, SPECIAL_IO, Settings, SettingsError, multi_io_set,
)
from treadmill.link import DebugCommands, Link, LinkError
from treadmill.observe.channels import ScreenChannel
from treadmill.probes.cpuwatch import CpuWatchProbe
from treadmill.probes.krread import KrReadProbe, ksense_mode, probe_kernal
from treadmill.probes.noise import NoiseProbe
from treadmill.probes.refresh import RefreshProbe
from treadmill.probes.reuloop import ReuFf00Probe, ReuLoopProbe
from treadmill.probes.vicrom import VicRomProbe
from treadmill.probes.zpattern import ZPatternProbe
from treadmill.soaks import soak
from treadmill.station import load_station
from treadmill.sweeps import KNOBS, Sample, SearchSpec, Sweep, SweepError

DEFINES = {"Dbg_SerTimChg", "Dbg_SerDMA"}


@pytest.fixture
def fake_station(lab, monkeypatch):  # noqa: F811
    monkeypatch.setattr(dbgcmds, "TEXT_REPLY", (3.0, 0.05, 20.0))
    monkeypatch.setattr(dbgcmds, "LONG_REPLY_GAP_S", 0.2)
    fake, stream = start_fake_board(debug_defines=set(DEFINES))
    board = Board.open(load_station("s1"), link_factory=lambda: Link(stream), fw_defines=tuple(DEFINES))
    try:
        yield fake, board, DebugCommands(board.link, DEFINES)
    finally:
        board.close()


def _error_json(err: str) -> dict:
    """The error a --json command printed: the last line of stderr, after its diagnostics
    (a sweep states its warm-up first)."""
    import json
    return json.loads(err.strip().splitlines()[-1])


def test_zpattern_finds_the_dmasetup_window_with_the_sums_held(fake_station):
    fake, board, dbg = fake_station
    probe = ZPatternProbe(board, dbg, pages=4, log=lambda m: None)
    margin = Sweep(dbg, KNOBS["e"], probe, SearchSpec(both=True, step=20, fine=5), log=lambda m: None).run()
    down, up = margin.edges["down"], margin.edges["up"]
    assert (down.clean_to, down.first_fail, up.clean_to, up.first_fail) == (380, 375, 480, 485)
    assert up.probes == ["zpattern"] and fake.letters.count("z004") == len(margin.points) + 1, \
        "a z004 a point, and one at the default after the walk"
    assert margin.after == {"clean": True, "restarted": False, "notes": []}
    bad = next(p for p in margin.points if p.failed)
    assert bad.samples == 2 * 5 * 4 * 256 and "pre-fill 0" in bad.notes[0] and "$ff over $ff" not in bad.notes[0]
    assert fake.knobs == KNOB_DEFAULTS and margin.restored
    assert fake.letters[-1] == "td", "the defaults come back before the reset to the menu"


def test_zpattern_counts_a_stall_as_a_hang(fake_station):
    fake, board, dbg = fake_station
    fake.faults["z_stall"] = True
    got = ZPatternProbe(board, dbg, pages=4).sample("e430")
    assert got.hung and got.failures == 1 and "no pattern write on pass 3" in got.note


def test_zpattern_needs_its_define_and_a_sane_page_count(fake_station):
    fake, board, dbg = fake_station
    with pytest.raises(SweepError) as e:
        ZPatternProbe(board, DebugCommands(board.link, {"Dbg_SerTimChg"})).setup()
    assert "Dbg_SerDMA" in str(e.value)
    with pytest.raises(SweepError):
        ZPatternProbe(board, dbg, pages=1000)


def _settings(board) -> Settings:
    screen = ScreenChannel(board.link, None, None, None, dma_allowed=lambda: True)
    return Settings(screen, KernalKeys(board), timeout=10.0, log=lambda m: None)


def test_the_settings_page_sets_special_io_and_puts_it_back(fake_station):
    fake, board, dbg = fake_station
    settings = _settings(board)
    assert settings.special_io_now() == "None"
    with settings.special_io(REU) as was:
        assert was == "None" and fake.special_io == REU
        assert fake.menu.settings_page is None, "back at the menu inside the block"
    assert fake.special_io == "None" and fake.menu.settings_page is None
    with pytest.raises(SettingsError):
        settings.set_special_io("Turbo Chameleon")


def test_special_io_goes_by_either_name_of_a_renamed_handler(fake_station, monkeypatch):
    fake, board, dbg = fake_station
    settings = _settings(board)
    assert settings.set_special_io("USB Mouse") == "None"
    assert fake.special_io == "USB Mouse In"
    settings.set_special_io("USB Keyboard Out")
    assert fake.special_io == "USB Keyboard Out"
    older_firmware = tuple(FORMER_NAMES.get(n, n) for n in SPECIAL_IO)
    monkeypatch.setattr(fake_menu, "SPECIAL_IO", older_firmware)
    fake.special_io = "None"
    settings.set_special_io("USB Mouse In")
    assert fake.special_io == "USB Mouse"
    assert settings.set_special_io("USB Keyboard") == "USB Mouse"
    assert fake.special_io == "USB Keyboard"


def test_the_multi_io_page_sets_a_set_and_puts_every_field_back(fake_station):
    """Special IO saved Off with SwiftLink in the set: the row keys change
    nothing until Special IO is On, and each row is read only once the page
    is drawn again: a read under the key's "Waiting:" can catch TDrive's
    KERNAL half printed over Off, and taking that as moved presses again."""
    fake, board, dbg = fake_station
    fake.multi_io = FakeMultiIO(Special_IO="Off", SwiftLink="On")
    settings = _settings(board)
    with settings.multi_io({"TDrive": "KERNAL", "REU": "On"}) as was:
        assert was["Special IO"] == "Off" and was["SwiftLink"] == "On" and was["TDrive"] == "Off"
        assert fake.multi_io.running(fake.multi_io.rows) == {"REU": "On", "TDrive": "KERNAL"}
        assert fake.multi_io.rows["Special IO"] == "On" and fake.menu.settings_page is None
        assert fake.serves("REU") and not fake.serves("SwiftLink")
    assert fake.multi_io.rows == FakeMultiIO(Special_IO="Off", SwiftLink="On").rows
    assert fake.menu.settings_page is None


def test_a_multi_io_set_comes_apart_and_together_in_steps_the_firmware_allows(fake_station):
    """From all three to the REU alone, TDrive goes last: off SwiftLink +
    REU it would not move, that set being untested. Back again, SwiftLink
    shows -- beside the REU alone and waits until TDrive is on."""
    fake, board, dbg = fake_station
    fake.multi_io = FakeMultiIO(Special_IO="On", TDrive="KERNAL", SwiftLink="On", REU="On")
    settings = _settings(board)
    assert settings.multi_io_now()["SwiftLink"] == "On"
    with settings.multi_io({"REU": "On"}):
        assert fake.multi_io.running(fake.multi_io.rows) == {"REU": "On"}
        assert fake.multi_io.fields()["SwiftLink"] == NONE_FITS
    assert fake.multi_io.running(fake.multi_io.rows) == {"SwiftLink": "On", "REU": "On", "TDrive": "KERNAL"}


def test_an_untested_multi_io_set_needs_untested_sets_allowed_first(fake_station):
    """SwiftLink + REU fits but nobody has run it: the REU shows -- beside
    SwiftLink until untested sets are allowed, and hiding them again with
    the set still on would clear it, so that comes after the set is gone."""
    fake, board, dbg = fake_station
    fake.multi_io = FakeMultiIO(Special_IO="On")
    settings = _settings(board)
    with settings.multi_io({"SwiftLink": "On", "REU": "On", "Untested": "Allow"}):
        assert fake.multi_io.running(fake.multi_io.rows) == {"SwiftLink": "On", "REU": "On"}
    assert fake.multi_io.rows == FakeMultiIO(Special_IO="On").rows


def test_a_multi_io_set_that_cannot_run_raises_and_puts_back_what_it_found(fake_station):
    """MIDI and the REU both clear the IRQ line: with MIDI on, the REU shows
    --, and the set stops there; the rows it had changed go back."""
    fake, board, dbg = fake_station
    fake.multi_io = FakeMultiIO(Special_IO="On", USB_Mouse="On")
    settings = _settings(board)
    with pytest.raises(SettingsError) as e:
        with settings.multi_io({"MIDI": "Sequential", "REU": "On"}):
            raise AssertionError("the block runs only under its set")
    assert "REU: '--'" in str(e.value) and "MIDI=Sequential" in str(e.value)
    assert fake.multi_io.rows == FakeMultiIO(Special_IO="On", USB_Mouse="On").rows
    with pytest.raises(SettingsError) as e:
        settings.set_special_io(REU)
    assert "Multi IO page" in str(e.value) and fake.multi_io.rows["Special IO"] == "On"
    fake.multi_io = None
    with pytest.raises(SettingsError) as e:
        settings.set_multi_io({"REU": "On"})
    assert "no Multi IO page" in str(e.value) and fake.special_io == "None"


def test_multi_io_sets_are_read_from_rows_and_settings():
    assert multi_io_set("TDrive=KERNAL, swiftlink=on,REU=On") == {"TDrive": "KERNAL", "SwiftLink": "On", "REU": "On"}
    assert multi_io_set("Kernal Replace=On,untested=allow") == {"Kernal Replace": "On", "Untested IO combos": "Allow"}
    for text, said in (("TDrive", "give ROW=SETTING"), ("Special IO=On", "give ROW=SETTING"),
                       ("REU=Maybe", "one of Off, On"), ("REU=On,REU=Off", "REU twice")):
        with pytest.raises(SettingsError) as e:
            multi_io_set(text)
        assert said in str(e.value), text


def _reu_program(tmp_path: Path) -> Path:
    prg = tmp_path / "reuloop.prg"
    prg.write_bytes(bytes([0x01, 0x08]) + bytes(16))           # the fake runs the name, not the bytes
    return prg


def test_reuloop_finds_the_dmasetup_window_reading_back_at_the_defaults(fake_station, tmp_path: Path):
    fake, board, dbg = fake_station
    fake.special_io = REU
    probe = ReuLoopProbe(board, _reu_program(tmp_path), dwell=0.5, log=lambda m: None)
    margin = Sweep(dbg, KNOBS["e"], probe, SearchSpec(both=True, step=20, fine=5), log=lambda m: None).run()
    down, up = margin.edges["down"], margin.edges["up"]
    assert (down.clean_to, down.first_fail, up.clean_to, up.first_fail) == (380, 375, 480, 485)
    bad = next(p for p in margin.points if p.failed)
    assert bad.samples > 20 and "bad of" in bad.notes[0]
    assert fake.set_while_running == 0, "no transfer runs while the three values go in one at a time"
    assert fake.c64loop is None and margin.restored, "the C64 is reset to the menu after the sweep"


def test_reuloop_ff00_finds_the_assert_that_spoils_the_write_that_starts_a_transfer(fake_station, tmp_path: Path):
    """The rounds stay good: only the $FF00 write's read-back says the assert came too soon."""
    fake, board, dbg = fake_station
    fake.special_io = REU
    fake.ff00_edge = 22
    prg = tmp_path / "reuloop-ff00.prg"
    prg.write_bytes(bytes([0x01, 0x08]) + bytes(16))
    probe = ReuFf00Probe(board, prg, dwell=0.5, log=lambda m: None)
    margin = Sweep(dbg, KNOBS["a"], probe, SearchSpec(stop=0, step=10, fine=2), log=lambda m: None).run()
    down = margin.edges["down"]
    assert down.first_fail < fake.ff00_edge <= down.clean_to and down.clean_to - down.first_fail <= 2
    bad = next(p for p in margin.points if p.failed)
    seen = bad.measures["reuloop-ff00"][0]
    assert seen["bad_rounds"] == 0 and seen["wrong_ff00"] > 0 and "$FF00 writes read back wrong" in bad.notes[0]
    assert bad.samples == sum(3 * m["rounds"] for m in bad.measures["reuloop-ff00"]), "a compare and two starts a round"
    clean = next(p for p in margin.points if not p.failed)
    assert clean.measures["reuloop-ff00"][0]["wrong_ff00"] == 0 and clean.notes == []
    assert fake.c64loop is None and margin.restored


def _refresh_probe(board, tmp_path: Path) -> RefreshProbe:
    prg = tmp_path / "refresh.prg"
    prg.write_bytes(bytes([0x01, 0x08]) + bytes(range(256)) * 2)
    return RefreshProbe(board, prg, dwell=0.5, log=lambda m: None)


@pytest.mark.parametrize("rw_delay, clean, fails", [(True, 396, 395), (False, 426, 425)])
def test_refresh_finds_the_dmasetup_that_corrupts_ram_the_dma_is_not_pointed_at(fake_station, tmp_path: Path, rw_delay,
                                                                               clean, fails):
    """The REU loop is clean to 380 there: the bytes a DMA writes are right. With nS_DMARWDelay the edge moves by it."""
    fake, board, dbg = fake_station
    fake.special_io, fake.rw_delay = REU, rw_delay
    margin = Sweep(dbg, KNOBS["e"], _refresh_probe(board, tmp_path), SearchSpec(both=True, step=10, fine=1),
                   log=lambda m: None).run()
    down, up = margin.edges["down"], margin.edges["up"]
    assert (down.clean_to, down.first_fail, up.clean_to, up.first_fail) == (clean, fails, 480, 481)
    low = next(p for p in margin.points if p.value == fails).measures["refresh"][0]
    high = next(p for p in margin.points if p.value == 481).measures["refresh"][0]
    assert low["refreshed"] and not low["landed"] and high["landed"] and not high["refreshed"]
    assert fake.set_while_running == 0, "no transfer runs while the three values go in one at a time"
    assert margin.restored and fake.c64loop is None


def test_refresh_finds_where_the_rw_delay_is_too_long(fake_station, tmp_path: Path):
    fake, board, dbg = fake_station
    fake.special_io = REU
    margin = Sweep(dbg, KNOBS["j"], _refresh_probe(board, tmp_path), SearchSpec(both=True, step=20, fine=2),
                   log=lambda m: None).run()
    assert margin.edges["down"].limit == 0 and margin.edges["up"].clean_to in (229, 230)


def test_refresh_never_takes_a_corrupted_programs_counts_for_a_clean_sample(fake_station, tmp_path: Path):
    fake, board, dbg = fake_station
    fake.special_io = REU
    fake.faults["refresh_corrupts"] = True
    margin = Sweep(dbg, KNOBS["j"], _refresh_probe(board, tmp_path), SearchSpec(values=(240, 30)),
                   log=lambda m: None).run()
    first, second = margin.points
    assert first.hung and "program was corrupted" in first.notes[0] and "$0900 $" in first.notes[0]
    assert not second.failed, "launched again before the next value"


def test_refresh_reads_a_program_that_looks_changed_again(fake_station, tmp_path: Path, monkeypatch):
    """One bad read of the program is a bad read, not a corrupted program."""
    fake, board, dbg = fake_station
    fake.special_io = REU
    logs: list[str] = []
    probe = _refresh_probe(board, tmp_path)
    probe.log = logs.append
    read, bad = board.link.read_memory, [2]

    def once_wrong(at, length, **kw):
        got = read(at, length, **kw)
        if at == 0x0801 and bad[0]:
            bad[0] -= 1
            if not bad[0]:
                return bytes([got[0] ^ 1]) + got[1:]
        return got

    monkeypatch.setattr(board.link, "read_memory", once_wrong)
    probe.setup()
    got = probe.sample("430")
    assert not bad[0] and not got.hung and got.failures == 0
    assert any("1 byte(s) different, then 0: $0801" in line for line in logs)
    probe.teardown()


def test_the_reu_loop_stops_by_itself_before_the_timing_goes_back(fake_station, tmp_path: Path, monkeypatch):
    """Told to stop only once the defaults were back, a round of it ran while they went back one at a time."""
    fake, board, dbg = fake_station
    fake.special_io = REU
    probe = ReuLoopProbe(board, _reu_program(tmp_path), dwell=0.3, log=lambda m: None)
    probe.setup()
    monkeypatch.setattr(probe, "_stop", lambda: pytest.fail("the host had to stop it"))
    got = probe.sample("430")
    assert got.failures == 0 and not got.hung and abs(got.samples - probe.rate * 0.3) < 3, "the rounds it was given"
    monkeypatch.undo()
    probe.teardown()


def test_a_reu_loop_that_races_is_relaunched_and_sampled_again(fake_station, tmp_path: Path):
    """The program times its rounds itself: the host only sees that they were done in time."""
    fake, board, dbg = fake_station
    fake.special_io = REU
    fake.faults["reu_races_above"] = {"e": 435}
    logs: list[str] = []
    probe = ReuLoopProbe(board, _reu_program(tmp_path), dwell=0.3, log=logs.append)
    Sweep(dbg, KNOBS["e"], probe, SearchSpec(values=(430, 440)), log=lambda m: None).run()
    raced = [line for line in logs if "times the defaults'" in line]
    assert raced and "440" in raced[0] and "2.0 times" in raced[0], logs


def test_refresh_fails_a_value_where_no_transfer_runs(fake_station, tmp_path: Path):
    """No byte is wrong then: only the REU's own status shows it."""
    fake, board, dbg = fake_station
    fake.special_io = REU
    fake.faults["reu_races_above"] = {"e": 435}
    margin = Sweep(dbg, KNOBS["e"], _refresh_probe(board, tmp_path), SearchSpec(values=(430, 440)),
                   log=lambda m: None).run()
    clean, skipped = margin.points
    assert not clean.failed and skipped.failed
    seen = skipped.measures["refresh"][0]
    assert seen["unequal"] and not (seen["refreshed"] or seen["elsewhere"] or seen["landed"])
    assert "did not report done and equal" in skipped.notes[0]


def test_refresh_sweeps_a_build_that_corrupts_ram_at_its_defaults(fake_station, tmp_path: Path):
    """Refused as a wrong Special IO, the build it exists to find was never measured."""
    fake, board, dbg = fake_station
    fake.special_io, fake.rw_delay, fake.refresh_band = REU, False, (400, 435)
    margin = Sweep(dbg, KNOBS["e"], _refresh_probe(board, tmp_path), SearchSpec(values=(430, 450)),
                   log=lambda m: None).run()
    default, later = margin.points
    assert default.failed and "in the page the VIC refreshes" in default.notes[0] and not later.failed


def test_refresh_wants_an_reu_at_special_io(fake_station, tmp_path: Path):
    fake, board, dbg = fake_station
    with pytest.raises(SweepError) as e:
        _refresh_probe(board, tmp_path).setup()
    assert "no REU answered: is Special IO set to an REU" in str(e.value)


def test_refresh_waits_longer_when_the_values_take_longer_to_set(fake_station, tmp_path: Path, monkeypatch):
    fake, board, dbg = fake_station
    monkeypatch.setattr("treadmill.probes.reuloop.FASTEST_HZ", 2000)    # 2 frames are over in 1 ms
    fake.special_io = REU
    probe = _refresh_probe(board, tmp_path)
    probe._frames = 2
    margin = Sweep(dbg, KNOBS["e"], probe, SearchSpec(values=(430, 450)), log=lambda m: None).run()
    assert probe._frames > 2 and not any(p.failed for p in margin.points)


def test_a_soak_of_refresh_counts_the_bytes_and_one_of_regread_keeps_the_wrong_values(fake_station, tmp_path: Path):
    fake, board, dbg = fake_station
    fake.special_io = REU
    clean = soak(_refresh_probe(board, tmp_path), 0.8, 0.3, log=lambda m: None)
    assert clean.clean and clean.samples % (512 + 32 * 256 + 32) == 0
    dbg.set_knob("j", 0)
    dbg.set_knob("e", 410)
    bad = soak(_refresh_probe(board, tmp_path), 0.8, 0.3, log=lambda m: None)
    assert bad.failures and "in the page the VIC refreshes" in bad.describe() and not bad.hangs
    dbg.restore_defaults()
    dbg.set_knob("p", 203)
    regs = soak(_regread(board, tmp_path), 0.8, 0.3, log=lambda m: None)
    assert set(regs.info["wrong_values"]["$DF02"]) == {"$A7"}, "the fake's $A5 reads $A7 when wrong"
    dbg.restore_defaults()


def test_reuloop_wants_an_reu_at_special_io(fake_station, tmp_path: Path):
    fake, board, dbg = fake_station
    with pytest.raises(SweepError) as e:
        ReuLoopProbe(board, _reu_program(tmp_path), log=lambda m: None).setup()
    assert "is Special IO set to an REU" in str(e.value)


def test_a_crashed_reu_client_is_relaunched_at_the_defaults(fake_station, tmp_path: Path):
    fake, board, dbg = fake_station
    fake.special_io = REU
    fake.faults["reu_collapse_ns"] = 40
    probe = ReuLoopProbe(board, _reu_program(tmp_path), dwell=0.3, log=lambda m: None)
    margin = Sweep(dbg, KNOBS["e"], probe, SearchSpec(scan=(330, 430), step=20), log=lambda m: None).run()
    first, second = margin.points[0], margin.points[1]
    assert (first.value, first.hung) == (330, True) and "stopped" in first.notes[0]
    assert (second.value, second.hung, second.failed) == (350, False, True), "relaunched, then counting again"
    assert [p.failed for p in margin.points[3:]] == [False, False, False]
    assert margin.edges["down"].clean_to == 390 and margin.restored


def test_a_reu_loop_left_broken_is_relaunched_and_sampled_again(fake_station, tmp_path: Path):
    """Backlog 49: past one value the loop counted every round bad from then
    on, the default included, until it was relaunched. A sample with every
    round bad is taken again after a relaunch at the defaults, and the
    second one stands: the edge is the knob's, not the broken loop's."""
    fake, board, dbg = fake_station
    fake.special_io = REU
    fake.faults["reu_breaks_ns"] = 5
    probe = ReuLoopProbe(board, _reu_program(tmp_path), dwell=0.3, log=lambda m: None)
    margin = Sweep(dbg, KNOBS["e"], probe, SearchSpec(stop=520, step=20, fine=5), log=lambda m: None).run()
    assert (margin.last_clean, margin.first_fail) == (480, 485)
    assert margin.after == {"clean": True, "restarted": False, "notes": []}


def test_a_sample_that_slows_partway_fails_as_a_collapse(fake_station, tmp_path: Path):
    """A C64 that hangs partway through a sample counts fewer passes, none of
    them wrong: under 60% of the rate at the defaults, the sample fails, and
    the probe relaunches before the next point."""
    from treadmill.probes import IdReadProbe
    fake, board, dbg = fake_station
    fake.faults["idread_slow_above"] = {"p": 200}
    crt = tmp_path / "idread.crt"
    crt.write_bytes(b"C64 CARTRIDGE   " + bytes(64))
    probe = IdReadProbe(board, crt, dwell=0.3, log=lambda m: None)
    margin = Sweep(dbg, KNOBS["p"], probe, SearchSpec(stop=260, step=20, fine=5), log=lambda m: None).run()
    assert (margin.last_clean, margin.first_fail) == (200, 205), "under the IO window's own edge, 210"
    slow = next(p for p in margin.points if p.value == 205)
    assert slow.hung and "stopped or slowed partway" in slow.notes[0] and "io2 0/" in slow.notes[0]
    assert probe.rate and probe.rate > 1000


def _regread(board, tmp_path: Path, **kw) -> "RegReadProbe":
    from treadmill.probes.regread import RegReadProbe
    return RegReadProbe(board, _reu_program(tmp_path), dwell=0.3, log=lambda m: None, **kw)


def _menuread(board, tmp_path: Path) -> "MenuReadProbe":
    from treadmill.probes.regread import MenuReadProbe
    payload = tmp_path / "menuread.bin"
    payload.write_bytes(bytes(0x50) + b"\x78")              # the fake runs the vector write, not the bytes
    return MenuReadProbe(board, payload, dwell=0.3, log=lambda m: None)


def test_regread_finds_the_reu_registers_edge_inside_idread_s(fake_station, tmp_path: Path):
    """The REU's registers run more code before the byte goes out than the
    EasyFlash IO2 page: their reads go wrong at a lower nS_PLAprop."""
    fake, board, dbg = fake_station
    fake.special_io = REU
    probe = _regread(board, tmp_path)
    margin = Sweep(dbg, KNOBS["p"], probe, SearchSpec(stop=260, step=20, fine=5), log=lambda m: None).run()
    assert (margin.last_clean, margin.first_fail) == (200, 205)
    assert fake.windows["reu"][1] < fake.windows["io"][1]
    bad = next(p for p in margin.points if p.failed)
    assert "REU register reads wrong" in bad.notes[0] and "$DF02" in bad.notes[0]
    assert margin.probe_info["regread"]["first_read"]["$DF02"] == "$A5" and not margin.probe_info["regread"]["jobs"]
    assert fake.memory[0xDD0E] == 0x11, "the CIA2 NMI that stores to $D418 is running"
    assert fake.reghammer is None and margin.restored, "the C64 is reset to the menu after the sweep"


def test_regread_starts_where_its_reads_answer_late_and_a_walk_up_finds_the_edge_below(fake_station, tmp_path: Path):
    """A set slower than the REU alone answers most reads late at the
    default, right on the second try (the C64 #14 under TDrive's KERNAL and
    the REU, backlog 96): its setup starts, since only open bus is wrong
    twice, and the edge below the default is found walking up to it."""
    fake, board, dbg = fake_station
    fake.special_io = REU
    fake.windows["reu"] = (100, 120)                      # the default, 150, lies 30 ns past it: 60% read wrong
    probe = _regread(board, tmp_path)
    margin = Sweep(dbg, KNOBS["p"], probe, SearchSpec(start=105, stop=150, step=10, fine=5), fixed={"r": 100},
                   log=lambda m: None).run()
    assert (margin.last_clean, margin.first_fail) == (120, 125)
    assert margin.after["clean"] is False, "the default still fails after the walk"


def test_regread_keeps_each_point_s_counts_in_the_point(fake_station, tmp_path: Path):
    """The check at the default after a walk launches the program again,
    so what it holds after the sweep is the check's: each point keeps its own
    registers' counts, wrong values and first read-backs (backlog 97)."""
    fake, board, dbg = fake_station
    fake.special_io = REU
    fake.windows["reu"] = (100, 120)
    margin = Sweep(dbg, KNOBS["p"], _regread(board, tmp_path), SearchSpec(start=105, stop=150, step=10, fine=5),
                   fixed={"r": 100}, log=lambda m: None).run()
    assert margin.after["clean"] is False, "the check ran at the default, launched again after a wrong point"
    for p in margin.points:
        (m,) = p.measures["regread"]
        regs = m["registers"].values()
        assert sum(c["reads"] for c in regs) == p.samples and sum(c["late"] + c["twice"] for c in regs) == p.failures
        assert all(sum(c["wrong_values"].values()) == c["late"] + c["twice"] for c in regs)
        assert m["first_read"]["$DF02"] == "$A5"
    df02 = next(p for p in margin.points if p.failed).measures["regread"][0]["registers"]["$DF02"]
    assert df02["wrong_values"] == {"$A7": df02["late"] + df02["twice"]}, "the fake's $A5 reads $A7 when wrong"


def test_regread_counts_the_right_reads_of_attempts_that_went_wrong_later(fake_station, tmp_path: Path):
    """An attempt reads the registers in turn and ends at its first wrong
    read, so with most attempts going wrong somewhere the clean passes hold
    nearly no reads: the C64 #14 under TDrive's KERNAL and the REU counted
    26997 of 26997 reads wrong where each register's own share was 40-87%
    (backlog 97). Here each read is 60% wrong, and so is the count, each
    register's included."""
    fake, board, dbg = fake_station
    fake.special_io = REU
    fake.windows["reu"] = (100, 120)                      # the default, 150, lies 30 ns past it: 60% read wrong
    probe = _regread(board, tmp_path)
    probe.setup()
    try:
        got = probe.sample("p150")
    finally:
        probe.teardown()
    assert 0.55 < got.failures / got.samples < 0.65, got.note
    regs = got.measure["registers"]
    for r, c in regs.items():
        assert c["reads"] and 0.5 < (c["late"] + c["twice"]) / c["reads"] < 0.7, (r, c)
    assert regs["$DF02"]["reads"] > 100 * regs["$DF08"]["reads"], "only an attempt six reads right reaches $DF08"
    assert got.measure["clean_passes"] < 256, "under one round: the rounds alone count none"
    assert got.measure["first_read"]["$DF02"] == "$A5"


def test_regread_starts_where_more_misses_are_wrong_twice_than_late(fake_station, tmp_path: Path):
    """Setup refuses where most reads are wrong twice, open bus; counting
    only the clean passes' reads, that came to more misses wrong twice than
    right on a second read, and the C64 #14 under TDrive's KERNAL and the
    REU was refused with 3266 of 9042 misses late (backlog 97)."""
    fake, board, dbg = fake_station
    fake.special_io = REU
    fake.windows["reu"] = (100, 120)
    fake.faults["reg_late_share"] = 0.35
    probe = _regread(board, tmp_path)
    try:
        probe.setup()
    finally:
        probe.teardown()
    assert probe.rate, "it started"


def test_regread_wants_an_reu_at_special_io(fake_station, tmp_path: Path):
    fake, board, dbg = fake_station
    with pytest.raises(SweepError) as e:
        _regread(board, tmp_path).setup()
    assert "is Special IO set to an REU" in str(e.value)


def test_swiftread_reads_swiftlink_s_two_registers_under_a_multi_io_set(fake_station, tmp_path: Path):
    """SwiftLink's command and control registers, read back by the C64,
    under TDrive KERNAL + SwiftLink: a clean pass reads the two once each,
    and the notes name SwiftLink's registers. Without SwiftLink in the set its
    registers read open bus, and the probe says what to set."""
    from treadmill.probes.regread import SwiftReadProbe
    fake, board, dbg = fake_station
    fake.multi_io = FakeMultiIO(Special_IO="On", TDrive="KERNAL", SwiftLink="On")
    probe = SwiftReadProbe(board, _reu_program(tmp_path), dwell=0.3, log=lambda m: None)
    margin = Sweep(dbg, KNOBS["p"], probe, SearchSpec(stop=260, step=20, fine=5), log=lambda m: None).run()
    assert (margin.last_clean, margin.first_fail) == (205, 210) and probe.name == "swiftread"
    bad = next(p for p in margin.points if p.failed)
    assert "SwiftLink register reads wrong" in bad.notes[0] and "$DE02" in bad.notes[0]
    assert margin.probe_info["swiftread"]["first_read"] == {"$DE02": "$AA", "$DE03": "$55"}
    clean = next(p for p in margin.points if not p.failed)
    each = clean.measures["swiftread"][0]["registers"]
    assert each["$DE02"]["reads"] == each["$DE03"]["reads"] and clean.samples == 2 * each["$DE02"]["reads"], \
        "a clean pass reads the two registers once each"
    assert fake.reghammer is None and margin.restored
    fake.multi_io = FakeMultiIO(Special_IO="On", TDrive="KERNAL", REU="On")
    with pytest.raises(SweepError) as e:
        SwiftReadProbe(board, _reu_program(tmp_path), log=lambda m: None).setup()
    assert "is Special IO serving SwiftLink" in str(e.value)


def test_regread_jobs_counts_what_the_host_s_dma_costs_the_c64_s_reads(fake_station, tmp_path: Path):
    """At the defaults the quiet loop is clean, and the loop beside the
    host's locked jobs is not (BACKLOG 21)."""
    fake, board, dbg = fake_station
    fake.special_io = REU
    fake.faults["reg_wrong_per_job"] = 2
    quiet, loaded = _regread(board, tmp_path), _regread(board, tmp_path, jobs=True)
    for probe in (quiet, loaded):
        probe.setup()
        try:
            got = probe.sample("p150")
        finally:
            probe.teardown()
        if probe is quiet:
            assert got.failures == 0 and got.note is None
        else:
            assert got.failures > 0 and "host jobs" in got.note, got
    assert loaded.name == "regread-jobs" and fake.memory[0x6000:0x6400] == loaded._jobs.last


def test_a_host_job_that_did_not_land_is_found():
    from treadmill.probes.hostjobs import Jobs, landed

    class _Link:
        def read_memory(self, address, length):
            return bytes(length)

    assert landed(_Link(), Jobs()) and landed(_Link(), Jobs(sent=1, last=bytes(4)))
    assert not landed(_Link(), Jobs(sent=1, last=b"\x01\x02\x03\x04"))


def test_regread_menu_reads_the_menu_s_own_io1_in_its_place(fake_station, tmp_path: Path):
    """The menu's IO1 reads go wrong lower still; the probe goes in through
    the menu's interrupt and sweeps nS_PLAprop alone."""
    fake, board, dbg = fake_station
    probe = _menuread(board, tmp_path)
    margin = Sweep(dbg, KNOBS["p"], probe, SearchSpec(stop=260, step=20, fine=5), log=lambda m: None).run()
    assert (margin.last_clean, margin.first_fail) == (195, 200)
    bad = next(p for p in margin.points if p.failed)
    assert "version string" in bad.notes[0]
    assert margin.probe_info["regread-menu"]["version_bytes"] == len(fake.version_string())
    assert fake.memory[0x0314:0x0316] == b"\x50\xc0" and fake.menuread is None, "reset to the menu after"
    for knob, fixed in ((KNOBS["r"], None), (KNOBS["p"], {"r": 100})):
        with pytest.raises(SweepError) as e:
            Sweep(dbg, knob, probe, SearchSpec(stop=100), fixed=fixed)
        assert "sweeps nS_PLAprop alone" in str(e.value)


def _at(dbg, probe, letter: str, value: int, label: str) -> Sample:
    """One sample of a probe already set up, at one value, the defaults back after."""
    dbg.set_knob(letter, value)
    try:
        return Sample(*probe.sample(label))
    finally:
        dbg.restore_defaults()


def test_a_regread_sample_slowed_by_its_wrong_reads_is_no_collapse(fake_station, tmp_path: Path):
    """A wrong read costs the REU loop time of its own, so far past the edge
    it reads at a sixth of its rate without having stopped: the sample fails
    on its count, not as a collapse, and the next sample starts from a fresh
    launch. One whose counters stand still after it as well stopped partway,
    and fails as a collapse."""
    fake, board, dbg = fake_station
    fake.special_io = REU
    probe = _regread(board, tmp_path)
    probe.setup()
    try:
        slow = _at(dbg, probe, "p", 260, "p260")
        assert slow.failures > 0 and not slow.hung and not probe._stalled, slow
        assert probe._relaunch, "a sample after one with wrong reads relaunches"
        probe._relaunch = False              # _at sets the knob with no Setting, so a relaunch would run at it
        fake.faults["hangs_partway_above"] = {"p": 250}
        stopped = _at(dbg, probe, "p", 260, "p260")
        assert stopped.hung and probe._stalled and "stopped or slowed partway" in stopped.note, stopped
        assert "REU register reads wrong" in stopped.note, "the count stands beside the collapse"
    finally:
        probe.teardown()


def test_regread_menu_that_stops_partway_fails_as_a_collapse(fake_station, tmp_path: Path):
    """Clean and stopped partway, or failing and stopped: both a collapse."""
    fake, board, dbg = fake_station
    fake.faults["hangs_partway_above"] = {"p": 180}
    probe = _menuread(board, tmp_path)
    probe.setup()
    try:
        for value in (190, 230):            # inside the menu's IO1 window, then past it
            got = _at(dbg, probe, "p", value, f"p{value}")
            assert got.hung and probe._stalled and "stopped or slowed partway" in got.note, (value, got)
            assert ("version string" in got.note) == (value == 230)
            probe._stalled = False
            probe.setup()                   # the C64 launched again, as the next sample would
    finally:
        probe.teardown()


class _Workload:
    """A probe that only takes time, clean, for a companion to run beside."""

    name = "workload"

    def setup(self) -> None:
        pass

    def sample(self, label: str, setting=None) -> Sample:
        time.sleep(0.3)
        return Sample(0, 1)

    def teardown(self) -> None:
        pass


def test_noise_finds_the_edge_the_picture_shows_first(fake_station):
    fake, board, dbg = fake_station
    from selftest.synth import calibrated, fake_frame_source
    work = _Workload()
    noise = NoiseProbe(fake_frame_source(fake), calibrated(), work, log=lambda m: None)
    margin = Sweep(dbg, KNOBS["e"], [noise, work], SearchSpec(both=True, step=20, fine=5), log=lambda m: None).run()
    down, up = margin.edges["down"], margin.edges["up"]
    assert (down.clean_to, down.first_fail, down.probes) == (400, 395, ["noise"])
    assert (up.clean_to, up.first_fail) == (520, None)
    info = margin.probe_info["noise"]
    assert info["baseline"] is not None and info["closing_baseline"] is not None and info["limit"] >= 100
    bad = next(p for p in margin.points if p.failed)
    assert bad.by_probe["workload"] == [0, 1] and "over the limit" in bad.notes[0]


def test_noise_needs_the_picture(fake_station):
    fake, board, dbg = fake_station
    with pytest.raises(SweepError) as e:
        NoiseProbe(None, None, _Workload()).setup()
    assert "video" in str(e.value)


def test_cpuwatch_finds_where_a_late_dma_assert_breaks_the_c64_s_writes(fake_station, tmp_path: Path):
    fake, board, dbg = fake_station
    prg = tmp_path / "cpuwatch.prg"
    prg.write_bytes(bytes([0x01, 0x08]) + bytes(16))
    probe = CpuWatchProbe(board, dbg, prg, pages=4, log=lambda m: None)
    margin = Sweep(dbg, KNOBS["a"], probe, SearchSpec(stop=420, step=40, fine=10), log=lambda m: None).run()
    assert (margin.last_clean, margin.first_fail) == (300, 310)
    assert fake.letters.count("z004") >= len(margin.points), "a z### for every sample"
    with pytest.raises(SweepError) as e:
        CpuWatchProbe(board, DebugCommands(board.link, {"Dbg_SerTimChg"}), prg).setup()
    assert "Dbg_SerDMA" in str(e.value)


def test_sweep_command_with_the_dma_probes(lab: Path, capsys):  # noqa: F811
    from treadmill.cli import EXIT_OK, EXIT_USAGE, main
    import json
    base = ["sweep", "e", "--station", "s1", "--reports", str(lab / "reports"), "--fw-defines",
            "Dbg_SerTimChg,Dbg_SerDMA", "--json", "--assume-warm"]
    code = main(base + ["--probe", "zpattern", "--z-pages", "4", "--both", "--step", "20", "--fine", "5"])
    out, err = capsys.readouterr()
    assert code == EXIT_OK, err
    payload = json.loads(out)
    assert payload["probes"] == ["zpattern"] and payload["held"] == {"release": 854, "latch": 834}
    assert (payload["edges"]["down"]["clean_to"], payload["edges"]["up"]["clean_to"]) == (380, 480)
    assert main(base + ["--probe", "noise"]) == EXIT_USAGE
    assert "runs beside another" in _error_json(capsys.readouterr().err)["error"]


def test_sweep_command_with_the_register_probes(lab: Path, capsys):  # noqa: F811
    """regread with Special IO set to the REU for the sweep and put back, and
    regread-menu, refused for a knob other than nS_PLAprop."""
    from treadmill.cli import EXIT_OK, EXIT_USAGE, main
    import json
    common = ["--station", "s1", "--reports", str(lab / "reports"), "--fw-defines", "Dbg_SerTimChg", "--json",
              "--assume-warm", "--step", "20", "--fine", "5", "--dwell", "0.2"]
    code = main(["sweep", "p", *common, "--to", "220", "--probe", "regread"])
    out, err = capsys.readouterr()
    assert code == EXIT_OK, err
    payload = json.loads(out)
    assert payload["probes"] == ["regread"] and payload["edges"]["up"]["first_fail"] == 205
    code = main(["sweep", "r", *common, "--to", "100", "--probe", "regread-menu"])
    assert code == EXIT_USAGE and "sweeps nS_PLAprop alone" in _error_json(capsys.readouterr().err)["error"]


def test_a_grid_maps_dmasetup_by_dmadatahold_with_the_latch_held(fake_station):
    fake, board, dbg = fake_station
    fake.dma_windows["w"] = (400, 450)
    probe = ZPatternProbe(board, dbg, pages=2, log=lambda m: None)
    margin = Sweep(dbg, KNOBS["e"], probe, SearchSpec(scan=(360, 480), grid=(380, 460), step=20),
                   log=lambda m: None).run()
    cells = {(p.value, p.held["w"]): p.failed for p in margin.points}
    assert all(p.held["y"] == 834 - p.value for p in margin.points), "the latch stays where the defaults put it"
    assert not cells[(420, 420)] and cells[(360, 420)] and cells[(420, 380)] and cells[(420, 460)]
    assert (480, 440) not in cells and (460, 460) not in cells, "past the release limit: not probed"
    rows = [[p.held["w"] for p in margin.points if p.value == e] for e in (360, 380)]
    assert rows == [[380, 400, 420, 440, 460], [460, 440, 420, 400, 380]], "rows snake"
    assert margin.edges == {} and margin.held == {"latch": 834} and margin.to_dict()["spec"]["grid"] == [380, 460]
    text = margin.describe()
    assert r"nS_DMASetup \ nS_DMADataHold 380 400 420 440 460" in text
    assert fake.knobs == KNOB_DEFAULTS
    with pytest.raises(SweepError) as e:
        Sweep(dbg, KNOBS["p"], probe, SearchSpec(scan=(140, 160), grid=(1, 2)))
    assert "a grid is nS_DMASetup" in str(e.value)


def _vicrom(fake, board, tmp_path: Path, **kw) -> "VicRomProbe":
    from selftest.synth import calibrated, fake_frame_source
    crt = tmp_path / "vicrom.crt"
    crt.write_bytes(b"C64 CARTRIDGE   " + bytes(64))
    return VicRomProbe(board, fake_frame_source(fake), calibrated(), crt, dwell=0.3, log=lambda m: None, **kw)


def test_vicrom_finds_the_vic_start_window_from_the_picture(fake_station, tmp_path: Path):
    fake, board, dbg = fake_station
    probe = _vicrom(fake, board, tmp_path)
    margin = Sweep(dbg, KNOBS["v"], probe, SearchSpec(both=True, step=20, fine=5), log=lambda m: None).run()
    down, up = margin.edges["down"], margin.edges["up"]
    assert (down.clean_to, down.first_fail, up.clean_to, up.first_fail) == (150, 145, 290, 295)
    info = margin.probe_info["vicrom"]
    assert info["glyphs"]["baseline"] == 0 and info["glyphs"]["steady"] == 1.0 and info["glyphs"]["limit"] > 0
    assert "sprites" not in info, "plain vicrom has no sprites"
    bad = next(p for p in margin.points if p.failed)
    assert "glyphs" in bad.notes[0] and "off the reference" in bad.notes[0]
    seen = bad.measures["vicrom"][0]
    assert seen["frames"] > 0 and seen["glyphs"]["count"] > info["glyphs"]["limit"] and seen["glyphs"]["worst"] > 0
    assert all(p.measures["vicrom"] for p in margin.points), "every point keeps its counts"
    assert fake.ultimax_since is None and fake.knobs == KNOB_DEFAULTS, "back at the menu with the defaults"


def test_vicrom_leaves_out_the_pixels_that_move_at_the_defaults(fake_station, tmp_path: Path):
    """Cells that change every frame on their own (a glyph edge in the
    capture's jitter) raised the old baseline, and the limit with it, past
    the edge's first wrong cells; learned at the defaults and left out,
    they change neither the limit nor the edges."""
    fake, board, dbg = fake_station
    fake.faults["vic_flicker_cells"] = 20
    probe = _vicrom(fake, board, tmp_path)
    margin = Sweep(dbg, KNOBS["v"], probe, SearchSpec(both=True, step=20, fine=5), log=lambda m: None).run()
    down, up = margin.edges["down"], margin.edges["up"]
    assert (down.clean_to, down.first_fail, up.clean_to, up.first_fail) == (150, 145, 290, 295)
    glyphs = margin.probe_info["vicrom"]["glyphs"]
    assert 0.9 < glyphs["steady"] < 1.0 and glyphs["baseline"] < 100, glyphs
    assert glyphs["limit"] < 300, "under one wrong cell, as without the flicker"


def test_vicrom_and_noise_refuse_a_capture_that_shows_nothing(fake_station, tmp_path: Path):
    """A black capture differs from nothing, so every point would pass."""
    from selftest.synth import calibrated, fake_frame_source
    fake, board, dbg = fake_station
    fake.faults["black_capture"] = True
    probe = _vicrom(fake, board, tmp_path)
    with pytest.raises(SweepError) as e:
        probe.setup()
    probe.teardown()
    assert "no contrast" in str(e.value)
    with pytest.raises(SweepError) as e:
        NoiseProbe(fake_frame_source(fake), calibrated(), _Workload()).setup()
    assert "shows no picture" in str(e.value)


def test_a_noise_sample_with_no_frame_pairs_fails():
    probe = NoiseProbe(None, None, _Workload())
    probe._counts = []
    got = probe.end()
    assert (got.failures, got.samples) == (1, 1) and "no frame pairs" in got.note and got.measure == {"pairs": 0}


def test_a_small_area_is_judged_on_its_own():
    """The whole text area's limit follows its own spread; a fault inside the
    sprites' box, a few percent of it, stays under that limit and fails the
    box, whose baseline is quiet."""
    import numpy as np
    from treadmill.probes.vicrom import PERCENTILE, Area
    shape = (100, 100)
    whole = Area("glyphs", slice(None), slice(None), np.ones(shape, bool), floor=10.0)
    box = Area("sprites", slice(60, 70), slice(10, 90), np.ones((10, 80), bool), floor=10.0)

    def frame(noise: int, fault: int = 0) -> np.ndarray:
        f = np.zeros(shape, bool)
        f.flat[:noise] = True                    # noise in the top rows, which the box does not reach
        f[60:70, 10:90].flat[:fault] = True
        return f

    baseline = [frame(n) for n in range(0, 2000, 100)]
    whole.learn(baseline)
    box.learn(baseline)
    assert whole.spread > 0 and box.limit == 10.0
    faulty = [frame(n, fault=200) for n in range(0, 2000, 100)]
    assert np.percentile(whole.counts(faulty), PERCENTILE) <= whole.limit
    assert np.percentile(box.counts(faulty), PERCENTILE) > box.limit


def test_vicrom_high_also_shows_the_cpu_cycle_knobs(fake_station, tmp_path: Path):
    """With its screen and sprites in ROMH, the VIC reads the cartridge while
    Phi2 is high too, through the CPU cycle's path: nS_PLAprop's upper edge
    shows in the picture, where plain vicrom stays clean."""
    fake, board, dbg = fake_station
    spec = SearchSpec(stop=260, step=20, fine=5)
    plain = Sweep(dbg, KNOBS["p"], _vicrom(fake, board, tmp_path), spec, log=lambda m: None).run()
    assert plain.first_fail is None
    fake.vic_windows["i"] = (250, 430)   # vicrom-high holds nS_VICDHold at 280; the machines are clean down to 250
    high = Sweep(dbg, KNOBS["p"], _vicrom(fake, board, tmp_path, name="vicrom-high"), spec, log=lambda m: None).run()
    assert high.probe == "vicrom-high" and high.last_clean <= fake.windows["rom"][1] < high.first_fail
    assert "/treadmill/vicrom-high.crt" in fake.files and fake.knobs == KNOB_DEFAULTS


def test_vicrom_high_fails_a_point_on_its_sprites(fake_station, tmp_path: Path):
    """Sprite data fetched wrong shows only inside the sprites' box, which is
    counted and judged on its own: the edge is where the sprites go wrong."""
    fake, board, dbg = fake_station
    fake.vic_windows["i"] = (250, 430)
    fake.sprite_window = (130, 200)          # inside the screen matrix's window (130, 230)
    spec = SearchSpec(stop=260, step=20, fine=5)
    margin = Sweep(dbg, KNOBS["p"], _vicrom(fake, board, tmp_path, name="vicrom-high"), spec,
                   log=lambda m: None).run()
    assert margin.last_clean <= 200 < margin.first_fail <= 205
    sprites = margin.probe_info["vicrom-high"]["sprites"]
    assert sprites["steady"] == 1.0 and sprites["baseline"] == 0
    bad = next(p for p in margin.points if p.failed)
    assert any(n.startswith("sprites ") for n in bad.notes[0].split("; ")), bad.notes
    assert bad.measures["vicrom-high"][0]["sprites"]["count"] > sprites["limit"]


def test_vicrom_high_holds_vicdhold_where_a_tr_plus_still_answers(fake_station, tmp_path: Path):
    """A TR+ running vicrom-high goes silent past an nS_VICDHold threshold
    (BACKLOG 59), so a sweep holds that knob lower from the probe's launch
    to its teardown, through every relaunch, and sends td only once the
    probe has stopped; the record says what was held."""
    fake, board, dbg = fake_station
    fake.faults.update(vicrom_high_silent_above=320, vic_hang_ns=10)   # a hang past the edge: relaunches
    fake.vic_windows["i"] = (250, 430)                                 # the machines are clean down to 250
    probe = _vicrom(fake, board, tmp_path, name="vicrom-high", cpu=True)
    margin = Sweep(dbg, KNOBS["p"], probe, SearchSpec(stop=260, step=20, fine=5), log=lambda m: None).run()
    assert not fake.silent and any(p.hung for p in margin.points), "relaunched, and the board still answers"
    assert margin.last_clean <= fake.windows["rom"][1] < margin.first_fail
    assert margin.to_dict()["set"] == {"nS_VICDHold": 280} and fake.knobs == KNOB_DEFAULTS
    with pytest.raises(SweepError) as e:
        Sweep(dbg, KNOBS["i"], _vicrom(fake, board, tmp_path, name="vicrom-high"), SearchSpec(stop=300))
    assert "holds nS_VICDHold at 280" in str(e.value)


def test_vicrom_cpu_counts_the_cpus_own_reads_of_romh(fake_station, tmp_path: Path):
    """The C64 counts its reads of ROMH, so the CPU's path fails as a count
    while the picture is still clean, and a VIC-cycle drive held into the
    CPU's half shows as wrong reads."""
    fake, board, dbg = fake_station
    probe = _vicrom(fake, board, tmp_path, name="vicrom-cpu", cpu=True)
    margin = Sweep(dbg, KNOBS["p"], probe, SearchSpec(stop=260, step=20, fine=5), log=lambda m: None).run()
    assert margin.last_clean <= fake.windows["rom"][1] < margin.first_fail
    assert margin.points[0].samples > 1 and margin.points[0].notes[0].startswith("cpu 0/")
    bad = next(p for p in margin.points if p.failed)
    assert bad.notes[0].startswith("cpu ") and "glyphs" not in bad.notes[0], bad.notes
    assert margin.probe_info["vicrom-cpu"]["cpu_counted"]
    probe.setup()
    try:
        fake.knobs["i"] = fake.vic_windows["i"][1] + 20
        held = probe.sample("i450")
    finally:
        fake.knobs["i"] = KNOB_DEFAULTS["i"]
        probe.teardown()
    assert held.failures > 1 and "cpu " in held.note


def _game(fake, board, tmp_path: Path, game: str | None = "file", **kw) -> "GameProbe":
    from selftest.synth import calibrated, fake_frame_source
    from treadmill.probes.game import GameProbe
    if game == "file":
        game = str(tmp_path / "game.crt")
        Path(game).write_bytes(b"C64 CARTRIDGE   " + bytes(64))
    # Four reference crops: the fake game's moving cell draws another glyph each frame, which two crops
    # may not show enough of to mask.
    return GameProbe(board, fake_frame_source(fake), calibrated(), game, settle=0.2, crops=4, every=0.02,
                     ref_crops=4, ref_every=0.02, artifacts=tmp_path / "sheets", log=lambda m: None, **kw)


def test_jupiter_landers_ship_is_judged_against_itself_at_the_defaults(fake_station, tmp_path: Path):
    """The default game is the menu's own Jupiter Lander, launched from Teensy
    memory at the defaults for every point; the value goes in once its page
    is up, and a ship drawn wrong below the fake's nS_RWnReady edge fails."""
    fake, board, dbg = fake_station
    probe = _game(fake, board, tmp_path, game=None)
    knobs_at_launch = []
    run = fake.run
    fake.run = lambda path: (knobs_at_launch.append(fake.knobs["r"]), run(path))[1]
    margin = Sweep(dbg, KNOBS["r"], probe, SearchSpec(both=True, step=20, fine=5), log=lambda m: None).run()
    down, up = margin.edges["down"], margin.edges["up"]
    assert down.first_fail < fake.lander_r_low <= down.clean_to <= down.first_fail + 5 and up.first_fail is None
    # Every point and the check of the default after the walk: each a launch at the defaults.
    assert set(knobs_at_launch) == {KNOB_DEFAULTS["r"]} and len(knobs_at_launch) == len(margin.points) + 1
    assert set(fake.launched[-len(knobs_at_launch):]) == {(2, "/Games/Jupiter Lander")}
    bad = next(p for p in margin.points if p.failed)
    assert "still pixels changed against the defaults" in bad.notes[0]
    measure = bad.measures["game"][0]
    assert measure["wrong"] and measure["changed"] > measure["limit"] and measure["page_crops"] == 4
    info = margin.probe_info["game"]
    assert info["view"] == "ship" and info["game"] == "/Games/Jupiter Lander" and info["sheets"]
    assert (tmp_path / "sheets" / info["sheets"][-1]).is_file()
    assert fake.knobs == KNOB_DEFAULTS


def test_the_judge_tells_the_garbled_ship_on_a_c64_from_the_clean_ones():
    """Stills from a C64 in NTSC on the TeensyROM release values, the part of
    the ship where it went wrong: ten crops a value, a second apart, the
    value set once the instructions page was up. At nS_RWnReady 63 a person
    saw the ship garbled (the whole crop scored 1,563, all of it in this
    part); at 105 and 135 it was right. Each value comes from its own
    launch, so the thrusters' animation is in another phase."""
    import cv2
    from treadmill.probes.game import judge
    folder = Path(__file__).parent / "fixtures" / "lander"

    def crops(value: int) -> list:
        sheet = cv2.imread(str(folder / f"r{value:03d}.png"), cv2.IMREAD_GRAYSCALE)
        h, w = sheet.shape[0] // 2, sheet.shape[1] // 5
        return [sheet[r * h:(r + 1) * h, c * w:(c + 1) * w] for r in range(2) for c in range(5)]

    clean, garbled = judge(crops(135), crops(105)), judge(crops(135), crops(63))
    assert (clean["changed"], clean["noise"], clean["wrong"]) == (0, 0, False)
    assert (garbled["changed"], garbled["limit"], garbled["bad_crops"], garbled["wrong"]) == (1563, 100, 10, True)
    assert judge(crops(105), crops(63))["wrong"]


def test_another_game_is_judged_over_the_text_area(fake_station, tmp_path: Path):
    """A game file, pushed to the card: its picture over the whole text area,
    ready after ``settle``. The fake's game draws cells wrong past the VIC
    knobs' windows, so its edges are vicrom's; the cell it moves on its own
    is masked and fails no point."""
    fake, board, dbg = fake_station
    probe = _game(fake, board, tmp_path)
    margin = Sweep(dbg, KNOBS["v"], probe, SearchSpec(both=True, step=40, fine=5), log=lambda m: None).run()
    down, up = margin.edges["down"], margin.edges["up"]
    assert down.first_fail < 150 <= down.clean_to <= down.first_fail + 5
    assert up.clean_to <= 290 < up.first_fail <= up.clean_to + 5
    info = margin.probe_info["game"]
    assert info["view"] == "text area" and info["game"] == "game.crt"
    assert fake.files.get("/treadmill/game.crt", b"").startswith(b"C64 CARTRIDGE")
    assert fake.ultimax_since is None and fake.knobs == KNOB_DEFAULTS


def test_a_page_that_never_comes_up_stops_the_sweep(fake_station, tmp_path: Path, monkeypatch):
    """No instructions page at the defaults, twice: nothing the value did, so
    the sweep stops rather than judge a point on it."""
    import treadmill.probes.game as game
    monkeypatch.setattr(game, "PAGE_WAIT_S", 0.3)
    monkeypatch.setattr(game, "is_page", lambda image: False)
    fake, board, dbg = fake_station
    with pytest.raises(SweepError) as e:
        Sweep(dbg, KNOBS["r"], _game(fake, board, tmp_path, game=None), SearchSpec(stop=100),
              log=lambda m: None).run()
    assert "never held its instructions page" in str(e.value)
    assert fake.knobs == KNOB_DEFAULTS


def test_a_menu_stuck_booting_after_the_game_takes_one_more_reset(fake_station, tmp_path: Path, monkeypatch):
    """#29's hang: a reset back from Jupiter Lander leaves the TR at "Boot:
    in progress" until the next reset. The probe resets once more, counts
    it, and the walk goes on."""
    import treadmill.board as board_module
    monkeypatch.setattr(board_module, "BOOT_POLL_S", 0.05)
    fake, board, dbg = fake_station
    wait = board.wait_for_menu
    monkeypatch.setattr(board, "wait_for_menu", lambda timeout=None: wait(0.5 if timeout is None else timeout))
    fake.faults["stuck_boots"] = 2
    margin = Sweep(dbg, KNOBS["r"], _game(fake, board, tmp_path, game=None), SearchSpec(stop=95, step=20),
                   log=lambda m: None).run()
    assert margin.stopped is None
    assert margin.probe_info["game"]["boot_resets"] == 2 and fake.faults["stuck_boots"] == 0
    assert fake.knobs == KNOB_DEFAULTS


def test_a_board_gone_silent_past_the_cap_fails_and_the_relay_brings_it_back(power_lab, monkeypatch):  # noqa: F811
    """nS_VICDHold walked past its cap with the game probe listening: past
    the fake's threshold the TR+ answers nothing (BACKLOG 59), the point
    fails as a hang, the ladder climbs to the mains relay, and the walk
    bisects back to the last value the board answered at."""
    from selftest.synth import calibrated, fake_frame_source
    from treadmill.probes.game import GameProbe
    from treadmill.session import fake_keyboard, fake_power
    monkeypatch.setattr(dbgcmds, "TEXT_REPLY", (1.0, 0.05, 20.0))
    fake, stream = start_fake_board(debug_defines=set(DEFINES))
    station = load_station("kb")
    board = Board.open(station, link_factory=lambda: Link(stream), fw_defines=tuple(DEFINES),
                       kbd_factory=fake_keyboard(station, fake), power_factory=fake_power(station, fake))
    board.reconnect_hook = lambda: Link(fake.host_stream)

    def fails() -> None:
        raise LinkError("no answer")
    board._rung_reset = fails                       # a silent board takes no reset: straight to the relay
    board.ext_reset = fails
    try:
        dbg = DebugCommands(lambda: board.link, DEFINES)
        fake.faults["game_silent_above"] = 400
        probe = GameProbe(board, fake_frame_source(fake), calibrated(), None, crops=4, every=0.02, ref_crops=4,
                          ref_every=0.02, dbg=dbg, log=lambda m: None)
        assert probe.listens
        margin = Sweep(dbg, KNOBS["i"], probe, SearchSpec(stop=520, step=40, fine=10), past_cap=True,
                       log=lambda m: None).run()
        assert margin.limits[1] == KNOBS["i"].past_cap
        assert (margin.last_clean, margin.first_fail) == (400, 410)
        silent = [p for p in margin.points if p.hung]
        assert silent and all("stopped answering" in p.notes[0] for p in silent)
        assert "power-cycle" in board.recoveries and not fake.starved
        assert margin.probe_info["game"]["silenced"] == len(silent) and fake.knobs == KNOB_DEFAULTS
    finally:
        board.close()


def test_only_a_probe_that_listens_walks_past_a_cap(fake_station, tmp_path: Path):
    fake, board, dbg = fake_station
    for probe in (_game(fake, board, tmp_path, game=None), _vicrom(fake, board, tmp_path)):
        with pytest.raises(SweepError) as e:
            Sweep(dbg, KNOBS["i"], probe, SearchSpec(stop=450), past_cap=True)
        assert "does not listen" in str(e.value)
    with pytest.raises(SweepError) as e:
        Sweep(dbg, KNOBS["v"], _game(fake, board, tmp_path, game=None, dbg=dbg), SearchSpec(stop=300), past_cap=True)
    assert "no cap to walk past" in str(e.value)


def test_the_game_probe_takes_a_file_or_a_path_on_the_board(fake_station, tmp_path: Path):
    from treadmill.probes.game import game_source
    assert game_source("sd:/Games/Lander.crt") == (None, "sd", "/Games/Lander.crt")
    assert game_source("USB:/x.crt")[1:] == ("usb", "/x.crt")
    assert game_source("teensy:/Games/Jupiter Lander") == (None, "teensy", "/Games/Jupiter Lander")
    local, drive, remote = game_source(str(tmp_path / "g.crt"))
    assert local == tmp_path / "g.crt" and (drive, remote) == ("sd", "/treadmill/game.crt")
    fake, board, dbg = fake_station
    with pytest.raises(SweepError) as e:
        Sweep(dbg, KNOBS["e"], _game(fake, board, tmp_path), SearchSpec(stop=440))
    assert "times DMA" in str(e.value)
    with pytest.raises(SweepError) as e:
        _game(fake, board, tmp_path, keys="{f1}").setup()
    assert "keyboard board" in str(e.value)


def test_a_hung_vicrom_is_relaunched(fake_station, tmp_path: Path):
    fake, board, dbg = fake_station
    fake.faults["vic_hang_ns"] = 30
    probe = _vicrom(fake, board, tmp_path)
    reset, at_reset = board.reset, []
    board.reset = lambda *a, **kw: (at_reset.append(fake.knobs["i"]), reset(*a, **kw))[1]
    margin = Sweep(dbg, KNOBS["i"], probe, SearchSpec(scan=(250, 370), step=40), log=lambda m: None).run()
    assert at_reset[0] == KNOB_DEFAULTS["i"], "relaunched with the defaults back: a knob past its edge may not boot"
    first, second = margin.points[0], margin.points[1]
    assert (first.value, first.hung) == (250, True) and "stopped" in first.notes[0]
    assert (second.value, second.hung, second.failed) == (290, False, True), "relaunched, counting, glyphs wrong"
    assert [(p.value, p.failed) for p in margin.points[2:]] == [(330, False), (370, False)]


def test_a_vicrom_that_stops_partway_fails_as_a_collapse(fake_station, tmp_path: Path):
    """The frames the C64 counts stop a tenth of a second into the sample,
    the picture still clean: under 60% of the rate, it fails as a collapse."""
    fake, board, dbg = fake_station
    fake.faults["hangs_partway_above"] = {"v": 250}
    probe = _vicrom(fake, board, tmp_path)
    probe.setup()
    try:
        got = _at(dbg, probe, "v", 270, "v270")
        assert got.hung and probe._stalled and "vicrom made" in got.note and "stopped or slowed" in got.note, got
        assert probe.rate and probe.rate > 30
    finally:
        probe.teardown()


def test_the_probe_kernal_inverts_the_longest_filler_run():
    kernal = bytearray(range(256)) * 32
    kernal[0x04B7:0x04D3] = b"\xaa" * 28                     # the stock KERNAL's filler at $E4B7
    image, defines = probe_kernal(bytes(kernal))
    assert defines == {"MARK": 0xE4B7, "LEN": 28, "FILL": 0xAA, "PAT": 0x0F}
    assert image[0x04B7:0x04D3] == b"\x55" * 28 and image[:0x04B7] == bytes(kernal[:0x04B7])
    with pytest.raises(SweepError):
        probe_kernal(bytes(range(256)) * 32)                  # no run long enough
    _, defines = probe_kernal(b"\x0f" * 0x2000)
    assert defines["LEN"] == 64 and defines["PAT"] == 0x3C, "the RAM pattern steers clear of the filler"


def test_ksense_mode_comes_back_after_the_block(fake_station):
    fake, board, dbg = fake_station
    with ksense_mode(dbg, 0) as was:
        assert was == 9 and fake.knobs["x"] == 0
        dbg.restore_defaults()
        assert fake.knobs["x"] == 0, "td leaves it"
    assert fake.knobs["x"] == 9


def test_the_kernal_file_is_chosen_with_k_and_put_back(fake_station):
    fake, board, dbg = fake_station
    from treadmill.c64.menu import MenuDriver
    screen = ScreenChannel(board.link, None, None, None, dma_allowed=lambda: True)
    keys = KernalKeys(board)
    menu = MenuDriver(screen, keys, board)
    logged: list[str] = []
    settings = Settings(screen, keys, timeout=10.0, log=logged.append)
    fake.files["/treadmill/krprobe.bin"] = bytes(0x2000)
    fake.files["/kernals/jiffy.bin"] = bytes(0x2000)
    fake.directories += ["/treadmill", "/kernals"]
    fake.kernal_file = "SD://kernals/jiffy.bin"
    assert settings.kernal_file_now() == "SD://kernals/jiffy.bin"
    with settings.kernal_file(menu, "SD:/treadmill/krprobe.bin") as was:
        assert was == "SD://kernals/jiffy.bin" and fake.kernal_file == "SD://treadmill/krprobe.bin"
    assert fake.kernal_file == "SD://kernals/jiffy.bin"
    settings.set_kernal_file(menu, "SD:/treadmill/krprobe.bin")
    logged.clear()
    with settings.kernal_file(menu, "SD:/treadmill/krprobe.bin"):
        pass
    assert len([m for m in logged if "Kernal file" in m]) == 1, f"the same file is not put back: {logged}"
    fake.kernal_file = "SD:<.>mos-Support/KERNAL/jaffydos.bin"         # as the page shows a long path
    with settings.kernal_file(menu, "SD:/treadmill/krprobe.bin"):
        pass
    assert fake.kernal_file == "SD://treadmill/krprobe.bin" and "not a path to put back" in logged[-1]
    with pytest.raises(SettingsError):
        settings.set_kernal_file(menu, "TR:/whatever.bin")


def test_the_kernal_file_is_chosen_by_dma_when_video_leaves_letters_unread(fake_station):
    """C64 #14, 2026-12-26: video read the legend as "F7 ?elp", which is no menu listing."""
    fake, board, _ = fake_station
    from treadmill.c64.menu import MenuDriver, MenuError

    class Misread(ScreenChannel):
        def read(self, exact: bool = False, xcheck_now: bool = False):
            read = super().read(exact=True)
            if not exact:
                for i, row in enumerate(read.rows()):
                    for word in ("Help", "krdma"):
                        if word in row:
                            read.confidence[i * 40 + row.index(word)] = 0.0
            return read

    screen = Misread(board.link, None, None, None, dma_allowed=lambda: True)
    keys = KernalKeys(board)
    menu = MenuDriver(screen, keys, board)
    fake.files["/treadmill/krdma.bin"] = bytes(0x2000)
    fake.directories += ["/treadmill"]
    with pytest.raises(MenuError):
        menu.read()
    Settings(screen, keys, timeout=10.0, log=lambda line: None).set_kernal_file(menu, "SD:/treadmill/krdma.bin")
    assert fake.kernal_file == "SD://treadmill/krdma.bin"
    assert not menu.exact, "the caller's driver keeps reading video"


@functools.lru_cache(maxsize=1)
def _video_kit():
    from selftest.synth import calibrated, harvested_bank
    calib = calibrated()
    return calib, harvested_bank(calib)


def _krread(fake, board, tmp_path: Path) -> KrReadProbe:
    """krread with a screen that reads the fake's picture, as a station's capture does."""
    from selftest.synth import fake_frame_source
    calib, bank = _video_kit()
    screen = ScreenChannel(board.link, fake_frame_source(fake), calib, bank, dma_allowed=lambda: True)
    program = tmp_path / "krread.prg"
    program.write_bytes(bytes(16))
    return KrReadProbe(board, screen, program, 28, dwell=0.3, log=lambda m: None)


def test_krread_counts_a_failing_default_as_the_sweep_s_result(fake_station, tmp_path: Path):
    """Kernal Replace not serving the probe KERNAL: krread runs, and the
    default's point fails with the reads it missed instead of the setup
    refusing."""
    fake, board, dbg = fake_station
    probe = _krread(fake, board, tmp_path)
    margin = Sweep(dbg, KNOBS["k"], probe, SearchSpec(both=True, step=20, fine=10), log=lambda m: None).run()
    assert len(margin.points) == 1 and margin.points[0].failed
    assert "without the replacement" in margin.points[0].notes[0]
    assert fake.krloop is None and fake.knobs == KNOB_DEFAULTS, "torn down, at the menu, at the defaults"


def test_krread_keeps_the_first_read_apart_from_the_verdict(fake_station, tmp_path: Path):
    """Every pass's first read with HIRAM set missing (002b's Skoe sense on
    NTSC) leaves the points clean, so the verdict's edges are found, and the
    misses are kept per value."""
    fake, board, dbg = fake_station
    fake.faults["kr_first_read_miss"] = True
    fake.special_io, fake.kernal_file = "Kernal Replace", "SD://treadmill/krprobe.bin"
    fake.knobs["x"] = 0
    probe = _krread(fake, board, tmp_path)
    margin = Sweep(dbg, KNOBS["k"], probe, SearchSpec(both=True, step=10, fine=5), log=lambda m: None).run()
    assert (margin.edges["down"].clean_to, margin.edges["up"].clean_to) == (20, 60)
    rom_first, ram_first, passes = probe.first_reads["k=35"]
    assert passes > 0 and rom_first == passes and ram_first == 0
    assert margin.probe_info["krread"]["first_reads"]["k=35"] == [rom_first, ram_first, passes]
    assert "the first read after the write" in next(n for p in margin.points for n in p.notes if "first" in n)


def test_a_krread_that_stops_partway_fails_as_a_collapse(fake_station, tmp_path: Path):
    """Counts read off the screen: passes that stop partway through a clean
    sample fail it as a collapse. A read of the screen takes two frames that
    agree, so the hang's clock starts at the second, where the sample's first
    read ends: on a busy host those two frames can take longer than the hang."""
    fake, board, dbg = fake_station
    fake.special_io, fake.kernal_file = "Kernal Replace", "SD://treadmill/krprobe.bin"
    fake.knobs["x"] = 0
    fake.faults.update(hangs_partway_above={"k": 45}, hang_after_s=0.6, hang_from_count=2)
    probe = _krread(fake, board, tmp_path)
    probe.dwell = 1.5
    probe.setup()
    try:
        got = _at(dbg, probe, "k", 50, "k50")
        assert got.hung and probe._stalled and "krread made" in got.note, got
        assert "without the replacement" not in got.note, "inside the sense window: nothing counted wrong"
    finally:
        probe.teardown()


def test_krread_touches_no_memory_while_it_runs(fake_station, tmp_path: Path):
    """Host DMA while a program runs under Kernal Replace skips the DMA
    sense and corrupts the program (BACKLOG 40): from the launch to the
    teardown's reset, the sweep reads its counts off the screen and sends no
    DMA read or write."""
    fake, board, dbg = fake_station
    fake.special_io, fake.kernal_file = "Kernal Replace", "SD://treadmill/krprobe.bin"
    fake.knobs["x"] = 2
    dma = []

    def watched(name):
        real = getattr(board.link, name)

        def call(*a, **k):
            if fake.krloop is not None:          # krread running: from its launch to the reset
                dma.append(name)
            return real(*a, **k)
        return call

    for name in ("read_memory", "write_memory", "read_screen"):
        setattr(board.link, name, watched(name))
    probe = _krread(fake, board, tmp_path)
    margin = Sweep(dbg, KNOBS["n"], probe, SearchSpec(both=True, step=40, fine=20), log=lambda m: None).run()
    assert not margin.points[0].failed and margin.edges["up"].first_fail is not None
    assert dma == [], f"DMA while krread ran: {dma[:5]}"


class _Row:
    """A screen whose top row shows the counts given, one frame per read."""

    def __init__(self, *frames):
        self.frames = list(frames)
        self.has_video = True

    def read_video(self):
        from types import SimpleNamespace
        import numpy as np
        codes, confidence = np.full(1000, 0x20, np.uint8), np.ones(1000, np.float32)
        frame = self.frames.pop(0) if len(self.frames) > 1 else self.frames[0]
        if frame is not None:
            for cell, ch in enumerate(" ".join(f"{v:04x}" for v in frame)):
                codes[cell] = 0x20 if ch == " " else 0x30 + int(ch) if ch.isdigit() else 0x01 + ord(ch) - ord("a")
        return SimpleNamespace(codes=codes, confidence=confidence)


def test_krread_counts_need_two_frames_that_agree(tmp_path: Path):
    """One frame with a misread miss count is not taken as wrong reads; a
    row that never reads whole is a hang, not an error."""
    misread = _Row((0x100, 0, 0x8, 0, 0), (0x180, 0, 0, 0, 0), (0x200, 0, 0, 0, 0))
    probe = KrReadProbe(None, misread, tmp_path / "krread.prg", 28, dwell=0, log=lambda m: None)
    assert probe.counters() == (0x200, 0, 0, 0, 0)
    probe.screen = _Row(*[(0x100 + 0x80 * i, i + 1, 0, 0, 0) for i in range(10)])
    assert probe.counters() == (0x480, 8, 0, 0, 0), "miss counts that keep moving: the last frame read"
    probe.screen = _Row(None)
    got = probe.sample("n250")
    assert got.hung and "do not read whole" in got.note


def _pet(char: str) -> int:
    """ACME's ``!convtab pet``: lower case to unshifted letters, upper case to shifted ones."""
    c = ord(char)
    return c - 0x20 if "a" <= char <= "z" else c + 0x80 if "A" <= char <= "Z" else c


@pytest.mark.parametrize("top, source, comment, code", [
    ("MainMenuCRT/source/MainMenu.asm", "MainMenuCRT/source/MainMenu.asm", "Select Kernal File", "SET_KERNAL_FILE"),
    ("SettingsMenu/source/SettingsMenu.asm", "SettingsMenu/source/Pg_TRSettings.asm", "Special IO Increment",
     "NEXT_IO"),
])
def test_the_settings_keys_are_the_menus(top, source, comment, code):
    import os
    import re
    import treadmill.c64.settings as settings
    root = os.environ.get("TREADMILL_FW_REPO")
    if not root:
        pytest.skip("TREADMILL_FW_REPO not set")
    c64 = Path(root) / "Source" / "C64"
    assert re.search(r"^\s*!convtab pet\b", (c64 / top).read_text(encoding="latin-1"), re.M), top
    text = (c64 / source).read_text(encoding="latin-1")
    char, = re.findall(rf"cmp #'(.)'\s*;\s*{comment}", text)
    assert getattr(settings, code) == _pet(char), f"{source} compares '{char}', {_pet(char):#04x}"


def test_sweep_command_with_vicrom_krread_and_a_game(lab: Path, capsys, monkeypatch):  # noqa: F811
    from treadmill.cli import EXIT_OK, EXIT_USAGE, main
    import json
    import treadmill.probes.game as game_module
    monkeypatch.setattr(game_module, "EVERY", 0.02)
    monkeypatch.setattr(game_module, "REF_EVERY", 0.02)
    base = ["--station", "s1", "--reports", str(lab / "reports"), "--fw-defines", "Dbg_SerTimChg", "--json",
            "--dwell", "0.3", "--both", "--step", "20", "--fine", "10", "--assume-warm"]
    assert main(["sweep", "v", "--probe", "vicrom", *base]) == EXIT_OK, capsys.readouterr().err
    edges = json.loads(capsys.readouterr().out)["edges"]
    assert (edges["down"]["clean_to"], edges["up"]["clean_to"]) == (155, 285)
    assert main(["sweep", "n", "--probe", "krread", *base]) == EXIT_OK, capsys.readouterr().err
    payload = json.loads(capsys.readouterr().out)
    assert payload["probes"] == ["krread"] and payload["edges"]["up"]["clean_to"] == 330
    assert main(["sweep", "v", "--probe", "launch", *base]) == EXIT_USAGE
    assert "needs --game" in _error_json(capsys.readouterr().err)["error"]
    game = lab / "game.crt"
    game.write_bytes(b"C64 CARTRIDGE   " + bytes(64))
    assert main(["sweep", "v", "--probe", "game", "--game", str(game), "--game-settle", "0.2", "--game-crops", "8",
                 *base]) == EXIT_OK, capsys.readouterr().err
    payload = json.loads(capsys.readouterr().out)
    assert payload["probes"] == ["game"] and payload["probe_info"]["game"]["view"] == "text area"


def _swiftread_sweep(lab: Path) -> list[str]:
    return ["sweep", "p", "--probe", "swiftread", "--station", "s1", "--reports", str(lab / "reports"),
            "--fw-defines", "Dbg_SerTimChg", "--json", "--dwell", "0.3", "--to", "260", "--step", "20", "--fine",
            "10", "--assume-warm"]


def test_sweep_command_with_swiftread_sets_swiftlink_and_puts_it_back(lab: Path, capsys, monkeypatch):  # noqa: F811
    """swiftread runs under the SwiftLink Special IO, set for the sweep and
    put back after."""
    from selftest.test_power_ladder import _fake_board_with
    from treadmill.cli import EXIT_OK, main
    import json
    fakes = []
    _fake_board_with(monkeypatch, fakes.append)
    assert main(_swiftread_sweep(lab)) == EXIT_OK, capsys.readouterr().err
    payload = json.loads(capsys.readouterr().out)
    assert payload["probes"] == ["swiftread"] and payload["edges"]["up"]["clean_to"] == 200
    assert payload["probe_info"]["swiftread"]["first_read"] == {"$DE02": "$AA", "$DE03": "$55"}
    assert fakes[-1].special_io == "None" and fakes[-1].reghammer is None


def test_sweep_command_under_a_multi_io_set(lab: Path, capsys, monkeypatch):  # noqa: F811
    """--multi-io sets the set for the sweep and puts every field back,
    Special IO Off included, and the record keeps the set."""
    from selftest.test_power_ladder import _fake_board_with
    from treadmill.cli import EXIT_OK, EXIT_USAGE, main
    import json
    fakes = []

    def started(fake):
        fake.multi_io = FakeMultiIO(SwiftLink="On")
        fakes.append(fake)
    _fake_board_with(monkeypatch, started)
    assert main(_swiftread_sweep(lab) + ["--multi-io", "TDrive=KERNAL,SwiftLink=On"]) == EXIT_OK, \
        capsys.readouterr().err
    payload = json.loads(capsys.readouterr().out)
    assert payload["multi_io"] == {"TDrive": "KERNAL", "SwiftLink": "On"} and payload["probes"] == ["swiftread"]
    assert payload["edges"]["up"]["clean_to"] == 200
    assert fakes[-1].multi_io.rows == FakeMultiIO(SwiftLink="On").rows
    assert main(_swiftread_sweep(lab) + ["--multi-io", "TDrive=Turbo"]) == EXIT_USAGE
    assert "TDrive=Turbo: one of Off, KERNAL, Agent" in _error_json(capsys.readouterr().err)["error"]


def test_sweep_command_under_minimalboot(lab: Path, capsys):  # noqa: F811
    from treadmill.cli import EXIT_OK, EXIT_USAGE, main
    import json
    base = ["sweep", "p", "--station", "s1", "--reports", str(lab / "reports"), "--fw-defines", "Dbg_SerTimChg",
            "--json", "--image", "minimal", "--dwell", "0.2", "--both", "--step", "20", "--fine", "10",
            "--assume-warm"]
    assert main(base) == EXIT_OK, capsys.readouterr().err
    payload = json.loads(capsys.readouterr().out)
    assert payload["probes"] == ["idread-minimal"] and payload["firmware"]["image"] == "minimal"
    assert (payload["edges"]["down"]["clean_to"], payload["edges"]["up"]["clean_to"]) == (150, 210)
    assert main(base + ["--probe", "menu"]) == EXIT_USAGE
    assert "idread, read by video" in _error_json(capsys.readouterr().err)["error"]


def test_minimalboot_leaving_for_the_main_image_fails_that_value_and_the_walk_goes_on(fake_station, tmp_path: Path):
    """Below nS_MaxAdj's lower edge MinimalBoot starts the main image on its
    own: that value fails, the probe hands off to MinimalBoot again, and the
    walk bisects the edge instead of losing the board."""
    from selftest.synth import fake_frame_source
    from treadmill.probes.idread import MinimalIdReadProbe
    fake, board, _ = fake_station
    fake.faults["minimal_leaves_below"] = {"m": 960}
    board.reconnect_hook = lambda: Link(fake.host_stream)
    dbg = DebugCommands(lambda: board.link, DEFINES)       # the letters go to the image that answers
    calib, bank = _video_kit()
    screen = ScreenChannel(board.link, fake_frame_source(fake), calib, bank, dma_allowed=lambda: False)
    program = tmp_path / "idread-show.crt"
    program.write_bytes(b"C64 CARTRIDGE   " + bytes(48))
    probe = MinimalIdReadProbe(board, screen, program, dwell=0.3, log=lambda m: None)
    margin = Sweep(dbg, KNOBS["m"], probe, SearchSpec(stop=900, step=20, fine=5), standard="NTSC",
                   log=lambda m: None).run()
    edge = margin.edges["down"]
    assert (edge.clean_to, edge.first_fail) == (963, 958), margin.describe()
    assert not margin.stopped and margin.restored
    left = [p for p in margin.points if p.failed]
    assert left and all("MinimalBoot left for the main image" in p.notes[0] for p in left), margin.describe()
    assert fake.image == "main", "torn down to the main image"
