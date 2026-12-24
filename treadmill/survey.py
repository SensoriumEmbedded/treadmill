"""``treadmill survey``: what one station's bus timing tolerates, knob by
knob, by the methods ``docs/knobs.md`` gives each, on one build; and what
moved since the station's previous survey.

A survey is a run of ``treadmill`` steps on compare's step runner: a check
that the station answers, a cold pass of the steps marked cold while the
machine warms up, the warm steps in each standard the machine runs (PAL and
NTSC where it can switch), the acceptance soak on the release build, the
CSV, and the mains off. Ranges count from the knob's default on the board
(``d-120``), so a later release moves them. A step that wedges the station
gets one power cycle and a station check; a failed recovery stops the
survey with the mains as they are.

``survey.json`` holds the steps, the records they made, and the drift list:
each edge that moved more than max(2 x fine, 10 ns, a scan's step) since
the station's previous survey (the same knob, probes, image, standard and
held knobs, warm with warm and cold with cold), said to be another build's
or the same build's. Drift warns; floors are what fail a run.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from treadmill import margins
from treadmill.compare import Runner, Step, read_output, run_steps, run_subprocess
from treadmill.errors import EXIT_FAILED, EXIT_NO_STATION, EXIT_OK, EXIT_USAGE
from treadmill.station.config import port_setup_said

DEFINES = ("Dbg_SerTimChg", "Dbg_SerDMA")
FINE, REPEAT = 2, 3                   # the release's sweeps: bisected to 2 ns, three samples a point
HOLD_FROM = "nS_RWnReady"
RECORD = "survey.json"
WEDGED = "menu was not ready"         # a step's log when the menu did not come back


@dataclass(frozen=True)
class Plan:
    """A survey step before it is placed in a standard."""
    name: str
    args: tuple[str, ...]             # after ``sweep`` (the knob first) or ``run``
    kind: str                         # sweep | run
    minutes: int                      # what it took on the release's stations; its timeout is three times that
    what: str
    needs: tuple[str, ...] = ()       # station capabilities; "a|b" is either
    cold: bool = False                # also run once in the cold pass
    hold: str | None = None           # the step whose lowest clean nS_RWnReady this one holds (G2's rule)
    release: bool = False             # on the release build: no debug defines


JOBS, GAME = ("--probe", "regread-jobs"), ("--probe", "game")
MINIMAL = ("--image", "minimal", "--probe", "idread")
CPU = "tests/sweep/test_cpu_margins.py::test_cpu_margin"
DMA = "tests/sweep/test_dma_margins.py::test_dma_margin"
MIN = "tests/sweep/test_minimalboot_margins.py::test_minimalboot_margin"

# The six knobs, by the methods the six-knob release used (docs/Architecture/Timing-Margins.md).
SIX: tuple[Plan, ...] = (
    Plan("jobs-r", ("r", "--scan", "d-120:d+4", "--step", "4", *JOBS), "sweep", 20,
         "nS_RWnReady d-120 to d+4 by 4: the REU's registers beside host DMA jobs", ("dma",), cold=True),
    Plan("ship-r", ("r", "--scan", "d-120:d", "--step", "20", *GAME), "sweep", 8,
         "nS_RWnReady d-120 to d by 20: Jupiter Lander's ship, judged against the default", ("video",), cold=True),
    Plan("jobs-p", ("p", "--scan", "d-28:d+52", "--step", "4", *JOBS), "sweep", 12,
         "nS_PLAprop d-28 to d+52 by 4 beside host DMA jobs, nS_RWnReady held above jobs-r's edge", ("dma",),
         hold="jobs-r"),
    Plan("p-up-menu", ("p", "--to", "d+72", "--step", "10", "--probe", "regread-menu"), "sweep", 6,
         "nS_PLAprop up to d+72: the TeensyROM's own IO1 registers at the menu", ("dma",)),
    Plan("p-up-idread", ("p", "--to", "d+72", "--step", "10", "--probe", "idread"), "sweep", 6,
         "nS_PLAprop up to d+72: idread", ("dma",)),
    Plan("ship-p", ("p", "--scan", "d-60:d", "--step", "10", *GAME), "sweep", 10,
         "nS_PLAprop d-60 to d by 10: the ship, nS_RWnReady held above ship-r's edge", ("video",), hold="ship-r"),
    Plan("s-idread", ("s", "--to", "0", "--step", "40", "--probe", "idread"), "sweep", 6,
         "nS_DataSetup down to 0: idread", ("dma",)),
    Plan("s-reuloop", ("s", "--to", "0", "--step", "40", "--probe", "reuloop"), "sweep", 6,
         "nS_DataSetup down to 0: the REU loop", ("dma",)),
    Plan("s-menu-dma", ("s", "--values", "d,d-120,0", "--repeat", "4", "--probe", "menu-dma"), "sweep", 12,
         "nS_DataSetup at d, d-120 and 0: four boots to the menu each, read by DMA", ("dma",)),
    Plan("v-vicrom", ("v", "--both", "--probe", "vicrom"), "sweep", 12, "nS_VICStart both ways by the picture",
         ("video",)),
    Plan("i-vicrom", ("i", "--to", "250", "--probe", "vicrom"), "sweep", 8,
         "nS_VICDHold down to 250 by the picture", ("video",)),
    Plan("v-viccol", ("v", "--both", "--probe", "viccol"), "sweep", 8,
         "nS_VICStart both ways by the VIC's own collision registers", ("dma",)),
    Plan("i-viccol", ("i", "--to", "250", "--probe", "viccol"), "sweep", 5,
         "nS_VICDHold down to 250 by the VIC's own collision registers", ("dma",)),
    Plan("hold", ("i", "--to", "d+120", "--step", "10", *GAME, "--past-cap"), "sweep", 12,
         "nS_VICDHold up to d+120 by 10 under the game, past its cap; a board gone silent is power cycled",
         ("video", "power")),
    Plan("a-ff00", ("a", "--to", "0", "--step", "10", "--probe", "reuloop-ff00"), "sweep", 6,
         "nS_DMAAssert down to 0: the REU loop started by the $FF00 write", ("dma",)),
    Plan("a-reuloop", ("a", "--to", "0", "--step", "10", "--probe", "reuloop"), "sweep", 6,
         "nS_DMAAssert down to 0: the REU loop", ("dma",)),
    Plan("a-krread", ("a", "--to", "0", "--step", "10", "--probe", "krread"), "sweep", 12,
         "nS_DMAAssert down to 0: Kernal Replace's sense (a C128; writes a file to the SD card; counts read by video)",
         ("dma", "c128", "video")),
    Plan("min-r", ("r", "--both", *MINIMAL), "sweep", 8, "MinimalBoot's nS_RWnReady both ways under idread",
         ("video|c64u",)),
    Plan("min-p", ("p", "--both", *MINIMAL), "sweep", 8, "MinimalBoot's nS_PLAprop both ways under idread",
         ("video|c64u",)),
    Plan("min-s", ("s", "--both", *MINIMAL), "sweep", 8, "MinimalBoot's nS_DataSetup both ways under idread",
         ("video|c64u",)),
)

# The other nine knobs, by tests/sweep's own cases (its cases for the six are left out: the steps above
# measure them).
REST: tuple[Plan, ...] = (
    Plan("cpu-rest", ("--tests", f"{CPU}[nS_MaxAdj]", "--tests", f"{CPU}[nS_MaxAdj-usbload]",
                      "--tests", f"{CPU}[nS_DataHold]"), "run", 15,
         "nS_MaxAdj (idread; up under USB load) and nS_DataHold (idread; up with noise)"),
    # The four took 80 min on #24 (a C64C in PAL) and 89 on #14 (a C64 in NTSC). On #29 (a C128 in NTSC)
    # nS_DMABAWait alone took 77, clean to both limits in every pass, and the other three 145 more, run apart
    # after 30 min (its timeout 90) cut them.
    Plan("dma", tuple(a for k in ("nS_DMABAWait", "nS_DMASetup", "nS_DMADataHold", "nS_DMADataSetup")
                      for a in ("--tests", f"{DMA}[{k}]")), "run", 120,
         "nS_DMABAWait, nS_DMASetup (sums held), nS_DMADataHold, nS_DMADataSetup: zpattern, reuloop, noise",
         ("dma",)),
    # An estimate from the same sweeps run one by one; no survey has run it yet.
    Plan("refresh", ("--tests", f"{DMA}_beside_the_refresh"), "run", 50,
         "nS_DMASetup (sums held) and nS_DMARWDelay: the page the VIC refreshes beside REU transfers", ("dma",)),
    Plan("kernal", ("--tests", "tests/sweep/test_kernal_margins.py"), "run", 10,
         "Cyc_KernProp on a C64, nS_KSenseSample on a C128: krread (writes a file to the SD card)", ("dma", "video")),
    Plan("min-rest", ("--tests", f"{MIN}[nS_DataHold]", "--tests", f"{MIN}[nS_MaxAdj]",
                      "--tests", f"{MIN}[nS_MaxAdj-usbload]"), "run", 15,
         "MinimalBoot's nS_DataHold and nS_MaxAdj: idread by video", ("video",)),
)

SOAK = Plan("soak", ("--tests", "tests/soak", "--soak", "10"), "run", 145,
            "the acceptance soak: eleven probes of 10 min and regread-jobs for 30 on the release build, after one "
            "power cycle where the station has power", release=True)

SETS = {"all": SIX + REST, "six": SIX}


def missing(plan: Plan, caps: set[str]) -> list[str]:
    """The capabilities ``plan`` needs that the station lacks."""
    return [need for need in plan.needs if not any(n in caps for n in need.split("|"))]


# What a dry run takes the station to be before the station check probes it: a TR+ (its kind is unknown
# until the board answers) with its keyboard board open.
ASSUMED = frozenset({"dma", "screen_dma", "reset_sense", "keys_kernal"})


def assumed_caps(station) -> set[str]:
    return set(station.caps) | ASSUMED | ({"region_switch"} if switchable(station) else set())


def switchable(station) -> bool:
    """The machine's standard can be switched: a C64 Ultimate set to switch
    (its caps say so from the file), or a Kawari whose station file says
    which standard J1 open gives (the keyboard board's V; its caps say so
    only once the board answers)."""
    kb = station.keyboard
    return ("region_switch" in station.caps
            or bool(station.machine.has_kawari and kb is not None and kb.kawari_open))


@dataclass
class Survey:
    station: str
    fw: str                           # the build: ref=... or path=...
    set_name: str
    standards: list[str | None]       # None: the one the C64 runs now
    steps: list[Step]
    dropped: list[dict] = field(default_factory=list)   # {"step", "missing"}
    holds: dict[str, str] = field(default_factory=dict)  # step -> the step its nS_RWnReady hold comes from


def plan(station, fw: str, *, caps: set[str] | None = None, set_name: str = "all",
         standards: list[str | None] | None = None, cold: bool = True, power_off: bool = True,
         reports: str = "reports", only: list[str] | None = None, allow_dirty: bool = False) -> Survey:
    """The survey's steps for ``station`` (a loaded station file) with
    ``caps`` (as the station check probed them; default: ``assumed_caps``):
    its set, each step the station can run in each standard (default: PAL
    and NTSC where it can switch, else the one it runs), the cold pass
    first, then the soak, the CSV and the mains off. A step left out for a
    capability the station file gives but the check did not find is
    marked ``lost``: the survey fails for it."""
    caps = set(assumed_caps(station) if caps is None else caps)
    declared = set(station.caps)
    if standards is None:
        standards = ["PAL", "NTSC"] if switchable(station) else [None]
    plans = list(SETS[set_name]) + [SOAK]
    if only:
        names = {p.name for p in plans}
        prefixed = sorted(n for n in set(only) - names if n.split("-", 1)[-1] in names)
        if prefixed:
            raise ValueError(f"name the steps without the cold-, pal- or ntsc- the dry run puts before them: "
                             f"{', '.join(prefixed)}")
        unknown = sorted(set(only) - names)
        if unknown:
            raise ValueError(f"no survey step {', '.join(unknown)}; the steps are {', '.join(p.name for p in plans)}")
        alone = [f"{p.name} holds {HOLD_FROM} from {p.hold}" for p in plans
                 if p.name in only and p.hold and p.hold not in only]
        if alone:
            raise ValueError(f"{'; '.join(alone)}: name both")
        plans = [p for p in plans if p.name in only]
    debug = [a for d in DEFINES for a in ("--define", d)]
    common = ["--station", station.id, "--reports", reports]
    survey = Survey(station.id, fw, set_name, standards, [])
    usable = []

    def lost(needs: list[str]) -> list[str]:
        return [need for need in needs if any(n in declared for n in need.split("|"))]

    for p in plans:
        lack = missing(p, caps)
        if lack:
            survey.dropped.append({"step": p.name, "missing": lack, **({"lost": lost(lack)} if lost(lack) else {})})
        else:
            usable.append(p)

    def step(p: Plan, region: str | None, prefix: str, *, cold_pass: bool = False) -> Step:
        fw_args = ["--fw", fw] + ([] if p.release else debug) + (["--allow-dirty"] if allow_dirty else [])
        where = ["--region", region] if region else []
        if p.kind == "sweep":
            extra = ["--fine", str(FINE)] + ([] if "--repeat" in p.args else ["--repeat", str(REPEAT)])
            argv = ["sweep", *p.args, *common, *fw_args, *where, *extra, "--json"]
        else:
            fine = [] if p.release else ["--", "--margin-fine", str(FINE)]
            check = ["--power-check"] if p is SOAK and "power" in caps else []
            # A C64 Ultimate is timing-tolerant, which skips every margin test unless asked: the survey asks.
            tolerant = [] if p.release else ["--include-tolerant"]
            argv = ["run", *p.args, *check, *tolerant, *common, *fw_args, *where, "--json", *fine]
        if cold_pass:
            argv.insert(argv.index("--json"), "--cold")
        name = f"{prefix}{p.name}"
        if p.hold and not cold_pass:
            survey.holds[name] = f"{prefix}{p.hold}"
        return Step(name, argv, p.kind, timeout=max(p.minutes * 3, 40) * 60, cold=cold_pass)

    if cold:
        first = standards[0]
        survey.steps += [step(p, first, "cold-", cold_pass=True) for p in usable if p.cold]
    for region in standards:
        prefix = f"{region.lower()}-" if region else ""
        survey.steps += [step(p, region, prefix) for p in usable if not p.release]
    survey.steps += [step(p, standards[-1], "") for p in usable if p.release]
    survey.steps.append(Step("margins-csv", ["margins", "csv", "--station", station.id, "--reports", reports], "csv"))
    if power_off and "power" in caps:
        survey.steps.append(Step("power-off", ["power", "--station", station.id, "off", "--latch", "--json"],
                                 "power"))
    elif power_off and "power" in declared:
        survey.dropped.append({"step": "power-off", "missing": ["power"], "lost": ["power"]})
    return survey


def estimate_min(survey: Survey, warm_wait_s: float = 0.0) -> int:
    def minutes(step: Step) -> int:
        name = step.name.split("-", 1)[1] if step.name.split("-", 1)[0] in ("cold", "pal", "ntsc") else step.name
        return next((p.minutes for p in SIX + REST + (SOAK,) if p.name == name), 0)
    return int(round(warm_wait_s / 60 + sum(minutes(s) for s in survey.steps)))


def hold_for(payload: dict | None) -> tuple[int | None, str]:
    """G2's rule: nS_RWnReady a fine step above the lowest value the
    machine was clean at under the same probe, so the address read is not
    what fails first; 0 when it was clean down to 0. A walk that stopped
    above 0 clean measured nothing below its stop, so the hold is a fine
    step above the stop there too (d-120 stopped at 15 on the Kawari C64,
    registry 002b, 2026-12-13, and the hold was 0). None when the step it
    comes from left no record, or found no value at or below the default
    clean (0 would be the hold furthest from anything measured)."""
    if not payload or "edges" not in payload:
        return None, "it left no record"
    down = (payload.get("edges") or {}).get("down") or {}
    clean, fail = down.get("clean_to"), down.get("first_fail")
    if fail is None and not clean:
        return 0, "found no lower edge"
    if clean is None:
        return None, f"no value at or below the default was clean (it failed at {fail})"
    return clean + FINE, f"was clean down to {clean}" + ("" if fail is not None else ", where its walk stopped")


def nothing_ran(payload: dict | None) -> str | None:
    """Why a ``run`` step that exited 0 measured nothing: no test ran, or
    every one was skipped (a capability the step's tests need and the
    station lacks)."""
    if not payload or "summary" not in payload:
        return None
    tests = payload.get("tests") or []
    if not tests:
        return "no test ran"
    if any(t.get("outcome") != "skipped" for t in tests):
        return None
    return f"every test was skipped ({tests[0].get('message') or 'no reason given'})"


def survey_runner(survey: Survey, folder: Path, runner: Runner, log=print) -> Runner:
    """``runner``, with each held step given its ``--set nS_RWnReady=N``
    from the step it holds from (``--set-rule G2``, so its record says why),
    just before it runs (a step whose source
    left no record is refused, with the reason in its output); and a run
    step that measured nothing failed."""
    def run(step: Step, out: Path, err: Path) -> int:
        source = survey.holds.get(step.name)
        if source:
            value, why = hold_for(read_output(folder / f"{source}.json"))
            if value is None:
                out.write_text(json.dumps({"error": f"{HOLD_FROM} is held from {source}, and {why}"}) + "\n",
                               encoding="utf-8")
                err.write_text("", encoding="utf-8")
                return EXIT_USAGE
            log(f"[survey] {step.name}: {HOLD_FROM} held at {value} ({source} {why})")
            step.argv[step.argv.index("--json"):step.argv.index("--json")] = ["--set", f"{HOLD_FROM}={value}",
                                                                              "--set-rule", margins.G2]
        code = runner(step, out, err)
        why = nothing_ran(read_output(out)) if code == EXIT_OK and step.kind == "run" else None
        if why:
            step.note = why
            return EXIT_FAILED
        return code
    return run


def wedged(step: Step, out: Path, err: Path) -> bool:
    """A step that left the station unusable: it could not have it (exit 4),
    it timed out, or the menu did not come back."""
    if step.status == "timeout" or step.exit_code == EXIT_NO_STATION:
        return True
    if step.exit_code == EXIT_OK:
        return False
    for path, tail in ((err, 3000), (out, 600)):
        try:
            if WEDGED in path.read_text(encoding="utf-8", errors="replace")[-tail:]:
                return True
        except OSError:
            pass
    return False


def recoverer(survey: Survey, folder: Path, runner: Runner, has_power: bool, log=print,
              recoveries: list | None = None) -> Callable[[Step, Path], bool | None]:
    """compare.run_steps' ``recover``: a wedged step gets one power cycle
    through the station's own backend (where it has one) and a station
    check; the next step's ``--region`` puts the standard back. A step that
    could not have the station right after a recovery stops the survey: the
    check opens less than a step does (no settings guard, no switch of
    standard), so what stops the steps can outlast a power cycle, as a C64
    Ultimate's settings drifting or a Kawari's switch failing does."""
    after_recovery = False

    def recover(step: Step, err: Path) -> bool | None:
        nonlocal after_recovery
        out = err.with_suffix(".json") if step.kind != "csv" else err
        if not wedged(step, out, err):
            after_recovery = False
            return None
        if after_recovery and step.exit_code == EXIT_NO_STATION:
            why = "the station could not be had again right after a recovery: a power cycle does not cure it"
            log(f"[survey] {step.name}: {why}")
            if recoveries is not None:
                recoveries.append({"name": f"{step.name}-recover", "status": "failed", "note": why})
            step.note = (step.note + "; " if step.note else "") + why
            return False
        tries = ([Step(f"{step.name}-recover-cycle", ["power", "--station", survey.station, "cycle", "--json"],
                       "power", timeout=600)] if has_power else [])
        tries.append(Step(f"{step.name}-recover-check", ["screen", "--station", survey.station, "--json"], "check",
                          timeout=300))
        ok = True
        for t in tries:
            try:
                t.exit_code = runner(t, folder / f"{t.name}.json", folder / f"{t.name}.log")
            except Exception as e:                  # noqa: BLE001 - a recovery that cannot run has failed
                t.exit_code, t.note = None, str(e)
            t.status = "ok" if t.exit_code == EXIT_OK else "failed"
            log(f"[survey] {t.name}: {t.status}")
            if recoveries is not None:
                recoveries.append(asdict(t))
            ok = ok and t.exit_code == EXIT_OK
            if not ok:
                break
        step.note = (step.note + "; " if step.note else "") + ("recovered" if ok else "the recovery failed")
        after_recovery = ok
        return ok
    return recover


def _matches(a: dict, b: dict, way: str) -> bool:
    """The same measure: station, knob, probes, image, warm-up kind, held
    knobs (which ones, not where), and standard."""
    return (a.get("station") == b.get("station")
            and margins.cold(a) == margins.cold(b)
            and (a.get("knob") or {}).get("name") == (b.get("knob") or {}).get("name")
            and sorted(a.get("probes") or []) == sorted(b.get("probes") or [])
            and (a.get("firmware") or {}).get("image") == (b.get("firmware") or {}).get("image")
            and sorted(a.get("set") or {}) == sorted(b.get("set") or {})
            and a.get("standard") == b.get("standard")
            and margins.edge(a, way) is not None and margins.edge(b, way) is not None)


def grain(record: dict) -> int:
    """How far apart a record's values lie where it did not bisect: a
    scan's step, or the widest gap in a --values list; 0 for a search."""
    if record.get("mode") != "scan":
        return 0
    spec = record.get("spec") or {}
    values = sorted(set(spec.get("values") or []))
    if len(values) > 1:
        return max(b - a for a, b in zip(values, values[1:]))
    return int(spec.get("step") or 0)


def moved_by(now: dict, was: dict, way: str) -> int | None:
    """How far a side's clean end moved, where one survey failed at a value
    the other found clean; None where neither did. A side that found no
    edge was clean to where its range ended, which moves with the default,
    so it counts only against a failure inside that range."""
    def clean_at(side: dict, value: int) -> bool:
        return value >= side["clean_to"] if way == "down" else value <= side["clean_to"]
    fail_now, fail_was = now.get("first_fail"), was.get("first_fail")
    if fail_now is None and fail_was is None:
        return None
    if fail_was is None and not clean_at(was, fail_now):
        return None
    if fail_now is None and not clean_at(now, fail_was):
        return None
    return now["clean_to"] - was["clean_to"]


def drift(records: list[dict], previous: list[dict]) -> list[dict]:
    """Each edge of ``records`` more than ``shrink_limit`` (or the coarser
    record's ``grain``) away, in or out, from the same measure's edge in
    ``previous`` (the newest that matches)."""
    found = []
    for r in records:
        for way in margins.WAYS:
            before = [p for p in previous if _matches(p, r, way)]
            if not before:
                continue
            prev = before[-1]
            now, was = margins.edge(r, way), margins.edge(prev, way)
            if now.get("open") or was.get("open") or now.get("clean_to") is None or was.get("clean_to") is None:
                continue
            moved = moved_by(now, was, way)
            if moved is None or abs(moved) <= max(margins.shrink_limit(r), grain(r), grain(prev)):
                continue
            outward = moved > 0 if way == "up" else moved < 0
            same = margins.build_id(r) == margins.build_id(prev)
            found.append({"knob": (r.get("knob") or {}).get("name"), "way": way, "probes": r.get("probes"),
                          "standard": r.get("standard"), "image": (r.get("firmware") or {}).get("image"),
                          "cold": margins.cold(r), "was": was["clean_to"], "now": now["clean_to"],
                          "moved": moved, "direction": "out" if outward else "in",
                          "no_edge": ("was" if was.get("first_fail") is None
                                      else "now" if now.get("first_fail") is None else None),
                          "kind": "same build" if same else "another build",
                          "was_build": margins.build_id(prev), "now_build": margins.build_id(r),
                          "was_when": prev.get("when"), "path": r.get("_path")})
    return found


def drift_lines(found: list[dict]) -> list[str]:
    return [f"{d['knob']} {d['way']} ({'+'.join(d['probes'] or [])}, {d['standard']}"
            + (", cold" if d["cold"] else "") + f"): clean to {d['now']}, "
            + ("at least " if d.get("no_edge") else "") + f"{abs(d['moved'])} ns {d['direction']} "
            f"from {d['was']} ({d['kind']}: {d['was_build']} then {d['now_build']})" for d in found]


def records_of(steps: list[Step]) -> list[dict]:
    """The margin records the steps' runs left, oldest first."""
    seen, found = set(), []
    for s in steps:
        if not s.run_dir:
            continue
        for r in margins.load(Path(s.run_dir)):
            if r["_path"] not in seen:
                seen.add(r["_path"])
                found.append(r)
    return sorted(found, key=lambda r: r.get("when") or "")


def previous_records(reports: str, station: str, before: Path) -> tuple[str | None, list[dict]]:
    """The records of ``station``'s newest survey before ``before``."""
    earlier = sorted(p for p in Path(reports).glob(f"survey-*-{station}") if p.name < before.name)
    for folder in reversed(earlier):
        record = read_output(folder / RECORD) or {}
        paths = record.get("records") or []
        found = []
        for path in paths:
            r = read_output(Path(path))
            if r is not None:
                r["_path"] = path
                found.append(r)
        if found:
            return str(folder), found
    return None, []


def folder_for(reports: str, station: str) -> Path:
    return Path(reports) / f"survey-{datetime.now():%Y%m%d-%H%M%S}-{station}"


def preflight(station, survey: Survey, *, warmup_said: str, resolved: str | None, warm_wait_s: float = 0.0) -> dict:
    """What the survey is about to do, before it drives anything."""
    m = station.machine
    return {"station": station.id, "system": m.id, "model": m.model,
            "port_setup": station.port_setup,
            "port_setup_from": station.port_setup_from,
            "build": survey.fw + (f" ({resolved})" if resolved and resolved not in survey.fw else ""),
            "resolved": bool(resolved) or not survey.fw.startswith("ref="),
            "set": survey.set_name, "standards": [s for s in survey.standards if s] or "as the C64 runs now",
            "warm_up": warmup_said, "dropped": survey.dropped, "holds": survey.holds,
            "sd_card": any("krread" in s.argv or "tests/sweep/test_kernal_margins.py" in s.argv
                           for s in survey.steps),
            "estimate_min": estimate_min(survey, warm_wait_s)}


def preflight_lines(p: dict, steps: list[Step]) -> list[str]:
    hours, mins = divmod(p["estimate_min"], 60)
    std = ", ".join(p["standards"]) if isinstance(p["standards"], list) else p["standards"]
    lines = ["[survey] preflight",
             f"  station     {p['station']}: {'#' if str(p['system']).isdigit() else ''}{p['system']}, {p['model']}",
             f"  port setup  {port_setup_said(p['port_setup'], p['port_setup_from'])}",
             f"  build       {p['build']}{'' if p['resolved'] else ' (NOT FOUND in the firmware checkout)'}",
             f"  set         {p['set']}",
             f"  standards   {std}",
             f"  {p['warm_up']}",
             "  first       a station check (the screen is read); a station that does not answer stops the survey;",
             "              the steps below take it to be a TR+ with its keyboard board, and the check's caps decide"]
    lines += [f"    {s.name}{' (cold)' if s.cold else ''}" for s in steps]
    lines += [f"  left out    {d['step']}: the station lacks {', '.join(d['missing'])}" for d in p["dropped"]]
    if p["sd_card"]:
        lines.append("  SD card     the Kernal Replace steps write a file to the TR+'s SD card: it must be in")
    lines += ["  recovery    a step that wedges gets one power cycle and a station check; a failed recovery stops "
              "the survey with the mains as they are",
              f"  takes about {hours} h {mins:02d} min"]
    return lines


def write(folder: Path, payload: dict) -> None:
    (folder / RECORD).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def station_check(station_id: str, folder: Path, runner: Runner = run_subprocess) -> tuple[Step, dict | None]:
    """The screen read once: the station answers, and as what (its caps as
    probed: the TR's kind, the keyboard board, video, power)."""
    check = Step("station-check", ["screen", "--station", station_id, "--json"], "check", timeout=300)
    try:
        check.exit_code = runner(check, folder / "station-check.json", folder / "station-check.log")
    except Exception as e:                          # noqa: BLE001 - a check that cannot run has failed
        check.exit_code, check.note = None, str(e)
    check.status = "ok" if check.exit_code == EXIT_OK else "failed"
    probed = (read_output(folder / "station-check.json") or {}).get("station") if check.status == "ok" else None
    if check.status == "ok" and not probed:
        check.status, check.note = "failed", "the screen read did not say what the station is"
    return check, probed


def problem_with(survey: Survey, probed: dict) -> str | None:
    """Why the survey cannot start on the station as probed: a standard it
    runs in that the machine is not in, with no way to switch now."""
    other = [s for s in survey.standards if s and s != probed.get("standard")]
    if other and "region_switch" not in probed.get("caps", []):
        kb = probed.get("keyboard") or {}
        why = kb.get("problem") if isinstance(kb, dict) else None
        return (f"it runs {', '.join(other)}, the C64 runs {probed.get('standard') or 'another standard'}, and the "
                f"station cannot switch its standard now" + (f" (keyboard board: {why})" if why else ""))
    return None


def run(station, make: Callable[[set[str]], Survey], folder: Path, *, reports: str, warmup=None,
        preflight: dict | None = None, runner: Runner = run_subprocess, log=print, **kw) -> int:
    """The station check; the survey ``make`` gives for the caps it probed;
    its steps; ``survey.json`` with the records and the drift against the
    station's previous survey."""
    folder.mkdir(parents=True, exist_ok=True)
    check, probed = station_check(station.id, folder, runner)
    log(f"[survey] station-check: {check.status}" + (f" ({check.note})" if check.note else ""))
    survey = make(set(probed["caps"]) if probed else assumed_caps(station))
    head = {"survey": {"station": survey.station, "build": survey.fw, "set": survey.set_name,
                       "standards": survey.standards, "dropped": survey.dropped, "holds": survey.holds,
                       "probed": probed},
            "station_check": asdict(check), "preflight": preflight}
    stop = (("the station check failed" + (f": {check.note}" if check.note else "")) if probed is None
            else problem_with(survey, probed))
    if stop:
        # A standard the station never switches to is the request's fault; one it cannot switch to now, the station's.
        code = EXIT_USAGE if probed is not None and not switchable(station) else EXIT_NO_STATION
        log(f"[survey] {stop}: nothing was run")
        for s in survey.steps:
            s.status, s.note = "skipped", stop
        write(folder, {**head, "steps": [asdict(s) for s in survey.steps], "records": [], "drift": [],
                       "exit_code": code})
        return code
    lost = [d for d in survey.dropped if d.get("lost")]
    for d in lost:
        log(f"[survey] {d['step']} left out: the station file gives the station {', '.join(d['lost'])}, "
            f"and the station check did not find it")
    recoveries: list[dict] = []
    held = survey_runner(survey, folder, runner, log)
    run_steps(survey.steps, folder, runner=held, log=log, warmup=warmup, preflight=preflight,
              recover=recoverer(survey, folder, runner, "power" in probed["caps"], log, recoveries),
              record=RECORD, **kw)
    records = records_of(survey.steps)
    since, previous = previous_records(reports, survey.station, folder)
    found = drift(records, previous)
    for line in drift_lines(found):
        log(f"[survey] drift: {line}")
    halted = any(r["status"] == "failed" for r in recoveries)
    code = (EXIT_NO_STATION if halted
            else EXIT_FAILED if lost or any(s.status in ("failed", "refused", "timeout", "skipped")
                                            for s in survey.steps)
            else EXIT_OK)
    body = json.loads((folder / RECORD).read_text(encoding="utf-8"))
    write(folder, {**head, **body, "recoveries": recoveries, "records": [r["_path"] for r in records],
                   "previous": since, "drift": found, "exit_code": code})
    return code
