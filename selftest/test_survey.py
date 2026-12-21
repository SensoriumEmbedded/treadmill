"""treadmill survey: the steps it plans for each kind of machine, the run
of them with a wedge and its recovery, G2's hold handed from one step to
the next, and the drift a second survey finds; then the command itself
against the fake board."""

import json
import shlex
from pathlib import Path
from types import SimpleNamespace

import pytest

from selftest.test_plugin import lab  # noqa: F401  (the fake station and environment)
from treadmill import margins
from treadmill import survey as sv
from treadmill.cli import EXIT_OK, build_parser, main
from treadmill.errors import EXIT_FAILED, EXIT_NO_STATION, EXIT_USAGE

TR_PLUS = {"serial", "screen", "dma", "screen_dma", "reset_sense", "keys_kernal"}
KINDS = {   # caps as the station check probes them, and the station file behind them
    "c64-pal": (TR_PLUS | {"video", "power"}, {}),
    "c64-ntsc": (TR_PLUS | {"video", "power"}, {}),
    "c128": (TR_PLUS | {"video", "power", "c128"}, {}),
    "kawari": (TR_PLUS | {"video", "power", "keys_hw", "region_switch"}, {"kawari": "NTSC"}),
    "c64u": (TR_PLUS | {"power", "c64u", "u64_api", "region_switch"}, {"c64u": True}),
    "plain-tr": ({"serial", "screen", "video", "power"}, {}),
}


def station(kind: str, file_caps: set[str] | None = None, region: str = "NTSC"):
    probed, how = KINDS[kind]
    file_caps = set(file_caps or ()) | ({"region_switch"} if how.get("c64u") else set())
    keyboard = SimpleNamespace(kawari_open=how["kawari"]) if "kawari" in how else None
    machine = SimpleNamespace(id="1", model="C128" if kind == "c128" else "C64U" if how.get("c64u") else "C64",
                              has_kawari="kawari" in how, region=region)
    return SimpleNamespace(id=f"st-{kind}", caps=frozenset(file_caps), keyboard=keyboard, machine=machine,
                           port_setup="direct", port_setup_from="station file")


@pytest.mark.parametrize("kind", sorted(KINDS))
@pytest.mark.parametrize("set_name", ["all", "six"])
def test_each_kind_gets_the_steps_its_caps_allow_and_every_step_parses(kind, set_name):
    caps = KINDS[kind][0]
    survey = sv.plan(station(kind), "ref=main", caps=caps, set_name=set_name)
    names = [s.name for s in survey.steps]
    parser = build_parser()
    for step in survey.steps:
        args = parser.parse_args(step.argv)               # a typo in a step fails here, not overnight
        assert args.func.__name__ == f"cmd_{step.argv[0]}"
    switching = kind in ("kawari", "c64u")
    assert survey.standards == (["PAL", "NTSC"] if switching else [None])
    warm = [s for s in survey.steps if s.kind in ("run", "sweep") and not s.cold and s.name != "soak"]
    if switching:
        assert {s.name.split("-")[0] for s in warm} == {"pal", "ntsc"}
        assert all(s.argv[s.argv.index("--region") + 1] == s.name.split("-")[0].upper() for s in warm)
    else:
        assert not any("--region" in s.argv for s in survey.steps)
    assert names[-1] == "power-off" and names[-2] == "margins-csv" and names[-3] == "soak"
    soak = survey.steps[-3]
    assert "--define" not in soak.argv and "--power-check" in soak.argv, "the release build, after a power cycle"
    assert all("--define" in s.argv for s in warm), "the sweeps run the debug build"
    dropped = {d["step"] for d in survey.dropped}
    if kind == "plain-tr":
        assert {"jobs-r", "s-menu-dma", "a-ff00", "v-viccol", "i-viccol"} <= dropped
        assert not any("jobs" in n or "viccol" in n for n in names)
    else:
        assert any(n.endswith("v-viccol") for n in names) and any(n.endswith("i-viccol") for n in names), \
            "the VIC knobs by the collision registers wherever the counters can be read by DMA"
    if kind == "c64u":
        assert {"ship-r", "v-vicrom", "hold"} <= dropped, "no capture on the Ultimate's station"
        assert any(n.endswith("min-r") for n in names), "MinimalBoot by readmem on a C64U"
    assert any(n.endswith("a-krread") for n in names) == (kind == "c128")
    assert any(n.endswith("cpu-rest") for n in names) == (set_name == "all")
    cold = [s for s in survey.steps if s.cold]
    assert all("--cold" in s.argv for s in cold) and all(s.name.startswith("cold-") for s in cold)
    if kind != "plain-tr" and kind != "c64u":
        assert {s.name for s in cold} == {"cold-jobs-r", "cold-ship-r"}


def test_a_step_relative_to_the_default_and_the_menu_by_dma():
    survey = sv.plan(station("c64-pal"), "ref=main", caps=KINDS["c64-pal"][0], set_name="six")
    by = {s.name: s for s in survey.steps}
    assert by["s-menu-dma"].argv[:7] == ["sweep", "s", "--values", "d,d-120,0", "--repeat", "4", "--probe"]
    assert by["s-menu-dma"].argv.count("--repeat") == 1
    assert survey.holds == {"jobs-p": "jobs-r", "ship-p": "ship-r"}
    assert "--past-cap" in by["hold"].argv
    with pytest.raises(ValueError, match="no survey step nope"):
        sv.plan(station("c64-pal"), "ref=main", caps=KINDS["c64-pal"][0], only=["nope"])


class Bench:
    """A runner standing in for ``python -m treadmill``: each sweep or run
    leaves a margin record in its own run folder, as the real ones do."""

    def __init__(self, root: Path, kind: str, *, edges=None, wedge=(), refuse=(), lost=(), skips=(),
                 recover_ok=True, build="aaaa1111", caps=None, standard=None):
        self.root, self.kind, self.wedge, self.recover_ok, self.build = root, kind, set(wedge), recover_ok, build
        self.refuse, self.lost, self.skips = set(refuse), set(lost), set(skips)
        self.caps, self.standard = caps, standard
        self.edges = edges or {}
        self.calls: list[list[str]] = []
        self.n = 0

    def __call__(self, step, out: Path, err: Path) -> int:
        argv = step.argv
        self.calls.append(list(argv))
        err.write_text("", encoding="utf-8")
        if argv[0] == "screen":
            answers = step.name == "station-check" or self.recover_ok
            caps = sorted(self.caps if self.caps is not None else KINDS[self.kind][0]) if answers else []
            out.write_text(json.dumps({"screen": [], "station": {"caps": caps, "keyboard": {"open": True},
                                                                 "standard": self.standard}}), encoding="utf-8")
            return EXIT_OK if step.name == "station-check" or self.recover_ok else EXIT_NO_STATION
        if argv[0] in ("power", "margins"):
            out.write_text("{}\n", encoding="utf-8")
            return EXIT_OK
        if step.name in self.wedge:
            self.wedge.discard(step.name)
            err.write_text("... the menu was not ready after 60 s\n", encoding="utf-8")
            out.write_text(json.dumps({"error": "the menu was not ready"}), encoding="utf-8")
            return EXIT_FAILED
        if step.name in self.refuse:
            out.write_text(json.dumps({"error": "the flashed build lacks Dbg_SerTimChg"}), encoding="utf-8")
            return EXIT_USAGE
        if step.name in self.lost:                          # a cause a power cycle does not cure
            out.write_text(json.dumps({"error": "the C64 Ultimate's settings differ"}), encoding="utf-8")
            return EXIT_NO_STATION
        if step.name in self.skips:
            out.write_text(json.dumps({"summary": {"skipped": 2}, "run_dir": None, "tests": [
                {"nodeid": "t[a]", "outcome": "skipped", "message": "needs video"},
                {"nodeid": "t[b]", "outcome": "skipped", "message": "needs video"}]}), encoding="utf-8")
            return EXIT_OK
        self.n += 1
        run_dir = self.root / "reports" / f"run{self.n:03d}"
        folder = run_dir / step.name
        record = self.record(step)
        margins.write(folder, record)
        out.write_text("flashed\n" + json.dumps({**record, "run_dir": str(run_dir), "folder": str(folder)}),
                       encoding="utf-8")
        return EXIT_OK

    def record(self, step) -> dict:
        argv = step.argv
        knob = argv[1] if argv[0] == "sweep" else "m"
        probes = [argv[i + 1] for i, a in enumerate(argv) if a == "--probe"] or ["idread"]
        held = {}
        if "--set" in argv:
            name, _, value = argv[argv.index("--set") + 1].partition("=")
            held[name] = int(value)
        region = argv[argv.index("--region") + 1] if "--region" in argv else "PAL"
        down, up = self.edges.get((step.name, "down"), 60), self.edges.get((step.name, "up"), 250)
        return {"schema": margins.SCHEMA, "when": f"2026-12-04T{self.n // 60:02d}:{self.n % 60:02d}:00+00:00",
                "station": f"st-{self.kind}", "knob": {"name": f"knob-{knob}", "unit": "ns"}, "probes": probes,
                "firmware": {"image": "minimal" if "minimal" in argv else "main", "commit": self.build},
                "standard": region, "set": held, "spec": {"fine": 2},
                "warm_up": {"how": "cold" if step.cold else "stated"},
                "edges": {"down": {"clean_to": down, "first_fail": down - 4},
                          "up": {"clean_to": up, "first_fail": up + 4}}}


def _run(tmp_path, bench, kind="c64-pal", set_name="six", name="survey-20261204-010000", st=None, **plan_kw):
    st = st or station(kind)
    folder = tmp_path / "reports" / f"{name}-{st.id}"
    code = sv.run(st, lambda caps: sv.plan(st, "ref=main", caps=caps, set_name=set_name,
                                           reports=str(tmp_path / "reports"), **plan_kw),
                  folder, reports=str(tmp_path / "reports"), runner=bench, log=lambda m: None,
                  loader_open=lambda: False)
    return code, json.loads((folder / sv.RECORD).read_text(encoding="utf-8")), folder


def test_a_survey_runs_its_steps_holds_from_the_step_before_and_recovers_a_wedge(tmp_path):
    bench = Bench(tmp_path, "c64-pal", edges={("jobs-r", "down"): 70}, wedge={"s-idread"})
    code, rec, folder = _run(tmp_path, bench)
    assert code == EXIT_FAILED, "the wedged step failed; the survey went on"
    steps = {s["name"]: s for s in rec["steps"]}
    jobs_p = next(c for c in bench.calls if c[:2] == ["sweep", "p"] and "regread-jobs" in c)
    assert jobs_p[jobs_p.index("--set") + 1] == "nS_RWnReady=72", "G2: jobs-r's lowest clean value plus fine"
    assert jobs_p[jobs_p.index("--set-rule") + 1] == "G2", "and its record says so"
    assert steps["s-idread"]["status"] == "failed" and "recovered" in steps["s-idread"]["note"]
    assert [r["name"] for r in rec["recoveries"]] == ["s-idread-recover-cycle", "s-idread-recover-check"]
    assert steps["s-reuloop"]["status"] == "ok" and steps["power-off"]["status"] == "ok"
    assert rec["survey"]["probed"]["caps"] and rec["previous"] is None and rec["drift"] == []
    assert len(rec["records"]) == len([s for s in rec["steps"] if s["status"] == "ok" and s["kind"] in
                                       ("run", "sweep")])
    assert rec["station_check"]["status"] == "ok"


def test_a_second_survey_lists_the_edges_that_moved(tmp_path):
    _run(tmp_path, Bench(tmp_path, "c64-pal"), name="survey-20261204-010000")
    later = Bench(tmp_path, "c64-pal", edges={("s-idread", "down"): 40, ("v-vicrom", "up"): 256})
    later.n = 500                                           # its records are newer
    code, rec, _ = _run(tmp_path, later, name="survey-20261205-010000")
    assert code == EXIT_OK and rec["previous"].endswith("survey-20261204-010000-st-c64-pal")
    moved = {(d["knob"], d["way"]): d for d in rec["drift"]}
    assert set(moved) == {("knob-s", "down")}, "6 ns up is inside max(2 x fine, 10)"
    d = moved[("knob-s", "down")]
    assert (d["was"], d["now"], d["direction"], d["kind"]) == (60, 40, "out", "same build")
    other = Bench(tmp_path, "c64-pal", edges={("s-idread", "down"): 80}, build="bbbb2222")
    other.n = 900
    _, rec, _ = _run(tmp_path, other, name="survey-20261206-010000")
    d = next(d for d in rec["drift"] if d["knob"] == "knob-s")
    assert (d["was"], d["now"], d["direction"], d["kind"]) == (40, 80, "in", "another build")


def test_a_refused_step_fails_the_survey_and_the_rest_run(tmp_path):
    """The survey plans only what the station can run, so a refusal is a fault."""
    code, rec, _ = _run(tmp_path, Bench(tmp_path, "c64-pal", refuse={"s-menu-dma"}))
    steps = {s["name"]: s for s in rec["steps"]}
    assert code == EXIT_FAILED and steps["s-menu-dma"]["status"] == "refused"
    assert steps["v-vicrom"]["status"] == "ok" and rec["recoveries"] == []


def test_a_failed_recovery_stops_the_survey_with_the_mains_as_they_are(tmp_path):
    bench = Bench(tmp_path, "c64-pal", wedge={"jobs-p"}, recover_ok=False)
    code, rec, _ = _run(tmp_path, bench)
    steps = {s["name"]: s for s in rec["steps"]}
    assert code == EXIT_NO_STATION
    assert steps["p-up-menu"]["status"] == "skipped" and steps["power-off"]["status"] == "skipped"
    assert steps["margins-csv"]["status"] == "ok", "the records so far still go to the CSV"
    assert not any(c[0] == "power" and "off" in c for c in bench.calls)


def test_a_station_that_cannot_switch_its_standard_now_runs_nothing(tmp_path):
    bench = Bench(tmp_path, "kawari")
    KINDS["kawari-off"] = (KINDS["kawari"][0] - {"region_switch"}, KINDS["kawari"][1])
    try:
        bench.kind = "kawari-off"
        st = station("kawari-off")
        folder = tmp_path / "reports" / f"survey-x-{st.id}"
        code = sv.run(st, lambda caps: sv.plan(st, "ref=main", caps=caps, set_name="six"), folder,
                      reports=str(tmp_path / "reports"), runner=bench, log=lambda m: None)
    finally:
        del KINDS["kawari-off"]
    rec = json.loads((folder / sv.RECORD).read_text(encoding="utf-8"))
    assert code == EXIT_NO_STATION and all(s["status"] == "skipped" for s in rec["steps"])
    assert "cannot switch its standard" in rec["steps"][0]["note"]
    assert [c[0] for c in bench.calls] == ["screen"]


def test_each_step_needs_what_its_tests_need_and_asks_for_the_tolerant_ones():
    c64u = sv.plan(station("c64u"), "ref=main", caps=KINDS["c64u"][0])
    dropped = {d["step"]: d["missing"] for d in c64u.dropped}
    assert dropped["kernal"] == ["video"] and dropped["min-rest"] == ["video"], "both read by video"
    runs = [s for s in c64u.steps if s.kind == "run"]
    assert "pal-cpu-rest" in {s.name for s in runs}
    assert all(("--include-tolerant" in s.argv) == (s.name != "soak") for s in runs), "a C64U skips them otherwise"
    c128 = sv.plan(station("c128"), "ref=main", caps=KINDS["c128"][0] - {"video"})
    assert {"a-krread", "kernal"} <= {d["step"] for d in c128.dropped}, "krread counts by video"


def test_only_names_steps_without_their_prefix_and_a_held_step_with_its_source():
    st, caps = station("kawari"), KINDS["kawari"][0]
    with pytest.raises(ValueError, match="without the cold-, pal- or ntsc- the dry run puts before them: pal-jobs-r"):
        sv.plan(st, "ref=main", caps=caps, only=["pal-jobs-r"])
    with pytest.raises(ValueError, match="jobs-p holds nS_RWnReady from jobs-r: name both"):
        sv.plan(st, "ref=main", caps=caps, only=["jobs-p"])
    survey = sv.plan(st, "ref=main", caps=caps, only=["jobs-p", "jobs-r"], allow_dirty=True)
    assert survey.holds == {"pal-jobs-p": "pal-jobs-r", "ntsc-jobs-p": "ntsc-jobs-r"}
    parser = build_parser()
    steps = [s for s in survey.steps if s.kind in ("run", "sweep")]
    assert steps and all(parser.parse_args(s.argv).allow_dirty for s in steps)


def test_a_hold_comes_only_from_a_value_found_clean():
    assert sv.hold_for({"edges": {"down": {"clean_to": 70, "first_fail": 66}}}) == (72, "was clean down to 70")
    assert sv.hold_for({"edges": {"down": {"clean_to": 0, "first_fail": None}}}) == (0, "found no lower edge")
    value, why = sv.hold_for({"edges": {"down": {"clean_to": 15, "first_fail": None}}})
    assert (value, why) == (17, "was clean down to 15, where its walk stopped"), "nothing below the stop was measured"
    value, why = sv.hold_for({"edges": {"down": {"clean_to": None, "first_fail": 143}}})
    assert value is None and "failed at 143" in why, "the default failed: no clean value to hold above"
    assert sv.hold_for({"error": "x"}) == (None, "it left no record")


def test_a_capability_the_station_file_gives_and_the_check_did_not_find_fails_the_survey(tmp_path):
    st = station("c64-pal", file_caps={"video", "power"})
    bench = Bench(tmp_path, "c64-pal", caps=KINDS["c64-pal"][0] - {"video", "power"})
    code, rec, _ = _run(tmp_path, bench, st=st, cold=False)
    lost = {d["step"]: d["lost"] for d in rec["survey"]["dropped"] if d.get("lost")}
    assert code == EXIT_FAILED
    assert lost["ship-r"] == ["video"] and lost["hold"] == ["video", "power"] and lost["power-off"] == ["power"]
    assert all(s["status"] == "ok" for s in rec["steps"]), "what it could run ran"
    assert not any(c[0] == "power" for c in bench.calls)


def test_a_cause_a_power_cycle_does_not_cure_stops_the_survey_after_one_cycle(tmp_path):
    bench = Bench(tmp_path, "c64-pal", lost={"jobs-r", "ship-r", "jobs-p", "p-up-menu"})
    code, rec, _ = _run(tmp_path, bench, cold=False)
    steps = {s["name"]: s for s in rec["steps"]}
    assert code == EXIT_NO_STATION
    assert [c for c in bench.calls if c[0] == "power"] == [["power", "--station", "st-c64-pal", "cycle", "--json"]]
    assert "recovered" in steps["jobs-r"]["note"] and "does not cure it" in steps["ship-r"]["note"]
    assert steps["jobs-p"]["status"] == "skipped" and steps["power-off"]["status"] == "skipped"


def test_a_run_step_whose_tests_were_all_skipped_fails(tmp_path):
    code, rec, _ = _run(tmp_path, Bench(tmp_path, "c64-pal", skips={"cpu-rest"}), set_name="all")
    steps = {s["name"]: s for s in rec["steps"]}
    assert code == EXIT_FAILED and steps["cpu-rest"]["status"] == "failed"
    assert steps["cpu-rest"]["note"] == "every test was skipped (needs video)"
    assert steps["dma"]["status"] == "ok"


def test_a_standard_the_c64_already_runs_needs_no_switch(tmp_path):
    st = station("c64-pal", region="PAL")
    code, rec, _ = _run(tmp_path, Bench(tmp_path, "c64-pal", standard="PAL"), st=st, standards=["PAL"])
    assert code == EXIT_OK and all("--region" in s["argv"] for s in rec["steps"] if s["kind"] == "sweep")
    code, rec, _ = _run(tmp_path, Bench(tmp_path, "c64-pal", standard="NTSC"), st=st, standards=["PAL"],
                        name="survey-20261204-020000")
    assert code == EXIT_USAGE, "a station that never switches: the request's fault"
    assert "the C64 runs NTSC" in rec["steps"][0]["note"]


def _edge(clean, fail=None):
    return {"clean_to": clean, "first_fail": fail}


def _rec(down, up=None, *, build="aaaa1111", mode="search", step=4, values=None):
    return {"station": "s", "knob": {"name": "nS_PLAprop"}, "probes": ["idread"],
            "firmware": {"image": "main", "commit": build}, "standard": "PAL", "set": {}, "mode": mode,
            "spec": {"fine": 2, "step": step, "values": values}, "warm_up": {"how": "stated"},
            "edges": {"down": down, "up": up or _edge(330)}}


def test_drift_compares_a_failure_with_a_value_the_other_survey_found_clean():
    limits = _rec(_edge(30), _edge(330))
    assert sv.drift([_rec(_edge(58), _edge(358), build="bbbb2222")], [limits]) == [], \
        "two sides that found no edge: their ranges moved with the default"
    [d] = sv.drift([_rec(_edge(104, 100))], [limits])
    assert (d["way"], d["moved"], d["direction"], d["no_edge"]) == ("down", 74, "in", "was")
    assert "at least 74 ns in" in sv.drift_lines([d])[0]
    [d] = sv.drift([_rec(_edge(80))], [_rec(_edge(104, 100))])
    assert (d["moved"], d["direction"], d["no_edge"]) == (-24, "out", "now")
    assert sv.drift([_rec(_edge(110))], [_rec(_edge(104, 100))]) == [], "it never tried where it failed before"


def test_drift_needs_more_than_a_scan_step_or_a_values_gap():
    then, now = _rec(_edge(60, 40), mode="scan", step=20), _rec(_edge(80, 60), mode="scan", step=20)
    assert sv.drift([now], [then]) == [], "one step of a scan by 20"
    [d] = sv.drift([_rec(_edge(80, 76), mode="scan")], [_rec(_edge(60, 56), mode="scan")])
    assert d["moved"] == 20, "by 4, 20 is five steps"
    assert sv.grain(_rec(_edge(101, 0), mode="scan", values=[221, 101, 0])) == 120
    assert sv.grain(_rec(_edge(101, 99))) == 0


def test_the_dry_run_and_the_command_against_the_fake_board(lab: Path, capsys):  # noqa: F811
    reports = str(lab / "reports")
    assert main(["survey", "--station", "s1", "--fw", "ref=main", "--assume-warm", "--dry-run", "--json",
                 "--reports", reports]) == EXIT_OK
    out = json.loads(capsys.readouterr().out)
    assert out["preflight"]["set"] == "all" and out["steps"][0][0] == "sweep"
    assert main(["survey", "--station", "s1", "--fw", "hex=x.hex", "--assume-warm", "--json"]) == 2
    assert "ref=<git ref>" in json.loads(capsys.readouterr().err)["error"]
    code = main(["survey", "--station", "s1", "--fw", "ref=main", "--assume-warm", "--only", "s-menu-dma",
                 "--no-cold", "--leave-on", "--json", "--reports", reports, "--port-setup", "X-Pander 3, slot 1"])
    payload = json.loads(capsys.readouterr().out)
    steps = {s["name"]: s for s in payload["steps"]}
    assert code == EXIT_OK, (payload, [(n, shlex.join(s["argv"])) for n, s in steps.items()])
    assert steps["s-menu-dma"]["status"] == "ok" and payload["station_check"]["status"] == "ok"
    record = json.loads(Path(payload["records"][0]).read_text(encoding="utf-8"))
    default = record["default"]
    assert [p["value"] for p in record["points"]] == [default, default - 120, 0], "d counted from the board's td"
    assert record["probes"] == ["menu-dma"] and record["spec"]["repeat"] == 4
    given = ("X-Pander 3, slot 1", "run")           # in survey.json and in the record its own sweep step left
    assert (payload["preflight"]["port_setup"], payload["preflight"]["port_setup_from"]) == given
    assert (record["port_setup"], record["port_setup_from"]) == given


def test_the_survey_leaves_mains_that_are_off_to_its_station_check(lab: Path, monkeypatch, capsys):  # noqa: F811
    """Switched on here, the TR+ was opened at once by the station check, in
    MinimalBoot, which then starts the main image with its USB gone: "the
    connection to the board closed", exit 4, nothing run (the Kawari C64,
    registry 002b, 2026-12-13). The station check's open switches a latched
    channel on and rides that hand-over, so the survey leaves the mains to it."""
    from treadmill import cli
    from treadmill import warmup
    switched, ran = [], []
    monkeypatch.setattr(warmup, "relay_is_off", lambda station: True)
    monkeypatch.setattr(warmup, "switch_on", switched.append)
    monkeypatch.setattr(cli, "_resolve_ref", lambda station, ref: "0123456789")
    monkeypatch.setattr(sv, "folder_for", lambda reports, station: lab / "survey")

    def run(station, make, folder, **kw):
        ran.append((kw["warmup"].how, list(switched)))
        folder.mkdir(parents=True, exist_ok=True)
        (folder / sv.RECORD).write_text(json.dumps({"steps": []}), encoding="utf-8")
        return EXIT_OK
    monkeypatch.setattr(sv, "run", run)
    assert main(["survey", "--station", "s1", "--fw", "ref=main", "--json"]) == EXIT_OK
    assert ran == [(warmup.RELAY, [])] and switched == [], "the survey switched the mains on before its station check"
    assert "the station check switches the mains on" in capsys.readouterr().err
