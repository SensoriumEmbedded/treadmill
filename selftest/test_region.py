"""The video standard: calibrations and glyph banks kept per standard with
today's names as the fallback, the TOD rate set when a station opens with
its TR, the Kawari switched by the keyboard board's V and checked on the
banner, and ``run --region``."""

import json
from dataclasses import replace
from pathlib import Path

import cv2
import pytest

from selftest.fake_board import start_fake_board
from selftest.synth import frame_of, menu_like_screen
from selftest.fake_kbd import FakeKeyboard
from selftest.test_plugin import lab  # noqa: F401  (the fake station and environment)
from selftest.test_station_keyboard import QUIET, kb_lab  # noqa: F401  (a station with a keyboard board)
from treadmill.board import Board
from treadmill.cli import EXIT_OK, EXIT_USAGE, main
from treadmill.driver import HarnessUsage, RunOptions, run_tests
from treadmill.link import Link
from treadmill.link.trlink import NotAllowed
from treadmill.session import (
    bank_path, find_bank, find_calibration, open_linkless, open_station, station_calibration_path,
)
from treadmill.station import load_station
from treadmill.station.kawari import set_standard
from treadmill.station.kbd import KeyboardBoard


def _sent(kbd: KeyboardBoard, prefix: str) -> list[str]:
    return [line.strip() for _, line in kbd.sent if line.startswith(prefix)]


def test_a_station_s_files_are_kept_per_standard_with_today_s_names_as_the_fallback(lab):  # noqa: F811
    st = load_station("s1")
    ntsc = replace(st, standard="NTSC")
    calib, glyphs = lab / "data" / "calib", lab / "data" / "glyphs"
    calib.mkdir()
    glyphs.mkdir()
    assert station_calibration_path(st, lab / "data").name == "svideo-generic__bench.json"
    assert station_calibration_path(ntsc, lab / "data").name == "svideo-generic__bench__NTSC.json"
    assert bank_path(ntsc, lab / "data").name == "svideo-generic__bench__NTSC.npz"
    assert find_calibration(ntsc, lab / "data") == calib / "svideo-generic__bench__NTSC.json"    # where one goes
    assert find_bank(ntsc, lab / "data") == glyphs / "svideo-generic__bench__NTSC.npz"
    for path in (calib / "svideo-generic__bench.json", glyphs / "svideo-generic.npz"):
        path.write_text("{}")
    assert find_calibration(ntsc, lab / "data") == calib / "svideo-generic__bench.json"
    assert find_bank(ntsc, lab / "data") == glyphs / "svideo-generic.npz"
    (glyphs / "svideo-generic__bench.npz").write_text("")
    assert find_bank(ntsc, lab / "data") == glyphs / "svideo-generic__bench.npz"
    for path in (calib / "svideo-generic__bench__NTSC.json", glyphs / "svideo-generic__bench__NTSC.npz"):
        path.write_text("{}")
    assert find_calibration(ntsc, lab / "data").name == "svideo-generic__bench__NTSC.json"
    assert find_bank(ntsc, lab / "data").name == "svideo-generic__bench__NTSC.npz"
    # The machine is NTSC, so its unnamed files are NTSC's: never PAL's, which reads its own or none.
    pal = replace(st, standard="PAL")
    assert find_calibration(pal, lab / "data").name == "svideo-generic__bench__PAL.json"
    assert find_bank(pal, lab / "data").name == "svideo-generic.npz"
    assert find_calibration(replace(st, standard=None), lab / "data").name == "svideo-generic__bench.json"


def test_a_switchable_machine_never_reads_a_file_with_no_standard(lab):  # noqa: F811
    """On a Kawari C64 the old unnamed file may be either standard's: a
    standard without its own reads the capture class's bank and calibrates
    afresh, rather than reading with the other standard's cell shape."""
    st = load_station("s1")
    kawari = replace(st, machine=replace(st.machine, region="switchable"), standard="NTSC")
    calib, glyphs = lab / "data" / "calib", lab / "data" / "glyphs"
    calib.mkdir()
    glyphs.mkdir()
    for path in (calib / "svideo-generic__bench.json", glyphs / "svideo-generic__bench.npz",
                 glyphs / "svideo-generic.npz"):
        path.write_text("{}")
    assert find_calibration(kawari, lab / "data").name == "svideo-generic__bench__NTSC.json"
    assert find_bank(kawari, lab / "data").name == "svideo-generic.npz"


def test_a_station_opened_with_its_tr_knows_its_standard_and_sets_its_tod(kb_lab):  # noqa: F811
    with open_station("kb", video=False) as s:
        assert s.board.station.standard == "NTSC"
        assert _sent(s.kbd, "T ") == ["T 60"]


def test_a_station_opened_without_its_tr_leaves_the_tod_alone(kb_lab):  # noqa: F811
    with open_linkless("kb", video=False) as ls:
        assert ls.station.standard is None and _sent(ls.kbd, "T ") == []


def test_set_standard_switches_by_j1_and_the_tod_follows(kb_lab):  # noqa: F811
    with open_station("kb", video=False) as s:
        b = s.board
        assert set_standard(b, "pal") is True
        assert b.station.standard == "PAL" and b.banner.video == "PAL"
        assert _sent(s.kbd, "V ") == ["V closed"] and _sent(s.kbd, "T ")[-1] == "T 50"
        assert set_standard(b, "PAL") is False and _sent(s.kbd, "V ") == ["V closed"]
        assert set_standard(b, "NTSC") is True and _sent(s.kbd, "V ") == ["V closed", "V open"]


def test_a_kawari_whose_saved_model_changed_is_flipped_once_and_named(kb_lab):  # noqa: F811
    """The station file says J1 open gives NTSC; this Kawari's saved model
    is now PAL, so open gives PAL."""
    fake, stream = start_fake_board()
    station = load_station("kb")
    kb = FakeKeyboard(chip=station.keyboard.chip, on_reset=fake.external_reset,
                      on_video=lambda j1: fake.set_video("PAL" if j1 == "open" else "NTSC"))
    board = Board.open(station, link_factory=lambda: Link(stream),
                       kbd_factory=lambda: KeyboardBoard.attach(kb.connect()))
    said = []
    try:
        assert set_standard(board, "PAL", log=said.append) is True
        assert board.station.standard == "PAL" and kb.switches == ["closed", "open"]
        assert any('set kawari_open = "PAL"' in line for line in said), said
        assert board.station.keyboard.kawari_open == "PAL"
        assert set_standard(board, "NTSC", log=said.append) is True and kb.switches[-1] == "closed"
    finally:
        board.close()


def test_set_standard_needs_region_switch_and_a_plain_tr_resets_after_v(kb_lab):  # noqa: F811
    with open_station("kb", video=False, caps_mask={"region_switch"}) as s:
        with pytest.raises(NotAllowed, match="lacks region_switch, so it cannot switch to PAL"):
            set_standard(s.board, "PAL")
        assert _sent(s.kbd, "V ") == []
        assert set_standard(s.board, "NTSC") is False          # already there: nothing to switch
    with open_station("kb", video=False, caps_mask={"reset_sense"}) as s:
        resets = []
        reset = s.board.reset
        s.board.reset = lambda **kw: (resets.append(1), reset(**kw))
        assert set_standard(s.board, "PAL") and resets == [1]


def test_run_region_both_is_two_runs_one_per_standard(kb_lab: Path, capsys):  # noqa: F811
    code = main(["run", "--station", "kb", "--region", "both", "--reports", str(kb_lab / "reports"), "--json",
                 "--", "-k", "test_identity", *QUIET])
    out, err = capsys.readouterr()
    assert code == EXIT_OK, err
    runs = json.loads(out)["runs"]
    assert [r["station"]["standard"] for r in runs] == ["PAL", "NTSC"]
    assert [Path(r["run_dir"]).name[-4:] for r in runs] == ["-pal", "ntsc"]
    assert all(r["summary"] == {"passed": 1} for r in runs), runs


def test_the_keyboard_hardware_tests_pass_against_the_fakes(kb_lab: Path, capsys):  # noqa: F811
    """tests/keyboard on the fake TR+ and keyboard board: real keys move the
    menu, an external reset brings it back from the menu and from TR BASIC,
    and the Kawari goes to PAL and back to NTSC. The holds and RESTORE skip:
    the fake C64 runs no KERNAL scan and takes no NMI."""
    code = main(["run", "--station", "kb", "--tests", "tests/keyboard", "--reports", str(kb_lab / "reports"),
                 "--json", "--", *QUIET])
    out, err = capsys.readouterr()
    run = json.loads(out)
    assert code == EXIT_OK and run["summary"] == {"passed": 4, "skipped": 2}, run["tests"]


def test_run_tests_sends_region_both_to_run_regions(lab: Path):  # noqa: F811
    with pytest.raises(HarnessUsage, match="call run_regions") as e:
        run_tests(RunOptions(station="s1", region="both"))
    assert e.value.code == EXIT_USAGE


def test_calibrate_from_a_frame_saves_under_the_machine_s_standard(lab: Path, capsys):  # noqa: F811
    """A saved frame names no standard: a fixed-standard machine's is its
    own, and a machine that switches has none to save under."""
    codes, colors = menu_like_screen(2)
    png = lab / "menu.png"
    cv2.imwrite(str(png), frame_of(codes, colors, seed=2))
    assert main(["calibrate", "--frame", str(png), "--station", "s1", "--json"]) == EXIT_OK
    assert Path(json.loads(capsys.readouterr().out)["saved"]).name == "svideo-generic__bench__NTSC.json"
    station = (lab / "data" / "stations" / "s1.toml").read_text(encoding="utf-8")
    (lab / "data" / "stations" / "sw.toml").write_text(
        station.replace('id = "s1"', 'id = "sw"').replace('model = "C64"', 'model = "C64"\nregion = "switchable"'),
        encoding="utf-8")
    assert main(["calibrate", "--frame", str(png), "--station", "sw", "--json"]) == EXIT_USAGE
    assert "switches standards" in json.loads(capsys.readouterr().err)["error"]


def test_run_region_stops_a_station_that_cannot_switch(lab: Path, capsys):  # noqa: F811
    code = main(["run", "--station", "s1", "--region", "PAL", "--reports", str(lab / "reports"), "--json",
                 "--", "-k", "test_identity", *QUIET])
    out, err = capsys.readouterr()
    assert code == 2, err
    assert "lacks region_switch, so it cannot switch to PAL" in json.loads(out)["aborted"]


def test_sweep_region_switches_before_the_sweep_and_counts_d_from_the_board(kb_lab: Path, capsys,  # noqa: F811
                                                                           monkeypatch):
    from treadmill.session import Session
    matched = []
    monkeypatch.setattr(Session, "match_standard", lambda s, log=print: matched.append(s.board.station.standard))
    code = main(["sweep", "p", "--station", "kb", "--region", "PAL", "--fw-defines", "Dbg_SerTimChg",
                 "--probe", "idread", "--to", "d+20", "--step", "10", "--fine", "5", "--dwell", "0.2",
                 "--reports", str(kb_lab / "reports"), "--json", "--assume-warm"])
    out, err = capsys.readouterr()
    assert code == EXIT_OK, err
    record = json.loads(out)
    assert record["machine"]["standard"] == "PAL" and "the C64 runs PAL now" in err
    assert record["edges"]["up"]["stop"] == record["default"] + 20
    assert matched == ["PAL"], "the video's calibration and bank again, for the standard it switched to"
    code = main(["sweep", "p", "--station", "s1", "--region", "PAL", "--fw-defines", "Dbg_SerTimChg",
                 "--probe", "idread", "--to", "d+20", "--reports", str(kb_lab / "reports"), "--json",
                 "--assume-warm"])
    assert code == EXIT_USAGE
    error = json.loads(capsys.readouterr().err.strip().splitlines()[-1])["error"]
    assert "lacks region_switch, so it cannot switch to PAL" in error


def test_match_standard_reloads_the_bank_and_calibration_for_the_standard_the_board_runs(monkeypatch):
    import treadmill.session as ses
    from types import SimpleNamespace
    got = []
    monkeypatch.setattr(ses, "fake_requested", lambda: False)
    monkeypatch.setattr(ses, "load_bank",
                        lambda st, chargen, log=print: got.append(st.standard) or f"bank-{st.standard}")
    monkeypatch.setattr(ses, "load_or_calibrate",
                        lambda board, video, bank, log=print: got.append(bank) or f"cal-{board.station.standard}")
    board = SimpleNamespace(station=SimpleNamespace(standard="PAL"))
    s = ses.Session(board, object(), "cal-NTSC", "bank-NTSC")
    s.match_standard(log=lambda m: None)
    assert (s.bank, s.calibration, got) == ("bank-PAL", "cal-PAL", ["PAL", "bank-PAL"])


def test_match_standard_drops_video_when_the_new_standard_has_no_calibration(monkeypatch):
    import treadmill.session as ses
    from types import SimpleNamespace
    from treadmill.observe.calibrate import CalibrationError
    masked = []
    monkeypatch.setattr(ses, "fake_requested", lambda: False)
    monkeypatch.setattr(ses, "load_bank", lambda st, chargen, log=print: "bank")

    def fails(board, video, bank, log=print):
        raise CalibrationError("no calibration for PAL")
    monkeypatch.setattr(ses, "load_or_calibrate", fails)
    board = SimpleNamespace(station=SimpleNamespace(standard="PAL"), mask=masked.append)
    s = ses.Session(board, object(), "cal-NTSC", "bank-NTSC")
    s.match_standard(log=lambda m: None)
    assert s.calibration is None and not s.has_video and masked == [{"video"}]
    monkeypatch.setattr(ses, "load_bank", lambda st, chargen, log=print: None)
    monkeypatch.setattr(ses, "load_or_calibrate", lambda board, video, bank, log=print: "cal-PAL")
    s.match_standard(log=lambda m: None)
    assert s.bank is None and masked == [{"video"}, {"video"}], "no bank for PAL: no video either"
