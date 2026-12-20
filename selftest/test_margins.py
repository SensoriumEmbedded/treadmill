"""Margin records without hardware: floors per direction, the shrink check
against an earlier build, the floors a station's runs suggest, the table and
the CSV, PR #99's runs imported, the map and its Mermaid export."""

import json
from pathlib import Path

import pytest

from treadmill import margins
from treadmill.margins import Floor


def _record(station="s1", knob="nS_PLAprop", commit="aaa", when="2026-11-19T10:00:00+00:00", down=(140, 139),
            up=(200, 205), probes=("idread",), step=10, fine=5, default=150, drifting=False) -> dict:
    def edge(way, ends):
        if ends is None:
            return None
        return {"way": way, "clean_to": ends[0], "first_fail": ends[1], "drifting": drifting}
    return {"schema": 1, "when": when, "station": station, "board": "tr-plus",
            "machine": {"id": "C64-14", "model": "C64", "standard": "NTSC", "c128": False},
            "firmware": {"commit": commit, "dirty": False, "version": "TeensyROM+ v0.9", "image": "main"},
            "knob": {"name": knob, "letter": "p", "unit": "ns"}, "mode": "both", "passes": 1,
            "probes": list(probes), "default": default, "spec": {"step": step, "fine": fine},
            "edges": {"down": edge("down", down), "up": edge("up", up)}}


def test_a_record_keeps_the_rule_that_chose_its_set_knobs():
    body = {"knob": {"name": "nS_PLAprop"}, "set": {"nS_RWnReady": 72}}
    assert margins.build(body, {}, set_rule=margins.G2)["set_rule"] == "G2"
    assert "set_rule" not in margins.build(body, {}), "none where no rule chose them"


def test_floor_checks_each_way():
    r = _record()
    assert margins.floor_problems(r, Floor(up=200, down=140)) == []
    problems = margins.floor_problems(r, Floor(up=210, down=135))
    assert len(problems) == 2 and "floor is 135" in problems[0] and "up: clean only to 200" in problems[1]
    assert margins.floor_problems(r, None) == [] and margins.floor_problems(r, Floor(up=180)) == []
    cold = {**r, "warm_up": {"powered_since": "2026-11-19T09:55", "how": "cold"}}
    assert margins.floor_problems(cold, Floor(up=210, down=135)) == [], "a cold pass is held to no floor"


def test_a_side_clean_to_a_limit_short_of_the_floor_is_held_to_none():
    """test_vic_margin walks nS_VICDHold to its cap, 370, which is its
    default, while the up floor comes from the game walk past the cap: the
    capped side found no edge, so it is short of nothing."""
    r = _record(knob="nS_VICDHold", default=370, down=(250, None), up=(370, None))
    r["edges"]["down"]["limit"], r["edges"]["up"]["limit"] = 250, 370
    assert margins.floor_problems(r, Floor(up=452, down=260)) == []
    assert margins.floor_problems(r, Floor(down=240)) == [], "nor a lower limit short of a down floor"
    failed = _record(knob="nS_VICDHold", default=370, up=(380, 382))
    assert "up: clean only to 380" in margins.floor_problems(failed, Floor(up=452))[0], "an edge short of it fails"


def test_a_shrink_against_another_build_is_a_warning():
    old = _record(commit="old", when="2026-11-18T10:00:00+00:00", up=(230, 235), down=(140, 139))
    same_build = _record(commit="new", when="2026-11-18T11:00:00+00:00", up=(260, 265))
    other_probe = _record(commit="old2", when="2026-11-18T12:00:00+00:00", up=(260, 265), probes=("menu",))
    now = _record(commit="new", up=(205, 210), down=(141, 140))
    warnings = margins.shrinks(now, [old, same_build, other_probe])
    assert warnings == [f"nS_PLAprop up: clean to 205, 25 ns inside 230 on old ({old['when']})"]
    assert margins.shrinks(_record(commit="new", up=(225, 230)), [old]) == [], "5 ns is inside the 10 ns grain"
    assert margins.shrinks(now, []) == []
    multi_io = {**_record(commit="new", up=(205, 210)), "multi_io": {"TDrive": "KERNAL", "REU": "On"}}
    assert margins.shrinks(multi_io, [old]) == [], "a sweep under a Multi IO set is held to its own set's only"
    assert margins.suggest([old, multi_io], "s1") == margins.suggest([old], "s1"), "and sets no floor"


def test_suggest_takes_a_step_inside_the_worst_edge_and_never_past_the_default():
    rs = [_record(up=(230, 235), down=(140, 139)), _record(up=(210, 215), down=(135, 134)),
          _record(knob="nS_DataHold", up=(155, 160), down=None, default=150), _record(station="s2", up=(100, 101)),
          _record(up=(160, 165), probes=("idread-usbload",))]                # under load: not a floor's
    floors = margins.suggest(rs, "s1")
    assert floors == {"nS_DataHold": Floor(up=150, down=None), "nS_PLAprop": Floor(up=200, down=150)}
    toml = margins.floors_toml(floors)
    assert toml == "[margins]\nnS_DataHold = { up = 150 }\nnS_PLAprop = { up = 200, down = 150 }\n"


def test_a_record_with_another_knob_set_stands_apart():
    """A sweep of nS_PLAprop with nS_RWnReady set low is no floor's and is
    compared only with records that set the same."""
    from treadmill.report import margin_map
    plain = _record(commit="old", when="2026-11-18T10:00:00+00:00", down=(140, 139))
    low_r = {**_record(commit="new", down=(110, 109), up=(160, 165)), "set": {"nS_RWnReady": 60}}
    assert margins.shrinks(low_r, [plain]) == [] and margins.shrinks(plain, [low_r]) == []
    assert margins.suggest([plain, low_r], "s1") == {"nS_PLAprop": Floor(up=190, down=150)}
    assert [row["set"] for row in margins.rows([plain, low_r])] == ["", "nS_RWnReady=60"]
    assert margin_map.label(low_r).endswith("idread, nS_RWnReady 60, new")
    assert len(margin_map._latest([plain, low_r])["C64 C64-14 NTSC, tr-plus"]) == 2


def test_a_cold_pass_stands_apart_from_the_warm_records(tmp_path: Path, capsys):
    """A cold pass's records are compared only with cold ones, offer no floor
    and draw in no chart; the table and the CSV keep them, marked."""
    from treadmill.cli import EXIT_OK, main

    def rec(commit, when, up, how, down=(140, 139)):
        return {**_record(commit=commit, when=f"2026-11-{when}T10:00:00+00:00", up=up, down=down),
                "warm_up": {"powered_since": f"2026-11-{when}T09:50", "how": how}}
    older_cold = rec("older", 16, (200, 205), "cold")
    warm = rec("old", 17, (230, 235), "stated")
    cold = rec("new", 19, (170, 175), "cold", down=(120, 119))
    newer_warm = rec("newer", 20, (180, 185), "stated")
    assert margins.cold(cold) and not margins.cold(warm) and not margins.cold(_record())
    assert margins.shrinks(cold, [older_cold, warm]) == [
        f"nS_PLAprop up: clean to 170, 30 ns inside 200 on older ({older_cold['when']})"], "cold with cold"
    assert margins.shrinks(newer_warm, [older_cold]) == [], "a warm edge is not held to a cold one"
    assert margins.shrinks(newer_warm, [warm]) != [], "but is to a warm one"
    assert margins.suggest([older_cold, warm, cold], "s1") == margins.suggest([warm], "s1") == {
        "nS_PLAprop": Floor(up=220, down=150)}, "the cold windows, narrower, move no floor"
    assert [row["warm_up"] for row in margins.rows([warm, cold, _record()])] == ["stated", "cold", None]
    margins.write(tmp_path / "w" / "t", warm)
    margins.write(tmp_path / "c" / "t", cold)
    assert main(["margins", "map", "--reports", str(tmp_path), "--mermaid"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "140-230" in out and "120-170" not in out, "the warm window only"
    assert main(["margins", "csv", "--reports", str(tmp_path)]) == EXIT_OK
    assert ",cold," in capsys.readouterr().out


def test_a_cold_pass_s_sweep_that_started_after_the_warm_up_is_warm():
    from datetime import datetime, timedelta
    said = {"powered_since": "2026-11-19T09:50", "how": "cold"}
    ends = datetime.now() - timedelta(minutes=5)
    at = {"cold_until": ends.isoformat(timespec="seconds")}
    early = margins.build({"seconds": 600}, {"warm_up": {**said, **at}})
    late = margins.build({"seconds": 120}, {"warm_up": {**said, **at}})
    assert early["warm_up"]["how"] == "cold", "started ten minutes ago, before the warm-up ended"
    assert late["warm_up"] == {**said, **at, "how": "stated"}, "started two minutes ago: a warm machine"
    assert margins.build({"seconds": 120}, {"warm_up": said})["warm_up"] == said, "no end known: as given"


def test_records_round_trip_and_tabulate(tmp_path: Path):
    margins.write(tmp_path / "run1" / "t1", _record(when="2026-11-19T10:00:00+00:00"))
    margins.write(tmp_path / "run2" / "t1", _record(commit="bbb", when="2026-11-18T10:00:00+00:00", drifting=True))
    (tmp_path / "run3").mkdir()
    (tmp_path / "run3" / "margins.json").write_text(json.dumps({"schema": 99}), encoding="utf-8")
    (tmp_path / "run4").mkdir()
    (tmp_path / "run4" / "margins.json").write_text("not json", encoding="utf-8")
    loaded = margins.load(tmp_path)
    assert [margins.build_id(r) for r in loaded] == ["bbb", "aaa"], "oldest first; other schemas and junk skipped"
    text = margins.table(loaded)
    assert text.splitlines()[0].split()[:3] == ["station", "machine", "standard"]
    assert "drifting" in text and "down,up" in text
    lines = margins.to_csv(loaded).splitlines()
    assert lines[0].startswith("when,station") and len(lines) == 3
    assert margins.table([]) == "no margin records"


PR99_TEXT = """defaults {'e': 430, 'w': 424, 'y': 404} sums [854, 834] baseline noise {'pairs': 10, 'median': 0, 'max': 5}
z   {'e': 380, 'w': 474, 'y': 454, 'bad': 0, 'bytes': 1000, 'prefill_bad': 0, 'noise': {'pairs': 9, 'median': 9, 'max': 300000}}
z   {'e': 400, 'w': 454, 'y': 434, 'bad': 0, 'bytes': 1000, 'prefill_bad': 0, 'noise': {'pairs': 9, 'median': 9, 'max': 3000}}
z   {'e': 430, 'w': 424, 'y': 404, 'bad': 0, 'bytes': 1000, 'prefill_bad': 0, 'noise': {'pairs': 9, 'median': 9, 'max': 3500}}
z   {'e': 460, 'w': 394, 'y': 374, 'bad': 0, 'bytes': 1000, 'prefill_bad': 0, 'noise': {'pairs': 9, 'median': 9, 'max': 3000}}
z   {'e': 480, 'w': 374, 'y': 354, 'bad': 12, 'bytes': 1000, 'prefill_bad': 3, 'noise': {'pairs': 9, 'median': 9, 'max': 3200}}
reu {'e': 400, 'rounds': 140, 'bad_pages': 0, 'noise': {'pairs': 9, 'median': 0, 'max': 5}}
reu {'e': 430, 'rounds': 140, 'bad_pages': 0, 'noise': {'pairs': 9, 'median': 0, 'max': 5}}
"""


def _pr99_run(tmp_path: Path) -> Path:
    run = tmp_path / "20261112-134944"
    (run / "exec-2026-11-12-dmasetup-sweep").mkdir(parents=True)
    (run / "exec-2026-11-12-dmasetup-sweep" / "dmasetup-sweep.txt").write_text(PR99_TEXT, encoding="utf-8")
    meta = {"started": "2026-11-12T13:49:44",
            "station": {"id": "st", "machine": "002b", "model": "C64", "tr_kind": "tr-plus"},
            "board": {"image": "main", "version": "TeensyROM+ v0.9-dma.tim*", "tag": "dma.tim", "dirty": True,
                      "machine_line": "C64 NTSC 60"},
            "firmware": {"commit": "44960c417a0494f419efa5100ae13f837a725a0a", "dirty": False,
                         "defines": ["Dbg_SerTimChg", "Dbg_SerDMA"]}}
    (run / "run.json").write_text(json.dumps(meta), encoding="utf-8")
    return run


def test_a_pr99_run_imports_with_its_noise_judged_as_the_probe_judges_it(tmp_path: Path):
    z, reu = margins.import_pr99(_pr99_run(tmp_path))
    assert z["probes"] == ["zpattern", "noise"] and reu["probes"] == ["reuloop", "noise"]
    assert (z["edges"]["down"]["clean_to"], z["edges"]["down"]["first_fail"]) == (400, 380)
    assert z["edges"]["down"]["probes"] == ["noise"], "the picture breaks first; the data stayed clean at 380"
    assert (z["edges"]["up"]["clean_to"], z["edges"]["up"]["first_fail"]) == (460, 480)
    assert z["held"] == {"release": 854, "latch": 834} and z["machine"]["standard"] == "NTSC"
    assert z["probe_info"]["noise"]["baseline"] == 3500 and z["points"][-1]["by_probe"]["zpattern"] == [15, 2000]
    assert margins.build_id(z) == "44960c417a0494f419efa5100ae13f837a725a0a*", "a define-patched build is dirty"
    with pytest.raises(ValueError):
        margins.import_pr99(tmp_path)


def test_the_map_and_the_mermaid_export(tmp_path: Path):
    from treadmill.report import margin_map
    z, reu = margins.import_pr99(_pr99_run(tmp_path))
    grid = {**z, "mode": "grid", "edges": {}, "points": [
        {"pass": 1, "value": e, "failures": int(w > 450), "samples": 1, "hung": False, "held": {"w": w, "y": 834 - e},
         "by_probe": {}, "notes": []} for e in (400, 420) for w in (430, 460)]}
    out = margin_map.render([z, reu, grid], tmp_path / "map.html", {"nS_DMASetup": [414]})
    page = out.read_text(encoding="utf-8")
    assert "nS_DMASetup (ns)" in page and "C64 002b NTSC, tr-plus, zpattern+noise, 44960c41*" in page
    assert "under review: 414" in page and "nS_DMASetup grid" in page and "400 x 460: 1/1 failed" in page
    text = margin_map.mermaid([z, reu], {"nS_DMASetup": [414]})
    assert "dateFormat X" in text and "zpattern+noise 44960c41* 400-460 :400, 460" in text
    assert "under review 414 :milestone, 414, 0s" in text and "section C64 002b NTSC" in text
    assert margin_map.render([], tmp_path / "none.html").read_text(encoding="utf-8").count("No margin records") == 1


def test_the_static_svgs_draw_a_row_per_machine_and_name_no_station_or_registry_id(tmp_path: Path, monkeypatch,
                                                                                   capsys):
    import re
    monkeypatch.setenv("TREADMILL_DATA", str(tmp_path / "data"))       # no station names a row
    from treadmill.cli import EXIT_OK, EXIT_USAGE, main
    from treadmill.report import margin_map

    def rec(commit, default, down, up, machine="C64-14", model="C64", standard="NTSC", station="s1"):
        r = _record(station=station, commit=commit, default=default, down=down, up=up)
        r["machine"] = {"id": machine, "model": model, "standard": standard, "c128": False}
        return r

    rs = [rec("88f5c805aa", 135, (60, None), (200, 205)), rec("d024038fbb", 143, (60, None), (210, 215)),
          rec("88f5c805aa", 135, (60, None), (190, 195), machine="C64-07", station="s2"),
          rec("88f5c805aa", 135, (70, 65), (230, 235), machine="C64C-24", model="C64C", standard="PAL",
              station="s3"),
          {**rec("88f5c805aa", 220, (100, None), (460, 465)), "knob": {"name": "nS_DataSetup", "unit": "ns"}}]
    paths = margin_map.export_svgs(rs, tmp_path / "images", {"nS_PLAprop": [148]},
                                   builds={"88f5c805": "main", "d024038f": "fine wait"},
                                   release={"nS_PLAprop": 150}, bands={"nS_PLAprop": [(150, 162, "old wait")]},
                                   notes={"nS_PLAprop": "where the select read lands"})
    assert [p.name for p in paths] == ["margin-nS_DataSetup.svg", "margin-nS_PLAprop.svg", "margin-key.svg"]
    svg = paths[1].read_text(encoding="utf-8")
    assert svg.startswith('<svg xmlns="http://www.w3.org/2000/svg"') and "<title>" not in svg and "var(--" not in svg
    labels = re.findall(r'<text x="(?:10|0)\.0" y="[\d.]+" fill="#(?:666|222)" font-size="1[12]"'
                        r'(?: font-weight="600")?>([^<]*)</text>', svg)
    assert labels[0] == "where the select read lands", "the note, under the title"
    assert labels[1:] == ["C64 NTSC (1), main", "C64 NTSC (2), main", "C64C PAL, main", "C64 NTSC (2), fine wait",
                      "All machines, main"], "a row per machine and build, then the window one build's share"
    assert not any(s in svg for s in ("C64-14", "C64-07", "s1", "s2", "tr-plus")), "no registry id or station"
    shared = svg[svg.index(">All machines, main<"):]
    assert '<tspan fill="#d03b3b">65 ✕ </tspan>70' in shared, "the shared window: the C64C's edge below"
    assert '190<tspan fill="#d03b3b"> ✕ 195</tspan>' in shared, "and the lowest clean end above"
    assert "where the select read lands" in svg and ">old wait<" in svg and ">release 150<" in svg
    assert 'fill="#B4B2A9" fill-opacity="0.45"' in svg, "the old wait's band"
    assert 'stroke="#2a78d6" stroke-width="2" stroke-dasharray="5 3"' in svg and ">under review 148<" in svg
    assert margin_map.public_labels(rs[:1]) == ["C64 NTSC"], "one row: model and standard alone"
    reports = tmp_path / "reports"
    for i, r in enumerate(rs):
        margins.write(reports / f"run{i}" / "t", r)
    assert main(["margins", "svg", "--reports", str(reports), "--json"]) == EXIT_USAGE
    assert "needs --out" in capsys.readouterr().err
    assert main(["margins", "svg", "--reports", str(reports), "--out", str(tmp_path / "out"), "--knob", "p",
                 "--band", "nS_PLAprop=150", "--json"]) == EXIT_USAGE
    assert "LOW:HIGH" in capsys.readouterr().err
    assert main(["margins", "svg", "--reports", str(reports), "--out", str(tmp_path / "out"), "--knob", "p",
                 "--band", "nS_PLAprop=162:150", "--json"]) == EXIT_USAGE, "high before low"
    capsys.readouterr()
    assert main(["margins", "svg", "--reports", str(reports), "--out", str(tmp_path / "out"), "--knob", "p",
                 "--build", "88f5c805=main", "--mark", "nS_PLAprop=148", "--release", "p=150",
                 "--band", "nS_PLAprop=150:162=old wait", "--note", "p=where the select read lands",
                 "--json"]) == EXIT_OK
    assert [Path(p).name for p in json.loads(capsys.readouterr().out)["svgs"]] == ["margin-nS_PLAprop.svg",
                                                                                 "margin-key.svg"]
    drawn = (tmp_path / "out" / "margin-nS_PLAprop.svg").read_text(encoding="utf-8")
    assert all(s in drawn for s in (">release 150<", ">old wait<", "where the select read lands"))


def test_a_long_label_ends_before_its_row_s_left_end():
    """An SVG has no text metrics, so the label column is sized from the
    labels: the release charts' shared row, "All machines, release, main
    image, nS_RWnReady held", ran past a fixed 250 px into its left end's
    "130 ✕ 134" (2026-12-13). Widths as Chrome measured Segoe UI: 5.95 px a
    character at 12 px semibold, 5.25 at 11 px."""
    import re
    from treadmill.report import margin_map

    def rec(standard, image, down, up, **extra):
        r = _record(station="s24", commit="88f5c805aa", default=178, down=down, up=up)
        r["machine"] = {"id": "24", "model": "C64C", "standard": standard, "c128": False}
        r["firmware"] = {**r["firmware"], "image": image}
        return {**r, **extra}

    held = {"set": {"nS_RWnReady": 105}, "set_rule": margins.G2}
    rs = [rec("PAL", "main", (134, 130), (250, 255), **held), rec("NTSC", "main", (132, 128), (240, 245), **held),
          rec("PAL", "minimal", (135, None), (285, 286))]
    svg = margin_map._window_chart("nS_PLAprop", rs, marks=[], builds={"88f5c805": "release"})
    label = "All machines, release, main image, nS_RWnReady held"
    shared = svg[svg.index(f">{label}<"):]
    x, words = re.search(r'<text x="([\d.]+)" y="[\d.]+" fill="#222" font-size="11" text-anchor="end"[^>]*>(.*?)'
                         r"</text>", shared).groups()
    words = re.sub(r"<[^>]+>", "", words)
    assert words == "130 ✕ 134"
    assert len(label) * 5.95 + 4 < float(x) - len(words) * 5.25, "the label runs into the left end's numbers"


def test_rows_take_the_station_s_public_name_and_builds_go_by_tag_or_commit(tmp_path: Path, monkeypatch, capsys):
    """A row is named by its station file's public_name and the standard,
    else by model and standard; a build that recorded no commit is picked
    and named by its banner tag, and builds given one name draw as one, the
    newer record of a probe set standing."""
    from treadmill.cli import EXIT_OK, main
    from treadmill.report import margin_map

    def rec(station, machine, standard, commit, tag, when, up):
        r = _record(station=station, commit=commit, when=when, up=up)
        r["machine"] = {"id": machine, "model": "C64", "standard": standard, "c128": False}
        r["firmware"] = {**r["firmware"], "tag": tag}
        return r

    cand = rec("rigA-sys24-trplus", "24", "PAL", None, "cand", "2026-12-01T10:00:00+00:00", (250, 255))
    rel = rec("rigA-sys24-trplus", "24", "PAL", "7531e1f0aa", "dma.tim", "2026-12-02T10:00:00+00:00", (240, 245))
    other = rec("rigA-sys14-trplus", "14", "NTSC", "7531e1f0aa", "dma.tim", "2026-12-02T11:00:00+00:00", (210, 215))
    unnamed = rec("rigA-sys7-tr", "7", "NTSC", "7531e1f0aa", "dma.tim", "2026-12-02T12:00:00+00:00", (220, 225))
    names = {"rigA-sys24-trplus": "#24 C64C", "rigA-sys14-trplus": "#14 C64"}
    one = {"cand": "release", "7531e1f0": "release"}
    rows = margin_map._machine_rows([cand, rel, other, unnamed], one, names)
    assert [row["name"] for row in rows] == ["#14 C64, NTSC, release", "C64 NTSC, release", "#24 C64C, PAL, release",
                                             "All machines, release"], "one build, a row per machine"
    assert rows[2]["up"]["clean"] == 240, "the newer record stands"
    assert [row["name"] for row in margin_map._machine_rows([cand, rel], {}, names)] == [
        "#24 C64C, PAL, v0.9", "#24 C64C, PAL, 7531e1f0"], "unnamed builds stay apart"

    data, reports = tmp_path / "data", tmp_path / "reports"
    (data / "stations").mkdir(parents=True)
    (data / "stations" / "rigA-sys24-trplus.toml").write_text('public_name = "#24 C64C"\n', encoding="utf-8")
    monkeypatch.setenv("TREADMILL_DATA", str(data))
    for i, r in enumerate([cand, rel, other]):
        margins.write(reports / f"run{i}" / "t", r)
    out = tmp_path / "out"
    assert main(["margins", "svg", "--reports", str(reports), "--out", str(out), "--tag", "cand", "--json"]) == EXIT_OK
    assert json.loads(capsys.readouterr().out)["records"] == 1, "the tag picks the build that recorded no commit"
    assert main(["margins", "svg", "--reports", str(reports), "--out", str(out), "--tag", "CAND", "--commit",
                 "7531e1f0", "--build", "cand=release", "--build", "7531e1f0=release", "--json"]) == EXIT_OK
    assert json.loads(capsys.readouterr().out)["records"] == 3, "a record of either build"
    svg = (out / "margin-nS_PLAprop.svg").read_text(encoding="utf-8")
    assert ">#24 C64C, PAL, release<" in svg and ">C64 NTSC, release<" in svg and "rigA-sys" not in svg


def test_a_hold_g2_chose_or_hold_names_counts_as_the_knob_s_own(tmp_path: Path, monkeypatch, capsys):
    """A record whose nS_RWnReady G2's rule chose, or one held at a value
    --hold names, joins its machine's row and the shared row, which then
    names the knob held, its walk down standing over an unheld one's (there
    the address read fails first); any other hold stays a row of its own."""
    from treadmill.cli import EXIT_OK, EXIT_USAGE, main
    from treadmill.report import margin_map

    def rec(station, machine, standard, probes, down, up, fixed=None, rule=None):
        r = _record(station=station, probes=probes, down=down, up=up)
        r["machine"] = {"id": machine, "model": "C64", "standard": standard, "c128": False}
        return {**r, **({"set": fixed} if fixed else {}), **({"set_rule": rule} if rule else {})}

    rs = [rec("s24", "24", "PAL", ("regread-menu",), None, (253, 254)),
          rec("s24", "24", "PAL", ("idread",), (150, 148), (260, 262)),
          rec("s24", "24", "PAL", ("regread-jobs",), (130, None), (254, 258), {"nS_RWnReady": 105}),
          rec("s24", "24", "PAL", ("launch", "dblsample"), (None, 150), (None, 150), {"nS_RWnReady": 0}),
          rec("s14", "14", "NTSC", ("idread",), (120, 115), (214, 218), {"nS_RWnReady": 72}, margins.G2)]
    public = {"s24": "#24 C64C", "s14": "#14 C64"}
    rows = margin_map._machine_rows(rs, {}, public, {"nS_RWnReady": {105}})
    assert [row["name"] for row in rows] == ["#14 C64, NTSC", "#24 C64C, PAL", "#24 C64C, PAL, nS_RWnReady 0",
                                             "All machines, nS_RWnReady held"]
    assert (rows[1]["down"]["clean"], rows[1]["up"]["clean"]) == (130, 253), "the held walk's down, the menu's up"
    assert margin_map._machine_rows(rs, {}, public)[1]["down"]["clean"] == 150, "unheld alone: the address read's"
    assert (rows[3]["down"]["clean"], rows[3]["up"]["clean"]) == (130, 214), "the shared window"
    assert [row["name"] for row in margin_map._machine_rows(rs, {}, public)] == [
        "#14 C64, NTSC", "#24 C64C, PAL", "#24 C64C, PAL, nS_RWnReady 105", "#24 C64C, PAL, nS_RWnReady 0",
        "All machines, nS_RWnReady held"], "105 counts only when named"
    reports = tmp_path / "reports"
    for i, r in enumerate(rs):
        margins.write(reports / f"run{i}" / "t", r)
    monkeypatch.setenv("TREADMILL_DATA", str(tmp_path / "data"))
    out = tmp_path / "out"
    assert main(["margins", "svg", "--reports", str(reports), "--out", str(out), "--hold", "nS_RWnReady",
                 "--json"]) == EXIT_USAGE
    assert "--hold" in capsys.readouterr().err
    assert main(["margins", "svg", "--reports", str(reports), "--out", str(out), "--hold", "r=105",
                 "--json"]) == EXIT_OK
    capsys.readouterr()
    svg = (out / "margin-nS_PLAprop.svg").read_text(encoding="utf-8")
    assert ">All machines, nS_RWnReady held<" in svg and "nS_RWnReady 105" not in svg


def test_a_machines_row_takes_the_tightest_end_its_probes_found():
    """Each side from whichever probe found it closest to the default, a
    failure before a clean run on a tie; a clean end named by what stopped
    it, and a walk that stopped short only "tested to"."""
    from treadmill.report import margin_map

    def rec(probes, down, up, *, open_up=False, limits=(0, 300)):
        r = _record(probes=probes, down=down, up=up)
        r["limits"] = list(limits)
        if open_up:
            r["edges"]["up"]["open"] = True
        return r

    idread, vicrom = rec(("idread",), (140, 135), (230, None)), rec(("vicrom",), (150, 145), (200, None), open_up=True)
    assert margin_map._side([idread, vicrom], "down") == {"clean": 150, "fail": 145, "kind": "edge",
                                                          "drifting": False}
    assert margin_map._side([idread, vicrom], "up")["kind"] == "tested", "the walk stopped short at 200"
    tie = [idread, rec(("menu",), (140, None), (300, None))]
    assert margin_map._side(tie, "down")["kind"] == "edge", "on a tie, the failure"
    assert margin_map._side([rec(("menu",), (0, None), (300, None))], "down")["kind"] == "floor"
    assert margin_map._side([rec(("menu",), (0, None), (300, None))], "up")["kind"] == "cap"
    assert margin_map._side([rec(("menu",), (60, None), (250, None))], "up")["kind"] == "stop"
    assert margin_map._side([rec(("menu",), None, (250, None))], "down") is None, "not swept"
    svg = margin_map._window_chart("nS_PLAprop", [idread, vicrom], marks=[])
    assert '<tspan fill="#666">tested to</tspan> 200' in svg, "the walk that stopped short"
    assert 'fill-opacity="0.3"' in svg, "the stretch only tested is paler"
    assert "All machines" not in svg, "one machine: no shared row"


def test_each_side_is_drawn_as_far_as_it_was_measured():
    """A side with no clean value fails there and claims no window; a side
    that walked nowhere (a one-point check) is no end; a newer walk of one
    side leaves the other to the older walk of the same probes; and the
    shared row draws only a side every machine walked, named as its rows."""
    from treadmill.report import margin_map

    def rec(down, up, *, probes=("idread",), when="2026-11-19T10:00:00+00:00", machine="C64-14", image="main",
            commit="88f5c805aa"):
        r = _record(probes=probes, down=down, up=up, when=when, commit=commit)
        r["machine"] = {**r["machine"], "id": machine}
        r["firmware"]["image"] = image
        r["limits"] = [0, 300]
        return r

    failed = rec((None, 150), (None, 150), probes=("regread-jobs",))
    assert margin_map._side([failed], "down") == {"clean": None, "fail": 150, "kind": "fails", "drifting": False}
    svg = margin_map._window_chart("nS_RWnReady", [failed], marks=[])
    assert svg.count("fails at 150") == 1 and 'height="10" rx="2"' not in svg, "no clean bar, said once"
    point = rec((150, None), (150, None), probes=("launch",))
    assert margin_map._side([point], "down") is None and margin_map._side([point], "up") is None
    dblsample = rec((141, 139), None, probes=("dblsample",))
    assert margin_map._side([point, dblsample], "down")["clean"] == 141, "a one-point check hides no edge"
    older, newer = rec((140, 135), (230, 235)), rec(None, (220, 225), when="2026-11-20T10:00:00+00:00")
    walks = [older, newer]
    assert margin_map._side(walks, "down")["clean"] == 140, "the older walk's side the newer did not walk"
    assert margin_map._side(walks, "up")["clean"] == 220, "each side from the newest walk of it"
    both, down_only = rec((140, 135), (230, 235)), rec((120, 115), None, machine="C64-07")
    shared = margin_map._machine_rows([both, down_only], None)[-1]
    assert (shared["name"], shared["down"]["clean"], shared["up"]) == ("All machines", 140, None)
    shared = margin_map._machine_rows([both, rec((None, 150), (230, None), machine="C64-07")], None)[-1]
    assert shared["down"]["kind"] == "fails", "one machine with no clean value below: no shared window there"
    rows = margin_map._machine_rows([both, rec((120, 115), (240, 245), machine="C64-07"),
                                     rec((100, 95), (250, 255), image="minimal")], {"88f5c805aa": "main"})
    assert [r["name"] for r in rows] == ["C64 NTSC (1), main", "C64 NTSC (2), main",
                                         "MinimalBoot, C64 NTSC (2), main", "All machines, main, main image"]


def test_the_map_opens_with_an_overview_of_each_machine(tmp_path: Path):
    from treadmill.report import margin_map

    def rec(knob, group, default, down, up, when, probes=("idread",), unit="ns", image="main"):
        r = _record(knob=knob, default=default, down=down, up=up, when=when, probes=probes)
        r["knob"].update(group=group, unit=unit)
        r["firmware"]["image"] = image
        r["edges"] = {w: e for w, e in r["edges"].items() if e}
        return r

    older = rec("nS_PLAprop", "cpu", 150, (135, None), (200, 205), "2026-11-19T09:00:00+00:00")
    newer = rec("nS_PLAprop", "cpu", 150, (135, None), (235, 240), "2026-11-19T10:00:00+00:00")
    loaded = rec("nS_MaxAdj", "cpu", 993, (883, 878), (1200, None), "2026-11-19T10:00:00+00:00",
                 probes=("idread-usbload",))
    plain = rec("nS_MaxAdj", "cpu", 993, (888, 883), (1200, None), "2026-11-19T10:00:00+00:00")
    down_only = rec("nS_VICDHold", "vic", 365, (250, None), None, "2026-11-19T10:00:00+00:00", probes=("vicrom",))
    cycles = rec("Cyc_KernProp", "kernal", 35, (10, 9), (99, None), "2026-11-19T10:00:00+00:00",
                 probes=("krread",), unit="cycles")
    broken = rec("nS_DataHold", "cpu", 390, (None, 390), (None, 390), "2026-11-19T10:00:00+00:00",
                 image="minimal")
    page = margin_map.render([older, newer, loaded, plain, down_only, cycles, broken],
                             tmp_path / "map.html").read_text(encoding="utf-8")
    overview = page[page.index("<h2>Overview: C64 C64-14 NTSC, tr-plus</h2>"):page.index("<h2>In the cycle")]
    assert "235 ✕ 240" not in overview and "<tspan>235</tspan>" in overview and "✕ 240" in overview
    assert "✕ 205" not in overview and "fails at 205" not in overview, "the newer record only"
    assert overview.count('class="fail"') == 4 and overview.count('class="limit"') == 5
    assert overview.index("nS_MaxAdj</text>") < overview.index("nS_MaxAdj · USB load"), "under load after"
    assert "35 cycles" in overview and "9 ✕ </tspan><tspan>10" in overview
    assert "CPU cycle, MinimalBoot" in overview and "fails at the default" in overview
    assert "VIC cycle" in overview and "Kernal Replace HIRAM sense" in overview and "DMA</text>" not in overview
    cycle = page[page.index("<h2>In the cycle: C64 C64-14 NTSC, tr-plus, 978 ns</h2>"):page.index("<details>")]
    assert "idread-usbload" not in cycle and "fails at the default" not in cycle, "main image, no USB load"
    # a section per routine; inside one, time order from the rise (nS_PLAprop 150 before nS_MaxAdj's 993)
    order = ["CPU cycle<tspan", ">nS_PLAprop<tspan", ">nS_MaxAdj<tspan", "Kernal Replace, Skoe sense<tspan",
             ">Cyc_KernProp<tspan", "VIC cycle<tspan", ">nS_VICDHold<tspan"]
    assert [cycle.index(t) for t in order] == sorted(cycle.index(t) for t in order)
    assert "DMA<tspan" not in cycle, "a routine with no records has no section"
    assert "from this interrupt" in cycle and "Phi2 fall</text>" in cycle and "next rise</text>" in cycle
    assert page.index("<details><summary>Every record, a chart per knob</summary>") < page.index("<h2>nS_PLAprop (ns)")


def test_suggest_takes_only_the_commit_it_is_given(tmp_path: Path, capsys):
    """A station's last records mix a base build's and a release's; --commit
    keeps the floors to the build that ships."""
    from treadmill.cli import EXIT_OK, main
    margins.write(tmp_path / "r1" / "t", _record(commit="88f5c8051fbc", when="2026-11-25T10:00:00+00:00",
                                                 up=(170, 175), down=(140, 139)))
    margins.write(tmp_path / "r2" / "t", _record(commit="4d67594c18c5", when="2026-11-26T10:00:00+00:00",
                                                 up=(230, 235), down=(120, 119)))
    assert main(["margins", "suggest", "--station", "s1", "--reports", str(tmp_path), "--json"]) == EXIT_OK
    assert json.loads(capsys.readouterr().out)["floors"]["nS_PLAprop"] == {"up": 160, "down": 150}
    assert main(["margins", "suggest", "--station", "s1", "--reports", str(tmp_path), "--commit", "4D67594C",
                 "--json"]) == EXIT_OK
    assert json.loads(capsys.readouterr().out)["floors"]["nS_PLAprop"] == {"up": 220, "down": 130}
    assert main(["margins", "table", "--reports", str(tmp_path), "--commit", "88f5"]) == EXIT_OK
    assert "88f5c8051fbc" in capsys.readouterr().out
    assert main(["margins", "suggest", "--station", "s1", "--reports", str(tmp_path), "--commit", "fff"]) == EXIT_OK
    assert "no margin records" in capsys.readouterr().out


def test_floors_are_per_port_setup(tmp_path: Path, capsys):
    """Records through an extender and plugged in directly: suggest says they
    mix, and --port-setup keeps one; the table shows each record's setup."""
    from treadmill.cli import EXIT_OK, main
    margins.write(tmp_path / "r1" / "t", {**_record(when="2026-11-25T10:00:00+00:00", up=(260, 265), down=(100, 99)),
                                          "port_setup": "X-Pander 3, slot 1"})
    margins.write(tmp_path / "r2" / "t", {**_record(when="2026-11-26T10:00:00+00:00", up=(230, 235), down=(120, 119)),
                                          "port_setup": "direct"})
    margins.write(tmp_path / "r3" / "t", _record(when="2026-11-24T10:00:00+00:00"))
    assert main(["margins", "suggest", "--station", "s1", "--reports", str(tmp_path)]) == EXIT_OK
    out = capsys.readouterr().out
    assert out.startswith("# these records come from more than one port setup (X-Pander 3, slot 1; direct; "
                          "not recorded): give --port-setup")
    assert main(["margins", "suggest", "--station", "s1", "--reports", str(tmp_path), "--port-setup", "DIRECT",
                 "--json"]) == EXIT_OK
    got = json.loads(capsys.readouterr().out)
    assert got["port_setups"] == ["direct"] and got["floors"]["nS_PLAprop"] == {"up": 220, "down": 130}
    assert [row["port_setup"] for row in margins.rows(margins.load(tmp_path))] == [None, "X-Pander 3, slot 1",
                                                                                     "direct"]


def test_margins_import_and_map_commands(tmp_path: Path, capsys):
    from treadmill.cli import EXIT_OK, EXIT_USAGE, main
    run = _pr99_run(tmp_path)
    assert main(["margins", "import", str(run), "--json"]) == EXIT_OK
    written = json.loads(capsys.readouterr().out)["written"]
    assert [Path(w["path"]).parent.name for w in written] == ["import-zpattern", "import-reuloop"]
    assert main(["margins", "map", "--reports", str(tmp_path), "--mermaid"]) == EXIT_OK
    assert "400-460" in capsys.readouterr().out
    assert main(["margins", "map", "--reports", str(tmp_path), "--mark", "e=414"]) == EXIT_OK
    assert (tmp_path / "margin-map.html").is_file()
    assert main(["margins", "map", "--reports", str(tmp_path), "--mark", "e414", "--json"]) == EXIT_USAGE
    assert main(["margins", "table", str(run), "--json"]) == EXIT_USAGE
    assert main(["margins", "import", "--json"]) == EXIT_USAGE
