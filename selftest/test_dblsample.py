"""The dblsample probe on the fake board: a DbgDoubleSample build's own
count of the bus reads it took too early, read with ``tq`` beside another
probe, and which count judges which knob."""

import os
import re
import time
from pathlib import Path

import pytest

import treadmill.link.dbgcmds as dbgcmds
from selftest.fake_board import DBL_READ_GAP, KNOB_DEFAULTS, start_fake_board
from selftest.test_plugin import lab  # noqa: F401  (the fake station and environment)
from selftest.test_probes import _error_json, _vicrom, _Workload
from treadmill.board import Board
from treadmill.cli import EXIT_OK, EXIT_USAGE
from treadmill.link import DebugCommands, Link
from treadmill.probes.dblsample import DEFINE, DblSampleProbe, lines_named, parse_counts
from treadmill.station import load_station
from treadmill.sweeps import KNOBS, SearchSpec, Sweep, SweepError

DEFINES = {"Dbg_SerTimChg", "Dbg_SerDMA", DEFINE}
QUIET = {"log": lambda m: None}


@pytest.fixture
def counting(lab, monkeypatch):  # noqa: F811
    """The fake board as a DbgDoubleSample build, with its board and debug commands."""
    monkeypatch.setattr(dbgcmds, "TEXT_REPLY", (3.0, 0.05, 20.0))
    fake, stream = start_fake_board(debug_defines=set(DEFINES))
    board = Board.open(load_station("s1"), link_factory=lambda: Link(stream), fw_defines=tuple(DEFINES))
    try:
        yield fake, board, DebugCommands(board.link, DEFINES)
    finally:
        board.close()


REPLY = ("-----\n"
         "DblSample addr: changed 15712 (BA low) 4 (BA high), lines 03c00008\n"
         "DblSample sel:  changed 3 of 4926112 cycles, lines 00000100\n"
         "DblSample VIC:  changed 7 of 4925866 cycles, addr lines 10000000, sel lines 00000100\n"
         "Current:    Variable  Val (Command)\n")


def test_a_tq_reply_gives_its_counts_and_names_its_lines():
    counts = parse_counts(REPLY)
    assert (counts.addr_ba_low, counts.addr_ba_high, counts.addr) == (15712, 4, 15716)
    assert (counts.sel, counts.cycles, counts.vic, counts.vic_cycles) == (3, 4926112, 7, 4925866)
    assert lines_named(counts.addr_lines) == ["A6", "A7", "A8", "A9", "R/W"]
    assert lines_named(gpio9=counts.sel_lines) == ["/ROMH"]
    assert lines_named(counts.vic_addr_lines, counts.vic_sel_lines) == ["A12", "/ROMH"]
    assert lines_named(gpio9=0x70) == ["/IO1", "/IO2", "/ROML"]
    assert parse_counts("-----\nNo changes\nCurrent:    Variable  Val (Command)\n") is None


def test_the_reply_parsed_is_the_one_the_firmware_prints():
    """The three format strings in the firmware's source, filled in, parse: a
    rewording there fails here instead of on a bench."""
    root = os.environ.get("TREADMILL_FW_REPO")
    if not root:
        pytest.skip("TREADMILL_FW_REPO not set")
    source = (Path(root) / "Source" / "Teensy" / "SerUSBIO.ino").read_text(encoding="latin-1")
    formats = re.findall(r'PSTR\("(DblSample [^"]*)"\)', source)
    if not formats:
        pytest.skip("this firmware checkout has no DbgDoubleSample")
    numbers = iter(range(11, 99))
    reply = "".join(re.sub(r"%08lx|%lu", lambda m: f"{next(numbers):08x}" if m[0] == "%08lx" else str(next(numbers)),
                           f.replace("\\n", "\n")) for f in formats)
    counts = parse_counts(reply)
    assert counts is not None, reply
    assert len(set(counts)) == len(counts), "every number the firmware prints lands in a field of its own"


def test_the_address_count_finds_nS_RWnReady_s_edge_beside_any_workload(counting):
    fake, board, dbg = counting
    probe = DblSampleProbe(dbg, KNOBS["r"], **QUIET)
    margin = Sweep(dbg, KNOBS["r"], [probe, _Workload()], SearchSpec(stop=60, step=20, fine=5), **QUIET).run()
    edge = fake.dbl_edges["r"]
    assert margin.first_fail < edge <= margin.last_clean and margin.last_clean - margin.first_fail <= 5
    bad = next(p for p in margin.points if p.failed)
    assert bad.failed_by == ["dblsample"] and bad.by_probe["workload"][0] == 0
    assert "address or R/W changed" in bad.notes[0] and "A6 A7 A8 A9" in bad.notes[0]
    seen = bad.measures["dblsample"][0]
    assert seen["cycles"] > 0 and seen["addr"]["ba_high"] > 0 and seen["addr"]["lines"] == ["A6", "A7", "A8", "A9"]
    clean = next(p for p in margin.points if not p.failed)
    assert clean.measures["dblsample"][0]["addr"] == {"ba_low": 0, "ba_high": 0, "lines": []}
    assert fake.letters.count("tq") >= 2 * len(margin.points), "a clear and a read for every sample"
    assert fake.knobs == KNOB_DEFAULTS


def test_nS_RWnReady_is_judged_on_the_selects_too(counting):
    """The select read follows the address read, so a low nS_RWnReady reads a
    late select too early with the address already settled: the sweep finds
    that edge, where the address count alone would call every point clean."""
    fake, board, dbg = counting
    fake.dbl_edges.update(r=0, p=160)      # the address never reads early; the selects settle after nS_PLAprop
    probe = DblSampleProbe(dbg, KNOBS["r"], **QUIET)
    margin = Sweep(dbg, KNOBS["r"], [probe, _Workload()], SearchSpec(stop=60, step=20, fine=5), **QUIET).run()
    edge = fake.dbl_edges["p"] - DBL_READ_GAP
    assert margin.first_fail < edge <= margin.last_clean and margin.last_clean - margin.first_fail <= 5
    bad = next(p for p in margin.points if p.failed)
    assert bad.failed_by == ["dblsample"] and "a select changed" in bad.notes[0] and "/ROMH" in bad.notes[0]
    assert bad.measures["dblsample"][0]["addr"] == {"ba_low": 0, "ba_high": 0, "lines": []}
    assert margin.probe_info["dblsample"] == {"judged": ["addr", "sel"]}
    assert fake.knobs == KNOB_DEFAULTS


def test_an_nS_RWnReady_sample_fails_on_both_counts_together(counting):
    fake, board, dbg = counting
    fake.dbl_edges.update(r=130, p=170)
    probe = DblSampleProbe(dbg, KNOBS["r"], **QUIET)
    probe.setup()
    dbg.set_knob("r", 120)                 # under its own edge, and the select read follows it to 155
    try:
        probe.begin("120")
        time.sleep(0.2)
        got = probe.end()
    finally:
        dbg.restore_defaults()
    seen = got.measure
    early = seen["addr"]["ba_low"] + seen["addr"]["ba_high"]
    assert early > 0 and seen["sel"]["count"] > 0
    assert got.failures == early + seen["sel"]["count"] and got.samples == seen["cycles"]
    assert got.note.index("address or R/W changed") < got.note.index("a select changed")


def test_nS_PLAprop_is_judged_on_the_selects_alone(counting):
    """With nS_RWnReady held under its own edge the address count is above
    zero at every point, and it goes in the record without failing one."""
    fake, board, dbg = counting
    probe = DblSampleProbe(dbg, KNOBS["p"], **QUIET)
    margin = Sweep(dbg, KNOBS["p"], [probe, _Workload()], SearchSpec(stop=100, step=20, fine=5),
                   fixed={"r": 60}, **QUIET).run()
    edge = fake.dbl_edges["p"]
    assert margin.first_fail < edge <= margin.last_clean
    default = next(p for p in margin.points if p.value == KNOB_DEFAULTS["p"])
    assert not default.failed and default.measures["dblsample"][0]["addr"]["ba_high"] > 0
    bad = next(p for p in margin.points if p.failed)
    assert "a select changed" in bad.notes[0] and "/ROMH" in bad.notes[0]
    assert margin.probe_info["dblsample"] == {"judged": ["sel"]}


def test_nS_VICStart_needs_vic_cycles_and_is_judged_on_them(counting, tmp_path: Path):
    fake, board, dbg = counting
    probe = DblSampleProbe(dbg, KNOBS["v"], **QUIET)
    probe.setup()
    probe.begin("215")
    time.sleep(0.2)
    idle = probe.end()
    assert idle.failures == 1 and "no VIC cycle was compared" in idle.note, "nothing emulates VIC cycles at the menu"
    fake.vic_windows["v"] = (60, 310)      # the picture stays right all the way down: only the count can fail
    margin = Sweep(dbg, KNOBS["v"], [_vicrom(fake, board, tmp_path), probe], SearchSpec(stop=120, step=20, fine=5),
                   **QUIET).run()
    assert margin.first_fail < fake.dbl_edges["v"] <= margin.last_clean
    bad = next(p for p in margin.points if p.failed)
    assert bad.failed_by == ["dblsample"] and "the VIC half's address or /ROMH changed" in " ".join(bad.notes)
    assert bad.measures["dblsample"][0]["vic"]["lines"] == ["A12"]


def test_another_knob_is_judged_on_every_count(counting):
    fake, board, dbg = counting
    probe = DblSampleProbe(dbg, KNOBS["s"], **QUIET)
    probe.setup()
    dbg.set_knob("r", 60)
    try:
        probe.begin("221")
        time.sleep(0.2)
        got = probe.end()
    finally:
        dbg.restore_defaults()
    assert got.failures > 1 and "address or R/W changed" in got.note
    assert "no VIC cycle" not in got.note, "only an nS_VICStart sweep insists on VIC cycles"


def test_dblsample_needs_its_define_in_the_build_and_on_the_board(counting):
    fake, board, dbg = counting
    with pytest.raises(SweepError) as e:
        DblSampleProbe(DebugCommands(board.link, {"Dbg_SerTimChg"}), KNOBS["r"]).setup()
    assert DEFINE in str(e.value) and e.value.code == EXIT_USAGE
    fake.debug_defines.discard(DEFINE)     # declared, but the board answers tq as a build without it does
    with pytest.raises(SweepError) as e:
        DblSampleProbe(dbg, KNOBS["r"]).setup()
    assert "printed no double-sample counts" in str(e.value) and "No changes" in str(e.value)


def test_a_reply_without_counts_fails_its_sample_and_the_next_one_is_judged(counting):
    """A board that answers ``tq`` without its counts as a sample begins or
    ends (restarting past an edge) costs that sample, not the walk."""
    fake, board, dbg = counting
    probe = DblSampleProbe(dbg, KNOBS["r"], **QUIET)
    probe.setup()
    probe.begin("143")
    fake.debug_defines.discard(DEFINE)     # the read gets "No changes"
    lost = probe.end()
    assert (lost.failures, lost.samples) == (1, 1) and "were to be read" in lost.note
    probe.begin("143")                     # ... and so does the next clear
    fake.debug_defines.add(DEFINE)
    stale = probe.end()
    assert (stale.failures, stale.samples) == (1, 1) and "were to be cleared" in stale.note
    probe.begin("143")
    time.sleep(0.2)
    clean = probe.end()
    assert clean.failures == 0 and clean.samples > 0 and clean.note is None


def test_sweep_command_with_dblsample(lab: Path, capsys):  # noqa: F811
    from treadmill.cli import main
    import json
    base = ["sweep", "r", "--station", "s1", "--reports", str(lab / "reports"), "--fw-defines",
            f"Dbg_SerTimChg,{DEFINE}", "--json", "--assume-warm", "--step", "20", "--fine", "5", "--dwell", "0.2"]
    code = main(base + ["--to", "60", "--probe", "idread", "--probe", "dblsample"])
    out, err = capsys.readouterr()
    assert code == EXIT_OK, err
    payload = json.loads(out)
    assert payload["probes"] == ["idread", "dblsample"]
    down = payload["edges"]["down"]
    assert down["first_fail"] < 105 <= down["clean_to"] and down["probes"] == ["dblsample"]
    assert main(base + ["--probe", "dblsample"]) == EXIT_USAGE
    assert "runs beside another" in _error_json(capsys.readouterr().err)["error"]
    assert main(base + ["--probe", "noise", "--probe", "dblsample"]) == EXIT_USAGE
    assert "runs beside another" in _error_json(capsys.readouterr().err)["error"]
