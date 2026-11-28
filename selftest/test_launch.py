"""The launch probe on the fake board: a cartridge as the load, judged on
nothing, relaunched at the defaults before every point and outside a
companion's count."""

import time
from pathlib import Path

import pytest

from selftest.fake_board import KNOB_DEFAULTS
from selftest.test_dblsample import DEFINE, QUIET, counting  # noqa: F401  (the fake as a DbgDoubleSample build)
from selftest.test_plugin import lab  # noqa: F401  (the fake station and environment)
from selftest.test_probes import _error_json
from treadmill.cli import EXIT_OK, EXIT_USAGE
from treadmill.probes.dblsample import DblSampleProbe
from treadmill.probes.launch import LaunchProbe
from treadmill.sweeps import KNOBS, Sample, SearchSpec, Sweep, SweepError


def _cartridge(tmp_path: Path) -> Path:
    crt = tmp_path / "lander.crt"
    crt.write_bytes(b"C64 CARTRIDGE   " + bytes(64))
    return crt


def _launch(board, tmp_path: Path) -> LaunchProbe:
    return LaunchProbe(board, str(_cartridge(tmp_path)), settle=0.1, dwell=0.2, **QUIET)


class _Recorder:
    """A probe, or a companion, that notes each call in a shared list."""

    def __init__(self, name: str, events: list[str], companion: bool = False, prepares: bool = False):
        self.name, self.events, self.companion = name, events, companion
        if prepares:
            self.prepare = lambda label, setting=None: events.append(f"{name} prepare {label}")

    def setup(self) -> None:
        pass

    def begin(self, label: str) -> None:
        self.events.append(f"{self.name} begin {label}")

    def end(self) -> Sample:
        self.events.append(f"{self.name} end")
        return Sample(0, 1)

    def sample(self, label: str, setting=None) -> Sample:
        self.events.append(f"{self.name} sample {label}")
        return Sample(0, 1)

    def teardown(self) -> None:
        pass


def test_a_point_is_prepared_once_before_its_samples_and_any_companion_s_count(counting):
    fake, board, dbg = counting
    events: list[str] = []
    probes = [_Recorder("load", events, prepares=True), _Recorder("count", events, companion=True)]
    sweep = Sweep(dbg, KNOBS["r"], probes, SearchSpec(stop=120, step=20, fine=20, repeat=2), **QUIET)
    sweep.prepare()
    events.clear()
    sweep.probe_at(123)
    assert events == ["load prepare r123", "count begin r123", "load sample r123", "count end",
                      "count begin r123", "load sample r123", "count end"]


def test_dblsample_counts_under_a_cartridge_launched_fresh_for_every_point(counting, tmp_path: Path):
    fake, board, dbg = counting
    load = _launch(board, tmp_path)
    count = DblSampleProbe(dbg, KNOBS["r"], **QUIET)
    margin = Sweep(dbg, KNOBS["r"], [load, count], SearchSpec(stop=60, step=20, fine=5), **QUIET).run()
    assert margin.first_fail < fake.dbl_edges["r"] <= margin.last_clean
    bad = next(p for p in margin.points if p.failed)
    assert bad.failed_by == ["dblsample"] and bad.by_probe["launch"][0] == 0
    launches = [path for _, path in fake.launched if path == "/treadmill/game.crt"]
    assert len(launches) == load.launches >= len(margin.points) + 1, "once at setup, then once a point"
    assert margin.probe_info["launch"] == {"file": "lander.crt", "launches": load.launches, "settle": 0.1,
                                           "keys": False}
    assert fake.ultimax_since is None and fake.knobs == KNOB_DEFAULTS, "back at the menu with the defaults"


def test_the_relaunch_is_outside_the_count(counting, tmp_path: Path):
    """The cartridge is relaunched with the defaults back, and the count is
    cleared after it: a point under the edge still counts, and the cycles of
    the reset and the menu are not in it."""
    fake, board, dbg = counting
    load = _launch(board, tmp_path)
    count = DblSampleProbe(dbg, KNOBS["r"], **QUIET)
    sweep = Sweep(dbg, KNOBS["r"], [load, count], SearchSpec(stop=60, step=20, fine=5), **QUIET)
    sweep.prepare()
    for probe in sweep.ordered():
        probe.setup()
    try:
        before = len(fake.letters)
        point = sweep.probe_at(83)
        sent = fake.letters[before:]
    finally:
        sweep.restore()
        load.teardown()
    assert point.failed and point.measures["dblsample"][0]["seconds"] < 1.5, "the dwell, not the relaunch"
    until_count = sent[:sent.index("tq")]
    assert until_count[0] == "tr083" and until_count[-1] == "tr083", "the value, then the value again"
    assert "td" in until_count[1:-1], "the defaults were back for the relaunch between them"
    assert fake.launched[-1][1] == "/treadmill/game.crt"


def test_a_sweep_with_nothing_to_judge_it_is_refused(counting, tmp_path: Path):
    fake, board, dbg = counting
    with pytest.raises(SweepError) as e:
        Sweep(dbg, KNOBS["r"], _launch(board, tmp_path), SearchSpec(stop=60), **QUIET)
    assert "judges nothing" in str(e.value) and e.value.code == EXIT_USAGE
    with pytest.raises(SweepError) as e:
        Sweep(dbg, KNOBS["e"], [_launch(board, tmp_path), DblSampleProbe(dbg, KNOBS["e"], **QUIET)],
              SearchSpec(stop=380), **QUIET)
    assert "resets the C64" in str(e.value)


def test_launch_wants_a_file_and_a_keyboard_board_for_its_keys(counting, tmp_path: Path):
    fake, board, dbg = counting
    with pytest.raises(SweepError) as e:
        LaunchProbe(board, str(tmp_path / "missing.crt"), **QUIET).setup()
    assert "is not a file" in str(e.value)
    with pytest.raises(SweepError) as e:
        LaunchProbe(board, str(_cartridge(tmp_path)), keys="{f1}", **QUIET).setup()
    assert "keyboard board" in str(e.value)
    on_card = LaunchProbe(board, "sd:/Games/lander.crt", settle=0.1, **QUIET)
    assert (on_card.local, on_card.drive, on_card.remote) == (None, "sd", "/Games/lander.crt")


def test_sweep_command_with_launch_and_dblsample(lab: Path, capsys, tmp_path: Path):  # noqa: F811
    from treadmill.cli import main
    import json
    base = ["sweep", "r", "--station", "s1", "--reports", str(lab / "reports"), "--fw-defines",
            f"Dbg_SerTimChg,{DEFINE}", "--json", "--assume-warm", "--step", "20", "--fine", "5", "--dwell", "0.2",
            "--game-settle", "0.1"]
    game = ["--game", str(_cartridge(tmp_path))]
    code = main(base + ["--to", "60", "--probe", "launch", "--probe", "dblsample", *game])
    out, err = capsys.readouterr()
    assert code == EXIT_OK, err
    payload = json.loads(out)
    assert payload["probes"] == ["launch", "dblsample"]
    assert payload["edges"]["down"]["first_fail"] < 105 <= payload["edges"]["down"]["clean_to"]
    assert payload["probe_info"]["launch"]["file"] == "lander.crt"
    assert main(base + ["--probe", "launch", "--probe", "dblsample"]) == EXIT_USAGE
    assert "needs --game" in _error_json(capsys.readouterr().err)["error"]
    assert main(base + ["--probe", "launch", *game]) == EXIT_USAGE
    assert "judges nothing" in _error_json(capsys.readouterr().err)["error"]
